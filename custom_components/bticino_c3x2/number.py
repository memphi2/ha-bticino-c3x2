"""Station volumes and panel brightness, confirmed by a fresh station read."""

from homeassistant.components.number import NumberDeviceClass, NumberEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import DOMAIN
from .coordinator import StationConfigEntry
from .dnd import MODES, OPTIONS, DndSetting, hours, setup_dnd
from .panel import PanelBrightness
from .ringer import RingerSetting, setup_setting

# One station command at a time.
PARALLEL_UPDATES = 1

# The writable volumes; each key is also the entity's translation key.
VOLUMES = ("ring_volume", "outdoor_volume", "indoor_volume")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    added_panel = False
    coordinator = entry.runtime_data
    known_panel = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{entry.unique_id}_panel_brightness"
    )

    @callback
    def discover_panel():
        nonlocal added_panel
        if (
            not added_panel
            and coordinator.last_update_success
            and (known_panel or "panel_level" in coordinator.data.raw)
        ):
            added_panel = True
            async_add_entities([PanelBrightness(entry)])

    entry.async_on_unload(coordinator.async_add_listener(discover_panel))
    discover_panel()
    for key in VOLUMES:
        setup_setting(entry, async_add_entities, key, StationVolume)
    setup_dnd(entry, async_add_entities, StationDndDuration)


class StationDndDuration(DndSetting, NumberEntity):
    """The hours of a temporary silence, as in the panel's dialog."""

    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = "h"
    _attr_native_min_value = 1
    _attr_native_max_value = 12
    _attr_native_step = 1

    def __init__(self, entry):
        super().__init__(entry, "do_not_disturb_duration")

    @property
    def available(self):
        return super().available and self.setting["mode"] == MODES["temporary"]

    @property
    def native_value(self):
        setting = self.setting
        return None if setting is None else hours(setting)

    async def async_set_native_value(self, value):
        if not float(value).is_integer():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="invalid_dnd_setting"
            )
        mode = self.setting["mode"]
        if mode not in OPTIONS:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="dnd_scheduled"
            )
        # A duration is set only with a temporary silence, which starts
        # anew with it.
        if mode != MODES["temporary"]:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="dnd_duration_temporary"
            )
        await self.write(mode, int(value))


class StationVolume(RingerSetting, NumberEntity):
    _attr_native_unit_of_measurement = "%"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1

    @property
    def native_value(self):
        return self.coordinator.data.raw.get(self.key)

    def __init__(self, entry, key):
        super().__init__(entry, key)
        self._attr_translation_key = key

    async def async_set_native_value(self, value):
        if not float(value).is_integer():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="volume_not_whole"
            )
        await self.write(int(value))
