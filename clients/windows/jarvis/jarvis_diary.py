"""Reminders, timers, alarms, notes and small sums, without a model and on this
PC only: "remind me at 6 PM to call Anna", "set a timer for 10 minutes", "wake
me up at 6:30", "note down buy onions", "what is 20 percent of 1500".

Reminders are kept in a file, so a restart or a power cut loses none; one that
came due while the PC was off is told as soon as it is on again.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timedelta
from decimal import Decimal, DivisionByZero, InvalidOperation
from pathlib import Path
from typing import NamedTuple

log = logging.getLogger("jarvis")
_WORDS = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen"
    " eighteen nineteen twenty"
).split()
_NUMBER = {w: i for i, w in enumerate(_WORDS)} | {"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "a": 1, "an": 1}
_N = rf"(?:\d+|{'|'.join(sorted(_NUMBER, key=len, reverse=True))})"
_UNIT = {"s": 1, "m": 60, "h": 3600}
_LONG = re.compile(
    rf"\b(?:(?:in|after|for)\s+)?(?:(?P<half>half\s+an?\s+hour|half\s+hour)|(?P<n>{_N})(?P<mid>\s+and\s+(?:a\s+)?half)?[\s-]*(?P<u>s|m|h)(?:ec|in|ou|r)\w*"
    rf"(?:\s+and\s+(?:(?P<and_half>a\s+half)|(?P<n2>{_N})\s*(?P<u2>s|m)(?:ec|in)\w*))?(?P<after>\s+and\s+a\s+half)?)"
    r"(?:\s+(?:from\s+now|later|time))?\b",
    re.IGNORECASE,
)
_HOUR = "|".join(_WORDS[1:13])
_AT = re.compile(
    rf"\b(?P<at>at|by|for|around)?\s*\b(?P<h>\d{{1,2}}|{_HOUR})(?:\s*[:.]\s*(?P<m>\d{{2}})|\s+(?P<m2>[0-5]\d|thirty|fifteen))?"
    r"\s*(?P<ap>a\.?\s?m\b\.?|p\.?\s?m\b\.?|o'?\s?clock)?(?!\s*(?:%|percent|minutes?|hours?))",
    re.IGNORECASE,
)
_NOON = re.compile(r"\b(?:at\s+)?(?P<noon>noon|midnight|mid\s*night)\b", re.IGNORECASE)
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY = re.compile(
    rf"\b(?:(?P<every>every\s*day|daily|every)\b\s*)?(?:(?:on|this|next)\s+)?(?P<day>today|tomorrow|tonight|{'|'.join(_DAYS)})?"
    r"(?:\s*\b(?:(?:in|at)\s+)?(?:the\s+)?(?P<part>morning|afternoon|evening|night)\b)?",
    re.IGNORECASE,
)
_ASK = re.compile(
    r"^(?:please\s+|can you\s+|could you\s+)*(?:(?P<reminder>remind\s+(?:me|us)|(?:set|add|create|make|keep|put)\s+(?:a\s+|me\s+a\s+)?reminder)"
    r"|(?P<alarm>wake\s+me(?:\s+up)?|(?:set|put|keep)\s+(?:an?\s+|the\s+)?alarm|alarm)"
    r"|(?P<timer>(?:set|start|put|keep)\s+(?:an?\s+|the\s+)?timer|timer|(?:set|start)\s+(?:an?\s+)?(?=[\w-]+[\s-]+(?:minute|second|hour)s?\s+timer)))\b",
    re.IGNORECASE,
)
_SHORT_TIMER = re.compile(r"^(?:(?:an?\s+)?[\w-]+|half\s+an)[\s-]+(?:minutes?|seconds?|hours?)\s+timer$", re.IGNORECASE)
_LIST = re.compile(
    r"^(?:(?:what|which|tell|show|read|list|are|do|i|have|me|there|any|all)\s+)*(?:are\s+)?(?:my\s+|the\s+|any\s+)?(?:reminders?|alarms?|timers?)(?:\s+(?:do\s+)?i\s+have|\s+today)?$",
    re.IGNORECASE,
)
_CANCEL = re.compile(
    r"^(?:cancel|delete|remove|stop|clear|forget)\s+(?P<all>all\s+)?(?:of\s+)?(?:the\s+|my\s+|that\s+)*(?P<which>.{0,40}?)\s*(?P<kind>reminder|alarm|timer)(?P<many>s)?(?:\s+(?:to|for|about|at)\s+(?P<what>.+))?$",
    re.IGNORECASE,
)
_EDGES = re.compile(
    r"^(?:to|that|about|for|of|and|me|please|called|saying|,|\.|\s)+\b|[\s,.]+(?:at|on|in|to|and)?$", re.I
)
_NOTE = re.compile(
    r"^(?:please\s+)?(?:note\s+down|take\s+(?:a\s+)?note|make\s+(?:a\s+)?note|note|write\s+(?:a\s+)?note|add\s+(?:a\s+)?note|remember)(?:\s+(?:that|of|to|saying))?[\s,:]+(?P<what>.{3,300})$",
    re.IGNORECASE,
)
_NOTES = re.compile(
    r"^(?:(?:read|show|tell|open|what\s+are|what\s+is\s+in)\s+)(?:me\s+)?(?:my\s+|the\s+)?notes?$", re.I
)
_NO_NOTES = re.compile(r"^(?:clear|delete|remove|erase)\s+(?:all\s+)?(?:my\s+|the\s+)?notes$", re.IGNORECASE)

# Telugu: the recogniser writes numbers as words.
_TE_ONE = "ఒక ఒకటి రెండు మూడు నాలుగు ఐదు ఆరు ఏడు ఎనిమిది తొమ్మిది పది పదకొండు పన్నెండు".split()
_TE_NUMBER = {w: max(1, i) for i, w in enumerate(_TE_ONE)} | {
    "అయిదు": 5, "పదిహేను": 15, "పదహైదు": 15, "ఇరవై": 20, "పాతిక": 25, "ముప్పై": 30, "ముప్పయి": 30, "నలభై": 40, "నలభయి": 40,
    "యాభై": 50, "అరవై": 60,
}  # fmt: skip
_TE_N = "|".join(sorted(_TE_NUMBER, key=len, reverse=True))
_TE_LATER = r"(?:్లో|లో|ల్లో|\s*తర్వాత|\s*తరువాత|\s*తరవాత|\s*ఆగి|కి|కు)"
_TE_LONG = re.compile(
    rf"(?P<half>అర\s*గంట|అరగంట)\s*{_TE_LATER}?|(?:(?P<n>{_TE_N}|\d+)\s*(?P<min>నిమిష(?:ం|ా?ల?))|(?:(?P<nh>{_TE_N}|\d+)\s*)?(?P<hour>గంటల?))"
    rf"\s*{_TE_LATER}"
)
# A timer: "పది నిమిషాల టైమర్", without "in" or "after".
_TE_SPAN = re.compile(
    rf"\s*(?:ఒక\s+(?=.*\S\s+(?:నిమి|గం)))?(?:(?P<half>అర\s*గంట|అరగంట)|(?P<n>{_TE_N}|\d+)\s*(?P<min>నిమిష(?:ం|ా?ల?))|(?:(?P<nh>{_TE_N}|\d+)\s*)?(?P<hour>గంటల?))\s*"
)
_TE_AT = re.compile(
    rf"(?:(?P<h>{_TE_N}|\d{{1,2}})|(?P<hh>(?:{'|'.join(w.rstrip('ుి') for w in _TE_ONE if len(w) > 2)})[ుి]?న్నర))\s*(?:గంటల?)?"
    rf"(?:\s*(?P<m>{_TE_N}|\d{{1,2}})\s*నిమిషాల?)?(?:కి|కు|కల్లా)"
)
_TE_PART = re.compile(r"(?P<am>పొద్దున్?న?|పొద్దునే|ఉదయం|తెల్లవారి)|(?P<pm>సాయంత్రం|సాయంకాలం|మధ్యాహ్నం|రాత్రి)(?:కి)?")
_TE_TOMORROW = re.compile(r"(?:^|\s)రేపు(?=\s|$)")
_TE_ASK = re.compile(
    r"(?P<reminder>గుర్తు\s*(?:చ\S{1,5}|పెట్టు)|ర[ిీ]మ[ైా]ండ\S{0,3}(?:\s*(?:చ\S{1,5}|పెట్టు|సెట్\s*చ\S{1,5}))?)"
    r"|(?P<alarm>(?:నిద్ర\s*)?లేపు|అలారం?(?:మ్)?(?:\s*(?:పెట్టు|సెట్\s*చ\S{1,5}))?)|(?P<timer>టైమ(?:్మ)?ర[్ు]*(?:\s*(?:పెట్టు|సెట్\s*చ\S{1,5}))?)"
)
_TE_EDGES = re.compile(r"^(?:నాకు|నన్ను|ఒక|ప్లీజ్|అని)\s+|\s*(?:\s(?:అని|నాకు|నన్ను|ఒక))$")


class Due(NamedTuple):
    at: datetime
    what: str  # "" for a plain timer or alarm
    kind: str = "reminder"  # reminder, alarm, timer
    daily: bool = False


def _number(word: str | None) -> int:
    return 0 if not word else int(word) if word.isdigit() else _NUMBER.get(word.lower(), 0) or _TE_NUMBER.get(word, 0)


def _clock(now: datetime, hour: int, minute: int, part: str, days: int | None) -> datetime | None:
    """The next such time. Without AM or PM: the part of the day that was
    said, or whichever comes first."""
    if hour > 23 or minute > 59:
        return None
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if hour > 12 or hour == 0:
        hours = [hour]
    elif part == "am":
        hours = [hour % 12]
    elif part == "pm":
        hours = [hour % 12 + 12]
    elif part == "night":  # 9 at night is 21, 2 at night is 2
        hours = [hour % 12 if hour == 12 or hour < 5 else hour + 12]
    elif days:
        hours = [hour if 6 <= hour < 12 else hour % 12 + 12]
    else:
        hours = [hour % 12, hour % 12 + 12]
    found = [
        midnight + timedelta(days=d, hours=h, minutes=minute) for d in ((days,) if days else (0, 1)) for h in hours
    ]
    if part == "night" and hours[0] < 5 and not days:
        found.append(midnight + timedelta(days=1, hours=hours[0], minutes=minute))
    return min((t for t in found if t > now), default=None)


def _english(text: str, now: datetime) -> tuple[datetime, str, bool] | None:
    """(when, the rest of the words, every day?)."""
    m = _LONG.search(text)
    if m and (m["half"] or _number(m["n"])):
        seconds = 1800 if m["half"] else _number(m["n"]) * _UNIT[m["u"].lower()]
        if m["mid"] or m["and_half"] or m["after"]:
            seconds += _UNIT[m["u"].lower()] // 2
        elif m["n2"]:
            seconds += _number(m["n2"]) * _UNIT[m["u2"].lower()]
        return now + timedelta(seconds=seconds), f"{text[: m.start()]} {text[m.end() :]}", False
    days, part, daily = None, "", False
    for m in _DAY.finditer(text):
        if not m[0].strip():
            continue
        if not (m["day"] or m["part"]) and (m["every"] or "").lower() == "every":
            continue
        daily = daily or bool(m["every"])
        day, said = (m["day"] or "").lower(), (m["part"] or "").lower()
        if day == "tomorrow":
            days = 1
        elif day in _DAYS:
            days = (_DAYS.index(day) - now.weekday()) % 7 or 7
        part = part or {"morning": "am", "afternoon": "pm", "evening": "pm", "night": "night"}.get(said, "")
        part = part or ("night" if day == "tonight" else "")
        text = text.replace(m[0].strip(), " ", 1)
    if m := _NOON.search(text):
        hour, minute, part = (12, 0, "pm") if m["noon"].lower() == "noon" else (0, 0, "")
        days = days or (1 if hour == 0 else None)
    else:
        m = next((m for m in _AT.finditer(text) if m["at"] or m["ap"] or m["m"]), None)
        if not m:
            return None
        hour, minute = _number(m["h"]), _number(m["m"] or m["m2"])
        if m["ap"] and m["ap"][0] in "aApP":
            part = "am" if m["ap"][0] in "aA" else "pm"
    at = _clock(now, hour, minute, part, days)
    return (at, f"{text[: m.start()]} {text[m.end() :]}", daily) if at else None


def _telugu(text: str, now: datetime) -> tuple[datetime, str, bool] | None:
    if m := _TE_LONG.search(text) or _TE_SPAN.fullmatch(text):
        # "ఆరు గంటలకు" is six o'clock, "ఆరు గంటల తర్వాత" in six hours.
        if not (m["hour"] and re.search(r"(?:కి|కు)$", m[0])):
            seconds = 1800 if m["half"] else _number(m["n"]) * 60 if m["min"] else max(1, _number(m["nh"])) * 3600
            return now + timedelta(seconds=seconds), f"{text[: m.start()]} {text[m.end() :]}", False
    days, part = None, ""
    if m := _TE_TOMORROW.search(text):
        days, text = 1, f"{text[: m.start()]} {text[m.end() :]}"
    if m := _TE_PART.search(text):
        part = "am" if m["am"] else "night" if m[0].startswith("రాత్రి") else "pm"
        text = f"{text[: m.start()]} {text[m.end() :]}"
    m = _TE_AT.search(text)
    if not m:
        return None
    if m["hh"]:  # ఆరున్నర: half past six
        hour, minute = (
            next((n for w, n in _TE_NUMBER.items() if len(w) > 2 and m["hh"].startswith(w.rstrip("ుి"))), 0),
            30,
        )
    else:
        hour, minute = _number(m["h"]), _number(m["m"])
    at = _clock(now, hour, minute, part, days)
    return (at, f"{text[: m.start()]} {text[m.end() :]}", False) if at and hour else None


def parse(text: str, now: datetime) -> Due | str | None:
    """What to remind of and when; "when" when no time was said; None: not such a request."""
    text = " ".join(text.strip().strip(" .,!?").split())
    if m := _TE_ASK.search(text):
        kind, rest, when, edges = m.lastgroup, f"{text[: m.start()]} {text[m.end() :]}", _telugu, _TE_EDGES
    elif m := _ASK.match(text):
        kind, rest, when, edges = m.lastgroup, text[m.end() :], _english, _EDGES
    elif _SHORT_TIMER.match(text):
        kind, rest, when, edges = "timer", text[: -len("timer")], _english, _EDGES
    else:
        return None
    if kind == "alarm" and not re.search(
        r"\d\s*[ap]\.?\s?m|noon|morning|evening|night|ఉదయం|పొద్దు|తెల్లవారి|రాత్రి|సాయంత్రం|మధ్యాహ్నం|minute|hour|నిమిష|గంట\S*\s*త",
        rest,
        re.I,
    ):
        rest += " in the morning" if edges is _EDGES else " ఉదయం"  # "wake me up at 6"
    found = when(rest, now)
    if found is None:
        return "when"
    at, what, daily = found
    what = re.sub(r"\btimer\b", " ", what, flags=re.IGNORECASE) if kind == "timer" else what
    what = " ".join(what.split())
    while (cut := edges.sub("", what).strip()) != what:
        what = cut
    what = re.sub(r"మని$", "ాలి", re.sub(r"ాలని$", "ాలి", what))  # "that I do it": to do it
    return Due(at, what, kind, daily)


def spoken_time(at: datetime, now: datetime) -> str:
    """ "6:30 PM", "tomorrow at 9:00 AM", "Monday at 9:00 AM"."""
    clock = f"{at.hour % 12 or 12}:{at:%M %p}"
    days = (at.date() - now.date()).days
    return clock if days == 0 else f"tomorrow at {clock}" if days == 1 else f"{at:%A} at {clock}"


def confirm(due: Due, now: datetime) -> str:
    """What JARVIS says when it has noted it."""
    if due.kind == "timer":
        seconds = round((due.at - now).total_seconds())
        long = [(seconds // 3600, "hour"), (seconds % 3600 // 60, "minute"), (seconds % 60, "second")]
        return "Timer: " + " ".join(f"{n} {unit}{'s' if n > 1 else ''}" for n, unit in long if n)
    when = ("every day at " if due.daily else "") + (
        spoken_time(due.at, due.at) if due.daily else spoken_time(due.at, now)
    )
    when = f"at {when}" if when[0].isdigit() else when
    return (
        f"Alarm {when}" if due.kind == "alarm" else f"I will remind you {when}" + (f": {due.what}" if due.what else "")
    )


class Diary:
    def __init__(self, file: Path, tell=lambda due, late: None, now=datetime.now):
        self.file, self.tell, self.now = file, tell, now
        self.change = threading.Condition()
        self.due: list[Due] = []
        try:
            for x in json.loads(file.read_text(encoding="utf-8")):
                self.due.append(Due(datetime.fromisoformat(x["at"]), x["what"], x["kind"], x["daily"]))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("the reminders could not be read (%s)", type(exc).__name__)

    def _write(self) -> None:
        self.due.sort()
        new = self.file.with_suffix(".new")  # whole, or not at all: the power may go
        try:
            kept = [{**d._asdict(), "at": d.at.isoformat()} for d in self.due]
            new.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
            new.replace(self.file)
        except OSError as exc:
            log.warning("the reminders could not be written (%s)", type(exc).__name__)

    def add(self, due: Due) -> None:
        with self.change:
            self.due.append(due)
            self._write()
            self.change.notify()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            with self.change:
                left = (self.due[0].at - self.now()).total_seconds() if self.due else 3600.0
                if left > 0:
                    # The PC may sleep meanwhile: look at the clock again soon.
                    self.change.wait(min(left, 20.0))
                    continue
            self.ring()

    def ring(self) -> None:
        """Tell what is due, and note the next day's."""
        with self.change:
            now = self.now()
            ready = [d for d in self.due if d.at <= now]
            self.due = [d for d in self.due if d.at > now]
            for d in ready:
                if d.daily:
                    days = (now.date() - d.at.date()).days + (d.at.time() <= now.time())
                    self.due.append(d._replace(at=d.at + timedelta(days=max(1, days))))
            self._write()
        for d in ready:
            self.tell(d, (now - d.at).total_seconds() > 90)

    def answer(self, text: str) -> str | None:
        """What is noted, or the end of it, as a sentence; None: not asked."""
        text = text.strip().strip(" .,!?")
        now = self.now()
        if _LIST.match(text):
            if not self.due:
                return "You have no reminders"
            each = [f"{d.what or d.kind}, {spoken_time(d.at, now)}" for d in self.due[:5]]
            return f"You have {len(self.due)}: {'; '.join(each)}"
        m = _CANCEL.match(text)
        if not m:
            return None
        about = f"{m['which']} {m['what'] or ''}".lower().split()
        kind = m["kind"].lower()

        def meant(d: Due) -> bool:
            words = f"{d.what} {spoken_time(d.at, now)}".lower()
            return (d.kind == kind or bool(m["all"]) and kind == "reminder") and all(w in words for w in about)

        with self.change:
            gone = [d for d in self.due if meant(d)]
            if not (m["all"] or m["many"]):
                gone = gone[:1]  # the next one
            self.due = [d for d in self.due if d not in gone]
            self._write()
        return f"Cancelled: {'; '.join(d.what or d.kind for d in gone)}" if gone else f"You have no such {kind}"


class Notes:
    def __init__(self, file: Path, now=datetime.now):
        self.file, self.now = file, now

    def answer(self, text: str) -> str | None:
        text = text.strip().strip(" .,!?")
        if _NOTES.match(text):
            try:
                lines = [x.split("  ", 1)[-1] for x in self.file.read_text(encoding="utf-8").splitlines() if x.strip()]
            except OSError:
                lines = []
            return f"Your notes: {'; '.join(lines[-8:])}" if lines else "You have no notes"
        if _NO_NOTES.match(text):
            if self.file.exists():  # kept beside it, in case it was misheard
                self.file.replace(self.file.with_suffix(".old.txt"))
            return "Your notes are cleared"
        m = _NOTE.match(text)
        if not m:
            return None
        with self.file.open("a", encoding="utf-8") as f:
            f.write(f"{self.now():%Y-%m-%d %I:%M %p}  {m['what'].strip()}\n")
        return f"Noted: {m['what'].strip()}"


_SUM = re.compile(
    r"^(?:(?:what(?:'s|\s+is)?|how\s+much\s+is|calculate|tell\s+me|compute)\s+)?(?P<sum>[\d.,]+(?:\s*(?:%|percent))?(?:\s*(?:plus|and|minus|times|multiplied\s+by|into|divided\s+by|over|percent\s+of|percentage\s+of|of|[-+*x×/÷])\s*[\d.,]+(?:\s*(?:%|percent))?)+)(?:\s+equals?)?$",
    re.IGNORECASE,
)
_SIGN = {
    "plus": "+", "and": "+", "+": "+", "minus": "-", "-": "-", "times": "*", "into": "*", "x": "*", "×": "*", "*": "*", "of": "*",
    "over": "/", "/": "/", "÷": "/",
}  # fmt: skip


def sums(text: str) -> str | None:
    """ "what is 25 times 40" -> "25 times 40 is 1,000"."""
    text = " ".join(text.strip().strip(" .,!?").split())
    m = _SUM.match(text)
    if not m:
        return None
    sum_ = re.sub(r"multiplied\s+by", "times", re.sub(r"divided\s+by", "over", m["sum"], flags=re.I), flags=re.I)
    sum_ = re.sub(r"percentage", "percent", sum_, flags=re.IGNORECASE)
    tokens = re.findall(r"[\d.,]*\d|[^\W\d]+|[-+*×/÷%]", sum_)
    values: list[Decimal] = []
    signs: list[str] = []
    try:
        for token in tokens:
            if token[0].isdigit() or token[0] in ".,":
                values.append(Decimal(token.replace(",", "")))
            elif token.lower() in ("%", "percent"):
                values[-1] /= 100
            else:
                signs.append(_SIGN[token.lower()])
        for both in ("*/", "+-"):
            i = 0
            while i < len(signs):
                if signs[i] in both:
                    a, b, sign = values[i], values.pop(i + 1), signs.pop(i)
                    values[i] = a * b if sign == "*" else a / b if sign == "/" else a + b if sign == "+" else a - b
                else:
                    i += 1
    except (DivisionByZero, InvalidOperation):
        return "That sum has no answer"
    except (KeyError, IndexError):
        return None
    result = f"{round(values[0], 2):,f}"
    result = result.rstrip("0").rstrip(".") if "." in result else result
    return f"{m['sum'].strip()} is {result}"
