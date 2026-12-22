"""Reclaim only unused, private station scratch files."""

# Match both mount targets and bind sources within the volatile filesystem.
# Probe directories contain distinct files and are never panel candidates.
_UNUSED = r"""
unused() {
    awk -v p="$1" -v src="${1#/var/volatile}" '
        $5==p || index($5,p "/")==1 || $4==src || index($4,src "/")==1 {busy=1}
        END {exit (NR==0 || busy)}
    ' /proc/self/mountinfo || return 1
    # Check paths explicitly as well. Some fuser builds miss open files.
    test -r /proc/self/maps && test -d /proc/self/fd || return 1
    if readlink /proc/[0-9]*/cwd /proc/[0-9]*/exe /proc/[0-9]*/fd/* 2>/dev/null |
        grep -Fq -- "$1"; then return 1; fi
    if grep -Fq -- "$1" /proc/[0-9]*/maps 2>/dev/null; then return 1; fi
    command -v fuser >/dev/null || return 1
    if users=$(fuser "$@" 2>&1); then return 1; else
        test "$?" = 1 && test -z "$users"
    fi
}
"""

PANEL_CLEANUP = (
    _UNUSED
    + r"""
clean_panel() (
    dir=$1
    test -d "$dir" && test ! -L "$dir" || exit 1
    test "$(stat -c %u:%a "$dir")" = "$(id -u):700" || exit 1
    test "$(stat -f -c %T "$dir")" = tmpfs || exit 1
    set -- "$dir"
    for file in "$dir"/* "$dir"/.[!.]* "$dir"/..?*; do
        test ! -L "$file" || exit 1
        test -e "$file" || continue
        case "${file##*/}" in panel|awake|clock|released|release-display|return-display|upload) ;; *) exit 1 ;; esac
        test -f "$file" && test "$(stat -c %u:%h "$file")" = "$(id -u):1" || exit 1
        set -- "$@" "$file"
    done
    # Recognize older windows without an upload marker by their executable.
    if test -f "$dir/upload"; then
        test "$(stat -c %s "$dir/upload")" = 10 || exit 1
        test "$(cat "$dir/upload")" = c3x2-panel || exit 1
    else
        test -f "$dir/panel" && test -x "$dir/panel" || exit 1
        test "$(sha256sum < "$dir/panel" | cut -d ' ' -f1)" = "$panel_digest" || exit 1
    fi
    unused "$@" || exit 1
    exec 7< "$dir"
    flock -n 7 || exit 1
    rm -f "$dir/awake" "$dir/clock" "$dir/released" "$dir/release-display" "$dir/return-display" "$dir/panel" "$dir/upload" && rmdir "$dir"
)
for old in /var/volatile/c3x2-panel.????????; do
    case "${old##*.}" in *[!a-zA-Z0-9]*) continue ;; esac
    clean_panel "$old" || :
done
"""
)

# The upload holds a lock on the directory for the whole SSH command.
# The installer separately locks its own state before replacing a release.
INSTALL_CLEANUP = (
    _UNUSED
    + r"""
clean_incoming() (
    dir=$base/incoming
    test ! -L "$dir" || exit 1
    test -e "$dir" || exit 0
    test -d "$dir" && test "$(stat -c %u:%a "$dir")" = 0:700 || exit 1
    set -- "$dir"
    for file in "$dir"/* "$dir"/.[!.]* "$dir"/..?*; do
        test ! -L "$file" || exit 1
        test -e "$file" || continue
        case "${file##*/}" in *[!a-zA-Z0-9._-]*) exit 1 ;; esac
        case " $allowed " in *" ${file##*/} "*) ;; *) exit 1 ;; esac
        test -f "$file" && test "$(stat -c %h "$file")" = 1 || exit 1
        set -- "$@" "$file"
    done
    unused "$@" || exit 1
    shift
    if test "$#" -gt 0; then rm -f -- "$@" || exit 1; fi
    rmdir "$dir"
)
clean_incoming
for suffix in config.json.new .applied.new .firewall.new .encoder.new .photo-delay.new $scratch; do
    case "$suffix" in
        */*) test ! -L "$base/${suffix%/*}" || exit 1 ;;
    esac
    file="$base/$suffix"
    test ! -L "$file" || exit 1
    test -e "$file" || continue
    test -f "$file" && test "$(stat -c %h "$file")" = 1 || exit 1
    if test "${file%/*}" != "$base"; then
        mountpoint -q "${file%/*}" && exit 1
    fi
    unused "$file" || exit 1
    rm -f -- "$file"
done
"""
)
