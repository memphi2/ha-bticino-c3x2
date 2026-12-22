"""A ringer write reads the station again once its lock is free."""

import asyncio
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.bticino_c3x2 import ringer


@pytest.mark.parametrize("fails", [False, True])
def test_refresh_runs_after_the_lock_is_released(monkeypatch, fails):
    async def run():
        lock = asyncio.Lock()
        held = []

        async def write_setting(hass, entry, key, value):
            assert lock.locked()
            if fails:
                raise HomeAssistantError("refused")

        async def refresh():
            held.append(lock.locked())

        monkeypatch.setattr(ringer, "write_setting", write_setting)
        setting = SimpleNamespace(
            coordinator=SimpleNamespace(
                ringer_lock=lock, async_refresh=refresh, async_full_refresh=refresh
            ),
            available=True,
            hass=None,
            entry=None,
            key="ring_volume",
        )
        if fails:
            with pytest.raises(HomeAssistantError):
                await ringer.RingerSetting.write(setting, 40)
        else:
            await ringer.RingerSetting.write(setting, 40)
        assert held == [False]

    asyncio.run(run())


def test_a_held_lock_refuses_the_write(monkeypatch):
    async def run():
        lock = asyncio.Lock()
        await lock.acquire()
        setting = SimpleNamespace(
            coordinator=SimpleNamespace(ringer_lock=lock),
            key="ring_volume",
            available=True,
        )
        with pytest.raises(HomeAssistantError):
            await ringer.RingerSetting.write(setting, 40)

    asyncio.run(run())


def test_confirmed_setting_wins_over_pending_poll(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from custom_components.bticino_c3x2 import coordinator as station

    async def run():
        coordinator = SimpleNamespace(
            ringer_lock=asyncio.Lock(),
            settings_revision=0,
            config_entry=SimpleNamespace(data={}),
            hass=None,
            dnd=None,
            answering=None,
            async_refresh=AsyncMock(),
            async_update_listeners=Mock(),
        )
        setting = SimpleNamespace(
            coordinator=coordinator, hass=None, entry=None, available=True
        )
        confirmed = {"mode": 1, "duration": 2, "until": 42}

        async def late_read(*args):
            await ringer.apply_setting(
                setting, AsyncMock(return_value=confirmed), field="dnd"
            )
            return {"mode": 0, "duration": 1, "until": 0}

        monkeypatch.setattr(station, "read_dnd", late_read)
        monkeypatch.setattr(station, "read_answering", AsyncMock())
        assert not await station.StationCoordinator._read_settings(coordinator)
        assert coordinator.dnd == confirmed
        coordinator.async_update_listeners.assert_called_once()
        station.read_answering.assert_not_awaited()
        coordinator.async_refresh.assert_not_awaited()

    asyncio.run(run())
