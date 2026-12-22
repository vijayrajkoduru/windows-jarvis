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
quiets, names_heard, np = ears.jarvis_quiet, ears.jarvis_name, ears.np
PRESS, IN_FRONT = ears.jarvis_resolve.press, ears.jarvis_resolve.in_front  # the real ones: no test may use them live


@pytest.fixture(autouse=True)
def nothing_of_this_pc(tmp_path, monkeypatch):
    """Not the names and the screen of whoever runs the tests."""
    monkeypatch.setattr(ears, "SCREEN_FILE", tmp_path / "screen.txt")
    monkeypatch.setattr(ears, "NAMES_FILE", tmp_path / "no-names.json")
    monkeypatch.setattr(ears, "HOME", tmp_path)
    monkeypatch.setattr(ears, "app_link", lambda: None)
    monkeypatch.setattr(ears.jarvis_voice, "speak", lambda text, telugu: True)
    monkeypatch.setattr(ears.jarvis_files, "own_folders", lambda: [])
    monkeypatch.setattr(ears.jarvis_answers, "SETTINGS", tmp_path / "no-settings.json")  # no model: no request
    monkeypatch.setattr(ears.jarvis_resolve, "in_front", lambda desktop: False)  # never a key into his editor
    monkeypatch.setattr(ears.jarvis_resolve, "press", lambda edit, **how: None)
    monkeypatch.setattr(ears.jarvis_notices, "PATH", tmp_path / "no-notifications.db")  # never his own
    monkeypatch.setattr(ears.jarvis_people, "open_link", lambda url: None)  # never his browser or his mail
    monkeypatch.setattr(
        ears.jarvis_phone, "run", lambda args, timeout=8.0: "List of devices attached\n"
    )  # nor his phone
    no_key = ears.jarvis_online.Online(tmp_path / "internet.json", key=lambda: "")
    monkeypatch.setattr(ears, "online", no_key)  # no sound of a test goes to the internet


class FakeSign(ears.NoSign):
    def __init__(self):
        self.seen = []

    def show(self, state, text):
        self.seen.append((state, text))

    def idle(self):
        self.seen.append(("idle", ""))


class Now:
    """A thread that runs at once."""

    def __init__(self, target, args=(), daemon=None):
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


def test_speech_without_the_name_changes_nothing_not_even_the_sign(monkeypatch):
    talk = ["Please pass the water.", "Thank you.", "[BLANK_AUDIO]", "open Notepad", "I told Jarvis to open Notepad"]
    assert hear(monkeypatch, *talk) == ([], [], [])
    assert hear(monkeypatch, "open Notepad. " * 12) == ([], [], [])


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
    assert seen[0][1] == "Go on: open Notepad and type\u2026"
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
    assert (states, sent) == (["wake", "sent"], []) and seen[0][1] == "Go on: keep this home\u2026"
    assert FakeDesktop.placed == [(2, "right"), (1, "left")]
    assert hear(monkeypatch, "Jarvis, keep Paint on the left")[1] == [("run_task", "keep Paint on the left")]
    monkeypatch.setattr(FakeDesktop, "moves", False)
    assert hear(monkeypatch, "Jarvis, maximize this")[0] == ["error"]
    monkeypatch.setattr(FakeDesktop, "open_windows", {})
    assert hear(monkeypatch, "Jarvis, maximize this")[:2] == (["error"], [])


def test_an_app_that_is_not_open_is_opened_at_its_place(monkeypatch, screens):
    for find in ("find", "find_to_close"):
        monkeypatch.setattr(screens, find, lambda self, what: None, raising=False)
    opened = []
    monkeypatch.setattr(ears.Jarvis, "to_screen", lambda self, cmd, screen, go_on: opened.append((cmd, screen)))
    for said in ("keep the browser on the right side", "put Excel in the second screen", "close Excel"):
        assert hear(monkeypatch, f"Jarvis, {said}", reply=DONE)[1], said
    assert opened == [("open browser", "right"), ("open Excel", "second")]


def test_a_busy_app_says_how_to_stop_it(monkeypatch):
    for task in ("open Chrome", "open Notepad and type hello"):
        seen = hear(monkeypatch, f"Jarvis, {task}", reply={"error": "busy, stop the active task first"})[2]
        assert seen[-1] == ("error", 'Still busy. Say "Jarvis, stop" first')


def test_stop_and_a_closed_app_are_shown(monkeypatch):
    assert hear(monkeypatch, "Jarvis, stop.")[:2] == (["stopped"], [("stop", None)])
    for reply in (FileNotFoundError(), ConnectionRefusedError(), {"offline": True}, {"error": "x"}):
        assert hear(monkeypatch, "Jarvis, open Chrome", reply=reply)[0] == ["error"]


def test_a_closed_app_is_opened_for_a_request(monkeypatch):
    opened, sent = [], []

    def control(op, **args):
        if not opened:
            raise FileNotFoundError
        sent.append(args["text"])
        return {"offline": True} if len(sent) < 3 else DONE

    monkeypatch.setattr(ears, "app_link", lambda: "JARVIS.lnk")
    monkeypatch.setattr(ears.os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(ears.time, "sleep", lambda s: None)
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    monkeypatch.setattr(ears, "control", control)
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu())
    jarvis.ask_app("stop", "", "")
    assert opened == [], "not to stop something"
    jarvis.ask_app("task", "open Word", "open Word")
    assert opened == ["JARVIS.lnk"] and sent == ["open Word"] * 3
    assert jarvis.sign.seen[-2:] == [("thinking", "Opening JARVIS first\u2026"), ("sent", "On it: open Word")]


def test_a_silent_speech_server_is_shown(monkeypatch):
    sign = FakeSign()

    def down(pcm):
        raise OSError

    monkeypatch.setattr(ears, "transcribe", down)
    assert ears.Jarvis(sign=sign).hear(None) is None and not sign.seen, "nobody called him"
    assert ears.Jarvis(sign=sign).hear(None, called=ears.Call(sure=True)) is None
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
    assert seen[0] == ("sent", "OK: I open things on the second screen")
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
        ("ఈ రోజు క్రికెట్ మ్యాచ్ ఎవరు గెలిచారు ఎలా ఉంది", None),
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
    said = "ఈ రోజు క్రికెట్ మ్యాచ్ ఎవరు గెలిచారు ఎలా ఉంది"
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
        ("open recycle bin", ("open_bin", 0)),
        ("open the recycling been", ("open_bin", 0)),
        ("empty the recycle bin", ("empty_bin", 0)),
        ("delete all files in the recycle bin", ("empty_bin", 0)),
        ("delete all the files and folders from the recycle bin", ("empty_bin", 0)),
        ("delete all files", None),  # which ones?
        ("delete all files in Downloads", None),
        ("delete the file in the recycle bin", None),
        ("restore everything from the recycle bin", None),
        ("select all", ("select_all", 0)),
        ("select all files and folders", ("select_all", 0)),
        ("select all the files in the recycle bin", ("select_all", 0)),
        ("select all the red ones", None),
        ("copy this", ("copy", 0)),
        ("copy the first line", None),
        ("paste it here", ("paste", 0)),
        ("save the file", ("save", 0)),
        ("save it as my story", None),
        ("undo that", ("undo", 0)),
        ("delete them", ("delete", 0)),
        ("delete the selected files", ("delete", 0)),
        ("delete the last line", None),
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


def test_the_answer_to_a_question_needs_the_name_too(monkeypatch):
    question = "Which window should I put on the second screen?"
    reply = {"value": {"task_id": 1, "state": "done", "notes": [question]}}
    answer = f'tidy my windows\n(You asked: "{question}" The user answers: "DaVinci")'
    _, sent, seen = hear(monkeypatch, "Jarvis, tidy my windows", "other talk", "Jarvis, DaVinci", reply=reply)
    assert [text for op, text in sent if op == "run_task"] == ["tidy my windows", answer]
    assert ("wake", question) in seen
    _, sent, _ = hear(monkeypatch, "Jarvis, tidy my windows", "Jarvis, open Notepad", "Jarvis, DaVinci", reply=reply)
    assert [text for op, text in sent if op == "run_task"][1] == "open Notepad", "a new request is no answer"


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


# The sound waits while the user speaks.


class Sound:
    """Windows' players and programs: a browser's video, and a program that only can be muted."""

    def __init__(self):
        self.on, self.loud, self.silent = {"video": True, "old": False}, {"resolve": True, "video": False}, set()
        self.did = []

    def playing(self):
        return [p for p, on in self.on.items() if on]

    def plays(self, player):
        return self.on[player]

    def pause(self, player):
        self.on[player] = False
        self.did.append(f"pause {player}")
        return True

    def play(self, player):
        self.on[player] = True
        self.did.append(f"play {player}")
        return True

    def programs(self):
        return [(p, p) for p in self.loud]

    def heard(self, program):
        return self.loud[program]

    def muted(self, program):
        return program in self.silent

    def mute(self, program, on):
        self.did.append(f"{'mute' if on else 'unmute'} {program}")
        self.silent = self.silent | {program} if on else self.silent - {program}


def until(what, seconds=3.0):
    end = ears.time.monotonic() + seconds
    while not what() and ears.time.monotonic() < end:
        ears.time.sleep(0.005)
    return what()


@pytest.fixture
def quiet(tmp_path):
    sound = Sound()
    q = quiets.Quiet(tmp_path / "muted.json", lambda: sound)
    q.start()
    assert until(lambda: q.ready)
    return q, sound


def test_a_video_waits_and_plays_again(quiet):
    q, sound = quiet
    q.hold(5)
    assert until(lambda: "mute resolve" in sound.did)
    assert sound.did == ["pause video", "mute resolve"] and q.paused and q.note.exists()
    q.release()
    assert until(lambda: "play video" in sound.did)
    assert sound.on == {"video": True, "old": False} and not sound.silent and not q.note.exists()


def test_what_the_user_paused_stays_paused(quiet):
    q, sound = quiet
    q.hold(5)
    assert until(lambda: "mute resolve" in sound.did)
    q.release(play=False)
    assert until(lambda: not q.paused)
    assert not sound.on["video"] and not sound.silent


def test_the_sound_comes_back_when_nobody_asks_for_it(quiet):
    q, sound = quiet
    q.hold(0.3)
    assert until(lambda: "play video" in sound.did) and not sound.silent


def test_what_a_power_cut_left_muted_gets_its_sound_back(tmp_path):
    sound = Sound()
    sound.silent = {"resolve"}
    (tmp_path / "muted.json").write_text('["resolve", "gone"]', encoding="utf-8")
    quiets.Quiet(tmp_path / "muted.json", lambda: sound).start()
    assert until(lambda: not sound.silent)
    assert until(lambda: (tmp_path / "muted.json").read_text(encoding="utf-8") == '["gone"]')


def test_without_the_packages_nothing_is_paused(tmp_path):
    def missing():
        raise ImportError("winrt")

    q = quiets.Quiet(tmp_path / "muted.json", missing)
    q.start()
    q.hold(5)
    q.release()
    assert not q.paused


class Held:
    """In place of Quiet: what it was told."""

    def __init__(self, paused=True):
        self.paused, self.held, self.told = paused, False, []

    def hold(self, seconds):
        self.held = True
        self.told.append("hold")

    def release(self, play=True):
        if self.held:
            self.told.append("play again" if play else "stay paused")
        self.held = False


def speak(monkeypatch, *stretches, tasks=(), telugu=(), paused=True):
    """Each (text, name heard in it?) through the listener; what the sound was
    told, and the requests. "perhaps": it only sounded like the name."""
    sent = []

    def control(op, **args):
        sent.append((op, args.get("text")))
        return {"value": list(tasks)} if op == "tasks" else {"value": "ok"}

    monkeypatch.setattr(ears, "control", control)
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    quiet = Held(paused)
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu(*telugu), quiet=quiet)
    monkeypatch.setattr(jarvis, "play_video", lambda *args: sent.append(("video", args[0].what)))
    for text, called in stretches:
        monkeypatch.setattr(ears, "transcribe", lambda pcm, text=text: (text, 0.9))
        call = None
        if called:
            monkeypatch.setattr(ears, "named", lambda piece, telugu, call, sure=called: sure is True)
            jarvis.perhaps(1, None)
            jarvis.name_at, call = 0, jarvis.call  # the listener is there
        jarvis.take(None, ears.time.monotonic(), call)
    speak.sign = [state for state, _ in jarvis.sign.seen]
    return quiet.told, [s for s in sent if s[0] != "tasks"]


def test_the_sound_waits_for_the_whole_request(monkeypatch):
    assert speak(monkeypatch, ("Jarvis, open Notepad.", True)) == (
        ["hold", "play again"],
        [("run_task", "open Notepad")],
    )
    told, sent = speak(monkeypatch, ("Jarvis.", True), ("open Notepad.", False))
    assert told == ["hold", "hold", "play again"] and sent == [("run_task", "open Notepad")]


def test_the_words_of_the_song_before_the_name_are_left_out(monkeypatch):
    text = "and add the onions now Jarvis, open Notepad."
    assert speak(monkeypatch, (text, True))[1] == [("run_task", "open Notepad")]
    assert speak(monkeypatch, (text, False)) == ([], [])  # the name was not heard: somebody talks about him


def test_a_wrong_alarm_only_lets_the_sound_go_on(monkeypatch):
    assert speak(monkeypatch, ("the service is good", True)) == (["hold", "play again"], [])
    assert speak.sign[-1] == "idle"


def test_what_only_sounds_like_the_name_moves_nothing(monkeypatch):
    assert speak(monkeypatch, ("the service is good", "perhaps")) == ([], [])
    assert speak(monkeypatch, ("the the the. the the the. the the the.", "perhaps")) == ([], [])
    assert speak.sign == []


def test_the_name_in_the_whole_sentence_counts_when_the_short_piece_had_none(monkeypatch):
    assert speak(monkeypatch, ("add the onions Jarvis, open Notepad.", "perhaps")) == (
        [],
        [("run_task", "open Notepad")],
    )


def test_the_name_is_read_before_anything_shows(monkeypatch):
    service, jarvis = "\u0c38\u0c30\u0c4d\u0c35\u0c40\u0c38\u0c4d", "\u0c1c\u0c3e\u0c30\u0c4d\u0c35\u0c3f\u0c38\u0c4d"
    looks, whisper = [], ["the service"]

    def read(pcm, timeout):
        if not whisper:
            raise OSError
        return whisper[0], 0.9

    monkeypatch.setattr(ears, "transcribe", read)
    assert ears.named(looks.append, Telugu(jarvis), ears.Call()) and looks == [0.0]
    assert ears.named(looks.append, Telugu(service, f"{service} {jarvis}"), ears.Call()) and looks[1:] == [
        0.0,
        ears.AFTER_S,
    ]
    assert not ears.named(looks.append, Telugu(service, service), ears.Call())
    whisper[0] = "Jarvis, open"
    assert ears.named(looks.append, Telugu(), ears.Call())
    whisper.clear()
    assert not ears.named(looks.append, Telugu(), ears.Call()), "the speech server is gone"
    read_whole, looks[:] = ears.Call(), []
    read_whole.read = True
    assert not ears.named(looks.append, Telugu(jarvis), read_whole), "the whole sentence decides"


def test_the_sound_around_the_name_is_what_is_read():
    class Spotter:
        score, fed = 0.0, 0

        def feed(self, x):
            self.fed += 1
            return self.fed == 100

    got, sound = [], ears.queue.Queue()
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu(), quiet=Held())
    jarvis.perhaps = lambda block, piece: got.append((block, piece))
    for n in range(1, 201):
        sound.put(np.full(480, n, np.int16))
    sound.put(None)
    ears.spot(jarvis, Spotter(), sound, 16000)
    [(block, piece)] = got
    assert block == 100
    assert [piece(0.0)[0], piece(0.0)[-1]] == [47, 100]  # 1.6 s until the name's end
    assert [piece(0.6)[0], piece(0.6)[-1]] == [47, 120]


def test_a_late_answer_about_the_name_shows_nothing(monkeypatch):
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu(), quiet=Held())
    monkeypatch.setattr(ears, "named", lambda piece, telugu, call: True)
    call = ears.Call()
    assert not jarvis.settle(call)
    jarvis.make_sure(call, None)
    assert jarvis.sign.seen == [] and jarvis.quiet.told == [] and not call.sure


@pytest.mark.parametrize(
    ("said", "told"),
    [("Jarvis, pause the video.", "stay paused"), ("Jarvis, play the video.", "play again")],
)
def test_pause_and_play_are_about_what_waits(monkeypatch, said, told):
    assert speak(monkeypatch, (said, True)) == (["hold", told], [])


def test_another_video_takes_the_place_of_the_one_that_waits(monkeypatch):
    assert speak(monkeypatch, ("Jarvis, play the fish curry video.", True)) == (
        ["hold", "stay paused"],
        [("video", "fish curry")],
    )


def test_stop_means_the_song_when_jarvis_does_nothing(monkeypatch):
    assert speak(monkeypatch, ("Jarvis, stop.", True)) == (["hold", "stay paused"], [("stop", None)])
    running = [{"state": "active"}]
    assert speak(monkeypatch, ("Jarvis, stop.", True), tasks=running)[0] == ["hold", "play again"]


def blocks_of(*parts):
    """Blocks of sound: (seconds, loudness) each, then the microphone goes."""
    q, rng = ears.queue.Queue(), np.random.default_rng(0)
    for seconds, loud in parts:
        for _ in range(round(seconds / ears.BLOCK_S)):
            q.put(rng.normal(0, loud, 480).astype(np.int16))
    return q


def followed(monkeypatch, blocks, name_at=0, spots=True, near=0.0, waiting=False, ends=0, read_s=0.0):
    """The (seconds, name heard?) of each stretch handed on; `near`: how much
    something in it sounded like the name; `ends`: the quiet blocks that end
    it once it is read."""
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu(), quiet=Held())
    jarvis.read_s = read_s
    followed.read, followed.mine = [], []

    def read_ahead(pcm, called, waits, mine=False):
        followed.read.append(round(len(pcm) / 16000, 1))
        followed.mine.append(mine)
        ahead = ears.Ahead(ears.Sentence(pcm, None))
        ahead.end = ends
        return ahead

    monkeypatch.setattr(jarvis, "read_ahead", read_ahead)
    taken = []
    monkeypatch.setattr(
        jarvis, "take", lambda pcm, began, called, read=None: taken.append((round(len(pcm) / 16000, 1), bool(called)))
    )
    jarvis.name_at, jarvis.call = round(name_at / ears.BLOCK_S), ears.Call(sure=True)
    jarvis.near.append((round(2 / ears.BLOCK_S), near))
    jarvis.waiting_until = float("inf") if waiting else 0.0
    get = blocks.get
    monkeypatch.setattr(blocks, "get", lambda timeout: get(block=False))
    with pytest.raises(ears.queue.Empty):
        ears.follow(jarvis, ears.Cutter(), blocks, 16000, spots)
    followed.sign = jarvis.sign.seen
    return taken


def test_the_request_begins_at_the_name_however_long_the_song_plays(monkeypatch):
    # 20 s of song, the name at 20 s, the song stops, 2 s of request
    taken = followed(monkeypatch, blocks_of((1, 5), (20, 3000), (2, 3000), (2, 5)), name_at=21)
    assert taken == [(pytest.approx(3.5, abs=0.2), True)]  # not the 15 s of song before


def test_a_song_alone_is_not_made_out(monkeypatch):
    song = ((1, 5), (16, 3000), (2, 5))
    assert 15.0 not in [t for t, _ in followed(monkeypatch, blocks_of(*song))]
    assert 15.0 in [t for t, _ in followed(monkeypatch, blocks_of(*song), spots=False)]


@pytest.mark.parametrize(
    ("near", "waiting", "read"), [(0.0, False, 0), (0.09, False, 0), (0.1, False, 1), (0.0, True, 1)]
)
def test_only_what_sounds_like_the_name_is_read(monkeypatch, near, waiting, read):
    taken = followed(monkeypatch, blocks_of((1, 5), (2, 3000), (2, 5)), near=near, waiting=waiting)
    assert taken == [(pytest.approx(2.6, abs=0.2), False)] * read
    assert followed.sign == ([("hearing", "Listening\u2026")] if waiting else []), "the sign stays as it is"


def test_only_a_sentence_that_is_for_jarvis_may_be_read_on_the_internet(monkeypatch):
    said = ((1, 5), (2, 3000), (2, 5))
    followed(monkeypatch, blocks_of(*said), near=0.2)
    assert followed.mine == [False], "it sounded like the name: nobody read the name in it yet"
    followed(monkeypatch, blocks_of(*said), waiting=True)
    assert followed.mine == [True], "JARVIS waits for it"
    followed(monkeypatch, blocks_of((1, 5), (20, 3000), (2, 3000), (2, 5)), name_at=21)
    assert followed.mine == [True], "the name was read in it"


def test_a_sentence_ends_as_soon_as_its_words_say_so(monkeypatch):
    said = ((1, 5), (2, 3000), (0.4, 5), (1, 3000), (3, 5))  # a short stop in the middle
    long = followed(monkeypatch, blocks_of(*said), waiting=True)
    assert long == [(pytest.approx(4.0, abs=0.2), False)], "it is one sentence"
    assert followed.read == [pytest.approx(2.6, abs=0.2), pytest.approx(4.0, abs=0.2)], "read at each stop"
    assert followed(monkeypatch, blocks_of(*said), waiting=True, ends=ears.READY_BLOCKS) == long
    cut = followed(monkeypatch, blocks_of(*said), waiting=True, ends=ears.EARLY_BLOCKS)
    assert [t for t, _ in cut] == [pytest.approx(2.6, abs=0.2), pytest.approx(1.4, abs=0.2)]
    stopped = ((1, 5), (2, 3000), (1.4, 5), (1, 3000), (3, 5))  # "open Notepad and" ... "type hello"
    assert len(followed(monkeypatch, blocks_of(*stopped), waiting=True)) == 2
    assert len(followed(monkeypatch, blocks_of(*stopped), waiting=True, ends=ears.OPEN_BLOCKS)) == 1


def test_a_slow_speech_server_reads_a_little_later(monkeypatch):
    said = blocks_of((1, 5), (2, 3000), (0.4, 5), (1, 3000), (3, 5))
    taken = followed(monkeypatch, said, waiting=True, read_s=2.0)
    assert taken == [(pytest.approx(4.0, abs=0.2), False)]
    assert followed.read == [pytest.approx(4.0, abs=0.2)], "not at the short stop, and once at the end"


def test_other_talk_is_not_read_ahead(monkeypatch):
    followed(monkeypatch, blocks_of((1, 5), (2, 3000), (2, 5)))
    assert followed.read == []


@pytest.mark.parametrize(
    ("text", "waiting", "end"),
    [
        ("Jarvis.", False, ears.EARLY_BLOCKS),
        ("Jarvis, volume up.", False, ears.EARLY_BLOCKS),
        ("Skip the ad.", True, ears.EARLY_BLOCKS),
        ("Jarvis, select all", False, ears.READY_BLOCKS),
        ("Jarvis, stop.", False, ears.EARLY_BLOCKS),
        ("Jarvis, play", False, ears.READY_BLOCKS),
        ("Jarvis, open YouTube.", False, ears.READY_BLOCKS),
        ("Jarvis, open Notepad and", False, ears.OPEN_BLOCKS),
        ("Jarvis, open.", False, ears.OPEN_BLOCKS),
        ("Jarvis, the weather is", False, ears.END_BLOCKS),
        ("the weather is good", False, ears.END_BLOCKS),
    ],
)
def test_how_long_a_silence_ends_the_sentence(text, waiting, end):
    assert ears.Jarvis(telugu=Telugu()).silence(text, 0.9, "", waiting) == end


def test_how_long_a_silence_ends_a_telugu_sentence():
    jarvis, name = ears.Jarvis(telugu=Telugu()), "\u0c1c\u0c3e\u0c30\u0c4d\u0c35\u0c3f\u0c38\u0c4d "
    browser, close = (
        "\u0c2c\u0c4d\u0c30\u0c4c\u0c1c\u0c30\u0c4d ",
        "\u0c15\u0c4d\u0c32\u0c4b\u0c1c\u0c4d \u0c1a\u0c47\u0c2f\u0c3f",
    )
    then = "\u0c13\u0c2a\u0c46\u0c28\u0c4d \u0c1a\u0c47\u0c38\u0c3f"
    assert jarvis.silence("Jarvis browser closed jay", 0.4, name + browser + close, False) == ears.READY_BLOCKS
    assert jarvis.silence("Jarvis browser open Jesse", 0.4, name + browser + then, False) == ears.OPEN_BLOCKS


def test_a_sentence_is_read_once(monkeypatch):
    read = []
    monkeypatch.setattr(ears, "transcribe", lambda pcm: read.append("english") or ("Jarvis, open Notepad.", 0.9))
    monkeypatch.setattr(ears, "control", lambda op, **args: read.append(args.get("text")) or {"value": "ok"})
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu())
    ahead = jarvis.read_ahead(None, True, False)
    assert ahead.end == ears.READY_BLOCKS
    assert jarvis.hear(None, sentence=ahead.sentence) == ("task", "open Notepad")
    assert read == ["english", "open Notepad"]


def test_reading_ahead_gives_way_when_the_speech_server_is_gone(monkeypatch):
    def gone(pcm):
        raise OSError

    monkeypatch.setattr(ears, "transcribe", gone)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    assert ears.Jarvis(telugu=Telugu()).read_ahead(None, True, False).end == ears.END_BLOCKS


def test_the_microphone_is_made_even_without_jumps():
    even, t = names_heard.Even(44100), np.arange(44100) / 44100
    x = (8000 * np.sin(2 * np.pi * 300 * t)).astype(np.int16)
    out = np.concatenate([even.feed(x[i : i + 1323]) for i in range(0, len(x) - 1322, 1323)])
    want = 8000 * np.sin(2 * np.pi * 300 * np.arange(len(out)) / 16000)
    shift = min(range(-4, 5), key=lambda k: np.abs(np.roll(out, k)[50:-50] - want[50:-50]).max())
    assert abs(len(out) - 16000 * (len(x) // 1323 * 1323) / 44100) <= 2
    assert np.abs(np.roll(out, shift)[50:-50] - want[50:-50]).max() < 900


# Reminders, notes, the user's own words and modes, files, the weather, dictation.
diary, habits = ears.jarvis_diary, ears.jarvis_habits
datetime, timedelta = diary.datetime, diary.timedelta
NOW = datetime(2026, 12, 17, 18, 0)  # a Thursday


def at(hour, minute=0, day=17):
    return datetime(2026, 12, day, hour, minute)


@pytest.mark.parametrize(
    "said, due",
    [
        ("remind me at 6:30 PM to call Anna", (at(18, 30), "call Anna", "reminder", False)),
        ("remind me to call Anna tomorrow at 10", (at(10, day=18), "call Anna", "reminder", False)),
        ("remind me in an hour and a half to eat", (at(19, 30), "eat", "reminder", False)),
        ("remind me to pay 500 rupees at 7 PM", (at(19), "pay 500 rupees", "reminder", False)),
        ("remind me every day at 9 PM to upload the video", (at(21), "upload the video", "reminder", True)),
        ("remind me on Monday at 9 AM to pay the rent", (at(9, day=21), "pay the rent", "reminder", False)),
        ("set a timer for 10 minutes", (at(18, 10), "", "timer", False)),
        ("set a 10 minute timer", (at(18, 10), "", "timer", False)),
        ("half an hour timer", (at(18, 30), "", "timer", False)),
        ("set a timer for one and a half hours", (at(19, 30), "", "timer", False)),
        ("wake me up at 6", (at(6, day=18), "", "alarm", False)),
        ("set an alarm for 5:30 in the morning", (at(5, 30, day=18), "", "alarm", False)),
        ("పది నిమిషాల టైమర్ పెట్టు", (at(18, 10), "", "timer", False)),
        ("రేపు ఉదయం ఆరు గంటలకి లేపు", (at(6, day=18), "", "alarm", False)),
        ("remind me to call Anna", "when"),
        ("wake me up", "when"),
        ("what time is it", None),
        ("టైమ్ ఎంత", None),
        ("open the timer app", None),
        ("type remind me at 6", None),
    ],
)
def test_a_reminder_is_understood(said, due):
    assert diary.parse(said, NOW) == due


def test_reminders_outlive_a_power_cut_and_are_told_once(tmp_path):
    told, now = [], [NOW]
    book = diary.Diary(tmp_path / "r.json", lambda d, late: told.append((d.what, late)), lambda: now[0])
    for text in ("remind me in 10 minutes to stir", "remind me every day at 9 PM to upload", "set a timer for 2 hours"):
        book.add(diary.parse(text, NOW))
    book = diary.Diary(tmp_path / "r.json", lambda d, late: told.append((d.what, late)), lambda: now[0])
    book.ring()
    assert told == [] and [d.what for d in book.due] == ["stir", "", "upload"]
    now[0] = NOW + timedelta(minutes=10, seconds=1)
    book.ring()
    book.ring()
    assert told == [("stir", False)]
    now[0] = NOW + timedelta(days=1)  # the PC was off at 9 PM
    book.ring()
    assert told[1:] == [("", True), ("upload", True)]
    assert [d.at for d in diary.Diary(tmp_path / "r.json").due] == [at(21, day=18)], "and again the next evening"


def test_reminders_are_read_and_cancelled(tmp_path):
    book = diary.Diary(tmp_path / "r.json", now=lambda: NOW)
    assert book.answer("what are my reminders") == "You have no reminders"
    for text in ("remind me at 7 PM to call Anna", "remind me at 8 PM to eat", "set a timer for 5 minutes"):
        book.add(diary.parse(text, NOW))
    assert book.answer("show my reminders") == "You have 3: timer, 6:05 PM; call Anna, 7:00 PM; eat, 8:00 PM"
    assert book.answer("cancel the reminder to eat") == "Cancelled: eat"
    assert book.answer("cancel the timer") == "Cancelled: timer"
    assert book.answer("cancel the reminder to fly") == "You have no such reminder"
    assert book.answer("delete all reminders") == "Cancelled: call Anna" and not book.due
    assert book.answer("cancel the download") is None


def test_a_reminder_by_voice(monkeypatch):
    spoken = []
    monkeypatch.setattr(ears.Jarvis, "say", lambda self, text: spoken.append(text))
    states, sent, _ = hear(monkeypatch, "Jarvis, remind me to call Anna", "in 20 minutes")
    assert sent == [] and states == ["wake", "sent"]
    assert spoken[0].startswith("I will remind you ") and spoken[0].endswith(": call Anna")
    _, sent, _ = hear(monkeypatch, "Jarvis, xx", telugu=["జార్విస్ పది నిమిషాల టైమర్ పెట్టు"], sure=0.1)
    assert sent == [] and spoken[1] == "పది నిమిషాల టైమర్ పెట్టాను"


def test_a_due_reminder_is_told_until_the_user_answers(monkeypatch):
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    quiet, spoken = Held(), []
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu(), quiet=quiet)
    monkeypatch.setattr(ears, "RINGS", {"alarm": (5, 0.0), "reminder": (2, 0.0), "timer": (3, 5.0)})
    monkeypatch.setattr(jarvis, "aloud", spoken.append)
    jarvis.remind(diary.Due(NOW, "", "alarm"), False)
    assert spoken == ["Good morning, wake up"] * 5
    assert quiet.told == ["hold", "play again"] * 5, "what played waits each time"
    spoken.clear()

    def answered(text):
        spoken.append(text)
        jarvis.ringing = None  # the user said something to JARVIS

    monkeypatch.setattr(jarvis, "aloud", answered)
    jarvis.remind(diary.Due(NOW, "", "timer"), False)
    assert spoken == ["Time is up"]
    jarvis.remind(diary.Due(NOW, "call Anna"), True)
    assert spoken[1].startswith("Reminder: call Anna (it was for ")


def test_notes(tmp_path):
    notes = diary.Notes(tmp_path / "notes.txt", lambda: NOW)
    assert notes.answer("read my notes") == "You have no notes"
    assert notes.answer("note down buy onions") == "Noted: buy onions"
    assert notes.answer("remember that the rent is due") == "Noted: the rent is due"
    assert notes.answer("read my notes") == "Your notes: buy onions; the rent is due"
    assert notes.answer("clear my notes") == "Your notes are cleared"
    assert notes.answer("read my notes") == "You have no notes"
    assert (tmp_path / "notes.old.txt").read_text(encoding="utf-8").count("\n") == 2, "kept beside it"
    assert notes.answer("open Notepad") is None


@pytest.mark.parametrize(
    "said, answer",
    [
        ("what is 25 times 40", "25 times 40 is 1,000"),
        ("what is 20 percent of 1500", "20 percent of 1500 is 300"),
        ("how much is 10 plus 5 times 2", "10 plus 5 times 2 is 20"),
        ("7 divided by 2", "7 divided by 2 is 3.5"),
        ("what is 5 divided by 0", "That sum has no answer"),
        ("play 7.8", None),
        ("what is 2026", None),
        ("what is the capital of India", None),
    ],
)
def test_small_sums(said, answer):
    assert diary.sums(said) == answer


def test_words_the_user_teaches(monkeypatch, tmp_path):
    words = habits.Words(tmp_path / "w.json")
    assert words.answer("when I say kitchen, open Notepad") == "Learned: kitchen means open Notepad"
    assert words.answer("when I say stop, open Notepad") == "Choose another word, please"
    words = habits.Words(tmp_path / "w.json")
    assert words.turn("Kitchen") == "open Notepad" and words.turn("kitchens") == "open Notepad"
    assert words.turn("open the kitchen") == "open the kitchen"
    assert words.answer("what did I teach you") == "You taught me: kitchen: open Notepad"
    assert words.answer("forget kitchen") == "Forgotten: kitchen" and words.answer("forget it all") is None
    _, sent, _ = hear(monkeypatch, "Jarvis, when I say work time, open Notepad", "Jarvis, work time")
    assert sent == [("run_task", "open Notepad")]


def test_work_modes(monkeypatch, screens):
    there = [("DaVinci Resolve", "first"), ("browser", "second+left"), ("VS Code", "second+right")]
    monkeypatch.setattr(screens, "layout", lambda self: there, raising=False)
    placed = []
    monkeypatch.setattr(ears.Jarvis, "side_by_side", lambda self, pair, screen, request: placed.append(pair))
    _, sent, seen = hear(monkeypatch, "Jarvis, save this as editing mode", "Jarvis, start editing mode")
    assert sent == [] and placed == [there]
    assert ("sent", "Saved editing mode: DaVinci Resolve, browser, VS Code") in seen
    assert hear(monkeypatch, "Jarvis, turn on dark mode")[1] == [("run_task", "turn on dark mode")]
    assert hear(monkeypatch, "Jarvis, delete editing mode", "Jarvis, start editing mode")[1], "gone"


@pytest.fixture
def folders(monkeypatch, tmp_path):
    own, videos = tmp_path / "Downloads", tmp_path / "edited"
    for i, name in enumerate(["bill old.pdf", "Budget_2026.xlsx", "cat.jpg", "setup.exe", "Screenshot 5.png"]):
        (own / name).parent.mkdir(exist_ok=True)
        (own / name).write_text("x")
        ears.os.utime(own / name, (1000 + i, 1000 + i))
    (videos / "deep").mkdir(parents=True)
    (videos / "deep" / "fish.mp4").write_text("x")
    (tmp_path / "jobs" / "one").mkdir(parents=True)
    for name in ("final.mp4", "piece.mp4"):
        (tmp_path / "jobs" / "one" / name).write_text("x")
    (tmp_path / "folders.json").write_text(
        ears.json.dumps({"cooking video": [str(videos)], "job video": [str(tmp_path / "jobs/*/final.mp4")]})
    )
    monkeypatch.setattr(ears.jarvis_files, "own_folders", lambda: [own])
    return tmp_path


@pytest.mark.parametrize(
    "said, name",
    [
        ("open my latest cooking video", "fish.mp4"),
        ("open my last job video", "final.mp4"),
        ("open the last screenshot", "Screenshot 5.png"),
        ("open the latest pdf", "bill old.pdf"),
        ("open the last download", "Screenshot 5.png"),
        ("find the file budget 2026", "Budget_2026.xlsx"),
        ("open the bill pdf", "bill old.pdf"),
        ("open the latest fish pdf", "I found no fish pdf"),
        ("open the file setup", None),
        ("open the video fish curry", None),  # one on YouTube
        ("open File Explorer", None),
        ("open a new document", None),
        ("open Documents", None),
    ],
)
def test_a_file_is_found_by_what_it_is(folders, said, name):
    found = ears.jarvis_files.Files(folders / "folders.json").find(said)
    assert (found.name if isinstance(found, Path) else found) == name


def test_only_documents_and_media_are_opened(monkeypatch, folders):
    opened = []
    monkeypatch.setattr(ears.jarvis_files.os, "startfile", opened.append, raising=False)
    assert hear(monkeypatch, "Jarvis, open my latest cooking video")[1] == []
    assert [p.name for p in opened] == ["fish.mp4"]
    ears.jarvis_files.open_file(folders / "Downloads" / "setup.exe")
    assert len(opened) == 1


SKY = {
    "current": {"temperature_2m": 26.6, "weather_code": 2},
    "daily": {"temperature_2m_max": [31], "temperature_2m_min": [20.6], "precipitation_probability_max": [None]},
}


def test_the_weather_needs_a_city_the_user_said(tmp_path):
    asked = []

    def fetch(address):
        asked.append(address)
        return SKY if "forecast" in address else {"results": [{"name": "Guntur", "latitude": 16.3, "longitude": 80.4}]}

    day = ears.jarvis_morning.Morning(tmp_path / "city.txt", fetch, lambda: at(7, 5))
    assert day.answer("what is the weather") == "Say: my city is, and its name" and asked == []
    assert "degrees" not in day.answer("good morning") and asked == []
    assert day.answer("my city is Guntur") == "Your city is Guntur"
    weather = "Guntur: 27 degrees, some clouds. Today 21 to 31, chance of rain 0 percent"
    assert day.answer("how is the weather today") == weather
    said = day.answer("good morning", "The battery is at 80 percent", "You have no reminders")
    assert said == (
        f"Good morning. It is 7:05 AM, Thursday, 17 December. The battery is at 80 percent. {weather}. You have no reminders"
    )
    day.fetch = lambda address: (_ for _ in ()).throw(OSError())
    assert day.answer("weather in Guntur") == "I cannot read the weather now"
    assert day.wants("open the weather app") == ""


@pytest.fixture
def desk(monkeypatch):
    """The window in front, and what JARVIS typed into it."""
    front = [5]
    monkeypatch.setattr(ears, "in_front", lambda: (front[0], "Notepad"))
    monkeypatch.setattr(ears, "foreground", lambda: front[0])
    return front


def test_what_is_dictated_is_typed(monkeypatch, desk):
    says = ["Jarvis, type what I say", 'He said "hello".', "new line", "[noise]", "delete that", "Stop typing.", "More"]
    states, sent, _ = hear(monkeypatch, *says)
    assert [text for _, text in sent] == ["type \"He said 'hello'. \"", "press enter", "press ctrl+z"]
    assert states[-1] == "stopped", "afterwards it needs its name again"


def test_dictation_in_telugu(monkeypatch, desk):
    telugu = ["", "అందరికీ నమస్‌తే", "టైపింగ్ ఆపు"]
    _, sent, seen = hear(monkeypatch, "Jarvis, start typing in Telugu", "xx", "yy", telugu=telugu[1:])
    assert sent == [("run_task", 'type "అందరికీ నమస్తే "')] and ("stopped", "I stopped typing") in seen


def test_dictation_never_goes_into_another_window(monkeypatch, desk):
    texts = []
    monkeypatch.setattr(ears, "control", lambda op, **args: texts.append(args.get("text")) or {"value": "ok"})
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu())
    for text, window in (("Jarvis, start typing", 5), ("hello", 5), ("my secret", 6), ("more", 5)):
        desk[0] = window
        monkeypatch.setattr(ears, "transcribe", lambda pcm, text=text: (text, 0.9))
        jarvis.hear(None)
    assert texts == ['type "hello "'] and jarvis.typing is None


def test_an_ai_account_without_credits_is_said_plainly(monkeypatch):
    spoken = []
    monkeypatch.setattr(ears.Jarvis, "say", lambda self, text: spoken.append(text))
    for note, says in (
        ("credit_balance_exhausted", "has no credits left"),
        ("invalid_api_key", "does not accept the key"),
    ):
        failed = {"value": {"task_id": 1, "state": "stopped", "notes": [f"Model call failed (x): {note}"]}}
        seen = hear(monkeypatch, "Jarvis, tidy my windows", reply=failed)[2]
        assert seen[-1] == ("error", f"The AI account {says}: see Settings")
        assert spoken.pop() == f"The AI account {says}"


@pytest.mark.parametrize(
    "said, action",
    [
        ("pass the YouTube channel", ("pause", 0)),
        ("stop the video", ("pause", 0)),
        ("close YouTube", ("close_tab", 0)),
        ("play it from the beginning", ("again", 0)),
        ("turn on the subtitles", ("words_on", 0)),
        ("subtitles off", ("words_off", 0)),
        ("speed 1.5", ("speed", 150)),
        ("set the video speed to 2", ("speed", 200)),
        ("normal speed", ("speed", 100)),
        ("increase the sound in laptop", ("up", 0)),
        ("increase the sound in laptop 100%", ("set", 100)),
        ("what is your time", ("time", 0)),
        ("skip the hand", ("skip", 0)),
        ("close YouTube and open Notepad", None),
        ("write subtitles for my video", None),
    ],
)
def test_more_that_is_done_without_a_model(said, action):
    found = controls.asked(said)
    assert (found and (found[0], found[1] if action and action[1] else 0)) == action


def test_the_keys_of_editing_and_the_recycle_bin(monkeypatch):
    keys, bins = [], []
    monkeypatch.setattr(controls, "key", lambda *codes, times=1: keys.append(codes))
    monkeypatch.setattr(controls, "open_bin", lambda: bins.append("open"))
    monkeypatch.setattr(controls, "empty_bin", lambda: bins.append("empty") or "It is empty")
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    jarvis = ears.Jarvis(telugu=Telugu())
    assert not jarvis.at_once("delete them"), "nothing was selected: the model has to look"
    assert jarvis.at_once("select all files") and jarvis.at_once("delete them")
    assert not jarvis.at_once("delete them"), "those are gone"
    assert jarvis.at_once("delete the selected files") and jarvis.at_once("copy this")
    assert keys == [(0x11, 0x41), (0x2E,), (0x2E,), (0x11, 0x43)]
    assert jarvis.at_once("open the recycle bin") and jarvis.at_once("empty the recycle bin")
    assert bins == ["open", "empty"]


def test_the_speed_of_a_video_is_set_from_the_slowest(monkeypatch):
    keys = []
    monkeypatch.setattr(controls, "key", lambda *codes, times=1: keys.append(codes[-1]))
    monkeypatch.setattr(controls.time, "sleep", lambda s: None)
    controls.speed(150)
    assert keys == [0xBC] * 8 + [0xBE] * 5  # 0.25, then five steps of a quarter


@pytest.mark.parametrize(
    "heard, meant",
    [
        ("left said open VS Code", "left side open VS Code"),
        ("go back to my channel", "go to my channel"),
        ("keep DaVinci Resolve HP", "keep DaVinci Resolve in HP"),
        ("keep the browser in HP", "keep the browser in HP"),
        ("keep Notepad in bright side", "keep Notepad in right side"),
        ("Cool screen", "full screen"),
        ("blows WhatsApp", "close WhatsApp"),
        ("maximize Bowser", "maximize browser"),
        ("goes to YouTube", "goes to YouTube"),
        ("go back", "go back"),
        ("he said yes", "he said yes"),
    ],
)
def test_words_that_whisper_mishears(heard, meant):
    assert ears.as_command(heard) == meant


def test_a_badly_heard_dish_is_the_one_title_that_is_clearly_nearest():
    titles = ["Chicken Fry in a Cast Iron Pan | వేపుడు", "Tomato Rasam", "Fish Curry Village Style", "Onion Pakoda"]
    videos = [ears.jarvis_videos.Video(str(i), t) for i, t in enumerate(titles)]
    guess = ears.jarvis_videos.guess
    assert guess("part of chicken fried in cost iron", videos) is videos[0]
    assert guess("tomato rossum", videos) is videos[1]
    assert guess("chicken biryani", videos) is None, "another dish"
    assert guess("my brother's wedding", videos) is None and guess("me", videos) is None


def test_answers_in_telugu():
    voice = ears.jarvis_voice
    assert voice.time_(at(18, 30)) == "ఇప్పుడు సమయం సాయంత్రం ఆరు గంటల ముప్పై నిమిషాలు"
    assert voice.date(NOW) == "ఈ రోజు గురువారం, డిసెంబర్ పదిహేడు"
    assert voice.battery(81, True) == "బ్యాటరీ ఎనభై ఒకటి శాతం ఉంది, ఛార్జ్ అవుతోంది"
    assert voice.noted(diary.parse("రేపు ఉదయం ఆరు గంటలకి లేపు", NOW), NOW) == "రేపు ఉదయం ఆరు గంటలకు అలారం పెట్టాను"


def test_a_voice_of_the_users_for_telugu(tmp_path):
    (tmp_path / "said.wav").write_bytes(b"x")
    program = (
        f"import sys\nfor line in sys.stdin: print({str(tmp_path / 'said.wav')!r} if line.strip() else '', flush=True)"
    )
    (tmp_path / "voice.json").write_text(ears.json.dumps({"run": [sys.executable, "-c", program]}), encoding="utf-8")
    voice = ears.jarvis_voice.Telugu(tmp_path / "voice.json")
    try:
        assert voice.wave("నమస్తే") == voice.wave("సరే") == str(tmp_path / "said.wav"), "one program for all"
    finally:
        voice.process.kill()
    assert ears.jarvis_voice.Telugu(tmp_path / "none.json").wave("నమస్తే") == ""


@pytest.mark.parametrize(
    "said, english",
    [
        ("యూట్యూబ్ క్లోజ్ చేయి", "close YouTube"),
        ("తెలుగులో టైప్ చేయి", "type in Telugu"),
        ("నేను చెప్పింది టైప్ చేయి", "type in Telugu"),
        ("టైపింగ్ ఆపు", "stop typing"),
        ("ఈ రోజు వాతావరణం ఎలా ఉంది", "what is the weather"),
        ("గుడ్ మార్నింగ్", "good morning"),
        ("తెలుగు పాటలు ప్లే చేయి", "play Telugu songs"),
        ("డాక్యుమెంట్స్ ఓపెన్ చేయి", "open Documents"),
        ("నా రిమైండర్స్ చెప్పు", "what are my reminders"),
    ],
)
def test_the_new_requests_in_telugu(said, english):
    assert ears.jarvis_telugu.command(said) == english


def test_the_small_network_for_the_name_fits_the_listener():
    with np.load(PATH.parent / "jarvis_name.npz", allow_pickle=False) as file:
        net = {k: file[k] for k in file.files}
    assert 0.2 < float(net["sure"]) < 0.9
    quiet = np.zeros((3, names_heard.FRAMES, 96), np.float32)
    assert (names_heard.score(quiet, net) < float(net["sure"])).all(), "silence is not the name"


def test_a_short_command_is_read_in_a_short_window():
    second = ears.RATE
    assert ears.window(2 * second) == 100 + ears.SPARE_FRAMES, "what was said and the spare, 50 frames a second"
    assert ears.window(2 * second + 1) == 101 + ears.SPARE_FRAMES, "never less than was said"
    assert ears.window(15 * second) == 0, "a long one: the speech server's whole window"
    assert 0 < ears.window(1) < ears.FULL_WINDOW


def test_the_speech_server_is_told_how_much_to_read(monkeypatch):
    asked = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b'{"text": " Jarvis,  open Notepad. ", "segments": [{"words": [{"probability": 0.5}]}]}'

    class Opener:
        def open(self, req, timeout):
            asked.append(req.data)
            return Reply()

    monkeypatch.setattr(ears, "_no_proxy", Opener())
    assert ears.transcribe(np.zeros(2 * ears.RATE, np.int16)) == ("Jarvis, open Notepad.", 0.5)
    assert f'name="audio_ctx"\r\n\r\n{100 + ears.SPARE_FRAMES}\r\n'.encode() in asked[0]
    ears.transcribe(np.zeros(15 * ears.RATE, np.int16))
    assert b"audio_ctx" not in asked[1], "nothing is cut from a long request"


def test_the_speech_reader_and_the_listener_go_first(monkeypatch):
    psutil = pytest.importorskip("psutil")
    moved = []

    class Program:
        def __init__(self, name, high=False):
            self.info, self.high = {"name": name}, high

        def nice(self, value=None):
            if value is None:
                return psutil.HIGH_PRIORITY_CLASS if self.high else psutil.NORMAL_PRIORITY_CLASS
            moved.append(self.info["name"])
            self.high = value == psutil.HIGH_PRIORITY_CLASS

    programs = [Program("Whisper-Server.exe"), Program("notepad.exe"), Program("whisper-server.exe", high=True)]
    me = Program("pythonw.exe")
    monkeypatch.setattr(psutil, "Process", lambda: me)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: programs)
    assert ears.faster_reader() == 2 and moved == ["pythonw.exe", "Whisper-Server.exe"], "nothing else is touched"
    assert ears.faster_reader() == 0 and len(moved) == 2, "once is enough"

    def gone(attrs):
        raise OSError

    monkeypatch.setattr(psutil, "process_iter", gone)
    assert ears.faster_reader() == 0, "the listener goes on without it"


class Server:
    """The speech servers: what each one answers, and what it was asked."""

    def __init__(self, monkeypatch, answers):
        self.answers, self.asked = answers, []
        monkeypatch.setattr(ears, "_no_proxy", self)

    def open(self, req, timeout):
        self.asked.append((req.full_url, b"audio_ctx" in req.data, timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer

        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return ears.json.dumps({"text": answer, "segments": []}).encode()

        return Reply()


def test_a_sentence_said_over_and_over_is_read_again_with_the_whole_window(monkeypatch):
    server = Server(monkeypatch, ["Jarvis, pause. Jarvis, pause. Jarvis, pause.", "Jarvis, pause."])
    monkeypatch.setattr(ears, "fast", ears.Fast())
    assert ears.transcribe(np.zeros(2 * ears.RATE, np.int16))[0] == "Jarvis, pause."
    assert [(url, short) for url, short, _ in server.asked] == [(ears.WHISPER_URL, True), (ears.WHISPER_URL, False)]


def test_the_graphics_chip_reads_when_it_is_ready_and_the_processor_when_it_fails(monkeypatch, tmp_path):
    chip = ears.Fast(tmp_path / "speech.json")
    monkeypatch.setattr(ears, "fast", chip)
    assert chip.settings() is None and chip.make_ready() is False, "no file: nothing is started"
    chip.ready = True
    server = Server(monkeypatch, ["Jarvis, open Notepad.", TimeoutError(), "Jarvis, close it.", "Jarvis, stop."])
    assert ears.transcribe(np.zeros(2 * ears.RATE, np.int16), timeout=15.0)[0] == "Jarvis, open Notepad."
    assert server.asked == [(ears.FAST_URL, False, ears.FAST_S)], "the whole window, and not long waited for"
    assert ears.transcribe(np.zeros(2 * ears.RATE, np.int16))[0] == "Jarvis, close it."
    assert [url for url, _, _ in server.asked[1:]] == [ears.FAST_URL, ears.WHISPER_URL] and not chip.ready
    assert ears.transcribe(np.zeros(2 * ears.RATE, np.int16))[0] == "Jarvis, stop."
    assert server.asked[-1][0] == ears.WHISPER_URL, "not asked again until it has answered"


def test_the_speech_reader_on_the_graphics_chip_is_started_and_asked_once(monkeypatch, tmp_path):
    program, model = tmp_path / "whisper-server.exe", tmp_path / "model.bin"
    program.write_bytes(b"")
    model.write_bytes(b"")
    told = {"program": str(program), "model": str(model), "hint": "Names: Jarvis."}
    (tmp_path / "speech.json").write_text(ears.json.dumps(told), encoding="utf-8")
    chip = ears.Fast(tmp_path / "speech.json")
    started, up = [], []

    class Popen:
        def __init__(self, args, **how):
            started.append(args)
            up.append(True)

        def poll(self):
            return None

    monkeypatch.setattr(ears.subprocess, "Popen", Popen)
    monkeypatch.setattr(ears.Fast, "answers", staticmethod(lambda: bool(up)))
    monkeypatch.setattr(ears, "faster_reader", lambda: 0)
    ended = []
    monkeypatch.setattr(ears.Fast, "end", lambda self, told: ended.append(told["program"]))
    server = Server(monkeypatch, [TimeoutError(), ""])
    assert chip.make_ready() is False and ended == [str(program)], "silent: ended, by its own path"
    assert len(started) == 1 and started[0][0] == str(program) and str(model) in started[0]
    assert started[0][started[0].index("--prompt") + 1] == "Names: Jarvis."
    assert chip.make_ready() is True and chip.ready and len(started) == 1, "it was there: only asked"
    assert server.asked[-1] == (ears.FAST_URL, False, ears.WARM_S), "its first answer may take long"
    assert chip.make_ready() is True and len(server.asked) == 2, "ready: left alone"


def test_an_app_called_v_something_is_opened():
    names = ears.jarvis_links.Names()
    assert names.right("Jarvis, OpenV compressor.") == "Jarvis, open V compressor."
    assert names.right("Jarvis, Open-V backup") == "Jarvis, open V backup"
    assert names.right("the openvpn window") == "the openvpn window"
    assert ears.as_command("often, we compressor") == "open we compressor"


@pytest.mark.parametrize(
    "question, here",
    [
        ("what is the capital of France", True),
        ("how many grams are in a pound", True),
        ("who wrote Hamlet", True),
        ("explain photosynthesis", True),
        ("what is this", False),
        ("what is on the screen", False),
        ("how do I open Notepad", False),
        ("what is the weather in Chennai", False),
        ("who won the match today", False),
        ("open Notepad", False),
        ("close the browser", False),
        ("what is the name of the place\n(Screens: one)", False),
        ("ఫ్రాన్స్ రాజధాని ఏమిటి", False),
        ("what is " + "very " * 40 + "long", False),
    ],
)
def test_only_a_plain_question_is_answered_without_the_app(question, here):
    assert ears.jarvis_answers.plain(question) is here


class Model:
    """The model: what it replies, and what it was asked."""

    def __init__(self, text="", stop="end_turn", fails=None):
        self.text, self.stop, self.fails, self.asked = text, stop, fails, []
        self.messages = self

    def create(self, **asked):
        self.asked.append(asked)
        if self.fails:
            raise self.fails

        class Block:
            type, text = "text", self.text

        class Thought:
            type = "thinking"

        class Reply:
            stop_reason, content = self.stop, [Thought(), Block()]

        return Reply()


def test_the_model_the_app_is_set_to_answers_a_question(tmp_path):
    answers = ears.jarvis_answers
    settings = tmp_path / "settings.json"
    assert answers.model(settings) == "", "no settings: nobody is asked"
    settings.write_text('{"provider": "openai:gpt-6-luna"}', encoding="utf-8")
    assert answers.model(settings) == "", "another company's model: the app answers"
    settings.write_text('{"provider": "anthropic:claude-haiku-5-5"}', encoding="utf-8")
    assert answers.model(settings) == "claude-haiku-5-5"
    assert answers.answer("who wrote Hamlet", client=Model("x")) is None, "no model named: not asked"
    small = Model("  William Shakespeare\nwrote Hamlet. ")
    assert answers.answer("who wrote Hamlet", "claude-haiku-5-5", client=small) == "William Shakespeare wrote Hamlet."
    asked = small.asked[0]
    assert asked["model"] == "claude-haiku-5-5" and asked["messages"] == [
        {"role": "user", "content": "who wrote Hamlet"}
    ]
    assert asked["thinking"] == {"type": "disabled"} and asked["output_config"] == {"effort": "low"}
    big = Model("Paris.")
    assert answers.answer("capital of France", "claude-opus-5-5", client=big) == "Paris."
    assert "thinking" not in big.asked[0], "the others cannot answer without thinking"
    assert answers.answer("who won today", "claude-haiku-5-5", client=Model("LOOK.")) is None, "the app looks it up"
    assert answers.answer("x", "claude-haiku-5-5", client=Model("No.", stop="refusal")) is None
    assert answers.answer("x", "claude-haiku-5-5", client=Model("Cut", stop="max_tokens")) is None
    assert answers.answer("x", "claude-haiku-5-5", client=Model(fails=TimeoutError())) is None
    assert answers.key("Freefall-test:no-such-key") == ""


def test_the_library_is_loaded_ahead_and_one_connection_is_kept(monkeypatch):
    answers = ears.jarvis_answers
    made = []

    class Library:
        class Timeout:
            def __init__(self, all_of_it, connect):
                self.all_of_it, self.connect = all_of_it, connect

        class Anthropic:
            def __init__(self, api_key, timeout, max_retries):
                self.api_key = api_key
                made.append((timeout.all_of_it, timeout.connect, max_retries))

    monkeypatch.setattr(answers, "loaded", False)
    monkeypatch.setattr(answers, "_client", None)
    monkeypatch.setitem(sys.modules, "anthropic", None)  # not installed
    assert answers.load() is False and answers.loaded is False, "no library: the app answers everything"
    monkeypatch.setitem(sys.modules, "anthropic", Library)
    assert answers.load() is True and answers.loaded is True
    first = answers.asker("one")
    assert answers.asker("one") is first, "the same key: the same connection"
    assert answers.asker("two") is not first, "a new key in the app: a new connection"
    assert made == [(answers.WAIT_S, 3.0, 0)] * 2, "never waits long, knows a dead network in 3 s, never asks twice"


def test_a_plain_question_is_answered_aloud_and_another_goes_to_the_app(monkeypatch):
    asked, spoken = [], []
    replies = iter(["Paris is the capital of France.", None, None])
    monkeypatch.setattr(ears.jarvis_answers, "answer", lambda question: asked.append(question) or next(replies))
    monkeypatch.setattr(ears.jarvis_voice, "speak", lambda text, telugu: spoken.append(text) or True)
    monkeypatch.setattr(ears.jarvis_answers, "loaded", False)
    _, sent, seen = hear(monkeypatch, "Jarvis, what is the capital of France?")
    assert asked == [] and sent == [("run_task", "what is the capital of France")], "not loaded yet: the app does it"
    monkeypatch.setattr(ears.jarvis_answers, "loaded", True)
    _, sent, seen = hear(monkeypatch, "Jarvis, what is the capital of France?")
    assert asked == ["what is the capital of France"] and sent == [], "not to the app"
    assert spoken == ["Paris is the capital of France."]
    assert seen[-2:] == [("thinking", "Thinking\u2026"), ("sent", "Paris is the capital of France.")]
    _, sent, seen = hear(monkeypatch, "Jarvis, who is the fastest runner of all?")
    assert sent == [("run_task", "who is the fastest runner of all")], "no answer here: the app does it"
    assert seen[-1] == ("sent", "On it: who is the fastest runner of all") and len(spoken) == 1
    _, sent, seen = hear(monkeypatch, "Jarvis, what does that message say?")
    assert len(asked) == 2 and sent == [("run_task", "what does that message say")], (
        "about the screen: never asked here"
    )
    monkeypatch.setattr(ears.jarvis_answers, "unreachable", True)
    _, sent, seen = hear(monkeypatch, "Jarvis, who is the fastest runner of all?")
    assert sent == [] and spoken[-1] == "I cannot reach the internet right now", "the app could not ask either"


def test_a_question_that_does_not_get_out_of_the_pc_is_known_as_that():
    answers = ears.jarvis_answers

    class ConnectError(Exception):
        pass

    class Client:
        def __init__(self, cause):
            self.messages, self.cause = self, cause

        def create(self, **asked):
            raise RuntimeError("no answer") from self.cause

    assert answers.answer("what is two plus two", "claude-haiku-5-5", client=Client(ConnectError())) is None
    assert answers.unreachable, "the internet is gone"
    assert answers.answer("what is two plus two", "claude-haiku-5-5", client=Client(ValueError())) is None
    assert not answers.unreachable, "the service was there and said no: the app may try"


@pytest.mark.parametrize(
    "said, done, keys, times",
    [
        ("Cut here.", "Cut here", (0x11, 0x42), 1),
        ("cut", "Cut here", (0x11, 0x42), 1),
        ("please split this clip", "Cut here", (0x11, 0x42), 1),
        ("delete this clip", "Delete and close the gap", (0x10, 0x08), 1),
        ("delete it", "Delete and close the gap", (0x10, 0x08), 1),
        ("ripple delete", "Delete and close the gap", (0x10, 0x08), 1),
        ("delete this clip and leave the gap", "Delete, the gap stays", (0x08,), 1),
        ("trim the start", "Trim the start", (0x10, 0xDB), 1),
        ("trim the end of this clip", "Trim the end", (0x10, 0xDD), 1),
        ("ripple trim the start", "Trim the start, close the gap", (0x11, 0x10, 0xDB), 1),
        ("trim the end and close the gap", "Trim the end, close the gap", (0x11, 0x10, 0xDD), 1),
        ("play", "Play", (0x20,), 1),
        ("play the timeline", "Play", (0x20,), 1),
        ("pause", "Pause", (0x4B,), 1),
        ("play backwards", "Play backwards", (0x4A,), 1),
        ("go to the beginning", "Start of the timeline", (0x24,), 1),
        ("go to the end of the timeline", "End of the timeline", (0x23,), 1),
        ("next clip", "Next clip", (0x28,), 1),
        ("go to the previous cut", "Previous clip", (0x26,), 1),
        ("forward 5 seconds", "Forward 5 seconds", (0x10, 0x27), 5),
        ("go back ten seconds", "Back 10 seconds", (0x10, 0x25), 10),
        ("back a second", "Back 1 second", (0x10, 0x25), 1),
        ("forward 900 seconds", "Forward 60 seconds", (0x10, 0x27), 60),
        ("next frame", "Forward 1 frame", (0x27,), 1),
        ("3 frames back", "Back 3 frames", (0x25,), 3),
        ("select this clip", "Select the clip", (0x10, 0x56), 1),
        ("select everything after here", "Select everything after here", (0x12, 0x59), 1),
        ("mark in", "In point", (0x49,), 1),
        ("set the out point here", "Out point", (0x4F,), 1),
        ("clear in and out", "Clear in and out", (0x12, 0x58), 1),
        ("add a marker", "Marker", (0x4D,), 1),
        ("add a transition", "Transition", (0x11, 0x54), 1),
        ("redo", "Redo", (0x11, 0x10, 0x5A), 1),
        ("zoom in", "Zoom in", (0x11, 0xBB), 1),
        ("zoom out", "Zoom out", (0x11, 0xBD), 1),
        ("show me the whole timeline", "The whole timeline", (0x10, 0x5A), 1),
        ("blade tool", "Blade tool", (0x42,), 1),
        ("switch to the pointer", "Pointer tool", (0x41,), 1),
        ("trim mode", "Trim tool", (0x54,), 1),
        ("turn off snapping", "Snapping on or off", (0x4E,), 1),
        ("disable this clip", "Clip on or off", (0x44,), 1),
        ("append to the end", "Append at the end", (0x10, 0x7B), 1),
        ("new timeline", "New timeline", (0x11, 0x4E), 1),
        ("import media", "Import", (0x11, 0x49), 1),
        ("go to the color page", "Color page", (0x10, 0x36), 1),
        ("open the edit page", "Edit page", (0x10, 0x34), 1),
        ("cut page", "Cut page", (0x10, 0x33), 1),
        ("fair light page", "Fairlight page", (0x10, 0x37), 1),
        ("deliver page", "Deliver page", (0x10, 0x38), 1),
    ],
)
def test_an_edit_said_aloud_is_the_key_davinci_resolve_has_for_it(said, done, keys, times):
    edit = ears.jarvis_resolve.asked(said)
    assert (edit.done, edit.keys, edit.times) == (done, keys, times)


@pytest.mark.parametrize(
    "said",
    [
        "cut the selected clip",  # the clipboard's cut, as in every program
        "open Notepad",
        "play a song",
        "play the video",
        "pause the video",
        "delete the file",
        "trim",
        "normal",
        "go to the last page",
        "cut here and then add a transition and play it",
        "what is a transition",
        "forward",
    ],
)
def test_what_is_not_an_edit_is_left_to_the_rest_of_jarvis(said):
    assert ears.jarvis_resolve.asked(said) is None


def test_the_keys_are_pressed_together_with_their_scan_codes_and_let_go_in_reverse(monkeypatch):
    resolve, sent = ears.jarvis_resolve, []

    class Keyboard:
        @staticmethod
        def MapVirtualKeyW(code, kind):
            return code + 1000

        @staticmethod
        def keybd_event(code, scan, flags, extra):
            sent.append((code, scan, flags))

    monkeypatch.setattr(resolve.time, "sleep", lambda s: sent.append(s))
    PRESS(resolve.Edit("Back 2 seconds", (0x10, 0x25), 2), user32=Keyboard, between=0.5)
    once = [(0x10, 1016, 0), (0x25, 1037, 1), (0x25, 1037, 3), (0x10, 1016, 2)]  # the arrow is an extended key
    assert sent == [*once, 0.5, *once]


def test_davinci_resolve_is_edited_by_voice_only_while_it_is_in_front(monkeypatch):
    pressed = []
    monkeypatch.setattr(ears.jarvis_resolve, "press", lambda edit: pressed.append((edit.keys, edit.times)))
    monkeypatch.setattr(ears.jarvis_resolve.time, "sleep", lambda s: None)
    _, sent, seen = hear(monkeypatch, "Jarvis, redo.")
    assert pressed == [], "another window is in front: no key of Resolve's"
    monkeypatch.setattr(ears.jarvis_resolve, "in_front", lambda desktop: True)
    states, sent, seen = hear(monkeypatch, "Jarvis, cut here.", "Jarvis, forward 5 seconds", "Jarvis, again")
    assert pressed == [((0x11, 0x42), 1), ((0x10, 0x27), 5), ((0x10, 0x27), 5)] and sent == [], "not to the app"
    assert seen[-3:] == [
        ("sent", "Resolve: Cut here"),
        ("sent", "Resolve: Forward 5 seconds"),
        ("sent", "Resolve: Forward 5 seconds"),
    ]
    _, sent, _ = hear(monkeypatch, "Jarvis, open Notepad.")
    assert sent == [("run_task", "open Notepad")] and len(pressed) == 3, "everything else as before"


def test_play_alone_is_for_the_song_that_waits_not_for_resolve(monkeypatch):
    pressed = []
    monkeypatch.setattr(ears.jarvis_resolve, "press", lambda edit: pressed.append(edit.keys))
    monkeypatch.setattr(ears.jarvis_resolve, "in_front", lambda desktop: True)
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu())
    jarvis.quiet.paused = True
    assert jarvis.edit("play") is False and pressed == []
    assert jarvis.edit("play the timeline") is True and pressed == [(0x20,)]
    jarvis.quiet.paused = False
    assert jarvis.edit("play") is True and pressed == [(0x20,), (0x20,)]


def test_resolve_is_in_front_when_its_program_has_the_keyboard():
    class Desktop:
        def __init__(self, front, program):
            self.user32 = type("U", (), {"GetForegroundWindow": staticmethod(lambda: front)})
            self.program = program

        def names(self, hwnd):
            return "a project", self.program

    assert IN_FRONT(Desktop(7, "Resolve")) is True
    assert IN_FRONT(Desktop(7, "msedge")) is False
    assert IN_FRONT(Desktop(0, "Resolve")) is False, "no window in front"


@pytest.mark.parametrize(
    "said, number",
    [
        ("98765 43210", "919876543210"),
        ("9876543210.", "919876543210"),
        ("nine eight seven six five, four three two one zero", "919876543210"),
        ("double nine 8 triple seven 6 5 4 3", "919987776543"),
        ("plus 91 98765 43210", "919876543210"),
        ("09876543210", "919876543210"),
        ("1 415 555 2671", "14155552671"),
        ("98765", ""),
        ("call him tomorrow", ""),
    ],
)
def test_a_phone_number_said_aloud_is_written_the_way_whatsapp_wants_it(said, number):
    assert ears.jarvis_people.phone(said) == number


def test_a_mail_address_said_aloud_is_put_together():
    address = ears.jarvis_people.address
    assert address("ravi at example dot com") == "ravi@example.com"
    assert address("Ravi.Kumar@Example.co.in.") == "ravi.kumar@example.co.in"
    assert address("ravi kumar at the rate example dot com") == "ravikumar@example.com"
    assert address("ravi example com") == ""


@pytest.mark.parametrize(
    "said, kind, who, text, about",
    [
        ("send a WhatsApp message to Ravi saying I will be late", "chat", "Ravi", "I will be late", ""),
        ("Send a message to Ravi Kumar, I will be late.", "chat", "Ravi Kumar", "I will be late", ""),
        ("please message Ravi that the video is ready", "chat", "Ravi", "the video is ready", ""),
        ("WhatsApp Anu: call me", "chat", "Anu", "call me", ""),
        ("tell Ravi on WhatsApp that I am coming", "chat", "Ravi", "I am coming", ""),
        ("send a message to Ravi on WhatsApp saying that lunch is ready", "chat", "Ravi", "lunch is ready", ""),
        ("send a message to Ravi", "chat", "Ravi", "", ""),
        ("open the chat with Ravi", "chat", "Ravi", "", ""),
        ("send an email to Ravi about the invoice saying it is paid", "mail", "Ravi", "it is paid", "the invoice"),
        ("email Ravi saying thank you", "mail", "Ravi", "thank you", ""),
        ("write a mail to Ravi", "mail", "Ravi", "", ""),
    ],
)
def test_a_message_or_a_mail_is_understood(said, kind, who, text, about):
    assert ears.jarvis_people.wanted(said) == ears.jarvis_people.Letter(kind, who, text, about)


@pytest.mark.parametrize(
    "said", ["open WhatsApp", "send it", "read my messages", "what is a message", "open my mail", "tell me a story"]
)
def test_what_is_no_message_is_left_alone(said):
    assert ears.jarvis_people.wanted(said) is None


def test_people_are_kept_in_a_file_and_a_message_waits_to_be_sent(tmp_path, monkeypatch):
    people_of, opened = ears.jarvis_people, []
    monkeypatch.setattr(people_of, "open_link", opened.append)
    people = people_of.People(tmp_path / "people.json")
    letter = people_of.Letter("chat", "Ravi", "I will be late")
    assert people.write(letter) == "I have no WhatsApp number for Ravi. Say: Ravi's number is, and the number"
    assert opened == [] and people.waiting() is None
    assert people.learn("Ravi Kumar's number is 98765 43210") == "Saved. Ravi Kumar: 98765 43210"
    assert people.learn("Ravi Kumar's email is ravi at example dot com.") == "Saved. Ravi Kumar: ravi@example.com"
    assert people.learn("Anu's number is seven") == "I did not get Anu's number. Say it again, slowly"
    assert people.learn("what is Ravi's number") == ""
    assert people.all() == {"ravi kumar": {"name": "Ravi Kumar", "phone": "919876543210", "mail": "ravi@example.com"}}
    assert people.write(letter, now=100.0) == "For Ravi Kumar: I will be late. Say: Jarvis, send it"
    assert opened == ["https://web.whatsapp.com/send?phone=919876543210&text=I%20will%20be%20late"]
    assert people.waiting(now=100.0 + people_of.SEND_S - 1) == letter
    assert people.waiting(now=100.0 + people_of.SEND_S + 1) is None, "too long ago: nothing is sent"
    mail = people_of.Letter("mail", "ravi", "it is paid & done", "the invoice")
    assert people.write(mail).startswith("For Ravi Kumar: it is paid")
    assert opened[-1] == "mailto:ravi@example.com?subject=the%20invoice&body=it%20is%20paid%20%26%20done"
    assert people.write(people_of.Letter("chat", "Ravi lunch is ready", "")).startswith(
        "For Ravi Kumar: lunch is ready"
    )
    assert people.write(people_of.Letter("chat", "ravi", "")) == "The chat with Ravi Kumar is open"
    people.learn("Ravi Teja's number is 91234 56789")
    assert people.find("ravi") is None, "two of that name: neither"
    assert people.find("teja")["phone"] == "919123456789"


def test_send_it_sends_only_what_was_written_and_only_in_its_own_window(monkeypatch):
    is_it, keys, sends = ears.jarvis_people.is_it, ears.jarvis_people.keys, ears.jarvis_people.sends
    assert is_it("chat", "(2) WhatsApp - Microsoft Edge", "msedge") and not is_it("chat", "YouTube - Edge", "msedge")
    assert is_it("mail", "the invoice - Message (HTML)", "OUTLOOK") and is_it("mail", "New mail", "olk")
    assert not is_it("mail", "DaVinci Resolve", "Resolve")
    assert keys("chat") == (0x0D,) and keys("mail") == (0x11, 0x0D)
    assert sends("send it") is True and sends("Yes, send the message now.") is True and sends("send") is True
    assert sends("don't send it") is False and sends("cancel it") is False
    assert sends("send a message to Ravi") is None and sends("open Notepad") is None

    front, pressed, opened, spoken = ["YouTube - Edge", "msedge"], [], [], []

    class Desktop:
        user32 = type("U", (), {"GetForegroundWindow": staticmethod(lambda: 5)})

        def names(self, hwnd):
            return tuple(front)

    monkeypatch.setattr(win, "Desktop", Desktop)
    monkeypatch.setattr(ears.jarvis_resolve, "press", lambda edit: pressed.append(edit.keys))
    monkeypatch.setattr(ears.jarvis_people, "open_link", opened.append)
    monkeypatch.setattr(ears.jarvis_voice, "speak", lambda text, telugu: spoken.append(text) or True)
    monkeypatch.setattr(ears, "control", lambda op, **args: {"value": "ok"})
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    sign = FakeSign()
    jarvis = ears.Jarvis(sign=sign, telugu=Telugu())

    def say(text):
        monkeypatch.setattr(ears, "transcribe", lambda pcm: (text, 0.9))
        jarvis.spoke_until = 0.0
        jarvis.hear(None)
        return sign.seen[-1][1]

    assert say("Jarvis, Ravi's number is 98765 43210") == "Saved. Ravi: 98765 43210"
    assert say("Jarvis, send it") != "Sent to Ravi" and pressed == [], "nothing is written: nothing is sent"
    assert say("Jarvis, send a WhatsApp message to Ravi saying I will be late") == (
        "For Ravi: I will be late. Say: Jarvis, send it"
    )
    assert opened == ["https://web.whatsapp.com/send?phone=919876543210&text=I%20will%20be%20late"]
    assert spoken[-1] == "For Ravi: I will be late. Say: Jarvis, send it", "read back before it goes"
    assert say("Jarvis, send it") == "Bring WhatsApp in front, then say: Jarvis, send it" and pressed == []
    front[0] = "WhatsApp - Microsoft Edge"
    assert say("Jarvis, send it") == "Sent to Ravi" and pressed == [(0x0D,)]
    assert say("Jarvis, send it") != "Sent to Ravi" and pressed == [(0x0D,)], "sent once"
    say("Jarvis, message Ravi that I am here")
    assert say("Jarvis, don't send it") == "Not sent. It is still written there"
    say("Jarvis, message Ravi that I am here")
    say("Jarvis, stop")
    assert jarvis.people.waiting() is None and pressed == [(0x0D,)], "after stop nothing is sent"


def test_several_edits_in_one_sentence_are_done_one_after_the_other(monkeypatch):
    resolve = ears.jarvis_resolve
    done = lambda said: [edit.done for edit in resolve.chain(said) or []]  # noqa: E731
    assert done("cut here, forward 5 seconds and cut again") == ["Cut here", "Forward 5 seconds", "Cut here"]
    assert done("go to the beginning and then play") == ["Start of the timeline", "Play"]
    assert done("select this clip and delete it and leave the gap, then zoom out") == [
        "Select the clip",
        "Delete, the gap stays",
        "Zoom out",
    ]
    assert done("next clip, again, again") == ["Next clip", "Next clip", "Next clip"]
    assert done("mark in, forward 10 seconds, mark out") == ["In point", "Forward 10 seconds", "Out point"]
    assert resolve.chain("cut here") is None, "one alone is no chain"
    assert resolve.chain("cut here and open Notepad") is None, "a part that is no edit: nothing of it is done"
    assert resolve.chain("again and again") is None
    assert resolve.chain(", ".join(["next frame"] * 9)) is None, "too many: the app's way"
    pressed, waits = [], []
    monkeypatch.setattr(resolve, "press", lambda edit: pressed.append(edit.keys))
    monkeypatch.setattr(resolve.time, "sleep", waits.append)
    resolve.press_all(resolve.chain("cut here, next frame and cut again"), between=0.2)
    assert pressed == [(0x11, 0x42), (0x27,), (0x11, 0x42)] and waits == [0.2, 0.2]
    monkeypatch.setattr(resolve, "in_front", lambda desktop: True)
    _, sent, seen = hear(monkeypatch, "Jarvis, cut here, forward 2 seconds and cut again.")
    assert sent == [] and seen[-1] == ("sent", "Resolve: Cut here, Forward 2 seconds, Cut here")
    assert pressed[3:] == [(0x11, 0x42), (0x10, 0x27), (0x11, 0x42)]


def notifications(path, *toasts):
    """A database as Windows keeps it: (program, what it says as XML or None, seconds since 1970)."""
    import sqlite3

    db = sqlite3.connect(path)
    db.execute("create table NotificationHandler (RecordId integer primary key, PrimaryId text)")
    db.execute(
        "create table Notification ([Order] integer primary key, HandlerId integer, Type text, Payload blob,"
        " ArrivalTime int64)"
    )
    for i, (program, payload, at) in enumerate(toasts, 1):
        db.execute("insert into NotificationHandler values (?, ?)", (i, program))
        kind = "tile" if payload is None else "toast"
        arrived = int(at * 10_000_000) + 116444736000000000
        db.execute("insert into Notification values (?, ?, ?, ?, ?)", (i, i, kind, (payload or "").encode(), arrived))
    db.commit()
    db.close()


def toast(*lines, site=""):
    texts = "".join(f"<text>{line}</text>" for line in lines)
    by = f'<text placement="attribution">{site}</text>' if site else ""
    return f'<toast><visual><binding template="ToastGeneric">{texts}{by}<image src="x.png"/></binding></visual></toast>'


@pytest.mark.parametrize(
    "said, kind",
    [
        ("read my notifications", "new"),
        ("Read out my new messages.", "new"),
        ("any new messages", "new"),
        ("do I have any notifications", "new"),
        ("what did I miss", "new"),
        ("please read all my notifications", "all"),
        ("read the message from Ravi", ""),
        ("send a message to Ravi", ""),
        ("open notifications", ""),
        ("read this page", ""),
    ],
)
def test_the_notifications_are_read_only_when_asked_for(said, kind):
    assert ears.jarvis_notices.wants(said) == kind


def test_the_notifications_windows_keeps_are_said_newest_first(tmp_path):
    notices = ears.jarvis_notices
    path = tmp_path / "wpndatabase.db"
    notifications(
        path,
        ("MSEdge", toast("Ravi", "I am   coming", site="web.whatsapp.com"), 1000.0),
        ("Microsoft.OutlookForWindows_8wekyb3d8bbwe!Microsoft.OutlookforWindows", toast("Anu", "The invoice"), 2000.0),
        ("Microsoft.WindowsStore_8wekyb3d8bbwe!App", None, 3000.0),  # a tile: not a notification
        ("C:\\Program Files\\Some Tool\\PhotoTool.exe", toast("Export finished"), 500.0),
        ("Chrome", "<toast><visual><binding><text>broken", 2500.0),
        (
            "Chrome",
            '<!DOCTYPE x [<!ENTITY a "b">]><toast><visual><binding><text>&a;</text></binding></visual></toast>',
            2600.0,
        ),
        ("com.freefall.app", toast("JARVIS", "its own"), 2700.0),
    )
    found = notices.recent(900.0, path)
    assert [(n.app, n.text, n.at) for n in found] == [
        ("Outlook", "Anu: The invoice", 2000.0),
        ("WhatsApp", "Ravi: I am coming", 1000.0),
    ]
    assert notices.said(found) == "2 new notifications. Outlook, Anu: The invoice. WhatsApp, Ravi: I am coming"
    assert [n.app for n in notices.recent(0.0, path)] == ["Outlook", "WhatsApp", "Photo Tool"]
    assert notices.said([]) == "No new notifications" and notices.said([], "all") == "No notifications"
    assert notices.said(found[:1], "all") == "1 notification. Outlook, Anu: The invoice"
    many = [notices.Notice("Edge", f"page {i}", float(i)) for i in range(8)]
    assert notices.said(many).endswith("Edge, page 4. And 3 more")
    assert notices.recent(0.0, tmp_path / "none.db") is None
    assert notices.app("Microsoft.MicrosoftEdge.Stable_8wekyb3d8bbwe!App") == "Edge", "Edge from the Store"
    assert notices.app("Windows.SystemToast.SecurityCenter") == "Windows Security"
    assert notices.app("Microsoft.ScreenSketch_8wekyb3d8bbwe!App") == "Snipping Tool"
    assert notices.said(None) == "I cannot read the notifications"
    assert len(notices.words(toast("x" * 500))[0]) == notices.LONGEST


def test_jarvis_reads_the_notifications_out_and_then_only_the_new_ones(monkeypatch, tmp_path):
    import time as clock

    path, spoken = tmp_path / "wpndatabase.db", []
    notifications(path, ("MSEdge", toast("Ravi", "I am coming", site="web.whatsapp.com"), clock.time() - 60))
    monkeypatch.setattr(ears.jarvis_notices, "PATH", path)
    monkeypatch.setattr(ears.jarvis_voice, "speak", lambda text, telugu: spoken.append(text) or True)
    monkeypatch.setattr(ears, "control", lambda op, **args: {"value": "ok"})
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    sign = FakeSign()
    jarvis = ears.Jarvis(sign=sign, telugu=Telugu())

    def say(text):
        monkeypatch.setattr(ears, "transcribe", lambda pcm: (text, 0.9))
        jarvis.spoke_until = 0.0
        jarvis.hear(None)
        return sign.seen[-1][1]

    assert say("Jarvis, read my notifications") == "1 new notification. WhatsApp, Ravi: I am coming"
    assert spoken[-1] == "1 new notification. WhatsApp, Ravi: I am coming"
    assert say("Jarvis, any new messages?") == "No new notifications", "already read out"
    assert say("Jarvis, read all my notifications") == "1 notification. WhatsApp, Ravi: I am coming"


@pytest.mark.parametrize(
    "said, what, who, text, app",
    [
        ("call Ravi", "call", "Ravi", "", ""),
        ("Call Ravi Kumar on my phone.", "call", "Ravi Kumar", "", ""),
        ("make a call to 98765 43210", "call", "98765 43210", "", ""),
        ("hang up", "end", "", "", ""),
        ("end the call", "end", "", "", ""),
        ("answer the call", "answer", "", "", ""),
        ("phone battery", "battery", "", "", ""),
        ("what is my phone's battery level", "battery", "", "", ""),
        ("open WhatsApp on my phone", "open", "", "", "WhatsApp"),
        ("open the V Camera app on my phone", "open", "", "", "V Camera"),
        ("take a photo on my phone", "photo", "", "", ""),
        ("take a screenshot of my phone", "shot", "", "", ""),
        ("volume up on my phone", "up", "", "", ""),
        ("phone volume down", "down", "", "", ""),
        ("mute my phone", "mute", "", "", ""),
        ("lock my phone", "lock", "", "", ""),
        ("wake up my phone", "wake", "", "", ""),
        ("pause the music on my phone", "pause", "", "", ""),
        ("next song on my phone", "next", "", "", ""),
        ("go back on my phone", "back", "", "", ""),
        ("send an SMS to Ravi saying I am late", "sms", "Ravi", "I am late", ""),
        ("type hello there on my phone", "type", "", "hello there", ""),
        ("connect my phone without the cable", "wifi", "", "", ""),
        ("is my phone connected", "status", "", "", ""),
    ],
)
def test_a_request_for_the_phone_is_understood(said, what, who, text, app):
    assert ears.jarvis_phone.asked(said) == ears.jarvis_phone.Ask(what, who, text, app)


@pytest.mark.parametrize(
    "said",
    [
        "open WhatsApp",
        "volume up",
        "lock my computer",
        "call it a day",
        "take a screenshot",
        "pause the video",
        "cut here",
    ],
)
def test_what_is_for_the_pc_is_not_done_on_the_phone(said):
    assert ears.jarvis_phone.asked(said) is None


class Adb:
    """The phone's side: what was run, and what it answers."""

    def __init__(self, devices="emulator-5554\tdevice\nR58M12ABC\tdevice\n", replies=None, fails=None):
        self.devices, self.replies, self.fails, self.ran = devices, replies or {}, fails, []

    def __call__(self, args, timeout=8.0):
        if self.fails:
            raise self.fails
        self.ran.append(args)
        if args == ["devices"]:
            return "List of devices attached\n" + self.devices
        if args[0] == "connect":
            self.devices = f"{args[1]}\tdevice\n"
            return "connected"
        return next((reply for part, reply in self.replies.items() if part in args[-1]), "")

    def shells(self):
        return [args[-1] for args in self.ran if "shell" in args]


def test_the_phone_does_what_is_asked_and_an_emulator_is_never_touched(monkeypatch, tmp_path):
    phones = ears.jarvis_phone
    people = ears.jarvis_people.People(tmp_path / "people.json")
    people.learn("Ravi's number is 98765 43210")
    phone = phones.Phone(tmp_path / "phone.json")
    adb = Adb(replies={"dumpsys battery": "  level: 81\n", "pm list": "package:com.vijju.vcamera\npackage:com.x.y\n"})
    monkeypatch.setattr(phones, "run", adb)
    do = lambda said: phone.do(phones.asked(said), people, wait=lambda s: None)  # noqa: E731
    assert do("call Ravi") == "Calling Ravi"
    assert adb.ran[-1] == ["-s", "R58M12ABC", "shell", "am start -a android.intent.action.CALL -d tel:+919876543210"]
    assert all(args[1] != "emulator-5554" for args in adb.ran if args[0] == "-s"), "never the emulator"
    assert do("call 91234 56789") == "Calling 91234 56789" and adb.shells()[-1].endswith("tel:+919123456789")
    assert do("call Anu") == "I have no number for Anu. Say: Anu's number is, and the number"
    assert do("hang up") == "The call is ended" and adb.shells()[-1] == "input keyevent 6"
    assert do("phone battery") == "The phone's battery is at 81 percent"
    assert do("open WhatsApp on my phone") == "WhatsApp is open on the phone"
    assert adb.shells()[-1] == "monkey -p com.whatsapp 1"
    assert do("open camera on my phone") and adb.shells()[-1] == "am start -a android.media.action.STILL_IMAGE_CAMERA"
    assert do("open V Camera on my phone") == "V Camera is open on the phone"
    assert adb.shells()[-1] == "monkey -p com.vijju.vcamera 1", "found among the phone's own apps"
    assert do("open Zomato on my phone") == "I do not find Zomato on the phone"
    assert do("take a photo on my phone") == "Photo taken, if the phone was unlocked"
    assert adb.shells()[-3:] == [
        "input keyevent 224",
        "am start -a android.media.action.STILL_IMAGE_CAMERA",
        "input keyevent 27",
    ]
    assert do("type it's here; rm -rf / on my phone") == "Typed on the phone"
    assert adb.shells()[-1] == "input text 'it'\\''s%shere;%srm%s-rf%s/'", "one word for the phone's shell"
    assert do("send an SMS to Ravi saying I'm late") == "The SMS for Ravi is written on the phone. Tap send there"
    assert adb.shells()[-1].endswith("-d sms:+919876543210 --es sms_body 'I'\\''m late'")
    assert do("is my phone connected") == "Your phone is connected by cable"


def test_without_the_cable_the_phone_is_found_again_at_its_address(monkeypatch, tmp_path):
    phones = ears.jarvis_phone
    phone = phones.Phone(tmp_path / "phone.json")
    adb = Adb(
        devices="R58M12ABC\tdevice\n",
        replies={"wlan0": "    inet 192.168.1.23/24 brd 192.168.1.255 scope global wlan0"},
    )
    monkeypatch.setattr(phones, "run", adb)
    said = phone.do(phones.asked("connect my phone without the cable"))
    assert said.startswith("Done.") and adb.ran[-1] == ["-s", "R58M12ABC", "tcpip", "5555"]
    assert phone.remembered() == "192.168.1.23"
    adb.devices = ""  # the cable is out
    assert phone.do(phones.asked("phone volume up")) == "Phone volume up"
    assert ["connect", "192.168.1.23:5555"] in adb.ran and adb.ran[-1][:2] == ["-s", "192.168.1.23:5555"]
    assert phone.do(phones.asked("is my phone connected")) == "Your phone is connected without the cable"
    (tmp_path / "phone.json").write_text('{"address": "example.com; calc"}')
    assert phone.remembered() == "", "only an address is used"


def test_a_phone_that_is_not_there_is_said_so(monkeypatch, tmp_path):
    phones = ears.jarvis_phone
    phone, ask = phones.Phone(tmp_path / "phone.json"), phones.asked("phone battery")
    monkeypatch.setattr(phones, "run", Adb(devices="emulator-5554\tdevice\nR58M12ABC\tunauthorized\n"))
    assert phone.do(ask) == phones.NOT_HERE, "an emulator and a phone that did not allow it are not the phone"
    monkeypatch.setattr(phones, "run", Adb(fails=FileNotFoundError("adb")))
    assert phone.do(ask) == "The Android tools are not on this PC, so I cannot reach the phone"
    monkeypatch.setattr(phones, "run", Adb(fails=TimeoutError("adb")))
    assert phone.do(ask) == "The phone did not answer"


def test_jarvis_calls_from_the_phone_and_says_who(monkeypatch):
    adb, spoken = Adb(), []
    monkeypatch.setattr(ears.jarvis_phone, "run", adb)
    monkeypatch.setattr(ears.jarvis_voice, "speak", lambda text, telugu: spoken.append(text) or True)
    monkeypatch.setattr(ears, "control", lambda op, **args: {"value": "ok"})
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    sign = FakeSign()
    jarvis = ears.Jarvis(sign=sign, telugu=Telugu())

    def say(text):
        monkeypatch.setattr(ears, "transcribe", lambda pcm: (text, 0.9))
        jarvis.spoke_until = 0.0
        jarvis.hear(None)
        return sign.seen[-1][1]

    say("Jarvis, Ravi's number is 98765 43210")
    assert say("Jarvis, call Ravi.") == "Calling Ravi" and spoken[-1] == "Calling Ravi"
    assert adb.shells()[-1] == "am start -a android.intent.action.CALL -d tel:+919876543210"
    assert say("Jarvis, hang up") == "The call is ended"
    monkeypatch.setattr(ears.jarvis_phone, "run", Adb(devices=""))
    assert say("Jarvis, phone battery") == ears.jarvis_phone.NOT_HERE


@pytest.mark.parametrize(
    ("said", "kind"),
    [
        ("learn my voice", "learn"),
        ("Remember my voice.", "learn"),
        ("Love my voice", "learn"),
        ("learn my voice from the PC", "learn"),
        ("learn my voice now.", "learn"),
        ("I love my voice", ""),
        ("listen only to me", "only"),
        ("only listen to my voice", "only"),
        ("listen to everyone", "everyone"),
        ("listen to everybody again", "everyone"),
        ("forget my voice", "forget"),
        ("listen to this song", ""),
        ("play my voice note", ""),
    ],
)
def test_a_request_about_his_voice_is_understood(said, kind):
    assert ears.jarvis_speaker.asked(said) == kind


def voice_of(pcm):
    """A speaker network for the tests: who speaks is the first sample of the sound."""
    who = int(pcm[0])
    if who == 0:  # nobody: what the network is warmed with
        return np.full(8, 8**-0.5, np.float32)
    seen = np.zeros(8, np.float32)
    seen[who % 8] = 1.0
    return seen


def listener_with_a_voice(monkeypatch, tmp_path, embed=voice_of):
    sent, spoken = [], []
    monkeypatch.setattr(ears.jarvis_voice, "speak", lambda text, telugu: spoken.append(text) or True)
    monkeypatch.setattr(ears, "control", lambda op, **args: sent.append(args.get("text")) or {"value": "ok"})
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    sign = FakeSign()
    jarvis = ears.Jarvis(sign=sign, telugu=Telugu())
    jarvis.me = ears.jarvis_speaker.Me(tmp_path / "voice", embed=embed)

    def say(text, who=1, seconds=2.0):
        monkeypatch.setattr(ears, "transcribe", lambda pcm: (text, 0.9))
        jarvis.spoke_until = 0.0
        jarvis.hear(np.full(int(seconds * ears.RATE), who, np.int16))
        return sign.seen[-1][1]

    return jarvis, say, sent, spoken


def test_jarvis_learns_his_voice_and_then_does_only_what_he_says(monkeypatch, tmp_path):
    jarvis, say, sent, spoken = listener_with_a_voice(monkeypatch, tmp_path)
    assert say("Jarvis, listen only to me") == "I do not know your voice yet. Say: Jarvis, learn my voice"
    assert say("Jarvis, learn my voice.").startswith("Say Jarvis and a short request, 10 times")
    assert jarvis.learns()
    assert say("Open Notepad.") == 'Say "Jarvis" and a short request (0 of 10 done)', "without the name: no sample"
    assert say("Jarvis.", seconds=0.6).endswith("(0 of 10 done)"), "the name alone tells too little"
    for n in range(1, 10):
        assert say("Jarvis, open Notepad.") == f'Say "Jarvis" and a short request ({n} of 10 done)'
    assert sent == [], "what he says while JARVIS learns is not done"
    assert say("Jarvis, what is the time").startswith("I know your voice now, and I listen only to you")
    assert spoken[-1].endswith("say: Jarvis, listen to everyone") and not jarvis.learns()
    assert len(list((tmp_path / "voice").glob("sample_*.wav"))) == 10 and (tmp_path / "voice" / "voice.json").is_file()
    assert jarvis.me.only and jarvis.me.level == ears.jarvis_speaker.CEILING
    # From here on only he is obeyed.
    assert say("Jarvis, open Notepad.") == "On it: open Notepad" and sent == ["open Notepad"]
    assert say("Jarvis, close it.", who=2).startswith("That did not sound like you") and sent == ["open Notepad"]
    assert say("Jarvis, learn my voice.", who=2).startswith("That did not sound like you"), "nor is his voice replaced"
    assert say("Jarvis, stop.", who=2) != "", "anybody may stop JARVIS"
    assert say("Jarvis, listen to everyone.", who=2) == "I listen to everyone now", "so that a cold never locks him out"
    assert say("Jarvis, close Notepad.", who=2) == "On it: close Notepad"
    assert say("Jarvis, listen only to me.") == "I listen only to you now"
    assert say("Jarvis, close it.", who=2).startswith("That did not sound like you")
    # It is kept for the next start, and taken away when he says so.
    again = ears.jarvis_speaker.Me(tmp_path / "voice", embed=voice_of)
    assert again.only and again.known and again.mine(np.full(ears.RATE, 2, np.int16))[0] is False
    assert again.mine(None) == (True, 1.0) and again.mine(np.full(ears.RATE, 1, np.int16)) == (True, 1.0)
    assert say("Jarvis, forget my voice.") == "I forgot your voice. I listen to everyone"
    assert (
        not list((tmp_path / "voice").iterdir())
        and not ears.jarvis_speaker.Me(tmp_path / "voice", embed=voice_of).known
    )
    assert say("Jarvis, open Paint.", who=2) == "On it: open Paint"


def test_learning_his_voice_ends_on_stop_and_is_not_done_from_noise(monkeypatch, tmp_path):
    jarvis, say, sent, spoken = listener_with_a_voice(monkeypatch, tmp_path)
    say("Jarvis, learn my voice.")
    say("Jarvis, open Notepad.")
    assert say("Jarvis, stop.") == "I stopped. Your voice is not learned" and not jarvis.learns()
    assert say("Jarvis, open Notepad.") == "On it: open Notepad" and not jarvis.me.only
    # Ten sentences by ten voices are not one voice.
    say("Jarvis, learn my voice.")
    for who in range(1, 10):
        say("Jarvis, open Notepad.", who=who % 8 or 9)
    assert say("Jarvis, open Notepad.", who=10).startswith("I could not learn your voice: it was too noisy")
    assert not jarvis.me.known and not jarvis.me.only
    # One other voice among his is left out.
    say("Jarvis, learn my voice.")
    for who in (1, 1, 1, 2, 1, 1, 1, 1, 1):
        say("Jarvis, open Notepad.", who=who)
    assert say("Jarvis, open Notepad.").startswith("I know your voice now")
    assert jarvis.me.mine(np.full(ears.RATE, 2, np.int16))[0] is False


def test_without_the_voice_network_nothing_is_learned_and_nobody_is_locked_out(monkeypatch, tmp_path):
    jarvis, say, sent, spoken = listener_with_a_voice(monkeypatch, tmp_path)
    jarvis.me = ears.jarvis_speaker.Me(tmp_path / "voice")
    jarvis.me.net.model = tmp_path / "no-network.onnx"
    assert say("Jarvis, learn my voice.") == "I cannot learn a voice on this PC: the voice network is not installed"
    assert not jarvis.learns()

    def gone(pcm):
        raise FileNotFoundError("speaker.onnx")

    me = ears.jarvis_speaker.Me(tmp_path / "voice", embed=gone)
    me.picture, me.only = np.ones(8, np.float32), True
    assert me.mine(np.full(ears.RATE, 2, np.int16)) == (True, 1.0), "the network is gone: everybody is heard"


def test_a_request_jarvis_does_itself_is_not_an_answer_to_what_the_model_asked(monkeypatch, tmp_path):
    jarvis, say, sent, spoken = listener_with_a_voice(monkeypatch, tmp_path)
    asked_back = lambda: ("love my voice", "What would you like me to do?", ears.time.monotonic() + 60)  # noqa: E731
    jarvis.asked = asked_back()
    assert say("Jarvis, learn my voice.").startswith("Say Jarvis and a short request, 10 times"), "as at 2:01 AM"
    assert sent == [] and jarvis.learns() and jarvis.asked is None
    say("Jarvis, stop.")
    jarvis.asked = asked_back()
    assert say("Jarvis, phone battery") == ears.jarvis_phone.NOT_HERE and sent == []
    jarvis.asked = asked_back()
    say("Jarvis, the second one.")
    assert len(sent) == 1 and 'The user answers: "the second one"' in sent[0], "an answer is still an answer"
    for said in ("learn my voice", "Listen to everyone.", "call Ravi", "read my notifications", "cut here and play"):
        assert ears.in_english(said), said
    for said in ("yes", "the second one", "Ravi", "Notepad", ""):
        assert not ears.in_english(said), said
    assert not ears.Jarvis.perhaps_telugu("Jarvis, learn my voice.", 0.9, True), (
        "plain English: not looked at in Telugu"
    )
    assert ears.Jarvis.perhaps_telugu("Jarvis, learn my voice.", 0.6, True)


def test_a_busy_pc_does_not_hold_a_request_up_for_the_voice(monkeypatch, tmp_path):
    go_on, sent = ears.threading.Event(), []

    def slow(pcm):
        go_on.wait(5)
        return voice_of(pcm)

    monkeypatch.setattr(ears, "VOICE_S", 0.05)
    monkeypatch.setattr(ears, "control", lambda op, **args: sent.append(args.get("text")) or {"value": "ok"})
    monkeypatch.setattr(ears, "beep", lambda kind: None)
    monkeypatch.setattr(ears, "transcribe", lambda pcm: ("Jarvis, open Notepad.", 0.9))
    jarvis = ears.Jarvis(sign=FakeSign(), telugu=Telugu())
    jarvis.me = ears.jarvis_speaker.Me(tmp_path / "voice", embed=slow)
    jarvis.me.picture, jarvis.me.only = voice_of(np.full(8, 1, np.int16)), True
    sentence = ears.Sentence(np.full(2 * ears.RATE, 2, np.int16), jarvis.telugu)
    assert sentence.his(jarvis.me, 0) is None, "it is being compared, beside everything else"
    jarvis.hear(sentence.pcm16, sentence=sentence)
    assert sent == ["open Notepad"], "not known in time: done, as before he taught his voice"
    go_on.set()
    assert sentence.his(jarvis.me, 5) == (False, 0.0), "compared once, and known a moment later"


def test_the_name_spotter_is_told_how_sure_it_is_of_his_voice(monkeypatch, tmp_path):
    speaker = ears.jarvis_speaker
    assert speaker.name_level([0.9] * 9 + [0.1], 0.35) == 0.35, "one bad sample changes nothing"
    assert speaker.name_level([0.3] * 10, 0.35) == 0.24, "less sure of him: it speaks up sooner"
    assert speaker.name_level([0.05] * 10, 0.35) == 0.35, "it does not hear him at all: no setting helps that"
    assert speaker.name_level([0.26, 0.9, 0.9], 0.35) == 0.21 and speaker.name_level([0.24, 0.9], 0.35) == 0.35
    his = [0.652, 0.89, 0.418, 0.127, 0.7, 0.976, 0.936, 0.013, 0.789, 0.101]  # his own ten, 2026-12-23
    assert speaker.name_level(his, 0.35) == 0.33, "not down to where every video would be taken for him"

    class Spotter:
        sure, score, fed = 0.35, 0.0, 0

        def feed(self, pcm):
            self.fed += len(pcm)
            self.score = 0.3 if pcm.any() else 0.0

    spotter = Spotter()
    sounds = [np.full(2 * ears.RATE, 1, np.int16)] * 3
    assert speaker.name_peaks(sounds, spotter) == [0.3, 0.3, 0.3] and spotter.fed >= 3 * 5 * ears.RATE
    me = speaker.Me(tmp_path / "voice", embed=voice_of)
    me.begin()
    for sound in sounds:
        me.add(sound)
    assert me.finish(spotter).startswith("I know your voice now") and me.name_sure == 0.24
    assert speaker.Me(tmp_path / "voice", embed=voice_of).name_sure == 0.24
    # The live spotter is set to it when the microphone is listened to, and back when the voice is forgotten.
    jarvis, say, sent, spoken = listener_with_a_voice(monkeypatch, tmp_path)
    live = Spotter()
    live.net = {"sure": np.float32(0.35)}
    jarvis.spotter = live
    monkeypatch.setattr(ears.jarvis_name, "Spotter", Spotter)
    say("Jarvis, learn my voice.")
    for _ in range(10):
        say("Jarvis, open Notepad.")
    assert live.sure == 0.24
    say("Jarvis, forget my voice.")
    assert live.sure == pytest.approx(0.35)


def test_the_sound_for_the_speaker_network_is_made_as_it_was_taught():
    feats = ears.jarvis_speaker.fbank((np.sin(np.arange(ears.RATE) / 20) * 8000).astype(np.int16))
    assert feats.shape == (98, 80) and feats.dtype == np.float32
    assert np.abs(feats.mean(axis=0)).max() < 1e-3 and np.isfinite(feats).all()
    assert ears.jarvis_speaker.fbank(np.zeros(100, np.int16)).shape == (1, 80)


@pytest.mark.parametrize(
    ("reply", "made"),
    [
        (
            {"text": " Jarvis, open VS Code. ", "language": "english", "segments": [{"avg_logprob": -0.1}]},
            "Jarvis, open VS Code.",
        ),
        (
            {"text": "Jarvis, open Notepad.", "segments": [{"avg_logprob": -0.2}, {"avg_logprob": -0.4}]},
            "Jarvis, open Notepad.",
        ),
        ({"text": "\u0c28\u0c4b\u0c1f\u0c4d", "language": "telugu", "segments": [{"avg_logprob": -0.1}]}, None),
        ({"text": "notepad kholo", "language": "Hindi", "segments": [{"avg_logprob": -0.1}]}, None),
        ({"text": "\u0c28\u0c4b\u0c1f\u0c4d open", "segments": []}, None),
        ({"text": "Thank you.", "language": "English", "segments": [{"avg_logprob": -0.3, "no_speech_prob": 0.9}]}, ""),
    ],
)
def test_what_the_internet_reader_answers_is_used_only_when_it_is_english(reply, made):
    heard = ears.jarvis_online.made_of(reply)
    assert (heard and heard[0]) == made if made is not None else heard is None
    if made:
        assert 0.7 < heard[1] <= 1.0


def an_internet_reader(tmp_path, monkeypatch, heard=("Jarvis, open VS Code.", 0.9), fails=None):
    online, read = ears.jarvis_online.Online(tmp_path / "internet.json", key=lambda: "a-key"), []

    def answer(pcm16, timeout=2.5):
        read.append(len(pcm16))
        if fails:
            raise fails
        return heard

    monkeypatch.setattr(online, "read", answer)
    monkeypatch.setattr(ears, "online", online)
    monkeypatch.setattr(ears.threading, "Thread", Now)
    return online, read


def test_the_internet_reads_what_is_for_jarvis_and_counts_when_this_pc_is_not_sure(tmp_path, monkeypatch):
    online, read = an_internet_reader(tmp_path, monkeypatch)
    local = [("Jarvis, open the S code.", 0.5)]
    monkeypatch.setattr(ears, "on_this_pc", lambda pcm16, timeout=30.0: local[0])
    pcm = np.zeros(2 * ears.RATE, np.int16)
    assert ears.transcribe(pcm) == local[0] and read == [], "speech that may not be for JARVIS stays on this PC"
    assert ears.Sentence(pcm, None).english() == local[0] and read == []
    assert ears.Sentence(pcm, None, mine=True).english() == ("Jarvis, open VS Code.", 0.9) and len(read) == 1
    assert not getattr(ears._reads, "mine", False), "only that one sentence"
    local[0] = ("Jarvis, open Notepad.", 0.95)
    assert ears.Sentence(pcm, None, mine=True).english() == local[0], "this PC is sure: its own reading counts"
    local[0] = ("Jarvis, open Notepad. " * 12, 0.95)
    assert ears.Sentence(pcm, None, mine=True).english()[0] == "Jarvis, open VS Code.", "one sentence over and over"
    local[0] = ("Jarvis, open the S code.", 0.5)
    monkeypatch.setattr(online, "read", lambda pcm16, timeout=2.5: ("Jarvis, open this code.", 0.4))
    assert ears.Sentence(pcm, None, mine=True).english() == local[0], "the internet is less sure: this PC's counts"
    monkeypatch.setattr(online, "read", lambda pcm16, timeout=2.5: None)  # it heard another language
    assert ears.Sentence(pcm, None, mine=True).english() == local[0]

    def gone(pcm16, timeout=30.0):
        raise ConnectionError("no speech server")

    monkeypatch.setattr(ears, "on_this_pc", gone)
    with pytest.raises(ConnectionError):
        ears.Sentence(pcm, None, mine=True).english()
    monkeypatch.setattr(online, "read", lambda pcm16, timeout=2.5: ("Jarvis, open Paint.", 0.8))
    assert ears.Sentence(pcm, None, mine=True).english() == ("Jarvis, open Paint.", 0.8), "this PC's reader is gone"


def test_the_internet_reader_rests_after_a_no_and_is_never_asked_too_often(tmp_path, monkeypatch):
    onlines = ears.jarvis_online
    online, read = an_internet_reader(tmp_path, monkeypatch, fails=onlines.Refused(429))
    monkeypatch.setattr(ears, "on_this_pc", lambda pcm16, timeout=30.0: ("Jarvis, open the S code.", 0.5))
    pcm = np.zeros(2 * ears.RATE, np.int16)
    assert ears.Sentence(pcm, None, mine=True).english() == ("Jarvis, open the S code.", 0.5) and len(read) == 1
    assert not online.ready() and online.secret == "a-key"
    assert ears.Sentence(pcm, None, mine=True).english()[1] == 0.5 and len(read) == 1, "nothing is sent while it rests"
    online.rest_until = 0.0
    online.failed(onlines.Refused(401))
    assert online.secret == "" and online.rest_until - ears.time.monotonic() > 3000, "the key was refused"
    # No more than 15 a minute.
    online = onlines.Online(tmp_path / "internet.json", key=lambda: "a-key")
    assert online.ready()
    online.sent.extend([ears.time.monotonic()] * 15)
    assert not online.ready()
    online.sent.clear()
    online.sent.extend([ears.time.monotonic() - 61] * 15)
    assert online.ready()
    assert not onlines.Online(tmp_path / "internet.json", key=lambda: "").ready(), "no key: nothing is sent"
    assert onlines.Online(tmp_path / "internet.json", key=lambda: "a-key").begin(np.zeros(100, np.int16)) is None


def test_the_internet_reader_is_asked_in_the_form_the_service_takes(tmp_path, monkeypatch):
    onlines = ears.jarvis_online
    online, asked = onlines.Online(tmp_path / "internet.json", key=lambda: "a-key"), []

    def post(url, body, headers, timeout):
        asked.append((url, body, headers))
        return 200, b'{"text": "Jarvis, open Notepad.", "language": "english", "segments": [{"avg_logprob": -0.1}]}'

    monkeypatch.setattr(online, "post", post)
    online.hint = "Jarvis, VS Code"
    assert online.have_key() and online.read(np.zeros(ears.RATE, np.int16))[0] == "Jarvis, open Notepad."
    url, body, headers = asked[0]
    assert url == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert headers["Authorization"] == "Bearer a-key" and headers["Content-Type"].startswith(
        "multipart/form-data; boundary="
    )
    for part in (b'name="model"\r\n\r\nwhisper-large-v3-turbo', b'name="response_format"\r\n\r\nverbose_json'):
        assert part in body
    assert b'name="prompt"\r\n\r\nJarvis, VS Code' in body and b'filename="speech.wav"' in body and b"RIFF" in body
    assert b"language" not in body, "the service says which language it heard"
    (tmp_path / "internet.json").write_text(
        '{"url": "https://example.com/v1/audio/transcriptions", "model": "whisper-1"}'
    )
    online.read(np.zeros(ears.RATE, np.int16))
    assert asked[1][0] == "https://example.com/v1/audio/transcriptions" and b"whisper-1" in asked[1][1]
    monkeypatch.setattr(online, "post", lambda url, body, headers, timeout: (401, b""))
    with pytest.raises(onlines.Refused):
        online.read(np.zeros(ears.RATE, np.int16))


@pytest.mark.parametrize(
    ("said", "on"),
    [
        ("read on the internet too", True),
        ("use the internet reader", True),
        ("read only on this PC", False),
        ("stop using the internet for speech", False),
        ("search the internet for cats", None),
        ("read this page", None),
    ],
)
def test_reading_on_the_internet_is_switched_by_voice(said, on):
    assert ears.jarvis_online.asked(said) is on


def test_jarvis_says_whether_he_reads_on_the_internet(monkeypatch, tmp_path):
    assert hear(monkeypatch, "Jarvis, read on the internet too.")[2][-1][1].startswith(
        "There is no key for the internet reader"
    )
    assert hear(monkeypatch, "Jarvis, read only on this PC.")[2][-1][1] == "I read what you say only on this PC now"
    online = ears.jarvis_online.Online(tmp_path / "internet.json", key=lambda: "a-key")
    monkeypatch.setattr(ears, "online", online)
    assert not online.ready(), "switched off just now"
    assert (
        hear(monkeypatch, "Jarvis, read on the internet too.")[2][-1][1]
        == "I read what you say on the internet too now"
    )
    assert online.ready()
