"""Entrance video options and the station's event feed as the agent relays it.

The session itself is the station's call service's, reached through
native_session.py.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .agent_client import AgentClient, Payload

from .api import SUPPORTED_FIRMWARE, StationError, Status
from .bus_frames import unit_address_valid

LIVE_VIEW = "live_self_view"
HA_ENTRANCE_CALLS = "ha_entrance_calls"
INTERNET_CHECK = "internet_check"
# The first two are on unless switched off: entries are created with them.
FEATURE_DEFAULTS = {LIVE_VIEW: True, HA_ENTRANCE_CALLS: True, INTERNET_CHECK: False}


def live_view_enabled(options: Mapping[str, object]) -> bool:
    """Whether the live picture, the ring image and Home Call are wanted."""
    return bool(options.get(LIVE_VIEW, FEATURE_DEFAULTS[LIVE_VIEW]))


def internet_check_enabled(options: Mapping[str, object]) -> bool:
    """Whether the station's own reachability request is answered locally."""
    return bool(options.get(INTERNET_CHECK, FEATURE_DEFAULTS[INTERNET_CHECK]))


def entrance_calls_enabled(options: Mapping[str, object]) -> bool:
    """Whether a ring is offered for a pickup in Home Assistant."""
    return bool(options.get(HA_ENTRANCE_CALLS, FEATURE_DEFAULTS[HA_ENTRANCE_CALLS]))


# What the entrance stream is asked for at every start; an option left empty
# keeps the station's own value. The limits are the agent's
# (native_agent/src/stream_limits.h); tests/test_stream_limits.py compares them.
STREAM_SETTINGS = "stream_settings_v1"
STREAM_OPTIONS = {
    "stream_width": ("width", 96, 1920, 2, 1),
    "stream_height": ("height", 64, 1080, 2, 1),
    "stream_fps": ("fps", 1, 30, 1, 1),
    "stream_bitrate": ("bitrate", 100, 30720, 1, 1000),
}


def stream_settings(options: Mapping[str, object]) -> dict[str, int]:
    """The station's stream settings for these options; invalid ones are left out."""
    settings = {}
    for option, (key, low, high, step, scale) in STREAM_OPTIONS.items():
        value = options.get(option)
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if type(value) is int and low <= value <= high and not value % step:
            settings[key] = value * scale
    return settings


# The entrance address of the station's factory setting (entrance 0): the
# default unit while the inventory names no other.
FACTORY_ENTRANCE = "20"


# The agent's call record: ownership of a ring, then its caller's readiness.
CALL = "c3x2.call"


def live_camera_unique_id(entry: ConfigEntry) -> str:
    """Keep the live camera identifier safe for go2rtc's RTSP fallback."""
    if entry.unique_id is None:
        raise StationError("wrong_station")
    return f"{entry.unique_id.replace(':', '-')}_{LIVE_VIEW}"


def entrance_supported(status: Status) -> bool:
    return (
        status.firmware == SUPPORTED_FIRMWARE
        and LIVE_VIEW in status.raw["capabilities"]
        and status.mqtt_call_events
        and any(unit_address_valid(unit.address) for unit in status.outdoor_units)
    )


class AgentBroker:
    """The station's broker events as the agent relays them."""

    def __init__(
        self, client: AgentClient, after: int | None = None, epoch: str | None = None
    ) -> None:
        self.client = client
        self.epoch = epoch
        self.sequence = after
        self.contiguous = after is not None
        self._events: AsyncGenerator[tuple[int | None, str, Payload]] | None = None

    async def event(self) -> tuple[str, Payload]:
        if self._events is None:
            events = (
                self.client.events(self.sequence)
                if self.contiguous
                else self.client.events()
            )
            self._events = events
        while True:
            try:
                number, kind, data = await anext(self._events)
            except StopAsyncIteration:
                raise RuntimeError("Station subscription closed") from None
            if kind == "ready":
                observed = data.get("epoch")
                if observed is not None and (
                    not isinstance(observed, str)
                    or not re.fullmatch(r"[a-f0-9]{32}", observed)
                ):
                    raise StationError("no_call")
                if self.epoch is not None and observed != self.epoch:
                    raise StationError("no_call")
                self.epoch = observed
            if self.contiguous and self.sequence is not None:
                if kind == "ready" and data.get("last", -1) < self.sequence:
                    raise StationError("no_call")
                if kind not in ("ready", "link") and number != self.sequence + 1:
                    raise StationError("no_call")
            if number is not None:
                self.sequence = number
            if kind in ("ready", "link"):
                if data.get("broker") is not True:
                    raise RuntimeError("Station broker is not connected")
                if kind == "ready":
                    return "ready", {}
            elif kind == "frame":
                return "mqttlcm", {
                    "sender": "mqttlcm",
                    "method": "mqttlcm.onRawFrame",
                    "params": {"rawFrame": data.get("frame")},
                }
            elif kind == "monitor":
                return "MONITOR", data
            elif kind == "call":
                # The native dispatcher emits two records for one generation:
                # ownership (recipient/call_id), then caller readiness. Keep
                # both visible so a transport owner can bind the verified
                # entrance before negotiating media.
                generation = data.get("generation")
                if type(generation) is not int or generation < 1:
                    raise StationError("invalid_response")
                call_id = data.get("call_id")
                if call_id is not None and (
                    not isinstance(call_id, str)
                    or not re.fullmatch(r"[a-f0-9]{32}-[0-9]+", call_id)
                ):
                    raise StationError("invalid_response")
                if data.get("ready") is True and not unit_address_valid(
                    data.get("entrance")
                ):
                    raise StationError("wrong_station")
                return CALL, data

    async def close(self) -> None:
        if self._events is not None:
            await self._events.aclose()
            self._events = None
