#!/bin/bash
# Compile from the exact inputs supplied alongside the installation ZIP.
set -euo pipefail
cd /work
export LC_ALL=C TZ=UTC
archive=bticino_c3x2-sources.tar.gz
tar --sort=name --mtime=@946684800 --owner=0 --group=0 --numeric-owner \
    --mode='u+rwX,go+rX,go-w' -cf - source | gzip -n >"$archive"
build() (
    cd "$1/project"
    export LVGL="/work/$1/lvgl"
    bash scripts/relink.sh "/work/$2"
)
build source first
mkdir unpacked
tar -xzf "$archive" -C unpacked
(cd unpacked/source/ubuntu && sha256sum -c SHA256SUMS)
build unpacked/source second
cmp first/bticino_c3x2.zip second/bticino_c3x2.zip
# A test-only startup object carries an inert marker after the existing text.
# Never install, run or publish the marked files.
mkdir -p alternative/lib
ln -s "$C3X2_CROSS/include" alternative/include
cp "$C3X2_CROSS"/lib/{crti.o,crtn.o,libc_nonshared.a} alternative/lib/
llvm-objcopy --dump-section .text=start.text "$C3X2_CROSS/lib/crt1.o" original.o
printf C3X2-RELINK-TEST >>start.text
llvm-objcopy --update-section .text=start.text original.o alternative/lib/crt1.o
C3X2_CROSS=/work/alternative build unpacked/source relinked
for file in agent/device_agent/c3x2-{agent,am-link} build/9.6.1/arm64/c3x2-panel; do
    grep -aqF C3X2-RELINK-TEST "relinked/$file"
    if grep -aqF C3X2-RELINK-TEST "first/$file"; then exit 1; fi
done
(
    cd first
    sha256sum agent/device_agent/{c3x2-agent,c3x2-am-link,libc3x2-am-local.so,libc3x2-av-owner.so} \
        build/9.6.1/arm64/{c3x2-panel,favourite.bin} |
        sed -e 's|  agent/|  |' -e 's|  build/9.6.1/arm64/|  |' >/out/NATIVE-SHA256SUMS
)
cp first/bticino_c3x2.zip "$archive" /out/
cd /out
sha256sum bticino_c3x2.zip "$archive" NATIVE-SHA256SUMS >SHA256SUMS
