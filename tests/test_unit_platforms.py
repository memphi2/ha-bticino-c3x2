"""Doorbell event, call sensor and door button of one outdoor unit."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import translated
from homeassistant import core
from homeassistant.helpers.dispatcher import async_dispatcher_send

from custom_components.bticino_c3x2 import unit_entity, unit_platforms
from custom_components.bticino_c3x2.api import CALL_EVENT_TOPIC
from custom_components.bticino_c3x2.call_registry import (
    SIGNAL_CALLS_CHANGED,
    SIGNAL_DOORS_CHANGED,
    SIGNAL_OUTDOOR_UNITS_CHANGED,
    SIGNAL_RING_UPDATED,
    CallRegistry,
)
from custom_components.bticino_c3x2.session_diagnostics import SessionDiagnostics
from custom_components.bticino_c3x2.targets import Target

IDENTITY = "00:11:22:33:44:55"
RING = "*8*1#1#4#21*11##"
ANSWER = "*8*2#1#4*11##"
IDLE = "*#8**35*0*0*0##"
GATE = Target("BNEU", "unit-20", "Gate", "20")
GARDEN = Target("BNEU", "unit-21", "Garden", "21")
GATE_LOCK = Target("BNDL", "lock-20", "Gate lock", "20")
LIGHT = Target("BNSL", "light-17", "Hall", "17")


def caller(where, mode=4):
    return f"*8*9#1#{mode}*{where}##"


def status(*targets, units=(GATE, GARDEN), events=True):
    return SimpleNamespace(
        targets=targets,
        outdoor_units=units,
        mqtt_call_events=events,
        firmware="1.2.1",
        raw={"capabilities": []},
    )


class Station:
    """A loaded entry with its registry, as the platforms see it."""

    def __init__(self, hass, data):
        self.hass = hass
        self.polled = []
        self.unload = []
        self.entry = SimpleNamespace(
            entry_id="entry",
            unique_id=IDENTITY,
            data={},
            options={},
            async_on_unload=self.unload.append,
        )

        def update_entry(entry, *, data):
            entry.data = data

        hass.config_entries = SimpleNamespace(async_update_entry=update_entry)
        self.registry = CallRegistry(hass, self.entry)
        self.registry.set_status(data)
        self.coordinator = self.entry.runtime_data = SimpleNamespace(
            data=data,
            last_update_success=True,
            door_stream=None,
            units=self.registry,
            feed=SimpleNamespace(
                listeners=set(), ready=True, sessions=SessionDiagnostics()
            ),
            async_add_listener=self._listen,
        )

    def _listen(self, listener):
        self.polled.append(listener)
        return lambda: self.polled.remove(listener)

    def poll(self, data=None, success=True):
        """One status read, as the coordinator reports it."""
        if data is not None:
            self.registry.set_status(data)
            self.coordinator.data = data
        self.coordinator.last_update_success = success
        for listener in tuple(self.polled):
            listener()

    async def add(self, entity, last_state=None):
        entity.hass = self.hass
        entity.async_write_ha_state = Mock()
        entity.async_get_last_state = AsyncMock(return_value=last_state)
        await entity.async_added_to_hass()
        return entity


def exercise(tmp_path, body, data=None):
    async def run():
        hass = core.HomeAssistant(str(tmp_path))
        station = Station(hass, data or status(GATE_LOCK))
        try:
            await body(station)
        finally:
            station.registry.close()
            await hass.async_stop(force=True)

    asyncio.run(asyncio.wait_for(run(), 10))


@pytest.fixture(autouse=True)
def registries(monkeypatch):
    """No device registry; the entity registry knows the live camera and a lock button."""
    removed = []
    known = {
        ("camera", f"{IDENTITY.replace(':', '-')}_live_self_view"): "camera.door",
        ("button", f"{IDENTITY}_BNDL_lock-20"): "button.gate_lock",
        ("event", f"{IDENTITY}_BNDL_lock-20_door_event"): "event.gate_lock",
    }
    entities = SimpleNamespace(
        async_get_entity_id=lambda domain, _platform, unique: known.get(
            (domain, unique)
        ),
        async_get=lambda _id: SimpleNamespace(config_entry_id="entry"),
        async_remove=removed.append,
    )
    monkeypatch.setattr(unit_platforms.er, "async_get", lambda _hass: entities)
    for module in (unit_entity, unit_platforms):
        monkeypatch.setattr(module, "async_register_unit_device", Mock())
    return SimpleNamespace(removed=removed, known=known)


def fired(entity):
    """The attributes of the entity's last event, None before the first."""
    attributes = entity.state_attributes
    return attributes if attributes["event_type"] else None


def test_doorbell_fires_once_for_the_unit_the_ring_names(tmp_path):
    async def body(station):
        entry, registry, hass = station.entry, station.registry, station.hass
        rings = unit_platforms.UnitRings(entry)
        station.unload.append(
            unit_platforms.async_dispatcher_connect(
                hass, SIGNAL_RING_UPDATED, rings.calls_changed
            )
        )
        gate = await station.add(
            unit_platforms.UnitDoorbellEvent(entry, registry.unit("20"), rings)
        )
        garden = await station.add(
            unit_platforms.UnitDoorbellEvent(entry, registry.unit("21"), rings)
        )
        assert gate.unique_id == f"{IDENTITY}_unit_20_doorbell"
        assert gate.translation_key == "doorbell_event"
        assert gate.event_types == ["ring"] and gate.device_class == "doorbell"
        assert gate.extra_state_attributes == {
            "call_id": None,
            "last_ring_at": None,
            "camera_entity_id": "camera.door",
        }

        # While the ring waits for its caller frame nobody's doorbell fires.
        registry.frame(RING, "e-1")
        assert fired(gate) is None and fired(garden) is None
        # A changed call of another entry is not this station's.
        async_dispatcher_send(hass, SIGNAL_RING_UPDATED, "other")
        assert fired(gate) is None
        registry.frame(caller("21"))
        assert fired(gate) is None
        assert fired(garden) == {
            "event_type": "ring",
            "call_id": "e-1",
            "unit": "21",
            "unit_name": "Garden",
            "attribution": "caller_frame",
        }
        assert garden.extra_state_attributes["call_id"] == "e-1"
        assert garden.extra_state_attributes["last_ring_at"]
        garden.async_write_ha_state.assert_called_once()
        # The same frame again, the answer and the end ring nobody again.
        for frame in (caller("21"), RING, ANSWER, IDLE):
            registry.frame(frame, "e-1")
        garden.async_write_ha_state.assert_called_once()
        assert fired(gate) is None

        # No caller frame: the default unit stands in, and the unit a late
        # caller frame names rings as well.
        registry.frame(RING, "e-2")
        registry._fallback()
        assert fired(gate)["attribution"] == "default_fallback"
        assert fired(gate)["call_id"] == "e-2"
        garden.async_write_ha_state.assert_called_once()
        registry.frame(caller("21"))
        assert fired(garden)["call_id"] == "e-2"
        assert garden.async_write_ha_state.call_count == 2
        gate.async_write_ha_state.assert_called_once()
        registry.frame(IDLE)

        # A ring without a call id is a ring all the same.
        registry.frame(RING)
        registry.frame(caller("20"))
        assert fired(gate)["call_id"] is None
        assert fired(gate)["attribution"] == "caller_frame"
        assert gate.async_write_ha_state.call_count == 2

    exercise(tmp_path, body)


def test_ring_of_a_unit_without_entity_waits_for_it(tmp_path):
    async def body(station):
        entry, registry = station.entry, station.registry
        rings = unit_platforms.UnitRings(entry)
        station.unload.append(
            unit_platforms.async_dispatcher_connect(
                station.hass, SIGNAL_RING_UPDATED, rings.calls_changed
            )
        )
        # The caller frame names a unit the station had not stored.
        registry.frame(RING, "e-1")
        registry.frame(caller("23"))
        assert rings.waiting == {"23"}
        seen = await station.add(
            unit_platforms.UnitDoorbellEvent(entry, registry.unit("23"), rings),
            SimpleNamespace(attributes={"last_ring_at": "then", "call_id": "old"}),
        )
        assert fired(seen) == {
            "event_type": "ring",
            "call_id": "e-1",
            "unit": "23",
            "unit_name": None,
            "attribution": "caller_frame",
        }
        assert rings.waiting == set() and rings.take_waiting("23") is None
        registry.frame(IDLE)

        # A ring that ended before the entity was added is not fired late.
        registry.frame(RING, "e-2")
        registry.frame(caller("24"))
        assert rings.waiting == {"24"}
        registry.frame(IDLE)
        late = await station.add(
            unit_platforms.UnitDoorbellEvent(entry, registry.unit("24"), rings),
            SimpleNamespace(attributes={"last_ring_at": "then", "call_id": 7}),
        )
        assert fired(late) is None
        # The last ring of before the restart is kept; a malformed id is not.
        assert late.extra_state_attributes["last_ring_at"] == "then"
        assert late.extra_state_attributes["call_id"] is None

        # Removed, the entity no longer listens: its ring waits again.
        for remove in tuple(late._on_remove or ()):
            remove()
        registry.frame(RING, "e-3")
        registry.frame(caller("24"))
        assert rings.waiting == {"24"} and fired(late) is None
        # Another unit is named for the same ring: the first one's is dropped.
        registry.frame(caller("23"))
        assert rings.take_waiting("24") is None
        assert fired(seen)["call_id"] == "e-3"

    exercise(tmp_path, body)


def test_call_sensor_follows_its_unit_only(tmp_path):
    async def body(station):
        entry, registry = station.entry, station.registry
        shown = set()
        stream = station.coordinator.door_stream = SimpleNamespace(
            listeners=set(), shows=lambda unit_id: unit_id in shown
        )
        gate = await station.add(
            unit_platforms.UnitCallSensor(entry, registry.unit("20"))
        )
        garden = await station.add(
            unit_platforms.UnitCallSensor(entry, registry.unit("21"))
        )
        assert gate.unique_id == f"{IDENTITY}_unit_20_call"
        assert gate.translation_key == "call" and gate.device_class == "enum"
        assert gate.options == ["idle", "ringing", "answered", "viewing"]
        idle = {"call_id": None, "attribution": None}
        assert (gate.native_value, gate.extra_state_attributes) == ("idle", idle)

        # A ring nobody is named for yet is no unit's.
        registry.frame(RING, "e-1")
        assert (gate.native_value, garden.native_value) == ("idle", "idle")
        registry.frame(caller("21"))
        assert gate.native_value == "idle" and gate.extra_state_attributes == idle
        assert garden.native_value == "ringing"
        assert garden.extra_state_attributes == {
            "call_id": "e-1",
            "attribution": "caller_frame",
        }
        registry.frame("*8*2#1#4*21##")
        registry.frame("*8*2#1#2*11##")
        assert garden.native_value == "ringing"
        registry.frame(ANSWER)
        assert garden.native_value == "answered"
        assert garden.extra_state_attributes["call_id"] == "e-1"
        writes = garden.async_write_ha_state.call_count
        assert writes == gate.async_write_ha_state.call_count == 3
        # Another entry's call does not write this station's state.
        async_dispatcher_send(station.hass, SIGNAL_CALLS_CHANGED, "other")
        assert garden.async_write_ha_state.call_count == writes
        registry.frame(IDLE)
        assert (garden.native_value, garden.extra_state_attributes) == ("idle", idle)

        # A view Home Assistant opened is the viewed unit's, without a call.
        shown.add("20")
        for listener in tuple(stream.listeners):
            listener()
        assert (gate.native_value, gate.extra_state_attributes) == ("viewing", idle)
        assert garden.native_value == "idle"
        assert gate.async_write_ha_state.call_count == writes + 2
        # The ring of a unit wins over what the stream shows.
        registry.frame(RING, "e-2")
        registry.frame(caller("20"))
        assert gate.native_value == "ringing"
        registry.frame(IDLE)
        shown.clear()

        # A station that stopped answering: the entity is unavailable, and
        # written once for the change, not with every read.
        assert gate.available
        station.poll(success=False)
        station.poll(success=False)
        assert not gate.available
        assert gate.async_write_ha_state.call_count == writes + 6
        station.poll()
        assert gate.available
        assert gate.async_write_ha_state.call_count == writes + 7
        for remove in tuple(gate._on_remove or ()):
            remove()
        assert stream.listeners == {garden.async_write_ha_state}

    exercise(tmp_path, body)


def test_a_units_lock_is_the_inventory_lock_at_its_address():
    def unit(where, lock_where=None):
        return SimpleNamespace(where=where, lock_where=lock_where or where)

    behind = Target("BNDL", "lock-20-2", "Flat lock", "20#2")
    other = Target("BNDL", "lock-20-3", "Other lock", "20#3")
    lock = unit_platforms.unit_lock
    assert lock(status(GATE_LOCK, LIGHT), unit("20")) == GATE_LOCK
    # A unit behind an interface opens the lock at its plain address.
    assert lock(status(GATE_LOCK), unit("20#2", "20")) == GATE_LOCK
    # Its own lock wins over the one at the plain address.
    assert lock(status(GATE_LOCK, behind), unit("20#2", "20")) == behind
    assert lock(status(GATE_LOCK, behind), unit("20")) == GATE_LOCK
    assert lock(status(behind), unit("20")) == behind
    # Refused: no lock there, another kind at the address, and two locks
    # that fit equally.
    assert lock(status(GATE_LOCK), unit("21")) is None
    assert lock(status(Target("BNSL", "light-20", "Light", "20")), unit("20")) is None
    assert lock(status(behind, other), unit("20")) is None
    assert lock(SimpleNamespace(), unit("20")) is None


def test_door_button_opens_its_units_lock(tmp_path, monkeypatch):
    async def body(station):
        entry, registry = station.entry, station.registry
        pressed = []
        started, finish = asyncio.Event(), asyncio.Event()

        async def press(hass, pressed_entry, target):
            pressed.append((pressed_entry, target))
            started.set()
            await finish.wait()

        monkeypatch.setattr(unit_platforms, "press_target", press)
        gate = await station.add(
            unit_platforms.UnitDoorButton(entry, registry.unit("20"))
        )
        assert gate.unique_id == f"{IDENTITY}_unit_20_door"
        # The card finds a door button by this key; its icon is the key's.
        assert gate.translation_key == "door" and gate.icon is None
        # The lock's name, as it differs from the unit's.
        assert gate.name == "Gate lock" and gate.available
        assert gate.extra_state_attributes == {
            "unit_id": "20",
            "on_demand_supported": False,
            "lock_address": "20",
            "lock_name": "Gate lock",
        }
        assert unit_platforms.door_lock_unit(entry, GATE_LOCK) == "20"
        assert unit_platforms.door_lock_unit(entry, LIGHT) is None
        assert unit_platforms.door_lock_unit(entry, GATE) is None

        first = asyncio.create_task(gate.async_press())
        await started.wait()
        # A second press while the first is on its way is refused, not queued.
        with translated.refused("control_busy"):
            await gate.async_press()
        finish.set()
        await first
        assert pressed == [(entry, GATE_LOCK)]

        # The station stopped answering, then the inventory lost the lock:
        # nothing is sent.
        station.poll(success=False)
        assert not gate.available
        with translated.refused("control_busy"):
            await gate.async_press()
        station.poll(status(LIGHT))
        assert not gate.available
        assert gate.extra_state_attributes["lock_name"] == "Gate"
        with translated.refused("control_busy"):
            await gate.async_press()
        assert unit_platforms.door_lock_unit(entry, GATE_LOCK) is None
        assert pressed == [(entry, GATE_LOCK)]

        # A lock named as its unit keeps the translated name.
        same = Target("BNDL", "lock-21", "Garden", "21")
        station.poll(status(same))
        garden = unit_platforms.UnitDoorButton(entry, registry.unit("21"))
        assert not hasattr(garden, "_attr_name")
        assert garden.extra_state_attributes["lock_name"] == "Garden"

    exercise(tmp_path, body)


def test_units_get_their_entities_when_the_station_reports_them(tmp_path, registries):
    async def body(station):
        entry, hass = station.entry, station.hass
        added = []

        def add(entities):
            added.extend(entities)

        def kinds():
            return sorted((type(e).__name__, e.unit_id) for e in added)

        unit_platforms.async_setup_unit_events(hass, entry, add)
        unit_platforms.async_setup_unit_sensors(hass, entry, add)
        unit_platforms.async_setup_unit_buttons(hass, entry, add)
        # Without relayed call frames no unit has a doorbell or a call; a
        # unit without a lock has no door button.
        assert added == [] and registries.removed == []
        station.poll(status(units=(GATE, GARDEN)))
        assert kinds() == [
            ("UnitCallOutcome", "20"),
            ("UnitCallOutcome", "21"),
            ("UnitCallSensor", "20"),
            ("UnitCallSensor", "21"),
            ("UnitDoorbellEvent", "20"),
            ("UnitDoorbellEvent", "21"),
        ]
        # A unit with a lock gets its door button and door event.
        station.poll(status(GATE_LOCK, LIGHT))
        assert ("UnitDoorButton", "20") in kinds()
        assert ("UnitDoorEvent", "20") in kinds() and len(added) == 8
        # The lock's own button and door event are replaced by the unit's.
        replaced = ["event.gate_lock", "button.gate_lock"]
        assert sorted(registries.removed) == sorted(replaced)
        station.poll(status(GATE_LOCK, LIGHT))
        assert len(added) == 8 and len(registries.removed) == 2

        # A unit that first rings gets its doorbell and call, and its ring.
        rings = next(e for e in added if e.unit_id == "20" and hasattr(e, "_rings"))
        station.registry.frame(RING, "e-1")
        station.registry.frame(caller("23"))
        assert ("UnitDoorbellEvent", "23") in kinds()
        assert ("UnitCallOutcome", "23") in kinds()
        assert ("UnitCallSensor", "23") in kinds() and len(added) == 11
        assert rings._rings.waiting == {"23"}
        # Another entry's units add nothing here.
        async_dispatcher_send(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, "other")
        assert len(added) == 11
        for remove in station.unload:
            remove()

    exercise(tmp_path, body, status(units=(GATE, GARDEN), events=False))


def test_door_contact_follows_the_frames_of_its_unit(tmp_path, registries):
    async def body(station):
        entry, hass, registry = station.entry, station.hass, station.registry
        # Unit 21's contact was seen before the restart: its entity is registered.
        registries.known[("binary_sensor", f"{IDENTITY}_unit_21_door_contact")] = (
            "binary_sensor.garden_door"
        )
        added = []

        def kinds():
            return sorted((type(e).__name__, e.unit_id) for e in added)

        unit_platforms.async_setup_unit_binary_sensors(hass, entry, added.extend)
        assert kinds() == [("UnitDoorContact", "21")]
        garden = await station.add(added[0])
        assert garden.unique_id == f"{IDENTITY}_unit_21_door_contact"
        assert garden.translation_key == "door_contact"
        assert garden.device_class == "door" and garden.is_on is None

        # Refused: no address, another action, a malformed frame, and an
        # address behind an interface of a unit known by its plain address.
        for refused in ("*8*66*##", "*8*67*20##", "*8*66*20#", "*8*66*20#2##", 66):
            registry.frame(refused)
        assert registry.doors == {} and len(added) == 1

        # The frame's address names the unit whose door opened.
        registry.frame("*8*66*20##")
        assert kinds() == [("UnitDoorContact", "20"), ("UnitDoorContact", "21")]
        contact = await station.add(next(e for e in added if e.unit_id == "20"))
        assert contact.is_on is True and garden.is_on is None

        # The same frame again changes nothing; then the door closes.
        registry.frame("*8*66*20##")
        registry.frame("*8*65*20##")
        assert contact.is_on is False
        assert contact.async_write_ha_state.call_count == 1
        # Another entry's doors are not this station's.
        async_dispatcher_send(hass, SIGNAL_DOORS_CHANGED, "other")
        assert contact.async_write_ha_state.call_count == 1

        # Another unit's door is its own. A lock at an address without an
        # outdoor unit adds no unit and moves no lock.
        units = list(registry.table.items)
        registry.frame("*8*66*21##")
        registry.frame("*8*66*4##")
        assert (contact.is_on, garden.is_on) == (False, True)
        assert registry.doors == {"20": "closed", "21": "open"}
        assert registry.table.items == units and len(added) == 2

        # The station stopped answering: a frame may be missed, so no state
        # is known until the next one.
        station.poll(success=False)
        assert not contact.available
        assert (contact.is_on, garden.is_on) == (None, None)
        station.poll()
        assert contact.available and contact.is_on is None
        registry.frame("*8*66*20##")
        assert contact.is_on is True
        for remove in station.unload:
            remove()

    exercise(tmp_path, body)


def test_door_event_fires_with_every_press_of_its_units_lock(tmp_path):
    garage = Target("BNDL", "lock-4", "Garage", "4")

    async def body(station):
        entry, hass, registry = station.entry, station.hass, station.registry
        feed = entry.runtime_data.feed
        added = []
        unit_platforms.async_setup_unit_events(hass, entry, added.extend)
        # Of the units only Gate has a lock, and with it a door event.
        doors = [e for e in added if isinstance(e, unit_platforms.UnitDoorEvent)]
        assert [door.unit_id for door in doors] == ["20"]
        event = await station.add(doors[0])
        assert event.unique_id == f"{IDENTITY}_unit_20_door_event"
        assert event.translation_key == "door" and event.event_types == ["opened"]

        def report(kind, address, source="bus"):
            for listener in tuple(feed.listeners):
                listener.received(kind, {"source": source, "address": address})

        # A lock of no unit, a stair light and a door contact open nothing.
        report("door_unlock_started", "4")
        report("stair_light", "20")
        for listener in tuple(feed.listeners):
            listener.received("door_opened", "20")
        assert fired(event) is None
        # The filter hides a press without a local request, and only the door's.
        entry.options = {"local_door_events_only": True}
        report("door_unlock_started", "20")
        assert fired(event) is None
        # Without it a press of the unit's lock opens its door, whoever pressed it.
        entry.options = {"local_light_events_only": True}
        seen = []
        hass.bus.async_listen(CALL_EVENT_TOPIC, lambda e: seen.append(e.data))
        report("door_unlock_started", "20")
        assert fired(event) == {
            "event_type": "opened",
            "call_id": None,
            "source": "bus",
        }
        # Opened during the unit's ring, the event carries the call; a local
        # request passes the filter.
        entry.options = {"local_door_events_only": True}
        registry.frame(RING, "e-1")
        registry.frame(caller("20"))
        report("door_unlock_started", "20", "agent")
        assert fired(event) == {
            "event_type": "opened",
            "call_id": "e-1",
            "source": "agent",
        }
        assert event.async_write_ha_state.call_count == 2
        # The entity is in no device registry here: no bus event without a device.
        await hass.async_block_till_done()
        assert not seen
        # Removed, the entity no longer fires; unloaded, nothing listens.
        for remove in tuple(event._on_remove or ()):
            remove()
        report("door_unlock_started", "20")
        assert event.async_write_ha_state.call_count == 2
        for remove in station.unload:
            remove()
        assert feed.listeners == set()

    exercise(tmp_path, body, status(GATE_LOCK, garage))
