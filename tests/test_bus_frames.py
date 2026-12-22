"""The Python frame parser and the agent's C validator agree on every sample."""

import shutil
import subprocess
from pathlib import Path

import pytest

from custom_components.bticino_c3x2 import bus_frames

ROOT = Path(__file__).parents[1]
ADDRESSES = [
    "20",
    "21",
    "29",
    "20#2",
    "21#0#3",
    "295",
    "2000000000000",
    "200000000000000",
    "2000000000000000",
    "2",
    "",
    "11",
    "02",
    "2a",
    "20#",
    "#20",
    "20##2",
    "20#2#",
    "2 0",
    "20\n",
    "٢٠",
    "20#x",
    None,
]
FRAMES = [
    "*8*1#1#4#21*11##",
    "*8*1#1#4#4021*12##",
    "*8*1#1#4#21*1234##",
    "*8*1#1#4#21*12345##",
    "*8*1#1#4#123456*11##",
    "*8*1#1#4#*11##",
    "*8*1#1#4#21*##",
    "*8*1#1#4#2a*11##",
    "*8*1#1#2#21*11##",
    "*8*1#5#4#20*11##",
    "*8*1#1#4#21*11#",
    "*8*1#1#4#21#2*11##",
    "*8*1#1#4#21*11##\n",
    "*8*9#1#4*20##",
    "*8*9#1#4*20#2##",
    "*8*9#1#4*11##",
    "*8*9#1#4*##",
    "*8*9#1#4*2a##",
    "*8*9#1#4*2000000000000000##",
    "*8*9#1#2*21##",
    "*8*9#1#4*20##\n",
    "",
    "*8*9#1#4*20",
]
HARNESS = r"""
#include "unit_address.h"
#include <stdio.h>
#include <string.h>
int main(void)
{
    char line[256], out[C3X2_UNIT_ADDRESS_MAX + 1], station[C3X2_STATION_MAX + 1];
    while (fgets(line, sizeof line, stdin)) {
        size_t n = strlen(line);
        if (n && line[n - 1] == '\n')
            line[--n] = '\0';
        char kind = line[0];
        const char *text = line + 1;
        if (kind == 'a')
            printf("%d\n", c3x2_unit_address(text));
        else if (c3x2_ring_station(text, station))
            printf("%s|%s\n", station,
                   c3x2_frame_unit(text, "*8*9#1#4*", out) ? out : "");
        else
            printf("|%s\n", c3x2_frame_unit(text, "*8*9#1#4*", out) ? out : "");
    }
    return 0;
}
"""


def _printable(sample):
    return sample is not None and "\n" not in sample


def test_parser_matches_the_agents_validator(tmp_path):
    if not shutil.which("cc"):
        pytest.skip("no C compiler")
    source = tmp_path / "harness.c"
    source.write_text(HARNESS)
    program = tmp_path / "harness"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-I",
            str(ROOT / "native_agent/call"),
            "-o",
            program,
            source,
        ],
        check=True,
    )
    addresses = [a for a in ADDRESSES if _printable(a)]
    frames = [f for f in FRAMES if _printable(f)]
    lines = [f"a{a}" for a in addresses] + [f"f{f}" for f in frames]
    output = (
        subprocess.run(
            [program],
            input="".join(line + "\n" for line in lines).encode(),
            capture_output=True,
            check=True,
        )
        .stdout.decode()
        .splitlines()
    )
    assert [line == "1" for line in output[: len(addresses)]] == [
        bus_frames.unit_address_valid(a) for a in addresses
    ]
    assert output[len(addresses) :] == [
        f"{bus_frames.ring_station(f) or ''}|{bus_frames.entrance_caller(f) or ''}"
        for f in frames
    ]


def test_rejected_inputs():
    for sample in ADDRESSES:
        if sample is None or "\n" in sample or not sample.isascii():
            assert not bus_frames.unit_address_valid(sample)
    for frame in ("*8*1#1#4#21*11##\n", "*8*9#1#4*20##\n", None, 20):
        assert bus_frames.ring(frame) is None
        assert bus_frames.caller(frame) is None
        assert bus_frames.entrance_caller(frame) is None
    # No literal of one installation: any station, any computed ring field.
    assert bus_frames.ring("*8*1#1#2#4021*12##") == bus_frames.Ring("2", "12")
    assert bus_frames.ring_station("*8*1#1#2#21*11##") is None
    assert bus_frames.caller("*8*9#1#2*21#3##") == ("2", "21#3")
    assert bus_frames.caller("*8*9#1#4*11##") is None
    assert bus_frames.door("*8*66*20#2##") == ("open", "20#2")
    assert bus_frames.door("*8*65*4##") == ("closed", "4")
    for refused in ("*8*65*##", "*8*65*4###", "*8*65*1234567890123456##", "*8*67*4##"):
        assert bus_frames.door(refused) is None
    assert bus_frames.answer("*8*2#1#4*12##") == bus_frames.Ring("4", "12")
    assert bus_frames.answer("*8*2#5#4*12##") is None
    assert bus_frames.floor_call("*8*1#13#2*201##")
    assert not bus_frames.floor_call("*8*1#13#2*12345##")
    assert bus_frames.floor_release("*8*9#13#2*201##")
    assert not bus_frames.floor_call("*8*9#13#2*201##")
    for refused in ("*8*9#13#2*12345##", "*8*9#1#4*20##", "*8*9#13#2*201##x", 8):
        assert not bus_frames.floor_release(refused)
