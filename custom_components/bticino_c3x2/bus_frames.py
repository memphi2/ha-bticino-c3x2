"""The station's bus frames as Home Assistant reads them: one parser for all.

It mirrors ``native_agent/call/unit_address.h``, the agent's validator, and
``tests/test_bus_frames.py`` compares both on the same samples. Every module
that reads a ring, a caller, a door or an answer frame uses these functions.
"""

import re
from dataclasses import dataclass

# c3x2_unit_address: device type 2, the unit's number and, behind an
# apartment interface, a qualifier (20, 21, 20#2); at most 15 characters.
UNIT_ADDRESS_MAX = 15
_UNIT_ADDRESS = re.compile(r"2[0-9]+(?:#[0-9]+)*\Z", re.ASCII)
# *8*1#1#<type>#<n>*<station>##: an outdoor unit rings this station. <n>
# does not name the unit. Type 4 is a ring with video (c3x2_entrance_ring),
# type 2 one without.
_RING = re.compile(r"\*8\*1#1#([1-4])#[0-9]{1,5}\*([0-9]{1,4})##\Z", re.ASCII)
# *8*9#1#<mode>*<where>##: the unit that rings; mode 4 audio and video,
# 2 audio only.
_CALLER = re.compile(r"\*8\*9#1#([1-4])\*(.+)##\Z", re.ASCII | re.DOTALL)
# *8*65/66*<where>##: a door closed or opened. Its address is the lock's
# (4, 20, 20#2), not necessarily an outdoor unit's.
_LOCK_ADDRESS = re.compile(r"[0-9]+(?:#[0-9]+)*\Z", re.ASCII)
_DOOR = re.compile(r"\*8\*(65|66)\*(.+)##\Z", re.ASCII | re.DOTALL)
# *8*2#1#<type>*<station>##: somebody accepted the ring (WHO 8 WHAT 2).
_ANSWER = re.compile(r"\*8\*2#1#([1-4])\*([0-9]{1,4})##\Z", re.ASCII)
# *8*1#13#2*<station>##: a floor call; *8*9#13#2*<station>## when the floor
# bell is released. Neither takes anything from an entrance call.
_FLOOR_CALL = re.compile(r"\*8\*1#13#2\*[0-9]{1,4}##\Z", re.ASCII)
_FLOOR_RELEASE = re.compile(r"\*8\*9#13#2\*[0-9]{1,4}##\Z", re.ASCII)
# *8*96#<n>#<n>*##: the answering machine stored a video message.
# *#8**101#0#<message>*<read>##: a message was marked read or unread. The
# files on the station already say so when either frame comes.
_MESSAGE_CHANGED = re.compile(
    r"\*8\*96(?:#[0-9]+)*\*##\Z|\*#8\*\*101#0#[0-9]+\*[01]##\Z", re.ASCII
)
# The same as patterns, for code that matches frames directly.
ENTRANCE_CALLER = re.compile(
    r"\*8\*9#1#4\*(?=[0-9#]{2,15}##\Z)(2[0-9]+(?:#[0-9]+)*)##\Z", re.ASCII
)
# The station's idle status: every call or view is over.
IDLE_STATUS = "*#8**35*0*0*0##"


@dataclass(frozen=True, slots=True)
class Ring:
    """A ring of an outdoor unit: its call type and the station it names."""

    type: str
    station: str

    @property
    def video(self) -> bool:
        return self.type == "4"


def unit_address_valid(where: object) -> bool:
    """c3x2_unit_address: the address of an outdoor unit, and nothing else."""
    return (
        isinstance(where, str)
        and len(where) <= UNIT_ADDRESS_MAX
        and _UNIT_ADDRESS.fullmatch(where) is not None
    )


def frame_unit(frame: object, prefix: str) -> str | None:
    """c3x2_frame_unit: the unit a frame <prefix><where>## names, or None."""
    if (
        not isinstance(frame, str)
        or not frame.startswith(prefix)
        or not frame.endswith("##")
    ):
        return None
    where = frame[len(prefix) : -2]
    return where if unit_address_valid(where) else None


def ring(frame: object) -> Ring | None:
    """The ring of an outdoor unit, with or without video; None for any other frame."""
    match = _RING.fullmatch(frame) if isinstance(frame, str) else None
    return Ring(match[1], match[2]) if match else None


def ring_station(frame: object) -> str | None:
    """c3x2_ring_station: the station an entrance ring with video names, or None."""
    found = ring(frame)
    return found.station if found is not None and found.video else None


def entrance_ring(frame: object) -> bool:
    """c3x2_entrance_ring."""
    return ring_station(frame) is not None


def caller(frame: object) -> tuple[str, str] | None:
    """(mode, where) of a caller frame naming an outdoor unit, else None."""
    match = _CALLER.fullmatch(frame) if isinstance(frame, str) else None
    if match is None or not unit_address_valid(match[2]):
        return None
    return match[1], match[2]


def entrance_caller(frame: object) -> str | None:
    """The unit of a caller frame with video (C3X2_ENTRANCE_CALLER_PREFIX)."""
    return frame_unit(frame, "*8*9#1#4*")


def door(frame: object) -> tuple[str, str] | None:
    """("open" or "closed", where) of a door frame, else None."""
    match = _DOOR.fullmatch(frame) if isinstance(frame, str) else None
    if (
        match is None
        or len(match[2]) > UNIT_ADDRESS_MAX
        or not _LOCK_ADDRESS.fullmatch(match[2])
    ):
        return None
    return ("open" if match[1] == "66" else "closed"), match[2]


def answer(frame: object) -> Ring | None:
    """Ring(type, station) of a ring's acceptance, else None."""
    match = _ANSWER.fullmatch(frame) if isinstance(frame, str) else None
    return Ring(match[1], match[2]) if match else None


def floor_call(frame: object) -> bool:
    return isinstance(frame, str) and _FLOOR_CALL.fullmatch(frame) is not None


def floor_release(frame: object) -> bool:
    return isinstance(frame, str) and _FLOOR_RELEASE.fullmatch(frame) is not None


def message_changed(frame: object) -> bool:
    return isinstance(frame, str) and _MESSAGE_CHANGED.fullmatch(frame) is not None


@dataclass(frozen=True, slots=True)
class Intercom:
    kind: str
    direction: str
    peer: str | None
    code: int


_INTERCOM = re.compile(r"\*8\*1#(6|7|14)#2#(1[0-9]{1,2})\*(4|1[0-9]{1,2})##")
_HANGUP = re.compile(r"\*8\*3#(6|7|14)#2\*4(1[0-9]{1,2})##")


def intercom(frame: object, station: str | None) -> Intercom | None:
    """Only direct requests involving this station and its own broadcasts."""
    match = _INTERCOM.fullmatch(frame) if isinstance(frame, str) else None
    if not match or not station:
        return None
    code, source, target = match.groups()
    if target == "4":
        if source != station or code == "7":
            return None
        return Intercom(
            "general" if code == "6" else "pager", "outgoing", None, int(code)
        )
    if station not in (source, target) or code == "14":
        return None
    outgoing = source == station
    return Intercom(
        "internal" if code == "6" else "external",
        "outgoing" if outgoing else "incoming",
        target if outgoing else source,
        int(code),
    )


def intercom_end(frame: object, station: str | None) -> int | None:
    match = _HANGUP.fullmatch(frame) if isinstance(frame, str) else None
    return int(match[1]) if match and match[2] == station else None
