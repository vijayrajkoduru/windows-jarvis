"""Messages and mail by voice: "Jarvis, send a WhatsApp message to Ravi saying
I will be late".

JARVIS writes it, the user sends it. The chat (WhatsApp in the browser) or the
mail (the PC's mail program) opens with the text in it and JARVIS reads it
back; it goes only on "Jarvis, send it", and only while that window is in
front. What was misheard is not sent to anybody.

Who is who is in `%LOCALAPPDATA%\\JARVIS\\people.json`, which never leaves this
PC: {"ravi": {"name": "Ravi", "phone": "919876543210", "mail": "r@example.com"}},
written by hand or by voice: "Jarvis, Ravi's number is 98765 43210", "Jarvis,
Ravi's email is ravi at example dot com". A number of 10 digits gets the
country's code (`COUNTRY`) in front.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

log = logging.getLogger("jarvis")
COUNTRY = "91"  # India: in front of a number of 10 digits
SEND_S = 180.0  # "send it" is for what was written in this time
ENTER, CTRL = 0x0D, 0x11
_MAILERS = ("olk", "outlook", "hxoutlook", "thunderbird")
_WHO = r"(?P<who>[\w .'-]{2,30}?)"
_ON = r"(?:\s+(?:on|in|via|through|by)\s+whats\s?app)?"
_SAY = r"(?:\s*[,:]\s*|\s+(?:saying|that\s+says|that|to\s+say|and\s+say|and\s+tell\s+(?:him|her|them))\s+)"
_CHAT = [
    re.compile(rx, re.IGNORECASE | re.DOTALL)
    for rx in (
        rf"^(?:send|write|drop)\s+(?:a\s+)?(?:whats\s?app\s+)?(?:message|text|msg)\s+to\s+{_WHO}{_ON}(?:{_SAY}(?P<text>.+))?$",
        rf"^(?:whats\s?app|message|text)\s+{_WHO}{_SAY}(?P<text>.+)$",
        rf"^(?:tell|ask|inform)\s+{_WHO}\s+(?:on|in|via|through|by)\s+whats\s?app{_SAY}(?P<text>.+)$",
        rf"^(?:open|show)\s+(?:the\s+|my\s+)?(?:whats\s?app\s+)?chat\s+(?:with|of)\s+{_WHO}$",
    )
]
_MAIL = [
    re.compile(rx, re.IGNORECASE | re.DOTALL)
    for rx in (
        rf"^(?:send|write)\s+(?:an?\s+)?(?:e-?mail|mail)\s+to\s+{_WHO}(?:\s+about\s+(?P<about>.+?))?(?:{_SAY}(?P<text>.+))?$",
        rf"^(?:e-?mail|mail)\s+{_WHO}(?:\s+about\s+(?P<about>.+?))?{_SAY}(?P<text>.+)$",
    )
]
_SEND = re.compile(
    r"^(?:yes[,\s]+|ok(?:ay)?[,\s]+)?send(?:\s+(?:it|that|this|the\s+(?:message|mail|e-?mail|text)))?(?:\s+now)?$", re.I
)
_NO = re.compile(r"^(?:do\s+not|don'?t|never)\s+send(?:\s+(?:it|that|this))?$|^(?:cancel|forget)\s+(?:it|that)$", re.I)
_NUMBER_IS = re.compile(
    r"^(?:save\s+)?(?P<who>[\w .'-]{2,30}?)(?:'s|s')\s+(?:whats\s?app\s+|phone\s+|mobile\s+|cell\s+)?number\s+(?:is|as)\s+(?P<number>.+)$",
    re.IGNORECASE,
)
_MAIL_IS = re.compile(
    r"^(?:save\s+)?(?P<who>[\w .'-]{2,30}?)(?:'s|s')\s+(?:e-?mail|mail)(?:\s+(?:address|id))?\s+(?:is|as)\s+(?P<mail>.+)$",
    re.IGNORECASE,
)
_DIGITS = {
    "zero": "0", "oh": "0", "o": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9",
}  # fmt: skip
_TIMES = {"double": 2, "triple": 3}
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|now\s+|just\s+)+|\s+please$", re.IGNORECASE)
_ADDRESS = re.compile(r"^[\w.+-]+@[\w-]+(?:\.[\w-]+)+$")


@dataclass(frozen=True)
class Letter:
    kind: str  # "chat" or "mail"
    who: str  # as it was said
    text: str
    about: str = ""  # a mail's subject


def digits(said: str) -> str:
    """The number in "98765 43210", "nine eight, double seven ..."; "" when it is not one."""
    out, times = [], 1
    for word in re.findall(r"\d+|[a-z]+", said.lower().replace("+", " ")):
        if word in _TIMES:
            times = _TIMES[word]
            continue
        if word == "plus":
            continue
        digit = word if word.isdigit() else _DIGITS.get(word)
        if digit is None:
            return ""
        out.append(digit * times)
        times = 1
    return "".join(out)


def phone(said: str) -> str:
    """The number as WhatsApp wants it: the country's code first, digits only."""
    number = digits(said).lstrip("0")
    if len(number) == 10:
        number = COUNTRY + number
    return number if 11 <= len(number) <= 15 else ""


def address(said: str) -> str:
    """The mail address in "ravi at example dot com"; "" when it is not one."""
    text = re.sub(r"\s+at\s+(?:the\s+rate\s+(?:of\s+)?)?", "@", said.strip().strip(" .,!?").lower())
    text = re.sub(r"\s+dot\s+", ".", text)
    text = re.sub(r"\s+(?:underscore)\s+", "_", text).replace(" ", "")
    return text if _ADDRESS.match(text) else ""


def wanted(text: str) -> Letter | None:
    """The message or the mail a request asks for; None: not one."""
    text = _POLITE.sub("", text.strip()).strip(" .!?")
    for kind, patterns in (("chat", _CHAT), ("mail", _MAIL)):
        for rx in patterns:
            if m := rx.match(text):
                found = m.groupdict()
                words = re.sub(r"^that\s+", "", (found.get("text") or "").strip(), flags=re.IGNORECASE)
                return Letter(kind, " ".join(m["who"].split()), words, (found.get("about") or "").strip())
    return None


def sends(text: str) -> bool | None:
    """True: "send it". False: "do not send it". None: neither."""
    text = _POLITE.sub("", text.strip()).strip(" .,!?")
    return True if _SEND.match(text) else False if _NO.match(text) else None


def open_link(url: str) -> None:
    """In the browser, or in the mail program."""
    os.startfile(url)


def link(letter: Letter, person: dict) -> str:
    """What opens the chat or the mail with the text written in it, not sent."""
    if letter.kind == "chat":
        return f"https://web.whatsapp.com/send?phone={person['phone']}&text={quote(letter.text)}"
    about = letter.about or " ".join(letter.text.split()[:6])
    return f"mailto:{quote(person['mail'], safe='@')}?subject={quote(about)}&body={quote(letter.text)}"


def is_it(kind: str, title: str, program: str) -> bool:
    """Is the window in front the one the message was written in?"""
    title, program = title.lower(), program.lower()
    if kind == "chat":
        return "whatsapp" in title
    return program in _MAILERS or any(word in title for word in ("mail", "message", "outlook"))


def keys(kind: str) -> tuple[int, ...]:
    """What sends it: Enter in the chat, Ctrl and Enter in a mail."""
    return (ENTER,) if kind == "chat" else (CTRL, ENTER)


class People:
    """The user's people: their numbers and mail addresses, in a file of this PC."""

    def __init__(self, path: Path):
        self.path = path
        self.written: tuple[Letter, float] | None = None  # what waits for "send it", and until when

    def all(self) -> dict:
        try:
            people = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return people if isinstance(people, dict) else {}

    def find(self, who: str) -> dict | None:
        """The one called `who`: by the whole name, or by a part only one has."""
        people, who = self.all(), " ".join(who.lower().split())
        if isinstance(people.get(who), dict):
            return people[who]
        near = [p for name, p in people.items() if isinstance(p, dict) and who in name.split()]
        return near[0] if len(near) == 1 else None

    def learn(self, text: str) -> str:
        """Keeps a number or an address that is told; what to say back, or ""."""
        text = _POLITE.sub("", text.strip()).strip(" .!?")
        number, mail = _NUMBER_IS.match(text), _MAIL_IS.match(text)
        if not (number or mail):
            return ""
        who = " ".join((number or mail)["who"].split())
        value = phone(number["number"]) if number else address(mail["mail"])
        if not value:
            return f"I did not get {who}'s {'number' if number else 'mail address'}. Say it again, slowly"
        people = self.all()
        person = people.setdefault(who.lower(), {"name": who})
        person["phone" if number else "mail"] = value
        try:
            spare = self.path.with_suffix(".tmp")
            spare.write_text(json.dumps(people, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(spare, self.path)
        except OSError as exc:
            log.warning("people.json could not be written (%s)", type(exc).__name__)
            return "I could not save that"
        shown = " ".join(value[i : i + 5] for i in range(len(value) - 10, len(value), 5)) if number else value
        return f"Saved. {who}: {shown}"

    def named(self, letter: Letter) -> Letter:
        """ "Send a message to Ravi I will be late": where the name ends."""
        words = letter.who.split()
        if letter.text or self.find(letter.who):
            return letter
        for end in range(len(words) - 1, 0, -1):
            if self.find(" ".join(words[:end])):
                return Letter(letter.kind, " ".join(words[:end]), " ".join(words[end:]), letter.about)
        return letter

    def write(self, letter: Letter, now: float | None = None) -> str:
        """Opens the chat or the mail with the text in it; what to say."""
        letter = self.named(letter)
        person, need = self.find(letter.who), "phone" if letter.kind == "chat" else "mail"
        if not person or not person.get(need):
            what = "WhatsApp number" if need == "phone" else "mail address"
            how = "number is, and the number" if need == "phone" else "email is, and the address"
            return f"I have no {what} for {letter.who}. Say: {letter.who}'s {how}"
        try:
            open_link(link(letter, person))
        except OSError as exc:
            log.warning("the %s could not be opened (%s)", letter.kind, type(exc).__name__)
            return "I could not open it"
        if not letter.text:
            return (
                f"The {'chat with' if letter.kind == 'chat' else 'mail to'} {person.get('name') or letter.who} is open"
            )
        self.written = (letter, (time.monotonic() if now is None else now) + SEND_S)
        return f"For {person.get('name') or letter.who}: {letter.text}. Say: Jarvis, send it"

    def waiting(self, now: float | None = None) -> Letter | None:
        """What is written and not sent yet."""
        if self.written and (time.monotonic() if now is None else now) < self.written[1]:
            return self.written[0]
        self.written = None
        return None
