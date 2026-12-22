"""Station call destination and do not disturb."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import assist
from .api import DOMAIN, StationError, verified
from .coordinator import StationConfigEntry
from .devices import station_device
from .dnd import MODES, OPTIONS, DndSetting, hours, setup_dnd
from .door_session import (
    HA_ENTRANCE_CALLS,
    entrance_calls_enabled,
    entrance_supported,
)

# One station command at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    setup_dnd(entry, async_add_entities, StationDnd)
    if assist.enabled(entry):
        async_add_entities(_assist_selectors(hass, entry))

    coordinator = entry.runtime_data
    if coordinator.door_stream is None:
        return
    added = False

    @callback
    def discover():
        nonlocal added
        if (
            not added
            and coordinator.last_update_success
            and entrance_supported(coordinator.data)
        ):
            added = True
            async_add_entities([EntranceCalls(entry.runtime_data, entry)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


def _assist_selectors(hass, entry):
    """Which assistant answers at the station, and how soon speech counts as over."""
    # Loaded only with the voice assistant: its component is optional.
    from homeassistant.components.assist_pipeline.select import (
        AssistPipelineSelect,
        VadSensitivitySelect,
    )

    choices = (
        AssistPipelineSelect(hass, DOMAIN, entry.unique_id),
        VadSensitivitySelect(hass, entry.unique_id),
    )
    for choice in choices:
        choice._attr_has_entity_name = True
        choice._attr_device_info = station_device(entry)
    return choices


class EntranceCalls(CoordinatorEntity, SelectEntity):
    """Choose whether HA handles subsequent entrance rings."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = HA_ENTRANCE_CALLS

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self.entry = entry
        self._attr_options = ["ha", "app"]
        self._attr_unique_id = f"{entry.unique_id}_{HA_ENTRANCE_CALLS}"
        self._attr_device_info = station_device(entry)

    @property
    def current_option(self):
        # The entry's option, set when it was created, is the start value.
        return "ha" if entrance_calls_enabled(self.entry.options) else "app"

    @property
    def extra_state_attributes(self):
        # The blueprints find this selector by it, whatever it was renamed to.
        return {"handles": "entrance_calls"}

    @property
    def available(self):
        # Unavailable while the station does not answer, as on the C300X.
        return super().available and bool(
            self.entry.data.get("agent_maintenance_token")
        )

    def _set(self, enabled):
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, HA_ENTRANCE_CALLS: enabled}
        )
        self.async_write_ha_state()

    async def async_select_option(self, option):
        if not self.entry.data.get("agent_maintenance_token"):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="maintenance_unavailable"
            )
        try:
            client = await verified(self.hass, self.entry)
            await client.set_entrance_recipient(option)
        except StationError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="recipient_unchanged",
                translation_placeholders={"reason": str(err)},
            ) from None
        self._set(option == "ha")


class StationDnd(DndSetting, SelectEntity):
    def __init__(self, entry):
        super().__init__(entry, "do_not_disturb")
        self._attr_options = list(OPTIONS.values())

    @property
    def current_option(self):
        # A schedule set on the panel is none of the modes HA sets.
        setting = self.setting
        return None if setting is None else OPTIONS.get(setting["mode"])

    async def async_select_option(self, option):
        await self.write(MODES[option], hours(self.setting))
