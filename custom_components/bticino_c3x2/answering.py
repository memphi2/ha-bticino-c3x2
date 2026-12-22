"""The answering machine, switched and read through the agent, as in the C300X integration.

The answering machine applies and stores the setting. The agent switches it
and asks for its state; the greeting message is an attribute.
"""

import asyncio

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import api
from .api import DOMAIN, StationError, verified
from .devices import station_device
from .ringer import apply_setting


def valid(state):
    return (
        isinstance(state, dict)
        and set(state) == {"enabled", "greeting"}
        and all(type(value) is bool for value in state.values())
    )


async def machine_state(client):
    """The answering machine's state, or None where the agent or it gives none."""
    try:
        state = await client.answering()
    except StationError:
        return None
    return state if valid(state) else None


async def read_answering(hass, config):
    try:
        client = api.agent(hass, config)
    except StationError:
        return None
    return await machine_state(client)


async def write_answering(hass, entry, enabled):
    """Switch the answering machine and wait for it to report the setting."""
    if type(enabled) is not bool:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="answering_unconfirmed"
        )
    try:
        client = await verified(hass, entry)
        await client.set_answering(int(enabled))
    except StationError:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="answering_unconfirmed"
        ) from None
    for delay in (0, 0.3, 0.5, 1):
        await asyncio.sleep(delay)
        state = await machine_state(client)
        if state and state["enabled"] is enabled:
            return state
    raise HomeAssistantError(
        translation_domain=DOMAIN, translation_key="answering_unconfirmed"
    )


def setup_answering(entry, async_add_entities):
    coordinator = entry.runtime_data
    added = False

    @callback
    def discover():
        nonlocal added
        if not added and coordinator.last_update_success and coordinator.answering:
            added = True
            async_add_entities([AnsweringMachine(entry)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


class AnsweringMachine(CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "answering_machine"

    def __init__(self, entry):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self._attr_unique_id = f"{entry.unique_id}_answering_machine"
        self._attr_device_info = station_device(entry)

    @property
    def available(self):
        return super().available and self.coordinator.answering is not None

    @property
    def is_on(self):
        state = self.coordinator.answering
        return None if state is None else state["enabled"]

    @property
    def extra_state_attributes(self):
        state = self.coordinator.answering
        return {
            "greeting_message_enabled": None if state is None else state["greeting"]
        }

    async def _write(self, enabled):
        await apply_setting(self, write_answering, enabled, field="answering")

    async def async_turn_on(self, **kwargs):
        await self._write(True)

    async def async_turn_off(self, **kwargs):
        await self._write(False)
