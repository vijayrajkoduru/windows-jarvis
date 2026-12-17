"""Find a file of the user's by what was said, without a model: "open my
latest video", "open the last screenshot", "find the file budget 2026". Only
documents, pictures, sound and video are opened, never a program or a script.

It looks in the user's own folders. More folders, with a name for what is in
them, are in folders.json next to the program; * stands for any name:

    {"cooking video": ["D:/Edited videos", "D:/Projects/*/final.mp4"]}
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import time
from pathlib import Path

log = logging.getLogger("jarvis")
LOOK_S = 5.0  # the longest it looks
DEEP = 5  # folders inside folders
VIDEO = frozenset("mp4 mov mkv avi webm m4v".split())
PHOTO = frozenset("jpg jpeg png heic webp gif bmp".split())
SOUND = frozenset("mp3 wav m4a flac ogg aac".split())
PAPER = frozenset("pdf docx doc xlsx xls pptx ppt txt csv odt md rtf".split())
KINDS = {
    "video": VIDEO, "photo": PHOTO, "picture": PHOTO, "image": PHOTO, "screenshot": PHOTO, "song": SOUND, "recording": SOUND | VIDEO,
    "audio": SOUND, "pdf": frozenset({"pdf"}), "document": PAPER, "file": VIDEO | PHOTO | SOUND | PAPER, "word file": frozenset({"docx", "doc"}),
    "excel file": frozenset({"xlsx", "xls", "csv"}), "excel sheet": frozenset({"xlsx", "xls", "csv"}), "presentation": frozenset({"pptx", "ppt"}),
    "download": VIDEO | PHOTO | SOUND | PAPER,
}  # fmt: skip
_KIND = "|".join(sorted(KINDS, key=len, reverse=True))
_LAST = re.compile(
    rf"^(?:please\s+)?(?:open|show(?:\s+me)?|find)\s+(?:the\s+|my\s+|me\s+)*(?:latest|last|newest|most\s+recent|recent)\s+(?P<about>.{{0,30}}?)\s*(?P<kind>{_KIND})s?(?:\s+(?:file|that\s+i\s+(?:made|edited|downloaded|took)))?$",
    re.IGNORECASE,
)
_NAMED = re.compile(
    rf"^(?:please\s+)?(?:open|show(?:\s+me)?|find|search(?:\s+for)?)\s+(?:the\s+|my\s+|a\s+)*(?:(?P<kind>{_KIND})s?\s+(?:called|named|about|with\s+the\s+name|of)?\s*(?P<what>\S.{{1,60}}?)"
    rf"|(?P<what2>\S.{{1,60}}?)\s+(?P<kind2>pdf|word\s+file|excel\s+(?:file|sheet)|presentation|document|file))(?:\s+(?:in|on|from)\s+(?:my\s+|the\s+)?(?:laptop|computer|pc|files?|file\s+explorer))?$",
    re.IGNORECASE,
)
_SKIP = {"node_modules", "venv", ".venv", "__pycache__", "site-packages", "appdata", "cache", "$recycle.bin"}


def own_folders() -> list[Path]:
    """Downloads, Desktop, Documents, Videos, Pictures and Music, in OneDrive too."""
    home = Path.home()
    tops = [home, *(Path(x) for x in {os.environ.get("OneDrive"), os.environ.get("OneDriveConsumer")} if x)]
    names = ("Downloads", "Desktop", "Documents", "Videos", "Pictures", "Music")
    return [t / n for t in tops for n in names if (t / n).is_dir()]


class Files:
    def __init__(self, more: Path):
        self.named: dict[str, list[Path]] = {}
        try:
            self.named = {k.lower(): [Path(x) for x in v] for k, v in json.loads(more.read_text("utf-8-sig")).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            log.warning("folders.json is not used (%s)", type(exc).__name__)

    def _all(self, folders: list[Path], kinds: frozenset[str]):
        """(changed, path) of each such file, for at most LOOK_S."""
        end = time.monotonic() + LOOK_S
        todo = [(f, 0) for f in folders]
        while todo and time.monotonic() < end:
            folder, deep = todo.pop(0)
            if "*" in str(folder):
                there = [Path(x) for x in glob.glob(str(folder))]
                todo += [(p, deep) for p in there if p.is_dir()]
                yield from ((p.stat().st_mtime, p) for p in there if p.suffix.lower().lstrip(".") in kinds)
                continue
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if deep < DEEP and e.name.lower() not in _SKIP and not e.name.startswith("."):
                            todo.append((Path(e.path), deep + 1))
                    elif e.name.rpartition(".")[2].lower() in kinds and not e.name.startswith("~$"):
                        yield e.stat().st_mtime, Path(e.path)
                except OSError:
                    continue

    def find(self, text: str) -> Path | str | None:
        """The file asked for; a sentence when there is none; None: no such request."""
        text = " ".join(text.strip().strip(" .,!?").split())
        if m := _LAST.match(text):
            kind, about = m["kind"].lower(), " ".join(m["about"].lower().split())
            folders = self.named.get(f"{about} {kind}".strip()) or own_folders()
            own = f"{about} {kind}".strip() in self.named
            found = self._all(folders, KINDS[kind])
            words = [kind] if kind == "screenshot" else [] if own else about.split()
            if kind == "download":
                found = (x for x in found if "Downloads" in x[1].parts)
            return self._newest(found, words) or f"I found no {about} {kind}".replace("  ", " ")
        m = _NAMED.match(text)
        if not m:
            return None
        kind = " ".join((m["kind"] or m["kind2"]).lower().split())
        what = (m["what"] or m["what2"]).lower()
        words = [w for w in re.findall(r"\w+", what) if w not in ("the", "my", "called", "named", "a", "file")]
        if not words or kind in ("video", "song") or words[0] in ("new", "explorer", "this", "that", "in", "on"):
            return None  # "open the video fish curry" is on YouTube
        folders = [*own_folders(), *(f for each in self.named.values() for f in each)]
        # Not a file of that name: perhaps a page or an app, for the model.
        return self._newest(self._all(folders, KINDS[kind]), words)

    @staticmethod
    def _newest(found, words: list[str]) -> Path | None:
        there = (x for x in found if all(w in re.sub(r"[_\-.]+", " ", x[1].name.lower()) for w in words))
        return max(there, default=(0, None))[1]


def open_file(path: Path) -> None:
    """With the program Windows uses for it."""
    if path.suffix.lower().lstrip(".") in KINDS["file"]:
        os.startfile(path)
