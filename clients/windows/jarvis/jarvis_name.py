"""Hears the name "Jarvis" while the user is still speaking, over a song or a
video too, so that the sound can be paused at once (jarvis_quiet.py).

Every 80 ms of the microphone goes through Google's small speech network
(openWakeWord's `melspectrogram.onnx` and `embedding_model.onnx`, about 3 ms
of one processor core), and a small network of our own (`jarvis_name.npz`)
says how much the last 1.3 s sound like the name at their end. What was said
is still for Whisper: this only says when. Nothing is stored.
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

log = logging.getLogger("jarvis")
CHUNK = 1280  # 80 ms at 16 kHz
FRAMES = 16  # how many of them the network sees
PAUSE = 12  # after the name, about 1 s in which it is not heard again
HERE = Path(__file__).resolve().parent


class Spotter:
    def __init__(self, speech: Path = HERE / "name", name: Path = HERE / "jarvis_name.npz"):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        options.log_severity_level = 3
        self.mel, self.embed = (
            ort.InferenceSession(str(speech / f), options, providers=["CPUExecutionProvider"])
            for f in ("melspectrogram.onnx", "embedding_model.onnx")
        )
        self.names = [m.get_inputs()[0].name for m in (self.mel, self.embed)]
        with np.load(name, allow_pickle=False) as net:
            self.net = {k: net[k].astype(np.float32) for k in net.files}
        self.sure = float(self.net["sure"])
        self.sound = np.zeros(CHUNK + 480, np.float32)
        self.mels = np.full((76, 32), -4.0, np.float32)
        self.seen = np.zeros((FRAMES, 96), np.float32)
        self.left = np.zeros(0, np.int16)
        self.rest = FRAMES  # nothing is heard before it has seen this much
        self.score = 0.0

    def feed(self, pcm16: np.ndarray) -> bool:
        """Any amount of 16 kHz sound in; True: the name was just said."""
        self.left = np.concatenate([self.left, pcm16])
        said = False
        while len(self.left) >= CHUNK:
            chunk, self.left = self.left[:CHUNK], self.left[CHUNK:]
            said = self._step(chunk) or said
        return said

    def _step(self, chunk: np.ndarray) -> bool:
        self.sound = np.concatenate([self.sound[-480:], chunk.astype(np.float32)])
        mel = self.mel.run(None, {self.names[0]: self.sound[None]})[0].reshape(-1, 32) / 10 + 2
        self.mels = np.concatenate([self.mels, mel])[-76:]
        now = self.embed.run(None, {self.names[1]: self.mels[None, :, :, None]})[0].reshape(1, 96)
        self.seen = np.concatenate([self.seen[1:], now])
        self.score = score(self.seen[None], self.net)[0]
        if self.rest:
            self.rest -= 1
            return False
        if self.score < self.sure:
            return False
        self.rest = PAUSE
        return True


class Even:
    """The microphone's blocks at 16 kHz, without a jump from one to the next."""

    def __init__(self, rate: int, to: int = 16_000):
        self.step, self.at, self.last = rate / to, 0.0, np.zeros(1)

    def feed(self, x: np.ndarray) -> np.ndarray:
        if self.step == 1.0:
            return x
        x = np.concatenate([self.last, x])
        t = np.arange(self.at, len(x) - 1, self.step)
        self.at = (t[-1] + self.step if len(t) else self.at) - (len(x) - 1)
        self.last = x[-1:]
        return np.interp(t, np.arange(len(x)), x).astype(np.int16)


def score(seen: np.ndarray, net: dict[str, np.ndarray]) -> np.ndarray:
    """How sure it is of the name (0 to 1), for (n, FRAMES, 96) features."""
    x = (seen - net["mean"]) / net["std"]
    x = np.maximum(x @ net["w0"] + net["b0"], 0).reshape(len(seen), -1)
    x = np.maximum(x @ net["w1"] + net["b1"], 0)
    return 1 / (1 + np.exp(-np.clip((x @ net["w2"] + net["b2"])[:, 0], -30, 30)))
