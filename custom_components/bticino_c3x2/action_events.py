"""Correlate observed C3X2 control requests with station bus notifications."""

from collections.abc import Mapping

from .api import Status
from .targets import PRESSES, Target, press_frame

FILTERS = {
    "door_unlock_started": "local_door_events_only",
    "activation_executed": "local_actuator_events_only",
    "stair_light_activated": "local_light_events_only",
}
LOCAL = {"agent", "station", "service"}
# As on the C300X: a bounded match, not a protocol guarantee.
WINDOW_MS = 200


def hidden(
    event: str, data: Mapping[str, object], options: Mapping[str, object]
) -> bool:
    """Whether an event filter hides this press from the station's event."""
    return bool(options.get(FILTERS[event])) and data["source"] not in LOCAL


def _targets(status: Status) -> dict[str, Target]:
    """Match only known actions. A generic actuator can use the same frame."""
    candidates: dict[str, Target | None] = {}
    for target in (*status.targets, *status.equipment):
        if key := press_frame(target.kind, target.address):
            candidates[key] = (
                None if key in candidates or target.ambiguous_press else target
            )
    return {key: value for key, value in candidates.items() if value is not None}


class ActionEvents:
    """One history per uninterrupted station feed. Only an echo emits an event."""

    def __init__(self) -> None:
        self.inventory: tuple[tuple[Target, ...], tuple[Target, ...]] | None = None
        self.pending: dict[str, tuple[int, str]] = {}
        self.recent: dict[str, int] = {}
        self.last = -1

    def observe(
        self, kind: str, data: Mapping[str, object], status: Status
    ) -> tuple[str, dict[str, str]] | None:
        frame = data.get("frame")
        if not isinstance(frame, str):
            if kind != "service":
                return None
            frame = ""
        if kind != "service" and not frame.startswith(PRESSES):
            return None
        stamp = data.get("at_ms")
        if type(stamp) is not int or stamp < 0:
            return None
        inventory = (status.targets, status.equipment)
        if self.inventory != inventory or stamp < self.last:
            self.inventory = inventory
            self.targets = _targets(status)
            self.pending.clear()
            self.recent.clear()
        self.last = stamp
        if kind == "service":
            for key, module in self.targets.items():
                if module.kind == "BNOT":
                    continue
                method = (
                    "lock.setStatus" if module.kind == "BNDL" else "light.setStatus"
                )
                if data.get("module") == module.module_id and method == data.get(
                    "method"
                ):
                    self._request(key, stamp, "service")
            return None
        target = self.targets.get(frame)
        if target is None:
            return None
        if kind == "request":
            source = "unknown"
            if data.get("own") is True:
                source = "agent"
            elif data.get("own") is False and data.get("panel_form") is True:
                source = "station"
            self._request(frame, stamp, source)
            return None
        if kind != "frame":
            return None

        match = self.pending.pop(frame, None)
        if match and stamp - match[0] <= WINDOW_MS:
            source = match[1]
        elif frame in self.recent and stamp - self.recent[frame] <= WINDOW_MS:
            return None
        else:
            source = "bus"
        self.recent[frame] = stamp
        event = {"BNDL": "door_unlock_started", "BNOT": "activation_executed"}.get(
            target.kind, "stair_light_activated"
        )
        return event, {"source": source, "address": target.address}

    def _request(self, frame: str, stamp: int, source: str) -> None:
        previous = self.pending.get(frame)
        if previous and stamp - previous[0] <= WINDOW_MS and source != previous[1]:
            source = "unknown"
        self.pending[frame] = stamp, source
