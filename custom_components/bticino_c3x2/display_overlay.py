"""Generate private Smart Home display files without editing station data."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .wire import unique_fields

_ID = re.compile(r"[0-9a-fA-F]{6}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_GENERIC = "ActivationType.Generic"
_LABEL = "Smart Home"
SLOT = 95
ALARM_SLOT = 92
HOME_ADDRESS = "smart_home_slot"
ALARM_ADDRESS = "smart_home_alarm_slot"
ALARM_FAV = "smart_home_alarm_favourite"
ALARM_ACTION = "smart_home_alarm_action"


def shortcut_slots(options: Mapping[str, Any]) -> tuple[int, ...]:
    home = options.get(HOME_ADDRESS, SLOT)
    alarm = options.get(ALARM_ADDRESS, ALARM_SLOT)
    if any(type(n) is not int or not 1 <= n <= 95 for n in (home, alarm)):
        raise ValueError("Invalid shortcut address")
    if options.get(ALARM_FAV):
        if home == alarm:
            raise ValueError("Duplicate shortcut")
        return (home, alarm)
    return (home,)


def panel_id(prefix: str, slot: int = SLOT) -> str:
    """Stable virtual module, scoped to the current station inventory."""
    suffix = hashlib.sha256(prefix.encode("ascii")).hexdigest()[:12]
    return f"{prefix}-{160 + slot:02x}6f-{suffix}"


def virtual_panel(row: Mapping[str, object]) -> bool:
    module_id = row.get("id")
    return (
        row.get("type") == "BNOT"
        and isinstance(module_id, str)
        and _ID.fullmatch(module_id) is not None
        and module_id[9:11] == "6f"
        and 160 < int(module_id[7:9], 16) <= 255
        and module_id == panel_id(module_id[:6], int(module_id[7:9], 16) - 160)
    )


def _encode(data: object) -> bytes:
    return json.dumps(
        data, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()


def _rows(data: object, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if not isinstance(data, list) or not all(
        isinstance(row, dict)
        and all(isinstance(row.get(k), str) and row[k] for k in keys)
        for row in data
    ):
        raise ValueError("Invalid display list")
    return data


@dataclass(frozen=True)
class DisplayFiles:
    modules: bytes
    favourites: bytes

    def _read(self) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        obj = json.loads(self.modules.decode(), object_pairs_hook=unique_fields)
        if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
            raise ValueError("Unsupported inventory")
        rows = _rows(obj.get("modules"), ("id", "type"))
        if len({r["id"].lower() for r in rows}) != len(rows):
            raise ValueError("Ambiguous inventory")
        favourites = _rows(
            json.loads(self.favourites.decode(), object_pairs_hook=unique_fields),
            ("type", "pvtId"),
        )
        return obj, favourites

    def without_appended_shortcut(
        self, module_sha: str, favourites_sha: str, slots: tuple[int, ...] = (SLOT,)
    ) -> "DisplayFiles":
        """Accept only appended shortcuts after an unchanged boot inventory."""
        _, favourites = self._read()
        remaining = {f"2{n}" for n in slots}
        while favourites and favourites[-1].get("pvtId") in remaining:
            key = favourites[-1]["pvtId"]
            if favourites[-1] != {"type": _GENERIC, "pvtId": key}:
                break
            remaining.remove(key)
            favourites.pop()
        if len(remaining) == len(slots):
            return self
        base = _encode(favourites)
        if (
            hashlib.sha256(self.modules).hexdigest() != module_sha
            or hashlib.sha256(base).hexdigest() != favourites_sha
        ):
            return self
        return DisplayFiles(self.modules, base)

    def with_smart_home(self, slots: tuple[int, ...] = (SLOT,)) -> "DisplayFiles":
        """Build a fresh first tile from the current station's own rows."""
        obj, favourites = self._read()
        rows = obj["modules"]
        prefixes = {
            r["id"][:6].lower()
            for r in rows
            if r.get("subSystem") == "SCS" and _ID.fullmatch(r["id"])
        }
        if len(prefixes) != 1:
            raise ValueError("Missing or mixed inventory identity")
        prefix = prefixes.pop()
        if not 1 <= len(slots) <= 2 or len(set(slots)) != len(slots):
            raise ValueError("Invalid shortcuts")
        for index, slot in enumerate(slots):
            if type(slot) is not int or not 1 <= slot <= 95:
                raise ValueError("Invalid shortcut address")
            address = f"2{slot}"
            module_id = panel_id(prefix, slot)
            label = "Alarm" if index else _LABEL
            for row in rows:
                if row["id"].lower() == module_id or row.get("name") == label:
                    raise ValueError("Shortcut already exists")
                if row["type"] == "BNOT" and (
                    not _ID.fullmatch(row["id"])
                    or row["id"][7:11].lower() == module_id[7:11]
                    or str(row.get("pvtAddr", ""))[1:] == str(slot)
                ):
                    raise ValueError("Occupied actuator")
            if any(f["type"] == _GENERIC and f["pvtId"] == address for f in favourites):
                raise ValueError("Occupied favourite")
            rows.append(
                {
                    "subSystem": "SCS",
                    "type": "BNOT",
                    "id": module_id,
                    "name": label,
                    "hidden": False,
                }
            )
            favourites.insert(index, {"type": _GENERIC, "pvtId": address})
        return DisplayFiles(_encode(obj), _encode(favourites))
