"""Station modules and single-send control transactions without a device."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from translated import refused

from custom_components.bticino_c3x2 import control
from custom_components.bticino_c3x2.targets import Target, parse_modules

LOCK = {
    "id": "334455-0000-000000000001",
    "subSystem": "SCS",
    "type": "BNDL",
    "name": "Entrance",
    "hidden": False,
    "secureLock": False,
    "pvtAddr": "22",
}
LIGHT = {
    "id": "334455-0000-000000000002",
    "subSystem": "SCS",
    "type": "BNSL",
    "name": "Hall",
    "hidden": False,
    "pvtAddr": "17",
}
IDENTITY = "00:11:22:33:44:55"


def test_only_unique_visible_eligible_targets():
    for overrides in (
        {"secureLock": True},
        {"secureLock": None},
        {"hidden": True},
        {"hidden": 0},
        {"id": None},
        {"subSystem": "other"},
        {"type": []},
        {"type": "BNXX"},
    ):
        assert parse_modules([LOCK | overrides]) == ()
    assert parse_modules([LOCK, LOCK, LIGHT]) == (
        Target("BNSL", LIGHT["id"], "Hall", "17"),
    )
    for modules in ("not a list", {"modules": [LOCK]}, None, [None, "x", 3]):
        assert parse_modules(modules) == ()


def test_station_address_and_interface():
    assert parse_modules([LOCK])[0].address == "22"
    assert parse_modules([LOCK | {"pvtAddr": "22#2"}])[0].address == "22#2"
    assert parse_modules([LOCK | {"pvtAddr": "22#2#1"}])[0].address == "22#2#1"
    for bad in (
        None,
        22,
        "",
        "unknown",
        "2*",
        "2##",
        "22#",
        "2\n",
        "123456",
        "1#2#3#4",
    ):
        assert parse_modules([LOCK | {"pvtAddr": bad}]) == ()
    assert parse_modules([{k: v for k, v in LOCK.items() if k != "pvtAddr"}]) == ()
    # Two locks at one address: neither is pressed.
    twin = LOCK | {"id": LOCK["id"][:-1] + "3"}
    assert parse_modules([LOCK, twin]) == ()
    camera = LOCK | {"type": "BNEU", "id": LOCK["id"][:-1] + "4"}
    assert [t.kind for t in parse_modules([LOCK, camera])] == ["BNDL", "BNEU"]
    for name in (None, " ", "a\nb", LOCK["id"]):
        target = parse_modules([LOCK | {"name": name}])[0]
        assert target.name == "" and target.module_id == LOCK["id"]


def test_virtual_light_and_staircase_light_share_one_address():
    virtual = LIGHT | {"type": "BNVL"}
    assert parse_modules([virtual]) == (Target("BNVL", LIGHT["id"], "Hall", "17"),)
    duplicate = virtual | {"id": LIGHT["id"][:-1] + "3"}
    assert parse_modules([LIGHT, duplicate]) == ()


def test_two_overlapping_button_presses_do_not_queue(monkeypatch):
    from custom_components.bticino_c3x2 import button

    async def exercise():
        started = asyncio.Event()
        finish = asyncio.Event()
        calls = []

        async def hold(hass, entry, target):
            calls.append(target)
            started.set()
            await finish.wait()

        (target,) = parse_modules([LOCK])
        coordinator = SimpleNamespace(
            data=SimpleNamespace(targets=(target,), outdoor_units=()),
            last_update_success=True,
            config_entry=None,
        )
        entity = button.ModuleButton(
            coordinator,
            SimpleNamespace(unique_id=IDENTITY),
            (target.kind, target.module_id),
        )
        # The card tells a lock by its key; the name keeps the module's.
        assert entity.translation_key == "open_door"
        assert entity.translation_placeholders == {"target": "Entrance"}
        assert entity.icon is None
        monkeypatch.setattr(button, "press_target", hold)
        first = asyncio.create_task(entity.async_press())
        await started.wait()
        with refused("control_busy"):
            await entity.async_press()
        finish.set()
        await first
        assert calls == [target]

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_commands_of_different_buttons_do_not_overlap(monkeypatch):
    from custom_components.bticino_c3x2 import button

    async def exercise():
        sent = []

        async def frame(value):
            sent.append(value)
            await asyncio.sleep(0)
            return True

        client = SimpleNamespace(frame=frame)
        monkeypatch.setattr(control, "verified", AsyncMock(return_value=client))
        monkeypatch.setattr(control, "PRESS_SECONDS", 0.01)
        entry = SimpleNamespace(
            runtime_data=SimpleNamespace(command_lock=asyncio.Lock())
        )
        await asyncio.gather(
            control.send_frames(None, entry, ("press 1", "release 1")),
            control.send_frames(None, entry, ("press 2", "release 2")),
        )
        assert sent == ["press 1", "release 1", "press 2", "release 2"]
        # Home Assistant must not queue presses ahead of the buttons' own check.
        assert button.PARALLEL_UPDATES == 0

    asyncio.run(exercise())


@pytest.mark.parametrize("present", [True, False])
def test_a_press_reads_a_stale_module_list_first(monkeypatch, present):
    async def exercise():
        (lock,) = parse_modules([LOCK])
        runtime = SimpleNamespace(
            data=SimpleNamespace(
                targets=(lock,),
                mqtt_call_events=True,
                assignments={"20": {"light": "none"}},
            ),
            modules_stale=True,
            last_update_success=True,
        )

        async def refresh():
            runtime.modules_stale = False
            if not present:
                runtime.data.targets = ()

        runtime.async_refresh = refresh
        client = SimpleNamespace(frame=AsyncMock(return_value=True))
        monkeypatch.setattr(control, "verified", AsyncMock(return_value=client))
        monkeypatch.setattr(control, "PRESS_SECONDS", 0)
        entry = SimpleNamespace(runtime_data=runtime)
        if present:
            await control.press_target(None, entry, lock)
            assert client.frame.await_count == 2
        else:
            with refused("control_target_changed"):
                await control.press_target(None, entry, lock)
            client.frame.assert_not_awaited()

    asyncio.run(exercise())


def test_another_assignment_leaves_a_lock_at_its_entrance():
    from custom_components.bticino_c3x2 import devices

    (lock,) = parse_modules([LOCK | {"pvtAddr": "22#2"}])
    unit = SimpleNamespace(address="22", name="Gate")
    entry = SimpleNamespace(unique_id=IDENTITY, runtime_data=SimpleNamespace())

    def device(assignments):
        status = SimpleNamespace(outdoor_units=(unit,), assignments=assignments)
        return devices.target_device(entry, status, lock)

    at_gate = devices.unit_device(entry, SimpleNamespace(outdoor_units=(unit,)), "22")
    assert device({}) == device({"22": {"light": "none"}}) == at_gate
    assert device({"21": {"lock": "none"}}) == at_gate
    assert device({"22": {"lock": "none"}}) == devices.station_device(entry)


def test_cancel_after_press_keeps_lock_through_release(monkeypatch):
    async def exercise():
        sent = []
        pressed = asyncio.Event()
        acknowledge = asyncio.Event()

        async def frame(value):
            sent.append(value)
            if value == "press":
                pressed.set()
                await acknowledge.wait()
            return True

        monkeypatch.setattr(
            control, "verified", AsyncMock(return_value=SimpleNamespace(frame=frame))
        )
        monkeypatch.setattr(control, "PRESS_SECONDS", 0.01)
        entry = SimpleNamespace(
            runtime_data=SimpleNamespace(command_lock=asyncio.Lock())
        )
        first = asyncio.create_task(
            control.send_frames(None, entry, ("press", "release"))
        )
        await pressed.wait()
        first.cancel()
        await asyncio.sleep(0)
        second = asyncio.create_task(control.send_frames(None, entry, ("next",)))
        acknowledge.set()
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
        assert sent == ["press", "release", "next"]

    asyncio.run(asyncio.wait_for(exercise(), 2))
