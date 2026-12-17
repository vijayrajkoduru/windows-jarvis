"""What JARVIS does at once, without a model: the YouTube video (skip the ad,
pause, play, next), the volume, two windows side by side, and small questions
(the time, the battery, what is on the screens).

The video's own buttons are pressed through UI Automation, the way a screen
reader does: the browser may be on either screen, and it keeps no key, no
mouse and no focus. That needs `pip install comtypes==1.4.13` in the
listener's Python; without it those requests go to the model.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import time
from datetime import datetime

import jarvis_windows

log = logging.getLogger("jarvis")
BUTTON, LINK = 50000, 50005  # UIA control types
_THE = r"(?:the\s+|this\s+|that\s+|my\s+)*"
_MEDIA = r"(?:videos?|songs?|music|movie)"
_VOLUME = r"(?:volume|sound)"
_SCREENS = r"(?:screens?|streets?|monitors?|displays?)"  # "streets": as Whisper hears it
_HERE = r"(?:\s+(?:in|on|of)\s+(?:the\s+|my\s+)?(?:laptop|computer|pc|system|video))?"
_BIN = r"(?:recycl\w+|trash)(?:\s+(?:bin|been|pin|bean|can))?"
_THINGS = r"(?:files?|folders?|items?|things?|text|pictures?|photos?|videos?)"
_THESE = r"(?:it|this|that|these|those|them|(?:the\s+)?selected(?:\s+(?:files?|folders?|items?|text|ones?))?|(?:this|that|these|those)\s+(?:files?|folders?|items?|text))"
_YOUTUBE = r"you\s?tube(?:\s+(?:channel|page|site|videos?|song))*"
# What is asked for, whole sentences only: anything longer is for the model.
_ASKED = [
    (action, re.compile(rf"^(?:{rx})$", re.IGNORECASE))
    for action, rx in (
        ("skip", rf"(?:skip|keep|escape|skipped)\s+{_THE}(?:ads?|add|at|hand|adverts?|advertisements?)|skip(?:\s+(?:it|that|this))?"),
        ("pause", rf"(?:pause|pass|stop|hold)\s+{_THE}(?:{_MEDIA}|{_YOUTUBE})|pause(?:\s+it)?"),
        ("close_tab", rf"close\s+{_THE}{_YOUTUBE}"),
        ("again", rf"(?:start|play)\s+(?:it\s+|{_THE}{_MEDIA}\s+)?(?:from\s+the\s+(?:beginning|start)|over)|(?:replay|restart)(?:\s+(?:it|{_THE}{_MEDIA}))?|(?:go\s+)?(?:back\s+)?to\s+the\s+(?:beginning|start)"),
        ("words_on", r"(?:turn\s+on\s+|switch\s+on\s+|show\s+|put\s+)(?:me\s+)?(?:the\s+)?(?:sub\s?titles?|captions?)(?:\s+on)?|(?:sub\s?titles?|captions?)(?:\s+on)?"),
        ("words_off", r"(?:turn\s+off\s+|switch\s+off\s+|hide\s+|remove\s+|no\s+)(?:the\s+)?(?:sub\s?titles?|captions?)|(?:sub\s?titles?|captions?)\s+off"),
        ("speed", r"(?:set\s+|make\s+|put\s+|change\s+)?(?:the\s+)?(?:video\s+|play(?:back)?\s+)?speed\s+(?:to\s+|at\s+)?(?P<speed>[0-2](?:[.\s]\d{1,2})?)\s*x?|(?P<normal>normal\s+speed|speed\s+normal)"),
        ("play", rf"(?:play|resume|continue|start)\s+(?:the|this|that|my)\s+{_MEDIA}|resume|continue(?:\s+playing)?|play"),
        ("next", rf"(?:play\s+|go\s+to\s+|open\s+)?{_THE}next\s+{_MEDIA}"),
        ("ahead", r"(?:fast|skip)\s+(?:forward|ahead)|(?:go\s+|skip\s+|move\s+|fast\s+)*(?:forward|ahead)\s+(?:by\s+)?(?P<ahead>\d{1,3})\s*(?:seconds?|secs?)"),
        ("behind", r"rewind|skip\s+back|(?:go\s+|skip\s+|move\s+)*(?:back|backward|rewind)\s+(?:by\s+)?(?P<behind>\d{1,3})\s*(?:seconds?|secs?)"),
        ("set", rf"(?:(?:set|make|put|turn|keep|increase|raise|decrease|reduce|lower)\s+)?{_THE}{_VOLUME}{_HERE}\s+(?:up\s+|down\s+)?(?:to\s+|at\s+)?(?P<set>\d{{1,3}})\s*(?:%|percent)?"),
        ("up", rf"(?:turn\s+)?{_THE}{_VOLUME}\s+up|turn\s+up\s+{_THE}{_VOLUME}|(?:increase|raise)\s+{_THE}{_VOLUME}{_HERE}|(?:make\s+it\s+)?louder|more\s+{_VOLUME}"),
        ("down", rf"(?:turn\s+)?{_THE}{_VOLUME}\s+down|turn\s+down\s+{_THE}{_VOLUME}|(?:decrease|reduce|lower)\s+{_THE}{_VOLUME}{_HERE}|(?:make\s+it\s+)?(?:quieter|softer)|less\s+{_VOLUME}"),
        ("mute", rf"(?:un)?mute(?:\s+(?:it|{_THE}(?:{_VOLUME}|{_MEDIA}|computer|laptop)))?"),
        ("time", r"(?:what(?:'s|\s+is)?\s+)?(?:the\s+|your\s+)?time(?:\s+(?:is\s+it|now|is\s+it\s+now))?|tell\s+me\s+the\s+time|what\s+time\s+(?:is\s+it|it\s+is)(?:\s+now)?"),
        ("date", r"(?:what(?:'s|\s+is)?\s+)?(?:the\s+|today'?s?\s+)?date(?:\s+(?:today|is\s+it))?|what\s+day\s+(?:is\s+it|is\s+today|it\s+is)(?:\s+today)?"),
        ("battery", r"(?:how\s+much\s+|what(?:'s|\s+is)?\s+)?(?:the\s+|my\s+)?battery(?:\s+(?:level|percentage|is\s+left|left|is\s+there|status))*"),
        ("screens", rf"how\s+many\s+{_SCREENS}(?:\s+.{{0,25}})?|what(?:'s|\s+is)\s+(?:open\s+)?on\s+(?:my|the|both)\s+{_SCREENS}|(?:what\s+are\s+)?(?:the\s+|my\s+)?{_SCREENS}\s+names?"),
        ("browsers", r"close\s+(?:all|both)\s+(?:of\s+)?(?:the\s+|my\s+)?browsers?|close\s+(?:the\s+)?browsers[\s,]+all(?:\s+browsers)?|close\s+(?:the\s+)?browsers"),
        ("desktop", r"(?:show|go\s+to|open)\s+(?:me\s+)?(?:the\s+|my\s+)?desktop|minimi[sz]e\s+(?:all|everything)(?:\s+(?:the\s+)?windows)?"),
        ("screenshot", r"(?:take|make)\s+(?:a\s+|the\s+)?(?:screen\s?shot|picture\s+of\s+(?:the|my)\s+screen)|screen\s?shot"),
        ("lock", r"lock\s+(?:the\s+|my\s+)?(?:computer|pc|laptop|screen|system)"),
        ("open_bin", rf"(?:open|show(?:\s+me)?|go\s+to)\s+{_THE}{_BIN}"),
        ("empty_bin", rf"(?:empty|clear|clean(?:\s+up)?)\s+{_THE}{_BIN}|(?:delete|clear|remove|erase)\s+(?:all|everything)(?:\s+(?:of\s+)?(?:the\s+)?{_THINGS}(?:(?:\s+and|,)\s+(?:the\s+)?{_THINGS})?)?\s+(?:in|from|inside)\s+{_THE}{_BIN}"),
        ("select_all", rf"select\s+(?:all|everything)(?:\s+(?:of\s+)?(?:the\s+)?{_THINGS}(?:(?:\s+and|,)\s+(?:the\s+)?{_THINGS})?)?(?:\s+(?:in|here)(?:\s+{_THE}(?:{_BIN}|folder|window|page))?)?"),
        ("copy", rf"copy(?:\s+{_THESE})?"),
        ("cut", rf"cut(?:\s+{_THESE})?"),
        ("paste", rf"paste(?:\s+(?:{_THESE}|here|it\s+here))?"),
        ("save", rf"save(?:\s+(?:{_THESE}|(?:the\s+|this\s+)?(?:file|document|project)))?"),
        ("undo", r"undo(?:\s+(?:it|that|this))?"),
        ("redo", r"redo(?:\s+(?:it|that|this))?"),
        ("delete", rf"delete\s+{_THESE}"),
        ("swap", r"(?:swap|switch|exchange|change)\s+(?:the\s+|my\s+|both\s+|two\s+)*(?:screens|windows|sides)"),
        ("help", r"(?:what\s+can\s+you\s+do|what\s+can\s+i\s+say|help(?:\s+me)?)"),
    )
]  # fmt: skip
# The window in front gets these keys: Ctrl and a letter, or Delete.
EDIT = {
    "select_all": (0x11, 0x41), "copy": (0x11, 0x43), "cut": (0x11, 0x58), "paste": (0x11, 0x56), "save": (0x11, 0x53),
    "undo": (0x11, 0x5A), "redo": (0x11, 0x59), "delete": (0x2E,),
}  # fmt: skip
LONGER = (*EDIT, "empty_bin")  # "select all ... files and folders": more words may follow
VIDEO = ("skip", "pause", "play", "next", "ahead", "behind", "words_on", "words_off", "again", "speed", "close_tab")
# The page's own keys for what has no button, once it is in front.
KEYS = {"ahead": "press l", "behind": "press j", "again": "press 0", "close_tab": "press ctrl+w"}
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|now\s+|just\s+)+|\s+please$", re.IGNORECASE)
_NAMED = r"(?:(?:keep|put|open|move|show)\s+)?(?:the\s+|my\s+)?(?P<{}>[\w .'&+-]{{2,30}}?)"
_AT = r"\s+(?:(?:on|in|to|at)\s+)?(?:the\s+)?{}(?:\s+(?:hand\s+)?(?:side|half|(?P<{}>(?:side\s+)?(?:screen|monitor))))?"
_TWO = [
    re.compile(
        rf"^{_NAMED.format('one')}{_AT.format('left', 'screen1')}[\s,]+(?:and\s+)?{_NAMED.format('two')}{_AT.format('right', 'screen2')}$",
        re.I,
    ),
    re.compile(
        rf"^{_NAMED.format('two')}{_AT.format('right', 'screen2')}[\s,]+(?:and\s+)?{_NAMED.format('one')}{_AT.format('left', 'screen1')}$",
        re.I,
    ),
    re.compile(
        rf"^{_NAMED.format('one')}\s+and\s+(?:the\s+|my\s+)?(?P<two>[\w .'&+-]{{2,30}}?)\s+side\s+by\s+side$", re.I
    ),
]
_VERB = re.compile(r"^(?:(?:keep|put|open|move|show|drag)\s+)?(?:the\s+|my\s+)?", re.IGNORECASE)
_NO_NAME = re.compile(r"^(?:it|this|that|them|me)$|\b(?:play|search|type|write|click)\b", re.IGNORECASE)
HELP = "Say: play a video, remind me at 6 PM, type what I say, start editing mode, good morning, volume up, stop"
_FRIENDLY = {
    "msedge": "Edge", "code": "VS Code", "explorer": "File Explorer", "windowsterminal": "Terminal", "resolve": "DaVinci Resolve",
    "chrome": "Chrome", "winword": "Word", "excel": "Excel", "powerpnt": "PowerPoint", "applicationframehost": "a Windows app",
}  # fmt: skip


def asked(text: str) -> tuple[str, int] | None:
    """(action, amount) for a request done here; None: not one."""
    text = " ".join(_POLITE.sub("", text.strip().strip(" .,!?")).split())
    for action, rx in _ASKED:
        m = rx.match(text)
        if m and action == "speed":  # in hundredths
            return action, 100 if m["normal"] else round(float(m["speed"].replace(" ", ".")) * 100)
        if m:
            return action, int(m.groupdict().get(action) or 0)
    return None


def two(text: str) -> list[tuple[str, str]] | None:
    """Two windows and their places: "VS Code left, browser right" (halves of
    one screen), "DaVinci on the laptop and the browser on the HP"."""
    text = text.strip().strip(" .,!?")
    for rx in _TWO:
        m = rx.match(text)
        if m:
            screens = m.groupdict()
            on = "_screen" if screens.get("screen1") and screens.get("screen2") else ""
            return [(m["one"].strip(), f"left{on}"), (m["two"].strip(), f"right{on}")]
    each = [jarvis_windows.on_screen(part) for part in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", text)]
    if len(each) != 2 or not all(place for _, place in each):
        return None
    names = [_VERB.sub("", name) for name, _ in each]
    if any(not name or _NO_NAME.search(name) for name in names):
        return None
    return [(name, place) for name, (_, place) in zip(names, each, strict=True)]


def friendly(program: str) -> str:
    return _FRIENDLY.get(program.lower(), program[:1].upper() + program[1:])


def battery() -> tuple[int, bool] | None:
    """(percent, charging?), or None without one."""
    state = (ctypes.c_ubyte * 12)()  # SYSTEM_POWER_STATUS: on mains, flags, percent, ...
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(state)) or state[2] > 100:
        return None
    return state[2], state[0] == 1 and state[2] < 100


def answer(what: str, desktop) -> str:
    """One short sentence for a small question."""
    now = datetime.now()
    if what == "time":
        return f"It is {now.hour % 12 or 12}:{now:%M %p}"
    if what == "date":
        return f"Today is {now:%A}, {now.day} {now:%B %Y}"
    if what == "battery":
        power = battery()
        if power is None:
            return "I cannot see a battery"
        return f"The battery is at {power[0]} percent" + (", and it is charging" if power[1] else "")
    first, second = desktop.by_screen()
    if second is None:
        return f"You have one screen. On it: {_list(first)}"
    return f"You have two screens. First screen, the laptop: {_list(first)}. Second screen: {_list(second)}"


def _list(programs: list[str]) -> str:
    return ", ".join(dict.fromkeys(map(friendly, programs))) or "nothing open"


def speed(hundredths: int) -> None:
    """YouTube's keys for it, for the page in front: each is a quarter step.
    Down to the slowest first, because how fast it plays now is not known."""
    for code, times in ((0xBC, 8), (0xBE, round(min(hundredths, 200) / 25) - 1)):  # Shift with < and >
        for _ in range(times):
            key(0x10, code)
            time.sleep(0.05)


def key(*codes: int, times: int = 1) -> None:
    """Press keys together that belong to Windows itself (volume, media)."""
    for _ in range(times):
        for code in codes:
            ctypes.windll.user32.keybd_event(code, 0, 1, None)
        for code in reversed(codes):
            ctypes.windll.user32.keybd_event(code, 0, 1 | 2, None)


def open_bin() -> None:
    os.startfile("shell:RecycleBinFolder")


class _Bin(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("bytes", ctypes.c_int64), ("items", ctypes.c_int64)]


def empty_bin() -> str:
    """Empty the recycle bin of every drive; what to tell the user."""
    shell, there = ctypes.windll.shell32, _Bin(ctypes.sizeof(_Bin))
    if shell.SHQueryRecycleBinW(None, ctypes.byref(there)) == 0 and not there.items:
        return "The recycle bin is empty already"
    failed = shell.SHEmptyRecycleBinW(None, None, 0x1 | 0x2)  # no question, no progress window
    if failed:
        return "I could not empty the recycle bin"
    return f"The recycle bin is empty now: {there.items} item{'s' if there.items != 1 else ''} deleted"


def volume(action: str, amount: int = 0) -> None:
    """Each press of a volume key is 2 of 100."""
    if action == "mute":
        key(0xAD)
    elif action == "set":
        key(0xAE, times=50)
        key(0xAF, times=min(amount, 100) // 2)
    else:
        key(0xAF if action == "up" else 0xAE, times=5)


class Player:
    """The YouTube player in the browser windows. Use it in one thread."""

    def __init__(self):
        import comtypes.client

        comtypes.CoInitialize()
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as api

        self.api = api
        self.uia = comtypes.client.CreateObject(api.CUIAutomation, interface=api.IUIAutomation)

    def buttons(self, hwnd: int) -> list[tuple[str, str, object]]:
        """(class, name, element) of each button and link in the window."""
        cache, uia = self.uia.CreateCacheRequest(), self.uia
        cache.AddProperty(30005)  # name
        cache.AddProperty(30012)  # class
        kinds = uia.CreateOrCondition(
            uia.CreatePropertyCondition(30003, BUTTON), uia.CreatePropertyCondition(30003, LINK)
        )
        found = uia.ElementFromHandle(hwnd).FindAllBuildCache(4, kinds, cache)
        every = (found.GetElement(i) for i in range(found.Length))
        return [(e.CachedClassName or "", e.CachedName or "", e) for e in every]

    def press(self, element) -> None:
        pattern = element.GetCurrentPattern(10000)
        if pattern:
            pattern.QueryInterface(self.api.IUIAutomationInvokePattern).Invoke()
        else:  # a button that stays pressed
            element.GetCurrentPattern(10015).QueryInterface(self.api.IUIAutomationTogglePattern).Toggle()

    def is_on(self, element) -> bool | None:
        """Of a button that stays pressed; None: it does not say."""
        pattern = element.GetCurrentPattern(10015)
        return pattern.QueryInterface(self.api.IUIAutomationTogglePattern).CurrentToggleState == 1 if pattern else None


def wanted(action: str, cls: str, name: str) -> bool:
    """Is this the player's button for `action`? Never another "Skip ..."."""
    names = cls.split()
    if action == "skip":
        return any(c.startswith("ytp-") and "skip" in c for c in names) or name.strip().lower() in (
            "skip ad",
            "skip ads",
        )
    which = {"next": "next", "words_on": "subtitles", "words_off": "subtitles"}.get(action, "play")
    return f"ytp-{which}-button" in names


def video(action: str, player, hwnds: list[int], go_on, wait: float) -> str:
    """Press the button: "done", "already" (it plays or is paused as asked),
    or "none" (no such button within `wait` seconds)."""
    end = time.monotonic() + wait
    while go_on():
        for hwnd in hwnds:
            try:
                for cls, name, element in player.buttons(hwnd):
                    if not wanted(action, cls, name):
                        continue
                    if action == "pause" and not name.lower().startswith("pause") and name:
                        return "already"
                    if action == "play" and name.lower().startswith("pause"):
                        return "already"
                    if action.startswith("words_") and player.is_on(element) is (action == "words_on"):
                        return "already"
                    player.press(element)
                    return "done"
            except Exception as exc:  # the page changed while it was read: again
                log.info("the page changed (%s)", type(exc).__name__)
        if time.monotonic() > end:
            break
        time.sleep(0.4)
    return "none"
