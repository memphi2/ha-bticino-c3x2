"""Prepare the panel upload, launch and reconnect commands."""

import gzip
import hashlib
import shlex
from functools import lru_cache
from pathlib import Path

from .device_installer import FAVOURITE_ROOT as ROOT
from .panel_power import POWER_SCRIPT
from .ram_cleanup import PANEL_CLEANUP

BINARY = Path(__file__).with_name("c3x2-panel")


def _exit_reason(line: bytes) -> str | None:
    if not line.startswith(b"END ") or not line.endswith(b"\n"):
        return None
    code = line[4:-1]
    if not code.isdigit() or len(code) > 3:
        return "invalid_exit"
    return {
        0: "back",
        1: "window_start_failed",
        3: "frame_timeout",
        4: "compositor_closed",
        5: "idle_timeout",
        6: "invalid_snapshot",
        7: "heartbeat_timeout",
        8: "input_closed",
        9: "display_not_ready",
        16: "local_call_priority",
        142: "panel_stalled",
        137: "killed",
        139: "segmentation_fault",
        143: "terminated",
    }.get(int(code), f"exit_{int(code)}")


@lru_cache(maxsize=1)
def _cached_upload(
    path: Path, mtime_ns: int, size: int, favourite: bool
) -> tuple[str, bytes, str]:
    binary = path.read_bytes()
    return (*panel_upload(binary, favourite), hashlib.sha256(binary).hexdigest())


def _prepare_upload(favourite: bool) -> tuple[str, bytes, str]:
    stat = BINARY.stat()
    return _cached_upload(BINARY, stat.st_mtime_ns, stat.st_size, favourite)


def panel_upload(binary: bytes, favourite: bool) -> tuple[str, bytes]:
    """Prepare a bounded RAM upload outside the HA event loop."""
    payload = gzip.compress(binary, compresslevel=3, mtime=0)
    return launch_command(
        binary, favourite=favourite, compressed_size=len(payload)
    ), payload


def launch_command(
    binary: bytes, *, favourite: bool = False, compressed_size: int
) -> str:
    """Optionally wait for a local request before powering the display."""
    listener = (
        """
test "$(stat -f -c %T /run)" = tmpfs
socket_dir=/run/bticino-c3x2-panel
if test -d "$socket_dir" && test ! -L "$socket_dir"; then
    test "$(stat -c %u:%a "$socket_dir")" = "$(id -u):700"
    test -r /proc/net/unix
    if grep -Fq "$socket_dir/open.sock" /proc/net/unix; then exit 1; fi
    unused "$socket_dir" || exit 1
    if test -S "$socket_dir/open.sock" && test ! -L "$socket_dir/open.sock"; then
        rm -f "$socket_dir/open.sock"
    fi
    rmdir "$socket_dir"
fi
mkdir -m 700 "$socket_dir"
exec 7< "$socket_dir"
flock -n 7
trap 'rm -f "$socket_dir/open.sock"; rmdir "$socket_dir"; rm -f "$d/panel" "$d/upload"; rmdir "$d"' EXIT
request=0
./panel --listen-guarded "$socket_dir" || request=$?
case "${request:-0}" in
  0|14) ;;
  *) exit "$request" ;;
esac
exec 7<&-
rmdir "$socket_dir"
trap 'rm -f "$d/panel" "$d/upload"; rmdir "$d"' EXIT
if [ "${request:-0}" = 14 ]; then echo ALARM; else echo OPEN; fi
IFS= read -r confirm
case "$confirm" in
    tile|ptile) deferred=1 ;;
    go|pgo|ogo) ;;
    *) exit 1 ;;
esac
"""
        if favourite
        else ""
    )
    digest = hashlib.sha256(binary).hexdigest()
    script = f"""set -eu
ulimit -c 0
umask 077
test "$(stat -f -c %T /var/volatile)" = tmpfs
panel_digest={digest}
{PANEL_CLEANUP}
d=$(mktemp -d /var/volatile/c3x2-panel.XXXXXXXX)
exec 8< "$d"
flock -n 8
trap 'rm -f "$d/panel" "$d/upload"; rmdir "$d"' EXIT
trap 'exit 1' HUP TERM
printf c3x2-panel > "$d/upload"
cd "$d"
export HOME="$d" XDG_RUNTIME_DIR=/run/user/0 WAYLAND_DISPLAY=wayland-0
timeout 15 head -c {compressed_size} | gunzip -c > panel
echo '{digest}  panel' | sha256sum -c - >/dev/null
chmod 700 panel
local_tile=0
deferred=0
{listener}
test -f {ROOT}/active || {{ echo "FAIL active"; echo "END 9"; exit 9; }}
trap '' HUP PIPE
export C3X2_WINDOW={ROOT}
{POWER_SCRIPT}
rc=0
full_clock
./panel --live {ROOT}/active || rc=$?
if [ "$rc" = 17 ]; then export C3X2_HANDOVER=1; rc=12; fi
if [ "$rc" = 12 ] && [ "$deferred" = 1 ]; then
    test -f {ROOT}/active || {{ echo "FAIL active"; exit 9; }}
    local_tile=1
    if [ ! -f "$d/awake" ]; then
        test -f "$d/released" || {{ echo "FAIL released"; exit 9; }}
        prepare_display
    fi
    echo CAMERA_READY 2>/dev/null || :
    rc=0
    full_clock
    ./panel --live {ROOT}/active || rc=$?
fi
if ! grep -Fq {ROOT}/window.sock /proc/net/unix; then
    rm -f {ROOT}/window.sock {ROOT}/call.sock
fi
cleanup
trap - EXIT
echo "END $rc" 2>/dev/null || :
exit "$rc"
"""
    return "sh -c " + shlex.quote(script)


def _attach_command(digest: str) -> str:
    """Reuse the verified RAM executable and preserve camera handover."""
    script = f"""set -eu
test "$(stat -f -c %T /var/volatile)" = tmpfs
for d in /var/volatile/c3x2-panel.????????; do
    test -d "$d" && test ! -L "$d" || continue
    test "$(stat -c %u:%a "$d")" = "$(id -u):700" || continue
    test -f "$d/return-display" && test ! -L "$d/panel" || continue
    test "$(sha256sum < "$d/panel" | cut -d ' ' -f1)" = {digest} || continue
    cd "$d"
    if test -f release-display && test ! -f awake; then echo TILE; else echo WINDOW; fi
    rc=0
    ./panel --attach {ROOT} || rc=$?
    if [ "$rc" = 12 ]; then
        echo CAMERA_READY
        rc=0
        ./panel --attach {ROOT} || rc=$?
    fi
    case "$rc" in 10) rc=0 ;; 15) rc=5 ;; esac
    echo "END $rc"
    exit "$rc"
done
exit 9"""
    return "sh -c " + shlex.quote(script)
