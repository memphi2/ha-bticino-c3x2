import asyncio
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import asyncssh
import pytest

from custom_components.bticino_c3x2 import api, audio_options, config_flow, diagnostics
from custom_components.bticino_c3x2.door_session import HA_ENTRANCE_CALLS, LIVE_VIEW

DATA = {
    "protocol": 1,
    "model": "C3X2",
    "firmware": "1.2.1",
    "agent_version": "0.1.2",
    "identity": "00:11:22:33:44:55",
    "capabilities": ["status"],
}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"model": "C300X"}, "wrong_device"),
        ({"protocol": True}, "unsupported_runtime"),
        ({"firmware": "1.1.5"}, "unsupported_runtime"),
        ({"firmware": "9.9.9"}, "unsupported_runtime"),
        ({"capabilities": ["status", "door"]}, "unsupported_runtime"),
        ({"identity": "02:11:22:33:44:55"}, "invalid_identity"),
        ({"identity": "00:00:00:00:00:00"}, "invalid_identity"),
        ({"agent_version": "0.3"}, "unsupported_runtime"),
        ({"agent_version": 3}, "unsupported_runtime"),
        ({"agent_version": "0.1.2;id"}, "unsupported_runtime"),
    ],
)
def test_contract(change, reason):
    with pytest.raises(api.StationError, match=reason):
        api.parse_status(json.dumps(DATA | change))


@pytest.mark.parametrize(
    "extra",
    [
        {"capabilities": ["status", "mqtt_door_events"]},
        {"voicemail": {"total": 1, "unread": 0}},
        {
            "capabilities": ["status", "voicemail_counts"],
            "voicemail": {"total": 0, "unread": 0, "latest_at": 123},
        },
        {
            "capabilities": ["status", "voicemail_counts"],
            "voicemail": {"total": 1, "unread": 0, "latest_at": -1},
        },
        {
            "capabilities": ["status", "voicemail_counts"],
            "voicemail": {"total": 0, "unread": 1},
        },
        {
            "capabilities": ["status", "voicemail_counts"],
            "voicemail": {"total": True, "unread": 0},
        },
        {
            "capabilities": ["status", "voicemail_counts"],
            "voicemail": {"total": -1, "unread": 0},
        },
        {
            "capabilities": ["status", "voicemail_counts"],
            "voicemail": {"total": 1, "unread": 0, "caller": "private"},
        },
        {"capabilities": ["status", "panel_lit"], "panel_lit": True},
        {"capabilities": ["status", "panel_level"], "panel_level": 0},
        {"capabilities": ["status", "station_address"], "station_address": 100},
        {"capabilities": ["status", "ring_volume"], "ring_volume": True},
        {
            "capabilities": ["status", "status_led_levels"],
            "status_led_levels": {"red": 0, "green": 1, "blue": -1},
        },
        {"ring_volume": 20},
        {"panel_lit": 1},
        {"panel_level": 2},
        {"station_address": 1},
        {"hardware_revision": "a"},
        {"display_digest": "0" * 64},
        {"flash_writes": {}},
        {"metrics": {}},
        {"status_led_levels": {}},
        # The answering machine's state is the agent's, not the probe's.
        {"capabilities": ["status", "voicemail_enabled"], "voicemail_enabled": 1},
        {
            "capabilities": ["status", "hardware_revision"],
            "hardware_revision": "unknown\n",
        },
        {"capabilities": ["status", "display_digest"], "display_digest": "installed"},
        {"display_ram_overlay": True},
        {
            "capabilities": ["status", "display_digest"],
            "display_digest": "1" * 64,
            "display_ram_overlay": 1,
        },
        {
            "capabilities": ["status", "system_metrics"],
            "metrics": {"cpu_frequency_khz": 0},
        },
    ],
)
def test_optional_status_fields_fail_closed(extra):
    with pytest.raises(api.StationError):
        api.parse_status(json.dumps(DATA | extra))


def test_conflicting_model_is_rejected():
    raw = json.dumps(DATA).replace(
        '"model": "C3X2"', '"model":"C300X", "model": "C3X2"'
    )
    with pytest.raises(api.StationError, match="invalid_response"):
        api.parse_status(raw)


def test_flow_and_diagnostics(monkeypatch):
    async def exercise():
        status = api.parse_status(json.dumps(DATA))
        flow = config_flow.ConfigFlow()
        flow.hass = Mock()
        flow.context = {}

        async def set_unique_id(identity):
            flow.context["unique_id"] = identity

        flow.async_set_unique_id = set_unique_id
        flow._abort_if_unique_id_configured = Mock()
        flow.async_create_entry = Mock()
        flow.async_show_form = Mock()
        read = AsyncMock(side_effect=[api.StationError("invalid_auth"), status, status])
        monkeypatch.setattr(config_flow, "ssh_status", read)
        # The host key is taken from the station at the first connection.
        monkeypatch.setattr(
            config_flow, "read_host_key", AsyncMock(return_value="fixture")
        )
        access = {"agent_port": 8477, "agent_token": "t" * 43}
        install = AsyncMock(side_effect=[api.StationError("agent_unreachable"), access])
        monkeypatch.setattr(config_flow.device_installer, "install", install)
        config = {"password": "secret", "host": "private"}
        # Nothing is installed on a station that refused the login.
        await flow.async_step_ssh(config)
        assert flow.async_show_form.call_args.kwargs["errors"] == {
            "base": "invalid_auth"
        }
        assert flow.async_show_form.call_args.kwargs["step_id"] == "ssh"
        install.assert_not_awaited()
        # A station that answered asks next what it is set up for.
        await flow.async_step_ssh(config)
        assert flow.async_show_form.call_args.kwargs["step_id"] == "features"
        install.assert_not_awaited()
        chosen = {
            LIVE_VIEW: True,
            HA_ENTRANCE_CALLS: False,
            "smart_home_assist": False,
            "smart_home_wall_edit": False,
        }

        async def executor(function, *args):
            return function(*args)

        flow.hass.async_add_executor_job = executor
        answer = {
            LIVE_VIEW: True,
            "call_destination": "app",
            "smart_home_assist": False,
            "smart_home_wall_edit": False,
            "visitor_recording_storage": "ram_empty",
        }
        await flow.async_step_features(answer)
        assert flow.async_show_form.call_args.kwargs["step_id"] == "features"
        assert flow.async_show_form.call_args.kwargs["errors"] == {
            "base": "agent_unreachable"
        }
        flow.async_create_entry.assert_not_called()
        retry = flow.async_show_form.call_args.kwargs["data_schema"]({})
        assert not retry["smart_home_assist"] and not retry["smart_home_wall_edit"]
        await flow.async_step_features(answer)
        options = (
            audio_options.recommended_audio()
            | chosen
            | {
                "agent_auto_update": True,
                "internet_check": False,
                "visitor_recording_storage": "ram_empty",
                "wifi_settings_on_device": True,
                "station_logs_on_device": True,
                "station_patches": ["wlan-keepalive"],
                "snapshot_timestamp": True,
                "station_photo_seconds": 3,
                "snapshot_delay_seconds": 3,
                "snapshot_retention_days": 14,
                "snapshot_jpeg_quality": 90,
            }
        )
        stored = config | {"host_key": "fixture"}
        install.assert_awaited_with(flow.hass, stored, DATA["identity"], None, options)
        flow.async_create_entry.assert_called_once_with(
            title="BTicino C3X2", data=stored | access, options=options
        )
        entry = SimpleNamespace(
            unique_id=DATA["identity"],
            runtime_data=SimpleNamespace(data=status, last_update_success=False),
            options={"stt_entity": "stt.private"},
            data={},
        )
        assert await diagnostics.async_get_config_entry_diagnostics(None, entry) == {
            "reachable": False,
            "media_readiness": {
                "station_reachable": False,
                "live_enabled": False,
                "event_feed_ready": False,
                "session_active": False,
                "outdoor_unit_configured": False,
                "last_setup_problem": None,
            },
            "door_buttons": 0,
            "staircase_light_buttons": 0,
            "outdoor_units": 0,
            # Whether one is chosen, not which.
            "visitor_ai_configured": False,
            "stt_configured": True,
            "assist": {
                "enabled": True,
                "supported": False,
                "satellite_loaded": False,
                "satellite_state": None,
                "mic_open": False,
                "assistant": None,
                "last_result": None,
            },
            "firmware": "1.2.1",
            "agent_version": "0.1.2",
            "capabilities": ["status"],
        }

    asyncio.run(exercise())


def test_display_diagnostics_only_hash_an_explicitly_requested_build(monkeypatch):
    async def exercise():
        assert await diagnostics.async_get_config_entry_diagnostics(
            None, SimpleNamespace()
        ) == {"reachable": None}
        station = api.parse_status(json.dumps(DATA))
        known = diagnostics._known_display_builds()[station.firmware]
        # The SSH probe leaves the display out; only the agent asks for it.
        assert "[[ $parts == *,display,* ]] && gui_hash=" in api.agent_script()
        coordinator = SimpleNamespace(data=station, last_update_success=True)
        entry = SimpleNamespace(
            runtime_data=coordinator,
            options={},
            unique_id=station.identity,
            data={"password": "private"},
        )
        read = AsyncMock()
        monkeypatch.setattr(diagnostics, "read_status", read)

        async def local_job(fn, *args):
            return fn(*args)

        hass = SimpleNamespace(async_add_executor_job=local_job)
        levels = {"red": 0, "green": 4, "blue": 8}
        for result, state in (
            (
                replace(
                    station, raw={"display_digest": known, "status_led_levels": levels}
                ),
                "expected",
            ),
            (replace(station, raw={"display_digest": "0" * 64}), "different"),
            (
                api.parse_status(
                    json.dumps(
                        DATA
                        | {
                            "capabilities": ["status", "display_digest"],
                            "display_digest": "0" * 64,
                            "display_ram_overlay": True,
                        }
                    )
                ),
                "ram_overlay",
            ),
            (
                replace(
                    station,
                    identity="00:11:22:33:44:66",
                    raw={"display_digest": known, "status_led_levels": levels},
                ),
                "station_changed",
            ),
            (station, "unavailable"),
        ):
            read.return_value = result
            report = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
            assert report["display_build"]["status"] == state
            assert report.get("status_led_levels") == (
                levels if state == "expected" else None
            )
            if state in ("expected", "different", "ram_overlay"):
                assert report["display_build"]["sha256"] == result.raw["display_digest"]
            else:
                assert "sha256" not in report["display_build"]
            assert "private" not in json.dumps(
                report
            ) and station.identity not in json.dumps(report)
            read.assert_awaited_with(hass, entry.data, include_display=True)
        read.side_effect = api.StationError("cannot_connect")
        report = await diagnostics.async_get_config_entry_diagnostics(hass, entry)
        assert report["display_build"] == {"status": "unavailable"}

    asyncio.run(exercise())


def test_supplied_key_only():
    from custom_components.bticino_c3x2.ssh_key import import_private_key

    key = asyncssh.generate_private_key("ssh-ed25519")
    encoded = key.export_private_key("openssh", passphrase="fixture").decode()
    assert (
        import_private_key(encoded.replace("\n", "\r\n"), "fixture").public_data
        == key.public_data
    )
    with pytest.raises(ValueError, match="invalid_ssh_key"):
        import_private_key("unparseable", "")


def test_agent_version_has_one_source(tmp_path):
    # native_agent/VERSION is copied into the bundle; HA and the probe read it.
    root = Path(__file__).parents[1]
    shipped = (root / "native_agent" / "VERSION").read_text().strip()
    assert api.shipped_version() == shipped
    assert api.agent_script().startswith(f"C3X2_AGENT_VERSION={shipped}\n")
    # Another release is accepted and reported as it is.
    assert (
        api.parse_status(json.dumps(DATA | {"agent_version": "0.2.9"})).agent_version
        == "0.2.9"
    )
    for source in (
        root / "native_agent" / "scripts" / "status.bash",
        root / "custom_components" / "bticino_c3x2" / "api.py",
    ):
        assert f'"{shipped}"' not in source.read_text()
    probe = root / "native_agent" / "scripts" / "status.bash"
    env = {"PATH": "/usr/bin:/bin"}
    # Without a version the probe refuses; with one it goes on to the model.
    assert subprocess.run(["bash", probe], check=False, env=env).returncode == 21
    assert (
        subprocess.run(
            ["bash", probe], check=False, env=env | {"C3X2_AGENT_VERSION": "1.2.3;x"}
        ).returncode
        == 21
    )
    assert (
        subprocess.run(
            ["bash", probe], check=False, env=env | {"C3X2_AGENT_VERSION": shipped}
        ).returncode
        == 20
    )


def test_the_module_list_gives_the_targets():
    from custom_components.bticino_c3x2.targets import Target

    status = api.parse_status(json.dumps(DATA))
    assert not status.inventory and status.targets == ()
    # Not read: the status stays as it is.
    assert api.with_modules(status, None) is status
    light = Target("BNSL", "l", "Hall", "17")
    unit = Target("BNEU", "u", "Gate", "20")
    actuator = Target("BNOT", "a", "Garage", "235")
    on_interface = Target("BNOT", "b", "Shed", "236#2")
    read = api.with_modules(status, (light, unit, actuator, on_interface))
    assert read.inventory and read.targets == (light,)
    assert read.outdoor_units == (unit,) and read.equipment == (actuator,)
    # An empty list is a read one.
    assert api.with_modules(status, ()).inventory
    # A status that announces a module inventory of its own is refused.
    with pytest.raises(api.StationError, match="unsupported_runtime"):
        api.parse_status(
            json.dumps(DATA | {"capabilities": ["status", "module_inventory"]})
        )


@pytest.mark.parametrize(
    ("baseline", "state", "delta"),
    [
        (None, "baseline_unavailable", None),
        ({"writes": 8, "sectors": 70}, "counter_reset", None),
        ({"writes": 1, "sectors": 90}, "counter_reset", None),
        (
            {"writes": 7, "sectors": 80},
            "available",
            {"writes": 0, "sectors": 0, "bytes": 0},
        ),
        (
            {"writes": 4, "sectors": 64},
            "available",
            {"writes": 3, "sectors": 16, "bytes": 8192},
        ),
    ],
)
def test_flash_diagnostics(monkeypatch, baseline, state, delta):
    flash = {
        "active": True,
        "overlay": None,
        "health": None,
        "current": {"writes": 7, "sectors": 80},
        "baseline": baseline,
    }
    station = api.parse_status(json.dumps(DATA))
    current = api.parse_status(
        json.dumps(
            DATA
            | {
                "capabilities": ["status", "flash_writes"],
                "flash_writes": flash,
            }
        )
    )
    read = AsyncMock(return_value=current)
    monkeypatch.setattr(diagnostics, "read_status", read)
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(data=station, last_update_success=True),
        options={},
        unique_id=station.identity,
        data={},
    )
    report = asyncio.run(diagnostics.async_get_config_entry_diagnostics(None, entry))
    assert report["flash_writes"] == {
        "status": state,
        "since_boot": {"writes": 7, "sectors": 80, "bytes": 40960},
        "since_ram_protection": delta,
    }
    read.return_value = replace(current, identity="different")
    assert "flash_writes" not in asyncio.run(
        diagnostics.async_get_config_entry_diagnostics(None, entry)
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {},
        {"writes": True, "sectors": 0},
        {"writes": -1, "sectors": 0},
        {"writes": 1, "sectors": 2**64},
        {"writes": 1, "sectors": 4, "secret": "private"},
    ],
)
def test_bad_flash_counters(bad):
    with pytest.raises(api.StationError, match="invalid_response"):
        api.parse_status(
            json.dumps(
                DATA
                | {
                    "capabilities": ["status", "flash_writes"],
                    "flash_writes": {
                        "active": True,
                        "overlay": None,
                        "health": None,
                        "current": bad,
                        "baseline": None,
                    },
                }
            )
        )


def test_display_overlay_requires_same_ram_file(tmp_path):
    probe = api.agent_script()
    check = probe[probe.index("panel_overlay() {") : probe.index("display_digest() {")]
    check = check.replace("/run/bticino-c3x2-favourite/candidate.so", "candidate.so")
    script = (
        check
        + """
stat() { printf '%s' "$fs"; }
set -e
echo sample >candidate.so
cp candidate.so other
ln candidate.so mounted
fs=tmpfs
panel_overlay mounted
if panel_overlay other; then exit 1; fi
fs=ext4
if panel_overlay mounted; then exit 1; fi
fs=tmpfs
rm candidate.so
ln -s mounted candidate.so
if panel_overlay mounted; then exit 1; fi
exit 0
"""
    )
    subprocess.run(["bash", "-c", script], cwd=tmp_path, check=True)


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_nonfinite_station_fields_are_rejected(literal):
    with pytest.raises(api.StationError, match="invalid_response"):
        api.parse_status(json.dumps(DATA)[:-1] + ', "unexpected": ' + literal + "}")


def test_disconnected_panel_diagnostics_keep_last_health_without_reconnecting(
    monkeypatch,
):
    station = api.parse_status(json.dumps(DATA))
    panel = SimpleNamespace(
        last_camera={"status": "closed"},
        last_exit="timeout",
        last_failure="backlight",
        last_seconds=30,
        last_heartbeat=2,
        panel_version="1.2.3",
        display=SimpleNamespace(state="ready"),
        favourite=SimpleNamespace(state="ready", last_restore="ok"),
    )
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(
            data=station, last_update_success=False, smart_home=panel
        ),
        options={},
        unique_id=station.identity,
        data={"password": "private"},
    )
    read = AsyncMock()
    monkeypatch.setattr(diagnostics, "read_status", read)
    result = asyncio.run(diagnostics.async_get_config_entry_diagnostics(None, entry))
    read.assert_not_awaited()
    assert result["panel_version"] == "1.2.3"
    assert result["smart_home_camera"] == panel.last_camera
    assert result["smart_home_last_exit"] == "timeout"
    assert result["smart_home_last_seconds"] == 30
    assert result["smart_home_last_failure"] == "backlight"
    assert result["smart_home_heartbeat"] == 2
    assert result["smart_home_display"] == result["smart_home_favourite"] == "ready"
    assert result["smart_home_last_restore"] == "ok"
    assert "private" not in json.dumps(result)


def test_diagnostics_limit_installer_fields_during_session(monkeypatch):
    station = api.parse_status(json.dumps(DATA))
    session = {"phase": "connected"}
    audio = {"packets": 17}
    peer = SimpleNamespace(audio_stats=AsyncMock(return_value=audio))
    runtime = SimpleNamespace(
        data=station,
        last_update_success=True,
        door_stream=SimpleNamespace(peer=peer),
        feed=SimpleNamespace(
            ready=True, sessions=SimpleNamespace(report=lambda: session)
        ),
    )
    entry = SimpleNamespace(
        runtime_data=runtime, options={}, unique_id=station.identity, data={}
    )
    installed = {"version": "1", "patches": {}}
    monkeypatch.setattr(
        diagnostics.device_installer,
        "report",
        lambda identity: installed | {"password": "private"},
    )
    monkeypatch.setattr(diagnostics, "read_status", AsyncMock(return_value=station))
    report = asyncio.run(diagnostics.async_get_config_entry_diagnostics(None, entry))
    assert report["session"] == session
    assert report["station_audio"] == audio
    assert report["station_install"] == installed
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize(
    "changes",
    [
        {"unexpected": 1},
        {"active": 1},
        {"baseline": {"writes": 0, "sectors": 1}},
        {"overlay": {"total": 1, "free": 0}},
    ],
)
def test_flash_rejects_inconsistent_inactive_storage(changes):
    from custom_components.bticino_c3x2 import flash

    inactive = {
        "current": {"writes": 1, "sectors": 2},
        "baseline": None,
        "active": False,
        "overlay": None,
        "health": None,
    }
    with pytest.raises(api.StationError, match="invalid_response"):
        flash.validate(inactive | changes)


def test_unknown_flash_wear_is_not_reported_as_zero():
    from custom_components.bticino_c3x2 import flash

    assert flash.wear(0) is None
    assert flash.wear(255) is None


def test_station_ssh_setup_and_missing_exit_status(monkeypatch):
    from unittest.mock import MagicMock

    async def run():
        key = asyncssh.generate_private_key("ssh-ed25519")
        probe = AsyncMock(return_value=key)
        monkeypatch.setattr(asyncssh, "get_server_host_key", probe)
        config = {
            "host": "example.invalid",
            "port": 22,
            "username": "demo",
            "host_key": await api.read_host_key("example.invalid", 22),
            "private_key": key.export_private_key().decode(),
        }

        async def execute(fn, *args):
            return fn(*args)

        hass = SimpleNamespace(async_add_executor_job=execute)
        options = await api.connection_options(hass, config)
        assert options["known_hosts"][0][0].public_data == key.public_data
        assert options["preferred_auth"] == ["publickey"]
        for reason, changes in (
            ("invalid_auth", {"private_key": ""}),
            ("invalid_host_key", {"host_key": "invalid"}),
            ("invalid_ssh_key", {"private_key": "invalid"}),
        ):
            with pytest.raises(api.StationError, match=reason):
                await api.connection_options(hass, config | changes)
        probe.return_value = None
        with pytest.raises(api.StationError, match="cannot_connect"):
            await api.read_host_key(config["host"], 22)
        probe.side_effect = TimeoutError
        with pytest.raises(api.StationError, match="cannot_connect"):
            await api.read_host_key(config["host"], 22)
        connect = MagicMock()
        monkeypatch.setattr(asyncssh, "connect", connect)
        monkeypatch.setattr(api, "agent_script", lambda: "probe")
        run = connect.return_value.__aenter__.return_value.run
        run.return_value = SimpleNamespace(exit_status=0, stdout=json.dumps(DATA))
        assert (await api.ssh_status(hass, config)).identity == DATA["identity"]
        for code, reason in (
            (None, "invalid_response"),
            (20, "wrong_device"),
            (0, "invalid_response"),
        ):
            run.return_value = SimpleNamespace(exit_status=code, stdout=None)
            with pytest.raises(api.StationError, match=reason):
                await api.ssh_status(hass, config)

    asyncio.run(run())
