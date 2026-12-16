"""Turn what was said into something `open` does at once, without a model:
"open YouTube and search for cats", "search for cats on Google", "go to
YouTube". A results page opened by its address needs no typing, so nothing can
be typed into the wrong window.

The user's own names (a channel, a shop) are in names.json next to the program,
never in this file:

    {"My Channel": {"heard": "my (?:channel|chanel)", "open": "https://..."}}

`heard` is a regular expression for how the recognisers write the name; `open`
(optional) is what "open My Channel" opens.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from urllib.parse import quote_plus

YOUTUBE = "https://www.youtube.com/results?search_query="
GOOGLE = "https://www.google.com/search?q="
MAX_ADDRESS = 200  # the longest `open` takes; a Telugu letter is 9 of it
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|now\s+)+|\s+please$", re.IGNORECASE)
# Whisper writes "opened YouTube and searched for".
_START = re.compile(
    r"^(?:open(?:ed)?|go\s+to|going\s+to|search(?:ed)?(?:\s+for)?|find|look\s+for|show(?:\s+me)?|google)\b",
    re.IGNORECASE,
)
_GO = re.compile(r"^(?:open(?:ed)?|go\s+to|show(?:\s+me)?)\s+(?:the\s+|my\s+)?(.+)$", re.IGNORECASE)
_SEARCH = re.compile(r"\b(?:search(?:ed)?(?:\s+for)?|find|look\s+for|google)\b", re.IGNORECASE)
_TUBE = re.compile(r"\byou\s?tube\b", re.IGNORECASE)
_GOOGLE = re.compile(r"\bgoogle\b", re.IGNORECASE)
_BROWSER = re.compile(r"\b(?:the\s+|my\s+)?(?:browser|internet)\b", re.IGNORECASE)
# Between the site and what to look for.
_GLUE = r"(?:open(?:ed)?|go\s+to|and|then|with|for|in|on|the|my|channel|site|website|search(?:ed)?|find|look|show|me|it|to|of|google)"
_EDGES = re.compile(rf"^(?:{_GLUE}\b[\s,.]*)+|(?:[\s,.]*\b{_GLUE})+$", re.IGNORECASE)
# More to do than open a page: a task for the model.
_MORE = re.compile(
    r"\b(?:play|click|press|type|write|send|subscribe|comment|like|download|upload|pause|stop|close|delete|copy|save"
    r"|first|second|last|latest|newest|next|tab|window|screen|side|maximi[sz]e|minimi[sz]e)\b",
    re.IGNORECASE,
)
# Sites `open` knows by name (open_names.rs): "go to X" is "open X".
_SITES = re.compile(
    r"^(?:you\s?tube|google|gmail|whatsapp|facebook|instagram|netflix|amazon|flipkart|linkedin|chatgpt|claude)$",
    re.IGNORECASE,
)
_CHANNEL = re.compile(r"\bchann?el\b", re.IGNORECASE)
_PLAY = re.compile(
    r"[\s,.]*(?:\b(?:and|then)\s+)*\bplay(?:ing)?\s+(?:(?:a|an|one|any|some|the)\s+)?videos?\W*$", re.IGNORECASE
)
# Not "play this video", "play the next video": those are on the page in front.
_PLAY_WHAT = re.compile(
    r"^(?:please\s+)?play\s+(?:me\s+)?(?:(?:a|an|one|any|some|the)\s+)?"
    r"(?!(?:a|an|one|any|some|the|this|that|it|my|our|next|previous|first|second|third|last|latest|newest|same|videos?|song|music)\b)"
    r"(?P<what>\w[\w '&+-]{2,60}?)\s+videos?(?:\s+(?:on|in|from)\s+you\s?tube)?\W*$",
    re.IGNORECASE,
)
_ADDRESS = re.compile(
    r"^(?:https?://)?(?:[a-z0-9-]+\.)+(?:com|in|org|net|io|ai|dev|co|gov|edu)(?:/\S*)?$", re.IGNORECASE
)

log = logging.getLogger("jarvis")


class Names:
    """The user's names, and how the recognisers write them."""

    def __init__(self, file: Path | None = None):
        self.known: list[tuple[str, re.Pattern, str]] = []
        if file is None or not file.is_file():
            return
        try:
            for name, about in json.loads(file.read_text(encoding="utf-8-sig")).items():
                self.known.append((name, re.compile(about["heard"], re.IGNORECASE), about.get("open", "")))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, re.error) as exc:
            log.warning("names.json is not used (%s)", type(exc).__name__)
            self.known = []

    def right(self, text: str) -> str:
        """`text` with each known name written as the user writes it."""
        for name, heard, _ in self.known:
            text = heard.sub(lambda _m, name=name: name, text)
        return text

    def page(self, text: str) -> str:
        """The page of the name that `text` is, or ""."""
        return next((page for name, _, page in self.known if page and name.lower() == text.lower()), "")

    def channel(self) -> str:
        """The page of the user's one YouTube channel, or ""."""
        mine = [page for _, _, page in self.known if "youtube.com/" in page]
        return mine[0] if len(mine) == 1 else ""


def plays(text: str) -> tuple[str, bool]:
    """`text` without "and play a video" at its end, and whether it was there.
    "Play a fish curry video" is a search for it first."""
    m = _PLAY_WHAT.match(text)
    if m:
        return f"open YouTube and search for {m['what']}", True
    m = _PLAY.search(text)
    return (text[: m.start()], True) if m and m.start() else (text, False)


def opens(cmd: str, names: Names) -> str | None:
    """The `open ...` that does `cmd`, or None: not one of these."""
    text = _POLITE.sub("", cmd.strip().strip(" .,!?"))
    if not _START.match(text):
        return None
    go = _GO.match(text)
    if go:
        to = go[1].strip(" .,")
        if _SITES.match(to) or _ADDRESS.match(to):
            return f"open {to}"
    tube = _TUBE.search(text)
    what = _BROWSER.sub(" ", _TUBE.sub(" ", text))
    while (cut := _EDGES.sub("", what.strip(" .,")).strip(" .,")) != what:
        what = cut
    what = " ".join(what.split())
    if page := names.page(what):
        return f"open {page}"
    # "Open YouTube channel", "open my channel".
    if not what and go and _CHANNEL.search(text) and (page := names.channel()):
        return f"open {page}"
    # Without a site, "search for X" means here, in the app in front: the model sees it.
    if not tube and not (_SEARCH.search(text) and (_GOOGLE.search(text) or _BROWSER.search(text))):
        return None
    if _MORE.search(what):
        return None
    if not what:
        return "open YouTube" if tube else None
    page = f"{YOUTUBE if tube else GOOGLE}{quote_plus(what)}"
    return f"open {page}" if len(page) <= MAX_ADDRESS else None
