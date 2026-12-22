"""HA offers exactly the stream ranges the agent and the AM adapter accept."""

import re
from pathlib import Path

from custom_components.bticino_c3x2.door_session import STREAM_OPTIONS

HEADER = Path(__file__).resolve().parents[1] / "native_agent/src/stream_limits.h"


def test_options_match_the_station_limits():
    table = {
        key: (int(low), int(high), int(step))
        for key, low, high, step, _field in re.findall(
            r'\{"(\w+)", (\d+), (\d+), (\d+), (\d+)\}', HEADER.read_text()
        )
    }
    offered = {
        key: (low * scale, high * scale, step if scale == 1 else 1)
        for key, low, high, step, scale in STREAM_OPTIONS.values()
    }
    assert len(table) == 4 and offered == table
