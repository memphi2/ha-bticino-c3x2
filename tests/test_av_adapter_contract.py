"""Host-only adapter contract."""

import os
import subprocess
from pathlib import Path

import pytest

NATIVE = Path(__file__).resolve().parents[1] / "native_agent"


def test_call_peer_callback_and_native_json_contract(tmp_path):
    architecture = "host"
    if not os.environ.get("GST_SDK_CFLAGS"):
        pytest.skip("set GST_SDK_CFLAGS for the GStreamer 1.20/GLib headers")
    environment = {
        **os.environ,
        "GST_PLUGIN_SYSTEM_PATH": "",
        "GST_PLUGIN_PATH": "",
        "GST_REGISTRY": str(tmp_path / "unused-gst-registry"),
    }
    build = tmp_path / "build"
    binary = build / architecture / "c3x2-av-owner-test"
    command = [str(binary)]
    subprocess.run(
        [
            "make",
            "-C",
            str(NATIVE),
            f"BUILD={build}",
            f"av-owner-contract-{architecture}",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
        env=environment,
    )
    result = subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
        env=environment,
    )
    assert (
        "AV ownership, applied SDP, stale callback and local ICE contracts passed"
        in result.stdout
    )
