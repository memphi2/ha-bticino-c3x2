"""Momentary controls for addressed, visible station modules."""

from datetime import timedelta

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import assist
from .api import DOMAIN, SUPPORTED_FIRMWARE, StationError, verified
from .call_registry import SIGNAL_CALLS_CHANGED
from .control import press_target
from .coordinator import StationConfigEntry
from .devices import ensure_station, station_device, target_device
from .door_sound import DEVICE_PROFILE, PROFILES
from .equipment import (
    BUTTONS,
    CALL_KINDS,
    MODELS,
    accessory_key,
    can_call,
    equipment_device,
    hang_up,
    intercom_call,
    press,
    watch_intercom,
)
from .hum_learning import learn
from .panel_extras import POWER
from .panel_launch import BINARY
from .panel_pages import ROOMS
from .panel_session import PanelSession
from .smart_home import LISTEN, OPTION
from .unit_entity import async_track_outdoor_units
from .unit_platforms import UnitEntity, async_setup_unit_buttons, door_lock_unit

# A second press of a button is refused, not queued (_once); presses of
# different buttons wait for each other in send_frames.
PARALLEL_UPDATES = 0


async def _once(button, action, *args):
    """Run one press at a time; a second press meanwhile is refused."""
    if button._busy or not button.available:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="control_busy"
        )
    button._busy = True
    try:
        await action(*args)
    finally:
        button._busy = False


def smart_home_configured(entry, coordinator):
    """Smart Home runs on its firmware once the user set up a page for it.

    Pages, rooms, the Energy page or the station shortcut count. The
    visitor page alone, shown by default, does not prepare the display.
    """
    if coordinator.data.firmware != SUPPORTED_FIRMWARE:
        return False
    options = entry.options
    return bool(
        options.get(OPTION)
        or options.get(ROOMS)
        or options.get(POWER)
        or (options.get(LISTEN) and getattr(coordinator, "snapshots", None) is not None)
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    added = {}
    if smart_home_configured(entry, coordinator) and await hass.async_add_executor_job(
        BINARY.is_file
    ):
        # The display favourite belongs to the entry even when the HA button
        # is disabled in the entity registry.
        coordinator.smart_home = PanelSession(hass, entry)
        coordinator.smart_home.start()
        async_add_entities([SmartHomeButton(coordinator, entry)])
    else:
        drop_smart_home_button(hass, entry)
    if assist.enabled(entry):
        async_add_entities([AssistListen(entry)])
    else:
        assist.forget(hass, entry)
    if entry.data.get("agent_maintenance_token"):
        async_add_entities([Reboot(coordinator, entry)])

    @callback
    def discover():
        if coordinator.last_update_success:
            for target in coordinator.data.targets:
                key = (target.kind, target.module_id)
                if key in added and added[key] != target.name:
                    # A name is part of the entity's translated name, fixed
                    # when it is added: a module the station renamed reloads
                    # the entry.
                    hass.config_entries.async_schedule_reload(entry.entry_id)
                    return
                # The lock of a known outdoor unit is that unit's door button.
                if door_lock_unit(entry, target) is not None:
                    continue
                if key not in added:
                    if not added:
                        ensure_station(hass, entry, coordinator.data)
                    added[key] = target.name
                    async_add_entities([ModuleButton(coordinator, entry, key)])

    @callback
    def discover_equipment():
        if not coordinator.last_update_success:
            return
        for target in coordinator.data.equipment:
            key = (target.kind, target.module_id)
            if key in added and added[key] != target.name:
                hass.config_entries.async_schedule_reload(entry.entry_id)
                return
            if key not in added and target.kind in BUTTONS:
                ensure_station(hass, entry, coordinator.data)
                added[key] = target.name
                new = [EquipmentButton(coordinator, entry, key)]
                if target.kind in CALL_KINDS and "hangup" not in added:
                    added["hangup"] = None
                    new.append(IntercomHangup(entry))
                async_add_entities(new)

    entry.async_on_unload(coordinator.async_add_listener(discover))
    entry.async_on_unload(coordinator.async_add_listener(discover_equipment))
    discover()
    discover_equipment()
    async_setup_unit_buttons(hass, entry, async_add_entities)
    if coordinator.door_stream is not None:
        ensure_station(hass, entry, coordinator.data)
        async_track_outdoor_units(
            hass,
            entry,
            async_add_entities,
            lambda unit: (
                [
                    LearnHum(entry, unit, device=False),
                    LearnHum(entry, unit, device=True),
                ]
                if unit.video is not False
                else []
            ),
        )


class LearnHum(UnitEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _busy = False

    def __init__(self, entry, unit, *, device):
        self.device = device
        self._attr_translation_key = "learn_hum_device" if device else "learn_hum"
        super().__init__(entry, unit, self._attr_translation_key)

    @property
    def extra_state_attributes(self):
        if self.device:
            profile = self.entry.options.get(DEVICE_PROFILE, {})
            if profile.get("unit") != self.unit_id:
                return {}
        else:
            profile = self.entry.options.get(PROFILES, {}).get(self._unit.where, {})
        return {
            key: profile[key]
            for key in ("hz", "mode", "reduction_db", "learned_at")
            if key in profile
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self.entry.add_update_listener(self._profile_changed))

    async def _profile_changed(self, hass, entry):
        self.async_write_ha_state()

    async def async_request_call[T](self, coro):
        return await coro

    async def async_press(self):
        await _once(self, learn, self.hass, self.entry, self.unit_id, self.device)


def drop_smart_home_button(hass, entry):
    """No pages or no panel archive: the button goes from the registry, too."""
    registry = er.async_get(hass)
    unused = registry.async_get_entity_id(
        "button", DOMAIN, f"{entry.unique_id}_smart_home"
    )
    if unused is not None:
        registry.async_remove(unused)


class Reboot(CoordinatorEntity, ButtonEntity):
    """Restart the station. Home Assistant puts the agent back afterwards.

    Unavailable while the station does not answer, as on the C300X.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "reboot"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG
    _busy = False

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self.entry = entry
        self._attr_unique_id = f"{entry.unique_id}_reboot"
        self._attr_device_info = station_device(entry)

    async def async_press(self):
        await _once(self, self._reboot)

    async def _reboot(self):
        try:
            await (await verified(self.hass, self.entry)).reboot()
        except StationError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="reboot_failed",
                translation_placeholders={"reason": str(err)},
            ) from None


class ModuleButton(CoordinatorEntity, ButtonEntity):
    _unrecorded_attributes = frozenset({"estimated_on_until"})
    _until = None
    _expiry = None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if self.key[0] == "BNSL":
            feed = self.coordinator.feed
            feed.listeners.add(self)
            self.async_on_remove(lambda: feed.listeners.discard(self))
            self.async_on_remove(self._cancel_timer)
            self.async_on_remove(self.entry.add_update_listener(self._duration_changed))

    async def _duration_changed(self, hass, entry):
        if self._until and self._duration != entry.options.get("stair_light_seconds"):
            self.lost()

    def _cancel_timer(self):
        if self._expiry:
            self._expiry.cancel()
            self._expiry = None

    def lost(self):
        if self._until:
            self._cancel_timer()
            self._until = None
            self.async_write_ha_state()

    def received(self, kind, data=None):
        if kind == "ready":
            self.lost()
        elif (
            kind == "stair_light_activated"
            and self.entry.options.get("stair_light_seconds")
            and self.target
            and data["address"] == self.target.address
        ):
            self._cancel_timer()
            seconds = self._duration = self.entry.options["stair_light_seconds"]
            self._until = dt_util.utcnow() + timedelta(seconds=seconds)
            self._expiry = self.hass.loop.call_later(seconds, self.lost)
            self.async_write_ha_state()

    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, key):
        super().__init__(coordinator)
        self.entry = entry
        self.key = key
        self._busy = False
        self._attr_device_info = target_device(entry, coordinator.data, self.target)
        self._attr_unique_id = f"{entry.unique_id}_{key[0]}_{key[1]}"
        self._attr_translation_placeholders = self._placeholders()
        # The card tells a lock from a light by this key.
        self._attr_translation_key = (
            "open_door" if key[0] == "BNDL" else "staircase_light"
        )

    @property
    def target(self):
        return next(
            (
                t
                for t in self.coordinator.data.targets
                if (t.kind, t.module_id) == self.key
            ),
            None,
        )

    def _placeholders(self):
        target = self.target
        return {"target": (target.name or target.address) if target else "–"}

    @property
    def available(self):
        return super().available and self.target is not None

    @property
    def extra_state_attributes(self):
        if target := self.target:
            result = {"scs_address": target.address}
            if self._until:
                result["estimated_on_until"] = self._until.isoformat()
            return result
        return {}

    async def async_press(self):
        await _once(self, press_target, self.hass, self.entry, self.target)


class EquipmentButton(CoordinatorEntity, ButtonEntity):
    """One button for an actuator or an intercom call."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, entry, key):
        super().__init__(coordinator)
        self.entry = entry
        self.key = key
        self._busy = False
        self._attr_device_info = equipment_device(entry, self.target)
        target = self.target
        # Unique ids and names as in the C300X integration: an actuator's
        # button carries the module's name, an intercom's is "Call".
        if key[0] == "BNOT":
            self._attr_unique_id = (
                f"{entry.unique_id}_device_activation_station_actuator_{target.address}"
            )
            if target.name:
                self._attr_name = target.name
        elif key[0] in MODELS:
            self._attr_unique_id = f"{entry.unique_id}_{accessory_key(target)}_call"
        else:
            self._attr_unique_id = f"{entry.unique_id}_{BUTTONS[key[0]]}"
        self._attr_translation_key = BUTTONS[key[0]]

    @property
    def target(self):
        return next(
            (
                t
                for t in self.coordinator.data.equipment
                if (t.kind, t.module_id) == self.key
            ),
            None,
        )

    @property
    def available(self):
        return super().available and self.target is not None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if self.key[0] in CALL_KINDS:
            sessions = self.coordinator.feed.sessions
            last = None

            @callback
            def changed(entry_id=None):
                nonlocal last
                if entry_id is not None and entry_id != self.entry.entry_id:
                    return
                state = self.extra_state_attributes
                if state != last:
                    last = state
                    self.async_write_ha_state()

            sessions.listeners.add(changed)
            self.async_on_remove(lambda: sessions.listeners.discard(changed))
            self.async_on_remove(
                async_dispatcher_connect(self.hass, SIGNAL_CALLS_CHANGED, changed)
            )
            self.async_on_remove(watch_intercom(self.hass, self.entry, changed))

    @property
    def extra_state_attributes(self):
        target = self.target
        if target is None:
            return {}
        attributes = {"scs_address": target.address, "equipment": BUTTONS[target.kind]}
        if target.kind in CALL_KINDS:
            # The card offers the hang-up in place of the call meanwhile.
            call = intercom_call(self.entry)
            attributes["calling"] = call is not None and call[1] == target
            attributes["can_call"] = can_call(self.entry)
        return attributes

    async def async_press(self):
        await _once(self, press, self.hass, self.entry, self.target)


class IntercomHangup(ButtonEntity):
    """Ends the intercom call started from Home Assistant."""

    _attr_has_entity_name = True
    _attr_translation_key = "intercom_hangup"

    def __init__(self, entry):
        self.entry = entry
        self._attr_unique_id = f"{entry.unique_id}_intercom_hangup"
        self._attr_device_info = station_device(entry)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            watch_intercom(self.hass, self.entry, self.async_write_ha_state)
        )

    @property
    def available(self):
        return intercom_call(self.entry) is not None

    async def async_press(self):
        await hang_up(self.hass, self.entry)


class AssistListen(ButtonEntity):
    """Push to talk: the station listens and its Assist satellite takes what is said."""

    _attr_has_entity_name = True
    _attr_translation_key = "assist_listen"

    def __init__(self, entry):
        self.entry = entry
        self._attr_unique_id = f"{entry.unique_id}_assist_listen"
        self._attr_device_info = station_device(entry)

    async def async_press(self):
        voice = self.entry.runtime_data.assist
        if voice is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="assist_satellite_not_loaded"
            )
        voice.listen()


class SmartHomeButton(CoordinatorEntity, ButtonEntity):
    """Show the selected HA entities until Back, an incoming call or idle."""

    _attr_has_entity_name = True
    _attr_translation_key = "smart_home"

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self.session = coordinator.smart_home
        self._attr_unique_id = f"{entry.unique_id}_smart_home"
        self._attr_device_info = station_device(entry)

    async def async_press(self):
        await self.session.open()
