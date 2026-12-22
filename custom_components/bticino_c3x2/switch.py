"""Answering machine, Wi-Fi power save and image saving."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .agent_client import WIFI_POWER_SAVE
from .answering import setup_answering
from .api import DOMAIN, StationError, verified
from .coordinator import StationConfigEntry
from .devices import station_device
from .equipment import tvcc_device
from .unit_entity import (
    async_track_outdoor_units,
    async_track_tvcc_units,
    unit_device_info,
    unit_unique_id,
)

# One station command at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    setup_answering(entry, async_add_entities)
    if entry.data.get("agent_maintenance_token"):
        async_add_entities([WifiPowerSave(entry.runtime_data, entry)])
    coordinator = entry.runtime_data
    if coordinator.door_stream is None:
        return

    if coordinator.snapshots is not None:
        async_add_entities([SaveImages(entry)])
        # Every outdoor unit has its own switch, also one that first rings later.
        async_track_outdoor_units(
            hass, entry, async_add_entities, lambda unit: [UnitSaveImages(entry, unit)]
        )
        async_track_tvcc_units(
            hass, entry, async_add_entities, lambda unit: [TvccSaveImages(entry, unit)]
        )


class WifiPowerSave(CoordinatorEntity, SwitchEntity):
    """On is the default; off makes the agent keep power save off."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG
    _attr_translation_key = WIFI_POWER_SAVE

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self.entry = entry
        self._attr_unique_id = f"{entry.unique_id}_{WIFI_POWER_SAVE}"
        self._attr_device_info = station_device(entry)

    @property
    def is_on(self):
        # The station holds the setting in RAM only; the entry keeps it.
        return bool(self.entry.options.get(WIFI_POWER_SAVE, True))

    def _keep(self, enabled):
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, WIFI_POWER_SAVE: enabled}
        )
        self.async_write_ha_state()

    async def _set(self, enabled):
        try:
            client = await verified(self.hass, self.entry)
            await client.set_wifi_power_save(enabled)
        except StationError as err:
            if str(err) == "wifi_worker_unavailable":
                # Saved on the station; written once its Wi-Fi worker runs.
                self._keep(enabled)
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="wifi_power_save_pending",
                ) from None
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="wifi_power_save_failed"
            ) from None
        self._keep(enabled)

    async def async_turn_on(self, **kwargs):
        await self._set(True)

    async def async_turn_off(self, **kwargs):
        await self._set(False)


class SaveImages(SwitchEntity):
    """Keep one image of every ring and view; off hides the kept ones as well."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "stream_snapshots"
    _attr_entity_category = EntityCategory.CONFIG
    owner = "station"

    def __init__(self, entry):
        self.entry = entry
        self.snapshots = entry.runtime_data.snapshots
        self._attr_unique_id = f"{entry.unique_id}_stream_snapshots"
        self._attr_device_info = station_device(entry)

    @property
    def is_on(self):
        return self.snapshots.saves(self.owner)

    @property
    def extra_state_attributes(self):
        failure = self.snapshots.last_failure
        return {"last_failure": failure} if failure else {}

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.snapshots.listeners.add(self.async_write_ha_state)
        self.async_on_remove(
            lambda: self.snapshots.listeners.discard(self.async_write_ha_state)
        )

    async def async_turn_on(self, **kwargs):
        await self.snapshots.set_saving(self.owner, True)

    async def async_turn_off(self, **kwargs):
        await self.snapshots.set_saving(self.owner, False)


class UnitSaveImages(SaveImages):
    """The same choice for one outdoor unit, on that unit's device."""

    _attr_translation_key = "save_images"

    def __init__(self, entry, unit):
        super().__init__(entry)
        self.owner = f"unit:{unit.id}"
        self._attr_unique_id = unit_unique_id(entry, unit.id, "save_images")
        self._attr_device_info = unit_device_info(entry, unit)

    @property
    def extra_state_attributes(self):
        return {}


class TvccSaveImages(UnitSaveImages):
    """The same choice for a CCTV camera, on the camera's device."""

    def __init__(self, entry, unit):
        super().__init__(entry, unit)
        self._attr_unique_id = (
            f"{entry.unique_id}_accessory_tvcc_{unit.where}_save_images"
        )
        self._attr_device_info = tvcc_device(entry, unit.where)
