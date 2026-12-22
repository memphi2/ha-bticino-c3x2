"""The station's events: rings, calls, the stair light, doors and actuators."""

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.components.websocket_api.decorators import websocket_command
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .action_events import hidden
from .api import DOMAIN, RING_ENTITIES, runtime
from .coordinator import StationConfigEntry
from .devices import ensure_station, station_device, target_device
from .door_session import live_camera_unique_id
from .equipment import accessory_key, equipment_device
from .event_report import DOOR_OPENED, EventLog, report
from .unit_platforms import (
    async_setup_unit_events,
    door_lock_unit,
    module_door_event_id,
)

PARALLEL_UPDATES = 0
STAIR_LIGHT_ACTIVATED = "activated"
ACTIVATION_EXECUTED = "executed"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    added = False
    modules = set()
    coordinator.event_log = log = EventLog()

    @callback
    def close() -> None:
        coordinator.event_log = None
        log.close()

    entry.async_on_unload(close)

    @callback
    def discover():
        nonlocal added
        if not (coordinator.last_update_success and coordinator.data.mqtt_call_events):
            return
        entities = []
        if not added:
            added = True
            entities += [
                *(StationBell(entry, kind) for kind in RING_ENTITIES),
                StairLight(entry),
                IntercomCall(entry),
            ]
        status = coordinator.data
        for target in (*status.targets, *status.equipment):
            key = (target.kind, target.module_id)
            if key in modules or not _reports_presses(entry, target):
                continue
            modules.add(key)
            ensure_station(hass, entry, status)
            entities.append(ModuleEvent(entry, target))
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()
    async_setup_unit_events(hass, entry, async_add_entities)


def _reports_presses(entry, target):
    """An actuator, or a lock that is no known outdoor unit's, whose press is told apart."""
    if target.ambiguous_press:
        return False
    if target.kind == "BNOT":
        return len(target.address) > 1
    # The lock of a known outdoor unit reports on that unit's door event.
    return target.kind == "BNDL" and door_lock_unit(entry, target) is None


class BusEvent(CoordinatorEntity, EventEntity):
    """An event entity the bus feed reports to, while the feed is connected."""

    _attr_has_entity_name = True

    def __init__(self, entry, key):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self.feed = self.coordinator.feed
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_device_info = station_device(entry)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.feed.listeners.add(self)
        self.async_on_remove(lambda: self.feed.listeners.discard(self))

    @property
    def available(self):
        return (
            super().available
            and self.coordinator.data.mqtt_call_events
            and self.feed.ready
        )

    @callback
    def lost(self):
        self.async_write_ha_state()

    @callback
    def received(self, kind, data=None):
        if kind == "ready":
            self.lost()
        elif self.available:
            self.heard(kind, data)

    @callback
    def heard(self, kind, data):
        """A report of the connected feed."""


class StationBell(BusEvent):
    """Report each fresh press without waiting for entrance attribution."""

    _attr_device_class = EventDeviceClass.DOORBELL

    def __init__(self, entry, kind):
        super().__init__(entry, RING_ENTITIES[kind])
        self._attr_event_types = [DoorbellEventType.RING]
        self.kind = kind
        self._attr_entity_registry_enabled_default = kind == "doorbell_pressed"

    @property
    def extra_state_attributes(self):
        if self.kind == "floor_bell_pressed" or not self.hass:
            return {}
        return {
            "camera_entity_id": er.async_get(self.hass).async_get_entity_id(
                "camera", DOMAIN, live_camera_unique_id(self.entry)
            )
        }

    @callback
    def heard(self, kind, data):
        if kind != self.kind:
            return
        fields = {"source": "floor" if kind == "floor_bell_pressed" else "entrance"}
        if kind == "doorbell_pressed":
            call = self.coordinator.units.current_call
            if call and call.call_id:
                fields["call_id"] = call.call_id
        # A card lists the ring of the entrance, which names it.
        report(
            self,
            kind,
            DoorbellEventType.RING,
            fields,
            listed=kind == "floor_bell_pressed",
        )


class StairLight(BusEvent):
    """The stair light was switched on, by whatever asked for it."""

    def __init__(self, entry):
        super().__init__(entry, "stair_light")
        self._attr_event_types = [STAIR_LIGHT_ACTIVATED]

    @callback
    def heard(self, kind, data):
        if kind == "stair_light_activated" and not hidden(
            kind, data, self.entry.options
        ):
            report(
                self,
                kind,
                STAIR_LIGHT_ACTIVATED,
                {"address": data["address"], "source": data["source"]},
            )


class ModuleEvent(BusEvent):
    """A press of one module: an actuator, or a lock no known outdoor unit has.

    It sits where the module's button sits.
    """

    def __init__(self, entry, target):
        lock = target.kind == "BNDL"
        super().__init__(entry, "door" if lock else "activation")
        self.address = target.address
        self.kind = "door_unlock_started" if lock else "activation_executed"
        self._attr_event_types = [DOOR_OPENED if lock else ACTIVATION_EXECUTED]
        if lock:
            self._attr_unique_id = module_door_event_id(entry, target)
            self._attr_device_info = target_device(entry, self.coordinator.data, target)
        else:
            self._attr_unique_id = (
                f"{entry.unique_id}_{accessory_key(target)}_activation"
            )
            self._attr_device_info = equipment_device(entry, target)

    @callback
    def heard(self, kind, data):
        if (
            kind != self.kind
            or data["address"] != self.address
            or hidden(kind, data, self.entry.options)
        ):
            return
        if kind == "door_unlock_started":
            # As a unit's door event; a call belongs to a known unit only.
            fields = {"call_id": None, "source": data["source"]}
        else:
            fields = {"address": self.address, "source": data["source"]}
        report(self, kind, self._attr_event_types[0], fields)


class IntercomCall(BusEvent):
    """A call between indoor units: placed or received, then ended."""

    def __init__(self, entry):
        super().__init__(entry, "intercom_call")
        self._attr_event_types = ["incoming", "outgoing", "ended"]
        self.call = None
        self.previous = self.feed.sessions.previous

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        listeners = self.feed.sessions.listeners
        listeners.add(self._session)
        self.async_on_remove(lambda: listeners.discard(self._session))

    @callback
    def lost(self):
        self.call = None
        self.previous = self.feed.sessions.previous
        super().lost()

    @callback
    def heard(self, kind, data):
        if kind != "intercom_call":
            return
        self.call = {
            "direction": data["direction"],
            "kind": data["call_type"],
            "peer": data["peer_address"],
        }
        report(
            self, "intercom_call", data["direction"], {**self.call, "phase": "ringing"}
        )

    @callback
    def _session(self):
        previous = self.feed.sessions.previous
        if previous is self.previous:
            return
        self.previous = previous
        if (
            not self.available
            or not previous
            or previous["kind"] != "intercom"
            or previous["end"] not in ("idle", "ended")
        ):
            return
        call = self.call or {
            "direction": "outgoing" if previous["origin"] == "station" else "incoming",
            "kind": None,
            "peer": None,
        }
        self.call = None
        report(
            self,
            "intercom_call",
            "ended",
            {
                **call,
                "phase": "ended",
                "reason": "end_frame" if previous["end"] == "ended" else "station_idle",
            },
        )


@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/events/subscribe",
        vol.Required("entity_id"): str,
    }
)
@callback
def subscribe_events(hass, connection, msg):
    """Send a card the recent events of an event entity's station, and again
    after each new one. A user gets the events of the entities they may read."""
    entity_id, message_id = msg["entity_id"], msg["id"]
    entity = er.async_get(hass).async_get(entity_id)
    entry = (
        hass.config_entries.async_get_entry(entity.config_entry_id)
        if entity is not None
        and entity.domain == "event"
        and entity.platform == DOMAIN
        and entity.config_entry_id
        else None
    )
    log = runtime(entry, "event_log") if entry and entry.domain == DOMAIN else None
    user = connection.user

    def readable(entity_id):
        return user.is_admin or user.permissions.check_entity(entity_id, POLICY_READ)

    if log is None or not readable(entity_id):
        connection.send_error(
            message_id, websocket_api.ERR_NOT_FOUND, "Events unavailable"
        )
        return

    @callback
    def send(events):
        if events is None:
            # The entry is unloaded; a card subscribes again once it is back.
            stop()
            message = {"closed": True}
        else:
            message = {"events": [e for e in events if readable(e["entity_id"])]}
        connection.send_message(websocket_api.event_message(message_id, message))

    @callback
    def stop():
        log.watchers.discard(send)

    log.watchers.add(send)
    connection.subscriptions[message_id] = stop
    connection.send_result(message_id)
    send(list(log.recent))
