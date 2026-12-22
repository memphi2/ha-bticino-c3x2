"""The entrance cards the card setup hint offers besides the station card.

Ported from ``bticino_c300x`` ``card_inventory.py`` and ``card_targets.py``.
There the units come from the unit list the agent reports, kept in the entry;
here from the call registry. The C300X offer's named cameras and other
equipment are left out: this integration has no such card targets.
"""

from dataclasses import dataclass

from homeassistant.helpers import device_registry as dr

from .call_registry import entry_call_registry
from .door_session import live_view_enabled
from .unit_entity import unit_device_identifier


@dataclass(frozen=True, slots=True)
class UnitCard:
    """One additional entrance: its unit, its device and whether it has a camera."""

    id: str
    device_id: str
    video: bool


@dataclass(frozen=True, slots=True)
class CardOffer:
    units: tuple[UnitCard, ...] = ()

    @property
    def keys(self):
        return tuple(unit.id for unit in self.units)

    def placeholders(self):
        return {"additional_units": str(len(self.units))}


def additional_units(entry):
    """The ids of the station's outdoor units besides its default unit.

    Empty while the entry has no fixed unit cameras: the card knows an
    entrance by its camera.
    """
    runtime = getattr(entry, "runtime_data", None)
    registry = entry_call_registry(entry)
    if (
        registry is None
        or not registry.loaded
        or registry.default_unit is None
        or not live_view_enabled(entry.options)
        or getattr(runtime, "snapshots", None) is None
    ):
        return ()
    return tuple(
        sorted(
            unit_id for unit_id in registry.units if unit_id != registry.default_unit
        )
    )


def card_offer(hass, entry):
    """The additional entrances whose device Home Assistant has registered."""
    wanted = additional_units(entry)
    if not wanted:
        return CardOffer()
    devices = dr.async_get(hass)
    registry = entry_call_registry(entry)
    units = []
    for unit_id in wanted:
        device = devices.async_get_device_by_identifier(
            unit_device_identifier(entry, unit_id), entry.entry_id
        )
        if device is None or device.disabled_by:
            continue
        units.append(
            UnitCard(unit_id, device.id, registry.unit(unit_id).video is not False)
        )
    return CardOffer(tuple(units))
