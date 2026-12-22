# The session owns only its read-only mounts and its private scratch area.
trap '' HUP PIPE
PROC=/proc
flag=/var/tmp/flags/RESTART_SIGNAL_FLAG
agent=/var/volatile/c3x2-agent
guard=/var/volatile/c3x2-bootguard
protected() {
    [[ "$cfg" -ef "$guard/display" && $(cat "$guard/active") == full &&
       $(stat -f -c %T "$cfg") == tmpfs && $(stat -f -c %T /run) == tmpfs &&
       $(stat -f -c %T "$agent") == tmpfs && $(stat -Lc %d /run) == "$(stat -c %d "${flag%/*}")" ]] &&
    awk 'END {exit NR!=1}' /proc/swaps &&
    awk '/^MemAvailable:/ {ok=$2>=80000} END {exit !ok}' /proc/meminfo
}
busy() { echo BUSY; exit 75; }
protected || busy
# Avoid building the display copy during playback. Recheck under lock below.
sound_closed || busy
[[ ( $shortcut == 0 || -S "$socket" ) && ! -e "$flag" ]] || busy
mkdir -m 700 "$d" || busy
cd "$d"
cleanup() {
    rm -f selected launcher candidate.so modules favourites request controller controller-sent baseline renew attached window.sock call.sock
    cd /
    rmdir "$d"
}
trap cleanup EXIT
sha() { echo "$1  $2" | sha256sum -c - >/dev/null; }
receive() {
    timeout 25 head -c "$2" > "$1"
    sha "$3" "$1"
}
receive launcher "$launcher_size" "$launcher_sha"
range_matches() {
    local actual
    actual=$(set -o pipefail; dd if=candidate.so bs=1 skip="$1" count="$2" 2>/dev/null | sha256sum) || return 1
    [[ ${actual%% *} == "$3" ]]
}
# A dash names a range that only the whole-file sums cover.
range_is() { [[ "$3" == - ]] || range_matches "$@"; }
build_display() {
    local pos length source skip before after
    sha "$input_sha" "$app" || return 1
    cp "$app" candidate.so || return 1
    while read -r pos length source skip before after; do
        range_is "$pos" "$length" "$before" || return 1
        [[ "$source" == input || "$source" == launcher ]] || return 1
        if [[ "$source" == input ]]; then source=$app; fi
        dd if="$source" of=candidate.so bs=1 skip="$skip" seek="$pos" count="$length" conv=notrunc 2>/dev/null || return 1
        range_is "$pos" "$length" "$after" || return 1
    done <<< "$ranges"
    sha "$candidate_sha" candidate.so
}
build_display
dest=("$app")
src=(candidate.so)
originals=("$input_sha")
if ((shortcut)); then
    receive modules "$modules_size" "$modules_sha"
    receive favourites "$favourites_size" "$favourites_sha"
    if ((repair)); then receive baseline "$baseline_size" "$baseline_sha"; fi
    if [[ -n ${selectors:-} ]]; then
        receive selected "$((launcher_size-24))" "$selectors"
        start=0
        while read -r pos length source skip before after; do
            if [[ "$source" == launcher && $skip == 0 ]]; then start=$pos; break; fi
        done <<< "$ranges"
        ((start > 0))
        for at in 28 36; do
            dd if=selected of=candidate.so bs=1 skip="$at" seek="$((start+at))" count=4 conv=notrunc 2>/dev/null
        done
        range_matches "$start" "$((launcher_size-24))" "$selectors"
        rm -f selected
    fi
    printf '%s\n' bt_answering_machine >controller
    dest+=("$cfg/47/mymodules" "$cfg/0/gui_favourites.json")
    src+=(modules favourites)
    originals+=("$modules" "$favourites")
fi
exec 9>"$agent/lock"
flock -n 9 || busy
# The agent holds this lock while a session of its own is open, so no restart
# of the answering machine or display starts under it.
locked() {
    local status
    exec 7>>"$agent/restart.lock" || return 75
    flock -n 7 || { exec 7>&-; return 75; }
    "$@"
    status=$?
    exec 7>&-
    return "$status"
}
marker=$d/active
original() {
    for i in "${!dest[@]}"; do
        [[ -f ${dest[i]} && ! -L ${dest[i]} ]] || return 1
        ! mountpoint -q "${dest[i]}" || return 1
        sha "${originals[i]}" "${dest[i]}" || return 1
    done
}
mapping_key() {
 local major minor inode
 read -r major minor inode < <(stat -c '%Hd %Ld %i' "$1")
 printf '%02x:%02x/%s\n' "$major" "$minor" "$inode"
}
gui() {
 local pid pp grand
 pid=$(pidof homescreen) && [[ $pid =~ ^[0-9]+$ ]] || return 1
 pp=$(awk '/^PPid:/{print $2}' "/proc/$pid/status") || return 1
 grand=$(awk '/^PPid:/{print $2}' "/proc/$pp/status") || return 1
 [[ $(cat "/proc/$pp/comm") = gui-c300xii && $(cat "/proc/$grand/comm") = bt_daemon ]] || return 1
 awk -v key="$1" '($4 "/" $5)==key && $2~/x/ && ($6~/\/libapp\.so$/ || $6~/\/candidate\.so$/) {ok=1} END{exit !ok}' "/proc/$pid/maps" || return 1
 echo "$pid"
}
am() {
 local p exe
 for p in $(pidof bt_answering_machine); do
  exe=$(readlink "/proc/$p/exe") || continue
  if [[ $shortcut == 0 && $exe == /home/bticino/bin/bt_answering_machine ]] && sha 44b0ef1fb3fd45ac5063b216235bdb0d37053b9fa126bef1ad9a5987315d75e7 "/proc/$p/exe"; then echo "$p";return;fi
  if [[ $exe == /var/volatile/c3x2-agent/stock/bt_answering_machine ]]; then echo "$p";return;fi
 done
 return 1
}
# Match the full set of module IDs. A missing reply is never an empty inventory.
inventory() {
    local id reply sum
    read -r id < /proc/sys/kernel/random/uuid || return 1
    reply=$(timeout 5 mosquitto_rr -h 127.0.0.1 -p 60000 -t vde.getModules \
        -e "vde.getModules.$id" -W 4 -m \
        "{\"id\":\"$id\",\"jsonrpc\":\"2.0\",\"method\":\"vde.getModules\"}") || return 1
    [[ $reply == *"\"id\":\"$id\""* && $reply == *'"result":['* && $reply == *']'* ]] || return 1
    sum=$(set -o pipefail; grep -oE '"id":"[0-9a-fA-F]{6}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"' <<< "$reply" |
        cut -d '"' -f4 | LC_ALL=C sort | sha256sum) || return 1
    printf '%s\n' "${sum%% *}"
}
sync_controller() {
    local expected=$1 current old pid attempt
    [[ ! -e "$flag" ]] || return 75
    current=$(inventory) || return 75
    [[ $current != "$expected" ]] || return 0
    [[ $current == "$base_inventory" || $current == "$panel_inventory" ]] || return 1
    old=$(am) || return 75
    [[ ! -e "$d/controller-sent" ]] || return 75
    station_idle && sound_closed || return 75
    ln -T "$d/controller" "$flag" || return 75
    : > "$d/controller-sent"
    for ((attempt=0;attempt<30;attempt++)); do
        if [[ ! -e "$flag" ]] && pid=$(am) && [[ $pid != "$old" ]] &&
            [[ $(inventory) == "$expected" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
repair_base() {
    local path=${dest[2]}
    [[ "$path" -ef "$guard/display/0/gui_favourites.json" && ! -L "$path" &&
        $(stat -f -c %T "$path") == tmpfs ]] || return 1
    sha "$favourites" "$path" || return 1
    sha "$baseline_sha" baseline || return 1
    chown --reference="$path" baseline || return 1
    chmod --reference="$path" baseline || return 1
    # The scratch area and the settings tree can be different tmpfs mounts.
    local temp
    temp=$(mktemp "$path.XXXXXX") || return 1
    if ! cp -p baseline "$temp" || ! sha "$baseline_sha" "$temp" ||
        ! sha "$favourites" "$path" || ! mv -T "$temp" "$path"; then
        rm -f "$temp"
        return 1
    fi
    originals[2]=$baseline_sha
}
restart_display() {
    local expected=$1 old pid
    old=$(pidof homescreen || :)
    # Keep display requests separate from inventory changes.
    station_idle && sound_closed || return 75
    ln -T "$d/request" "$flag" || return 1
    reload=1
    for ((k=0;k<45;k++)); do
        if [[ ! -e "$flag" ]] && pid=$(gui "$expected") &&
           [[ $pid != "$old" ]]; then
            return 0
        fi
        sleep 1
    done
    return 1
}
restore() {
    local failed=
    trap - EXIT
    # Keep the protected GUI in place until the first inventory is live.
    set +e
    rm -f "$marker"
    trap '' TERM INT
    flock 9
    if ((reload)) || [[ -e "$d/controller-sent" ]]; then
        until [[ ! -e "$flag" ]] && station_idle; do flock -u 9; sleep 5; flock 9; done
    fi
    if ((shortcut)) && [[ ${dest[1]} -ef modules ]]; then
        umount "${dest[1]}" && sha "$modules" "${dest[1]}" || { echo FAILED; exit 1; }
        rm -f "$d/controller-sent"
        local delay=5
        while ! locked sync_controller "$base_inventory"; do
            flock -u 9
            sleep "$delay"
            if ((delay<60)); then delay=$((delay*2)); fi
            flock 9
            sha "$modules" "${dest[1]}" || { echo FAILED; exit 1; }
        done
    fi
    for ((i=${#dest[@]}-1;i>=0;i--)); do
        if [[ ${dest[i]} -ef ${src[i]} ]]; then umount -l "${dest[i]}" || failed=1; fi
    done
    original || failed=1
    if ((reload)); then
        while true; do
            locked restart_display "$default_mapping" && break
            if (( $? != 75 )); then failed=1; break; fi
            flock -u 9
            sleep 5
            flock 9
        done
    fi
    cleanup || failed=1
    if [[ $failed ]]; then echo FAILED; exit 1; fi
    echo "RESTORED${reason:+ $reason}"
}
original
default_mapping=$(mapping_key "$app")
patch_mapping=$(mapping_key candidate.so)
gui "$default_mapping" >/dev/null || busy
am >/dev/null || busy
printf '%s\n' gui-c300xii >request
station_idle || busy
protected || busy
[[ ( $shortcut == 0 || -S "$socket" ) && ! -e "$flag" ]] || busy
original
if ((shortcut && repair)); then repair_base; fi
reload=0
trap restore EXIT
trap 'exit 1' TERM INT
for i in "${!dest[@]}"; do
    mount --bind "${src[i]}" "${dest[i]}"
    mount -o remount,bind,ro "${src[i]}" "${dest[i]}"
    [[ ${dest[i]} -ef ${src[i]} ]]
done
if ((shortcut)); then
    locked sync_controller "$panel_inventory" || { if (( $? == 75 )); then busy; fi; exit 1; }
fi
locked restart_display "$patch_mapping" || {
    if (( $? == 75 )); then busy; fi
    exit 1
}
flock -u 9
touch "$marker"
echo ACTIVE
# HA renews the lease every 20 s. The display check runs on its own clock,
# at most once in 20 s, whatever arrives in between.
display_ok() {
    gui "$patch_mapping" >/dev/null && return 0
    sleep 1
    gui "$patch_mapping" >/dev/null
}
# The first process keeps sole ownership of the mounts. A replacement
# channel must match this entry and layout and receive its own acknowledgement.
handover() {
    local until=$1 line token= current= next kind
    mkfifo -m 600 renew || return 1
    exec 8<>renew
    local remaining
    while (( (remaining=until-SECONDS) > 0 )); do
        if ! IFS= read -r -t "$remaining" -u 8 line; then
            [[ -S window.sock && -f active ]] || break
            if flock -n active true; then break; fi
            display_ok || break
            current=
            rm -f attached
            until=$((SECONDS+20))
            continue
        fi
        if [[ -z $current && $line =~ ^claim\ ([a-f0-9]{64}[.][a-f0-9]{64})\ ([a-f0-9]{32})$ ]]; then
            [[ ${BASH_REMATCH[1]%%.*} == "${owner%%.*}" ]] || continue
            # A changed shortcut needs fresh mounts. Do not renew the old layout.
            [[ ${BASH_REMATCH[1]} == "$owner" ]] || { reason=; break; }
            token=${BASH_REMATCH[2]}
            display_ok || { reason=display; break; }
            if ((shortcut)); then
                [[ ( -S "$socket" || -S window.sock ) && $(inventory) == "$panel_inventory" ]] || break
            fi
            for next in "${!dest[@]}"; do
                [[ ${dest[next]} -ef ${src[next]} ]] || return 1
            done
            current=$token
            printf '%s\n' "$current" >attached
        elif [[ -n $current && $line == "$current "* ]]; then
            kind=${line#* }
            case "$kind" in
                stop) reason=; break ;;
                closed|restart) current=; rm -f attached ;;
                keep) display_ok || { reason=display; break; } ;;
                *) continue ;;
            esac
        else
            continue
        fi
        until=$((SECONDS+180))
    done
    exec 8>&-
}
checked=$SECONDS
until=$((SECONDS+180))
while true; do
    if IFS= read -r -t 180 message; then
        case "$message" in
            keep) until=$((SECONDS+180)) ;;
            restart) reason=closed; until=$((SECONDS+180)); break ;;
            *) break ;;
        esac
    else
        if (( $? > 128 )); then reason=timeout; else reason=closed; fi
        break
    fi
    ((SECONDS - checked >= 20)) || continue
    checked=$SECONDS
    display_ok || { reason=display; break; }
done
if [[ ${reason:-} == timeout && -S window.sock ]]; then
    reason=closed
    until=$((SECONDS+20))
fi
if [[ ${reason:-} == closed && $owner && $SECONDS -lt $until ]]; then
    handover "$until" || :
fi
