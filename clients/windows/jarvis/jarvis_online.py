"""A second reading of what was said, by a larger speech model on the internet.

The PC reads every sentence itself (jarvis_ears.py). When the user stored a
key for a speech service, a sentence that is for JARVIS is sent there at the
same moment, and when the PC is not sure of its own reading, the internet's
counts if that one is surer. A sentence the PC is sure of is done at once, as
before, so nothing gets slower; and when the PC's own reader does not answer,
the internet's reading is used.

What leaves the PC: the sound of a sentence that began with the name (once the
name was read in it), of the answer JARVIS waits for after "Jarvis" alone, and
of what is dictated. Never other speech in the room, and never the short
pieces that are read to find the name. Without a key nothing is sent.

The service: Groq's `whisper-large-v3-turbo` by default, which speaks the same
form as OpenAI's `/v1/audio/transcriptions`; `internet.json` next to the
listener's settings can name another one ({"url": ..., "model": ...}) or
switch it off ({"off": true}; by voice: "Jarvis, read only on this PC" and
"Jarvis, read on the internet too"). The key is kept in Windows Credential
Manager as `JARVIS:SPEECH_KEY`, read from there and never written to a file
or logged. To store it, run this file: `python jarvis_online.py`.

The service takes 20 requests a minute, so no more than 15 are sent; after a
refusal or a slow answer nothing is sent for a minute.
"""

from __future__ import annotations

import ctypes
import getpass
import http.client
import io
import json
import logging
import math
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from collections import deque
from ctypes import wintypes
from pathlib import Path

import numpy as np

import jarvis_answers

log = logging.getLogger("jarvis")
RATE = 16_000
KEY = "JARVIS:SPEECH_KEY"
URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MODEL = "whisper-large-v3-turbo"
HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "JARVIS"
WAIT_S = 2.5  # longer than this, and the PC's own reading is used
REST_S = 60.0  # after a refusal or a slow answer
NO_KEY_S = 3600.0  # after the key itself was refused
A_MINUTE = 15  # requests, of the 20 the service takes
KEY_S = 30.0  # how often the key is looked for when there is none

_ON = re.compile(
    r"^(?:please\s+)?(?:read|listen|hear)\s+(?:(?:it|me|speech)\s+)?(?:on|over|with)\s+the\s+internet"
    r"(?:\s+(?:too|as\s+well|also|again))?\W*$|^(?:please\s+)?use\s+the\s+internet\s+(?:reader|for\s+(?:my\s+)?speech)\W*$",
    re.IGNORECASE,
)
_OFF = re.compile(
    r"^(?:please\s+)?(?:read|listen|hear)\s+(?:(?:it|me|speech)\s+)?only\s+on\s+(?:this|the|my)\s+(?:pc|computer|laptop)\W*$|"
    r"^(?:please\s+)?(?:do\s+not|don'?t|stop)\s+us(?:e|ing)\s+the\s+internet\s+(?:reader|for\s+(?:my\s+)?speech)\W*$",
    re.IGNORECASE,
)


def asked(text: str) -> bool | None:
    """True: read on the internet too; False: only on this PC; None: another request."""
    text = text.strip()
    return True if _ON.match(text) else False if _OFF.match(text) else None


def wav(pcm16: np.ndarray) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.asarray(pcm16, np.int16).tobytes())
    return out.getvalue()


def form(fields: list[tuple[str, str]], sound: bytes) -> tuple[bytes, str]:
    """The request's body and its content type."""
    boundary = uuid.uuid4().hex
    body = io.BytesIO()
    for name, value in fields:
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    body.write(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode()
    )
    body.write(sound)
    body.write(f"\r\n--{boundary}--\r\n".encode())
    return body.getvalue(), f"multipart/form-data; boundary={boundary}"


def made_of(reply: dict) -> tuple[str, float] | None:
    """What the service heard, and how sure it is (0 to 1); None when it is
    not English: the PC's own readers know what to do with that."""
    text = " ".join(str(reply.get("text", "")).split())
    language = str(reply.get("language") or "").lower()
    if language and language not in ("english", "en") or not text.isascii():
        return None
    parts = [s for s in reply.get("segments") or [] if isinstance(s, dict)]
    if parts and all(float(s.get("no_speech_prob") or 0.0) > 0.6 for s in parts):
        return "", 0.0
    sure = [float(s["avg_logprob"]) for s in parts if s.get("avg_logprob") is not None]
    return text, math.exp(min(0.0, sum(sure) / len(sure))) if sure else 0.0


class Refused(Exception):
    """The service said no: `status` is its HTTP answer."""

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


class Second:
    """One sentence on its way to the service."""

    def __init__(self):
        self.began = time.monotonic()
        self.done = threading.Event()
        self.heard: tuple[str, float] | None = None
        self.took = 0.0


class Online:
    def __init__(self, file: Path | None = None, key=None):
        self.file = file
        self.key = key or (lambda: jarvis_answers.key(KEY))
        self.secret, self.looked = "", float("-inf")
        self.rest_until = 0.0
        self.sent: deque[float] = deque(maxlen=A_MINUTE)
        self.lines: queue.LifoQueue = queue.LifoQueue()  # connections that are open still
        self.hint = ""  # names it should know, as the PC's own reader is told

    def settings(self) -> dict:
        try:
            told = json.loads((self.file or HOME / "internet.json").read_text(encoding="utf-8"))
            return told if isinstance(told, dict) else {}
        except (OSError, ValueError):
            return {}

    def switch(self, on: bool) -> str:
        """By voice. What JARVIS says about it."""
        told = self.settings()
        told["off"] = not on
        file = self.file or HOME / "internet.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(told), encoding="utf-8")
        if not on:
            return "I read what you say only on this PC now"
        if not self.have_key(now=True):
            return "There is no key for the internet reader yet. Run Speech key in the JARVIS folder first"
        self.rest_until = 0.0
        return "I read what you say on the internet too now"

    def have_key(self, now: bool = False) -> bool:
        if not self.secret and (now or time.monotonic() - self.looked >= KEY_S):
            self.looked = time.monotonic()
            try:
                self.secret = self.key() or ""
            except Exception:
                self.secret = ""
        return bool(self.secret)

    def ready(self) -> bool:
        """A key is there, it is not switched off, and it is not resting."""
        now = time.monotonic()
        if now < self.rest_until or not self.have_key() or self.settings().get("off"):
            return False
        return len(self.sent) < A_MINUTE or now - self.sent[0] >= 60.0

    def post(self, url: str, body: bytes, headers: dict, timeout: float) -> tuple[int, bytes]:
        """One request; a connection that is open still is used again, which saves a third of the time."""
        at = urllib.parse.urlsplit(url)
        if at.scheme != "https" or urllib.request.getproxies().get("https"):  # through the PC's proxy, or a test
            req = urllib.request.Request(url, data=body, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.status, r.read()
            except urllib.error.HTTPError as exc:
                return exc.code, b""
        for last in (False, True):
            try:
                line, kept = self.lines.get_nowait(), True
            except queue.Empty:
                line, kept = http.client.HTTPSConnection(at.netloc, timeout=timeout), False
            try:
                line.request("POST", at.path or "/", body, headers)
                reply = line.getresponse()
                data = reply.read()
            except (ConnectionError, http.client.HTTPException):
                line.close()
                if kept and not last:
                    continue  # the service had closed it meanwhile: once more, on a new one
                raise
            except BaseException:
                line.close()
                raise
            self.lines.put(line)
            return reply.status, data
        raise ConnectionError("no connection")

    def read(self, pcm16: np.ndarray, timeout: float = WAIT_S) -> tuple[str, float] | None:
        """What the service hears in it; None when that is not English. Raises when it does not answer."""
        told = self.settings()
        fields = [("model", str(told.get("model") or MODEL)), ("response_format", "verbose_json"), ("temperature", "0")]
        if self.hint:
            fields.append(("prompt", self.hint))
        body, kind = form(fields, wav(pcm16))
        headers = {"Content-Type": kind, "Authorization": f"Bearer {self.secret}", "User-Agent": "jarvis-listener"}
        self.sent.append(time.monotonic())
        status, data = self.post(str(told.get("url") or URL), body, headers, timeout)
        if status != 200:
            raise Refused(status)
        return made_of(json.loads(data.decode("utf-8", errors="replace")))

    def failed(self, exc: Exception) -> None:
        status = getattr(exc, "status", 0)
        if status in (401, 403):
            self.secret, self.looked = "", time.monotonic()  # perhaps a new key is stored meanwhile
            self.rest_until = time.monotonic() + NO_KEY_S
            log.warning("the internet reader refused the key (HTTP %d): nothing is sent for an hour", status)
            return
        self.rest_until = time.monotonic() + REST_S
        why = f"HTTP {status}" if status else type(exc).__name__
        log.info("the internet reader did not answer (%s): this PC reads alone for a minute", why)

    def begin(self, pcm16: np.ndarray) -> Second | None:
        """Send it, beside the PC's own reading. None: nothing is sent."""
        if pcm16 is None or len(pcm16) < RATE // 4 or not self.ready():
            return None
        second = Second()

        def work() -> None:
            try:
                second.heard = self.read(pcm16)
            except Exception as exc:
                self.failed(exc)
            second.took = time.monotonic() - second.began
            second.done.set()

        threading.Thread(target=work, daemon=True).start()
        return second

    def better(self, second: Second, text: str, sure: float, enough: float, unclear: bool = False) -> tuple[str, float]:
        """The reading that counts. The PC's own, `text` and how `sure` it is
        of it, when that is `enough`: the internet's is then not waited for.
        `unclear`: the PC wrote one sentence over and over."""
        if text and sure >= enough and not unclear:
            return text, sure
        second.done.wait(max(0.0, second.began + WAIT_S + 0.2 - time.monotonic()))
        if second.heard and second.heard[0] and (unclear or second.heard[1] > sure):
            log.info("the internet read it (%.1f s, %.2f sure; this PC %.2f)", second.took, second.heard[1], sure)
            return second.heard
        return text, sure

    def instead(self, second: Second) -> tuple[str, float] | None:
        """The PC's own reader did not answer: the internet's reading, when there is one."""
        second.done.wait(max(0.0, second.began + WAIT_S + 0.2 - time.monotonic()))
        if second.heard:
            log.info("the internet read it (%.1f s): this PC's reader did not answer", second.took)
        return second.heard


def store(secret: str, target: str = KEY) -> bool:
    """The key into Windows Credential Manager, for this user."""
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    blob = secret.encode("utf-8")
    kept = jarvis_answers._Credential()
    kept.Type, kept.Persist = 1, 2  # a generic credential, kept on this PC
    kept.TargetName, kept.UserName = target, "jarvis"
    kept.CredentialBlobSize = len(blob)
    kept.CredentialBlob = ctypes.cast(ctypes.create_string_buffer(blob, len(blob)), ctypes.POINTER(ctypes.c_ubyte))
    advapi.CredWriteW.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    advapi.CredWriteW.restype = wintypes.BOOL
    return bool(advapi.CredWriteW(ctypes.byref(kept), 0))


def main() -> int:
    """Ask for the key, store it, and try it once with a second of silence."""
    print("JARVIS: the key for the internet speech reader")
    print("Make a free key at https://console.groq.com/keys and paste it here (it is not shown), then press Enter.")
    secret = getpass.getpass("Key: ").strip()
    if not secret:
        print("No key was given. Nothing was changed.")
        return 1
    if not secret.isprintable() or " " in secret:
        print("That does not look like a key. Nothing was changed.")
        return 1
    online = Online(key=lambda: secret)
    online.have_key(now=True)
    began = time.monotonic()
    try:
        online.read(np.zeros(RATE, np.int16), timeout=20.0)
    except Refused as exc:
        told = "The service refused this key" if exc.status in (401, 403) else f"The service answered HTTP {exc.status}"
        print(f"{told}. Nothing was changed.")
        return 1
    except Exception as exc:
        print(f"The service did not answer ({type(exc).__name__}). Is the internet there? Nothing was changed.")
        return 1
    if not store(secret):
        print("Windows did not keep the key. Nothing was changed.")
        return 1
    print(f"The key works (the service answered in {time.monotonic() - began:.1f} s) and is kept in Windows")
    print("Credential Manager. JARVIS uses it within half a minute; there is nothing to restart.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
