"""A changed connection or login stays with its station; errors are known keys."""

import asyncio
import json
from pathlib import Path
from types import MappingProxyType
from unittest.mock import AsyncMock

import pytest
from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.components import http

from custom_components.bticino_c3x2 import api, config_flow

MAC = "00:11:22:33:44:55"
OTHER = "00:11:22:33:44:66"
STRINGS = Path(config_flow.__file__).with_name("strings.json")
CONNECTION = {"host": "192.0.2.80", "port": 22, "username": "root", "password": "p"}


def test_every_form_error_and_abort_has_a_string():
    strings = json.loads(STRINGS.read_text())["config"]
    assert config_flow.ERRORS | {"unknown"} <= set(strings["error"])
    assert {"unique_id_mismatch", "already_in_progress"} <= strings["abort"].keys()
    # A mismatch uses Home Assistant's own reason.
    assert "wrong_station" not in strings["abort"]


@pytest.mark.parametrize(
    ("raised", "shown"),
    [
        ("invalid_auth", "invalid_auth"),
        ("host_key_mismatch", "host_key_mismatch"),
        ("wrong_station", "wrong_station"),
        # Text the agent or a library sent is never shown as the error.
        ("The agent said <b>no</b>", "unknown"),
        ("", "unknown"),
        ("agent_missing", "unknown"),
    ],
)
def test_only_known_reasons_reach_the_form(raised, shown):
    assert config_flow.error_key(api.StationError(raised)) == shown


async def _hass(tmp_path, monkeypatch):
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parents[1] / "custom_components"
    )
    hass = core.HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    assert await bootstrap.async_load_base_functionality(hass)
    hass.auth = await auth_manager_from_config(hass, [], [])
    monkeypatch.setattr(http.HomeAssistantHTTP, "async_bind", AsyncMock())
    monkeypatch.setattr(
        http, "async_get_source_ip", AsyncMock(return_value="127.0.0.1")
    )
    # Setting the entry up is covered elsewhere.
    monkeypatch.setattr(
        hass.config_entries, "async_setup", AsyncMock(return_value=True)
    )
    return hass


def _entry():
    return config_entries.ConfigEntry(
        data={
            "host": "192.0.2.77",
            "port": 22,
            "username": "root",
            "password": "old",
            "host_key": "key-a",
            "agent_port": 8477,
            "agent_token": "t" * 43,
        },
        discovery_keys=MappingProxyType({}),
        domain=api.DOMAIN,
        minor_version=1,
        options={},
        source=config_entries.SOURCE_USER,
        subentries_data=None,
        title="BTicino C3X2",
        unique_id=MAC,
        version=1,
    )


def test_reconfigure_and_reauth_stay_with_their_station(tmp_path, monkeypatch):
    async def exercise():
        hass = await _hass(tmp_path, monkeypatch)
        flows = hass.config_entries.flow
        try:
            entry = _entry()
            await hass.config_entries.async_add(entry)
            reloads = []
            monkeypatch.setattr(
                hass.config_entries, "async_schedule_reload", reloads.append
            )
            monkeypatch.setattr(
                config_flow, "read_host_key", AsyncMock(return_value="key-b")
            )
            read = AsyncMock(return_value=api.Status({}, OTHER, "1.2.1", "0.1.2"))
            monkeypatch.setattr(config_flow, "ssh_status", read)
            access = {"agent_port": 8478, "agent_token": "n" * 43}
            install = AsyncMock(return_value=access)
            monkeypatch.setattr(config_flow.device_installer, "install", install)
            before = dict(entry.data)

            def suggestions(form):
                return {
                    str(field): field.description["suggested_value"]
                    for field in form["data_schema"].schema
                    if field.description and "suggested_value" in field.description
                }

            async def reconfigure(data):
                form = await flows.async_init(
                    api.DOMAIN,
                    context={"source": "reconfigure", "entry_id": entry.entry_id},
                )
                assert form["step_id"] == "reconfigure"
                assert suggestions(form) == {
                    k: entry.data[k] for k in ("host", "port", "username")
                }
                return await flows.async_configure(form["flow_id"], data)

            # Another station at the new address: nothing is installed or kept.
            result = await reconfigure(CONNECTION)
            assert (result["type"], result["reason"]) == (
                "abort",
                "unique_id_mismatch",
            )
            install.assert_not_awaited()
            assert dict(entry.data) == before and not reloads

            # A refused login and an unknown failure keep the form open.
            for raised, shown in (
                ("invalid_auth", "invalid_auth"),
                ("Traceback: secret", "unknown"),
            ):
                read.side_effect = api.StationError(raised)
                result = await reconfigure(CONNECTION)
                assert result["type"] == "form"
                assert result["errors"] == {"base": shown}
                assert suggestions(result) == {
                    k: CONNECTION[k] for k in ("host", "port", "username")
                }
                flows.async_abort(result["flow_id"])
            read.side_effect = None

            # A renewed login that reaches another station is refused too.
            entry.async_start_reauth(hass)
            await hass.async_block_till_done()
            (reauth,) = entry.async_get_active_flows(hass, {"reauth"})
            result = await flows.async_configure(reauth["flow_id"], {"password": "new"})
            assert (result["type"], result["reason"]) == (
                "abort",
                "unique_id_mismatch",
            )
            assert dict(entry.data) == before and not reloads

            # The own station at the new address takes the new connection
            # and keeps the outdoor units it learned from rings.
            learned = {"seen": [["u1", "21"]], "media": {"u1": True}}
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, "outdoor_units": learned}
            )
            read.return_value = api.Status({}, MAC, "1.2.1", "0.1.2")
            result = await reconfigure(CONNECTION)
            assert (result["type"], result["reason"]) == (
                "abort",
                "reconfigure_successful",
            )
            assert entry.data["host"] == "192.0.2.80"
            assert entry.data["host_key"] == "key-b"
            assert entry.data["agent_token"] == "n" * 43
            assert entry.data["outdoor_units"] == learned
            assert entry.unique_id == MAC
            assert reloads == [entry.entry_id]

            # A login the station refused before and that works now is used
            # again, even when it is the same.
            installer = config_flow.device_installer
            installer._installs[entry.entry_id] = installer._Installation(
                refused=installer._login_id(entry)
            )
            entry.async_start_reauth(hass)
            await hass.async_block_till_done()
            (reauth,) = entry.async_get_active_flows(hass, {"reauth"})
            result = await flows.async_configure(
                reauth["flow_id"], {"password": entry.data["password"]}
            )
            assert (result["type"], result["reason"]) == (
                "abort",
                "reauth_successful",
            )
            assert not installer.login_refused(entry)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(exercise())
