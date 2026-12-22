"""Station-wide storage counters and eMMC health."""

import re
from typing import TypedDict

from .contract_base import StationError


class _Counts(TypedDict):
    writes: int
    sectors: int


class _Health(TypedDict):
    model: str
    life_a: int
    life_b: int
    pre_eol: int


class Flash(TypedDict):
    current: _Counts
    baseline: _Counts | None
    active: bool
    overlay: dict[str, int] | None
    health: _Health | None


class _Report(TypedDict):
    status: str
    since_boot: dict[str, int]
    since_ram_protection: dict[str, int] | None


def validate(flash: object) -> None:
    if not isinstance(flash, dict) or set(flash) != {
        "current",
        "baseline",
        "active",
        "overlay",
        "health",
    }:
        raise StationError("invalid_response")
    if type(flash["active"]) is not bool or (
        not flash["active"]
        and (flash["baseline"] is not None or flash["overlay"] is not None)
    ):
        raise StationError("invalid_response")
    for key in ("current", "baseline", "overlay"):
        values = flash[key]
        if values is None and key != "current":
            continue
        required = {"total", "free"} if key == "overlay" else {"writes", "sectors"}
        if (
            not isinstance(values, dict)
            or set(values) != required
            or any(type(n) is not int or not 0 <= n < 2**64 for n in values.values())
        ):
            raise StationError("invalid_response")
        if key == "overlay" and (
            not values["total"] or values["free"] > values["total"]
        ):
            raise StationError("invalid_response")
    h = flash["health"]
    if h is not None and (
        not isinstance(h, dict)
        or set(h) != {"model", "life_a", "life_b", "pre_eol"}
        or not isinstance(h["model"], str)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]{0,16}", h["model"])
        or any(
            type(h[k]) is not int or not 0 <= h[k] <= 255
            for k in ("life_a", "life_b", "pre_eol")
        )
    ):
        raise StationError("invalid_response")


def condition(health: _Health | None) -> str | None:
    if health:
        return {1: "normal", 2: "warning", 3: "critical"}.get(health["pre_eol"])
    return None


def wear(code: int | None) -> str | None:
    if code == 11:
        return ">100%"
    if code and 1 <= code <= 10:
        return f"{(code - 1) * 10}–{code * 10}%"
    return None


def flash_report(flash: Flash) -> _Report:
    """Report device-wide counters without assuming a missing baseline was zero."""

    def totals(writes: int, sectors: int) -> dict[str, int]:
        return {"writes": writes, "sectors": sectors, "bytes": sectors * 512}

    now = flash["current"]
    start = flash["baseline"]
    report: _Report = {
        "since_boot": totals(**now),
        "since_ram_protection": None,
        "status": "available",
    }
    if start is None:
        report["status"] = "baseline_unavailable"
    elif now["writes"] < start["writes"] or now["sectors"] < start["sectors"]:
        report["status"] = "counter_reset"
    else:
        report["since_ram_protection"] = totals(
            now["writes"] - start["writes"], now["sectors"] - start["sectors"]
        )
    return report


def attributes(flash: Flash) -> dict[str, object]:
    report = flash_report(flash)
    h = flash["health"]
    overlay = flash["overlay"]
    used = overlay["total"] - overlay["free"] if overlay else None
    attrs: dict[str, object] = {
        "storage_type": "eMMC" if h else None,
        "model": h["model"] or None if h else None,
        "life_time_a": wear(h["life_a"]) if h else None,
        "life_time_b": wear(h["life_b"]) if h else None,
        "pre_eol": condition(h),
        "ram_protection": "active" if flash["active"] else "inactive",
        "counter_status": report["status"],
        "overlay_used_bytes": used,
        "overlay_free_bytes": overlay["free"] if overlay else None,
        "overlay_usage_percent": round(used * 100 / overlay["total"], 1)
        if overlay and used is not None
        else None,
    }
    for period, counts in (
        ("since_boot", report["since_boot"]),
        ("since_ram_protection", report["since_ram_protection"]),
    ):
        for field in ("writes", "sectors", "bytes"):
            attrs[f"{field}_{period}"] = counts[field] if counts else None
    return attrs
