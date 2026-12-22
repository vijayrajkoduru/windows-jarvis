"""Knows the user's own voice, so that JARVIS does what he says and not what a
guest, a video or a television says after the name.

"Jarvis, learn my voice": he says "Jarvis" and a short request ten times.
Each one is kept as a sound file in `voice\\` next to the listener's settings,
and two things are made from them (`Me.finish`):

- A picture of his voice: 256 numbers from WeSpeaker's ResNet34 speaker
  network (`speaker\\speaker.onnx` next to the listener; about 0.1 s of two
  processor cores for a request). From then on a request is done only when
  its sound is like that picture. "Jarvis, listen to everyone" ends that,
  "Jarvis, listen only to me" starts it again, "Jarvis, forget my voice"
  takes the picture and the sound files away.
- How sure the name spotter (jarvis_name.py) is of the name when he says it.
  Its network was taught with other voices; when it is less sure of his, it
  is told to speak up sooner. That is a setting, not new teaching: the sound
  files stay, so the network can be taught with them later.

It is a filter, not a lock: a recording of his voice passes, and "Jarvis,
listen to everyone" is done whoever says it, so that a cold never locks him
out. Nothing here leaves the PC.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import wave
from pathlib import Path

import numpy as np

log = logging.getLogger("jarvis")
RATE = 16_000
HERE = Path(__file__).resolve().parent
MODEL = HERE / "speaker" / "speaker.onnx"
SAMPLES = 10  # sentences he says for it
LEAST_S = 1.0  # a shorter one is not kept: the name alone tells too little
LONGEST_S = 10.0  # of one request, this much is looked at
NAME_S = 1.2  # the name at the start of a request: said over a song that had not stopped yet
FLOOR, CEILING, MARGIN = 0.25, 0.45, 0.15  # how like his voice a request has to be: under his least alike sample
UNEVEN = 0.4  # samples less alike than this are not one voice in a quiet room
SHORT_S, EASIER = 1.5, 0.05  # a short request tells less: a little less is asked of it
NAME_FLOOR = 0.2  # the name spotter is never told to speak up sooner than this

# "love my voice" is how Whisper wrote "learn my voice" the first time he said it.
_LEARN = re.compile(
    r"^(?:please\s+)?(?:learn|learned|lern|love|remember|record|train(?:\s+on)?|get\s+to\s+know)\s+my\s+voice"
    r"(?:\s+(?:now|please|again|from\s+(?:the|this|my)\s+(?:pc|computer|laptop|mic|microphone)))?\W*$",
    re.IGNORECASE,
)
_ONLY = re.compile(
    r"^(?:please\s+)?(?:only\s+listen\s+to\s+(?:me|my\s+voice)|(?:listen|obey)\s+only\s+(?:to\s+)?(?:me|my\s+voice)|"
    r"listen\s+to\s+(?:me|my\s+voice)\s+only|listen\s+to\s+only\s+(?:me|my\s+voice))\W*$",
    re.IGNORECASE,
)
_EVERYONE = re.compile(
    r"^(?:please\s+)?listen\s+to\s+(?:every\s?one|every\s?body|any\s?one|any\s?body|all|all\s+voices|every\s+voice)"
    r"(?:\s+again)?\W*$",
    re.IGNORECASE,
)
_FORGET = re.compile(r"^(?:please\s+)?forget\s+my\s+voice\W*$", re.IGNORECASE)


def asked(text: str) -> str:
    """ "learn", "only", "everyone" or "forget" for a request about the user's voice; "" for another one."""
    text = text.strip()
    for kind, said in (("learn", _LEARN), ("only", _ONLY), ("everyone", _EVERYONE), ("forget", _FORGET)):
        if said.match(text):
            return kind
    return ""


def fbank(pcm16: np.ndarray, bins: int = 80) -> np.ndarray:
    """What the speaker network was taught on, as Kaldi makes it: 25 ms of
    sound every 10 ms, in 80 bands, with the mean of each band taken off."""
    x = pcm16.astype(np.float32)
    size, step, fft = 400, 160, 512
    if len(x) < size:
        x = np.pad(x, (0, size - len(x)))
    count = 1 + (len(x) - size) // step
    frames = x[np.arange(size)[None] + step * np.arange(count)[:, None]]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames = frames - 0.97 * np.concatenate([frames[:, :1], frames[:, :-1]], axis=1)
    frames = frames * np.power(0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / (size - 1)), 0.85)
    power = np.abs(np.fft.rfft(frames, fft)) ** 2

    def mel(hz):
        return 1127.0 * np.log(1 + hz / 700.0)

    edges = np.linspace(mel(20.0), mel(RATE / 2), bins + 2)
    at = mel(np.arange(fft // 2 + 1) * RATE / fft)
    up = (at[None] - edges[:-2, None]) / (edges[1:-1, None] - edges[:-2, None])
    down = (edges[2:, None] - at[None]) / (edges[2:, None] - edges[1:-1, None])
    bank = np.maximum(0, np.minimum(up, down)).astype(np.float32)
    feats = np.log(np.maximum(power @ bank.T, 1.1920929e-07)).astype(np.float32)
    return feats - feats.mean(axis=0, keepdims=True)


class Net:
    """The speaker network, loaded when it is first needed."""

    def __init__(self, model: Path | None = None):
        self.model = model or MODEL
        self.session, self.input, self.lock = None, "", threading.Lock()

    def embed(self, pcm16: np.ndarray) -> np.ndarray:
        """256 numbers for who speaks, of length 1."""
        with self.lock:
            if self.session is None:
                import onnxruntime as ort

                options = ort.SessionOptions()
                options.intra_op_num_threads, options.inter_op_num_threads = 2, 1
                options.log_severity_level = 3
                self.session = ort.InferenceSession(str(self.model), options, providers=["CPUExecutionProvider"])
                self.input = self.session.get_inputs()[0].name
            out = self.session.run(None, {self.input: fbank(pcm16[: int(LONGEST_S * RATE)])[None]})[0][0]
        return out / (np.linalg.norm(out) or 1.0)


def alike(seen: np.ndarray) -> np.ndarray:
    """For each sample, how like the others it is (-1 to 1)."""
    out = []
    for i in range(len(seen)):
        rest = np.delete(seen, i, axis=0).mean(axis=0)
        out.append(float(seen[i] @ (rest / (np.linalg.norm(rest) or 1.0))))
    return np.asarray(out)


def name_peaks(sounds: list[np.ndarray], spotter) -> list[float]:
    """How sure the name spotter is of the name in each sample, at its surest."""
    chunk, peaks = 1280, []
    for sound in sounds:
        spotter.feed(np.zeros(2 * RATE, np.int16))  # what was before is forgotten
        best = 0.0
        for at in range(0, len(sound) + RATE, chunk):  # and a second after it
            piece = sound[at : at + chunk]
            spotter.feed(np.concatenate([piece, np.zeros(chunk - len(piece), np.int16)]))
            best = max(best, float(spotter.score))
        peaks.append(best)
    return peaks


def name_level(peaks: list[float], usual: float) -> float:
    """From how sure on, the spotter says "the name", for this voice: never
    later than usual, and sooner only as far as that hears more of his
    sentences at once. A sentence in which it hardly hears the name at all is
    not helped by a setting: going that low, it would take every video for him."""
    within = [0.8 * peak for peak in peaks if 0.8 * peak >= NAME_FLOOR]
    return round(float(min([usual, *within])), 2)


class Me:
    """The user's voice: `folder` holds the samples and `voice.json`."""

    def __init__(self, folder: Path, embed=None):
        self.folder = folder
        self.net = None if embed else Net()
        self.embed = embed or self.net.embed
        self.picture: np.ndarray | None = None
        self.level = CEILING
        self.only = False  # only he is listened to
        self.name_sure: float | None = None  # for the name spotter, when it was measured
        self.count = 0  # samples said so far
        self.read()

    def read(self) -> None:
        try:
            kept = json.loads((self.folder / "voice.json").read_text(encoding="utf-8"))
            picture = np.asarray(kept["picture"], np.float32)
            if picture.ndim != 1 or not len(picture) or not np.isfinite(picture).all():
                raise ValueError("no picture")
            self.picture, self.level, self.only = picture, float(kept["level"]), bool(kept.get("only"))
            self.name_sure = float(kept["name"]) if kept.get("name") else None
        except (OSError, ValueError, KeyError, TypeError):
            self.picture, self.only, self.name_sure = None, False, None

    def keep(self, **more) -> None:
        if self.picture is None:
            return
        try:
            old = json.loads((self.folder / "voice.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        told = {**old, **more, "picture": [round(float(v), 6) for v in self.picture]}
        told.update(level=round(self.level, 3), only=self.only, name=self.name_sure)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "voice.json").write_text(json.dumps(told), encoding="utf-8")

    @property
    def known(self) -> bool:
        return self.picture is not None

    def there(self) -> bool:
        """The speaker network is on this PC."""
        return self.net is None or self.net.model.is_file()

    def warm(self) -> None:
        """Load the network ahead of the first request, so nobody waits for it."""
        if self.only and self.known and self.there():
            try:
                self.embed(np.zeros(RATE, np.int16))
            except Exception as exc:
                log.info("the voice network did not load (%s)", type(exc).__name__)

    def mine(self, pcm16: np.ndarray | None) -> tuple[bool, float]:
        """Is it his voice, and how like it (-1 to 1)? Yes too when nobody
        can tell: no picture, no sound, or the network is gone."""
        if not (self.only and self.known) or pcm16 is None or len(pcm16) < RATE // 2:
            return True, 1.0
        try:
            like = float(self.embed(pcm16) @ self.picture)
            level = self.level - (EASIER if len(pcm16) < SHORT_S * RATE else 0.0)
            if like < level and len(pcm16) >= (NAME_S + 1.2) * RATE:  # once more without the name
                like = max(like, float(self.embed(pcm16[int(NAME_S * RATE) :]) @ self.picture))
        except Exception as exc:
            log.info("the voice was not compared (%s)", type(exc).__name__)
            return True, 1.0
        return like >= level, like

    def begin(self) -> None:
        """A new set of samples; the old ones are taken away."""
        self.folder.mkdir(parents=True, exist_ok=True)
        for old in self.folder.glob("sample_*.wav"):
            old.unlink()
        self.count = 0

    def add(self, pcm16: np.ndarray) -> int:
        """One more sample; how many there are now."""
        self.count += 1
        with wave.open(str(self.folder / f"sample_{self.count:02d}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(np.asarray(pcm16, np.int16).tobytes())
        return self.count

    def samples(self) -> list[np.ndarray]:
        sounds = []
        for file in sorted(self.folder.glob("sample_*.wav")):
            with wave.open(str(file), "rb") as w:
                sounds.append(np.frombuffer(w.readframes(w.getnframes()), np.int16))
        return sounds

    def next(self) -> str:
        """What the sign says while he gives the samples."""
        return f'Say "Jarvis" and a short request ({self.count} of {SAMPLES} done)'

    def finish(self, spotter=None) -> str:
        """The picture of his voice from the samples, and what JARVIS says
        about it. `spotter`: a name spotter of its own, to measure how sure it
        is of the name in his voice."""
        sounds = self.samples()
        if len(sounds) < 3:
            return "I need more of your voice. Say: Jarvis, learn my voice"
        seen = np.stack([self.embed(sound) for sound in sounds])
        like = alike(seen)
        good = like >= np.median(like) - 0.25  # one unlike the rest was somebody else, or a noise
        if not good.all() and good.sum() >= 3:
            seen = seen[good]
            like = alike(seen)
        if np.median(like) < UNEVEN:
            log.info("his voice was not learned: the samples are %.2f to %.2f alike", like.min(), like.max())
            return "I could not learn your voice: it was too noisy. Try again where it is quiet"
        picture = seen.mean(axis=0)
        self.picture = (picture / (np.linalg.norm(picture) or 1.0)).astype(np.float32)
        self.level = float(min(CEILING, max(FLOOR, like.min() - MARGIN)))
        self.only = True
        more = {"samples": len(seen), "alike": [round(float(v), 3) for v in like]}
        log.info(
            "his voice: %d samples, %.2f to %.2f alike, asked for %.2f", len(seen), like.min(), like.max(), self.level
        )
        if spotter is not None:
            try:
                peaks, usual = name_peaks(sounds, spotter), float(spotter.sure)
                self.name_sure = name_level(peaks, usual)
                more["peaks"] = [round(v, 3) for v in peaks]
                heard = sum(v >= usual for v in peaks)
                log.info(
                    "the name in his voice: heard at once in %d of %d; from %.2f on now",
                    heard,
                    len(peaks),
                    self.name_sure,
                )
            except Exception as exc:
                log.info("the name in his voice was not measured (%s)", type(exc).__name__)
        self.keep(**more)
        return "I know your voice now, and I listen only to you. To end that, say: Jarvis, listen to everyone"

    def listen_to(self, only: bool) -> str:
        if only and not self.known:
            return "I do not know your voice yet. Say: Jarvis, learn my voice"
        self.only = only
        self.keep()
        return "I listen only to you now" if only else "I listen to everyone now"

    def forget(self) -> str:
        for old in [*self.folder.glob("sample_*.wav"), self.folder / "voice.json"]:
            try:
                old.unlink()
            except OSError:
                pass
        self.picture, self.only, self.name_sure, self.count = None, False, None, 0
        return "I forgot your voice. I listen to everyone"
