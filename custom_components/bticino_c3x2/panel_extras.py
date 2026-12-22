"""On-demand agenda and forecast for the native panel."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt

from . import panel_jobs
from .panel_details import feature_mask, number, weather_symbol
from .panel_features import FORECAST_PERIODS
from .panel_language import LabelLookup, ha_labels
from .smart_home import _text

POWER = "smart_home_power"
ENERGY_START = "smart_home_energy_start"
ENERGY_VIEWS = {
    "overview": ("Overview", "Übersicht"),
    "profile": ("Power profile", "Leistungsprofil"),
    "flow": ("Live power flow", "Leistungsfluss"),
    "balance": ("Balance", "Bilanz"),
}
ENERGY_FIELDS = {name: "smart_home_energy_" + name for name in ENERGY_VIEWS}


def energy_settings(options: Mapping[str, Any]) -> dict[str, str | bool]:
    start = options.get(ENERGY_START, "overview")
    if start not in ENERGY_VIEWS:
        raise ValueError
    enabled = {k: options.get(k, True) for k in ENERGY_FIELDS.values()}
    if not any(enabled.values()):
        enabled[ENERGY_FIELDS["overview"]] = True
    if not enabled[ENERGY_FIELDS[start]]:
        start = next(n for n, k in ENERGY_FIELDS.items() if enabled[k])
    return {ENERGY_START: start, **enabled}


WEATHER_DE = {
    "sunny": "Sonnig",
    "clear-night": "Klar",
    "cloudy": "Bewölkt",
    "partlycloudy": "Teilweise bewölkt",
    "rainy": "Regen",
    "pouring": "Starkregen",
    "fog": "Nebel",
    "lightning": "Gewitter",
    "lightning-rainy": "Gewitter",
    "snowy": "Schnee",
    "snowy-rainy": "Schneeregen",
    "windy": "Windig",
    "windy-variant": "Windig",
    "hail": "Hagel",
    "exceptional": "Unwetter",
}


def condition(value: object, de: bool) -> str:
    label = str(value or "-")
    if de:
        return WEATHER_DE.get(label, label)
    return {
        "partlycloudy": "Partly cloudy",
        "snowy-rainy": "Snow and rain",
        "windy-variant": "Windy and cloudy",
    }.get(label, label.replace("-", " ").capitalize())


def stamp(raw: object) -> str:
    if not isinstance(raw, str):
        return "-"
    if len(raw) == 10 and (date := dt.parse_date(raw)):
        return date.strftime("%d.%m.")
    when = dt.parse_datetime(raw)
    if not when:
        return "-"
    if when.tzinfo:
        when = dt.as_local(when)
    return when.strftime("%d.%m. %H:%M")


def _forecast_number(
    raw: object, minimum: int = -999, maximum: int = 999
) -> int | None:
    if (
        isinstance(raw, (float, int))
        and not isinstance(raw, bool)
        and minimum <= raw <= maximum
    ):
        return round(raw * 10)
    return None


type Row = tuple[str, ...]
type Jobs = set[asyncio.Task[None]]


def _forecast(
    entry: Mapping[str, Any],
    unit: str,
    de: bool,
    kind: str,
    lookup: LabelLookup | None = None,
) -> Row:
    when = stamp(entry.get("datetime"))
    if kind == "daily":
        when = when.split(" ")[0]
    elif (
        kind == "twice_daily" and type(entry.get("is_daytime")) is bool and when != "-"
    ):
        day = "Tag" if de else "Day"
        night = "Nacht" if de else "Night"
        when = when.split(" ")[0] + " " + (day if entry["is_daytime"] else night)
    code = str(entry.get("condition") or "")
    icon = weather_symbol(code)
    high = _forecast_number(entry.get("temperature"))
    low = _forecast_number(entry.get("templow"))
    if high is None or low is not None and low > high:
        low = None
    rain = _forecast_number(entry.get("precipitation_probability"), 0, 100)
    temp = "-" if high is None else f"{high / 10:g}{unit}"
    return (
        when,
        icon,
        "-" if low is None else str(low),
        "-" if high is None else str(high),
        "-" if rain is None else f"{round(rain / 10)}%",
        (lookup(code) if lookup else None) or condition(code, de),
        temp,
    )


def _event(item: Mapping[str, Any], de: bool) -> Row:
    start, end = stamp(item.get("start")), stamp(item.get("end"))
    if start != "-" and end != "-":
        if len(start) == 6 and len(end) == 6:
            # Calendar dates have an exclusive end.
            first = dt.parse_date(item["start"])
            last = dt.parse_date(item["end"])
            if not last:
                return start, str(item.get("summary") or "-"), "-"
            last -= timedelta(days=1)
            if first and last == first:
                end = "Ganztägig" if de else "All day"
            else:
                end = ("Bis " if de else "Until ") + last.strftime("%d.%m.")
        elif start[:6] == end[:6] and len(end) == 12:
            end = ("Bis " if de else "Until ") + end[7:]
    return start, item.get("summary") or "-", end


PAGE_SIZE = 5
MAX_ROWS = 50
FORECASTS = {value: name for name, value in FORECAST_PERIODS.items()}


def forecast_mask(state: State | None) -> int:
    if not state or state.domain != "weather":
        return 0
    flags = feature_mask(state.attributes.get("supported_features", 0))
    return flags & 7


def _items(
    response: Mapping[str, object] | None, key: str, field: str
) -> list[Mapping[str, Any]]:
    result = response.get(key) if response else None
    items = result.get(field) if isinstance(result, dict) else None
    if not isinstance(items, list):
        raise TypeError("Missing agenda response")
    return [item for item in items if isinstance(item, dict)]


async def agenda(
    hass: HomeAssistant, state: State | None, de: bool, period: int
) -> list[Row]:
    if state is None:
        raise ValueError("Missing entity")
    key = state.entity_id
    if state.domain == "calendar":
        start = dt.now()
        response = await hass.services.async_call(
            "calendar",
            "get_events",
            {
                "entity_id": key,
                "start_date_time": start.isoformat(),
                "end_date_time": (start + timedelta(days=7)).isoformat(),
            },
            blocking=True,
            return_response=True,
        )
        events = _items(response, key, "events")
        rows = [
            _event(item, de)
            for item in sorted(events, key=lambda e: str(e.get("start")))[:MAX_ROWS]
        ]
    else:
        if period not in FORECASTS or not forecast_mask(state) & period:
            raise ValueError("No forecast")
        kind = FORECASTS[period]
        response = await hass.services.async_call(
            "weather",
            "get_forecasts",
            {"entity_id": key, "type": kind},
            blocking=True,
            return_response=True,
        )
        periods = _items(response, key, "forecast")
        unit = state.attributes.get("temperature_unit", "")
        lookup = ha_labels(hass, state)
        rows = [_forecast(item, unit, de, kind, lookup) for item in periods[:MAX_ROWS]]
        if rows:
            amount = periods[0].get("precipitation")
            if number(amount) and amount >= 0:
                rain_unit = state.attributes.get("precipitation_unit") or ""
                rows[0] += (f"{amount:g} {rain_unit}".strip(),)
    return rows or [("-", "Keine Einträge" if de else "No entries", "-")]


class Agenda:
    """Fetch and cache one selected calendar or forecast."""

    def __init__(
        self,
        hass: HomeAssistant,
        changed: asyncio.Event,
        de: bool,
        *,
        jobs: Jobs | None = None,
    ) -> None:
        self.hass, self.changed, self.de = hass, changed, de
        self.job: asyncio.Task[None] | None = None
        self.rows: tuple[bytes, ...] = ()
        self.page = 0
        self.key: str | None = None
        self.until = 0.0
        self.jobs: Jobs = set() if jobs is None else jobs
        self.period = self.mask = 0
        self.preferred = "auto"
        self.cache: dict[int, tuple[tuple[bytes, ...], float, tuple[Row, ...]]] = {}
        self.observations: tuple[Row, ...] = ()

    def select(self, key: str | None, preferred: str = "auto") -> None:
        self.preferred = preferred
        self.cache.clear()
        self.period = self.mask = 0
        self.key = key if key and key.startswith(("weather.", "calendar.")) else None
        self._switch(0)

    def reuse(self, other: Agenda) -> None:
        if not self.key or other.key != self.key or not other.cache:
            return
        mask = forecast_mask(self.hass.states.get(self.key))
        if not mask or mask != other.mask:
            return
        self.mask = mask
        self.cache = other.cache.copy()
        self._switch(self._default_period())

    def _default_period(self) -> int:
        requested = FORECAST_PERIODS.get(self.preferred, 0)
        return requested if requested & self.mask else self.mask & -self.mask

    def choose(self, period: int) -> None:
        if not self.key or period not in FORECASTS or period == self.period:
            return
        if not forecast_mask(self.hass.states.get(self.key)) & period:
            return
        self._switch(period)
        self.changed.set()

    def _switch(self, period: int) -> None:
        if self.job:
            self.job.cancel()
        self.job = None
        self.period = period
        self.page = 0
        self.rows, self.until, self.observations = self.cache.get(period, ((), 0, ()))

    def turn(self, page: int) -> None:
        if 0 <= page * PAGE_SIZE < len(self.rows) and page != self.page:
            self.page = page
            self.changed.set()

    def render(self) -> bytes:
        if not self.rows and not self.mask:
            return b""
        header = "=\n"
        if self.mask:
            header += f"=@{self.mask}{self.period}\n"
        pages = (len(self.rows) + PAGE_SIZE - 1) // PAGE_SIZE
        if pages > 1:
            header += f"=#{self.page}/{pages}\n"
        first = self.page * PAGE_SIZE
        return header.encode() + b"".join(self.rows[first : first + PAGE_SIZE])

    def update(self, *, preview: bool = False) -> bytes:
        if self.key and self.key.startswith("weather."):
            mask = forecast_mask(self.hass.states.get(self.key))
            if mask != self.mask:
                self.mask = mask
                self.cache.clear()
                self._switch(
                    self.period
                    if not preview and self.period & mask
                    else self._default_period()
                )
        if (
            self.key
            and self.job is None
            and asyncio.get_running_loop().time() >= self.until
        ):
            self.job = panel_jobs.start(self.jobs, self.load(self.key, preview))
        return self.render()

    async def load(self, key: str, preview: bool) -> None:
        if preview:
            await asyncio.sleep(panel_jobs.PAGE_SETTLE_SECONDS)
        try:
            async with asyncio.timeout(6):
                rows = await agenda(
                    self.hass, self.hass.states.get(key), self.de, self.period
                )
        except Exception:  # noqa: BLE001 - calendar and weather providers are optional
            rows = [("-", "Nicht verfügbar" if self.de else "Unavailable", "-")]
        if self.job is asyncio.current_task():
            self.rows = tuple(
                ("=" + "\t".join(_text(x) for x in row[:7]) + "\n").encode()
                for row in rows
            )
            self.page = min(self.page, (len(self.rows) - 1) // PAGE_SIZE)
            self.until = asyncio.get_running_loop().time() + 60
            self.observations = tuple(rows[:3]) if self.period else ()
            self.cache[self.period] = (self.rows, self.until, self.observations)
            self.job = None
            self.changed.set()

    async def close(self) -> None:
        self.select(None)
        await asyncio.gather(*self.jobs, return_exceptions=True)


class TileForecasts:
    """Load forecasts for visible weather features using the agenda cache."""

    def __init__(self, hass: HomeAssistant, changed: asyncio.Event, de: bool) -> None:
        self.hass, self.changed, self.de = hass, changed, de
        self.feeds: dict[str, Agenda] = {}
        self.jobs: Jobs = set()

    def navigate(
        self, agenda: Agenda, keys: Iterable[str], detail: str | None, preferred: str
    ) -> None:
        """Pass completed weather results between preview and detail while visible."""
        visible = set(keys)
        previous = agenda.key
        if (
            previous in visible
            and previous
            and previous.startswith("weather.")
            and agenda.cache
        ):
            preview = self.feeds.setdefault(
                previous, Agenda(self.hass, self.changed, self.de, jobs=self.jobs)
            )
            preview.select(previous, agenda.preferred)
            preview.reuse(agenda)
        incoming = self.feeds.get(detail) if detail else None
        agenda.select(detail, preferred)
        if incoming:
            agenda.reuse(incoming)
        self.select(visible)

    def select(self, keys: Iterable[str]) -> None:
        for key in self.feeds.keys() - set(keys):
            self.feeds.pop(key).select(None)

    def _visible_feed(
        self, key: str, opts: Mapping[str, Any] | None
    ) -> tuple[State, Agenda] | None:
        state = self.hass.states.get(key)
        if state is None or not forecast_mask(state):
            self.select(self.feeds.keys() - {key})
            return None
        preferred = (opts or {}).get("forecast_type", "auto")
        if key not in self.feeds:
            self.feeds[key] = Agenda(self.hass, self.changed, self.de, jobs=self.jobs)
        feed = self.feeds[key]
        if feed.key != key or feed.preferred != preferred:
            feed.select(key, preferred)
        feed.update(preview=True)
        return state, feed

    def summary(self, key: str, opts: Mapping[str, Any]) -> dict[str, str]:
        source = self._visible_feed(key, opts)
        if not source:
            return {}
        state, feed = source
        if not feed.observations or len(feed.observations[0]) < 7:
            return {}
        first = feed.observations[0]
        values = {}
        if first[2] != "-" and first[3] != "-":
            high, low = int(first[3]), int(first[2])
            if opts.get("round_temperature"):
                high, low = (high + 5) // 10 * 10, (low + 5) // 10 * 10
            unit = state.attributes.get("temperature_unit", "")
            values["extrema"] = f"{high / 10:g} / {low / 10:g}{unit}"
        if len(first) > 7:
            values["precipitation"] = first[7]
        if values:
            values["forecast_summary"] = (
                values.get("extrema") or values["precipitation"]
            )
        return values

    def preview(
        self, key: str, feature: str, opts: Mapping[str, Any] | None = None
    ) -> str:
        source = self._visible_feed(key, opts)
        if not source:
            return ""
        state, feed = source
        cells = []
        for parts in feed.observations:
            if len(parts) < 7:
                continue
            stamp = parts[0]
            when = stamp.split()[-1] if feed.period == 2 else stamp
            value = parts[4] if feature == "precipitation-forecast" else parts[6]
            if (
                feature == "temperature-forecast"
                and opts
                and opts.get("round_temperature")
                and parts[3] != "-"
            ):
                high = int(parts[3])
                value = (
                    f"{(high + 5) // 10}{state.attributes.get('temperature_unit', '')}"
                )
            cells.append("\tW" + _text(when + " " + value, 24))
        return "".join(cells)

    async def close(self) -> None:
        self.select(())
        await asyncio.gather(*self.jobs, return_exceptions=True)
