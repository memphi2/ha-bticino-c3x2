"""Shared tile configuration, including the native overview and detail renderer."""

import asyncio
import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.core import State

from custom_components.bticino_c3x2 import panel_details as details
from custom_components.bticino_c3x2 import panel_tiles as tiles
from custom_components.bticino_c3x2 import smart_home as panel

DOMAINS = panel.PAGES["favorites"]


def test_domains_and_device_class_symbols():
    assert set(DOMAINS) == set(details.DEFAULTS)
    assert set(BinarySensorDeviceClass) <= details.BINARY_ICONS.keys()
    assert set(SensorDeviceClass) <= details.SENSOR_ICONS.keys()
    symbols = set(re.findall(r'\{"(\w+)",', Path("panel/symbols.c").read_text()))
    for mapping in (
        details.DEFAULTS,
        details.BINARY_ICONS,
        details.SENSOR_ICONS,
        details.SYMBOLS,
    ):
        assert set(mapping.values()) <= symbols


def test_content_and_layout_do_not_replace_control_data():
    state = State(
        "light.desk", "on", {"brightness": 128, "supported_color_modes": ["brightness"]}
    )
    opts = {
        "entity": state.entity_id,
        "name": "Desk",
        "icon": "mdi:lamp",
        "color": "#12AB00",
        "vertical": True,
        "state_content": ["brightness", "state"],
        "icon_double_tap_action": "toggle",
        "code": {
            "tap_action": {"action": "none"},
            "features": [{"type": "light-brightness"}],
        },
    }
    style = tiles.settings({tiles.TILES: tiles.validate([opts], DOMAINS)})[
        state.entity_id
    ]
    fields = (
        panel.tile(0, state.entity_id, state, style=style).decode().strip().split("\t")
    )
    original = panel.tile(0, state.entity_id, state).decode().strip().split("\t")
    assert fields[3:6] == ["Desk", "128 / 50%", "lamp"]
    assert fields[0:3] == original[0:3] and fields[6:14] == original[6:14]
    assert fields[14] == "12ab00"
    assert int(fields[15][1:], 16) == 3 | (2 << 10) | (1 << 12) | (1 << 13) | (3 << 17)


@pytest.mark.parametrize(
    "opts",
    [
        {"tap_action": "toggle"},
        {"code": {"entity": "switch.other"}},
        {
            "code": {
                "tap_action": {
                    "action": "perform-action",
                    "perform_action": "button.press",
                    "target": {"entity_id": "button.other"},
                }
            }
        },
        {"code": {"features": [{"type": "light-brightness"}]}},
        {"state_content": ["access_token"]},
        {"vertical": True, "features_position": "inline"},
        {"visibility": "state"},
        {
            "code": {
                "visibility": [
                    {"condition": "state", "entity": "sensor.other", "state": "on"}
                ]
            }
        },
        {"color": "orange\n"},
        {"features": "button"},
        {"unit": "very long sensor label"},
        {"graph_min": 1},
        {"graph_detail": "fine"},
        {"features": "trend-graph", "graph_max": float("inf")},
        {"features": "trend-graph", "graph_min": 5, "graph_max": 5},
        {"features": "trend-graph", "hours_to_show": 1.5},
        {"features": "trend-graph", "hours_to_show": True},
        {"features": "trend-graph", "hours_to_show": 0},
        {"features": "trend-graph", "graph_detail": "unsupported"},
        {"grid_options": {"columns": 13}},
        {"grid_options": {"height": 2}},
        {"forecast_type": "daily"},
        {"show_entity_picture": True},
        {"max": 80},
        {"grid_options": {"rows": 0}},
        {"width": 13},
        {"hide_name": True, "hide_icon": True, "hide_state": True},
        {"icon": "unmapped"},
        {"code": {"unknown": True}},
    ],
)
def test_invalid_options(opts):
    with pytest.raises(ValueError):
        tiles.validate([{"entity": "sensor.demo", **opts}], DOMAINS)


@pytest.mark.parametrize("picture", [None, False, True])
def test_named_camera_keeps_preview_unless_explicitly_disabled(picture):
    state = State("camera.garden", "idle")
    card = {"entity": state.entity_id, "name": "Garden"}
    if picture is not None:
        card["show_entity_picture"] = picture
    opts = tiles.settings({tiles.TILES: tiles.validate([card], DOMAINS)})[
        state.entity_id
    ]
    assert opts["show_entity_picture"] is (picture is not False)
    assert tiles.editable(card)["show_entity_picture"] is (picture is not False)
    wire = panel.tile(0, state.entity_id, state, style=opts)
    assert bool(int(wire.split(b"\t")[-1], 16) & (1 << 21)) is (picture is not False)


def test_masked_and_hidden():
    state = State(
        "text.test", "private", {"mode": "password", "media_title": "private"}
    )
    style = {
        "entity": state.entity_id,
        "visibility": "available",
        "state_content": ["state", "media_title"],
    }
    data = panel.tile(0, state.entity_id, state, style=style)
    assert b"private" not in data and int(data.split(b"\t")[-1], 16) & (1 << 15)
    assert tiles.visible(
        {"visibility": "state", "states": ["off"]}, State("light.demo", "off")
    )


def test_only_configured_target_and_gesture():
    state = State("button.demo", "unknown")
    entity = state.entity_id
    hass = SimpleNamespace(
        states={entity: state}, services=SimpleNamespace(async_call=AsyncMock())
    )
    action = {
        "action": "perform-action",
        "perform_action": "button.press",
        "target": {"entity_id": [entity]},
    }
    options = {
        tiles.TILES: tiles.validate(
            [{"entity": entity, "code": {"hold_action": action}}], DOMAINS
        )
    }
    with pytest.raises(ValueError):
        asyncio.run(tiles.activate(hass, options, entity, "gesture0"))
    asyncio.run(tiles.activate(hass, options, entity, "gesture1"))
    hass.services.async_call.assert_awaited_once_with(
        "button", "press", {"entity_id": entity}, blocking=True
    )


def test_native_renderer_all_types_and_features():
    binary = (
        Path(os.environ.get("C3X2_PANEL_CACHE", Path.home() / ".cache/c3x2-panel"))
        / "build/9.6.1/host/c3x2-panel-dev"
    )
    if not binary.is_file():
        pytest.skip("Build the host panel with make -C panel dev first")
    rows = []
    for domain in DOMAINS:
        entity = f"{domain}.example"
        attrs = {
            "brightness": 128,
            "current_position": 40,
            "percentage": 50,
            "temperature": 21,
            "min_temp": 16,
            "max_temp": 30,
            "supported_features": 65535,
            "supported_color_modes": ["brightness"],
            "options": ["a", "b"],
        }
        for mode in ("on", "unknown", "unavailable"):
            state = State(entity, mode, attrs)
            for feature in [
                "auto",
                *(f for f, domains in tiles.FEATURES.items() if domain in domains),
            ]:
                for vertical in (True, False):
                    style = {
                        "entity": entity,
                        "vertical": vertical,
                        "features": feature,
                        "features_position": "bottom" if vertical else "inline",
                        "state_content": ["state", "last_changed"],
                        "show_entity_picture": domain in ("camera", "image")
                        and vertical,
                    }
                    if feature == "light-color-favorites":
                        style["colors"] = ["#ff0000"]
                    if feature in tiles.panel_features.PRESETS:
                        style["presets"] = ["25", "75"]
                    tiles.validate([style], DOMAINS)
                    rows.append(
                        panel.tile(0, entity, state, style=style, de=vertical)
                        + panel.detail_rows(state, de=vertical)
                        + b"+\n"
                    )
    result = subprocess.run(
        [binary, "--check-tiles"],
        input=b"".join(rows),
        capture_output=True,
        check=True,
        timeout=40,
    )
    assert int(result.stdout.strip()) == len(rows)


def test_grid_and_state_condition_survive_import_and_form_roundtrip():
    entity = "sensor.room"
    source = {
        "type": "tile",
        "entity": entity,
        "grid_options": {"columns": 6, "rows": 1},
        "visibility": [
            {"condition": "state", "entity": entity, "state_not": ["off", "unknown"]}
        ],
        "name": {"type": "entity"},
        "tap_action": {"action": "more-info"},
    }
    row = tiles.editable(source)
    options = tiles.selector(DOMAINS)([row])
    style = tiles.settings({tiles.TILES: tiles.validate(options, DOMAINS)})[entity]
    fields = (
        panel.tile(0, entity, State(entity, "off"), style=style).strip().split(b"\t")
    )
    assert fields[-1].startswith(b"61")
    assert int(fields[-1], 16) & (1 << 15)
    assert style["tap_action"] == "more-info"
    assert tiles.visible(style, State(entity, "on"))


@pytest.mark.parametrize(
    ("mode", "command", "value"),
    [
        ("slider", "range 755", 7.5),
        ("buttons", "step-", 4.5),
        ("buttons", "step+", 5.5),
    ],
)
def test_numeric_style(mode, command, value):
    entity = "number.test"
    state = State(entity, "5", {"min": 0, "max": 10, "step": 0.5})
    opts = {
        "entity": entity,
        "code": {"features": [{"type": "numeric-input", "style": mode}]},
    }
    options = {tiles.TILES: tiles.validate([opts], DOMAINS)}
    style = tiles.settings(options)[entity]
    row = panel.tile(0, entity, state, style=style).strip().split(b"\t")
    if mode == "slider":
        assert row[8] == b"500"
        assert int(row[-1], 16) & (1 << 30)
    hass = SimpleNamespace(
        states={entity: state}, services=SimpleNamespace(async_call=AsyncMock())
    )
    with pytest.raises(ValueError):
        asyncio.run(tiles.activate(hass, options, entity, "range 1001"))
    asyncio.run(tiles.activate(hass, options, entity, command))
    hass.services.async_call.assert_awaited_once_with(
        "number", "set_value", {"entity_id": entity, "value": value}, blocking=True
    )


def test_native_tile_options_translated():
    import json

    labels = json.loads(Path(tiles.__file__).with_name("strings.json").read_text())[
        "selector"
    ]
    fields = tiles.selector(DOMAINS).config["fields"]
    assert fields.keys() == labels["panel_tile"]["fields"].keys()
    for name, field in fields.items():
        config = field["selector"].config
        if key := config.get("translation_key"):
            if name == "segments":
                assert key == "panel_segment"
                assert (
                    set(config["fields"])
                    == set(labels[key]["fields"])
                    == {"from", "color", "label"}
                )
            elif name == "visibility_attribute":
                assert key == "panel_state_content"
                assert set(config["options"]) == {
                    "state",
                    *tiles.panel_conditions.ATTRIBUTES,
                }
                assert set(config["options"]) <= set(labels[key]["options"])
            else:
                assert set(config["options"]) == set(labels[key]["options"])


def test_playing_position_and_cache_follow_the_track_clock(monkeypatch):
    from datetime import timedelta

    from homeassistant.util import dt

    from custom_components.bticino_c3x2 import panel_render
    from custom_components.bticino_c3x2.panel_controls import timeline

    now = dt.utcnow()
    attrs = {
        "supported_features": 2,
        "media_position": 15,
        "media_duration": 60,
        "media_position_updated_at": now,
    }
    state = State("media_player.radio", "playing", attrs)
    style = {"state_content": ["media_position"]}
    cache = panel_render.RenderCache()
    assert not cache.unchanged(0, state, None, style)
    monkeypatch.setattr(dt, "utcnow", lambda: now + timedelta(seconds=36))
    assert not cache.unchanged(0, state, None, style)
    assert cache.unchanged(0, state, None, style)
    assert panel_render.attribute(state, "media_position", False, None) == "0:51"
    assert " 51 60 " in timeline(state)
    paused = State(state.entity_id, "paused", attrs)
    assert panel_render.attribute(paused, "media_position", False, None) == "0:15"
    assert panel_render.tick(paused, style) is None


def test_bad_dates_and_utf8_limits():
    from custom_components.bticino_c3x2.panel_status import local_time

    assert local_time("2026-02-31T12:00:00+00:00") is None
    assert panel._text("Ku\u0308che ß") == "Küche ß"
    assert panel._text("abü", 3) == "ab"


def test_restarted_timer_rejects_stale_detail_input():
    from custom_components.bticino_c3x2.panel_controls import controls

    def keys(stamp):
        state = State("timer.tea", "active", {"finishes_at": stamp})
        return {item.key for item in controls(state) if item.editor}

    initial = keys("2026-01-01T12:00:00+00:00")
    assert len(initial) == 2
    assert initial.isdisjoint(keys("2026-01-01T12:01:00+00:00"))


def test_two_weather_rows_in_native_renderer():
    from custom_components.bticino_c3x2.panel_extras import TileForecasts

    binary = (
        Path(os.environ.get("C3X2_PANEL_CACHE", Path.home() / ".cache/c3x2-panel"))
        / "build/9.6.1/host/c3x2-panel-dev"
    )
    if not binary.is_file():
        pytest.skip("Build the host panel with make -C panel dev first")

    async def run():
        key = "weather.test"
        state = State(
            key,
            "rainy",
            {"temperature": 2.5, "temperature_unit": "°C", "supported_features": 7},
        )
        item = {
            "datetime": "2026-04-15T20:00:00",
            "is_daytime": False,
            "temperature": -13.6,
            "templow": -18.3,
            "precipitation": 1.2,
            "precipitation_probability": 100,
        }
        call = AsyncMock(return_value={key: {"forecast": [item] * 3}})
        feed = TileForecasts(
            SimpleNamespace(
                states={key: state}, services=SimpleNamespace(async_call=call)
            ),
            asyncio.Event(),
            True,
        )
        rows = []
        for period in ("daily", "hourly", "twice_daily"):
            style = {
                "entity": key,
                "forecast_type": period,
                "state_content": ["temperature", "forecast_summary"],
                "features": "temperature-forecast",
                "secondary": "precipitation-forecast",
                "round_temperature": True,
            }
            tiles.validate([style], DOMAINS)
            panel.tile(0, key, state, style=style, de=True, forecasts=feed)
            await feed.feeds[key].job
            line = panel.tile(0, key, state, style=style, de=True, forecasts=feed)
            assert line.count(b"\tW") == 6 and b"-14 deg C" in line
            assert b"3 deg C / -14 / -18 deg C" in line
            rows.append(line + b"+\n")
        await feed.close()
        assert call.await_count == 3
        return rows

    rows = asyncio.run(run())
    result = subprocess.run(
        [binary, "--check-tiles"],
        input=b"".join(rows),
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert int(result.stdout.strip()) == len(rows)


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("wind_gust_speed", 12.5, "12.5 km/h"),
        ("dew_point", -2.9, "-3 deg C"),
        ("apparent_temperature", 18.5, "19 deg C"),
        ("uv_index", 3, "3"),
        ("wind_bearing", "NW", "NW"),
        ("wind_bearing", 270, "270 deg"),
        ("cloud_coverage", 0, "0 %"),
        ("visibility", 12, "12 km"),
        ("visibility", None, "-"),
    ],
)
def test_weather_attributes_use_provider_units(key, value, expected):
    state = State(
        "weather.test",
        "windy",
        {
            key: value,
            "temperature_unit": "°C",
            "visibility_unit": "km",
            "wind_speed_unit": "km/h",
        },
    )
    style = {
        "entity": state.entity_id,
        "round_temperature": True,
        "state_content": [key],
    }
    tiles.validate([style], DOMAINS)
    assert (
        panel.tile(0, state.entity_id, state, style=style).decode().split("\t")[4]
        == expected
    )
    with pytest.raises(ValueError):
        tiles.validate([{"entity": "light.office", "state_content": [key]}], DOMAINS)


def test_display_cache_updates_timer_and_relative_labels(monkeypatch):
    from datetime import timedelta

    from homeassistant.util import dt

    from custom_components.bticino_c3x2 import panel_render

    now = dt.utcnow().replace(microsecond=0)
    monkeypatch.setattr(dt, "utcnow", lambda: now)
    timer = State(
        "timer.kitchen",
        "active",
        {"finishes_at": (now + timedelta(seconds=90)).isoformat()},
    )
    cache = panel_render.RenderCache()
    assert not cache.unchanged(0, None, None, None)
    assert not cache.unchanged(0, timer, None, None)
    assert cache.unchanged(0, timer, None, None)
    assert panel_render.attribute(timer, "remaining", False, None) == "1:30"
    sensor = State("sensor.kitchen", "5", last_changed=now)
    style = {"state_content": ["last_changed"]}
    assert panel_render.tick(sensor, style) == ("0 min",)
    now += timedelta(seconds=1)
    assert not cache.unchanged(0, timer, None, None)
    assert panel_render.attribute(timer, "remaining", False, None) == "1:29"
    now += timedelta(minutes=63)
    assert panel_render.tick(sensor, style) == ("1 h 3 min",)
    assert panel_render.attribute(sensor, "remaining", False, None) is None
    assert panel_render.attribute(sensor, "finishes_at", False, None) is None


@pytest.mark.parametrize(
    ("domain", "key", "value", "expected"),
    [
        ("media_player", "is_volume_muted", False, "Ton an"),
        ("media_player", "media_duration", -1, "-"),
        ("media_player", "repeat", "one", "Ein Titel"),
        ("light", "color_temp_kelvin", 3120, "3120 K"),
        ("fan", "direction", "reverse", "Rückwärts"),
    ],
)
def test_translated_attribute_content(domain, key, value, expected):
    state = State(domain + ".demo", "on", {key: value})
    style = {"entity": state.entity_id, "state_content": [key]}
    assert (
        panel.tile(0, state.entity_id, state, style=style, de=True)
        .decode()
        .split("\t")[4]
        == expected
    )


def test_imported_button_content_in_native_renderer():
    from custom_components.bticino_c3x2 import panel_tile_import as importer

    binary = (
        Path(os.environ.get("C3X2_PANEL_CACHE", Path.home() / ".cache/c3x2-panel"))
        / "build/9.6.1/host/c3x2-panel-dev"
    )
    if not binary.is_file():
        pytest.skip("Build the host panel with make -C panel dev first")
    rows = []
    for mask in range(8):
        picture = mask == 7
        entity = "camera.front" if picture else "light.room"
        card = {
            "entity": entity,
            "type": "picture-entity" if picture else "button",
            "show_name": not mask & 1,
            "show_state": not mask & 4,
        }
        if not picture:
            card["show_icon"] = not mask & 2
        dashboard = SimpleNamespace(
            async_load=AsyncMock(return_value={"views": [{"cards": [card]}]})
        )
        choices = asyncio.run(importer.choices(dashboard))
        (style,) = importer.merge([], choices, list(choices), DOMAINS)
        (saved,) = tiles.selector(DOMAINS)([style])
        state = State(entity, "idle" if picture else "on", {"friendly_name": "Room"})
        row = panel.tile(0, entity, state, style=saved)
        flags = row.rstrip().split(b"\t")[15]
        assert flags[9:] == (str(mask & 3).encode() if mask & 3 else b"")
        assert bool(int(flags[1:9], 16) & (1 << 14)) == bool(mask & 4)
        assert row.split(b"\t")[3] == b"Room"
        rows.append(row + b"+\n")
    result = subprocess.run(
        [binary, "--check-tiles"],
        input=b"".join(rows),
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert int(result.stdout.strip()) == len(rows)


def test_tile_list_requires_unique_entities():
    item = {"entity": "sensor.demo"}
    for rows in (item, [{}], [item, item]):
        with pytest.raises(ValueError):
            tiles.validate(rows, DOMAINS)


def test_sensor_display_unit_preserves_original_value():
    state = State("sensor.demo", "51", {"unit_of_measurement": "W"})
    item = {
        "entity": state.entity_id,
        "unit": "watts",
        "state_content": ["unit_of_measurement"],
    }
    style = tiles.settings({tiles.TILES: tiles.validate([item], DOMAINS)})[
        state.entity_id
    ]
    row = panel.tile(0, state.entity_id, state, style=style).decode().split("\t")
    assert row[4] == "watts"
    assert state.state == "51" and state.attributes["unit_of_measurement"] == "W"


@pytest.mark.parametrize(
    "modes", [[], "armed_home", ["armed_away", "armed_away"], ["triggered"]]
)
def test_invalid_alarm_tile_modes(modes):
    item = {
        "entity": "alarm_control_panel.demo",
        "features": [{"type": "alarm-modes", "modes": modes}],
    }
    with pytest.raises(ValueError):
        tiles.validate([item], DOMAINS)


def test_alarm_tile_rejects_conflicting_mode_sources():
    item = {
        "entity": "alarm_control_panel.demo",
        "alarm_modes": ["disarmed"],
        "features": [{"type": "alarm-modes", "modes": ["armed_away"]}],
    }
    with pytest.raises(ValueError):
        tiles.validate([item], DOMAINS)
