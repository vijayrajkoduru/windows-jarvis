"""The weather and the morning's news in one sentence.

The weather comes from open-meteo.com (no key) and only for a city the user
has said: "my city is Guntur", or "weather in Guntur". Only that name is sent.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus

log = logging.getLogger("jarvis")
WHERE = "https://geocoding-api.open-meteo.com/v1/search?count=1&name="
SKY = (
    "https://api.open-meteo.com/v1/forecast?current=temperature_2m,weather_code&forecast_days=1&timezone=auto"
    "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
)
TIMEOUT_S = 6.0
_CITY = re.compile(
    r"^(?:my\s+(?:city|town|place|village)(?:\s+name)?\s+is|i\s+(?:live|am|stay)\s+in|set\s+my\s+city\s+(?:to|as))\s+(?P<city>[\w .'-]{2,40})$",
    re.I,
)
_WEATHER = re.compile(
    r"^(?:(?:what(?:'s|\s+is)?|how(?:'s|\s+is)?|tell\s+me|show)\s+)?(?:the\s+|today'?s?\s+)*(?:weather|temperature|climate)(?:\s+(?:report|like|now|today|outside|is\s+it|how\s+is\s+it))*"
    r"(?:\s+(?:in|at|of)\s+(?P<city>[\w .'-]{2,40}?))?(?:\s+(?:now|today))?$"
    r"|^(?:will\s+it|is\s+it\s+going\s+to)\s+rain(?:\s+today)?$",
    re.IGNORECASE,
)
_MORNING = re.compile(
    r"^(?:good\s+morning|morning\s+(?:update|news|report)|(?:give\s+me\s+)?(?:my\s+|the\s+)?(?:daily|today'?s)\s+(?:update|report|news)|what(?:'s|\s+is)\s+(?:my\s+day|today)(?:\s+like)?)$",
    re.IGNORECASE,
)
_SKIES = (
    (0, "clear sky"), (3, "some clouds"), (48, "fog"), (57, "light drizzle"), (67, "rain"), (77, "snow"), (82, "rain showers"), (99, "thunderstorms"),
)  # fmt: skip


def fetch(address: str) -> dict:
    with urllib.request.urlopen(
        urllib.request.Request(address, headers={"User-Agent": "Mozilla/5.0"}), timeout=TIMEOUT_S
    ) as r:
        return json.loads(r.read().decode("utf-8"))


class Morning:
    def __init__(self, file: Path, fetch=fetch, now=datetime.now):
        self.file, self.fetch, self.now = file, fetch, now

    @property
    def city(self) -> str:
        try:
            return self.file.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def weather(self, city: str) -> str:
        """ "Guntur: 27 degrees, some clouds. Today 21 to 31, rain 10 percent"; "" without an answer."""
        try:
            place = (self.fetch(WHERE + quote_plus(city)).get("results") or [None])[0]
            if place is None:
                return f"I do not know the city {city}"
            sky = self.fetch(f"{SKY}&latitude={place['latitude']:.2f}&longitude={place['longitude']:.2f}")
            now, day = sky["current"], sky["daily"]
            looks = next(name for code, name in _SKIES if now["weather_code"] <= code)
            low, high = round(day["temperature_2m_min"][0]), round(day["temperature_2m_max"][0])
            rain = day["precipitation_probability_max"][0] or 0
            return f"{place['name']}: {round(now['temperature_2m'])} degrees, {looks}. Today {low} to {high}, chance of rain {rain} percent"
        except Exception as exc:
            log.info("no weather (%s)", type(exc).__name__)
            return ""

    def wants(self, text: str) -> str:
        """ "city", "weather", "morning" or ""."""
        text = text.strip().strip(" .,!?")
        for kind, rx in (("city", _CITY), ("weather", _WEATHER), ("morning", _MORNING)):
            if rx.match(text):
                return kind
        return ""

    def answer(self, text: str, battery: str = "", reminders: str = "") -> str:
        """What to say for a request `wants` knows."""
        text = text.strip().strip(" .,!?")
        if m := _CITY.match(text):
            self.file.write_text(m["city"].strip(), encoding="utf-8")
            return f"Your city is {m['city'].strip()}"
        if m := _WEATHER.match(text):
            city = (m["city"] or self.city).strip()
            return self.weather(city) or "I cannot read the weather now" if city else "Say: my city is, and its name"
        now = self.now()
        part = "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"
        said = [f"Good {part}. It is {now.hour % 12 or 12}:{now:%M %p}, {now:%A}, {now.day} {now:%B}", battery]
        said += [self.weather(self.city) if self.city else "", reminders]
        return ". ".join(s for s in said if s)
