"""The wake-word listener (clients/windows/jarvis): what counts as a task, and
what the on-screen sign says. Needs numpy, which only the listener uses."""

import ctypes
import importlib.util
import sys
from pathlib import Path

import pytest

pytest.importorskip("numpy")
PATH = Path(__file__).resolve().parents[1] / "clients/windows/jarvis/jarvis_ears.py"
sys.path.insert(0, str(PATH.parent))
spec = importlib.util.spec_from_file_location("jarvis_ears", PATH)
ears = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ears)
win = ears.jarvis_windows


@pytest.fixture(autouse=True)
def nothing_of_this_pc(tmp_path, monkeypatch):
    """Not the names and the screen of whoever runs the tests."""
    monkeypatch.setattr(ears, "SCREEN_FILE", tmp_path / "screen.txt")
    monkeypatch.setattr(ears, "NAMES_FILE", tmp_path / "no-names.json")


class FakeSign(ears.NoSign):
    def __init__(self):
        self.seen = []

    def show(self, state, text):
        self.seen.append((state, text))

    def idle(self):
        self.seen.append(("idle", ""))


class Now:
    """A thread that runs at once."""

    def __init__(self, target, args, daemon):
        self.start = lambda: target(*args)


class Telugu:
    """The Telugu recogniser: what it writes for each stretch of speech."""

    def __init__(self, *heard):
        self.heard = list(heard)

    def hear(self, pcm):
        return self.heard.pop(0) if self.heard else ""


def hear(monkeypatch, *texts, reply=None, telugu=(), sure=0.9):
    """Each text through a listener; the sign's states and the requests sent."""
    sent = []

    def control(op, **args):
        sent.append((op, args.get("text")))
        if isinstance(reply, Exception):
            raise reply
        return reply or {"value": "ok"}

    monkeypatch.setattr(ears, "control", control)
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    sign = FakeSign()
    jarvis = ears.Jarvis(sign=sign, telugu=Telugu(*telugu))
    for text in texts:
        monkeypatch.setattr(ears, "transcribe", lambda pcm, text=text: (text, sure))
        jarvis.hear(None)
    return [s for s, _ in sign.seen if s != "thinking"], sent, sign.seen


def test_the_wake_word_starts_a_task_and_the_sign_says_so(monkeypatch):
    states, sent, seen = hear(monkeypatch, "Jarvis, open Notepad.")
    assert (states, sent) == (["sent"], [("run_task", "open Notepad")])
    assert seen[-1][1] == "On it: open Notepad"


@pytest.mark.parametrize("noise", ["*sad music*", "V", "[static]", "(water rushing)"])
def test_what_whisper_writes_for_noise_is_no_task(monkeypatch, noise):
    assert hear(monkeypatch, "Jarvis", noise)[1] == []


def test_a_sentence_whisper_repeats_is_not_done(monkeypatch):
    said = "Jarvis, open YouTube and search for Vijju Kitchen. "
    assert hear(monkeypatch, said * 12)[:2] == (["missed"], [])
    assert len(hear(monkeypatch, "Jarvis, type no. no.")[1]) == 1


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


DONE = {"value": {"task_id": 1, "state": "done"}}


def test_a_task_that_did_not_finish_is_shown(monkeypatch):
    failed = {"value": {"task_id": 1, "state": "stopped", "title": "open Foo"}}
    states, _, seen = hear(monkeypatch, "Jarvis, open Foo", reply=failed)
    assert states == ["sent", "error"] and seen[-1][1] == "Could not finish: open Foo"
    assert hear(monkeypatch, "Jarvis, open Foo", reply=DONE)[0] == ["sent"]
    assert hear(monkeypatch, "Jarvis, stop", reply=failed)[0] == ["stopped"]


@pytest.mark.parametrize("front", [True, False])
def test_open_and_type_needs_no_model_once_the_app_is_in_front(monkeypatch, front):
    monkeypatch.setattr(ears, "wait_in_front", lambda app, go_on: front and app == "Notepad")
    _, sent, _ = hear(monkeypatch, 'Jarvis, can you open Notepad and type say "hi" to Vijay.', reply=DONE)
    typed = "type \"say 'hi' to Vijay\"" + ("" if front else " in Notepad")
    assert sent == [("run_task", "open Notepad"), ("run_task", typed)]


def test_nothing_is_typed_when_the_app_did_not_open(monkeypatch):
    monkeypatch.setattr(ears, "wait_in_front", lambda app, go_on: pytest.fail("not opened"))
    stopped = {"value": {"task_id": 1, "state": "stopped"}}
    assert hear(monkeypatch, "Jarvis, open Notepad and type hello", reply=stopped)[1] == [("run_task", "open Notepad")]


@pytest.mark.parametrize(
    "task",
    [
        "open Word and write a letter to my bank",
        "open Notepad and type hello and then save it",
        "open Chrome and search for cats",
        "open Notepad and write something funny",
    ],
)
def test_writing_to_compose_and_more_steps_go_to_the_model(monkeypatch, task):
    assert hear(monkeypatch, f"Jarvis, {task}.")[1] == [("run_task", task)]


def test_the_app_counts_as_in_front_only_once_it_stays_there(monkeypatch):
    windows = iter([(1, "inbox chrome"), (2, "untitled - notepad notepad"), (3, "new - notepad notepad")])
    last = []

    def in_front():
        last[:] = [next(windows, last[0] if last else None)]
        return last[0]

    monkeypatch.setattr(ears, "in_front", in_front)
    assert ears.wait_in_front("Notepad", lambda: True, timeout=3, steady=0.15) and last == [
        (3, "new - notepad notepad")
    ]
    assert not ears.wait_in_front("Paint", lambda: True, timeout=0.3, steady=0.1)
    assert not ears.wait_in_front("Notepad", lambda: False)


def test_a_task_cut_off_in_the_middle_waits_for_its_end(monkeypatch):
    monkeypatch.setattr(ears, "wait_in_front", lambda app, go_on: True)
    states, sent, seen = hear(monkeypatch, "Jarvis, open Notepad and type", "hello Vijay Kumar.", reply=DONE)
    assert (states, sent) == (
        ["wake", "sent"],
        [("run_task", "open Notepad"), ("run_task", 'type "hello Vijay Kumar"')],
    )
    assert seen[1][1] == "Go on: open Notepad and type\u2026"
    # The name starts over; a stop drops what was begun.
    assert hear(monkeypatch, "Jarvis, search for", "Jarvis, open Chrome")[1] == [("run_task", "open Chrome")]
    assert hear(monkeypatch, "Jarvis, search for", "stop")[1] == [("stop", None)]


@pytest.mark.parametrize("task", ["zoom in", "turn the sound on", "close that", "what is this called", "click search"])
def test_a_finished_task_is_not_held_back(monkeypatch, task):
    assert hear(monkeypatch, f"Jarvis, {task}.")[1] == [("run_task", task)]


@pytest.mark.parametrize(
    "said, place, what",
    [
        ("keep File Explorer on the right side", "right", "File Explorer"),
        ("keep the file explorer in right side", "right", "the file explorer"),
        ("keep the browser one side", "left", "the browser"),
        ("keep the home explorer in another segment", "other", "the home explorer"),
        ("Give this phone in another side", "other", ""),
        ("move this to the left", "left", ""),
        ("put WhatsApp on the left half of the screen", "left", "WhatsApp"),
        ("can you move this window to the other screen", "screen", ""),
        ("maximize this", "full", ""),
        ("maximise", "full", ""),
        ("make Chrome full screen", "full", "Chrome"),
        ("minimize the browser", "hide", "the browser"),
        ("keep right side", "right", ""),
        ("hit the final explorer right side. Hit it", "right", "the final explorer"),
        ("Max-Mace wants a browser", "full", "wants a browser"),
        ("Maxima is once a browser", "full", "is once a browser"),
        ("keep right side, find Explorer", "right", "find Explorer"),
        ("close the file explorer", "close", "the file explorer"),
        ("can you close Notepad please", "close", "Notepad"),
    ],
)
def test_window_commands_are_understood(said, place, what):
    assert win.parse(said) == (place, what)


@pytest.mark.parametrize(
    "said",
    [
        "open Notepad",
        "put some music on",
        "move the file to Documents",
        "send a message to Anna",
        "turn right",
        "hit the left side",
        "hit the right arrow",
        "close all browsers except WhatsApp",
        "close this",
        "close this tab",
        "close the file",
        "close Word and open Excel",
        "close",
    ],
)
def test_other_commands_are_not_window_commands(said):
    assert win.parse(said) is None


def test_a_window_is_found_by_the_name_people_use():
    assert win.wanted("the home explorer", "Home - File Explorer", "explorer")
    assert win.wanted("File Explorer", "Home", "explorer")
    assert win.wanted("the browser", "YouTube - Profile 1", "msedge")
    assert win.wanted("WhatsApp", "WhatsApp", "ApplicationFrameHost")
    assert not win.wanted("the browser", "Browser notes", "notepad")
    assert not win.wanted("the window", "Anything", "any")


def test_the_halves_of_a_screen():
    work = (1920, 0, 3840, 1040)
    assert win.slot("left", work, work) == (1920, 0, 2880, 1040)
    assert win.slot("right", work, work) == win.slot("other", work, work) == (2880, 0, 3840, 1040)
    assert win.slot("other", work, (2880, 0, 3840, 1040)) == (1920, 0, 2880, 1040)
    # wider than half, at the right edge: still the right side
    assert win.slot("other", work, (2638, 0, 3840, 1040)) == (1920, 0, 2880, 1040)


def test_a_window_is_fitted_until_it_is_where_it_was_asked(monkeypatch):
    """Windows enlarges an old program whose invisible border touches a screen
    with another scale: then the window stays wholly inside its own."""
    work, box = (0, 0, 1920, 1020), [300, 200, 800, 500]
    d = object.__new__(win.Desktop)

    def set_pos(_h, _after, x, y, w, t, flags):
        if flags & 1:  # only moved
            w, t = box[2] - box[0], box[3] - box[1]
        elif x + w > 1920:
            w, t = w * 3 // 2, t * 5 // 4
        box[:] = [x, y, x + w, y + t]

    d.user32 = type("U", (), {"SetWindowPos": staticmethod(set_pos)})
    d._outer = lambda _h: tuple(box)
    d.seen = lambda _h: (box[0] + 9, box[1], box[2] - 9, box[3] - 9)
    monkeypatch.setattr(win.Desktop, "_until", staticmethod(lambda done, _timeout=0: done()))
    assert d._fit(1, (960, 0, 1920, 1020), work)
    assert d.seen(1) == (960, 0, 1911, 1011)


def test_this_is_the_window_under_a_taskbar_in_front():
    d = object.__new__(win.Desktop)
    d.user32 = type(
        "U",
        (),
        {"GetForegroundWindow": staticmethod(lambda: 9), "IsIconic": staticmethod(lambda h: h.value == 1)},
    )
    d.windows = lambda: [1, 2, 3]  # the first is minimized
    d.movable = lambda h: h != 9
    assert d.find("") == 2
    d.movable = lambda h: True
    assert d.find("") == 9


def test_the_sign_gives_the_front_back(monkeypatch):
    sign, given = object.__new__(ears.Sign), []
    sign.hwnd, sign.front = ctypes.c_void_p(5), 7
    monkeypatch.setattr(ears.ctypes.windll.user32, "SetForegroundWindow", lambda h: given.append(h.value))
    monkeypatch.setattr(ears, "foreground", lambda: 8)
    sign._give_back()
    assert given == []
    monkeypatch.setattr(ears, "foreground", lambda: 5)
    sign._give_back()
    assert given == [8]


def test_close_means_a_program_not_the_page_it_shows():
    d = object.__new__(win.Desktop)
    names = {1: ("(2) WhatsApp - Microsoft Edge", "msedge"), 2: ("Downloads - File Explorer", "explorer")}
    d.windows, d.names = lambda: list(names), names.get
    assert d.find_to_close("the file explorer") == 2
    assert d.find_to_close("the browser") == d.find_to_close("Edge") == 1
    assert d.find_to_close("WhatsApp") is None  # one tab: the model closes it
    assert d.find_to_close("Notepad") is None


class FakeDesktop:
    open_windows = {"": 1, "File Explorer": 2}
    moves = True
    placed = []

    def find(self, what):
        return self.open_windows.get(what)

    find_to_close = find

    def monitor(self, hwnd):
        return (0, 0, 1920, 1080)

    def describe(self):
        return ""  # one screen

    def place(self, hwnd, place):
        self.placed.append((hwnd, place))
        return self.moves


def test_a_window_command_runs_here_and_a_closed_window_goes_to_the_model(monkeypatch):
    monkeypatch.setattr(win, "Desktop", FakeDesktop)
    monkeypatch.setattr(FakeDesktop, "placed", [])
    assert hear(monkeypatch, "Jarvis, keep File Explorer on the right side.")[:2] == (["sent"], [])
    states, sent, seen = hear(monkeypatch, "Jarvis, keep this home", "on the left side")
    assert (states, sent) == (["wake", "sent"], []) and seen[1][1] == "Go on: keep this home\u2026"
    assert FakeDesktop.placed == [(2, "right"), (1, "left")]
    assert hear(monkeypatch, "Jarvis, keep Paint on the left")[1] == [("run_task", "keep Paint on the left")]
    monkeypatch.setattr(FakeDesktop, "moves", False)
    assert hear(monkeypatch, "Jarvis, maximize this")[0] == ["error"]
    monkeypatch.setattr(FakeDesktop, "open_windows", {})
    assert hear(monkeypatch, "Jarvis, maximize this")[:2] == (["error"], [])


def test_a_busy_app_says_how_to_stop_it(monkeypatch):
    for task in ("open Chrome", "open Notepad and type hello"):
        seen = hear(monkeypatch, f"Jarvis, {task}", reply={"error": "busy, stop the active task first"})[2]
        assert seen[-1] == ("error", 'Still busy. Say "Jarvis, stop" first')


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


@pytest.fixture
def names(tmp_path, monkeypatch):
    file = tmp_path / "names.json"
    file.write_text(
        '{"Anna Bakes": {"heard": "\\\\ban+a[\\\\s-]*ba[kc]es?\\\\b", "open": "https://example.com/anna"}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(ears, "NAMES_FILE", file)
    return ears.jarvis_links.Names(file)


TUBE, GOOGLE = ears.jarvis_links.YOUTUBE, ears.jarvis_links.GOOGLE


@pytest.mark.parametrize(
    "said, done",
    [
        ("open YouTube and search for fish curry", f"open {TUBE}fish+curry"),
        ("opened YouTube and searched for fish curry", f"open {TUBE}fish+curry"),
        ("Open, Browser, YouTube channel, fish curry", f"open {TUBE}fish+curry"),
        ("search YouTube for C++ & cats", f"open {TUBE}C%2B%2B+%26+cats"),
        ("search for cats on Google", f"open {GOOGLE}cats"),
        ("open the browser and search for tomato curry", f"open {GOOGLE}tomato+curry"),
        ("go to YouTube", "open YouTube"),
        ("go to example.com", "open example.com"),
        ("go to ana bakes", "open https://example.com/anna"),
        ("open browser, YouTube, Anna Bakes", "open https://example.com/anna"),
        # Here, in the app in front; more steps; not a page.
        ("search for cats", None),
        ("open YouTube and play the first video", None),
        ("open Word and write a letter", None),
        ("open Notepad", None),
        ("go to the next page", None),
    ],
)
def test_pages_and_searches_open_by_their_address(names, said, done):
    assert ears.jarvis_links.opens(names.right(said), names) == done


def test_a_search_is_sent_as_an_address_and_shown_as_said(monkeypatch, names):
    _, sent, seen = hear(monkeypatch, "Jarvis, open YouTube and search for cats.")
    assert sent == [("run_task", f"open {TUBE}cats")]
    assert seen[-1] == ("sent", "On it: open YouTube and search for cats")


def test_a_broken_names_file_is_not_used(tmp_path):
    file = tmp_path / "names.json"
    for text in ('{"A": {"heard": "("}}', "[1]", "{"):
        file.write_text(text, encoding="utf-8")
        assert ears.jarvis_links.Names(file).right("a b") == "a b"


@pytest.mark.parametrize(
    "said, place",
    [
        ("take the browser to left", "left"),
        ("move the browser to screen 1", "first"),
        ("keep this on the second screen", "second"),
        ("put it on the other screen", "screen"),
    ],
)
def test_a_window_goes_to_the_screen_by_its_number(said, place):
    assert win.parse(said)[0] == place


def test_what_is_opened_goes_to_the_screen_it_is_asked_for(monkeypatch, names):
    moved = []

    class Desktop:
        def find(self, what):
            return what

        def place(self, hwnd, place):
            moved.append((hwnd, place))
            return True

    monkeypatch.setattr(win, "Desktop", Desktop)
    _, sent, _ = hear(monkeypatch, "Jarvis, open YouTube, Anna Bakes in screen 1", reply=DONE)
    assert (sent, moved) == ([("run_task", "open https://example.com/anna")], [("browser", "first")])
    hear(monkeypatch, "Jarvis, open File Explorer on the second screen", reply=DONE)
    assert moved[-1] == ("File Explorer", "second")


ANNA = "https://www.youtube.com/@anna"


@pytest.mark.parametrize(
    "said, what, place",
    [
        ("in left side open VS Code", "open VS Code", "left"),
        ("open the VS code in left side", "open the VS code", "left"),
        ("open the VS Code left side in second screen", "open the VS Code", "second+left"),
        ("on the second screen, open Notepad on the right side", "open Notepad", "second+right"),
        ("in the browser screen, open left side VS code", "open VS code", "browser_screen+left"),
        ("open Notepad in HP monitor", "open Notepad", "second"),
        ("open Notepad on the laptop", "open Notepad", "first"),
        ("open Notepad in HP", "open Notepad", "second"),
        ("play a fish curry video in the HP monitor", "play a fish curry video", "second"),
        ("open HP Smart", "open HP Smart", ""),
        ("what is left", "what is left", ""),
        ("open the copyright page", "open the copyright page", ""),
    ],
)
def test_a_side_a_screen_or_both(said, what, place):
    assert win.on_screen(said) == (what, place)


@pytest.mark.parametrize(
    "said, done",
    [
        ("open it in second screen", ("second", "")),
        ("show me in second screen", ("second", "")),
        ("keep the browser on the left side of the second screen", ("second+left", "the browser")),
        ("keep the browser left side in HP monitor", ("second+left", "the browser")),
        ("keep the VS code left side", ("left", "the VS code")),
        ("move this to the HP monitor", ("second", "")),
        ("drag the browser to laptop", ("first", "the browser")),
    ],
)
def test_windows_go_to_a_side_of_a_screen(said, done):
    assert win.parse(said) == done


@pytest.mark.parametrize(
    "said, screen",
    [
        ("use the second screen", "second"),
        ("Open the second screen", "second"),
        ("always open everything on the HP monitor", "second"),
        ("remember only left screen", "left_screen"),
        ("use both screens", ""),
        ("open YouTube on the second screen", None),
        ("use the browser screen", None),
        ("close the second screen", None),
    ],
)
def test_one_screen_for_everything(said, screen):
    assert win.use(said) == screen


class Screens:
    """Two screens, the first at the left; every window is on the first."""

    moved: list = []
    on = {}
    full = False

    def __init__(self):
        self.user32 = None

    def find(self, what):
        return what

    def monitor(self, hwnd):
        return self.on.get(hwnd, (0, 0, 100, 100))

    def screen(self, hwnd, place):
        return {"first": (0, 0, 100, 100), "second": (100, 0, 200, 100)}.get(place)

    def place(self, hwnd, place, work=None):
        self.moved.append((hwnd, place, work))
        if place.startswith("second"):
            self.on[hwnd] = (100, 0, 200, 100)
        return True

    def is_full_screen(self, hwnd):
        return self.full

    def describe(self):
        return "Two screens: ..."


@pytest.fixture
def screens(monkeypatch):
    monkeypatch.setattr(Screens, "moved", [])
    monkeypatch.setattr(Screens, "on", {})
    monkeypatch.setattr(win, "Desktop", Screens)
    return Screens


def test_everything_opens_on_the_chosen_screen(monkeypatch, screens):
    says = ["Jarvis, use the second screen", "Jarvis, open Notepad", "Jarvis, open Notepad", "Jarvis, open YouTube"]
    _, sent, seen = hear(monkeypatch, *says, reply=DONE)
    assert seen[1] == ("sent", "OK: I open things on the second screen")
    assert [text for _, text in sent] == ["open Notepad", "open Notepad", "open YouTube"]
    assert screens.moved == [("Notepad", "second", None), ("YouTube", "second", None)], "one that is there stays"
    screens.moved.clear()
    hear(monkeypatch, "Jarvis, open Word", reply=DONE)
    assert screens.moved == [("Word", "second", None)], "also after a restart"
    hear(monkeypatch, "Jarvis, use both screens", "Jarvis, open Excel", reply=DONE)
    assert len(screens.moved) == 1


def test_the_other_side_is_next_to_the_window_just_placed(monkeypatch, screens):
    hear(
        monkeypatch,
        "Jarvis, keep the browser right side in second screen",
        "Jarvis, open VS Code in left side",
        "Jarvis, keep Notepad on the left side",
        reply=DONE,
    )
    right = (100, 0, 200, 100)
    assert screens.moved == [
        ("the browser", "second+right", None),
        ("VS Code", "left", right),
        ("Notepad", "left", None),
    ]


def test_the_model_is_told_what_is_on_which_screen(monkeypatch, screens):
    _, sent, _ = hear(monkeypatch, "Jarvis, click the photo at the left side of the page")
    assert sent == [("run_task", "click the photo at the left side of the page\n(Two screens: ...)")]
    assert hear(monkeypatch, "Jarvis, click the photo")[1] == [("run_task", "click the photo")]


def test_the_video_in_front_goes_full_screen(monkeypatch, screens, names):
    monkeypatch.setattr(ears, "foreground", lambda: "youtube")
    monkeypatch.setattr(ears, "wait_in_front", lambda *a: True)
    for said in ("play the video in full screen", "full screen", "Full stream"):
        assert hear(monkeypatch, f"Jarvis, {said}", reply=DONE)[1] == [("run_task", "press f")]
    assert hear(monkeypatch, "Jarvis, exit full screen", reply=DONE)[1] == [], "it is not in full screen"
    monkeypatch.setattr(screens, "full", True)
    assert hear(monkeypatch, "Jarvis, exit full screen", reply=DONE)[1] == [("run_task", "press f")]
    assert hear(monkeypatch, "Jarvis, full screen", reply=DONE)[1] == []
    assert not screens.moved
    monkeypatch.setattr(screens, "find", lambda self, what: None if what == "youtube" else 7)
    hear(monkeypatch, "Jarvis, full screen", reply=DONE)
    assert screens.moved == [(7, "full", None)], "no video: the window"


@pytest.mark.parametrize(
    "said, done",
    [
        ("నోట్ ప్యాడ్ ని రెండో స్క్రీన్ లో ఎడమ వైపు ఓపెన్ చేయి", "open Notepad on the left side on the second screen"),
        ("నోట్ ప్యాడ్ ఎడమ వైపు ఓపెన్ చేయి", "open Notepad on the left side"),
        ("రెండో స్క్రీన్ లో ఎడమ వైపు నోట్ ప్యాడ్ ఓపెన్ చేయి", "open Notepad on the left side on the second screen"),
        ("బ్రౌజర్ ని హెచ్పీ మానిటర్ లో కుడి వైపు పెట్టు", "keep browser on the right side on the second screen"),
        ("హెచ్ పి స్క్రీన్ లో నోట్ ప్యాడ్ ఓపెన్ చేయి", "open Notepad on the second screen"),
        ("ల్యాప్టాప్ లో నోట్ ప్యాడ్ ఓపెన్ చేయి", "open Notepad on the first screen"),
        ("రెండో స్క్రీన్ వాడు", "use the second screen"),
        ("రెండో స్క్రీన్ ఓపెన్ చేయి", "use the second screen"),
        ("స్టార్ట్ మెనూలో నోట్ ప్యాడ్ ఓపెన్ చేయి", "open Notepad"),
        ("ఫుల్ స్క్రీన్ చూపించు", "full screen"),
        ("ఫల్ స్క్రీన్ ఆఫ్ చేయ", "exit full screen"),
    ],
)
def test_screens_in_telugu(said, done):
    assert ears.jarvis_telugu.command(said) == done


def test_the_name_said_twice_is_still_the_name():
    assert ears.as_command("Omer, Jarvis, open it in second screen") == "open it in second screen"
    assert ears.as_command("skip the ad Jarvis") == "skip the ad"
    assert ears.as_command("in start menu, open Notepad") == "open Notepad"


@pytest.fixture
def channel(tmp_path, monkeypatch):
    """One known name, which is a YouTube channel."""
    file = tmp_path / "channel.json"
    heard = "\\bann?a\\s+kitchen\\b|\u0c05\u0c28\u0c4d\u0c28 \u0c15\u0c3f\u0c1a[^ ]*"
    file.write_text(ears.json.dumps({"Anna Kitchen": {"heard": heard, "open": ANNA}}), encoding="utf-8")
    monkeypatch.setattr(ears, "NAMES_FILE", file)
    return ears.jarvis_links.Names(file)


@pytest.mark.parametrize(
    "said, what, place",
    [
        ("open YouTube on the right screen", "open YouTube", "right_screen"),
        ("open the browser in left screen", "open the browser", "left_screen"),
        ("on the right side screen, open YouTube", "open YouTube", "right_screen"),
        ("open right side screen, YouTube channel browser", "open YouTube channel browser", "right_screen"),
        ("open YouTube and search for second screen setup", "open YouTube and search for second screen setup", ""),
        ("remember only left screen", "remember only", "left_screen"),
        ("left screen is dark", "left screen is dark", ""),
    ],
)
def test_the_screen_a_command_names(said, what, place):
    assert win.on_screen(said) == (what, place)


@pytest.mark.parametrize(
    "place, count, goes_to",
    [("left_screen", 2, (-1920, 0, 0, 1040)), ("right_screen", 2, (0, 0, 1536, 816)), ("right_screen", 1, None)],
)
def test_left_and_right_screens_are_where_they_stand(place, count, goes_to):
    screens = [(0, 0, 1536, 816), (-1920, 0, 0, 1040)][:count]

    class Two(win.Desktop):
        def __init__(self):
            pass

        def monitor(self, hwnd):
            return screens[0]

    desktop = Two()

    class User32:
        def GetMonitorInfoW(self, screen, info):
            box = screens[screen.value - 1]
            r = info._obj.work
            r.left, r.top, r.right, r.bottom = box

        def EnumDisplayMonitors(self, dc, clip, each, data):
            for i in range(count):
                each(i + 1, None, None, None)

    desktop.user32 = User32()
    assert desktop.screen(7, place) == goes_to


@pytest.mark.parametrize(
    "said, done",
    [
        ("open YouTube channel", f"open {ANNA}"),
        ("open my channel", f"open {ANNA}"),
        ("YouTube channel", f"open {ANNA}"),
        ("Anna Kitchen, YouTube channel", f"open {ANNA}"),
        ("YouTube channel, Anna Kitchen", f"open {ANNA}"),
        ("Anna Kitchen is nice", None),
        ("YouTube is slow", None),
        ("open YouTube", "open YouTube"),
        ("open YouTube channel tomato curry", f"open {TUBE}tomato+curry"),
    ],
)
def test_the_users_own_channel(channel, said, done):
    assert ears.jarvis_links.opens(said, channel) == done


@pytest.mark.parametrize(
    "said, done",
    [
        ("play a fish curry video", ("fish curry", "", True)),
        ("play tomato curry videos on YouTube", ("tomato curry", "", True)),
        ("play the tomato rasam video from Anna Kitchen", ("tomato rasam", "Anna Kitchen", True)),
        ("open YouTube, go to Anna Kitchen, play a video", ("", "Anna Kitchen", True)),
        ("open YouTube channel, Anna Kitchen, play a video. Ciao, bye", ("", "Anna Kitchen", True)),
        ("play the latest video in Anna Kitchen", ("", "Anna Kitchen", True)),
        ("open a tab and go to Anna Kitchen channel and play any video from that channel", ("", "Anna Kitchen", True)),
        ("open YouTube and search for cats and play a video", ("cats", "", True)),
        ("open YouTube and play a video", ("", "", True)),
        ("play a video", ("", "", True)),
        ("play Tomato Rasam", ("Tomato Rasam", "", False)),
        ("play the next video", None),
        ("play this video", None),
        ("play the video", None),  # the one in front
        ("play YouTube channel", None),
        ("open the tomato rasam in Anna Kitchen", ("tomato rasam", "Anna Kitchen", True)),
        ("open Notepad in the second folder", None),
        ("play", None),
        ("play some music", None),
        ("play of the browser history", None),
        ("open Spotify and play some jazz", None),
        ("open YouTube", None),
    ],
)
def test_the_video_that_was_asked_for(channel, said, done):
    asked = ears.jarvis_links.video(said, channel)
    assert asked == (done and (*done, False)), "not in full screen"


def test_without_a_channel_of_their_own_it_is_youtube(names):
    assert ears.jarvis_links.opens("open YouTube channel", names) == "open YouTube"


Video = ears.jarvis_videos.Video
MINE = [
    Video("rasam000001", "టమాటా రసం | Tomato Rasam in Telugu | Anna Kitchen"),
    Video("fish0000001", "నెల్లూరు చేపల పులుసు | Nellore Chepala Pulusu | Hot Rice"),
    Video("mutton00001", "మటన్ కర్రీ | Pressure Cooker Mutton Curry | Anna Kitchen"),
]
OTHERS = [Video("other000001", "Fish curry the easy way", "Someone"), Video("egg00000001", "Egg fry", "Anna Kitchen")]


def play(monkeypatch, *said, mine=MINE, found=OTHERS, **kw):
    """What the app is asked to do for each thing `said`, with these videos on YouTube."""
    asked = []

    def fetch(address):
        asked.append(address)
        return mine if address == f"{ANNA}/videos" else found

    monkeypatch.setattr(ears.jarvis_videos.Finder.__init__, "__defaults__", (fetch,))
    _, sent, seen = hear(monkeypatch, *said, reply={"value": {"task_id": 1, "state": "done"}}, **kw)
    return [text for op, text in sent if op == "run_task"], seen, asked


WATCH = "open https://www.youtube.com/watch?v="


@pytest.mark.parametrize(
    "said, opened",
    [
        ("Jarvis, open Anna Kitchen, play the mutton curry video", "mutton00001"),
        ("Jarvis, play the Chappal Pustan video in Anna Kitchen", "fish0000001"),
        ("Jarvis, play Nalur Chappal Pustan", "fish0000001"),  # the user's own, so it must be meant
        ("Jarvis, play the egg fry video from Anna Kitchen", "egg00000001"),  # older than the list: searched
        ("Jarvis, open YouTube, go to Anna Kitchen, play a video", "rasam000001"),  # the newest
        ("Jarvis, play a fish curry video", "other000001"),
        ("Jarvis, play the fish curry video in Anna Kitchen", "fish0000001"),
        ("Jarvis, play Anna Kitchen Chapel producer video", "fish0000001"),
        ("Jarvis, open the Loori Chaperpulsu in Anna Kitchen", "fish0000001"),
        ("Jarvis, open YouTube and go to Anna Kitchen, near video", "rasam000001"),
    ],
)
def test_the_video_itself_is_opened(monkeypatch, channel, said, opened):
    assert play(monkeypatch, said)[0] == [WATCH + opened]


def test_a_video_is_asked_for_in_telugu(monkeypatch, channel):
    said = "జార్విస్ అన్న కిచెన్ ఛానల్ ఓపెన్ చేసి నెల్లూరు చేపలకు పలిసు వీడియో ప్లే చేయ"
    tasks, seen, _ = play(monkeypatch, "Jarvis, anna kitchen.", telugu=[said])
    assert tasks == [WATCH + "fish0000001"]
    assert ("sent", "Playing: నెల్లూరు చేపల పులుసు") in seen


def test_after_the_channel_is_opened_a_video_is_one_of_its(monkeypatch, channel):
    tasks, _, asked = play(monkeypatch, "Jarvis, open my channel", "Jarvis, play a video", "Jarvis, play a video")
    assert tasks == [f"open {ANNA}", WATCH + "rasam000001", WATCH + "fish0000001"], "another one each time"
    assert asked == [f"{ANNA}/videos"], "the list is kept"
    assert play(monkeypatch, "Jarvis, play a video")[0] == ["play a video"], "no channel: the page in front"


def test_a_video_that_is_not_found_is_left_to_the_model(monkeypatch, channel):
    tasks, *_ = play(monkeypatch, "Jarvis, play the prawn biryani video from Anna Kitchen", found=OTHERS[:1])
    assert tasks[0] == f"open {ANNA}/videos" and 'about "prawn biryani"' in tasks[1], "never another channel's video"
    assert play(monkeypatch, "Jarvis, play Chess")[0] == ["play Chess"], "maybe not a video"
    tasks, *_ = play(monkeypatch, "Jarvis, play a fish curry video", mine=[], found=[])
    assert tasks[0] == f"open {TUBE}fish+curry" and "click one video" in tasks[1]


def test_a_video_goes_to_the_screen_it_is_asked_for(monkeypatch, channel):
    moved = []
    monkeypatch.setattr(ears.Jarvis, "to_screen", lambda self, cmd, screen, go_on: moved.append(screen))
    assert play(monkeypatch, "Jarvis, play a fish curry video in screen 1")[0] == [WATCH + "other000001"]
    assert moved == ["first"]


def test_youtube_that_cannot_be_read_is_no_error(monkeypatch, channel):
    def down(address):
        raise OSError

    assert ears.jarvis_videos.Finder(down).find("fish curry", ANNA) is None


@pytest.mark.parametrize("said", ["fish curry", "tomato curry", "chicken biryani", "మటన్ బిర్యానీ", "news", "music", "పాట"])
def test_a_video_that_only_sounds_a_little_alike_is_not_played(said):
    assert max(ears.jarvis_videos.alike(said, v.title) for v in MINE) < ears.jarvis_videos.SAME


def test_the_videos_of_a_youtube_page():
    data = {
        "a": [
            {"adSlotRenderer": {"videoRenderer": {"videoId": "advert00001", "title": {"simpleText": "Buy"}}}},
            {"videoRenderer": {"videoId": "first000001", "title": {"runs": [{"text": "One"}]}, "ownerText": {"runs": [{"text": "Anna"}]}}},
            {"reelShelfRenderer": {"videoRenderer": {"videoId": "short000001", "title": {"simpleText": "Short"}}}},
            {"lockupViewModel": {"contentType": "LOCKUP_CONTENT_TYPE_VIDEO", "contentId": "second00001",
                                 "metadata": {"lockupMetadataViewModel": {"title": {"content": "Two | Anna"}}}}},
            {"videoRenderer": {"videoId": "x&calc", "title": {"simpleText": "Not an id"}}},
        ]
    }  # fmt: skip
    page = f"<script>var ytInitialData = {ears.json.dumps(data)};</script>"
    videos = ears.jarvis_videos.read(page)
    assert videos == [Video("first000001", "One", "Anna"), Video("second00001", "Two | Anna", "")]
    assert videos[1].name == "Two" and ears.jarvis_videos.read("<html>") == []


@pytest.mark.parametrize(
    "said, done",
    [
        ("యూట్యూబ్ ఛానల్ ఓపెన్ చేయి", "open YouTube channel"),
        ("యూట్యూబ్ ఛానల్ లోపన్ చేయి", "open YouTube channel"),
        ("యూట్యూబ్ ఓపెన్ చేసి అన్న కిచెన్ ఓపెన్ చేయి", "open Anna Kitchen"),
        ("రైట్ సైడ్ స్క్రీన్లో యూట్యూబ్ ఛానల్ ఓపెన్ చేసి అన్న కిచెన్ ఓపెన్ చేయం", "open Anna Kitchen on the right screen"),
        ("యూట్యూబ్ ఛానల్ ఓపెన్ చేసి అన్న కిచెన్ లో వీడియో ప్లే చేయ", "play a video from Anna Kitchen"),
        (
            "రైట్ సైడ్ స్క్రీన్లో యూట్యూబ్ ఓపెన్ చేసి దాంట్లో అన్న కిచెన్ ఛానల్ ఓపెన్ చేసి ఒక వీడియో ప్లే చేయ",
            "play a video from Anna Kitchen on the right screen",
        ),
        ("ఎడమ స్క్రీన్ లో యూట్యూబ్ ఓపెన్ చేయి", "open YouTube on the left screen"),
        ("బ్రౌజర్ ని కుడి స్క్రీన్ లో పెట్టు", "keep browser on the right screen"),
        ("బ్రౌజర్ ని కుడి వైపు పెట్టు", "keep browser on the right side"),
        ("యూట్యూబ్ ఓపెన్ చేసి", None),  # goes on
        ("చేపలు పులుసు వీడియో ప్లే చేయం", "play the చేపలు పులుసు video"),
        ("యూట్యూబ్ లో టమాటా పప్పు వీడియో ప్లే చేయి", "play the టమాటా పప్పు video"),
        ("బ్రౌజర్ ఓపెన్ చేసి యూట్యూబ్ ఛానల్", "open YouTube channel"),
        ("మొదటి వీడియో ప్లే చేయి", None),  # on the page in front: the model
        ("ఈ వీడియో ప్లే చేయి", None),
        ("పాట ప్లే చేయి", None),
        ("వీడియో ఎడిటర్ ఓపెన్ చేయి", None),
        ("వీడియో ప్లే చేయి", "play a video"),
        ("యూట్యూబ్ ఛానల్ ఓపెన్ చేసి అన్న కిచెన్ ఛానల్లో చేపల పులుసు వీడియో ప్లే చేయ", "play the చేపల పులుసు video from Anna Kitchen"),
        ("అన్న కిచెన్ ఛానల్ ఓపెన్ చేసి దాంట్లో చేపలు పస్తూ వీడియో ప్లే చేయ", "play the చేపలు పస్తూ video from Anna Kitchen"),
        ("అన్న కిచెన్ ఛానల్లో చేపల పులుసు ఓపెన్ ప్లే చేయం", "play the చేపల పులుసు video from Anna Kitchen"),
        ("అన్న కిచెన్లో నెల్లూరు చేపలు పులుసు ఓపెన్ చేయ", "play the నెల్లూరు చేపలు పులుసు video from Anna Kitchen"),
        ("చేపల పులుసు వీడియో ప్రేన్ చేయం", "play the చేపల పులుసు video"),
        ("అన్న కిచెన్ ఛానల్ పెన్ చే", "open Anna Kitchen"),
        ("అన్న కిచెన్ లో ఉన్న", None),  # goes on
        ("న్యూటాబ్ ఓపెన్ చేసి అన్న కిచెన్ ఓపెన్ చేయి", "open Anna Kitchen"),
        ("అన్న కిచెన్ లో ఉన్న చేపల్ పులుసు వీడియో ప్లే చేడి", "play the చేపల్ పులుసు video from Anna Kitchen"),
        ("అన్న కిచెన్ వీడియో డౌన్లోడ్ చేసి ప్లే చేయి", None),
        ("మనకి రెండు స్క్రీన్లు ఉన్నాయి ఒకటి లెఫ్ట్ సైడ్ స్క్రీన్ ఒకటి రైట్ సైడ్ స్క్రీన్", None),
    ],
)
def test_a_page_asked_for_in_telugu_in_many_steps(channel, said, done):
    assert ears.jarvis_telugu.command(said, channel) == done


def test_a_piece_of_the_name_is_not_part_of_the_command():
    assert ears.jarvis_telugu.without_name("జావి రైట్ సైడ్ స్క్రీన్లో") == "రైట్ సైడ్ స్క్రీన్లో"
    assert ears.jarvis_telugu.without_name("వి పైకి స్క్రోల్ చేయ") == "పైకి స్క్రోల్ చేయ"
    assert ears.jarvis_telugu.without_name("వి ఎస్ కోడ్ ఓపెన్ చేయి") == "వి ఎస్ కోడ్ ఓపెన్ చేయి"


def test_the_sign_says_when_the_users_hands_stopped_a_task(monkeypatch):
    notes = [{"text": "stopped: the user used the mouse or keyboard"}]
    stopped = {"value": {"task_id": 1, "state": "stopped", "title": "x", "notes": notes}}
    assert hear(monkeypatch, "Jarvis, open Foo", reply=stopped)[2][-1][1].startswith("You clicked or typed")


def test_open_alone_waits_for_what_to_open(monkeypatch):
    assert hear(monkeypatch, "Jarvis, open", "Notepad")[1] == [("run_task", "open Notepad")]


te = ears.jarvis_telugu


@pytest.mark.parametrize(
    "said, done",
    [
        ("బ్రౌజర్ ఓపెన్ చేయి", "open browser"),
        ("వాట్సాప్ తెరువు", "open WhatsApp"),
        ("యూట్యూబ్ ఓపెన్ చై", "open YouTube"),
        ("ఫై ఎక్స్పోరర్ ఓపన్ చేయ", "open File Explorer"),
        ("బ్రౌజర్ సెకండ్ స్క్రీన్ లో ఓపెన్ చేయి", "open browser on the second screen"),
        ("ఫైల్ ఎక్స్ప్లోరర్ కుడివైపు పెట్టు", "keep File Explorer on the right side"),
        ("బౌజర్ ని ఎడమ వైపు ఉటి", "keep browser on the left side"),
        ("దీన్ని వేరే స్క్రీన్ లో పెట్టు", "keep this on the other screen"),
        ("ఫైల్ ఎక్స్ప్లోరర్ క్లోజ్ చేయి", "close File Explorer"),
        ("నోట్ ప్యాడ్ మూసే", "close Notepad"),
        ("ఇది పెద్దది చేయి", "maximize this"),
        ("బ్రౌజర్ మినిమైజ్ చేయి", "minimize browser"),
        ("కిందకి స్క్రోల్ చేయి", "scroll down"),
        ("పైకి స్క్రోల్ చేయి", "scroll up"),
        ("ఆపు", "stop"),
        # For the model: a name it does not know, more steps, a question, nothing named to close.
        ("టాలీ ఓపెన్ చేయి", None),
        ("నోట్ ప్యాడ్ ఓపెన్ చేసి హలో అని టైప్ చేయి", None),
        ("ఈ రోజు వాతావరణం ఎలా ఉంది", None),
        ("వీడియో ఎడిట్ చేసి పంపు", None),
        ("ఇది మూసెయ్", None),
        ("యూట్యూబ్ లో చేపల కూర వెతుకు", None),
    ],
)
def test_everyday_telugu_needs_no_model(said, done):
    assert te.is_telugu(said) and te.command(said, ears.jarvis_links.Names()) == done


@pytest.mark.parametrize(
    "english",
    ["ఓపెన్ ద బ్రౌజర్", "కీప్ ఫైల్ ఎక్స్ప్లోరర్ ఆన్ ద రైట్ సైడ్", "ఐ థింక్ వీ షుడ్ గో టు ద మార్కెట్ టుమారో మార్నింగ్", "స్టాప్"],
)
def test_english_in_telugu_letters_is_not_telugu(english):
    assert not te.is_telugu(english)


@pytest.mark.parametrize("name", ["జార్విస్", "జార్వీస్", "జార్వస్", "జార్మిస్", "హే జార్విస్"])
def test_the_name_in_telugu_letters(name):
    assert te.after_name(f"{name} ఆపు") == "ఆపు" and te.after_name(name) == ""
    assert te.after_name("రేపు మనం మార్కెట్ కి వెళ్దాం") is None


def test_the_recognisers_doubled_signs_are_one():
    assert te.tidy("జార్విీస్  ఎక్స్ప్్లోరర్") == "జార్విస్ ఎక్స్ప్లోరర్"


def test_a_telugu_command_is_done_and_shown_in_english(monkeypatch):
    _, sent, seen = hear(monkeypatch, "Jarvis, browser, open chain.", telugu=["బ్రౌజర్ ఓపెన్ చేయి"], sure=0.7)
    assert sent == [("run_task", "open browser")] and seen[-1] == ("sent", "On it: open browser")
    assert hear(monkeypatch, "Jarvis Appu.", telugu=["జార్విస్ ఆపు"], sure=0.6)[:2] == (["stopped"], [("stop", None)])


def test_the_telugu_recogniser_hears_a_name_whisper_missed(monkeypatch):
    side = "బౌజర్ రైట్ సైడ్లో ఓపెన్ చేయి"
    assert hear(monkeypatch, "Jair Visu, browser.", telugu=["జార్వీస్ బ్రౌజర్ ఓపెన్ చేయి"], sure=0.5)[1]
    assert hear(monkeypatch, "Japan is far.", telugu=[side], sure=0.5)[1] == []


def test_other_telugu_goes_to_the_model_as_it_was_said(monkeypatch, names):
    said = "ఈ రోజు వాతావరణం ఎలా ఉంది"
    _, sent, seen = hear(monkeypatch, "Jarvis, Iroju Vata or Melandi.", telugu=[f"జార్విస్ {said}"], sure=0.5)
    text = sent[0][1]
    assert text.startswith(f"{said}\n") and "Iroju Vata or Melandi" in text and "Anna Bakes" in text
    assert seen[-1] == ("sent", f"On it: {said}")


def test_telugu_after_the_name_alone_and_in_two_parts(monkeypatch):
    heard = ["జార్విస్", "నోట్ ప్యాడ్ ఓపెన్ చేసి", "హలో అని టైప్ చేయి"]
    states, sent, _ = hear(monkeypatch, "Jarvis.", "Note pad open Jessie", "Hello Annie type J", telugu=heard, sure=0.5)
    assert states == ["wake", "wake", "sent"]
    assert sent[0][1].startswith("నోట్ ప్యాడ్ ఓపెన్ చేసి హలో అని టైప్ చేయి\n")


def test_plain_english_is_not_listened_to_twice_and_other_talk_not_at_all(monkeypatch):
    class Never:
        def hear(self, pcm):
            pytest.fail("not needed")

    monkeypatch.setitem(hear.__globals__, "Telugu", lambda *heard: Never())
    assert hear(monkeypatch, "Jarvis, open Notepad.")[1] == [("run_task", "open Notepad")]
    assert hear(monkeypatch, "Amma phone, Jai Sindhi", sure=0.4)[1] == []


def test_english_works_without_the_telugu_model(monkeypatch, tmp_path):
    assert not te.Recogniser(tmp_path).load() and te.Recogniser(tmp_path).hear(None) == ""
    assert hear(monkeypatch, "Jarvis, open Notepad.", sure=0.3)[1] == [("run_task", "open Notepad")]


@pytest.mark.parametrize(
    "heard, sent",
    [("Jarvis opened the browser.", "open the browser"), ("Jarvis, Open, YouTube.", "open YouTube")],
)
def test_how_whisper_writes_a_command_at_times(monkeypatch, heard, sent):
    assert hear(monkeypatch, heard)[1] == [("run_task", sent)]


def test_whispers_own_hint_is_no_task(monkeypatch):
    assert hear(monkeypatch, "Jarvis is a computer assistant.", sure=0.5)[:2] == (["missed"], [])


def test_a_new_task_takes_the_place_of_a_running_one(monkeypatch):
    calls = []

    def control(op, **args):
        calls.append(op)
        return {"error": "busy, stop the active task first"} if calls == ["run_task"] else {"value": "ok"}

    monkeypatch.setattr(ears, "control", control)
    assert ears.start("open Notepad") == {"value": "ok"} and calls == ["run_task", "stop", "run_task"]


def test_the_quiet_end_is_cut():
    np = ears.np
    loud = (np.sin(np.arange(16000)) * 8000).astype(np.int16)
    cut = ears.without_quiet_end(np.concatenate([loud, np.zeros(16000, np.int16)]))
    assert 16000 + 4800 - 480 <= len(cut) <= 16000 + 4800 + 480
    assert len(ears.without_quiet_end(np.zeros(16000, np.int16))) == 16000


controls = ears.jarvis_controls


@pytest.mark.parametrize(
    "said, action",
    [
        ("skip the ad", ("skip", 0)),
        ("skip the add", ("skip", 0)),
        ("skip that", ("skip", 0)),
        ("keep the ad", ("skip", 0)),
        ("Pass the video", ("pause", 0)),
        ("stop the video", ("pause", 0)),
        ("play the video", ("play", 0)),
        ("resume", ("play", 0)),
        ("next video", ("next", 0)),
        ("skip forward", ("ahead", 0)),
        ("go forward 30 seconds", ("ahead", 30)),
        ("go back 10 seconds", ("behind", 10)),
        ("turn up the volume", ("up", 0)),
        ("volume down", ("down", 0)),
        ("set the volume to 40 percent", ("set", 40)),
        ("unmute", ("mute", 0)),
        ("what time is it", ("time", 0)),
        ("what is the date today", ("date", 0)),
        ("battery", ("battery", 0)),
        ("how many streets I am having", ("screens", 0)),
        ("Close the browsers, all browsers", ("browsers", 0)),
        ("take a screenshot", ("screenshot", 0)),
        ("lock the computer", ("lock", 0)),
        ("swap the screens", ("swap", 0)),
        ("go back", None),  # the browser's page back
        ("go forward", None),
        ("close the browser", None),
        ("play a video", None),
        ("play the next video and like it", None),
        ("skip the second paragraph", None),
        ("what time is the meeting", None),
        ("lock the document for editing", None),
        ("keep the browser on the right side", None),
    ],
)
def test_what_is_done_without_a_model(said, action):
    assert controls.asked(said) == action


@pytest.mark.parametrize(
    "said, windows",
    [
        ("VS Code left, browser right", [("VS Code", "left"), ("browser", "right")]),
        (
            "keep the browser on the right side and VS Code on the left side",
            [("VS Code", "left"), ("browser", "right")],
        ),
        ("open Notepad left side, File Explorer right side", [("Notepad", "left"), ("File Explorer", "right")]),
        ("VS Code left screen, browser right screen", [("VS Code", "left_screen"), ("browser", "right_screen")]),
        ("put Word on the laptop and the browser on the HP", [("Word", "first"), ("browser", "second")]),
        ("browser and Notepad side by side", [("browser", "left"), ("Notepad", "right")]),
        ("open YouTube on the second screen and play a video", None),
        ("open Word on the second screen, keep it on the left side", None),
        ("keep the browser on the right side", None),
        ("what is left", None),
    ],
)
def test_two_windows_in_one_sentence(said, windows):
    assert controls.two(said) == windows


@pytest.mark.parametrize(
    "said, moved",
    [
        ("VS Code left, browser right", [("VS Code", "left", None), ("browser", "right", (0, 0, 100, 100))]),
        (
            "keep VS Code left side, browser right side in second screen",
            [("VS Code", "second+left", None), ("browser", "right", (100, 0, 200, 100))],
        ),
        (
            "VS Code left screen, browser right screen",
            [("VS Code", "left_screen", None), ("browser", "right_screen", None)],
        ),
    ],
)
def test_two_windows_are_placed_together(monkeypatch, screens, said, moved):
    assert hear(monkeypatch, f"Jarvis, {said}", reply=DONE)[1] == []
    assert screens.moved == moved


class Page:
    """A player page with these buttons; what was pressed."""

    def __init__(self, *pages):
        self.pages, self.pressed = list(pages), []

    def buttons(self, hwnd):
        page = self.pages.pop(0) if len(self.pages) > 1 else self.pages[0]
        if isinstance(page, Exception):
            raise page
        return [(cls, name, name) for cls, name in page]

    def press(self, element):
        self.pressed.append(element)


PLAYING, PAUSED = (
    ("ytp-play-button ytp-button", "Pause (k)"),
    ("ytp-play-button ytp-button", "Play keyboard shortcut k"),
)
SKIP, OTHER = ("ytp-skip-ad-button", "Skip"), ("yt-skip", "Skip navigation")


@pytest.mark.parametrize(
    "action, pages, how, pressed",
    [
        ("pause", [[OTHER, PLAYING]], "done", ["Pause (k)"]),
        ("pause", [[PAUSED]], "already", []),
        ("play", [[PAUSED]], "done", ["Play keyboard shortcut k"]),
        ("play", [[PLAYING]], "already", []),
        ("skip", [[OTHER, PLAYING], OSError(), [OTHER, PLAYING, SKIP]], "done", ["Skip"]),
        ("skip", [[OTHER, PLAYING]], "none", []),
        ("next", [[PLAYING, ("ytp-next-button ytp-button", "Next")]], "done", ["Next"]),
    ],
)
def test_the_players_own_buttons(monkeypatch, action, pages, how, pressed):
    now = [0.0]
    monkeypatch.setattr(controls.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(controls.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    page = Page(*pages)
    assert controls.video(action, page, [7], lambda: True, 2.0) == how and page.pressed == pressed


def test_skip_the_ad_needs_no_model_and_a_page_without_one_says_so(monkeypatch, screens):
    monkeypatch.setattr(screens, "browsers", lambda self, title="": [7], raising=False)
    for how, shown in (("done", ("sent", "Done: skip the ad")), ("none", ("missed", "There is no ad to skip now"))):
        monkeypatch.setattr(controls, "Player", lambda: None)
        monkeypatch.setattr(controls, "video", lambda *a, how=how: how)
        _, sent, seen = hear(monkeypatch, "Jarvis, skip the ad")
        assert sent == [] and seen[-1] == shown

    def missing():
        raise ImportError

    monkeypatch.setattr(controls, "Player", missing)
    assert hear(monkeypatch, "Jarvis, skip the ad")[1] == [("run_task", "skip the ad")], "comtypes is not there"
    monkeypatch.setattr(screens, "browsers", lambda self, title="": [], raising=False)
    assert hear(monkeypatch, "Jarvis, skip the ad")[1] == [("run_task", "skip the ad")], "no YouTube page"


def test_the_answer_to_a_question_needs_no_name(monkeypatch):
    question = "Which window should I put on the second screen?"
    reply = {"value": {"task_id": 1, "state": "done", "notes": [question]}}
    says = ["Jarvis, tidy my windows", "which window should I put on the", "DaVinci", "other talk"]
    _, sent, seen = hear(monkeypatch, *says, reply=reply)
    asked = f'(You asked: "{question}" The user answers: "DaVinci")'
    tasks = [text for op, text in sent if op == "run_task"]
    assert tasks[:2] == ["tidy my windows", f"tidy my windows\n{asked}"], "its own voice is not the answer"
    assert ("wake", question) in seen


def test_do_it_again(monkeypatch):
    _, sent, _ = hear(monkeypatch, "Jarvis, open Notepad", "Jarvis, do it again")
    assert sent == [("run_task", "open Notepad")] * 2
    assert hear(monkeypatch, "Jarvis, again")[1] == [("run_task", "again")], "nothing before it"


def test_small_questions_are_answered_aloud(monkeypatch, screens):
    spoken = []
    monkeypatch.setattr(ears.Jarvis, "say", lambda self, text: spoken.append(text))
    monkeypatch.setattr(screens, "by_screen", lambda self: (["Resolve"], ["msedge", "Code", "msedge"]), raising=False)
    _, sent, seen = hear(monkeypatch, "Jarvis, what is on my screens?")
    assert sent == [] and spoken == [seen[-1][1]]
    assert spoken[0] == (
        "You have two screens. First screen, the laptop: DaVinci Resolve. Second screen: Edge, VS Code"
    )
    assert controls.answer("time", None).endswith(("AM", "PM"))
    assert controls.answer("date", None).startswith("Today is ")


def test_its_own_voice_is_not_listened_to(monkeypatch):
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu())
    jarvis.spoke_until = 10.0
    monkeypatch.setattr(ears, "transcribe", lambda pcm: pytest.fail("it listened to itself"))
    assert jarvis.hear(None, 9.0) is None


@pytest.mark.parametrize(
    "said, done",
    [
        ("డ్ స్కిప్ చే", "skip the ad"),
        ("యాడ్ స్కిప్ చేయి", "skip the ad"),
        ("వీడియో ఆపు", "pause the video"),
        ("నెక్స్ట్ వీడియో ప్లే చేయి", "next video"),
        ("సౌండ్ పెంచు", "volume up"),
        ("వాల్యూమ్ తగ్గించు", "volume down"),
        ("ఇప్పుడు టైమ్ ఎంత", "what time is it"),
        ("బ్యాటరీ ఎంత ఉంది", "battery"),
        ("అన్ని బ్రౌజర్లు క్లోజ్ చేయి", "close all browsers"),
        ("స్క్రీన్ షాట్ తీయి", "take a screenshot"),
        ("ఆపు", "stop"),
    ],
)
def test_quick_requests_in_telugu(said, done):
    assert ears.jarvis_telugu.command(said) == done
    assert done == "stop" or controls.asked(done)
