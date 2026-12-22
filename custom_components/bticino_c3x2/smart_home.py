"""Selected HA entities for the optional local display."""

import unicodedata

from homeassistant.const import Platform
from homeassistant.core import valid_entity_id

from . import (
    panel_choices,
    panel_controls,
    panel_entry,
    panel_language,
    panel_scripts,
    panel_tiles,
)
from .panel_details import (
    THERMOSTATS,
    accent,
    adjust,
    climate_range,
    details,
    display_value,
    feature_mask,
    limits,
    number,
    target_pair,
    unavailable,
)

PAGES = {
    "favorites": tuple(
        sorted(
            {p.value for p in Platform}
            | {
                "alert",
                "automation",
                "configurator",
                "plant",
                "remember_the_milk",
                "tag",
                "counter",
                "group",
                "input_boolean",
                "input_button",
                "input_datetime",
                "input_number",
                "input_select",
                "input_text",
                "person",
                "schedule",
                "script",
                "sun",
                "timer",
                "zone",
                "proximity",
                "persistent_notification",
            }
        )
    ),
    "lights": ("light", "switch", "input_boolean"),
    "shades": ("cover",),
    "climate": THERMOSTATS,
}
PAGES["more"] = PAGES["favorites"]
PAGES["alarm"] = ("alarm_control_panel",)
PAGES["cameras"] = ("camera", "image")
OPTION = "smart_home_pages"
WALL_EDIT = "smart_home_wall_edit"
VISITORS = "smart_home_visitors"
# The voice assistant: the button on the panel and the station's satellite.
ONLINE_MAPS = "smart_home_online_maps"
ASSIST = "smart_home_assist"
LISTEN = "smart_home_favourite"
RETURN_AFTER = "smart_home_return_after"
RETURN_TIMES = ("15", "30", "60", "120", "300", "600", "900", "1800", "0")
DEFAULT_RETURN = "60"


PAGE_SIZE = 16


def selection(values, *, limit=PAGE_SIZE):
    """Keep page order stable even if storage reorders dictionary keys."""
    pages = {}
    for page, domains in PAGES.items():
        ids = values.get(page, [])
        if (
            not isinstance(ids, list)
            or len(ids) > limit
            or any(
                not isinstance(key, str)
                or not valid_entity_id(key)
                or key.partition(".")[0] not in domains
                for key in ids
            )
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("Invalid panel selection")
        if ids:
            pages[page] = ids
    return pages


def slots(pages):
    pages = selection(pages)
    return {
        page * PAGE_SIZE + i: entity
        for page, name in enumerate(PAGES)
        for i, entity in enumerate(pages.get(name, []))
    }


def _text(value: object, limit: int = 48) -> str:
    text = str(value).replace("°", " deg ")
    if not text.isascii():
        text = "".join(
            c
            if c.isascii() or c in panel_entry.LETTERS
            else unicodedata.normalize("NFKD", c).encode("ascii", "ignore").decode()
            for c in unicodedata.normalize("NFC", text)
        )
    clean = " ".join("".join(c if c.isprintable() else " " for c in text).split())
    return panel_entry.clipped(clean, limit) or "-"


def describe(state):
    """Return display text and the only actions allowed for this state."""
    if unavailable(state):
        return "Unavailable", {}
    domain, value, attrs = state.domain, state.state, state.attributes
    features = feature_mask(attrs.get("supported_features"))
    actions = {}
    if domain in ("input_boolean", "switch", "light") and value in ("on", "off"):
        actions["power"] = ("turn_off" if value == "on" else "turn_on", {})
        brightness = attrs.get("brightness")
        if domain == "light" and value == "on" and number(brightness):
            pct = round(100 * brightness / 255)
            value = f"{pct}%"
            for step, name in ((-10, "less"), (10, "more")):
                actions[name] = (
                    "turn_on",
                    {"brightness_pct": max(1, min(100, pct + step))},
                )
    elif domain in ("automation", "remote", "humidifier") and value in ("on", "off"):
        actions["power"] = ("turn_off" if value == "on" else "turn_on", {})
    elif domain == "siren" and value == "on" and features & 2:
        actions["power"] = ("turn_off", {})
    elif domain == "fan":
        if value in ("on", "off") and features & (16 if value == "on" else 32):
            actions["power"] = ("turn_off" if value == "on" else "turn_on", {})
    elif domain in ("cover", "valve"):
        pos = attrs.get("current_position")
        if number(pos) and 0 <= pos <= 100:
            value = f"{pos}% open"
        for flag, action in ((1, "open"), (8, "stop"), (2, "close")):
            if features & flag:
                actions[action] = (action + "_" + domain, {})
    elif domain in THERMOSTATS:
        current = attrs.get("current_temperature")
        target = attrs.get("temperature")
        if number(current):
            value = str(current)
        if band := climate_range(state):
            low, high, step, minimum, maximum = band
            value = (f"{current} / " if number(current) else "") + f"{low}-{high}"
            for delta, name in ((-step, "less"), (step, "more")):
                new_low, new_high = round(low + delta, 3), round(high + delta, 3)
                if minimum <= new_low <= new_high <= maximum:
                    actions[name] = ("set_temperature", target_pair(new_low, new_high))
        elif number(target):
            value += f" / {target}"
            if bounds := limits(state):
                low, high, step = bounds
                for delta, name in ((-step, "less"), (step, "more")):
                    new = round(target + delta, 3)
                    if low <= new <= high:
                        actions[name] = ("set_temperature", {"temperature": new})
    elif domain == "media_player":
        if value in ("playing", "paused"):
            if features & 16:
                actions["less"] = ("media_previous_track", {})
            if features & 32:
                actions["more"] = ("media_next_track", {})
        if service := panel_choices.playback(value, features):
            actions["media"] = (service, {})
    unit = attrs.get("unit_of_measurement", "")
    return _text(f"{value} {unit}"), actions


ACTIONS = ("power", "less", "more", "open", "stop", "close", "media")


def tile(
    index,
    key,
    state,
    temperature_unit="°C",
    area=None,
    *,
    de=False,
    hass=None,
    style=None,
    forecasts=None,
):
    value, actions = describe(state)
    name = state.attributes.get("friendly_name") if state else None
    mask = sum(1 << n for n, action in enumerate(ACTIONS) if action in actions)
    fields = details(state, area, de=de)
    value = display_value(state, value, fields)
    lookup = panel_language.ha_labels(hass, state)
    original_value, original_status = value, fields[1]
    if de:
        value, fields = panel_language.display_fields(state, area, value, fields)
    if lookup:
        value, fields = panel_language.localized_fields(
            state, area, value, fields, lookup, original_value, original_status
        )
    value = _text(value)
    fields = (*fields, temperature_unit, accent(state))
    original = fields
    if style:
        summary = None
        if (
            forecasts
            and panel_tiles.forecast_content(style)
            and panel_tiles.forecast_enabled(style, state)
        ):
            summary = forecasts.summary(key, style)
        name, value, fields, flags = panel_tiles.present(
            style, state, name, value, fields, de=de, lookup=lookup, summary=summary
        )
        hidden = int(style.get("hide_name", False)) | (
            int(style.get("hide_icon", False)) << 1
        )
        fields = (*fields, flags + (str(hidden) if hidden else ""))
        value = _text(value)
    meta = "\t".join(_text(x) for x in fields)
    if style and not unavailable(state):
        label = _control_label(state, de, lookup)

        def extra(opts):
            if forecasts and (kind := panel_tiles.forecast(opts, state)):
                return forecasts.preview(key, kind, opts)
            return panel_tiles.feature_row(opts, state, label, de, temperature_unit)

        meta += extra(style)
        if second := panel_tiles.secondary(style):
            _, _, other, flags = panel_tiles.present(
                second, state, name, value, original
            )
            meta += f"\t~{flags} {other[3]}" + extra(second)
    return f"{index}\t{key.partition('.')[0]}\t{mask}\t{_text(name or key)}\t{value}\t{meta}\n".encode()


def _plant_readings(state, de):
    units = state.attributes.get("unit_of_measurement_dict")
    if not isinstance(units, dict):
        units = {}
    for key, en, german in (
        ("moisture", "Moisture", "Feuchte"),
        ("temperature", "Temperature", "Temperatur"),
        ("conductivity", "Conductivity", "Leitfähigkeit"),
        ("brightness", "Brightness", "Helligkeit"),
        ("max_brightness", "Peak brightness", "Max. Helligkeit"),
        ("battery", "Battery", "Batterie"),
    ):
        value = state.attributes.get(key)
        if number(value):
            unit = units.get(key.removeprefix("max_")) or ""
            title = german if de else en
            yield _text(f"{title} / {value:g} {unit}")


def detail_rows(state, *, de=False, scripts=(), catalog=None, hass=None):
    extra = panel_scripts.controls(state, scripts)
    browsing = bool(catalog and catalog.path)
    if catalog:
        if browsing:
            extra = {}
        extra.update(catalog.rows)

    lookup = panel_language.ha_labels(hass, state)

    label = _control_label(state, de, lookup)
    readings = ()
    if not browsing and not unavailable(state) and state.domain == "plant":
        readings = tuple(_plant_readings(state, de))
    return panel_controls.rows(
        state, label, extra, replace=browsing, catalog=catalog, readings=readings
    )


def _control_label(state, de, lookup):
    def label(control):
        text = control.label
        if de:
            text = panel_language.control_label(text)
        if lookup and isinstance(control.value, str) and " / " in control.label:
            field = control.field
            if (
                field in ("hvac_mode", "operation_mode", "option")
                and state.domain != "input_select"
            ):
                translated = lookup(control.value) or lookup(control.value, field)
            elif field in (
                "mode",
                "fan_mode",
                "swing_mode",
                "swing_horizontal_mode",
                "preset_mode",
                "direction",
                "repeat",
                "effect",
            ):
                translated = lookup(control.value, field)
            else:
                translated = None
            if translated:
                text = text.partition(" / ")[0] + " / " + translated
        return _text(text)

    return label


async def dispatch(hass, mapping, line, *, expanded=None, scripts=(), catalog=None):
    """Resolve the current state again for each press. Ignore arbitrary services."""
    index, sep, action = line.partition(" ")
    if not sep or not index.isdecimal() or len(index) > 3 or int(index) not in mapping:
        raise ValueError("Unknown panel slot")
    key = mapping[int(index)]
    state = hass.states.get(key)
    _, actions = describe(state)
    if action.startswith("~"):
        token, _, position = action[1:].partition(" ")
        track = panel_controls.seek_track(state)
        if (
            int(index) != expanded
            or (catalog and catalog.path)
            or not track
            or token != track[0]
            or len(position) > 4
            or not position.isascii()
            or not position.isdecimal()
            or int(position) > 1000
        ):
            raise ValueError("Invalid playback position")
        service, data = (
            "media_seek",
            {"seek_position": (int(track[2]) * int(position) + 500) // 1000},
        )
    elif action.startswith("hs "):
        parts = action[3:].split(" ")
        if (
            int(index) != expanded
            or not panel_controls.COLOR_MODES.intersection(
                panel_controls.light_modes(state)
            )
            or len(parts) != 2
            or any(not v.isascii() or not v.isdecimal() or len(v) > 3 for v in parts)
            or int(parts[0]) >= 360
            or int(parts[1]) > 100
        ):
            raise ValueError("Invalid light color")
        service, data = "turn_on", {"hs_color": [int(v) for v in parts]}
    elif action.startswith("="):
        token, sep, text = action[1:].partition(" ")
        if catalog and catalog.path:
            if int(index) != expanded or not sep:
                raise ValueError("Invalid editor")
            await catalog.edit_task(state, token, text)
            return
        control = panel_controls.options(state).get(token)
        if int(index) != expanded or not sep or control is None:
            raise ValueError("Invalid text action")
        service, data = control.typed(state, text)
    elif action.startswith("?"):
        token, sep, value = action[1:].partition(" ")
        if int(index) != expanded or (
            sep and (not value.isascii() or not value.isdecimal() or len(value) > 4)
        ):
            raise ValueError("Invalid detail command")
        if catalog and token in catalog.rows:
            if sep:
                raise ValueError("Unexpected parameter")
            await catalog.execute(state, token)
            return
        if catalog and catalog.path:
            raise ValueError("Player is browsing")
        if binding := panel_scripts.bindings(state, scripts).get(token):
            target = binding["script"]
            script = hass.states.get(target)
            if (
                sep
                or target == "script.all"
                or not target.startswith("script.")
                or script is None
                or script.state != "off"
            ):
                raise ValueError("Unavailable tile script")
            await hass.services.async_call(
                "script", "turn_on", {"entity_id": target}, blocking=True
            )
            return
        control = panel_controls.options(state).get(token)
        if control is None:
            raise ValueError("Control no longer available")
        service, data = control.resolve(int(value) if sep else None)
    elif (
        action.startswith("set ")
        and action[4:].isascii()
        and action[4:].isdecimal()
        and len(action) <= 8
    ):
        position = int(action[4:])
        if state and state.domain == "fan" and limits(state):
            service, data = panel_controls.fan_speed(state).resolve(position)
        else:
            service, data = adjust(state, position)
    elif action not in actions:
        raise ValueError("Unavailable panel action")
    else:
        service, data = actions[action]
    await hass.services.async_call(
        key.partition(".")[0], service, {"entity_id": key, **data}, blocking=True
    )
