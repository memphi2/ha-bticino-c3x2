"""Batched statistics for visible panel sensors."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.recorder import get_instance
from homeassistant.util import dt

from . import panel_jobs
from .panel_details import number
from .smart_home import PAGE_SIZE, _text

if TYPE_CHECKING:
    from homeassistant.components.recorder.statistics import StatisticsRow


@dataclass(frozen=True, slots=True)
class Plot:
    key: str
    energy: bool
    unit: str | None
    hours: int = 24
    fine: bool = False
    low: float | None = None
    high: float | None = None


_LOGGER = logging.getLogger(__name__)
# Recorder compiles the hourly statistics at ten seconds past the hour.
COMPILED = timedelta(seconds=15)


def compiled_hour(now: datetime) -> datetime:
    """Use the last completed Recorder window, including across DST changes."""
    return (dt.as_utc(now) - COMPILED).replace(minute=0, second=0, microsecond=0)


def _query(
    hass: HomeAssistant, end: datetime, keys: set[str], fine_hours: int = 0
) -> dict[str, list[StatisticsRow]]:
    from homeassistant.components.recorder.statistics import statistics_during_period

    return statistics_during_period(
        hass,
        end
        - (
            timedelta(hours=fine_hours, minutes=10)
            if fine_hours
            else timedelta(hours=25)
        ),
        end,
        keys,
        "5minute" if fine_hours else "hour",
        None,
        {"mean", "sum", "min", "max"},
    )


def series(
    rows: Sequence[StatisticsRow],
    end: datetime,
    energy: bool,
    unit: str | None,
    plot: Plot | None = None,
) -> str | None:
    """Keep gaps. An energy interval needs both adjacent Recorder sums."""
    end_ts = end.timestamp()
    values = {row["start"]: row.get("sum" if energy else "mean") for row in rows}
    plot = plot or Plot("", energy, unit)
    step = 600 if plot.fine else 3600
    count = plot.hours * (6 if plot.fine else 1)
    points = []
    for interval in range(count, 0, -1):
        timestamp = end_ts - interval * step
        value = values.get(timestamp)
        if plot.fine:
            # Combine two complete five-minute windows. Sums are cumulative.
            latter = values.get(timestamp + 300)
            if energy:
                value = latter
            else:
                value = (
                    (value + latter) / 2 if number(value) and number(latter) else None
                )
        if energy:
            prev = values.get(timestamp - (300 if plot.fine else 3600))
            value = value - prev if number(value) and number(prev) else None
        points.append(f"{value:.8g}" if number(value) and abs(value) <= 1e18 else "-")
    if all(v == "-" for v in points):
        return None
    clock = dt.as_local(end).strftime("%H:%M")
    bounds = "\t".join("-" if x is None else str(x) for x in (plot.low, plot.high))
    return (
        f"{'E' if energy else 'M'}\t{clock}\t{_text(unit or '-', 12)}\t{plot.hours}\t{count}\t{bounds}\t"
        + ",".join(points)
    )


async def fetch(
    hass: HomeAssistant, keys: set[str], end: datetime, fine_hours: int = 0
) -> dict[str, list[StatisticsRow]]:
    async with asyncio.timeout(5):
        return await get_instance(hass).async_add_executor_job(
            _query, hass, end, keys, fine_hours
        )


class HourlyStatistics:
    """Share one bounded Recorder result between tiles and the statistics page."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.end: datetime | None = None
        self.rows: dict[str, list[StatisticsRow]] = {}
        self.until = 0.0
        self._lock = asyncio.Lock()

    async def read(
        self, keys: set[str], end: datetime
    ) -> dict[str, list[StatisticsRow]]:
        async with self._lock:
            return await self._read(keys, end)

    async def _read(
        self, keys: set[str], end: datetime
    ) -> dict[str, list[StatisticsRow]]:
        loop = asyncio.get_running_loop()
        if self.end != end or loop.time() >= self.until:
            self.rows = {}
            self.end = end
            self.until = loop.time() + 60
        data = {key: self.rows[key] for key in keys if key in self.rows}
        missing = keys - data.keys()
        if not missing:
            return data
        fresh = await fetch(self.hass, missing, end)
        data.update((key, fresh[key]) for key in missing if key in fresh)
        # Keep at most one full grid. Partial hits never extend its lifetime.
        last = end.timestamp() - 3600
        for key in missing:
            rows = fresh.get(key)
            if (
                rows
                and rows[-1]["start"] == last
                and (number(rows[-1].get("mean")) or number(rows[-1].get("sum")))
            ):
                self.rows[key] = rows
                if len(self.rows) > PAGE_SIZE:
                    del self.rows[next(iter(self.rows))]
        return data


class Charts:
    def __init__(self, hass: HomeAssistant, changed: asyncio.Event) -> None:
        self.hass = hass
        self.statistics = HourlyStatistics(hass)
        self.changed = changed
        self.visible: Mapping[int, str] = {}
        self.styles: Mapping[str, Mapping[str, Any]] = {}
        self.cache: dict[Plot, str | None] = {}
        self.jobs: set[asyncio.Task[None]] = set()
        self.job: asyncio.Task[None] | None = None
        self.end: datetime | None = None
        self.fine_end: datetime | None = None
        self.missing_until: dict[Plot, float] = {}

    def select(
        self,
        visible: Mapping[int, str],
        styles: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.styles = styles or {}
        if self.job:
            self.job.cancel()
        self.visible = visible
        self.job = None

    def update(self) -> dict[int, bytes]:
        if not self.visible or "recorder" not in getattr(
            getattr(self.hass, "config", None), "components", ()
        ):
            return {}
        now_utc = dt.utcnow()
        end = compiled_hour(now_utc)
        fine_end = end + timedelta(
            minutes=int((now_utc - COMPILED - end).total_seconds() // 600) * 10
        )
        if self.fine_end != fine_end:
            if self.end != end or any(
                self.styles.get(k, {}).get("graph_detail") == "fine"
                for k in self.visible.values()
            ):
                self.select(self.visible, self.styles)
            for plot in list(self.cache):
                if plot.fine or self.end != end:
                    del self.cache[plot]
                    self.missing_until.pop(plot, None)
            self.end, self.fine_end = end, fine_end
        sensors = {}
        for index, key in self.visible.items():
            if key.startswith("sensor.") and (state := self.hass.states.get(key)):
                a = state.attributes
                style = self.styles.get(key, {})
                unit = style.get("unit", a.get("unit_of_measurement"))
                sensors[index] = Plot(
                    key,
                    a.get("device_class") == "energy",
                    unit if isinstance(unit, str) else None,
                    int(style.get("hours_to_show", 24)),
                    style.get("graph_detail") == "fine",
                    style.get("graph_min"),
                    style.get("graph_max"),
                )
        now = asyncio.get_running_loop().time()
        needed = {
            k
            for k in sensors.values()
            if k not in self.cache
            or (k in self.missing_until and self.missing_until[k] <= now)
        }
        if needed and (not self.job or self.job.done()):
            self.job = panel_jobs.start(self.jobs, self.load(needed, end, fine_end))
        return {
            i: f"#{i}\t{self.cache.get(k) or '-'}\n".encode()
            for i, k in sensors.items()
        }

    async def load(self, needed: set[Plot], end: datetime, fine_end: datetime) -> None:
        await asyncio.sleep(panel_jobs.PAGE_SETTLE_SECONDS)
        for fine, cutoff in ((False, end), (True, fine_end)):
            group = {p for p in needed if p.fine == fine}
            if group and asyncio.current_task() is self.job:
                await self._batch(group, cutoff, fine)

    async def _batch(self, needed: set[Plot], end: datetime, fine: bool) -> None:
        result_failed = False
        try:
            keys = {p.key for p in needed}
            data = (
                await fetch(self.hass, keys, end, max(p.hours for p in needed))
                if fine
                else await self.statistics.read(keys, end)
            )
            result = {
                p: series(data.get(p.key, ()), end, p.energy, p.unit, p) for p in needed
            }
        except Exception as err:  # noqa: BLE001 - optional statistics must not close the panel
            _LOGGER.debug("Panel statistics unavailable (%s)", type(err).__name__)
            result_failed = True
            result = dict.fromkeys(needed)
        if asyncio.current_task() is self.job:
            # A late statistics run can fill gaps. Bound memory even if units change.
            if len(self.cache) + len(result) > 128:
                self.cache.clear()
                self.missing_until.clear()
            now = asyncio.get_running_loop().time()
            for key, row in result.items():
                # Retry late or failed queries, but avoid polling empty histories
                # every minute. The next hourly window invalidates all entries.
                if row is None and not result_failed:
                    self.missing_until[key] = now + 900
                elif row is None or row.endswith(",-"):
                    self.missing_until[key] = now + 60
                else:
                    self.missing_until.pop(key, None)
            self.cache.update(result)
            self.changed.set()

    async def close(self) -> None:
        self.select({})
        await asyncio.gather(*self.jobs, return_exceptions=True)
