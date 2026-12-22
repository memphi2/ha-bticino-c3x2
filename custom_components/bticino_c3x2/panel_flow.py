"""Configure dashboard basics and advanced edits in the same draft."""

import asyncio
from copy import deepcopy

import probatio as vol
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
)

from . import (
    panel_boards,
    panel_camera,
    panel_card_flow,
    panel_order,
    panel_pages,
    panel_scripts,
    panel_tile_import,
    panel_tiles,
)
from .display_overlay import (
    ALARM_ACTION,
    ALARM_ADDRESS,
    ALARM_FAV,
    ALARM_SLOT,
    HOME_ADDRESS,
    SLOT,
    shortcut_slots,
)
from .door_session import live_view_enabled
from .option_draft import PANEL_KEYS, grouped, unpack
from .panel_access import ACCESS, ALARMO, EXTRA_DOMAINS, valid_shortcut
from .panel_details import WEATHER
from .panel_extras import (
    ENERGY_FIELDS,
    ENERGY_START,
    ENERGY_VIEWS,
    POWER,
    energy_settings,
)
from .panel_favourite import launcher
from .panel_page_selector import combined_form, flatten_pages
from .panel_visitors import MISSED_ONLY
from .smart_home import (
    ASSIST,
    DEFAULT_RETURN,
    LISTEN,
    ONLINE_MAPS,
    OPTION,
    PAGES,
    RETURN_AFTER,
    RETURN_TIMES,
    VISITORS,
    WALL_EDIT,
    _text,
    selection,
)


class PanelFlow:
    _display_order = None

    async def async_step_smart_home(self, user_input=None):
        if user_input is None or self._display_order is None:
            self._display_order = panel_order.DisplayOrder(
                self._area_options, await panel_order.labels(self.hass), self.hass
            )
        self._raw = unpack(user_input, *self._groups()) or {}
        flatten_pages(self._raw, self._display_order)
        if panel_tiles.TILES in self._raw:
            try:
                panel_tiles.validate(self._raw[panel_tiles.TILES], PAGES["favorites"])
            except panel_tiles.EmptyTileError:
                return self._show_pages({"pages": "tile_invisible"})
            except (TypeError, KeyError, ValueError):
                return self._show_pages({"pages": "tile_settings"})
        self._added = set()
        if user_input is None:
            return self._show_pages({})
        self._submitted = deepcopy(self._raw)
        for row in self._submitted.get("pages", []):
            row.pop("tile_edits", None)
        if "pages" not in self._submitted:
            return await self._save_panel(self._submitted)
        try:
            added = self._display_order.prepare(self.hass, self._submitted)
        except (KeyError, TypeError, ValueError):
            return self._show_pages({"pages": "panel_page_name"})
        self._added = {r["name"] for r in added}
        self._additions = [
            r
            for r in added
            if "entities" not in r
            and self._display_order.names.get(r["name"])
            not in panel_pages.SPECIAL_PAGES
        ]
        return await self.async_step_panel_add()

    async def async_step_panel_add(self, user_input=None):
        order = self._display_order
        errors = {}
        if user_input is not None:
            row = self._additions[0]
            key = order.names.get(row["name"], "favorites")
            candidate = {**row, "entities": user_input.get("entities", [])}
            try:
                if "layout" in user_input:
                    panel_order.set_layout(candidate, user_input["layout"])
                    panel_pages.layout({panel_pages.ROOMS: [candidate]}, editing=True)
                elif not selection({key: candidate["entities"]}):
                    raise ValueError
            except (TypeError, ValueError):
                errors["entities"] = "panel_items"
            else:
                self._additions.pop(0).update(candidate)
                user_input = None
        if self._additions:
            row = self._additions[0]
            schema = vol.Schema(order.addition(row))
            return self.async_show_form(
                step_id="panel_add",
                description_placeholders={"page": row["name"]},
                errors=errors,
                data_schema=self.add_suggested_values_to_schema(schema, user_input),
            )
        try:
            self._pending_cards = order.apply(self._submitted)
        except (KeyError, TypeError, ValueError):
            return self._show_pages({"base": "panel_selection"})
        return await self.async_step_panel_card()

    def _groups(self):
        groups = {
            "display": {WEATHER, RETURN_AFTER, ASSIST, ONLINE_MAPS},
            "shortcuts": {LISTEN, HOME_ADDRESS, ALARM_FAV, ALARM_ADDRESS},
            "scripts": {panel_scripts.SCRIPTS},
            "import_tiles": {"dashboard"},
        }
        for name, fields in self._display_order.groups.items():
            extra = {
                "security": {ALARM_ACTION, ALARMO},
                "video": {panel_camera.OPTION},
                "visitors": {MISSED_ONLY},
                "energy": {ENERGY_START, *ENERGY_FIELDS.values()},
            }
            groups[name] = fields | extra.get(name, set())
        return groups

    def _show_pages(self, errors, expanded=()):
        shown = {**self._area_options, **self._raw}
        layout = self._display_order
        form = grouped(
            vol.Schema(
                _basics(
                    shown, layout, self._raw, panel_tile_import.dashboards(self.hass)
                )
            ),
            self._groups(),
            errors,
            expanded=expanded,
        )
        return self.async_show_form(
            step_id="smart_home",
            data_schema=combined_form(form, layout),
            errors={
                ("pages" if key == ALARM_ACTION else key): value
                for key, value in errors.items()
            },
            description_placeholders=layout.titles,
        )

    async def async_step_tile_import(self, user_input=None):
        if user_input is not None and not user_input.get("tiles"):
            return await self.async_step_smart_home()
        dashboard = panel_tile_import.dashboards(self.hass).get(self._tile_source)
        choices = await panel_tile_import.choices(dashboard) if dashboard else {}
        errors = {}
        if not choices:
            return self._show_pages({"base": "tile_empty"}, ["import_tiles"])
        if user_input is not None:
            try:
                items = panel_tile_import.merge(
                    self._area_options.get(panel_tiles.TILES, []),
                    choices,
                    user_input["tiles"],
                    PAGES["favorites"],
                    disable_unsupported=user_input.get("disable_unsupported") is True,
                )
            except ValueError:
                errors["base"] = "tile_import_invalid"
            else:
                self._stage({panel_tiles.TILES: items})
                return await self.async_step_smart_home()
        return self.async_show_form(
            step_id="tile_import",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Optional("tiles", default=list): panel_tile_import.selection(
                        {key: item[0] for key, item in choices.items()}
                    ),
                    vol.Optional(
                        "disable_unsupported", default=False
                    ): BooleanSelector(),
                }
            ),
        )

    async def async_step_panel_card(self, user_input=None):
        errors = {}
        if user_input is not None:
            try:
                panel_card_flow.save(self._pending_cards[0], user_input)
            except (KeyError, TypeError, ValueError):
                errors["base"] = "panel_card_invalid"
            else:
                self._pending_cards.pop(0)
                user_input = None
        if not self._pending_cards:
            return await self._save_panel(self._submitted)
        room = self._pending_cards[0]
        zones = (
            await asyncio.to_thread(panel_boards.clock_zones)
            if room["card"] == "clock"
            else ()
        )
        return self.async_show_form(
            step_id="panel_card",
            description_placeholders={"page": room["name"]},
            errors=errors,
            data_schema=panel_card_flow.form(room, user_input, zones),
        )

    async def _save_panel(self, user_input):
        options = self._area_options
        shown = {**options, **options.get(OPTION, {})}
        errors = {}
        shown.pop(WEATHER, None)
        if key := user_input.get(WEATHER):
            if key.startswith("sensor."):
                state = self.hass.states.get(key)
                device_class = state.attributes.get("device_class") if state else None
                if not device_class and (
                    item := er.async_get(self.hass).async_get(key)
                ):
                    device_class = item.device_class or item.original_device_class
                if device_class != "temperature":
                    errors[WEATHER] = "panel_temperature"
            elif not key.startswith("weather."):
                errors[WEATHER] = "panel_temperature"
        if "security" in self._display_order.groups:
            shown.pop(ALARM_ACTION, None)
        shown.update(user_input)
        if shown.get(ALARM_ACTION) and not valid_shortcut(shown[ALARM_ACTION]):
            errors["base"] = "panel_selection"
        try:
            for key in (HOME_ADDRESS, ALARM_ADDRESS):
                if key in shown:
                    if (
                        type(shown[key]) not in (int, float)
                        or not 1 <= shown[key] <= 95
                        or int(shown[key]) != shown[key]
                    ):
                        raise ValueError
                    shown[key] = int(shown[key])
            shortcut_slots(shown)
        except ValueError:
            errors["base"] = "panel_address"
        try:
            scripts = panel_scripts.validate(
                shown.get(panel_scripts.SCRIPTS, []), PAGES["favorites"], _text
            )
        except ValueError:
            return self._show_pages({"base": "invalid_tile_scripts"}, ["scripts"])
        try:
            pages = selection(shown)
            camera_settings = panel_camera.validate(shown.get(panel_camera.OPTION, {}))
            order, rooms = panel_pages.layout(shown)
            tiles = panel_tiles.validate(
                shown.get(panel_tiles.TILES, []), PAGES["favorites"]
            )
        except ValueError:
            errors["base"] = (
                "tile_settings"
                if panel_tiles.TILES in user_input
                else "panel_selection"
            )
        else:
            try:
                granted = panel_pages.place_access(
                    pages, rooms, shown.get(ACCESS, []), options
                )
            except ValueError:
                errors["base"] = "panel_access_slot"
            if not errors:
                listen = shown.get(LISTEN, False)
                has_alarm = any(
                    key.startswith("alarm_control_panel.")
                    for key in panel_pages.explicit_entities(pages, rooms)
                )
                if shown.get(ALARM_ACTION) and not has_alarm:
                    errors[ALARM_ACTION] = "panel_alarm_required"
                if shown.get(ALARM_FAV) and not (listen and has_alarm):
                    errors["base"] = "alarm_favourite"
                if listen and not errors and not options.get(LISTEN):
                    if not live_view_enabled(options):
                        errors["base"] = "panel_live_view"
                    elif (
                        not pages
                        and not rooms
                        and not shown.get(VISITORS, True)
                        and not shown.get(POWER)
                    ):
                        errors["base"] = "panel_selection"
                    else:
                        try:
                            await self.hass.async_add_executor_job(launcher)
                        except (OSError, ValueError):
                            errors["base"] = "panel_files"
                hidden = [
                    key
                    for key in shown.get(panel_pages.HIDDEN, ())
                    if key in PAGES and not (key == "alarm" and shown.get(ALARM_FAV))
                ]
                if (listen or (hidden and pages)) and not panel_pages.has_visible_page(
                    pages,
                    rooms,
                    hidden,
                    shown.get(VISITORS, True),
                    shown.get(POWER),
                ):
                    errors["base"] = "panel_selection"
                if not errors:
                    values = {
                        POWER: shown.get(POWER),
                        **(energy_settings(shown) if shown.get(POWER) else {}),
                        MISSED_ONLY: shown.get(MISSED_ONLY),
                        OPTION: pages,
                        panel_scripts.SCRIPTS: scripts,
                        panel_tiles.TILES: tiles,
                        panel_camera.OPTION: camera_settings,
                        panel_pages.ROOMS: rooms,
                        panel_pages.ORDER: order,
                        panel_pages.HIDDEN: hidden,
                        panel_pages.SPECIAL_POSITIONS: shown.get(
                            panel_pages.SPECIAL_POSITIONS
                        ),
                        ACCESS: granted,
                        ALARMO: shown.get(ALARMO, False),
                        LISTEN: listen,
                        ALARM_FAV: listen and has_alarm and shown.get(ALARM_FAV, False),
                        ALARM_ACTION: shown.get(ALARM_ACTION) if has_alarm else None,
                        HOME_ADDRESS: shown.get(HOME_ADDRESS)
                        if shown.get(HOME_ADDRESS, SLOT) != SLOT
                        else None,
                        ALARM_ADDRESS: shown.get(ALARM_ADDRESS)
                        if shown.get(ALARM_ADDRESS, ALARM_SLOT) != ALARM_SLOT
                        else None,
                        WEATHER: shown.get(WEATHER),
                    }
                    if (
                        not pages
                        and not rooms
                        and not shown.get(VISITORS, True)
                        and not shown.get(POWER)
                        and (options.get(OPTION) or options.get(panel_pages.ROOMS))
                    ):
                        values = {}
                    changes = {
                        k: v
                        for k, v in values.items()
                        if v
                        or k in ENERGY_FIELDS.values()
                        or (k in options and v == options[k])
                    }
                    if not shown.get(WALL_EDIT, True):
                        changes[WALL_EDIT] = False
                    if shown.get(ONLINE_MAPS):
                        changes[ONLINE_MAPS] = True
                    if not shown.get(ASSIST, True):
                        changes[ASSIST] = False
                    if not shown.get(VISITORS, True):
                        changes[VISITORS] = False
                    if RETURN_AFTER in user_input:
                        delay = user_input[RETURN_AFTER]
                        if delay == DEFAULT_RETURN:
                            self._stage({}, [RETURN_AFTER])
                        else:
                            self._stage({RETURN_AFTER: delay})
                    self._stage(changes, PANEL_KEYS - changes.keys())
                    if self._added or user_input.get("dashboard"):
                        self._raw = {}
                        self._display_order = panel_order.DisplayOrder(
                            self._area_options,
                            await panel_order.labels(self.hass),
                            self.hass,
                        )
                        if user_input.get("dashboard"):
                            self._tile_source = user_input["dashboard"].removeprefix(
                                "/"
                            )
                            return await self.async_step_tile_import()
                        sections = self._display_order.sections
                        return self._show_pages(
                            {},
                            [sections[n] for n in self._added if n in sections],
                        )
                    return await self.async_step_init()
        return self._show_pages(errors)


def _basics(shown, layout, raw, dashboards):
    energy = {}
    if "energy" in layout.groups:
        settings = energy_settings(shown)
        energy[vol.Optional(ENERGY_START, default=settings[ENERGY_START])] = (
            SelectSelector(
                SelectSelectorConfig(
                    options=list(ENERGY_VIEWS), translation_key="power_start"
                )
            )
        )
        for field in ENERGY_FIELDS.values():
            energy[vol.Optional(field, default=settings[field])] = BooleanSelector()
    return {
        vol.Optional(WALL_EDIT, default=shown.get(WALL_EDIT, True)): bool,
        vol.Optional(ONLINE_MAPS, default=shown.get(ONLINE_MAPS, False)): bool,
        vol.Optional(ASSIST, default=shown.get(ASSIST, True)): bool,
        vol.Optional(ACCESS, default=shown.get(ACCESS, [])): EntitySelector(
            EntitySelectorConfig(domain=["lock", "alarm_control_panel"], multiple=True)
        ),
        **dict(layout.fields_for(raw)),
        vol.Optional(
            panel_scripts.SCRIPTS, default=shown.get(panel_scripts.SCRIPTS, [])
        ): panel_pages.fields()[panel_scripts.SCRIPTS],
        **(
            {
                vol.Optional(
                    "dashboard", description={"suggested_value": raw.get("dashboard")}
                ): SelectSelector(
                    SelectSelectorConfig(options=["/" + k for k in dashboards])
                ),
            }
            if dashboards
            else {}
        ),
        **energy,
        **(
            {vol.Optional(MISSED_ONLY, default=shown.get(MISSED_ONLY, False)): bool}
            if "visitors" in layout.groups
            else {}
        ),
        **(
            {
                vol.Optional(ALARMO, default=shown.get(ALARMO, False)): bool,
                vol.Optional(
                    ALARM_ACTION,
                    description={"suggested_value": shown.get(ALARM_ACTION)},
                ): EntitySelector(EntitySelectorConfig(domain=list(EXTRA_DOMAINS))),
            }
            if "security" in layout.groups
            else {}
        ),
        **(panel_camera.fields(shown) if "video" in layout.groups else {}),
        vol.Optional(LISTEN, default=shown.get(LISTEN, False)): bool,
        vol.Optional(
            HOME_ADDRESS, default=shown.get(HOME_ADDRESS, SLOT)
        ): NumberSelector(
            NumberSelectorConfig(min=1, max=95, step=1, mode=NumberSelectorMode.BOX)
        ),
        vol.Optional(ALARM_FAV, default=shown.get(ALARM_FAV, False)): bool,
        vol.Optional(
            ALARM_ADDRESS, default=shown.get(ALARM_ADDRESS, ALARM_SLOT)
        ): NumberSelector(
            NumberSelectorConfig(min=1, max=95, step=1, mode=NumberSelectorMode.BOX)
        ),
        vol.Required(
            RETURN_AFTER, default=shown.get(RETURN_AFTER, DEFAULT_RETURN)
        ): SelectSelector(
            SelectSelectorConfig(
                options=list(RETURN_TIMES), translation_key=RETURN_AFTER
            )
        ),
        vol.Optional(
            WEATHER, description={"suggested_value": shown.get(WEATHER)}
        ): EntitySelector(
            EntitySelectorConfig(
                filter=[
                    {"domain": "weather"},
                    {"domain": "sensor", "device_class": "temperature"},
                ]
            )
        ),
    }
