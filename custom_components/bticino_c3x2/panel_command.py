"""Validate panel input and bind commands to the displayed target."""

import json
import re
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import datetime, timedelta
from fractions import Fraction
from hashlib import blake2s

from homeassistant.core import State
from homeassistant.util import dt
from homeassistant.util.percentage import ranged_value_to_percentage

from . import panel_entry
from .panel_details import (
    target_pair,
    timer_times,
)


def counter_allowed(state: State, value: int) -> bool:
    a = state.attributes
    low, high = a.get("minimum", value), a.get("maximum", value)
    return type(low) is int and type(high) is int and low <= value <= high


def timer_change(state: State, delta: int) -> bool:
    duration, remaining = timer_times(state)
    return bool(
        state.state == "active"
        and duration
        and remaining
        and delta
        and 0 < remaining + delta <= duration
    )


@dataclass(frozen=True)
class Control:
    label: str
    service: str
    field: str = ""
    value: object = None
    selected: bool = False
    color: str = "-"
    scale: tuple[float, float] | tuple[float, float, float] | None = None
    editor: bool = False
    humidity_step: int = 1
    binding: str = ""
    initial: str = dataclass_field(default="", repr=False)
    unit: str = ""

    @property
    def key(self) -> str:
        # A reordered list must never redirect a press to a different source.
        target = self.scale or self.value
        if self.field == "humidity":
            target = (target, self.humidity_step)
        if self.service == "media_seek":
            if not isinstance(self.value, tuple) or len(self.value) != 5:
                raise ValueError("Invalid seek target")
            target = self.value[:2]  # Track and offset stay stable during playback.
        if self.binding:
            target = (target, self.binding)
        data = (self.service, self.field, target, self.editor)
        return blake2s(json.dumps(data).encode(), digest_size=5).hexdigest()

    def typed(self, state: State, value: str) -> tuple[str, dict[str, object]]:
        if not self.editor or len(value) > 96 or not panel_entry.printable(value):
            raise ValueError("Invalid input")
        if state.domain == "siren":
            parts = value.split()
            fields = self.field.split()
            if len(parts) != len(fields) or not all(v.isdecimal() for v in parts):
                raise ValueError("Invalid siren settings")
            params: dict[str, object] = {}
            for field, part in zip(fields, parts, strict=True):
                amount = int(part)
                if field == "duration" and 1 <= amount <= 3600:
                    params[field] = amount
                elif field == "volume_level" and 1 <= amount <= 100:
                    params[field] = amount / 100
                else:
                    raise ValueError("Siren setting out of range")
            return self.service, params
        if self.service == "create_event":
            size = 10 if self.field == "date" else 16
            pattern = "%Y-%m-%d" if size == 10 else "%Y-%m-%d %H:%M"
            start = datetime.strptime(value[:size], pattern)
            summary = value[size:].strip()
            if (
                value[size : size + 1] != " "
                or start.year == 9999
                or not summary
                or start.strftime(pattern) != value[:size]
            ):
                raise ValueError("Invalid calendar entry")
            if size == 10:
                return self.service, {
                    "summary": summary,
                    "start_date": start.date().isoformat(),
                    "end_date": (start.date() + timedelta(days=1)).isoformat(),
                }
            end = start + timedelta(hours=1)
            if self.field == "range":
                clock, _, summary = summary.partition(" ")
                parsed = datetime.strptime(clock, "%H:%M")
                summary = summary.strip()
                end = start.replace(hour=parsed.hour, minute=parsed.minute)
                if clock != parsed.strftime("%H:%M") or not summary or end == start:
                    raise ValueError("Invalid calendar range")
                if end < start:
                    end += timedelta(days=1)
            return self.service, {
                "summary": summary,
                "start_date_time": start.isoformat(),
                "end_date_time": end.isoformat(),
            }
        if self.field in ("date", "time", "datetime"):
            fmt = {"date": "%Y-%m-%d", "time": "%H:%M", "datetime": "%Y-%m-%d %H:%M"}[
                self.field
            ]
            try:
                parsed = datetime.strptime(value, fmt)
            except ValueError:
                raise ValueError("Invalid date or time") from None
            if value != parsed.strftime(fmt):
                raise ValueError("Invalid date or time")
            if self.field != "date":
                value += ":00"
        elif self.unit or state.domain in ("number", "input_number"):
            if not re.fullmatch(r"-?[0-9]+(?:[.,][0-9]+)?", value):
                raise ValueError("Invalid number")
            entered = Fraction(value.replace(",", "."))
            low, high, step = (
                Fraction(str(v)) for v in panel_entry.number_bounds(self.value)
            )
            if not low <= entered <= high or (entered - low) % step:
                raise ValueError("Invalid range or step")
            number = float(entered)
            if Fraction(str(number)) != entered:
                raise ValueError("Number loses precision")
            if self.field == "volume_level":
                number /= 100
            elif self.field == "brightness_pct" and not number:
                return "turn_off", {}
            elif self.unit and entered.denominator == 1:
                number = int(entered)
            return self.service, {self.field: number}
        elif state.domain in ("counter", "timer", "timer_list"):
            if not value.removeprefix("-").isdecimal():
                raise ValueError("Expected whole number")
            amount = int(value)
            if self.service in ("start", "create_timer"):
                if not 1 <= amount <= 86400:
                    raise ValueError("Invalid timer duration")
            elif state.domain == "counter":
                if not counter_allowed(state, amount):
                    raise ValueError("Counter out of range")
            elif not timer_change(state, amount):
                raise ValueError("Timer out of range")
            return self.service, {self.field: amount}
        elif self.field == "value":
            low, high = state.attributes.get("min", 0), state.attributes.get("max", 255)
            if type(low) != int or type(high) != int or not low <= len(value) <= high:
                raise ValueError("Invalid length")
        elif not value.strip():
            raise ValueError("Empty input")
        return self.service, {self.field: value}

    def resolve(self, position: int | None) -> tuple[str, dict[str, object]]:
        value: object
        if self.editor:
            raise ValueError("Input required")
        if self.scale:
            if position is None or not 0 <= position <= 1000:
                raise ValueError("Invalid slider position")
            low, high, *steps = self.scale
            value = low + (high - low) * position / 1000
            if self.field == "humidity":
                step = self.humidity_step
                level = ((high - low) * position + 500 * step) // (1000 * step)
                value = min(high, low + step * level)
            elif steps and self.field == "percentage":
                levels = round(100 / steps[0])
                level = (position * levels + 500) // 1000
                value = ranged_value_to_percentage((1, levels), level)
            elif steps:
                value = round(
                    max(
                        low, min(high, low + steps[0] * round((value - low) / steps[0]))
                    ),
                    9,
                )
            else:
                value = (
                    round(value, 3) if self.field == "volume_level" else round(value)
                )
        elif position is not None:
            raise ValueError("Unexpected slider position")
        else:
            value = self.value
        if self.service == "media_seek":
            if not isinstance(value, tuple) or len(value) != 5:
                raise ValueError("Invalid seek target")
            _, delta, start, duration, updated = value
            value = min(
                duration, max(0, playback_position(start, duration, updated) + delta)
            )
        if self.field in ("target_temp_low", "target_temp_high"):
            if not isinstance(value, tuple) or len(value) != 2:
                raise ValueError("Invalid temperature pair")
            return self.service, {**target_pair(*value)}
        return self.service, {self.field: value} if self.field else {}


def playback_position(start: float, duration: float, updated: str | None) -> float:
    if updated:
        try:
            stamp = dt.parse_datetime(updated)
        except (ValueError, OverflowError):
            stamp = None
        if stamp and stamp.tzinfo:
            start += max(0, (dt.utcnow() - stamp).total_seconds())
    return min(duration, max(0, start))


def timer_binding(state: State) -> str:
    """Reject input for a replaced or restarted countdown."""
    return str(state.attributes.get("finishes_at"))


def position_stamp(state: State) -> str | None:
    updated = (
        state.attributes.get("media_position_updated_at")
        if state.state == "playing"
        else None
    )
    if isinstance(updated, datetime):
        return updated.isoformat()
    return updated if isinstance(updated, str) else None
