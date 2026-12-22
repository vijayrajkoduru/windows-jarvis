"""The user's Android phone by voice: "Jarvis, call Ravi", "open WhatsApp on my
phone", "phone battery", "take a photo on my phone", "hang up".

Through Android's own USB debugging (`adb`, from the Android SDK on this PC):
the phone is plugged in once with "USB debugging" on and "Allow" tapped, and
from then on these requests are done on it at once. "Jarvis, connect my phone
without the cable" keeps it reachable over the home Wi-Fi until the phone
restarts. An Android emulator on this PC is never touched. A request names the
phone ("on my phone"), except a call, which can only be the phone's.

Numbers come from `people.json` (jarvis_people.py) or are said. A call is made
at once and said aloud first; "hang up" ends it. An SMS is written, not sent.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import jarvis_people

log = logging.getLogger("jarvis")
WAIT_S = 8.0  # one adb command
PORT = 5555
_MY = r"(?:my\s+|the\s+)?(?:phone|mobile|android)"
_ON = rf"\s+(?:on|in|of|to|from)\s+{_MY}"
_WHO = r"(?P<who>[\w .'+-]{2,40}?)"
_SAY = r"(?:\s*[,:]\s*|\s+(?:saying|that\s+says|that)\s+)"
# (what, what is said): whole sentences.
_ASKED = [
    (what, re.compile(rf"^(?:{rx})$", re.IGNORECASE | re.DOTALL))
    for what, rx in (
        ("sms", rf"(?:send\s+)?(?:an?\s+)?sms\s+(?:to\s+)?{_WHO}{_SAY}(?P<text>.+)"),
        ("end", rf"(?:hang\s+up|(?:end|cut|drop|disconnect)\s+(?:the\s+|this\s+)?call)(?:{_ON})?"),
        ("answer", rf"(?:answer|pick\s+up|accept)\s+(?:the\s+|my\s+)?(?:call|phone)(?:{_ON})?"),
        ("call", rf"(?:(?:make\s+a\s+)?(?:phone\s+)?call\s+(?:to\s+)?|dial\s+){_WHO}(?:{_ON}|\s+from\s+{_MY})?"),
        ("battery", rf"(?:what(?:'s|\s+is)\s+)?{_MY}(?:'s)?\s+battery(?:\s+(?:level|percentage))?|(?:what(?:'s|\s+is)\s+)?(?:the\s+)?battery(?:\s+level)?{_ON}|how\s+much\s+(?:battery|charge)\s+(?:is\s+left\s+|does\s+)?(?:on|in)?\s*{_MY}(?:\s+have)?"),
        ("photo", rf"(?:take|click|shoot)\s+(?:a\s+|one\s+)?(?:photo|picture|pic|selfie){_ON}"),
        ("shot", rf"(?:take\s+)?(?:a\s+)?screen\s?shot\s+(?:of|on)\s+{_MY}"),
        ("up", rf"{_MY}\s+volume\s+up|(?:turn\s+)?(?:the\s+)?volume\s+up{_ON}|(?:turn\s+up|increase|raise)\s+(?:the\s+)?volume{_ON}"),
        ("down", rf"{_MY}\s+volume\s+down|(?:turn\s+)?(?:the\s+)?volume\s+down{_ON}|(?:turn\s+down|decrease|reduce|lower)\s+(?:the\s+)?volume{_ON}"),
        ("mute", rf"(?:mute|silence)\s+{_MY}"),
        ("lock", rf"lock\s+{_MY}|turn\s+off\s+{_MY}(?:'s)?\s+screen"),
        ("wake", rf"(?:wake(?:\s+up)?|turn\s+on)\s+{_MY}(?:(?:'s)?\s+screen)?"),
        ("pause", rf"(?:pause|stop)\s+(?:the\s+)?(?:music|song|video|audio){_ON}"),
        ("play", rf"(?:play|resume|continue)\s+(?:the\s+)?(?:music|song|video|audio){_ON}"),
        ("next", rf"(?:play\s+)?(?:the\s+)?next\s+(?:song|track|video){_ON}"),
        ("before", rf"(?:play\s+)?(?:the\s+)?(?:previous|last)\s+(?:song|track|video){_ON}"),
        ("home", rf"(?:go\s+)?(?:to\s+)?(?:the\s+)?home(?:\s+screen)?{_ON}"),
        ("back", rf"(?:go\s+)?back{_ON}"),
        ("wifi", rf"connect\s+(?:to\s+)?{_MY}\s+(?:without\s+(?:the\s+|a\s+)?(?:cable|wire)|over\s+(?:the\s+)?wi-?fi|wireless(?:ly)?)"),
        ("status", rf"is\s+{_MY}\s+connected|{_MY}\s+status|connect\s+(?:to\s+)?{_MY}|find\s+{_MY}"),
        ("type", rf"(?:type|write)\s+(?P<text>.+?){_ON}"),
        ("open", rf"(?:open|start|launch)\s+(?:the\s+)?(?P<app>[\w .'&+-]{{2,40}}?)(?:\s+app)?{_ON}"),
    )
]  # fmt: skip
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|now\s+|just\s+)+|\s+please$", re.IGNORECASE)
_NOT_PEOPLE = re.compile(r"^(?:it|this|that|me|him|her|them|us|you|a|an|the)\b", re.IGNORECASE)
KEYS = {
    "end": 6, "answer": 5, "up": 24, "down": 25, "mute": 164, "lock": 223, "wake": 224, "pause": 127, "play": 126,
    "next": 87, "before": 88, "home": 3, "back": 4,
}  # fmt: skip
DONE = {
    "end": "The call is ended", "answer": "Answered", "up": "Phone volume up", "down": "Phone volume down",
    "mute": "The phone is muted", "lock": "The phone is locked", "wake": "The phone's screen is on",
    "pause": "Paused on the phone", "play": "Playing on the phone", "next": "Next one, on the phone",
    "before": "The one before, on the phone", "home": "Home, on the phone", "back": "Back, on the phone",
}  # fmt: skip
# What an app is called, and how Android starts it: its package, or an intent.
APPS = {
    "camera": "-a android.media.action.STILL_IMAGE_CAMERA", "settings": "-a android.settings.SETTINGS",
    "whatsapp": "com.whatsapp", "youtube": "com.google.android.youtube", "chrome": "com.android.chrome",
    "maps": "com.google.android.apps.maps", "google maps": "com.google.android.apps.maps",
    "photos": "com.google.android.apps.photos", "gallery": "com.google.android.apps.photos",
    "gmail": "com.google.android.gm", "play store": "com.android.vending", "instagram": "com.instagram.android",
    "telegram": "org.telegram.messenger", "spotify": "com.spotify.music", "phone pe": "com.phonepe.app",
    "phonepe": "com.phonepe.app", "google pay": "com.google.android.apps.nbu.paisa.user",
    "calculator": "com.google.android.calculator", "clock": "com.google.android.deskclock",
}  # fmt: skip
NOT_HERE = "Your phone is not connected. Plug it in with the cable and tap Allow for USB debugging"


@dataclass(frozen=True)
class Ask:
    what: str
    who: str = ""
    text: str = ""
    app: str = ""


def asked(text: str) -> Ask | None:
    """What is asked of the phone; None: not about it."""
    text = " ".join(_POLITE.sub("", text.strip()).strip(" .!?").split())
    for what, rx in _ASKED:
        if m := rx.match(text):
            found = {k: (v or "").strip() for k, v in m.groupdict().items()}
            if what == "call" and _NOT_PEOPLE.match(found["who"]):
                return None  # "call it a day"
            return Ask(what, found.get("who", ""), found.get("text", ""), found.get("app", ""))
    return None


def adb() -> str | None:
    """The program that talks to the phone, where the Android SDK puts it."""
    named = os.environ.get("JARVIS_ADB")
    sdk = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Android/Sdk/platform-tools/adb.exe"
    return named or (str(sdk) if sdk.is_file() else shutil.which("adb"))


def run(args: list[str], timeout: float = WAIT_S) -> str:
    """One adb command, without a window; what it printed. Raises OSError."""
    program = adb()
    if not program:
        raise FileNotFoundError("adb")
    try:
        done = subprocess.run(  # 0x08000000: no window
            [program, *args], capture_output=True, text=True, timeout=timeout, creationflags=0x08000000, check=False
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError("adb") from None
    return done.stdout + done.stderr


def quoted(text: str) -> str:
    """One word for the phone's shell, whatever is in it."""
    return "'" + text.replace("'", "'\\''") + "'"


class Phone:
    def __init__(self, path: Path):
        self.path = path  # where its Wi-Fi address is remembered

    def remembered(self) -> str:
        try:
            address = str(json.loads(self.path.read_text(encoding="utf-8")).get("address") or "")
        except (OSError, ValueError, AttributeError):
            return ""
        return address if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", address) else ""

    def serial(self) -> str | None:
        """The phone that is connected and allowed; never an emulator."""
        for again in (False, True):
            for line in run(["devices"]).splitlines():
                name, _, state = line.partition("\t")
                if state.strip() == "device" and not name.startswith("emulator-"):
                    return name.strip()
            address = self.remembered()
            if again or not address:
                return None
            run(["connect", f"{address}:{PORT}"], timeout=4.0)
        return None

    def shell(self, serial: str, command: str, timeout: float = WAIT_S) -> str:
        return run(["-s", serial, "shell", command], timeout)

    def number(self, who: str, people) -> str:
        """Digits with the country's code, from what was said or from people.json."""
        said = jarvis_people.phone(who)
        if said:
            return said
        person = people.find(who) if people else None
        return str(person.get("phone") or "") if person else ""

    def package(self, serial: str, app: str) -> str:
        """How Android starts the app called `app`; "": no such app, or several."""
        name = " ".join(app.lower().split())
        if name in APPS:
            return APPS[name]
        word = re.sub(r"[^a-z0-9]", "", name)
        if len(word) < 3:
            return ""
        listed = self.shell(serial, "pm list packages")
        found = [line[8:].strip() for line in listed.splitlines() if line.startswith("package:")]
        near = [p for p in found if word in re.sub(r"[^a-z0-9]", "", p.lower())]
        return near[0] if len(near) == 1 else ""

    def do(self, ask: Ask, people=None, wait=time.sleep) -> str:
        """Does it on the phone; one sentence about it. Never raises."""
        try:
            serial = self.serial()
            if not serial:
                return NOT_HERE
            return self._do(ask, serial, people, wait)
        except FileNotFoundError:
            return "The Android tools are not on this PC, so I cannot reach the phone"
        except (OSError, TimeoutError) as exc:
            log.info("the phone did not answer (%s)", type(exc).__name__)
            return "The phone did not answer"

    def _do(self, ask: Ask, serial: str, people, wait) -> str:
        what = ask.what
        if what in KEYS:
            self.shell(serial, f"input keyevent {KEYS[what]}")
            return DONE[what]
        if what in ("call", "sms"):
            number = self.number(ask.who, people)
            if not number:
                return f"I have no number for {ask.who}. Say: {ask.who}'s number is, and the number"
            if what == "call":
                self.shell(serial, f"am start -a android.intent.action.CALL -d tel:+{number}")
                return f"Calling {ask.who}"
            body = quoted(ask.text)
            self.shell(serial, f"am start -a android.intent.action.SENDTO -d sms:+{number} --es sms_body {body}")
            return f"The SMS for {ask.who} is written on the phone. Tap send there"
        if what == "battery":
            m = re.search(r"level:\s*(\d+)", self.shell(serial, "dumpsys battery"))
            return f"The phone's battery is at {m[1]} percent" if m else "The phone does not say its battery level"
        if what == "photo":
            self.shell(serial, "input keyevent 224")
            self.shell(serial, "am start -a android.media.action.STILL_IMAGE_CAMERA")
            wait(2.0)
            self.shell(serial, "input keyevent 27")
            return "Photo taken, if the phone was unlocked"
        if what == "shot":
            name = f"/sdcard/Pictures/jarvis-{time.strftime('%Y%m%d-%H%M%S')}.png"
            self.shell(serial, f"screencap -p {name}")
            return "The phone's screenshot is in its Pictures folder"
        if what == "type":
            self.shell(serial, f"input text {quoted(ask.text.replace(' ', '%s'))}")
            return "Typed on the phone"
        if what == "open":
            package = self.package(serial, ask.app)
            if not package:
                return f"I do not find {ask.app} on the phone"
            start = f"am start {package}" if package.startswith("-a ") else f"monkey -p {package} 1"
            self.shell(serial, start)
            return f"{ask.app} is open on the phone"
        if what == "wifi":
            if ":" in serial:
                return "The phone is connected without the cable already"
            m = re.search(r"inet (\d{1,3}(?:\.\d{1,3}){3})/", self.shell(serial, "ip -f inet addr show wlan0"))
            if not m:
                return "The phone is not on Wi-Fi, so it needs the cable"
            run(["-s", serial, "tcpip", str(PORT)])
            self.path.write_text(json.dumps({"address": m[1]}), encoding="utf-8")
            return "Done. Until the phone restarts it is reachable without the cable, on this Wi-Fi"
        return "Your phone is connected" + (" without the cable" if ":" in serial else " by cable")
