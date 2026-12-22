"""Run a complete panel session in an isolated 1024 x 600 test compositor."""

import argparse
import asyncio
import fcntl
import hashlib
import io
import os
import shlex
import socket
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.cover import CoverEntityFeature
from homeassistant.components.water_heater import WaterHeaterEntityFeature
from homeassistant.core import State
from PIL import Image

from custom_components.bticino_c3x2 import panel_camera, panel_power
from custom_components.bticino_c3x2.panel_access import ACCESS, ALARMO
from custom_components.bticino_c3x2.panel_extras import Agenda
from custom_components.bticino_c3x2.panel_launch import panel_upload
from custom_components.bticino_c3x2.panel_pages import ROOMS
from custom_components.bticino_c3x2.panel_session import PanelSession
from custom_components.bticino_c3x2.smart_home import OPTION, RETURN_AFTER


def held(marker):
    with marker.open() as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


async def pointer(x, y, *actions):
    proc = await asyncio.create_subprocess_exec(
        "xdotool", "mousemove", str(x), str(y), "sleep", "0.12", *actions
    )
    if await proc.wait():
        raise RuntimeError("Pointer failed")
    await asyncio.sleep(0.12)


async def tap(x, y):
    await pointer(x, y, "mousedown", "1", "sleep", "0.12", "mouseup", "1")
    if x == 972 and y == 554:
        # Wait for the navigation strip to settle before selecting a tab.
        await asyncio.sleep(0.3)


async def swipe(x, y, target, end_y=None):
    await pointer(x, y, "mousedown", "1")
    await pointer(target, y if end_y is None else end_y, "mouseup", "1")
    await asyncio.sleep(0.32)


async def preview(name):
    if directory := os.getenv("C3X2_TEST_PREVIEW"):
        await pointer(1023, 599)
        await asyncio.sleep(0.3)
        proc = await asyncio.create_subprocess_exec(
            "import", "-window", "root", str(Path(directory, name + ".png"))
        )
        assert await proc.wait() == 0


async def exercise(binary, runner, manual):
    feed = SimpleNamespace(
        ready=True, closed=False, sessions=SimpleNamespace(kind=None, busy=False)
    )
    coordinator = SimpleNamespace(
        last_update_success=True,
        data=SimpleNamespace(identity="example", firmware="1.2.1"),
        feed=feed,
        assist=None,
    )
    alarm = "alarm_control_panel.demo"
    pages = {
        "favorites": ["light.table", *[f"sensor.sample_{i}" for i in range(7)]],
        "lights": ["light.table", *[f"light.extra_{i}" for i in range(8)]],
        "shades": ["cover.office"],
        "climate": ["climate.office", "water_heater.tank"],
        "alarm": [alarm, "alarm_control_panel.second"],
        "more": [
            "media_player.radio",
            "sensor.load",
            "fan.office",
            "lock.demo",
            "light.table",
            "cover.office",
            "climate.office",
            "binary_sensor.demo",
        ],
    }
    entry = SimpleNamespace(
        unique_id="example",
        runtime_data=coordinator,
        options={
            OPTION: pages,
            "smart_home_tile_scripts": [
                {"tile": "sensor.load", "label": "Report", "script": "script.report"},
            ],
            "smart_home_weather": "weather.home",
            "smart_home_order": [
                "favorites",
                "lights",
                "shades",
                "climate",
                "more",
                "alarm",
            ],
            ROOMS: [
                {
                    "name": "Energy",
                    "icon": "bolt",
                    "entities": ["sensor.meter", "sensor.load"],
                }
            ],
            ACCESS: [alarm, "lock.demo"],
            ALARMO: True,
        },
    )
    states = {
        key: State(key, "12", {"friendly_name": key.partition(".")[2]})
        for key in pages["favorites"]
    }
    for key in pages["lights"][1:]:
        states[key] = State(key, "off")
    states["script.report"] = State("script.report", "off")
    states["light.table"] = State("light.table", "on", {"brightness": 128})
    states["weather.home"] = State(
        "weather.home", "partlycloudy", {"temperature": 15.5, "temperature_unit": "°C"}
    )
    states["cover.office"] = State(
        "cover.office",
        "open",
        {
            "friendly_name": "Office blinds",
            "supported_features": CoverEntityFeature(255),
            "current_position": 50,
            "current_tilt_position": 65,
        },
    )
    states["climate.office"] = State(
        "climate.office",
        "heat",
        {
            "friendly_name": "Office",
            "hvac_modes": ["heat", "off"],
            "current_temperature": 21.5,
            "temperature": 22,
            "min_temp": 18,
            "max_temp": 26,
            "supported_features": ClimateEntityFeature.TARGET_TEMPERATURE,
        },
    )
    states["water_heater.tank"] = State(
        "water_heater.tank",
        "eco",
        {
            "friendly_name": "Tank",
            "temperature": 52,
            "current_temperature": 49,
            "min_temp": 40,
            "max_temp": 65,
            "target_temp_step": 1,
            "supported_features": WaterHeaterEntityFeature(15),
            "away_mode": "off",
            "operation_list": ["eco", "electric", "heat_pump"],
        },
    )
    states["media_player.radio"] = State(
        "media_player.radio",
        "playing",
        {
            "friendly_name": "Radio",
            "media_title": "After the Rain",
            "media_artist": "Evening radio",
            "supported_features": 63,
            "media_duration": 240,
            "media_position": 60,
            "volume_level": 0.45,
            "is_volume_muted": False,
        },
    )
    states[alarm] = State(
        alarm,
        "disarmed",
        {
            "friendly_name": "Home security",
            "supported_features": 55,
            "code_format": "number",
            "code_arm_required": True,
            "open_sensors": {},
        },
    )
    states["binary_sensor.demo"] = State(
        "binary_sensor.demo",
        "on",
        {"friendly_name": "Kitchen window", "device_class": "window"},
    )
    states["fan.office"] = State(
        "fan.office",
        "on",
        {
            "friendly_name": "Office fan",
            "percentage": 55,
            "oscillating": True,
            "direction": "forward",
            "supported_features": 63,
            "preset_modes": ["normal", "sleep"],
        },
    )
    states["lock.demo"] = State(
        "lock.demo",
        "locked",
        {"friendly_name": "Main entrance", "supported_features": 1},
    )
    states["alarm_control_panel.second"] = State(
        "alarm_control_panel.second", "disarmed", {"friendly_name": "Garage"}
    )
    states["sensor.meter"] = State(
        "sensor.meter",
        "182.63",
        {
            "friendly_name": "House meter",
            "device_class": "energy",
            "unit_of_measurement": "kWh",
        },
    )
    states["sensor.load"] = State(
        "sensor.load",
        "634",
        {"friendly_name": "Power", "device_class": "power", "unit_of_measurement": "W"},
    )
    area = SimpleNamespace(
        entity_id=alarm,
        area_id="home",
        _ready_to_arm_modes=["armed_home", "armed_night"],
    )
    call = AsyncMock()
    hass = SimpleNamespace(
        states=states,
        config=SimpleNamespace(
            components={"recorder"}, language="de" if manual else "en"
        ),
        bus=Mock(),
        data={
            "alarmo": {
                "areas": {"home": area},
                "sensor_handler": SimpleNamespace(
                    validate_arming_event=lambda area, target, **kw: (
                        {}
                        if target in ("armed_home", "armed_night")
                        else {"binary_sensor.demo": "on"},
                        {},
                    )
                ),
            }
        },
        services=SimpleNamespace(async_call=call),
        async_create_task=asyncio.create_task,
    )
    entry.options["smart_home_power"] = True
    for key, value in (("sun", 2700), ("grid", -1400), ("battery", -666)):
        states["sensor." + key] = State(
            "sensor." + key, str(value), {"unit_of_measurement": "W"}
        )
    entry.options[ROOMS].append(
        {
            "name": "Today",
            "entities": [
                "calendar.family",
                "weather.outside",
                "timer.tea",
                "vacuum.house",
            ],
        }
    )
    states["calendar.family"] = State(
        "calendar.family",
        "off",
        {
            "friendly_name": "Family",
            "supported_features": 1,
            "message": "Piano lesson",
            "start_time": "2027-04-15 16:00",
        },
    )
    states["weather.outside"] = State(
        "weather.outside",
        "sunny",
        {
            "friendly_name": "Weather",
            "temperature": 17,
            "temperature_unit": "°C",
            "supported_features": 7,
        },
    )
    states["timer.tea"] = State(
        "timer.tea", "paused", {"friendly_name": "Tea", "remaining": "00:03:00"}
    )
    states["vacuum.house"] = State(
        "vacuum.house",
        "docked",
        {"friendly_name": "Vacuum", "battery_level": 87, "supported_features": 8208},
    )
    for room, samples in (
        (
            "Controls",
            [
                ("switch", "on", {}),
                ("input_boolean", "off", {}),
                ("input_number", "42", {"min": 0, "max": 100, "step": 1}),
                ("number", "15", {"min": 0, "max": 20, "step": 1}),
                (
                    "input_select",
                    "Eco",
                    {"options": ["Eco", *[f"Mode {i}" for i in range(1, 81)]]},
                ),
                ("select", "Normal", {"options": ["Eco", "Normal"]}),
                ("script", "off", {}),
                ("scene", "unknown", {}),
            ],
        ),
        (
            "Overview",
            [
                ("button", "unknown", {}),
                ("input_button", "unknown", {}),
                ("counter", "3", {}),
                ("todo", "5", {}),
                ("person", "home", {}),
                (
                    "humidifier",
                    "on",
                    {
                        "humidity": 50,
                        "current_humidity": 43,
                        "min_humidity": 30,
                        "max_humidity": 80,
                        "available_modes": ["normal", "eco"],
                        "supported_features": 1,
                    },
                ),
                ("valve", "open", {"current_position": 65, "supported_features": 15}),
                ("input_text", "Welcome", {}),
            ],
        ),
    ):
        entities = []
        for domain, value, attrs in samples:
            key = domain + ".sample"
            entities.append(key)
            states[key] = State(
                key, value, {"friendly_name": domain.replace("_", " ").title(), **attrs}
            )
        entry.options[ROOMS].append({"name": room, "entities": entities})
    if os.getenv("C3X2_CAMERA_CHECK"):
        ids = ["camera." + name for name in ("garden", "garage", "office", "porch")]
        size = int(os.getenv("C3X2_CAMERA_COUNT", "4"))
        assert 1 <= size <= 4
        ids = ids[:size]
        entry.options[OPTION] = {"favorites": ["light.table"], "cameras": ids}
        entry.options[ROOMS] = []
        entry.options.pop("smart_home_power")
        entry.options["smart_home_visitors"] = False
        entry.options[panel_camera.OPTION] = (
            {} if manual else {"interval": 5, "mode": "still"}
        )
        for key in ids:
            states[key] = State(
                key, "idle", {"friendly_name": key.split(".")[1].title()}
            )
        hass.async_add_executor_job = lambda f, *args: (
            asyncio.get_running_loop().run_in_executor(None, f, *args)
        )
    if os.getenv("C3X2_IDLE_CHECK"):
        entry.options[RETURN_AFTER] = "0" if manual else "15"
    if not os.getenv("C3X2_CAMERA_CHECK"):
        photos = {str(i): sample_scene(i) for i in (0, 1, 3)}
        outcomes = ("missed", "answered", "unknown", "answered")
        if os.getenv("C3X2_VISITOR_CHECK"):
            outcomes += ("answered",) * 5
            photos.update({str(i): sample_scene(i % 4) for i in range(4, 9)})
        visits = [
            {
                "id": str(i),
                "at": 1800000000 - i * 18000,
                "unit": i % 2,
                "outcome": result,
                "snapshot": {
                    "name": str(i),
                    "sha256": hashlib.sha256(photos[str(i)]).hexdigest(),
                }
                if i != 2
                else None,
            }
            for i, result in enumerate(outcomes)
        ]
        coordinator.snapshots = SimpleNamespace(
            journal=SimpleNamespace(
                closed=False,
                items=lambda: visits,
                current=lambda key: next((v for v in visits if v["id"] == key), None),
            ),
            unit_label=lambda i: (
                ("Haustuer", "Garten")[i] if manual else ("Front door", "Garden")[i]
            ),
            read=AsyncMock(side_effect=photos.get),
        )
        hass.async_add_executor_job = lambda f, *args: (
            asyncio.get_running_loop().run_in_executor(None, f, *args)
        )
        if manual:
            entry.options["smart_home_weather"] = "sensor.outside"
            states["sensor.outside"] = State(
                "sensor.outside",
                "15.5",
                {
                    "device_class": "temperature",
                    "unit_of_measurement": "°C",
                    "friendly_name": "Outdoor",
                },
            )
        else:
            states["weather.home"] = State(
                "weather.home",
                "partlycloudy",
                {
                    "temperature": 15.5,
                    "temperature_unit": "°C",
                    "supported_features": 1,
                },
            )
    direct = bool(os.getenv("C3X2_ALARM_CHECK"))
    if direct:
        entry.options["smart_home_alarm_favourite"] = True
        entry.options["smart_home_alarm_action"] = "script.leaving"
        states["script.leaving"] = State(
            "script.leaving", "off", {"friendly_name": "Leaving Home"}
        )
    session = PanelSession(hass, entry)
    command, data = panel_upload(binary.read_bytes(), True)
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        script = shlex.split(command)[2]
        for old, new in (
            # The desktop run has no station RAM mounts. Only accept that specific failure.
            (
                './panel --listen-guarded "$socket_dir" || request=$?',
                './panel --listen-guarded "$socket_dir" || test "$?" = 9'
                + ("; request=14" if direct else ""),
            ),
            ("/run/bticino-c3x2-favourite", tmp),
            ("/var/volatile", tmp),
            ("/home/bticino/cfg/extra/0/gui_settings.json", tmp + "/settings"),
            ("/run/bticino-c3x2-panel", tmp + "/socket"),
            ("stat -f -c %T /run", "stat -f -c %T " + tmp),
            ("/run/user/0", shlex.quote(os.environ["XDG_RUNTIME_DIR"])),
            ("wayland-0", shlex.quote(os.environ["WAYLAND_DISPLAY"])),
            ("/sys/class/backlight/backlight", tmp),
            ("/sys/devices/system/cpu/cpufreq/policy0/scaling_governor", tmp + "/cpu"),
            ("/sys/devices/platform/dmc/devfreq/dmc/governor", tmp + "/memory"),
            ("/sys/class/drm/card0-LVDS-1/dpms", tmp + "/dpms"),
            ("timeout 2 weston-dpms -p on >&2", 'echo On > "$output"'),
            ("timeout 2 weston-dpms -p off >&2", 'echo Off > "$output"'),
            ("./panel --", shlex.join(runner) + " ./panel --"),
        ):
            script = script.replace(old, new)
        # Emulate display handover without contacting any station services.
        script = script.replace(
            panel_power._COMMANDS,
            """
idle() { return 0; }
display_request() {
    if [ "$1" = 0 ]; then
        flock -n "$back/active" true || exit 1
        case "$0" in ./return-display|./release-display) ;; *) exit 1 ;; esac
        echo release >> "$back/handovers"; echo Off > "$output"; echo 1 > "$back/bl_power"; echo 0 > "$back/brightness"
    else
        if flock -n "$back/active" true; then exit 1; fi
        echo On > "$output"; echo 0 > "$back/bl_power"; echo 4 > "$back/brightness"
    fi
}
""",
        ).replace("export requested_percent", "export requested_percent output back d")
        assert "mosquitto_rr" not in script
        marker = Path(tmp, "active")
        marker.touch()
        Path(tmp, "settings").write_text(
            '{"display":{"brightness":78.5}}'
            if manual
            else '{"display":{"brightness":48}}'
        )
        Path(tmp, "bl_power").write_text("1\n" if manual else "0\n")
        Path(tmp, "dpms").write_text("Off\n" if manual else "On\n")
        Path(tmp, "max_brightness").write_text("10\n")
        Path(tmp, "actual_brightness").write_text("7\n" if manual else "4\n")
        Path(tmp, "brightness").write_text("0\n" if manual else "4\n")
        proc = await asyncio.create_subprocess_exec(
            "sh",
            "-c",
            script,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            proc.stdin.write(data)
            await proc.stdin.drain()
            path = Path(tmp, "socket/open.sock")
            while not path.is_socket():
                if proc.returncode is not None:
                    raise RuntimeError("Listener failed")
                await asyncio.sleep(0.02)
            assert not held(marker)
            if manual:
                proc.stdin.write(b"o")
            else:
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
                    sender.sendto(b"al" if direct else b"sh", str(path))
            handover = bool(os.getenv("C3X2_CAMERA_CHECK")) and not manual
            dark = manual
            with patch.object(session, "_needs_handover", return_value=handover):
                assert await session._wait_for_open(proc)
            async with asyncio.timeout(5):
                while (
                    Path(tmp, "brightness").read_text().strip()
                    != ("0" if dark else "4")
                    or Path(tmp, "dpms").read_text().strip() != "On"
                ):
                    assert proc.returncode is None
                    await asyncio.sleep(0.02)
            # Delay the first HA snapshot beyond several compositor frames.
            await asyncio.sleep(0.2)
            assert Path(tmp, "brightness").read_text().strip() == ("0" if dark else "4")
            assert Path(tmp, "bl_power").read_text().strip() == ("1" if dark else "0")
            started = asyncio.get_running_loop().create_future()

            async def statistics(hass, keys, end):
                return {
                    k: [
                        {
                            "start": end.timestamp() - (25 - j) * 3600,
                            "sum": j * 0.6 + (j % 4) * 0.08,
                            "mean": (12 + j % 5)
                            if k == "sensor.outside"
                            else 270 + (j * 317) % 560,
                        }
                        for j in range(25)
                        if j != 10
                    ]
                    for k in keys
                    if k in {"sensor.meter", "sensor.load", "sensor.outside"}
                }

            with (
                patch(
                    "custom_components.bticino_c3x2.panel_energy.sources",
                    AsyncMock(
                        return_value=[
                            {"type": role, "stat_rate": "sensor." + sensor}
                            for role, sensor in zip(
                                ("solar", "grid", "battery", "home"),
                                ("sun", "grid", "battery", "load"),
                                strict=True,
                            )
                        ]
                    ),
                ),
                patch("custom_components.bticino_c3x2.panel_history.fetch", statistics),
                patch(
                    "custom_components.bticino_c3x2.panel_session.async_track_state_change_event",
                    Mock(),
                ) as subscriptions,
            ):
                if direct:
                    async with asyncio.TaskGroup() as group:
                        group.create_task(session.exchange(proc, started))
                        assert await asyncio.wait_for(started, 10)
                        assert alarm in subscriptions.call_args.args[1]
                        call.assert_not_awaited()
                        await preview("alarm-action")
                        await tap(230, 242)
                        call.assert_awaited_once_with(
                            "script",
                            "turn_on",
                            {"entity_id": "script.leaving"},
                            blocking=True,
                        )
                        await tap(48, 38)
                        assert "sensor.sample_0" in subscriptions.call_args.args[1]
                        await tap(48, 38)
                    assert await proc.wait() == 0 and session.last_exit == "back"
                    return
                if os.getenv("C3X2_IDLE_CHECK"):
                    async with asyncio.TaskGroup() as group:
                        group.create_task(session.exchange(proc, started))
                        assert await asyncio.wait_for(started, 10)
                        if manual:
                            await asyncio.sleep(62)
                            assert held(marker) and proc.returncode is None
                            await tap(50, 40)
                        else:
                            await asyncio.sleep(10)
                            assert held(marker)
                            await asyncio.wait_for(proc.wait(), 10)
                    assert session.last_exit == ("back" if manual else "idle_timeout")
                    assert not held(marker)
                    return
                if os.getenv("C3X2_CAMERA_CHECK"):
                    await camera_check(
                        session, proc, started, subscriptions, Path(tmp), manual
                    )
                    assert await proc.wait() == 0 and session.last_exit == "back"
                    assert not held(marker)
                    assert Path(tmp, "handovers").read_text().splitlines() == [
                        "release"
                    ] * (1 if manual else 2)
                    # Every close leaves the display in standby.
                    assert Path(tmp, "brightness").read_text().strip() == "0"
                    assert Path(tmp, "bl_power").read_text().strip() == "1"
                    return
                if os.getenv("C3X2_VISITOR_CHECK"):
                    from custom_components.bticino_c3x2.capture_files import (
                        describe_clip,
                        output_path,
                    )

                    hass.config.media_dirs = {"local": tmp}
                    path = output_path(hass)
                    path.parent.mkdir()
                    path.write_bytes(b"synthetic")
                    visits[0]["clip"] = describe_clip(hass, path)
                    played = []

                    async def play(view, index):
                        played.append(index)
                        if len(played) == 1:
                            await asyncio.Event().wait()
                        await view.send(f"CLIP_END {index} 1\n".encode())

                    with patch.object(panel_camera.CameraView, "_play", play):
                        async with asyncio.TaskGroup() as group:
                            group.create_task(session.exchange(proc, started))
                            assert await asyncio.wait_for(started, 10)
                            for _ in range(len(session.tabs) - 6):
                                await tap(972, 554)
                            await tap(840, 554)
                            await swipe(665, 38, 250)
                            await preview("visitors")
                            assert coordinator.snapshots.read.await_count == 5, (
                                session.tabs,
                                coordinator.snapshots.read.await_args_list,
                                session.last_exit,
                            )
                            await tap(262, 176)
                            assert played == [200], played
                            await tap(592, 39)
                            assert coordinator.snapshots.read.await_args.args == ("0",)
                            await preview("visitor")
                            await tap(512, 300)
                            assert played == [200, 200], played
                            assert coordinator.snapshots.read.await_args.args == ("0",)
                            await swipe(780, 300, 240)
                            assert coordinator.snapshots.read.await_args.args == ("1",)
                            await swipe(240, 300, 780)
                            assert coordinator.snapshots.read.await_args.args == ("0",)
                            await tap(48, 38)
                            read = coordinator.snapshots.read
                            before = read.await_count
                            await swipe(450, 465, 450, 105)
                            await asyncio.sleep(0.35)
                            assert [
                                c.args[0] for c in read.await_args_list[before:]
                            ] == ["6", "7"]
                            await swipe(450, 465, 450, 105)
                            assert read.await_args.args == ("8",)
                            await tap(246, 175)
                            assert read.await_args.args == ("4",)
                            await swipe(240, 300, 780)
                            assert read.await_args.args == ("3",)
                            await tap(976, 300)
                            assert read.await_args.args == ("4",)
                            await tap(48, 38)
                            before = read.await_count
                            await swipe(450, 465, 450, 105)
                            assert read.await_count == before + 1
                            assert read.await_args.args == ("8",)
                            before = read.await_count
                            await swipe(450, 465, 450, 105)
                            assert read.await_count == before
                            await swipe(450, 105, 450, 465)
                            await asyncio.sleep(0.35)
                            assert read.await_args.args == ("3",)
                            await swipe(450, 105, 450, 465)
                            assert read.await_args.args == ("1",)
                            before = read.await_count
                            await swipe(690, 38, 220)
                            assert read.await_count == before
                            await swipe(130, 38, 495)
                            assert read.await_count == before + 5
                            assert read.await_args.args == ("5",)
                            await swipe(130, 38, 495)
                            assert "sensor.grid" in subscriptions.call_args.args[1]
                            before = read.await_count
                            await tap(48, 38)
                            assert read.await_count == before
                            assert "sensor.sample_0" in subscriptions.call_args.args[1]
                            await tap(48, 38)
                        assert await proc.wait() == 0 and session.last_exit == "back"
                    return
                await run_controls(
                    session, proc, started, Path(tmp), manual, subscriptions
                )
            assert await proc.wait() == 0
            assert session.last_exit == "back"
            arm = call.await_args_list[-1].args
            assert arm[:2] == ("alarmo", "arm")
            assert arm[2]["mode"] == "home" and arm[2]["code"] == "12"
            assert arm[2]["skip_delay"] and not arm[2]["force"]
            assert [c.args for c in call.await_args_list[:-1]] == [
                ("light", "turn_off", {"entity_id": "light.table"}),
                # The wheel follows the finger from where it touches down.
                (
                    "light",
                    "turn_on",
                    {"entity_id": "light.table", "hs_color": [0, 0]},
                ),
                (
                    "light",
                    "turn_on",
                    {"entity_id": "light.table", "hs_color": [0, 50]},
                ),
                (
                    "light",
                    "turn_on",
                    {"entity_id": "light.table", "color_temp_kelvin": 6500},
                ),
                (
                    "light",
                    "turn_on",
                    {"entity_id": "light.table", "rgb_color": [255, 66, 66]},
                ),
                (
                    "light",
                    "turn_on",
                    {"entity_id": "light.table", "rgb_color": [170, 101, 255]},
                ),
                (
                    "light",
                    "turn_on",
                    {"entity_id": "light.table", "brightness_pct": 77},
                ),
                ("cover", "stop_cover", {"entity_id": "cover.office"}),
                (
                    "cover",
                    "set_cover_position",
                    {"entity_id": "cover.office", "position": 75},
                ),
                ("cover", "open_cover_tilt", {"entity_id": "cover.office"}),
                (
                    "climate",
                    "set_hvac_mode",
                    {"entity_id": "climate.office", "hvac_mode": "off"},
                ),
                (
                    "climate",
                    "set_temperature",
                    {"entity_id": "climate.office", "temperature": 22.5},
                ),
                (
                    "water_heater",
                    "set_temperature",
                    {"entity_id": "water_heater.tank", "temperature": 53},
                ),
                (
                    "media_player",
                    "media_seek",
                    {"entity_id": "media_player.radio", "seek_position": 120},
                ),
                (
                    "media_player",
                    "volume_mute",
                    {"entity_id": "media_player.radio", "is_volume_muted": True},
                ),
                (
                    "media_player",
                    "media_next_track",
                    {"entity_id": "media_player.radio"},
                ),
                ("media_player", "media_pause", {"entity_id": "media_player.radio"}),
                (
                    "fan",
                    "set_percentage",
                    {"entity_id": "fan.office", "percentage": 50},
                ),
                (
                    "light",
                    "turn_on",
                    {"entity_id": "light.table", "brightness_pct": 50},
                ),
                ("cover", "stop_cover", {"entity_id": "cover.office"}),
                (
                    "climate",
                    "set_temperature",
                    {"entity_id": "climate.office", "temperature": 22.5},
                ),
            ], call.await_args_list
            assert not held(marker)
            marker.unlink()
            assert Path(tmp, "dpms").read_text().strip() == "Off"
            assert Path(tmp, "brightness").read_text().strip() == "0"
            assert Path(tmp, "bl_power").read_text().strip() == "1"
            # Both entry points request standby exactly once on exit.
            assert Path(tmp, "handovers").read_text().splitlines() == ["release"]
            assert sorted(x.name for x in Path(tmp).iterdir()) == [
                "actual_brightness",
                "bl_power",
                "brightness",
                "dpms",
                "handovers",
                "max_brightness",
                "settings",
            ]
        finally:
            proc.stdin.close()
            await asyncio.wait_for(proc.wait(), 10)


def sample_scene(index):
    sample = io.BytesIO()
    from PIL import ImageDraw

    sky, hills, ground = [
        ("#98cde7", "#508b82", "#256357"),
        ("#ffce94", "#ab7562", "#714552"),
        ("#869fce", "#5464a4", "#2a426b"),
        ("#e6a89e", "#8c617b", "#434360"),
    ][index]
    scene = Image.new("RGB", (640, 360), sky)
    draw = ImageDraw.Draw(scene)
    x = (225, 390, 275, 410)[index]
    draw.ellipse((x - 34, 72, x + 34, 140), fill="#fff3cd")
    draw.polygon(
        [(0, 204), (160, 98), (420, 246), (640, 112), (640, 360), (0, 360)], hills
    )
    draw.polygon(
        [(0, 154), (225, 255), (470, 170), (640, 238), (640, 360), (0, 360)], ground
    )
    for x in (100, 145, 172, 440, 478, 560):
        y = 212 + (x * (index + 2)) % 55
        draw.polygon([(x - 32, y), (x, y - 110), (x + 32, y)], ground)
    scene.save(sample, "PNG")
    return sample.getvalue()


async def camera_check(session, proc, started, subscriptions, root, manual):
    keys = session.entry.options[OPTION]["cameras"]

    async def image(hass, key, **kwargs):
        return SimpleNamespace(content=sample_scene(keys.index(key)))

    with (
        patch.object(session, "_needs_handover", return_value=not manual),
        patch.object(
            panel_camera.CameraView,
            "platform",
            return_value="unifiprotect" if manual else "generic",
        ),
        patch.object(
            panel_camera.camera,
            "get_camera_from_entity_id",
            return_value=SimpleNamespace(),
        ),
        patch.object(
            panel_camera.camera, "async_get_stream_source", AsyncMock(return_value=None)
        ) as source,
        patch.object(
            panel_camera.camera, "async_get_image", side_effect=image
        ) as fetch,
    ):
        async with asyncio.TaskGroup() as group:
            group.create_task(session.exchange(proc, started))
            assert await asyncio.wait_for(started, 10)
            assert (root / "bl_power").read_text().strip() == "0"
            assert (root / "brightness").read_text().strip() == ("7" if manual else "4")
            await asyncio.sleep(0.8)
            assert "light.table" in subscriptions.call_args.args[1]
            await tap(750, 550)
            await asyncio.sleep(0.5)
            assert fetch.await_count == len(keys)
            assert not (root / "handovers").exists()
            source.assert_not_awaited()
            await preview("cameras")
            await tap(230, 193)
            async with asyncio.timeout(6):
                while set(subscriptions.call_args.args[1]) != {
                    keys[0],
                    "weather.home",
                } or (
                    not source.await_count if manual else fetch.await_count <= len(keys)
                ):
                    await asyncio.sleep(0.05)
            await asyncio.sleep(0.5)
            if not manual:
                assert (root / "handovers").read_text().splitlines() == ["release"]
            assert set(subscriptions.call_args.args[1]) == {keys[0], "weather.home"}
            if manual:
                source.assert_awaited_once_with(session.hass, keys[0])
                assert fetch.await_count == len(keys)
            await preview("camera-full")
            if len(keys) > 1:
                if manual:
                    await swipe(500, 300, 465)
                    await swipe(500, 180, 400, 440)
                    assert source.await_count == 1
                    await swipe(780, 300, 220)
                    assert source.await_count == 2
                else:
                    await tap(975, 299)
                await asyncio.sleep(0.6)
                assert set(subscriptions.call_args.args[1]) == {keys[1], "weather.home"}
                await preview("camera-next")
            if manual:
                await tap(48, 38)
            else:
                index = next(
                    i
                    for i, key in session.mapping.items()
                    if key == keys[min(1, len(keys) - 1)]
                )
                proc.stdin.write(f"CAMERA_END {index}\n".encode())
                await proc.stdin.drain()
            await asyncio.sleep(0.5)
            assert set(subscriptions.call_args.args[1]) == {*keys, "weather.home"}
            await tap(48, 38)
            assert "light.table" in subscriptions.call_args.args[1]
            await tap(48, 38)


async def run_controls(session, proc, started, root, manual, subscriptions):
    states = session.hass.states
    async with asyncio.TaskGroup() as group:
        exchange = group.create_task(session.exchange(proc, started))
        assert await asyncio.wait_for(started, 10)
        expected = "7" if manual else "4"
        assert (root / "brightness").read_text().strip() == expected
        long_run = os.environ.get("C3X2_TEST_LONG") == "1"
        # Exercise all seven graphs, including rollover, then open a changed tile.
        for tick in range(36):
            for index in range(7):
                key = f"sensor.sample_{index}"
                states[key] = State(key, str((tick + index) % 17))
            session.refresh(None)
            await asyncio.sleep(0.055)
        states["sensor.sample_1"] = State(
            "sensor.sample_1", "unavailable", {"friendly_name": "Garage"}
        )
        states["sensor.sample_2"] = State(
            "sensor.sample_2",
            "1234567.89",
            {"friendly_name": "Photovoltaik Tagesertrag", "unit_of_measurement": "kWh"},
        )
        session.refresh(None)
        await asyncio.sleep(0.35)
        before = subscriptions.call_count
        await tap(610, 182)
        assert subscriptions.call_count == before
        await preview("availability")
        states["sensor.sample_1"] = State("sensor.sample_1", "14")
        session.refresh(None)
        await asyncio.sleep(0.35)
        await tap(610, 182)
        assert subscriptions.call_count == before + 1
        assert "sensor.sample_1" in subscriptions.call_args.args[1]
        await preview("recovered")
        await tap(45, 37)
        for i in range(4):
            if long_run:
                await asyncio.sleep(17)
                assert proc.returncode is None
            await pointer(365, 180, "mousedown", "1", "sleep", "0.08", "mouseup", "1")
            states["sensor.sample_0"] = State("sensor.sample_0", str(50 + i))
            session.refresh(None)
            await pointer(45, 37, "mousedown", "1", "sleep", "0.08", "mouseup", "1")
        await pointer(205, 115, "mousedown", "1")
        states["light.table"] = State(
            "light.table",
            "on",
            {
                "friendly_name": "Table lamp",
                "brightness": 170,
                "supported_color_modes": ["color_temp", "rgb"],
                "min_color_temp_kelvin": 2000,
                "max_color_temp_kelvin": 6500,
                "color_temp_kelvin": 3000,
            },
        )
        session.refresh(None)
        await asyncio.sleep(0.3)
        await pointer(205, 115, "mouseup", "1")
        await tap(110, 174)
        await preview("lighting")
        await tap(170, 170)  # Transparent corner outside the color wheel.
        await pointer(262, 259, "mousedown", "1")
        await pointer(311, 259, "mouseup", "1")
        await tap(980, 205)
        await tap(650, 275)
        await tap(953, 117)
        await tap(650, 190)
        await tap(337, 447)
        assert held(root / "active")
        assert (root / "dpms").read_text().strip() == "On"
        await tap(48, 38)
        await tap(310, 550)
        assert "light.extra_6" in subscriptions.call_args.args[1]
        assert "light.extra_7" not in subscriptions.call_args.args[1]
        await tap(736, 38)
        assert "light.extra_7" in subscriptions.call_args.args[1]
        assert "light.table" not in subscriptions.call_args.args[1]
        await tap(592, 38)
        assert "light.table" in subscriptions.call_args.args[1]
        await pointer(710, 553, "mousedown", "1")
        await pointer(285, 557, "mouseup", "1")
        await preview("next-tabs")
        await pointer(295, 554, "mousedown", "1")
        await pointer(739, 554, "mouseup", "1")
        # Wait for the dragged tab bar to settle before selecting a tab.
        await asyncio.sleep(0.3)
        await tap(510, 550)
        await preview("shades-list")
        await tap(138, 236)
        await tap(132, 122)
        await preview("shades")
        await pointer(390, 290, "mousedown", "1")
        await pointer(390, 207, "mouseup", "1")
        await tap(650, 275)
        await tap(48, 38)
        await tap(710, 550)
        await tap(166, 115)
        await preview("climate")
        await tap(872, 192)
        await tap(48, 38)
        await tap(452, 451)
        await tap(800, 130)
        await tap(166, 115)
        await preview("water-heater")
        await tap(48, 38)
        await tap(452, 451)
        await tap(840, 550)
        await tap(110, 174)
        await preview("media")
        await tap(262, 332)
        await tap(650, 275)
        await tap(48, 38)
        await preview("tiles-de" if session.hass.config.language == "de" else "tiles")
        await tap(205, 245)
        await tap(138, 245)
        await tap(638, 245)
        await tap(138, 466)
        await tap(388, 466)
        await tap(710, 466)
        await tap(972, 554)
        await tap(840, 554)
        assert "alarm_control_panel.demo" in subscriptions.call_args.args[1]
        await tap(600, 37)
        await tap(600, 37)
        await preview("alarmo-de" if session.hass.config.language == "de" else "alarmo")
        await tap(615, 447)
        await tap(620, 179)
        await tap(600, 164)
        await tap(751, 164)
        await preview("alarmo-keypad")
        await tap(860, 455)
        session.hass.data["alarmo"]["areas"]["home"].expiration = datetime.now(
            UTC
        ) + timedelta(seconds=30)
        states["alarm_control_panel.demo"] = State(
            "alarm_control_panel.demo",
            "pending",
            {"friendly_name": "Home security", "code_format": "number"},
        )
        session.refresh(None)
        await asyncio.sleep(0.35)
        await tap(865, 180)
        await asyncio.sleep(2.1)
        await preview("alarmo-pending")
        await tap(601, 453)
        await tap(710, 554)
        await tap(588, 166)
        await preview("fan")
        await tap(48, 38)
        await tap(849, 171)
        await tap(615, 179)
        await preview("lock-confirm")
        await tap(601, 453)
        await tap(48, 38)
        await tap(972, 554)
        await tap(840, 554)
        await asyncio.sleep(0.35)
        await preview("energy")
        await tap(200, 190)
        await preview("meter")
        await tap(48, 38)
        await tap(790, 190)
        assert not exchange.done(), (session.last_exit, proc.returncode)
        await preview("power")
        await tap(680, 38)
        with patch.object(
            session.hass.services, "async_call", AsyncMock()
        ) as run_script:
            await tap(640, 185)
            run_script.assert_awaited_once_with(
                "script", "turn_on", {"entity_id": "script.report"}, blocking=True
            )
            await tap(680, 38)
            await tap(640, 185)
            assert run_script.await_count == 1
        await tap(48, 38)

        async def sample(domain, service, data, **kwargs):
            if domain == "calendar":
                return {
                    "calendar.family": {
                        "events": [
                            {
                                "start": f"2027-04-{day}T16:00:00",
                                "end": f"2027-04-{day}T17:00:00",
                                "summary": title,
                            }
                            for day, title in enumerate(
                                [
                                    "Piano lesson",
                                    "Garden club",
                                    "Meet friends",
                                    "Dinner",
                                    "Concert",
                                    "Lunch",
                                ],
                                15,
                            )
                        ]
                    }
                }
            return {
                data["entity_id"]: {
                    "forecast": [
                        {
                            "datetime": f"2027-04-{day}T12:00:00",
                            "condition": condition,
                            "temperature": day + 2,
                            "templow": day - 6,
                            "precipitation_probability": 70
                            if condition == "rainy"
                            else None,
                        }
                        for day, condition in enumerate(
                            ["sunny", "rainy", "cloudy", "sunny"] * 2, 15
                        )
                    ]
                }
            }

        with patch.object(
            session.hass.services, "async_call", AsyncMock(side_effect=sample)
        ) as read:
            await tap(972, 554)
            await tap(840, 554)
            await preview("today")
            prior = set(subscriptions.call_args.args[1])
            await tap(825, 38)
            await asyncio.sleep(0.35)
            assert set(subscriptions.call_args.args[1]) == {session.weather}
            await preview("header")
            await tap(49, 38)
            assert set(subscriptions.call_args.args[1]) == prior
            assert read.await_count == (0 if manual else 1)
            read.reset_mock()
            pages = []
            turn = Agenda.turn

            def record_page(feed, page):
                turn(feed, page)
                pages.append(feed.page)

            for x, name in ((202, "agenda"), (780, "forecast")):
                await tap(x, 153)
                await preview(name)
                pages.clear()
                with patch.object(Agenda, "turn", record_page):
                    await swipe(800, 230, 250)
                    await swipe(250, 230, 800)
                    assert pages == [1, 0], (name, pages)
                pages.clear()
                if name == "agenda":
                    with patch.object(Agenda, "turn", record_page):
                        await tap(550, 115)
                        await preview("agenda-next")
                        await tap(411, 115)
                        assert pages == [1, 0], pages
                    await tap(675, 35)
                    await preview("add-event")
                    await tap(650, 275)
                    await preview("entry-calendar")
                    await tap(892, 526)
                    await preview("entry-title")
                    await tap(105, 525)
                    await tap(48, 38)
                    assert "calendar.family" in subscriptions.call_args.args[1]
                else:
                    for tx in (785, 912, 650):
                        await tap(tx, 115)
                    assert [c.args[2]["type"] for c in read.await_args_list[1:]] == [
                        "daily",
                        "hourly",
                        "twice_daily",
                    ]
                await tap(48, 38)
            assert [c.args[1] for c in read.await_args_list] == [
                "get_events",
                "get_forecasts",
                "get_forecasts",
                "get_forecasts",
            ]

        async def open_each(keys):
            columns = 4 if len(keys) > 6 else 3 if len(keys) > 4 else 2
            for index, key in enumerate(keys):
                await tap(
                    90 + index % columns * (1000 // columns),
                    172 + index // columns * 219,
                )
                assert key in subscriptions.call_args.args[1]
                assert len(subscriptions.call_args.args[1]) == 2
                if key == "input_number.sample":
                    with patch.object(
                        session.hass.services, "async_call", AsyncMock()
                    ) as set_value:
                        await tap(650, 275)
                        await preview("entry-number")
                        await tap(930, 110)
                        await tap(75, 204)
                        set_value.assert_not_awaited()
                        await tap(890, 530)
                        set_value.assert_awaited_once()
                        assert set_value.await_args.args[2] == {
                            "entity_id": key,
                            "value": 1,
                        }
                if key == "input_select.sample":
                    with patch.object(
                        session.hass.services, "async_call", AsyncMock()
                    ) as choose:
                        await swipe(620, 190, 930)
                        await swipe(620, 190, 640, 310)
                        await swipe(930, 190, 620)
                        choose.assert_not_awaited()
                        await tap(650, 190)
                        choose.assert_awaited_once()
                        assert choose.await_args.args[2]["option"] == "Mode 8"
                await tap(48, 38)

        for x, key in ((190, "timer.tea"), (710, "vacuum.house")):
            await tap(x, 395)
            assert key in subscriptions.call_args.args[1]
            assert len(subscriptions.call_args.args[1]) == 2
            if key == "timer.tea":
                await tap(868, 190)
                await preview("entry-timer")
                await tap(105, 525)
            await tap(48, 38)
        for room in (2, 3):
            await tap(972, 554)
            await tap(840, 554)
            await preview(f"room-{room}")
            await open_each(session.entry.options[ROOMS][room]["entities"])
            if room == 3:
                await tap(875, 390)
                await tap(630, 188)
                await preview("entry-text")
                await tap(930, 110)
                await tap(950 if manual else 72, 355 if manual else 200)
                await preview("keyboard")
                with patch.object(
                    session.hass.services, "async_call", AsyncMock()
                ) as entered:
                    await tap(892, 526)
                    entered.assert_awaited_once_with(
                        "input_text",
                        "set_value",
                        {
                            "entity_id": "input_text.sample",
                            "value": "ä" if manual else "1",
                        },
                        blocking=True,
                    )
                await tap(48, 38)
                await tap(364, 390)
                await preview("humidity")
                await tap(48, 38)
        await tap(972, 554)
        await tap(840, 554)
        await preview("flow")
        await tap(972, 554)
        await tap(840, 554)
        await preview("visitors")
        photos = session.coordinator.snapshots.read
        assert photos.await_count == 3, photos.await_count
        await tap(246, 175)
        await preview("visitor")
        assert photos.await_args.args == ("0",)
        await tap(976, 300)
        await asyncio.sleep(0.2)
        assert photos.await_args.args == ("1",)
        await tap(48, 38)
        await tap(220, 554)
        session.started = started
        await session.notify("Garden window open", False)
        await preview("notice")
        for _ in session.tabs:
            if "sensor.sample_0" in subscriptions.call_args.args[1]:
                break
            await tap(50, 40)
        assert "sensor.sample_0" in subscriptions.call_args.args[1]
        await tap(50, 40)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("runner", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if os.environ.get("C3X2_TEST_COMPOSITOR") != "1":
        parser.error("Use a dedicated nested compositor with C3X2_TEST_COMPOSITOR=1")
    for manual in (False, True):
        if manual and (out := os.getenv("C3X2_TEST_PREVIEW")):
            directory = Path(out) / "de"
            directory.mkdir(exist_ok=True)
            os.environ["C3X2_TEST_PREVIEW"] = str(directory)
        async with asyncio.timeout(
            210 if os.environ.get("C3X2_TEST_LONG") == "1" else 120
        ):
            await exercise(args.binary, args.runner, manual)
        print("PASS", "HA" if manual else "socket", "updates, actions, Back, cleanup")


if __name__ == "__main__":
    asyncio.run(main())
