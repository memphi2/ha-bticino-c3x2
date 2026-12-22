"""A station that announces itself by mDNS is offered and followed."""

import asyncio
from ipaddress import ip_address
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.components import http
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from custom_components.bticino_c3x2 import api, config_flow
from custom_components.bticino_c3x2.door_session import HA_ENTRANCE_CALLS, LIVE_VIEW

MAC = "00:11:22:33:44:55"
NAME = f"BTicino-Classe300X2 [{MAC}]._workstation._tcp.local."


def announced(host="192.0.2.77", name=NAME):
    return ZeroconfServiceInfo(
        ip_address=ip_address(host),
        ip_addresses=[ip_address(host)],
        port=9,
        hostname="BTicino-Classe300X2.local.",
        type="_workstation._tcp.local.",
        name=name,
        properties={},
    )


@pytest.mark.parametrize(
    ("name", "mac"),
    [
        (NAME, MAC),
        (NAME.upper().replace("LOCAL.", "local."), MAC),
        # avahi numbers a host name that is taken.
        (f"BTicino-Classe300X2-2 [{MAC}]._workstation._tcp.local.", MAC),
        (f"OtherHost [{MAC}]._workstation._tcp.local.", None),
        ("BTicino-Classe300X2 [00:00:00:00:00:00]._workstation._tcp.local.", None),
        (f"BTicino-Classe300X2 [{MAC}]._http._tcp.local.", None),
        (f"x BTicino-Classe300X2 [{MAC}]._workstation._tcp.local.", None),
        ("BTicino-Classe300X2 [0011.2233.4455]._workstation._tcp.local.", None),
        (None, None),
    ],
)
def test_only_the_stations_own_announcement_names_it(name, mac):
    assert config_flow.announced_station(name) == mac


def test_manifest_listens_for_the_announcement():
    import json

    manifest = json.loads(
        (Path(config_flow.__file__).parent / "manifest.json").read_text()
    )
    assert manifest["zeroconf"] == [
        {"type": "_workstation._tcp.local.", "name": "bticino-classe300x2*"}
    ]


def test_discovery_confirms_installs_and_follows(tmp_path, monkeypatch):
    async def exercise():
        (tmp_path / "custom_components").symlink_to(
            Path(__file__).resolve().parents[1] / "custom_components"
        )
        hass = core.HomeAssistant(str(tmp_path))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        assert await bootstrap.async_load_base_functionality(hass)
        hass.auth = await auth_manager_from_config(hass, [], [])
        # The integration's dependencies load without a listener.
        monkeypatch.setattr(http.HomeAssistantHTTP, "async_bind", AsyncMock())
        monkeypatch.setattr(
            http, "async_get_source_ip", AsyncMock(return_value="127.0.0.1")
        )
        flows = hass.config_entries.flow
        try:
            keys = {"192.0.2.77": "key-a", "192.0.2.90": "key-a", "192.0.2.66": "x"}

            async def host_key(host, port):
                assert port == 22
                if host not in keys:
                    raise api.StationError("cannot_connect")
                return keys[host]

            monkeypatch.setattr(config_flow, "read_host_key", host_key)
            status = api.Status({}, MAC, "1.2.1", "0.1.2")
            monkeypatch.setattr(
                config_flow, "ssh_status", AsyncMock(return_value=status)
            )
            install = AsyncMock(return_value={"agent_port": 8477, "agent_token": "t"})
            monkeypatch.setattr(config_flow.device_installer, "install", install)
            # Setting the entry up is covered elsewhere.
            monkeypatch.setattr(
                hass.config_entries, "async_setup", AsyncMock(return_value=True)
            )
            reloads = []
            monkeypatch.setattr(
                hass.config_entries, "async_schedule_reload", reloads.append
            )

            # Another device's announcement starts nothing.
            other = await flows.async_init(
                api.DOMAIN,
                context={"source": "zeroconf"},
                data=announced(name=f"OtherHost [{MAC}]._workstation._tcp.local."),
            )
            assert (other["type"], other["reason"]) == ("abort", "not_c3x2")

            # A different station now at that address cannot claim this flow.
            stale = await flows.async_init(
                api.DOMAIN,
                context={"source": "zeroconf"},
                data=announced(name=NAME.replace(MAC, "00:11:22:33:44:56")),
            )
            rejected = await flows.async_configure(
                stale["flow_id"], {"port": 22, "username": "root", "password": "p"}
            )
            assert (rejected["type"], rejected["reason"]) == (
                "abort",
                "unique_id_mismatch",
            )
            install.assert_not_awaited()

            found = await flows.async_init(
                api.DOMAIN, context={"source": "zeroconf"}, data=announced()
            )
            # Nothing is installed before the user confirms with the login.
            assert found["type"] == "form" and found["step_id"] == "zeroconf_confirm"
            assert found["description_placeholders"] == {"host": "192.0.2.77"}
            assert "host" not in {str(key) for key in found["data_schema"].schema}
            install.assert_not_awaited()
            progress = flows.async_progress()[0]["context"]
            assert progress["title_placeholders"] == {
                "name": "BTicino C3X2",
                "host": "192.0.2.77",
            }
            assert progress["unique_id"] == MAC
            # The same announcement again does not open a second offer.
            again = await flows.async_init(
                api.DOMAIN, context={"source": "zeroconf"}, data=announced()
            )
            assert (again["type"], again["reason"]) == ("abort", "already_in_progress")

            # A refused login keeps the offer open.
            config_flow.ssh_status.side_effect = api.StationError("invalid_auth")
            refused = await flows.async_configure(
                found["flow_id"], {"port": 22, "username": "root", "password": "no"}
            )
            assert refused["errors"] == {"base": "invalid_auth"}
            assert refused["step_id"] == "zeroconf_confirm"
            config_flow.ssh_status.side_effect = None

            features = await flows.async_configure(
                found["flow_id"], {"port": 22, "username": "root", "password": "p"}
            )
            assert features["step_id"] == "features"
            assert features["data_schema"]({}) == {
                LIVE_VIEW: True,
                "call_destination": "ha",
                "visitor_recording_storage": "device",
                "smart_home_wall_edit": True,
                "smart_home_assist": True,
            }
            install.assert_not_awaited()
            done = await flows.async_configure(
                features["flow_id"], {LIVE_VIEW: True, "call_destination": "app"}
            )
            assert done["type"] == "create_entry"
            entry = done["result"]
            assert entry.unique_id == MAC
            assert entry.data["host"] == "192.0.2.77"
            assert entry.data["host_key"] == "key-a"
            from custom_components.bticino_c3x2.audio_options import recommended_audio

            assert entry.options == {
                **recommended_audio(),
                LIVE_VIEW: True,
                HA_ENTRANCE_CALLS: False,
                "internet_check": False,
                "snapshot_timestamp": True,
                "station_photo_seconds": 3,
                "snapshot_delay_seconds": 3,
                "snapshot_retention_days": 14,
                "snapshot_jpeg_quality": 90,
                "agent_auto_update": True,
                "visitor_recording_storage": "device",
                "wifi_settings_on_device": True,
                "station_logs_on_device": True,
                "station_patches": ["wlan-keepalive"],
            }
            assert install.await_args.args[2:] == (MAC, None, entry.options)

            async def seen(host):
                result = await flows.async_init(
                    api.DOMAIN, context={"source": "zeroconf"}, data=announced(host)
                )
                assert (result["type"], result["reason"]) == (
                    "abort",
                    "already_configured",
                )

            # A set-up station is not offered again.
            await seen("192.0.2.77")
            assert entry.data["host"] == "192.0.2.77" and not reloads
            # An address that shows another host key, or none, is not followed.
            await seen("192.0.2.66")
            await seen("192.0.2.50")
            assert entry.data["host"] == "192.0.2.77" and not reloads
            # The station's own key at a new address moves the entry there.
            await seen("192.0.2.90")
            assert entry.data["host"] == "192.0.2.90"
            assert reloads == [entry.entry_id]
        finally:
            await hass.async_stop(force=True)

    asyncio.run(exercise())


def test_discovery_ignores_other_entries_and_never_follows_without_a_pin(monkeypatch):
    flow = config_flow.ConfigFlow()
    unrelated = SimpleNamespace(unique_id="other", data={"host": "192.0.2.1"})
    station = SimpleNamespace(unique_id=MAC, data={"host": "192.0.2.2"})
    monkeypatch.setattr(flow, "async_set_unique_id", AsyncMock())
    monkeypatch.setattr(flow, "_async_current_entries", lambda: [unrelated, station])
    probe = AsyncMock()
    monkeypatch.setattr(config_flow, "read_host_key", probe)
    result = asyncio.run(flow.async_step_zeroconf(announced()))
    assert result["reason"] == "already_configured"
    probe.assert_not_awaited()
    assert station.data["host"] == "192.0.2.2"
