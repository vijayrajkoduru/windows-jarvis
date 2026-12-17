"""JARVIS's answers aloud: English with Windows' own voice, Telugu with a
Telugu voice of the user's, because Windows has none.

telugu-voice.json next to the program names the Telugu one, a program that
reads a line of text and writes the path of a WAV file, again and again:

    {"run": ["C:/voices/python.exe", "C:/voices/speak.py"]}

Without it a Telugu answer is only shown on the sign.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
from datetime import datetime
from pathlib import Path

log = logging.getLogger("jarvis")
_TELUGU = re.compile(r"[\u0c00-\u0c7f]")
START_S = 60.0  # a voice needs this long at most to load and say its first sentence


def is_telugu(text: str) -> bool:
    return bool(_TELUGU.search(text))


class Telugu:
    def __init__(self, file: Path):
        self.process, self.lock = None, threading.Lock()
        try:
            self.run = [str(x) for x in json.loads(file.read_text(encoding="utf-8-sig"))["run"]]
        except FileNotFoundError:
            self.run = []
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("telugu-voice.json is not used (%s)", type(exc).__name__)
            self.run = []

    def warm(self) -> None:
        """Load it now, beside everything else: the first sentence takes long."""
        if self.run:
            threading.Thread(target=self.wave, args=("సరే",), daemon=True).start()

    def wave(self, text: str) -> str:
        """The path of `text` spoken, or ""."""
        if not self.run:
            return ""
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.process = subprocess.Popen(
                    self.run, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )  # fmt: skip
            process = self.process
            late = threading.Timer(START_S, process.kill)
            late.start()
            try:
                process.stdin.write(" ".join(text.split()) + "\n")
                process.stdin.flush()
                path = process.stdout.readline().strip()
            finally:
                late.cancel()
        return path if path and Path(path).is_file() else ""


def speak(text: str, telugu: Telugu) -> bool:
    """Say it, until it is said. False: there is no voice for it."""
    if is_telugu(text):
        path = telugu.wave(text)
        if not path:
            return False
        import winsound

        winsound.PlaySound(path, winsound.SND_FILENAME)
        return True
    import comtypes.client

    comtypes.CoInitialize()
    comtypes.client.CreateObject("SAPI.SpVoice").Speak(text)
    return True


_ONES = (
    "సున్నా ఒకటి రెండు మూడు నాలుగు ఐదు ఆరు ఏడు ఎనిమిది తొమ్మిది పది పదకొండు పన్నెండు పదమూడు పద్నాలుగు పదిహేను పదహారు పదిహేడు పద్దెనిమిది పందొమ్మిది"
).split()
_TENS = "_ _ ఇరవై ముప్పై నలభై యాభై అరవై డెబ్బై ఎనభై తొంభై".split()
_DAYS = "సోమవారం మంగళవారం బుధవారం గురువారం శుక్రవారం శనివారం ఆదివారం".split()
_MONTHS = "జనవరి ఫిబ్రవరి మార్చి ఏప్రిల్ మే జూన్ జూలై ఆగస్టు సెప్టెంబర్ అక్టోబర్ నవంబర్ డిసెంబర్".split()


def number(n: int) -> str:
    """0 to 100 in Telugu words: a voice reads digits badly."""
    if n >= 100:
        return "వంద"
    return _ONES[n] if n < 20 else _TENS[n // 10] + (f" {_ONES[n % 10]}" if n % 10 else "")


def clock(at: datetime) -> str:
    part = (
        "ఉదయం" if 4 <= at.hour < 12 else "మధ్యాహ్నం" if 12 <= at.hour < 16 else "సాయంత్రం" if 16 <= at.hour < 19 else "రాత్రి"
    )
    hour = f"{part} {number(at.hour % 12 or 12)} గంటల"
    return f"{hour} {number(at.minute)} నిమిషాలు" if at.minute else f"{hour}ు"


def time_(now: datetime) -> str:
    return f"ఇప్పుడు సమయం {clock(now)}"


def date(now: datetime) -> str:
    return f"ఈ రోజు {_DAYS[now.weekday()]}, {_MONTHS[now.month - 1]} {number(now.day)}"


def battery(percent: int, charging: bool) -> str:
    return f"బ్యాటరీ {number(percent)} శాతం ఉంది" + (", ఛార్జ్ అవుతోంది" if charging else "")


def noted(due, now: datetime) -> str:
    """A reminder that was just noted."""
    if due.kind == "timer":
        seconds = round((due.at - now).total_seconds())
        minutes = max(1, round(seconds / 60))
        return f"{number(min(minutes, 100))} {'నిమిషం' if minutes == 1 else 'నిమిషాల'} టైమర్ పెట్టాను"
    days = (due.at.date() - now.date()).days
    day = "" if days == 0 else "రేపు " if days == 1 else f"{_DAYS[due.at.weekday()]} "
    when = f"{day}{clock(due.at)}"
    when = f"{when.removesuffix('లు')}లకు"
    return f"{when} అలారం పెట్టాను" if due.kind == "alarm" else f"సరే, {when} గుర్తు చేస్తాను"


def reminder(what: str) -> str:
    return f"గుర్తు చేస్తున్నాను: {what}"
