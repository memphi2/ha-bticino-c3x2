"""The entities of an outdoor unit: doorbell event, call outcome, call sensor,
door button, door event and door contact.

Ported from ``bticino_c300x``: the call sensor and the door button of its
``unit_platforms.py``, the doorbell event of its ``event.py`` and the unit
entity base of its ``unit_entity.py``. Unique ids, translation keys, states
and attribute names are the C300X ones. The call outcome is an event entity
of its own here; the C300X has its answered, ended and missed triggers on
the unit, too.

There the device agent names the ring's unit and the lock of every unit.
Here the call comes from ``call_registry`` (the bus frames the agent relays),
a view from the door stream Home Assistant opened, and a unit's lock from the
station's module inventory: the visible lock module at the unit's address.

A unit's door state is that of the last ``*8*65/66*<where>##`` frame whose
address names the unit; it has a door contact only once such a frame named
it. Its door event fires ``opened`` with the press of the unit's lock and
names who pressed it, unless an event filter hides that press; a unit with a
lock has one.

Left out: ``press_seq`` (the registry counts no
presses), ``answered_by`` (no frame names who answered) and a view somebody
opened at the station itself.
"""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.button import ButtonEntity
from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)
from homeassistant.helpers.entity import Entity
from homeassistant.util import dt as dt_util

from .action_events import hidden
from .api import DOMAIN, runtime
from .call_outcome import CallOutcomes
from .call_registry import (
    SIGNAL_CALLS_CHANGED,
    SIGNAL_DOORS_CHANGED,
    SIGNAL_OUTDOOR_UNITS_CHANGED,
    SIGNAL_RING_UPDATED,
    action_where,
    entry_call_registry,
    view_unit,
)
from .control import press_target
from .door_session import entrance_supported, live_camera_unique_id
from .event_report import DOOR_OPENED, report
from .manual import choices, reference, selected
from .unit_entity import (
    async_register_unit_device,
    async_track_outdoor_units,
    unit_device_info,
    unit_unique_id,
)

CALL_STATES = ["idle", "ringing", "answered", "viewing"]
_RING_STATES = ("ringing", "answered")


def unit_lock(status, unit):
    """The inventory's lock of this unit: the one at its address, else None.

    A lock at exactly the unit's address wins over one behind an interface
    of it; several that fit equally name no lock.
    """
    pick = selected(status, unit.where, "lock")
    if pick != "auto":
        return choices(status, "lock").get(pick)
    assigned = {v.get("lock") for v in getattr(status, "assignments", {}).values()}
    locks = [
        target
        for target in getattr(status, "targets", ())
        if target.kind == "BNDL"
        and action_where(target.address) == unit.lock_where
        and target not in getattr(status, "manual", ())
        and reference(target) not in assigned
    ]
    for where in (unit.where, unit.lock_where):
        exact = [target for target in locks if target.address == where]
        if len(exact) == 1:
            return exact[0]
    return locks[0] if len(locks) == 1 else None


def door_lock_unit(entry, target):
    """The known outdoor unit whose door lock this target is, else None.

    That unit's door button opens the lock and has its name; the lock gets
    no button of its own on the station.
    """
    registry = entry_call_registry(entry)
    if target.kind != "BNDL" or registry is None:
        return None
    status = entry.runtime_data.data
    return next(
        (
            unit.id
            for unit in registry.units.values()
            if unit_lock(status, unit) == target
        ),
        None,
    )


def module_door_event_id(entry, lock):
    """Unique id of the door event of a lock no known outdoor unit has."""
    return f"{entry.unique_id}_{lock.kind}_{lock.module_id}_door_event"


def _retire(hass, entry, domain, unique_id):
    """Remove this entry's entity of that unique id from the registry."""
    registry = er.async_get(hass)
    own = registry.async_get_entity_id(domain, DOMAIN, unique_id)
    item = registry.async_get(own) if own else None
    if own and item and item.config_entry_id == entry.entry_id:
        registry.async_remove(own)


def unit_call(entry, unit_id):
    """The live ring of one unit, None while another unit or nobody rings."""
    registry = entry_call_registry(entry)
    call = registry.current_call if registry is not None else None
    if call is None or call.unit != unit_id or call.state not in _RING_STATES:
        return None
    return call


def unit_state(entry, unit_id):
    """``idle``, ``ringing``, ``answered`` or ``viewing`` with its call id.

    A view has no call id: the station counts rings only.
    """
    if (call := unit_call(entry, unit_id)) is not None:
        return call.state, call.call_id
    stream = runtime(entry, "door_stream")
    if stream is not None and stream.shows(unit_id):
        return "viewing", None
    return "idle", None


class UnitRings:
    """The unit whose doorbell event a call change fires, once per unit and call.

    Only a unit the registry named rings: never while the ring still waits
    for its caller frame. A unit without a listening event entity keeps the
    ring until ``take_waiting`` (a unit first seen by this very ring).
    """

    def __init__(self, entry):
        self.entry = entry
        # Unit id -> the ring callback of its doorbell event entity.
        self.listeners = {}
        self.waiting = set()
        self._call_id = None
        self._rung = set()

    def _current(self):
        registry = entry_call_registry(self.entry)
        return registry.current_call if registry is not None else None

    @callback
    def calls_changed(self, entry_id):
        if entry_id != self.entry.entry_id:
            return
        call = self._current()
        if call is None or (
            None not in (call.call_id, self._call_id) and call.call_id != self._call_id
        ):
            self._call_id = None
            self._rung = set()
            self.waiting.clear()
        if call is None:
            return
        self._call_id = call.call_id or self._call_id
        if (
            call.kind != "ring"
            or call.state not in _RING_STATES
            or call.unit is None
            or call.attribution == "pending"
            or call.unit in self._rung
        ):
            return
        self._rung.add(call.unit)
        if (listener := self.listeners.get(call.unit)) is not None:
            listener(call)
        else:
            self.waiting.add(call.unit)

    def take_waiting(self, unit_id):
        """The live call that rang this unit before its event entity listened."""
        if unit_id not in self.waiting:
            return None
        self.waiting.discard(unit_id)
        call = self._current()
        if (
            call is None
            or call.unit != unit_id
            or call.state not in _RING_STATES
            or call.attribution == "pending"
        ):
            return None
        return call


class UnitEntity(Entity):
    """Base for the entities of one outdoor unit, on that unit's device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry, unit, key):
        self.entry = entry
        self.coordinator = entry.runtime_data
        self._unit = unit
        self.unit_id = unit.id
        self._attr_unique_id = unit_unique_id(entry, unit.id, key)
        self._attr_device_info = unit_device_info(entry, unit)
        self._was_available = None

    @property
    def available(self):
        return self.coordinator.last_update_success

    @property
    def _calls(self):
        return entry_call_registry(self.entry)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._was_available = self.available
        self.async_on_remove(self.coordinator.async_add_listener(self._polled))

    @callback
    def _polled(self):
        """A status read: only a station that went or came back changes the entity."""
        if self._was_available != (available := self.available):
            self._was_available = available
            self.async_write_ha_state()

    def _listen(self, signal, handler):
        """Run ``handler`` whenever this entry sends ``signal``."""

        @callback
        def changed(entry_id):
            if entry_id == self.entry.entry_id:
                handler()

        self.async_on_remove(async_dispatcher_connect(self.hass, signal, changed))


class UnitDoorbellEvent(UnitEntity, EventEntity):
    """A visitor rang at this outdoor unit."""

    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_translation_key = "doorbell_event"

    def __init__(self, entry, unit, rings):
        super().__init__(entry, unit, "doorbell")
        self._attr_event_types = [DoorbellEventType.RING]
        self._rings = rings
        self._last_ring_at = None
        self._last_call_id = None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        # The last ring survives a restart: Home Assistant restores the
        # event, but these attributes are the entity's own.
        state = await self.async_get_last_state()
        if state is not None and self._last_ring_at is None:
            ring_at = state.attributes.get("last_ring_at")
            call_id = state.attributes.get("call_id")
            self._last_ring_at = (
                ring_at if isinstance(ring_at, str) and ring_at else None
            )
            self._last_call_id = call_id if isinstance(call_id, str) else None
        unit_id = self.unit_id
        self._rings.listeners[unit_id] = self._ring
        self.async_on_remove(lambda: self._rings.listeners.pop(unit_id, None))
        if (call := self._rings.take_waiting(unit_id)) is not None:
            self._ring(call)

    @callback
    def _ring(self, call):
        registry = self._calls
        self._last_call_id = call.call_id
        self._last_ring_at = dt_util.utcnow().isoformat()
        report(
            self,
            "doorbell_pressed",
            DoorbellEventType.RING,
            {
                "call_id": call.call_id,
                "unit": self.unit_id,
                "unit_name": (
                    registry.unit_name(self.unit_id)
                    if registry is not None
                    else self._unit.name or None
                ),
                "attribution": call.attribution,
            },
        )

    @property
    def extra_state_attributes(self):
        hass = getattr(self, "hass", None)
        camera = (
            er.async_get(hass).async_get_entity_id(
                "camera", DOMAIN, live_camera_unique_id(self.entry)
            )
            if hass
            else None
        )
        return {
            "call_id": self._last_call_id,
            "last_ring_at": self._last_ring_at,
            "camera_entity_id": camera,
        }


class UnitCallOutcome(UnitEntity, EventEntity):
    """How a call of this outdoor unit went: answered, ended or missed."""

    _attr_translation_key = "call_outcome"

    def __init__(self, entry, unit, outcomes):
        super().__init__(entry, unit, "call_outcome")
        self._outcomes = outcomes
        self._attr_event_types = ["answered", "ended"]
        if outcomes.journal is not None:
            self._attr_event_types.append("missed")

    @property
    def available(self):
        return self._outcomes.live

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        unit_id, listeners = self.unit_id, self._outcomes.listeners
        listeners[unit_id] = self
        self.async_on_remove(lambda: listeners.pop(unit_id, None))

    @callback
    def outcome(self, trigger, event_type, fields):
        report(self, trigger, event_type, fields)


class UnitCallSensor(UnitEntity, SensorEntity):
    """What this outdoor unit is doing: idle, ringing, answered or viewing."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = CALL_STATES
    _attr_translation_key = "call"

    def __init__(self, entry, unit):
        super().__init__(entry, unit, "call")

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._listen(SIGNAL_CALLS_CHANGED, self.async_write_ha_state)
        if (stream := self.coordinator.door_stream) is not None:
            # A view starts and ends in the door stream, not in the registry.
            stream.listeners.add(self.async_write_ha_state)
            self.async_on_remove(
                lambda: stream.listeners.discard(self.async_write_ha_state)
            )

    @property
    def native_value(self):
        return unit_state(self.entry, self.unit_id)[0]

    @property
    def extra_state_attributes(self):
        call = unit_call(self.entry, self.unit_id)
        return {
            "call_id": call.call_id if call is not None else None,
            "attribution": call.attribution if call is not None else None,
        }


class UnitDoorButton(UnitEntity, ButtonEntity):
    """Opens the lock of this outdoor unit."""

    # The card finds a door button by this key.
    _attr_translation_key = "door"

    def __init__(self, entry, unit):
        super().__init__(entry, unit, "door")
        self._busy = False
        lock = self.lock
        # Door unlock without a name, and for a lock with the unit's own
        # name: the displayed name starts with the unit's.
        if lock is not None and lock.name and lock.name != unit.name:
            self._attr_name = lock.name

    @property
    def _known(self):
        registry = self._calls
        return (
            registry.units.get(self.unit_id, self._unit)
            if registry is not None
            else self._unit
        )

    @property
    def lock(self):
        if not self.coordinator.last_update_success:
            return None
        return unit_lock(self.coordinator.data, self._known)

    @property
    def available(self):
        return super().available and self.lock is not None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._listen(SIGNAL_OUTDOOR_UNITS_CHANGED, self.async_write_ha_state)

    @property
    def extra_state_attributes(self):
        """The same for every unit: its lock's bus address and that lock's name, else the unit's."""
        unit = self._known
        lock = self.lock
        coordinator = self.coordinator
        return {
            "unit_id": self.unit_id,
            "on_demand_supported": bool(
                coordinator.door_stream is not None
                and coordinator.last_update_success
                and entrance_supported(coordinator.data)
                and view_unit(self.entry, self.unit_id) is not None
            ),
            "lock_address": lock.address if lock is not None else unit.lock_where,
            "lock_name": (lock.name if lock is not None else None) or unit.name or None,
        }

    async def async_press(self):
        lock = self.lock
        if self._busy or lock is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="control_busy"
            )
        self._busy = True
        try:
            await press_target(self.hass, self.entry, lock)
        finally:
            self._busy = False


class UnitUnlocks:
    """Fires the door event of the unit whose lock the bus feed reports pressed."""

    def __init__(self, entry):
        self.entry = entry
        # Unit id -> the callback of its door event entity.
        self.listeners = {}

    @callback
    def received(self, kind, data=None):
        if kind != "door_unlock_started":
            return
        lock = next(
            (
                target
                for target in self.entry.runtime_data.data.targets
                if target.kind == "BNDL" and target.address == data["address"]
            ),
            None,
        )
        unit_id = door_lock_unit(self.entry, lock) if lock is not None else None
        if (listener := self.listeners.get(unit_id)) is not None:
            listener(data)

    @callback
    def lost(self):
        """Nothing is kept from one press to the next."""


class UnitDoorEvent(UnitEntity, EventEntity):
    """This outdoor unit's door was opened, by whatever asked for it.

    It is the request to the lock; the door contact reports the door itself.
    """

    _attr_translation_key = "door"

    def __init__(self, entry, unit, unlocks):
        super().__init__(entry, unit, "door_event")
        self._attr_event_types = [DOOR_OPENED]
        self._unlocks = unlocks

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        unit_id = self.unit_id
        self._unlocks.listeners[unit_id] = self._opened
        self.async_on_remove(lambda: self._unlocks.listeners.pop(unit_id, None))

    @callback
    def _opened(self, press):
        if hidden("door_unlock_started", press, self.entry.options):
            return
        # call_id is set while the unit has a live call.
        call = unit_call(self.entry, self.unit_id)
        report(
            self,
            "door_unlock_started",
            DOOR_OPENED,
            {
                "call_id": call.call_id if call is not None else None,
                "source": press["source"],
            },
        )


class UnitDoorContact(UnitEntity, BinarySensorEntity):
    """This outdoor unit's door contact: on while the door is open.

    The state is that of the unit's last door frame; it is unknown after a
    restart and after the station stopped answering, until the next frame.
    """

    _attr_device_class = BinarySensorDeviceClass.DOOR
    _attr_translation_key = "door_contact"

    def __init__(self, entry, unit):
        super().__init__(entry, unit, "door_contact")

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._listen(SIGNAL_DOORS_CHANGED, self.async_write_ha_state)

    @property
    def is_on(self):
        registry = self._calls
        state = registry.doors.get(self.unit_id) if registry is not None else None
        return None if state is None else state == "open"


@callback
def _async_track_door_contacts(hass, entry, async_add_entities, domain, key, build):
    """Add an entity for every unit a door frame named, now or before a restart."""
    coordinator = entry.runtime_data
    added = set()

    def has_contact(registry, unit_id):
        if unit_id in registry.doors:
            return True
        # A contact of before the restart: its entity is registered.
        entities = er.async_get(hass)
        known = entities.async_get_entity_id(
            domain, DOMAIN, unit_unique_id(entry, unit_id, key)
        )
        item = entities.async_get(known) if known else None
        return item is not None and item.config_entry_id == entry.entry_id

    @callback
    def discover(entry_id=None):
        registry = entry_call_registry(entry)
        if entry_id not in (None, entry.entry_id) or registry is None:
            return
        entities = []
        for unit in registry.units.values():
            if unit.id in added or not has_contact(registry, unit.id):
                continue
            added.add(unit.id)
            async_register_unit_device(hass, entry, unit)
            entities.append(build(unit))
        if entities:
            async_add_entities(entities)

    @callback
    def polled():
        """The station stopped answering: a door frame may have been missed."""
        registry = entry_call_registry(entry)
        if (
            coordinator.last_update_success
            or registry is None
            or not any(registry.doors.values())
        ):
            return
        for unit_id in registry.doors:
            registry.doors[unit_id] = None
        async_dispatcher_send(hass, SIGNAL_DOORS_CHANGED, entry.entry_id)

    entry.async_on_unload(coordinator.async_add_listener(polled))
    for signal in (SIGNAL_DOORS_CHANGED, SIGNAL_OUTDOOR_UNITS_CHANGED):
        entry.async_on_unload(async_dispatcher_connect(hass, signal, discover))
    discover()


@callback
def _async_when_calls_heard(entry, start):
    """Run ``start`` once the agent relays the station's call frames."""
    coordinator = entry.runtime_data
    started = False

    @callback
    def discover():
        nonlocal started
        if (
            not started
            and coordinator.last_update_success
            and coordinator.data.mqtt_call_events
        ):
            started = True
            start()

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


@callback
def async_setup_unit_events(hass, entry, async_add_entities):
    """Every outdoor unit's doorbell event and call outcome, also of a unit
    that first rings later, and the door event of every unit with a lock."""
    rings = UnitRings(entry)
    unlocks = UnitUnlocks(entry)

    def door_event(unit, lock):
        # The lock's own event, of before a unit was known at its address.
        _retire(hass, entry, "event", module_door_event_id(entry, lock))
        return [UnitDoorEvent(entry, unit, unlocks)]

    @callback
    def start():
        entry.async_on_unload(
            async_dispatcher_connect(hass, SIGNAL_RING_UPDATED, rings.calls_changed)
        )
        feed = entry.runtime_data.feed
        feed.listeners.add(unlocks)
        entry.async_on_unload(lambda: feed.listeners.discard(unlocks))
        outcomes = CallOutcomes(entry)
        entry.async_on_unload(outcomes.start())
        async_track_outdoor_units(
            hass,
            entry,
            async_add_entities,
            lambda unit: [
                UnitDoorbellEvent(entry, unit, rings),
                UnitCallOutcome(entry, unit, outcomes),
            ],
        )
        _async_track_unit_locks(
            hass,
            entry,
            async_add_entities,
            door_event,
        )

    _async_when_calls_heard(entry, start)


@callback
def async_setup_unit_binary_sensors(hass, entry, async_add_entities):
    """The door contact of every outdoor unit a door frame named."""
    _async_track_door_contacts(
        hass,
        entry,
        async_add_entities,
        "binary_sensor",
        "door_contact",
        lambda unit: UnitDoorContact(entry, unit),
    )


@callback
def async_setup_unit_sensors(hass, entry, async_add_entities):
    """Every outdoor unit's call sensor."""

    @callback
    def start():
        async_track_outdoor_units(
            hass, entry, async_add_entities, lambda unit: [UnitCallSensor(entry, unit)]
        )

    _async_when_calls_heard(entry, start)


@callback
def _async_track_unit_locks(hass, entry, async_add_entities, build):
    """Add ``build(unit, lock)`` for every outdoor unit the inventory has a lock for."""
    coordinator = entry.runtime_data
    added = set()

    @callback
    def discover(entry_id=None):
        registry = entry_call_registry(entry)
        if (
            entry_id not in (None, entry.entry_id)
            or registry is None
            or not coordinator.last_update_success
        ):
            return
        entities = []
        for unit in registry.units.values():
            if unit.id in added:
                continue
            if (lock := unit_lock(coordinator.data, unit)) is None:
                continue
            added.add(unit.id)
            async_register_unit_device(hass, entry, unit)
            entities.extend(build(unit, lock))
        if entities:
            async_add_entities(entities)

    entry.async_on_unload(coordinator.async_add_listener(discover))
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, discover)
    )
    discover()


@callback
def async_setup_unit_buttons(hass, entry, async_add_entities):
    """The door button of every outdoor unit the inventory has a lock for."""

    def build(unit, lock):
        # The lock's own button, of before a unit was known at its address.
        _retire(
            hass, entry, "button", f"{entry.unique_id}_{lock.kind}_{lock.module_id}"
        )
        return [UnitDoorButton(entry, unit)]

    _async_track_unit_locks(hass, entry, async_add_entities, build)
