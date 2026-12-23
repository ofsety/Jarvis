"""Weather from Open-Meteo: free, no key, no account.

Geocoding: geocoding-api.open-meteo.com; forecast: api.open-meteo.com.
The city defaults to ``[weather] city``, then to the one in long-term memory
(«Пользователь живёт в …»); the answer is numbers and WMO weather codes turned into words, and
the model retells it in natural speech.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from typing import Any, Callable

from assistant.i18n import language, tr
from assistant.tools.base import Tool, ToolPermission, ToolResult

GEO = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"

WMO = {0: "ясно", 1: "почти ясно", 2: "переменная облачность", 3: "пасмурно", 45: "туман", 48: "изморозь",
       51: "лёгкая морось", 53: "морось", 55: "сильная морось", 56: "ледяная морось", 57: "ледяная морось",
       61: "небольшой дождь", 63: "дождь", 65: "сильный дождь", 66: "ледяной дождь", 67: "ледяной дождь",
       71: "небольшой снег", 73: "снег", 75: "сильный снег", 77: "снежная крупа", 80: "ливень",
       81: "ливни", 82: "сильный ливень", 85: "снегопад", 86: "сильный снегопад", 95: "гроза",
       96: "гроза с градом", 99: "сильная гроза с градом"}


def _get(url: str, params: dict[str, Any]) -> dict[str, Any]:
    from assistant.llm.http import USER_AGENT

    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


class WeatherTool(Tool):
    name = "weather"
    description = ("Погода сейчас и прогноз на несколько дней (Open-Meteo, бесплатно): city — город (если "
                   "пользователь не назвал — его город из памяти или настроек), days — 1..7. Перескажи "
                   "по-человечески: температура, ощущается, осадки, ветер.")
    permission = ToolPermission.SAFE
    has_side_effects = False
    timeout = 30.0
    parameters = {"type": "object", "properties": {
        "city": {"type": "string"}, "days": {"type": "integer"}}, "required": []}

    def __init__(self, default_city: str = "", getter: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
                 home: Callable[[], list[str]] | None = None) -> None:
        self.default_city = default_city
        self._home = home or (lambda: [])
        self._places: dict[str, dict[str, Any]] = {}
        self._get = getter or _get

    def _place(self, name: str) -> dict[str, Any] | None:
        """Coordinates of a city; asked once per run (cities do not move)."""
        key = f"{language()}:{name.lower()}"  # names come in the language of the interface
        if key not in self._places:
            found = self._get(GEO, {"name": name, "count": 1, "language": language(), "format": "json"}).get("results")
            if not found:
                return None
            self._places[key] = found[0]
        return self._places[key]

    def execute(self, **kwargs: Any) -> ToolResult:
        city = str(kwargs.get("city") or self.default_city).strip()
        names = [city] if city else self._home()  # «Пользователь живёт в …» from memory
        if not names:
            return ToolResult.failure(tr("Не знаю город: спроси пользователя (и запомни через memory_remember)"),
                                      tool_name=self.name)
        days = max(1, min(int(kwargs.get("days") or 3), 7))
        try:
            place = next(filter(None, map(self._place, names)), None)
            if place is None:
                return ToolResult.failure(tr("Город «{0}» не найден", names[0]), tool_name=self.name)
            data = self._get(FORECAST, {
                "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto",
                "forecast_days": days, "wind_speed_unit": "ms",
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,"
                           "wind_speed_10m,wind_gusts_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                         "precipitation_probability_max,wind_speed_10m_max,sunrise,sunset"})
        except Exception as exc:
            return ToolResult.failure(tr("Погода недоступна: {0}: {1}", type(exc).__name__, exc), tool_name=self.name)
        cur = data.get("current") or {}
        daily = data.get("daily") or {}
        forecast = []
        for i, day in enumerate(daily.get("time") or []):
            forecast.append({
                "date": day, "weather": tr(WMO.get(int(daily["weather_code"][i]), "?")),
                "max": daily["temperature_2m_max"][i], "min": daily["temperature_2m_min"][i],
                "precipitation_mm": daily["precipitation_sum"][i],
                "precipitation_chance": daily["precipitation_probability_max"][i],
                "wind_max_ms": daily["wind_speed_10m_max"][i],
                "sunrise": str(daily["sunrise"][i])[-5:], "sunset": str(daily["sunset"][i])[-5:]})
        where = ", ".join(filter(None, [place.get("name"), place.get("admin1"), place.get("country")]))
        return ToolResult.success(data={
            "place": where, "local_time": cur.get("time"),
            "now": {"weather": tr(WMO.get(int(cur.get("weather_code", -1)), "?")), "temp": cur.get("temperature_2m"),
                    "feels_like": cur.get("apparent_temperature"), "humidity": cur.get("relative_humidity_2m"),
                    "precipitation_mm": cur.get("precipitation"), "wind_ms": cur.get("wind_speed_10m"),
                    "gusts_ms": cur.get("wind_gusts_10m")},
            "days": forecast}, tool_name=self.name)


def register_weather_tools(registry: Any, session: Any = None) -> None:
    def home() -> list[str]:
        from assistant.memory.match import city_in, meaning

        facts = session.memory.find("город где живёт пользователь", 10, touch=False)
        # «Брат живёт в …» is not the user's city.
        facts = [f for f in facts if meaning(f.content).about_user or re.match(r"\s*(жив|город|viv|ciudad)", f.content, re.I)]
        return next(filter(None, (city_in(f.content) for f in facts)), [])

    registry.register(WeatherTool(home=home if session is not None else None))
