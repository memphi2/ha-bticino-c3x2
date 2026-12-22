"""Station time, exact targets and replay boundaries for local action filters."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.bticino_c3x2 import api, floor_bus
from custom_components.bticino_c3x2 import event as station_events
from custom_components.bticino_c3x2.action_events import FILTERS, ActionEvents, hidden
from custom_components.bticino_c3x2.targets import Target

LOCK = Target("BNDL", "gate", "Gate", "20#2")
LIGHT = Target("BNVL", "hall", "Hall", "11")
STATUS = api.with_modules(api.Status({}, "id", "1.2.1", "0.3.0"), (LOCK, LIGHT))
DOOR = "*8*19*20#2##"
LAMP = "*8*21*11##"


def send(events, kind, stamp, frame=DOOR, status=STATUS, **data):
    return events.observe(kind, dict(at_ms=stamp, frame=frame, **data), status)


@pytest.mark.parametrize(
    ("request_data", "source"),
    [
        ({"own": True}, "agent"),
        ({"own": False, "panel_form": True}, "station"),
        ({"own": False}, "unknown"),
    ],
)
def test_one_exact_echo(request_data, source):
    events = ActionEvents()
    assert send(events, "request", 10, **request_data) is None
    assert send(events, "frame", 20, "*8*19*20##") is None
    assert send(events, "frame", 21, "*8*20*20#2##") is None
    assert send(events, "frame", 210) == (
        "door_unlock_started",
        {"source": source, "address": "20#2"},
    )
    assert send(events, "frame", 211) is None
    send(events, "request", 215, own=True)
    assert send(events, "frame", 230)[1]["source"] == "agent"


def test_services_conflicts_expiry_and_independent_filters():
    events = ActionEvents()
    filters = {FILTERS["door_unlock_started"]: True}
    send(events, "service", 0, method="lock.setStatus", module="gate")
    send(events, "service", 1, method="light.setStatus", module="hall")
    door = send(events, "frame", 27)
    assert door[1]["source"] == "service" and not hidden(*door, filters)
    assert send(events, "frame", 28, LAMP) == (
        "stair_light_activated",
        {"address": "11", "source": "service"},
    )
    # Past the window a press is the bus's own; each filter hides its own.
    assert hidden(*send(events, "frame", 240), filters)
    lamp = send(events, "frame", 241, LAMP)
    assert lamp[1]["source"] == "bus" and not hidden(*lamp, filters)
    send(events, "request", 300, own=True)
    send(events, "service", 305, method="lock.setStatus", module="gate")
    assert send(events, "frame", 310)[1]["source"] == "unknown"
    send(events, "request", 500, own=True)
    assert hidden(*send(events, "frame", 701), filters)
    send(events, "service", 800, method="lock.setStatus", module="hall")
    assert hidden(
        *send(events, "frame", 805, LAMP), {FILTERS["stair_light_activated"]: True}
    )
    send(events, "request", 810, own=True)
    assert send(events, "frame", 20)[1]["source"] == "bus"


def test_shared_codes_do_not_turn_an_actuator_into_a_door_or_a_lock_into_light():
    events = ActionEvents()
    raw = api.Status({}, "id", "1.2.1", "0.3.0")
    door = Target("BNDL", "other", "Gate", "11")
    assert (
        send(events, "frame", 1, LAMP, status=api.with_modules(raw, (door,)))[0]
        == "door_unlock_started"
    )
    assert (
        send(events, "frame", 2, LAMP, status=api.with_modules(raw, (door, LIGHT)))
        is None
    )
    actuator = Target("BNOT", "button", "Button", "295")
    lock = Target("BNDL", "shared", "Lock", "295")
    assert (
        send(
            events,
            "frame",
            3,
            "*8*19*295##",
            status=api.with_modules(raw, (actuator, lock)),
        )
        is None
    )


def test_replayed_requests_and_frames_never_arm_local_filter(monkeypatch):
    async def stream(last):
        assert last == 10
        yield None, "ready", {"broker": True, "last": 12}
        yield 11, "request", {"at_ms": 1, "frame": DOOR, "own": True}
        yield 12, "frame", {"at_ms": 2, "frame": LAMP}
        yield 13, "frame", {"at_ms": 3, "frame": DOOR}
        yield 14, "request", {"at_ms": 4, "frame": LAMP, "own": True}
        yield 15, "frame", {"at_ms": 5, "frame": LAMP}
        yield 16, "frame", {"frame": "*8*66*11##"}
        yield 17, "request", {"at_ms": 10, "frame": "*8*19*276##", "own": True}
        yield 18, "frame", {"at_ms": 30, "frame": "*8*19*276##"}
        yield 19, "frame", {"at_ms": 40, "frame": "*8*20*276##"}

    async def verify(*args):
        return SimpleNamespace(events=stream)

    monkeypatch.setattr(floor_bus, "verified", verify)
    raw = api.Status(
        {"capabilities": ["mqtt_call_events", "mqtt_door_events"]},
        "id",
        "1.2.1",
        "0.3.0",
    )
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(
            data=api.with_modules(
                raw, (LOCK, LIGHT, Target("BNOT", "aux", "Auxiliary", "276"))
            )
        ),
        options=dict.fromkeys(FILTERS.values(), True),
    )
    seen = []
    asyncio.run(
        floor_bus.observe(
            None, entry, lambda *args: seen.append(args), cursor={"number": 10}
        )
    )
    assert seen == [
        ("ready",),
        ("door_unlock_started", {"address": "20#2", "source": "bus"}),
        ("stair_light_activated", {"address": "11", "source": "agent"}),
        ("activation_executed", {"address": "276", "source": "agent"}),
    ]
    # The replayed request armed nothing: the filter hides that press.
    assert hidden(*seen[1], entry.options) and not hidden(*seen[2], entry.options)


def test_each_press_reaches_its_own_event_entity_through_its_filter(monkeypatch):
    report = Mock()
    monkeypatch.setattr(station_events, "report", report)
    actuator = Target("BNOT", "aux", "Auxiliary", "276")
    raw = api.Status({"capabilities": ["mqtt_call_events"]}, "id", "1.2.1", "0.3.0")
    entry = SimpleNamespace(
        options={FILTERS["stair_light_activated"]: True},
        unique_id="sample",
        entry_id="entry",
    )
    entry.runtime_data = Mock(
        last_update_success=True,
        data=api.with_modules(raw, (LOCK, LIGHT, actuator)),
        equipment_labels={},
        hass=None,
    )
    light = station_events.StairLight(entry)
    press = station_events.ModuleEvent(entry, actuator)
    door = station_events.ModuleEvent(entry, LOCK)
    assert light.event_types == ["activated"]
    assert press.event_types == ["executed"] and door.event_types == ["opened"]
    assert len({light.unique_id, press.unique_id, door.unique_id}) == 3
    # Presses of other modules are among them: a foreign address fires nothing.
    for kind, address in (
        ("stair_light_activated", "11"),
        ("activation_executed", "276"),
        ("activation_executed", "277"),
        ("door_unlock_started", "20#2"),
        ("door_unlock_started", "20"),
    ):
        for source in ("bus", "agent"):
            for entity in (light, press, door):
                entity.received(kind, {"source": source, "address": address})
    assert [call.args for call in report.call_args_list] == [
        # The stair light's filter is on: only the local request is reported.
        (
            light,
            "stair_light_activated",
            "activated",
            {"address": "11", "source": "agent"},
        ),
        (press, "activation_executed", "executed", {"address": "276", "source": "bus"}),
        (
            press,
            "activation_executed",
            "executed",
            {"address": "276", "source": "agent"},
        ),
        (door, "door_unlock_started", "opened", {"call_id": None, "source": "bus"}),
        (door, "door_unlock_started", "opened", {"call_id": None, "source": "agent"}),
    ]
    # A disconnected feed reports nothing.
    report.reset_mock()
    entry.runtime_data.feed.ready = False
    light.received("stair_light_activated", {"source": "agent", "address": "11"})
    report.assert_not_called()


def test_a_module_reports_presses_only_where_no_other_entity_does(monkeypatch):
    actuator = Target("BNOT", "aux", "Auxiliary", "276")
    monkeypatch.setattr(
        station_events,
        "door_lock_unit",
        lambda entry, target: "20" if target is LOCK else None,
    )
    reports = station_events._reports_presses
    # The lock of a known outdoor unit reports on that unit's door event.
    assert not reports(None, LOCK)
    assert reports(None, Target("BNDL", "side", "Side", "21"))
    assert reports(None, actuator) and not reports(None, LIGHT)
    assert not reports(None, Target("BNOT", "aux", "Auxiliary", "276", True))
    assert not reports(None, Target("BNOT", "short", "Short", "2"))


@pytest.mark.parametrize(
    ("request_data", "source"),
    [
        ({"own": True}, "agent"),
        ({"own": False, "panel_form": True}, "station"),
        ({"own": False}, "unknown"),
        (None, "bus"),
    ],
)
def test_actuator_echo_and_local_filter(request_data, source):
    events = ActionEvents()
    actuator = Target("BNOT", "aux", "Auxiliary", "176")
    status = api.with_modules(STATUS, (actuator,))
    frame = "*8*19*276##"
    if request_data:
        assert send(events, "request", 10, frame, status, **request_data) is None
    press = send(events, "frame", 40, frame, status)
    assert press == ("activation_executed", {"address": "176", "source": source})
    assert not hidden(*press, {FILTERS["door_unlock_started"]: True})
    assert hidden(*press, {FILTERS["activation_executed"]: True}) == (
        source in ("unknown", "bus")
    )
    assert send(events, "frame", 45, frame, status) is None
    assert send(events, "frame", 70, "*8*20*276##", status) is None


def test_manual_actuator_has_no_inferred_service_source():
    from custom_components.bticino_c3x2.manual import MANUAL, apply_functions

    events = ActionEvents()
    status = apply_functions(
        STATUS, {MANUAL: [{"kind": "BNOT", "address": "276", "name": "Auxiliary"}]}
    )
    for method in ("light.setStatus", "lock.setStatus"):
        send(
            events,
            "service",
            10,
            status=status,
            method=method,
            module=status.manual[0].module_id,
        )
    assert send(events, "frame", 40, "*8*19*276##", status) == (
        "activation_executed",
        {"address": "276", "source": "bus"},
    )


@pytest.mark.parametrize(
    "other",
    [
        {"type": "BNDL", "secureLock": True},
        {"type": "BNDL", "secureLock": False, "hidden": True},
        {"type": "BNOT", "pvtAddr": "176"},
    ],
)
def test_actuator_report_requires_unique_press_in_full_inventory(other):
    row = {
        "type": "BNOT",
        "id": "aux",
        "pvtAddr": "276",
        "hidden": False,
        "subSystem": "SCS",
    }
    raw = api.Status({"capabilities": ["mqtt_call_events"]}, "id", "1.2.1", "0.3.0")
    status = api.with_modules(
        raw, api.parse_modules([row, row | {"id": "second"} | other])
    )
    assert status.equipment
    assert send(ActionEvents(), "frame", 42, "*8*19*276##", status) is None


def test_service_without_frame_keeps_origin_until_valid_echo():
    events = ActionEvents()
    assert (
        events.observe(
            "service",
            {"module": LOCK.module_id, "method": "lock.setStatus", "at_ms": 10},
            STATUS,
        )
        is None
    )
    assert send(events, "frame", 11, frame=None) is None
    assert send(events, "frame", -1) is None
    assert send(events, "unknown", 12) is None
    assert send(events, "frame", 13)[1]["source"] == "service"
