"""One ordered list with each page's controls inside its own row."""

from copy import deepcopy

import probatio as vol
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.selector import Selector

from . import panel_choices, panel_features, panel_scripts, panel_tiles
from .api import DOMAIN
from .panel_pages import GRID_LAYOUTS, SPECIAL_PAGES, destination, room_grid
from .panel_render import DOMAIN_FIELDS
from .smart_home import PAGES


def tile_editor(layout):
    """Share one field definition across all page rows."""
    words = layout.translations
    gestures = {
        k: words.get(f"component.{DOMAIN}.selector.panel_gesture.options.{k}", k)
        for k in panel_tiles.GESTURE_CHOICES
    }
    for key, row in zip(layout.tabs, layout.rows, strict=True):
        gestures[destination(key, layout.saved)] = "→ " + row["name"]
    scripts = {
        "script:" + panel_scripts.action_key(row): row
        for row in layout.options.get(panel_scripts.SCRIPTS, [])
    }
    for action, row in scripts.items():
        gestures[action] = row["label"]
    items = layout.options.get(panel_tiles.TILES, [])
    for item in items:
        for key in panel_tiles.GESTURES:
            value = item.get(key)
            if isinstance(value, str) and value.startswith(("navigate:", "script:")):
                gestures.setdefault(value, "⚠ " + value)
    spec = panel_tiles.selector(
        PAGES["favorites"], [{"value": k, "label": v} for k, v in gestures.items()]
    )
    fields = spec.serialize()["selector"]["object"]["fields"]
    del fields["entity"]
    for key, field in fields.items():
        path = f"component.{DOMAIN}.selector.panel_tile.fields.{key}"
        field["label"] = words.get(path + ".name", key)
        field["helper"] = words.get(path + ".description", "")
    return {
        "fields": fields,
        "mode_attributes": {k: v[1] for k, v in panel_choices.MODES.items()},
        "commands": {
            k: [
                {
                    "label": words.get(
                        f"component.{DOMAIN}.selector.panel_command.options.{v}", v
                    ),
                    "value": v,
                }
                for v in values
            ]
            for k, (_, values) in panel_choices.COMMANDS.items()
        },
        "values": {item["entity"]: panel_tiles.editable(item) for item in items},
        "features": {
            key: sorted(domains) for key, domains in panel_tiles.FEATURES.items()
        },
        "presets": sorted(panel_features.PRESETS),
        "content": DOMAIN_FIELDS,
        "gestures": {
            k: [
                d
                for d in PAGES["favorites"]
                if panel_tiles.supported_gesture(d + ".tile", k)
            ]
            for k in panel_tiles.GESTURE_CHOICES
        },
        "scripts": {k: v["tile"] for k, v in scripts.items()},
    }


class PageSelector(Selector):
    selector_type = "c3x2-pages"

    def __init__(self, layout, add, sections):
        self.schemas = {}
        definitions = {}
        for title, key in layout.sections.items():
            section = sections.get(key)
            fields = []
            if section:
                self.schemas[title] = (key, section.schema)
                fields = vol.to_field_list(
                    section.schema, custom_serializer=cv.custom_serializer
                )
            definitions[title] = {
                "key": key,
                "fields": fields,
                "area": key in layout.room_tiles,
                "expanded": bool(section and not section.options["collapsed"]),
            }
        self.config = {
            "text": layout.text,
            "editor": tile_editor(layout),
            "grids": [room_grid(n) for n in range(17)],
            "grid_cards": sorted(GRID_LAYOUTS),
            "special": [n for n, k in layout.names.items() if k in SPECIAL_PAGES],
            "definitions": definitions,
            "add": add.serialize()["selector"],
        }

    def __call__(self, value):
        rows = vol.Schema([dict])(value)
        result = []
        edits = {}
        for row in rows:
            name = row.get("name")
            if not isinstance(name, str) or not name.strip():
                raise vol.Invalid("Missing page name")
            fields = {vol.Required("name"): str}
            key = None
            if name in self.schemas:
                key, schema = self.schemas[name]
                fields[vol.Optional(key)] = schema
                if f"{key}_items" in schema.schema:
                    fields[vol.Optional("tile_edits")] = {str: dict}
            checked = vol.Schema(fields)(row)
            for entity, settings in checked.get("tile_edits", {}).items():
                if (
                    entity not in checked.get(key, {}).get(f"{key}_items", ())
                    or "entity" in settings
                    or edits.setdefault(entity, settings) != settings
                ):
                    raise vol.Invalid("Invalid page tile")
            result.append(checked)
        return result


def combined_form(form, layout):
    controls = {}
    page_controls = {}
    sections = {}
    initial = {}
    for field, validator in form.schema.items():
        key = str(field)
        if key in layout.groups:
            sections[key] = validator
            initial[key] = field.default() if field.default is not vol.UNDEFINED else {}
        elif key in ("pages", "add_room", "scripts", "import_tiles"):
            page_controls[field] = validator
        else:
            controls[field] = validator
    marker = next(key for key in page_controls if key == "pages")
    rows = deepcopy(marker.default())
    for row in rows:
        key = layout.sections.get(row["name"])
        if key in initial:
            row[key] = initial[key]
    controls[vol.Required("pages", default=lambda: deepcopy(rows))] = PageSelector(
        layout, page_controls.pop(marker), sections
    )
    return vol.Schema(controls | page_controls)


def flatten_pages(values, layout):
    if "pages" not in values:
        return
    edits = {}
    values["pages"] = [dict(row) for row in values["pages"]]
    for row in values["pages"]:
        key = layout.sections.get(row["name"])
        if key in row:
            values.update(row.pop(key))
        edits.update(row.get("tile_edits", {}))
    if edits:
        items = {
            item["entity"]: item for item in layout.options.get(panel_tiles.TILES, [])
        }
        for entity, edit in edits.items():
            if edit:
                items[entity] = {**edit, "entity": entity}
            else:
                items.pop(entity, None)
        values[panel_tiles.TILES] = list(items.values())
