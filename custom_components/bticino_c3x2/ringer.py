"""Station ringer settings. Only the predefined firmware dimensions are writable."""

import asyncio

from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import DOMAIN, StationError, parse_status, verified
from .devices import station_device

DIMENSIONS = {
    "ring_volume": 41,
    "outdoor_volume": 44,
    "indoor_volume": 45,
}


def supported(status, key):
    caps = status.raw.get("capabilities", ())
    return key in caps and "ringer_control" in caps


async def write_setting(hass, entry, key, value):
    if key not in DIMENSIONS or type(value) is not int or not 0 <= value <= 100:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="invalid_ringer_setting"
        )
    sent = False
    try:
        client = await verified(hass, entry)

        async def current():
            status = parse_status(await client.status())
            if status.identity != entry.unique_id or not supported(status, key):
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="ringer_unavailable"
                )
            return status.raw[key]

        if await current() == value:
            return
        sent = True
        confirmed, reply = await client.exchange(f"*#8**#{DIMENSIONS[key]}*{value}##")
        if reply == "*#*0##":
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="ringer_rejected"
            )
        # The station confirms or echoes the dimension it stored.
        if not confirmed and reply != f"*#8**{DIMENSIONS[key]}*{value}##":
            raise ValueError
        for delay in (0, 0.4, 1):
            if delay:
                await asyncio.sleep(delay)
            if await current() == value:
                return
        raise ValueError
    except (ValueError, StationError):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="ringer_unconfirmed" if sent else "station_unverified",
        ) from None


def setup_setting(entry, async_add_entities, key, entity_type):
    coordinator = entry.runtime_data
    added = False

    @callback
    def discover():
        nonlocal added
        if (
            not added
            and coordinator.last_update_success
            and supported(coordinator.data, key)
        ):
            added = True
            async_add_entities([entity_type(entry, key)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


async def apply_setting(entity, write, *args, field=None):
    """Serialize panel writes and publish a confirmed reply without rereading it."""
    coordinator = entity.coordinator
    lock = coordinator.ringer_lock
    if lock.locked() or not entity.available:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="ringer_busy"
        )
    try:
        async with lock:
            result = await write(entity.hass, entity.entry, *args)
    except HomeAssistantError:
        await coordinator.async_full_refresh()
        raise
    if field and isinstance(result, dict):
        coordinator.settings_revision += 1
        if getattr(coordinator, field) != result:
            setattr(coordinator, field, result)
            coordinator.async_update_listeners()
    else:
        await coordinator.async_refresh()


class RingerSetting(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, entry, key):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self.key = key
        if key != "ring_volume":
            self._attr_entity_category = EntityCategory.CONFIG
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_device_info = station_device(entry)

    @property
    def available(self):
        return super().available and supported(self.coordinator.data, self.key)

    async def write(self, value):
        await apply_setting(self, write_setting, self.key, value)
