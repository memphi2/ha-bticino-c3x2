"""Decode station objects without choosing between contradictory fields."""

import json
from typing import Never


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Duplicate station field")
        fields[key] = value
    return fields


def _reject_constant(token: str) -> Never:
    raise ValueError("Invalid JSON numeric literal")


def load_object(payload: str | bytes) -> object:
    return json.loads(
        payload, object_pairs_hook=unique_fields, parse_constant=_reject_constant
    )
