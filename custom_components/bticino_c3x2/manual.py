"""HA-only additions and explicit entrance assignments."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from .targets import ADDRESS, Target, actuator_address

if TYPE_CHECKING:
    from .api import Status

MANUAL = "manual_functions"
LINKS = "entrance_assignments"
KINDS = {"BNDL": "lock", "BNSL": "light", "BNOT": "actuator"}
MAX_FUNCTIONS = 16


def reserved_addresses(rows: Iterable[object]) -> frozenset[str]:
    """Include excluded and protected rows, even when they yield no button."""
    reserved = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("type") == "BNEU":
            continue
        address = row.get("pvtAddr")
        if not isinstance(address, str) or not ADDRESS.fullmatch(address):
            continue
        reserved.add(address)
        if row.get("type") == "BNOT":
            reserved.add("2" + address[1:])
    return frozenset(reserved)


def reference(target: Target) -> str:
    """Bind the selection to both the module and its full address."""
    return f"{target.kind}:{target.module_id}:{target.address}"


def function(item: Mapping[str, object]) -> Target:
    kind, name, address = (item.get(k) for k in ("kind", "name", "address"))
    if (
        not isinstance(kind, str)
        or kind not in KINDS
        or not isinstance(name, str)
        or not name.strip()
        or len(name) > 63
        or not name.isprintable()
    ):
        raise ValueError("invalid_function")
    if (
        not isinstance(address, str)
        or len(address) > 15
        or not ADDRESS.fullmatch(address)
    ):
        raise ValueError("invalid_address")
    base = address.partition("#")[0]
    if len(base) < 2 or base[0] not in {"BNDL": "12", "BNSL": "1", "BNOT": "2"}[kind]:
        raise ValueError("invalid_address")
    if kind == "BNOT" and not address.isdecimal():
        raise ValueError("invalid_address")
    return Target(kind, "manual_" + address.replace("#", "_"), name.strip(), address)


def overlaps(left: str, right: str) -> bool:
    """Treat an unqualified address as overlapping every interface below it."""
    a, b = left.split("#"), right.split("#")
    length = min(len(a), len(b))
    return a[:length] == b[:length]


def check_target(target: Target, status: Status, others: Iterable[Target]) -> None:
    if any(overlaps(t.address, target.address) for t in others):
        raise ValueError("duplicate_function")
    if any(
        t.module_id == target.module_id and t not in status.manual
        for t in (*status.targets, *status.equipment)
    ):
        raise ValueError("duplicate_function")
    if any(overlaps(a, target.address) for a in status.reserved):
        raise ValueError("reserved_address")


def apply_functions(status: Status, options: Mapping[str, Any]) -> Status:
    """Always recheck saved buttons against the latest station inventory."""
    links = options.get(LINKS, {})
    items = options.get(MANUAL, [])
    if not items and not links:
        return status
    accepted: list[Target] = []
    if status.inventory and len(items) <= MAX_FUNCTIONS:
        for item in items:
            try:
                target = function(item)
                check_target(target, status, accepted)
            except ValueError:
                continue
            accepted.append(target)
    return replace(
        status,
        manual=tuple(accepted),
        assignments=links,
        targets=(*status.targets, *(t for t in accepted if t.kind != "BNOT")),
        equipment=(*status.equipment, *(t for t in accepted if t.kind == "BNOT")),
    )


def choices(status: Status, kind: str) -> dict[str, Target]:
    kinds = {"lock": ("BNDL",), "light": ("BNSL", "BNVL"), "actuator": ("BNOT",)}
    pool = "equipment" if kind == "actuator" else "targets"
    return {reference(t): t for t in getattr(status, pool, ()) if t.kind in kinds[kind]}


def entrance_actuator(status: Status, where: str) -> Target | None:
    """Expose an unambiguous link for information only. Never substitute a lock."""
    pick = selected(status, where, "actuator")
    options = choices(status, "actuator")
    if pick != "auto":
        return options.get(pick)
    assigned = {v.get("actuator") for v in getattr(status, "assignments", {}).values()}
    matches = [
        t
        for ref, t in options.items()
        if ref not in assigned
        and t not in getattr(status, "manual", ())
        and not t.ambiguous_press
        and actuator_address(t.address) == where
    ]
    return matches[0] if len(matches) == 1 else None


def selected(status: Status, where: str, kind: str) -> str:
    links: dict[str, dict[str, str]] = getattr(status, "assignments", {})
    return links.get(where, {}).get(kind, "auto")
