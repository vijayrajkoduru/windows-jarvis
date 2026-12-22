"""What Windows showed while the user looked away: "Jarvis, read my
notifications", "Jarvis, any new messages?".

Windows keeps the notifications that are still in its notification centre in
a database of the user's own (`wpndatabase.db`). This reads it, never writes
it, and says the newest ones: the program, then its text. On request only:
JARVIS never reads a message out by itself. Nothing of it is logged.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

PATH = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Microsoft/Windows/Notifications/wpndatabase.db"
FIRST_S = 12 * 3600.0  # asked for the first time: what came in this time
ALL_S = 48 * 3600.0  # "all my notifications"
ALOUD = 5  # so many are read out; the rest is counted
LONGEST = 160  # letters of one notification
_EPOCH = 116444736000000000  # Windows counts from 1601, in 100 ns
_MINE = (
    r"(?:me\s+)?(?:out\s+)?(?:my\s+|the\s+)?(?P<all>all\s+(?:my\s+|the\s+)?)?(?:new\s+|latest\s+|recent\s+|unread\s+)?"
)
_ASKS = re.compile(
    rf"^(?:read|tell\s+me|show|check|what\s+are|are\s+there(?:\s+any)?|any|do\s+i\s+have(?:\s+any)?)\s+{_MINE}"
    r"(?:notifications?|messages|alerts)(?:\s+(?:for\s+me|out|now))?$|^what\s+did\s+i\s+miss$|^any(?:thing)?\s+new$",
    re.IGNORECASE,
)
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|now\s+|just\s+)+|\s+please$", re.IGNORECASE)
_KNOWN = (
    ("whatsapp", "WhatsApp"), ("outlook", "Outlook"), ("msedge", "Edge"), ("microsoftedge", "Edge"), ("chrome", "Chrome"), ("teams", "Teams"),
    ("slack", "Slack"), ("telegram", "Telegram"), ("windowsstore", "Microsoft Store"), ("yourphone", "Phone Link"),
    ("securityandmaintenance", "Windows Security"), ("sechealth", "Windows Security"), ("securitycenter", "Windows Security"), ("screensketch", "Snipping Tool"), ("resolve", "DaVinci Resolve"),
    ("visualstudiocode", "VS Code"), ("freefall", ""), ("jarvis", ""),
)  # fmt: skip
_SITES = (("whatsapp", "WhatsApp"), ("mail.google", "Gmail"), ("youtube", "YouTube"), ("outlook", "Outlook"))
_BROWSERS = ("Edge", "Chrome")


@dataclass(frozen=True)
class Notice:
    app: str
    text: str
    at: float  # seconds since 1970


def wants(text: str) -> str:
    """ "new", "all", or "": not asked for the notifications."""
    m = _ASKS.match(_POLITE.sub("", text.strip()).strip(" .,!?"))
    return "" if not m else "all" if m.groupdict().get("all") else "new"


def app(handler: str) -> str:
    """A name to say for the program that showed it; "": JARVIS itself."""
    low = handler.lower()
    for word, name in _KNOWN:
        if word in low:
            return name
    base = re.split(r"[\\/]", handler.split("!")[0].split("_")[0])[-1]
    base = re.sub(r"\.exe$", "", base, flags=re.IGNORECASE).split(".")[-1]
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base) or "Windows"


def words(payload: bytes | str) -> tuple[str, str]:
    """(what it says, the site it is from) of a notification as Windows keeps it."""
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload or b"")
    if not raw or len(raw) > 65536 or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        return "", ""
    try:
        toast = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        return "", ""
    said, site = [], ""
    for text in toast.iter("text"):
        line = " ".join((text.text or "").split())
        if text.get("placement") == "attribution":
            site = line.lower()
        elif line and line not in said:
            said.append(line)
    return ": ".join(said)[:LONGEST], site


def recent(since: float, path: Path | None = None, most: int = 30) -> list[Notice] | None:
    """What came after `since`, the newest first; None: it cannot be read."""
    try:
        db = sqlite3.connect(f"{(path or PATH).resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
    except (sqlite3.Error, OSError, ValueError):
        return None
    try:
        rows = db.execute(
            "select h.PrimaryId, n.Payload, n.ArrivalTime from Notification n "
            "join NotificationHandler h on h.RecordId = n.HandlerId "
            "where n.Type = 'toast' and n.ArrivalTime > ? order by n.ArrivalTime desc limit ?",
            (int(since * 10_000_000) + _EPOCH, most),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        db.close()
    found = []
    for handler, payload, arrived in rows:
        name, (text, site) = app(str(handler or "")), words(payload)
        if name in _BROWSERS:  # a page's notification: the page is who says it
            name = next((known for part, known in _SITES if part in site), name)
        if name and text:
            found.append(Notice(name, text, (int(arrived) - _EPOCH) / 10_000_000))
    return found


def said(found: list[Notice] | None, kind: str = "new") -> str:
    """One sentence for the sign and the voice."""
    if found is None:
        return "I cannot read the notifications"
    if not found:
        return "No new notifications" if kind == "new" else "No notifications"
    count = f"{len(found)} {'new ' if kind == 'new' else ''}notification{'s' if len(found) != 1 else ''}"
    lines = [f"{notice.app}, {notice.text}" for notice in found[:ALOUD]]
    more = f". And {len(found) - ALOUD} more" if len(found) > ALOUD else ""
    return f"{count}. {'. '.join(lines)}{more}"
