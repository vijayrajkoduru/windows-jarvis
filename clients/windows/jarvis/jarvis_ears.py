"""JARVIS: a spoken wake word for the Windows app, on this PC only.

Listens on the default microphone and cuts it into stretches of speech by
loudness. Each stretch goes to the local Whisper server (127.0.0.1:8178,
`whisper-server --inference-path /v1/audio/transcriptions`). Speech that
starts with "Jarvis" or "Hey Jarvis" becomes a task for the running app,
sent through the brain's local control channel (~/.freefall/control-<port>.json,
op run_task). "Jarvis" alone waits a few seconds for the task; "Jarvis, stop"
stops the running task. Everything else is dropped at once: it is never
stored, logged or sent anywhere.

Nothing leaves this PC: audio goes only to the loopback Whisper server, the
task only to the loopback brain. The control token is read per request and
never logged.

    pythonw jarvis_ears.py                 # listen (started at sign-in)
    python jarvis_ears.py --wav file.wav   # run a recording through it, send nothing
"""

from __future__ import annotations

import argparse
import io
import json
import logging
import os
import queue
import re
import socket
import sys
import time
import urllib.request
import uuid
import wave
from collections import deque
from pathlib import Path

import numpy as np

RATE = 16_000  # what Whisper takes
BLOCK_S = 0.03  # 30 ms analysis blocks
PREROLL_BLOCKS = 10  # 300 ms kept from before the speech started
START_BLOCKS = 3  # 90 ms loud in a row starts a stretch
END_BLOCKS = 25  # 750 ms quiet ends it
MIN_S, MAX_S = 0.4, 15.0
FOLLOW_S = 8.0  # after "Jarvis" alone, the next speech in this time is the task

WHISPER_URL = "http://127.0.0.1:8178/v1/audio/transcriptions"
BRAIN_PORT = int(os.environ.get("JARVIS_BRAIN_PORT", "8765"))
CONTROL_FILE = Path.home() / ".freefall" / f"control-{BRAIN_PORT}.json"
HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "JARVIS"
LOG_FILE = HOME / "jarvis.log"
GUARD_PORT = 48179  # one listener per user session

WAKE = re.compile(
    r"^\W*(?:(?:hey|hi|hay|okay|ok|oh|a)\W+)?"
    r"(?:jarvis|jarvice|jarvas|jarves|jervis|javis|jarvi)\b[\s,.!?:;'\"-]*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
STOP = re.compile(r"^\W*(?:stop|stop it|cancel|halt|that'?s enough)\W*$", re.IGNORECASE)
# What Whisper writes for noise or silence; never a task.
NOISE = re.compile(
    r"^\W*(?:\[[^\]]*\]|\([^)]*\)|thank you\W*|thanks for watching\W*|you|bye\W*|okay\W*|)\W*$", re.IGNORECASE
)

log = logging.getLogger("jarvis")
_no_proxy = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Cutter:
    """Cuts a stream of int16 blocks into stretches of speech by loudness.

    The noise floor follows the quiet blocks; a block counts as speech when
    it is 15 dB over the floor and above -48 dBFS."""

    def __init__(self, block_s: float = BLOCK_S):
        self.block_s = block_s
        self.floor = -60.0
        self.pre: deque[np.ndarray] = deque(maxlen=PREROLL_BLOCKS)
        self.buf: list[np.ndarray] = []
        self.loud_run = 0
        self.quiet_run = 0
        self.active = False

    def feed(self, x: np.ndarray) -> np.ndarray | None:
        """One block in; a finished stretch (int16, the input's rate) or None."""
        level = float(np.sqrt(np.mean((x.astype(np.float32) / 32768.0) ** 2))) + 1e-9
        db = 20.0 * np.log10(level)
        loud = db > max(self.floor + 15.0, -48.0)
        if not self.active:
            if loud:
                self.loud_run += 1
            else:
                self.loud_run = 0
                self.floor = min(-30.0, 0.97 * self.floor + 0.03 * db)
            self.pre.append(x)
            if self.loud_run >= START_BLOCKS:
                self.active, self.quiet_run, self.loud_run = True, 0, 0
                self.buf = list(self.pre)
                self.pre.clear()
            return None
        self.buf.append(x)
        self.quiet_run = 0 if loud else self.quiet_run + 1
        length = len(self.buf) * self.block_s
        if self.quiet_run < END_BLOCKS and length < MAX_S:
            return None
        out = np.concatenate(self.buf)
        self.buf, self.active = [], False
        if length - self.quiet_run * self.block_s < MIN_S:
            return None
        return out


def to_16k(x: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE:
        return x.astype(np.int16)
    n = int(round(len(x) * RATE / rate))
    t = np.linspace(0.0, len(x) - 1, n)
    return np.interp(t, np.arange(len(x)), x.astype(np.float32)).astype(np.int16)


def transcribe(pcm16: np.ndarray, timeout: float = 30.0) -> str:
    wav = io.BytesIO()
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm16.tobytes())
    boundary = uuid.uuid4().hex
    body = io.BytesIO()
    for name, value in (("model", "whisper-1"), ("response_format", "json")):
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    body.write(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode()
    )
    body.write(wav.getvalue())
    body.write(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        WHISPER_URL, data=body.getvalue(), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    with _no_proxy.open(req, timeout=timeout) as r:
        return str(json.loads(r.read().decode("utf-8")).get("text", "")).strip()


def control(op: str, **args) -> dict:
    """One request on the brain's control channel (loopback, per-run token)."""
    info = json.loads(CONTROL_FILE.read_text(encoding="utf-8"))
    with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=5) as s:
        s.sendall((json.dumps({"token": info["token"], "op": op, **args}) + "\n").encode())
        s.settimeout(30)
        data = b""
        while not data.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            data += chunk
    return json.loads(data.decode("utf-8") or "{}")


def beep(kind: str) -> None:
    try:
        import winsound

        freq, ms = {"wake": (880, 120), "sent": (1320, 90), "error": (330, 300)}[kind]
        winsound.Beep(freq, ms)
    except Exception:
        pass


class Jarvis:
    def __init__(self, send: bool = True):
        self.send = send
        self.waiting_until = 0.0

    def decide(self, text: str, now: float) -> tuple[str, str] | None:
        """("wake" | "stop" | "task", task text), or None: not for JARVIS."""
        m = WAKE.match(text)
        if m:
            cmd = m.group(1)
        elif now < self.waiting_until and not NOISE.match(text):
            cmd = text
        else:
            return None
        cmd = cmd.strip().strip(" .,!?;:")
        if not cmd or NOISE.match(cmd):
            self.waiting_until = now + FOLLOW_S
            return ("wake", "")
        self.waiting_until = 0.0
        if STOP.match(cmd):
            return ("stop", "")
        return ("task", cmd)

    def hear(self, pcm16: np.ndarray) -> tuple[str, str] | None:
        try:
            text = transcribe(pcm16)
        except Exception as exc:
            log.warning("speech server unreachable (%s)", type(exc).__name__)
            return None
        what = self.decide(text, time.monotonic())
        if what is None:
            return None  # not addressed to JARVIS: dropped, never logged
        kind, cmd = what
        log.info("heard: %s %s", kind, cmd)
        if not self.send:
            return what
        if kind == "wake":
            beep("wake")
            return what
        try:
            reply = control("stop") if kind == "stop" else control("run_task", text=cmd)
        except FileNotFoundError:
            log.warning("the app is not running (no control file)")
            beep("error")
            return what
        except Exception as exc:
            log.warning("could not reach the app: %s", type(exc).__name__)
            beep("error")
            return what
        if reply.get("offline"):
            log.warning("the app's brain has no app connected")
            beep("error")
        elif "error" in reply:
            log.warning("the app refused: %s", reply["error"])
            beep("error")
        else:
            beep("sent")
        return what


def run_wav(path: Path, jarvis: Jarvis) -> None:
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if w.getnchannels() > 1:
            x = x.reshape(-1, w.getnchannels())[:, 0]
    x = np.concatenate([np.zeros(int(rate * 0.5), np.int16), x, np.zeros(int(rate * 1.5), np.int16)])
    cutter = Cutter()
    block = int(rate * BLOCK_S)
    for i in range(0, len(x) - block + 1, block):
        stretch = cutter.feed(x[i : i + block])
        if stretch is not None:
            pcm = to_16k(stretch, rate)
            print(f"stretch {len(pcm) / RATE:.1f} s ->", jarvis.hear(pcm))


def listen(jarvis: Jarvis) -> None:
    import sounddevice as sd

    while True:
        try:
            rate = int(sd.query_devices(kind="input")["default_samplerate"])
            block = int(rate * BLOCK_S)
            blocks: queue.Queue[np.ndarray] = queue.Queue()
            with sd.InputStream(
                samplerate=rate,
                channels=1,
                dtype="int16",
                blocksize=block,
                callback=lambda data, frames, t, status: blocks.put(data[:, 0].copy()),
            ):
                log.info("listening for \"Jarvis\" (microphone at %d Hz)", rate)
                cutter = Cutter()
                while True:
                    stretch = cutter.feed(blocks.get())
                    if stretch is not None:
                        jarvis.hear(to_16k(stretch, rate))
        except Exception as exc:
            log.warning("microphone stopped (%s); trying again in 5 s", type(exc).__name__)
            time.sleep(5)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wav", type=Path, help="run a recording through the listener instead of the microphone")
    ap.add_argument("--send", action="store_true", help="with --wav: also send what it hears to the app")
    args = ap.parse_args()
    HOME.mkdir(parents=True, exist_ok=True)
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:
        LOG_FILE.unlink()
    handlers = [logging.FileHandler(LOG_FILE, encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)
    if args.wav:
        run_wav(args.wav, Jarvis(send=args.send))
        return 0
    guard = socket.socket()
    try:
        guard.bind(("127.0.0.1", GUARD_PORT))
    except OSError:
        log.info("already listening in this session")
        return 0
    listen(Jarvis())
    return 0


if __name__ == "__main__":
    sys.exit(main())
