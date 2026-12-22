"""Home Assistant's RAM installer against the real agent and a fake station root.

The SSH connection is a local shell; the station's installer script runs
unchanged inside the fake root of ``ram_station``. No device is contacted.
"""

import asyncio
import json
import logging
import shutil
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
from agent_double import Hass
from ram_station import (
    AM,
    AV,
    BUSY,
    CONNMAN,
    IDENTITY,
    IDLE,
    REFUSED_TABLES,
    SOUND,
    WIFI,
    Station,
    release,
    table,
)
from test_native_agent import AGENT, Broker, free_port, host_binary

from custom_components.bticino_c3x2 import api, device_installer, ram_guard
from custom_components.bticino_c3x2.api import StationError
from custom_components.bticino_c3x2.door_session import LIVE_VIEW

VERSION = (AGENT / "VERSION").read_text().strip()
RESTART = "restart bt_answering_machine,bt_av_media"


class LocalShell:
    """Stands in for the station's SSH server: commands run in a local shell."""

    def __init__(self):
        self.commands = []
        self.fail_at = None  # the command with this text ends the connection

    @asynccontextmanager
    async def connect(self, host, **options):
        yield self

    def get_extra_info(self, name):
        return ("192.0.2.10", 40000) if name == "sockname" else None

    async def run(self, command, input=None, encoding=None):
        self.commands.append(command)
        if self.fail_at is not None and self.fail_at in command:
            raise ConnectionResetError("connection lost")
        process = await asyncio.create_subprocess_exec(
            "/bin/bash",
            "-c",
            command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await process.communicate(input)
        return SimpleNamespace(exit_status=process.returncode, stdout=out, stderr=err)


@pytest.fixture
def world(tmp_path, monkeypatch):
    if not shutil.which("flock") or not shutil.which("setsid"):
        pytest.skip("flock and setsid are required")
    program = host_binary().read_bytes()
    broker = Broker()
    station = Station(tmp_path)
    model = tmp_path / "model.xml"
    model.write_text(f"<ver_webserver>{api.SUPPORTED_FIRMWARE}</ver_webserver>\n")
    monkeypatch.setattr(device_installer, "MODEL_FILE", str(model))
    shell = LocalShell()
    port = free_port()
    state = SimpleNamespace(
        station=station,
        shell=shell,
        broker=broker,
        config={"host": "127.0.0.1", "agent_port": port},
        bundle=release(VERSION, program, table(station.root)),
        program=program,
    )

    def settings(config):
        # Keep the agent of this machine on loopback and off the real paths.
        return json.dumps(
            station.settings(port, broker.port, token=config["agent_token"])
            | {
                "maintenance_token": config["agent_maintenance_token"],
                "tls_psk": config["agent_tls_psk"],
            }
        ).encode()

    async def options(hass, config):
        return {}

    monkeypatch.setattr(
        device_installer.ram_guard,
        "command",
        lambda *, check_only=False, options=None: (
            "true # protected" if check_only else "true # protect"
        ),
    )
    monkeypatch.setattr(device_installer, "RAM", str(station.root / "var/volatile"))
    monkeypatch.setattr(device_installer, "BASE", str(station.dir))
    monkeypatch.setattr(
        device_installer,
        "IDENTITY_FILE",
        str(station.root / "sys/class/net/wlan0/address"),
    )
    monkeypatch.setattr(
        device_installer,
        "SHELL_PREFIX",
        f"export C3X2_ROOT={station.root}; PATH={station.root}/test-bin:$PATH; ",
    )
    monkeypatch.setattr(device_installer, "bundle", lambda: state.bundle)
    monkeypatch.setattr(device_installer, "_settings", settings)
    monkeypatch.setattr(device_installer, "connection_options", options)
    monkeypatch.setattr(device_installer.asyncssh, "connect", shell.connect)
    monkeypatch.setattr(device_installer, "_REPORTS", {})
    try:
        yield state
    finally:
        station.close()
        broker.close()


NO_LIVE = {LIVE_VIEW: False}


def entry_of(world, access, **options):
    return SimpleNamespace(
        data={**world.config, "agent_tls_psk": "a" * 64, **access},
        options=options,
        unique_id=IDENTITY,
        entry_id="entry",
    )


def exercise(world, monkeypatch, body):
    async def run():
        async with aiohttp.ClientSession() as session:
            monkeypatch.setattr(api, "async_get_clientsession", lambda hass: session)
            await body()

    asyncio.run(run())


def uploads(world):
    return [c for c in world.shell.commands if 'mkdir "$base/incoming"' in c]


def test_install_writes_only_ram_and_reuses_stored_access(world, monkeypatch):
    station = world.station

    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        assert set(access) == {
            "agent_port",
            "agent_tls_psk",
            "agent_token",
            "agent_maintenance_token",
        }
        assert access["agent_token"] != access["agent_maintenance_token"]
        client = api.agent(Hass(), {**world.config, **access})
        assert (await client.health())["version"] == VERSION
        assert (await client.state())["identity"] == IDENTITY
        assert station.only_ram_written() and station.mounts() == []
        assert not (station.dir / "agent.out").exists()
        assert not station.lines("restart") and not station.lines("reboot")
        assert station.rules() == [
            f"INPUT -i wlan0 -s 192.0.2.10/32 -p tcp --dport {access['agent_port']} -j ACCEPT",
            "INPUT -i wlan0 -s 192.0.2.10/32 -p udp -j ACCEPT",
        ]
        assert device_installer.report(IDENTITY)["patches"] == {
            "door-sound": "off",
            "wlan-keepalive": "off",
            "original-am": "off",
            "free-channel": "off",
        }
        # An entry that has its access keeps it: same token, same running agent.
        pid = (station.dir / "agent.pid").read_text()
        world.shell.commands.clear()
        again = await device_installer.install(
            Hass(), world.config, IDENTITY, {**world.config, **access}, NO_LIVE
        )
        assert again == access and not uploads(world)
        assert (station.dir / "agent.pid").read_text() == pid
        assert (await client.state())["identity"] == IDENTITY
        # Without it, new secrets replace the old ones and only the agent restarts.
        fresh = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        assert fresh["agent_token"] != access["agent_token"]
        assert (station.dir / "agent.pid").read_text() != pid
        with pytest.raises(StationError, match="cannot_connect"):
            await client.state()

    exercise(world, monkeypatch, body)


def test_ensure_covers_the_services_and_puts_all_back_after_a_reboot(
    world, monkeypatch, caplog
):
    station = world.station

    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        entry = entry_of(world, access, **{LIVE_VIEW: True})
        client = await device_installer.ensure(Hass(), entry)
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]
        assert station.lines("restart") == [RESTART]
        assert "original_am_home_call_v1" in (await client.capabilities())["features"]
        assert await client.entrance_recipient() == "ha"
        assert device_installer.report(IDENTITY)["patches"]["original-am"] == "active"
        assert station.only_ram_written()

        # In place: neither an upload nor a restart, the agent keeps running.
        pid = (station.dir / "agent.pid").read_text()
        station.log.write_text("")
        world.shell.commands.clear()
        await device_installer.ensure(Hass(), entry)
        assert not uploads(world) and station.lines() == ["watchdog"]
        assert (station.dir / "agent.pid").read_text() == pid

        # The station restarts: RAM is empty, the original services run.
        station.boot()
        with pytest.raises(StationError, match="cannot_connect"):
            await client.health()
        world.shell.commands.clear()
        client = await device_installer.ensure(Hass(), entry)
        assert uploads(world) and station.lines("restart") == [RESTART]
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]
        # The entry's own secrets again: Home Assistant needs no new ones.
        assert (await client.state())["identity"] == IDENTITY
        assert "original_am_home_call_v1" in (await client.capabilities())["features"]
        assert station.only_ram_written() and not station.lines("reboot")

        # Only the agent ended: it alone is started, nothing is restarted.
        import os
        import signal

        os.kill(int((station.dir / "agent.pid").read_text()), signal.SIGKILL)
        station.log.write_text("")
        world.shell.commands.clear()
        await device_installer.ensure(Hass(), entry)
        assert not uploads(world) and not station.lines("restart")
        assert (await client.health())["version"] == VERSION

        # A changed release goes the same way: original first, then the new one.
        world.bundle = release(
            VERSION,
            world.program,
            world.bundle[1]["patches.conf"],
            extra={"notes": b"new\n"},
        )
        station.log.write_text("")
        await device_installer.ensure(Hass(), entry)
        assert station.lines("restart") == [RESTART, RESTART]
        assert (station.dir / "notes").read_bytes() == b"new\n"
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]

        # Removing the entry leaves an original station and no directory.
        station.log.write_text("")
        await device_installer.remove(Hass(), entry.data, entry.unique_id)
        assert not station.dir.exists() and station.mounts() == []
        assert station.rules() == [] and station.lines("restart") == [RESTART]
        assert station.running("bt_answering_machine") == f"/{AM}"
        assert station.only_ram_written()
        await device_installer.remove(
            Hass(), entry.data, entry.unique_id
        )  # nothing there: no error

    exercise(world, monkeypatch, body)


def test_the_ram_copy_follows_the_options(world, monkeypatch):
    started = []

    def command(*, check_only=False, options=None):
        if not check_only:
            if options.get(ram_guard.RECORDINGS) == "other":
                raise ValueError
            started.append(options)
        return "true"

    monkeypatch.setattr(device_installer.ram_guard, "command", command)
    chosen = {**NO_LIVE, "wifi_settings_on_device": False}
    changed = {**NO_LIVE, "station_logs_on_device": False}

    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, chosen
        )
        await device_installer.ensure(Hass(), entry_of(world, access, **changed))
        assert started == [chosen, changed]
        broken = entry_of(world, access, **{ram_guard.RECORDINGS: "other"})
        with pytest.raises(StationError, match="ram_protection_failed"):
            await device_installer.ensure(Hass(), broken)

    exercise(world, monkeypatch, body)


def test_the_free_channel_option_reaches_the_station_and_goes_again(
    world, monkeypatch, caplog
):
    station = world.station

    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        chosen = {LIVE_VIEW: True, device_installer.FREE_CHANNEL: True}
        await device_installer.ensure(Hass(), entry_of(world, access, **chosen))
        assert device_installer.report(IDENTITY)["patches"]["free-channel"] == "active"
        assert (station.dir / "free-channel").exists()
        assert station.lines("restart") == [RESTART]

        # Off: the answering machine starts once more, without it.
        station.log.write_text("")
        chosen[device_installer.FREE_CHANNEL] = False
        await device_installer.ensure(Hass(), entry_of(world, access, **chosen))
        assert device_installer.report(IDENTITY)["patches"]["free-channel"] == "off"
        assert not (station.dir / "free-channel").exists()
        assert station.lines("restart") == [RESTART]

        # Other bytes at its place: the station says so, nothing else changes.
        (station.root / "anchor-differs").write_text("")
        chosen[device_installer.FREE_CHANNEL] = True
        await device_installer.ensure(Hass(), entry_of(world, access, **chosen))
        assert (
            device_installer.report(IDENTITY)["patches"]["free-channel"]
            == "skipped:anchor_mismatch"
        )
        assert "free-channel was not applied: anchor_mismatch" in caplog.text
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]
        assert station.only_ram_written()

    exercise(world, monkeypatch, body)


def test_first_install_applies_the_features_chosen_in_setup(world, monkeypatch):
    station = world.station

    async def body():
        # No choice stored yet: the setup defaults put the live picture on.
        access = await device_installer.install(Hass(), world.config, IDENTITY)
        photo = station.dir / "photo-delay.json"
        assert not photo.exists()
        entry = entry_of(
            world,
            access,
            station_photo_seconds=3,
            stream_width=960,
            stream_height=576,
            stream_fps=25,
            stream_bitrate=4014,
        )
        settings = station.dir / "stream-settings"
        assert not settings.exists()
        await device_installer.ensure(Hass(), entry)
        assert json.loads(settings.read_text()) == {
            "width": 960,
            "height": 576,
            "fps": 25,
            "bitrate": 4014000,
        }
        settings.unlink()  # A new RAM bundle has no previous settings.
        await device_installer.ensure(Hass(), entry)
        assert json.loads(photo.read_text()) == {"seconds": 3}
        assert json.loads(settings.read_text())["fps"] == 25
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]
        assert station.lines("restart") == [RESTART]
        assert device_installer.report(IDENTITY)["patches"]["original-am"] == "active"
        assert station.only_ram_written()

    exercise(world, monkeypatch, body)


def test_station_in_a_call_defers_and_a_running_agent_stays_in_use(
    world, monkeypatch, caplog
):
    station = world.station

    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        entry = entry_of(world, access, **{LIVE_VIEW: True})
        (station.root / "call-state").write_text(BUSY)
        station.log.write_text("")
        # The agent answers: the entry keeps working, the overlay waits.
        tasks = []

        def background(hass, coroutine, name):
            tasks.append(asyncio.ensure_future(coroutine))
            return tasks[-1]

        entry.async_create_background_task = background
        recovery = device_installer.Recovery(Hass(), entry)
        with caplog.at_level(logging.INFO):
            recovery.request()
            await tasks[-1]
        assert "station_busy" in caplog.text and "in place again" not in caplog.text
        assert station.mounts() == [] and not station.lines()
        # The call is over: a good poll after the pause applies the options.
        (station.root / "call-state").write_text(IDLE)
        recovery.not_before = 0.0
        recovery.reachable()
        await tasks[-1]
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]
        # After a restart there is no agent: the entry is not ready yet.
        station.boot()
        station.log.write_text("")
        (station.root / "call-state").write_text(BUSY)
        with pytest.raises(StationError, match="station_busy"):
            await device_installer.ensure(Hass(), entry)
        assert station.mounts() == [] and not station.lines("restart")
        assert station.rules() == [] and station.only_ram_written()
        # Removal waits for the call to end instead of restarting under it.
        (station.root / "call-state").write_text(IDLE)
        await device_installer.ensure(Hass(), entry)
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]
        (station.root / "call-state").write_text(BUSY)
        pauses = []

        async def pause(seconds):
            pauses.append(seconds)
            if len(pauses) == 2:
                (station.root / "call-state").write_text(IDLE)

        monkeypatch.setattr(device_installer.asyncio, "sleep", pause)
        await device_installer.remove(Hass(), entry.data, entry.unique_id)
        assert pauses == [10, 10] and not station.dir.exists()
        assert station.mounts() == []

    exercise(world, monkeypatch, body)


@pytest.mark.parametrize("version", ["1.1.5", "9.9.9", ""])
def test_unsupported_firmware_stops_before_ram_setup(world, monkeypatch, version):
    from pathlib import Path

    Path(device_installer.MODEL_FILE).write_text(
        f"<ver_webserver>{version}</ver_webserver>"
    )

    async def body():
        with pytest.raises(StationError, match="unsupported_runtime"):
            await device_installer.install(
                Hass(), world.config, IDENTITY, None, NO_LIVE
            )
        assert len(world.shell.commands) == 1
        assert not world.station.dir.exists()

    exercise(world, monkeypatch, body)


def test_changed_media_file_keeps_the_agent_and_reports_the_skipped_patch(
    world, monkeypatch, caplog
):
    station = world.station
    (station.root / AV).write_bytes(b"another firmware\n")
    station.flash = station.firmware_files()

    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        entry = entry_of(
            world,
            access,
            **{LIVE_VIEW: True, device_installer.STATION_PATCHES: ["wlan-keepalive"]},
        )
        with caplog.at_level(logging.WARNING):
            client = await device_installer.ensure(Hass(), entry)
        assert "original-am was not applied: original_mismatch" in caplog.text
        assert device_installer.report(IDENTITY)["patches"] == {
            "door-sound": "active",
            "original-am": "skipped:original_mismatch",
            "wlan-keepalive": "active",
            "free-channel": "off",
        }
        assert station.mounts() == [f"/{CONNMAN}", f"/{WIFI}", f"/{SOUND}"]
        assert not station.lines("restart") and station.only_ram_written()
        assert (await client.health())["version"] == VERSION
        # Switched off in the settings: uncovered again, without a restart.
        entry.options[device_installer.STATION_PATCHES] = []
        await device_installer.ensure(Hass(), entry)
        assert station.mounts() == [f"/{SOUND}"] and not station.lines("restart")

    exercise(world, monkeypatch, body)


def test_nothing_is_written_outside_tmpfs_or_on_another_station(world, monkeypatch):
    station = world.station

    async def body():
        (station.root / "fstype").write_text("ext4\n")
        with pytest.raises(StationError, match="agent_install_failed"):
            await device_installer.install(
                Hass(), world.config, IDENTITY, None, NO_LIVE
            )
        assert len(world.shell.commands) == 1 and not station.dir.exists()
        (station.root / "fstype").write_text("tmpfs\n")
        # A directory of that name that is not ours is not used either.
        station.dir.mkdir(mode=0o755)
        with pytest.raises(StationError, match="agent_install_failed"):
            await device_installer.install(
                Hass(), world.config, IDENTITY, None, NO_LIVE
            )
        assert not list(station.dir.iterdir())
        station.dir.rmdir()
        # Another station behind the address: found out before the first write.
        world.shell.commands.clear()
        with pytest.raises(StationError, match="wrong_station"):
            await device_installer.install(Hass(), world.config, "00:11:22:33:44:66")
        assert len(world.shell.commands) == 1 and not station.dir.exists()
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        # The identity changes while the entry is set up: nothing is touched.
        (station.root / "sys/class/net/wlan0/address").write_text("00:11:22:33:44:66\n")
        station.flash = station.firmware_files()
        station.log.write_text("")
        with pytest.raises(StationError, match="wrong_station"):
            await device_installer.ensure(
                Hass(), entry_of(world, access, **{LIVE_VIEW: True})
            )
        assert station.mounts() == [] and not station.lines()
        # Neither the RAM protection nor the removal runs there.
        entry = entry_of(world, access)
        world.shell.commands.clear()
        with pytest.raises(StationError, match="wrong_station"):
            await device_installer._protected_entry(Hass(), entry)
        assert not await device_installer.remove(Hass(), entry.data, IDENTITY)
        assert len(world.shell.commands) == 2
        assert all("wlan0/address" in c for c in world.shell.commands)
        assert station.dir.exists() and not station.lines()
        # A damaged bundle or a refused login installs nothing.
        world.shell.commands.clear()
        monkeypatch.setattr(
            device_installer,
            "bundle",
            lambda: (_ for _ in ()).throw(StationError("agent_bundle_damaged")),
        )
        with pytest.raises(StationError, match="agent_bundle_damaged"):
            await device_installer.install(
                Hass(), world.config, IDENTITY, None, NO_LIVE
            )
        assert not world.shell.commands

    exercise(world, monkeypatch, body)


@pytest.mark.parametrize(
    "lost_at",
    [
        "/incoming/c3x2-agent",
        "sha256sum -c manifest > /dev/null",
        " install",
        "config.json.new",
    ],
)
def test_disconnect_during_the_upload_leaves_the_firmware_alone(
    world, monkeypatch, lost_at
):
    station = world.station

    async def body():
        entry = entry_of(
            world,
            {
                "agent_token": "t" * 43,
                "agent_maintenance_token": "m" * 43,
            },
            **{LIVE_VIEW: True},
        )
        world.shell.fail_at = lost_at
        with pytest.raises(StationError, match="cannot_connect"):
            await device_installer.ensure(Hass(), entry)
        assert station.mounts() == [] and station.rules() == []
        assert not station.lines() and station.only_ram_written()
        assert station.running("bt_answering_machine") == f"/{AM}"
        # The next attempt starts over and finishes.
        world.shell.fail_at = None
        client = await device_installer.ensure(Hass(), entry)
        assert (await client.state())["identity"] == IDENTITY
        assert station.mounts() == [f"/{SOUND}", f"/{AM}", f"/{AV}"]
        assert station.lines("restart") == [RESTART]

    exercise(world, monkeypatch, body)


def test_failed_activation_is_rolled_back_and_reported(world, monkeypatch, caplog):
    station = world.station

    async def body():
        entry = entry_of(
            world,
            {"agent_token": "t" * 43, "agent_maintenance_token": "m" * 43},
            **{LIVE_VIEW: True},
        )
        (station.root / "adapter-fails").write_text("")
        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(StationError, match="agent_install_failed"),
        ):
            await device_installer.ensure(Hass(), entry)
        assert "adapters_not_ready at step ready, way back: stock_ready" in caplog.text
        assert station.mounts() == [] and station.rules() == []
        assert station.lines("restart") == [RESTART, RESTART]
        assert station.running("bt_answering_machine") == f"/{AM}"
        assert station.running("bt_av_media") == f"/{AV}"
        assert not station.lines("reboot") and station.only_ram_written()

    exercise(world, monkeypatch, body)


def test_default_patch_and_firewall_come_with_the_first_install(world, monkeypatch):
    station = world.station
    world.bundle = release(
        VERSION, world.program, table(station.root, wlan_default="on")
    )

    async def body():
        # Setup itself already covers the WLAN scripts and opens the firewall.
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        assert station.mounts() == [f"/{CONNMAN}", f"/{WIFI}"]
        assert not station.lines("restart")
        rules = station.rules()
        assert len(rules) == 2 and all("-s 192.0.2.10/32" in rule for rule in rules)
        entry = entry_of(world, access, **{LIVE_VIEW: True})
        await device_installer.ensure(Hass(), entry)
        assert [line.rsplit("/", 1)[1] for line in station.lines("mount")] == [
            "wifi.sh",
            "connman",
            "s2c_ecnr_16kHz_lec_send.conf",
            "bt_answering_machine",
            "bt_av_media",
        ]
        assert station.rules() == rules and len(station.lines("iptables")) == 2
        # After a reboot: WLAN scripts first again, then the services.
        station.boot()
        station.log.write_text("")
        await device_installer.ensure(Hass(), entry)
        assert [line.rsplit("/", 1)[1] for line in station.lines("mount")] == [
            "wifi.sh",
            "connman",
            "s2c_ecnr_16kHz_lec_send.conf",
            "bt_answering_machine",
            "bt_av_media",
        ]
        assert station.rules() == rules and station.only_ram_written()
        await device_installer.remove(Hass(), entry.data, entry.unique_id)
        assert station.rules() == [] and station.mounts() == []
        assert station.only_ram_written()

    exercise(world, monkeypatch, body)


def test_auto_update_off_keeps_a_running_older_release(world, monkeypatch):
    station = world.station

    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        world.bundle = release("9.9.9", world.program, table(station.root))
        world.shell.commands.clear()
        off = entry_of(world, access, **{device_installer.AUTO_UPDATE: False})
        client = await device_installer.ensure(Hass(), off)
        assert world.shell.commands[-1].endswith("true # protected")
        assert not uploads(world)
        assert (await client.health())["version"] == VERSION

    exercise(world, monkeypatch, body)


def test_setup_verifies_the_mount_before_reusing_an_agent(world, monkeypatch):
    station = world.station

    async def body():
        entry = entry_of(world, {"agent_token": "t" * 43})
        # Nothing installed yet: the installation is left to the background.
        assert await device_installer.running_agent(Hass(), entry) is None
        world.shell.commands.clear()
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        # One protection start, which ends with its own check, and no other.
        guard = [c for c in world.shell.commands if "true # protect" in c]
        assert len(guard) == 1 and guard[0].endswith("true # protect")
        world.shell.commands.clear()
        entry = entry_of(world, access)
        client, running, installed = await device_installer.running_agent(Hass(), entry)
        assert running == VERSION and not installed
        assert world.shell.commands[-1].endswith("true # protected")
        assert (await client.state())["identity"] == IDENTITY
        # Another station at the address is refused.
        foreign = SimpleNamespace(
            data=entry.data, options={}, unique_id="00:11:22:33:44:66", entry_id="x"
        )
        with pytest.raises(StationError, match="wrong_station"):
            await device_installer.running_agent(Hass(), foreign)
        # A newer bundle is installed in the background unless updates are off.
        world.bundle = release("9.9.9", world.program, table(station.root))
        assert await device_installer.running_agent(Hass(), entry) is None
        # Once its background installation kept the running agent (the
        # station was in a call), the entry uses it instead of asking again.
        device_installer._installs["entry"] = device_installer._Installation(
            completed=True
        )
        world.shell.commands.clear()
        assert (await device_installer.running_agent(Hass(), entry))[1:] == (
            VERSION,
            True,
        )
        # That installation checked the protection: no SSH again.
        assert not world.shell.commands
        assert await device_installer.running_agent(Hass(), entry) is None
        off = entry_of(world, access, **{device_installer.AUTO_UPDATE: False})
        assert (await device_installer.running_agent(Hass(), off))[1] == VERSION
        assert not uploads(world)

    exercise(world, monkeypatch, body)


def test_a_background_installation_sets_the_entry_up_again(monkeypatch):
    async def body():
        reloads = []
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_schedule_reload=reloads.append, async_get_entry=lambda _: current
            ),
            async_create_background_task=lambda coro, name, **kwargs: (
                asyncio.ensure_future(coro)
            ),
        )
        current = entry = SimpleNamespace(entry_id="entry", data={"password": "old"})
        outcome = []

        async def ensure(hass, entry):
            await asyncio.sleep(0)
            if outcome:
                raise outcome[0]

        monkeypatch.setattr(device_installer, "ensure", ensure)
        failed = []
        device_installer.install_later(hass, entry, failed.append)
        # One installation at a time for an entry.
        device_installer.install_later(hass, entry, failed.append)
        await device_installer._installs["entry"].task
        assert reloads == ["entry"] and not failed
        assert device_installer._installs["entry"].completed
        assert device_installer._installs["entry"].task is None
        await device_installer.forget(entry)
        outcome.append(StationError("host_key_mismatch"))
        device_installer.install_later(hass, entry, failed.append)
        await device_installer._installs["entry"].task
        assert reloads == ["entry"] and failed == ["host_key_mismatch"]
        assert device_installer.last_failure(entry) == "host_key_mismatch"
        assert not device_installer.login_refused(entry)
        # A refused login is kept for exactly these credentials.
        outcome[0] = StationError("invalid_auth")
        device_installer.install_later(hass, entry, failed.append)
        await device_installer._installs["entry"].task
        assert failed[-1] == "invalid_auth" and device_installer.login_refused(entry)
        current = changed = SimpleNamespace(entry_id="entry", data={"password": "new"})
        assert not device_installer.login_refused(changed)
        assert isinstance(device_installer._installs["entry"].refused, bytes)
        assert device_installer.login_refused(
            SimpleNamespace(entry_id="entry", data={**entry.data, "agent_port": 8123})
        )
        # One that goes through forgets it.
        outcome.clear()
        device_installer.install_later(hass, changed, failed.append)
        await device_installer._installs["entry"].task
        await device_installer.forget(entry)
        assert not device_installer.login_refused(entry)
        assert device_installer.last_failure(entry) is None

    asyncio.run(body())


def test_patch_table_and_selection():
    shipped = device_installer.patch_table()
    # The WLAN scripts come first and are on unless switched off.
    assert [(p.id, p.default, p.selectable) for p in shipped] == [
        ("wlan-keepalive", "on", True),
        ("door-sound", "live_view", False),
        ("original-am", "live_view", False),
    ]
    assert shipped[1].targets == (f"/{SOUND}",) and shipped[1].restart == ()
    assert shipped[2].targets == (f"/{AM}", f"/{AV}")
    assert shipped[2].restart == ("bt_answering_machine", "bt_av_media")
    assert (
        shipped[0].targets == (f"/{WIFI}", f"/{CONNMAN}") and shipped[0].restart == ()
    )
    choose = device_installer.enabled_patches
    # The live picture is on unless switched off, so is its patch.
    live = ["door-sound=1,24,12,0", "original-am"]
    assert choose({}, shipped) == ["wlan-keepalive", *live]
    encoder = {"stream_qp_max": 37, "stream_gop": 8, "station_jpeg_quality": 92}
    assert choose(encoder, shipped) == [
        "wlan-keepalive",
        *live,
        "photo-quality=92",
        "video-qp=37",
        "video-gop=8",
    ]
    assert choose({**encoder, LIVE_VIEW: False}, shipped) == ["wlan-keepalive"]
    for seconds in range(1, 5):
        opts = {"station_photo_seconds": seconds}
        assert choose(opts, shipped) == [
            "wlan-keepalive",
            *live,
            f"photo-delay={seconds}",
        ]
        assert choose({**opts, LIVE_VIEW: False}, shipped) == ["wlan-keepalive"]
    for invalid in (False, True, 0, 5, "3", 1.5):
        assert choose({"station_photo_seconds": invalid}, shipped) == choose(
            {}, shipped
        )
    assert choose({LIVE_VIEW: True}, shipped) == ["wlan-keepalive", *live]
    assert choose({LIVE_VIEW: False}, shipped) == ["wlan-keepalive"]
    assert choose({device_installer.STATION_PATCHES: []}, shipped) == live
    # The live picture decides about its own entry, whatever was ticked.
    ticked = {device_installer.STATION_PATCHES: ["original-am"]}
    assert choose({**ticked, LIVE_VIEW: False}, shipped) == []
    default_on = device_installer.parse_patches(
        f"a /etc/a {'0' * 64} file a - next-start on\n"
    )
    assert choose({}, default_on) == ["a"]
    assert choose({device_installer.STATION_PATCHES: []}, default_on) == []
    for broken in (
        f"a /etc/a {'0' * 64} file a - next-start\n",
        f"a etc/a {'0' * 64} file a - next-start on\n",
        f"a /etc/../a {'0' * 64} file a - next-start on\n",
        f"a /etc/a {'0' * 64} awk a - next-start on\n",
        f"a /etc/a {'0' * 64} file a - next-start maybe\n",
        f"a /etc/a {'0' * 64} file a - next-start on\na /etc/b {'0' * 64} file a - next-start off\n",
        # The installer's own refusal: SSH access, the firewall, network setup.
        *(
            f"a {target} {'0' * 64} file a - next-start on\n"
            for target in (
                "/etc/init.d/sshd",
                "/usr/sbin/dropbear",
                "/etc/root-access.conf",
                "/usr/sbin/iptables",
                "/etc/network/interfaces",
            )
        ),
        # What ram-install.bash refuses as well.
        *(refused.format(sha="0" * 64) + "\n" for refused in REFUSED_TABLES),
    ):
        with pytest.raises(StationError, match="agent_bundle_damaged"):
            device_installer.parse_patches(broken)


def test_installer_reads_packaged_bundle(tmp_path, monkeypatch):
    _, payload, checksums = release(VERSION, b"example", b"table")
    for name, data in payload.items():
        (tmp_path / name).write_bytes(data)
    (tmp_path / "manifest").write_bytes(checksums)
    monkeypatch.setattr(device_installer, "BUNDLE", tmp_path)
    version, files, manifest = device_installer.bundle()
    assert version == VERSION
    assert files == payload
    assert len(manifest.splitlines()) == len(files)


def test_recovery_runs_one_attempt_at_a_time_with_growing_pauses(monkeypatch):
    async def body():
        now = [1000.0]
        monkeypatch.setattr(device_installer, "monotonic", lambda: now[0])
        outcome = [StationError("cannot_connect")]
        started = asyncio.Event()
        release_attempt = asyncio.Event()

        async def ensure(hass, entry, deferred=None):
            started.set()
            await release_attempt.wait()
            if isinstance(outcome[0], Exception):
                raise outcome[0]
            return outcome[0]

        monkeypatch.setattr(device_installer, "ensure", ensure)
        tasks = []

        def background(hass, coroutine, name):
            tasks.append(asyncio.ensure_future(coroutine))
            return tasks[-1]

        entry = SimpleNamespace(async_create_background_task=background)
        done = AsyncMock()
        recovery = device_installer.Recovery(Hass(), entry, done)

        async def attempt():
            started.clear()
            assert recovery.request() is True
            await started.wait()
            # A poll that fails meanwhile does not start a second one.
            assert recovery.request() is False
            release_attempt.set()
            await tasks[-1]
            release_attempt.clear()

        pauses = []
        for _ in range(7):
            await attempt()
            pauses.append(recovery.not_before - now[0])
            assert recovery.request() is False  # not before the pause is over
            now[0] = recovery.not_before
        assert pauses == [60, 120, 300, 600, 900, 900, 900]
        # A call is no failure: a short pause, the count stays.
        outcome[0] = StationError("station_busy")
        await attempt()
        assert recovery.not_before - now[0] == 60 and recovery.failures == 7
        now[0] = recovery.not_before
        done.assert_not_awaited()
        outcome[0] = client = object()
        await attempt()
        done.assert_awaited_once_with(client)
        assert recovery.failures == 0 and len(tasks) == 9
        # Failed attempts during a Wi-Fi drop that healed by itself: the
        # agent answers again, and the next restart waits the first pause.
        outcome[0] = StationError("cannot_connect")
        for _ in range(4):
            now[0] = recovery.not_before
            await attempt()
        assert recovery.failures == 4
        started.clear()
        recovery.reachable()
        # What the failed attempts left unchecked is tried at once.
        assert recovery.failures == 0 and recovery.request() is False
        await started.wait()
        # While an attempt runs, an answering poll leaves its pause alone.
        recovery.reachable()
        release_attempt.set()
        await tasks[-1]
        assert recovery.not_before - now[0] == 60 and recovery.failures == 1

    asyncio.run(body())


def test_options_not_applied_while_the_agent_answers_are_tried_again(monkeypatch):
    async def body():
        now = [1000.0]
        monkeypatch.setattr(device_installer, "monotonic", lambda: now[0])
        reasons = ["station_busy", "cannot_connect", "cannot_connect", None]
        runs = []

        async def ensure(hass, entry, deferred=None):
            runs.append(now[0])
            if (reason := reasons.pop(0)) is not None:
                deferred(reason)
            return object()

        monkeypatch.setattr(device_installer, "ensure", ensure)
        tasks = []

        def background(hass, coroutine, name):
            tasks.append(asyncio.ensure_future(coroutine))
            return tasks[-1]

        recovery = device_installer.Recovery(
            Hass(), SimpleNamespace(async_create_background_task=background)
        )
        assert recovery.request() is True
        await tasks[-1]
        # Every good poll asks; the pauses decide, and they grow.
        for _ in range(12):
            recovery.reachable()
            await tasks[-1]
            now[0] += 30
        assert runs == [1000.0, 1060.0, 1120.0, 1240.0]
        assert not recovery.pending and not reasons

    asyncio.run(body())


def test_recovery_asks_the_user_for_failures_retries_cannot_resolve(monkeypatch):
    async def body():
        now = [1000.0]
        monkeypatch.setattr(device_installer, "monotonic", lambda: now[0])
        outcome = []

        async def ensure(hass, entry, deferred=None):
            raise StationError(outcome[-1])

        monkeypatch.setattr(device_installer, "ensure", ensure)
        tasks = []

        def background(hass, coroutine, name):
            tasks.append(asyncio.ensure_future(coroutine))
            return tasks[-1]

        failed = []
        recovery = device_installer.Recovery(
            Hass(),
            SimpleNamespace(async_create_background_task=background),
            AsyncMock(),
            failed.append,
        )
        for reason in ("invalid_auth", "host_key_mismatch", "wrong_station"):
            outcome.append(reason)
            assert recovery.request() is True
            await tasks[-1]
            # No retry resolves it: the longest pause, the user is asked.
            assert recovery.not_before - now[0] == device_installer.Recovery.PAUSES[-1]
            now[0] = recovery.not_before
        assert failed == ["invalid_auth", "host_key_mismatch", "wrong_station"]
        # A station that does not answer is only retried.
        outcome.append("cannot_connect")
        assert recovery.request() is True
        await tasks[-1]
        assert failed == ["invalid_auth", "host_key_mismatch", "wrong_station"]
        # A refused RAM protection is reported and retried with the usual pauses.
        now[0] = recovery.not_before
        recovery.failures = 0
        outcome.append("ram_protection_failed")
        assert recovery.request() is True
        await tasks[-1]
        assert failed[-1] == "ram_protection_failed"
        assert recovery.not_before - now[0] == device_installer.Recovery.PAUSES[0]

    asyncio.run(body())


def test_guard_failure_prevents_upload_and_restart(world, monkeypatch):
    async def body():
        monkeypatch.setattr(device_installer.ram_guard, "command", lambda **kw: "false")
        with pytest.raises(StationError, match="ram_protection_failed"):
            await device_installer.install(Hass(), world.config, IDENTITY)
        assert not uploads(world)
        assert not world.station.dir.exists()
        assert not world.station.lines("restart")

    exercise(world, monkeypatch, body)


def test_running_agent_needs_protection_even_without_updates(world, monkeypatch):
    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        entry = entry_of(world, access, agent_auto_update=False)
        monkeypatch.setattr(device_installer.ram_guard, "command", lambda **kw: "false")
        assert await device_installer.running_agent(Hass(), entry) is None
        # Without SSH the answering agent is used; a changed host key is not.
        for reason, used in (
            ("cannot_connect", True),
            ("invalid_auth", True),
            ("host_key_mismatch", False),
        ):
            monkeypatch.setattr(
                device_installer,
                "_protected_entry",
                AsyncMock(side_effect=StationError(reason)),
            )
            if used:
                found = await device_installer.running_agent(Hass(), entry)
                assert found[1] == VERSION
            else:
                with pytest.raises(StationError, match=reason):
                    await device_installer.running_agent(Hass(), entry)

    exercise(world, monkeypatch, body)


def test_stop_refuses_calls_and_reports_failed_removal(monkeypatch):
    async def body():
        disable = AsyncMock(return_value=True)
        remove = AsyncMock(return_value=False)
        monkeypatch.setattr(device_installer, "remove", remove)
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_set_disabled_by=disable)
        )
        sessions = SimpleNamespace(kind="view", busy=False)
        entry = SimpleNamespace(
            entry_id="test-stop",
            unique_id=IDENTITY,
            data={},
            runtime_data=SimpleNamespace(
                feed=SimpleNamespace(sessions=sessions, ready=True, closed=False),
                recovery=SimpleNamespace(task=None),
            ),
        )
        assert await device_installer.stop_mode(hass, entry) == "ram_busy"
        disable.assert_not_awaited()
        remove.assert_not_awaited()
        sessions.kind = "idle"
        assert await device_installer.stop_mode(hass, entry) == "ram_stop_failed"
        disable.assert_awaited_once()
        remove.assert_awaited_once_with(hass, {}, IDENTITY)

    asyncio.run(body())


def test_disabled_entry_cannot_reinstall(monkeypatch):
    create = AsyncMock()
    hass = SimpleNamespace(async_create_background_task=create)
    entry = SimpleNamespace(entry_id="disabled", disabled_by="user")
    device_installer.install_later(hass, entry, None)
    create.assert_not_called()


def test_reclaim_interrupted_staging_without_reinstall(world, monkeypatch):
    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        entry = entry_of(world, access, **NO_LIVE)
        base = world.station.dir
        incoming = base / "incoming"
        incoming.mkdir(mode=0o700)
        upload = incoming / "c3x2-agent"
        upload.write_bytes(b"partial")
        generated = base / "generated"
        generated.mkdir(exist_ok=True)
        temporary = generated / ".wlan-keepalive.wifi.sh.new"
        temporary.write_bytes(b"partial")
        foreign = generated / ".foreign.new"
        foreign.touch()
        world.shell.commands.clear()
        with upload.open("rb"):
            with pytest.raises(StationError, match="agent_install_failed"):
                await device_installer.ensure(Hass(), entry)
            assert upload.exists()
        unknown = incoming / "foreign"
        unknown.touch()
        with pytest.raises(StationError, match="agent_install_failed"):
            await device_installer.ensure(Hass(), entry)
        assert upload.exists() and unknown.exists()
        unknown.unlink()
        await device_installer.ensure(Hass(), entry)
        assert not incoming.exists() and not temporary.exists()
        assert foreign.exists() and not uploads(world)

    exercise(world, monkeypatch, body)


def test_truncated_transfer_clears_staging_and_keeps_lock_exclusive(world, monkeypatch):
    import fcntl
    import os

    async def body():
        run = world.shell.run
        base = world.station.dir

        async def truncated(command, input=None, encoding=None):
            if input:
                input = input[:64]
            return await run(command, input=input, encoding=encoding)

        monkeypatch.setattr(world.shell, "run", truncated)
        with pytest.raises(StationError, match="agent_install_failed"):
            await device_installer.install(
                Hass(), world.config, IDENTITY, None, NO_LIVE
            )
        assert base.is_dir() and not (base / "incoming").exists()
        assert not (base / "config.json.new").exists()
        monkeypatch.setattr(world.shell, "run", run)
        fd = os.open(base, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with pytest.raises(StationError, match="station_busy"):
                await device_installer.install(
                    Hass(), world.config, IDENTITY, None, NO_LIVE
                )
            assert not (base / "incoming").exists()
        finally:
            os.close(fd)
        await device_installer.install(Hass(), world.config, IDENTITY, None, NO_LIVE)
        assert not (base / "agent.out").exists()

    exercise(world, monkeypatch, body)


@pytest.mark.parametrize("answering", [True, False])
def test_a_refused_ram_protection_is_named_by_a_new_setup(answering):
    from unittest.mock import Mock

    from custom_components.bticino_c3x2.coordinator import StationCoordinator

    reload = Mock()
    entry = SimpleNamespace(entry_id="refused", async_start_reauth=Mock())
    coordinator = SimpleNamespace(
        config_entry=entry,
        last_update_success=answering,
        hass=SimpleNamespace(
            config_entries=SimpleNamespace(async_schedule_reload=reload)
        ),
    )
    try:
        StationCoordinator._recovery_failed(coordinator, "ram_protection_failed")
        if answering:
            reload.assert_not_called()
            assert device_installer.last_failure(entry) is None
        else:
            reload.assert_called_once_with("refused")
            assert device_installer.last_failure(entry) == "ram_protection_failed"
    finally:
        device_installer._installs.pop("refused", None)


def test_the_check_before_a_station_action_names_what_failed(monkeypatch):
    monkeypatch.setattr(device_installer.ram_guard, "command", lambda **_: "guard")

    class Connection:
        def __init__(self, identity, protected=True):
            self.identity, self.protected, self.ran = identity, protected, []

        async def run(self, command, input=None, encoding=None):
            self.ran.append(command)
            if command.startswith("cat "):
                return SimpleNamespace(exit_status=0, stdout=self.identity, stderr=b"")
            return SimpleNamespace(
                exit_status=0 if self.protected else 1, stdout=b"", stderr=b""
            )

    async def body():
        check = device_installer.check_station
        same = Connection(IDENTITY.upper().encode() + b"\n")
        await check(same, IDENTITY)
        assert same.ran[1:] == ["guard"]
        alone = Connection(IDENTITY.encode())
        await check(alone, IDENTITY, guard=False)
        assert len(alone.ran) == 1
        for connection, identity in (
            (Connection(b"00:11:22:33:44:66\n"), IDENTITY),
            (Connection(b"\n"), ""),
            (Connection(b"\n"), None),
        ):
            with pytest.raises(StationError, match="wrong_station"):
                await check(connection, identity)
            assert len(connection.ran) == 1
        with pytest.raises(StationError, match="ram_protection_failed"):
            await check(Connection(IDENTITY.encode(), protected=False), IDENTITY)

    asyncio.run(body())


def test_hum_trial_changes_only_the_ram_audio_selection(world, monkeypatch):
    async def body():
        access = await device_installer.install(
            Hass(), world.config, IDENTITY, None, NO_LIVE
        )
        entry = entry_of(
            world, access, **{LIVE_VIEW: True, "door_hum_filter": "natural"}
        )
        await device_installer.ensure(Hass(), entry)
        world.station.log.write_text("")
        for mode in ("off", "strong", "natural"):
            options = {**entry.options, "door_hum_filter": mode}
            await device_installer.ensure(Hass(), entry, sound_options=options)
            assert entry.options["door_hum_filter"] == "natural"
        assert not world.station.lines("restart")
        assert world.station.only_ram_written()

    exercise(world, monkeypatch, body)


def test_reconfigure_supplies_only_the_missing_tls_key():
    stored = {
        "agent_port": 9000,
        "agent_token": "a" * 43,
        "agent_maintenance_token": "b" * 43,
    }
    access = device_installer._access({}, stored)
    assert len(bytes.fromhex(access.pop("agent_tls_psk"))) == 32
    assert access == stored


def test_stored_access_is_kept_and_reaches_the_ram_settings():
    access = device_installer._access({"agent_port": 9000}, None)
    assert access["agent_port"] == 9000
    assert len(bytes.fromhex(access["agent_tls_psk"])) == 32
    assert access["agent_token"] != access["agent_maintenance_token"]
    assert device_installer._access({}, access) == access
    assert (
        json.loads(device_installer._settings(access))["tls_psk"]
        == access["agent_tls_psk"]
    )


def test_removal_waits_for_install_and_prevents_reload(monkeypatch):
    async def run():
        entry = SimpleNamespace(entry_id="removing", data={}, unique_id=IDENTITY)
        start, finish = asyncio.Event(), asyncio.Event()
        reloads = []
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_get_entry=lambda _: entry, async_schedule_reload=reloads.append
            ),
            async_create_background_task=lambda coro, name, **kw: asyncio.create_task(
                coro
            ),
        )

        async def ensure(*args):
            start.set()
            await finish.wait()
            device_installer._REPORTS[IDENTITY] = {}

        monkeypatch.setattr(device_installer, "ensure", ensure)
        device_installer.install_later(hass, entry, reloads.append)
        await start.wait()
        cleanup = asyncio.create_task(device_installer.forget(entry))
        await asyncio.sleep(0)
        assert not cleanup.done()
        finish.set()
        await cleanup
        assert not reloads
        assert entry.entry_id not in device_installer._installs
        assert IDENTITY not in device_installer._REPORTS

    asyncio.run(asyncio.wait_for(run(), 2))
