# BTicino C3X2 status protocol v1. Executed by the station's Bash on SSH stdin.
set -eu
export LC_ALL=C PATH=/usr/bin:/bin
# The release this probe belongs to: the agent passes its own version in the
# environment, Home Assistant's SSH probe sets the bundled one ahead of it.
agent_version=${C3X2_AGENT_VERSION:-}
[[ "$agent_version" =~ ^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$ ]] || exit 21
# Model, firmware and userspace stay the same until the next boot: once they
# passed, the agent's RAM directory keeps the firmware version for this boot.
checked=/var/volatile/c3x2-agent/station-checked
read -r boot < /proc/sys/kernel/random/boot_id
supported_firmware=1.2.1
firmware=
if ! { [[ -f "$checked" && ! -L "$checked" ]] && read -r seen firmware < "$checked" &&
    [[ "$seen" == "$boot" && $firmware == "$supported_firmware" ]]; }; then
    model=/home/bticino/sp/dbfiles_ws.xml
    grep -Eq '^[[:space:]]*<webserver_type>C3X2</webserver_type>[[:space:]]*$' "$model" &&
        grep -Eq '^[[:space:]]*<machine>Classe300X-v2</machine>[[:space:]]*$' /art.xml || exit 20
    firmware=$(sed -n 's|^[[:space:]]*<ver_webserver>\([0-9.]*\)</ver_webserver>[[:space:]]*$|\1|p' "$model")
    [[ $firmware == "$supported_firmware" ]] || exit 21
    # ELF identification and e_machine of a shipped userspace executable.
    elf=$(od -An -tx1 -N20 /bin/bash.bash | tr -d '[:space:]')
    [[ ${elf:0:14} == 7f454c46020101 && ${elf:36:4} == b700 && -x /lib/ld-linux-aarch64.so.1 ]] || exit 21
    if [[ -d "${checked%/*}" && ! -L "${checked%/*}" ]]; then
        { printf '%s %s\n' "$boot" "$firmware" > "$checked.new" && mv -f "$checked.new" "$checked"; } || :
    fi
fi
iface=/sys/class/net/wlan0
[[ -r "$iface/addr_assign_type" && -r "$iface/address" ]] || exit 22
read -r kind < "$iface/addr_assign_type"
read -r mac < "$iface/address"
[[ "$kind" == 0 && "$mac" =~ ^[0-9a-f][048c](:[0-9a-f]{2}){5}$ && "$mac" != 00:00:00:00:00:00 ]] || exit 22
# Report message counts and the modification time of the latest recording.
voicemail_counts() (
    local root=/home/bticino/cfg/extra/47/messages dir info contents line
    local latest= modified clip total=0 unread=0 group value deadline=$((SECONDS + 3))
    [[ -d "$root" && ! -L "$root" && -r "$root" && -x "$root" ]] || return 1
    shopt -s nullglob
    for dir in "$root"/message_*; do
        # Leave time in the status read for the other capabilities.
        (( SECONDS < deadline )) || return 1
        [[ ${dir##*/} =~ ^message_[0-9]+$ ]] || continue
        info=$dir/msg_info.ini
        [[ -d "$dir" && ! -L "$dir" &&
            -f "$info" && ! -L "$info" && -r "$info" ]] || return 1
        # A successful read here means an embedded NUL or a record over the size limit.
        contents=
        if IFS= read -r -d '' -n 8193 contents < "$info"; then return 1; fi
        group= value=
        while IFS= read -r line; do
            line=${line%$'\r'}
            case "$line" in
                '[Message Information]') group=yes ;;
                '['*) group= ;;
                Read=*)
                    if [[ "$group" ]]; then
                        [[ -z "$value" && "$line" =~ ^Read=([01])$ ]] || return 1
                        value=${BASH_REMATCH[1]}
                    fi ;;
            esac
        done <<< "$contents"
        [[ -n "$value" ]] || return 1
        for clip in "$dir"/aswm.avi "$dir"/aswm.mkv; do
            [[ -f $clip && ! -L $clip ]] || continue
            if [[ -z $latest || $clip -nt $latest ]]; then latest=$clip; fi
        done
        total=$((total + 1))
        unread=$((unread + 1 - value))
    done
    [[ -d "$root" && ! -L "$root" && -r "$root" && -x "$root" ]] || return 1
    printf '{"total":%d,"unread":%d' "$total" "$unread"
    if [[ -n $latest ]] && modified=$(stat -c %Y "$latest") &&
       [[ $modified =~ ^[1-9][0-9]{0,11}$ ]] && (( modified <= 253402300799 )); then
        printf ',"latest_at":%s' "$modified"
    fi
    printf '}'
)
# Read-only display and indicator checks for an explicit diagnostics download.
panel_overlay() {
    local candidate=/run/bticino-c3x2-favourite/candidate.so
    [[ -f "$candidate" && ! -L "$candidate" && "$1" -ef "$candidate" ]] &&
        [[ $(stat -f -c %T "$1") == tmpfs ]]
}
display_digest() {
    local app=/usr/share/flutter/gui_c300xii/3.38.3/release/lib/libapp.so digest
    [[ -f "$app" && -r "$app" ]] || return 1
    local overlay=0
    if panel_overlay "$app"; then overlay=1; fi
    digest=$(sha256sum < "$app") || return 1
    digest=${digest%% *}
    [[ "$digest" =~ ^[0-9a-f]{64}$ ]] || return 1
    if panel_overlay "$app"; then
        (( overlay )) || return 1
        printf 'ram:'
    else
        (( ! overlay )) || return 1
    fi
    printf '%s' "$digest"
}

status_led_levels() {
    local channel path level
    local -a levels=()
    for channel in r g b; do
        path=/sys/class/leds/led_rgb_$channel/brightness
        [[ -r "$path" ]] && read -r level < "$path" &&
            [[ "$level" =~ ^(0|[1-9][0-9]{0,9})$ ]] && (( level <= 4294967295 )) || return 1
        levels+=("$level")
    done
    printf '{"red":%s,"green":%s,"blue":%s}' "${levels[@]}"
}
# Capabilities for explicitly enabled local video. No media file is opened here.
recording_archive_available() {
    local root=/home/bticino/cfg/extra/47/messages
    [[ -x /home/bticino/bin/bt_answering_machine && -d "$root" && ! -L "$root" &&
       -r "$root" && -x "$root" && -x /bin/stat && -x /usr/bin/sha256sum && -x /usr/bin/head ]]
}

live_self_view_available() {
    [[ -x /usr/bin/mosquitto_rr &&
       -r /proc/asound/tas/pcm0p/sub0/status && -r /proc/asound/scs/pcm0p/sub0/status ]] &&
        pidof bt_av_media >/dev/null
}
# Linux block statistics count completed writes and 512-byte sectors.
flash_reading() {
    local -a stats
    [[ -f "$1" && ! -L "$1" ]] || return 1
    read -r -a stats < "$1" || return 1
    [[ ${#stats[@]} -ge 11 && ${stats[4]} =~ ^(0|[1-9][0-9]{0,19})$ &&
       ${stats[6]} =~ ^(0|[1-9][0-9]{0,19})$ ]] || return 1
    printf '{"writes":%s,"sectors":%s}' "${stats[4]}" "${stats[6]}"
}

flash_writes() {
    local guard=/var/volatile/c3x2-bootguard current baseline=null
    local active=false overlay=null capacity free block health=null
    current=$(flash_reading /sys/block/mmcblk2/stat) || return 1
    if [[ /home/bticino/cfg/extra -ef "$guard/display" && -f "$guard/active" &&
          $(< "$guard/active") == full ]]; then
        active=true
        if read -r capacity free block < <(stat -f -c '%b %a %S' "$guard/display") &&
           [[ $capacity =~ ^[0-9]+$ && $free =~ ^[0-9]+$ && $block =~ ^[0-9]+$ ]] &&
           (( capacity > 0 && free <= capacity && block > 0 )); then
            overlay=$(printf '{"total":%d,"free":%d}' "$((capacity * block))" "$((free * block))")
        fi
        baseline=$(flash_reading "$guard/flash-start") || baseline=null
    fi
    if [[ $parts == *,flash_health,* || $parts == *,display,* ]]; then
        health=$(flash_health) || health=null
    fi
    printf '{"current":%s,"baseline":%s,"active":%s,"overlay":%s,"health":%s}' \
        "$current" "$baseline" "$active" "$overlay" "$health"
}

flash_health() {
    local dev=/sys/block/mmcblk2/device a b pre model
    [[ -r $dev/type && $(< "$dev/type") == MMC ]] || return 1
    read -r a b < "$dev/life_time" || return 1
    read -r pre < "$dev/pre_eol_info" || return 1
    [[ $a =~ ^0x[[:xdigit:]]{2}$ && $b =~ ^0x[[:xdigit:]]{2}$ &&
       $pre =~ ^0x[[:xdigit:]]{2}$ ]] || return 1
    model=$(< "$dev/name") || model=
    [[ $model =~ ^[a-zA-Z0-9_.-]{1,16}$ ]] || model=
    printf '{"model":"%s","life_a":%d,"life_b":%d,"pre_eol":%d}' "$model" "$a" "$b" "$pre"
}

# Optional probe sections include mailbox, display, video and flash health.
parts=",${1:-},"
capabilities='"status"'
fields=''
if [[ $parts == *,video,* ]] && recording_archive_available; then
    capabilities+=',"recording_archive"'
fi
if [[ $parts == *,display,* ]] && gui_hash=$(display_digest); then
    if [[ $gui_hash == ram:* ]]; then
        fields+=',"display_ram_overlay":true'
        gui_hash=${gui_hash#ram:}
    fi
    capabilities+=',"display_digest"'
    fields+=',"display_digest":"'$gui_hash'"'
fi
if [[ $parts == *,display,* ]] && levels=$(status_led_levels); then
    capabilities+=',"status_led_levels"'
    fields+=',"status_led_levels":'$levels
fi
if flash=$(flash_writes); then
    capabilities+=',"flash_writes"'
    fields+=',"flash_writes":'$flash
fi
# The bus bridge runs and listens on its local port.
bridge=0
if pidof mqttlcm-bridge >/dev/null 2>&1 &&
    grep -Eq '^[[:space:]]*[0-9]+: 0100007F:EA60 [0-9A-F:]+ 0A ' /proc/net/tcp; then
    bridge=1
fi
if ((bridge)); then
    capabilities+=',"mqtt_call_events","mqtt_door_events"'
    if [[ $parts == *,video,* ]] && live_self_view_available; then
        capabilities+=',"live_self_view"'
    fi
fi
settings=/home/bticino/cfg/extra/47/aswm_settings.ini
if [[ -f "$settings" && -r "$settings" ]]; then
    # The [Volumes] section, read once.
    declare -A volumes=()
    section=
    while IFS= read -r line || [[ -n "$line" ]]; do
        if [[ "$line" == '['* ]]; then
            section=$line
        elif [[ "$section" == '[Volumes]' && "$line" =~ ^(Ring|EuConv|IuConv)=([0-9]+)$ ]]; then
            # A setting named twice counts as unreadable.
            volumes[${BASH_REMATCH[1]}]+=${volumes[${BASH_REMATCH[1]}]:+,}${BASH_REMATCH[2]}
        fi
    done < "$settings"
    for pair in Ring:ring_volume EuConv:outdoor_volume IuConv:indoor_volume; do
        setting=${pair%:*}
        key=${pair#*:}
        volume=${volumes[$setting]:-}
        if [[ "$volume" =~ ^(0|[1-9][0-9]?|100)$ ]]; then
            capabilities+=',"'$key'"'
            fields+=',"'$key'":'$volume
        fi
    done
fi
if [[ $parts == *,mailbox,* ]] && counts=$(voicemail_counts); then
    capabilities+=',"voicemail_counts"'
    fields+=',"voicemail":'$counts
fi
if [[ -r "$settings" ]] && ((bridge)) && pidof bt_answering_machine >/dev/null 2>&1; then
    capabilities+=',"ringer_control"'
fi
if [[ -r /sys/class/backlight/backlight/bl_power ]] && panel=$(panel_active 2>/dev/null); then
    read -r requested maximum <<< "$panel"
    percent=$(((requested * 100 + maximum / 2) / maximum))
    ((percent >= 1)) || percent=1
    capabilities+=',"panel_level"'
    fields+=',"panel_level":'$percent
fi
# The station's own number on the bus, as its unpacked configuration names it
# (<communication><address>): intercom frames carry it as "1<N>".
conf=/var/tmp/conf.xml
if [[ -f "$conf" && -r "$conf" ]] && size=$(stat -Lc %s "$conf") &&
    ((size > 0 && size <= 65536)) && text=$(<"$conf"); then
    own=${text#*<communication>}
    if [[ "$own" != "$text" ]]; then
        own=${own%%</communication>*}
        own=${own%%<p_default>*}
        if [[ "$own" =~ \<address\>(0|[1-9][0-9]?)\</address\> ]]; then
            capabilities+=',"station_address"'
            fields+=',"station_address":'${BASH_REMATCH[1]}
        fi
    fi
fi
metrics=''
# Accept a single printable device-tree revision, optionally terminated by NUL.
if [[ -r /proc/device-tree/revision ]] && {
    IFS= read -r -d '' -n 33 revision || :
    [[ "$revision" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}$ ]] &&
        ! IFS= read -r -d '' -n 1 extra
} < /proc/device-tree/revision; then
    capabilities+=',"hardware_revision"'
    fields+=',"hardware_revision":"'$revision'"'
fi
thermal=/sys/devices/virtual/thermal/thermal_zone0/temp
if [[ -r "$thermal" ]] && read -r temp < "$thermal" &&
    [[ "$temp" =~ ^(0|-?[1-9][0-9]{0,5})$ ]] && ((temp >= -40000 && temp <= 150000)); then
    metrics+=',"cpu_temperature_millidegrees":'$temp
fi
scaling_freq=/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq
if [[ -r "$scaling_freq" ]] && read -r freq < "$scaling_freq" &&
    [[ "$freq" =~ ^[1-9][0-9]{0,7}$ ]] && ((freq <= 10000000)); then
    metrics+=',"cpu_frequency_khz":'$freq
fi
backlight=/sys/class/backlight/backlight
power=''
if [[ -r "$backlight/bl_power" ]]; then
    read -r power < "$backlight/bl_power" || power=''
fi
# A blanked panel is dark even if its driver retains the brightness setting
# or cannot read the actual level with power off.
if [[ "$power" =~ ^[1-4]$ ]]; then
    metrics+=',"panel_brightness_pct":0'
    capabilities+=',"panel_lit"'
    fields+=',"panel_lit":0'
elif [[ -r "$backlight/actual_brightness" && -r "$backlight/max_brightness" ]] &&
    read -r level < "$backlight/actual_brightness" && read -r maximum < "$backlight/max_brightness" &&
    [[ "$level" =~ ^(0|[1-9][0-9]{0,8})$ && "$maximum" =~ ^[1-9][0-9]{0,8}$ ]] &&
    ((level <= maximum)); then
    metrics+=',"panel_brightness_pct":'$(((level*100 + maximum/2)/maximum))
    if [[ "$power" == 0 ]]; then
        capabilities+=',"panel_lit"'
        fields+=',"panel_lit":'$((level > 0))
    fi
fi
if [[ -r /proc/uptime ]] && read -r uptime idle _ < /proc/uptime && [[ "$uptime" =~ ^(0|[1-9][0-9]{0,10})\.[0-9]+$ ]]; then
    metrics+=',"uptime_seconds":'${uptime%%.*}
    # The kernel's idle time of all cores together, beside the time it ran:
    # two readings give the CPU usage between them.
    if [[ "$uptime" =~ ^(0|[1-9][0-9]{0,10})\.([0-9]{2})$ ]]; then
        ran=$((10#${BASH_REMATCH[1]}${BASH_REMATCH[2]}))
        if [[ "$idle" =~ ^(0|[1-9][0-9]{0,10})\.([0-9]{2})$ ]] &&
            idle=$((10#${BASH_REMATCH[1]}${BASH_REMATCH[2]})) &&
            [[ -r /sys/devices/system/cpu/online ]] && read -r online < /sys/devices/system/cpu/online &&
            [[ "$online" =~ ^0(-([1-9][0-9]?))?$ ]]; then
            metrics+=',"uptime_centiseconds":'$ran
            metrics+=',"cpu_idle_centiseconds":'$idle
            metrics+=',"cpu_count":'$((${online#0-} + 1))
        fi
    fi
fi
if [[ -r /proc/meminfo ]]; then
    while read -r field memory unit; do
        [[ $unit == kB && $memory =~ ^(0|[1-9][0-9]{0,11})$ ]] || continue
        case "$field" in
            MemTotal:) if (( memory > 0 )); then metrics+=',"memory_total_kib":'$memory; fi ;;
            MemAvailable:) metrics+=',"memory_available_kib":'$memory; break ;;
        esac
    done < /proc/meminfo
fi
if [[ -x /usr/sbin/iw ]] && link=$(/usr/sbin/iw dev wlan0 link 2>/dev/null) && [[ "$link" == 'Connected to '* ]]; then
    while IFS= read -r line; do
        if [[ "$line" =~ ^[[:space:]]*signal:[[:space:]]*(-[1-9][0-9]{0,2})[[:space:]]dBm$ ]] &&
            ((BASH_REMATCH[1] >= -127)); then
            metrics+=',"wifi_signal_dbm":'${BASH_REMATCH[1]}
        elif [[ "$line" =~ ^[[:space:]]*freq:[[:space:]]*([1-9][0-9]{3})$ ]]; then
            metrics+=',"wifi_frequency_mhz":'${BASH_REMATCH[1]}
        fi
    done <<< "$link"
fi
if [[ -n "$metrics" ]]; then
    capabilities+=',"system_metrics"'
    fields+=',"metrics":{'${metrics#,}'}'
fi
printf '{"protocol":1,"model":"C3X2","firmware":"%s","agent_version":"%s","identity":"%s","capabilities":[%s]%s}\n' "$firmware" "$agent_version" "$mac" "$capabilities" "$fields"
