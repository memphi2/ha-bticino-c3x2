"""The station's RAM installer against a fake root: no device, mount or firewall."""

import json
import os
import shutil
import subprocess

import pytest
from ram_station import (
    AM,
    AV,
    BUSY,
    CONNMAN,
    REFUSED_TABLES,
    REPO,
    SCRIPTS,
    SOUND,
    WIFI,
    Station,
    release,
    table,
)
from test_native_agent import AGENT, Broker, free_port, host_binary

HA = "192.0.2.10"
VERSION = (AGENT / "VERSION").read_text().strip()
BUNDLE = REPO / "custom_components/bticino_c3x2/device_agent"
RESTART = "restart bt_answering_machine,bt_av_media"


@pytest.fixture
def station(tmp_path):
    if not shutil.which("flock") or not shutil.which("setsid"):
        pytest.skip("flock and setsid are required")
    broker = Broker()
    fake = Station(tmp_path)
    fake.port = free_port()
    fake.broker = broker
    fake.program = host_binary().read_bytes()
    try:
        yield fake
    finally:
        fake.close()
        broker.close()


def placed(station, patches=None, extra=None):
    bundle = release(
        VERSION, station.program, patches or table(station.root), extra=extra
    )
    result = station.place(bundle, station.settings(station.port, station.broker.port))
    assert result.returncode == 0, result.stderr
    return bundle


def error(result):
    return json.loads(result.stderr.strip().splitlines()[-1])


def health(station):
    out = (
        subprocess.run(
            [
                str(station.dir / "c3x2-agent"),
                "--probe",
                str(station.dir / "config.json"),
                "health",
            ],
            capture_output=True,
            check=False,
        )
        if (station.dir / "c3x2-agent").exists()
        else None
    )
    return json.loads(out.stdout) if out and out.returncode == 0 else None


def test_agent_alone_runs_from_ram_without_touching_the_firmware(station):
    placed(station)
    result = station.run("activate", HA, "wlan0", station.port)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["result"] == "active" and report["version"] == VERSION
    assert report["agent"] == "running"
    assert report["patches"] == {
        "door-sound": "off",
        "wlan-keepalive": "off",
        "original-am": "off",
        "free-channel": "off",
    }
    assert health(station) == {"agent": "c3x2", "version": VERSION, "broker": True}
    assert station.mounts() == [] and not station.lines("restart")
    assert station.rules() == [
        f"INPUT -i wlan0 -s {HA}/32 -p tcp --dport {station.port} -j ACCEPT",
        f"INPUT -i wlan0 -s {HA}/32 -p udp -j ACCEPT",
    ]
    assert (station.dir / "config.json").stat().st_mode & 0o777 == 0o600
    assert not list(station.dir.glob("armed.*"))
    assert station.only_ram_written()
    # The same request again changes nothing and keeps the running agent.
    pid = (station.dir / "agent.pid").read_text()
    station.log.write_text("")
    again = station.run("activate", HA, "wlan0", station.port)
    assert again.returncode == 0, again.stderr
    assert (station.dir / "agent.pid").read_text() == pid
    assert station.lines() == ["watchdog"]
    # Taking it down leaves an original station and no directory, and the
    # Wi-Fi power save the agent kept off is the driver's own again.
    (station.dir / "wifi-power-save-off").touch()
    assert station.run("deactivate").returncode == 0
    assert station.lines("iw") == ["iw dev wlan0 set power_save on"]
    assert not station.dir.exists() and station.rules() == []
    assert health(station) is None and not station.lines("restart")
    assert not station.lines("reboot") and station.only_ram_written()


def test_call_services_are_covered_restarted_by_flag_and_restored(station):
    placed(station)
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["original-am"] == "active"
    assert station.mounts() == [f"/{AM}", f"/{AV}"]
    for name in ("bt_answering_machine", "bt_av_media"):
        stock = station.dir / "stock" / name
        assert station.running(name) == str(stock).removeprefix(str(station.root))
        # The covered file is still underneath the mount, and the copy equals it.
        assert stock.read_bytes() == (station.root / "covered" / name).read_bytes()
    assert (station.root / AM).read_bytes() == (SCRIPTS / "wrapper-am").read_bytes()
    assert (station.root / AV).read_bytes() == (SCRIPTS / "wrapper-av").read_bytes()
    # One restart, by the restart flag; the new controller was told the GUI is up.
    assert station.lines("restart") == [RESTART]
    assert len(station.lines("mosquitto_rr")) == 1
    assert "*8*88*10##" in station.lines("mosquitto_rr")[0]
    assert not station.lines("reboot") and station.only_ram_written()

    # Already active: no second restart, no remount.
    station.log.write_text("")
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 0, result.stderr
    assert station.lines() == ["watchdog"]
    status = json.loads(result.stdout)
    assert status["patches"] == {
        "door-sound": "off",
        "original-am": "active",
        "wlan-keepalive": "off",
        "free-channel": "off",
    }
    assert status["agent"] == "running"

    # No longer wanted: uncovered and restarted once more, the agent stays.
    result = station.run("activate", HA, "wlan0", station.port)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["original-am"] == "off"
    assert station.mounts() == [] and station.lines("restart") == [RESTART]
    # Nothing starts the RAM copies any more: they leave the RAM.
    assert not (station.dir / "stock").exists()
    assert station.running("bt_answering_machine") == f"/{AM}"
    assert station.running("bt_av_media") == f"/{AV}"
    assert health(station)["version"] == VERSION

    # Covered again, then removed as a whole.
    assert (
        station.run("activate", HA, "wlan0", station.port, "original-am").returncode
        == 0
    )
    assert (
        station.running("bt_answering_machine")
        == "/var/volatile/c3x2-agent/stock/bt_answering_machine"
    )
    station.log.write_text("")
    result = station.run("deactivate")
    assert result.returncode == 0, result.stderr
    assert station.lines("restart") == [RESTART] and not station.lines("reboot")
    assert station.mounts() == [] and station.rules() == []
    assert station.running("bt_answering_machine") == f"/{AM}"
    assert not station.dir.exists() and station.only_ram_written()


def test_init_scripts_are_covered_without_any_restart(station):
    placed(station)
    result = station.run("activate", HA, "wlan0", station.port, "wlan-keepalive")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["wlan-keepalive"] == "active"
    assert station.mounts() == [f"/{CONNMAN}", f"/{WIFI}"]
    for path in (WIFI, CONNMAN):
        assert "wlan_works() {" in (station.root / path).read_text()
    assert os.stat(station.root / WIFI).st_mode & 0o777 == 0o755
    assert not station.lines("restart") and not station.flag.exists()
    assert station.only_ram_written()
    assert station.run("deactivate").returncode == 0
    assert station.mounts() == [] and not station.lines("restart")
    assert not station.dir.exists()


def test_the_entrance_sound_follows_its_numbers_without_any_restart(station):
    placed(station)
    original = (station.root / SOUND).read_text()

    def activate(*patches):
        station.log.write_text("")
        result = station.run("activate", HA, "wlan0", station.port, *patches)
        assert result.returncode == 0, result.stderr
        assert not station.lines("restart") and not station.lines("reboot")
        return json.loads(result.stdout)["patches"]["door-sound"]

    assert activate("door-sound=1,24,12,0") == "active"
    agent = (station.dir / "agent.pid").read_text()
    assert station.mounts() == [f"/{SOUND}"]
    lines = (station.root / SOUND).read_text().splitlines()
    assert lines[:5] == [
        "map map set pre_gain 2.00",
        "map map set post_gain 12.00",
        "",
        "map agc set enable 0",
        "map geq set enable 1",
    ]
    assert [line.split()[-1] for line in lines[5:14]] == (
        ["-20.00"] * 5 + ["-12.00", "-6.00", "0.00", "0.00"]
    )
    assert {line.split()[-1] for line in lines[26:-1]} == {"24.00"}
    assert lines[-1] == "map agc set ref -15.00"
    # The same numbers again: nothing is mounted anew.
    assert activate("door-sound=1,24,12,0") == "active"
    assert station.lines() == ["watchdog"]
    # Natural changes only the two bands above the strongest hum.
    assert activate("door-sound=2,24,12,0") == "active"
    natural = (station.root / SOUND).read_text().splitlines()
    assert (
        natural
        == lines[:10]
        + [
            "map geq set gain 5 -6.00",
            "map geq set gain 6 -3.00",
        ]
        + lines[12:]
    )
    assert activate("door-sound=0,24,12,0,1,1") == "active"
    voice = (station.root / SOUND).read_text().splitlines()
    assert voice[4] == "map geq set enable 1"
    assert [line.split()[-1] for line in voice[5:26]] == (
        ["0.00"] * 12 + ["1.00"] * 3 + ["2.00"] * 3 + ["0.00"] * 3
    )
    assert [line.split()[-1] for line in voice[26:-1]] == (
        ["24.00"] * 8 + ["18.00"] * 9 + ["24.00"] * 4
    )
    # Other numbers replace the overlay, made from the covered file again.
    assert activate("door-sound=0,18,0,1") == "active"
    assert len(station.lines("umount")) == len(station.lines("mount")) == 1
    text = (station.root / SOUND).read_text()
    assert "post_gain 0.00" in text and "geq set enable 0" in text
    assert "agc set enable 1" in text and "agc set ref -18.00" in text
    assert text.count(" -2.00") == 21 and text.count(" 18.00") == 21
    assert (station.dir / "agent.pid").read_text() == agent
    # The overlay it replaced is not kept.
    assert not list((station.dir / "generated").glob(".*"))
    # No longer wanted: the station's own file shows again.
    assert activate() == "off"
    assert (station.root / SOUND).read_text() == original
    assert station.mounts() == [] and station.only_ram_written()


@pytest.mark.parametrize(
    "patch",
    [
        "door-sound",
        "door-sound=",
        "door-sound=1,24,12,0;reboot",
        "door-sound=1,2000,12,0",
        "wlan-keepalive=1",
    ],
)
def test_numbers_that_do_not_fit_the_patch_are_refused(station, patch):
    placed(station)
    result = station.run("activate", HA, "wlan0", station.port, patch)
    assert result.returncode == 1 and error(result)["error"] == "invalid_values"
    assert station.mounts() == [] and station.rules() == []


@pytest.mark.parametrize(
    "values",
    ["1,25,12,0", "3,24,12,0", "2,24,12,0,1", "2,24,12,0,1,2", "2,24,12,0,2,1"],
)
def test_numbers_out_of_range_leave_the_station_sound_as_it_is(station, values):
    placed(station)
    result = station.run("activate", HA, "wlan0", station.port, f"door-sound={values}")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["door-sound"] == (
        "skipped:replacement_mismatch"
    )
    assert station.mounts() == []


@pytest.mark.parametrize("changed", [AM, AV])
def test_a_different_original_is_never_covered(station, changed):
    patches = table(station.root)
    (station.root / changed).write_bytes(b"another firmware\n")
    station.flash = station.firmware_files()
    placed(station, patches)
    result = station.run(
        "activate", HA, "wlan0", station.port, "original-am", "wlan-keepalive"
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)["patches"]
    assert report == {
        "door-sound": "off",
        "original-am": "skipped:original_mismatch",
        "wlan-keepalive": "active",
        "free-channel": "off",
    }
    assert station.mounts() == [f"/{CONNMAN}", f"/{WIFI}"]
    assert not station.lines("restart") and health(station)["broker"] is True


def test_a_replacement_with_another_checksum_is_not_mounted(station):
    patches = table(station.root).replace(b"next-start off", b"next-start on")
    lines = patches.decode().splitlines()
    index = next(i for i, line in enumerate(lines) if "/connman " in line)
    fields = lines[index].split()
    fields[5] = "0" * 64
    lines[index] = " ".join(fields)
    placed(station, ("\n".join(lines) + "\n").encode())
    result = station.run("activate", HA, "wlan0", station.port, "wlan-keepalive")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["wlan-keepalive"] == (
        "skipped:replacement_mismatch"
    )
    assert station.mounts() == []


def test_a_mount_of_somebody_else_is_left_alone(station):
    placed(station)
    with (station.root / "proc/mounts").open("a") as mounts:
        mounts.write(f"tmpfs {station.root}/{AM} tmpfs rw 0 0\n")
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 0, result.stderr
    assert (
        json.loads(result.stdout)["patches"]["original-am"] == "skipped:foreign_mount"
    )
    assert not station.lines("mount") and not station.lines("restart")
    assert station.run("deactivate").returncode == 0
    assert not station.lines("umount") and station.mounts() == [f"/{AM}"]


@pytest.mark.parametrize("state", ["call", "sound", "flag"])
def test_a_station_in_a_call_is_left_alone(station, state):
    placed(station)
    if state == "flag":
        station.flag.write_text("example-service\n")
    elif state == "sound":
        # Idle on the bus, but a sound path is open.
        (station.root / "proc/asound/scs/pcm0p/sub0/status").write_text(
            "state: RUNNING\n"
        )
    else:
        (station.root / "call-state").write_text(BUSY)
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 75
    assert error(result) == {
        "error": "station_busy",
        "step": "idle",
        "rollback": "station_unchanged",
    }
    assert station.mounts() == [] and station.rules() == []
    assert not station.lines() and health(station) is None
    assert station.running("bt_answering_machine") == f"/{AM}"
    # Without a restart to ask for, the agent may start during a call.
    if state != "flag":
        assert station.run("activate", HA, "wlan0", station.port).returncode == 0


def test_a_covered_station_in_a_call_is_not_taken_down(station):
    bundle = placed(station)
    assert (
        station.run("activate", HA, "wlan0", station.port, "original-am").returncode
        == 0
    )
    (station.root / "call-state").write_text(BUSY)
    station.log.write_text("")
    for attempt in (
        station.run("deactivate"),
        station.run("activate", HA, "wlan0", station.port),
        station.place(bundle, station.settings(station.port, station.broker.port)),
    ):
        assert attempt.returncode == 75 and error(attempt)["error"] == "station_busy"
    assert not station.lines() and station.mounts() == [f"/{AM}", f"/{AV}"]
    assert health(station)["version"] == VERSION


def test_an_unreadable_call_state_refuses_a_restart(station):
    placed(station)
    # The answering machine does not answer *#8**35##.
    (station.root / "call-state").unlink()
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 1 and error(result)["error"] == "state_unknown"
    assert station.mounts() == [] and not station.lines()


def test_missing_adapters_roll_back_to_the_original_services(station):
    placed(station)
    (station.root / "adapter-fails").write_text("")
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 1
    assert error(result) == {
        "error": "adapters_not_ready",
        "step": "ready",
        "rollback": "stock_ready",
    }
    assert station.mounts() == [] and station.rules() == []
    assert station.lines("restart") == [RESTART, RESTART]
    assert station.running("bt_answering_machine") == f"/{AM}"
    assert station.running("bt_av_media") == f"/{AV}"
    assert health(station) is None and not list(station.dir.glob("armed.*"))
    # The watchdog of that run finds it settled.
    (station.root / "fire-watchdog").write_text("")
    assert not station.wait(lambda: station.lines("reboot"), 1)
    assert station.only_ram_written()


def test_a_failed_second_mount_takes_the_first_one_back(station):
    placed(station)
    (station.root / "fail-mount").write_text("bt_av_media\n")
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 1
    assert (
        error(result)["step"] == "mount" and error(result)["rollback"] == "stock_ready"
    )
    assert station.mounts() == [] and station.rules() == []
    assert station.running("bt_answering_machine") == f"/{AM}"
    assert not (station.dir / "applied").read_text()


def test_an_agent_that_does_not_serve_rolls_everything_back(station):
    placed(station)
    settings = station.settings(station.port, free_port())  # no broker there
    (station.dir / "config.json.new").write_text(json.dumps(settings))
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 1
    assert error(result) == {
        "error": "agent_not_healthy",
        "step": "health",
        "rollback": "stock_ready",
    }
    assert station.mounts() == [] and station.rules() == []
    assert health(station) is None
    assert station.running("bt_answering_machine") == f"/{AM}"


def test_a_failed_run_puts_back_the_sound_it_was_to_replace(station):
    placed(station)
    first = station.run("activate", HA, "wlan0", station.port, "door-sound=1,24,12,0")
    assert first.returncode == 0, first.stderr
    before = (station.root / SOUND).read_text()
    # Other numbers, but the agent of this run does not serve.
    settings = station.settings(station.port, free_port())
    (station.dir / "config.json.new").write_text(json.dumps(settings))
    result = station.run("activate", HA, "wlan0", station.port, "door-sound=2,24,12,0")
    assert result.returncode == 1
    assert error(result) == {
        "error": "agent_not_healthy",
        "step": "health",
        "rollback": "stock_ready",
    }
    assert station.mounts() == [f"/{SOUND}"]
    assert (station.root / SOUND).read_text() == before
    # The next run knows the numbers in place: the same ones mount nothing.
    settings = station.settings(station.port, station.broker.port)
    (station.dir / "config.json.new").write_text(json.dumps(settings))
    station.log.write_text("")
    again = station.run("activate", HA, "wlan0", station.port, "door-sound=1,24,12,0")
    assert again.returncode == 0, again.stderr
    assert json.loads(again.stdout)["patches"]["door-sound"] == "active"
    assert not station.lines("mount") and not station.lines("umount")
    assert (station.root / SOUND).read_text() == before
    assert not list((station.dir / "generated").glob(".*"))


def test_an_unconfirmed_way_back_reboots_the_station(station):
    placed(station)
    (station.root / "adapter-fails").write_text("")
    # The services come up, but the ready request is never answered.
    (station.root / "gui-stuck").write_text("")
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 1 and error(result)["rollback"] == "unconfirmed"
    assert station.mounts() == [] and len(list(station.dir.glob("armed.*"))) == 1
    assert not station.lines("reboot")
    (station.root / "fire-watchdog").write_text("")
    assert station.wait(lambda: station.lines("reboot"))


def test_firmware_that_ignores_the_flag_is_never_signalled(station):
    placed(station)
    (station.root / "firmware-stuck").write_text("")
    before = (station.root / "pids/bt_answering_machine").read_text()
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 1 and error(result)["rollback"] != "stock_ready"
    # Still the same processes: the only request ever made is the flag.
    assert (station.root / "pids/bt_answering_machine").read_text() == before
    assert os.path.exists(f"/proc/{before.strip()}")
    assert station.flag.read_text() == "bt_answering_machine,bt_av_media\n"
    assert station.mounts() == []


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        (("activate", "station.example", "wlan0", 8477), "invalid_host"),
        (("activate", "2001:db8::1", "wlan0", 8477), "invalid_host"),
        (("activate", HA, "wlan0", 0), "invalid_port"),
        (("activate", HA, "wlan0", 70000), "invalid_port"),
        (("activate", HA, "wlan0", "80;reboot"), "invalid_port"),
        (("activate", HA, "wlan0", 8477, "no-such-patch"), "unknown_patch"),
        (("activate", HA, "wlan0", 8477, "../x"), "unknown_patch"),
        (("activate", HA, "wlan0", 8477, "free-channel"), "invalid_values"),
        (
            ("activate", HA, "wlan0", 8477, "original-am", "free-channel=1"),
            "invalid_values",
        ),
        (
            (
                "activate",
                HA,
                "wlan0",
                8477,
                "original-am",
                "free-channel",
                "free-channel",
            ),
            "invalid_values",
        ),
        (("activate", HA, "wlan0"), "invalid_arguments"),
        (("activate", HA, "wlan0; reboot", 8477), "invalid_interface"),
        (("deactivate", "now"), "invalid_arguments"),
        (("reboot",), "invalid_command"),
    ],
)
def test_rejected_requests_change_nothing(station, arguments, reason):
    placed(station)
    result = station.run(*arguments)
    assert result.returncode == 1 and error(result)["error"] == reason
    assert not station.lines() and station.rules() == [] and health(station) is None


@pytest.mark.parametrize(
    ("prepare", "reason"),
    [
        (lambda s: (s.root / "fstype").write_text("ext4\n"), "not_tmpfs"),
        (lambda s: s.dir.chmod(0o755), "invalid_directory"),
        (
            lambda s: (s.root / "test-bin/id").write_text("#!/bin/bash\necho 1000\n"),
            "wrong_uid",
        ),
        (lambda s: (s.dir / "panel.bash").write_text("changed\n"), "damaged_release"),
        (lambda s: (s.dir / "config.json.new").write_text("{}"), "invalid_config"),
    ],
)
def test_an_unsafe_place_or_a_damaged_release_is_refused(station, prepare, reason):
    placed(station, extra={"panel.bash": b"# panel\n"})
    prepare(station)
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 1 and error(result)["error"] == reason
    assert station.mounts() == [] and not station.lines("restart")
    assert station.rules() == [] and health(station) is None


@pytest.mark.parametrize("line", REFUSED_TABLES)
def test_a_table_that_reaches_too_far_is_refused(station, line):
    patches = (line.format(sha="0" * 64) + "\n").encode()
    bundle = release(VERSION, station.program, patches)
    settings = station.settings(station.port, station.broker.port)
    # Already the upload is not taken over.
    result = station.place(bundle, settings)
    assert result.returncode == 1 and error(result)["error"] == "invalid_patches"
    # Nor would a table that got there another way be used.
    for path in (station.dir / "incoming").iterdir():
        path.rename(station.dir / path.name)
    (station.dir / "config.json.new").write_text(json.dumps(settings))
    result = station.run("activate", HA, "wlan0", station.port, "x")
    assert result.returncode == 1 and error(result)["error"] == "invalid_patches"
    assert not station.lines() and station.rules() == []


def test_a_new_release_first_returns_the_station_to_the_original(station):
    patches = table(station.root)
    placed(station, patches)
    assert (
        station.run("activate", HA, "wlan0", station.port, "original-am").returncode
        == 0
    )
    first = (station.dir / "agent.pid").read_text()
    station.log.write_text("")
    placed(station, patches, extra={"notes": b"another release\n"})
    assert station.lines("restart") == [RESTART] and station.mounts() == []
    assert station.running("bt_answering_machine") == f"/{AM}"
    assert not os.path.exists(f"/proc/{first.strip()}") or health(station) is None
    assert (station.dir / "notes").exists() and not (station.dir / "incoming").exists()
    assert not (station.dir / "stock").exists()
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 0, result.stderr
    assert station.lines("restart") == [RESTART, RESTART]
    assert station.only_ram_written()


def test_a_changed_token_restarts_only_the_agent(station):
    placed(station)
    assert (
        station.run("activate", HA, "wlan0", station.port, "original-am").returncode
        == 0
    )
    first = (station.dir / "agent.pid").read_text()
    station.log.write_text("")
    settings = station.settings(station.port, station.broker.port, token="n" * 40)
    (station.dir / "config.json.new").write_text(json.dumps(settings))
    result = station.run("activate", HA, "wlan0", station.port, "original-am")
    assert result.returncode == 0, result.stderr
    assert (station.dir / "agent.pid").read_text() != first
    assert not station.lines("restart") and not station.lines("mount")
    assert json.loads((station.dir / "config.json").read_text())["token"] == "n" * 40


def test_wrappers_start_the_ram_copy_with_the_adapter(tmp_path):
    for name, library, program in (
        ("wrapper-am", "libc3x2-am-local.so", "bt_answering_machine"),
        ("wrapper-av", "libc3x2-av-owner.so", "bt_av_media"),
    ):
        text = (SCRIPTS / name).read_text()
        assert "/home/bticino" not in text.replace("# Covers /home/bticino/bin", "")
        base = tmp_path / name
        (base / "stock").mkdir(parents=True)
        (base / "stock" / program).write_text(
            '#!/bin/sh\necho "$LD_PRELOAD|$C3X2_LOCAL_AM_DIRECTORY|$*"\n'
        )
        (base / "stock" / program).chmod(0o755)
        local = base / name
        local.write_text(text.replace("/var/volatile/c3x2-agent", str(base)))
        out = subprocess.run(
            ["/bin/sh", str(local), "-f", "x y"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert out.stdout == f"{base}/{library}|{base}|-f x y\n"


def test_bundle_holds_the_original_am_path_and_nothing_else():
    assert {path.name for path in BUNDLE.iterdir()} == {
        "version",
        *(path.name for path in SCRIPTS.iterdir()),
    }
    assert (BUNDLE / "version").read_text().strip() == VERSION
    for path in BUNDLE.iterdir():
        if path.suffix in (
            ".bash",
            ".sh",
            ".conf",
            ".awk",
            ".pl",
        ) or path.name.startswith("wrapper"):
            text = path.read_text()
            assert "/home/bticino/cfg/extra/c3x2" not in text
            assert "c3x2-am/bin" not in text


def test_firewall_rules_are_added_once_and_only_our_own_are_removed(station):
    placed(station)
    tcp = f"INPUT -i wlan0 -s {HA}/32 -p tcp --dport {station.port} -j ACCEPT"
    udp = f"INPUT -i wlan0 -s {HA}/32 -p udp -j ACCEPT"
    ssh = "INPUT -i wlan0 -p tcp --dport 22 -j ACCEPT"
    # Somebody else already let Home Assistant's media in; SSH is the station's own.
    (station.root / "rules").write_text(f"{ssh}\n{udp}\n")
    assert station.run("activate", HA, "wlan0", station.port).returncode == 0
    assert station.rules() == [ssh, udp, tcp]
    assert station.lines("iptables") == [f"iptables -I {tcp}"]
    assert station.run("activate", HA, "wlan0", station.port).returncode == 0
    assert station.rules() == [ssh, udp, tcp]
    # Home Assistant moved: its old rule goes, the foreign ones stay.
    other = "192.0.2.77"
    assert station.run("activate", other, "eth0", station.port).returncode == 0
    moved = [
        f"INPUT -i eth0 -s {other}/32 -p tcp --dport {station.port} -j ACCEPT",
        f"INPUT -i eth0 -s {other}/32 -p udp -j ACCEPT",
    ]
    assert station.rules() == [ssh, udp, *moved]
    assert station.run("deactivate").returncode == 0
    assert station.rules() == [ssh, udp]


def test_wlan_scripts_are_covered_before_the_services(station):
    placed(station)
    result = station.run(
        "activate", HA, "wlan0", station.port, "original-am", "wlan-keepalive"
    )
    assert result.returncode == 0, result.stderr
    assert [line.rsplit("/", 1)[1] for line in station.lines("mount")] == [
        "wifi.sh",
        "connman",
        "bt_answering_machine",
        "bt_av_media",
    ]
    log = station.lines()
    assert log.index(RESTART) > max(
        i for i, x in enumerate(log) if x.startswith("mount")
    )
    assert json.loads(result.stdout)["patches"] == {
        "door-sound": "off",
        "wlan-keepalive": "active",
        "original-am": "active",
        "free-channel": "off",
    }


@pytest.mark.parametrize(
    ("patch", "reboots"), [("wlan-keepalive", False), ("original-am", True)]
)
def test_a_run_that_dies_is_taken_back_by_its_watchdog(station, patch, reboots):
    placed(station)
    # The run hangs at its health check and is killed there.
    station.broker.close()
    run = subprocess.Popen(
        [
            "/bin/bash",
            str(station.dir / "ram-install.bash"),
            "activate",
            HA,
            "wlan0",
            str(station.port),
            patch,
        ],
        env=station.env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert station.wait(lambda: (station.dir / "agent.pid").exists())
        assert station.mounts()
    finally:
        run.kill()
        run.wait()
    assert station.mounts() and len(list(station.dir.glob("armed.*"))) == 1
    (station.root / "fire-watchdog").write_text("")
    if reboots:
        # Services were restarted with the overlay: only a reboot is certain.
        assert station.wait(lambda: station.lines("reboot"))
    else:
        # Files that are merely read at their next use are just uncovered.
        assert station.wait(lambda: not station.mounts())
        assert station.wait(lambda: not list(station.dir.glob("armed.*")))
        assert not station.lines("reboot") and not station.lines("restart")
        assert station.firmware_files() == station.flash


def test_photo_timing_changes_in_ram_without_restarting_services(station):
    placed(station)
    args = ("activate", HA, "wlan0", station.port, "original-am")
    path = station.dir / "photo-delay.json"
    assert station.run(*args, "photo-delay=3").returncode == 0
    assert json.loads(path.read_text()) == {"seconds": 3}
    assert path.stat().st_mode & 0o777 == 0o600
    for bad in ("0", "5", "1,2", "03"):
        assert station.run(*args, f"photo-delay={bad}").returncode
        assert json.loads(path.read_text()) == {"seconds": 3}
    assert station.run(*args, "photo-delay=2").returncode == 0
    assert json.loads(path.read_text()) == {"seconds": 2}
    encoder = station.dir / "encoder.json"
    assert (
        station.run(*args, "photo-quality=93", "video-qp=37", "video-gop=8").returncode
        == 0
    )
    assert json.loads(encoder.read_text()) == {"quality": 93, "qp": 37, "gop": 8}
    assert encoder.stat().st_mode & 0o777 == 0o600
    for bad in ("video-gop=0", "video-qp=49", "photo-quality=96", "video-gop=2,3"):
        assert station.run(*args, bad).returncode
    assert station.run(*args).returncode == 0
    assert not path.exists() and not encoder.exists()
    assert station.lines("restart") == [RESTART]
    assert station.only_ram_written()


def channel_file(station):
    return station.dir / "free-channel"


def test_free_channel_follows_the_option_with_one_restart_each(station):
    placed(station)
    args = ("activate", HA, "wlan0", station.port, "original-am")
    assert station.run(*args).returncode == 0
    assert not channel_file(station).exists()
    assert station.lines("free-channel") == ["free-channel off"]

    # On: the wrapper stays, the services start again once and apply it.
    station.log.write_text("")
    result = station.run(*args, "free-channel")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["free-channel"] == "active"
    assert channel_file(station).stat().st_mode & 0o777 == 0o600
    assert station.lines("restart") == [RESTART]
    assert station.lines("free-channel") == ["free-channel free"]
    assert station.mounts() == [f"/{AM}", f"/{AV}"]
    assert "*8*88*10##" in station.lines("mosquitto_rr")[-1]

    # Unchanged: nothing restarts.
    station.log.write_text("")
    result = station.run(*args, "free-channel")
    assert json.loads(result.stdout)["patches"]["free-channel"] == "active"
    assert station.lines() == ["watchdog"]

    # Off: once more, and the answering machine runs without it.
    result = station.run(*args)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["free-channel"] == "off"
    assert not channel_file(station).exists()
    assert station.lines("restart") == [RESTART]
    assert station.lines("free-channel") == ["free-channel off"]
    assert station.only_ram_written()


def test_free_channel_comes_with_the_wrapper_in_one_restart(station):
    placed(station)
    result = station.run(
        "activate", HA, "wlan0", station.port, "original-am", "free-channel"
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["free-channel"] == "active"
    assert station.lines("restart") == [RESTART]
    assert station.lines("free-channel") == ["free-channel free"]

    # The wrapper goes: the file goes with it, in the same restart.
    station.log.write_text("")
    result = station.run("activate", HA, "wlan0", station.port)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["patches"]["free-channel"] == "off"
    assert not channel_file(station).exists() and station.mounts() == []
    assert station.lines("restart") == [RESTART]
    assert station.running("bt_answering_machine") == f"/{AM}"


def test_free_channel_is_left_out_where_the_original_is_another(station):
    placed(station)
    (station.root / AM).write_bytes(b"other firmware\n")
    result = station.run(
        "activate", HA, "wlan0", station.port, "original-am", "free-channel"
    )
    assert result.returncode == 0, result.stderr
    patches = json.loads(result.stdout)["patches"]
    assert patches["original-am"].startswith("skipped:")
    assert patches["free-channel"] == "skipped:original_am_inactive"
    assert not channel_file(station).exists() and not station.lines("restart")


def test_free_channel_with_other_bytes_leaves_the_answering_machine_alone(station):
    placed(station)
    (station.root / "anchor-differs").write_text("")
    result = station.run(
        "activate", HA, "wlan0", station.port, "original-am", "free-channel"
    )
    assert result.returncode == 0, result.stderr
    assert (
        json.loads(result.stdout)["patches"]["free-channel"]
        == "skipped:anchor_mismatch"
    )
    assert station.lines("free-channel") == ["free-channel anchor_mismatch"]


def test_a_failed_switch_puts_the_former_choice_back(station):
    placed(station)
    args = ("activate", HA, "wlan0", station.port, "original-am")
    assert station.run(*args).returncode == 0
    station.log.write_text("")
    settings = station.settings(station.port, free_port())  # no broker there
    (station.dir / "config.json.new").write_text(json.dumps(settings))
    result = station.run(*args, "free-channel")
    assert result.returncode == 1
    assert error(result) == {
        "error": "agent_not_healthy",
        "step": "health",
        "rollback": "previous_ready",
    }
    # The wrapper stays and the answering machine starts again without it.
    assert not channel_file(station).exists()
    assert station.mounts() == [f"/{AM}", f"/{AV}"]
    assert station.lines("restart") == [RESTART, RESTART]
    assert station.lines("free-channel") == ["free-channel free", "free-channel off"]
    assert not list(station.dir.glob("armed.*")) and not station.lines("reboot")


def test_an_unconfirmed_switch_back_leaves_the_station_to_its_watchdog(station):
    placed(station)
    args = ("activate", HA, "wlan0", station.port, "original-am", "free-channel")
    assert station.run(*args).returncode == 0
    (station.root / "adapter-fails").write_text("")
    result = station.run(*args[:-1])
    assert result.returncode == 1
    assert error(result)["rollback"] == "unconfirmed"
    # The former choice is back for the answering machine's next start.
    assert channel_file(station).exists()
    (station.root / "fire-watchdog").write_text("")
    assert station.wait(lambda: station.lines("reboot"))
