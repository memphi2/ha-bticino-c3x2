"""Check recovery with synthetic scripts and stand-ins for every system command."""

import subprocess
from pathlib import Path

import pytest
from ram_station import CONNMAN, SCRIPTS, WIFI

# The WLAN is up once a connmand starts with a loaded driver. A connmand that
# kept running while the driver was replaced does not bring it back.
STUBS = {
    "pidof": '[ -e "$S/connmand" ] && cat "$S/connmand"\n',
    "ip": '[ -e "$S/up" ] && echo "default via 192.0.2.1 dev wlan0"\nexit 0\n',
    "ping": '[ -e "$S/up" ] && [ ! -e "$S/silent" ]\n',
    "ps": '[ -e "$S/connmand" ]\n',
    "start-stop-daemon": (
        '[ -e "$S/connmand" ] || exit 0\n'
        'echo stop >> "$S/log"; rm -f "$S/connmand" "$S/up"\n'
    ),
    "connmand": (
        'echo start >> "$S/log"; echo $$ > "$S/connmand"\n'
        '[ ! -e "$S/driver" ] || touch "$S/up"\n'
    ),
    "rmmod": 'echo unload >> "$S/log"; rm -f "$S/driver" "$S/up"\n',
    "modprobe": 'echo load >> "$S/log"; touch "$S/driver"\n',
    "new-driver": "rmmod; modprobe\n",
    "killall": 'rm -f "$S/up"\n',
    "rfkill": "exit 0\n",
    "sleep": "exit 0\n",
    "wl": "exit 0\n",
}


def layout(length, parts):
    lines = [""] * length
    for number, text in parts.items():
        for offset, line in enumerate(text.splitlines()):
            lines[number - 1 + offset] = line
    return "\n".join(lines) + "\n"


OWN = {
    CONNMAN: layout(
        97,
        {
            1: "#!/bin/bash\nset -e",
            10: "do_stop() { start-stop-daemon; }",
            77: (
                'case "$1" in\nstart)\necho starting\nconnmand\n;;\n'
                "stop)\necho stopping\ndo_stop\n;;\nesac"
            ),
        },
    ),
    WIFI: layout(
        73,
        {
            1: "#!/bin/bash\nset -e",
            37: '[ "$1" = force-reload ] || exit 1',
            61: "new-driver",
        },
    ),
}


@pytest.fixture
def wlan(tmp_path):
    return prepare_wlan(tmp_path, OWN)


def prepare_wlan(tmp_path, scripts):
    commands = tmp_path / "bin"
    commands.mkdir()
    for name, body in STUBS.items():
        (commands / name).write_text("#!/bin/bash\n" + body)
        (commands / name).chmod(0o755)
    for path, program in ((CONNMAN, "patch-connman.awk"), (WIFI, "patch-wifi.awk")):
        text = scripts[path]
        source = tmp_path / "source"
        source.write_text(text)
        made = subprocess.run(
            ["awk", "-f", SCRIPTS / program, source], check=True, capture_output=True
        ).stdout
        (tmp_path / Path(path).name).write_bytes(made)
    for name in ("connmand", "driver", "up"):
        (tmp_path / name).write_text("1\n")
    return tmp_path


def run(wlan, *steps):
    """Run the steps one after another and return what they did to the WLAN."""
    (wlan / "log").write_text("")
    env = {"S": str(wlan), "PATH": f"{wlan}/bin:/usr/bin:/bin"}
    for step in steps:
        name, *args = step.split()
        command = ["bash", str(wlan / name), *args]
        if name in STUBS:
            command = [str(wlan / "bin" / name), *args]
        subprocess.run(command, env=env, check=True, capture_output=True)
    return (wlan / "log").read_text().split()


RESTART = ("connman stop", "wifi.sh force-reload", "connman start")
# The driver is replaced without the script.
RECOVERY = ("connman stop", "new-driver", "connman start")


def test_a_working_wlan_is_left_alone(wlan):
    assert run(wlan, *RESTART) == []
    assert (wlan / "up").exists()


@pytest.mark.parametrize("steps", [RESTART, RECOVERY])
@pytest.mark.parametrize("lost", ["route", "gateway"])
def test_a_lost_wlan_is_restarted_completely(wlan, steps, lost):
    if lost == "route":
        (wlan / "up").unlink()
    else:
        (wlan / "silent").touch()
    assert run(wlan, *steps) == ["stop", "unload", "load", "start"]
    assert (wlan / "up").exists()


def test_start_replaces_a_connmand_that_kept_running(wlan):
    # The WLAN was back at the stop, so that was skipped; the rest still ran.
    assert run(wlan, *RECOVERY) == ["unload", "load", "stop", "start"]
    assert (wlan / "up").exists()


def test_start_without_a_connmand_starts_it(wlan):
    for name in ("connmand", "up"):
        (wlan / name).unlink()
    assert run(wlan, "connman start")[-1] == "start"
    assert (wlan / "up").exists()
