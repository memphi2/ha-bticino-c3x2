"""Synthetic station controls and aggregate diagnostics."""

import asyncio
import logging
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.bticino_c3x2 import media_actions, memory_diagnostics, notify
from custom_components.bticino_c3x2.button import ModuleButton
from custom_components.bticino_c3x2.panel_order import DisplayOrder
from custom_components.bticino_c3x2.panel_pages import ORDER, ROOMS, SPECIAL_POSITIONS
from custom_components.bticino_c3x2.smart_home import OPTION


def test_reorder_and_edit():
    opts = {
        OPTION: {"lights": ["light.a"], "favorites": ["sensor.x"]},
        ROOMS: [
            {"name": "Study", "icon": "sofa", "position": 1, "entities": ["light.b"]}
        ],
    }
    layout = DisplayOrder(opts, {})
    from copy import deepcopy

    rows = deepcopy(layout.rows)
    values = {"pages": deepcopy(rows)}
    assert layout.apply(values) == [] and values == {}
    rows.reverse()
    new = {"pages": rows, "room_0_items": ["switch.room"], "lights_items": ["light.c"]}
    layout.apply(new)
    assert new[ROOMS][0]["entities"] == ["switch.room"]
    assert new[ROOMS][0]["position"] == 3
    assert new["lights"] == ["light.c"]
    assert new[ORDER].index("lights") < new[ORDER].index("favorites")
    assert new[SPECIAL_POSITIONS]["visitors"] == 1
    assert opts[ROOMS][0]["position"] == 1
    row = next(row for row in rows if row["name"] == "lights")
    row["entities"] = ["light.other"]
    with pytest.raises(ValueError):
        layout.apply({"pages": rows, "lights_items": ["light.c"]})
    inline = {"pages": rows}
    layout.apply(inline)
    assert inline["lights"] == ["light.other"]
    with pytest.raises(ValueError):
        layout.apply({"pages": [*rows, row]})


def test_native_notice():
    panel = NS(notify=AsyncMock())
    entity = NS(coordinator=NS(smart_home=panel))
    asyncio.run(notify.PanelNotice.async_send_message(entity, " Hello "))
    panel.notify.assert_awaited_once_with("Hello", True)
    with pytest.raises(ServiceValidationError):
        asyncio.run(notify.PanelNotice.async_send_message(entity, "x" * 49))
    entity.coordinator.smart_home = None
    with pytest.raises(HomeAssistantError) as err:
        asyncio.run(notify.PanelNotice.async_send_message(entity, "Hello"))
    assert err.value.translation_key == "panel_unavailable"


def test_light_duration():
    async def run():
        entity = object.__new__(ModuleButton)
        entity.key = ("BNSL", "example")
        entity.entry = NS(options={"stair_light_seconds": 60})
        entity.hass = NS(loop=asyncio.get_running_loop())
        entity.coordinator = NS(
            data=NS(targets=[NS(kind="BNSL", module_id="example", address="1")])
        )
        entity.async_write_ha_state = Mock()
        entity.received("stair_light_activated", {"address": "2"})
        assert entity._expiry is None
        entity.received("stair_light_activated", {"address": "1"})
        old = entity._expiry
        entity.received("stair_light_activated", {"address": "1"})
        assert old.cancelled() and entity.extra_state_attributes["estimated_on_until"]
        entity.lost()
        assert entity.extra_state_attributes == {"scs_address": "1"}

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["view", "home_call"])
def test_timed_media(monkeypatch, kind):
    async def run():
        done = []

        async def pictures(unit, *, exclusive):
            assert exclusive
            try:
                yield b"frame"
                await asyncio.Future()
            finally:
                done.append("view")

        async def home(ready):
            ready.set()
            return asyncio.create_task(asyncio.sleep(60))

        async def end(task):
            task.cancel()
            done.append("home_call")

        stream = NS(
            task=None, watch=pictures, start_home_session=home, end_home_call=end
        )
        entry = NS(
            runtime_data=NS(door_stream=stream, last_update_success=True),
            async_create_background_task=lambda hass, coro, *a, **kw: (
                asyncio.create_task(coro)
            ),
        )
        target = NS(entry=entry, unit_id=None)
        monkeypatch.setattr(media_actions, "view_unit", lambda *_: True)
        act = media_actions.media_action
        await act(None, target, kind=kind, duration_seconds=30)
        with pytest.raises(ServiceValidationError):
            await act(None, target, kind=kind, duration_seconds=30)
        await act(None, target, kind="view" if kind == "home_call" else "home_call")
        assert not done
        await act(None, target, kind=kind)
        assert done == [kind] and stream.automation is None

        async def missing(*a, **kw):
            if False:
                yield

        stream.watch = missing
        with pytest.raises(ServiceValidationError):
            await act(None, target, kind="view", duration_seconds=30)

    asyncio.run(run())


def test_debug_growth(monkeypatch, caplog):
    async def run():
        tasks = []
        hass = NS(
            data={}, async_create_task=tasks.append, async_add_executor_job=AsyncMock()
        )
        log = memory_diagnostics._LOGGER
        caplog.set_level(logging.INFO, logger=log.name)
        memory_diagnostics.schedule(hass)
        assert not tasks
        caplog.set_level(logging.DEBUG, logger=log.name)
        from collections import Counter

        hass.async_add_executor_job.side_effect = [
            Counter(PanelSession=1),
            Counter(PanelSession=4),
        ]
        memory_diagnostics.schedule(hass)
        memory_diagnostics.schedule(hass)
        assert len(tasks) == 1
        await tasks[0]
        await memory_diagnostics.sample(hass)
        assert "('PanelSession', 3)" in caplog.text

    asyncio.run(run())


def test_debug_objects_excludes_unrelated_integrations(monkeypatch):
    from custom_components.bticino_c3x2.picture_clock import PictureClock

    sample = [PictureClock(), PictureClock(), object(), NS()]
    monkeypatch.setattr(memory_diagnostics.gc, "get_objects", lambda: sample)
    assert memory_diagnostics._objects() == {"PictureClock": 2}
