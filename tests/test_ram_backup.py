"""Check backup selection and validation without mounting anything."""

import hashlib
import re
import subprocess

import pytest

from custom_components.bticino_c3x2 import ram_guard


def test_only_skip_an_identical_active_backup(tmp_path):
    helper = tmp_path / "helper"
    helper.write_bytes(b"fixture")
    script = ram_guard._BACKUP.replace("/var/tmp/persistent", "$d/work").replace(
        "/home/bticino/bt_netatmo/persistent-sync.sh", '"$d/helper"'
    )
    script = re.sub(
        r"[a-f0-9]{64}", hashlib.sha256(helper.read_bytes()).hexdigest(), script
    )
    subprocess.run(
        [
            "bash",
            "-c",
            script
            + """
set -eu
d=$1
cfg=$d/cfg
target=$cfg/95/persistent
mkdir -p "$target" "$d/work"
stat() {
    if test "$1" = -f; then echo tmpfs; else command stat "$@"; fi
}
pidof() { echo "$$"; }
truncate -s 8388608 "$d/work/external_flash.v1" "$target/external_flash.v1"
if backup_in_use; then exit 1; fi
exec 9< "$d/work/external_flash.v1"
backup_in_use
touch "$target/extra"
if backup_in_use; then exit 2; fi
touch "$d/work/extra"
backup_in_use
echo change > "$target/extra"
if backup_in_use; then exit 3; fi
echo change > "$d/work/extra"
backup_in_use
echo unknown > "$d/helper"
if backup_in_use; then exit 4; fi
""",
            "test",
            tmp_path,
        ],
        check=True,
    )


def test_backup_marker_requires_the_empty_readonly_mount(tmp_path):
    subprocess.run(
        [
            "bash",
            "-c",
            ram_guard._BACKUP
            + """
set -eu
d=$1
cfg=$d/cfg
mkdir -p "$cfg/95/persistent" "$d/empty"
backup_ready "$cfg"
if (stat() { return 1; }; backup_ready "$cfg"); then exit 4; fi
touch "$d/empty-backup"
if backup_ready "$cfg"; then exit 1; fi
stat() {
    if test "$1" = -f; then echo tmpfs; else command stat "$@"; fi
}
usb_readonly() { test "$1" = "$cfg/95/persistent" && test "$2" = "$cfg"; }
# Stand in for a shared inode without requiring mount privileges.
rmdir "$d/empty"
ln -s "$cfg/95/persistent" "$d/empty"
backup_ready "$cfg"
touch "$d/empty/.hidden"
if backup_ready "$cfg"; then exit 2; fi
unlink "$d/empty/.hidden"
usb_readonly() { return 1; }
if backup_ready "$cfg"; then exit 3; fi
""",
            "test",
            tmp_path,
        ],
        check=True,
    )


def test_read_only_probe_contains_checks_but_no_install_or_cleanup():
    import shlex

    check = shlex.split(ram_guard.command(check_only=True))[-1]
    full = shlex.split(ram_guard.command())[-1]
    subprocess.run(["bash", "-n"], input=check, text=True, check=True)
    for name in (
        "archive_ready",
        "kept_ready",
        "usb_ready",
        "backup_ready",
        "protected",
    ):
        assert check.count(f"{name}()") == full.count(f"{name}()") == 1
    for operation in (
        "prepare_",
        "mount --",
        "umount ",
        "rm -",
        "cp -",
        "config_release",
    ):
        assert operation in full and operation not in check


def test_storage_probe_requires_a_successful_nonempty_result():
    subprocess.run(
        [
            "bash",
            "-ec",
            ram_guard._STORAGE_CHECK
            + """
stat() { echo ext4; }
device_storage sample
stat() { echo ext4; return 1; }
if device_storage sample; then exit 2; fi
stat() { :; }
if device_storage sample; then exit 3; fi
stat() { echo tmpfs; }
if device_storage sample; then exit 4; fi
""",
        ],
        check=True,
    )


@pytest.mark.parametrize(
    ("kib", "ok"), [(160000, True), (131072, True), (131071, False)]
)
def test_the_copy_needs_only_its_own_memory(tmp_path, kib, ok):
    # 48 MiB configuration, 64 MiB recording archive and 16 MiB left over.
    line = next(
        row
        for row in ram_guard._COPY_CONFIG.splitlines()
        if row.startswith("awk '/^MemAvailable:/")
    )
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal: 500000 kB\nMemAvailable: {kib} kB\n")
    script = line.replace("/proc/meminfo", str(meminfo)).replace(" || exit 1", "")
    assert (subprocess.run(["sh", "-c", script], check=False).returncode == 0) is ok
