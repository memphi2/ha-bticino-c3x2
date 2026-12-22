"""Home Assistant devices: the indoor station and every outdoor station beneath it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo

from .api import DOMAIN, Status
from .manual import selected
from .targets import Target

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry

OUTDOOR_UNIT_MODEL = "Outdoor station"


def station_device(entry: StationConfigEntry) -> DeviceInfo:
    assert entry.unique_id is not None
    return DeviceInfo(identifiers={(DOMAIN, entry.unique_id)})


def unit_identifier(entry: StationConfigEntry, address: str) -> tuple[str, str]:
    return (DOMAIN, f"{entry.unique_id}_unit_{address.partition('#')[0]}")


def unit_device(entry: StationConfigEntry, status: Status, address: str) -> DeviceInfo:
    """The outdoor station with this SCS address, or the indoor station without one."""
    base = address.partition("#")[0]
    unit = next(
        (u for u in status.outdoor_units if u.address.partition("#")[0] == base), None
    )
    if unit is None:
        return station_device(entry)
    return DeviceInfo(
        identifiers={unit_identifier(entry, base)},
        **(
            {"name": unit.name}
            if unit.name
            else {
                "translation_key": "outdoor_unit",
                "translation_placeholders": {"unit": unit.address},
            }
        ),
        manufacturer="BTicino",
        model=OUTDOOR_UNIT_MODEL,
        **_beneath_station(entry).as_dict(),
    )


def _beneath_station(entry: StationConfigEntry) -> DeviceInfo:
    """Link to the registered indoor station by its registry id."""
    hass = getattr(entry.runtime_data, "hass", None)
    station = hass and registered_station(hass, entry)
    return DeviceInfo(via_device_id=station.id) if station else DeviceInfo()


def registered_station(
    hass: HomeAssistant, entry: StationConfigEntry
) -> dr.DeviceEntry | None:
    """The indoor station's registry entry, or None."""
    if entry.unique_id is None:
        return None
    return dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )


def target_device(
    entry: StationConfigEntry, status: Status, target: Target | None
) -> DeviceInfo:
    """A lock belongs to the outdoor station it opens; lights stay with the station."""
    if (
        target is not None
        and target.kind == "BNDL"
        and target not in getattr(status, "manual", ())
        and all(
            selected(status, where, "lock") == "auto"
            for where in {target.address, target.address.partition("#")[0]}
        )
    ):
        return unit_device(entry, status, target.address)
    return station_device(entry)


def ensure_station(
    hass: HomeAssistant, entry: StationConfigEntry, status: Status
) -> None:
    """Register the indoor station before a device beneath it refers to it."""
    revision = status.raw.get("hardware_revision")
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, status.identity)},
        manufacturer="BTicino",
        name="BTicino C3X2",
        model="Classe 300X2",
        sw_version=status.firmware,
        **({"hw_version": revision} if revision else {}),
    )
