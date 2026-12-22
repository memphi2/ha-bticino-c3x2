"""Deliver HA messages through the station's Smart Home session."""

from homeassistant.components.notify import NotifyEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import DOMAIN
from .coordinator import StationConfigEntry, StationCoordinator
from .devices import station_device
from .service_target import invalid

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([PanelNotice(entry)])


class PanelNotice(CoordinatorEntity[StationCoordinator], NotifyEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "panel_notice"

    def __init__(self, entry: StationConfigEntry) -> None:
        super().__init__(entry.runtime_data)
        self._attr_unique_id = f"{entry.unique_id}_panel_notice"
        self._attr_device_info = station_device(entry)

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        text = message.strip()
        if not 1 <= len(text) <= 48:
            raise invalid("panel_message_length")
        panel = self.coordinator.smart_home
        if panel is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_unavailable"
            )
        await panel.notify(text, True)
