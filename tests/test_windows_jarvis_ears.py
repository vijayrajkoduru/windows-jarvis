"""The wake-word listener (clients/windows/jarvis): what counts as a task, and
what the on-screen sign says. Needs numpy, which only the listener uses."""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("numpy")
PATH = Path(__file__).resolve().parents[1] / "clients/windows/jarvis/jarvis_ears.py"
spec = importlib.util.spec_from_file_location("jarvis_ears", PATH)
ears = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ears)


class FakeSign(ears.NoSign):
    def __init__(self):
        self.seen = []

    def show(self, state, text):
        self.seen.append((state, text))

    def idle(self):
        self.seen.append(("idle", ""))


def hear(monkeypatch, *texts, reply=None):
    """Each text through a listener; the sign's states and the requests sent."""
    sent = []

    def control(op, **args):
        sent.append((op, args.get("text")))
        if isinstance(reply, Exception):
            raise reply
        return reply or {"value": "ok"}

    monkeypatch.setattr(ears, "control", control)
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    sign = FakeSign()
    jarvis = ears.Jarvis(sign=sign)
    for text in texts:
        monkeypatch.setattr(ears, "transcribe", lambda pcm, text=text: text)
        jarvis.hear(None)
    return [s for s, _ in sign.seen if s != "thinking"], sent, sign.seen


def test_the_wake_word_starts_a_task_and_the_sign_says_so(monkeypatch):
    states, sent, seen = hear(monkeypatch, "Jarvis, open Notepad.")
    assert (states, sent) == (["sent"], [("run_task", "open Notepad")])
    assert seen[-1][1] == "On it: open Notepad"


@pytest.mark.parametrize("wake", ["Jarvis.", "Hey Jarvis", "Hello Jarvis!", "Garvis"])
def test_the_name_alone_waits_for_the_task(monkeypatch, wake):
    states, sent, _ = hear(monkeypatch, wake, "Hello Jarvis", "Open Chrome.")
    assert (states, sent) == (["wake", "wake", "sent"], [("run_task", "Open Chrome")])


def test_other_speech_is_dropped_and_the_sign_says_how_to_start(monkeypatch):
    states, sent, _ = hear(monkeypatch, "Please pass the water.", "Thank you.", "[BLANK_AUDIO]")
    assert (states, sent) == (["missed", "idle", "idle"], [])


def test_noise_after_the_name_keeps_waiting(monkeypatch):
    states, sent, _ = hear(monkeypatch, "Jarvis", "[noise]", "open Chrome")
    assert (states, sent) == (["wake", "wake", "sent"], [("run_task", "open Chrome")])


def test_a_task_cut_off_in_the_middle_waits_for_its_end(monkeypatch):
    states, sent, seen = hear(monkeypatch, "Jarvis, open Notepad and type", "hello Vijay Kumar.")
    assert (states, sent) == (["wake", "sent"], [("run_task", "open Notepad and type hello Vijay Kumar")])
    assert seen[1][1] == "Go on: open Notepad and type\u2026"
    # The name starts over; a stop drops what was begun.
    assert hear(monkeypatch, "Jarvis, search for", "Jarvis, open Chrome")[1] == [("run_task", "open Chrome")]
    assert hear(monkeypatch, "Jarvis, search for", "stop")[1] == [("stop", None)]


@pytest.mark.parametrize("task", ["zoom in", "turn the sound on", "close that", "what is this called", "click search"])
def test_a_finished_task_is_not_held_back(monkeypatch, task):
    assert hear(monkeypatch, f"Jarvis, {task}.")[1] == [("run_task", task)]


def test_stop_and_a_closed_app_are_shown(monkeypatch):
    assert hear(monkeypatch, "Jarvis, stop.")[:2] == (["stopped"], [("stop", None)])
    for reply in (FileNotFoundError(), ConnectionRefusedError(), {"offline": True}, {"error": "x"}):
        assert hear(monkeypatch, "Jarvis, open Chrome", reply=reply)[0] == ["error"]


def test_a_silent_speech_server_is_shown(monkeypatch):
    sign = FakeSign()

    def down(pcm):
        raise OSError

    monkeypatch.setattr(ears, "transcribe", down)
    assert ears.Jarvis(sign=sign).hear(None) is None
    assert sign.seen[-1] == ("error", "Speech recognition is not running")
