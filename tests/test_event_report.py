"""One report fires the entity, the bus event and the cards' list."""

from types import SimpleNamespace
from unittest.mock import Mock

from custom_components.bticino_c3x2.event_report import EventLog, report


def station(log):
    fired = []
    hass = SimpleNamespace(
        bus=SimpleNamespace(async_fire=lambda topic, data: fired.append((topic, data))),
    )
    entity = SimpleNamespace(
        hass=hass,
        entry=SimpleNamespace(runtime_data=SimpleNamespace(event_log=log)),
        entity_id="event.door",
        state="2026-01-01T00:00:00+00:00",
        device_entry=SimpleNamespace(id="device"),
        _trigger_event=Mock(),
        async_write_ha_state=Mock(),
    )
    return entity, fired


def test_report_reaches_the_entity_the_bus_and_the_list():
    log = EventLog()
    entity, fired = station(log)
    report(entity, "door_unlock_started", "opened", {"call_id": None, "source": "bus"})
    # The entity keeps an attribute without a value; the others leave it out.
    entity._trigger_event.assert_called_once_with(
        "opened", {"call_id": None, "source": "bus"}
    )
    entity.async_write_ha_state.assert_called_once_with()
    assert fired == [
        (
            "bticino_c3x2_call",
            {
                "device_id": "device",
                "type": "door_unlock_started",
                "event_type": "opened",
                "source": "bus",
            },
        )
    ]
    assert list(log.recent) == [
        {
            "at": entity.state,
            "entity_id": "event.door",
            "event_type": "opened",
            "source": "bus",
        }
    ]


def test_an_unlisted_event_and_an_entity_without_device():
    log = EventLog()
    entity, fired = station(log)
    report(entity, "doorbell_pressed", "ring", {"source": "entrance"}, listed=False)
    assert not log.recent and len(fired) == 1
    # Not in the device registry yet, or of an entry that is being unloaded.
    entity.device_entry = None
    entity.entry.runtime_data.event_log = None
    report(entity, "stair_light", "activated", {"address": "11", "source": "bus"})
    assert not log.recent and len(fired) == 1
    assert entity._trigger_event.call_count == 2
