"""Station shell display transitions with simulated hardware and local replies."""

import subprocess

import pytest

from custom_components.bticino_c3x2.panel_power import POWER_SCRIPT


def run_window(
    tmp_path,
    *,
    tile=1,
    rc=0,
    busy=0,
    reject=0,
    returned=False,
    sleepless=0,
    during="",
):
    script = (
        POWER_SCRIPT.replace("/sys/class/backlight/backlight", "$PWD")
        .replace("/sys/class/drm/card0-LVDS-1/dpms", "$PWD/dpms")
        .replace("/sys/devices/system/cpu/cpufreq/policy0/scaling_governor", "$PWD/cpu")
        .replace("/sys/devices/platform/dmc/devfreq/dmc/governor", "$PWD/memory")
        .replace("/home/bticino/cfg/extra/0/gui_settings.json", '"$back/settings"')
    )
    setup = r"""
set -eu
d=$PWD/session
mkdir "$d"
echo '{"display":{"brightness":64}}' >settings
echo 10 >max_brightness
echo powersave >cpu
echo ondemand >memory
lit() {
    echo On >dpms; echo 0 >bl_power; echo 6 >brightness; echo 6 >actual_brightness
}
dark() {
    echo Off >dpms; echo 1 >bl_power; echo 0 >brightness; echo 0 >actual_brightness
}
lit
timeout() {
    case "$2" in
      weston-dpms) echo "weston $4" >>events; if [ "$4" = on ]; then echo On >dpms; else dark; fi ;;
      mosquitto_rr)
        case "$*" in
          *'*#8**35##'*)
            echo check >>events
            if [ "$(grep -c check events)" = "$busy" ]; then
                echo '{"params":{"rawFrame":"*#8**35*4*0*0##"}}'
            else echo '{"params":{"rawFrame":"*#8**35*0*0*0##"}}'; fi ;;
          *'*7*73#0#64##'*)
            echo release >>events
            if [ "$reject" = 1 ]; then echo '"replyFrame":"*#*0##"'; return; fi
            # A station that accepts the request but does not go to sleep.
            if [ "$sleepless" = 1 ] && grep -q live events; then
                echo '"replyFrame":"*#*1##"'; return
            fi
            dark; echo '"replyFrame":"*#*1##"' ;;
          *) exit 55 ;;
        esac ;;
      *) exit 56 ;;
    esac
}
"""
    result = subprocess.run(
        [
            "sh",
            "-c",
            setup
            + f"local_tile={tile}; busy={busy}; reject={reject}; sleepless={sleepless}\n"
            + script
            + r"""
if [ "$local_tile" = 1 ]; then
    test "$C3X2_WAKE_LEVEL" = 6
    test "$(cat brightness)" = 0
    test "$(cat bl_power)" = 1
    test "$(cat dpms)" = On
    lit
else
    test -z "${C3X2_WAKE_LEVEL:-}"
fi
"""
            + "full_clock\ncat cpu memory >open\n"
            + f"echo live >>events\n{during}\nrc={rc}\n"
            # The window runs the staged script before it closes after Back.
            + (
                'if ( . "$d/return-display" ); then rc=10; else rc=11; fi\n'
                if returned
                else ""
            )
            + "cleanup\ncase $rc in 9) exit 9 ;; esac\n",
        ],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert not (tmp_path / "session").exists()
    return result.returncode, (tmp_path / "events").read_text().splitlines()


@pytest.mark.parametrize("rc", [0, 7, 8, 139])
def test_back_or_failure_puts_station_to_sleep(tmp_path, rc):
    assert run_window(tmp_path, rc=rc) == (
        0,
        ["check", "release", "check", "weston on", "live", "check", "release"],
    )


def test_window_puts_station_to_sleep_before_close(tmp_path):
    assert run_window(tmp_path, returned=True) == (
        0,
        ["check", "release", "check", "weston on", "live", "check", "release"],
    )


def test_lit_window_requests_standby_before_close(tmp_path):
    assert run_window(tmp_path, tile=0, returned=True) == (
        0,
        ["live", "check", "release"],
    )


def test_call_during_failed_standby_keeps_screen_on(tmp_path):
    assert run_window(tmp_path, tile=0, returned=True, reject=1, busy=2) == (
        0,
        ["live", "check", "release", "check"],
    )


def test_screen_goes_dark_when_station_stays_awake(tmp_path):
    assert run_window(tmp_path, sleepless=1)[1][-3:] == [
        "check",
        "release",
        "weston off",
    ]


def test_close_never_wakes_the_station_screen():
    assert "display_request 1" not in POWER_SCRIPT
    assert "*7*73#1" not in POWER_SCRIPT


def test_timeout_puts_station_to_sleep(tmp_path):
    assert run_window(tmp_path, rc=5)[1][-2:] == ["check", "release"]


def test_window_over_lit_screen_leaves_display_asleep(tmp_path):
    assert run_window(tmp_path, tile=0) == (0, ["live", "check", "release", "check"])


def test_no_standby_over_lit_screen_during_call(tmp_path):
    assert run_window(tmp_path, tile=0, busy=1) == (0, ["live", "check"])


def test_refused_release_never_launches(tmp_path):
    assert run_window(tmp_path, reject=1) == (9, ["check", "release", "check"])


def test_call_takes_priority(tmp_path):
    assert run_window(tmp_path, busy=1) == (9, ["check"])


def test_no_display_command_on_return_during_call(tmp_path):
    assert run_window(tmp_path, busy=3)[1][-2:] == ["live", "check"]


def test_window_keeps_display_lit_during_call(tmp_path):
    assert run_window(tmp_path, busy=3, returned=True) == (
        0,
        ["check", "release", "check", "weston on", "live", "check"],
    )


@pytest.mark.parametrize("rc,expected", [(10, 0), (11, 9), (15, 0)])
def test_return_before_close_is_never_repeated(tmp_path, rc, expected):
    assert run_window(tmp_path, rc=rc) == (
        expected,
        ["check", "release", "check", "weston on", "live"],
    )


def clocks(tmp_path):
    return [(tmp_path / name).read_text().split() for name in ("open", "cpu", "memory")]


@pytest.mark.parametrize("rc", [0, 5, 8, 139])
def test_window_runs_at_full_clock_until_it_closes(tmp_path, rc):
    run_window(tmp_path, rc=rc)
    assert clocks(tmp_path) == [
        ["performance", "performance"],
        ["powersave"],
        ["ondemand"],
    ]


def test_clock_returns_after_the_window_put_the_station_to_sleep(tmp_path):
    run_window(tmp_path, returned=True)
    assert clocks(tmp_path)[1:] == [["powersave"], ["ondemand"]]


def test_clock_changed_by_the_station_is_kept(tmp_path):
    run_window(tmp_path, during="echo interactive >cpu")
    assert clocks(tmp_path)[1:] == [["interactive"], ["ondemand"]]


def test_clock_stays_for_a_call_on_the_lit_screen(tmp_path):
    run_window(tmp_path, busy=3)
    assert clocks(tmp_path)[1:] == [["performance"], ["performance"]]


def test_second_window_keeps_the_first_clock_to_return(tmp_path):
    run_window(tmp_path, during="full_clock")
    assert clocks(tmp_path)[1:] == [["powersave"], ["ondemand"]]


def test_second_window_raises_a_clock_the_station_lowered(tmp_path):
    run_window(
        tmp_path,
        during="echo interactive >cpu; full_clock; cat cpu >again",
    )
    assert (tmp_path / "again").read_text().split() == ["performance"]
    assert clocks(tmp_path)[1:] == [["interactive"], ["ondemand"]]


def test_window_opens_without_a_clock_setting(tmp_path):
    assert run_window(tmp_path, during="rm cpu memory")[0] == 0
    assert not (tmp_path / "cpu").exists()
