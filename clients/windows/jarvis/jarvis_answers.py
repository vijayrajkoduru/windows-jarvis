"""Short answers to plain questions: "Jarvis, how many grams are in a pound?"

The app answers a question by looking at the screen and planning, which takes
6 s or more. A question that needs neither the screen nor the internet is
asked here, as text, in one request to the model the app is set to, and
answered in a second or two. Everything else goes to the app as before: what
is about the screen or this PC never comes here (`plain`), and when the model
says it needs to look something up it answers LOOK, which sends the request on.

Only with an Anthropic model chosen in the app, and its key from Windows
Credential Manager (`Freefall:ANTHROPIC_API_KEY`), which is read per request
and never written anywhere or logged. The words of the question go to
Anthropic, as the app's requests do; no sound and no screen. Needs the
`anthropic` package next to the listener; without it, or without the key,
nothing here answers.

Loading that package takes 20 s on a quiet PC and over 2 minutes on a busy one,
so the listener loads it in the background at start (`load`) and a question is
answered here only once it is in (`loaded`); before that the app answers.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import time
from ctypes import wintypes
from pathlib import Path

log = logging.getLogger("jarvis")
KEY = "Freefall:ANTHROPIC_API_KEY"
SETTINGS = Path(os.environ.get("APPDATA") or Path.home()) / "Freefall" / "settings.json"
WAIT_S = 8.0  # longer than this, and the app's own way would have been as fast
LOOK = "LOOK"  # the model's word for: this needs the screen or the internet
LONGEST = 40  # words: more is not a quick question
loaded = False  # the library is in memory: only then is a question answered here
unreachable = False  # the last question did not get out of the PC: the app could not ask it either
_client = None  # kept between questions, so the second one does not connect again

SYSTEM = f"""You are JARVIS, a voice assistant on a Windows PC. The user asked a question aloud and your answer is \
spoken back to them, so answer in one or two short plain sentences: no lists, no markdown, no symbols that cannot be \
read aloud. Answer in the language of the question (English or Telugu).

You cannot see the screen and cannot look anything up here. When the question needs today's news, live prices, \
scores, the weather, anything after your training, something on the screen, or an action on the PC, reply with the \
single word {LOOK} and nothing else: the request then goes to the part of JARVIS that can do that."""

_ASKS = re.compile(
    r"^(?:what|what's|whats|who|who's|whom|whose|when|where|why|how|which|is|are|was|were|does|do|did|"
    r"tell me|explain|define|translate|spell|give me|name)\b",
    re.IGNORECASE,
)
# About this PC, the screen or something to do: the app sees and does that.
_HERE = re.compile(
    r"\b(?:this|that|these|those|here|it|screen|window|tab|page|site|video|song|file|folder|document|app|program|"
    r"desktop|browser|youtube|whatsapp|mail|email|message|open|close|click|type|play|pause|scroll|search|google|"
    r"download|install|send|show|find|look|check|my|me the|today|now|latest|news|weather|price|score)\b",
    re.IGNORECASE,
)
_TELUGU = re.compile(r"[ఀ-౿]")


def plain(question: str) -> bool:
    """A question that needs neither the screen nor the PC, as far as its words tell."""
    question = question.strip()
    if _TELUGU.search(question) or "\n" in question or len(question.split()) > LONGEST:
        return False
    return bool(_ASKS.match(question)) and not _HERE.search(question)


def model(settings: Path | None = None) -> str:
    """The Anthropic model the app is set to; "" for another company's or none."""
    try:
        provider = str(json.loads((settings or SETTINGS).read_text(encoding="utf-8-sig")).get("provider") or "")
    except (OSError, ValueError, AttributeError):
        return ""
    company, _, name = provider.partition(":")
    return name.strip() if company == "anthropic" else ""


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


def key(target: str = KEY) -> str:
    """The app's key from Windows Credential Manager; "" when there is none."""
    try:
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    except (OSError, AttributeError):
        return ""
    found = ctypes.POINTER(_Credential)()
    advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    advapi.CredReadW.restype = wintypes.BOOL
    advapi.CredFree.argtypes = [ctypes.c_void_p]
    if not advapi.CredReadW(target, 1, 0, ctypes.byref(found)):  # 1: a generic credential
        return ""
    try:
        blob = ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize)
    finally:
        advapi.CredFree(found)
    for encoding in ("utf-8", "utf-16-le"):  # the app writes UTF-8; Windows' own window writes UTF-16
        try:
            text = blob.decode(encoding).strip("\x00 \r\n")
        except UnicodeDecodeError:
            continue
        if text.isprintable() and text:
            return text
    return ""


def load() -> bool:
    """Loads the library ahead of the first question, so nobody waits for it."""
    global loaded
    began = time.monotonic()
    try:
        import anthropic  # noqa: F401
    except Exception as exc:
        log.info("no quick answers: the anthropic package did not load (%s)", type(exc).__name__)
        return False
    loaded = True
    log.info("quick answers are ready (%.0f s to load)", time.monotonic() - began)
    return True


def asker(secret: str):
    """The connection to the model: one, kept open, made again when the key changed."""
    global _client
    import anthropic

    if _client is None or _client.api_key != secret:
        # A network that is gone is known after 3 s, not after 8 s for each address of the service.
        _client = anthropic.Anthropic(api_key=secret, timeout=anthropic.Timeout(WAIT_S, connect=3.0), max_retries=0)
    return _client


def answer(question: str, name: str = "", secret: str = "", client=None) -> str | None:
    """The answer, or None: not answered here, the app has to. Never raises.
    `unreachable` says afterwards whether the service could not be reached at all."""
    global unreachable
    unreachable = False
    name = name or model()
    if not name:
        return None
    try:
        if client is None:
            secret = secret or key()
            if not secret:
                return None
            client = asker(secret)
        asked = {
            "model": name,
            "max_tokens": 300,  # two spoken sentences
            "system": SYSTEM,
            "messages": [{"role": "user", "content": question}],
            "output_config": {"effort": "low"},
        }
        if "haiku" in name:  # the small model may answer without thinking first; the others always think
            asked["thinking"] = {"type": "disabled"}
        reply = client.messages.create(**asked)
    except Exception as exc:
        unreachable = type(exc.__cause__).__name__ in ("ConnectError", "ConnectTimeout")
        log.info("no quick answer (%s)", type(exc).__name__)
        return None
    if reply.stop_reason != "end_turn":  # refused, or cut off: the app's way then
        log.info("no quick answer (%s)", reply.stop_reason)
        return None
    text = " ".join("".join(block.text for block in reply.content if block.type == "text").split())
    if not text or text.strip(" .!").upper() == LOOK:
        return None
    return text
