import asyncio
from dataclasses import fields
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import UpdateFailed
from translated import refused

from custom_components import bticino_c3x2 as integration
from custom_components.bticino_c3x2 import api, repair_issues
from custom_components.bticino_c3x2 import coordinator as station
from custom_components.bticino_c3x2.call_registry import CallRegistry
from custom_components.bticino_c3x2.door_session import LIVE_VIEW

# The live picture is on by default; these entries test without it.
NO_LIVE = {LIVE_VIEW: False}


def same(status, other):
    """Two status reads with the same contents."""
    return all(
        getattr(status, field.name) == getattr(other, field.name)
        for field in fields(status)
    )


def station_hass():
    async def job(function, *args):
        return function(*args)

    return SimpleNamespace(
        data={}, bus=Mock(), config_entries=AsyncMock(), async_add_executor_job=job
    )


def station_issues(monkeypatch):
    """Home Assistant's issue registry is not part of these tests."""
    monkeypatch.setattr(
        integration.message_transcript,
        "MessageTranscripts",
        lambda *args: SimpleNamespace(start=AsyncMock()),
    )
    issues = SimpleNamespace(report=Mock(), clear=Mock(), version=Mock(), expire=Mock())
    # Without the live picture kept images still expire; tested with the store.
    monkeypatch.setattr(integration, "_expire_saved_images", issues.expire)
    # The model names come from Home Assistant's translations.
    monkeypatch.setattr(integration, "async_load_labels", AsyncMock())
    for module in (integration, station):
        monkeypatch.setattr(module, "async_report_connection_error", issues.report)
    monkeypatch.setattr(station, "async_clear_connection_issues", issues.clear)
    monkeypatch.setattr(station, "async_sync_agent_version_issue", issues.version)
    return issues


def settings_task(hass, coro, name):
    """The entry's background read of the panel's settings is not run here."""
    coro.close()


def running(release="0.1.2", installed=False):
    """The agent already in place, as the setup asks it without SSH."""
    return AsyncMock(return_value=(SimpleNamespace(), release, installed))


def station_coordinator(monkeypatch):
    """The entry's coordinator; its first refresh is a plain status read."""
    made = []
    # The panel's do not disturb is read from the agent, not part of these tests.
    monkeypatch.setattr(station, "read_dnd", AsyncMock(return_value=None))
    monkeypatch.setattr(station, "read_answering", AsyncMock(return_value=None))
    # The answering machine's module list; its own test is below.
    monkeypatch.setattr(
        station, "read_modules", AsyncMock(return_value=((), frozenset()))
    )

    class Coordinator(station.StationCoordinator):
        def __init__(self, hass, entry):
            super().__init__(hass, entry)
            self.async_request_refresh = AsyncMock()
            made.append(self)

        async def async_config_entry_first_refresh(self):
            # As Home Assistant does: a failed first refresh retries the setup.
            try:
                self.data = await self._async_update_data()
            except UpdateFailed as err:
                raise integration.ConfigEntryNotReady(
                    translation_domain=err.translation_domain,
                    translation_key=err.translation_key,
                ) from err

    monkeypatch.setattr(integration, "StationCoordinator", Coordinator)
    return made


@pytest.mark.parametrize("key", [None, "invalid", []])
def test_setup_requires_reconfigure_for_missing_or_invalid_tls_key(monkeypatch, key):
    async def exercise():
        monkeypatch.setattr(integration, "async_setup_frontend", AsyncMock())
        monkeypatch.setattr(integration.device_installer, "install_later", Mock())
        create, delete = Mock(), Mock()
        monkeypatch.setattr(repair_issues.ir, "async_create_issue", create)
        monkeypatch.setattr(repair_issues.ir, "async_delete_issue", delete)
        hass = station_hass()
        data = {"host": "192.0.2.1", "agent_token": "t" * 43}
        if key is not None:
            data["agent_tls_psk"] = key
        entry = SimpleNamespace(
            entry_id="entry",
            title="Door",
            async_on_unload=Mock(),
            unique_id="station",
            options=NO_LIVE,
            data=data,
            pref_disable_polling=True,
        )
        with refused("agent_tls_key_missing", ConfigEntryError) as error:
            await integration.async_setup_entry(hass, entry)
        assert type(error.value) is ConfigEntryError
        integration.device_installer.install_later.assert_not_called()
        issue = create.call_args.kwargs
        assert issue["issue_id"] == "agent_tls_key_missing_entry"
        assert issue["translation_placeholders"] == {
            "entry_title": "Door",
            "host": data["host"],
        }
        repair_issues.async_clear_connection_issues(hass, entry)
        assert issue["issue_id"] in {
            c.kwargs["issue_id"] for c in delete.call_args_list
        }

    asyncio.run(exercise())


def test_setup_refresh_and_unload(monkeypatch):
    async def exercise():
        identity = "00:11:22:33:44:55"
        status = api.Status({}, identity, "1.2.1", "0.1.2")
        foreign = api.Status({}, "00:11:22:33:44:66", "1.2.1", "0.1.2")
        read = AsyncMock(
            side_effect=[status, api.StationError("cannot_connect"), foreign, status]
        )
        monkeypatch.setattr(station, "read_status", read)
        monkeypatch.setattr(integration.device_installer, "running_agent", running())
        recovery = Mock()
        monkeypatch.setattr(integration.device_installer, "Recovery", recovery)
        monkeypatch.setattr(integration, "async_setup_frontend", AsyncMock())
        # The card hint needs Home Assistant's issue registry.
        monkeypatch.setattr(integration, "async_sync_entry_repair_issues", Mock())
        issues = station_issues(monkeypatch)
        monkeypatch.setattr(integration, "async_track_card_offer", Mock())
        made = station_coordinator(monkeypatch)
        hass = station_hass()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id=identity,
            async_on_unload=Mock(),
            async_create_background_task=Mock(side_effect=settings_task),
            # No poll is scheduled without an event loop of Home Assistant.
            pref_disable_polling=True,
        )
        # Home Assistant expects None from a successful setup.
        assert await integration.async_setup_entry(hass, entry) is None
        (coordinator,) = made
        assert entry.runtime_data is coordinator
        issues.expire.assert_called_once_with(hass, entry)
        # The model names are read once for every platform.
        integration.async_load_labels.assert_awaited_once_with(hass, entry)
        hass.config_entries.async_forward_entry_setups.assert_awaited_once_with(
            entry,
            [
                "sensor",
                "media_player",
                "event",
                "button",
                "number",
                "select",
                "switch",
                "binary_sensor",
            ],
        )
        refresh = coordinator._async_update_data
        # The installation is checked over SSH in the background, after setup.
        recovery.return_value.request.assert_called_once_with()
        recovery.return_value.request.reset_mock()
        reached = recovery.return_value.reachable.call_count
        pool = integration.agent_transport.current(hass, entry.data)
        old = pool.session
        try:
            with refused("cannot_connect", UpdateFailed):
                await refresh()
            assert old.closed
            fresh = pool.session
            assert fresh is not old and not fresh.closed
            with refused("wrong_station", UpdateFailed):
                await refresh()
            assert recovery.return_value.reachable.call_count == reached
            assert same(await refresh(), status)
            assert pool.session is fresh and not fresh.closed
        finally:
            await pool.close()
        # A station that stopped answering may have restarted and lost its
        # RAM installation: one recovery is asked for, not one per reason.
        recovery.return_value.request.assert_called_once_with()
        # The station answers again: the recovery starts its pauses anew.
        assert recovery.return_value.reachable.call_count == reached + 1
        # Once the installation is back, its release is shown and polled.
        client = SimpleNamespace(health=AsyncMock(return_value={"version": "9.9.9"}))
        await recovery.call_args.args[2](client)
        assert coordinator.agent_release == "9.9.9"
        coordinator.async_request_refresh.assert_awaited_once_with()
        # A failed read right after is left to the next poll, not the log,
        # and no longer shows the release from before the installation.
        client.health.side_effect = api.StationError("cannot_connect")
        await recovery.call_args.args[2](client)
        assert coordinator.agent_release is None
        assert coordinator.async_request_refresh.await_count == 2
        read.side_effect = None
        assert await integration.async_unload_entry(hass, entry) is None
        hass.config_entries.async_unload_platforms_or_raise.assert_awaited_once_with(
            entry,
            [
                "sensor",
                "media_player",
                "event",
                "button",
                "number",
                "select",
                "switch",
                "binary_sensor",
            ],
        )
        assert read.await_count == 4

    asyncio.run(exercise())


def _setup_world(monkeypatch, read, agent=None):
    """An entry whose agent answers through the given status reads."""
    monkeypatch.setattr(station, "read_status", read)
    monkeypatch.setattr(
        integration.device_installer, "running_agent", agent or running()
    )
    install = Mock()
    monkeypatch.setattr(integration.device_installer, "install_later", install)
    recovery = Mock()
    monkeypatch.setattr(integration.device_installer, "Recovery", recovery)
    monkeypatch.setattr(integration, "async_setup_frontend", AsyncMock())
    monkeypatch.setattr(integration, "async_sync_entry_repair_issues", Mock())
    issues = station_issues(monkeypatch)
    monkeypatch.setattr(integration, "async_track_card_offer", Mock())
    monkeypatch.setattr(api, "shipped_version", lambda: "0.1.2")
    made = station_coordinator(monkeypatch)
    return SimpleNamespace(issues=issues, recovery=recovery, made=made, install=install)


def test_the_module_list_is_read_when_the_station_changed_it(monkeypatch):
    from custom_components.bticino_c3x2.targets import Target

    async def exercise():
        identity = "00:11:22:33:44:55"
        status = api.Status({}, identity, "1.2.1", "0.1.2")
        world = _setup_world(monkeypatch, AsyncMock(return_value=status))
        gate = Target("BNEU", "u", "Gate", "20")
        reads = AsyncMock(return_value=((gate,), frozenset()))
        monkeypatch.setattr(station, "read_modules", reads)
        hass = station_hass()
        hass.async_create_task = lambda coro: coro.close()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id=identity,
            async_on_unload=Mock(),
            async_create_background_task=Mock(side_effect=settings_task),
            pref_disable_polling=True,
        )
        assert await integration.async_setup_entry(hass, entry) is None
        (coordinator,) = world.made
        refresh = coordinator._async_update_data
        # Read with the first refresh and passed with every status read.
        assert reads.await_count == 1 and coordinator.modules == (gate,)
        assert station.read_status.call_args.kwargs["modules"] == (gate,)
        await refresh()
        assert reads.await_count == 1
        # The station reports a change: read again with the next refresh.
        coordinator.modules_changed()
        await refresh()
        assert reads.await_count == 2 and not coordinator.modules_stale
        # A failed read keeps the modules held and is tried again.
        coordinator.modules_changed()
        reads.side_effect = api.StationError("no_reply")
        await refresh()
        assert coordinator.modules == (gate,) and coordinator.modules_stale
        assert station.read_status.call_args.kwargs["modules"] == (gate,)
        reads.side_effect = None
        await refresh()
        assert reads.await_count == 4 and not coordinator.modules_stale

    asyncio.run(exercise())


def test_stream_settings_go_once_per_setup_and_home_call_is_asked_each_cycle(
    monkeypatch,
):
    async def exercise():
        identity = "00:11:22:33:44:55"
        status = api.Status({}, identity, "1.2.1", "0.1.2")
        world = _setup_world(monkeypatch, AsyncMock(return_value=status))
        hass = station_hass()
        hass.async_create_task = lambda coro: coro.close()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id=identity,
            async_on_unload=Mock(),
            async_create_background_task=Mock(side_effect=settings_task),
            pref_disable_polling=True,
        )
        assert await integration.async_setup_entry(hass, entry) is None
        (coordinator,) = world.made
        coordinator.door_stream = SimpleNamespace(native_home_available=False)
        features = ["stream_settings_v1", "original_am_home_call_v1"]
        client = SimpleNamespace(
            capabilities=AsyncMock(return_value={"features": features}),
            set_stream_settings=AsyncMock(
                side_effect=[api.StationError("cannot_connect"), {}]
            ),
        )
        monkeypatch.setattr(station, "agent", lambda *_: client)

        async def cycle():
            coordinator._next_mailbox_check = 0
            await coordinator._async_update_data()

        # A refused write is tried again with the next cycle, then never again.
        for _ in range(4):
            await cycle()
        assert client.set_stream_settings.await_count == 2
        assert client.capabilities.await_count == 4
        assert coordinator.door_stream.native_home_available is True
        # Home Call support follows the agent; outside the cycle nothing is asked.
        features.remove("original_am_home_call_v1")
        await coordinator._async_update_data()
        assert client.capabilities.await_count == 4
        await cycle()
        assert coordinator.door_stream.native_home_available is False
        assert client.set_stream_settings.await_count == 2

    asyncio.run(exercise())


def test_identity_change_and_login_failures_ask_the_user(monkeypatch):
    async def exercise():
        identity = "00:11:22:33:44:55"
        status = api.Status({}, identity, "1.2.1", "0.1.2")
        foreign = api.Status({}, "00:11:22:33:44:66", "1.2.1", "0.1.2")
        read = AsyncMock(side_effect=[status, foreign, status])
        world = _setup_world(monkeypatch, read)
        hass = station_hass()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id=identity,
            async_start_reauth=Mock(),
            async_on_unload=Mock(),
            async_create_background_task=Mock(side_effect=settings_task),
            # No poll is scheduled without an event loop of Home Assistant.
            pref_disable_polling=True,
        )
        assert await integration.async_setup_entry(hass, entry) is None
        world.issues.clear.assert_called_once_with(hass, entry)
        (coordinator,) = world.made
        refresh = coordinator._async_update_data
        # A manual refresh must never cache modules from a different station.
        coordinator.modules_stale = True
        station.read_modules.side_effect = [
            ((api.Target("BNEU", "x", "Other", "21"),), frozenset()),
            ((), frozenset()),
        ]
        # Another station at the address: a Repair, no data from it.
        with refused("wrong_station", UpdateFailed):
            await refresh()
        world.issues.report.assert_called_once_with(hass, entry, "wrong_station")
        assert coordinator.modules == () and coordinator.modules_stale
        # The own station again: the Repair goes.
        assert same(await refresh(), status)
        assert world.issues.clear.call_count == 2
        # A background recovery that the station refuses asks for new
        # credentials; a changed host key gets its Repair.
        failed = world.recovery.call_args.args[3]
        failed("invalid_auth")
        entry.async_start_reauth.assert_called_once_with(hass)
        failed("host_key_mismatch")
        world.issues.report.assert_called_with(hass, entry, "host_key_mismatch")

    asyncio.run(exercise())


def test_another_station_at_the_address_is_not_set_up(monkeypatch):
    async def exercise():
        world = _setup_world(
            monkeypatch,
            AsyncMock(),
            AsyncMock(side_effect=api.StationError("wrong_station")),
        )
        hass = station_hass()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id="00:11:22:33:44:55",
            async_on_unload=Mock(),
            pref_disable_polling=True,
        )
        with pytest.raises(integration.ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)
        world.issues.report.assert_called_once_with(hass, entry, "wrong_station")
        world.install.assert_not_called()

    asyncio.run(exercise())


def test_a_missing_agent_is_installed_without_holding_up_the_start(monkeypatch):
    async def exercise():
        world = _setup_world(monkeypatch, AsyncMock(), AsyncMock(return_value=None))
        hass = station_hass()
        entry = SimpleNamespace(
            entry_id="entry",
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id="00:11:22:33:44:55",
            async_on_unload=Mock(),
            async_start_reauth=Mock(),
            pref_disable_polling=True,
        )
        with refused("agent_installing", integration.ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)
        # Dashboards get the card while the agent is installed.
        integration.async_setup_frontend.assert_awaited_once_with(hass)
        world.install.assert_called_once()
        assert world.install.call_args.args[:2] == (hass, entry)
        assert not world.made[0].data
        # An installation the station refuses asks for new credentials; a
        # changed host key gets its Repair.
        failed = world.install.call_args.args[2]
        failed("invalid_auth")
        entry.async_start_reauth.assert_called_once_with(hass)
        world.issues.report.assert_not_called()
        failed("host_key_mismatch")
        world.issues.report.assert_called_once_with(hass, entry, "host_key_mismatch")

    asyncio.run(exercise())


def test_removing_an_entry_forgets_its_stores(monkeypatch):
    from custom_components.bticino_c3x2 import (
        message_transcript,
        panel_sound,
        snapshots,
        visitor_journal,
    )

    forgotten = []
    for module in (visitor_journal, message_transcript, snapshots, panel_sound):
        name = module.__name__.rsplit(".", 1)[1]
        monkeypatch.setattr(
            module,
            "remove",
            AsyncMock(
                side_effect=lambda hass, entry, name=name: forgotten.append(name)
            ),
        )
    monkeypatch.setattr(integration, "async_clear_entry_repair_issues", Mock())
    monkeypatch.setattr(integration.device_installer, "remove", AsyncMock())
    expire = AsyncMock()
    monkeypatch.setattr(snapshots, "expire_saved", expire)
    card = AsyncMock()
    monkeypatch.setattr(integration, "async_remove_frontend", card)
    others = [SimpleNamespace()]
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda domain: list(others))
    )
    entry = SimpleNamespace(entry_id="e", data={})
    asyncio.run(integration.async_remove_entry(hass, entry))
    assert sorted(forgotten) == [
        "message_transcript",
        "panel_sound",
        "snapshots",
        "visitor_journal",
    ]
    # Its expired images go; the others stay in the media folder.
    expire.assert_awaited_once_with(hass, entry, journal=False)
    # Another station still shows the card; the last one takes it along.
    card.assert_not_awaited()
    others.clear()
    asyncio.run(integration.async_remove_entry(hass, entry))
    card.assert_awaited_once_with(hass)


def test_a_refused_login_is_not_tried_again_until_it_changed(monkeypatch):
    async def exercise():
        world = _setup_world(monkeypatch, AsyncMock(), AsyncMock(return_value=None))
        hass = station_hass()
        entry = SimpleNamespace(
            entry_id="entry",
            data={"agent_token": "t" * 43, "password": "old"},
            options=NO_LIVE,
            unique_id="00:11:22:33:44:55",
            async_on_unload=Mock(),
            pref_disable_polling=True,
        )
        monkeypatch.setitem(
            integration.device_installer._installs,
            "entry",
            integration.device_installer._Installation(
                refused=integration.device_installer._login_id(entry)
            ),
        )
        # Home Assistant stops its retries and asks for new credentials.
        with refused("invalid_auth", integration.ConfigEntryAuthFailed):
            await integration.async_setup_entry(hass, entry)
        world.install.assert_not_called()
        entry.data = {**entry.data, "password": "new"}
        with refused("agent_installing", integration.ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)
        # Dashboards get the card also while the login is refused.
        assert integration.async_setup_frontend.await_count == 2
        world.install.assert_called_once()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("installed", "reason", "again"),
    [
        (False, "unsupported_runtime", True),
        (False, "invalid_response", True),
        (True, "unsupported_runtime", False),
        # Slow or out of reach: installing again would not help.
        (False, "cannot_connect", False),
        (False, "station_busy", False),
        (False, "wrong_station", False),
    ],
)
def test_an_agent_that_does_not_answer_its_status_is_installed_again(
    monkeypatch, installed, reason, again
):
    async def exercise():
        world = _setup_world(
            monkeypatch,
            AsyncMock(side_effect=api.StationError(reason)),
            running(installed=installed),
        )
        hass = station_hass()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id="00:11:22:33:44:55",
            async_on_unload=Mock(),
            async_start_reauth=Mock(),
            pref_disable_polling=True,
        )
        with pytest.raises(integration.ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)
        # The same release of another build is replaced once; one that a
        # background installation just put there is not installed again.
        if again:
            world.install.assert_called_once()
            assert world.install.call_args.args[:2] == (hass, entry)
        else:
            world.install.assert_not_called()

    asyncio.run(exercise())


def test_an_older_agent_stays_in_use_with_a_repair(monkeypatch):
    async def exercise():
        identity = "00:11:22:33:44:55"
        older = api.Status({}, identity, "1.2.1", "0.0.9")
        world = _setup_world(monkeypatch, AsyncMock(return_value=older))
        hass = station_hass()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options={**NO_LIVE, "agent_auto_update": False},
            unique_id=identity,
            async_on_unload=Mock(),
            async_create_background_task=Mock(side_effect=settings_task),
            # No poll is scheduled without an event loop of Home Assistant.
            pref_disable_polling=True,
        )
        # Not NotReady: the running agent is used, as documented.
        assert await integration.async_setup_entry(hass, entry) is None
        assert world.made[0].data == older
        world.issues.version.assert_called_with(hass, entry, "0.0.9", "0.1.2")

    asyncio.run(exercise())


def test_unload_keeps_the_runtime_when_a_platform_stays(monkeypatch):
    async def exercise():
        identity = "00:11:22:33:44:55"
        status = api.Status({}, identity, "1.2.1", "0.1.2")
        _setup_world(monkeypatch, AsyncMock(return_value=status))
        hass = station_hass()
        entry = SimpleNamespace(
            data={"agent_token": "t" * 43, "agent_tls_psk": "a" * 64},
            options=NO_LIVE,
            unique_id=identity,
            async_on_unload=Mock(),
            async_create_background_task=Mock(side_effect=settings_task),
            # No poll is scheduled without an event loop of Home Assistant.
            pref_disable_polling=True,
        )
        assert await integration.async_setup_entry(hass, entry) is None
        runtime = entry.runtime_data = Mock()
        runtime.smart_home.close = AsyncMock()
        runtime.feed.close = AsyncMock()
        runtime.cloud_rtc.socket = None
        runtime.door_stream.close = AsyncMock()
        order = []
        runtime.units.close.side_effect = lambda: order.append("units")

        async def platforms(entry, names):
            order.append("platforms")
            if not outcome:
                raise ConfigEntryError("unload_platforms_failed")

        hass.config_entries.async_unload_platforms_or_raise = platforms
        outcome = False
        # A platform that stays fails the unload; Home Assistant reports it.
        with pytest.raises(ConfigEntryError):
            await integration.async_unload_entry(hass, entry)
        runtime.units.close.assert_not_called()
        runtime.door_stream.close.assert_not_awaited()
        runtime.smart_home.close.assert_not_awaited()
        outcome = True
        assert await integration.async_unload_entry(hass, entry) is None
        assert order == ["platforms", "platforms", "units"]
        runtime.door_stream.close.assert_awaited_once_with()
        runtime.smart_home.close.assert_awaited_once_with()

    asyncio.run(exercise())


def test_only_a_gone_outdoor_units_device_may_be_removed():
    async def exercise():
        identity = "00:11:22:33:44:55"
        entry = SimpleNamespace(unique_id=identity, data={}, runtime_data=None)

        def device(*names):
            return SimpleNamespace(
                identifiers={(api.DOMAIN, f"{identity}{name}") for name in names}
            )

        async def removable(device):
            return await integration.async_remove_config_entry_device(
                None, entry, device
            )

        gone = device("_unit_30")
        # Before the station's units are known, nothing is removed.
        assert not await removable(gone)
        registry = CallRegistry(None, entry)
        entry.runtime_data = SimpleNamespace(units=registry)
        assert not await removable(gone)
        registry.table.build([("20", "Front"), ("21#2", "Garden")])
        # The station itself never goes, nor a unit it still has, by the
        # unit's id or by the address its lock names it with.
        assert not await removable(device(""))
        assert not await removable(device("", "_unit_30"))
        assert not await removable(device("_unit_20"))
        assert not await removable(device("_unit_21"))
        # A unit the station no longer lists may go.
        assert await removable(gone)
        registry.table.build([("20", "Front")])
        assert await removable(device("_unit_21"))

    asyncio.run(exercise())


def test_an_unknown_reason_is_never_shown_as_a_code():
    problem = repair_issues.connection_problem("some_new_code")
    assert problem["translation_key"] == "station_error"
    assert repair_issues.connection_problem("cannot_connect")["translation_key"] == (
        "cannot_connect"
    )


def test_setup_failure_closes_runtime_and_preserves_error(monkeypatch):
    async def exercise():
        runtime = Mock()
        runtime.async_config_entry_first_refresh = AsyncMock()
        runtime.feed.close = AsyncMock()
        runtime.door_stream = runtime.smart_home = None
        monkeypatch.setattr(integration, "StationCoordinator", lambda *_: runtime)
        monkeypatch.setattr(integration.device_installer, "running_agent", running())
        monkeypatch.setattr(integration, "async_setup_frontend", AsyncMock())
        monkeypatch.setattr(
            integration,
            "async_sync_entry_repair_issues",
            Mock(side_effect=RuntimeError("issues")),
        )
        entry = SimpleNamespace(
            data={"agent_tls_psk": "a" * 64}, options=NO_LIVE, async_on_unload=Mock()
        )
        with pytest.raises(RuntimeError, match="issues"):
            await integration.async_setup_entry(station_hass(), entry)
        runtime.feed.sync.assert_called_once()
        runtime.feed.close.assert_awaited_once()
        runtime.units.close.assert_called_once()

    asyncio.run(exercise())


def test_teardown_continues_after_panel_error():
    async def exercise():
        runtime = Mock()
        runtime.smart_home.close = AsyncMock(side_effect=RuntimeError("panel"))
        runtime.feed.close = AsyncMock()
        runtime.door_stream.close = AsyncMock()
        entry = SimpleNamespace(runtime_data=runtime)
        with pytest.raises(RuntimeError, match="panel"):
            await integration.async_unload_entry(station_hass(), entry)
        runtime.door_stream.close.assert_awaited_once()
        runtime.feed.close.assert_awaited_once()
        runtime.units.close.assert_called_once()

    asyncio.run(exercise())


def test_missing_single_values_are_unknown_until_station_goes_offline():
    from custom_components.bticino_c3x2 import binary_sensor, sensor

    runtime = SimpleNamespace(
        data=SimpleNamespace(identity="sample", raw={}), last_update_success=True
    )
    entry = SimpleNamespace(runtime_data=runtime, unique_id="sample")
    panel = binary_sensor.PanelBacklight(entry)
    metric = sensor.SystemMetric(runtime, "wifi_signal_dbm")
    unread = sensor.VoicemailCount(runtime)
    assert panel.available and panel.is_on is None
    assert metric.available and metric.native_value is None
    assert unread.available and unread.native_value is None
    runtime.last_update_success = False
    assert not panel.available and not metric.available and not unread.available
