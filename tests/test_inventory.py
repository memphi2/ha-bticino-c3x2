"""Station inventory and learned entrances in the read-only settings menu."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from runtime_double import idle_runtime

from custom_components.bticino_c3x2 import api, inventory
from custom_components.bticino_c3x2.call_registry import OutdoorUnit
from custom_components.bticino_c3x2.targets import Target


def snapshot(modules):
    status = api.Status({"station_address": 0}, "id", "1.2.1", "0.3.0")
    return SimpleNamespace(
        data=api.with_modules(status, modules),
        units=SimpleNamespace(units={}),
        modules_stale=False,
        last_update_success=True,
    )


@pytest.fixture(params=["en", "de"])
def labels(request):
    path = Path(api.__file__).parent / "translations" / f"{request.param}.json"
    return json.loads(path.read_text())["selector"]["inventory_text"]["options"]


def test_inventory_qualified_addresses_and_learned_units(labels):
    coordinator = snapshot(
        (
            Target("BNEU", "private", "Gate", "20#2"),
            Target("BNDL", "other", "Lock", "20#2"),
            Target("BNOT", "opaque", "opaque", "295"),
            Target("BNVL", "light", "Light`[x](url)", "11"),
            Target("BNPAGER", "pager", "Paging", "4"),
        )
    )
    coordinator.units.units = {
        "20_2": OutdoorUnit("20_2", "20#2", "20", "20", "Gate", "inventory", True),
        "21": OutdoorUnit("21", "21", "21", "21", "", "seen"),
    }
    text = inventory.inventory_text(coordinator, labels)
    assert labels["station"] in text and "`0`" in text
    assert "`Gate`" in text and labels["default"] in text
    assert f"→ {labels['entrance']} `20#2`" in text
    assert labels["seen"] in text and "`21`" in text
    assert labels["pager"] in text and labels["light"] in text
    assert "opaque" not in text and "`295`" in text
    assert "`Lightʼ[x](url)`" in text
    assert labels["stale"] not in text
    coordinator.modules_stale = True
    assert labels["stale"] in inventory.inventory_text(coordinator, labels)
    assert "`Gate`" in inventory.inventory_text(coordinator, labels)


def test_empty_unavailable_and_ambiguous_are_distinct(labels):
    assert inventory.inventory_text(None, labels) == labels["unavailable"]
    assert labels["unavailable"] in inventory.inventory_text(snapshot(None), labels)
    assert labels["empty"] in inventory.inventory_text(snapshot(()), labels)
    coordinator = snapshot(
        (Target("BNDL", "a", "One", "20#1"), Target("BNDL", "b", "Two", "20#2"))
    )
    coordinator.units.units = {"20": OutdoorUnit("20", "20", "20", "20", "", "seen")}
    assert "→" not in inventory.inventory_text(coordinator, labels)


@pytest.mark.parametrize(
    "kind,address",
    [
        ("BNDL", ""),
        ("BNDL", "25*"),
        ("BNDL", "25#"),
        ("BNDL", "2"),
        ("BNSL", "258"),
        ("BNOT", "158"),
        ("BNOT", "258#2"),
        ("BNEU", "258"),
    ],
)
def test_manual_button_rejects_unsupported_function_or_address(kind, address):
    from custom_components.bticino_c3x2.manual import function

    with pytest.raises(ValueError):
        function({"kind": kind, "name": "Example", "address": address})


def test_reserved_or_overlapping_addresses_cannot_be_added():
    from dataclasses import replace

    from custom_components.bticino_c3x2.manual import (
        check_target,
        function,
        reserved_addresses,
    )

    rows = [
        {"type": "BNDL", "secureLock": True, "pvtAddr": "246"},
        {"type": "BNOT", "hidden": True, "pvtAddr": "147"},
        {"type": "BNSL", "pvtAddr": "148#3"},
        {"type": "BNVL", "pvtAddr": "148#3"},
    ]
    status = replace(snapshot(()).data, reserved=reserved_addresses(rows))
    for kind, address in [
        ("BNDL", "246#3"),
        ("BNOT", "247"),
        ("BNSL", "148"),
        ("BNSL", "148#3#2"),
    ]:
        with pytest.raises(ValueError, match="reserved_address"):
            check_target(
                function({"kind": kind, "name": "Example", "address": address}),
                status,
                [],
            )
    light = function({"kind": "BNSL", "name": "Example", "address": "148#4"})
    check_target(light, status, [])
    with pytest.raises(ValueError, match="duplicate_function"):
        check_target(light, status, [light])


def test_entrance_link_never_substitutes_another_lock():
    from custom_components.bticino_c3x2.manual import (
        LINKS,
        MANUAL,
        apply_functions,
        function,
        reference,
    )

    unit = OutdoorUnit("243", "243", "243", "243", "Gate", "inventory")
    other = OutdoorUnit("244", "244", "244", "244", "Other", "inventory")
    original = Target("BNDL", "a", "Gate", "243")
    item = {"name": "Side door", "kind": "BNDL", "address": "244"}
    target = function(item)
    options = {MANUAL: [item], LINKS: {"243": {"lock": reference(target)}}}
    status = apply_functions(snapshot((original,)).data, options)
    assert inventory.unit_lock(status, unit) == target
    assert inventory.unit_lock(status, other) is None
    changed = apply_functions(
        snapshot((original, Target("BNDL", "b", "Other", "244"))).data, options
    )
    assert not changed.manual and inventory.unit_lock(changed, unit) is None
    assert not apply_functions(snapshot(None).data, options).targets
    moved = apply_functions(
        snapshot((original,)).data, {LINKS: {"244": {"lock": reference(original)}}}
    )
    assert inventory.unit_lock(moved, unit) is None
    assert inventory.unit_lock(moved, other) == original
    assert inventory.unit_lock(snapshot((original,)).data, unit) == original


@pytest.mark.parametrize("busy", ["none", "intercom"])
def test_buttons_are_not_saved_during_an_intercom_call(busy):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from custom_components.bticino_c3x2.config_flow import StationOptions

    runtime = idle_runtime(
        data=SimpleNamespace(manual=(), targets=(), inventory=True),
        units=SimpleNamespace(units={}, current_call=None),
        door_stream=None,
        intercom_call=("request", "target", "137") if busy == "intercom" else None,
        last_update_success=True,
        modules_stale=False,
    )
    entry = SimpleNamespace(
        options={}, runtime_data=runtime, unique_id="id", entry_id="entry"
    )

    class Flow(StationOptions):
        config_entry = entry

    flow = Flow()
    flow.async_create_entry = Mock()
    flow.async_show_form = Mock(return_value="busy")
    flow.async_abort = Mock(return_value="aborted")
    flow.async_step_inventory = AsyncMock(return_value="menu")
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_update_entry=Mock(), async_reload=AsyncMock(return_value=False)
        )
    )
    asyncio.run(flow._save_inventory([{"kind": "BNOT"}], {}))
    flow.hass.config_entries.async_update_entry.assert_not_called()
    result = asyncio.run(flow.async_step_done({"apply": True}))
    if busy == "intercom":
        assert result == "busy"
        flow.hass.config_entries.async_update_entry.assert_not_called()
        flow.hass.config_entries.async_reload.assert_not_awaited()
    else:
        flow.hass.config_entries.async_reload.assert_awaited_once_with("entry")


def test_automatic_actuator_requires_exact_unambiguous_match():
    from dataclasses import replace

    from custom_components.bticino_c3x2.manual import entrance_actuator, reference

    target = Target("BNOT", "example", "Gate", "248")
    status = snapshot((target,)).data
    assert entrance_actuator(status, "248") == target
    assert entrance_actuator(status, "248#2") is None
    assert entrance_actuator(replace(status, manual=(target,)), "248") is None
    assert (
        entrance_actuator(
            replace(
                status,
                equipment=(target, target.__class__("BNOT", "another", "Other", "248")),
            ),
            "248",
        )
        is None
    )
    other = replace(status, assignments={"249": {"actuator": reference(target)}})
    assert entrance_actuator(other, "248") is None
    assert entrance_actuator(other, "249") == target
