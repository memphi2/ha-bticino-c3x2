"""Set up a station over SSH: the agent is installed into its RAM."""

import re

import probatio as vol
from homeassistant import config_entries
from homeassistant import data_entry_flow as forms
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.field_visibility import ConditionOperator
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    LanguageSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from . import (
    audio_options,
    device_installer,
    inventory,
    ram_guard,
    repair_issues,
    snapshots,
)
from .action_events import FILTERS
from .api import DOMAIN, SUPPORTED_FIRMWARE, StationError, read_host_key, ssh_status
from .audio_calibration import CalibrationFlow
from .call_registry import CONF_OUTDOOR_UNITS
from .coordinator import StationConfigEntry
from .door_session import (
    FEATURE_DEFAULTS,
    HA_ENTRANCE_CALLS,
    INTERNET_CHECK,
    LIVE_VIEW,
    STREAM_OPTIONS,
    live_view_enabled,
)
from .door_sound import CHOICES, audio_settings
from .inventory_flow import InventoryFlow
from .option_draft import MENU_PAGES, OptionDraft, grouped, unpack
from .panel_flow import PanelFlow
from .panel_launch import BINARY
from .picture_profiles import DEFAULT_THRESHOLD, MODES
from .smart_home import ASSIST, LISTEN, WALL_EDIT
from .speech import CONF_TTS_ENGINE, CONF_TTS_LANGUAGE, engine_language
from .stt_transcribe import CONF_STT_ENTITY
from .video import ENCODER_OPTIONS
from .visitor_ai import CONF_AI_INSTRUCTIONS, CONF_AI_TASK_ENTITY, MAX_INSTRUCTIONS

CREDENTIALS = vol.Schema(
    {
        vol.Optional("private_key"): TextSelector(
            TextSelectorConfig(multiline=True, type=TextSelectorType.PASSWORD)
        ),
        vol.Optional("passphrase"): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        vol.Optional("password"): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
    }
)
_SECRET = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
# In the order they are filled in: where, then the key, then the login.
SCHEMA = vol.Schema(
    {
        vol.Required("host"): str,
        vol.Required("port", default=22): cv.port,
        vol.Optional("private_key"): TextSelector(
            TextSelectorConfig(multiline=True, type=TextSelectorType.PASSWORD)
        ),
        vol.Optional("passphrase"): _SECRET,
        vol.Required("username", default="root"): str,
        vol.Optional("password"): _SECRET,
    }
)


# A discovered station brings its address; the form asks for the rest.
FOUND = vol.Schema({k: v for k, v in SCHEMA.schema.items() if k != "host"})


# The reasons a failed connection or installation is shown with; any other
# text an exception carries is shown as an unknown error.
ERRORS = frozenset(
    {
        "wrong_device",
        "invalid_auth",
        "cannot_connect",
        "invalid_host_key",
        "host_key_mismatch",
        "unsupported_runtime",
        "invalid_identity",
        "invalid_response",
        "invalid_ssh_key",
        "agent_install_failed",
        "ram_protection_failed",
        "agent_unreachable",
        "station_busy",
        "agent_bundle_damaged",
        "wrong_station",
    }
)


def error_key(err):
    """The form error for a failed step: a known reason, else ``unknown``."""
    reason = str(err)
    return reason if reason in ERRORS else "unknown"


def _kept(entry, data):
    """New connection data that keeps what the entry learned.

    The card hint's state and the outdoor units known from rings belong to
    the same station, which a re-authentication or reconfiguration keeps.
    """
    marks = (
        repair_issues.CONF_FRONTEND_CARD_SETUP_DISMISSED,
        repair_issues.CONF_FRONTEND_CARD_SETUP_REPAIR_VERSION,
        CONF_OUTDOOR_UNITS,
    )
    return {**{k: entry.data[k] for k in marks if k in entry.data}, **data}


# The announcement this flow accepts: a workstation service whose name is
# the station's host name, optionally numbered, followed by the MAC of the
# announcing interface.
_ANNOUNCED = re.compile(
    r"BTicino-Classe300X2(?:-\d+)? \[((?:[0-9a-f]{2}:){5}[0-9a-f]{2})\]"
    r"\._workstation\._tcp\.local\.?",
    re.IGNORECASE,
)


def announced_station(name):
    """The MAC a C3X2 names in its mDNS announcement, else None."""
    found = _ANNOUNCED.fullmatch(name) if isinstance(name, str) else None
    mac = found.group(1).lower() if found else None
    return None if mac in (None, "00:00:00:00:00:00") else mac


def _features(enabled, destination=None):
    """Live video, and at the first setup the call destination to start with."""
    fields = {vol.Required(LIVE_VIEW, default=enabled): bool}
    if destination is None:
        return fields
    return {
        **fields,
        forms.Required(
            "call_destination",
            default=destination,
            visible={"field": LIVE_VIEW, "value": True},
        ): SelectSelector(
            SelectSelectorConfig(
                options=["ha", "app"],
                translation_key="call_destination",
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
    }


def _recordings(values):
    return {
        vol.Required(
            ram_guard.RECORDINGS,
            default=values.get(ram_guard.RECORDINGS, ram_guard.MODES[0]),
        ): SelectSelector(
            SelectSelectorConfig(
                options=list(ram_guard.MODES),
                translation_key=ram_guard.RECORDINGS,
                mode=SelectSelectorMode.DROPDOWN,
            )
        )
    }


async def _selectable(hass):
    table = await hass.async_add_executor_job(device_installer.patch_table)
    return [patch for patch in table if patch.selectable]


# The picture sizes offered, from the largest. The station takes every even
# size from 96 x 64 up to 1920 x 1080 (STREAM_OPTIONS); these are the sizes
# with a source: 1920 x 1080 is the encoder's largest, 960 x 576 and 720 x 576
# (the camera's own picture and the station's default) are C3X2 values, the
# others the C300X's camera profiles (camera_quality_profiles.py).
PICTURE_SIZES = (
    "1920x1080",
    "960x576",
    "800x480",
    "720x576",
    "688x480",
    "640x480",
    "640x384",
    "400x288",
)
STATION_DEFAULT = "station_default"
PICTURE_SIZE = "picture_size"
WIDTH, HEIGHT = "stream_width", "stream_height"
FPS, BITRATE = "stream_fps", "stream_bitrate"


def _slider(option, unit):
    _, low, high, step, _ = STREAM_OPTIONS[option]
    return NumberSelector(
        NumberSelectorConfig(
            min=low,
            max=high,
            step=step,
            mode=NumberSelectorMode.SLIDER,
            unit_of_measurement=unit,
        )
    )


def _box(low, high, step=1):
    return NumberSelector(
        NumberSelectorConfig(min=low, max=high, step=step, mode=NumberSelectorMode.BOX)
    )


def _saved_size(options):
    width, height = options.get(WIDTH), options.get(HEIGHT)
    if type(width) is int and type(height) is int:
        return f"{width}x{height}"
    return STATION_DEFAULT


class _MediaForms:
    """Validate video and visitor image settings before staging them."""

    def _numbers(self, user_input, ranges):
        """Whole numbers within their range; an emptied field drops the option."""
        changes, emptied, errors = {}, [], {}
        for option, (low, high, step, error) in ranges.items():
            value = user_input.get(option)
            if value is None:
                emptied.append(option)
            elif (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value != int(value)
                or not low <= value <= high
                or value % step
            ):
                errors[option] = error
            else:
                changes[option] = int(value)
        return changes, emptied, errors

    async def async_step_picture_quality(self, user_input=None):
        """Picture size, frame rate and bitrate of the entrance stream.

        Each left at the station's default keeps the station's own value.
        """
        user_input = unpack(user_input, "optimization", "encoder")
        options = self._area_options
        sizes = list(PICTURE_SIZES)
        saved = _saved_size(options)
        if saved != STATION_DEFAULT and saved not in sizes:
            # A size the entry already has stays selectable.
            sizes.append(saved)
        errors = {}
        if user_input is not None:
            size = user_input.get(PICTURE_SIZE, STATION_DEFAULT)
            changes, emptied, errors = self._numbers(
                user_input,
                {
                    option: (low, high, step, "invalid_" + option)
                    for option, (_, low, high, step, _) in STREAM_OPTIONS.items()
                    if option in (FPS, BITRATE)
                },
            )
            encoder, missing, invalid = self._numbers(
                user_input,
                {
                    key: (low, high, 1, "invalid_encoder_option")
                    for key, (low, high) in ENCODER_OPTIONS.items()
                },
            )
            changes.update(encoder)
            emptied.extend(missing)
            errors.update(invalid)
            mode = user_input.get("picture_mode", "shared")
            if mode not in MODES:
                errors["picture_mode"] = "invalid_picture_mode"
            elif mode == "shared":
                emptied.append("picture_mode")
            else:
                changes["picture_mode"] = mode
            levels, _, issues = self._numbers(
                user_input,
                {"picture_threshold": (1, 99, 1, "invalid_picture_threshold")},
            )
            errors.update(issues)
            if mode == "auto":
                if (
                    levels.get("picture_threshold", DEFAULT_THRESHOLD)
                    == DEFAULT_THRESHOLD
                ):
                    emptied.append("picture_threshold")
                else:
                    changes.update(levels)
            if size == STATION_DEFAULT:
                emptied += [WIDTH, HEIGHT]
            elif size in sizes:
                width, _, height = size.partition("x")
                changes[WIDTH], changes[HEIGHT] = int(width), int(height)
            else:
                errors[PICTURE_SIZE] = "invalid_picture_size"
            if not errors:
                return await self._area_saved("picture_quality", changes, emptied)
        typed = user_input if user_input is not None else {}
        return self.async_show_form(
            step_id="picture_quality",
            errors=errors,
            data_schema=grouped(
                vol.Schema(
                    {
                        vol.Required(
                            PICTURE_SIZE,
                            default=saved
                            if user_input is None
                            else typed.get(PICTURE_SIZE, STATION_DEFAULT),
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=[STATION_DEFAULT, *sizes],
                                mode=SelectSelectorMode.DROPDOWN,
                                translation_key=PICTURE_SIZE,
                            )
                        ),
                        vol.Required(
                            "picture_mode",
                            default=typed.get(
                                "picture_mode", options.get("picture_mode", "shared")
                            ),
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=list(MODES),
                                translation_key="picture_mode",
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        forms.Required(
                            "picture_threshold",
                            visible={"field": "picture_mode", "value": "auto"},
                            default=typed.get(
                                "picture_threshold",
                                options.get("picture_threshold", DEFAULT_THRESHOLD),
                            ),
                        ): NumberSelector(
                            NumberSelectorConfig(
                                min=1,
                                max=99,
                                step=1,
                                unit_of_measurement="%",
                                mode=NumberSelectorMode.SLIDER,
                            )
                        ),
                        **{
                            vol.Optional(
                                option,
                                description={
                                    # A refused form keeps what was typed, also
                                    # a field that was emptied.
                                    "suggested_value": typed.get(option)
                                    if user_input is not None
                                    else options.get(option)
                                },
                            ): _slider(option, unit)
                            for option, unit in ((FPS, "fps"), (BITRATE, "kbit/s"))
                        },
                        **{
                            vol.Optional(
                                key,
                                description={
                                    "suggested_value": (
                                        options if user_input is None else typed
                                    ).get(key)
                                },
                            ): _box(low, high, 1)
                            for key, (low, high) in ENCODER_OPTIONS.items()
                        },
                    }
                ),
                {
                    "optimization": {"picture_mode", "picture_threshold"},
                    "encoder": set(ENCODER_OPTIONS),
                },
                errors,
            ),
        )

    async def async_step_visitor_snapshot(self, user_input=None):
        sections = {
            "station_photo": {
                snapshots.CONF_PHOTO_DELAY,
                snapshots.CONF_STATION_QUALITY,
            },
            "ha_images": {
                snapshots.CONF_DELAY,
                snapshots.CONF_JPEG_QUALITY,
                snapshots.CONF_RETENTION,
                snapshots.CONF_TIMESTAMP,
            },
        }
        user_input = unpack(user_input, *sections)
        ranges = {
            option: (low, high, 1, "invalid_snapshot_option")
            for option, (_, low, high) in snapshots.NUMBER_OPTIONS.items()
        }
        defaults = {
            option: default
            for option, (default, _, _) in snapshots.NUMBER_OPTIONS.items()
        }
        errors = {}
        if user_input is not None:
            changes, emptied, errors = self._numbers(user_input, ranges)
            if not errors:
                changes[snapshots.CONF_TIMESTAMP] = bool(
                    user_input.get(snapshots.CONF_TIMESTAMP)
                )
                return await self._area_saved("visitor_snapshot", changes, emptied)
        options = self._area_options
        typed = user_input or {}
        return self.async_show_form(
            step_id="visitor_snapshot",
            errors=errors,
            data_schema=grouped(
                vol.Schema(
                    {
                        **{
                            # Shown, not a default: an emptied field is left out
                            # of the input and drops the option.
                            vol.Optional(
                                option,
                                description={
                                    "suggested_value": typed.get(
                                        option, options.get(option, defaults[option])
                                    )
                                },
                            ): _box(low, high, step)
                            for option, (low, high, step, _) in ranges.items()
                        },
                        vol.Required(
                            snapshots.CONF_TIMESTAMP,
                            default=typed.get(
                                snapshots.CONF_TIMESTAMP,
                                options.get(snapshots.CONF_TIMESTAMP, True),
                            ),
                        ): bool,
                    }
                ),
                sections,
                errors,
            ),
        )


class StationOptions(
    OptionDraft,
    InventoryFlow,
    PanelFlow,
    CalibrationFlow,
    _MediaForms,
    config_entries.OptionsFlow,
):
    """Edit a draft across menus and apply it once."""

    async def async_step_init(self, user_input=None):
        # The window runs on this firmware only; unknown while not set up.
        status = getattr(getattr(self.config_entry, "runtime_data", None), "data", None)
        pages = ["inventory", "video"]
        if live_view_enabled(self._area_options):
            pages.append("audio")
        if getattr(
            status, "firmware", SUPPORTED_FIRMWARE
        ) == SUPPORTED_FIRMWARE and await self.hass.async_add_executor_job(
            BINARY.is_file
        ):
            pages.append("smart_home")
        pages.extend(("speech_ai", "system", "done"))
        return self.async_show_menu(step_id="init", menu_options=pages)

    def _menu(self, name):
        return self.async_show_menu(
            step_id=name, menu_options=[*MENU_PAGES[name], "back"]
        )

    async def async_step_video(self, user_input=None):
        if not live_view_enabled(self._area_options):
            return self.async_show_menu(
                step_id="video", menu_options=["features", "back"]
            )
        return self._menu("video")

    async def async_step_back(self, user_input=None):
        return await self.async_step_init()

    async def async_step_features(self, user_input=None):
        options = self._area_options
        errors = {}
        if user_input is not None:
            enabled = user_input[LIVE_VIEW]
            if enabled or not options.get(LISTEN):
                return await self._area_saved("features", {LIVE_VIEW: enabled})
            errors["base"] = "disable_favourite"
        return self.async_show_form(
            step_id="features",
            errors=errors,
            data_schema=vol.Schema(_features(live_view_enabled(options))),
        )

    async def async_step_speech_ai(self, user_input=None):
        return self._menu("speech_ai")

    async def async_step_system(self, user_input=None):
        return self._menu("system")

    async def async_step_storage(self, user_input=None):
        if user_input is not None:
            return await self._area_saved("storage", user_input)
        return self.async_show_form(
            step_id="storage",
            data_schema=vol.Schema(
                _recordings(self._area_options)
                | {
                    vol.Required(name, default=self._area_options.get(name, True)): bool
                    for name in ram_guard.KEPT
                }
            ),
        )

    async def async_step_video_channel(self, user_input=None):
        key = device_installer.FREE_CHANNEL
        if not live_view_enabled(self._area_options):
            return await self.async_step_video()
        if user_input is not None:
            return await self._area_saved("video_channel", {key: user_input[key]})
        return self.async_show_form(
            step_id="video_channel",
            data_schema=vol.Schema(
                {vol.Required(key, default=self._area_options.get(key, False)): bool}
            ),
        )

    async def async_step_connection(self, user_input=None):
        selectable = await _selectable(self.hass)
        if user_input is not None:
            return await self._area_saved(
                "connection",
                {
                    INTERNET_CHECK: user_input[INTERNET_CHECK],
                    device_installer.AUTO_UPDATE: user_input[
                        device_installer.AUTO_UPDATE
                    ],
                    device_installer.STATION_PATCHES: [
                        p.id
                        for p in selectable
                        if p.id in user_input.get(device_installer.STATION_PATCHES, [])
                    ],
                },
            )
        return self.async_show_form(
            step_id="connection",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        device_installer.AUTO_UPDATE,
                        default=self._area_options.get(
                            device_installer.AUTO_UPDATE, True
                        ),
                    ): bool,
                    vol.Optional(
                        device_installer.STATION_PATCHES,
                        default=device_installer.enabled_patches(
                            self._area_options, selectable
                        ),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[p.id for p in selectable],
                            multiple=True,
                            mode=SelectSelectorMode.LIST,
                            translation_key=device_installer.STATION_PATCHES,
                        )
                    ),
                    vol.Required(
                        INTERNET_CHECK,
                        default=self._area_options.get(INTERNET_CHECK, False),
                    ): bool,
                }
            ),
        )

    async def async_step_stop_ram(self, user_input=None):
        if user_input is None:
            return self.async_show_form(
                step_id="stop_ram",
                data_schema=vol.Schema(
                    {vol.Required("confirm_stop", default=False): bool}
                ),
            )
        if not user_input["confirm_stop"]:
            return await self.async_step_system()
        reason = await device_installer.stop_mode(self.hass, self.config_entry)
        return self.async_abort(reason=reason)

    async def async_step_inventory(self, user_input=None):
        coordinator = getattr(self.config_entry, "runtime_data", None)
        return self.async_show_menu(
            step_id="inventory",
            menu_options=[
                "inventory_refresh",
                "manual_functions",
                "assign_entrance",
                "action_filters",
                "back",
            ],
            description_placeholders={
                "inventory": await inventory.inventory_page(
                    self.hass,
                    coordinator,
                    preview=self._preview_inventory()
                    if self._inventory_ready()
                    else None,
                    options=self._area_options,
                )
            },
        )

    async def async_step_action_filters(self, user_input=None):
        if user_input is not None:
            duration = user_input.get("stair_light_seconds", 0)
            if duration:
                self._stage({"stair_light_seconds": int(duration)})
            else:
                self._stage({}, ("stair_light_seconds",))
            for key in FILTERS.values():
                if user_input.get(key):
                    self._stage({key: True})
                else:
                    self._stage({}, (key,))
            return await self.async_step_inventory()
        return self.async_show_form(
            step_id="action_filters",
            data_schema=vol.Schema(
                {
                    vol.Required(key, default=self._area_options.get(key, False)): bool
                    for key in FILTERS.values()
                }
                | {
                    vol.Optional(
                        "stair_light_seconds",
                        default=self._area_options.get("stair_light_seconds", 0),
                    ): _box(0, 3600)
                }
            ),
        )

    async def async_step_inventory_refresh(self, user_input=None):
        # A concurrent reload can detach the event platform while discovery
        # still has its callbacks. Refresh only the fully loaded runtime.
        entry = self.config_entry
        async with entry.setup_lock:
            if entry.state is config_entries.ConfigEntryState.LOADED:
                coordinator = entry.runtime_data
                coordinator.modules_stale = True
                await coordinator.async_refresh()
        return await self.async_step_inventory()

    def _texts(self, user_input, names):
        """The area's fields as typed: what was filled in, and what was emptied."""
        typed = {name: str(user_input.get(name) or "").strip() for name in names}
        changes = {name: value for name, value in typed.items() if value}
        return changes, [name for name in names if name not in changes]

    def _missing(self, changes, name, domain):
        entity = changes.get(name)
        return entity is not None and (
            not entity.startswith(f"{domain}.") or self.hass.states.get(entity) is None
        )

    async def async_step_audio(self, user_input=None):
        return self._menu("audio")

    async def async_step_audio_reset(self, user_input=None):
        """Clear learned profiles independently, or restore all audio defaults."""
        profiles = {
            "clear_device_hum": audio_options.DEVICE_PROFILE,
            "clear_ha_hum": audio_options.PROFILES,
        }
        available = {
            field: key for field, key in profiles.items() if self._area_options.get(key)
        }
        if user_input is not None:
            if user_input.get("reset_audio") is True:
                defaults = audio_options.recommended_audio()
                del defaults[audio_options.NORMALIZE]  # Managed under Speech and AI.
                return await self._area_saved("audio_reset", defaults)
            remove = [
                key for field, key in available.items() if user_input.get(field) is True
            ]
            if remove:
                changes = {}
                mode = audio_options.CONF_HUM_FILTER
                if (
                    audio_options.PROFILES in remove
                    and self._area_options.get(mode) == "learned"
                ):
                    changes[mode] = "off"
                return await self._area_saved("audio_reset", changes, emptied=remove)
            return await self.async_step_audio()
        return self.async_show_form(
            step_id="audio_reset",
            data_schema=vol.Schema(
                {
                    vol.Required(field, default=False): bool
                    for field in (*available, "reset_audio")
                }
            ),
        )

    @staticmethod
    def _audio_choice(key, choices):
        return SelectSelector(
            SelectSelectorConfig(
                options=list(choices),
                mode=SelectSelectorMode.DROPDOWN,
                translation_key=key,
            )
        )

    async def _audio_page(self, area, user_input):
        sections = audio_options.SECTIONS.get(area, {})
        user_input = unpack(user_input, *sections)
        shown = audio_settings(self._area_options)
        keys = audio_options.PAGES[area]
        choices = dict(CHOICES)
        if not shown[audio_options.HUM_HZ]:
            field = audio_options.CONF_HUM_FILTER
            choices[field] = tuple(x for x in choices[field] if x != "measured")
        if not shown[audio_options.PROFILES]:
            field = audio_options.CONF_HUM_FILTER
            choices[field] = tuple(x for x in choices[field] if x != "learned")
        errors = {}
        if user_input is not None:
            values = {key: user_input[key] for key in keys if key in user_input}
            ranges = {
                key: audio_options.RANGES[key]
                for key in values
                if key in audio_options.RANGES
            }
            numbers, _, errors = self._numbers(values, ranges)
            for key, value in values.items():
                if key in choices and value not in choices[key]:
                    errors[key] = "invalid_audio_choice"
                elif key in ranges and value is None:
                    errors[key] = ranges[key][-1]
                elif key not in errors:
                    shown[key] = numbers.get(key, value)
            if not errors:
                previous = audio_settings(self._area_options)
                return await self._area_saved(
                    area,
                    {
                        key: shown[key]
                        for key in values
                        if shown[key] != previous[key] or key in self._area_options
                    },
                )
        schema = {}
        for key in keys:
            selector: type[bool] | NumberSelector | SelectSelector = bool
            marker: vol.Required
            if key in CHOICES:
                selector = self._audio_choice(key, choices[key])
            elif key in audio_options.RANGES:
                low, high, step, _ = audio_options.RANGES[key]
                selector = NumberSelector(
                    NumberSelectorConfig(
                        min=low,
                        max=high,
                        step=step,
                        mode=NumberSelectorMode.SLIDER,
                        unit_of_measurement="dB",
                    )
                )
            if key == audio_options.CONF_GATE:
                marker = forms.Required(
                    key,
                    default=shown[key],
                    visible={
                        "field": audio_options.LEVEL_MODE,
                        "operator": ConditionOperator.IN,
                        "value": ["off", "compressor"],
                    },
                )
            elif key == audio_options.CONF_NOISE_DB:
                marker = forms.Required(
                    key,
                    default=shown[key],
                    visible={
                        "field": audio_options.NOISE_MODE,
                        "operator": ConditionOperator.IN,
                        "value": ["station", "speech"],
                    },
                )
            else:
                marker = vol.Required(key, default=shown[key])
            schema[marker] = selector
        return self.async_show_form(
            step_id=area,
            errors=errors,
            data_schema=grouped(vol.Schema(schema), sections, errors),
        )

    async def async_step_door_sound(self, user_input=None):
        return await self._audio_page("door_sound", user_input)

    async def async_step_outdoor_sound(self, user_input=None):
        return await self._audio_page("outdoor_sound", user_input)

    async def async_step_audio_connection(self, user_input=None):
        return await self._audio_page("audio_connection", user_input)

    async def async_step_audio_expert(self, user_input=None):
        return await self._audio_page("audio_expert", user_input)

    async def async_step_speech(self, user_input=None):
        """The engine and language quick replies are spoken with."""
        errors = {}
        shown = self._area_options
        if user_input is not None:
            changes, emptied = self._texts(
                user_input, (CONF_TTS_ENGINE, CONF_TTS_LANGUAGE)
            )
            if audio_options.NORMALIZE in user_input:
                changes[audio_options.NORMALIZE] = user_input[audio_options.NORMALIZE]
            language = changes.get(CONF_TTS_LANGUAGE)
            if self._missing(changes, CONF_TTS_ENGINE, "tts"):
                errors[CONF_TTS_ENGINE] = "tts_engine_missing"
            elif language is not None:
                # Saved as the engine names it.
                spoken = engine_language(
                    self.hass, changes.get(CONF_TTS_ENGINE), language
                )
                if spoken is None:
                    errors[CONF_TTS_LANGUAGE] = "tts_language_unsupported"
                else:
                    changes[CONF_TTS_LANGUAGE] = spoken
            if not errors:
                return await self._area_saved("speech", changes, emptied)
            shown = user_input
        return self.async_show_form(
            step_id="speech",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Optional(CONF_TTS_ENGINE): EntitySelector(
                            EntitySelectorConfig(domain="tts")
                        ),
                        vol.Optional(CONF_TTS_LANGUAGE): LanguageSelector(),
                        vol.Required(
                            audio_options.NORMALIZE,
                            default=audio_settings(self._area_options)[
                                audio_options.NORMALIZE
                            ],
                        ): bool,
                    }
                ),
                shown,
            ),
        )

    async def async_step_ai(self, user_input=None):
        return await self._language_service(
            "ai", CONF_AI_TASK_ENTITY, "ai_task", user_input
        )

    async def async_step_stt(self, user_input=None):
        return await self._language_service("stt", CONF_STT_ENTITY, "stt", user_input)

    async def _language_service(self, step, key, domain, user_input):
        fields: dict[vol.Optional, EntitySelector | TextSelector] = {
            vol.Optional(key): EntitySelector(EntitySelectorConfig(domain=domain))
        }
        names = [key]
        if step == "ai":
            names.append(CONF_AI_INSTRUCTIONS)
            fields[
                forms.Optional(
                    CONF_AI_INSTRUCTIONS,
                    visible={"field": key, "operator": ConditionOperator.EXISTS},
                )
            ] = TextSelector(TextSelectorConfig(multiline=True))
        errors = {}
        if user_input is not None:
            changes, emptied = self._texts(user_input, names)
            if self._missing(changes, key, domain):
                errors[key] = key + "_missing"
            elif len(changes.get(CONF_AI_INSTRUCTIONS, "")) > MAX_INSTRUCTIONS:
                errors[CONF_AI_INSTRUCTIONS] = "ai_instructions_too_long"
            else:
                return await self._area_saved(step, changes, emptied)
        return self.async_show_form(
            step_id=step,
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields),
                self._area_options if user_input is None else user_input,
            ),
        )


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: StationConfigEntry) -> StationOptions:
        return StationOptions()

    _found_host = None

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo):
        """Offer a station that announced itself in the network."""
        host = discovery_info.host
        mac = announced_station(discovery_info.name)
        if mac is None or not host:
            return self.async_abort(reason="not_c3x2")
        await self.async_set_unique_id(mac)
        for entry in self._async_current_entries():
            if entry.unique_id != mac and entry.data.get("host") != host:
                continue
            if entry.unique_id == mac and entry.data.get("host") != host:
                await self._follow(entry, host)
            return self.async_abort(reason="already_configured")
        self._found_host = host
        self.context["title_placeholders"] = {"name": "BTicino C3X2", "host": host}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(self, user_input=None):
        """Nothing is set up before the user confirms with the station's login."""
        if user_input is not None:
            user_input = {"host": self._found_host, **user_input}
        return await self._configure(
            "zeroconf_confirm",
            user_input,
            schema=FOUND,
            placeholders={"host": self._found_host},
        )

    async def _follow(self, entry, host):
        """Take a set-up station's new address once it proves its host key.

        An announcement is not proof: the agent token must never be sent to
        an address that merely claims the station's name.
        """
        known = entry.data.get("host_key")
        if not known:
            return
        try:
            shown = await read_host_key(host, entry.data.get("port", 22))
        except StationError:
            return
        if shown != known:
            return
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, "host": host}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)

    async def async_step_user(self, user_input=None):
        return await self.async_step_ssh(user_input)

    async def async_step_ssh(self, user_input=None):
        return await self._configure("ssh", user_input)

    async def async_step_reconfigure(self, user_input=None):
        return await self._configure(
            "reconfigure", user_input, self._get_reconfigure_entry()
        )

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        entry = self._get_reauth_entry()
        if user_input is not None:
            # Credential renewal cannot change the SSH destination or its trusted key.
            user_input = {
                **{k: entry.data[k] for k in ("host", "port", "username", "host_key")},
                **{
                    key: user_input[key]
                    for key in ("password", "private_key", "passphrase")
                    if key in user_input
                },
            }
        return await self._configure("reauth_confirm", user_input, entry, CREDENTIALS)

    async def _configure(
        self, step, user_input, entry=None, schema=SCHEMA, placeholders=None
    ):
        errors = {}
        if user_input is not None:
            try:
                if "host_key" not in user_input:
                    # Setup and a changed connection take the key the station
                    # shows; renewing the login keeps the stored one.
                    user_input = {
                        **user_input,
                        "host_key": await read_host_key(
                            user_input["host"], user_input.get("port", 22)
                        ),
                    }
                status = await ssh_status(self.hass, user_input)
                if step == "zeroconf_confirm" and status.identity != self.unique_id:
                    return self.async_abort(reason="unique_id_mismatch")
                if entry is not None:
                    # A changed connection or login must reach the same station.
                    await self.async_set_unique_id(
                        status.identity, raise_on_progress=False
                    )
                    self._abort_if_unique_id_mismatch()
                else:
                    await self.async_set_unique_id(status.identity)
                    self._abort_if_unique_id_configured()
                    # A new station: the features decide what is installed.
                    self._connection = user_input
                    return await self.async_step_features()
                # Submitting the form installs and starts the agent on the station.
                data = {
                    **user_input,
                    # A set-up entry keeps its agent port and secrets.
                    **await device_installer.install(
                        self.hass,
                        user_input,
                        status.identity,
                        entry.data,
                        entry.options,
                    ),
                }
            except StationError as err:
                errors["base"] = error_key(err)
            else:
                # The same login entered again counts as well.
                device_installer.login_accepted(entry)
                return self.async_update_reload_and_abort(
                    entry, data=_kept(entry, data)
                )
        # Preserve the destination on reconfiguration and failed attempts.
        # Passwords and private keys must never be returned to the frontend.
        connection = user_input or (entry.data if entry is not None else {})
        suggested = {
            k: connection[k] for k in ("host", "port", "username") if k in connection
        }
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
            description_placeholders=placeholders,
        )

    _connection = None

    async def async_step_features(self, user_input=None):
        errors = {}
        if user_input is not None:
            selectable = await _selectable(self.hass)
            options = {
                **audio_options.recommended_audio(),
                **FEATURE_DEFAULTS,
                **{
                    k: default
                    for k, (default, _, _) in snapshots.NUMBER_OPTIONS.items()
                    if default is not None
                },
                snapshots.CONF_TIMESTAMP: True,
                snapshots.CONF_PHOTO_DELAY: 3,
                device_installer.AUTO_UPDATE: True,
                device_installer.STATION_PATCHES: device_installer.enabled_patches(
                    {}, selectable
                ),
                **dict.fromkeys(ram_guard.KEPT, True),
                LIVE_VIEW: user_input[LIVE_VIEW],
                HA_ENTRANCE_CALLS: user_input.get("call_destination", "ha") == "ha",
                ram_guard.RECORDINGS: user_input[ram_guard.RECORDINGS],
                **{
                    key: False
                    for key in (WALL_EDIT, ASSIST)
                    if not user_input.get(key, True)
                },
            }
            try:
                access = await device_installer.install(
                    self.hass, self._connection, self.unique_id, None, options
                )
            except StationError as err:
                errors["base"] = error_key(err)
            else:
                return self.async_create_entry(
                    title="BTicino C3X2",
                    data={**self._connection, **access},
                    options=options,
                )
        shown = user_input or {}
        return self.async_show_form(
            step_id="features",
            errors=errors,
            last_step=True,
            data_schema=vol.Schema(
                {
                    **_features(
                        shown.get(LIVE_VIEW, True), shown.get("call_destination", "ha")
                    ),
                    **_recordings(shown),
                    vol.Required(WALL_EDIT, default=shown.get(WALL_EDIT, True)): bool,
                    vol.Required(ASSIST, default=shown.get(ASSIST, True)): bool,
                }
            ),
        )
