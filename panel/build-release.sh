#!/bin/bash
# Called by scripts/release.sh in the pinned Ubuntu container.
set -euo pipefail
export LC_ALL=C TZ=UTC DEBIAN_FRONTEND=noninteractive
: "${C3X2_SYSROOT:?Set C3X2_SYSROOT}"
: "${C3X2_CROSS:?Set C3X2_CROSS}"
snapshot=https://snapshot.ubuntu.com/ubuntu/20261218T000000Z/
dpkg --add-architecture arm64
for suite in jammy jammy-updates jammy-security; do
    for kind in deb deb-src; do
        echo "$kind $snapshot $suite main universe"
    done
done >/etc/apt/sources.list
apt-get -o APT::Update::Error-Mode=any update
deps=(libssl-dev:arm64 libc6-dev:arm64 libglib2.0-dev:arm64 libgstreamer1.0-dev:arm64
      libgstreamer-plugins-base1.0-dev:arm64 libgstreamer-plugins-bad1.0-0:arm64
      libxkbcommon-dev:arm64 wayland-protocols libwayland-dev:arm64)
apt-get install -y --no-install-recommends clang lld llvm make binutils python3 \
    libwayland-bin "${deps[@]}"
mkdir -p /opt/headers "$C3X2_CROSS"
ln -s /usr/lib/aarch64-linux-gnu "$C3X2_CROSS/lib"
ln -s /usr/include/aarch64-linux-gnu "$C3X2_CROSS/include"
(
    cd /opt/headers
    version=$(dpkg-query -W -f='${Version}' libgstreamer-plugins-bad1.0-0:arm64)
    apt-get download "libgstreamer-plugins-bad1.0-dev:arm64=$version"
    dpkg-deb -x ./*.deb .
)
if [[ ${1:-} == relink ]]; then
    # Optionally use caller-provided startup objects or a complete SDK.
    export LVGL=/source/lvgl
    if [[ -d /replacement ]]; then export C3X2_CROSS=/replacement; fi
    cd /source/project
    bash scripts/relink.sh /out
    exit
fi
mkdir -p /work/source/ubuntu
(
    cd /work/source
    dpkg-query -W -f='${binary:Package}=${Version}\n' | sort >packages.txt
    dpkg-deb -f /opt/headers/*.deb Package Version Architecture >>packages.txt
    dpkg-query -W -f='${source:Package}=${source:Version}\n' "${deps[@]}" | sort -u >sources.txt
    cd ubuntu
    mapfile -t sources < ../sources.txt
    apt-get source --download-only "${sources[@]}"
    sha256sum * >SHA256SUMS
)
bash /work/source/project/scripts/verify-release.sh
