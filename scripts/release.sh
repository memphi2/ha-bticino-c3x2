#!/bin/bash
# Run from the repository root with a clean checkout and a local LVGL clone.
set -euo pipefail
image=ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f
lvgl=a57f5f6880774798fed780267f0c7f7ed28e4973
run=(docker run --rm --platform linux/amd64 -e C3X2_SYSROOT=/ -e C3X2_CROSS=/opt/target
     -v /etc/ssl/certs/ca-certificates.crt:/etc/ssl/certs/ca-certificates.crt:ro)
if [[ ${1:-} == relink ]]; then
    [[ -f ../sources.txt && -f ../revisions.txt && -d ../lvgl ]] || {
        echo "Run relink from the extracted source/project directory" >&2
        exit 1
    }
    if [[ -n ${REPLACEMENT_SDK:-} ]]; then
        run+=(-v "$(realpath -e "$REPLACEMENT_SDK"):/replacement:ro")
    fi
    mkdir -p "${2:?Supply an empty output directory}"
    "${run[@]}" -v "$(realpath ..):/source:ro" -v "$(realpath "$2"):/out" \
        "$image" bash /source/project/panel/build-release.sh relink
    exit
fi
git diff --quiet HEAD -- || { echo "Build a committed revision in a clean checkout" >&2; exit 1; }
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
mkdir -p "$scratch/source"/{project,lvgl} dist
git archive HEAD | tar -xf - -C "$scratch/source/project"
git -C "${LVGL:?Set LVGL to a local LVGL clone}" archive "$lvgl" \
    src include LICENCE.txt COPYRIGHTS.md lv_version.h lvgl.h lvgl_private.h \
    scripts/generators/built_in_font/font_license | tar -xf - -C "$scratch/source/lvgl"
printf 'project=%s\nlvgl=%s\nimage=%s\n' "$(git rev-parse HEAD)" "$lvgl" "$image" >"$scratch/source/revisions.txt"
"${run[@]}" -v "$scratch/source:/inputs:ro" -v "$PWD/dist:/out" "$image" \
    bash -ec 'mkdir /work; cp -a /inputs /work/source; bash /work/source/project/panel/build-release.sh'
(cd dist && sha256sum -c SHA256SUMS)
python3 scripts/check_release.py dist/bticino_c3x2.zip
