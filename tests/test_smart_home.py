"""Selected HA controls, lifecycle and the local window protocol."""

import asyncio
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.core import State

from custom_components.bticino_c3x2 import panel_ssh, ram_guard
from custom_components.bticino_c3x2.panel_launch import (
    _exit_reason,
    launch_command,
)
from custom_components.bticino_c3x2.panel_session import PanelSession
from custom_components.bticino_c3x2.smart_home import (
    OPTION,
    describe,
    dispatch,
    slots,
    tile,
)


@pytest.mark.parametrize(
    "ids", [["unsupported.sample"], ["switch.a"] * 2, ["sensor.a"] * 9, "light.a"]
)
def test_invalid(ids):
    with pytest.raises(ValueError):
        slots({"favorites": ids})


def test_tiles():
    assert slots({"lights": ["switch.a"], "favorites": ["sensor.x"]}) == {
        0: "sensor.x",
        16: "switch.a",
    }
    assert tile(0, "sensor.x", None).startswith(
        b"0\tsensor\t0\tsensor.x\tUnavailable\t"
    )
    assert tile(
        0,
        "sensor.x",
        State(
            "sensor.x",
            "22",
            {"friendly_name": "Küche\nÜ\t", "unit_of_measurement": "°C"},
        ),
    ).startswith("0\tsensor\t0\tKüche Ü\t22 deg C\t".encode())
    assert describe(State("light.a", "on", {"brightness": 255}))[1]["more"] == (
        "turn_on",
        {"brightness_pct": 100},
    )
    assert describe(State("cover.a", "open", {"supported_features": 8}))[1] == {
        "stop": ("stop_cover", {})
    }
    assert describe(
        State(
            "climate.a",
            "heat",
            {
                "temperature": 25,
                "min_temp": 18,
                "max_temp": 25,
                "supported_features": 1,
            },
        )
    )[1] == {"less": ("set_temperature", {"temperature": 24.5})}


def test_only_selected_actions():
    async def run():
        call = AsyncMock()
        hass = SimpleNamespace(
            states={"switch.a": State("switch.a", "off")},
            services=SimpleNamespace(async_call=call),
        )
        mapping = {1: "switch.a"}
        for line in ("0 power", "1 turn_on", "1 open", "1 power\n", "1 power extra"):
            with pytest.raises(ValueError):
                await dispatch(hass, mapping, line)
        call.assert_not_called()
        await dispatch(hass, mapping, "1 power")
        call.assert_awaited_once_with(
            "switch", "turn_on", {"entity_id": "switch.a"}, blocking=True
        )

    asyncio.run(run())


def session():
    feed = SimpleNamespace(
        ready=True, closed=False, sessions=SimpleNamespace(kind=None, busy=False)
    )
    coordinator = SimpleNamespace(
        last_update_success=True,
        data=SimpleNamespace(
            identity="example", firmware="1.2.1", raw={"panel_lit": 1}
        ),
        feed=feed,
        assist=None,
    )
    entry = SimpleNamespace(
        entry_id="test",
        options={OPTION: {"favorites": ["sensor.x"]}},
        unique_id="example",
        runtime_data=coordinator,
    )
    return PanelSession(
        SimpleNamespace(is_stopping=False, states={"sensor.x": State("sensor.x", "2")}),
        entry,
    )


def test_disconnection_identity_and_calls():
    s = session()
    assert s.idle()
    s.task = Mock()
    s.received("doorbell_pressed")
    s.task.cancel.assert_called_once()
    s.feed.sessions.kind = "idle"
    assert s.idle()
    s.feed.sessions.kind = "view"
    assert not s.idle()
    s.feed.sessions.kind = None
    s.coordinator.data.identity = "different"
    assert not s.idle()
    s.coordinator.data.identity = "example"
    s.feed.ready = False
    assert not s.idle()
    s.feed.ready = True
    s.coordinator.data.firmware = "unknown"
    assert not s.idle()


def test_exchange(monkeypatch):
    subscribe = Mock()
    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        subscribe,
    )

    async def run():
        s = session()
        s.failures = 3
        s.mapping.update({1: "sensor.y", 16: "light.office"})
        started = asyncio.get_running_loop().create_future()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        task = asyncio.create_task(s.exchange(proc, started))
        pipe.feed_data(b"READY 1.2.3\n")
        assert await asyncio.wait_for(started, 1)
        assert s.panel_version == "1.2.3"
        # An open window ends the series of failed starts.
        assert s.failures == 0
        await asyncio.sleep(0.01)
        assert proc.stdin.write.call_args_list[1].args[0].split(b"\t")[4] == b"2"
        s.hass.states["sensor.x"] = State("sensor.x", "3")
        s.refresh(None)
        await asyncio.sleep(0.01)
        assert proc.stdin.write.call_args_list[-1].args[0].split(b"\t")[4] == b"3"
        assert set(subscribe.call_args.args[1]) == {"sensor.x", "sensor.y"}
        pipe.feed_data(b"V 0 0 48 1\n")
        await asyncio.sleep(0.01)
        assert subscribe.call_args.args[1] == ["sensor.y"]
        proc.stdin.write.reset_mock()
        s.hass.states["sensor.x"] = State("sensor.x", "7")
        s.refresh(None)
        await asyncio.sleep(0.01)
        proc.stdin.write.assert_not_called()
        pipe.feed_data(b"V 1 0 48 -1\n")
        await asyncio.sleep(0.01)
        assert subscribe.call_args.args[1] == ["light.office"]
        pipe.feed_data(b"V 0 0 48 -1\n")
        await asyncio.sleep(0.01)
        assert any(
            c.args[0].startswith(b"0\tsensor\t0\tsensor.x\t7\t")
            for c in proc.stdin.write.call_args_list
        )
        pipe.feed_data(b"END 3\n")
        pipe.feed_eof()
        await asyncio.wait_for(task, 1)
        assert s.last_exit == "frame_timeout"
        assert s.last_seconds >= 0

    asyncio.run(run())


@pytest.mark.parametrize("enabled", [True, False])
def test_voice_assistant_lines(monkeypatch, enabled):
    from custom_components.bticino_c3x2 import panel_pages
    from custom_components.bticino_c3x2.smart_home import ASSIST

    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        # Without the key the option counts as on.
        if not enabled:
            s.entry.options = {**s.entry.options, ASSIST: False}
        voice = s.coordinator.assist = Mock(
            lines=Mock(return_value=b"ASSIST 2 0\n"), stop=AsyncMock()
        )
        started = asyncio.get_running_loop().create_future()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )

        def written():
            return b"".join(c.args[0] for c in proc.stdin.write.call_args_list)

        task = asyncio.create_task(s.exchange(proc, started))
        # Before the panel is ready it takes no line of a run.
        s.voice(b"ASSIST 1 0\n")
        await asyncio.sleep(0.01)
        assert (b"\nASSIST ON\n" in written()) is enabled
        assert b"ASSIST 1 0" not in written()
        pipe.feed_data(b"READY\n")
        assert await asyncio.wait_for(started, 1)
        await asyncio.sleep(0.01)
        # A run that is already going on shows at once.
        assert (b"ASSIST 2 0\n" in written()) is enabled
        s.voice(b"ASSIST 3 0\n")
        assert (b"ASSIST 3 0\n" in written()) is enabled
        for line in (b"H 1\n", b"H 0\n", b"H 2\n", b"H 1 1\n"):
            pipe.feed_data(line)
        await asyncio.sleep(0.01)
        assert not task.done()
        taps = [c.args[0] for c in voice.tap.call_args_list]
        assert taps == ([True, False] if enabled else [])
        # A camera's own view has the station's sound to itself.
        pipe.feed_data(b"V 0 0 48 0\n")
        await asyncio.sleep(0.01)
        voice.stop.assert_not_awaited()
        visits = panel_pages.first_slot(panel_pages.VISITOR)
        assert s.mapping[visits] == "_visit0"
        pipe.feed_data(f"V {panel_pages.VISITOR} 0 48 {visits}\n".encode())
        await asyncio.sleep(0.01)
        assert voice.stop.await_count == enabled
        voice.closed.assert_not_called()
        pipe.feed_data(b"END 3\n")
        pipe.feed_eof()
        await asyncio.wait_for(task, 1)
        assert voice.closed.call_count == enabled
        proc.stdin.write.reset_mock()
        s.voice(b"ASSIST 0 0\n")
        proc.stdin.write.assert_not_called()

    asyncio.run(run())


def test_camera_sound_keeps_the_voice_assistant_out():
    s = session()
    assert not s.sound_in_use()
    s._camera = SimpleNamespace(sound=None, talk=None)
    assert not s.sound_in_use()
    s._camera.sound = SimpleNamespace(present=True, muted=True)
    assert not s.sound_in_use()
    s._camera.sound.muted = False
    assert s.sound_in_use()
    s._camera.sound = None
    s._camera.talk = SimpleNamespace(busy=True)
    assert s.sound_in_use()


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (b"END 0\n", "back"),
        (b"END 7\n", "heartbeat_timeout"),
        (b"END 9\n", "display_not_ready"),
        (b"END 142\n", "panel_stalled"),
        (b"END 139\n", "segmentation_fault"),
        (b"END unknown\n", "invalid_exit"),
        (b"V 0 0 48 2\n", None),
    ],
)
def test_panel_exit_reason(line, reason):
    assert _exit_reason(line) == reason


def test_a_refused_start_keeps_the_check_the_panel_names(monkeypatch):
    from custom_components.bticino_c3x2 import panel_session as panel

    monkeypatch.setattr(panel, "async_track_state_change_event", Mock())

    async def run():
        s = session()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        started = asyncio.get_running_loop().create_future()
        pipe.feed_data(b"FAIL backlight\nEND 9\n")
        pipe.feed_eof()
        await asyncio.wait_for(s.exchange(proc, started), 1)
        assert (s.last_exit, s.last_failure) == ("display_not_ready", "backlight")

    asyncio.run(run())


def test_every_refused_launch_names_its_check():
    for favourite in (False, True):
        lines = launch_command(
            b"sample", compressed_size=30, favourite=favourite
        ).splitlines()
        refusals = [line for line in lines if "exit 9" in line]
        assert refusals
        assert all('echo "FAIL ' in line for line in refusals)


def test_the_panel_names_a_missing_display_lease(tmp_path):
    binary = (
        Path(os.environ.get("C3X2_PANEL_CACHE", Path.home() / ".cache/c3x2-panel"))
        / "build/9.6.1/host/c3x2-panel"
    )
    if not binary.is_file():
        pytest.skip("Build host panel first")
    result = subprocess.run(
        [binary, "--live", tmp_path / "missing"],
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert (result.returncode, result.stdout) == (9, b"FAIL lease\n")


def test_launch():
    command = launch_command(b"sample", compressed_size=30)
    assert "tmpfs" in command and "sha256sum" in command and "timeout" in command
    assert "mount --bind" not in command
    assert "watch_display" not in command and "sleep 0.4" not in command
    assert command.index("test -f /run/bticino-c3x2-favourite/active") < command.index(
        "weston-dpms -p on"
    )


def test_favourite_waits_before_waking_or_starting():
    script = launch_command(b"sample", compressed_size=30, favourite=True)
    assert (
        script.index("sha256sum") < script.index("--listen") < script.index("echo OPEN")
    )
    assert (
        script.index("echo OPEN")
        < script.index("weston-dpms -p on")
        < script.index("--live")
    )
    assert "mkdir -m 700" in script and "test " in script
    assert "--listen" not in launch_command(b"sample", compressed_size=30)


def test_every_window_starts_at_full_clock():
    script = launch_command(b"sample", compressed_size=30, favourite=True)
    lines = [line.strip() for line in script.splitlines()]
    starts = [i for i, line in enumerate(lines) if line.startswith("./panel --live")]
    assert len(starts) == 2
    assert all(lines[i - 1] == "full_clock" for i in starts)


@pytest.mark.parametrize("request_line", [b"OPEN\n", b"READY\n", b"", b"FAIL guard\n"])
def test_listener_gates_ha_state_feed(monkeypatch, request_line):
    from unittest.mock import MagicMock

    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        s = session()
        s.entry.data = {"host": "example.invalid"}
        s.feed.listeners = set()
        s.feed.sessions.listeners = set()
        remove = Mock()
        s.coordinator.async_add_listener = Mock(return_value=remove)
        s.hass.async_add_executor_job = AsyncMock(
            return_value=("launch", b"client", "a" * 64)
        )
        monkeypatch.setattr(panel.api, "verified", AsyncMock())
        monkeypatch.setattr(panel.api, "connection_options", AsyncMock(return_value={}))
        subscribe = Mock()
        monkeypatch.setattr(panel, "async_track_state_change_event", subscribe)
        ssh = MagicMock()
        ssh.run = AsyncMock(
            return_value=SimpleNamespace(stdout=b"example\n", exit_status=0)
        )
        connection = MagicMock()
        connection.__aenter__.return_value = ssh
        monkeypatch.setattr(
            panel_ssh.asyncssh, "connect", Mock(return_value=connection)
        )
        proc = MagicMock()
        proc.stdin.drain = AsyncMock()
        proc.stdout = asyncio.StreamReader()
        ssh.create_process.return_value.__aenter__.return_value = proc
        waiting = asyncio.Event()
        proc.stdin.drain.side_effect = waiting.set
        started = asyncio.get_running_loop().create_future()
        s.exchange = AsyncMock()
        s.favourite = s.display
        s.display.ready.set()
        task = asyncio.create_task(s._run(started, True))
        await asyncio.wait_for(waiting.wait(), 1)
        subscribe.assert_not_called()
        proc.stdin.write.assert_called_once_with(b"client")
        ssh.run.assert_any_await(
            ram_guard.command(check_only=True), input=None, encoding=None
        )
        proc.stdout.feed_data(request_line)
        proc.stdout.feed_eof()
        await asyncio.wait_for(task, 1)
        if request_line == b"OPEN\n":
            proc.stdin.write.assert_called_with(b"go\n")
            assert ssh.run.await_count == 3
            s.exchange.assert_awaited_once_with(proc, started)
            subscribe.assert_not_called()
        else:
            subscribe.assert_not_called()
            s.exchange.assert_not_called()
        assert s.last_failure == ("guard" if request_line.startswith(b"FAIL") else None)
        remove.assert_called_once_with()
        assert not s.feed.listeners and not s.feed.sessions.listeners

    asyncio.run(run())


def test_ha_button_uses_staged_listener_and_rearms():
    async def run():
        s = session()
        s.entry.async_create_background_task = lambda _, coro, name: (
            asyncio.create_task(coro)
        )
        armed = asyncio.Event()
        launches = []

        async def launch(started, favourite):
            assert favourite
            proc = SimpleNamespace(
                stdin=SimpleNamespace(write=Mock(), drain=AsyncMock()),
                stdout=asyncio.StreamReader(),
            )
            launches.append(proc)
            armed.set()
            assert await s._wait_for_open(proc)
            started.set_result(True)

        s._run = launch
        s.display.ready.set()
        s.listen()
        try:
            await asyncio.wait_for(armed.wait(), 1)
            armed.clear()
            press = asyncio.create_task(s.open())
            await asyncio.sleep(0)
            launches[0].stdin.write.assert_called_once_with(b"o")
            launches[0].stdout.feed_data(b"OPEN\n")
            await asyncio.wait_for(press, 1)
            launches[0].stdin.write.assert_called_with(b"go\n")
            await asyncio.wait_for(armed.wait(), 1)
            assert len(launches) == 2
            s.feed.sessions.busy = True
            s.check()
            await asyncio.sleep(0)
            assert s.waiting is None
            launches[1].stdin.write.assert_not_called()
        finally:
            s.stop()
            await asyncio.gather(s.supervisor, return_exceptions=True)

    asyncio.run(run())


def test_busy_after_request_prevents_wake():
    async def run():
        s = session()
        proc = SimpleNamespace(stdout=asyncio.StreamReader(), stdin=Mock())
        waiting = asyncio.create_task(s._wait_for_open(proc))
        await asyncio.sleep(0)
        s.feed.sessions.busy = True
        proc.stdout.feed_data(b"OPEN\n")
        assert not await waiting
        proc.stdin.write.assert_not_called()

    asyncio.run(run())


def test_guard_lost_during_wait_blocks_launch():
    import shlex
    import subprocess

    script = shlex.split(launch_command(b"sample", compressed_size=30, favourite=True))[
        2
    ]
    listener = './panel --listen-guarded "$socket_dir"'
    check = script[script.index(listener) : script.index("IFS= read -r confirm")]
    result = subprocess.run(
        ["sh", "-c", check.replace(listener, "(exit 9)")],
        check=False,
        capture_output=True,
    )
    assert result.returncode == 9 and not result.stdout


@pytest.mark.parametrize(
    "mode,alternate,expected",
    [
        ("auto", None, True),
        ("still", None, False),
        ("stream", "camera.generic", False),
        ("auto", "camera.door", True),
    ],
)
def test_display_handover_only_for_live_door_camera(
    monkeypatch, mode, alternate, expected
):
    from custom_components.bticino_c3x2 import panel_session as panel

    s = session()
    s.mapping = {0: "camera.door" if alternate is None else "camera.generic"}
    settings = {"mode": mode}
    if alternate:
        settings.update(primary=s.mapping[0], alternate=alternate)
    s.entry.options[panel.panel_camera.OPTION] = settings
    rows = {
        "camera.door": SimpleNamespace(platform="bticino_c300x"),
        "camera.generic": SimpleNamespace(platform="generic"),
    }
    monkeypatch.setattr(
        panel.er, "async_get", lambda hass: SimpleNamespace(async_get=rows.get)
    )
    assert s._needs_handover() is expected


@pytest.mark.parametrize(
    "reply,expected", [(b"ACTIVE\n", "released"), (b"BUSY\n", "busy"), (b"", "refused")]
)
def test_first_favourite_session(reply, expected):
    from custom_components.bticino_c3x2.panel_favourite import Favourite

    async def run():
        owner = Favourite(session())
        stream = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=stream,
            stdin=SimpleNamespace(write=Mock(), drain=AsyncMock(), write_eof=Mock()),
        )
        stream.feed_data(reply)
        if not reply:
            stream.feed_eof()
        owner.stop.set()
        # Unloading hands the restore to the station and does not wait for it.
        await asyncio.wait_for(owner._lease(proc, b"inputs"), 1)
        assert owner.state == expected
        if expected == "released":
            proc.stdin.write.assert_called_with(b"stop\n")
            proc.stdin.write_eof.assert_called_once_with()
        else:
            proc.stdin.write.assert_called_once_with(b"inputs")
            proc.stdin.write_eof.assert_not_called()

    asyncio.run(run())


def test_the_lease_is_renewed_every_keep_interval(monkeypatch):
    from custom_components.bticino_c3x2.panel_favourite import Favourite

    monkeypatch.setattr(Favourite, "KEEP_SECONDS", 0.01)

    async def run():
        owner = Favourite(session())
        stream = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=stream,
            stdin=SimpleNamespace(write=Mock(), drain=AsyncMock(), write_eof=Mock()),
        )
        stream.feed_data(b"ACTIVE\n")
        lease = asyncio.create_task(owner._lease(proc, b"inputs"))
        await asyncio.sleep(0.1)
        assert owner.state == "active" and not lease.done()
        keeps = [c for c in proc.stdin.write.call_args_list if c.args == (b"keep\n",)]
        assert len(keeps) >= 2
        stream.feed_data(b"RESTORED display\n")
        await asyncio.wait_for(lease, 1)
        assert owner.state == "restored" and owner.last_restore == "display_changed"
        proc.stdin.write_eof.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("stopping", [False, True])
def test_cancelled_lease_preserves_display_only_during_ha_shutdown(stopping):
    from custom_components.bticino_c3x2.panel_favourite import Favourite

    async def run():
        owner = Favourite(session())
        owner.session.hass.is_stopping = stopping
        stream = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=stream,
            stdin=SimpleNamespace(write=Mock(), drain=AsyncMock(), write_eof=Mock()),
        )
        stream.feed_data(b"ACTIVE\n")
        lease = asyncio.create_task(owner._lease(proc, b"inputs"))
        await asyncio.sleep(0.05)
        assert owner.ready.is_set()
        lease.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(lease, 1)
        assert owner.state == "released" and not owner.ready.is_set()
        proc.stdin.write.assert_called_with(b"restart\n" if stopping else b"stop\n")
        proc.stdin.write_eof.assert_called_once_with()

    asyncio.run(run())


def test_window_is_not_sent_to_another_station(monkeypatch):
    from unittest.mock import MagicMock

    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        s = session()
        s.entry.data = {"host": "example.invalid"}
        s.feed.listeners, s.feed.sessions.listeners = set(), set()
        s.coordinator.async_add_listener = Mock(return_value=Mock())
        s.hass.async_add_executor_job = AsyncMock(return_value=b"binary")
        monkeypatch.setattr(panel.api, "verified", AsyncMock())
        monkeypatch.setattr(panel.api, "connection_options", AsyncMock(return_value={}))
        ssh = MagicMock()
        ssh.run = AsyncMock(
            return_value=SimpleNamespace(stdout=b"different", exit_status=0)
        )
        connection = MagicMock()
        connection.__aenter__.return_value = ssh
        monkeypatch.setattr(
            panel_ssh.asyncssh, "connect", Mock(return_value=connection)
        )
        await s._run(asyncio.get_running_loop().create_future(), False)
        ssh.run.assert_awaited_once()
        ssh.create_process.assert_not_called()

    asyncio.run(run())


def test_first_favourite_requires_same_station_and_ram(monkeypatch):
    from unittest.mock import MagicMock

    from custom_components.bticino_c3x2 import panel_favourite as panel

    async def run():
        s = session()
        s.entry.data = {"host": "example.invalid"}
        s.waiting = Mock()
        s.hass.async_add_executor_job = AsyncMock(return_value=("install", b"inputs"))
        monkeypatch.setattr(panel.api, "verified", AsyncMock())
        monkeypatch.setattr(panel.api, "connection_options", AsyncMock(return_value={}))
        ssh = MagicMock()
        connection = MagicMock()
        connection.__aenter__.return_value = ssh
        monkeypatch.setattr(
            panel_ssh.asyncssh, "connect", Mock(return_value=connection)
        )
        owner = panel.Favourite(s)
        ssh.run = AsyncMock(
            return_value=SimpleNamespace(stdout=b"different", exit_status=0)
        )
        await owner._connect()
        assert owner.state == "refused"
        ssh.create_process.assert_not_called()
        ssh.run.side_effect = [
            SimpleNamespace(stdout=b"example", exit_status=0),
            OSError(),
        ]
        with pytest.raises(OSError):
            await owner._connect()
        ssh.create_process.assert_not_called()
        ssh.run.side_effect = [
            SimpleNamespace(stdout=b"example", exit_status=0),
            SimpleNamespace(stdout=b"", exit_status=0),
            SimpleNamespace(stdout="", exit_status=0),
            SimpleNamespace(stdout=b"inventory"),
            SimpleNamespace(stdout=b"favorites"),
            SimpleNamespace(stdout="", exit_status=0),
        ]
        owner._lease = AsyncMock()
        await owner._connect()
        ssh.create_process.assert_called_once_with("install", encoding=None)
        owner._lease.assert_awaited_once_with(
            ssh.create_process.return_value.__aenter__.return_value, b"inputs"
        )

        ssh.run.side_effect = [
            SimpleNamespace(stdout=b"example", exit_status=0),
            SimpleNamespace(stdout=b"", exit_status=0),
            SimpleNamespace(stdout="resume\n", exit_status=0),
        ]
        await owner._connect()
        assert "claim " in ssh.create_process.call_args.args[0]
        assert owner._lease.call_args.args[1] is None
        s.hass.async_add_executor_job.assert_awaited_once()

    asyncio.run(run())


def test_panel_entities_and_colors():
    from custom_components.bticino_c3x2.panel_details import accent, details, header

    assert slots({"more": ["media_player.radio", "alarm_control_panel.home"]}) == {
        64: "media_player.radio",
        65: "alarm_control_panel.home",
    }
    assert header(
        State("weather.example", "sunny", {"temperature": 8, "temperature_unit": "°C"})
    ).endswith("\tsun\t8 °C\n".encode())
    assert header(State("sensor.example", "4", {"unit_of_measurement": "kW"})).endswith(
        b"\t-\n"
    )
    light = State(
        "light.table",
        "on",
        {"icon": "mdi:sofa", "color_temp_kelvin": 2700, "brightness": 191},
    )
    assert details(light)[:2] == ("sofa", "Warm white")
    assert accent(light) == "ffd17c"
    assert accent(State("light.table", "off")) != accent(light)
    assert (
        accent(
            State("light.table", "on", {"color_mode": "rgb", "rgb_color": [255, 0, 0]})
        )
        == "ff6e6e"
    )
    assert accent(State("climate.a", "auto", {"hvac_action": "cooling"})) == "86dbfa"
    assert details(State("cover.a", "open"), "Office")[1] == "Office"
    assert details(State("binary_sensor.door", "off", {"device_class": "garage_door"}))[
        :2
    ] == ("garage", "Door closed")
    assert details(State("alarm_control_panel.a", "disarmed"))[2] != "All closed"
    assert (
        details(State("alarm_control_panel.a", "disarmed", {"open_sensors": []}))[2]
        == "All closed"
    )


def test_adjustment_contract():
    from custom_components.bticino_c3x2.panel_details import adjust

    assert adjust(
        State("light.a", "off", {"supported_color_modes": ["brightness"]}), 520
    ) == ("turn_on", {"brightness_pct": 52})
    assert adjust(
        State("cover.a", "open", {"supported_features": 4, "current_position": 40}), 600
    ) == ("set_cover_position", {"position": 60})
    assert adjust(
        State(
            "climate.a",
            "auto",
            {
                "supported_features": 1,
                "temperature": 20,
                "min_temp": 16,
                "max_temp": 26,
                "target_temp_step": 0.5,
            },
        ),
        573,
    ) == ("set_temperature", {"temperature": 21.5})
    for state in [
        State("light.a", "off"),
        State("cover.a", "open"),
        State("climate.a", "off"),
        State("sensor.a", "3"),
        None,
    ]:
        with pytest.raises(ValueError):
            adjust(state, 500)
    for value in [-1, 1001]:
        with pytest.raises(ValueError):
            adjust(State("light.a", "on", {"brightness": 100}), value)
    assert describe(State("media_player.a", "playing", {"supported_features": 1}))[
        1
    ] == {"media": ("media_pause", {})}
    assert describe(State("media_player.a", "paused", {"supported_features": 16384}))[
        1
    ] == {"media": ("media_play", {})}


@pytest.mark.parametrize(
    "reply,expected",
    [
        (b"RESTORED\n", "unspecified"),
        (b"RESTORED display\n", "display_changed"),
        (b"RESTORED timeout\n", "heartbeat_timeout"),
        (b"RESTORED closed\n", "channel_closed"),
        (b"ERROR\n", None),
    ],
)
def test_station_restore_acknowledgement(reply, expected):
    from custom_components.bticino_c3x2.panel_favourite import Favourite

    async def run():
        owner = Favourite(session())
        stream = asyncio.StreamReader()
        stream.feed_data(b"ACTIVE\n" + reply)
        proc = SimpleNamespace(
            stdout=stream, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        await owner._lease(proc, b"inputs")
        assert owner.state == ("restored" if expected else "restore_failed")
        assert owner.last_restore == expected
        proc.stdin.write.assert_called_once_with(b"inputs")

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["slow", "failing", "outdated"])
def test_an_action_neither_closes_the_window_nor_is_cut_off(monkeypatch, kind):
    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        monkeypatch.setattr(panel, "async_track_state_change_event", Mock())
        monkeypatch.setattr(panel, "ACTION_SECONDS", 0.01)
        s = session()
        s.mapping = {0: "switch.a"}
        s.hass.states["switch.a"] = State("switch.a", "off")
        done = []

        async def call(*args, **kwargs):
            if kind == "failing":
                raise RuntimeError
            await asyncio.sleep(0.05)
            done.append(args[1])

        s.hass.services = SimpleNamespace(async_call=call)
        s.hass.async_create_task = asyncio.create_task
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        started = asyncio.get_running_loop().create_future()
        pipe.feed_data(
            b"READY\n" + (b"0 open\n" if kind == "outdated" else b"0 power\n")
        )
        task = asyncio.create_task(s.exchange(proc, started))
        await asyncio.sleep(0.03)
        assert not task.done()
        pipe.feed_data(b"END 0\n")
        await asyncio.wait_for(task, 1)
        assert s.last_exit == "back"
        await asyncio.sleep(0.05)
        assert done == (["turn_on"] if kind == "slow" else [])

    asyncio.run(run())


def test_failed_starts_pause_longer_and_never_end_the_listener(monkeypatch, caplog):
    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        s = session()
        s.entry.async_create_background_task = lambda _, coro, name: (
            asyncio.create_task(coro)
        )
        s.feed.listeners, s.feed.sessions.listeners = set(), set()
        s.coordinator.async_add_listener = Mock(return_value=Mock())
        errors = iter([OSError, KeyError, OSError])
        monkeypatch.setattr(
            panel.api,
            "verified",
            AsyncMock(side_effect=lambda *_: (_ for _ in ()).throw(next(errors))),
        )
        pauses = []
        sleep = asyncio.sleep

        async def pause(seconds):
            pauses.append(seconds)
            if len(pauses) == 3:
                raise asyncio.CancelledError
            await sleep(0)

        monkeypatch.setattr(s, "_retry_after", pause)
        with pytest.raises(asyncio.CancelledError):
            await s._watch()
        assert pauses == [2, 5, 15] and s.failures == 3

    asyncio.run(run())
    levels = [r.levelname for r in caplog.records if "Smart Home closed" in r.message]
    assert levels == ["WARNING", "ERROR"]


def test_a_press_during_the_heartbeat_still_opens(monkeypatch):
    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        s = session()
        proc = SimpleNamespace(
            stdout=asyncio.StreamReader(),
            stdin=SimpleNamespace(write=Mock(), drain=AsyncMock()),
        )
        wait_for = asyncio.wait_for
        waits = []

        async def wait(work, seconds):
            waits.append(seconds)
            if len(waits) == 1:
                # The button was pressed as the waiting time ran out.
                work.close()
                s.waiting = None
                raise TimeoutError
            proc.stdout.feed_data(b"OPEN\n")
            return await wait_for(work, 1)

        monkeypatch.setattr(panel.asyncio, "wait_for", wait)
        assert await s._wait_for_open(proc)
        assert waits == [20, 5]
        proc.stdin.write.assert_called_once_with(b"go\n")

    asyncio.run(run())


def test_the_tile_needs_the_live_picture():
    from custom_components.bticino_c3x2.door_session import LIVE_VIEW
    from custom_components.bticino_c3x2.smart_home import LISTEN

    s = session()
    s.entry.options = {**s.entry.options, LISTEN: True}
    assert PanelSession(s.hass, s.entry).favourite
    s.entry.options[LIVE_VIEW] = False
    assert PanelSession(s.hass, s.entry).favourite is None


def test_a_later_restore_is_tried_again(monkeypatch):
    from custom_components.bticino_c3x2 import panel_favourite as panel

    monkeypatch.setattr(panel, "RESTORE_SECONDS", 0)

    async def run():
        owner = panel.Favourite(session())
        owner.session.waiting = Mock()

        async def restore():
            owner.state = "restored"
            if owner._connect.await_count == 2:
                owner.stop.set()

        owner._connect = AsyncMock(side_effect=restore)
        await asyncio.wait_for(owner._watch(), 5)
        assert owner._connect.await_count == 2 and owner.stop.is_set()

    asyncio.run(run())


def test_station_restore_allows_one_retry(caplog):
    from custom_components.bticino_c3x2.panel_favourite import Favourite

    async def run():
        owner = Favourite(session())
        owner.session.waiting = Mock()

        async def restore():
            owner.state = "restored"

        owner._connect = AsyncMock(side_effect=restore)
        await asyncio.wait_for(owner._watch(), 3)
        assert owner._connect.await_count == 2 and not owner.stop.is_set()
        assert "restored twice" in caplog.text

    asyncio.run(run())


@pytest.mark.parametrize(
    "options,firmware,snapshots,expected",
    [
        # The default visitor page alone does not prepare the display.
        ({}, "1.2.1", True, False),
        ({"smart_home_visitors": False}, "1.2.1", True, False),
        ({OPTION: {"favorites": ["sensor.x"]}}, "1.2.1", False, True),
        ({"smart_home_rooms": [{"name": "Hall"}]}, "1.2.1", False, True),
        ({"smart_home_power": True}, "1.2.1", False, True),
        ({"smart_home_favourite": True}, "1.2.1", True, True),
        ({"smart_home_favourite": True}, "1.2.1", False, False),
        # The window runs on 1.2.1 only.
        ({OPTION: {"favorites": ["sensor.x"]}}, "1.1.5", True, False),
        ({"smart_home_favourite": True}, "1.1.5", True, False),
    ],
)
def test_smart_home_starts_only_when_configured(options, firmware, snapshots, expected):
    from custom_components.bticino_c3x2 import button
    from custom_components.bticino_c3x2.panel_extras import POWER
    from custom_components.bticino_c3x2.panel_pages import ROOMS
    from custom_components.bticino_c3x2.smart_home import LISTEN, VISITORS

    assert (ROOMS, POWER, LISTEN, VISITORS) == (
        "smart_home_rooms",
        "smart_home_power",
        "smart_home_favourite",
        "smart_home_visitors",
    )
    coordinator = SimpleNamespace(
        data=SimpleNamespace(firmware=firmware),
        snapshots=object() if snapshots else None,
    )
    entry = SimpleNamespace(options=options)
    assert button.smart_home_configured(entry, coordinator) is expected


def test_the_button_leaves_the_registry_without_pages(monkeypatch):
    from custom_components.bticino_c3x2 import button

    registry = SimpleNamespace(
        async_get_entity_id=Mock(return_value="button.station_smart_home"),
        async_remove=Mock(),
    )
    monkeypatch.setattr(button.er, "async_get", lambda hass: registry)
    button.drop_smart_home_button(None, SimpleNamespace(unique_id="example"))
    registry.async_get_entity_id.assert_called_once_with(
        "button", "bticino_c3x2", "example_smart_home"
    )
    registry.async_remove.assert_called_once_with("button.station_smart_home")
    registry.async_get_entity_id.return_value = None
    registry.async_remove.reset_mock()
    button.drop_smart_home_button(None, SimpleNamespace(unique_id="example"))
    registry.async_remove.assert_not_called()


def test_quick_controls_follow_live_capabilities():
    asyncio.run(_check_quick_controls())


async def _check_quick_controls():
    states = {
        "fan.room": State(
            "fan.room", "on", {"percentage": 60, "supported_features": 1}
        ),
        "media_player.room": State(
            "media_player.room", "paused", {"supported_features": 48}
        ),
    }
    call = AsyncMock()
    hass = SimpleNamespace(states=states, services=SimpleNamespace(async_call=call))
    mapping = dict(enumerate(states))
    assert tile(0, mapping[0], states[mapping[0]]).split(b"\t")[8] == b"600"
    await dispatch(hass, mapping, "0 set 370")
    call.assert_awaited_once_with(
        "fan",
        "set_percentage",
        {"entity_id": mapping[0], "percentage": 37},
        blocking=True,
    )
    for action, service in (
        ("less", "media_previous_track"),
        ("more", "media_next_track"),
    ):
        await dispatch(hass, mapping, f"1 {action}")
        call.assert_awaited_with(
            "media_player", service, {"entity_id": mapping[1]}, blocking=True
        )
    states[mapping[1]] = State(mapping[1], "off", {"supported_features": 48})
    for attrs in (
        {"percentage": 30},
        {"supported_features": 1},
        {"percentage": 101, "supported_features": 1},
    ):
        states[mapping[0]] = State(mapping[0], "on", attrs)
        with pytest.raises(ValueError):
            await dispatch(hass, mapping, "0 set 350")
    with pytest.raises(ValueError):
        await dispatch(hass, mapping, "1 more")
    assert call.await_count == 3


def test_open_failures_are_translated(monkeypatch):
    from homeassistant.exceptions import HomeAssistantError

    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        s = session()
        s.display.ready.set()

        async def failure():
            with pytest.raises(HomeAssistantError) as exc:
                await s.open()
            return exc.value.translation_key

        s.feed.sessions.busy = True
        assert await failure() == "panel_not_idle"
        s.feed.sessions.busy = False
        s.task = Mock()
        assert await failure() == "panel_starting"
        s.task = None
        started = asyncio.get_running_loop().create_future()
        started.set_result(False)
        s._start = Mock(return_value=started)
        assert await failure() == "panel_open_failed"
        s._start = Mock(return_value=asyncio.get_running_loop().create_future())
        timeout = asyncio.timeout
        monkeypatch.setattr(panel.asyncio, "timeout", lambda _: timeout(0.01))
        assert await failure() == "panel_open_timeout"

    asyncio.run(run())


def test_display_support_without_shortcut():
    from homeassistant.exceptions import HomeAssistantError

    async def run():
        s = session()
        assert s.favourite is None and not s.display.shortcut
        assert s.display.can_prepare() and s.waiting is None
        s.display.start = Mock()
        s.start()
        s.display.start.assert_called_once_with()
        assert s.supervisor is None
        with pytest.raises(HomeAssistantError) as exc:
            await s.open()
        assert exc.value.translation_key == "panel_display_pending"
        s.display.ready.set()
        s._start = Mock(return_value=asyncio.get_running_loop().create_future())
        s._start.return_value.set_result(True)
        await s.open()
        s._start.assert_called_once_with(False)
        s.feed.sessions.busy = True
        assert not s.display.can_prepare()
        s.stop()
        assert s.display.stop.is_set()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("10", 1),
        ("29.9", 2),
        ("30", 3),
        ("79.8", 7),
        ("100", 10),
        ("0", 3),
        ("101", 3),
        ("null", 3),
        ('"70"', 3),
        (None, 3),
    ],
)
def test_wake_brightness(tmp_path, value, expected):
    import shlex
    import subprocess

    path = tmp_path / "settings"
    if value is not None:
        path.write_text(
            '{"other":{"brightness":90},\n"display": {\n "brightness": '
            + value
            + "\n}}"
        )
    script = shlex.split(launch_command(b"sample", compressed_size=30))[-1]
    helper = script[script.index("saved_percent() {") : script.index("restore() {")]
    assignment = next(
        line for line in script.splitlines() if "level=$(saved_level" in line
    )
    command = helper.replace(
        "/home/bticino/cfg/extra/0/gui_settings.json", shlex.quote(str(path))
    )
    command += "maximum=10\n" + assignment + '\necho "$level"'
    assert subprocess.check_output(["sh", "-ec", command], text=True).strip() == str(
        expected
    )


@pytest.mark.parametrize("failure", ["blocked", "failed", "none"])
def test_panel_heartbeat_diagnostics(monkeypatch, failure):
    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        s = session()
        monkeypatch.setattr(panel, "async_track_state_change_event", Mock())
        draining = asyncio.Event()

        async def drain():
            draining.set()
            if failure == "failed":
                raise ValueError("private data")
            if failure == "blocked":
                await asyncio.Event().wait()

        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=drain)
        )
        started = asyncio.get_running_loop().create_future()
        pipe.feed_data(b"READY\n")
        task = asyncio.create_task(s.exchange(proc, started))
        await asyncio.wait_for(draining.wait(), 1)
        pipe.feed_data(b"END 7\n")
        await asyncio.wait_for(task, 1)
        assert s.last_exit == "heartbeat_timeout"
        report = s.last_heartbeat
        assert report["phase"] == ("waiting" if failure == "none" else "draining")
        assert report["sender"] == ("ValueError" if failure == "failed" else "running")
        assert "private" not in str(report)
        assert (report["seconds_since_drain"] is None) == (failure != "none")

    asyncio.run(run())


def test_repeated_disconnect_stops_camera_before_awaiting_cleanup(monkeypatch):
    from custom_components.bticino_c3x2 import panel_session as panel

    async def run():
        s = session()
        s.mapping = {0: "camera.test"}
        s.hass.states["camera.test"] = State("camera.test", "idle")
        monkeypatch.setattr(panel, "async_track_state_change_event", Mock())
        monkeypatch.setattr(
            panel.panel_camera.CameraView, "cached_preview", lambda *_: False
        )
        playing, stopped, cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def playback(*args):
            playing.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        async def close(*args):
            cleanup.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(panel.panel_camera.CameraView, "run", playback)
        monkeypatch.setattr(panel.Agenda, "close", close)
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        pipe.feed_data(b"READY\nV 0 0 48 0\n")
        started = asyncio.get_running_loop().create_future()
        s.task = asyncio.create_task(s.exchange(proc, started))
        await asyncio.wait_for(playing.wait(), 1)
        s.lost()
        await asyncio.wait_for(cleanup.wait(), 1)
        s.lost()
        with pytest.raises(asyncio.CancelledError):
            await s.task
        assert stopped.is_set()

    asyncio.run(run())


@pytest.mark.parametrize("stop", ["refused", "call", "disconnected", "back"])
def test_deferred_camera_waits_for_confirmed_window(monkeypatch, stop):
    from custom_components.bticino_c3x2 import panel_session as panel

    monkeypatch.setattr(panel, "async_track_state_change_event", Mock())
    monkeypatch.setattr(
        panel.panel_camera.CameraView, "cached_preview", lambda *_: False
    )
    monkeypatch.setattr(
        panel.panel_camera.CameraView, "platform", lambda *_: "bticino_c300x"
    )
    stream = AsyncMock()
    monkeypatch.setattr(panel.panel_camera.CameraView, "stream", stream)

    async def run():
        s = session()
        s._deferred = True
        s.mapping[1] = "camera.entry"
        s.hass.states["camera.entry"] = State("camera.entry", "idle")
        s._needs_handover = lambda index: index == 1
        pipe = asyncio.StreamReader()
        sent = asyncio.Event()

        def write(data):
            if data == b"HANDOVER\n":
                sent.set()

        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=write, drain=AsyncMock())
        )
        started = asyncio.get_running_loop().create_future()
        pipe.feed_data(b"READY\n")
        task = asyncio.create_task(s.exchange(proc, started))
        await asyncio.wait_for(started, 1)
        await asyncio.sleep(0.01)
        assert not sent.is_set()
        pipe.feed_data(b"V 0 0 48 1\n")
        await asyncio.wait_for(sent.wait(), 1)
        stream.assert_not_awaited()
        if stop == "call":
            s.feed.sessions.kind = "incoming_call"
            pipe.feed_data(b"CAMERA_READY\n")
        elif stop == "refused":
            pipe.feed_data(b"END 9\n")
        elif stop == "back":
            pipe.feed_data(b"CAMERA_READY\n")
            await asyncio.sleep(0.01)
            stream.assert_not_awaited()
            pipe.feed_data(b"READY\n")
            await asyncio.sleep(0.01)
            pipe.feed_data(b"END 0\n")
        pipe.feed_eof()
        await asyncio.wait_for(task, 1)
        if stop == "back":
            stream.assert_awaited_once_with(1, "camera.entry")
        else:
            stream.assert_not_awaited()

    asyncio.run(run())


def test_shared_panel_connection_survives_cancel_and_reconnect(monkeypatch):
    from unittest.mock import MagicMock

    async def run():
        s = session()
        s.entry.data = {"host": "example.invalid"}
        monkeypatch.setattr(panel_ssh.api, "verified", AsyncMock())
        monkeypatch.setattr(
            panel_ssh.api, "connection_options", AsyncMock(return_value={})
        )
        first, second = MagicMock(), MagicMock()
        ssh = first.__aenter__.return_value = MagicMock()
        ssh.is_closed.return_value = False
        connect = Mock(side_effect=[first, second])
        monkeypatch.setattr(panel_ssh.asyncssh, "connect", connect)
        ready = asyncio.Event()

        async def hold():
            async with s.ssh.acquire() as channel:
                assert channel is ssh
                ready.set()
                await asyncio.Event().wait()

        async with s.ssh.acquire() as owner:
            task = asyncio.create_task(hold())
            await asyncio.wait_for(ready.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            connect.assert_called_once()
            first.__aexit__.assert_not_awaited()
            owner.is_closed.return_value = True
            replacement = s.ssh.acquire()
            new = await replacement.__aenter__()
            assert new is not ssh
        first.__aexit__.assert_awaited_once()
        second.__aexit__.assert_not_awaited()
        await replacement.__aexit__(None, None, None)
        second.__aexit__.assert_awaited_once()

    asyncio.run(run())


def test_shared_panel_rechecks_agent_identity(monkeypatch):
    from unittest.mock import MagicMock

    async def run():
        s = session()
        s.entry.data = {"host": "example.invalid"}
        client = Mock()
        client.state = AsyncMock(
            side_effect=[{"identity": "example"}, {"identity": "different"}]
        )
        monkeypatch.setattr(panel_ssh.api, "agent", Mock(return_value=client))
        monkeypatch.setattr(
            panel_ssh.api, "connection_options", AsyncMock(return_value={})
        )
        transport = MagicMock()
        monkeypatch.setattr(panel_ssh.asyncssh, "connect", Mock(return_value=transport))
        async with s.ssh.acquire():
            with pytest.raises(panel_ssh.api.StationError, match="wrong_station"):
                async with s.ssh.acquire():
                    pytest.fail("accepted foreign station")
            transport.__aexit__.assert_not_awaited()
        transport.__aexit__.assert_awaited_once()

    asyncio.run(run())


def test_upload_cache_reuses_compressed_panel_and_invalidates_on_change(
    tmp_path, monkeypatch
):
    from custom_components.bticino_c3x2 import panel_launch

    path = tmp_path / "panel"
    monkeypatch.setattr(panel_launch, "BINARY", path)
    path.write_bytes(b"first")
    first = panel_launch._prepare_upload(True)
    assert panel_launch._prepare_upload(True) is first
    path.write_bytes(b"second")
    updated = panel_launch._prepare_upload(True)
    assert updated[1] != first[1]
    assert panel_launch._prepare_upload(False)[0] != updated[0]
    panel_launch._cached_upload.cache_clear()


def test_camera_busy_diagnostic_survives_panel_exit():
    from time import monotonic

    from custom_components.bticino_c3x2.panel_camera import CameraView

    s = session()
    camera = s._camera = CameraView(s.hass, s.entry, None)
    camera.report = {"source": "c300x", "packets_forwarded": 1}
    camera.started = monotonic()
    s.feed.sessions.busy = True
    s.check()
    camera.ended("panel_exit")
    assert camera.report["end"] == "display_busy"


@pytest.mark.parametrize("navigate", [False, True])
def test_custom_page_exchange(monkeypatch, navigate):
    from custom_components.bticino_c3x2 import panel_pages, panel_session

    monkeypatch.setattr(panel_session, "async_track_state_change_event", Mock())

    async def run():
        s = session()
        s.entry.options = {
            panel_pages.ROOMS: [
                {"name": "Power", "card": "gauge", "entities": ["sensor.x"]}
            ],
            panel_session.VISITORS: False,
        }
        if navigate:
            from custom_components.bticino_c3x2 import panel_tiles

            s.entry.options[panel_session.VISITORS] = True
            s.entry.options[panel_tiles.TILES] = [
                {"entity": "sensor.x", "tap_action": "navigate:visitors"}
            ]
            s.hass.async_create_task = asyncio.create_task
        s._layout()
        s.hass.async_add_executor_job = asyncio.to_thread
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )

        async def receive(prefix):
            async with asyncio.timeout(2):
                while True:
                    line = await writes.get()
                    if line.startswith(prefix):
                        return line

        task = asyncio.create_task(
            s.exchange(proc, asyncio.get_running_loop().create_future())
        )
        try:
            pipe.feed_data(b"READY\n")
            await receive(b"BOARD 7\n")
            await receive(b"%112 B 988 424 1 ")
            pipe.feed_data(b"B 0 200 200\nB 1 200 200\n")
            if navigate:
                await receive(b"JUMP 7 13\n")
                return
            await receive(b"OPEN 112 ROW\n")
            pipe.feed_data(b"V 7 0 48 112\n")
            await receive(b"112\tsensor\t")
            pipe.feed_data(b"V 7 0 48 -1\n")
            await receive(b"%112 B 988 424 2 ")
        finally:
            pipe.feed_data(b"END 3\n")
            pipe.feed_eof()
            await asyncio.wait_for(task, 1)

    asyncio.run(run())


def test_last_grid_page_and_high_slot(monkeypatch):
    from custom_components.bticino_c3x2 import panel_pages, panel_session

    subscribe = Mock()
    monkeypatch.setattr(panel_session, "async_track_state_change_event", subscribe)

    async def run():
        s = session()
        keys = [f"switch.office_{k}" for k in range(16)]
        rooms = [
            {"name": str(i), "entities": keys, "columns": 2, "rows": 3}
            for i in range(5)
        ]
        s.entry.options = {panel_pages.ROOMS: rooms, panel_session.VISITORS: False}
        s.hass.states = {k: State(k, "off") for k in keys}
        s.hass.services = SimpleNamespace(async_call=AsyncMock())
        s.hass.async_create_task = asyncio.create_task
        s._layout()
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        task = asyncio.create_task(
            s.exchange(proc, asyncio.get_running_loop().create_future())
        )
        try:
            pipe.feed_data(b"READY\n")
            async with asyncio.timeout(2):
                assert b"GRID 11 2 3\n" in await writes.get()
                assert b"112\tswitch" in await writes.get()
                assert set(subscribe.call_args.args[1]) == set(keys[:6])
                pipe.feed_data(b"Q 7 12\nQ 7 6\n")
                preview = await writes.get()
                assert preview.startswith(b"PEEK 118\tswitch")
                assert preview.count(b"PEEK ") == 6 and preview.endswith(b"SHOW 7 6\n")
                assert set(subscribe.call_args.args[1]) == set(keys[:6])
                pipe.feed_data(b"V 11 12 48 -1\n")
                data = await writes.get()
                assert data.startswith(b"188\tswitch") and b"191\tswitch" in data
                assert set(subscribe.call_args.args[1]) == set(keys[12:])
                pipe.feed_data(b"191 power\nV 11 12 48 191\n")
                assert b"191\tswitch" in await writes.get()
                assert subscribe.call_args.args[1] == keys[-1:]
                s.hass.services.async_call.assert_awaited_once_with(
                    "switch", "turn_on", {"entity_id": keys[-1]}, blocking=True
                )
        finally:
            pipe.feed_data(b"END 3\n")
            pipe.feed_eof()
            await asyncio.wait_for(task, 1)

    asyncio.run(run())


def test_alarm_extra_is_scoped_to_the_visible_alarm():
    from custom_components.bticino_c3x2.display_overlay import ALARM_ACTION
    from custom_components.bticino_c3x2.panel_pages import ALARM, first_slot

    async def run():
        s = session()
        call = AsyncMock()
        s.hass.services = SimpleNamespace(async_call=call)
        i = first_slot(ALARM)
        key = "alarm_control_panel.home"
        s.hass.states[key] = State(key, "disarmed")
        s.entry.options[ALARM_ACTION] = "script.leave"
        s.hass.states["script.leave"] = State("script.leave", "off")
        await s._act({0: key}, "EXTRA", 0)
        await s._act({i: key}, "EXTRA", -1)
        call.assert_not_awaited()
        await s._act({i: key}, "EXTRA", i)
        s.hass.states["script.leave"] = State("script.leave", "on")
        await s._act({i: key}, "EXTRA", i)
        s.entry.options[ALARM_ACTION] = key
        await s._act({i: key}, "EXTRA", i)
        call.assert_awaited_once_with(
            "script", "turn_on", {"entity_id": "script.leave"}, blocking=True
        )

    asyncio.run(run())


def test_new_listener_wakes_disconnected_display_without_retry_delay():
    async def run():
        s = session()
        s.favourite = s.display
        s.display.shortcut = True
        s.waiting = Mock()
        dropped = asyncio.Event()

        async def connect():
            if not dropped.is_set():
                s.waiting = None
                dropped.set()
                raise BrokenPipeError
            s.display.request_stop()

        s.display._connect = AsyncMock(side_effect=connect)
        watch = asyncio.create_task(s.display._watch())
        await asyncio.wait_for(dropped.wait(), 1)
        proc = SimpleNamespace(stdout=asyncio.StreamReader())
        listening = asyncio.create_task(s._wait_for_open(proc))
        try:
            await asyncio.wait_for(watch, 1)
            assert s.display._connect.await_count == 2
        finally:
            listening.cancel()
            await asyncio.gather(listening, return_exceptions=True)

    asyncio.run(run())


def test_display_disconnect_reports_transport_loss_without_sending_stop():
    async def run():
        s = session()
        s.display.KEEP_SECONDS = 0.01
        stream = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=stream,
            stdin=SimpleNamespace(
                write=Mock(), drain=AsyncMock(side_effect=BrokenPipeError)
            ),
        )
        stream.feed_data(b"ACTIVE\n")
        active = asyncio.Event()

        async def opened(*args):
            active.set()
            await asyncio.Event().wait()

        s._exchange = opened
        s.task = asyncio.create_task(s.exchange(None, None))
        await active.wait()
        with pytest.raises(BrokenPipeError):
            await s.display._lease(proc, None)
        with pytest.raises(asyncio.CancelledError):
            await s.task
        assert s.last_exit == "connection_lost"
        assert not s.display.ready.is_set()
        proc.stdin.write.assert_called_once_with(b"keep\n")

    asyncio.run(run())


@pytest.mark.parametrize("enabled", [None, False, True])
def test_wall_design_exchange(monkeypatch, enabled):
    from custom_components.bticino_c3x2.smart_home import WALL_EDIT

    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        if enabled is not None:
            s.entry.options[WALL_EDIT] = enabled
        s.hass.async_add_executor_job = AsyncMock(
            side_effect=lambda fn, *args: fn(*args)
        )
        s.hass.async_create_task = Mock()
        s.hass.config_entries = Mock()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        started = asyncio.get_running_loop().create_future()
        pipe.feed_data(b"READY\nD OPEN\n0 power\nD 1 0\nEND 0\n")
        await s.exchange(proc, started)
        writes = b"".join(call.args[0] for call in proc.stdin.write.call_args_list)
        assert (b"DESIGN ON\n" in writes) is (enabled is not False)
        assert (b"DESIGN SHOW\n" in writes) is (enabled is not False)
        assert s.last_exit == ("back" if enabled is not False else "invalid_message")
        s.hass.async_create_task.assert_not_called()
        s.hass.config_entries.async_update_entry.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("second_bank", [False, "room", "lights", "shades"])
def test_wall_save_refreshes_open_panel_in_place(monkeypatch, second_bank):
    """Drive the connected native UI through a save and a second edit."""
    import os
    from pathlib import Path

    from custom_components.bticino_c3x2.panel_tiles import TILES
    from custom_components.bticino_c3x2.smart_home import WALL_EDIT

    binary = (
        Path(os.environ.get("C3X2_PANEL_CACHE", Path.home() / ".cache/c3x2-panel"))
        / "build/9.6.1/host/c3x2-panel-dev"
    )
    if not binary.is_file():
        pytest.skip("Build host panel first")
    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        voice = s.coordinator.assist = Mock(lines=Mock(return_value=b""))
        # The options changed while the launcher was waiting.
        s.hass.states["sensor.y"] = State("sensor.y", "3")
        s.entry.options = {WALL_EDIT: True, OPTION: {"favorites": ["sensor.y"]}}
        edited = "sensor.y"
        apply = b"APPLY 0\n"
        if second_bank in ("lights", "shades"):
            domain, page = ("light", 1) if second_bank == "lights" else ("cover", 2)
            keys = [f"{domain}.item{i}" for i in range(16)]
            for key in keys:
                s.hass.states[key] = State(key, "off" if page == 1 else "closed")
            s.entry.options[OPTION] = {second_bank: keys}
            edited = keys[8]
            apply = f"APPLY {page} 8\n".encode()
        elif second_bank:
            apply = b"APPLY 7 1\n"
            from custom_components.bticino_c3x2.panel_pages import ROOMS

            s.entry.options = {
                WALL_EDIT: True,
                ROOMS: [
                    {
                        "name": "Room",
                        "entities": ["sensor.x", "sensor.y"],
                        "columns": 1,
                        "rows": 1,
                    }
                ],
            }
        s.hass.async_add_executor_job = AsyncMock(
            side_effect=lambda fn, *args: fn(*args)
        )
        s.hass.config_entries = Mock()
        s.hass.config_entries.options.async_progress_by_handler.return_value = []
        s.hass.config_entries.async_update_entry.side_effect = lambda entry, options: (
            setattr(entry, "options", options)
        )
        runtime = s.entry.runtime_data
        runtime.units = SimpleNamespace(current_call=None)
        runtime.intercom_call = runtime.intercom_ending = runtime.intercom_pending = (
            runtime.feed.sessions.intercom
        ) = runtime.door_stream = None
        child = await asyncio.create_subprocess_exec(
            binary,
            "--design-input",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        pipe = asyncio.StreamReader()
        frames = asyncio.Queue()

        def write(data):
            child.stdin.write(data)
            frames.put_nowait(data)

        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=write, drain=child.stdin.drain)
        )
        started = asyncio.get_running_loop().create_future()

        async def frame(suffix):
            while True:
                data = await frames.get()
                if data.endswith(suffix):
                    return data

        async def tap(x, y, expect=True):
            write(f"TOUCH {x} {y} {x} {y}\n".encode())
            if expect:
                command = await child.stdout.readline()
                assert command.startswith(b"D ")
                pipe.feed_data(command)

        task = asyncio.create_task(s.exchange(proc, started))
        try:
            async with asyncio.timeout(6):
                await frame(b"+\n")
                pipe.feed_data(b"READY\n")
                assert await started
                for iteration in range(3):
                    await tap(440, 38)
                    grid = await frame(b"DESIGN SHOW\n")
                    if second_bank:
                        if not iteration:
                            await tap(955, 38)
                            grid = await frame(b"DESIGN SHOW\n")
                        assert b" 2 2\t" in grid
                    await tap(110, 125)
                    await frame(b"DESIGN SHOW\n")
                    await tap(110, 125)
                    await frame(b"DESIGN SHOW\n")
                    await tap(110, 125, False)
                    await tap(60, 270, False)
                    await tap(900, 533)
                    await frame(b"DESIGN SHOW\n")
                    await tap(90, 550)
                    await frame(b"DESIGN SHOW\n")
                    await tap(665, 38)
                    await frame(b"DESIGN SHOW\n")
                    await tap(704, 120)
                    await frame(b"DESIGN SAVED\n")
                    assert apply in await frame(apply)
                    snapshot = await frame(b"+\n")
                    if second_bank == "room":
                        assert (
                            b"113\tsensor" in snapshot
                            and b"112\tsensor" not in snapshot
                        )
                    write(b"RENDER\n")
                    ack = await child.stdout.readline()
                    assert ack == b"APPLIED\n"
                    pipe.feed_data(ack)
                pipe.feed_data(b"END 0\n")
                await task
                assert s.last_exit == "back"
                voice.closed.assert_called_once_with()
                assert s.entry.options[TILES][0]["entity"] == edited
                assert s.entry.options[TILES][0]["name"] == "qqq"
                assert s.hass.config_entries.async_update_entry.call_count == 3
                s.hass.config_entries.async_schedule_reload.assert_not_called()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            child.stdin.close()
            await child.wait()

    asyncio.run(run())


def test_wall_editor_cancel_restores_current_snapshot(monkeypatch):
    from custom_components.bticino_c3x2.smart_home import WALL_EDIT

    subscribe = Mock()
    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        subscribe,
    )

    async def run():
        s = session()
        voice = s.coordinator.assist = Mock(lines=Mock(return_value=b"ASSIST 2 0\n"))
        s.entry.options[WALL_EDIT] = True
        s.hass.async_add_executor_job = AsyncMock(
            side_effect=lambda fn, *args: fn(*args)
        )
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        started = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(s.exchange(proc, started))

        async def receive(end):
            async with asyncio.timeout(1):
                while True:
                    data = await writes.get()
                    if data.endswith(end):
                        return data

        try:
            assert b"0\tsensor" in await receive(b"+\n")
            pipe.feed_data(b"READY\n")
            await started
            await receive(b"ASSIST 2 0\n")
            pipe.feed_data(b"D OPEN\n")
            await receive(b"DESIGN SHOW\n")
            subscribe.return_value.assert_called_once_with()
            assert not s.charts.visible
            s.refresh(None)
            await receive(b".\n")
            voice.lines.return_value = b""
            s.voice(b"ASSIST 0 0\n")
            pipe.feed_data(b"D 1 0\n")
            await receive(b"DESIGN END\n")
            await receive(b"ASSIST 0 0\n")
            assert b"0\tsensor" in await receive(b"+\n")
            assert subscribe.call_count == 2
        finally:
            pipe.feed_data(b"END 0\n")
            await task

    asyncio.run(run())


def test_open_panel_rejects_replaced_controls():
    from custom_components.bticino_c3x2.panel_tiles import TILES

    async def run():
        s = session()
        s.hass.states["switch.a"] = State("switch.a", "off")
        s.entry.options = {OPTION: {"favorites": ["switch.a"]}}
        s._layout()
        s.hass.services = SimpleNamespace(async_call=AsyncMock())
        s.entry.options = {
            **s.entry.options,
            TILES: [{"entity": "switch.a", "tap_action": "toggle"}],
        }
        await s._act({0: "switch.a"}, "0 power", -1)
        s.hass.services.async_call.assert_not_awaited()
        s._layout()
        s.entry.options = {**s.entry.options, "unrelated": True}
        await s._act({0: "switch.a"}, "0 power", -1)
        s.hass.services.async_call.assert_awaited_once()
        s.entry.options = {OPTION: {"favorites": ["sensor.x"]}}
        await s._act({0: "switch.a"}, "0 power", -1)
        s.hass.services.async_call.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("slow", [False, True])
def test_confirmed_lock_action_during_revocation_or_slow_service(monkeypatch, slow):
    from custom_components.bticino_c3x2.panel_access import ACCESS

    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        key = "lock.demo"
        s.entry.options = {OPTION: {"favorites": [key]}, ACCESS: [key]}
        s.hass.states[key] = State(key, "locked")
        s.hass.services = SimpleNamespace(async_call=AsyncMock())
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        started = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(s.exchange(proc, started))
        try:
            async with asyncio.timeout(2):
                pipe.feed_data(b"READY\n")
                await started
                pipe.feed_data(b"V 0 0 48 0\n")
                while b"&" not in (frame := await writes.get()):
                    pass
                token = frame.split(b"&", 1)[1].split(b"\t", 1)[0]
                assert len(token) == 16 and b"unlock" in frame
                command = b"A " + token + b" unlock 0 \n"
                if slow:
                    started_service, release = asyncio.Event(), asyncio.Event()

                    async def unlock(*args, **kwargs):
                        started_service.set()
                        await release.wait()

                    s.hass.async_create_task = asyncio.create_task
                    s.hass.services.async_call.side_effect = unlock
                    pipe.feed_data(command)
                    try:
                        await started_service.wait()
                        pipe.feed_data(command + b"END 0\n")
                        await asyncio.wait_for(asyncio.shield(task), 1)
                        assert s.last_exit == "back"
                        s.hass.services.async_call.assert_awaited_once()
                    finally:
                        release.set()
                    return
                s.entry.options = {OPTION: {"favorites": [key]}}
                pipe.feed_data(command)
                while b">Layout" not in (await writes.get()):
                    pass
                s.hass.services.async_call.assert_not_awaited()
        finally:
            pipe.feed_data(b"END 0\n")
            await task
        assert s.last_exit == "back"

    asyncio.run(run())


def test_discard_after_external_save_resolves_room_by_name(monkeypatch):
    from custom_components.bticino_c3x2.panel_pages import ROOMS
    from custom_components.bticino_c3x2.smart_home import WALL_EDIT

    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        room = {"name": "Room", "entities": ["sensor.x"]}
        s.entry.options = {WALL_EDIT: True, ROOMS: [room]}
        s.hass.async_add_executor_job = AsyncMock(
            side_effect=lambda fn, *args: fn(*args)
        )
        s.hass.config_entries = Mock()
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        started = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(s.exchange(proc, started))
        try:
            async with asyncio.timeout(2):
                pipe.feed_data(b"READY\nD OPEN\nD 1 22\nD 2 6:Draft\n")
                while b"Draft" not in await writes.get():
                    pass
                s.entry.options = {
                    WALL_EDIT: True,
                    ROOMS: [{"name": "Other", "entities": ["sensor.y"]}, room],
                }
                pipe.feed_data(b"D 3 0\nD 4 7\n")
                while b"APPLY 8\n" not in await writes.get():
                    pass
                assert b"128\tsensor" in await writes.get()
                pipe.feed_data(b"APPLIED\n")
        finally:
            pipe.feed_data(b"END 0\n")
            await task
        assert s.last_exit == "back"
        s.hass.config_entries.async_update_entry.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("enabled,empty", [(True, True), (True, False), (False, True)])
def test_empty_page_direct_insert(enabled, empty, monkeypatch):
    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )
    from custom_components.bticino_c3x2.panel_pages import ROOMS
    from custom_components.bticino_c3x2.smart_home import WALL_EDIT

    async def run():
        s = session()
        s.entry.options = {
            WALL_EDIT: enabled,
            ROOMS: [{"name": "Office", "entities": [] if empty else ["sensor.x"]}],
        }
        s.hass.async_add_executor_job = AsyncMock(
            side_effect=lambda fn, *args: fn(*args)
        )
        s.hass.config_entries = Mock()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        started = asyncio.get_running_loop().create_future()
        pipe.feed_data(b"READY\nD ADD\nEND 0\n")
        await s.exchange(proc, started)
        writes = b"".join(call.args[0] for call in proc.stdin.write.call_args_list)
        assert (b"DESIGN 6\tBy entity\t" in writes) is (enabled and empty)
        assert (b"DESIGN 7\tBy card\t" in writes) is (enabled and empty)
        assert s.last_exit == ("back" if enabled and empty else "invalid_message")
        s.hass.config_entries.async_update_entry.assert_not_called()

    asyncio.run(run())


def test_energy_page_only_reads_statistics_when_visible(monkeypatch):
    from custom_components.bticino_c3x2 import panel_energy, panel_pages, panel_session

    async def run():
        s = session()
        s.entry.options[panel_session.POWER] = True
        s._layout()
        s.hass.config = SimpleNamespace(components={"recorder"})
        fetch = AsyncMock(return_value=[{"type": "grid", "stat_energy_from": "in"}])
        query = AsyncMock(return_value={})
        monkeypatch.setattr(panel_session, "async_track_state_change_event", Mock())
        monkeypatch.setattr(panel_energy, "sources", fetch)
        monkeypatch.setattr(
            panel_energy,
            "get_instance",
            lambda _: SimpleNamespace(async_add_executor_job=query),
        )
        for count in (1, 2):
            pipe = asyncio.StreamReader()
            writes = asyncio.Queue()
            proc = SimpleNamespace(
                stdout=pipe,
                stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
            )
            started = asyncio.get_running_loop().create_future()
            task = asyncio.create_task(s.exchange(proc, started))
            try:
                async with asyncio.timeout(2):
                    pipe.feed_data(b"READY\n")
                    await started
                    await writes.get()
                    await writes.get()
                    assert fetch.await_count == count - 1
                    pipe.feed_data(f"V {panel_pages.ENERGY} 0 48 -1\n".encode())
                    while b"$" not in await writes.get():
                        pass
                    if s.energy.job:
                        await s.energy.job
                    query.assert_awaited_once()
            finally:
                pipe.feed_data(b"END 0\n")
                await task

    asyncio.run(run())


def test_cover_updates_only_render_changed_visible_tiles(monkeypatch):
    from custom_components.bticino_c3x2 import panel_session

    subscribe = Mock()
    render = Mock(wraps=panel_session.tile)
    areas = {}
    monkeypatch.setattr(panel_session, "async_track_state_change_event", subscribe)
    monkeypatch.setattr(panel_session, "tile", render)
    monkeypatch.setattr(panel_session, "_area", lambda hass, key: areas.get(key))

    async def run():
        s = session()
        keys = [f"cover.room{i}" for i in range(16)]
        s.entry.options = {OPTION: {"shades": keys}, panel_session.VISITORS: False}
        s.hass.states = {
            key: State(key, "open", {"current_position": 40, "supported_features": 4})
            for key in keys
        }
        s._layout()
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        task = asyncio.create_task(
            s.exchange(proc, asyncio.get_running_loop().create_future())
        )
        try:
            pipe.feed_data(b"READY\n")
            async with asyncio.timeout(2):
                await writes.get()
                await writes.get()
                assert render.call_count == 8
                assert set(subscribe.call_args.args[1]) == set(keys[:8])
                render.reset_mock()
                s.hass.states[keys[0]] = State(
                    keys[0],
                    "opening",
                    {"current_position": 41, "supported_features": 4},
                )
                s.refresh(None)
                await writes.get()
                assert [call.args[1] for call in render.call_args_list] == keys[:1]
                render.reset_mock()
                areas[keys[1]] = "Office"
                s.refresh(None)
                assert b"Office" in await writes.get()
                assert [call.args[1] for call in render.call_args_list] == keys[1:2]
                pipe.feed_data(b"V 2 8 48 -1\n")
                await writes.get()
                assert set(subscribe.call_args.args[1]) == set(keys[8:])
        finally:
            pipe.feed_data(b"END 0\n")
            pipe.feed_eof()
            await asyncio.wait_for(task, 1)

    asyncio.run(run())


def test_feed_ready_interrupts_listener_retry():
    async def run():
        s = session()
        s.feed.listeners = set()
        s.failures = 5
        task = asyncio.create_task(s._retry_after(60))
        await asyncio.sleep(0)
        assert s in s.feed.listeners
        s.received("ready")
        await asyncio.wait_for(task, 1)
        assert not s.failures and not s.feed.listeners

    asyncio.run(run())


@pytest.mark.parametrize("enabled", [False, True])
def test_configured_gestures_only_route_to_visible_pages_and_enabled_assist(
    monkeypatch, enabled
):
    from custom_components.bticino_c3x2 import panel_pages, panel_tiles
    from custom_components.bticino_c3x2.smart_home import ASSIST

    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        s.hass.async_create_task = asyncio.create_task
        s.coordinator.assist = Mock(lines=Mock(return_value=b""))
        s.entry.options = {
            **s.entry.options,
            ASSIST: enabled,
            panel_pages.ROOMS: [
                {
                    "name": "Küche",
                    "position": 2,
                    "entities": ["sensor.y"],
                    "icon": "sofa",
                }
            ],
            panel_tiles.TILES: [
                {
                    "entity": "sensor.x",
                    "tap_action": "navigate:room:Küche",
                    "hold_action": "assist",
                    "double_tap_action": "navigate:lights",
                }
            ],
        }
        s._layout()
        started = asyncio.get_running_loop().create_future()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        pipe.feed_data(b"READY\n0 gesture2\n0 gesture1\n0 gesture0\nEND 0\n")
        await asyncio.wait_for(s.exchange(proc, started), 1)
        assert s.last_exit == "back"
        assert [
            c.args[0]
            for c in proc.stdin.write.call_args_list
            if c.args[0].startswith(b"JUMP ")
        ] == [b"JUMP 0 7\n"]
        assert s.coordinator.assist.tap.call_count == int(enabled)

    asyncio.run(run())


def test_feed_loss_rearms_only_after_reconnect_and_checked_identity():
    async def run():
        s = session()
        s.entry.async_create_background_task = lambda _, coro, name: (
            asyncio.create_task(coro)
        )
        s.feed.connected = asyncio.Event()
        s.feed.ready = False
        armed = asyncio.Event()

        async def launch(started, favourite):
            assert s.idle() and favourite and not s.failures
            armed.set()
            await asyncio.Event().wait()

        s.failures = 4
        s._run = launch
        s.listen()
        try:
            await asyncio.sleep(0)
            assert not armed.is_set()
            s.feed.ready = True
            s.feed.connected.set()
            await asyncio.wait_for(armed.wait(), 1)
        finally:
            s.stop()
            await asyncio.gather(s.supervisor, return_exceptions=True)

    asyncio.run(run())


@pytest.mark.parametrize(
    "reason", ["feed_disconnected", "status_unavailable", "feed_reset", "incoming_call"]
)
def test_interrupted_window_records_cause(monkeypatch, reason):
    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        started = asyncio.get_running_loop().create_future()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        pipe.feed_data(b"READY\n")
        s.task = asyncio.create_task(s.exchange(proc, started))
        await asyncio.wait_for(started, 1)
        if reason == "feed_disconnected":
            s.feed.ready = False
            s.lost()
        elif reason == "status_unavailable":
            s.coordinator.last_update_success = False
            s.check()
        else:
            s.received("ready" if reason == "feed_reset" else "doorbell_pressed")
        with pytest.raises(asyncio.CancelledError):
            await s.task
        assert s.last_exit == reason

    asyncio.run(run())


@pytest.mark.parametrize("mode", [b"TILE\n", b"WINDOW\n", b""])
def test_open_window_reclaims_lease_before_sending_new_layout(mode):
    from unittest.mock import MagicMock

    async def run():
        s = session()
        s.favourite = s.display
        s.display.shortcut = True
        ssh = MagicMock()
        proc = ssh.create_process.return_value.__aenter__.return_value
        proc.stdout.readline = AsyncMock(return_value=mode)
        s.exchange = AsyncMock()
        started = asyncio.get_running_loop().create_future()
        reconnect = asyncio.create_task(s._reattach(ssh, started, "a" * 64))
        await asyncio.wait_for(s.display.wakeup.wait(), 1)
        assert s.display.can_prepare()
        ssh.create_process.assert_not_called()
        s.display.ready.set()
        await reconnect
        command = ssh.create_process.call_args.args[0]
        assert "--attach" in command and "a" * 64 in command
        assert "gunzip" not in command
        if mode:
            s.exchange.assert_awaited_once_with(proc, started)
            assert s._deferred == (mode == b"TILE\n")
        else:
            s.exchange.assert_not_called()
        assert not s.reattaching

    asyncio.run(run())


def test_light_drag_coalesces_only_the_same_control():
    from custom_components.bticino_c3x2.panel_session import _LightDrag

    async def run():
        s = session()
        s.hass.async_create_task = asyncio.create_task
        s.hass.states["light.test"] = State(
            "light.test", "on", {"supported_color_modes": ["hs"], "brightness": 128}
        )
        started = asyncio.Event()
        release = asyncio.Event()
        sent = []

        async def service(domain, action, data, *, blocking):
            assert domain == "light" and action == "turn_on" and blocking
            sent.append(data)
            started.set()
            await release.wait()

        s.hass.services = SimpleNamespace(async_call=service)
        drag = _LightDrag(s)
        mapping = {0: "light.test", 1: "fan.test"}
        assert await drag.submit(mapping, "0 set 320", 0)
        await asyncio.wait_for(started.wait(), 1)
        for value in (400, 650, 810):
            assert await drag.submit(mapping, f"0 set {value}", 0)
        assert len(sent) == 1
        release.set()
        assert await drag.submit(mapping, "0 hs 120 50", 0)
        assert not await drag.submit(mapping, "1 set 360", 1)
        assert not await drag.submit(mapping, "0 power", 0)
        assert sent == [
            {"entity_id": "light.test", "brightness_pct": 32},
            {"entity_id": "light.test", "brightness_pct": 81},
            {"entity_id": "light.test", "hs_color": [120, 50]},
        ]
        assert await drag.submit(mapping, "0 set 900", 0)
        s.feed.closed = True
        await drag.flush()
        assert len(sent) == 3

    asyncio.run(run())


def test_visitor_scroll_only_moves_the_photo_window(monkeypatch):
    from custom_components.bticino_c3x2 import panel_session

    async def run():
        s = session()
        records = [
            {"id": str(n), "at": 1800000000 + n, "outcome": "missed"} for n in range(11)
        ]
        journal = SimpleNamespace(
            closed=False,
            items=Mock(return_value=records),
            current=lambda key: records[int(key)],
        )
        s.entry.runtime_data.snapshots = SimpleNamespace(journal=journal)
        s._layout()
        monkeypatch.setattr(panel_session, "async_track_state_change_event", Mock())
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        started = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(s.exchange(proc, started))
        try:
            async with asyncio.timeout(2):
                pipe.feed_data(b"READY\n")
                await started
                pipe.feed_data(
                    f"W 2\nV {panel_session.VISITOR_PAGE} 0 48 -1\n".encode()
                )
                while b"VISITS 11" not in (frame := await writes.get()):
                    assert b"VISIT_ROW" not in frame
                for target in (2, 8, 0):
                    pipe.feed_data(f"W 1\nW 10\nW {target}\n".encode())
                    frame = await writes.get()
                    assert frame.startswith(b"VISIT_ROW\n")
                    assert frame.endswith(b"+\n")
                    assert frame.count(b"\tvisit\t") == 8
                    assert b"VISITS " not in frame and b"@\t" not in frame
                journal.items.assert_called_once()
        finally:
            pipe.feed_data(b"END 0\n")
            await task

    asyncio.run(run())


def test_person_opens_current_location_without_extra_option(monkeypatch):
    from custom_components.bticino_c3x2 import panel_session

    async def run():
        s = session()
        key = "person.demo"
        s.entry.options = {OPTION: {"favorites": [key]}}
        s.hass.states = {key: State(key, "home", {"latitude": 1, "longitude": 2})}
        s.hass.async_add_executor_job = asyncio.to_thread
        s._layout()
        monkeypatch.setattr(panel_session, "async_track_state_change_event", Mock())
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        started = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(s.exchange(proc, started))
        try:
            async with asyncio.timeout(3):
                pipe.feed_data(b"READY\n")
                await started
                pipe.feed_data(b"V 0 0 48 0\n")
                while b"MAP 0\t" not in (frame := await writes.get()):
                    assert not task.done()
                for serial in (1, 2):
                    while b"%0 B " not in frame:
                        assert b"BOARD_ERROR" not in frame
                        frame = await writes.get()
                    assert f"%0 B 988 424 {serial} ".encode() in frame
                    if serial == 1:
                        pipe.feed_data(b"M 1 1 460 212 0 0\n")
                        frame = b""
                pipe.feed_data(b"V 0 0 48 -1\n")
                while b"\tperson\t" not in (frame := await writes.get()):
                    assert b"MAP " not in frame
        finally:
            pipe.feed_data(b"END 0\n")
            await task

    asyncio.run(run())


@pytest.mark.parametrize("action", [None, "script.leave"])
def test_alarm_extra_line_follows_the_option(monkeypatch, action):
    from custom_components.bticino_c3x2.display_overlay import ALARM_ACTION
    from custom_components.bticino_c3x2.panel_pages import ALARM, first_slot

    monkeypatch.setattr(
        "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
        Mock(),
    )

    async def run():
        s = session()
        key = "alarm_control_panel.home"
        s.hass.states[key] = State(key, "disarmed")
        s.hass.states["script.leave"] = State(
            "script.leave", "off", {"friendly_name": "Leave"}
        )
        s.mapping.update({first_slot(ALARM): key})
        if action:
            s.entry.options[ALARM_ACTION] = action
        s._alarm_start = True
        started = asyncio.get_running_loop().create_future()
        pipe = asyncio.StreamReader()
        proc = SimpleNamespace(
            stdout=pipe, stdin=SimpleNamespace(write=Mock(), drain=AsyncMock())
        )
        task = asyncio.create_task(s.exchange(proc, started))
        pipe.feed_data(b"READY\n")
        await asyncio.wait_for(started, 1)
        await asyncio.sleep(0.02)
        written = b"".join(c.args[0] for c in proc.stdin.write.call_args_list)
        pipe.feed_data(b"END 3\n")
        pipe.feed_eof()
        await asyncio.wait_for(task, 1)
        return [line for line in written.split(b"\n") if line.startswith(b"EXTRA ")]

    # Without an action the panel is told to show none, so a removed one goes.
    assert asyncio.run(run()) == ([b"EXTRA Leave"] if action else [b"EXTRA -"])


def test_ignored_press_logs_no_typed_value(monkeypatch, caplog):
    import logging

    from custom_components.bticino_c3x2 import panel_session as panel

    async def refuse(*_args, **_kwargs):
        raise ValueError("time data 'typed-secret' does not match format")

    async def run():
        s = session()
        s.hass.states["switch.a"] = State("switch.a", "off")
        monkeypatch.setattr(panel, "dispatch", refuse)
        with caplog.at_level(logging.DEBUG, logger=panel.__name__):
            await s._act({0: "switch.a"}, "0 =when typed-secret", 0)

    asyncio.run(run())
    assert "typed-secret" not in caplog.text
    assert "Smart Home press ignored (ValueError, entry)" in caplog.text


@pytest.mark.parametrize(
    ("message", "kind"),
    [
        ("3 =key typed", "entry"),
        ("3 !key", "inline"),
        ("3 ^key", "style"),
        ("3 gesture1", "gesture"),
        ("3 range 40", "range"),
        ("3 press", "press"),
        ("3 step+", "step+"),
        ("3 typed text", "other"),
    ],
)
def test_press_kind_names_no_value(message, kind):
    from custom_components.bticino_c3x2.panel_session import _press_kind

    assert _press_kind(message) == kind


def test_picture_detail_includes_unvisited_banks_without_opening_them(monkeypatch):
    from custom_components.bticino_c3x2 import panel_session

    async def run():
        s = session()
        keys = [f"camera.c{i}" for i in range(4)] + ["image.last"]
        s.entry.options[OPTION] = {"cameras": keys}
        s._layout()
        for key in keys:
            s.hass.states[key] = State(key, "idle")
        monkeypatch.setattr(panel_session, "async_track_state_change_event", Mock())
        select = Mock()
        monkeypatch.setattr(panel_session.panel_camera.CameraView, "select", select)
        reader, writes = asyncio.StreamReader(), asyncio.Queue()
        proc = SimpleNamespace(
            stdout=reader,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )

        async def snapshot():
            async with asyncio.timeout(2):
                while not (data := await writes.get()).endswith(b"+\n"):
                    pass
                return data

        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(s.exchange(proc, ready))
        try:
            reader.feed_data(b"READY\n")
            assert b"100\timage\t" not in await snapshot()
            reader.feed_data(b"V 6 0 48 99\n")
            assert b"100\timage\t" in await snapshot()
            select.assert_called_with({99: keys[3]}, 99, play=False)
            reader.feed_data(b"V 6 4 48 100\n")
            assert b"96\tcamera\t" in await snapshot()
            select.assert_called_with({100: keys[4]}, 100, play=False)
        finally:
            reader.feed_data(b"END 0\n")
            await task

    asyncio.run(run())


@pytest.mark.parametrize("secondary", [True, False])
def test_conditional_page_reappears_without_a_new_session(monkeypatch, secondary):
    from custom_components.bticino_c3x2 import panel_pages, panel_session

    subscribe = Mock()
    monkeypatch.setattr(panel_session, "async_track_state_change_event", subscribe)

    async def run():
        s = session()
        key = "binary_sensor.gate"
        s.hass.states[key] = State(key, "off")
        s.entry.options = {
            **s.entry.options,
            panel_session.VISITORS: False,
            panel_pages.ROOMS: [
                {
                    "name": "Conditional",
                    "card": "conditional",
                    "entities": ["sensor.x", key] if secondary else [key],
                    "settings": {
                        "entity": "sensor.x",
                        "above": "0",
                        "rules": [{"entity": key, "operator": "state", "value": "on"}],
                    }
                    if secondary
                    else {"entity": key, "state": "on"},
                }
            ],
        }
        s._layout()
        pipe = asyncio.StreamReader()
        writes = asyncio.Queue()
        proc = SimpleNamespace(
            stdout=pipe,
            stdin=SimpleNamespace(write=writes.put_nowait, drain=AsyncMock()),
        )
        task = asyncio.create_task(
            s.exchange(proc, asyncio.get_running_loop().create_future())
        )
        try:
            async with asyncio.timeout(3):
                pipe.feed_data(b"READY\n")
                for value, expected in (
                    ("off", b"TABS 0\n"),
                    ("on", b"TABS 07\n"),
                    ("off", b"TABS 0\n"),
                ):
                    if value != s.hass.states[key].state:
                        assert key in subscribe.call_args.args[1]
                        s.hass.states[key] = State(key, value)
                        subscribe.call_args.args[2](None)
                    while expected not in await writes.get():
                        pass
        finally:
            pipe.feed_data(b"END 0\n")
            await asyncio.wait_for(task, 1)

    asyncio.run(run())
