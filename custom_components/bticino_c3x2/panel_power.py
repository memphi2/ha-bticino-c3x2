"""Manage temporary display ownership inside the station session."""

from pathlib import Path

# The station's idle check of the agent bundle, the same ram-install.bash uses.
_STATION_IDLE = (
    Path(__file__).with_name("device_agent") / "station-idle.sh"
).read_text()

_COMMANDS = (
    _STATION_IDLE
    + r"""
frame() {
    read -r id < /proc/sys/kernel/random/uuid || return 1
    topic=$1
    if [ "$topic" = reply ]; then topic=mqttlcm.rawFrame.$id; fi
    timeout 3 mosquitto_rr -h 127.0.0.1 -p 60000 -W 2 -t mqttlcm.rawFrame -e "$topic" -m \
        "{\"id\":\"$id\",\"jsonrpc\":\"2.0\",\"method\":\"mqttlcm.rawFrame\",\"rawFrame\":\"$2\"}"
}
idle() {
    [ "$(call_state)" = 0 ]
}
display_request() {
    answer=$(frame reply "*7*73#$1#$requested_percent##") || return 1
    printf '%s' "$answer" | grep -Eq '"replyFrame"[[:space:]]*:[[:space:]]*"[*]#[*]1##"'
}
"""
)

_DISPLAY = (
    r"""
back=/sys/class/backlight/backlight
output=/sys/class/drm/card0-LVDS-1/dpms
saved_percent() {
    # Read only the display setting from the protected RAM view at wake time.
    LC_ALL=C awk '
        { json = json $0 }
        END {
            if (!match(json, /"display"[[:space:]]*:[[:space:]]*[{][^{}]*[}]/)) exit 1
            display = substr(json, RSTART, RLENGTH)
            if (!match(display, /"brightness"[[:space:]]*:[[:space:]]*[0-9]+([.][0-9]+)?[[:space:]]*[,}]/)) exit 1
            value = substr(display, RSTART, RLENGTH)
            sub(/^[^:]*:/, "", value)
            sub(/[,}]$/, "", value)
            if (value + 0 < 10 || value + 0 > 100) exit 1
            print int(value)
        }
    ' /home/bticino/cfg/extra/0/gui_settings.json
}
saved_level() {
    percent=$(saved_percent) || return 1
    echo "$((percent * maximum / 100))"
}
darken() {
    timeout 2 weston-dpms -p off >&2 || :
    echo 0 > "$back/brightness"
    echo 1 > "$back/bl_power"
}
"""
    + _COMMANDS
    + r"""standby() {
    read -r mode < "$output" && [ "$mode" = Off ] &&
    read -r power < "$back/bl_power" && [ "$power" = 1 ] &&
    read -r brightness < "$back/brightness" && [ "$brightness" = 0 ] &&
    read -r maximum < "$back/max_brightness" && [ "$maximum" = 10 ]
}
request_standby() {
    # Ask the station software itself to sleep, so its screen ignores touch.
    if [ -z "${requested_percent:-}" ]; then
        requested_percent=$(saved_percent) || return 1
    fi
    display_request 0 || return 1
    remaining=100
    until standby; do
        remaining=$((remaining - 1))
        if [ "$remaining" = 0 ]; then return 1; fi
        sleep 0.02
    done
}
release_display() {
    requested_percent=$(saved_percent) || return 1
    idle || return 1
    printf '%s\n' "$requested_percent" > "$d/released" || return 1
    display_request 0 || return 1
    remaining=100
    until standby; do
        remaining=$((remaining - 1))
        if [ "$remaining" = 0 ]; then return 1; fi
        sleep 0.02
    done
    idle
}
"""
)

POWER_SCRIPT = (
    _DISPLAY
    + r"""restore() {
    if [ -f "$d/released" ]; then
        read -r requested_percent < "$d/released" || return 0
        released=1
    fi
    # The window already put the display to standby before unmapping its last frame.
    case "${rc:-1}" in
        16) return 0 ;;
        10) rc=0; return 0 ;;
        15) rc=5; return 0 ;;
        11) rc=9; return 0 ;;
    esac
    # Every close leaves the display in standby. A call keeps it for the station.
    if [ "$released" = 1 ]; then
        idle || return 0
    elif [ "${prepared:-0}" = 1 ] && [ ! -f "$d/awake" ]; then
        # The window opened over the station's lit screen. Only when idle.
        release_display || :
        return 0
    fi
    if [ -f "$d/awake" ]; then
        read -r current < "$back/brightness" || [ -n "$current" ] || return 0
        if [ "$current" = "$level" ] || [ "$current" = 0 ]; then
            request_standby || darken
        fi
    elif [ "$released" = 1 ] && [ "${prepared:-0}" = 1 ]; then
        request_standby || darken
    fi
}
cpu_clock=/sys/devices/system/cpu/cpufreq/policy0/scaling_governor
memory_clock=/sys/devices/platform/dmc/devfreq/dmc/governor
raise_clock() {
    # Print what to hand back later: the setting replaced now or the one kept from before.
    read -r now < "$1" || { echo -; return 0; }
    case "$now" in
        performance) echo "$2"; return 0 ;;
        ''|*[!a-z_]*) echo -; return 0 ;;
    esac
    if echo performance > "$1"; then echo "$now"; else echo -; fi
}
full_clock() {
    # The window runs at full processor and memory clock for as long as it is open.
    cpu_before=-
    memory_before=-
    if [ -f "$d/clock" ]; then
        { read -r cpu_before && read -r memory_before; } < "$d/clock" || :
    fi
    cpu_before=$(raise_clock "$cpu_clock" "$cpu_before" 2>/dev/null)
    memory_before=$(raise_clock "$memory_clock" "$memory_before" 2>/dev/null)
    printf '%s\n%s\n' "$cpu_before" "$memory_before" > "$d/clock"
}
lower_clock() {
    case "$2" in -|''|*[!a-z_]*) return 0 ;; esac
    read -r now < "$1" || return 0
    # A setting changed in the meantime belongs to the station.
    if [ "$now" = performance ]; then echo "$2" > "$1" || :; fi
}
normal_clock() {
    [ -f "$d/clock" ] || return 0
    cpu_before=-
    memory_before=-
    { read -r cpu_before && read -r memory_before; } < "$d/clock" || :
    # A lit screen belongs to the station, which sets its own clock.
    if standby; then
        lower_clock "$cpu_clock" "$cpu_before" 2>/dev/null
        lower_clock "$memory_clock" "$memory_before" 2>/dev/null
    fi
    rm -f "$d/clock"
}
cleanup() {
    trap - EXIT
    restore || :
    normal_clock || :
    rm -f "$d/awake" "$d/clock" "$d/return-display" "$d/released" "$d/release-display"
    cd /
    rm -f "$d/panel" "$d/upload"
    rmdir "$d"
}
released=0
trap cleanup EXIT
unset C3X2_WAKE_LEVEL C3X2_RETURN
wake() {
    if [ "$released" = 1 ]; then
        level=$((requested_percent * maximum / 100))
    else
        level=$(saved_level 2>/dev/null) || level=3
    fi
    : > "$d/awake"
    # Start frame callbacks in the dark. Only this window may restore the light.
    timeout 2 weston-dpms -p on >&2 || return 1
    exec 6< "$back"
    export C3X2_WAKE_LEVEL="$level"
}
prepare_display() {
if [ "$local_tile" = 1 ] && [ ! -f "$d/released" ] && ! standby; then
    release_display || { echo "FAIL release"; echo "END 9"; exit 9; }
fi
if [ -f "$d/released" ]; then
    read -r requested_percent < "$d/released" || { echo "FAIL released"; exit 9; }
    standby || { echo "FAIL standby"; exit 9; }
    export requested_percent
    released=1
fi
attempts=60
while :; do
    if [ -f "$d/awake" ]; then
        if read -r mode < "$output" && [ "$mode" = On ]; then break; fi
    elif standby; then
        wake || { echo "FAIL wake"; echo "END 9"; exit 9; }
        continue
    fi
    if read -r power < "$back/bl_power" && [ "$power" = 0 ] &&
       read -r mode < "$output" && [ "$mode" = On ] &&
       read -r actual < "$back/actual_brightness" && [ "$actual" -gt 0 ]; then break; fi
    attempts=$((attempts - 1))
    if [ "$attempts" -le 0 ]; then echo "FAIL display_on"; echo "END 9"; exit 9; fi
    sleep 0.02
done
prepared=1
}
prepare_display
# Stage the same bounded idle check and standby for use before window close.
cat > "$d/return-display" <<'RETURN_DISPLAY'
"""
    + _DISPLAY
    + r"""idle || exit 0
if [ -n "${C3X2_WAKE_LEVEL:-}" ]; then
    read -r current < "$back/brightness" || [ -n "$current" ] || exit 0
    [ "$current" = "$C3X2_WAKE_LEVEL" ] || [ "$current" = 0 ] || exit 0
fi
request_standby || { idle || exit 0; darken; }
RETURN_DISPLAY
export C3X2_RETURN=1
if [ "${deferred:-0}" = 1 ] && [ ! -f "$d/awake" ]; then
    export d
    cat > "$d/release-display" <<'RELEASE_DISPLAY'
"""
    + _DISPLAY
    + r"""release_display
RELEASE_DISPLAY
fi
"""
)
