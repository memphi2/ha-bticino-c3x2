"""Station connectivity, from the last authenticated status probe, and panel backlight."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import StationConfigEntry
from .devices import station_device
from .unit_platforms import async_setup_unit_binary_sensors

# Every state comes from the coordinator.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([StationConnection(entry)])
    async_setup_unit_binary_sensors(hass, entry, async_add_entities)
    coordinator = entry.runtime_data
    added = False

    @callback
    def discover():
        nonlocal added
        status = coordinator.data.raw
        if (
            not added
            and coordinator.last_update_success
            and (
                "panel_lit" in status
                or status.get("metrics", {}).get("panel_brightness_pct") == 0
            )
        ):
            added = True
            async_add_entities([PanelBacklight(entry)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


class PanelBacklight(CoordinatorEntity, BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "panel_lit"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry):
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.unique_id}_panel_lit"
        self._attr_device_info = station_device(entry)

    @property
    def is_on(self):
        status = self.coordinator.data.raw
        if "panel_lit" in status:
            return bool(status["panel_lit"])
        if status.get("metrics", {}).get("panel_brightness_pct") == 0:
            return False
        return None


class StationConnection(CoordinatorEntity, BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "connection"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry):
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.unique_id}_connection"
        self._attr_device_info = station_device(entry)

    @property
    def available(self):
        # A failed poll is the observed off state until the entry unloads.
        return True

    @property
    def is_on(self):
        return self.coordinator.last_update_success

    @property
    def extra_state_attributes(self):
        return {
            "agent_version": getattr(self.coordinator, "agent_release", None)
            or self.coordinator.data.agent_version
        }
