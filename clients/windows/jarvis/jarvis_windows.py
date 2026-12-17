"""Put windows where the user says, without a model: "keep File Explorer on
the right side", "keep the browser one side", "maximize this", "move this to
the other screen", "close File Explorer". Only moves, restores, maximizes,
minimizes and closes windows; it sends no keys or clicks and takes no focus.
Closing asks the app, as its X does: an app with unsaved work shows its own
question.
"""

from __future__ import annotations

import ctypes
import re
import time
from ctypes import wintypes
from functools import partial
from pathlib import Path

_SIDE = r"(?:hand\s+)?(?:side|half|part|segment|corner)"
_VERB = r"(?:keep|put|move|drag|place|shift|snap|set|bring|give|push|send|take|get)"
_DISPLAY = r"(?:screen|monitor|display)"
# The first screen is the main one, with the taskbar's clock.
_SCREEN_1 = rf"(?:the\s+|my\s+)?(?:first|1st|main|laptop)\s+{_DISPLAY}|{_DISPLAY}\s+(?:number\s+)?(?:1|one)"
# The second one is also called by its maker: "the HP monitor".
_SCREEN_2 = (
    rf"(?:the\s+|my\s+)?(?:second|2nd|(?:hp|h\.?\s?p\.?|dell|lg|samsung|acer|benq|aoc|lenovo|external)(?:'s)?)\s+{_DISPLAY}"
    rf"|{_DISPLAY}\s+(?:number\s+)?(?:2|two)"
)
# With two screens side by side: "the left screen", "right side screen".
_SCREEN_LEFT, _SCREEN_RIGHT = (
    rf"(?:the\s+|my\s+)?{side}(?:[\s-]+hand)?(?:\s+side)?\s+{_DISPLAY}" for side in ("left", "right")
)
_SCREENS = (
    ("first", _SCREEN_1),
    ("second", _SCREEN_2),
    ("left_screen", _SCREEN_LEFT),
    ("right_screen", _SCREEN_RIGHT),
    ("browser_screen", rf"(?:the\s+|my\s+)?browser(?:'s)?\s+{_DISPLAY}"),  # the one the browser is on
)
_PLACES = (
    *_SCREENS,
    ("screen", rf"(?:the\s+|my\s+)?(?:other|another|next|big|external)\s+{_DISPLAY}"),
    ("full", r"(?:the\s+)?(?:full|whole|entire)\s*(?:screen|size)?|maximi[sz]ed?"),
    ("right", rf"(?:the\s+|my\s+)?right(?:\s+{_SIDE})?"),
    ("left", rf"(?:the\s+|my\s+)?left(?:\s+{_SIDE})?|one\s+{_SIDE}"),
    ("other", rf"(?:the\s+)?(?:other|another|opposite|next)\s+{_SIDE}"),
)
_PLACE = "|".join(f"(?P<{name}>{rx})" for name, rx in _PLACES)
_MOVE = re.compile(
    rf"^(?:please\s+|can you\s+|could you\s+)*{_VERB}\s+(?P<what>.{{0,50}}?)[\s,]*"
    rf"(?:\b(?:to|on|in|at|into|onto|as)\s+)?(?:{_PLACE})(?:\s+of\s+(?:the\s+|my\s+)?screen)?(?:\s+please)?$",
    re.IGNORECASE,
)
# "open YouTube in screen 1": the screen, apart from what to open.
_SCREEN = "|".join(f"(?P<{name}>{rx})" for name, rx in _SCREENS)
_ON_SCREEN = re.compile(rf"(?:^|[\s,]+)(?:(?:to|on|in|at|of)\s+)?(?:{_SCREEN})[\s.]*$", re.IGNORECASE)
# "in HP", "on the laptop": without "screen" only after such a word.
_ON_IT = re.compile(
    r"[\s,]+(?:to|on|in|at|of)\s+(?:the\s+|my\s+)?(?:(?P<first>laptop)|(?P<second>hp|h\.?\s?p\.?|monitor|tv))[\s.]*$",
    re.IGNORECASE,
)
_HALF = rf"(?:the\s+|my\s+)?(?P<side>left|right)(?:[\s-]+hand)?\s+{_SIDE}"
_ON_SIDE = re.compile(
    rf"(?:^|[\s,]+)(?:(?:to|on|in|at)\s+)?{_HALF}[\s.]*$|[\s,]+(?:to|on|at)\s+the\s+(?P<bare>left|right)[\s.]*$",
    re.IGNORECASE,
)
# The side first: "in left side open VS Code", "open left side VS Code".
_SIDE_THEN = re.compile(
    rf"^(?:(?P<verb>open|keep|put)\s+)?(?:(?:to|on|in|at)\s+)?{_HALF}[\s,.]+(?:and\s+)?(?P<what>\S.*)$", re.IGNORECASE
)
# The screen first: "on the right screen, open YouTube", "open right side screen, YouTube".
_SCREEN_THEN = re.compile(
    rf"^(?P<open>open\s+)?(?:(?:to|on|in|at)\s+)?(?:{_SCREEN})[\s,.]+(?:and\s+)?(?P<what>\S.*)$",
    re.IGNORECASE,
)
_OPENS = re.compile(r"^(?:open|go\s+to|show|search|play|keep|put)\b", re.IGNORECASE)
# Only a screen: from now on everything opens there.
_USE = re.compile(
    rf"^(?:please\s+)?(?:(?:always\s+|only\s+)*(?:use|select|choose|remember|work\s+(?:on|in)|switch\s+to|go\s+to|open)"
    rf"(?:\s+(?:everything|all|only|always|it\s+all|things))*(?:\s+(?:on|in|to))?)\s+(?:only\s+)?(?:{_SCREEN})(?:\s+(?:only|always))*$",
    re.IGNORECASE,
)
_USE_ANY = re.compile(
    rf"^(?:please\s+)?use\s+(?:both|any|all)(?:\s+(?:the|my|of\s+the))?\s+{_DISPLAY}s?$", re.IGNORECASE
)
# "open it in the second screen", "show me in second screen": the window in front.
_IT = re.compile(r"^(?:(?:open|show|keep|put|move|bring)\s+)?(?:me|it|this|that|this\s+window)?$", re.IGNORECASE)
_KEEP = re.compile(rf"^(?:please\s+)?{_VERB}\s+(?P<what>.{{2,50}})$", re.IGNORECASE)
_SIZE = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)*"
    # Whisper writes "maxima is", "Max-Mace" for maximize.
    r"(?:(?P<full>maximi[sz]e|max[\w-]{2,}|full\s*(?:screen|stream))|(?P<hide>minimi[sz]e))\s*(?P<what>.{0,50}?)(?:\s+please)?$",
    re.IGNORECASE,
)
_MAKE_FULL = re.compile(
    r"^(?:please\s+)?make\s+(?P<what>.{1,50}?)\s+(?P<full>full\s*screen|bigger|big)$", re.IGNORECASE
)
# The side first: "keep right side, File Explorer".
_SIDE_FIRST = re.compile(
    rf"^(?:{_VERB}\s+|here[,\s]+)?(?:on\s+|to\s+|in\s+)?(?:the\s+)?(?:(?P<right>right)|(?P<left>left))\s+{_SIDE}[\s,]+"
    r"(?P<what>.{3,50})$",
    re.IGNORECASE,
)
_CLOSE = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)*(?:close|quit|exit)\s+(?P<what>.{3,50}?)(?:\s+please)?$", re.IGNORECASE
)
# More than one named window, or a part of one: a task for the model.
_NOT_ONE_WINDOW = re.compile(
    r"\b(?:all|every|everything|both|except|but|other|others|tabs?|and|then|browsers|windows|files?(?!\s+explorer)|this|that|it)\b",
    re.IGNORECASE,
)
# The window in front, however it is called ("this home", "it", "the window").
_THIS = re.compile(r"^(?:this\b.*|it|that|(?:the\s+|my\s+)?(?:current\s+)?(?:window|page|screen|app)|)$", re.IGNORECASE)
_FILLER = re.compile(r"\b(?:the|my|a|an|window|windows|app|application|page|screen|open|opened)\b", re.IGNORECASE)
_BROWSERS = ("msedge", "chrome", "firefox", "brave", "opera", "vivaldi")
# Spoken names that are not in the window's title or program name.
_ALIASES = (
    (re.compile(r"\bexplore[r]?\b|\bfolders?\b|\bfile manager\b", re.I), ("explorer",)),
    (re.compile(r"\bbrowser\b|\binternet\b", re.I), _BROWSERS),
    (re.compile(r"\bedge\b", re.I), ("msedge",)),
    (re.compile(r"\bda\s?vinci\b", re.I), ("resolve",)),
    (re.compile(r"\b(?:vs|v s|visual studio) co(?:de|re|rd)\b", re.I), ("code",)),
)
# How Whisper hears "keep" at times: meant only when a window is named after it.
_MISHEARD = re.compile(r"^(?:hit|kept|keeps|kit|kipp?\w{0,2})\W+", re.IGNORECASE)
_AGAIN = re.compile(r"[.,;]\s*(?:keep|hit|put)\s+it$", re.IGNORECASE)  # "... right side. Keep it"
# Not windows to move: the desktop, the taskbar, and Windows' own surfaces.
_SHELL = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Windows.UI.Core.CoreWindow"}


def _name(m: re.Match) -> str:
    return next(name for name, _ in _SCREENS if m.groupdict().get(name))


def on_screen(text: str, sides: bool = True) -> tuple[str, str]:
    """`text` without the place it names at its end or its start, and that
    place: a screen (first, second, left_screen, right_screen,
    browser_screen), a side (left, right; not without `sides`), both
    ("second+left"), or ""."""
    text, screen, side = text.strip(" .,!?"), "", ""
    for _ in range(3):
        if not screen and (m := _ON_SCREEN.search(text) or _ON_IT.search(text)):
            text, screen = text[: m.start()], _name(m)
        elif sides and not side and (m := _ON_SIDE.search(text)):
            text, side = text[: m.start()], (m["side"] or m["bare"]).lower()
        elif not screen and (m := _SCREEN_THEN.match(text)) and (m["open"] or _OPENS.match(m["what"])):
            text = m["what"] if _OPENS.match(m["what"]) else f"open {m['what']}"
            screen = _name(m)
        elif sides and not side and (m := _SIDE_THEN.match(text)) and (m["verb"] or _OPENS.match(m["what"])):
            text = m["what"] if _OPENS.match(m["what"]) else f"{m['verb']} {m['what']}"
            side = m["side"].lower()
        else:
            break
    return text, "+".join(x for x in (screen, side) if x)


def use(text: str) -> str | None:
    """The screen to open everything on from now on ("use the second screen",
    "open the HP monitor"); "" for any screen; None: no such request."""
    text = text.strip().strip(" .,!?")
    if _USE_ANY.match(text):
        return ""
    m = _USE.match(text)
    return _name(m) if m and not m["browser_screen"] else None


def parse(text: str) -> tuple[str, str] | None:
    """(place, what) for a window command: the place is left, right, other,
    full, hide, screen, close, or one of `on_screen`; what is "" for the
    window in front (never to close). None: not one."""
    text = _AGAIN.sub("", text.strip().strip(" .,!?"))
    text, misheard = _MISHEARD.subn("keep ", text)
    rest, place = on_screen(text)
    if place and not misheard and _IT.match(rest):
        return place, ""
    # "keep the browser on the left side of the second screen", "drag it to the laptop"
    if ("+" in place or place in dict(_SCREENS)) and (m := _KEEP.match(rest)) and not re.search(r"\band\b", rest):
        if not misheard or not _THIS.match(m["what"]):
            return place, "" if _THIS.match(m["what"]) else m["what"]
    m = _CLOSE.match(text)
    if m:
        return None if _NOT_ONE_WINDOW.search(m["what"]) else ("close", m["what"])
    for rx in (_SIZE, _MAKE_FULL, _MOVE, _SIDE_FIRST):
        m = rx.match(text)
        if m:
            place = next(k for k, v in m.groupdict().items() if v and k != "what")
            what = (m["what"] or "").strip(" ,")
            if _THIS.match(what):
                return None if misheard else (place, "")
            return place, what
    return None


def wanted(what: str, title: str, program: str) -> bool:
    """Is the window with this title and program the one called `what`?"""
    for rx, programs in _ALIASES:
        if rx.search(what):
            return program.lower() in programs
    words = _FILLER.sub(" ", what).lower().split()
    have = f"{title} {program}".lower()
    return bool(words) and all(w in have for w in words)


def slot(place: str, work: tuple[int, int, int, int], now: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """The half of `work` (left, top, right, bottom) for a window that is at `now`."""
    left, top, right, bottom = work
    middle = (left + right) // 2
    if place == "other":  # from the right half to the left; from anywhere else to the right
        place = "left" if (now[0] + now[2]) // 2 > middle + 40 else "right"
    return (left, top, middle, bottom) if place == "left" else (middle, top, right, bottom)


def _called(program: str) -> str:
    """The name `open` and `find` know a program by."""
    known = {"code": "VS Code", "explorer": "File Explorer", "resolve": "DaVinci Resolve", "windowsterminal": "Terminal",
             "winword": "Word", "powerpnt": "PowerPoint"}  # fmt: skip
    return "browser" if program.lower() in _BROWSERS else known.get(program.lower(), program)


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def _box(r: wintypes.RECT) -> tuple[int, int, int, int]:
    return r.left, r.top, r.right, r.bottom


class Desktop:
    """The open windows, front to back."""

    def __init__(self):
        self.user32 = u = ctypes.WinDLL("user32")
        self.kernel32 = ctypes.WinDLL("kernel32")
        self.dwm = ctypes.WinDLL("dwmapi")
        u.GetForegroundWindow.restype = u.MonitorFromWindow.restype = ctypes.c_void_p
        u.GetWindow.restype = self.kernel32.OpenProcess.restype = ctypes.c_void_p
        u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, *[ctypes.c_int] * 4, ctypes.c_uint]

    def _attribute(self, hwnd: int, which: int, value) -> bool:
        return (
            self.dwm.DwmGetWindowAttribute(ctypes.c_void_p(hwnd), which, ctypes.byref(value), ctypes.sizeof(value)) == 0
        )

    def movable(self, hwnd: int) -> bool:
        h = ctypes.c_void_p(hwnd)
        name = ctypes.create_unicode_buffer(128)
        self.user32.GetClassNameW(h, name, 128)
        cloaked = ctypes.c_int(0)  # on another virtual desktop, or a suspended Store app
        self._attribute(hwnd, 14, cloaked)
        style = self.user32.GetWindowLongW(h, -20)
        owned = self.user32.GetWindow(h, 4)
        return bool(
            self.user32.IsWindowVisible(h)
            and not cloaked.value
            and not style & 0x80  # WS_EX_TOOLWINDOW
            and not owned
            and name.value not in _SHELL
            and self.user32.GetWindowTextLengthW(h)
        )

    def names(self, hwnd: int) -> tuple[str, str]:
        h, title = ctypes.c_void_p(hwnd), ctypes.create_unicode_buffer(256)
        self.user32.GetWindowTextW(h, title, 256)
        pid, program, size = wintypes.DWORD(), ctypes.create_unicode_buffer(512), wintypes.DWORD(512)
        self.user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        process = self.kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if process:
            self.kernel32.QueryFullProcessImageNameW(ctypes.c_void_p(process), 0, program, ctypes.byref(size))
            self.kernel32.CloseHandle(ctypes.c_void_p(process))
        return title.value, Path(program.value).stem

    def windows(self) -> list[int]:
        found: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def each(hwnd, _):
            if hwnd and self.movable(hwnd):
                found.append(hwnd)
            return True

        self.user32.EnumWindows(each, None)
        return found

    def find(self, what: str) -> int | None:
        """The window called `what` nearest the front; "" is the one in front."""
        if not what:
            hwnd = self.user32.GetForegroundWindow()
            if hwnd and self.movable(hwnd):
                return hwnd
            # The taskbar or a small tool window is in front: the one under it.
            return next((h for h in self.windows() if not self.user32.IsIconic(ctypes.c_void_p(h))), None)
        return next((h for h in self.windows() if wanted(what, *self.names(h))), None)

    def find_to_close(self, what: str) -> int | None:
        """The window of the program called `what`. Not a browser found by
        its page ("close YouTube" is one tab, not all of them)."""
        for h in self.windows():
            title, program = self.names(h)
            if wanted(what, title, program):
                page = program.lower() in _BROWSERS and not wanted(what, "", program) and program.lower() not in what
                return None if page else h
        return None

    def is_full_screen(self, hwnd: int) -> bool:
        """A video or page over the whole screen: a browser drops its frame for it."""
        return not self.user32.GetWindowLongW(ctypes.c_void_p(hwnd), -16) & 0xC00000  # WS_CAPTION

    def monitor(self, hwnd: int) -> tuple[int, int, int, int]:
        info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
        screen = self.user32.MonitorFromWindow(ctypes.c_void_p(hwnd), 2)
        self.user32.GetMonitorInfoW(ctypes.c_void_p(screen), ctypes.byref(info))
        return _box(info.work)

    def screen(self, hwnd: int, place: str) -> tuple[int, int, int, int] | None:
        """The work area of the screen to go to: the first (main) one, the
        second, the one at the left or the right, or any but the window's
        own; None: there is none."""
        here, screens = self.monitor(hwnd), []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        def each(screen, _dc, _rect, _data):
            info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
            self.user32.GetMonitorInfoW(ctypes.c_void_p(screen), ctypes.byref(info))
            screens.append(_box(info.work))
            return True

        self.user32.EnumDisplayMonitors(None, None, each, None)
        if place == "screen":
            return next((s for s in screens if s != here), None)
        if place == "browser_screen":
            browser = self.find("browser")
            return self.monitor(browser) if browser else here
        if place in ("left_screen", "right_screen"):
            screens.sort()
            return screens[0 if place == "left_screen" else -1] if len(screens) > 1 else None
        # The main screen is the one that holds the point 0, 0.
        screens.sort(key=lambda s: not (s[0] <= 0 < s[2] and s[1] <= 0 < s[3]))
        return next(iter(screens[place == "second" :]), None)

    def seen(self, hwnd: int) -> tuple[int, int, int, int]:
        """Where the window is seen, without its invisible borders."""
        r = wintypes.RECT()
        if not self._attribute(hwnd, 9, r):
            self.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
        return _box(r)

    def by_screen(self) -> tuple[list[str], list[str] | None]:
        """The programs with a window on the first screen and on the second
        (None: there is none), front first."""
        first, second = self.screen(0, "first"), self.screen(0, "second")
        there: tuple[list[str], list[str]] = ([], [])
        for h in self.windows():
            if not self.user32.IsIconic(ctypes.c_void_p(h)):
                there[self.monitor(h) != first].append(self.names(h)[1])
        return there[0], there[1] if second else None

    def layout(self) -> list[tuple[str, str]]:
        """The windows that are seen now and their places, as `place` takes
        them: the one over a whole screen, or the two halves."""
        first, second = self.screen(0, "first"), self.screen(0, "second")
        there: dict[tuple, dict[str, str]] = {}
        for h in self.windows():
            if self.user32.IsIconic(ctypes.c_void_p(h)):
                continue
            work, (x, _, right, _) = self.monitor(h), self.seen(h)
            name = "first" if work == first else "second" if work == second else ""
            on = there.setdefault(work, {})
            if not name or name in on:  # behind a window over the whole screen
                continue
            middle = (work[0] + work[2]) // 2
            side = "left" if right <= middle + 60 else "right" if x >= middle - 60 else ""
            if not side and on:
                continue
            on.setdefault(f"{name}+{side}" if side else name, self.names(h)[1])
        return [(_called(program), place) for on in there.values() for place, program in on.items()]

    def browsers(self, title: str = "") -> list[int]:
        """The browser windows whose tab in front has `title` in its name."""
        names = ((h, *self.names(h)) for h in self.windows())
        return [h for h, t, program in names if program.lower() in _BROWSERS and title.lower() in t.lower()]

    def swap(self) -> bool:
        """The window in front on each of two screens goes to the other one."""
        first, second = self.screen(0, "first"), self.screen(0, "second")
        fronts = {}
        for h in self.windows():
            if not self.user32.IsIconic(ctypes.c_void_p(h)):
                fronts.setdefault(self.monitor(h), h)
        if not second or not fronts:
            return False
        went = [self.place(h, "second" if work == first else "first") for work, h in fronts.items()]
        return all(went)

    def describe(self) -> str:
        """The screens and what is open on each, for the model: it sees one
        screen at a time. Programs only, no titles."""
        first, second = self.screen(0, "first"), self.screen(0, "second")
        if not second:
            return ""
        at = "right" if second[0] > first[0] else "left"
        there = []
        for h in self.windows()[:10]:
            if self.user32.IsIconic(ctypes.c_void_p(h)):
                continue
            work, (x, _, right, _) = self.monitor(h), self.seen(h)
            middle = (work[0] + work[2]) // 2
            half = ", right half" if x >= middle - 20 else ", left half" if right <= middle + 20 else ""
            there.append(f"{self.names(h)[1]} on screen {1 if work == first else 2}{half}")
        return (
            f"The user has two screens. Screen 1 is the main one (the laptop). Screen 2 is the other monitor, at its {at}. "
            f"Open windows, front first: {'; '.join(there) or 'none'}. The screenshot shows only the screen with the front "
            'window: open "Name" shows the other one.'
        )

    def place(self, hwnd: int, place: str, work: tuple[int, int, int, int] | None = None) -> bool:
        """Put the window there; False when Windows did not allow it (a window
        running as administrator) or there is no other screen. `work`: the
        screen for a side, when it is not the window's own."""
        h, u = ctypes.c_void_p(hwnd), self.user32
        if place == "hide":
            u.ShowWindowAsync(h, 6)
            return self._until(lambda: bool(u.IsIconic(h)))
        if place == "close":
            u.PostMessageW(h, 0x10, None, None)  # WM_CLOSE
            # Still there: the app asks about unsaved work, so let it be seen.
            return self._until(lambda: not u.IsWindow(h) or not u.IsWindowVisible(h), 2.5)
        was = self.seen(hwnd)
        place, _, side = place.partition("+")
        to_screen = place == "screen" or place in dict(_SCREENS)
        work = self.screen(hwnd, place) if to_screen else work or self.monitor(hwnd)
        if work is None and place in ("left_screen", "right_screen"):  # one screen: its side
            place, to_screen, work = side or place.removesuffix("_screen"), False, self.monitor(hwnd)
        if work is None:
            return False
        if side:
            place, to_screen = side, False
        if u.IsIconic(h) or (u.IsZoomed(h) and place != "full"):
            u.ShowWindowAsync(h, 9)
            self._until(lambda: not u.IsIconic(h) and not u.IsZoomed(h))
            time.sleep(0.25)  # the restore's animation: the borders are right after it
        # In front of the others without taking focus: topmost, then not.
        for above in (-1, -2):
            u.SetWindowPos(h, above, 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x4000)
        if place == "full" or to_screen:
            if to_screen:
                x, y, right, bottom = work
                w, t = (right - x) * 3 // 4, (bottom - y) * 3 // 4
                u.SetWindowPos(h, None, x + w // 6, y + t // 6, w, t, 0x4 | 0x10 | 0x4000)
                self._until(lambda: self.monitor(hwnd) == work)
                if not u.GetWindowLongW(h, -16) & 0x10000:  # WS_MAXIMIZEBOX: a dialog keeps its size
                    return self.monitor(hwnd) == work
            u.ShowWindowAsync(h, 3)
            return self._until(lambda: bool(u.IsZoomed(h)) and self.monitor(hwnd) == work)
        return self._fit(hwnd, slot(place, work, was), work)

    def _fit(self, hwnd: int, want: tuple[int, int, int, int], work: tuple[int, int, int, int]) -> bool:
        """Until the window is seen at `want`. Twice, because crossing to a
        screen with another scale changes its size and borders. Then wholly
        inside its screen, a few pixels short: Windows enlarges an old program
        whose invisible border touches a screen with another scale."""
        h, u = ctypes.c_void_p(hwnd), self.user32
        for inside, by in ((False, 4), (False, 4), (True, 14)):
            outer = self._outer(hwnd)
            x, y, right, bottom = (w - (s - o) for w, s, o in zip(want, self.seen(hwnd), outer))
            if inside:
                x, y, right, bottom = max(x, work[0]), max(y, work[1]), min(right, work[2]), min(bottom, work[3])
            u.SetWindowPos(h, None, x, y, right - x, bottom - y, 0x4 | 0x10 | 0x4000)
            if self._until(partial(self._is_at, hwnd, want, by), 0.4):
                return True
        # It cannot get that small: keep the half's outer edge on the screen.
        at_right = want[0] > work[0]
        if at_right:
            outer = self._outer(hwnd)
            x = outer[0] - (self.seen(hwnd)[2] - want[2])
            u.SetWindowPos(h, None, x, outer[1], 0, 0, 0x1 | 0x4 | 0x10 | 0x4000)
        return self._until(partial(self._is_at, hwnd, want, 14, (1, 2) if at_right else (0, 1)))

    def _outer(self, hwnd: int) -> tuple[int, int, int, int]:
        r = wintypes.RECT()
        self.user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
        return _box(r)

    def _is_at(self, hwnd: int, want: tuple[int, int, int, int], by: int, edges=(0, 1, 2, 3)) -> bool:
        now = self.seen(hwnd)
        return all(abs(now[i] - want[i]) <= by for i in edges)

    @staticmethod
    def _until(done, timeout: float = 1.5) -> bool:
        end = time.monotonic() + timeout
        while not done():
            if time.monotonic() > end:
                return False
            time.sleep(0.03)
        return True
