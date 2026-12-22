"""Actuators, intercoms and CCTV cameras: the frames the integration sends."""

import pytest

from custom_components.bticino_c3x2.equipment import frames, hangup_frame
from custom_components.bticino_c3x2.targets import Target, parse_modules


def module(kind, module_id, name, **extra):
    return {
        "subSystem": "SCS",
        "type": kind,
        "id": module_id,
        "name": name,
        "hidden": False,
        **extra,
    }


MODULES = [
    module("BNINTINT", "334455-0000-000000000001", "Intern", pvtAddr="11"),
    module("BNTVCC", "334455-0000-000000000002", "CCTV", pvtAddr="230"),
    module("BNOT", "334455-0000-000000000003", "Aktor", pvtAddr="235"),
]


def test_modules_keep_equipment_with_its_address():
    assert [(t.kind, t.address) for t in parse_modules(MODULES)] == [
        ("BNINTINT", "11"),
        ("BNTVCC", "230"),
        ("BNOT", "235"),
    ]
    hidden = [MODULES[2] | {"hidden": True}]
    assert parse_modules(hidden) == ()
    assert (
        parse_modules([module("BNSTUDIO", MODULES[2]["id"], "x", pvtAddr="235")]) == ()
    )


def test_equipment_frames():
    intercom, camera, actuator = parse_modules(MODULES)
    assert frames(actuator, 1) == ("*8*19*235##", "*8*20*235##")
    # A CCTV camera is a view, not a frame of its own.
    assert frames(camera, 1) == ()
    assert frames(intercom, 1) == ("*8*1#6#2#11*11##",)
    assert hangup_frame(6, 1) == "*8*3#6#2*411##"


@pytest.mark.parametrize(
    ("kind", "frame"),
    [
        ("BNEXTINT", "*8*1#7#2#12*15##"),
        ("BNGENINT", "*8*1#6#2#12*4##"),
        ("BNPAGER", "*8*1#14#2#12*4##"),
    ],
)
def test_call_kinds(kind, frame):
    assert frames(Target(kind, "id", "name", "15"), 2) == (frame,)


def test_no_frame_without_the_station_address_or_a_plain_number():
    assert frames(Target("BNINTINT", "id", "name", "15"), None) == ()
    assert frames(Target("BNOT", "id", "name", "235#2"), 1) == ()
    assert frames(Target("BNEU", "id", "name", "20"), 1) == ()


def test_card_has_the_c300x_equipment_types():
    from custom_components.bticino_c3x2.frontend import CARD, DIRECTORY

    source = (DIRECTORY / CARD).read_text()
    assert '"actuator", "intercom", "camera"]' in source


def test_a_cctv_camera_is_a_viewable_unit_without_being_an_outdoor_unit():
    from types import SimpleNamespace

    from custom_components.bticino_c3x2.call_registry import tvcc_units, view_unit

    equipment = parse_modules(MODULES)
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(
            data=SimpleNamespace(outdoor_units=(), equipment=equipment)
        )
    )
    (camera,) = tvcc_units(entry)
    assert (camera.id, camera.where, camera.name) == ("230", "230", "CCTV")
    assert view_unit(entry, "230") == camera
    # An actuator's or an intercom's address opens no view.
    assert view_unit(entry, "235") is None
    assert view_unit(entry, "11") is None


def test_a_cctv_view_is_marked_only_for_a_view():
    import asyncio

    from custom_components.bticino_c3x2.agent_client import AgentClient

    sent = []

    class Client(AgentClient):
        def __init__(self):
            pass

        async def _expect(self, method, path, fields):
            sent.append((path, fields))
            raise RuntimeError("stop")

    for wrong in ({"home_call": True}, {"call_id": "a" * 32 + "-1"}):
        with pytest.raises(ValueError, match="invalid local media target"):
            asyncio.run(
                Client().open_local_session("m", entrance="230", tvcc=True, **wrong)
            )
    with pytest.raises(RuntimeError):
        asyncio.run(Client().open_local_session("m", entrance="230", tvcc=True))
    assert sent == [
        (
            "/local-sessions",
            {
                "backend": "original_am",
                "entrance": "230",
                "module_id": "m",
                "tvcc": True,
                "mode": "view",
            },
        )
    ]


def test_a_present_module_keeps_its_device_and_a_removed_one_goes(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from custom_components.bticino_c3x2 import (
        async_remove_config_entry_device,
        equipment,
    )

    gate = Target("BNOT", "m1", "Gate", "11")
    garage = Target("BNOT", "m2", "Garage", "12")
    status = SimpleNamespace(equipment=(gate,), outdoor_units=("20",), inventory=True)
    coordinator = SimpleNamespace(data=status, last_update_success=True)
    entry = SimpleNamespace(
        entry_id="e", unique_id="00:11:22:33:44:55", runtime_data=coordinator
    )

    def device(ident, target=None):
        name = (
            f"{entry.unique_id}_{equipment.accessory_key(target)}"
            if target
            else entry.unique_id
        )
        return SimpleNamespace(id=ident, identifiers={("bticino_c3x2", name)})

    devices = [device("station"), device("gate", gate), device("garage", garage)]
    removed = []
    registry = SimpleNamespace(async_remove_device=removed.append)
    monkeypatch.setattr(equipment.dr, "async_get", lambda _hass: registry)
    monkeypatch.setattr(
        equipment.dr, "async_entries_for_config_entry", lambda *_: devices
    )

    async def removable(item):
        return await async_remove_config_entry_device(None, entry, item)

    # The user may delete only a module the station no longer has.
    assert [asyncio.run(removable(d)) for d in devices] == [False, False, True]
    # A station whose modules are not read yet keeps every device.
    status.inventory = False
    assert not asyncio.run(removable(devices[2]))
    reloads = []
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_schedule_reload=reloads.append)
    )
    equipment.prune_equipment(hass, entry)
    coordinator.last_update_success = False
    status.inventory = True
    equipment.prune_equipment(hass, entry)
    assert not asyncio.run(removable(devices[2]))
    coordinator.last_update_success = True
    coordinator.modules_stale = True
    assert not asyncio.run(removable(devices[2]))
    equipment.prune_equipment(hass, entry)
    coordinator.modules_stale = False
    # A module list without outdoor units is not taken as complete.
    coordinator.last_update_success = True
    status.equipment, status.outdoor_units = (), ()
    equipment.prune_equipment(hass, entry)
    assert removed == [] and reloads == []
    status.equipment, status.outdoor_units = (gate,), ("20",)
    previous = equipment.prune_equipment(hass, entry)
    equipment.prune_equipment(hass, entry, previous)
    # The module's device goes; a fresh setup finds it again if it comes back.
    assert removed == ["garage"] and reloads == ["e"]


def test_model_names_and_the_inventory_page_read_the_same_translations(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from custom_components.bticino_c3x2 import equipment

    prefix = "component.bticino_c3x2.selector.inventory_text.options."

    async def texts(hass, language, category, domains):
        assert (language, category) == ("de", "selector")
        return {prefix + "actuator": "Aktor", prefix + "seen": "Gesehen", "x": "y"}

    monkeypatch.setattr(equipment.translation, "async_get_translations", texts)
    hass = SimpleNamespace(config=SimpleNamespace(language="de"))
    entry = SimpleNamespace(runtime_data=SimpleNamespace())
    assert asyncio.run(equipment.inventory_labels(hass)) == {
        "actuator": "Aktor",
        "seen": "Gesehen",
    }
    asyncio.run(equipment.async_load_labels(hass, entry))
    # Only the models; one without a translation keeps its own name.
    assert entry.runtime_data.equipment_labels == {
        "actuator": "Aktor",
        "internal_intercom": "Internal intercom",
        "external_intercom": "External intercom",
        "tvcc": "Tvcc",
    }
