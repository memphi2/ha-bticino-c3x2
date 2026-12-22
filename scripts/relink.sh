#!/bin/bash
# Build from a source tree with an independently replaceable ARM64 SDK.
set -euo pipefail
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=946684800
: "${C3X2_SYSROOT:?Set C3X2_SYSROOT}"
: "${C3X2_CROSS:?Set C3X2_CROSS}"
: "${LVGL:?Set LVGL to the unpacked LVGL source directory}"
out=${1:?Supply an empty output directory}
mkdir -p "$out"
out=$(realpath "$out")
if [[ -n $(ls -A "$out") ]]; then
    echo "Use an empty build directory" >&2
    exit 1
fi
lib=${TARGET_LIB:-/usr/lib/aarch64-linux-gnu}
export LLD=${LLD:-/usr/bin/ld.lld}
export GST_SDK_CFLAGS=${GST_SDK_CFLAGS:-"-isystem /opt/headers/usr/include/gstreamer-1.0 -isystem /usr/include/gstreamer-1.0 -isystem /usr/include/glib-2.0 -isystem $lib/glib-2.0/include"}
make -C native_agent -j4 bundle BUILD="$out/agent" TARGET_LIB="$lib" ARM64_SYSTEM_HEADERS="-idirafter /usr/include"
make -C panel -j4 ARCH=arm64 CACHE="$out" LINK_EXTRA="-L$lib"
python3 scripts/package.py --panel-cache "$out" --lvgl "$LVGL" \
    --agent-dir "$out/agent/device_agent" --output "$out/bticino_c3x2.zip"
