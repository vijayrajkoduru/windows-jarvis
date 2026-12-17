"""What JARVIS learns from the user, without a model: words ("when I say
kitchen, open my channel") and work modes ("save this as editing mode", then
"start editing mode" puts the same windows in the same places). Both are kept
in files on this PC.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
from pathlib import Path

log = logging.getLogger("jarvis")
_DOES = (
    r"(?:open|close|play|pause|stop|skip|keep|put|move|start|show|search|go|turn|set|mute|take|lock|make|type|write|remind|read|tell"
    r"|maximi[sz]e|minimi[sz]e|scroll|press|use|find|swap|what|how|good)"
)
_TEACH = re.compile(
    rf"^(?:please\s+)?(?:when(?:ever)?|if|once)\s+i\s+(?:say|said|tell|told|call)\s+(?:you\s+)?[\"']?(?P<word>.{{2,40}}?)[\"']?[\s,.:]+"
    rf"(?:then\s+|you\s+(?:should\s+|have\s+to\s+|must\s+|can\s+)?|(?:it|that)\s+means\s+(?:to\s+)?|i\s+mean\s+)?(?P<do>{_DOES}\b.{{2,200}})$",
    re.IGNORECASE,
)
_UNTEACH = re.compile(
    r"^(?:forget|unlearn)\s+(?:the\s+|my\s+)?(?:word\s+)?[\"']?(?P<word>.{2,40}?)[\"']?$", re.IGNORECASE
)
_TAUGHT = re.compile(
    r"^(?:what|which)\s+(?:words?\s+)?(?:did\s+i|have\s+i|i)\s+(?:teach|taught|told)(?:\s+you)?$|^(?:show|list)\s+(?:me\s+)?(?:my\s+|the\s+)?(?:taught\s+)?words$",
    re.IGNORECASE,
)
_MODE = r"mo(?:de|des|od|re|d|te)"  # "mood", "more": as Whisper hears it
_SAVE = re.compile(
    rf"^(?:please\s+)?(?:save|remember|keep|store|set)\s+(?:(?:this|these|it|all|my|the|windows?|screens?|setup|as|for)\s+)*(?P<name>[\w][\w ]{{1,24}}?)\s+{_MODE}$",
    re.IGNORECASE,
)
_START = re.compile(
    rf"^(?:please\s+)?(?:(?:start|open|begin|go\s+to|switch\s+to|change\s+to|use|turn\s+on|activate|put|set)\s+)?(?:the\s+|my\s+)?(?P<name>[\w][\w ]{{1,24}}?)\s+{_MODE}(?:\s+on)?$",
    re.IGNORECASE,
)
_DROP = re.compile(rf"^(?:delete|remove|forget|clear)\s+(?:the\s+|my\s+)?(?P<name>[\w][\w ]{{1,24}}?)\s+{_MODE}$", re.I)
_MODES = re.compile(
    r"^(?:(?:what|which|show|list|tell)\s+)(?:me\s+)?(?:are\s+)?(?:my\s+|the\s+)?modes?(?:\s+(?:do\s+)?i\s+have)?$",
    re.I,
)


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def _nearest(said: str, known, least: float) -> str | None:
    """The known name that `said` is, also when it was heard a little wrong."""
    said = _plain(said)
    best = max(known, key=lambda k: difflib.SequenceMatcher(None, said, _plain(k)).ratio(), default=None)
    if best is None or said[:1] != _plain(best)[:1]:
        return None
    return best if difflib.SequenceMatcher(None, said, _plain(best)).ratio() >= least else None


class _Kept:
    """A dictionary in a file."""

    def __init__(self, file: Path):
        self.file, self.known = file, {}
        try:
            known = json.loads(file.read_text(encoding="utf-8-sig"))
            self.known = known if isinstance(known, dict) else {}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.warning("%s could not be read (%s)", file.name, type(exc).__name__)

    def write(self) -> None:
        new = self.file.with_suffix(".new")
        try:
            new.write_text(json.dumps(self.known, ensure_ascii=False, indent=1), encoding="utf-8")
            new.replace(self.file)
        except OSError as exc:
            log.warning("%s could not be written (%s)", self.file.name, type(exc).__name__)


class Words(_Kept):
    """The user's own words: {"kitchen": "open my channel"}."""

    def turn(self, cmd: str) -> str:
        """The request that `cmd` stands for; `cmd` itself when it was not taught."""
        word = _nearest(cmd, self.known, 0.85) if self.known else None
        return self.known[word] if word else cmd

    def answer(self, text: str) -> str | None:
        text = text.strip().strip(" .,!?")
        if m := _TEACH.match(text):
            word, do = _plain(m["word"]), m["do"].strip()
            if not word or _nearest(word, ("stop", "jarvis", "yes", "no"), 0.8):
                return "Choose another word, please"
            self.known[word] = do
            self.write()
            return f"Learned: {word} means {do}"
        if _TAUGHT.match(text):
            each = "; ".join(f"{w}: {do}" for w, do in list(self.known.items())[:8])
            return f"You taught me: {each}" if each else "Nothing yet. Say: when I say kitchen, open my channel"
        m = _UNTEACH.match(text)
        word = _nearest(m["word"], self.known, 0.8) if m and self.known else None
        if not word:
            return None
        del self.known[word]
        self.write()
        return f"Forgotten: {word}"


class Modes(_Kept):
    """Windows and their places by name: {"editing": [["DaVinci Resolve", "first"], ["browser", "second"]]}."""

    def start(self, text: str) -> tuple[str, list[tuple[str, str]]] | None:
        """The mode to start; None: no such request, or no such mode ("dark mode")."""
        m = _START.match(text.strip().strip(" .,!?"))
        name = _nearest(m["name"], self.known, 0.7) if m else None
        return (name, [tuple(x) for x in self.known[name]]) if name else None

    def answer(self, text: str, layout) -> str | None:
        """Save, list or drop a mode. `layout()`: the windows there are now, with their places."""
        text = text.strip().strip(" .,!?")
        if _MODES.match(text):
            return f"Your modes: {', '.join(self.known)}" if self.known else "You have no modes yet"
        if m := _DROP.match(text):
            name = _nearest(m["name"], self.known, 0.75)
            if name:
                del self.known[name]
                self.write()
                return f"Deleted: {name} mode"
            return None
        m = _SAVE.match(text)
        if not m:
            return None
        windows = layout()
        if not windows:
            return "There is no window to remember"
        name = _nearest(m["name"], self.known, 0.85) or _plain(m["name"])
        self.known[name] = [list(x) for x in windows]
        self.write()
        return f"Saved {name} mode: {', '.join(n for n, _ in windows)}"
