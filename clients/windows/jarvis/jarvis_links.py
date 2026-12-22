"""Turn what was said into something `open` does at once, without a model:
"open YouTube and search for cats", "search for cats on Google", "go to
YouTube". A results page opened by its address needs no typing, so nothing can
be typed into the wrong window.

The user's own names (a channel, a shop) are in names.json next to the program,
never in this file:

    {"My Channel": {"heard": "my (?:channel|chanel)", "open": "https://..."}}

`heard` is a regular expression for how the recognisers write the name; `open`
(optional) is what "open My Channel" opens: an address, or an app's name as the
Start menu has it.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import NamedTuple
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
_GLUE = r"(?:open(?:ed)?|go\s+to|and|then|with|for|in|on|the|my|channel|site|website|search(?:ed)?|find|look|show|load|lord|me|it|to|of|google)"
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
_PLAY = re.compile(r"\bplay(?:ing|ed)?\b", re.IGNORECASE)
_VIDEO = re.compile(r"\bvideos?\b", re.IGNORECASE)
_NEAR = re.compile(r"\bnear(?=\s+(?:a\s+)?videos?$)", re.IGNORECASE)  # "play" at times
# "Open a tab and go to My Channel and play a video from that channel".
_THAT_CHANNEL = re.compile(r"\b(?:that|this|the\s+same)\s+channel\b|\ba\s+(?:new\s+)?tab\b", re.IGNORECASE)
_IN_FULL = re.compile(r"[\s,]+(?:(?:in|on)\s+)?(?:the\s+)?full\s*(?:screen|stream)$", re.IGNORECASE)
_THE_VIDEO = re.compile(r"\bplay\s+(?:the|this|that)\s+video$", re.IGNORECASE)
_OPEN_IN = re.compile(r"^(?:open|show(?:\s+me)?)\s+(.{4,60}?)[\s,]+(?:in|from|on)\s+(.+)$", re.IGNORECASE)
_PLAY_CHANNEL = re.compile(r"^play\s+(?=(?:(?:my|the)\s+)?(?:you\s?tube\s+)?channel$)", re.IGNORECASE)
# The video in front over the whole screen, and back. Other "full screen"s are about the window.
_FULL_ON = re.compile(
    r"^(?:(?:please|play|show|make|put|keep|open|go|see)\s+)*(?:(?:me|the|this|that|it|video|to|in|on)\s+)*full\s*(?:screen|stream)$",
    re.IGNORECASE,
)
_FULL_OFF = re.compile(
    r"^(?:exit|close|stop|leave|end|cancel|remove|off|no)\s+(?:(?:from|the|this|video)\s+)*full\s*(?:screen|stream)$"
    r"|^(?:(?:the|this|video)\s+)*full\s*(?:screen|stream)\s+(?:off|close|exit|stop|out)$",
    re.IGNORECASE,
)
_NEWEST = re.compile(r"\b(?:latest|newest|recent|new)\b", re.IGNORECASE)
_PLAY_GLUE = r"(?:me|a|an|any|some|one|the|my|your|from|in|on|of|at|with|by|and|then|please|near|channel|videos?)"
_PLAY_EDGES = re.compile(rf"^(?:{_PLAY_GLUE}\b[\s,.]*)+|(?:[\s,.]*\b{_PLAY_GLUE})+$", re.IGNORECASE)
# On the page in front, or no video's name: the model sees what is meant.
_NOT_A_NAME = re.compile(
    r"^(?:this|that|these|it|its|our|next|previous|first|second|third|last|same|other|another|again|pause|button"
    r"|songs?|music|games?|movies?|something|anything|browser|history)\b|\b(?:and|then|click|press|type|close|button|tab|playlist)\b",
    re.IGNORECASE,
)
_LISTED = re.compile(r"^https://www\.youtube\.com/(?:@|channel/|c/|user/)[^/?#]+/?$")
# The Telugu "cheyi" (do) after an English request, as Whisper writes it.
_CHEYI = re.compile(r"(?:[\s,.!]+(?:ciao|bye|chey\w{0,2}|chai|jay|chay))+\W*$", re.IGNORECASE)
_ADDRESS = re.compile(
    r"^(?:https?://)?(?:[a-z0-9-]+\.)+(?:com|in|org|net|io|ai|dev|co|gov|edu)(?:/\S*)?$", re.IGNORECASE
)

# The user's own folders: `open` knows them by name.
_FOLDER = re.compile(
    r"^(?:(?:in|on)\s+(?:the\s+|my\s+)?file\s+explorer[\s,]+)?(?:open|go\s+to|show(?:\s+me)?)\s+(?:the\s+|my\s+)?"
    r"(?P<folder>documents?|downloads?|pictures|videos|music|desktop(?=\s+folder))(?:\s+folder)?(?:\s+(?:in|on|from)\s+(?:the\s+|my\s+)?file\s+explorer)?$",
    re.IGNORECASE,
)
_SONGS = re.compile(r"\w{3,}\s+(?:songs?|music|bhajans?)$", re.IGNORECASE)  # "play Telugu songs"

log = logging.getLogger("jarvis")


_APP = re.compile(
    r"^(?:the\s+|my\s+|their\s+|a\s+)?(?P<app>browser|chrome|edge|notepad|calculator|file\s+explorer|vs\s+code|word|excel|powerpoint|settings|terminal|whatsapp|spotify)(?:\s+(?:app|window))?$",
    re.IGNORECASE,
)


SOUNDS_LIKE = [  # words the speech reader often writes wrongly, and what he said
    (re.compile(r"\bkeep the (?:ad|add|hand)\b", re.IGNORECASE), "skip the ad"),
    (re.compile(r"\b(?:n?vs ?cort|vs course|nvs code)\b", re.IGNORECASE), "VS Code"),
    (re.compile(r"\bclear,? recycle (?:in|bin)\b", re.IGNORECASE), "empty the recycle bin"),
    (re.compile(r"\bopen-?v\b(?=[\s-]+\w)", re.IGNORECASE), "open V"),  # "OpenV compressor": an app called V ...
]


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
        for heard, said in SOUNDS_LIKE:
            text = heard.sub(said, text)
        for name, heard, _ in self.known:
            text = heard.sub(lambda _m, name=name: name, text)
        return text

    def take(self, text: str, pages: bool = False) -> tuple[str, str]:
        """The first known name in `text`, or "", and `text` without it.
        `pages`: not the names of apps."""
        for name, heard, opens in self.known:
            if pages and opens and "://" not in opens:
                continue
            for rx in (re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE), heard):
                if rx.search(text):
                    return name, rx.sub(" ", text)
        return "", text

    def app(self, text: str) -> str:
        """The app that `text` names, one of the user's or an everyday one; or ""."""
        for name, _, opens in self.known:
            if opens and "://" not in opens and name.lower() in text.lower():
                return name
        m = _APP.match(text)
        return m["app"] if m else ""

    def page(self, text: str) -> str:
        """The page of the name that `text` is, or ""."""
        return next((page for name, _, page in self.known if page and name.lower() == text.lower()), "")

    def videos_of(self, name: str = "") -> str:
        """The channel whose list of videos can be read: the one called
        `name`, or the user's only one; "" when there is none."""
        page = self.page(name) if name else self.channel()
        return page if _LISTED.match(page) else ""

    def channel(self) -> str:
        """The page of the user's one YouTube channel, or ""."""
        mine = [page for _, _, page in self.known if "youtube.com/" in page]
        return mine[0] if len(mine) == 1 else ""


class Play(NamedTuple):
    """A video to play."""

    what: str  # its name as it was said; "" for any
    channel: str = ""  # one of the user's names, when it was said
    sure: bool = True  # False: maybe not a video ("play Fish Curry")
    full: bool = False  # in full screen


def video(cmd: str, names: Names) -> Play | None:
    """The video that `cmd` asks for: "play a fish curry video", "open My
    Channel, play a video". None: no such request."""
    text = _CHEYI.sub("", _POLITE.sub("", cmd.strip().strip(" .,!?"))).strip(" .,!?")
    text = _NEAR.sub("play", text)
    whole, text = text, _IN_FULL.sub("", text)
    full = text != whole
    # "Open the fish curry in My Channel".
    inside = _OPEN_IN.match(text)
    where = names.take(inside[2], pages=True)[0] if inside and not _PLAY.search(text) else ""
    if where and names.videos_of(where):
        text = f"play {inside[1]} in {inside[2]}"
    m = _PLAY.search(text)
    if not m or _THE_VIDEO.search(text):
        return None  # "play the video": the one on the page in front
    channel, text = names.take(text, pages=True)
    if channel:
        text = _THAT_CHANNEL.sub(" ", text)
    m = _PLAY.search(text)
    before, after = text[: m.start()], text[m.end() :]
    tube = bool(_TUBE.search(text))
    before, after = (_BROWSER.sub(" ", _TUBE.sub(" ", x)) for x in (before, after))
    searched = _SEARCH.search(before)
    earlier = _trim(before, _EDGES)
    if earlier and not searched or _MORE.search(earlier):
        return None  # "open Spotify and play ..."
    a_video = bool(_VIDEO.search(after))
    what = _trim(after, _PLAY_EDGES)
    if _NEWEST.fullmatch(what):
        what = ""
    if _NOT_A_NAME.search(what):
        return None
    what = " ".join(f"{earlier} {what}".split())
    if not what and not (channel or a_video):
        return None  # "play"
    return Play(what, channel, bool(a_video or channel or tube or searched or _SONGS.search(what)), full)


def full_screen(cmd: str) -> bool | None:
    """True for "full screen", "play the video in full screen"; False for
    "exit full screen"; None: not about that."""
    text = _POLITE.sub("", cmd.strip().strip(" .,!?"))
    return True if _FULL_ON.match(text) else False if _FULL_OFF.match(text) else None


def _trim(text: str, edges: re.Pattern) -> str:
    text = text.strip(" .,!?")
    while (cut := edges.sub("", text).strip(" .,!?")) != text:
        text = cut
    return " ".join(text.split())


def on_youtube(cmd: str) -> bool:
    return bool(_TUBE.search(cmd))


def search(what: str) -> str:
    """YouTube's results for `what`; its front page when that is too long to open."""
    page = YOUTUBE + quote_plus(what)
    return page if len(page) <= MAX_ADDRESS else "YouTube"


def opens(cmd: str, names: Names) -> str | None:
    """The `open ...` that does `cmd`, or None: not one of these."""
    text = _PLAY_CHANNEL.sub("open ", _POLITE.sub("", cmd.strip().strip(" .,!?")))
    if not _START.match(text):
        # Only a name, or "YouTube channel": there is nothing else to do with it.
        text = _CHEYI.sub("", text)
        name, rest = names.take(text)
        if _trim(_TUBE.sub(" ", rest), _EDGES) or not (name or _TUBE.search(rest) and _CHANNEL.search(rest)):
            return None
        page = names.page(name) if name else names.channel()
        return f"open {page}" if page else None
    if m := _FOLDER.match(text):
        name = m["folder"].capitalize()
        return f"open {name}s" if name in ("Document", "Download") else f"open {name}"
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
