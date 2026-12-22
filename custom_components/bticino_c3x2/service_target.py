"""Which station, and which outdoor unit, an action targets.

Ported from ``bticino_c300x`` ``service_target.py``: a station or outdoor
unit device, or one of their entities. Each action needs an explicit target.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import probatio as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .api import DOMAIN

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry

# The target picker also offers areas, floors and labels; they are accepted
# by the schema only to be refused with a message that says what to pick.
_UNSUPPORTED = ("area_id", "floor_id", "label_id")
_IDS = vol.Any(str, [str])
TARGET_FIELDS = {
    vol.Optional(key): _IDS for key in ("device_id", "entity_id", *_UNSUPPORTED)
}


@dataclass(frozen=True, slots=True)
class ServiceTarget:
    entry: StationConfigEntry
    unit_id: str | None


def invalid(key: str, **placeholders: str) -> ServiceValidationError:
    """A refused action, named by its text in strings.json."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _ids(value: str | list[str] | None) -> list[str]:
    if value is None or value == "none":
        return []
    items = [value] if isinstance(value, str) else value
    if "all" in items:
        raise invalid("target_unsupported")
    return [item for item in items if item]


def _device_ids(hass: HomeAssistant, call: ServiceCall) -> list[str]:
    if any(_ids(call.data.get(key)) for key in _UNSUPPORTED):
        raise invalid("target_unsupported")
    devices = _ids(call.data.get("device_id"))
    entities = er.async_get(hass)
    for entity_id in _ids(call.data.get("entity_id")):
        entity = entities.async_get(entity_id)
        if entity is None or entity.platform != DOMAIN or entity.device_id is None:
            raise invalid("unknown_entry")
        devices.append(entity.device_id)
    return list(dict.fromkeys(devices))


def resolve_service_target(hass: HomeAssistant, call: ServiceCall) -> ServiceTarget:
    """The one station (and unit) the action targets, or a translated error."""
    device_ids = _device_ids(hass, call)
    if not device_ids:
        raise invalid("entry_id_required")
    if len(device_ids) != 1:
        raise invalid("target_ambiguous")
    device = dr.async_get(hass).async_get(device_ids[0])
    if device is None:
        raise invalid("unknown_entry")
    entry = hass.config_entries.async_get_entry(device.config_entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise invalid("unknown_entry")
    entry = cast("StationConfigEntry", entry)
    if entry.state is not ConfigEntryState.LOADED:
        raise invalid("entry_not_loaded")
    if (DOMAIN, entry.unique_id) in device.identifiers:
        return ServiceTarget(entry, None)
    mark = f"{entry.unique_id}_unit_"
    unit_id = next(
        (
            value.removeprefix(mark)
            for domain, value in device.identifiers
            if domain == DOMAIN and value.startswith(mark)
        ),
        None,
    )
    if unit_id is None:
        # An actuator, intercom or CCTV camera is no station or door.
        raise invalid("target_unsupported")
    return ServiceTarget(entry, unit_id)
