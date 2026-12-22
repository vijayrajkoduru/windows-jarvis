"""Editing in DaVinci Resolve by voice, without a model: "Jarvis, cut here".

Only while DaVinci Resolve is the window in front. Each request presses the
key Resolve itself has for it in its own keyboard layout ("DaVinci Resolve",
the default: Blackmagic's shortcut sheet), so it is done at once, where the
model would look at the screen and need 6 s or more. Whole sentences only;
anything else goes on as before. Several in one sentence are done one after
the other ("cut here, forward 5 seconds and cut again"), when every part is one.

The keys go to whatever in Resolve has the keyboard: with the cursor in a text
box (a clip's name, a search) a letter is typed there. With another keyboard
layout chosen in Resolve (Premiere, Final Cut) the keys are not these.
"""

from __future__ import annotations

import ctypes
import re
import time
from dataclasses import dataclass

PROGRAM = "resolve"  # Resolve.exe
CTRL, SHIFT, ALT, BACK, SPACE = 0x11, 0x10, 0x12, 0x08, 0x20
END, HOME, LEFT, UP, RIGHT, DOWN = 0x23, 0x24, 0x25, 0x26, 0x27, 0x28
F9, F10, F12 = 0x78, 0x79, 0x7B
EQUALS, MINUS, SLASH, OPEN, CLOSE = 0xBB, 0xBD, 0xBF, 0xDB, 0xDD  # = - / [ ]
_EXTENDED = frozenset((END, HOME, LEFT, UP, RIGHT, DOWN))  # the keys beside the letters
_THE = r"(?:the\s+|this\s+|that\s+|my\s+)?"
_CLIP = r"(?:clip|shot|part|piece|one)"
_HERE = r"(?:\s+(?:right\s+)?(?:here|now)|\s+at\s+the\s+play\s?head)?"
_LINE = r"time\s?line"
_GO = r"(?:go\s+|move\s+|skip\s+|jump\s+|step\s+)?"
_SELECTED = r"(?:it|this|that|them|these|those|the\s+selected(?:\s+(?:clips?|ones?))?)"
_START, _END = r"(?:start|beginning|head|front)", r"(?:end|tail|back)"
_OF = rf"(?:\s+of\s+{_THE}{_CLIP})?(?:\s+(?:to\s+)?here)?"
_TOOL = r"(?:use\s+|take\s+|switch\s+to\s+|change\s+to\s+)?(?:the\s+)?"
_WORDS = ("a", "an", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_NUMBER = {word: max(i, 1) for i, word in enumerate(_WORDS[1:])} | {"a": 1}
_SECONDS = r"\s*(?:seconds?|secs?)"


def _n(name: str) -> str:
    return rf"(?P<{name}>\d{{1,3}}|{'|'.join(_WORDS)})"


@dataclass(frozen=True)
class Edit:
    done: str  # what the sign says: the key's name in Resolve, not that it worked
    keys: tuple[int, ...]  # held together
    times: int = 1
    bare: bool = False  # "play", "pause" and nothing more: perhaps the song that waits is meant


# (what the sign says, the keys, the most times, what is said): whole sentences.
_EDITS = [
    (done, keys, most, re.compile(rf"^(?:{rx})$", re.IGNORECASE))
    for done, keys, most, rx in (
        ("Cut here", (CTRL, 0x42), 1, rf"(?:make\s+a\s+)?(?:cut|split|slice|razor)(?:\s+(?:it|this|that|{_THE}{_CLIP}))?{_HERE}"),
        ("Delete and close the gap", (SHIFT, BACK), 1, rf"ripple\s+delete(?:\s+(?:it|{_THE}{_CLIP}))?|(?:delete|remove)\s+(?:{_SELECTED}|{_THE}{_CLIP})(?:\s+and\s+close\s+the\s+gap)?"),
        ("Delete, the gap stays", (BACK,), 1, rf"(?:delete|remove|lift)\s+(?:{_SELECTED}|{_THE}{_CLIP})\s+(?:and|but)\s+(?:leave|keep)\s+(?:the|a)\s+gap|lift(?:\s+(?:it|{_THE}{_CLIP}))?"),
        ("Trim the start, close the gap", (CTRL, SHIFT, OPEN), 1, rf"ripple\s+(?:trim\s+)?{_THE}{_START}{_OF}|trim\s+{_THE}{_START}{_OF}\s+and\s+close\s+the\s+gap"),
        ("Trim the end, close the gap", (CTRL, SHIFT, CLOSE), 1, rf"ripple\s+(?:trim\s+)?{_THE}{_END}{_OF}|trim\s+{_THE}{_END}{_OF}\s+and\s+close\s+the\s+gap"),
        ("Trim the start", (SHIFT, OPEN), 1, rf"trim\s+{_THE}{_START}{_OF}"),
        ("Trim the end", (SHIFT, CLOSE), 1, rf"trim\s+{_THE}{_END}{_OF}"),
        ("Play", (SPACE,), 1, rf"play(?:\s+(?:it|{_THE}(?:{_LINE}|clip|edit)))?"),
        ("Pause", (0x4B,), 1, rf"(?:pause|hold)(?:\s+(?:it|{_THE}(?:{_LINE}|clip|edit|playback)))?|stop\s+(?:playing|{_THE}(?:{_LINE}|playback))"),
        ("Play backwards", (0x4A,), 1, r"play\s+(?:it\s+)?(?:backwards?|in\s+reverse|reverse)|reverse"),
        ("Loop on or off", (CTRL, SLASH), 1, r"loop(?:\s+(?:it|this|playback|on|off))?|(?:turn|switch)\s+(?:on|off)\s+(?:the\s+)?loop"),
        ("Start of the timeline", (HOME,), 1, rf"{_GO}(?:back\s+)?to\s+the\s+(?:beginning|start|first\s+frame)(?:\s+of\s+the\s+{_LINE})?|(?:beginning|start)\s+of\s+the\s+{_LINE}"),
        ("End of the timeline", (END,), 1, rf"{_GO}to\s+the\s+(?:end|last\s+frame)(?:\s+of\s+the\s+{_LINE})?|end\s+of\s+the\s+{_LINE}"),
        ("Next clip", (DOWN,), 1, rf"{_GO}(?:to\s+)?{_THE}next\s+(?:clip|cut|edit|shot)"),
        ("Previous clip", (UP,), 1, rf"{_GO}(?:to\s+)?{_THE}(?:previous|earlier)\s+(?:clip|cut|edit|shot)|{_GO}back\s+(?:one|a)\s+(?:clip|cut|edit|shot)"),
        ("Forward {n} second{s}", (SHIFT, RIGHT), 60, rf"{_GO}(?:forward|ahead)\s+(?:by\s+)?{_n('a')}{_SECONDS}|{_n('b')}{_SECONDS}\s+(?:forward|ahead)"),
        ("Back {n} second{s}", (SHIFT, LEFT), 60, rf"{_GO}(?:back|backwards?|rewind)\s+(?:by\s+)?{_n('a')}{_SECONDS}|{_n('b')}{_SECONDS}\s+(?:back|backwards?)"),
        ("Forward {n} frame{s}", (RIGHT,), 100, rf"{_GO}(?:to\s+)?{_THE}next\s+frame|{_GO}(?:forward|ahead)\s+(?:by\s+)?{_n('a')}\s+frames?|{_n('b')}\s+frames?\s+(?:forward|ahead)"),
        ("Back {n} frame{s}", (LEFT,), 100, rf"{_GO}(?:to\s+)?{_THE}previous\s+frame|{_GO}(?:back|backwards?)\s+(?:by\s+)?{_n('a')}\s+frames?|{_n('b')}\s+frames?\s+(?:back|backwards?)"),
        ("Select the clip", (SHIFT, 0x56), 1, rf"select\s+(?:it|this|{_THE}{_CLIP}){_HERE}"),
        ("Select everything after here", (ALT, 0x59), 1, r"select\s+(?:all|everything|all\s+(?:the\s+)?clips)\s+(?:after\s+(?:here|this)|forward|to\s+the\s+right|from\s+here(?:\s+on)?)"),
        ("In point", (0x49,), 1, r"(?:mark|set)\s+(?:the\s+|an?\s+)?in(?:\s+point)?(?:\s+here)?|in\s+point(?:\s+here)?"),
        ("Out point", (0x4F,), 1, r"(?:mark|set)\s+(?:the\s+|an?\s+)?out(?:\s+point)?(?:\s+here)?|out\s+point(?:\s+here)?"),
        ("Clear in and out", (ALT, 0x58), 1, r"(?:clear|remove|delete)\s+(?:the\s+)?(?:in\s+and\s+out(?:\s+points?)?|marks)"),
        ("Marker", (0x4D,), 1, r"(?:add|put|place|drop|set|make)\s+(?:a\s+)?marker(?:\s+here)?|marker(?:\s+here)?"),
        ("Transition", (CTRL, 0x54), 1, r"(?:add|put|apply)\s+(?:a\s+|the\s+)?(?:cross\s+dissolve|dissolve|transition)(?:\s+here)?"),
        ("Redo", (CTRL, SHIFT, 0x5A), 1, r"redo(?:\s+(?:it|that|this))?"),
        ("Zoom in", (CTRL, EQUALS), 1, rf"zoom\s+in(?:\s+(?:on\s+)?{_THE}{_LINE})?"),
        ("Zoom out", (CTRL, MINUS), 1, rf"zoom\s+out(?:\s+(?:of\s+)?{_THE}{_LINE})?"),
        ("The whole timeline", (SHIFT, 0x5A), 1, rf"zoom\s+to\s+fit|fit\s+{_THE}{_LINE}|(?:show|see)\s+(?:me\s+)?the\s+(?:whole|entire|full)\s+{_LINE}"),
        ("Blade tool", (0x42,), 1, rf"{_TOOL}blade(?:\s+(?:mode|tool))?"),
        ("Pointer tool", (0x41,), 1, rf"{_TOOL}(?:(?:pointer|arrow)(?:\s+(?:mode|tool))?|(?:selection|normal)\s+(?:mode|tool))"),
        ("Trim tool", (0x54,), 1, rf"{_TOOL}trim\s+(?:mode|tool)"),
        ("Snapping on or off", (0x4E,), 1, r"(?:toggle\s+|turn\s+(?:on|off)\s+|switch\s+(?:on|off)\s+)?(?:the\s+)?snapping(?:\s+(?:on|off))?"),
        ("Clip on or off", (0x44,), 1, rf"(?:disable|enable|turn\s+off|turn\s+on|switch\s+off|switch\s+on)\s+{_THE}{_CLIP}"),
        ("Insert", (F9,), 1, rf"insert(?:\s+(?:it|{_THE}{_CLIP}))?{_HERE}"),
        ("Overwrite", (F10,), 1, rf"overwrite(?:\s+(?:it|{_THE}{_CLIP}))?{_HERE}"),
        ("Append at the end", (SHIFT, F12), 1, rf"(?:append|add|put)\s+(?:it\s+|{_THE}{_CLIP}\s+)?(?:to|at)\s+the\s+end(?:\s+of\s+the\s+{_LINE})?|append(?:\s+(?:it|{_THE}{_CLIP}))?"),
        ("New timeline", (CTRL, 0x4E), 1, rf"(?:make\s+|create\s+|start\s+)?(?:a\s+)?new\s+{_LINE}"),
        ("New bin", (CTRL, SHIFT, 0x4E), 1, r"(?:make\s+|create\s+)?(?:a\s+)?new\s+bin"),
        ("Import", (CTRL, 0x49), 1, r"import(?:\s+(?:media|files?|videos?|clips?|footage|a\s+(?:file|video|clip)))?"),
    )
]  # fmt: skip
# Resolve's pages are Shift with 2 to 8, left to right.
_PAGES = {
    "media": 2, "cut": 3, "edit": 4, "editing": 4, "fusion": 5, "color": 6, "colour": 6, "grading": 6, "fairlight": 7,
    "audio": 7, "sound": 7, "deliver": 8, "delivery": 8, "render": 8, "export": 8,
}  # fmt: skip
_NAMES = {2: "Media", 3: "Cut", 4: "Edit", 5: "Fusion", 6: "Color", 7: "Fairlight", 8: "Deliver"}
_PAGE = re.compile(
    rf"^(?:(?:(?:go|switch|change)\s+to|open|show(?:\s+me)?)\s+)?(?:the\s+)?"
    rf"(?P<page>{'|'.join(_PAGES)}|fair\s+light)\s+(?:page|tab|room)$",
    re.IGNORECASE,
)
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|now\s+|just\s+)+|\s+please$", re.IGNORECASE)
_BARE = re.compile(r"^(?:play|pause)$", re.IGNORECASE)
MOST = 8  # edits in one sentence
_THEN = re.compile(r"\s*[,;]\s*(?:(?:and|then)\s+)*|\s+(?:(?:and|then)\s+)+", re.IGNORECASE)
_AGAIN = re.compile(r"^(?:again|once\s+more|the\s+same(?:\s+again)?)$|\s+(?:again|once\s+more)$", re.IGNORECASE)


def asked(text: str) -> Edit | None:
    """The edit a request names; None: not one of Resolve's."""
    text = " ".join(_POLITE.sub("", text.strip().strip(" .,!?")).split())
    if m := _PAGE.match(text):
        number = _PAGES["".join(m["page"].lower().split())]
        return Edit(f"{_NAMES[number]} page", (SHIFT, 0x30 + number))
    for done, keys, most, rx in _EDITS:
        if m := rx.match(text):
            said = next((value.lower() for value in m.groupdict().values() if value), "1")
            times = max(1, min(_NUMBER.get(said) or int(said), most))
            return Edit(done.format(n=times, s="" if times == 1 else "s"), keys, times, bool(_BARE.match(text)))
    return None


def chain(text: str) -> list[Edit] | None:
    """Several edits in one sentence: "cut here, forward 5 seconds and cut
    again". Every part has to be one; None otherwise, and for one alone."""
    text = " ".join(_POLITE.sub("", text.strip().strip(" .,!?")).split())
    breaks = [m.span() for m in _THEN.finditer(text)]
    starts, ends = [0, *(end for _, end in breaks)], [*(start for start, _ in breaks), len(text)]
    edits: list[Edit] = []
    first = 0
    while first < len(starts):
        for last in range(len(starts) - 1, first - 1, -1):  # the longest that is one: "delete it and leave the gap"
            part = text[starts[first] : ends[last]]
            alone = first == last  # "cut again", "again": only of one part
            same = alone and _AGAIN.fullmatch(part) and edits
            edit = edits[-1] if same else asked(_AGAIN.sub("", part) if alone else part)
            if edit:
                break
        else:
            return None
        edits.append(edit)
        first = last + 1
    return edits if 1 < len(edits) <= MOST else None


def in_front(desktop) -> bool:
    """Has DaVinci Resolve the keyboard? `desktop`: jarvis_windows.Desktop."""
    hwnd = desktop.user32.GetForegroundWindow()
    return bool(hwnd) and desktop.names(hwnd)[1].lower() == PROGRAM


def press(edit: Edit, user32=None, between: float = 0.03) -> None:
    """The keys as the keyboard sends them: with their scan codes, held together."""
    user32 = user32 or ctypes.windll.user32
    for again in range(edit.times):
        if again:
            time.sleep(between)
        for up in (0, 2):  # all down, then all up, the last one first
            for code in reversed(edit.keys) if up else edit.keys:
                user32.keybd_event(code, user32.MapVirtualKeyW(code, 0), up | int(code in _EXTENDED), None)


def press_all(edits: list[Edit], between: float = 0.25) -> None:
    """One after the other, with the time Resolve needs to do each."""
    for again, edit in enumerate(edits):
        if again:
            time.sleep(between)
        press(edit)
