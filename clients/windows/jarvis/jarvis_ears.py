"""JARVIS: a spoken wake word for the Windows app, on this PC only.

Listens on the default microphone and cuts it into stretches of speech by
loudness. Each stretch goes to the local Whisper server (127.0.0.1:8178,
`whisper-server --inference-path /v1/audio/transcriptions`). Speech that
starts with "Jarvis" or "Hey Jarvis" becomes a task for the running app,
sent through the brain's local control channel (~/.freefall/control-<port>.json,
op run_task). "Jarvis" alone waits a few seconds for the task; "Jarvis, stop"
stops the running task. Everything else is dropped at once: it is never
stored, logged or sent anywhere.

A small sign at the top middle of the screen, under a laptop's camera, shows
that it listens: bars that move with the microphone, then Listening,
Understanding, and what it understood. It never takes focus or clicks, is left
out of screen captures, and hides while a full-screen app runs and there is
nothing to say.

What is said stays on this PC: audio goes only to the loopback Whisper server,
the task only to the loopback brain. One exception: the name of a video to play
goes to YouTube's search, as if typed there (jarvis_videos.py). The control
token is read per request and never logged.

    pythonw jarvis_ears.py                 # listen (started at sign-in)
    python jarvis_ears.py --wav file.wav   # run a recording through it, send nothing
    python jarvis_ears.py --show-sign      # show each state of the sign, then quit
"""

from __future__ import annotations

import argparse
import ctypes
import functools
import io
import json
import logging
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import wave
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import jarvis_answers
import jarvis_controls
import jarvis_diary
import jarvis_files
import jarvis_habits
import jarvis_links
import jarvis_morning
import jarvis_name
import jarvis_notices
import jarvis_online
import jarvis_people
import jarvis_phone
import jarvis_quiet
import jarvis_resolve
import jarvis_speaker
import jarvis_telugu
import jarvis_videos
import jarvis_voice
import jarvis_windows
import numpy as np

RATE = 16_000  # what Whisper takes
BLOCK_S = 0.03  # 30 ms analysis blocks
PREROLL_BLOCKS = 10  # 300 ms kept from before the speech started
START_BLOCKS = 3  # 90 ms loud in a row starts a stretch
END_BLOCKS = 37  # 1.1 s quiet ends it: people stop to think mid-sentence
EARLY_BLOCKS = 10  # 0.3 s quiet: what was said so far is read, so that the answer is there at the end
READY_BLOCKS, OPEN_BLOCKS = 24, 54  # 0.7 s when it reads like a whole request, 1.6 s when its end is missing
QUICK_S, LATER_BLOCKS = (
    0.9,
    16,
)  # a speech server slower than this reads at 0.5 s: what goes on keeps it busy for nothing
MIN_S, MAX_S = 0.4, 15.0
NAME_S, AFTER_S = 1.6, 0.7  # so much before and after the name's end is read, to make sure that it was the name
BEFORE_S = 1.2  # kept from before the name was heard: the name itself
WAITS_S = MAX_S + 10.0  # the longest a song or a video waits for one request
FOLLOW_S = 8.0  # after "Jarvis" alone, the next speech in this time is the task

WHISPER_URL = "http://127.0.0.1:8178/v1/audio/transcriptions"
READER = "whisper-server.exe"  # the speech server's program
FULL_WINDOW = 800  # what the speech server works through when it is not told: 16 s of sound (its -ac)
SPARE_FRAMES = 150  # 3 s more than was said (50 frames a second): with less, Whisper says a sentence over and over
FAST_PORT = 8179  # a second speech server, on the graphics chip (see Fast)
FAST_URL = f"http://127.0.0.1:{FAST_PORT}/v1/audio/transcriptions"
FAST_S = 6.0  # it answers in a second; after this long the processor's server reads the sentence
WARM_S = 300.0  # its first answer after a start: over a minute
BRAIN_PORT = int(os.environ.get("JARVIS_BRAIN_PORT", "8765"))
CONTROL_FILE = Path.home() / ".freefall" / f"control-{BRAIN_PORT}.json"
HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "JARVIS"
LOG_FILE = HOME / "jarvis.log"
NAMES_FILE = HOME / "names.json"  # the user's own names (see jarvis_links.py)
MUTED_FILE = HOME / "muted.json"  # programs that are muted while the user speaks
SPEECH_FILE = HOME / "speech.json"  # the speech server on the graphics chip, when this PC has one
SCREEN_FILE = HOME / "screen.txt"  # the screen everything opens on, when the user chose one
GUARD_PORT = 48179  # one listener per user session

_NAME = r"(?:jarvis|jarvice|jarvas|jarves|jervis|javis|jarvi|jarvish|jarwis|jarbis|garvis|zarvis|charvis|jar[vwbmn]i?[sz]\w{0,2})"
WAKE = re.compile(
    rf"^\W*(?:(?:hey|hi|hay|hello|hallo|okay|ok|oh|a)\W+)?{_NAME}\b[\s,.!?:;'\"-]*(.*)$", re.IGNORECASE | re.DOTALL
)
NAMED = re.compile(rf"\b{_NAME}\b", re.IGNORECASE)  # the name after the words of a song or a video
# Nearly the name ("Jair Visu", "Darviso"): the Telugu recogniser decides.
PERHAPS = re.compile(r"^\W*(?:(?:hey|hi|hello|ok|okay)\W+)?(?:j|ch|z|dar|gar)\w+", re.IGNORECASE)
STOP = re.compile(r"^\W*(?:stop|stop it|cancel|halt|that'?s enough)\W*$", re.IGNORECASE)
# A task that stops here is not finished ("open Notepad and type"): wait for the rest.
UNFINISHED = re.compile(
    r"\b(?:and|then|type|write|search for|look for|named|to|the|it says)$"
    r"|^keep(?:\s+\w+){1,3}$|^(?:move|put|shift|place)\s+(?:this|it)$|^(?:open|close|search|go)$",
    re.IGNORECASE,
)
# An English request begins with one of these; a Telugu one has its verb last.
ENGLISH = re.compile(
    r"^(?:please|can|could|open|close|quit|exit|keep|put|move|snap|maximi[sz]e|minimi[sz]e|make|scroll|stop|go|search|find"
    r"|show|play|pause|type|write|press|click|take|send|read|tell|what|which|who|how|when|where|why|is|are|do|turn|skip"
    r"|start|begin|remind|set|note|remember|forget|wake|good|save|delete|cancel|clear|my|increase|decrease|mute|weather"
    r"|subtitles?|speed)\b",
    re.IGNORECASE,
)
SURE = 0.8  # how sure Whisper is of plainly spoken English; Telugu read as English is mostly under it
# "open Notepad and type hello": two commands the brain runs without a model.
OPEN_TYPE = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)*open\s+(?:the\s+|my\s+)?([\w .'&+-]{1,40}?)(?:\s+app)?,?\s+and\s+(?:then\s+)?"
    r"(?:type|write)(?:\s+in\s+it|\s+there)?[\s,:]+(.+?)(?:\s+(?:in|into|on)\s+(?:it|there))?$",
    re.IGNORECASE | re.DOTALL,
)
OPEN_ONE = re.compile(
    r"^(?:please\s+)?open\s+(?:the\s+|my\s+)?(?!.*\b(?:and|then)\b)(\w[\w .'&+-]{0,39})$", re.IGNORECASE
)
# Words to compose, or more steps after them: a task for the model.
COMPOSE = re.compile(
    r"^(?:a|an|the|my|some|this|that|something|anything|about|it|what|whatever)\b"
    r"|\b(?:and|then)\s+(?:then\s+)?(?:press|hit|save|click|close|send|open|search|go|delete|select|copy|make|print)\b",
    re.IGNORECASE,
)
# When the video was not found by its name: the page is open by then, and the
# model only has to pick one on it.
PLAY = (
    "On the YouTube page in the browser window in front, click one video{about} so that it plays: not an "
    "advertisement, not a Short, not a channel. The page is open already: do not open any address."
)
ON_CHANNEL_S = 600.0  # this long after the user's channel was opened, "play a video" is one of its videos
# What Whisper writes for noise or silence; never a task.
NOISE = re.compile(
    r"^\W*(?:\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|\w|thank you\W*|thanks for watching\W*|you|bye\W*|okay\W*|)\W*$",
    re.IGNORECASE,
)


# Whisper's hint (start-voice.ps1), written out for a sound it could not make out.
HINT = re.compile(r"^\W*(?:is a computer assistant|names?\W+jarvis)\b", re.IGNORECASE)
_UPPER = re.compile(r"^(?:upper|oh pen|often)[,.]?\s+(?=\w)", re.IGNORECASE)  # "open" at times
_AGAIN = re.compile(
    r"^(?:\w+\W+){0,2}(?:hey\s+)?jarvis\b[\s,.!?]+(?=\w)|[\s,.]+jarvis$", re.IGNORECASE
)  # the name twice
_START_MENU = re.compile(
    r"^(?:in|from|go\s+to|open)\s+(?:the\s+)?start\s+menu[\s,.]+(?:and\s+)?(?=open\b)", re.IGNORECASE
)
# A request about screens or sides that the model gets: it is told what is where.
PLACES = re.compile(r"\b(?:screens?|monitors?|displays?|side|left|right|laptop|hp)\b", re.IGNORECASE)
REPEAT = re.compile(
    r"^(?:do\s+(?:it|that|the\s+same)\s+again|(?:once\s+)?again|repeat(?:\s+(?:it|that))?|one\s+more\s+time)$",
    re.IGNORECASE,
)
APP_S = 30.0  # the app needs this long at most to open
ANSWER_S = 60.0  # JARVIS asked something: "Jarvis, the second one" in this time is the answer
NEARLY = 0.1  # this sure of the name, the words of the sentence decide; below it nobody reads them
PAIR_S = 600.0  # "keep the browser right side", then "open VS Code in left side": next to it
LEARN_S = 40.0  # while JARVIS learns the user's voice: so long without a sentence ends it
VOICE_S = 1.0  # whose voice it is, is waited for this long: a busy PC does not hold a request up
# What the user dictates, sentence by sentence, into the window in front.
TYPING = re.compile(
    r"^(?:(?:start|begin)\s+)?(?:voice\s+)?(?:typing|dictation|writing)(?:\s+(?:in\s+)?(?P<a>telugu|english))?$"
    r"|^(?:type|write)\s+(?:down\s+)?(?:what(?:ever)?|everything|all)\s+(?:that\s+)?i(?:\s+am|'m)?\s+(?:say|saying|tell|telling|speak|speaking)(?:\s+in\s+(?P<b>telugu|english))?$"
    r"|^type\s+in\s+(?P<c>telugu|english)$",
    re.IGNORECASE,
)
NO_TYPING = re.compile(
    r"^\W*(?:jarvis\W+)?(?:stop|finish|end|close)\s+(?:the\s+)?(?:typing|writing|dictation|voice\s+typing)\W*$", re.I
)
NEW_LINE = re.compile(r"^\W*(?:(?:go\s+to\s+(?:the\s+)?)?(?:new|next)\s+line|press\s+enter|enter)\W*$", re.IGNORECASE)
UNDO = re.compile(r"^\W*(?:delete\s+(?:that|it|this)|undo(?:\s+(?:that|it))?|scratch\s+that)\W*$", re.IGNORECASE)
TYPING_S = 90.0  # so long without a word ends it
# How often a reminder is told, and the seconds between.
RINGS = {"reminder": (2, 25.0), "timer": (3, 8.0), "alarm": (30, 10.0)}
NO_CREDIT = re.compile(r"credit|billing|quota|insufficient[_ ]funds", re.IGNORECASE)
NO_KEY = re.compile(r"invalid[_ ](?:api|x-api)[-_ ]key|authentication|no api key", re.IGNORECASE)
# As Whisper writes it: "left said open VS Code", "go back to my channel", "keep DaVinci Resolve HP".
_SAID = re.compile(r"\b(left|right)\s+(?:said|sight|site|sites|slide)\b", re.IGNORECASE)
_RIGHT = re.compile(r"\b(?:bright|wright|write)\s+(?=side\b)", re.IGNORECASE)
_FULL = re.compile(r"\b(?:full\s+(?:spirit|skin|street|scream)|(?:cool|fool|pull)\s+screen)\b", re.IGNORECASE)
_CLOSE = re.compile(r"^(?:clothes|cloths|blows|goes)\s+(?!to\b)(?=\w)", re.IGNORECASE)
_BROWSER = re.compile(r"\b(?:bowser|brouser|browzer)\b", re.IGNORECASE)
_GO_BACK = re.compile(r"^go\s+back\s+to\s+(?=\w)", re.IGNORECASE)
_NO_IN = re.compile(
    r"^((?:keep|put|move|open|drag)\s+\S.*?\w)(?<!\bin)(?<!\bon)(?<!\bto)(?<!\bthe)(?<!\bmy)\s+(hp|laptop)$", re.I
)
_VERB = re.compile(r"^(open|close|maximi[sz]e|minimi[sz]e|play|search)(?:e?d)?\s*[,.]?\s+", re.IGNORECASE)


def as_command(cmd: str) -> str:
    """ "opened the browser", "Close, WhatsApp": how Whisper writes a command at times."""
    cmd = _VERB.sub(r"\1 ", _UPPER.sub("open ", _START_MENU.sub("", _AGAIN.sub("", cmd))))
    cmd = _BROWSER.sub("browser", _CLOSE.sub("close ", cmd))
    cmd = _FULL.sub("full screen", _RIGHT.sub("right ", cmd))
    return _NO_IN.sub(r"\1 in \2", _GO_BACK.sub("go to ", _SAID.sub(r"\1 side", cmd)))


def ours(cmd: str) -> bool:
    """A whole English request that JARVIS does itself: about the user's
    voice, the phone, a message, the notifications, an edit in Resolve."""
    cmd = cmd.strip().strip(" .,!?;:")
    if not cmd:
        return False
    if jarvis_speaker.asked(cmd) or jarvis_online.asked(cmd) is not None or jarvis_phone.asked(cmd):
        return True
    if jarvis_notices.wants(cmd) or jarvis_people.wanted(cmd):
        return True
    edit = jarvis_resolve.asked(cmd)
    return bool(edit and not edit.bare) or len(jarvis_resolve.chain(cmd) or []) > 1


def in_english(cmd: str) -> bool:
    """A command word at its start, or a whole request JARVIS knows: plain
    English, and a request of its own, not an answer to what was asked back."""
    return bool(ENGLISH.match(cmd) or ours(cmd))


def looped(text: str) -> bool:
    """Whisper went round in circles: one sentence three times or more. It
    does that on unclear sound, and the sentence may never have been said."""
    said = [" ".join(re.findall(r"\w+", s.lower())) for s in re.split(r"[.!?\n]+", text)]
    return any(said.count(s) >= 3 for s in said if s)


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
        self.past: deque[np.ndarray] = deque(maxlen=round(BEFORE_S / block_s))
        self.buf: list[np.ndarray] = []
        self.loud_run = 0
        self.quiet_run = 0
        self.active = False
        self.end = END_BLOCKS  # so many quiet blocks end the stretch
        self.level = -90.0  # dBFS of the last block

    def feed(self, x: np.ndarray) -> np.ndarray | None:
        """One block in; a finished stretch (int16, the input's rate) or None."""
        level = float(np.sqrt(np.mean((x.astype(np.float32) / 32768.0) ** 2))) + 1e-9
        db = self.level = float(20.0 * np.log10(level))
        loud = db > max(self.floor + 15.0, -48.0)
        self.past.append(x)
        if not self.active:
            if loud:
                self.loud_run += 1
            else:
                self.loud_run = 0
                self.floor = min(-30.0, 0.97 * self.floor + 0.03 * db)
            self.pre.append(x)
            if self.loud_run >= START_BLOCKS:
                self.active, self.quiet_run, self.loud_run, self.end = True, 0, 0, END_BLOCKS
                self.buf = list(self.pre)
                self.pre.clear()
            return None
        self.buf.append(x)
        self.quiet_run = 0 if loud else self.quiet_run + 1
        length = len(self.buf) * self.block_s
        if self.quiet_run < self.end and length < MAX_S:
            return None
        out = np.concatenate(self.buf)
        self.buf, self.active = [], False
        if length - self.quiet_run * self.block_s < MIN_S:
            return None
        return out

    def restart(self) -> None:
        """The name was just heard: the stretch begins right before it, however
        long a song or a video has been playing."""
        self.buf, self.active, self.quiet_run, self.loud_run = list(self.past), True, 0, 0
        self.end = END_BLOCKS
        self.pre.clear()


def to_16k(x: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE:
        return x.astype(np.int16)
    n = int(round(len(x) * RATE / rate))
    t = np.linspace(0.0, len(x) - 1, n)
    return np.interp(t, np.arange(len(x)), x.astype(np.float32)).astype(np.int16)


def without_quiet_end(pcm16: np.ndarray, keep: float = 0.3) -> np.ndarray:
    """Without most of the silence that ended the stretch: less to work through."""
    block = int(RATE * BLOCK_S)
    n = len(pcm16) // block
    if n < 2:
        return pcm16
    loud = np.abs(pcm16[: n * block].astype(np.int32)).reshape(n, block).max(axis=1)
    last = np.flatnonzero(loud > max(200, loud.max() // 20))
    return pcm16[: (last[-1] + 1) * block + int(keep * RATE)] if len(last) else pcm16


def window(samples: int) -> int:
    """How much sound the speech server has to work through for so many
    samples at 16 kHz: what was said and a little more, not its whole 16 s.
    A short command is read in a third of the time. 0: the whole window."""
    frames = -(-samples * 50 // RATE) + SPARE_FRAMES
    return frames if frames < FULL_WINDOW else 0


def read(url: str, pcm16: np.ndarray, timeout: float, frames: int = 0) -> tuple[str, float]:
    """What the speech server at `url` hears, and how sure it is (0 to 1).
    `frames`: how much of its window it works through; 0 for all of it."""
    wav = io.BytesIO()
    with wave.open(wav, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm16.tobytes())
    boundary = uuid.uuid4().hex
    body = io.BytesIO()
    # verbose_json for how sure it is; guessing the language as well would double the time.
    fields = [
        ("model", "whisper-1"),
        ("response_format", "verbose_json"),
        ("no_language_probabilities", "true"),
    ]
    if frames:
        fields.append(("audio_ctx", str(frames)))
    for name, value in fields:
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    body.write(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode()
    )
    body.write(wav.getvalue())
    body.write(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        url, data=body.getvalue(), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}
    )
    with _no_proxy.open(req, timeout=timeout) as r:
        heard = json.loads(r.read().decode("utf-8", errors="replace"))
    sure = [float(w["probability"]) for s in heard.get("segments") or [] for w in s.get("words") or []]
    text = " ".join(str(heard.get("text", "")).split())
    return text, sum(sure) / len(sure) if sure else 0.0


class Fast:
    """A second speech server, on the PC's graphics chip: a sentence in about a
    second, however busy the processor is. `speech.json` names it:
    {"program": ...whisper-server.exe, "model": ...bin, "hint": names it should
    know}. Without the file nothing here does anything.

    It is started here, hidden, and asked only once it has answered: its first
    answer after a start can take over a minute. When it is slow or gone, the
    processor's server reads the sentence and this one is made ready again."""

    def __init__(self, file: Path | None = None):
        self.file = file
        self.ready = False
        self.process: subprocess.Popen | None = None

    def settings(self) -> dict | None:
        try:
            told = json.loads((self.file or SPEECH_FILE).read_text(encoding="utf-8"))
            if Path(told["program"]).is_file() and Path(told["model"]).is_file():
                return told
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    @staticmethod
    def answers() -> bool:
        """Something listens on its port."""
        try:
            socket.create_connection(("127.0.0.1", FAST_PORT), 0.5).close()
            return True
        except OSError:
            return False

    def start(self, told: dict) -> None:
        program = Path(told["program"])
        args = [str(program), "--host", "127.0.0.1", "--port", str(FAST_PORT)]
        args += ["--inference-path", "/v1/audio/transcriptions", "-l", "en", "-t", "4", "-ac", str(FULL_WINDOW)]
        args += ["-m", str(told["model"])]
        if told.get("hint"):
            args += ["--prompt", str(told["hint"]), "--carry-initial-prompt"]
        nothing = subprocess.DEVNULL
        self.process = subprocess.Popen(  # 0x08000000: no window
            args, cwd=program.parent, stdin=nothing, stdout=nothing, stderr=nothing, creationflags=0x08000000
        )
        log.info("the speech reader on the graphics chip is started")

    def end(self, told: dict) -> None:
        """It does not answer: this program, by its own path, is ended."""
        try:
            import psutil

            for p in psutil.process_iter(["exe"]):
                if p.info.get("exe") and Path(p.info["exe"]) == Path(told["program"]):
                    p.kill()
        except Exception as exc:
            log.info("the speech reader on the graphics chip was not ended (%s)", type(exc).__name__)
        self.process = None

    def make_ready(self) -> bool:
        """One round: started when it is not there, and asked once."""
        told = self.settings()
        if told is None or self.ready:
            return self.ready
        if not self.answers():
            if self.process is None or self.process.poll() is not None:
                self.start(told)
            end = time.monotonic() + 60.0
            while not self.answers() and time.monotonic() < end:
                time.sleep(0.5)
        faster_reader()
        try:
            read(FAST_URL, np.zeros(RATE, np.int16), WARM_S)
        except Exception as exc:
            log.info("the speech reader on the graphics chip does not answer (%s)", type(exc).__name__)
            self.end(told)
            return False
        self.ready = True
        log.info("the graphics chip reads what is said")
        return True

    def keep(self, every: float = 20.0) -> None:
        """For as long as the listener runs."""
        while True:
            try:
                self.make_ready()
            except Exception as exc:
                log.info("the speech reader on the graphics chip: %s", type(exc).__name__)
            time.sleep(every)

    def failed(self, exc: Exception) -> None:
        self.ready = False
        log.warning("the graphics chip did not read it (%s): the processor does", type(exc).__name__)


fast = Fast()
online = jarvis_online.Online()  # a second reading on the internet, when the user stored a key for it
_reads = threading.local()  # .mine: the sentence this thread reads is for JARVIS


def transcribe(pcm16: np.ndarray, timeout: float = 30.0) -> tuple[str, float]:
    """What Whisper's English model hears, and how sure it is (0 to 1). A
    sentence that is for JARVIS is read on the internet as well when the user
    stored a key for that (jarvis_online.py): the surer reading counts, and a
    sentence this PC is sure of does not wait for the other."""
    second = online.begin(pcm16) if getattr(_reads, "mine", False) else None
    try:
        text, sure = on_this_pc(pcm16, timeout)
    except Exception:
        heard = online.instead(second) if second else None
        if heard is None:
            raise
        return heard
    return online.better(second, text, sure, SURE, looped(text)) if second else (text, sure)


def on_this_pc(pcm16: np.ndarray, timeout: float = 30.0) -> tuple[str, float]:
    """The reading of this PC's own speech servers."""
    if fast.ready:
        try:
            return read(FAST_URL, pcm16, min(timeout, FAST_S))
        except Exception as exc:
            fast.failed(exc)
    frames = window(len(pcm16))
    text, sure = read(WHISPER_URL, pcm16, timeout, frames)
    if frames and looped(text):  # the short window did that: once more with all of it
        text, sure = read(WHISPER_URL, pcm16, timeout)
    return text, sure


class Sentence:
    """What was said. Each recogniser reads it once, whoever asks first."""

    def __init__(self, pcm16: np.ndarray, recogniser, mine: bool = False):
        self.pcm16, self.recogniser = pcm16, recogniser
        self.mine = mine  # it is for JARVIS: the name was read in it, or he waits for it
        self.one, self.two, self.three = threading.Lock(), threading.Lock(), threading.Lock()
        self.heard: tuple[str, float] | None = None
        self.who: tuple[bool, float] | None = None
        self.compared: threading.Event | None = None
        self.heard_telugu: str | None = None
        self.took = 0.0  # seconds

    def english(self) -> tuple[str, float]:
        with self.one:
            if self.heard is None:
                began = time.monotonic()
                _reads.mine = self.mine
                try:
                    self.heard = transcribe(self.pcm16)
                finally:
                    _reads.mine = False
                self.took = time.monotonic() - began
            return self.heard

    def telugu(self) -> str:
        with self.two:
            if self.heard_telugu is None:
                self.heard_telugu = self.recogniser.hear(self.pcm16)
            return self.heard_telugu

    def his(self, me, wait: float | None = None) -> tuple[bool, float] | None:
        """Is it the user's own voice, and how like it (jarvis_speaker.py)?
        Compared beside everything else, once; None: not known after `wait` seconds."""
        with self.three:
            if self.compared is None:
                self.compared = done = threading.Event()

                def compare() -> None:
                    try:
                        self.who = me.mine(self.pcm16)
                    finally:
                        done.set()

                threading.Thread(target=compare, daemon=True).start()
        self.compared.wait(wait)
        return self.who


class Ahead:
    """A sentence that is read while the user may be finished with it.
    `end`: so many quiet blocks end it, once its words are known."""

    def __init__(self, sentence: Sentence):
        self.sentence, self.end = sentence, 0


class Call:
    """Something sounded like the name. `sure`: it was read as the name as
    well, so the sign shows it and the sound waits. `read`: the whole sentence
    is being read. `over`: it is dealt with."""

    def __init__(self, sure: bool = False):
        self.sure, self.read, self.over = sure, False, False


def named(piece: Callable[[float], np.ndarray], telugu, call: Call) -> bool:
    """Was it the name that was said? `piece(s)`: the sound around it, until
    `s` seconds after it. Both recognisers read it at once, and once more with
    the next word, which helps them over a song. One yes is enough. Once the
    whole sentence is read, that one decides: no more work here."""
    for after in (0.0, AFTER_S):
        pcm16 = piece(after)
        if call.read:
            return False
        try:
            if NAMED.search(transcribe(pcm16, timeout=15.0)[0]):
                return True
        except Exception as exc:
            log.warning("speech server unreachable (%s)", type(exc).__name__)
        if call.read:
            return False
        if jarvis_telugu.after_name(jarvis_telugu.from_name(telugu.hear(pcm16))) is not None:
            return True
    return False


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


def app_link() -> Path | None:
    """The app's entry in the Start menu."""
    menus = (Path(os.environ[v]) for v in ("ProgramData", "APPDATA") if os.environ.get(v))
    links = [m / "Microsoft/Windows/Start Menu/Programs/JARVIS.lnk" for m in menus]
    return next((x for x in links if x.is_file()), None)


def start(text: str, wake: bool = True) -> dict:
    """Start a task, and the app first when it is closed (not without `wake`)."""
    try:
        return _start(text)
    except (FileNotFoundError, ConnectionRefusedError):
        link = app_link() if wake else None
        if link is None:
            raise
    log.info("the app was closed: opening it")
    os.startfile(link)
    end = time.monotonic() + APP_S
    while True:
        time.sleep(0.5)
        try:
            reply = _start(text)
            if not reply.get("offline") or time.monotonic() > end:
                return reply
        except (OSError, ValueError):
            if time.monotonic() > end:
                raise


def _start(text: str) -> dict:
    """One that still runs is stopped: the user asked for something new."""
    reply = control("run_task", text=text)
    if "busy" in str(reply.get("error", "")):
        log.info("the earlier task is stopped for this one")
        control("stop")
        reply = control("run_task", text=text)
    return reply


def foreground() -> int:
    """The window input goes to; 0 for none."""
    get = ctypes.windll.user32.GetForegroundWindow
    get.restype = ctypes.c_void_p
    return get() or 0


def in_front() -> tuple[int, str]:
    """The window input goes to: its handle, and its title and program."""
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    hwnd = foreground()
    title = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(ctypes.c_void_p(hwnd), title, 256)
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    program, size = ctypes.create_unicode_buffer(512), ctypes.c_ulong(512)
    process = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if process:
        kernel32.QueryFullProcessImageNameW(ctypes.c_void_p(process), 0, program, ctypes.byref(size))
        kernel32.CloseHandle(ctypes.c_void_p(process))
    return hwnd, f"{title.value} {Path(program.value).stem}".lower()


def wait_in_front(app: str, go_on, timeout: float = 8.0, steady: float = 0.8) -> bool:
    """Until a window of `app` has stayed in front for `steady` seconds."""
    name, end = app.lower(), time.monotonic() + timeout
    seen, since = 0, time.monotonic()
    while time.monotonic() < end and go_on():
        hwnd, what = in_front()
        if hwnd != seen or name not in what:
            seen, since = hwnd, time.monotonic()
        elif time.monotonic() - since >= steady:
            return True
        time.sleep(0.1)
    return False


def finished(reply: dict, go_on, timeout: float = 20.0) -> bool:
    """Until the task in a run_task `reply` ends; True when it was done."""
    task = reply.get("value") or {}
    end = time.monotonic() + timeout
    while task.get("state") == "active" and time.monotonic() < end and go_on():
        time.sleep(0.1)
        task = control("task_status", id=task["task_id"]).get("value") or {}
    return task.get("state") == "done"


def beep(kind: str) -> None:
    """Beside the listener: a request does not wait for its own beep."""

    def sound() -> None:
        try:
            import winsound

            winsound.Beep(*{"wake": (880, 120), "sent": (1320, 90), "error": (330, 300)}[kind])
        except Exception:
            pass

    threading.Thread(target=sound, daemon=True).start()


class Sign:
    """The sign at the top middle of the screen. `show` and `level` may be used from any
    thread; `run` draws, on the main thread, until `close`."""

    # state: (text color, bar color, seconds it stays; None: until the next)
    LOOKS = {
        "idle": ("#A9B6C6", "#1B86B4", None),
        "hearing": ("#FFFFFF", "#29D3FF", None),
        "thinking": ("#FFFFFF", "#29D3FF", None),
        "wake": ("#FFFFFF", "#FFBE3C", FOLLOW_S),
        "sent": ("#FFFFFF", "#3DDC84", 5.0),
        "stopped": ("#FFFFFF", "#3DDC84", 3.0),
        "missed": ("#A9B6C6", "#1B86B4", 2.5),
        "typing": ("#FFFFFF", "#FFBE3C", TYPING_S),
        "remind": ("#FFFFFF", "#FFBE3C", 60.0),
        "error": ("#FFFFFF", "#FF5A4F", 7.0),
        "nomic": ("#FFFFFF", "#FF5A4F", None),
    }
    IDLE = 'Say "Jarvis"'
    BACK = "#0A1020"
    ALPHA = 0.94

    def __init__(self, in_captures: bool = False):
        import tkinter as tk
        import tkinter.font as tkfont

        try:  # sharp text on scaled displays
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass
        self.level = -90.0  # dBFS of the last block
        self.notes: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self.state, self.text, self.until = "idle", self.IDLE, None
        self.bars = [0.0] * 5
        self.drawn: tuple | None = None
        self.hidden = False
        self.ticks = 0
        self.hwnd, self.front = ctypes.c_void_p(0), foreground()
        self.root = root = tk.Tk()
        root.withdraw()
        root.overrideredirect(True)
        root.configure(bg=self.BACK)
        root.attributes("-topmost", True, "-alpha", self.ALPHA)
        self.scale = root.winfo_fpixels("1i") / 96.0
        self.font = tkfont.Font(family="Segoe UI Semibold", size=-round(15 * self.scale))
        self.canvas = tk.Canvas(root, bg=self.BACK, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        root.update_idletasks()
        self._style(in_captures)
        self._draw()
        root.deiconify()
        root.update()
        self._give_back()

    def _style(self, in_captures: bool) -> None:
        """Never focused, clicked or listed in Alt+Tab; round corners; not in captures."""
        user32 = ctypes.windll.user32
        self.hwnd = ctypes.c_void_p(int(self.root.wm_frame(), 16))
        get, put = user32.GetWindowLongPtrW, user32.SetWindowLongPtrW
        get.restype, put.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
        # WS_EX_LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW
        put(self.hwnd, -20, get(self.hwnd, -20) | 0x80000 | 0x20 | 0x8000000 | 0x80)
        if not in_captures:
            user32.SetWindowDisplayAffinity(self.hwnd, 0x11)  # WDA_EXCLUDEFROMCAPTURE
        corner = ctypes.c_int(2)  # DWMWCP_ROUND (Windows 11; ignored before)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(self.hwnd, 33, ctypes.byref(corner), 4)

    def show(self, state: str, text: str) -> None:
        self.notes.put((state, text))

    def idle(self) -> None:
        self.show("idle", self.IDLE)

    def close(self) -> None:
        self.notes.put(None)

    def run(self) -> None:
        self._tick()
        self.root.mainloop()

    def _tick(self) -> None:
        now = time.monotonic()
        while True:
            try:
                note = self.notes.get_nowait()
            except queue.Empty:
                break
            if note is None:
                self.root.destroy()
                return
            self.state, self.text = note
            stay = self.LOOKS[self.state][2]
            self.until = now + stay if stay else None
        if self.until and now >= self.until:
            self.state, self.text, self.until = "idle", self.IDLE, None
        # -55 dBFS and below is rest, -15 is full height.
        # They move only while JARVIS listens to a request.
        loud = min(1.0, max(0.0, (self.level + 55.0) / 40.0)) if self.state in ("hearing", "wake", "typing") else 0.0
        if self.state == "thinking":
            self.bars = [0.25 + 0.6 * (int(now * 8) % 5 == i) for i in range(5)]
        else:
            shape = (0.55, 0.85, 1.0, 0.85, 0.55)
            self.bars = [max(loud * s, b * 0.78) for s, b in zip(shape, self.bars)]
        self.ticks += 1
        if self.ticks % 10 == 0:
            self._make_room()
        self._draw()
        self.root.after(50, self._tick)

    def _make_room(self) -> None:
        """Hide while a full-screen app runs (a film, a game, slides) unless
        there is something to say; else stay above the other windows."""
        busy = ctypes.c_int(0)
        ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(busy))
        hide = self.state == "idle" and busy.value in (2, 3, 4)
        if hide != self.hidden:
            self.hidden = hide
            # Not withdraw and deiconify: Tk takes the focus when it shows a window.
            self.root.attributes("-alpha", 0.0 if hide else self.ALPHA)
        self._give_back()
        if not hide:
            # HWND_TOPMOST, no move, size or focus
            ctypes.windll.user32.SetWindowPos(self.hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)

    def _give_back(self) -> None:
        """Tk puts its window in front when it opens. What the user types goes
        to the window in front, so the one that was there gets it back."""
        now = foreground()
        if now != self.hwnd.value:
            self.front = now
        elif self.front:
            ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(self.front))

    def _draw(self) -> None:
        heights = tuple(round(b * 10) for b in self.bars)
        look = (self.state, self.text, heights)
        if look == self.drawn:
            return
        s, c = self.scale, self.canvas
        color, bar, _ = self.LOOKS[self.state]
        text = self.text if len(self.text) <= 60 else self.text[:59] + "\u2026"
        h = round(38 * s)
        left = round(46 * s)
        w = left + self.font.measure(text) + round(16 * s)
        if self.drawn is None or self.drawn[:2] != look[:2]:
            from ctypes import wintypes

            area = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(area), 0)  # SPI_GETWORKAREA
            self.root.geometry(f"{w}x{h}+{(area.left + area.right - w) // 2}+{area.top + round(6 * s)}")
        c.delete("all")
        for i, b in enumerate(self.bars):
            x = round((16 + i * 5) * s)
            half = max(2 * s, b * 12 * s)
            c.create_line(x, h / 2 - half, x, h / 2 + half, fill=bar, width=max(2, round(3 * s)), capstyle="round")
        c.create_text(left, h / 2, text=text, anchor="w", fill=color, font=self.font)
        self.drawn = look


class NoSign:
    """In place of the sign: for --wav, and when no window can be made."""

    level = -90.0

    def show(self, state: str, text: str) -> None:
        pass

    def idle(self) -> None:
        pass


class Jarvis:
    def __init__(self, send: bool = True, sign: Sign | NoSign | None = None, telugu=None, quiet=None):
        self.send = send
        self.quiet = quiet or jarvis_quiet.Quiet(MUTED_FILE)  # pauses nothing until it is started
        self.name_at = 0  # the block of sound in which the name was heard, until the listener is there
        self.call: Call | None = None  # the last time something sounded like the name
        self.calling = threading.Lock()
        self.near: deque[tuple[int, float]] = deque(maxlen=300)  # (block, how sure) of what sounded a little like it
        self.resume = True  # what was paused plays again after this request
        self.telugu = telugu or jarvis_telugu.Recogniser()  # hears nothing until it is loaded
        self.sign = sign or NoSign()
        self.waiting_until = 0.0
        self.read_s = 0.0  # how long the speech server took for the last sentence
        self.begun = ""  # a task cut off in the middle, waiting for its end
        self.request = 0  # counts stops and tasks: a later one ends open_and_type
        self.names = jarvis_links.Names(NAMES_FILE)
        self.videos = jarvis_videos.Finder()
        self.channel_until = 0.0  # the user's channel was opened a short time ago
        self.last = ""  # the last task, for "do it again"
        self.diary = jarvis_diary.Diary(HOME / "reminders.json", self.remind)
        self.notes = jarvis_diary.Notes(HOME / "notes.txt")
        self.words = jarvis_habits.Words(HOME / "words.json")
        self.modes = jarvis_habits.Modes(HOME / "modes.json")
        self.files = jarvis_files.Files(HOME / "folders.json")
        self.morning = jarvis_morning.Morning(HOME / "city.txt")
        self.people = jarvis_people.People(HOME / "people.json")
        self.phone = jarvis_phone.Phone(HOME / "phone.json")
        self.me = jarvis_speaker.Me(HOME / "voice")  # the user's own voice, once he let JARVIS learn it
        self.learning_until = 0.0  # until then what he says is a sample of his voice, not a request
        self.spotter = None  # the name spotter, while the microphone is listened to
        self.noticed = 0.0  # when the notifications were read out last
        self.telugu_voice = jarvis_voice.Telugu(HOME / "telugu-voice.json")
        self.in_telugu = False  # the last request was
        self.typing: tuple[int, str] | None = None  # the window that is dictated into, and the language
        self.typing_until = 0.0
        self.selected_at = float("-inf")  # when "select all" was done here, for "delete them"
        self.ringing: object | None = None  # a reminder that is being told
        self.asked: tuple[str, str, float] | None = None  # a request, what the model asked back, until when
        self.spoke_until = 0.0  # JARVIS's own voice is not listened to
        self.beside: tuple = (0.0, "", 0, None)  # the last window put on a side: when, side, window, its screen
        try:
            self.screen = SCREEN_FILE.read_text(encoding="utf-8").strip()
        except OSError:
            self.screen = ""

    def ask(self) -> None:
        """Wait for the task, or for the rest of it, and say so."""
        self.waiting_until = time.monotonic() + FOLLOW_S
        self.prompt()

    def prompt(self) -> None:
        if self.learns():
            self.sign.show("wake", self.me.next())
            return
        self.sign.show("wake", f"Go on: {self.begun}\u2026" if self.begun else "Yes? Tell me what to do")

    def learns(self) -> bool:
        """JARVIS is learning the user's voice: what he says is kept, not done."""
        return time.monotonic() < self.learning_until

    def rest(self) -> None:
        """The sign between stretches: still waiting for the task, or idle."""
        if time.monotonic() < self.waiting_until:
            self.prompt()
        elif self.typing:
            self.sign.show("typing", 'Typing what you say. To end: "stop typing"')
        else:
            self.sign.idle()

    def perhaps(self, block: int, piece: Callable[[float], np.ndarray]) -> None:
        """Something sounded like the name. Other words do at times, so nobody
        sees or hears a change until it is read as the name too (`named`)."""
        if self.talks():
            return
        with self.calling:
            if self.name_at and self.call:  # the listener has not come to that one yet
                self.call.over = True
            self.call = call = Call()
            self.name_at = self.name_at or block
        threading.Thread(target=self.make_sure, args=(call, piece), daemon=True).start()

    def make_sure(self, call: Call, piece: Callable[[float], np.ndarray]) -> None:
        """The name it was: a song or a video waits for the request."""
        if not named(piece, self.telugu, call):
            if not call.read:
                log.info("it was not the name")
            return
        with self.calling:
            if call.over:
                return
            call.sure = True
            self.quiet.hold(WAITS_S)
            self.sign.show("hearing", "Yes, I am listening\u2026")

    def settle(self, called: Call | None) -> bool:
        """The speech is made out: from here on nothing more is shown for it.
        True when the sign showed that the name was heard."""
        with self.calling:
            if called:
                called.over = True
            return called is not None and called.sure

    def talks(self) -> bool:
        """JARVIS itself is speaking."""
        return time.monotonic() < self.spoke_until

    def take(
        self, pcm16: np.ndarray, began: float, called: Call | None = None, sentence: Sentence | None = None
    ) -> None:
        """One stretch of speech; `called`: something in it sounded like the
        name. What was playing plays again as soon as JARVIS has the whole request."""
        self.resume = True
        if called:
            called.read = True
        what = self.hear(pcm16, began, called, sentence)
        self.settle(called)
        left = self.waiting_until - time.monotonic()
        if self.name_at:
            return  # called again meanwhile
        if left > 0 and (what or self.quiet.held):
            self.quiet.hold(left + 0.5)
        elif self.typing:
            self.quiet.hold(max(1.0, self.typing_until - time.monotonic()))
        elif not self.talks():  # else once it has spoken
            self.quiet.release(self.resume)

    def decide(self, text: str, now: float) -> tuple[str, str] | None:
        """("wake" | "more" | "stop" | "task", task text), or None: not for JARVIS."""
        m = WAKE.match(text)
        waiting = now < self.waiting_until
        if m or not waiting:
            self.begun = ""  # the name starts over
        if m:
            cmd = m.group(1)
        elif waiting and not NOISE.match(text):
            cmd = text
        else:
            return None
        cmd = cmd.strip().strip(" .,!?;:")
        if not cmd or NOISE.match(cmd) or NAMED.fullmatch(cmd):
            self.waiting_until = now + FOLLOW_S
            return ("wake", "")
        self.waiting_until = 0.0
        if STOP.match(cmd):
            self.begun = ""
            return ("stop", "")
        cmd = as_command(f"{self.begun} {cmd}".strip())
        self.begun = ""
        if UNFINISHED.search(cmd):
            self.begun = cmd
            self.waiting_until = now + FOLLOW_S
            return ("more", cmd)
        return ("task", cmd)

    @staticmethod
    def perhaps_telugu(text: str, sure: float, for_him: bool) -> bool:
        """Is it worth a look in Telugu? `for_him`: the name was heard, or is
        not needed. Other people's talk is not even written down in Telugu."""
        m = WAKE.match(text)
        if not (m or for_him or looped(text) or PERHAPS.match(text)):
            return False
        cmd = (m[1] if m else text).strip(" .,!?;:")
        return not (sure >= SURE and in_english(cmd)) or looped(text)

    def read_ahead(self, pcm16: np.ndarray, called: bool, waiting: bool, mine: bool = False) -> Ahead:
        """Read what was said so far, beside the listener, and say how long a
        silence ends it: the user may be finished, or stopped to think.
        `mine`: it is for JARVIS as far as anyone knows by now."""
        ahead = Ahead(Sentence(pcm16, self.telugu, mine))
        if mine and self.me.only:  # beside the reading, so that nobody waits for it
            ahead.sentence.his(self.me, 0)

        def read() -> None:
            end = END_BLOCKS
            try:
                text, sure = ahead.sentence.english()
                text = self.from_name(self.names.right(text), called)
                heard = ahead.sentence.telugu() if self.perhaps_telugu(text, sure, called or waiting) else ""
                end = self.silence(text, sure, heard, waiting)
            except Exception as exc:
                log.info("not read ahead (%s)", type(exc).__name__)
            ahead.end = end

        threading.Thread(target=read, daemon=True).start()
        return ahead

    def silence(self, text: str, sure: float, heard: str, waiting: bool) -> int:
        """So many quiet blocks end a sentence with these words."""
        m = WAKE.match(text)
        if heard and not (sure >= SURE and m and ENGLISH.match(m[1])):
            body = jarvis_telugu.without_name(jarvis_telugu.from_name(heard))
            told = jarvis_telugu.after_name(jarvis_telugu.from_name(heard)) is not None
            if jarvis_telugu.is_telugu(body) and (m or waiting or told):
                if jarvis_telugu.goes_on(body):
                    return OPEN_BLOCKS
                return READY_BLOCKS if jarvis_telugu.command(body, self.names) else END_BLOCKS
        if looped(text) or not (m or waiting):
            return END_BLOCKS
        cmd = (m[1] if m else text).strip().strip(" .,!?;:")
        if not cmd:
            return EARLY_BLOCKS  # only the name
        if NOISE.match(cmd):
            return END_BLOCKS
        cmd = as_command(f"{self.begun} {cmd}".strip() if not m else cmd)
        if UNFINISHED.search(cmd):
            return OPEN_BLOCKS
        if STOP.match(cmd):
            return EARLY_BLOCKS
        if cmd.lower() not in ("play", "skip", "start") and (asked := jarvis_controls.asked(cmd)):
            return READY_BLOCKS if asked[0] in jarvis_controls.LONGER else EARLY_BLOCKS
        return READY_BLOCKS if ENGLISH.match(cmd) else END_BLOCKS

    @staticmethod
    def from_name(text: str, called: bool) -> str:
        """From the name on, when it was heard after the words of a song."""
        return text[m.start() :] if called and (m := NAMED.search(text)) else text

    def decide_telugu(self, sentence: Sentence, text: str, sure: float, now: float, called: Call | None = None):
        """The same for Telugu, with what the sign shows: (kind, task text,
        shown), or None: not Telugu. `text` is what Whisper made of it."""
        m = WAKE.match(text)
        waiting = now < self.waiting_until
        if not self.perhaps_telugu(text, sure, waiting or called is not None):
            return None
        cmd = (m[1] if m else text).strip(" .,!?;:")
        heard = sentence.telugu()
        if called:
            heard = jarvis_telugu.from_name(heard)
        rest = jarvis_telugu.after_name(heard)
        if not (m or waiting or rest is not None):
            return None
        if rest == "" and len(cmd.split()) == 1:
            cmd = ""  # only the name: Whisper made a word of the breath after it
            self.waiting_until, self.begun = now + FOLLOW_S, ""
            return ("wake", "", "")
        body = jarvis_telugu.without_name(heard) if m or rest is not None else heard
        going_on = waiting and not m and rest is None and jarvis_telugu.is_telugu(self.begun)
        if not body:
            return None
        body = f"{self.begun} {body}" if going_on else body
        english = jarvis_telugu.command(body, self.names)
        # A name and then "open" is Telugu word order, whatever the rest sounded like.
        if not (jarvis_telugu.is_telugu(body) or english and not ENGLISH.match(cmd)):
            return None
        self.begun, self.waiting_until = "", 0.0
        if english == "stop":
            return ("stop", "", "")
        if english:
            return ("task", english, english)
        if jarvis_telugu.goes_on(body):
            self.begun, self.waiting_until = body, now + FOLLOW_S
            return ("more", body, body)
        return ("task", jarvis_telugu.task(body, cmd, self.names), body)

    def hear(
        self,
        pcm16: np.ndarray,
        spoken_at: float | None = None,
        called: Call | None = None,
        sentence: Sentence | None = None,
    ) -> tuple[str, str] | None:
        """`spoken_at`: when the speech began (monotonic), so an answer begun
        inside the wait after "Jarvis" counts however long it took. `called`:
        something in it sounded like the name, perhaps after the words of a
        song. `sentence`: it is being read already. Speech that is not for
        JARVIS changes nothing, not even the sign."""
        if spoken_at is not None and spoken_at < self.spoke_until:
            self.settle(called)
            self.rest()
            return None
        now = time.monotonic() if spoken_at is None else spoken_at
        waits = now < self.waiting_until or self.typing is not None
        mine = waits or called is not None and called.sure
        if mine:
            self.sign.show("thinking", "Understanding\u2026")
        try:
            sentence = sentence or Sentence(pcm16, self.telugu, mine)
            if mine and self.me.only:  # beside the reading, so that nobody waits for it
                sentence.his(self.me, 0)
            text, sure = sentence.english()
            self.read_s = sentence.took
        except Exception as exc:
            log.warning("speech server unreachable (%s)", type(exc).__name__)
            if self.settle(called) or waits:
                self.sign.show("error", "Speech recognition is not running")
            return None
        text = self.from_name(self.names.right(text), called is not None)
        if self.learns():
            return self.sample(pcm16, sentence, text, called)
        for_him = WAKE.match(text) or called is not None and called.sure
        if self.typing and not for_him and now >= self.waiting_until:
            return self.dictated(sentence, text)
        what = self.decide_telugu(sentence, text, sure, now, called)
        mine = self.settle(called) or waits
        said = what[2] if what else ""
        self.in_telugu = what is not None
        if what is None:
            m = WAKE.match(text)
            if looped(text) or m and HINT.match(m[1]):
                if mine or m:
                    log.info("unclear speech, not used")
                    self.sign.show("missed", "I did not get that. Say it again")
                return None
            what = self.decide(text, now)
        if what is None:
            if mine:
                self.rest()
            return None  # not addressed to JARVIS: dropped, never logged
        kind, cmd = what = what[:2]
        said = said or cmd
        log.info("heard: %s %s", kind, said)
        log.info("read in %.1f s", self.read_s)
        if kind == "task" and getattr(self.quiet, "paused", False) and len(cmd.split()) > 14:
            log.info("too long while a video played, not used")
            self.sign.show("missed", "I did not get that. Say it again")
            return None
        if kind in ("task", "more") and not self.his_voice(sentence, cmd):
            return None
        if not self.send:
            return what
        self.ringing = None
        if kind in ("wake", "more"):
            # The wait starts when it is shown, not when the word was said.
            self.ask()
            beep("wake")
            return what
        self.request += 1
        answers, self.asked = self.asked, None
        # "The second one" is an answer; "open Notepad" is a new request.
        own = in_english(cmd) or self.in_telugu and not jarvis_telugu.is_telugu(said)
        if answers and kind == "task" and now < answers[2] and not own:
            self.ask_app(kind, f'{answers[0]}\n(You asked: "{answers[1]}" The user answers: "{cmd}")', said)
            return what
        if self.typing and (kind == "stop" or NO_TYPING.match(cmd)):
            self.end_typing()
            return what
        if kind == "task" and self.words.known and (mine := self.words.turn(cmd)) != cmd:
            cmd = said = mine
        if kind == "task" and REPEAT.match(cmd) and self.last:
            cmd = said = self.last
        elif kind == "task":
            self.last = cmd
        if kind == "stop":
            self.people.written = None  # what was written is not sent on a later "send it"
        if kind == "task" and (self.my_voice(cmd) or self.reads(cmd)):
            return what
        if kind == "task" and (self.letter(cmd) or self.on_phone(cmd) or self.edit(cmd) or self.notices(cmd)):
            return what
        if kind == "task" and (self.daily(cmd, said) or self.at_once(cmd)):
            return what
        if kind == "task" and (self.use_screen(cmd) or self.full_screen(cmd) or self.place_window(cmd)):
            return what
        both = OPEN_TYPE.match(cmd) if kind == "task" else None
        if both and not COMPOSE.search(both[2]):
            self.sign.show("sent", f"On it: {cmd}")
            beep("sent")
            work = threading.Thread(target=self.open_and_type, args=(both[1], both[2], self.request), daemon=True)
            work.start()
            return what
        to_open, screen = jarvis_windows.on_screen(cmd) if kind == "task" else (cmd, "")
        play = jarvis_links.video(to_open, self.names) if kind == "task" else None
        near = time.monotonic() < self.channel_until
        if play and (play.what or play.channel or near):
            self.resume = False  # not the one that played before
            self.sign.show("thinking", "Looking for the video\u2026")
            args = (play, near, screen, cmd, said, self.request)
            threading.Thread(target=self.play_video, args=args, daemon=True).start()
            return what
        if play and jarvis_links.on_youtube(to_open):  # any video: the model picks one
            self.sign.show("sent", f"On it: {cmd}")
            beep("sent")
            args = ("open YouTube", screen, cmd, self.request, PLAY.format(about=""))
            threading.Thread(target=self.open_on_screen, args=args, daemon=True).start()
            return what
        direct = jarvis_links.opens(to_open, self.names) if kind == "task" else None
        if direct and (page := self.names.videos_of()) and direct == f"open {page}":
            self.channel_until = time.monotonic() + ON_CHANNEL_S
        if (screen or self.screen) and (direct or OPEN_ONE.match(to_open)):
            self.sign.show("sent", f"On it: {cmd}")
            beep("sent")
            args = (direct or to_open, screen, cmd, self.request)
            threading.Thread(target=self.open_on_screen, args=args, daemon=True).start()
            return what
        if kind == "task" and not direct and PLACES.search(cmd) and (where := jarvis_windows.Desktop().describe()):
            cmd = f"{cmd}\n({where})"
        if kind == "task" and not direct and jarvis_answers.loaded and jarvis_answers.plain(cmd):
            self.sign.show("thinking", "Thinking\u2026")
            self.spoke_until = float("inf")  # what plays waits for the answer
            threading.Thread(target=self.quick_answer, args=(cmd, said), daemon=True).start()
            return what
        self.ask_app(kind, direct or cmd, said)
        return what

    def quick_answer(self, cmd: str, said: str) -> None:
        """A plain question, answered aloud in a second or two (jarvis_answers.py).
        One that needs the screen or the internet goes to the app, as before."""
        began = time.monotonic()
        text = jarvis_answers.answer(cmd)
        if text is not None:
            log.info("answered in %.1f s", time.monotonic() - began)
            self.tell(text)
            return
        if jarvis_answers.unreachable:  # the app would wait 20 s more to find the same
            log.info("the internet is not there")
            self.tell("I cannot reach the internet right now")
            return
        self.spoke_until = 0.0
        self.ask_app("task", cmd, said)
        self.quiet.release(self.resume)

    def letter(self, cmd: str) -> bool:
        """A message or a mail: JARVIS writes it and reads it back, and it
        goes on "send it" only (jarvis_people.py). False: not about one."""
        if kept := self.people.learn(cmd):
            return self.tell(kept)
        send, written = jarvis_people.sends(cmd), self.people.waiting()
        if send is not None and written:
            if not send:
                self.people.written = None
                return self.tell("Not sent. It is still written there", aloud=False)
            desktop = jarvis_windows.Desktop()
            front = desktop.user32.GetForegroundWindow()
            if not front or not jarvis_people.is_it(written.kind, *desktop.names(front)):
                where = "WhatsApp" if written.kind == "chat" else "the mail"
                return self.tell(f"Bring {where} in front, then say: Jarvis, send it")
            self.people.written = None
            jarvis_resolve.press(jarvis_resolve.Edit("send", jarvis_people.keys(written.kind)))
            return self.tell(f"Sent to {written.who}", aloud=False)
        wanted = jarvis_people.wanted(cmd)
        return self.tell(self.people.write(wanted)) if wanted else False

    def edit(self, cmd: str) -> bool:
        """An edit in DaVinci Resolve, done with Resolve's own key for it
        (jarvis_resolve.py). False: not one, or Resolve is not in front."""
        edit = jarvis_resolve.asked(cmd)
        if edit and edit.bare and getattr(self.quiet, "paused", False):
            return False  # "play" while a song waits for JARVIS: the song
        edits = [edit] if edit else jarvis_resolve.chain(cmd)
        if not edits or not jarvis_resolve.in_front(jarvis_windows.Desktop()):
            return False
        threading.Thread(target=jarvis_resolve.press_all, args=(edits,), daemon=True).start()
        self.sign.show("sent", f"Resolve: {', '.join(edit.done for edit in edits)}")
        beep("sent")
        return True

    def on_phone(self, cmd: str) -> bool:
        """A request for the user's Android phone, done there (jarvis_phone.py)."""
        ask = jarvis_phone.asked(cmd)
        if not ask:
            return False
        self.sign.show("thinking", "On the phone\u2026")
        threading.Thread(target=lambda: self.tell(self.phone.do(ask, self.people)), daemon=True).start()
        return True

    def my_voice(self, cmd: str) -> bool:
        """About the user's own voice (jarvis_speaker.py): learning it, and
        whether only he is listened to. False: not about that."""
        ask = jarvis_speaker.asked(cmd)
        if not ask:
            return False
        if ask == "learn":
            if not self.me.there():
                return self.tell("I cannot learn a voice on this PC: the voice network is not installed")
            self.me.begin()
            self.learning_until = self.waiting_until = time.monotonic() + LEARN_S
            many = jarvis_speaker.SAMPLES
            return self.tell(f"Say Jarvis and a short request, {many} times. For example: Jarvis, what is the time")
        if ask == "forget":
            if self.spotter is not None:
                self.spotter.sure = float(self.spotter.net["sure"])
            return self.tell(self.me.forget())
        said = self.me.listen_to(ask == "only")
        if self.me.only:
            threading.Thread(target=self.me.warm, daemon=True).start()
        return self.tell(said)

    def sample(self, pcm16, sentence: Sentence, text: str, called: Call | None) -> tuple[str, str] | None:
        """While JARVIS learns the user's voice: a sentence with the name in
        it is kept as a sample of his voice, and nothing is done with it."""
        self.settle(called)
        m = WAKE.match(text)
        if STOP.match(m[1] if m else text):
            self.learning_until = self.waiting_until = 0.0
            self.tell("I stopped. Your voice is not learned", aloud=False)
            return ("stop", "")
        name = NAMED.search(text) or jarvis_telugu.after_name(jarvis_telugu.from_name(sentence.telugu())) is not None
        if pcm16 is None or not name or len(pcm16) < jarvis_speaker.LEAST_S * RATE:
            self.rest()
            return None
        count = self.me.add(pcm16)
        log.info("a sample of his voice (%d of %d)", count, jarvis_speaker.SAMPLES)
        if count < jarvis_speaker.SAMPLES:
            self.learning_until = self.waiting_until = time.monotonic() + LEARN_S
            beep("wake")
            self.prompt()
            return None
        self.learning_until = self.waiting_until = 0.0
        self.sign.show("thinking", "Learning your voice\u2026")
        threading.Thread(target=self.learned, daemon=True).start()
        return None

    def learned(self) -> None:
        """The samples are all there: his voice from them, and the name spotter set to it."""
        spotter = None
        if self.spotter is not None:
            try:
                spotter = jarvis_name.Spotter()  # one of its own: the live one goes on listening
            except Exception as exc:
                log.info("the name in his voice was not measured (%s)", type(exc).__name__)
        try:
            said = self.me.finish(spotter)
        except Exception as exc:
            log.warning("his voice was not learned (%s)", type(exc).__name__)
            said = "I could not learn your voice. Say it again: Jarvis, learn my voice"
        if self.spotter is not None and self.me.name_sure:
            self.spotter.sure = self.me.name_sure
        self.tell(said)

    def his_voice(self, sentence: Sentence, cmd: str) -> bool:
        """With "listen only to me": is it the user who speaks? What ends
        that is done whoever says it, so that a cold never locks him out."""
        if not self.me.only or jarvis_speaker.asked(cmd) == "everyone":
            return True
        who = sentence.his(self.me, VOICE_S)
        if who is None:
            log.info("whose voice it is was not known in time: done")
            return True
        yes, like = who
        if yes:
            log.info("his voice (%.2f)", like)
            return True
        log.info("not his voice (%.2f, asked for %.2f): not done", like, self.me.level)
        self.begun, self.waiting_until = "", 0.0
        self.sign.show("missed", 'That did not sound like you. If it was you, say: "Jarvis, listen to everyone"')
        return False

    def reads(self, cmd: str) -> bool:
        """Whether what he says is read on the internet as well (jarvis_online.py)."""
        on = jarvis_online.asked(cmd)
        return False if on is None else self.tell(online.switch(on))

    def notices(self, cmd: str) -> bool:
        """What Windows showed, read out on request (jarvis_notices.py)."""
        kind = jarvis_notices.wants(cmd)
        if not kind:
            return False
        now = time.time()
        since = now - jarvis_notices.ALL_S if kind == "all" else self.noticed or now - jarvis_notices.FIRST_S
        found = jarvis_notices.recent(since)
        if found is not None:
            self.noticed = now
        return self.tell(jarvis_notices.said(found, kind))

    def tell(self, text: str, aloud: bool = True) -> bool:
        """Answer the user, on the sign and aloud."""
        self.sign.show("sent", text)
        beep("sent")
        if aloud:
            self.say(text)
        return True

    def daily(self, cmd: str, said: str) -> bool:
        """Reminders, notes, sums, the weather, the user's own words and
        modes, files, dictation. False: not one."""
        now, telugu = datetime.now(), self.in_telugu and jarvis_voice.is_telugu(said)
        due = jarvis_diary.parse(said if telugu else cmd, now)
        if due == "when":
            self.begun = said if telugu else cmd
            self.waiting_until = time.monotonic() + FOLLOW_S
            self.sign.show("wake", "At what time?")
            beep("wake")
            return True
        if due:
            self.diary.add(due)
            return self.tell(jarvis_voice.noted(due, now) if telugu else jarvis_diary.confirm(due, now))
        if m := TYPING.match(cmd.strip(" .,!?")):
            return self.start_typing(m["a"] or m["b"] or m["c"] or ("telugu" if self.in_telugu else "english"))
        for answer in (self.words.answer, self.diary.answer, self.notes.answer, jarvis_diary.sums):
            if text := answer(cmd):
                return self.tell(text)
        if text := self.modes.answer(cmd, lambda: jarvis_windows.Desktop().layout()):
            return self.tell(text)
        if mode := self.modes.start(cmd):
            self.sign.show("sent", f"On it: {mode[0]} mode")
            beep("sent")
            threading.Thread(target=self.side_by_side, args=(mode[1], "", self.request), daemon=True).start()
            return True
        if wants := self.morning.wants(cmd):
            if wants != "city":
                self.sign.show("thinking", "One moment\u2026")
            power = jarvis_controls.battery() if wants == "morning" else None
            noted = self.diary.answer("my reminders") if wants == "morning" and self.diary.due else ""
            return self.tell(self.morning.answer(cmd, f"The battery is at {power[0]} percent" if power else "", noted))
        if not self.in_telugu and re.match(r"(?:please\s+)?(?:open|show|find|search)\b", cmd, re.IGNORECASE):
            found = self.files.find(cmd)
            if isinstance(found, str):
                return self.tell(found)
            if found:
                jarvis_files.open_file(found)
                return self.tell(f"Opening {found.name}", aloud=False)
        return False

    def remind(self, due, late: bool) -> None:
        """What was noted is due: told aloud until the user says anything to JARVIS."""
        what = due.what or {"timer": "Time is up", "alarm": "Good morning, wake up"}.get(
            due.kind, "You asked me to remind you"
        )
        if jarvis_voice.is_telugu(what):
            text = jarvis_voice.reminder(what)
        else:
            text = f"Reminder: {what}" if due.kind == "reminder" and due.what else what
        if late:
            text += f" (it was for {jarvis_diary.spoken_time(due.at, datetime.now())})"
        log.info("a %s is due", due.kind)
        self.ringing = ring = object()
        times, gap = RINGS[due.kind]
        for _ in range(1 if late else times):
            waits = self.quiet.held  # the user is talking to JARVIS just now
            self.quiet.hold(WAITS_S)
            self.sign.show("remind", text)
            for _ in range(2):
                beep("sent")
            self.aloud(text)
            if not waits:
                self.quiet.release()
            end = time.monotonic() + gap
            while time.monotonic() < end and self.ringing is ring:
                time.sleep(0.1)
            if self.ringing is not ring:
                return

    def start_typing(self, language: str) -> bool:
        """From now on what is said is typed into the window in front."""
        hwnd, what = in_front()
        if not hwnd or not what.strip():
            self.sign.show("error", "Click where I should type first")
            beep("error")
            return True
        self.typing, self.typing_until = (hwnd, language.lower()), time.monotonic() + TYPING_S
        self.rest()
        beep("wake")
        return True

    def end_typing(self, why: str = "I stopped typing") -> None:
        self.typing = None
        self.quiet.release()
        self.sign.show("stopped", why)
        beep("sent")

    def dictated(self, sentence: Sentence, text: str) -> tuple[str, str] | None:
        """A sentence said while JARVIS types. Only ever into the window it began in."""
        hwnd, language = self.typing
        if NO_TYPING.match(text) or jarvis_telugu.command(heard := sentence.telugu()) == "stop typing":
            self.end_typing()
            return ("typed", "")
        if time.monotonic() > self.typing_until:
            self.end_typing("I stopped typing: it was quiet for long")
            return None
        if foreground() != hwnd:
            self.end_typing("You changed the window, so I stopped typing")
            return None
        if NEW_LINE.match(text) or UNDO.match(text):
            do = "press enter" if NEW_LINE.match(text) else "press ctrl+z"
        else:
            words = heard if language == "telugu" else "" if NOISE.match(text) or looped(text) else text
            words = " ".join("".join(c for c in words.replace('"', "'") if c.isprintable() or c.isspace()).split())[
                :400
            ]
            if not words:
                self.rest()
                return None
            do = f'type "{words} "'
        try:
            self.refused(control("run_task", text=do))
        except Exception as exc:
            log.warning("could not type: %s", type(exc).__name__)
            self.end_typing("JARVIS is not running: open it from the Start menu")
            return None
        self.typing_until = time.monotonic() + TYPING_S
        self.rest()
        return ("typed", "")

    def at_once(self, cmd: str) -> bool:
        """The video, the volume, two windows, small questions. False: not one."""
        both, screen = jarvis_windows.on_screen(cmd, sides=False)
        pair = jarvis_controls.two(both) if screen else None
        if not pair:
            pair, screen = jarvis_controls.two(cmd), ""
        if pair:
            self.sign.show("sent", f"On it: {cmd}")
            beep("sent")
            threading.Thread(target=self.side_by_side, args=(pair, screen, self.request), daemon=True).start()
            return True
        action, amount = jarvis_controls.asked(cmd) or ("", 0)
        if not action:
            return False
        if action == "delete" and "selected" not in cmd and time.monotonic() - self.selected_at > FOLLOW_S * 6:
            return False  # what "it" is has to be looked at
        desktop = jarvis_windows.Desktop()
        if action in ("pause", "play") and self.quiet.paused:
            self.resume = action == "play"  # it waits already
            self.sign.show("sent", f"Done: {cmd}")
            beep("sent")
            return True
        if action in jarvis_controls.VIDEO:
            hwnds = desktop.browsers("youtube")
            if not hwnds and action not in ("pause", "play"):
                return False
            self.sign.show("sent", f"On it: {cmd}")
            args = (action, amount, hwnds, cmd, self.request)
            threading.Thread(target=self.video, args=args, daemon=True).start()
            return True
        if action == "empty_bin":  # a full one takes a while
            self.sign.show("sent", f"On it: {cmd}")
            beep("sent")
            threading.Thread(target=lambda: self.sign.show("sent", jarvis_controls.empty_bin()), daemon=True).start()
            return True
        done = f"Done: {cmd}"
        if action in ("time", "date", "battery", "screens"):
            done = self.in_words(action) or jarvis_controls.answer(action, desktop)
            self.say(done)
        elif action == "help":
            done = jarvis_controls.HELP
        elif action in ("set", "up", "down", "mute"):
            jarvis_controls.volume(action, amount)
        elif action == "browsers":
            hwnds = desktop.browsers()
            closed = [desktop.place(h, "close") for h in hwnds]
            done = done if all(closed) else "A browser is asking you something before it closes"
        elif action == "desktop":
            jarvis_controls.key(0x5B, 0x44)  # Windows + D
        elif action == "screenshot":
            jarvis_controls.key(0x5B, 0x2C)  # Windows + Print Screen
            done = "Saved in Pictures, Screenshots"
        elif action == "open_bin":
            jarvis_controls.open_bin()
        elif action in jarvis_controls.EDIT:
            jarvis_controls.key(*jarvis_controls.EDIT[action])
            self.selected_at = time.monotonic() if action == "select_all" else float("-inf")
        elif action == "lock":
            ctypes.windll.user32.LockWorkStation()
        elif action == "swap" and not desktop.swap():
            done = "I could not swap them"
        self.sign.show("sent", done)
        beep("sent")
        return True

    def in_words(self, action: str) -> str:
        """The answer in Telugu, when that is how it was asked."""
        if not self.in_telugu:
            return ""
        power = jarvis_controls.battery() if action == "battery" else None
        if power:
            return jarvis_voice.battery(*power)
        now = datetime.now()
        return {"time": jarvis_voice.time_, "date": jarvis_voice.date}.get(action, lambda _: "")(now)

    def aloud(self, text: str) -> None:
        """Say it, and do not listen to it; only on the sign without a voice."""
        self.spoke_until = float("inf")
        try:
            if not jarvis_voice.speak(text, self.telugu_voice):
                log.info("no Telugu voice")
        except Exception as exc:
            log.info("no voice (%s)", type(exc).__name__)
        self.spoke_until = time.monotonic() + 0.3

    def say(self, text: str) -> None:
        """Aloud, beside the listener; what waited for it plays again after."""
        self.spoke_until = float("inf")

        def speak() -> None:
            self.aloud(text)
            self.quiet.release()

        threading.Thread(target=speak, args=(), daemon=True).start()

    def video(self, action: str, amount: int, hwnds: list[int], cmd: str, request: int) -> None:
        """Press the player's own button; ahead and behind are its L and J keys."""

        def go_on() -> bool:
            return request == self.request

        try:
            if action in jarvis_controls.KEYS or action == "speed":
                if hwnds[0] != foreground() and not finished(start("open browser"), go_on):
                    return
                if not wait_in_front("youtube", go_on, 4.0):
                    if go_on():
                        self.sign.show("error", "The video is not in front")
                        beep("error")
                    return
                if action == "speed":
                    jarvis_controls.speed(amount)
                for _ in range(0 if action == "speed" else max(1, min(amount, 120) // 10)):
                    if not finished(start(jarvis_controls.KEYS[action]), go_on):
                        return
                self.sign.show("sent", f"Done: {cmd}")
                beep("sent")
                return
            if not hwnds:
                jarvis_controls.key(0xB3)  # no YouTube: the play key, for any other player
                return
            try:
                player = jarvis_controls.Player()
            except Exception as exc:
                log.info("the page's buttons cannot be read (%s)", type(exc).__name__)
                self.ask_app("task", cmd, cmd)
                return
            # An advert can be skipped only after some seconds.
            how = jarvis_controls.video(action, player, hwnds, go_on, 8.0 if action == "skip" else 1.5)
            if not go_on():
                return
            none = "There is no ad to skip now" if action == "skip" else "I see no video there"
            self.sign.show("missed" if how == "none" else "sent", none if how == "none" else f"Done: {cmd}")
            beep("error" if how == "none" else "sent")
        except Exception as exc:
            log.warning("could not finish: %s", type(exc).__name__)
            self.sign.show("error", "JARVIS could not finish that")

    def side_by_side(self, pair: list[tuple[str, str]], screen: str, request: int) -> None:
        """Two windows, each at its place; opened when needed. Two sides are
        the halves of one screen: `screen`, or the first window's."""

        def go_on() -> bool:
            return request == self.request

        try:
            desktop, work, missing = jarvis_windows.Desktop(), None, []
            for name, place in pair:
                hwnd = desktop.find(name)
                if not hwnd:
                    if self.refused(reply := start(f"open {name}")) or not finished(reply, go_on):
                        missing.append(name)
                        continue
                    end = time.monotonic() + 15.0
                    while not (hwnd := desktop.find(name)) and time.monotonic() < end and go_on():
                        time.sleep(0.3)
                if not go_on():
                    return
                side = place in ("left", "right")
                where = f"{screen}+{place}" if side and screen and not work else place
                if not hwnd or not desktop.place(hwnd, where, work):
                    missing.append(name)
                elif side:
                    work = desktop.monitor(hwnd)
            if missing:
                self.sign.show("error", f"I could not place {' and '.join(missing)}")
                beep("error")
        except Exception as exc:
            log.warning("could not finish: %s", type(exc).__name__)
            self.sign.show("error", "JARVIS could not finish that")

    def use_screen(self, cmd: str) -> bool:
        """ "Use the second screen": from now on everything opens there."""
        screen = jarvis_windows.use(cmd)
        if screen is None:
            return False
        if screen and not jarvis_windows.Desktop().screen(0, screen):
            self.sign.show("error", "I cannot find that screen")
            beep("error")
            return True
        self.screen = screen
        try:
            SCREEN_FILE.write_text(screen, encoding="utf-8")
        except OSError as exc:
            log.warning("the screen is not remembered (%s)", type(exc).__name__)
        name = {"first": "first", "second": "second", "left_screen": "left", "right_screen": "right"}.get(screen)
        self.sign.show("sent", f"OK: I open things on the {name} screen" if name else "OK: any screen")
        beep("sent")
        return True

    def full_screen(self, cmd: str) -> bool:
        """The YouTube video over the whole screen, or back. False: not that,
        or there is no such page (then it is about the window)."""
        on = jarvis_links.full_screen(cmd)
        hwnd = None if on is None else jarvis_windows.Desktop().find("youtube")
        if not hwnd:
            return False
        self.sign.show("sent", f"On it: {cmd}")
        beep("sent")
        threading.Thread(target=self.fill_screen, args=(on, self.request), daemon=True).start()
        return True

    def fill_screen(self, on: bool, request: int, wait: float = 4.0) -> None:
        """YouTube's own key for it, once its page is in front."""

        def go_on() -> bool:
            return request == self.request

        try:
            desktop = jarvis_windows.Desktop()
            hwnd = desktop.find("youtube")
            if hwnd and hwnd != foreground() and not finished(start("open browser"), go_on):
                return
            if not wait_in_front("youtube", go_on, wait):
                if go_on():
                    self.sign.show("error", "The video is not in front")
                return
            if desktop.is_full_screen(foreground()) != on:
                control("run_task", text="press f")
        except Exception as exc:
            log.warning("could not finish: %s", type(exc).__name__)
            self.sign.show("error", "JARVIS could not finish that")

    def place_window(self, cmd: str) -> bool:
        """A command that puts a window somewhere, done here at once. False:
        not one, or no such window is open and it is no app JARVIS knows (the
        model may find it)."""
        asked = jarvis_windows.parse(cmd)
        if asked is None:
            return False
        place, name = asked
        desktop = jarvis_windows.Desktop()
        hwnd = desktop.find_to_close(name) if place == "close" else desktop.find(name)
        if hwnd is None:
            app = self.names.app(name) if place not in ("close", "hide") else ""
            if app:  # not open yet: there it opens
                self.sign.show("sent", f"On it: {cmd}")
                beep("sent")
                args = (f"open {app}", place, cmd, self.request)
                threading.Thread(target=self.open_on_screen, args=args, daemon=True).start()
                return True
            if name:
                return False
            self.sign.show("error", "Click the window first, or say its name")
            beep("error")
            return True
        if self.put(desktop, hwnd, place):
            self.sign.show("sent", f"Done: {cmd}")
            beep("sent")
        elif place == "close":
            self.sign.show("wake", "It is asking you something before it closes")
            beep("wake")
        else:
            log.warning("the window did not move")
            self.sign.show("error", "Windows did not let me move that window")
            beep("error")
        return True

    def put(self, desktop, hwnd: int, place: str) -> bool:
        """Place the window. A side without a screen is next to the window
        that was just put on the other side, whichever screen that is on."""
        when, side, other, work = self.beside
        near = place in ("left", "right") and side not in ("", place) and hwnd != other
        if near and time.monotonic() - when < PAIR_S:
            done = desktop.place(hwnd, place, work)
        else:
            done = desktop.place(hwnd, place)
        side = place.rpartition("+")[2]
        if done and side in ("left", "right"):
            self.beside = (time.monotonic(), side, hwnd, desktop.monitor(hwnd))
        return done

    def refused(self, reply: dict) -> bool:
        """Say why the app did not take a request; False when it did."""
        if reply.get("offline"):
            log.warning("the app's brain has no app connected")
            self.sign.show("error", "JARVIS is not connected: open it from the Start menu")
        elif "error" in reply:
            log.warning("the app refused: %s", reply["error"])
            busy = "busy" in str(reply["error"])
            self.sign.show("error", 'Still busy. Say "Jarvis, stop" first' if busy else "JARVIS could not start that")
        else:
            return False
        beep("error")
        return True

    def open_and_type(self, app: str, words: str, request: int) -> None:
        """Both steps without a model: open, see the app in front, type. When
        the app does not come to the front, the model does the typing."""

        def go_on() -> bool:
            return request == self.request

        try:
            reply = start(f"open {app}")
            if self.refused(reply) or not finished(reply, go_on):
                return  # stopped, or the app said why it did not open
            there = wait_in_front(app, go_on)
            if not go_on():
                return
            words = words.replace('"', "'").replace("\n", " ")
            log.info("typing %s", "directly" if there else "with the model: the app is not in front")
            control("run_task", text=f'type "{words}"' if there else f'type "{words}" in {app}')
        except Exception as exc:
            log.warning("could not finish: %s", type(exc).__name__)
            self.sign.show("error", "JARVIS could not finish that")

    def play_video(self, play, near: bool, screen: str, cmd: str, said: str, request: int) -> None:
        """Open the video itself. When it is not found: the page it should be
        on, where the model picks it."""
        page = self.names.videos_of(play.channel)
        found = self.videos.find(play.what, page, play.channel, near, play.sure)
        if request != self.request:
            return
        if not found and not play.sure:
            self.ask_app("task", cmd, said)  # "play the game": no video of the user's
            return
        shown = found.name if found else play.what or said
        self.sign.show("sent", f"Playing: {shown}" if found else f"On it: {shown}")
        beep("sent")
        if found:
            log.info("playing %s (%s)", found.name, found.address)
            self.open_on_screen(f"open {found.address}", screen, shown, request)
            if play.full and request == self.request:
                self.fill_screen(True, request, 15.0)
            return
        log.info("no such video found: the model looks for it")
        if play.channel and page:
            to = f"{page.rstrip('/')}/videos"
        else:
            to = jarvis_links.search(f"{play.channel} {play.what}".strip())
        about = f' about "{play.what}"' if play.what else ""
        self.open_on_screen(f"open {to}", screen, shown, request, PLAY.format(about=about))

    def open_on_screen(self, cmd: str, screen: str, said: str, request: int, then: str = "") -> None:
        """Open it, then put its window there (a screen, a side or both; "":
        on the screen the user chose for everything, if any), then give the
        model the task `then`."""

        def go_on() -> bool:
            return request == self.request

        try:
            reply = start(cmd)
            if self.refused(reply):
                return
            if not finished(reply, go_on):
                if go_on():
                    self.sign.show("error", f"Could not finish: {said}")
                return
            if screen or self.screen:
                self.to_screen(cmd, screen, go_on)
            if then and go_on():
                self.ask_app("task", then, said)
        except Exception as exc:
            log.warning("could not finish: %s", type(exc).__name__)
            self.sign.show("error", "JARVIS could not finish that")

    def to_screen(self, cmd: str, screen: str, go_on) -> None:
        """Put the window that `cmd` opened there; "": on the screen the user
        chose, unless it is on it already."""
        one = OPEN_ONE.match(cmd)
        name = one[1] if one else "browser"
        desktop, end = jarvis_windows.Desktop(), time.monotonic() + 15.0
        # A website by its name opens in the browser.
        while not (hwnd := desktop.find(name) or (desktop.find("browser") if one is None else None)):
            if time.monotonic() > end or not go_on():
                break
            time.sleep(0.2)
        if not go_on():
            return
        if not screen:
            if hwnd and desktop.screen(hwnd, self.screen) not in (None, desktop.monitor(hwnd)):
                desktop.place(hwnd, self.screen)
        elif not (hwnd and self.put(desktop, hwnd, screen)):
            self.sign.show("error", "It is open, but I could not move it there")

    def ask_app(self, kind: str, cmd: str, said: str, wake: bool = False) -> None:
        """Send `cmd`; the sign shows it as it was `said`. `wake`: the app was
        closed, and this runs beside the listener, so it may wait for it."""
        try:
            if kind == "stop" and self.quiet.paused:  # nothing of JARVIS's runs: the song or the video is meant
                self.resume = any(t.get("state") == "active" for t in control("tasks").get("value") or [])
            reply = control("stop") if kind == "stop" else start(cmd, wake)
        except Exception as exc:
            closed = isinstance(exc, (FileNotFoundError, ConnectionRefusedError))
            if closed and kind != "stop" and not wake and app_link():
                self.sign.show("thinking", "Opening JARVIS first\u2026")
                threading.Thread(target=self.ask_app, args=(kind, cmd, said, True), daemon=True).start()
                return
            log.warning("could not reach the app: %s", type(exc).__name__)
            self.sign.show("error", "JARVIS is not running: open it from the Start menu")
            beep("error")
            return
        if not self.refused(reply):
            if kind == "stop":
                self.sign.show("stopped", "Stopped")
            else:
                self.sign.show("sent", f"On it: {said}")
            beep("sent")
            if kind != "stop":
                threading.Thread(target=self.watch, args=(reply, self.request, said), daemon=True).start()

    def watch(self, reply: dict, request: int, said: str, timeout: float = 600.0) -> None:
        """Say so when the task did not finish: "On it" alone reads as done."""
        task, end = reply.get("value"), time.monotonic() + timeout
        try:
            while isinstance(task, dict) and task.get("state") == "active" and time.monotonic() < end:
                time.sleep(0.3)
                task = control("task_status", id=task["task_id"]).get("value")
        except Exception as exc:
            log.warning("lost sight of the task: %s", type(exc).__name__)
            return
        notes = [str(n) for n in task.get("notes") or []] if isinstance(task, dict) else []
        done = bool(notes) and task.get("state") == "done" and request == self.request
        if done and notes[-1].rstrip().endswith("?"):
            self.asked = (said, notes[-1].strip(), time.monotonic() + ANSWER_S)
            self.sign.show("wake", self.asked[1])
            beep("wake")
            return
        # Stopped by the user, or a later request: nothing to say.
        if isinstance(task, dict) and task.get("state") == "stopped" and request == self.request:
            why = " ".join(str(n) for n in task.get("notes") or [])
            if NO_CREDIT.search(why) or NO_KEY.search(why):
                log.warning("the AI account did not take it")
                about = "has no credits left" if NO_CREDIT.search(why) else "does not accept the key"
                self.sign.show("error", f"The AI account {about}: see Settings")
                self.say(f"The AI account {about}")
                return
            if why.startswith("Not verified:"):
                log.info("probably done (%s)", why[-160:])
                self.sign.show("sent", "Probably done: " + why[len("Not verified:") :].strip()[:80])
                return
            log.warning("the task did not finish (%s)", why[-160:] or "no reason given")
            used = any("mouse or keyboard" in str(note) for note in task.get("notes") or [])
            why = "You clicked or typed, so I stopped" if used else f"Could not finish: {said}"
            self.sign.show("error", why)
            beep("error")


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
            pcm = without_quiet_end(to_16k(stretch, rate))
            print(f"stretch {len(pcm) / RATE:.1f} s ->", jarvis.hear(pcm))


def spot(jarvis: Jarvis, spotter, sound: queue.Queue, rate: int) -> None:
    """Hear the name in the microphone's blocks, beside the listener: that one
    is busy for seconds while it makes out a sentence. Ends at a None."""
    even, block = jarvis_name.Even(rate, RATE), 0
    past: deque[tuple[int, np.ndarray]] = deque(maxlen=round((NAME_S + AFTER_S + 8.0) / BLOCK_S))

    def around(at: int, after: float) -> np.ndarray:
        """The sound around block `at`, waited for when it is still to come."""
        end, till = at + round(after / BLOCK_S), time.monotonic() + after + 0.5
        while past[-1][0] < end and time.monotonic() < till:
            time.sleep(BLOCK_S)
        return np.concatenate([x for n, x in list(past) if at - NAME_S / BLOCK_S < n <= end])

    while (x := sound.get()) is not None:
        block += 1
        past.append((block, even.feed(x)))
        if spotter.feed(past[-1][1]):
            log.info("perhaps the name (%.2f)", spotter.score)
            jarvis.perhaps(block, functools.partial(around, block))
        if spotter.score >= NEARLY / 4:
            jarvis.near.append((block, spotter.score))


def follow(jarvis: Jarvis, cutter: Cutter, blocks: queue.Queue, rate: int, spots: bool) -> None:
    """Cut what the microphone hears and hand on what is for JARVIS, until
    there is no sound at all for 5 s: the microphone is gone. `spots`: other
    speech is dropped here, as sound, before anything reads its words."""
    began, block, first = 0.0, 0, 0
    called: Call | None = None  # something in this stretch sounded like the name
    ahead: Ahead | None = None  # this stretch, read while the user may be finished

    def sounded() -> float:
        """How much something in this stretch sounded like the name, at most."""
        return max((sure for at, sure in list(jarvis.near) if at >= first), default=0.0)

    while True:
        was = cutter.active
        stretch = cutter.feed(blocks.get(timeout=5))
        block += 1
        jarvis.sign.level = cutter.level
        if jarvis.name_at and block >= jarvis.name_at:
            with jarvis.calling:
                jarvis.name_at, call = 0, jarvis.call
                again = called is not None and called.sure and cutter.active  # in one sentence: changes nothing
                if old := call if again else called:
                    old.over = True
            if not again:
                cutter.restart()
                called, stretch, ahead = call, None, None
                began = time.monotonic() - blocks.qsize() * BLOCK_S
                continue
        waits = jarvis.typing is not None or (began if was else time.monotonic()) < jarvis.waiting_until
        if cutter.active and not was:
            began, first = time.monotonic() - blocks.qsize() * BLOCK_S, block - PREROLL_BLOCKS - START_BLOCKS
            if jarvis.quiet.held:  # the request after "Jarvis" alone
                jarvis.quiet.hold(WAITS_S)
            if waits:
                jarvis.sign.show("hearing", "Listening\u2026")
        if cutter.active and ahead and not cutter.quiet_run:  # it went on
            ahead, cutter.end = None, END_BLOCKS
        elif cutter.active and ahead and ahead.end:
            cutter.end = ahead.end
        elif (
            cutter.active
            and not ahead
            and not jarvis.typing
            and cutter.quiet_run == (EARLY_BLOCKS if jarvis.read_s < QUICK_S else LATER_BLOCKS)
        ):
            if called or waits or sounded() >= NEARLY:
                so_far = without_quiet_end(to_16k(np.concatenate(cutter.buf), rate))
                ahead = jarvis.read_ahead(
                    so_far, called is not None, waits, waits or called is not None and called.sure
                )
        if stretch is not None:
            mine, called = called, None
            read, ahead = ahead and ahead.sentence, None
            near = sounded()
            if not spots or mine or waits or near >= NEARLY and not jarvis.name_at:
                jarvis.take(without_quiet_end(to_16k(stretch, rate)), began, mine, read)
            elif near:
                log.info("not the name (%.2f)", near)
        elif was and not cutter.active:  # too short to be speech
            if called or waits:
                jarvis.rest()
            called = ahead = None


def listen(jarvis: Jarvis, spotter=None) -> None:
    import sounddevice as sd

    jarvis.spotter = spotter
    if spotter and jarvis.me.name_sure and jarvis.me.name_sure < spotter.sure:  # measured when he taught his voice
        spotter.sure = jarvis.me.name_sure
        log.info("the name is heard from %.2f on: set to his voice", spotter.sure)
    while True:
        blocks: queue.Queue[np.ndarray] = queue.Queue()
        sound: queue.Queue[np.ndarray | None] = queue.Queue()
        try:
            rate = int(sd.query_devices(kind="input")["default_samplerate"])
            block = int(rate * BLOCK_S)

            def put(data, frames, t, status, blocks=blocks, sound=sound) -> None:
                x = data[:, 0].copy()
                blocks.put(x)
                if spotter:
                    sound.put(x)

            with sd.InputStream(
                samplerate=rate,
                channels=1,
                dtype="int16",
                blocksize=block,
                callback=put,
            ):
                if spotter:
                    threading.Thread(target=spot, args=(jarvis, spotter, sound, rate), daemon=True).start()
                log.info('listening for "Jarvis" (microphone at %d Hz)', rate)
                jarvis.sign.idle()
                follow(jarvis, Cutter(), blocks, rate, spotter is not None)
        except Exception as exc:
            sound.put(None)
            jarvis.name_at = 0
            jarvis.near.clear()
            jarvis.sign.level = -90.0
            jarvis.sign.show("nomic", "No microphone: JARVIS cannot hear")
            log.warning("microphone stopped (%s); trying again in 5 s", type(exc).__name__)
            time.sleep(5)


def name_spotter():
    """None when it cannot run: the name is then heard once the sentence is over."""
    try:
        return jarvis_name.Spotter()
    except Exception as exc:
        log.warning("the name is not heard at once (%s)", type(exc).__name__)
        return None


def show_states(sign: Sign) -> None:
    """Each state for a moment, with moving bars (--show-sign)."""
    for state, text in (
        ("idle", Sign.IDLE),
        ("hearing", "Listening\u2026"),
        ("thinking", "Understanding\u2026"),
        ("wake", "Yes? Tell me what to do"),
        ("sent", "On it: open Notepad"),
        ("missed", "I did not get that. Say it again"),
        ("error", "JARVIS is not running: open it from the Start menu"),
    ):
        sign.show(state, text)
        sign.level = -20.0 if state == "hearing" else -50.0
        time.sleep(1.5)
    sign.close()


def faster_reader() -> int:
    """The speech reader and this listener get the processor before every
    other program: they work for a second or two at a time, and a busy PC
    (a build, a test phone, a video export) made a command wait 9 s for its
    turn. Returns how many programs were moved up."""
    moved = 0
    try:
        import psutil

        mine = psutil.Process()
        if mine.nice() != psutil.HIGH_PRIORITY_CLASS:
            mine.nice(psutil.HIGH_PRIORITY_CLASS)
            moved += 1
        for p in psutil.process_iter(["name"]):
            if (p.info.get("name") or "").lower() == READER and p.nice() != psutil.HIGH_PRIORITY_CLASS:
                p.nice(psutil.HIGH_PRIORITY_CLASS)
                moved += 1
    except Exception as exc:
        log.info("speech reader priority not raised (%s)", type(exc).__name__)
    return moved


def stay_fast(every: float = 60.0) -> None:
    """Again and again: the speech server may start after the listener, or anew."""
    while True:
        if faster_reader():
            log.info("the speech reader goes first on the processor")
        time.sleep(every)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wav", type=Path, help="run a recording through the listener instead of the microphone")
    ap.add_argument("--send", action="store_true", help="with --wav: also send what it hears to the app")
    ap.add_argument("--show-sign", action="store_true", help="show each state of the on-screen sign, then quit")
    args = ap.parse_args()
    if args.show_sign:
        sign = Sign(in_captures=True)
        threading.Thread(target=show_states, args=(sign,), daemon=True).start()
        sign.run()
        return 0
    HOME.mkdir(parents=True, exist_ok=True)
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1_000_000:
        LOG_FILE.unlink()
    handlers = [logging.FileHandler(LOG_FILE, encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)
    telugu = jarvis_telugu.Recogniser()
    if args.wav:
        telugu.load()
        run_wav(args.wav, Jarvis(send=args.send, telugu=telugu))
        return 0
    guard = socket.socket()
    try:
        guard.bind(("127.0.0.1", GUARD_PORT))
    except OSError:
        log.info("already listening in this session")
        return 0
    threading.Thread(target=stay_fast, daemon=True).start()
    threading.Thread(target=fast.keep, daemon=True).start()
    threading.Thread(target=jarvis_answers.load, daemon=True).start()
    online.hint = str((fast.settings() or {}).get("hint") or "")
    try:
        sign = Sign()
    except Exception as exc:  # no desktop or no Tk: still listen
        log.warning("no on-screen sign (%s)", type(exc).__name__)
        threading.Thread(target=telugu.load, daemon=True).start()
        listen(Jarvis(telugu=telugu), name_spotter())
        return 0
    threading.Thread(target=telugu.load, daemon=True).start()
    jarvis = Jarvis(sign=sign, telugu=telugu)
    jarvis.quiet.start()
    jarvis.diary.start()
    jarvis.telugu_voice.warm()
    threading.Thread(target=jarvis.me.warm, daemon=True).start()
    threading.Thread(target=listen, args=(jarvis, name_spotter()), daemon=True).start()
    sign.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
