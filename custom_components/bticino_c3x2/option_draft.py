"""One private draft per dialog. Only Finish may apply it."""

import probatio as vol
from homeassistant import data_entry_flow

from . import audio_options, device_installer, ram_guard, snapshots
from .display_overlay import ALARM_ACTION, ALARM_ADDRESS, ALARM_FAV, HOME_ADDRESS
from .door_session import HA_ENTRANCE_CALLS, INTERNET_CHECK, LIVE_VIEW, STREAM_OPTIONS
from .door_sound import patch_values
from .equipment import intercom_active
from .manual import LINKS, MANUAL
from .panel_access import ACCESS, ALARMO
from .panel_details import WEATHER
from .panel_extras import ENERGY_FIELDS, ENERGY_START, POWER
from .panel_pages import HIDDEN, ORDER, ROOMS, SPECIAL_POSITIONS
from .panel_scripts import SCRIPTS
from .panel_tiles import TILES
from .panel_visitors import MISSED_ONLY
from .smart_home import (
    ASSIST,
    LISTEN,
    ONLINE_MAPS,
    OPTION,
    RETURN_AFTER,
    VISITORS,
    WALL_EDIT,
)
from .video import ENCODER_OPTIONS
from .visitor_ai import CONF_AI_TASK_ENTITY

# Keep each form's menu and its return path together.
MENU_PAGES = {
    "video": ("features", "picture_quality", "visitor_snapshot", "video_channel"),
    "audio": audio_options.AUDIO_MENU,
    "speech_ai": ("speech", "stt", "ai"),
    "system": ("connection", "storage", "stop_ram"),
}

PANEL_KEYS = {
    TILES,
    SCRIPTS,
    "panel_camera_settings",
    POWER,
    ENERGY_START,
    *ENERGY_FIELDS.values(),
    MISSED_ONLY,
    OPTION,
    ROOMS,
    ORDER,
    SPECIAL_POSITIONS,
    HIDDEN,
    LISTEN,
    HOME_ADDRESS,
    ALARM_ADDRESS,
    ALARM_FAV,
    ALARM_ACTION,
    VISITORS,
    WALL_EDIT,
    ASSIST,
    ONLINE_MAPS,
    ACCESS,
    ALARMO,
    WEATHER,
}
STATION_KEYS = {
    HA_ENTRANCE_CALLS,
    LIVE_VIEW,
    INTERNET_CHECK,
    device_installer.AUTO_UPDATE,
    device_installer.STATION_PATCHES,
    device_installer.FREE_CHANNEL,
    *STREAM_OPTIONS,
    *ENCODER_OPTIONS,
    snapshots.CONF_STATION_QUALITY,
    snapshots.CONF_PHOTO_DELAY,
    *PANEL_KEYS,
}
STORAGE_KEYS = {ram_guard.RECORDINGS, *ram_guard.KEPT}
INVENTORY_KEYS = {MANUAL, LINKS}


def grouped(schema, groups, errors, *, expanded=()):
    """Move secondary controls into native, initially collapsed sections."""
    fields = dict(schema.schema)
    sections = {}
    for name, keys in groups.items():
        nested = {k: fields.pop(k) for k in list(fields) if k in keys}
        if nested:
            # HA uses the section default instead of initializing its children.
            # Seed the complete group, including false switches and optional values.
            initial = {}
            for field in nested:
                value = (field.description or {}).get("suggested_value")
                if value is None and field.default is not vol.UNDEFINED:
                    value = field.default()
                if value is not None:
                    initial[str(field)] = value
            marker = (
                vol.Required(name, default=initial.copy)
                if initial
                else vol.Optional(name)
            )
            sections[marker] = data_entry_flow.section(
                vol.Schema(nested),
                {"collapsed": name not in expanded and not errors.keys() & keys},
            )
    return vol.Schema(fields | sections)


def unpack(values, *sections):
    if values is None:
        return None
    result = dict(values)
    for name in sections:
        result.update(result.pop(name, {}))
    return result


def busy(entry, *, allow_learning=False):
    runtime = getattr(entry, "runtime_data", None)
    sessions = getattr(getattr(runtime, "feed", None), "sessions", None)
    return bool(
        runtime
        and (
            (sessions and sessions.kind not in (None, "idle"))
            or runtime.units.current_call
            or (
                runtime.door_stream
                and (
                    runtime.door_stream.kind
                    or (
                        not allow_learning
                        and getattr(runtime.door_stream, "learning", None)
                    )
                )
            )
            or intercom_active(entry)
        )
    )


class OptionDraft:
    """Replace only fields edited here, preserving concurrent entity updates."""

    _draft = None

    @property
    def _area_options(self):
        if self._draft is None:
            self._initial = dict(self.config_entry.options)
            self._draft = self._initial.copy()
        return self._draft

    def _stage(self, changes, emptied=()):
        options = self._area_options
        options.update(changes)
        for key in emptied:
            options.pop(key, None)

    def _changes(self):
        draft = self._area_options
        return {
            key
            for key in self._initial.keys() | draft.keys()
            if self._initial.get(key) != draft.get(key)
        }

    async def async_step_done(self, user_input=None):
        changed = self._changes()
        entry = self.config_entry
        if not changed:
            return self.async_create_entry(data=None)
        # A concurrent edit of a related field can invalidate permissions or links.
        checked = changed.copy()
        for group in (
            PANEL_KEYS | {LIVE_VIEW, RETURN_AFTER},
            INVENTORY_KEYS,
            set(audio_options.AUDIO_KEYS),
        ):
            if group & changed:
                checked.update(group)
        if any(entry.options.get(k) != self._initial.get(k) for k in checked):
            return self.async_abort(reason="options_changed")
        merged = dict(entry.options)
        for key in changed:
            if key in self._draft:
                merged[key] = self._draft[key]
            else:
                merged.pop(key, None)
        inventory = bool(changed & INVENTORY_KEYS)
        reload_entry = bool(
            # The voice assistant's entities come and go with its switch.
            changed & (STATION_KEYS | INVENTORY_KEYS | {CONF_AI_TASK_ENTITY, ASSIST})
            or patch_values(merged) != patch_values(entry.options)
        )
        storage = bool(changed & STORAGE_KEYS)
        if reload_entry or storage:
            if user_input is None:
                step = "done"
                if storage:
                    step = "done_with_storage" if reload_entry else "done_storage"
                return self.async_show_form(
                    step_id=step,
                    data_schema=vol.Schema(
                        {vol.Required("apply", default=False): bool}
                    ),
                    last_step=True,
                )
            if not user_input["apply"]:
                return await self.async_step_init()
        if reload_entry and busy(entry):
            return await self.async_step_retry_save()
        if inventory:
            return await self._apply_inventory(merged)
        if reload_entry:
            # Apply before scheduling so the reload sees the complete new draft.
            self.hass.config_entries.async_update_entry(entry, options=merged)
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_create_entry(data=None)
        return self.async_create_entry(data=merged)

    async def async_step_done_storage(self, user_input=None):
        return await self.async_step_done(user_input)

    async def async_step_done_with_storage(self, user_input=None):
        return await self.async_step_done(user_input)

    async def async_step_retry_save(self, user_input=None):
        if user_input is not None:
            return await self.async_step_init()
        return self.async_show_form(step_id="retry_save", data_schema=vol.Schema({}))

    async def _area_saved(self, step, changes, emptied=()):
        self._stage(changes, emptied)
        parent = next(menu for menu, pages in MENU_PAGES.items() if step in pages)
        return await getattr(self, f"async_step_{parent}")()
