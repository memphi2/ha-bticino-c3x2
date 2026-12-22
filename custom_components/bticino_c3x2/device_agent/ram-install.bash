#!/bin/bash
# RAM-only installation of the C3X2 agent and its firmware overlays.
#
# Everything of ours lives in one root-owned tmpfs directory. Originals are
# covered by bind mounts, never changed, and firmware services are restarted
# only through the restart flag. A station reboot removes all
# of it.
#
#   ram-install.bash install                          run from <dir>/incoming
#   ram-install.bash activate <ha-ipv4> <interface> <port> [patch-id[=values] ...]
#   ram-install.bash deactivate
#
# Besides the ids of patches.conf, activate takes settings of the call
# adapter; they need original-am. The adapter reads free-channel
# (call/am_build.h) when the call service starts, so a change restarts it
# through the restart flag.
#
# Exit 75 means the station is busy (call, session or pending restart flag):
# nothing was changed and the caller tries again later.
set -Eeuo pipefail
umask 077
export LC_ALL=C

# Tests point C3X2_ROOT at a fake root whose test-bin holds stand-ins for
# mount, iptables, pidof and the like. On the station it is unset.
ROOT=${C3X2_ROOT:-}
PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ -z "$ROOT" ]] || PATH=$ROOT/test-bin:$PATH
export PATH

DIR=$ROOT/var/volatile/c3x2-agent
FLAGS=$ROOT/var/tmp/flags
FLAG=$FLAGS/RESTART_SIGNAL_FLAG
PROC=$ROOT/proc
AM=/home/bticino/bin/bt_answering_machine
AV=/home/bticino/bin/bt_av_media
RAM_AM=$DIR/stock/bt_answering_machine
WATCHDOG_SECONDS=190

command=${1:-}
failure=''
step=arguments
rollback=station_unchanged
committed=0
armed=''
agent_started=''
restart_requested=0
restart_list=''
mounted_now=()
# Lines whose overlay this run took away only to make it from other numbers.
replaced_now=()
rules_now=()
P_ID=() P_TARGET=() P_SHA=() P_KIND=() P_SRC=() P_RESULT=() P_RESTART=() P_DEFAULT=()
SOURCE=()
IDS=()
declare -A STATE=() VALUES=()
reason=''
# free-channel: asked for, present before this run, written by this run, and
# what is reported for it.
channel=0 channel_had=0 channel_changed=0
CHANNEL_STATE=off

die() {
    failure=$1
    exit "${2:-1}"
}

say() { printf '%s\n' "$1" 2>/dev/null || true; }

file_hash() {
    local digest ignored
    read -r digest ignored < <(sha256sum -- "$1" 2>/dev/null) || return 1
    printf '%s' "$digest"
}

hash_is() { [[ "$(file_hash "$1")" == "$2" ]]; }

mounted() {
    awk -v target="$ROOT$1" '$2 == target {found=1} END {exit !found}' "$PROC/mounts"
}

applied_has() {
    [[ -f "$DIR/applied" ]] &&
        awk -F'\t' -v id="$1" -v target="$2" \
            '$1 == id && $2 == target {found=1} END {exit !found}' "$DIR/applied"
}

# Mounted now, and by us.
ours() {
    [[ -f "$DIR/applied" ]] &&
        awk -F'\t' -v target="$1" '$2 == target {found=1} END {exit !found}' "$DIR/applied" &&
        mounted "$1"
}

record_applied() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$DIR/applied"; }

forget_applied() {
    [[ -f "$DIR/applied" ]] || return 0
    awk -F'\t' -v target="$1" '$2 != target' "$DIR/applied" > "$DIR/.applied.new"
    mv -f -- "$DIR/.applied.new" "$DIR/applied"
}

# A recorded overlay that is no longer mounted was taken away by hand.
prune_applied() {
    local id target restart
    [[ -f "$DIR/applied" ]] || return 0
    while IFS=$'\t' read -r id target restart; do
        mounted "$target" || forget_applied "$target"
    done < <(cat -- "$DIR/applied")
}

check_base() {
    [[ "$(id -u)" == 0 ]] || die wrong_uid
    [[ -d "$DIR" && ! -L "$DIR" && "$(stat -c '%u:%a' -- "$DIR")" == 0:700 ]] ||
        die invalid_directory
    [[ "$(stat -f -c '%T' -- "$DIR")" == tmpfs ]] || die not_tmpfs
    [[ -d "$FLAGS" && "$(stat -f -c '%T' -- "$FLAGS")" == tmpfs ]] || die not_tmpfs
}

take_lock() {
    exec 9> "$DIR/lock"
    flock -n 9 || die installer_running 75
}

load_patches() {
    local table=$1 id target sha kind src result restart default extra known
    [[ -f "$table" && ! -L "$table" ]] || die invalid_patches
    while read -r id target sha kind src result restart default extra || [[ -n "$id" ]]; do
        if [[ -z "$id" || "$id" == \#* ]]; then
            continue
        fi
        [[ "$id" =~ ^[a-z0-9][a-z0-9-]{0,31}$ && "$target" =~ ^/[A-Za-z0-9._/-]+$ &&
           "$target" != *..* && "$sha" =~ ^[a-f0-9]{64}$ &&
           "$kind" =~ ^(wrapper|file|awk|values)$ && "$src" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ &&
           "$result" =~ ^(-|[a-f0-9]{64})$ &&
           "$restart" =~ ^(next-start|[a-z0-9_-]+(,[a-z0-9_-]+)*)$ &&
           "$default" =~ ^(on|off|live_view)$ && -z "$extra" ]] || die invalid_patches
        # A result hash belongs to a generated (awk) replacement, and only to it.
        [[ "$kind" == awk && "$result" != - || "$kind" != awk && "$result" == - ]] ||
            die invalid_patches
        # Nothing that carries the SSH access or the firewall is ever covered.
        case "$target" in
        *ssh* | *dropbear* | *root-access* | *iptables* | /etc/network/*) die invalid_patches ;;
        esac
        # The lines of one id share its default.
        for known in "${!P_ID[@]}"; do
            [[ "${P_ID[$known]}" != "$id" || "${P_DEFAULT[$known]}" == "$default" ]] ||
                die invalid_patches
        done
        P_ID+=("$id") P_TARGET+=("$target") P_SHA+=("$sha") P_KIND+=("$kind")
        P_SRC+=("$src") P_RESULT+=("$result") P_RESTART+=("$restart") P_DEFAULT+=("$default")
        SOURCE+=('')
        for known in "${IDS[@]}"; do
            [[ "$known" != "$id" ]] || continue 2
        done
        IDS+=("$id")
    done < "$table"
}

# Copies and generated replacements are written to the RAM directory only.
prepare() {
    local i=$1 target=${P_TARGET[$1]} original=$ROOT${P_TARGET[$1]} src=$DIR/${P_SRC[$1]}
    local name=${P_TARGET[$1]##*/} mode
    reason=original_mismatch
    [[ -f "$original" && ! -L "$original" ]] && hash_is "$original" "${P_SHA[$i]}" || return 1
    reason=missing_file
    [[ -f "$src" && ! -L "$src" ]] || return 1
    mode=$(stat -c %a -- "$original") || return 1
    case "${P_KIND[$i]}" in
    wrapper)
        # The wrapper starts this copy; the covered path no longer shows it.
        reason=stock_copy_failed
        mkdir -p "$DIR/stock" || return 1
        if ! hash_is "$DIR/stock/$name" "${P_SHA[$i]}"; then
            cp -- "$original" "$DIR/stock/.$name.new" &&
                hash_is "$DIR/stock/.$name.new" "${P_SHA[$i]}" &&
                chmod 755 "$DIR/stock/.$name.new" &&
                mv -Tf -- "$DIR/stock/.$name.new" "$DIR/stock/$name" || return 1
        fi
        chmod 755 "$src" || return 1
        SOURCE[$i]=$src
        ;;
    file)
        chmod "$mode" "$src" || return 1
        SOURCE[$i]=$src
        ;;
    awk)
        reason=replacement_mismatch
        mkdir -p "$DIR/generated" || return 1
        awk -f "$src" "$original" > "$DIR/generated/.${P_ID[$i]}.$name.new" 2>/dev/null &&
            hash_is "$DIR/generated/.${P_ID[$i]}.$name.new" "${P_RESULT[$i]}" || return 1
        chmod "$mode" "$DIR/generated/.${P_ID[$i]}.$name.new" &&
            mv -Tf -- "$DIR/generated/.${P_ID[$i]}.$name.new" \
                "$DIR/generated/${P_ID[$i]}.$name" || return 1
        SOURCE[$i]=$DIR/generated/${P_ID[$i]}.$name
        ;;
    values)
        # Nothing but numbers of known lines changes: the program refuses
        # numbers out of range, and no line may come or go.
        reason=replacement_mismatch
        mkdir -p "$DIR/generated" || return 1
        awk -v values="${VALUES[${P_ID[$i]}]}" -f "$src" "$original" \
            > "$DIR/generated/.${P_ID[$i]}.$name.new" 2>/dev/null &&
            [[ "$(wc -l < "$DIR/generated/.${P_ID[$i]}.$name.new")" == "$(wc -l < "$original")" ]] &&
            chmod "$mode" "$DIR/generated/.${P_ID[$i]}.$name.new" &&
            mv -Tf -- "$DIR/generated/.${P_ID[$i]}.$name.new" \
                "$DIR/generated/${P_ID[$i]}.$name" &&
            printf '%s\n' "${VALUES[${P_ID[$i]}]}" > "$DIR/generated/${P_ID[$i]}.values" || return 1
        SOURCE[$i]=$DIR/generated/${P_ID[$i]}.$name
        ;;
    esac
    reason=''
}

# The active overlay of this id was made from other numbers.
other_values() {
    local made=''
    [[ -n "${VALUES[$1]:-}" ]] || return 1
    [[ ! -f "$DIR/generated/$1.values" ]] || read -r made < "$DIR/generated/$1.values" || true
    [[ "$made" != "${VALUES[$1]}" ]]
}

# Keeps what a values overlay shows, and its numbers, before this run makes
# it from other numbers; put_back mounts it again if the run fails.
keep_previous() {
    local i=$1 name=${P_TARGET[$1]##*/}
    local made=$DIR/generated/.${P_ID[$1]}.$name.previous
    cp -p -- "$ROOT${P_TARGET[$i]}" "$made" &&
        cp -- "$DIR/generated/${P_ID[$i]}.values" "$DIR/generated/.${P_ID[$i]}.values.previous" ||
        return 1
    replaced_now+=("$i")
}

put_back() {
    local i=$1 id=${P_ID[$1]} target=${P_TARGET[$1]} name=${P_TARGET[$1]##*/}
    local made=$DIR/generated/$id.$name
    ! mounted "$target" || return 1
    mv -Tf -- "$DIR/generated/.$id.$name.previous" "$made" &&
        mv -Tf -- "$DIR/generated/.$id.values.previous" "$DIR/generated/$id.values" ||
        return 1
    record_applied "$id" "$target" "${P_RESTART[$i]}"
    mount --bind "$made" "$ROOT$target" || { forget_applied "$target"; return 1; }
}

# active: all of its targets are ours and mounted. ready: can be mounted.
classify() {
    local id=$1 writes=$2 i any=0 all=1
    for i in "${!P_ID[@]}"; do
        [[ "${P_ID[$i]}" == "$id" ]] || continue
        if mounted "${P_TARGET[$i]}"; then
            any=1
            if ! applied_has "$id" "${P_TARGET[$i]}"; then
                STATE[$id]=skipped:foreign_mount
                return 0
            fi
        else
            all=0
        fi
    done
    if ((any && all)); then
        STATE[$id]=active
    elif ((any)); then
        STATE[$id]=skipped:partial_mount
    elif [[ "$writes" == 0 ]]; then
        STATE[$id]=inactive
    else
        for i in "${!P_ID[@]}"; do
            [[ "${P_ID[$i]}" == "$id" ]] || continue
            if ! prepare "$i"; then
                STATE[$id]=skipped:$reason
                return 0
            fi
        done
        STATE[$id]=ready
    fi
}

require_idle() {
    local result=0
    [[ ! -e "$FLAG" ]] || die station_busy 75
    station_idle || result=$?
    case "$result" in
    0) ;;
    1) die station_busy 75 ;;
    *) die state_unknown ;;
    esac
}

stock_running() {
    local p found_am=0 found_av=0
    for p in $(pidof bt_answering_machine 2>/dev/null || true); do
        [[ "$(readlink "$PROC/$p/exe" 2>/dev/null)" == "$ROOT$AM" ]] && found_am=1
    done
    for p in $(pidof bt_av_media 2>/dev/null || true); do
        [[ "$(readlink "$PROC/$p/exe" 2>/dev/null)" == "$ROOT$AV" ]] && found_av=1
    done
    [[ "$found_am" -eq 1 && "$found_av" -eq 1 ]]
}

no_ram_processes() {
    local p target
    for p in $(pidof bt_answering_machine bt_av_media 2>/dev/null || true); do
        target=$(readlink "$PROC/$p/exe" 2>/dev/null || true)
        case "$target" in "$DIR"/stock/*) return 1 ;; esac
    done
    return 0
}

# No wrapper overlay is mounted and no service runs from a RAM copy.
stock_unused() {
    local i
    for i in "${!P_ID[@]}"; do
        [[ "${P_KIND[$i]}" != wrapper ]] || ! mounted "${P_TARGET[$i]}" || return 1
    done
    no_ram_processes
}

# Writes the restart request for the named services; nothing is signalled here.
request_restart() {
    local temporary
    [[ ! -e "$FLAG" ]] || return 1
    temporary=$(mktemp "$FLAGS/.c3x2-am-restart.XXXXXX") || return 1
    printf '%s\n' "$1" > "$temporary"
    chmod 600 "$temporary"
    if ln "$temporary" "$FLAG"; then
        rm -f -- "$temporary"
    else
        rm -f -- "$temporary"
        return 1
    fi
}

# The given answering machine runs idle and takes bus frames: announce
# the panel with *8*88*10## and wait for its confirmation.
ensure_gui_ready() {
    local expected=$1 p found=0 id reply
    for p in $(pidof bt_answering_machine 2>/dev/null || true); do
        [[ "$(readlink "$PROC/$p/exe" 2>/dev/null)" == "$expected" ]] && found=1
    done
    ((found)) || return 1
    [[ "$(call_state)" == 0 ]] || return 1
    id=c3x2-gui-ready-$(cat "$PROC/sys/kernel/random/uuid") || return 1
    reply=$(mosquitto_rr -h 127.0.0.1 -p 60000 -t mqttlcm.rawFrame \
        -e "mqttlcm.rawFrame.$id" -W 4 -m \
        "{\"method\":\"mqttlcm.rawFrame\",\"id\":\"$id\",\"rawFrame\":\"*8*88*10##\"}") ||
        return 1
    grep -Fq '*#*1##' <<< "$reply"
}

restarts_am() { [[ ",$1," == *,bt_answering_machine,* || ",$1," == *,bt_av_media,* ]]; }

add_restart() {
    local name
    [[ "$1" != next-start ]] || return 0
    for name in ${1//,/ }; do
        [[ ",$restart_list," == *",$name,"* ]] || restart_list=${restart_list:+$restart_list,}$name
    done
}

agent_pid() {
    local p=''
    [[ -s "$DIR/agent.pid" ]] && read -r p < "$DIR/agent.pid" || return 1
    [[ "$p" =~ ^[1-9][0-9]*$ && "$(readlink "/proc/$p/exe" 2>/dev/null)" == "$DIR/c3x2-agent" ]] ||
        return 1
    printf '%s' "$p"
}

# Only our own program is ever signalled.
stop_agent() {
    local p
    p=$(agent_pid) || { rm -f -- "$DIR/agent.pid"; return 0; }
    kill "$p" 2>/dev/null || true
    for _ in {1..50}; do
        [[ -e "/proc/$p" ]] || break
        sleep 0.1
    done
    [[ ! -e "/proc/$p" ]] || return 1
    rm -f -- "$DIR/agent.pid"
}

api() {
    "$DIR/c3x2-agent" --probe "$DIR/config.json" "$1" 2>/dev/null
}

port_busy() {
    local files=() hex
    hex=$(printf '%04X' "$1")
    [[ ! -r "$PROC/net/tcp" ]] || files+=("$PROC/net/tcp")
    [[ ! -r "$PROC/net/tcp6" ]] || files+=("$PROC/net/tcp6")
    ((${#files[@]})) || return 1
    awk -v port=":$hex" 'toupper($2) ~ port"$" && $4 == "0A" {found=1} END {exit !found}' \
        "${files[@]}"
}

open_rule() {
    iptables -C INPUT "$@" 2>/dev/null && return 0
    iptables -I INPUT 1 "$@"
    printf '%s\n' "$*" >> "$DIR/firewall"
    rules_now+=("$*")
}

close_rules() {
    local line
    [[ -f "$DIR/firewall" ]] || return 0
    while read -r line; do
        # shellcheck disable=SC2086
        [[ -z "$line" ]] || iptables -D INPUT $line 2>/dev/null || true
    done < "$DIR/firewall"
    rm -f -- "$DIR/firewall"
}

# The safety net of a run that neither finishes nor confirms its way back
# within WATCHDOG_SECONDS. Its file lists what the run did: covered files that
# need no restart are simply uncovered again; once a station service was to
# be restarted the station reboots, which removes every overlay and the whole
# RAM directory.
arm_watchdog() {
    armed=$DIR/armed.$$.$RANDOM
    : > "$armed"
    # shellcheck disable=SC2016
    setsid sh -c 'sleep "$2"; [ -e "$1" ] || exit 0; hard=
        while read -r action path; do
            case "$action" in
            umount) umount -l "$path" ;;
            reboot) hard=1 ;;
            esac
        done < "$1"
        rm -f -- "$1"
        [ -z "$hard" ] || reboot' c3x2-watchdog "$armed" \
        "$WATCHDOG_SECONDS" < /dev/null > /dev/null 2>&1 8>&- 9>&- &
}

watchdog_note() { [[ -z "$armed" ]] || printf '%s\n' "$1" >> "$armed"; }

disarm_watchdog() {
    [[ -z "$armed" ]] || rm -f -- "$armed"
    armed=''
}

wait_flag_taken() {
    for _ in {1..25}; do
        [[ -e "$FLAG" ]] || return 0
        sleep 1
    done
    return 1
}

wait_stock() {
    for _ in {1..25}; do
        if [[ ! -e "$FLAG" ]] && stock_running && no_ram_processes &&
            ensure_gui_ready "$ROOT$AM"; then
            return 0
        fi
        sleep 1
    done
    return 1
}

patches_json() {
    local id out='' enabled=$1
    for id in "${IDS[@]}"; do
        if [[ " $enabled " == *" $id "* ]]; then
            out+=${out:+,}\"$id\":\"${STATE[$id]}\"
        elif [[ "${STATE[$id]:-}" == active ]]; then
            out+=${out:+,}\"$id\":\"active\"
        else
            out+=${out:+,}\"$id\":\"off\"
        fi
    done
    out+=${out:+,}\"free-channel\":\"$CHANNEL_STATE\"
    printf '{%s}' "$out"
}

# What the AM adapter did with free-channel at its last start.
ready_channel() {
    [[ -f "$DIR/local-am-ready" ]] || return 0
    sed -n 's/.*"free_channel":"\([a-z_]*\)".*/\1/p' "$DIR/local-am-ready"
}

# The answering machine's free-channel file as this run wants it.
write_channel() {
    rm -f -- "$DIR/free-channel"
    ((! $1)) || : > "$DIR/free-channel"
}

# The wrapper stays: the adapters start again and the panel takes frames.
wait_adapter() {
    for _ in {1..25}; do
        [[ ! -e "$FLAG" && -f "$DIR/local-am-ready" ]] &&
            grep -q '"home_call":true' "$DIR/local-am-ready" && break
        sleep 1
    done
    [[ ! -e "$FLAG" ]] && grep -q '"home_call":true' "$DIR/local-am-ready" 2>/dev/null &&
        ensure_gui_ready "$RAM_AM"
}

report() {
    local agent=stopped version=''
    agent_pid > /dev/null && agent=running
    [[ ! -f "$DIR/version" ]] || read -r version < "$DIR/version" || true
    say "{\"result\":\"$1\",\"version\":\"$version\",\"boot_id\":\"$(cat "$PROC/sys/kernel/random/boot_id")\",\"manifest\":\"$(file_hash "$DIR/manifest" || true)\",\"agent\":\"$agent\",\"patches\":$(patches_json "$2")}"
}

# Takes back what this run changed; overlays that were active before stay.
undo() {
    local entry target line
    [[ -z "$agent_started" ]] || { kill "$agent_started" 2>/dev/null; rm -f -- "$DIR/agent.pid"; }
    for line in "${rules_now[@]}"; do
        # shellcheck disable=SC2086
        iptables -D INPUT $line 2>/dev/null
        if [[ -f "$DIR/firewall" ]]; then
            grep -Fxv -- "$line" "$DIR/firewall" > "$DIR/.firewall.new"
            mv -f -- "$DIR/.firewall.new" "$DIR/firewall"
        fi
    done
    # The answering machine starts again with the former choice.
    ((! channel_changed)) || write_channel "$channel_had"
    if ((${#mounted_now[@]} || restart_requested)); then
        for entry in "${mounted_now[@]}"; do
            target=${entry%%$'\t'*}
            umount -l "$ROOT$target"
            forget_applied "$target"
        done
        # An overlay made from other numbers comes back with its own.
        for line in "${replaced_now[@]}"; do
            # Without it the station's own file shows, as after Off.
            put_back "$line" || true
        done
        if [[ -n "$restart_list" ]]; then
            for _ in {1..10}; do
                [[ -e "$FLAG" ]] || break
                sleep 1
            done
            ! ours "$AM" || rm -f -- "$DIR/local-am-ready"
            request_restart "$restart_list" || rollback=restart_flag_busy
            if restarts_am "$restart_list" && ours "$AM"; then
                if wait_adapter; then
                    rollback=previous_ready
                else
                    [[ "$rollback" == restart_flag_busy ]] || rollback=unconfirmed
                fi
            elif restarts_am "$restart_list"; then
                if wait_stock; then
                    rollback=stock_ready
                else
                    [[ "$rollback" == restart_flag_busy ]] || rollback=unconfirmed
                fi
            elif wait_flag_taken; then
                rollback=stock_ready
            else
                rollback=unconfirmed
            fi
        else
            rollback=stock_ready
        fi
    fi
    # An unconfirmed way back leaves the watchdog armed: the station reboots.
    [[ "$rollback" == unconfirmed || "$rollback" == restart_flag_busy ]] || disarm_watchdog
}

finish() {
    local result=$?
    trap - EXIT INT TERM
    if ((committed)); then
        exit "$result"
    fi
    set +e
    [[ "$command" != activate ]] || undo
    [[ "$result" != 0 ]] || result=1
    printf '{"error":"%s","step":"%s","rollback":"%s"}\n' \
        "${failure:-failed}" "$step" "$rollback" >&2 2>/dev/null
    exit "$result"
}

# The station's own processes, no rule, no agent; the directory is emptied.
# With keep set, the uploaded release in incoming/ and the lock stay.
take_down() {
    local keep=$1 id target restart need=0
    local -a targets=()
    step=inspect
    prune_applied
    if [[ -f "$DIR/applied" ]]; then
        while IFS=$'\t' read -r id target restart; do
            targets+=("$target")
            if [[ "$restart" != next-start ]]; then
                need=1
                add_restart "$restart"
            fi
        done < "$DIR/applied"
    fi
    if ! no_ram_processes; then
        need=1
        add_restart bt_answering_machine,bt_av_media
    fi
    if ((need)); then
        step=idle
        require_idle
    fi
    step=agent
    stop_agent || die agent_not_stopped
    # The agent kept the Wi-Fi power save off: back to the driver's own state.
    if [[ "$keep" != 1 && -e "$DIR/wifi-power-save-off" ]]; then
        iw dev wlan0 set power_save on > /dev/null 2>&1 || true
    fi
    close_rules
    if ((${#targets[@]})); then
        arm_watchdog
        ((need == 0)) || watchdog_note reboot
        step=unmount
        for target in "${targets[@]}"; do
            umount -l "$ROOT$target"
            forget_applied "$target"
        done
    fi
    if ((need)); then
        [[ -n "$armed" ]] || { arm_watchdog; watchdog_note reboot; }
        step=restart
        for _ in {1..10}; do
            [[ -e "$FLAG" ]] || break
            sleep 1
        done
        request_restart "$restart_list" || die restart_flag_busy
        if restarts_am "$restart_list"; then
            wait_stock || die stock_unconfirmed
        else
            wait_flag_taken || die stock_unconfirmed
        fi
    fi
    step=remove
    disarm_watchdog
    if [[ "$keep" == 1 ]]; then
        find "$DIR" -mindepth 1 -maxdepth 1 ! -name incoming ! -name lock \
            -exec rm -rf -- {} +
    fi
}

do_install() {
    local self name
    step=verify
    check_base
    take_lock
    self=$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
    [[ "$self" == "$DIR/incoming" ]] || die invalid_location
    (cd "$DIR/incoming" && sha256sum --quiet -c manifest) > /dev/null 2>&1 || die damaged_release
    load_patches "$DIR/incoming/patches.conf"
    take_down 1
    step=place
    for name in "$DIR"/incoming/*; do
        mv -f -- "$name" "$DIR/"
    done
    rmdir "$DIR/incoming"
    for name in c3x2-agent c3x2-am-link; do
        [[ ! -f "$DIR/$name" ]] || chmod 700 "$DIR/$name"
    done
    committed=1
    say '{"result":"installed"}'
}

do_deactivate() {
    step=verify
    check_base
    take_lock
    [[ ! -f "$DIR/patches.conf" ]] || load_patches "$DIR/patches.conf"
    take_down 0
    committed=1
    exec 9>&-
    rm -rf -- "$DIR"
    say '{"result":"removed"}'
}

do_activate() {
    local host=${1:-} interface=${2:-} id i version running='' changed=0 boot daemon
    local entry known found line values photo=0 quality=0 qp=0 gop=0 am_on=0 channel_want
    local -a enabled=() removing=() wanted=()
    port=${3:-}
    [[ "$host" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die invalid_host
    [[ "$interface" =~ ^[a-z][a-z0-9]{0,14}$ ]] || die invalid_interface
    [[ "$port" =~ ^[1-9][0-9]{0,4}$ ]] && ((port <= 65535)) || die invalid_port
    shift 3
    for id in "$@"; do
        values=''
        if [[ "$id" == *=* ]]; then
            values=${id#*=}
            id=${id%%=*}
            [[ "$values" =~ ^[0-9]{1,3}(,[0-9]{1,3}){0,7}$ ]] || die invalid_values
        fi
        if [[ "$id" == free-channel ]]; then
            [[ -z "$values" && "$channel" == 0 ]] || die invalid_values
            channel=1
            continue
        fi
        if [[ "$id" == photo-delay ]]; then
            [[ "$values" =~ ^[1-4]$ && "$photo" == 0 ]] || die invalid_values
            photo=$values
            continue
        fi
        case "$id" in
            photo-quality|video-qp|video-gop)
                [[ "$values" =~ ^[1-9][0-9]?$ ]] || die invalid_values
                case "$id" in
                    photo-quality) ((quality == 0 && values >= 50 && values <= 95)) || die invalid_values; quality=$values ;;
                    video-qp) ((qp == 0 && values >= 24 && values <= 48)) || die invalid_values; qp=$values ;;
                    video-gop) ((gop == 0 && values <= 30)) || die invalid_values; gop=$values ;;
                esac
                continue ;;
        esac
        enabled+=("$id")
        [[ -z "$id" ]] || VALUES[$id]=$values
    done

    [[ "$photo$quality$qp$gop$channel" == 00000 || " ${enabled[*]} " == *" original-am "* ]] ||
        die invalid_values
    step=verify
    check_base
    take_lock
    [[ "$(cd -P -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)" == "$DIR" ]] || die invalid_location
    (cd "$DIR" && sha256sum --quiet -c manifest) > /dev/null 2>&1 || die damaged_release
    read -r version < "$DIR/version" || die damaged_release
    [[ "$("$DIR/c3x2-agent" --version 2>/dev/null)" == "$version" ]] || die damaged_release
    if [[ -f "$DIR/config.json.new" ]]; then
        "$DIR/c3x2-agent" --check-config "$DIR/config.json.new" > /dev/null 2>&1 || die invalid_config
        cmp -s -- "$DIR/config.json.new" "$DIR/config.json" 2>/dev/null || changed=1
    else
        [[ -f "$DIR/config.json" ]] || die invalid_config
    fi
    load_patches "$DIR/patches.conf"
    for id in "${enabled[@]}"; do
        found=0
        for known in "${IDS[@]}"; do
            [[ "$known" != "$id" ]] || found=1
        done
        ((found)) || die unknown_patch
    done
    for i in "${!P_ID[@]}"; do
        id=${P_ID[$i]}
        [[ " ${enabled[*]} " == *" $id "* ]] || continue
        # Numbers belong to a values entry, and to no other.
        [[ "${P_KIND[$i]}" == values && -n "${VALUES[$id]}" ||
           "${P_KIND[$i]}" != values && -z "${VALUES[$id]}" ]] || die invalid_values
    done

    step=inspect
    prune_applied
    for id in "${IDS[@]}"; do
        if [[ " ${enabled[*]} " == *" $id "* ]]; then
            classify "$id" 1
            [[ "${STATE[$id]}" != skipped:partial_mount ]] || removing+=("$id")
            if [[ "${STATE[$id]}" == active ]] && other_values "$id"; then
                removing+=("$id")
            fi
        else
            classify "$id" 0
            [[ "${STATE[$id]}" != active && "${STATE[$id]}" != skipped:partial_mount ]] ||
                removing+=("$id")
        fi
    done
    for i in "${!P_ID[@]}"; do
        id=${P_ID[$i]}
        if [[ " ${removing[*]} " == *" $id "* ]]; then
            ! applied_has "$id" "${P_TARGET[$i]}" || add_restart "${P_RESTART[$i]}"
        elif [[ "${STATE[$id]}" == ready ]]; then
            add_restart "${P_RESTART[$i]}"
        fi
    done
    # free-channel follows the wrapper: it is kept only while original-am
    # stays or comes. Only a change while the wrapper stays needs a restart
    # of its own.
    [[ ! -e "$DIR/free-channel" ]] || channel_had=1
    if [[ " ${removing[*]} " != *" original-am "* &&
          ( "${STATE[original-am]:-}" == active || "${STATE[original-am]:-}" == ready ) ]]; then
        am_on=1
    fi
    channel_want=$((channel && am_on))
    if ((channel_want != channel_had)) && [[ "${STATE[original-am]:-}" == active ]] && ((am_on)); then
        for i in "${!P_ID[@]}"; do
            [[ "${P_ID[$i]}" != original-am ]] || add_restart "${P_RESTART[$i]}"
        done
    fi
    if [[ -n "$restart_list" ]]; then
        step=idle
        require_idle
    fi
    running=$(agent_pid) || running=''
    if [[ -z "$running" ]] && port_busy "$port"; then
        die port_busy
    fi
    boot=$(cat "$PROC/sys/kernel/random/boot_id")
    daemon=$(pidof bt_daemon 2>/dev/null || true)

    # From here on the station is changed; finish() takes it back on failure.
    # Home Assistant alone gets the agent's port and the media.
    # Rules for an address it no longer has go.
    step=firewall
    wanted=("-i $interface -s $host/32 -p tcp --dport $port -j ACCEPT"
        "-i $interface -s $host/32 -p udp -j ACCEPT")
    if [[ -f "$DIR/firewall" ]]; then
        while read -r line; do
            [[ -n "$line" && "$line" != "${wanted[0]}" && "$line" != "${wanted[1]}" ]] || continue
            # shellcheck disable=SC2086
            iptables -D INPUT $line 2>/dev/null || true
            grep -Fxv -- "$line" "$DIR/firewall" > "$DIR/.firewall.new" || true
            mv -f -- "$DIR/.firewall.new" "$DIR/firewall"
        done < <(cat -- "$DIR/firewall")
    fi
    for line in "${wanted[@]}"; do
        # shellcheck disable=SC2086
        open_rule $line
    done
    arm_watchdog
    [[ -z "$restart_list" ]] || watchdog_note reboot
    if [[ -n "$running" ]] && { [[ -n "$restart_list" ]] || ((changed)); }; then
        step=agent_stop
        stop_agent || die agent_not_stopped
        running=''
    fi
    step=unmount
    for i in "${!P_ID[@]}"; do
        id=${P_ID[$i]}
        [[ " ${removing[*]} " == *" $id "* ]] || continue
        if applied_has "$id" "${P_TARGET[$i]}"; then
            if [[ "${STATE[$id]}" == active && "${P_KIND[$i]}" == values &&
                " ${enabled[*]} " == *" $id "* ]]; then
                keep_previous "$i" || die previous_not_kept
            fi
            umount -l "$ROOT${P_TARGET[$i]}"
            forget_applied "${P_TARGET[$i]}"
            restart_requested=1
        fi
        if [[ " ${enabled[*]} " != *" $id "* ]]; then
            STATE[$id]=off
        elif [[ "${STATE[$id]}" == active ]]; then
            # The file shows through again: cover it with the new numbers.
            classify "$id" 1
        fi
    done
    step=mount
    for i in "${!P_ID[@]}"; do
        id=${P_ID[$i]}
        [[ "${STATE[$id]}" == ready ]] || continue
        record_applied "$id" "${P_TARGET[$i]}" "${P_RESTART[$i]}"
        mounted_now+=("${P_TARGET[$i]}"$'\t'"$id")
        [[ "${P_RESTART[$i]}" != next-start ]] || watchdog_note "umount $ROOT${P_TARGET[$i]}"
        mount --bind "${SOURCE[$i]}" "$ROOT${P_TARGET[$i]}"
        # The path must now show exactly the verified replacement.
        cmp -s -- "${SOURCE[$i]}" "$ROOT${P_TARGET[$i]}" || die mount_mismatch
    done
    if ((channel_want != channel_had)); then
        step=channel
        channel_changed=1
        write_channel "$channel_want"
    fi
    if [[ -n "$restart_list" ]]; then
        step=restart
        rm -f -- "$DIR/local-am-ready"
        request_restart "$restart_list" || die restart_flag_busy
        restart_requested=1
        step=ready
        if restarts_am "$restart_list"; then
            if ours "$AM"; then
                for _ in {1..25}; do
                    [[ ! -e "$FLAG" && -f "$DIR/local-am-ready" ]] &&
                        grep -q '"home_call":true' "$DIR/local-am-ready" && break
                    sleep 1
                done
                [[ ! -e "$FLAG" ]] && grep -q '"home_call":true' "$DIR/local-am-ready" ||
                    die adapters_not_ready
                ensure_gui_ready "$RAM_AM" || die gui_not_ready
            else
                wait_stock || die stock_unconfirmed
            fi
        else
            wait_flag_taken || die restart_not_taken
        fi
    fi
    for entry in "${mounted_now[@]}"; do
        STATE[${entry##*$'\t'}]=active
    done

    step=agent
    [[ ! -f "$DIR/config.json.new" ]] || mv -f -- "$DIR/config.json.new" "$DIR/config.json"
    chmod 600 "$DIR/config.json"
    if [[ -z "$running" ]]; then
        nohup "$DIR/c3x2-agent" --config "$DIR/config.json" < /dev/null \
            > /dev/null 2>&1 8>&- 9>&- &
        agent_started=$!
        printf '%s\n' "$agent_started" > "$DIR/agent.pid"
    fi
    step=health
    found=0
    for _ in {1..12}; do
        if api health | grep -q "\"version\":\"$version\",\"broker\":true" &&
            { ! ours "$AM" ||
                api capabilities | grep -q '"original_am_home_call_v1"'; }; then
            found=1
            break
        fi
        sleep 1
    done
    ((found)) || die agent_not_healthy
    [[ "$(cat "$PROC/sys/kernel/random/boot_id")" == "$boot" ]] || die boot_changed
    [[ "$(pidof bt_daemon 2>/dev/null || true)" == "$daemon" ]] || die daemon_changed
    if ((quality || qp || gop)); then
        printf '{"quality":%s,"qp":%s,"gop":%s}\n' "$quality" "$qp" "$gop" > "$DIR/.encoder.new"
        mv -Tf -- "$DIR/.encoder.new" "$DIR/encoder.json"
    else
        rm -f -- "$DIR/encoder.json"
    fi
    if ((photo)); then
        printf '{"seconds":%s}\n' "$photo" > "$DIR/.photo-delay.new"
        mv -Tf -- "$DIR/.photo-delay.new" "$DIR/photo-delay.json"
    else
        rm -f -- "$DIR/photo-delay.json"
    fi
    for line in "${replaced_now[@]}"; do
        rm -f -- "$DIR/generated/.${P_ID[$line]}.${P_TARGET[$line]##*/}.previous" \
            "$DIR/generated/.${P_ID[$line]}.values.previous"
    done
    # Without a wrapper overlay nothing starts the RAM copies any more.
    if stock_unused; then
        rm -rf -- "$DIR/stock"
    fi
    if ((channel && ! channel_want)); then
        CHANNEL_STATE=skipped:original_am_inactive
    elif ((channel)); then
        case "$(ready_channel)" in
        free) CHANNEL_STATE=active ;;
        anchor_mismatch) CHANNEL_STATE=skipped:anchor_mismatch ;;
        *) CHANNEL_STATE=skipped:not_applied ;;
        esac
    fi
    committed=1
    disarm_watchdog
    report active "${enabled[*]}"
}

trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# A lost SSH connection must not stop a run half way; it verifies itself.
trap '' HUP PIPE
# call_state, sound_closed and station_idle, shared with HA's display scripts.
. "$(dirname -- "${BASH_SOURCE[0]}")/station-idle.sh" || die damaged_release

case "$command" in
install)
    [[ $# == 1 ]] || die invalid_arguments
    do_install
    ;;
activate)
    [[ $# -ge 4 ]] || die invalid_arguments
    shift
    do_activate "$@"
    ;;
deactivate)
    [[ $# == 1 ]] || die invalid_arguments
    do_deactivate
    ;;
*)
    die invalid_command
    ;;
esac
