"""Host-only adapter contract."""

import os
import subprocess
from pathlib import Path

import pytest

NATIVE = Path(__file__).resolve().parents[1] / "native_agent"


def build(target, directory):
    if not os.environ.get("GST_SDK_CFLAGS"):
        pytest.skip("set GST_SDK_CFLAGS for the GLib/GStreamer headers")
    subprocess.run(
        ["make", "-C", str(NATIVE), f"BUILD={directory}", target],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_am_owner_and_actual_handler_contract(tmp_path):
    directory = tmp_path / "build"
    build("am-contract-host", directory)
    for binary, evidence in (
        ("c3x2-am-local-test", "both SDP roles and retirement PASS"),
        ("c3x2-am-hook-test", "guards for units 20, 21 and 20#2 PASS"),
    ):
        result = subprocess.run(
            [str(directory / "host" / binary)],
            check=True,
            capture_output=True,
            text=True,
            cwd=tmp_path,
            timeout=30,
        )
        assert evidence in result.stdout
