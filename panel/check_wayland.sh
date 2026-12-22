#!/bin/bash
# Keep all generated pointer input on a disposable X server.
set -eu
if [[ ${1:-} != --nested ]]; then
    exec xvfb-run -a -s '-screen 0 1024x600x24' bash "$0" --nested "$@"
fi
shift
export XDG_RUNTIME_DIR
XDG_RUNTIME_DIR=$(mktemp -d)
export WAYLAND_DISPLAY=c3x2-test
weston --no-config --renderer=pixman -B x11-backend.so --shell=kiosk-shell.so \
    --width=1024 --height=600 -S "$WAYLAND_DISPLAY" >"$XDG_RUNTIME_DIR/log" 2>&1 &
pid=$!
cleanup() {
    kill "$pid" 2>/dev/null || true
    wait "$pid" || true
    rm -f "$XDG_RUNTIME_DIR"/{log,c3x2-test,c3x2-test.lock}
    rmdir "$XDG_RUNTIME_DIR"
}
trap cleanup EXIT
for i in {1..100}; do
    if [[ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]]; then
        C3X2_TEST_COMPOSITOR=1 python -m panel.check_live "$@"
        exit 0
    fi
    kill -0 "$pid" 2>/dev/null || break
    sleep .05
done
cat "$XDG_RUNTIME_DIR/log" >&2
exit 1
