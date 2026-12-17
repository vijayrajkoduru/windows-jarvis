"""Find a YouTube video by what was said, so "play the fish curry video" opens
that video: no clicking through a page of results, no model.

The words go to YouTube's own search or channel page, as typing them into the
browser would; nothing else is sent. A title is matched by its sounds, because
a recogniser writes "Chappal Pustan" for "Chepala Pulusu" and a title may be in
Telugu or English letters.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import time
import urllib.request
from typing import NamedTuple
from urllib.parse import quote_plus

SEARCH = "https://www.youtube.com/results?search_query="
WATCH = "https://www.youtube.com/watch?v="
TIMEOUT_S = 8.0
KEEP_S = 1800.0  # a channel's list is read again after this
SAME = 0.62  # how alike a title of the named channel must sound
ALIKE = 0.78  # the same when no channel was named
WORD = 0.55  # how alike each single word must sound
SPELLED = 0.35  # and be spelled, when both are in the same letters
_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"
_DATA = re.compile(r"var ytInitialData = (\{.*?\});</script>", re.DOTALL)
_ID = re.compile(r"^[\w-]{11}$")

log = logging.getLogger("jarvis")


class Video(NamedTuple):
    id: str
    title: str
    owner: str = ""

    @property
    def address(self) -> str:
        return WATCH + self.id

    @property
    def name(self) -> str:
        """The title's first part: "Fish curry | Andhra style | My channel"."""
        return self.title.split("|")[0].strip() or self.title


def _words(o) -> str:
    """YouTube's ways to write a text."""
    if not isinstance(o, dict):
        return ""
    return str(o.get("simpleText") or o.get("content") or "".join(str(r.get("text", "")) for r in o.get("runs") or []))


def read(page: str) -> list[Video]:
    """The videos of a results or channel page, in its order, without adverts."""
    m = _DATA.search(page)
    if not m:
        return []
    found: dict[str, Video] = {}

    def add(video_id, title: str, owner: str = "") -> None:
        if isinstance(video_id, str) and _ID.match(video_id) and title:
            found.setdefault(video_id, Video(video_id, title, owner))

    def walk(x) -> None:
        if isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, dict):
            for kind, v in x.items():
                if kind == "videoRenderer" and isinstance(v, dict):
                    add(v.get("videoId"), _words(v.get("title")), _words(v.get("ownerText")))
                elif kind == "lockupViewModel" and isinstance(v, dict):
                    if v.get("contentType") == "LOCKUP_CONTENT_TYPE_VIDEO":
                        about = (v.get("metadata") or {}).get("lockupMetadataViewModel") or {}
                        add(v.get("contentId"), _words(about.get("title")))
                elif kind not in ("adSlotRenderer", "reelShelfRenderer"):
                    walk(v)

    walk(json.loads(m[1]))
    return list(found.values())


def fetch(address: str) -> list[Video]:
    request = urllib.request.Request(address, headers={"User-Agent": _AGENT, "Accept-Language": "en"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
        return read(reply.read().decode("utf-8", "replace"))


# One letter for each group of sounds the recognisers mix up.
_PAIRS = (
    ("sh", "s"),
    ("th", "t"),
    ("dh", "t"),
    ("ph", "p"),
    ("kh", "k"),
    ("gh", "k"),
    ("bh", "b"),
    ("ck", "k"),
)
_SOUND = {
    **dict.fromkeys("చఛ", "C"), **dict.fromkeys("కఖగఘckgqx", "k"), **dict.fromkeys("టఠడఢతథదధtd", "t"),
    **dict.fromkeys("పఫpf", "p"), **dict.fromkeys("బభb", "b"), **dict.fromkeys("మm", "m"),
    **dict.fromkeys("నణంnఙఞ", "n"), **dict.fromkeys("రఱలళlr", "l"), **dict.fromkeys("సశషsz", "s"),
    **dict.fromkeys("జఝj", "j"), **dict.fromkeys("వvw", "v"),
}  # fmt: skip


def sound(text: str) -> str:
    """The consonants of `text` in the order they are heard, in either script."""
    text = re.sub(r"c(?=[eiy])", "s", text.lower().replace("ch", "చ"))
    for pair, one in _PAIRS:
        text = text.replace(pair, one)
    return re.sub(r"(.)\1+", r"\1", "".join(_SOUND.get(c, "") for c in text))


_IN_TELUGU = {"fish": "chepala", "prawn": "royyala", "prawns": "royyala", "egg": "guddu", "eggs": "guddu"}
_SMALL = frozenset("a an the new my of in on and some recipe video simple tasty easy best special style".split())


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _same_word(said: str, have: str) -> bool:
    """Could the recogniser have written `said` for `have`?"""
    a, b = sound(said), sound(have)
    if a[0] != b[0] or _ratio(a, b) < WORD:
        return False
    # In the same letters the vowels count too: "fish" is not "pressure".
    return said.isascii() != have.isascii() or _ratio(said, have) >= SPELLED


def _in_order(said: list[str], have: list[str]) -> bool:
    """Is each word of `said` in `have`, each another one, in that order?
    Two words of a title may be heard as one."""
    at = 0
    for x in said:
        for i in range(at, len(have)):
            if _same_word(x, have[i]):
                at = i + 1
                break
            if i + 1 < len(have) and _same_word(x, have[i] + have[i + 1]):
                at = i + 2
                break
        else:
            return False
    return True


def alike(said: str, title: str) -> float:
    """How much `said` sounds like a part of the title, 0 to 1. Every word
    must be there, side by side: "fish curry" is not "mutton curry"."""
    words = [w for w in re.findall(r"[^\W_][^\s|,.!?]*", said.lower()) if w not in _SMALL and sound(w)]
    want, best = "".join(map(sound, words)), 0.0
    if len(want) < 2:
        return 0.0
    for part in re.split(r"[|,:()\[\]#]|\s-\s", title.lower()):
        have = [w for w in part.split() if w not in _SMALL and sound(w)]
        for size in range(max(1, len(words) - 1), len(words) + 2):
            for i in range(max(1, len(have) - size + 1)):
                here = have[i : i + size]
                if _in_order(words, here):
                    best = max(best, _ratio(want, "".join(map(sound, here))))
    return best if len(want) > 3 or best >= 0.8 else 0.0  # a short word is easily like another


def run_together(said: str, title: str) -> float:
    """`alike` without the single words: "Loori Chaperpulsu"."""
    want, best = sound(said.replace(" ", "")), 0.0
    for part in re.split(r"[|,:()\[\]#]|\s-\s", title.lower()):
        have = [sound(w) for w in part.split() if w not in _SMALL and sound(w)]
        for i in range(len(have)):
            for end in range(i + 1, min(len(have), i + 4) + 1):
                best = max(best, _ratio(want, "".join(have[i:end])))
    return best if len(want) > 4 else 0.0


# Said clearly and not in a title, the dish is another one.
_DISHES = re.compile(
    r"biri?yani|pulao|pulav|tikka|pickle|dosa|idli|sambar|paneer|prawn|noodles|rice|బిర్యానీ|పులావ్|దోస|ఇడ్లీ|సాంబార్|పచ్చడి", re.I
)
_FILLER = _SMALL | frozenset(
    "me tell when with for from part area at this that then please telugu kitchen channel song".split()
)


def _by_word(said: str, title: str) -> float:
    """How well each word of `said` is somewhere in the title, 0 to 1."""

    def words(text: str) -> list[str]:
        found = re.findall(r"[^\W_][^\s|,.!?:()\[\]#&]*", text.lower())
        return [w for w in found if w not in _FILLER and len(sound(w)) > 1]

    def same(a: str, b: str) -> float:
        by_sound = _ratio(sound(a), sound(b))
        return (by_sound + _ratio(a, b)) / 2 if a.isascii() == b.isascii() else by_sound

    mine, have = words(said), words(title)
    if not mine or not have or any(_DISHES.search(w) and max(same(w, h) for h in have) < 0.75 for w in mine):
        return 0.0
    return sum(max(same(w, h) for h in have) for w in mine) / len(mine)


def guess(said: str, videos: list[Video]) -> Video | None:
    """For words that were heard badly ("web browser, chicken, file"): the one
    title that is clearly nearer than every other, by two measures together."""
    marks = []
    for i, v in enumerate(videos):
        word = _by_word(said, v.title)
        marks.append((run_together(said, v.title) + word if word else 0.0, -i))
    marks.sort(reverse=True)
    if not marks or marks[0][0] < 1.25 or (len(marks) > 1 and marks[0][0] - marks[1][0] < 0.2):
        return None
    return videos[-marks[0][1]]


class Finder:
    def __init__(self, fetch=fetch):
        self.fetch = fetch
        self.lists: dict[str, tuple[float, list[Video]]] = {}
        self.played: list[str] = []

    def channel(self, page: str) -> list[Video]:
        """The newest videos of the channel with this address."""
        read_at, videos = self.lists.get(page, (0.0, []))
        if not videos or time.monotonic() - read_at > KEEP_S:
            videos = self.fetch(f"{page.rstrip('/')}/videos") or videos
            self.lists[page] = (time.monotonic(), videos)
        return videos

    def find(self, what: str, page: str, name: str = "", near: bool = False, search: bool = True) -> Video | None:
        """The video for `what` ("" is any). `page`: the user's channel, or "";
        `name`: the channel the user asked for, so from no other one; `near`:
        that channel was just opened; `search`: look on all of YouTube too.
        None: not found, or YouTube could not be read."""
        try:
            video = self._find(what, page, name, near, search)
        except Exception as exc:
            log.warning("could not look on YouTube (%s)", type(exc).__name__)
            return None
        if video:
            self.played.append(video.id)
        return video

    def _find(self, what: str, page: str, name: str, near: bool, search: bool) -> Video | None:
        mine = self.channel(page) if page else []
        if not what and (mine or not name):
            # The newest one not played yet.
            return next((v for v in mine if v.id not in self.played), mine[0] if mine else None)
        best = max(mine, key=lambda v: alike(what, v.title), default=None)
        if best and alike(what, best.title) >= (SAME if name or near else ALIKE):
            # "Play X" may be no video at all: a short word is too little to go by.
            return best if search or len(sound(what)) > 3 else None
        if name or near:  # "fish curry" in a channel whose titles are in Telugu
            for word in what.lower().split():
                dish = [v for v in mine if alike(_IN_TELUGU.get(word, ""), v.title) >= 0.9]
                if dish:
                    return dish[0]
            if one := guess(what, mine):
                return one
        if not search:
            return None
        found = self.fetch(SEARCH + quote_plus(f"{name} {what}".strip()))
        if name:  # only from that channel: another one's video is not what was asked for
            same = "".join(name.lower().split())
            ours = {v.id for v in mine}
            found = [v for v in found if v.id in ours or "".join(v.owner.lower().split()) == same]
        return next(iter(found), None)
