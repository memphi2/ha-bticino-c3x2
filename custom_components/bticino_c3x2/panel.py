"""Optional brightness control for an already active C3X2 panel."""

from homeassistant.components.number import RestoreNumber
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import DOMAIN, StationError, verified
from .devices import station_device


async def set_panel_level(hass, entry, value):
    if type(value) is not int or not 1 <= value <= 100:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="invalid_panel_level"
        )
    if "panel_level" not in entry.runtime_data.data.raw:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="panel_unavailable"
        )
    try:
        client = await verified(hass, entry)
        if not await client.panel(value):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_unconfirmed"
            )
    except StationError:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="panel_unconfirmed"
        ) from None


class PanelBrightness(CoordinatorEntity, RestoreNumber):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "panel_brightness"
    _attr_native_unit_of_measurement = "%"
    _attr_native_min_value = 1
    _attr_native_max_value = 100
    _attr_native_step = 1

    def __init__(self, entry):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self.busy = False
        self._attr_unique_id = f"{entry.unique_id}_panel_brightness"
        self._attr_device_info = station_device(entry)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        previous = await self.async_get_last_number_data()
        if (
            previous
            and isinstance(previous.native_value, (int, float))
            and 1 <= previous.native_value <= 100
        ):
            self._attr_native_value = previous.native_value
        self._remember_level()

    def _remember_level(self):
        status = self.coordinator.data.raw
        if self.coordinator.last_update_success and self._awake():
            self._attr_native_value = status["panel_level"]

    def _awake(self):
        status = self.coordinator.data.raw
        return "panel_level" in status and status.get("panel_lit") != 0

    @callback
    def _handle_coordinator_update(self):
        self._remember_level()
        super()._handle_coordinator_update()

    async def async_set_native_value(self, value):
        if (
            self.busy
            or not self.available
            or not self._awake()
            or not float(value).is_integer()
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_busy"
            )
        self.busy = True
        try:
            await set_panel_level(self.hass, self.entry, int(value))
        finally:
            self.busy = False
            await self.coordinator.async_refresh()
