"""The settings menu and its picture page, without a running Home Assistant."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from runtime_double import idle_runtime

from custom_components.bticino_c3x2 import config_flow
from custom_components.bticino_c3x2.door_session import (
    HA_ENTRANCE_CALLS,
    INTERNET_CHECK,
    LIVE_VIEW,
)


def options_flow(options):
    entry = SimpleNamespace(entry_id="entry", options=dict(options))

    class Flow(config_flow.StationOptions):
        # The flow's own entry; normally set by Home Assistant's flow manager.
        config_entry = entry

    flow = Flow()
    hass = SimpleNamespace(
        async_add_executor_job=AsyncMock(return_value=False),
        config_entries=SimpleNamespace(
            async_update_entry=Mock(
                side_effect=lambda e, options: setattr(e, "options", options)
            ),
            async_schedule_reload=Mock(),
        ),
    )
    flow.hass = hass
    flow.async_create_entry = lambda **kw: kw
    flow.async_show_menu = lambda **kw: {"type": "menu", **kw}
    flow.async_show_form = lambda **kw: {"type": "form", **kw}
    return flow, entry, hass


@pytest.mark.parametrize("enabled", [True, False])
def test_menu_offers_the_picture_pages_only_with_the_live_picture(enabled):
    flow, _, _ = options_flow({LIVE_VIEW: enabled})
    assert asyncio.run(flow.async_step_init())["menu_options"] == [
        "inventory",
        "video",
        *(["audio"] if enabled else []),
        "speech_ai",
        "system",
        "done",
    ]
    assert asyncio.run(flow.async_step_video())["menu_options"] == (
        ["features", "picture_quality", "visitor_snapshot", "video_channel", "back"]
        if enabled
        else ["features", "back"]
    )
    assert asyncio.run(flow.async_step_speech_ai())["menu_options"] == [
        "speech",
        "stt",
        "ai",
        "back",
    ]


def test_all_menus_match_both_languages_and_return_to_their_parent(monkeypatch):
    flow, _, hass = options_flow({LIVE_VIEW: True})
    hass.async_add_executor_job = AsyncMock(return_value=True)
    monkeypatch.setattr(
        config_flow.inventory, "inventory_page", AsyncMock(return_value="")
    )
    for path in Path(config_flow.__file__).parent.glob("translations/*.json"):
        steps = json.loads(path.read_text())["options"]["step"]
        for name, labels in steps.items():
            if "menu_options" not in labels:
                continue
            menu = asyncio.run(getattr(flow, "async_step_" + name)())
            items = menu["menu_options"]
            assert items == list(labels["menu_options"])
            assert all(hasattr(flow, "async_step_" + step) for step in items)
            if name == "init":
                continue
            parent = "init"
            assert (
                asyncio.run(getattr(flow, "async_step_" + items[-1])())["step_id"]
                == parent
            )


def test_apply_once_preserves_concurrent_destination_and_cancel_keeps_entry():
    flow, entry, hass = options_flow({HA_ENTRANCE_CALLS: True})
    # The destination is the select entity's; the page has live video only.
    assert asyncio.run(flow.async_step_features())["data_schema"]({}) == {
        LIVE_VIEW: True
    }
    asyncio.run(flow.async_step_features({LIVE_VIEW: False}))
    flow._stage({INTERNET_CHECK: True})
    assert entry.options == {HA_ENTRANCE_CALLS: True}
    assert asyncio.run(flow.async_step_done())["step_id"] == "done"
    assert asyncio.run(flow.async_step_done({"apply": False}))["step_id"] == "init"
    hass.config_entries.async_schedule_reload.assert_not_called()
    entry.options[HA_ENTRANCE_CALLS] = False
    asyncio.run(flow.async_step_done({"apply": True}))
    assert entry.options == {
        HA_ENTRANCE_CALLS: False,
        LIVE_VIEW: False,
        INTERNET_CHECK: True,
    }
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_no_change_or_ha_only_edit_needs_no_restart():
    flow, _entry, hass = options_flow({LIVE_VIEW: True})
    asyncio.run(flow.async_step_features({LIVE_VIEW: True}))
    assert asyncio.run(flow.async_step_done())["data"] is None
    flow.async_step_inventory = AsyncMock()
    asyncio.run(flow.async_step_action_filters({"local_light_events_only": True}))
    assert asyncio.run(flow.async_step_done())["data"]["local_light_events_only"]
    hass.config_entries.async_schedule_reload.assert_not_called()
    hass.config_entries.async_update_entry.assert_not_called()


def test_picture_sizes_are_listed_with_their_aspect_ratio():
    flow, _, _ = options_flow({"stream_width": 1280, "stream_height": 720})
    form = asyncio.run(flow.async_step_picture_quality())
    size = next(key for key in form["data_schema"].schema if str(key) == "picture_size")
    selector = form["data_schema"].schema[size]
    values = selector.config["options"]
    assert values == [
        "station_default",
        *config_flow.PICTURE_SIZES,
        # A size the entry already has stays selectable.
        "1280x720",
    ]
    assert size.default() == "1280x720"
    assert selector.config["translation_key"] == "picture_size"
    for texts in Path(config_flow.__file__).parent.glob("translations/*.json"):
        labels = json.loads(texts.read_text())["selector"]["picture_size"]["options"]
        assert labels["720x576"] == "720×576 · 5:4"
        assert labels["1920x1080"] == "1920×1080 · 16:9"
        assert labels["station_default"] != labels["720x576"]


def test_option_forms_and_choices_have_translations():
    flow, _, hass = options_flow(
        {"door_hum_hz": [100], "hum_profiles": {"front": {"hz": [99.9]}}}
    )
    hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
    texts = json.loads(Path(config_flow.__file__).with_name("strings.json").read_text())
    for page in (
        "init",
        "audio",
        "features",
        "picture_quality",
        "visitor_snapshot",
        "connection",
        "smart_home",
        "action_filters",
        "audio_calibration",
        "audio_reset",
        "door_sound",
        "outdoor_sound",
        "audio_connection",
        "audio_expert",
        "speech",
        "ai",
        "stt",
        "video",
        "speech_ai",
        "system",
        "storage",
        "video_channel",
        "stop_ram",
    ):
        form = asyncio.run(getattr(flow, "async_step_" + page)())
        labels = texts["options"]["step"][page]
        if form["type"] == "menu":
            assert set(form["menu_options"]) <= labels["menu_options"].keys()
            continue
        for field, selector in form["data_schema"].schema.items():
            if str(field) in labels.get("sections", {}):
                section = labels["sections"][str(field)]
                assert selector.options["collapsed"]
                assert set(map(str, selector.schema.schema)) <= section["data"].keys()
                continue
            assert str(field) in labels["data"], (page, field)
            if isinstance(selector, config_flow.SelectSelector):
                key = selector.config["translation_key"]
                assert set(selector.config["options"]) == set(
                    texts["selector"][key]["options"]
                ), (page, key)


def test_station_default_drops_the_stored_size():
    flow, _entry, _ = options_flow(
        {"stream_width": 960, "stream_height": 576, "stream_fps": 10}
    )
    shown = asyncio.run(
        flow.async_step_picture_quality(
            {"picture_size": "station_default", "stream_bitrate": 2000}
        )
    )
    assert shown["type"] == "menu"
    assert flow._area_options == {"stream_bitrate": 2000}


@pytest.mark.parametrize(
    ("submitted", "errors"),
    [
        ({"picture_mode": "invalid"}, {"picture_mode": "invalid_picture_mode"}),
        ({"picture_threshold": 0}, {"picture_threshold": "invalid_picture_threshold"}),
        ({"stream_gop": 31}, {"stream_gop": "invalid_encoder_option"}),
        ({"stream_qp_max": 23}, {"stream_qp_max": "invalid_encoder_option"}),
        ({"picture_size": "961x576"}, {"picture_size": "invalid_picture_size"}),
        ({"picture_size": "../x"}, {"picture_size": "invalid_picture_size"}),
        ({"stream_fps": True}, {"stream_fps": "invalid_stream_fps"}),
        ({"stream_fps": "10"}, {"stream_fps": "invalid_stream_fps"}),
        ({"stream_fps": 12.5}, {"stream_fps": "invalid_stream_fps"}),
        ({"stream_fps": 0}, {"stream_fps": "invalid_stream_fps"}),
        ({"stream_fps": 31}, {"stream_fps": "invalid_stream_fps"}),
        ({"stream_bitrate": 99}, {"stream_bitrate": "invalid_stream_bitrate"}),
        ({"stream_bitrate": 30721}, {"stream_bitrate": "invalid_stream_bitrate"}),
    ],
)
def test_rejected_picture_values_keep_the_form_and_save_nothing(submitted, errors):
    flow, _entry, hass = options_flow({"stream_fps": 10})
    shown = asyncio.run(
        flow.async_step_picture_quality({"picture_size": "720x576", **submitted})
    )
    assert shown["type"] == "form" and shown["errors"] == errors
    assert flow._area_options == {"stream_fps": 10}
    hass.config_entries.async_update_entry.assert_not_called()


def test_image_quality_is_checked_and_an_empty_field_means_the_default():
    flow, _entry, _ = options_flow({})
    typed = {"snapshot_timestamp": True}
    for refused in (49, 96, 80.5):
        shown = asyncio.run(
            flow.async_step_visitor_snapshot(
                {**typed, "snapshot_jpeg_quality": refused}
            )
        )
        assert shown["errors"] == {"snapshot_jpeg_quality": "invalid_snapshot_option"}
    assert flow._area_options == {}
    asyncio.run(
        flow.async_step_visitor_snapshot({**typed, "snapshot_jpeg_quality": 75.0})
    )
    assert flow._area_options == {**typed, "snapshot_jpeg_quality": 75}
    asyncio.run(flow.async_step_visitor_snapshot(typed))
    assert flow._area_options == typed


def test_changing_ha_image_settings_preserves_station_and_clears_only_its_quality():
    initial = {
        "station_photo_seconds": 4,
        "station_jpeg_quality": 78,
        "snapshot_jpeg_quality": 92,
        "snapshot_timestamp": False,
    }
    flow, entry, _ = options_flow(initial)
    schema = asyncio.run(flow.async_step_visitor_snapshot())["data_schema"]
    data = schema({})
    assert list(data) == ["station_photo", "ha_images"]
    data["ha_images"]["snapshot_delay_seconds"] = 6
    del data["ha_images"]["snapshot_jpeg_quality"]
    asyncio.run(flow.async_step_visitor_snapshot(schema(data)))
    assert flow._area_options["station_jpeg_quality"] == 78
    assert flow._area_options["station_photo_seconds"] == 4
    assert flow._area_options["snapshot_delay_seconds"] == 6
    assert flow._area_options["snapshot_timestamp"] is False
    assert "snapshot_jpeg_quality" not in flow._area_options
    assert entry.options == initial


def test_speech_and_ai_take_only_entities_that_exist():
    flow, _entry, hass = options_flow({})
    known = {"ai_task.local", "stt.local", "tts.local"}
    hass.states = SimpleNamespace(
        get=lambda entity: entity if entity in known else None
    )
    for step, typed, errors in (
        (flow.async_step_ai, {"ai_task_entity": "ai_task.x"}, "ai_task_entity"),
        (flow.async_step_stt, {"stt_entity": "tts.local"}, "stt_entity"),
        (flow.async_step_ai, {"ai_instructions": "x" * 1001}, "ai_instructions"),
        (flow.async_step_speech, {"tts_engine": "tts.x"}, "tts_engine"),
    ):
        shown = asyncio.run(step(typed))
        assert shown["type"] == "form" and list(shown["errors"]) == [errors]
    assert flow._area_options == {}
    assert (
        asyncio.run(flow.async_step_stt({"stt_entity": "stt.local"}))["step_id"]
        == "speech_ai"
    )
    assert (
        asyncio.run(flow.async_step_speech({"tts_engine": "tts.local"}))["step_id"]
        == "speech_ai"
    )
    assert flow._area_options == {"stt_entity": "stt.local", "tts_engine": "tts.local"}
    # Read when they are used: a running call is not cut by a reload.
    hass.config_entries.async_schedule_reload.assert_not_called()
    assert (
        asyncio.run(flow.async_step_ai({"ai_task_entity": "ai_task.local"}))["step_id"]
        == "speech_ai"
    )
    assert flow._area_options == {
        "stt_entity": "stt.local",
        "ai_task_entity": "ai_task.local",
        "tts_engine": "tts.local",
    }
    hass.config_entries.async_schedule_reload.assert_not_called()
    asyncio.run(flow.async_step_done({"apply": True}))
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_receive_modes_and_dependent_expert_settings():
    from custom_components.bticino_c3x2.door_sound import door_sound, patch_values

    flow, _entry, hass = options_flow({})
    form = asyncio.run(flow.async_step_door_sound())
    schema = form["data_schema"]
    assert schema({}) == {
        "door_gain_db": 12,
        "door_level_mode": "off",
        "door_adaptive_gate": False,
        "door_voice_mode": "off",
        "noise": {
            "door_hum_filter": "strong",
            "door_noise_mode": "station",
            "door_noise_reduction_db": 24,
            "door_wind_filter": False,
        },
    }
    for bad in (25, -1, 3.5, True):
        assert asyncio.run(flow.async_step_door_sound({"door_gain_db": bad}))[
            "errors"
        ] == {"door_gain_db": "invalid_door_sound"}
    for key in (
        "door_level_mode",
        "door_voice_mode",
        "door_noise_mode",
        "door_hum_filter",
    ):
        assert asyncio.run(flow.async_step_door_sound({key: "x"}))["errors"] == {
            key: "invalid_audio_choice"
        }
    for mode in ("off", "natural", "strong", "precise", "adaptive"):
        assert (
            schema({"noise": {"door_hum_filter": mode}})["noise"]["door_hum_filter"]
            == mode
        )
    assert flow._area_options == {}
    asyncio.run(
        flow.async_step_door_sound(
            schema(
                {
                    "door_level_mode": "agc16",
                    "noise": {"door_noise_mode": "spectral"},
                    "door_voice_mode": "dynamic",
                    "door_gain_db": 6.0,
                }
            )
        )
    )
    assert patch_values(flow._area_options) == "1,0,6,1,0,0,16,0"
    expert = asyncio.run(flow.async_step_audio_expert())["data_schema"]({})
    assert (
        "door_noise_reduction_db" not in expert and "door_adaptive_gate" not in expert
    )
    settings = door_sound({**flow._area_options, "door_adaptive_gate": True})
    assert settings["door_dynamic_eq"] and settings["door_spectral_noise"]
    assert not settings["door_compressor"] and not settings["door_adaptive_gate"]
    hass.config_entries.async_schedule_reload.assert_not_called()
    asyncio.run(flow.async_step_done({"apply": True}))
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_editing_hum_filter_preserves_other_sound_settings():
    other = {
        "mic_gain_db": 3,
        "door_loss_mode": "both",
        "door_audio_stats": True,
        "door_noise_reduction_db": 18,
        "door_duplex": True,
    }
    flow, _entry, _ = options_flow(other)
    form = asyncio.run(flow.async_step_door_sound())
    values = form["data_schema"]({"noise": {"door_hum_filter": "natural"}})
    result = asyncio.run(flow.async_step_door_sound(values))
    assert result["step_id"] == "audio"
    assert flow._area_options["door_hum_filter"] == "natural"
    assert other.items() <= flow._area_options.items()


def test_local_audio_modes_are_independent():
    from custom_components.bticino_c3x2.door_sound import door_sound, outdoor_sound

    flow, _entry, hass = options_flow({})
    for bad in (-13, 13, True, 0.5, "1"):
        assert asyncio.run(flow.async_step_outdoor_sound({"mic_gain_db": bad}))[
            "errors"
        ] == {"mic_gain_db": "invalid_mic_gain"}
    for mode in ("off", "browser", "limiter", "compressor"):
        asyncio.run(flow.async_step_outdoor_sound({"mic_level_mode": mode}))
        values = outdoor_sound(flow._area_options)
        assert values["mic_limiter"] == (mode == "limiter")
        assert values["mic_compressor"] == (mode == "compressor")
    for mode in ("off", "plc", "fec", "both"):
        asyncio.run(flow.async_step_audio_connection({"door_loss_mode": mode}))
        values = door_sound(flow._area_options)
        assert values["door_opus_plc"] == (mode in ("plc", "both"))
        assert values["door_opus_fec"] == (mode in ("fec", "both"))
    hass.config_entries.async_schedule_reload.assert_not_called()


def test_audio_reset_includes_hidden_values_and_keeps_non_audio_settings():
    from custom_components.bticino_c3x2.audio_options import (
        AUDIO_KEYS,
        recommended_audio,
    )
    from custom_components.bticino_c3x2.door_sound import (
        CONF_FEC,
        CONF_PLC,
        audio_settings,
        door_sound,
        patch_values,
    )

    keep = {"tts_engine": "tts.local", "tts_language": "de", "stream_width": 960}
    assert set(AUDIO_KEYS) == set(audio_settings({}))
    flow, _entry, hass = options_flow(
        {
            **keep,
            **audio_settings(
                {
                    "door_gain_db": 6,
                    "door_level_mode": "agc16",
                    "normalize_replies": False,
                    "door_adaptive_gate": True,
                    "door_noise_mode": "spectral",
                    "mic_gain_db": 8,
                    "door_audio_stats": True,
                }
            ),
        }
    )
    form = asyncio.run(flow.async_step_audio_reset())
    assert (
        asyncio.run(flow.async_step_audio_reset(form["data_schema"]({})))["step_id"]
        == "audio"
    )
    hass.config_entries.async_update_entry.assert_not_called()
    result = asyncio.run(flow.async_step_audio_reset({"reset_audio": True}))

    assert flow._area_options == {
        **keep,
        **recommended_audio(),
        "normalize_replies": False,
    }
    assert patch_values(flow._area_options) == "2,18,12,0,1,1"
    sound = door_sound(flow._area_options)
    assert sound[CONF_FEC] and sound[CONF_PLC]
    assert flow._area_options["door_loss_mode"] == "both"
    assert flow._area_options["door_recording_sync"]
    assert flow._area_options["mic_level_mode"] == "browser"
    assert (
        not flow._area_options["door_adaptive_gate"]
        and not flow._area_options["door_audio_stats"]
    )
    assert result["step_id"] == "audio"
    hass.config_entries.async_schedule_reload.assert_not_called()
    asyncio.run(flow.async_step_done({"apply": True}))
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


@pytest.mark.parametrize("mode", ["station", "speech", "off", "spectral"])
def test_noise_strength_is_only_in_incoming_station_modes(mode):
    flow, _entry, _ = options_flow(
        {"door_noise_mode": mode, "door_noise_reduction_db": 18}
    )
    from homeassistant.data_entry_flow import _strip_hidden_fields

    schema = asyncio.run(flow.async_step_door_sound())["data_schema"]
    field = "door_noise_reduction_db"
    visible, submitted = _strip_hidden_fields(
        schema, {"noise": {"door_noise_mode": mode, field: 12}}
    )
    values = visible(submitted)
    assert (field in values["noise"]) == (mode in ("station", "speech"))
    asyncio.run(flow.async_step_door_sound(values))
    assert flow._area_options[field] == (12 if mode in ("station", "speech") else 18)


def test_station_gain_control_hides_pause_filter_until_switched_off():
    from homeassistant.data_entry_flow import _strip_hidden_fields

    flow, _, _ = options_flow({"door_adaptive_gate": True})
    for mode in ("agc16", "off"):
        schema = asyncio.run(flow.async_step_door_sound())["data_schema"]
        visible, submitted = _strip_hidden_fields(schema, {"door_level_mode": mode})
        values = visible(submitted)
        assert values.get("door_adaptive_gate") == (True if mode == "off" else None)
        asyncio.run(flow.async_step_door_sound(values))
        assert flow._area_options["door_adaptive_gate"] is True


def test_auto_profile_and_encoder_settings_round_trip():
    flow, _entry, _ = options_flow({})
    settings = {
        "picture_mode": "auto",
        "picture_threshold": 43,
        "stream_qp_max": 36,
        "stream_gop": 8,
    }
    asyncio.run(flow.async_step_picture_quality(settings))
    assert flow._area_options == settings
    asyncio.run(
        flow.async_step_picture_quality(
            {"picture_mode": "shared", "picture_threshold": 37}
        )
    )
    assert flow._area_options == {"picture_threshold": 43}


def test_unchanged_pages_and_audio_do_not_touch_station():
    initial = {
        "smart_home_pages": {"favorites": ["sensor.demo"]},
        "smart_home_access": [],
        "smart_home_alarmo": False,
        "smart_home_rooms": [],
        "smart_home_order": [],
        "smart_home_favourite": False,
    }
    flow, entry, hass = options_flow(initial)
    for step in (
        flow.async_step_smart_home,
        flow.async_step_door_sound,
    ):
        form = asyncio.run(step())
        asyncio.run(step(form["data_schema"]({})))
    assert not flow._changes()
    assert asyncio.run(flow.async_step_done())["data"] is None
    assert entry.options == initial
    hass.config_entries.async_schedule_reload.assert_not_called()


def test_station_call_blocks_reload_until_idle():
    flow, entry, hass = options_flow({LIVE_VIEW: True})
    sessions = SimpleNamespace(kind="outdoor_call", intercom=None)
    entry.runtime_data = idle_runtime(
        units=SimpleNamespace(current_call=None),
        door_stream=None,
        feed=SimpleNamespace(sessions=sessions),
    )
    asyncio.run(flow.async_step_features({LIVE_VIEW: False}))
    assert asyncio.run(flow.async_step_done({"apply": True}))["step_id"] == "retry_save"
    hass.config_entries.async_update_entry.assert_not_called()
    hass.config_entries.async_schedule_reload.assert_not_called()
    sessions.kind = "idle"
    asyncio.run(flow.async_step_done({"apply": True}))
    assert entry.options == {LIVE_VIEW: False}
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_storage_only_waits_for_boot_without_reload():
    flow, entry, hass = options_flow({"visitor_recording_storage": "device"})
    asyncio.run(flow.async_step_storage({"visitor_recording_storage": "ram_empty"}))
    assert asyncio.run(flow.async_step_done())["step_id"] == "done_storage"
    assert entry.options["visitor_recording_storage"] == "device"
    assert (
        asyncio.run(flow.async_step_done_storage({"apply": True}))["data"][
            "visitor_recording_storage"
        ]
        == "ram_empty"
    )
    hass.config_entries.async_schedule_reload.assert_not_called()


def test_finish_shows_both_notices_for_station_and_storage_changes():
    flow, entry, hass = options_flow(
        {LIVE_VIEW: True, "visitor_recording_storage": "device"}
    )
    asyncio.run(flow.async_step_features({LIVE_VIEW: False}))
    asyncio.run(flow.async_step_storage({"visitor_recording_storage": "ram_empty"}))
    result = asyncio.run(flow.async_step_done())
    assert result["step_id"] == "done_with_storage"
    assert result["data_schema"]({}) == {"apply": False}
    assert (
        asyncio.run(flow.async_step_done_with_storage({"apply": False}))["step_id"]
        == "init"
    )
    hass.config_entries.async_schedule_reload.assert_not_called()
    asyncio.run(flow.async_step_done_with_storage({"apply": True}))
    assert entry.options[LIVE_VIEW] is False
    assert entry.options["visitor_recording_storage"] == "ram_empty"
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_ha_serializes_collapsed_sections_and_visibility():
    from homeassistant.data_entry_flow import FlowResultType
    from homeassistant.helpers.data_entry_flow import FlowManagerIndexView

    flow, _, _ = options_flow({})

    def serialized(step):
        result = asyncio.run(step())
        result["type"] = FlowResultType.FORM
        schema = FlowManagerIndexView(None)._prepare_result_json(result)["data_schema"]
        return {field["name"]: field for field in schema}

    video = serialized(flow.async_step_picture_quality)
    assert video["encoder"]["type"] == "expandable"
    assert video["optimization"]["schema"][1]["visible"] == {
        "field": "picture_mode",
        "value": "auto",
    }
    assert (
        serialized(flow.async_step_ai)["ai_instructions"]["visible"]["operator"]
        == "exists"
    )
    sound = serialized(flow.async_step_door_sound)
    assert sound["noise"]["schema"][2]["visible"]["field"] == "door_noise_mode"


@pytest.mark.parametrize("to_ha", [True, False])
def test_live_video_is_staged_until_finish_and_keeps_the_destination(to_ha):
    flow, entry, hass = options_flow({LIVE_VIEW: True, HA_ENTRANCE_CALLS: to_ha})
    schema = asyncio.run(flow.async_step_features())["data_schema"]
    # A destination sent to this page is refused: it has no such field.
    with pytest.raises(config_flow.vol.Invalid):
        schema({LIVE_VIEW: False, "call_destination": "app"})
    asyncio.run(flow.async_step_features(schema({LIVE_VIEW: False})))
    assert entry.options[LIVE_VIEW] is True
    assert asyncio.run(flow.async_step_features())["data_schema"]({}) == {
        LIVE_VIEW: False
    }
    assert asyncio.run(flow.async_step_done())["step_id"] == "done"
    asyncio.run(flow.async_step_done({"apply": True}))
    assert entry.options[LIVE_VIEW] is False
    assert entry.options[HA_ENTRANCE_CALLS] is to_ha
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_expandable_values_survive_submit_without_opening_sections():
    from homeassistant.data_entry_flow import FlowResultType
    from homeassistant.helpers.data_entry_flow import FlowManagerIndexView

    saved = {
        "picture_mode": "auto",
        "picture_threshold": 42,
        "stream_qp_max": 32,
        "stream_gop": 25,
        "station_photo_seconds": 4,
        "snapshot_delay_seconds": 2,
        "snapshot_retention_days": 10,
        "snapshot_timestamp": False,
        "snapshot_jpeg_quality": 86,
        "station_jpeg_quality": 77,
        "door_hum_filter": "off",
        "door_noise_mode": "speech",
        "door_noise_reduction_db": 17,
        "door_wind_filter": True,
        "mic_highpass": True,
        "mic_presence": False,
        "mic_deesser": True,
        "door_adaptive_jitter": True,
        "mic_adaptive_buffer": False,
    }
    flow, _, _ = options_flow(saved)
    seen = {}
    for step in (
        flow.async_step_picture_quality,
        flow.async_step_visitor_snapshot,
        flow.async_step_door_sound,
        flow.async_step_outdoor_sound,
        flow.async_step_audio_connection,
    ):
        form = asyncio.run(step())
        form["type"] = FlowResultType.FORM
        fields = FlowManagerIndexView(None)._prepare_result_json(form)["data_schema"]
        for field in fields:
            if field.get("type") == "expandable":
                assert field["default"] == {
                    k["name"]: saved[k["name"]] for k in field["schema"]
                }
                seen.update(field["default"])
        asyncio.run(step(form["data_schema"]({})))
    assert seen == saved
    assert saved.items() <= flow._area_options.items()


def test_blank_device_overrides_stay_optional_and_can_be_cleared():
    flow, _, _ = options_flow({})
    form = asyncio.run(flow.async_step_picture_quality())
    data = form["data_schema"]({})
    assert data["optimization"] == {"picture_mode": "shared", "picture_threshold": 37}
    assert "encoder" not in data
    form = asyncio.run(flow.async_step_visitor_snapshot())
    assert form["data_schema"]({})["station_photo"] == {"station_photo_seconds": 0}
    assert form["data_schema"]({})["ha_images"]["snapshot_jpeg_quality"] == 90
    flow, _, _ = options_flow({"stream_qp_max": 32, "stream_gop": 25})
    form = asyncio.run(flow.async_step_picture_quality())
    asyncio.run(flow.async_step_picture_quality(form["data_schema"]({"encoder": {}})))
    assert "stream_gop" not in flow._area_options
    assert "stream_qp_max" not in flow._area_options


def _set_favorites(flow, entities):
    data = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
    if any("favorites" in row for row in data["pages"]):
        _page(data, "favorites")["favorites_items"] = entities
    else:
        data["pages"].append({"name": "favorites"})
        assert asyncio.run(flow.async_step_smart_home(data))["step_id"] == "panel_add"
        data = asyncio.run(flow.async_step_panel_add({"entities": entities}))[
            "data_schema"
        ]({})
    assert asyncio.run(flow.async_step_smart_home(data))["step_id"] == "init"


def test_energy_form_keeps_other_pages_and_can_be_cleared():
    from custom_components.bticino_c3x2.panel_extras import POWER

    flow, entry, _ = options_flow({})
    form = asyncio.run(flow.async_step_smart_home())
    schema = form["data_schema"]
    data = schema({})
    assert list(schema.schema) == [
        "smart_home_wall_edit",
        "smart_home_access",
        "display",
        "shortcuts",
        "pages",
        "add_room",
        "scripts",
    ]
    assert [r["name"] for r in data["pages"]] == ["visitors"]
    data["pages"].append({"name": "energy"})
    refreshed = asyncio.run(flow.async_step_smart_home(schema(data)))
    assert refreshed["step_id"] == "smart_home"
    values = refreshed["data_schema"]({})
    row = values["pages"][-1]
    assert row["name"] == "energy"
    assert row["energy"]["smart_home_energy_start"] == "overview"
    row["energy"]["smart_home_energy_start"] = "flow"
    row["energy"]["smart_home_energy_profile"] = False
    asyncio.run(flow.async_step_smart_home(values))
    assert flow._area_options["smart_home_energy_start"] == "flow"
    assert flow._area_options["smart_home_energy_profile"] is False
    _set_favorites(flow, ["calendar.family", "weather.local"])
    assert entry.options == {} and flow._area_options[POWER] is True
    data = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
    data["pages"] = [r for r in data["pages"] if r["name"] != "energy"]
    asyncio.run(flow.async_step_smart_home(data))
    assert POWER not in flow._area_options and flow._area_options["smart_home_pages"]


def test_panel_header_filters_and_checks_temperature():
    from homeassistant.core import State

    from custom_components.bticino_c3x2.panel_details import WEATHER

    flow, _, hass = options_flow({})
    hass.states = {
        "sensor.garden": State("sensor.garden", "14", {"device_class": "temperature"}),
        "sensor.energy": State("sensor.energy", "7", {"device_class": "energy"}),
    }

    def form(data=None):
        return asyncio.run(flow.async_step_smart_home(data))

    selector = next(
        v
        for k, v in form()["data_schema"].schema["display"].schema.schema.items()
        if k.schema == WEATHER
    )
    assert selector.config["filter"] == [
        {"domain": ["weather"]},
        {"domain": ["sensor"], "device_class": ["temperature"]},
    ]
    for key in ("sensor.energy", "switch.heat"):
        assert form({WEATHER: key})["errors"] == {WEATHER: "panel_temperature"}
    for key in ("sensor.garden", "weather.local"):
        assert form({WEATHER: key})["type"] == "menu"
        assert flow._area_options[WEATHER] == key
    form({})
    assert WEATHER not in flow._area_options


def test_online_maps_are_opt_in_and_can_be_switched_off():
    from custom_components.bticino_c3x2.smart_home import ONLINE_MAPS

    flow, _, _ = options_flow({"smart_home_pages": {"favorites": ["person.demo"]}})

    def schema():
        return asyncio.run(flow.async_step_smart_home())["data_schema"]

    assert schema()({})["display"][ONLINE_MAPS] is False
    for enabled in (True, False):
        data = schema()({"display": {ONLINE_MAPS: enabled}})
        asyncio.run(flow.async_step_smart_home(data))
        assert schema()({})["display"][ONLINE_MAPS] is enabled
        assert (ONLINE_MAPS in flow._area_options) is enabled


def test_smart_home_idle_return():
    from custom_components.bticino_c3x2.smart_home import RETURN_AFTER, RETURN_TIMES

    flow, entry, _ = options_flow({"smart_home_pages": {"favorites": ["sensor.a"]}})

    def schema():
        return asyncio.run(flow.async_step_smart_home())["data_schema"]

    assert schema()({})["display"][RETURN_AFTER] == "60"
    for delay in RETURN_TIMES:
        data = schema()({"display": {RETURN_AFTER: delay}})
        asyncio.run(flow.async_step_smart_home(data))
        assert schema()({})["display"][RETURN_AFTER] == delay
        assert RETURN_AFTER not in entry.options
    _set_favorites(flow, ["sensor.b"])
    assert schema()({})["display"][RETURN_AFTER] == "0"
    asyncio.run(flow.async_step_smart_home({RETURN_AFTER: "60"}))
    assert RETURN_AFTER not in flow._area_options
    with pytest.raises(config_flow.vol.Invalid):
        schema()({"display": {RETURN_AFTER: "-1"}})


def test_tile_script_draft():
    from custom_components.bticino_c3x2.panel_scripts import SCRIPTS

    row = {"tile": "sensor.demo", "script": "script.sample", "label": "Example"}
    flow, entry, _ = options_flow({"smart_home_pages": {"favorites": ["sensor.demo"]}})
    form = asyncio.run(flow.async_step_smart_home())
    duplicate = form["data_schema"]({"scripts": {SCRIPTS: [row, row]}})
    retry = asyncio.run(flow.async_step_smart_home(duplicate))
    assert retry["errors"] == {"base": "invalid_tile_scripts"}
    assert not retry["data_schema"].schema["scripts"].options["collapsed"]
    data = retry["data_schema"]({"scripts": {SCRIPTS: [row]}})
    assert asyncio.run(flow.async_step_smart_home(data))["type"] == "menu"
    assert flow._area_options[SCRIPTS] == [row] and SCRIPTS not in entry.options
    _set_favorites(flow, ["sensor.demo", "switch.table"])
    assert flow._area_options[SCRIPTS] == [row]
    form = asyncio.run(flow.async_step_smart_home())
    asyncio.run(
        flow.async_step_smart_home(form["data_schema"]({"scripts": {SCRIPTS: []}}))
    )
    assert SCRIPTS not in flow._area_options


def test_visitors_default_on_and_explicit_disable_survives_page_edits():
    from custom_components.bticino_c3x2.smart_home import VISITORS

    flow, _, _ = options_flow({"smart_home_pages": {"favorites": ["sensor.a"]}})

    def form():
        return asyncio.run(flow.async_step_smart_home())["data_schema"]

    data = form()({})
    assert _page(data, "visitors")
    data["pages"].pop()
    asyncio.run(flow.async_step_smart_home(data))
    _set_favorites(flow, ["sensor.b"])
    assert flow._area_options[VISITORS] is False
    data = form()({})
    assert all("visitors" not in row for row in data["pages"])
    data["pages"].append({"name": "visitors"})
    asyncio.run(flow.async_step_smart_home(data))
    assert _page(form()({}), "visitors")


@pytest.mark.parametrize("device", [True, False])
@pytest.mark.parametrize("mode", ["learned", "precise", "strong"])
def test_clear_learned_profile_preserves_other_audio_options(device, mode):
    original = {
        "door_hum_filter": mode,
        "door_gain_db": 9,
        "device_hum_profile": {"mode": "strong"},
        "hum_profiles": {"front": {"hz": [85.2]}},
    }
    flow, entry, _ = options_flow(original)
    form = asyncio.run(flow.async_step_audio_reset())
    field = "clear_device_hum" if device else "clear_ha_hum"
    values = form["data_schema"]({})
    assert not any(values.values())
    asyncio.run(flow.async_step_audio_reset({**values, field: True}))
    assert entry.options == original
    expected = original.copy()
    del expected["device_hum_profile" if device else "hum_profiles"]
    if not device and mode == "learned":
        expected["door_hum_filter"] = "off"
    assert asyncio.run(flow.async_step_done())["data"] == expected
    assert field not in asyncio.run(flow.async_step_audio_reset())["data_schema"]({})


def test_page_tile_edits_retain_invalid_draft_and_reject_unlisted_targets():
    from probatio import Invalid

    flow, _, _ = options_flow({"smart_home_pages": {"favorites": ["sensor.demo"]}})
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    page = data["pages"][0]
    page["tile_edits"] = {"sensor.other": {"name": "Other"}}
    with pytest.raises(Invalid):
        schema(data)
    page["tile_edits"] = {"sensor.demo": {"width": 13}}
    retry = asyncio.run(flow.async_step_smart_home(schema(data)))
    assert retry["errors"] == {"pages": "tile_settings"}
    draft = retry["data_schema"]({})
    assert draft["pages"][0]["tile_edits"] == page["tile_edits"]
    draft["pages"][0]["tile_edits"]["sensor.demo"]["width"] = 6
    assert asyncio.run(flow.async_step_smart_home(draft))["type"] == "menu"
    assert flow._area_options["smart_home_tiles"] == [
        {"entity": "sensor.demo", "width": 6}
    ]


def test_cancel_tile_import_preserves_other_display_edits():
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    flow, entry, hass = options_flow(
        {"smart_home_pages": {"favorites": ["light.test"]}}
    )
    dashboard = SimpleNamespace(
        async_load=AsyncMock(
            return_value={
                "views": [
                    {
                        "cards": [
                            {"type": "tile", "entity": "light.test", "name": "Imported"}
                        ]
                    }
                ]
            }
        )
    )
    hass.data = {LOVELACE_DATA: SimpleNamespace(dashboards={"home": dashboard})}
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({"import_tiles": {"dashboard": "/home"}})
    data["pages"][0]["tile_edits"] = {"light.test": {"name": "Draft"}}
    form = asyncio.run(flow.async_step_smart_home(data))
    assert form["step_id"] == "tile_import"
    result = asyncio.run(flow.async_step_tile_import(form["data_schema"]({})))
    assert result["step_id"] == "smart_home"
    schema = result["data_schema"]
    assert (
        schema.schema["pages"].config["editor"]["values"]["light.test"]["name"]
        == "Draft"
    )
    assert "dashboard" not in schema({}).get("import_tiles", {})
    assert "smart_home_tiles" not in entry.options
    assert dashboard.async_load.await_count == 1


def test_tile_options_and_dashboard_import():
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    from custom_components.bticino_c3x2.panel_tiles import TILES

    flow, entry, hass = options_flow(
        {"smart_home_pages": {"favorites": ["sensor.demo"]}}
    )
    row = {
        "entity": "sensor.demo",
        "name": "Reading",
        "state_content": ["state", "last_changed"],
        "vertical": True,
    }
    form = asyncio.run(flow.async_step_smart_home())
    data = form["data_schema"]({})
    data["pages"][0]["tile_edits"] = {
        "sensor.demo": {k: v for k, v in row.items() if k != "entity"}
    }
    assert (
        asyncio.run(flow.async_step_smart_home(form["data_schema"](data)))["type"]
        == "menu"
    )
    assert flow._area_options[TILES] == [row] and TILES not in entry.options
    card = {
        "entity": "sensor.demo",
        "type": "tile",
        "name": "Temperature",
        "features": [{"type": "trend-graph"}],
    }
    dashboard = SimpleNamespace(
        async_load=AsyncMock(
            return_value={"views": [{"sections": [{"type": "grid", "cards": [card]}]}]}
        )
    )
    hass.data = {LOVELACE_DATA: SimpleNamespace(dashboards={None: dashboard})}
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    assert schema.schema["import_tiles"].options["collapsed"]
    assert dashboard.async_load.await_count == 0
    data = schema({"import_tiles": {"dashboard": "/"}})
    form = asyncio.run(flow.async_step_smart_home(data))
    assert form["step_id"] == "tile_import"
    pick = next(iter(form["data_schema"].schema.values())).config["options"][0]["value"]
    data = form["data_schema"]({"tiles": [pick]})
    card["name"] = "Changed"
    assert asyncio.run(flow.async_step_tile_import(data))["errors"] == {
        "base": "tile_import_invalid"
    }
    assert flow._area_options[TILES] == [row]
    card["name"] = "Temperature"
    editor = asyncio.run(flow.async_step_tile_import(data))
    assert editor["step_id"] == "smart_home"
    schema = editor["data_schema"]
    assert (
        schema.schema["pages"].config["editor"]["values"]["sensor.demo"]["name"]
        == "Temperature"
    )
    assert asyncio.run(flow.async_step_smart_home(schema({})))["type"] == "menu"
    imported = flow._area_options[TILES]
    _set_favorites(flow, ["sensor.demo", "light.test"])
    assert flow._area_options[TILES] == imported
    form = asyncio.run(flow.async_step_smart_home())
    data = form["data_schema"]({})
    data["pages"][0]["tile_edits"] = {"sensor.demo": {}}
    asyncio.run(flow.async_step_smart_home(form["data_schema"](data)))
    assert TILES not in flow._area_options


@pytest.mark.parametrize(
    ("kind", "values", "saved"),
    [
        ("clock", {"analog": True}, {"analog": True}),
        (
            "clock",
            {"analog": False, "seconds": True, "time_zone": "America/New_York"},
            {"analog": False, "seconds": True, "time_zone": "America/New_York"},
        ),
        (
            "clock",
            {"analog": True, "ticks": "quarter", "face": "roman", "hide_border": True},
            {"analog": True, "ticks": "quarter", "face": "roman", "hide_border": True},
        ),
        (
            "clock",
            {"analog": False, "twelve": True, "hide_date": True},
            {"analog": False, "twelve": True, "hide_date": True},
        ),
        (
            "statistic",
            {"aggregate": "change", "hours": 12},
            {"aggregate": "change", "hours": 12},
        ),
        (
            "statistics-graph",
            {"aggregate": "change", "hours": 8, "bars": True},
            {"aggregate": "change", "hours": 8, "bars": True},
        ),
        ("entity-filter", {"state": "idle", "invert": True}, {"state_not": "idle"}),
        ("picture-glance", {"image": "image.plan"}, {"image": "image.plan"}),
        (
            "vertical-stack",
            {
                "clock": True,
                "children": [{"entity": "sensor.demo", "kind": "history-graph"}],
            },
            {"clock": True, "children": {"sensor.demo": "history-graph"}},
        ),
        (
            "map",
            {
                "hours": 2.0,
                "zoom": 12.0,
                "tiles": True,
                "attribution": "Local",
                "light": True,
            },
            {
                "hours": 2,
                "zoom": 12,
                "tiles": True,
                "attribution": "Local",
                "light": True,
            },
        ),
        (
            "conditional",
            *[
                {
                    "entity": "sensor.demo",
                    "above": "10",
                    "below": "22",
                    "rules": [
                        {"entity": "sensor.demo", "operator": "state", "value": "1,2"}
                    ],
                    "match_any": True,
                    "content_layout": "glance",
                }
            ]
            * 2,
        ),
        (
            "vertical-stack",
            {
                "hours": 12,
                "children": [{"entity": "sensor.demo", "kind": "history-graph"}],
            },
            {"hours": 12, "children": {"sensor.demo": "history-graph"}},
        ),
        ("activity", {}, {"hours": 6}),
        (
            "entity-filter",
            {
                "rules": [
                    {"operator": "at_most", "attribute": "battery_level", "value": "20"}
                ]
            },
            {
                "rules": [
                    {"operator": "at_most", "attribute": "battery_level", "value": "20"}
                ]
            },
        ),
        (
            "glance",
            {"show_icon": False, "show_state": True, "show_name": False},
            {"show_icon": False, "show_name": False},
        ),
        ("history-graph", {"hours": 12}, {"hours": 12}),
        (
            "conditional",
            {"entity": "sensor.demo", "state": "off", "invert": True},
            {"entity": "sensor.demo", "state_not": "off"},
        ),
        (
            "picture-elements",
            {
                "image": "image.plan",
                "positions": [{"entity": "sensor.demo", "x": 10, "y": 50}],
            },
            {"image": "image.plan", "positions": {"sensor.demo": [10, 50]}},
        ),
        ("markdown", {"content": "# Test"}, {"content": "# Test"}),
        (
            "gauge",
            {"min": -10, "max": 20, "yellow": 5.5},
            {"min": -10, "max": 20, "yellow": 5.5},
        ),
    ],
)
def test_panel_page_controls_round_trip(kind, values, saved):
    flow, entry, _ = options_flow({})
    key = "smart_home_rooms"
    form = asyncio.run(flow.async_step_smart_home())
    for attempt in range(2):
        data = form["data_schema"]({})
        if not attempt:
            data["pages"] = [{"name": "Test"}]
            page = asyncio.run(flow.async_step_smart_home(data))
            card = asyncio.run(
                flow.async_step_panel_add(
                    page["data_schema"](
                        {
                            "entities": [] if kind == "clock" else ["sensor.demo"],
                            "layout": {"card": kind, "edit_card": True},
                        }
                    )
                )
            )
        else:
            assert "settings" not in _page(data, "room_0")["room_0_layout"]
            _page(data, "room_0")["room_0_layout"]["edit_card"] = True
            card = asyncio.run(flow.async_step_smart_home(data))
        assert card["step_id"] == "panel_card"
        assert card["description_placeholders"] == {"page": "Test"}
        inputs = values
        if attempt:
            inputs = {
                str(k): k.description["suggested_value"]
                for k in card["data_schema"].schema
                if k.description and k.description.get("suggested_value") is not None
            }
        result = asyncio.run(flow.async_step_panel_card(card["data_schema"](inputs)))
        assert result["step_id"] == ("init" if attempt else "smart_home")
        assert flow._area_options[key][0]["settings"] == saved
        assert not entry.options
        form = asyncio.run(flow.async_step_smart_home())


def test_panel_card_errors_leave_draft_unchanged():
    flow, _, _ = options_flow({})
    key = "smart_home_rooms"
    asyncio.run(flow.async_step_smart_home())
    asyncio.run(
        flow.async_step_smart_home({"pages": [{"name": "Readings"}, {"name": "Time"}]})
    )
    asyncio.run(
        flow.async_step_panel_add(
            {"layout": {"card": "gauge"}, "entities": ["sensor.demo"]}
        )
    )
    gauge = asyncio.run(flow.async_step_panel_add({"layout": {"card": "clock"}}))
    invalid = asyncio.run(
        flow.async_step_panel_card(gauge["data_schema"]({"min": 2, "max": 1}))
    )
    assert invalid["errors"] == {"base": "panel_card_invalid"}
    clock = asyncio.run(flow.async_step_panel_card(invalid["data_schema"]({"max": 3})))
    assert clock["description_placeholders"] == {"page": "Time"}
    assert key not in flow._area_options
    asyncio.run(flow.async_step_panel_card(clock["data_schema"]({})))
    assert len(flow._area_options[key]) == 2


def test_panel_page_settings_follow_reordered_and_renamed_cards():
    key = "smart_home_rooms"
    flow, _, _ = options_flow(
        {
            key: [
                {"name": "First", "card": "clock", "settings": {"analog": True}},
                {"name": "Second", "card": "clock", "settings": {"analog": False}},
            ]
        }
    )
    form = asyncio.run(flow.async_step_smart_home())
    data = form["data_schema"]({})
    rows = data["pages"]
    rows[:2] = reversed(rows[:2])
    _page(data, "room_1")["room_1_layout"]["edit_card"] = True
    _page(data, "room_0")["room_0_title"] = "Renamed"
    _page(data, "room_0")["room_0_layout"]["edit_card"] = True
    first = asyncio.run(flow.async_step_smart_home(form["data_schema"](data)))
    assert first["data_schema"]({}) == {
        "analog": False,
        "twelve": False,
        "hide_date": False,
        "face": "plain",
        "ticks": "minute",
        "hide_border": False,
        "seconds": False,
    }
    second = asyncio.run(flow.async_step_panel_card({"analog": False}))
    assert second["data_schema"]({}) == {
        "analog": True,
        "twelve": False,
        "hide_date": False,
        "face": "plain",
        "ticks": "minute",
        "hide_border": False,
        "seconds": False,
    }


def test_area_controls_form_excludes_unpinned_entities():
    flow, _, _ = options_flow({})
    key = "smart_home_rooms"
    asyncio.run(flow.async_step_smart_home())
    asyncio.run(flow.async_step_smart_home({"pages": [{"name": "Office"}]}))
    card = asyncio.run(
        flow.async_step_panel_add(
            {
                "layout": {"card": "area"},
                "entities": ["switch.desk", "lock.entry", "switch.other"],
            }
        )
    )
    schema = card["data_schema"]
    assert schema.schema["area_controls"].config["include_entities"] == [
        "switch.desk",
        "switch.other",
    ]
    asyncio.run(flow.async_step_panel_card(schema({"area_controls": ["switch.desk"]})))
    assert flow._area_options[key][0]["settings"] == {"area_controls": ["switch.desk"]}


def test_alarm_action_and_separate_shortcut_addresses():
    from custom_components.bticino_c3x2.display_overlay import (
        ALARM_ACTION,
        ALARM_ADDRESS,
        ALARM_FAV,
        HOME_ADDRESS,
    )
    from custom_components.bticino_c3x2.smart_home import LISTEN

    flow, _, _ = options_flow(
        {LIVE_VIEW: True, "smart_home_pages": {"alarm": ["alarm_control_panel.demo"]}}
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    _page(data, "security")[ALARM_ACTION] = "script.leave"
    asyncio.run(flow.async_step_smart_home(data))
    assert flow._area_options[ALARM_ACTION] == "script.leave"
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema(
        {
            "shortcuts": {
                LISTEN: True,
                ALARM_FAV: True,
                HOME_ADDRESS: 31,
                ALARM_ADDRESS: 31,
            }
        }
    )
    assert (
        asyncio.run(flow.async_step_smart_home(data))["errors"]["base"]
        == "panel_address"
    )
    data["shortcuts"][ALARM_ADDRESS] = 32
    assert asyncio.run(flow.async_step_smart_home(data))["type"] == "menu"
    assert flow._area_options[ALARM_FAV]
    assert (
        flow._area_options[HOME_ADDRESS] == 31
        and flow._area_options[ALARM_ADDRESS] == 32
    )
    asyncio.run(
        flow.async_step_smart_home(
            {"security": {"security_items": ["alarm_control_panel.demo"]}}
        )
    )
    assert ALARM_ACTION not in flow._area_options
    asyncio.run(
        flow.async_step_smart_home(
            {"security": {"security_items": []}, "shortcuts": {ALARM_FAV: False}}
        )
    )
    assert not flow._area_options.get(ALARM_FAV)


def test_wall_edit_defaults_on_and_preserves_explicit_off():
    from custom_components.bticino_c3x2.smart_home import OPTION, WALL_EDIT

    flow, entry, _ = options_flow({OPTION: {"favorites": ["sensor.x"]}})

    def form():
        return asyncio.run(flow.async_step_smart_home())["data_schema"]

    assert form()({})[WALL_EDIT] is True
    asyncio.run(flow.async_step_smart_home(form()({WALL_EDIT: True})))
    assert WALL_EDIT not in entry.options
    _set_favorites(flow, ["sensor.y"])
    assert form()({})[WALL_EDIT] is True
    asyncio.run(flow.async_step_smart_home(form()({WALL_EDIT: False})))
    assert flow._area_options[WALL_EDIT] is False
    assert form()({})[WALL_EDIT] is False
    asyncio.run(flow.async_step_smart_home(form()({WALL_EDIT: True})))
    assert form()({})[WALL_EDIT] is True


def test_voice_assistant_is_on_until_switched_off():
    from custom_components.bticino_c3x2.option_draft import PANEL_KEYS
    from custom_components.bticino_c3x2.smart_home import ASSIST, OPTION

    flow, _, _ = options_flow({OPTION: {"favorites": ["sensor.x"]}})

    def form():
        return asyncio.run(flow.async_step_smart_home())["data_schema"]

    assert ASSIST in PANEL_KEYS
    # An entry without the key counts as on, and saving the form stores nothing.
    assert form()({})["display"][ASSIST] is True
    asyncio.run(flow.async_step_smart_home(form()({})))
    assert ASSIST not in flow._area_options and not flow._changes()
    asyncio.run(flow.async_step_smart_home(form()({"display": {ASSIST: False}})))
    assert flow._area_options[ASSIST] is False and flow._changes() == {ASSIST}
    assert form()({})["display"][ASSIST] is False
    # Its entities come and go with the switch: saving reloads the entry.
    assert asyncio.run(flow.async_step_done())["step_id"] == "done"
    asyncio.run(flow.async_step_smart_home(form()({"display": {ASSIST: True}})))
    assert ASSIST not in flow._area_options and not flow._changes()
    assert form()({})["display"][ASSIST] is True


def test_wall_return_delay_conflicts_with_open_layout():
    from custom_components.bticino_c3x2.smart_home import OPTION, RETURN_AFTER

    flow, entry, hass = options_flow({OPTION: {"favorites": ["light.hall"]}})
    flow._stage({RETURN_AFTER: "120"})
    entry.options[OPTION] = {"lights": ["light.hall"]}
    flow.async_abort = Mock(return_value="conflict")
    assert asyncio.run(flow.async_step_done()) == "conflict"
    flow.async_abort.assert_called_once_with(reason="options_changed")
    hass.config_entries.async_update_entry.assert_not_called()


def test_display_edits_preserve_wall_page_positions():
    from custom_components.bticino_c3x2.panel_pages import SPECIAL_POSITIONS

    positions = {"energy": 2, "visitors": 1}
    flow, _, _ = options_flow(
        {"smart_home_pages": {"favorites": ["sensor.a"]}, SPECIAL_POSITIONS: positions}
    )
    data = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
    _page(data, "favorites")["favorites_items"] = ["sensor.b"]
    asyncio.run(flow.async_step_smart_home(data))
    assert flow._area_options[SPECIAL_POSITIONS] == positions
    data = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
    data["pages"].append({"name": "lights"})
    asyncio.run(flow.async_step_smart_home(data))
    asyncio.run(flow.async_step_panel_add({"entities": ["light.hall"]}))
    assert flow._area_options[SPECIAL_POSITIONS]["visitors"] == 1
    assert flow._area_options["smart_home_pages"] == {
        "lights": ["light.hall"],
        "favorites": ["sensor.b"],
    }


def test_reorder_only_custom_pages():
    flow, _, _ = options_flow(
        {
            "smart_home_rooms": [
                {"name": "Office", "entities": ["sensor.office"]},
                {"name": "Hall", "entities": ["sensor.hall"]},
            ]
        }
    )
    data = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
    rows = data["pages"]
    rows[0], rows[1] = rows[1], rows[0]
    asyncio.run(flow.async_step_smart_home(data))
    form = asyncio.run(flow.async_step_smart_home())
    assert list(form["description_placeholders"].values()) == ["Hall", "Office"]
    assert _page(form["data_schema"]({}), "room_0")["room_0_items"] == ["sensor.hall"]


def test_hidden_page_keeps_assignments_until_reenabled():
    from custom_components.bticino_c3x2.panel_pages import HIDDEN
    from custom_components.bticino_c3x2.smart_home import OPTION

    flow, _, _ = options_flow({OPTION: {"lights": ["light.hall"]}, HIDDEN: ["lights"]})
    values = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
    result = asyncio.run(flow.async_step_smart_home({**values, "pages": []}))
    assert result["errors"]["base"] == "panel_selection"
    assert flow._area_options[HIDDEN] == ["lights"]
    step = asyncio.run(
        flow.async_step_smart_home(
            {"pages": [{"name": "lights"}, {"name": "visitors"}]}
        )
    )
    assert step["data_schema"]({})["entities"] == ["light.hall"]
    asyncio.run(flow.async_step_panel_add(step["data_schema"]({})))
    assert HIDDEN not in flow._area_options


def test_dashboard_basics_preserve_extra_and_require_alarm():
    from custom_components.bticino_c3x2.display_overlay import ALARM_ACTION
    from custom_components.bticino_c3x2.smart_home import OPTION

    flow, _, _ = options_flow(
        {OPTION: {"alarm": ["alarm_control_panel.home"]}, ALARM_ACTION: "scene.leave"}
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    assert _page(data, "security")[ALARM_ACTION] == "scene.leave"
    asyncio.run(flow.async_step_smart_home(data))
    assert not flow._changes()
    _page(data, "security")["security_items"] = []
    result = asyncio.run(flow.async_step_smart_home(data))
    assert result["errors"]["pages"] == "panel_alarm_required"
    assert (
        result["data_schema"].schema["pages"].config["definitions"]["alarm"]["expanded"]
    )
    assert not flow._changes()
    _page(data, "security").pop(ALARM_ACTION)
    asyncio.run(flow.async_step_smart_home(data))
    assert ALARM_ACTION not in flow._area_options


@pytest.mark.parametrize(
    "key,domain,example",
    [
        ("shades", ["cover"], "cover.blind"),
        ("lights", ["light", "switch", "input_boolean"], "light.lamp"),
        ("alarm", ["alarm_control_panel"], "alarm_control_panel.house"),
        ("cameras", ["camera", "image"], "camera.front"),
    ],
)
def test_add_standard_page_filters_before_saving(key, domain, example):
    flow, entry, _ = options_flow({})
    form = asyncio.run(flow.async_step_smart_home())["data_schema"]
    assert "manage" not in form.schema
    assert set(form.schema["pages"].config["add"]["object"]["fields"]) == {"name"}
    data = form({})
    data["pages"].append({"name": key})
    add = asyncio.run(flow.async_step_smart_home(form(data)))
    assert list(add["data_schema"].schema) == ["entities"]
    assert add["data_schema"].schema["entities"].config["domain"] == domain
    failed = asyncio.run(
        flow.async_step_panel_add({"entities": ["select.hum_profile"]})
    )
    assert failed["errors"] == {"entities": "panel_items"}
    result = asyncio.run(flow.async_step_panel_add({"entities": [example]}))
    refreshed = result["data_schema"]
    section = {"alarm": "security", "cameras": "video"}.get(key, key)
    assert refreshed.schema["pages"].config["definitions"][key]["expanded"]
    assert _page(refreshed({}), section)[section + "_items"] == [example]
    assert entry.options == {}


def test_add_custom_layout_and_fixed_size():
    flow, _, _ = options_flow({})
    form = asyncio.run(flow.async_step_smart_home())["data_schema"]
    add = asyncio.run(flow.async_step_smart_home(form({"pages": [{"name": "Time"}]})))
    values = add["data_schema"]({})
    layout = values["layout"]
    assert (layout["columns"], layout["rows"], layout["edit_card"]) == (4, 2, True)
    layout.update(card="clock", edit_card=False)
    result = asyncio.run(flow.async_step_panel_add(values))
    assert result["step_id"] == "smart_home"
    room = flow._area_options["smart_home_rooms"][0]
    assert "columns" not in room and "rows" not in room


def test_required_card_settings_still_open_when_optional_edits_are_off():
    flow, _, _ = options_flow({})
    form = asyncio.run(flow.async_step_smart_home())["data_schema"]
    asyncio.run(flow.async_step_smart_home(form({"pages": [{"name": "Note"}]})))
    result = asyncio.run(
        flow.async_step_panel_add({"layout": {"card": "markdown", "edit_card": False}})
    )
    assert result["step_id"] == "panel_card"
    assert "content" in result["data_schema"].schema


def _page(data, key):
    return next(row[key] for row in data["pages"] if key in row)


def test_page_row_keeps_its_fields_and_rejects_foreign_controls():
    import probatio as vol

    flow, _, _ = options_flow(
        {"smart_home_pages": {"favorites": ["sensor.demo"], "lights": ["light.demo"]}}
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    assert not {"favorites", "lights", "visitors"}.intersection(data)
    assert (
        schema.schema["pages"].serialize()["selector"]["c3x2-pages"]["definitions"][
            "lights"
        ]["fields"][0]["name"]
        == "lights_items"
    )
    _page(data, "lights")["lights_items"] = ["light.hall"]
    data["pages"].reverse()
    data["pages"] = [row for row in data["pages"] if "visitors" not in row]
    asyncio.run(flow.async_step_smart_home(schema(data)))
    current = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
    assert current["pages"] == data["pages"]
    current["pages"][0]["favorites"] = {"favorites_items": []}
    with pytest.raises(vol.Invalid):
        schema(current)


def test_reorder_and_rename_room_with_its_tiles():
    flow, _, _ = options_flow(
        {"smart_home_rooms": [{"name": "Office", "entities": ["sensor.one"]}]}
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    data["pages"].reverse()
    _page(data, "room_0").update(room_0_title="Study", room_0_items=["sensor.two"])
    asyncio.run(flow.async_step_smart_home(schema(data)))
    (room,) = flow._area_options["smart_home_rooms"]
    assert (room["name"], room["entities"]) == ("Study", ["sensor.two"])


@pytest.mark.parametrize(
    ("count", "sizes"),
    [(0, [0]), (5, [5]), (16, [16]), (17, [16, 1]), (33, [16, 16, 1])],
)
def test_add_room_populates_tiles_and_keeps_edits(monkeypatch, count, sizes):
    from custom_components.bticino_c3x2 import panel_order, panel_pages

    flow, _, hass = options_flow({})
    area = SimpleNamespace(name="Küche")
    monkeypatch.setattr(
        panel_order.area_registry,
        "async_get",
        lambda _: SimpleNamespace(async_get_area=lambda _: area),
    )

    def entity(key, **overrides):
        return SimpleNamespace(
            **(
                {
                    "entity_id": key,
                    "domain": key.split(".")[0],
                    "area_id": "study",
                    "disabled_by": None,
                    "hidden_by": None,
                    "entity_category": None,
                }
                | overrides
            )
        )

    keys = [f"light.study_{i:02}" for i in range(count)]
    records = [entity(k) for k in reversed(keys)] + [
        entity("camera.front"),
        entity("sensor.hidden", hidden_by="user"),
        entity("light.disabled", disabled_by="user"),
        entity("sensor.diagnostic", entity_category="diagnostic"),
        entity("switch.other", area_id="elsewhere"),
    ]
    monkeypatch.setattr(
        panel_pages.er,
        "async_get",
        lambda _: SimpleNamespace(entities={r.entity_id: r for r in records}),
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    result = asyncio.run(flow.async_step_smart_home(schema({"add_room": ["study"]})))
    assert result["step_id"] == "smart_home"
    form = result["data_schema"]
    data = form({})
    assert [r["name"] for r in flow._area_options[panel_pages.ROOMS]] == [
        "Küche",
        "Küche (2)",
        "Küche (3)",
    ][: len(sizes)]
    groups = [_page(data, f"room_{i}")[f"room_{i}_items"] for i in range(len(sizes))]
    assert list(map(len, groups)) == sizes
    assert [key for group in groups for key in group] == keys
    before = flow._area_options.copy()
    asyncio.run(flow.async_step_smart_home(form(data)))
    assert flow._area_options == before
    if count:
        data = asyncio.run(flow.async_step_smart_home())["data_schema"]({})
        _page(data, "room_0")["room_0_items"].pop()
        asyncio.run(flow.async_step_smart_home(form(data)))
        mapping = {}
        panel_pages.navigation(flow._area_options, mapping, hass)
        assert keys[min(16, count) - 1] not in mapping.values()


@pytest.mark.parametrize("change", ["delete", "add", "swap"])
def test_card_settings_follow_original_row(change):
    key = "smart_home_rooms"
    flow, _, _ = options_flow(
        {
            key: [
                {
                    "name": "First",
                    "card": "gauge",
                    "entities": ["sensor.old"],
                    "settings": {"min": -7, "max": 33},
                },
                {"name": "Second", "card": "markdown", "settings": {"content": "Note"}},
            ]
        }
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    _page(data, "room_0").update(room_0_title="Second", room_0_items=["sensor.new"])
    _page(data, "room_1")["room_1_title"] = "First"
    data["pages"].reverse()
    if change == "delete":
        data["pages"] = [row for row in data["pages"] if "room_1" not in row]
    if change == "add":
        data["pages"].append({"name": "Extra"})
    result = asyncio.run(flow.async_step_smart_home(schema(data)))
    if change == "add":
        assert result["step_id"] == "panel_add"
        result = asyncio.run(flow.async_step_panel_add({"entities": ["sensor.other"]}))
    assert not result.get("errors")
    rooms = {r["name"]: r for r in flow._area_options[key]}
    assert rooms["Second"]["settings"] == {"min": -7, "max": 33}
    assert rooms["Second"]["entities"] == ["sensor.new"]
    if change != "delete":
        assert rooms["First"]["settings"] == {"content": "Note"}
    if change == "add":
        assert "Extra" in rooms


@pytest.mark.parametrize("card", ["clock", "markdown"])
def test_fixed_card_limits_automatic_room_suggestions(monkeypatch, card):
    from custom_components.bticino_c3x2 import panel_pages

    keys = [f"sensor.item_{i}" for i in range(12)]
    monkeypatch.setattr(panel_pages, "automatic", lambda *args: keys.copy())
    flow, _, _ = options_flow({panel_pages.ROOMS: [{"name": "Room", "area": "room"}]})
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    room = _page(data, "room_0")
    assert room["room_0_items"] == keys
    room["room_0_layout"].update(card=card, edit_card=True)
    result = asyncio.run(flow.async_step_smart_home(schema(data)))
    assert result["step_id"] == "panel_card"
    fields = {"content": "Hello"} if card == "markdown" else {"analog": True}
    asyncio.run(flow.async_step_panel_card(result["data_schema"](fields)))
    (saved,) = flow._area_options[panel_pages.ROOMS]
    assert (
        saved["entities"] == ([] if card == "clock" else keys[:8])
        and "area" not in saved
    )
    assert saved["settings"] == fields


def test_swapped_clock_titles_and_order_keep_their_own_settings():
    key = "smart_home_rooms"
    flow, _, _ = options_flow(
        {
            key: [
                {"name": name, "card": "clock", "settings": {"analog": analog}}
                for name, analog in [("A", True), ("B", False)]
            ]
        }
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    _page(data, "room_0")["room_0_title"] = "B"
    _page(data, "room_1")["room_1_title"] = "A"
    rows = [r for r in data["pages"] if r["name"] in ("A", "B")]
    rows.reverse()
    data["pages"] = [
        rows.pop(0) if r["name"] in ("A", "B") else r for r in data["pages"]
    ]
    asyncio.run(flow.async_step_smart_home(schema(data)))
    assert {r["name"]: r["settings"]["analog"] for r in flow._area_options[key]} == {
        "A": False,
        "B": True,
    }


def test_fixed_card_does_not_trim_explicit_area_choices(monkeypatch):
    from custom_components.bticino_c3x2 import panel_pages

    keys = [f"sensor.item_{i}" for i in range(9)]
    monkeypatch.setattr(panel_pages, "automatic", lambda *args: [])
    flow, _, _ = options_flow(
        {panel_pages.ROOMS: [{"name": "Room", "area": "room", "entities": keys}]}
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    _page(data, "room_0")["room_0_layout"]["card"] = "clock"
    result = asyncio.run(flow.async_step_smart_home(schema(data)))
    assert result["errors"] == {"base": "panel_selection"}
    assert flow._area_options[panel_pages.ROOMS][0]["entities"] == keys


def test_favourite_requires_live_view_and_timer_can_be_cleared():
    flow, _, _ = options_flow({LIVE_VIEW: True, config_flow.LISTEN: True})
    result = asyncio.run(flow.async_step_features({LIVE_VIEW: False}))
    assert result["errors"] == {"base": "disable_favourite"}
    assert flow._area_options[LIVE_VIEW] is True
    flow.async_step_inventory = AsyncMock()
    asyncio.run(flow.async_step_action_filters({"stair_light_seconds": 30.0}))
    assert flow._area_options["stair_light_seconds"] == 30
    asyncio.run(flow.async_step_action_filters({"stair_light_seconds": 0}))
    assert "stair_light_seconds" not in flow._area_options


def test_picture_reset_and_missing_gain():
    flow, _, _ = options_flow({"picture_threshold": 42})
    asyncio.run(
        flow.async_step_picture_quality(
            {"picture_mode": "auto", "picture_threshold": config_flow.DEFAULT_THRESHOLD}
        )
    )
    assert "picture_threshold" not in flow._area_options
    form = asyncio.run(flow.async_step_door_sound({"door_gain_db": None}))
    assert form["errors"] == {"door_gain_db": "invalid_door_sound"}


def test_speech_keeps_the_engine_language_spelling(monkeypatch):
    flow, _, hass = options_flow({})
    hass.states = SimpleNamespace(get=lambda entity: entity)
    resolve = Mock(side_effect=[None, "en-US"])
    monkeypatch.setattr(config_flow, "engine_language", resolve)
    data = {"tts_engine": "tts.local", "tts_language": "en-us"}
    form = asyncio.run(flow.async_step_speech(data))
    assert form["errors"] == {"tts_language": "tts_language_unsupported"}
    assert flow._area_options == {}
    asyncio.run(flow.async_step_speech(data))
    resolve.assert_called_with(hass, "tts.local", "en-us")
    assert flow._area_options["tts_language"] == "en-US"


def test_rename_redirects_tile_and_icon_gestures():
    style = {
        "entity": "light.desk",
        "tap_action": "navigate:room:Office",
        "icon_hold_action": "navigate:room:Office",
        "double_tap_action": "navigate:lights",
    }
    flow, _, _ = options_flow(
        {
            "smart_home_rooms": [{"name": "Office", "entities": ["light.desk"]}],
            "smart_home_tiles": [style],
        }
    )
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    _page(data, "room_0")["room_0_title"] = "Study"
    asyncio.run(flow.async_step_smart_home(schema(data)))
    assert flow._area_options["smart_home_tiles"] == [
        {
            **style,
            "tap_action": "navigate:room:Study",
            "icon_hold_action": "navigate:room:Study",
        }
    ]
    assert style["tap_action"] == "navigate:room:Office"


def test_empty_tile_feedback_uses_effective_display_settings():
    flow, _, _ = options_flow({"smart_home_pages": {"favorites": ["sensor.demo"]}})
    schema = asyncio.run(flow.async_step_smart_home())["data_schema"]
    data = schema({})
    data["pages"][0]["tile_edits"] = {
        "sensor.demo": {
            "hide_name": True,
            "hide_icon": True,
            "code": {"hide_state": True},
        }
    }
    retry = asyncio.run(flow.async_step_smart_home(schema(data)))
    assert retry["errors"] == {"pages": "tile_invisible"}
