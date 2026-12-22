"""Addressable controls from the station's module list."""

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from .display_overlay import virtual_panel

ACTIONS = {"BNDL": 19, "BNSL": 21, "BNVL": 21}
# The station's other modules, each a device of its own: an actuator, an
# intercom inside the apartment or to another one, the call to every unit,
# the pager and a CCTV camera.
EQUIPMENT = ("BNOT", "BNINTINT", "BNEXTINT", "BNGENINT", "BNPAGER", "BNTVCC")


@dataclass(frozen=True)
class Target:
    kind: str
    module_id: str
    name: str
    address: str
    ambiguous_press: bool = False


# The station's bus address of a module: "<address>[#<interface>...]".
ADDRESS = re.compile(r"[0-9]{1,5}(?:#[0-9]{1,5}){0,2}")


def press_code(kind: str, address: str) -> int:
    """Category 1 locks share the stair light command."""
    if kind == "BNDL" and address.startswith("1"):
        return 21
    return ACTIONS[kind]


def actuator_address(address: str) -> str | None:
    """Use the same address for command generation and event matching."""
    return "2" + address[1:] if address[1:].isdecimal() else None


# The start of every press frame of ACTIONS and of an actuator.
PRESSES = tuple(sorted({f"*8*{code}*" for code in ACTIONS.values()}))


def press_frames(kind: str, address: str) -> tuple[str, str] | tuple[()]:
    """A module's press and its release; () when it has none."""
    if kind == "BNOT":
        code, where = 19, actuator_address(address)
    elif kind in ACTIONS:
        code, where = press_code(kind, address), address
    else:
        return ()
    return (f"*8*{code}*{where}##", f"*8*{code + 1}*{where}##") if where else ()


def press_frame(kind: str, address: str) -> str | None:
    frames = press_frames(kind, address)
    return frames[0] if frames else None


def parse_modules(modules: object) -> tuple[Target, ...]:
    """The station's modules from the agent's module list."""
    if not isinstance(modules, list):
        return ()
    modules = [module for module in modules if isinstance(module, dict)]
    occurrences = Counter(m["id"] for m in modules if isinstance(m.get("id"), str))

    def address(module: dict[str, Any]) -> str | None:
        value = module.get("pvtAddr")
        return value if isinstance(value, str) and ADDRESS.fullmatch(value) else None

    def category(kind: str) -> str | int:
        return ACTIONS.get(kind, kind)

    addresses = Counter(
        (category(m["type"]), address(m))
        for m in modules
        if m.get("subSystem") == "SCS" and isinstance(m.get("type"), str)
    )
    # Hidden or protected controls still make an identical press ambiguous.
    presses = Counter(
        press_frame(m["type"], where)
        for m in modules
        if m.get("subSystem") == "SCS"
        and isinstance(m.get("type"), str)
        and (where := address(m))
    )
    targets = []
    for module in modules:
        module_id = module.get("id")
        kind = module.get("type")
        where = address(module)
        if (
            virtual_panel(module)
            or where is None
            or not isinstance(module_id, str)
            or occurrences[module_id] != 1
            or module.get("subSystem") != "SCS"
            or module.get("hidden") is not False
            or not isinstance(kind, str)
            or kind not in ("BNDL", "BNSL", "BNVL", "BNEU", *EQUIPMENT)
            or addresses[category(kind), where] != 1
            or (kind == "BNDL" and module.get("secureLock") is not False)
        ):
            continue
        name = module.get("name")
        frame = press_frame(kind, where)
        targets.append(
            Target(
                kind,
                module_id,
                name.strip()
                if isinstance(name, str)
                and name.isprintable()
                and name.strip() != module_id
                else "",
                where,
                ambiguous_press=bool(frame and presses[frame] > 1),
            )
        )
    return tuple(targets)
