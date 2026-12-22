"""Sync the explicit HA preference only after the independent agent is verified."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from runtime_double import idle_runtime
from test_door_stream import IDENTITY, MODULES, status
from translated import refused

from custom_components.bticino_c3x2 import (
    api,
    button,
    device_installer,
    select,
    sensor,
    switch,
)
from custom_components.bticino_c3x2.agent_client import (
    INTERNET_CHECK_FEATURE,
    ORIGINAL_AM_RTC,
    WIFI_POWER_SAVE,
    WIFI_POWER_SAVE_FEATURE,
)
from custom_components.bticino_c3x2.api import StationError
from custom_components.bticino_c3x2.door_session import (
    HA_ENTRANCE_CALLS,
    INTERNET_CHECK,
    LIVE_VIEW,
)


def station(
    *,
    native=True,
    configured=False,
    identity=IDENTITY,
    recipient="app",
    check=None,
    power_save=None,
):
    features = [ORIGINAL_AM_RTC] if native else []
    if power_save is not None:
        features.append(WIFI_POWER_SAVE_FEATURE)
    if check is not None:
        features.append(INTERNET_CHECK_FEATURE)
    return SimpleNamespace(
        health=AsyncMock(return_value={"version": "test"}),
        capabilities=AsyncMock(
            return_value={
                "api": 1,
                "local_rtc_configured": configured,
                "features": features,
            }
        ),
        wifi=AsyncMock(return_value={"power_save_setting": power_save}),
        set_wifi_power_save=AsyncMock(),
        internet_check=AsyncMock(return_value=bool(check)),
        set_internet_check=AsyncMock(),
        state=AsyncMock(return_value={"identity": identity}),
        entrance_recipient=AsyncMock(return_value=recipient),
        set_entrance_recipient=AsyncMock(),
    )


def entry(options=None, *, maintenance=True):
    return SimpleNamespace(
        unique_id=IDENTITY,
        data={"agent_maintenance_token": "fixture"} if maintenance else {},
        options={LIVE_VIEW: True, **(options or {})},
    )


@pytest.mark.parametrize(
    "live,calls,current,writes",
    [
        (True, True, "app", ["ha"]),
        (True, True, "ha", []),
        (True, False, "ha", ["app"]),
        (False, True, "ha", ["app"]),
    ],
)
def test_ensure_syncs_only_subsequent_ring_preference(
    monkeypatch, live, calls, current, writes
):
    async def exercise():
        client = station(recipient=current)
        monkeypatch.setattr(api, "agent", lambda *args: client)
        monkeypatch.setattr(device_installer, "bundle", lambda: ("test", {}, b""))
        # The RAM installation itself is covered in test_device_installer.
        monkeypatch.setattr(device_installer, "_deploy", AsyncMock())
        monkeypatch.setattr(device_installer, "_healthy", AsyncMock(return_value=True))
        config = entry({LIVE_VIEW: live, HA_ENTRANCE_CALLS: calls})
        assert (
            await device_installer.ensure(
                SimpleNamespace(async_add_executor_job=asyncio.to_thread), config
            )
            is client
        )
        assert [
            args.args[0] for args in client.set_entrance_recipient.await_args_list
        ] == writes
        client.state.assert_awaited_once()
        client.entrance_recipient.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "native,maintenance,foreign",
    [
        (False, True, False),
        (True, False, False),
        (True, True, True),
    ],
)
def test_ensure_never_writes_without_verified_native_authority(
    monkeypatch, native, maintenance, foreign
):
    async def exercise():
        client = station(
            native=native, identity="00:11:22:33:44:66" if foreign else IDENTITY
        )
        monkeypatch.setattr(api, "agent", lambda *args: client)
        monkeypatch.setattr(device_installer, "bundle", lambda: ("test", {}, b""))
        # The RAM installation itself is covered in test_device_installer.
        monkeypatch.setattr(device_installer, "_deploy", AsyncMock())
        monkeypatch.setattr(device_installer, "_healthy", AsyncMock(return_value=True))
        config = entry(maintenance=maintenance)
        call = device_installer.ensure(
            SimpleNamespace(async_add_executor_job=asyncio.to_thread), config
        )
        if foreign:
            with pytest.raises(StationError, match="wrong_station"):
                await call
        else:
            await call
        client.set_entrance_recipient.assert_not_awaited()
        client.entrance_recipient.assert_not_awaited()
        client.set_internet_check.assert_not_awaited()
        client.set_wifi_power_save.assert_not_awaited()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "wanted,current,writes",
    [
        # A restarted station is back at its default setting.
        (False, True, [False]),
        (False, False, []),
        (True, False, [True]),
        (True, True, []),
        (None, True, []),
        # An agent that does not offer it is never asked.
        (False, None, []),
    ],
)
def test_ensure_syncs_wifi_power_save(monkeypatch, wanted, current, writes):
    async def exercise():
        client = station(native=False, power_save=current)
        # Saved but not yet applied is no failed connection.
        client.set_wifi_power_save.side_effect = StationError("wifi_worker_unavailable")
        monkeypatch.setattr(api, "agent", lambda *args: client)
        monkeypatch.setattr(device_installer, "bundle", lambda: ("test", {}, b""))
        monkeypatch.setattr(device_installer, "_deploy", AsyncMock())
        monkeypatch.setattr(device_installer, "_healthy", AsyncMock(return_value=True))
        config = entry({} if wanted is None else {WIFI_POWER_SAVE: wanted})
        await device_installer.ensure(
            SimpleNamespace(async_add_executor_job=asyncio.to_thread), config
        )
        assert [
            args.args[0] for args in client.set_wifi_power_save.await_args_list
        ] == writes
        assert client.wifi.await_count == (current is not None)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "failure,refusal,kept",
    [
        (None, None, False),
        ("wifi_worker_unavailable", "wifi_power_save_pending", False),
        ("agent_unreachable", "wifi_power_save_failed", True),
    ],
)
def test_wifi_power_save_switch_keeps_what_the_station_took(
    monkeypatch, failure, refusal, kept
):
    async def exercise():
        client = station(power_save=True)
        if failure:
            client.set_wifi_power_save.side_effect = StationError(failure)
        monkeypatch.setattr(api, "agent", lambda *args: client)
        monkeypatch.setattr(switch, "verified", AsyncMock(return_value=client))
        config = entry()
        setting = switch.WifiPowerSave(reachable(), config)
        assert setting.is_on and setting.entity_category == "config"
        setting.async_write_ha_state = lambda: None
        setting.hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_update_entry=lambda entry, options: entry.options.update(options)
            )
        )
        if refusal:
            with refused(refusal):
                await setting.async_turn_off()
        else:
            await setting.async_turn_off()
        client.set_wifi_power_save.assert_awaited_once_with(False)
        assert setting.is_on is kept

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "wanted,current,writes",
    [
        (True, False, [True]),
        (True, True, []),
        (False, True, [False]),
        (False, False, []),
        # An agent that does not offer it is never asked.
        (True, None, []),
    ],
)
def test_ensure_syncs_the_local_internet_check(monkeypatch, wanted, current, writes):
    async def exercise():
        client = station(native=False, check=current)
        monkeypatch.setattr(api, "agent", lambda *args: client)
        monkeypatch.setattr(device_installer, "bundle", lambda: ("test", {}, b""))
        monkeypatch.setattr(device_installer, "_deploy", AsyncMock())
        monkeypatch.setattr(device_installer, "_healthy", AsyncMock(return_value=True))
        config = entry({INTERNET_CHECK: wanted})
        await device_installer.ensure(
            SimpleNamespace(async_add_executor_job=asyncio.to_thread), config
        )
        assert [
            args.args[0] for args in client.set_internet_check.await_args_list
        ] == writes
        assert client.internet_check.await_count == (current is not None)
        client.set_entrance_recipient.assert_not_awaited()

    asyncio.run(exercise())


@pytest.mark.parametrize("options", [{}, {HA_ENTRANCE_CALLS: True}])
def test_recipient_selector_starts_from_the_entry_option(monkeypatch, options):
    async def exercise():
        client = station()
        monkeypatch.setattr(api, "agent", lambda *args: client)
        monkeypatch.setattr(switch, "setup_answering", lambda *args: None)
        config = entry(options)
        config.async_on_unload = lambda _: None
        config.runtime_data = SimpleNamespace(
            door_stream=object(),
            snapshots=None,
            last_update_success=True,
            data=api.with_modules(
                api.parse_status(status()), api.parse_modules(MODULES)
            ),
            async_add_listener=lambda _: lambda: None,
        )
        entities = []
        await switch.async_setup_entry(SimpleNamespace(), config, entities.extend)
        config.runtime_data.dnd = None
        await select.async_setup_entry(SimpleNamespace(), config, entities.extend)
        power_save, calls = entities
        assert isinstance(power_save, switch.WifiPowerSave)
        assert isinstance(calls, select.EntranceCalls)
        assert calls.current_option == "ha"
        config.options[HA_ENTRANCE_CALLS] = False
        assert calls.current_option == "app"
        # Nothing on the station decides whether the selector is offered.
        client.capabilities.assert_not_awaited()

    asyncio.run(exercise())


def test_disabling_live_view_updates_staged_recipient_without_live_hook(monkeypatch):
    async def exercise():
        client = station(native=False, configured=True, recipient="ha")
        monkeypatch.setattr(api, "agent", lambda *args: client)
        monkeypatch.setattr(device_installer, "bundle", lambda: ("test", {}, b""))
        # The RAM installation itself is covered in test_device_installer.
        monkeypatch.setattr(device_installer, "_deploy", AsyncMock())
        monkeypatch.setattr(device_installer, "_healthy", AsyncMock(return_value=True))
        config = entry({LIVE_VIEW: False})
        await device_installer.ensure(
            SimpleNamespace(async_add_executor_job=asyncio.to_thread), config
        )
        client.state.assert_awaited_once()
        client.set_entrance_recipient.assert_awaited_once_with("app")

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["wrong_station", "invalid_auth"])
def test_selector_keeps_option_when_native_update_is_not_authorized(
    monkeypatch, failure
):
    async def exercise():
        client = station(
            identity="00:11:22:33:44:66" if failure == "wrong_station" else IDENTITY
        )
        if failure == "invalid_auth":
            client.set_entrance_recipient.side_effect = StationError("invalid_auth")
        monkeypatch.setattr(api, "agent", lambda *args: client)
        config = entry({HA_ENTRANCE_CALLS: False})
        setting = select.EntranceCalls(reachable(), config)
        setting.hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_update_entry=lambda *args, **kw: pytest.fail(
                    "must not update option"
                )
            )
        )
        # Shown with its reason; the option stays.
        with refused("recipient_unchanged", reason=failure):
            await setting.async_select_option("ha")
        assert config.options[HA_ENTRANCE_CALLS] is False
        if failure == "wrong_station":
            client.set_entrance_recipient.assert_not_awaited()

    asyncio.run(exercise())


def test_missing_maintenance_credential_cannot_claim_recipient_change():
    async def exercise():
        config = entry({HA_ENTRANCE_CALLS: False}, maintenance=False)
        setting = select.EntranceCalls(reachable(), config)
        setting.hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_update_entry=lambda *args, **kw: pytest.fail(
                    "must not update option"
                )
            )
        )
        assert not setting.available
        with refused("maintenance_unavailable"):
            await setting.async_select_option("ha")
        assert config.options[HA_ENTRANCE_CALLS] is False

    asyncio.run(exercise())


def reachable(answers=True):
    return SimpleNamespace(last_update_success=answers)


def test_station_controls_are_unavailable_while_the_station_does_not_answer():
    for answers in (True, False):
        station_gone = reachable(answers)
        config = entry()
        config.runtime_data = idle_runtime()
        controls = [
            button.Reboot(station_gone, config),
            switch.WifiPowerSave(station_gone, config),
            select.EntranceCalls(station_gone, config),
            sensor.BusAddress(
                station_gone,
                config,
                SimpleNamespace(kind="BNOT", address="11", name="Gate"),
            ),
        ]
        assert [control.available for control in controls] == [answers] * 4


@pytest.mark.parametrize("failure", [None, "reboot_failed", "agent_unreachable"])
def test_reboot_button_reports_what_the_station_refused(monkeypatch, failure):
    async def exercise():
        client = station()
        client.reboot = AsyncMock(
            side_effect=StationError(failure) if failure else None
        )
        monkeypatch.setattr(button, "verified", AsyncMock(return_value=client))
        key = button.Reboot(reachable(), entry())
        assert (key.device_class, key.entity_category) == ("restart", "config")
        if failure:
            with refused("reboot_failed", reason=failure):
                await key.async_press()
        else:
            await key.async_press()
        client.reboot.assert_awaited_once_with()

    asyncio.run(exercise())
