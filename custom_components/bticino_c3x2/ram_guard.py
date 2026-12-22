"""Boot-scoped station configuration copy shared by the installer and panel."""

from collections.abc import Mapping
from shlex import quote

# The first mode is the default.
RECORDINGS = "visitor_recording_storage"
MODES = ("device", "ram_empty", "ram_copy")
# Folders that stay on the station's own storage unless their option is off.
KEPT = {
    "wifi_settings_on_device": "72/connman",
    "station_logs_on_device": "70",
}


# A private, size-limited copy covers atomic replacements and sibling files.
# Restrict only the copying process. The parent must still be able to
# publish the completed RAM view without changing the original USB mount.
_COPY_TREE = """
cp -a --sparse=always --reflink=never "$cfg/." "$d/display/"
"""

_COPY_CONFIG = (
    """
set -eu
cfg=$1
d=$2
keep=$3
gui_file=$cfg/0/gui_settings.json
mount --make-rprivate /
test -f "$cfg/usbkey" && test ! -L "$cfg/usbkey" || exit 1
test -d "$cfg/usbkey_dir" && test ! -L "$cfg/usbkey_dir" || exit 1
mountpoint -q "$cfg/usbkey_dir"
awk -v p="$cfg" 'index($5,p "/")==1 && $5!=p "/usbkey_dir" {exit 1}' /proc/self/mountinfo || exit 1
# Copy only empty mount targets, including for the image file.
: > "$d/blank"
mount --bind "$d/blank" "$cfg/usbkey"
mount --bind "$d/empty" "$cfg/usbkey_dir"
# Mask the archive and the kept folders only in this private copy namespace,
# before sizing or copying.
for part in 47/messages $keep; do
    if test -d "$cfg/$part"; then
        mount --bind "$d/empty" "$cfg/$part"
    fi
done
if test -f "$d/empty-backup"; then
    mount --bind "$d/empty" "$cfg/95/persistent" || exit 1
fi
links=$(find "$cfg" ! -type d ! -type f -print) || exit 1
if test -n "$links"; then
    test "$links" = "$cfg/72/connman/localtime" && test -L "$links" || exit 1
    case "$(realpath "$links")" in /usr/share/zoneinfo/*) ;; *) exit 1 ;; esac
fi
for f in "$gui_file" "$cfg/0/gui_favourites.json" "$cfg/47/mymodules"; do
    test -f "$f" && test ! -L "$f" || exit 1
done
usage=$(du -sk "$cfg") || exit 1
test "${usage%%[!0-9]*}" -le 49152 || exit 1
# 48 MiB configuration, 64 MiB recording archive and 16 MiB left over.
awk '/^MemAvailable:/ {ok=$2>=131072} END {exit !ok}' /proc/meminfo || exit 1
sha256sum "$gui_file" "$cfg/0/gui_favourites.json" "$cfg/47/mymodules" > "$d/settings.sha256" || exit 1
"""
    + _COPY_TREE
)

_STORAGE_CHECK = """
device_storage() {
    local filesystem
    filesystem=$(stat -f -c %T "$1") || return 1
    test -n "$filesystem" && test "$filesystem" != tmpfs
}
"""

_ARCHIVE_CHECK = """
archive_ready() {
    archive=$cfg/47/messages
    mountpoint -q "$archive" || return 1
    test "$archive" -ef "$d/display/47/messages" || return 1
    test "$(stat -c '%d:%i' "$archive")" = "$(cat "$d/archive-id")" || return 1
    case "$(cat "$d/archive-mode")" in
        ram_empty|ram_copy) test "$(stat -f -c %T "$archive")" = tmpfs ;;
        device) device_storage "$archive" ;;
        *) return 1 ;;
    esac
}
"""

_ARCHIVE = (
    """
prepare_archive() {
    src=$cfg/47/messages
    dst=$d/display/47/messages
    test ! -L "$src" && test ! -L "$dst" || return 1
    test -d "$cfg/47" && test ! -L "$cfg/47" || return 1
    if test ! -d "$src"; then
        test ! -e "$src" && test "$storage" != device || return 1
        mkdir "$dst" || return 1
        src=$cfg/47
    fi
    test -d "$dst" || return 1
    case "$storage" in
        device)
            other=$(find "$src" ! -type d ! -type f -print) || return 1
            test -z "$other" || return 1
            device_storage "$src" || return 1
            mount --bind "$src" "$dst" || return 1
            test "$src" -ef "$dst" || return 1 ;;
        ram_empty|ram_copy)
            mount -t tmpfs -o size=64m,nosuid,nodev,noexec,mode=0700 tmpfs "$dst" || return 1
            if test "$storage" = ram_copy && test "$src" != "$cfg/47"; then
                other=$(find "$src" ! -type d ! -type f -print) || return 1
                test -z "$other" || return 1
                cp -a --sparse=always --reflink=never "$src/." "$dst/" || return 1
            fi
            chown --reference="$src" "$dst" || return 1
            chmod --reference="$src" "$dst" || return 1 ;;
        *) return 1 ;;
    esac
    stat -c '%d:%i' "$dst" > "$d/archive-id" || return 1
    printf '%s' "$storage" > "$d/archive-mode"
}
"""
    + _ARCHIVE_CHECK
)

_USB_CHECK = """
visible_mount_id() {
    awk '$1=="mnt_id:" {print $2; found=1} END {exit !found}' /proc/self/fdinfo/7 7< "$1"
}
usb_readonly() {
    # Covered mounts share the same path. Check the visible mount and its exact parent.
    local parent_id child_id root=${2:-${1%/*}}
    parent_id=$(visible_mount_id "$root") || return 1
    child_id=$(visible_mount_id "$1") || return 1
    awk -v p="$1" -v root="$root" -v parent="$parent_id" -v child="$child_id" '
    $1 == parent && $5 == root && / - tmpfs / {ram=1}
    $1 == child && $2 == parent && $5 == p {
        opts = "," $6 ","
        safe = opts ~ /,ro,/ && opts ~ /,noatime,/
    }
    END {exit !(ram && safe)}' /proc/self/mountinfo
}
usb_ready() {
    for part in usbkey usbkey_dir; do
        test "$cfg/$part" -ef "$d/display/$part" || return 1
        usb_readonly "$d/display/$part" && usb_readonly "$cfg/$part" || return 1
    done
}
"""

_USB = (
    """
prepare_usb() {
    test -f "$cfg/usbkey" && test ! -s "$d/display/usbkey" || return 1
    mountpoint -q "$cfg/usbkey_dir" || return 1
    for part in usbkey usbkey_dir; do
        src=$cfg/$part
        dst=$d/display/$part
        test ! -L "$src" && test ! -L "$dst" || return 1
        mount --bind "$src" "$dst" || return 1
        mount -o remount,bind,ro,noatime "$dst" || return 1
        test "$src" -ef "$dst" && usb_readonly "$dst" || return 1
    done
}
usb_release() {
    for part in usbkey usbkey_dir; do
        if awk -v p="$1/$part" '$5==p {found=1} END {exit !found}' /proc/self/mountinfo; then
            umount "$1/$part" || return 1
        fi
    done
}
"""
    + _USB_CHECK
)

_KEEP_CHECK = """
kept_parts() { cat "$d/kept" 2>/dev/null || :; }
kept_ready() {
    for part in $(kept_parts); do
        mountpoint -q "$cfg/$part" || return 1
        test "$cfg/$part" -ef "$d/display/$part" || return 1
        device_storage "$cfg/$part" || return 1
    done
}
"""

_KEEP = (
    """
prepare_kept() {
    for part in $keep; do
        test -d "$cfg/$part" || continue
        echo "$part" >> "$d/kept" || return 1
        test ! -L "$cfg/$part" && test -d "$d/display/$part" || return 1
        mount --bind "$cfg/$part" "$d/display/$part" || return 1
    done
}
kept_release() {
    for part in $(kept_parts); do
        if mountpoint -q "$1/$part"; then umount "$1/$part" || return 1; fi
    done
}
"""
    + _KEEP_CHECK
)

_BACKUP_CHECK = """
backup_empty() {
    local entries
    entries=$(ls -A "$1") && test -z "$entries"
}
backup_ready() {
    local path=$1/95/persistent device
    device=$(stat -c %d "$1") || return 1
    test -n "$device" || return 1
    test "$(stat -c %d "$1/95")" = "$device" || return 1
    if test ! -f "$d/empty-backup"; then
        test "$(stat -c %d "$path")" = "$device"
        return
    fi
    test "$path" -ef "$d/empty" && backup_empty "$path" &&
    test "$(stat -f -c %T "$path")" = tmpfs && usb_readonly "$path" "$1"
}
"""

_BACKUP = (
    """
backup_in_use() {
    local dir=$cfg/95/persistent work=/var/tmp/persistent pid fd special
    test -d "$dir" && test ! -L "$cfg/95" && test ! -L "$dir" || return 1
    test -d "$work" && test ! -L "$work" && test "$(stat -f -c %T "$work")" = tmpfs || return 1
    test "$(sha256sum /home/bticino/bt_netatmo/persistent-sync.sh | cut -d ' ' -f1)" = 0b1ad83a29abb5aa18415f6d44a7f093dcd766d145efcb98c2c11b3218bfc89b || return 1
    pid=$(pidof bt_netatmo) || return 1
    case "$pid" in ''|*[!0-9]*) return 1 ;; esac
    test -f "$work/external_flash.v1" && test ! -L "$work/external_flash.v1" || return 1
    test -f "$dir/external_flash.v1" && test ! -L "$dir/external_flash.v1" || return 1
    test "$(stat -c %s "$work/external_flash.v1")" = 8388608 || return 1
    for fd in /proc/"$pid"/fd/*; do
        if test "$fd" -ef "$work/external_flash.v1"; then
            special=$(find "$dir" "$work" ! -type d ! -type f -print) || return 1
            test -z "$special" || return 1
            diff -qr "$dir" "$work" >/dev/null 2>&1
            return
        fi
    done
    return 1
}
prepare_backup() {
    local dst=$d/display/95/persistent
    test -f "$d/empty-backup" || return 0
    test -d "$dst" && test ! -L "$dst" && test ! -L "$d/display/95" || return 1
    backup_empty "$dst" || return 1
    mount --bind "$d/empty" "$dst" || return 1
    mount -o remount,bind,ro,noatime "$dst" || return 1
    backup_ready "$d/display"
}
backup_release() {
    local path=$1/95/persistent
    if test -f "$d/empty-backup" && mountpoint -q "$path"; then
        test "$path" -ef "$d/empty" && umount "$path" || return 1
    fi
}
"""
    + _BACKUP_CHECK
)

CONFIG_SHADOW = (
    _STORAGE_CHECK
    + _ARCHIVE
    + _KEEP
    + _USB
    + _BACKUP
    + """
cfg=/home/bticino/cfg/extra
gui_file=$cfg/0/gui_settings.json
storage=ram_empty
keep=
config_prepare() {
    test "$(stat -f -c %T "$d")" = tmpfs || return 1
    test -d "$cfg" && test ! -L "$cfg" || return 1
    test ! -e "$d/display" || return 1
    awk 'END {exit NR!=1}' /proc/swaps || return 1
    test ! -L "$cfg/47" && test ! -L "$cfg/47/messages" || return 1
    mkdir "$d/display" "$d/empty" || return 1
    mount -t tmpfs -o size=48m,nosuid,nodev,mode=0700 tmpfs "$d/display" || return 1
    if backup_in_use; then
        : > "$d/empty-backup" || return 1
    fi
    unshare -m /bin/sh -c """
    + quote(_COPY_CONFIG)
    + """ copy "$cfg" "$d" "$keep" || return 1
    cmp "$gui_file" "$d/display/0/gui_settings.json" || return 1
    sha256sum -c "$d/settings.sha256" || return 1
    df -Pk "$d/display" | awk 'NR==2 {ok=$4>=16384} END {exit !ok}' || return 1
    prepare_backup || return 1
    prepare_archive || return 1
    prepare_usb || return 1
    prepare_kept || return 1
    mount --rbind "$d/display" "$cfg" || return 1
    backup_ready "$cfg" || return 1
    archive_ready || return 1
    usb_ready || return 1
    kept_ready || return 1
    test "$cfg" -ef "$d/display" || return 1
    sha256sum -c "$d/settings.sha256"
}
config_release() {
    if test "$cfg" -ef "$d/display"; then
        if mountpoint -q "$cfg/47/messages"; then
            umount "$cfg/47/messages" || return 1
        fi
        backup_release "$cfg" || return 1
        usb_release "$cfg" || return 1
        kept_release "$cfg" || return 1
        umount "$cfg" || return 1
    fi
    if mountpoint -q "$d/display/47/messages"; then
        umount "$d/display/47/messages" || return 1
    fi
    backup_release "$d/display" || return 1
    rm -f "$d/empty-backup"
    usb_release "$d/display" || return 1
    kept_release "$d/display" || return 1
    rm -f "$d/blank" "$d/archive-id" "$d/archive-mode" "$d/kept"
    if test -d "$d/empty"; then rmdir "$d/empty" || return 1; fi
    if mountpoint -q "$d/display"; then
        umount "$d/display" || return 1
    fi
    if test -d "$d/display"; then rmdir "$d/display" || return 1; fi
    if test -f "$d/settings.sha256"; then
        sha256sum -c "$d/settings.sha256" || return 1
        rm -f "$d/settings.sha256"
    fi
}
"""
)


_CHECK = """
d=/var/volatile/c3x2-bootguard
cfg=/home/bticino/cfg/extra
protected() {
    local cfg_device part
    test -d "$d" && test ! -L "$d" || return 1
    test "$(stat -c %u:%a "$d")" = 0:700 || return 1
    test "$(cat "$d/active" 2>/dev/null)" = full || return 1
    test "$cfg" -ef "$d/display" || return 1
    test "$(stat -f -c %T "$cfg")" = tmpfs || return 1
    test "$(stat -f -c %T /var/tmp/flags)" = tmpfs || return 1
    awk 'END {exit NR!=1}' /proc/swaps || return 1
    cfg_device=$(stat -c %d "$cfg") || return 1
    test -n "$cfg_device" || return 1
    if test -f "$d/archive-mode" || test -f "$d/archive-id"; then
        archive_ready || return 1
    else
        # An already mounted single RAM tree stays in service until reboot.
        test "$(stat -c %d "$cfg/47/messages")" = "$cfg_device" || return 1
    fi
    kept_ready || return 1
    if test -f "$d/blank"; then
        usb_ready || return 1
    else
        # A guard started before the update keeps its RAM copies until reboot.
        for part in usbkey usbkey_dir; do
            test "$(stat -c %d "$cfg/$part")" = "$cfg_device" || return 1
        done
    fi
    backup_ready "$cfg" || return 1
    for part in 0 3 47; do
        test "$(stat -c %d "$cfg/$part")" = "$cfg_device" || return 1
    done
    df -Pk "$cfg" | awk 'NR==2 {ok=$4>=16384} END {exit !ok}'
}
"""

# The owning mount outlives every SSH connection, agent update and HA reload.
# Never expose the backing tree after a successful activation in this boot.
_START = """
set -eu
umask 077
cd /
test "$(stat -f -c %T /var/volatile)" = tmpfs
# Takes back a start that did not finish. The station may have changed its
# settings meanwhile, so the checksums of the copy no longer count.
abort_copy() {
    if ! test -f "$d/active"; then
        rm -f "$d/settings.sha256"
        config_release || return 1
        rm -f "$d/pending" "$d/flash-start"
        rmdir "$d"
    fi
}
if test -e "$d" || test -L "$d"; then
    if test -L "$d" || ! test -d "$d" || test -f "$d/active"; then
        protected || exit 1
        exit 0
    fi
    # An earlier start was cut off. A running one holds the lock.
    test "$(stat -c %u:%a "$d")" = 0:700
    exec 8< "$d"
    flock -n 8
    if test -f "$d/active"; then
        protected || exit 1
        exit 0
    fi
    abort_copy
    exec 8<&-
fi
device_storage "$cfg"
mkdir -m 700 "$d"
exec 8< "$d"
flock -n 8
trap abort_copy EXIT
trap 'exit 1' HUP TERM INT
printf '%s' full > "$d/pending"
config_prepare
# Optional telemetry must never prevent protection or rebase a running guard.
if test -r /sys/block/mmcblk2/stat; then
    cat /sys/block/mmcblk2/stat > "$d/flash-start" || rm -f "$d/flash-start" || :
fi
mv "$d/pending" "$d/active"
protected || exit 1
"""


def command(
    *, check_only: bool = False, options: Mapping[str, object] | None = None
) -> str:
    """Use only the authenticated command channel. Never transfer station files."""
    options = options or {}
    storage = options.get(RECORDINGS, MODES[0])
    if storage not in MODES:
        raise ValueError("Invalid visitor recording storage")
    keep = " ".join(path for name, path in KEPT.items() if options.get(name, True))
    script = (
        _STORAGE_CHECK
        + _ARCHIVE_CHECK
        + _KEEP_CHECK
        + _USB_CHECK
        + _BACKUP_CHECK
        + _CHECK
        + "protected || exit 1"
        if check_only
        else CONFIG_SHADOW
        + _CHECK
        + f"\nstorage={storage}\nkeep={quote(keep)}\n"
        + _START
    )
    return "/bin/bash -c " + quote(script)
