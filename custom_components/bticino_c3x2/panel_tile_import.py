"""One-time import of chosen HA tiles from a single dashboard."""

import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from hashlib import sha256
from typing import Any

from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.components.lovelace.dashboard import LovelaceConfig
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)

from . import panel_gauge, panel_tiles
from .panel_render import WEATHER_UNITS
from .smart_home import PAGES

type Card = dict[str, Any]
type Choices = dict[str, tuple[str, Card]]


def dashboards(hass: HomeAssistant) -> dict[str, LovelaceConfig]:
    data = getattr(hass, "data", {}).get(LOVELACE_DATA)
    return {
        path or "": dashboard
        for path, dashboard in getattr(data, "dashboards", {}).items()
    }


CARD_TYPES = (
    "tile",
    "gauge",
    "button",
    "entity",
    "picture-entity",
    "light",
    "thermostat",
    "humidifier",
    "entity-button",
    "media-control",
    "todo-list",
    "timer-list",
    "sensor",
    "plant-status",
    "weather-forecast",
    "alarm-panel",
)


def _native_card(source: Card) -> Card:
    """Adapt single-entity cards without introducing a second action target."""
    kind = source["type"]
    if kind == "entity-button":
        kind = "button"
    entity = source["entity"]
    fields = {
        "gauge": {"min", "max", "needle", "severity", "segments", "color", "unit"},
        "entity": {"attribute"},
        "button": {"show_icon", "show_name", "show_state"},
        "picture-entity": {"show_name", "show_state", "camera_view", "camera_image"},
        "media-control": set(),
        "todo-list": set(),
        "timer-list": set(),
        "sensor": {"graph", "unit", "detail", "hours_to_show", "limits", "color"},
        "plant-status": set(),
        "weather-forecast": {
            "show_forecast",
            "show_current",
            "forecast_type",
            "round_temperature",
            "secondary_info_attribute",
        },
        "alarm-panel": {"states"},
        "light": set(),
        "thermostat": {"features"},
        "humidifier": {"features"},
    }
    if (
        source.keys()
        - fields[kind]
        - {
            "type",
            "entity",
            "name",
            "icon",
            "visibility",
            "grid_options",
            "tap_action",
            "hold_action",
            "double_tap_action",
        }
    ):
        raise ValueError
    domain = entity.partition(".")[0]
    card = dict(source, type="tile")
    if kind in ("button", "picture-entity"):
        for part in ("name", "state", "icon"):
            default = part != "state" or kind == "picture-entity"
            show = card.pop("show_" + part, default)
            if type(show) is not bool:
                raise ValueError
            if not show or (part == "icon" and kind == "picture-entity"):
                card["hide_" + part] = True
    if kind == "gauge":
        card["features"] = "gauge"
        config: Card = {k: card.pop(k) for k in ("severity", "segments") if k in card}
        card.update(panel_gauge.options(config))
        if config:
            card.pop("color", None)
        elif (
            "color" in card
            and isinstance(card["color"], str)
            and card["color"] not in panel_tiles.COLORS
        ):
            card["color"] = panel_gauge.opaque(card["color"])
    elif kind == "button":
        card["vertical"] = True
        card.setdefault(
            "tap_action", "toggle" if domain in panel_tiles.TOGGLE else "more-info"
        )
    elif kind == "picture-entity":
        if (
            domain not in ("camera", "image")
            or card.pop("camera_image", entity) != entity
        ):
            raise ValueError
        if card.pop("camera_view", "auto") != "auto":
            raise ValueError
        card["show_entity_picture"] = True
    elif kind == "sensor":
        if domain != "sensor" or card.get("graph") not in (None, "none", "line"):
            raise ValueError
        if card.pop("graph", None) == "line":
            card["features"] = "trend-graph"
            hours = card.get("hours_to_show", 24)
            if (
                isinstance(hours, (int, float))
                and hours > 24
                and hours < float("inf")
                and int(hours) == hours
            ):
                card["hours_to_show"] = 24
            limits = card.pop("limits", {})
            if not isinstance(limits, dict) or limits.keys() - {"min", "max"}:
                raise ValueError
            card.update({"graph_" + k: v for k, v in limits.items()})
            if "detail" in card:
                detail = card.pop("detail")
                if type(detail) is not int or detail not in (1, 2):
                    raise ValueError
                card["graph_detail"] = "fine" if detail == 2 else "hourly"
        else:
            for field in ("limits", "hours_to_show", "detail"):
                card.pop(field, None)
    elif kind == "weather-forecast":
        current = card.pop("show_current", True)
        forecast = card.pop("show_forecast", True)
        period = card.get("forecast_type", "daily")
        extra = card.pop("secondary_info_attribute", None)
        if (
            domain != "weather"
            or type(current) is not bool
            or type(forecast) is not bool
            or not (current or forecast)
            or period not in panel_tiles.CHOICES["forecast_type"][1:]
            or extra not in (None, "extrema", "precipitation", *WEATHER_UNITS)
        ):
            raise ValueError
        if current:
            card["state_content"] = list(
                dict.fromkeys(("temperature", extra or "forecast_summary"))
            )
        else:
            card["hide_state"] = True
        if forecast:
            card["features"] = "temperature-forecast"
    elif kind == "entity":
        if "attribute" in card:
            card["state_content"] = [card.pop("attribute")]
    else:
        expected, feature = {
            "light": ("light", "light-brightness"),
            "alarm-panel": ("alarm_control_panel", "alarm-modes"),
            "media-control": ("media_player", "media-player-playback"),
            "plant-status": ("plant", "none"),
            "todo-list": ("todo", "todo-add"),
            "timer-list": ("timer_list", "none"),
            "thermostat": ("climate", "target-temperature"),
            "humidifier": ("humidifier", "target-humidity"),
        }[kind]
        if domain != expected:
            raise ValueError
        if kind == "alarm-panel":
            states = card.pop("states", ["arm_home", "arm_away"])
            if not isinstance(states, list) or not all(
                isinstance(state, str) and state.startswith("arm_") for state in states
            ):
                raise ValueError
            card["alarm_modes"] = ["armed_" + state[4:] for state in states] + [
                "disarmed"
            ]
        features = card.get("features", [])
        if not isinstance(features, list):
            raise ValueError
        card["features"] = [feature, *features]
    card.setdefault("features", "none")
    card.setdefault("tap_action", "more-info")
    for action in ("tap_action", "hold_action", "double_tap_action"):
        card["icon_" + action] = card.get(action, "none")
    return card


def _cards(node: object) -> Iterator[Card]:
    if (
        not isinstance(node, dict)
        or node.get("visible") is not None
        or (node.get("visibility") and node.get("type") not in CARD_TYPES)
    ):
        return
    if node.get("type") in CARD_TYPES:
        yield node
        return
    if node.get("type") not in (
        None,
        "sections",
        "masonry",
        "panel",
        "grid",
        "horizontal-stack",
        "vertical-stack",
    ):
        return
    for attr in ("sections", "cards"):
        if isinstance(node.get(attr), list):
            for child in node[attr]:
                yield from _cards(child)


def unsupported(card: Card) -> list[str]:
    return [
        key
        for key in panel_tiles.GESTURES
        if key in card and not panel_tiles.supported_gesture(card["entity"], card[key])
    ]


async def choices(dashboard: LovelaceConfig) -> Choices:
    try:
        config = await dashboard.async_load(False)
    except HomeAssistantError:
        return {}
    if not isinstance(config, dict) or not isinstance(config.get("views"), list):
        return {}
    result = {}
    for index, view in enumerate(config.get("views", []), 1):
        for number, card in enumerate(_cards(view), 1):
            entity = card.get("entity")
            if not isinstance(entity, str):
                continue
            label = f"{view.get('title') or index} · {number} · {entity}"
            source_kind = card["type"]
            if source_kind != "tile":
                try:
                    card = _native_card(card)
                    panel_tiles.validate(
                        [{**card, **dict.fromkeys(unsupported(card), "none")}],
                        PAGES["favorites"],
                    )
                except ValueError:
                    continue
                label += " · " + source_kind
            if disabled := unsupported(card):
                label += " ⚠ " + ", ".join(
                    key.removesuffix("_action") for key in disabled
                )
            token = sha256(
                json.dumps([index, number, card], sort_keys=True).encode()
            ).hexdigest()[:20]
            result[token] = (label, card)
    return result


def selection(options: Mapping[str, str]) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=key, label=label)
                for key, label in options.items()
            ],
            multiple=True,
            sort=False,
        )
    )


def merge(
    current: Sequence[Card],
    choices: Choices,
    selected: Sequence[str],
    domains: Collection[str],
    *,
    disable_unsupported: bool = False,
) -> list[Card]:
    """Keep the selection atomic and require consent to disable gestures."""
    if not selected or any(key not in choices for key in selected):
        raise ValueError
    additions = []
    for key in selected:
        card = choices[key][1]
        if "code" in card:
            raise ValueError
        if disable_unsupported:
            card = {**card, **dict.fromkeys(unsupported(card), "none")}
        panel_tiles.validate([card], domains)
        additions.append(panel_tiles.editable(card))
    replaced = {row["entity"] for row in additions}
    keep = [item for item in current if item["entity"] not in replaced]
    return panel_tiles.validate(keep + additions, domains)
