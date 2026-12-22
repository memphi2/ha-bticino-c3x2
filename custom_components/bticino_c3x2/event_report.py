"""The one way an event leaves the integration.

The event entity fires it; the bus event the device triggers listen to and
the list a card follows come from that same call.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import AnyDeviceEntry

from .api import CALL_EVENT_TOPIC, runtime

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry

DOOR_OPENED = "opened"
# The trigger types an event entity reports, by its translation key.
TRIGGERS = {
    "ring": ("doorbell_pressed",),
    "doorbell_event": ("doorbell_pressed",),
    "floor_bell": ("floor_bell_pressed",),
    "door": ("door_unlock_started",),
    "stair_light": ("stair_light_activated",),
    "activation": ("activation_executed",),
    "intercom_call": ("intercom_call",),
    "call_outcome": ("call_answered", "call_ended", "call_missed"),
}


type EventRow = dict[str, Any]


class EventSource(Protocol):
    entry: StationConfigEntry
    hass: HomeAssistant
    entity_id: str

    @property
    def state(self) -> object: ...

    @property
    def device_entry(self) -> AnyDeviceEntry | None: ...

    def _trigger_event(
        self, event_type: str, event_attributes: EventRow, /
    ) -> None: ...
    def async_write_ha_state(self) -> None: ...


class EventLog:
    """The last events of one entry, in memory only, for the cards that show them."""

    def __init__(self) -> None:
        self.recent: deque[EventRow] = deque(maxlen=25)
        self.watchers: set[Callable[[list[EventRow] | None], None]] = set()

    @callback
    def add(self, row: EventRow) -> None:
        self.recent.appendleft(row)
        for watcher in list(self.watchers):
            watcher(list(self.recent))

    @callback
    def close(self) -> None:
        """The entry is unloaded; a card subscribes again once it is back."""
        for watcher in list(self.watchers):
            watcher(None)


@callback
def report(
    entity: EventSource,
    trigger: str,
    event_type: str,
    attributes: EventRow,
    *,
    listed: bool = True,
) -> None:
    """Fire the entity's event and, from it, the bus event and the cards' list.

    The bus event carries the entity's device, the trigger type and every
    attribute that has a value.
    """
    entity._trigger_event(event_type, attributes)
    entity.async_write_ha_state()
    fields = {key: value for key, value in attributes.items() if value is not None}
    hass = entity.hass
    log = runtime(entity.entry, "event_log")
    if listed and log is not None:
        log.add(
            {
                "at": entity.state,
                "entity_id": entity.entity_id,
                "event_type": event_type,
                **fields,
            }
        )
    if entity.device_entry:
        hass.bus.async_fire(
            CALL_EVENT_TOPIC,
            {
                "device_id": entity.device_entry.id,
                "type": trigger,
                "event_type": event_type,
                **fields,
            },
        )
