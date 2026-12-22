"""Do not disturb: off, for some hours or always.

The agent announces the change and reads the setting back.
"""

import asyncio

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import api
from .api import DOMAIN, StationError, verified
from .devices import station_device
from .ringer import apply_setting

# The modes HA sets; mode 2, a schedule, is set on the panel only.
OPTIONS = {0: "off", 1: "temporary", 3: "always"}
MODES = {option: mode for mode, option in OPTIONS.items()}
HOURS = range(1, 13)


def valid(setting):
    return (
        isinstance(setting, dict)
        and set(setting) == {"mode", "duration", "until"}
        and all(type(value) is int for value in setting.values())
        and 0 <= setting["mode"] <= 3
        and 0 <= setting["duration"] <= 99
        and setting["until"] >= 0
    )


async def panel_dnd(client):
    """The panel's setting, or None where the agent or the panel gives none."""
    try:
        setting = await client.dnd()
    except StationError:
        return None
    return setting if valid(setting) else None


async def read_dnd(hass, config):
    try:
        client = api.agent(hass, config)
    except StationError:
        return None
    return await panel_dnd(client)


def hours(setting):
    """The silence's duration in hours; 1 when the setting holds none."""
    return setting["duration"] if setting["duration"] in HOURS else 1


async def write_dnd(hass, entry, mode, duration):
    """Set do not disturb and wait for the panel's setting to match."""
    if (
        type(mode) is not int
        or type(duration) is not int
        or mode not in OPTIONS
        or duration not in HOURS
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="invalid_dnd_setting"
        )
    try:
        client = await verified(hass, entry)
        await client.set_dnd(mode, duration)
    except StationError:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="dnd_unconfirmed"
        ) from None
    for delay in (0.3, 0.5, 1, 1):
        await asyncio.sleep(delay)
        setting = await panel_dnd(client)
        if setting and setting["mode"] == mode and setting["duration"] == duration:
            return setting
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="dnd_unconfirmed"
    )


def setup_dnd(entry, async_add_entities, entity_type):
    coordinator = entry.runtime_data
    added = False

    @callback
    def discover():
        nonlocal added
        if not added and coordinator.last_update_success and coordinator.dnd:
            added = True
            async_add_entities([entity_type(entry)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


class DndSetting(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, entry, key):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_device_info = station_device(entry)

    @property
    def available(self):
        return super().available and self.coordinator.dnd is not None

    @property
    def setting(self):
        return self.coordinator.dnd

    async def write(self, mode, duration):
        await apply_setting(self, write_dnd, mode, duration, field="dnd")
