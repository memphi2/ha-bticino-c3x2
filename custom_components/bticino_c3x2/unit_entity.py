"""Entities of one outdoor unit, on its own device below the station.

Ported from ``bticino_c300x`` ``unit_entity.py``. Identifiers keep the form
this integration already gave its outdoor stations.
"""

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .api import DOMAIN
from .call_registry import (
    SIGNAL_OUTDOOR_UNITS_CHANGED,
    entry_call_registry,
    tvcc_units,
)
from .devices import (
    OUTDOOR_UNIT_MODEL,
    ensure_station,
    registered_station,
    unit_identifier,
)


def unit_unique_id(entry, unit_id, key):
    """Unique id of an outdoor unit entity."""
    return f"{entry.unique_id}_unit_{unit_id}_{key}"


def unit_device_identifier(entry, unit_id):
    return (DOMAIN, f"{entry.unique_id}_unit_{unit_id}")


def unit_device_info(entry, unit) -> DeviceInfo:
    """Link an entity to its unit's device, registered by async_register_unit_device."""
    return DeviceInfo(identifiers={unit_device_identifier(entry, unit.id)})


@callback
def async_register_unit_device(hass, entry, unit):
    """The unit's device below the station: the station's name for it, else its address."""
    devices = dr.async_get(hass)
    ensure_station(hass, entry, entry.runtime_data.data)
    station = registered_station(hass, entry)
    identifiers = {unit_device_identifier(entry, unit.id)}
    registry = entry_call_registry(entry)
    first = next(
        (
            other
            for other in (registry.units.values() if registry is not None else ())
            if other.source == "inventory" and other.action_where == unit.action_where
        ),
        None,
    )
    if first is not None and first.id == unit.id:
        # The identifier a lock at this address names its outdoor station by.
        identifiers.add(unit_identifier(entry, unit.where))
    names = (
        {"name": unit.name}
        if unit.name
        else {
            "translation_key": "outdoor_unit",
            "translation_placeholders": {"unit": unit.where},
        }
    )
    devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=identifiers,
        via_device_id=station.id if station is not None else None,
        manufacturer="BTicino",
        model=OUTDOOR_UNIT_MODEL,
        **names,
    )


@callback
def async_track_outdoor_units(hass, entry, add_entities, build):
    """Add the entities of every unit the station has, and of units it learns later."""
    added = set()

    @callback
    def add_new(entry_id=None):
        if entry_id is not None and entry_id != entry.entry_id:
            return
        registry = entry_call_registry(entry)
        if registry is None:
            return
        entities = []
        for unit in registry.units.values():
            # A unit the station renamed: its device takes the new name.
            async_register_unit_device(hass, entry, unit)
            if unit.id not in added:
                added.add(unit.id)
                entities.extend(build(unit))
        if entities:
            add_entities(entities)

    add_new()
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, add_new)
    )


@callback
def async_track_tvcc_units(hass, entry, add_entities, build):
    """Add the entities of every CCTV camera the station has, and of later ones."""
    coordinator = entry.runtime_data
    added = set()

    @callback
    def add_new():
        if not coordinator.last_update_success:
            return
        new = [u for u in tvcc_units(entry) if u.id not in added]
        if new:
            ensure_station(hass, entry, coordinator.data)
            added.update(unit.id for unit in new)
            add_entities([entity for unit in new for entity in build(unit)])

    entry.async_on_unload(coordinator.async_add_listener(add_new))
    add_new()
