"""Scratch cleanup against disposable local directories."""

import fcntl
import hashlib
import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from custom_components.bticino_c3x2.ram_cleanup import PANEL_CLEANUP


@pytest.fixture
def root():
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        yield Path(tmp)


def clean(root, mount=None):
    script = PANEL_CLEANUP.replace("/var/volatile", str(root))
    if mount:
        table = root / "mounts"
        table.write_text(mount)
        script = script.replace("/proc/self/mountinfo", str(table))
    digest = hashlib.sha256(b"test panel").hexdigest()
    subprocess.run(["sh", "-ec", f"panel_digest={digest}\n{script}"], check=True)


def orphan(root):
    directory = root / "c3x2-panel.abcdefgh"
    directory.mkdir(mode=0o700)
    panel = directory / "panel"
    panel.write_bytes(b"test panel")
    panel.chmod(0o700)
    return directory


def test_reclaim_interrupted_and_previous_panel(root):
    directory = orphan(root)
    clean(root)
    assert not directory.exists()
    directory = orphan(root)
    (directory / "upload").write_text("c3x2-panel")
    (directory / "panel").write_bytes(b"partial")
    (directory / "clock").write_text("powersave\n-\n")
    clean(root)
    assert not directory.exists()


def test_preserve_active_panel(root):
    directory = orphan(root)
    with (directory / "panel").open("rb"):
        clean(root)
        assert (directory / "panel").exists()
    fd = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        clean(root)
        assert directory.exists()
    finally:
        os.close(fd)
    clean(root)
    assert not directory.exists()


@pytest.mark.parametrize("kind", ["target", "source", "unknown", "link", "different"])
def test_preserve_mounts_and_other_files(root, kind):
    directory = orphan(root)
    panel = directory / "panel"
    table = None
    if kind == "target":
        table = f"1 0 0:1 / {panel} ro\n"
    if kind == "source":
        table = f"1 0 0:1 /{directory.name}/panel /other ro\n"
    if kind == "unknown":
        (directory / ".extra").touch()
    if kind == "link":
        (directory / "awake").symlink_to(panel)
    if kind == "different":
        panel.write_bytes(b"unknown")
    clean(root, table)
    assert panel.exists()
