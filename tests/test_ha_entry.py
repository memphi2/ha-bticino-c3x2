"""Load the custom component through Home Assistant with a simulated station."""

import asyncio
import hashlib
import json
import re
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from homeassistant import bootstrap, config_entries, core, loader, setup
from homeassistant.auth import auth_manager_from_config
from homeassistant.components import http, media_source, websocket_api
from homeassistant.components.media_player import BrowseError
from homeassistant.data_entry_flow import InvalidData
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.http import current_request
from PIL import Image

from custom_components.bticino_c3x2 import api


async def check_media_browser(hass, entry, monkeypatch):
    """Resolve through HA's media source and play through the logged-in view."""
    from custom_components.bticino_c3x2 import media as station_media
    from custom_components.bticino_c3x2 import media_source as station_source
    from custom_components.bticino_c3x2.recordings import Clip

    assert await setup.async_setup_component(hass, "media_source", {})
    clip = Clip("1-avi-" + "c" * 64, "1", 1700000000)
    monkeypatch.setattr(station_source, "list_clips", AsyncMock(return_value=[clip]))
    read_clip = AsyncMock(return_value=(b"synthetic archive", "video/x-msvideo"))
    monkeypatch.setattr(station_media, "read_clip", read_clip)
    marked = AsyncMock(return_value=True)
    monkeypatch.setattr(station_media, "mark_read", marked)
    converted = []

    def convert(content):
        converted.append(content)
        return b"0123456789"

    monkeypatch.setattr(station_media, "_convert_video_message_to_mp4", convert)
    user = await hass.auth.async_create_user("Media viewer")
    token = await hass.auth.async_create_refresh_token(user, "http://ha.test")
    with websocket_api.current_connection.set(
        SimpleNamespace(user=user, refresh_token_id=token.id)
    ):
        base = f"media-source://{api.DOMAIN}"
        station = (await media_source.async_browse_media(hass, base)).children[0]
        assert station.identifier == entry.entry_id
        child = (
            await media_source.async_browse_media(hass, station.media_content_id)
        ).children[0]
        play = await media_source.async_resolve_media(
            hass, child.media_content_id, None
        )
    assert play.mime_type == "video/mp4"
    assert play.url == (
        f"/api/{api.DOMAIN}/video-messages/{entry.entry_id}/{clip.identifier}/video.mp4"
    )
    read_clip.assert_not_called()
    app = hass.http.app
    # As HomeAssistantHTTP.start() does: integrations add routes after boot.
    app._router.freeze = lambda: None
    app.pre_freeze()
    login = {"Authorization": f"Bearer {hass.auth.async_create_access_token(token)}"}
    req = make_mocked_request(
        "GET", play.url, headers={**login, "Range": "bytes=2-4"}, app=app
    )
    response = await app._handle(req)
    assert response.status == 206 and response.body == b"234"
    read_clip.assert_awaited_once_with(hass, entry, clip.identifier)
    assert converted == [b"synthetic archive"]
    # Without a login nothing is read.
    with pytest.raises(web.HTTPUnauthorized):
        await app._handle(
            make_mocked_request("GET", play.url, app=app).clone(remote="127.0.0.1")
        )
    read_clip.assert_awaited_once()
    await hass.async_block_till_done()
    marked.assert_awaited_once_with(hass, entry, clip.identifier)
    return play.url, login


async def check_entrance_video(hass, entry, read, monkeypatch):
    """Enable the entrance video and reach its stream through HA's HTTP app."""
    from homeassistant.components.camera import CameraEntityFeature

    from custom_components.bticino_c3x2 import select as station_select
    from custom_components.bticino_c3x2.door_session import (
        LIVE_VIEW,
        live_camera_unique_id,
    )
    from custom_components.bticino_c3x2.door_stream import DoorStream

    recipient = AsyncMock()
    monkeypatch.setattr(
        station_select,
        "verified",
        AsyncMock(return_value=SimpleNamespace(set_entrance_recipient=recipient)),
    )

    identity = entry.unique_id
    modules = [
        {
            "type": "BNEU",
            "subSystem": "SCS",
            "id": "445566-0000-000000000001",
            "name": "Entrance",
            "hidden": False,
            "pvtAddr": "20",
        }
    ]
    status = api.parse_status(
        json.dumps(
            {
                "protocol": 1,
                "model": "C3X2",
                "firmware": "1.2.1",
                "agent_version": "0.1.2",
                "identity": identity,
                "capabilities": [
                    "status",
                    "mqtt_call_events",
                    LIVE_VIEW,
                ],
            }
        )
    )
    read.return_value = api.with_modules(status, api.parse_modules(modules))
    registry = er.async_get(hass)
    configure = hass.config_entries.options.async_configure
    from custom_components.bticino_c3x2 import config_flow

    with monkeypatch.context() as without_panel:
        without_panel.setattr(
            config_flow, "BINARY", Path(hass.config.path("absent-panel"))
        )
        options = await hass.config_entries.options.async_init(entry.entry_id)
    flow = options["flow_id"]
    assert options["menu_options"] == [
        "inventory",
        "video",
        "speech_ai",
        "system",
        "done",
    ]

    with monkeypatch.context() as panel_patch:
        # Use the packaged client when present and a file fixture in source checkouts.
        binary = Path(api.__file__).with_name("c3x2-panel")
        if not await hass.async_add_executor_job(binary.is_file):
            panel_patch.setattr(config_flow, "BINARY", Path(__file__))
        preview = await hass.config_entries.options.async_init(entry.entry_id)
        assert preview["menu_options"] == [
            "inventory",
            "video",
            "smart_home",
            "speech_ai",
            "system",
            "done",
        ]
        preview_id = preview["flow_id"]
        from unittest.mock import Mock

        from custom_components.bticino_c3x2 import panel_flow

        previous = dict(entry.options)
        reload_entry = Mock()
        panel_patch.setattr(hass.config_entries, "async_schedule_reload", reload_entry)

        async def open_panel(step):
            return await configure(preview_id, {"next_step_id": step})

        from custom_components.bticino_c3x2 import panel_order

        order = panel_order.DisplayOrder(previous, await panel_order.labels(hass))
        names = {key: label for label, key in order.names.items()}

        async def dashboard():
            return (await open_panel("smart_home"))["data_schema"]({})

        data = await dashboard()
        assert data["scripts"] == {"smart_home_tile_scripts": []}
        assert all("video" not in row for row in data["pages"])
        data["pages"].extend([{"name": names["cameras"]}, {"name": names["favorites"]}])
        add = await configure(preview_id, data)
        assert add["step_id"] == "panel_add"
        assert add["data_schema"].schema["entities"].config["domain"] == [
            "camera",
            "image",
        ]
        await configure(preview_id, {"entities": ["camera.demo"]})
        invalid = await configure(
            preview_id, {"entities": [f"sensor.fake_{i}" for i in range(17)]}
        )
        assert invalid["errors"] == {"entities": "panel_items"}
        refreshed = await configure(preview_id, {"entities": ["sensor.sample"]})
        assert refreshed["step_id"] == "smart_home"
        data = refreshed["data_schema"]({})
        assert _page(data, "favorites")["favorites_items"] == ["sensor.sample"]
        assert _page(data, "video")["video_items"] == ["camera.demo"]
        settings = {
            "mode": "auto",
            "interval": 5,
            "primary": "camera.demo",
            "alternate": "camera.low",
        }
        _page(data, "video")["panel_camera_settings"] = settings
        data["shortcuts"]["smart_home_favourite"] = True
        refused = await configure(preview_id, data)
        assert refused["errors"] == {"base": "panel_live_view"}
        panel_patch.setattr(panel_flow, "live_view_enabled", lambda options: True)
        panel_patch.setattr(panel_flow, "launcher", Mock(side_effect=OSError))
        missing = await configure(preview_id, data)
        assert missing["errors"] == {"base": "panel_files"}
        panel_patch.setattr(panel_flow, "launcher", lambda: b"own")
        await configure(preview_id, data)
        data = await dashboard()
        assert _page(data, "video")["panel_camera_settings"] == settings
        from homeassistant.helpers import area_registry

        kitchen = area_registry.async_get(hass).async_create("Kitchen")
        data["pages"].extend(
            [
                {"name": names[panel_order.pages.ENERGY]},
                {"name": names["more"]},
                {"name": "Office"},
                {"name": "Clock"},
            ]
        )
        data["add_room"] = [kitchen.id]
        await configure(preview_id, data)
        await configure(preview_id, {"entities": ["fan.demo"]})
        await configure(preview_id, {"entities": ["lock.office"]})
        assert (await configure(preview_id, {"layout": {"card": "clock"}}))[
            "step_id"
        ] == "panel_card"
        result = await configure(preview_id, {"analog": True})
        assert result["step_id"] == "smart_home"
        assert (await configure(preview_id, result["data_schema"]({})))[
            "step_id"
        ] == "init"
        data = await dashboard()
        grants = ["alarm_control_panel.demo", "lock.office"]
        data["smart_home_access"] = grants
        await configure(preview_id, data)
        data = await dashboard()
        assert _page(data, "security")["security_items"] == ["alarm_control_panel.demo"]
        assert not _page(data, "security")["smart_home_alarmo"]
        _page(data, "security")["smart_home_alarmo"] = True
        _page(data, "security")["security_items"] = []
        await configure(preview_id, data)
        data = await dashboard()
        assert data["smart_home_access"] == ["lock.office"]
        data["pages"].append({"name": names["alarm"]})
        await configure(preview_id, data)
        refreshed = await configure(
            preview_id,
            {"entities": [f"alarm_control_panel.demo_{i}" for i in range(16)]},
        )
        await configure(preview_id, refreshed["data_schema"]({}))
        data = await dashboard()
        data["smart_home_access"] = grants
        full = await configure(preview_id, data)
        assert full["errors"] == {"base": "panel_access_slot"}
        data["smart_home_access"] = ["lock.office"]
        _page(data, "security")["security_items"] = []
        await configure(preview_id, data)
        data = await dashboard()
        data["smart_home_access"] = grants
        await configure(preview_id, data)
        layout = await dashboard()
        layout["pages"].reverse()
        assert (await configure(preview_id, layout))["step_id"] == "init"
        assert entry.options == previous
        reload_entry.assert_not_called()
        assert (await open_panel("done"))["step_id"] == "done"
        await configure(preview_id, {"apply": True})
        reload_entry.assert_called_once_with(entry.entry_id)
        assert entry.options["panel_camera_settings"] == settings
        assert entry.options["smart_home_pages"] == {
            "cameras": ["camera.demo"],
            "favorites": ["sensor.sample"],
            "more": ["fan.demo"],
            "alarm": ["alarm_control_panel.demo"],
        }
        assert entry.options["smart_home_power"] is True
        assert entry.options["smart_home_rooms"][1]["settings"] == {"analog": True}
        assert entry.options["smart_home_rooms"][0]["area"] == "kitchen"
        assert entry.options["smart_home_rooms"][2]["position"] > 1
        assert (
            entry.options["smart_home_favourite"] and entry.options["smart_home_alarmo"]
        )
        assert entry.options["smart_home_order"].index("more") < entry.options[
            "smart_home_order"
        ].index("favorites")
        hass.config_entries.async_update_entry(entry, options=previous)
        # An unsupported version must not expose the panel.
        coordinator = entry.runtime_data
        status = coordinator.data
        coordinator.data = replace(status, firmware="1.1.5")
        other = await hass.config_entries.options.async_init(entry.entry_id)
        assert "smart_home" not in other["menu_options"]
        hass.config_entries.options.async_abort(other["flow_id"])
        coordinator.data = status

    page = await configure(flow, {"next_step_id": "inventory"})
    assert page["menu_options"] == [
        "inventory_refresh",
        "manual_functions",
        "assign_entrance",
        "action_filters",
        "back",
    ]
    filters = await configure(flow, {"next_step_id": "action_filters"})
    defaults = filters["data_schema"]({})
    assert defaults == {
        "local_door_events_only": False,
        "local_light_events_only": False,
        "local_actuator_events_only": False,
        "stair_light_seconds": 0,
    }
    assert (await configure(flow, {**defaults, "local_door_events_only": True}))[
        "step_id"
    ] == "inventory"
    assert "local_door_events_only" not in entry.options
    again = await configure(flow, {"next_step_id": "action_filters"})
    assert again["data_schema"]({})["local_door_events_only"]
    await configure(flow, defaults)
    assert "local_door_events_only" not in entry.options
    page = await configure(flow, {"next_step_id": "inventory_refresh"})
    assert "Entrance" in page["description_placeholders"]["inventory"]
    assert "`20`" in page["description_placeholders"]["inventory"]
    # Real HA options, entities and registry with a simulated inventory.
    from custom_components.bticino_c3x2.manual import function, reference

    async def apply_inventory():
        nonlocal flow
        await configure(flow, {"next_step_id": "back"})
        assert (await configure(flow, {"next_step_id": "done"}))["step_id"] == "done"
        await configure(flow, {"apply": True})
        await hass.async_block_till_done()
        flow = (await hass.config_entries.options.async_init(entry.entry_id))["flow_id"]
        await configure(flow, {"next_step_id": "inventory"})

    async def manual(item, old=None):
        assert (await configure(flow, {"next_step_id": "manual_functions"}))[
            "type"
        ] == "form"
        selected = reference(function(old)) if old else "add"
        form = await configure(flow, {"function": selected})
        assert form["step_id"] == "manual_function"
        result = await configure(flow, item)
        if result["type"] == "menu":
            await apply_inventory()
        return result

    async def link(lock, light):
        await configure(flow, {"next_step_id": "assign_entrance"})
        form = await configure(flow, {"entrance": "20"})
        assert form["step_id"] == "assign_buttons"
        result = await configure(flow, {"lock": lock, "light": light})
        await hass.async_block_till_done()
        assert result["step_id"] == "inventory"
        await apply_inventory()

    light = {"name": "Test hall", "address": "175#3", "kind": "BNSL"}
    lock = {"name": "Test gate", "address": "275", "kind": "BNDL"}
    actuator = {"name": "Test actuator", "address": "276", "kind": "BNOT"}

    def button_id(suffix):
        return registry.async_get_entity_id(
            "button", api.DOMAIN, f"{identity}_{suffix}"
        )

    assert (await manual({**light, "address": "bad"}))["errors"] == {
        "base": "invalid_address"
    }
    assert (
        "Test hall"
        in (await configure(flow, light))["description_placeholders"]["inventory"]
    )
    await hass.async_block_till_done()
    assert not button_id("BNSL_manual_175_3")
    await apply_inventory()
    light_id = button_id("BNSL_manual_175_3")
    assert hass.states.get(light_id).attributes["scs_address"] == "175#3"
    renamed = {**light, "name": "Other hall"}
    await manual(renamed, light)
    assert "Other hall" in hass.states.get(light_id).name
    await manual(lock)
    assert button_id("BNDL_manual_275")
    await link(reference(function(lock)), reference(function(light)))
    assert not button_id("BNDL_manual_275")
    assert (
        hass.states.get(button_id("unit_20_door")).attributes["lock_address"] == "275"
    )
    await manual({**lock, "remove": True}, lock)
    assert not button_id("unit_20_door")
    assert entry.options["entrance_assignments"]["20"]["lock"] == "none"
    await link("auto", "auto")
    await manual({**renamed, "remove": True}, renamed)
    assert not button_id("BNSL_manual_175_3")
    await manual(actuator)
    actuator_id = button_id("device_activation_station_actuator_276")
    assert registry.async_get(actuator_id).translation_key == "activate"
    assert "Test actuator" in hass.states.get(actuator_id).name
    await manual({**actuator, "remove": True}, actuator)
    assert not button_id("device_activation_station_actuator_276")
    assert (
        "manual_functions" not in entry.options
        and "entrance_assignments" not in entry.options
    )
    assert (await configure(flow, {"next_step_id": "back"}))["step_id"] == "init"
    video = await configure(flow, {"next_step_id": "video"})
    assert video["menu_options"] == ["features", "back"]
    form = await configure(flow, {"next_step_id": "features"})
    assert form["step_id"] == "features"
    result = await configure(flow, {LIVE_VIEW: True})
    assert result["menu_options"] == [
        "features",
        "picture_quality",
        "visitor_snapshot",
        "video_channel",
        "back",
    ]
    # Picture size, frame rate and bitrate share one page.
    form = await configure(flow, {"next_step_id": "picture_quality"})
    assert form["step_id"] == "picture_quality"
    fields = {str(key): key for key in form["data_schema"].schema}
    assert list(fields) == [
        "picture_size",
        "stream_fps",
        "stream_bitrate",
        "optimization",
        "encoder",
    ]
    assert fields["picture_size"].default() == "station_default"
    for refused in (
        {"picture_size": "961x576"},
        {"picture_size": "station_default", "stream_fps": 31},
        {"picture_size": "station_default", "stream_fps": 0},
        {"picture_size": "station_default", "stream_bitrate": 30721},
    ):
        with pytest.raises(InvalidData):
            await configure(flow, refused)
    result = await configure(
        flow, {"picture_size": "station_default", "stream_fps": 12.5}
    )
    assert result["type"] == "form" and result["errors"] == {
        "stream_fps": "invalid_stream_fps"
    }
    result = await configure(flow, {"picture_size": "960x576", "stream_bitrate": 3000})
    assert result["type"] == "menu" and result["step_id"] == "video"
    form = await configure(flow, {"next_step_id": "picture_quality"})
    fields = {str(key): key for key in form["data_schema"].schema}
    assert fields["picture_size"].default() == "960x576"
    await configure(flow, {"picture_size": "960x576", "stream_bitrate": 3000})
    await configure(flow, {"next_step_id": "visitor_snapshot"})
    with pytest.raises(InvalidData):
        await configure(flow, {"ha_images": {"snapshot_retention_days": 366}})
    shown = {
        "station_photo": {"station_photo_seconds": 3, "station_jpeg_quality": 82},
        "ha_images": {
            "snapshot_delay_seconds": 5,
            "snapshot_retention_days": 14,
            "snapshot_timestamp": True,
            "snapshot_jpeg_quality": 90,
        },
    }
    assert (await configure(flow, shown))["step_id"] == "video"
    main = await configure(flow, {"next_step_id": "back"})
    assert "audio" in main["menu_options"]
    menu = await configure(flow, {"next_step_id": "audio"})
    assert menu["menu_options"] == [
        "door_sound",
        "outdoor_sound",
        "audio_calibration",
        "audio_connection",
        "audio_expert",
        "audio_reset",
        "back",
    ]
    form = await configure(flow, {"next_step_id": "door_sound"})
    assert form["data_schema"]({})["noise"]["door_hum_filter"] == "natural"
    with pytest.raises(InvalidData):
        await configure(flow, {"noise": {"door_hum_filter": "unknown"}})
    await configure(
        flow,
        {
            "noise": {"door_hum_filter": "natural"},
            "door_level_mode": "agc16",
            "door_voice_mode": "presence",
        },
    )
    assert entry.options["door_level_mode"] == "off"
    form = await configure(flow, {"next_step_id": "audio_expert"})
    assert "door_adaptive_gate" not in form["data_schema"]({})
    await configure(flow, {"door_duplex": True})
    await configure(flow, {"next_step_id": "audio_connection"})
    await configure(flow, {"door_audio_stats": True})
    form = await configure(flow, {"next_step_id": "outdoor_sound"})
    assert form["data_schema"]({})["mic_gain_db"] == 0
    await configure(
        flow,
        {
            "mic_gain_db": -3,
            "voice": {"mic_presence": True},
        },
    )
    reset = await configure(flow, {"next_step_id": "audio_reset"})
    assert reset["data_schema"]({}) == {"reset_audio": False}
    result = await configure(flow, {"reset_audio": False})
    assert result["step_id"] == "audio"
    await configure(flow, {"next_step_id": "back"})
    await configure(flow, {"next_step_id": "speech_ai"})
    await configure(flow, {"next_step_id": "speech"})
    assert (await configure(flow, {"normalize_replies": False}))[
        "step_id"
    ] == "speech_ai"
    assert (await configure(flow, {"next_step_id": "back"}))["step_id"] == "init"
    # The connection area offers the station patches a user may choose; the
    # one that follows the live picture is not among them.
    await configure(flow, {"next_step_id": "system"})
    form = await configure(flow, {"next_step_id": "connection"})
    assert form["type"] == "form" and form["step_id"] == "connection"
    with pytest.raises(InvalidData):
        await configure(
            flow, {"agent_auto_update": True, "station_patches": ["original-am"]}
        )
    result = await configure(
        flow,
        {
            "agent_auto_update": True,
            "station_patches": ["wlan-keepalive"],
            "internet_check": True,
        },
    )
    assert result["step_id"] == "system"
    storage = await configure(flow, {"next_step_id": "storage"})
    assert storage["data_schema"]({}) == {
        "visitor_recording_storage": "device",
        "station_logs_on_device": True,
        "wifi_settings_on_device": True,
    }
    await configure(
        flow, {"station_logs_on_device": False, "visitor_recording_storage": "ram_copy"}
    )
    await configure(flow, {"next_step_id": "back"})
    assert entry.options["visitor_recording_storage"] == "device"
    await configure(flow, {"next_step_id": "done"})
    result = await configure(flow, {"apply": True})
    assert entry.options["door_level_mode"] == "agc16"
    assert entry.options["door_voice_mode"] == "presence"
    assert entry.options["door_duplex"] and entry.options["door_audio_stats"]
    assert entry.options["mic_gain_db"] == -3
    assert entry.options["mic_presence"] and not entry.options["normalize_replies"]
    assert entry.options["door_hum_filter"] == "natural"
    assert entry.options["internet_check"] is True
    assert entry.options["station_patches"] == ["wlan-keepalive"]
    assert entry.options["visitor_recording_storage"] == "ram_copy"
    assert entry.options["wifi_settings_on_device"] is True
    assert entry.options["station_logs_on_device"] is False
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["station_photo_seconds"] == 3
    assert entry.options["snapshot_delay_seconds"] == 5
    assert entry.options["station_jpeg_quality"] == 82
    assert entry.options["snapshot_retention_days"] == 14
    assert entry.options["snapshot_jpeg_quality"] == 90
    assert (entry.options["stream_width"], entry.options["stream_height"]) == (960, 576)
    assert type(entry.options["stream_bitrate"]) is int
    assert "stream_fps" not in entry.options
    camera_id = registry.async_get_entity_id(
        "camera", api.DOMAIN, live_camera_unique_id(entry)
    )
    assert camera_id is not None
    assert ":" not in registry.async_get(camera_id).unique_id
    state = hass.states.get(camera_id)
    assert state.state == "idle"
    assert state.attributes["supported_features"] & CameraEntityFeature.STREAM
    stream = entry.runtime_data.door_stream
    await saved_images(hass, entry, registry, camera_id)
    await outdoor_units(hass, entry, registry, camera_id)
    destination_id = registry.async_get_entity_id(
        "select", api.DOMAIN, f"{identity}_ha_entrance_calls"
    )
    assert hass.states.get(destination_id).state == "ha"
    assert registry.async_get(destination_id).entity_category is None
    assert hass.states.get(destination_id).attributes["options"] == ["ha", "app"]
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": destination_id, "option": "app"},
        blocking=True,
    )
    await stream.ring(11, "a" * 32)
    assert stream.task is None and entry.options["ha_entrance_calls"] is False
    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": destination_id, "option": "ha"},
        blocking=True,
    )
    assert (
        entry.runtime_data.door_stream is stream
        and entry.options["ha_entrance_calls"] is True
    )
    running = asyncio.Event()
    release = asyncio.Event()

    async def hold_call(call):
        assert call
        running.set()
        await release.wait()

    with monkeypatch.context() as patch:
        patch.setattr(stream, "_session", hold_call)
        await stream.ring(12, "a" * 32)
        await asyncio.wait_for(running.wait(), 1)
        task = stream.task
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": destination_id, "option": "app"},
            blocking=True,
        )
        assert stream.task is task and not task.done()
        release.set()
        await task
        await stream.ring(13, "a" * 32)
        assert stream.task is None
    assert [call.args[0] for call in recipient.await_args_list] == ["app", "ha", "app"]
    source = stream.source()
    assert stream.token in source and entry.entry_id in source
    path = "/" + source.split("/", 3)[3]
    app = hass.http.app

    async def nothing(self, unit=None):
        return
        yield

    started = AsyncMock()
    monkeypatch.setattr(DoorStream, "_run", started)
    monkeypatch.setattr(DoorStream, "watch", nothing)
    # The station offers no picture: go2rtc is told to come back later.
    with pytest.raises(web.HTTPServiceUnavailable):
        await app._handle(make_mocked_request("GET", path, app=app))
    for refused in (
        path.replace(stream.token, "x" * len(stream.token)),
        path.partition("?")[0],
        path.replace(entry.entry_id, "missing"),
    ):
        with pytest.raises(web.HTTPNotFound):
            await app._handle(make_mocked_request("GET", refused, app=app))
    started.assert_not_awaited()


async def outdoor_units(hass, entry, registry, camera_id):
    """A unit the station does not store appears with its first ring."""
    from homeassistant.components.camera import CameraEntityFeature
    from homeassistant.helpers import device_registry as dr

    from custom_components.bticino_c3x2 import snapshots as module

    identity = entry.unique_id
    units = entry.runtime_data.units
    manager = entry.runtime_data.snapshots
    devices = dr.async_get(hass)
    assert list(units.units) == ["20"] and units.default_unit == "20"
    unit_camera_id = registry.async_get_entity_id(
        "camera", api.DOMAIN, f"{identity}_unit_20_camera"
    )
    state = hass.states.get(unit_camera_id)
    assert (
        state.attributes["unit_id"],
        state.attributes["bus_address"],
        state.attributes["video"],
        state.attributes["on_demand_supported"],
    ) == ("20", "20", None, True)
    # A unit's camera opens the station's one video path for that unit; the
    # station camera opens it for the ringing unit, else the default unit.
    assert state.attributes["supported_features"] & CameraEntityFeature.STREAM
    camera = hass.data["camera"].get_entity(camera_id)
    unit_camera = hass.data["camera"].get_entity(unit_camera_id)
    station_source = await camera.stream_source()
    assert station_source is not None and "unit=" not in station_source
    assert await unit_camera.stream_source() == f"{station_source}&unit=20"
    assert await unit_camera.async_camera_image() == manager.preview
    attributes = hass.states.get(camera_id).attributes
    assert (attributes["default_unit"], attributes["call_unit"]) == ("20", None)
    assert attributes["call_state"] is None

    # A caller frame outside a ring, a view's caller and a malformed address
    # name no unit.
    # The entry's bus feed hands every frame to the call registry with the
    # agent's ring identity (epoch-number).
    sequence = 40

    def bus(frame):
        units.frame(frame, f"{'e' * 32}-{sequence}")

    for refused in ("*8*9#1#4*23##", "*8*9#5#4*23##", "*8*9#1#4*23#", 7):
        bus(refused)
    await hass.async_block_till_done()
    assert list(units.units) == ["20"] and "outdoor_units" not in entry.data

    # While the ring waits for its caller frame its unit is not known.
    sequence = 41
    bus("*8*1#1#2#21*11##")
    call_id = f"{'e' * 32}-41"
    attributes = hass.states.get(camera_id).attributes
    assert (
        attributes["call_id"],
        attributes["call_kind"],
        attributes["call_state"],
        attributes["call_unit"],
        attributes["call_attribution"],
    ) == (call_id, "ring", "ringing", None, "pending")
    assert manager.journal.items()[0]["unit"] is None
    assert manager.journal.items()[0]["call_id"] == call_id
    # The caller frame names an audio-only unit the station had not stored.
    sequence = 42
    bus("*8*9#1#2*23##")
    await hass.async_block_till_done()
    assert list(units.units) == ["20", "23"]
    assert entry.data["outdoor_units"] == {
        "seen": [["23", "23"]],
        "media": {"23": False},
    }
    attributes = hass.states.get(camera_id).attributes
    assert (
        attributes["call_id"],
        attributes["call_unit"],
        attributes["call_unit_name"],
        attributes["call_attribution"],
        attributes["default_unit"],
    ) == (call_id, "23", None, "caller_frame", "20")
    assert manager.journal.items()[0]["unit"] == "23"
    seen_camera_id = registry.async_get_entity_id(
        "camera", api.DOMAIN, f"{identity}_unit_23_camera"
    )
    seen_save_id = registry.async_get_entity_id(
        "switch", api.DOMAIN, f"{identity}_unit_23_save_images"
    )
    state = hass.states.get(seen_camera_id)
    assert (
        state.state,
        state.attributes["unit_id"],
        state.attributes["bus_address"],
        state.attributes["video"],
        state.attributes["on_demand_supported"],
    ) == ("streaming", "23", "23", False, False)
    assert hass.states.get(unit_camera_id).state == "idle"
    # Its call sensor and doorbell event appeared with it and took the ring.
    unit_entities = {
        key: registry.async_get_entity_id(domain, api.DOMAIN, f"{identity}_unit_{key}")
        for domain, key in (
            ("sensor", "23_call"),
            ("event", "23_doorbell"),
            ("sensor", "20_call"),
            ("event", "20_doorbell"),
            ("event", "23_call_outcome"),
        )
    }
    unit_call = hass.states.get(unit_entities["23_call"])
    assert (unit_call.state, unit_call.attributes["call_id"]) == ("ringing", call_id)
    assert unit_call.attributes["attribution"] == "caller_frame"
    rung = hass.states.get(unit_entities["23_doorbell"]).attributes
    assert (
        rung["event_type"],
        rung["call_id"],
        rung["unit"],
        rung["camera_entity_id"],
    ) == ("ring", call_id, "23", camera_id)
    assert hass.states.get(unit_entities["20_call"]).state == "idle"
    assert hass.states.get(unit_entities["20_doorbell"]).state == "unknown"
    assert (
        registry.async_get(unit_entities["23_call"]).device_id
        == registry.async_get(unit_entities["23_call_outcome"]).device_id
        == registry.async_get(seen_camera_id).device_id
    )
    # A unit the station cannot be asked to show has no stream to open.
    assert not state.attributes["supported_features"] & CameraEntityFeature.STREAM
    seen_camera = hass.data["camera"].get_entity(seen_camera_id)
    assert await seen_camera.stream_source() is None
    with pytest.raises(HomeAssistantError):
        await seen_camera.async_handle_async_webrtc_offer("v=0", "s", lambda _m: None)
    device = devices.async_get(registry.async_get(seen_camera_id).device_id)
    station = devices.async_get(registry.async_get(camera_id).device_id)
    assert device.identifiers == {(api.DOMAIN, f"{identity}_unit_23")}
    assert device.via_device_id == station.id and device.model == "Outdoor station"
    assert device.name == "Outdoor unit 23"
    # The stored unit keeps the device and the name the station gave it.
    stored = devices.async_get(registry.async_get(unit_camera_id).device_id)
    assert stored.identifiers == {(api.DOMAIN, f"{identity}_unit_20")}
    assert stored.name == "Entrance" and stored.via_device_id == station.id
    assert registry.async_get(seen_save_id).device_id == device.id
    assert hass.states.get(seen_save_id).state == "on"
    # Its images are its own: none yet, and the default unit's stay there.
    seen_camera = hass.data["camera"].get_entity(seen_camera_id)
    assert await seen_camera.async_camera_image() is None
    admin = SimpleNamespace(is_admin=True)

    def asked(**query):
        return SimpleNamespace(app={"hass": hass}, query=query, get=lambda _key: admin)

    history = module.HistoryView()
    scoped = json.loads((await history.get(asked(unit_id="23"), entry.entry_id)).body)
    assert scoped == {"items": [], "scope": {"unit_id": "23"}}
    with pytest.raises(web.HTTPNotFound):
        await history.get(asked(unit_id="24"), entry.entry_id)
    # A later ring of the unit with video corrects what was learned.
    bus("*#8**35*0*0*0##")
    assert hass.states.get(camera_id).attributes["call_state"] is None
    assert hass.states.get(seen_camera_id).state == "idle"
    sequence = 50
    bus("*8*1#1#4#21*11##")
    bus("*8*9#1#4*23##")
    assert hass.states.get(seen_camera_id).attributes["video"] is True
    assert entry.data["outdoor_units"]["media"] == {"23": True}
    # Now the station can be asked to show it: its camera has its own stream.
    await hass.async_block_till_done()
    state = hass.states.get(seen_camera_id)
    assert state.attributes["on_demand_supported"] is True
    assert state.attributes["supported_features"] & CameraEntityFeature.STREAM
    assert await seen_camera.stream_source() == f"{station_source}&unit=23"
    bus("*#8**35*0*0*0##")
    sequence = 60
    await check_reply_trigger(hass, entry, unit_entities["20_doorbell"], bus, sequence)
    bus("*#8**35*0*0*0##")
    manager.journal.ended()


async def check_reply_trigger(hass, entry, doorbell, bus, sequence):
    """Run the shipped automation through the registered service on a simulated ring."""
    from unittest.mock import patch

    from homeassistant.helpers import entity_registry
    from homeassistant.helpers.script import Script
    from homeassistant.helpers.trigger import async_initialize_triggers
    from test_auto_reply import reply_config
    from test_ring_actions import Peer, tone

    from custom_components.bticino_c3x2 import call_actions

    # The blueprint is given the entrance; it follows that device's ring event.
    entrance = entity_registry.async_get(hass).async_get(doorbell).device_id
    config = await reply_config(hass, entrance)
    script = Script(hass, config["actions"], "Reply at entrance", "automation")
    triggered = []
    finished = asyncio.Event()

    async def action(variables, context):
        values = config["variables"].async_render(hass, variables)
        triggered.append(values["call_id"])
        await script.async_run(values, context=context)
        finished.set()

    remove = await async_initialize_triggers(
        hass, config["triggers"], action, "automation", "Reply", lambda *args: None
    )
    assert remove
    stream = entry.runtime_data.door_stream
    peer = Peer()
    session = SimpleNamespace(active=True, local_pickup=False)

    async def accept():
        session.local_pickup = True
        stream.answered = True

    session.accept = AsyncMock(side_effect=accept)
    stop = AsyncMock()
    frame = tone()
    make = AsyncMock(return_value=[frame])
    try:
        with (
            patch.multiple(
                stream,
                peer=peer,
                session=session,
                kind="call",
                task=asyncio.current_task(),
                offer_id="offer",
                answered=False,
                ring_epoch="e" * 32,
                ring_sequence=sequence,
                ending_offer_id=None,
                _stop=stop,
            ),
            patch.object(call_actions, "make_speech", make),
        ):
            bus("*8*1#1#4#21*11##")
            assert not triggered
            bus("*8*9#1#4*20##")
            bus("*8*2#1#4*21##")
            bus("*8*2#1#2*11##")
            assert hass.states.get(doorbell).attributes["call_id"] == stream.ring_id
            assert await asyncio.wait_for(peer.bridge.frames.get(), 4) is frame
            await asyncio.wait_for(finished.wait(), 4)
            assert triggered == [stream.ring_id]
            make.assert_awaited_once()
            assert make.await_args.args[2] == "One moment."
            session.accept.assert_awaited_once()
            stop.assert_awaited_once()
            assert peer.bridge.frames.empty()
    finally:
        remove()


async def saved_images(hass, entry, registry, camera_id):
    """The entrance camera owns the saved images; there is no doorbell image entity."""
    from custom_components.bticino_c3x2 import snapshots as module

    manager = entry.runtime_data.snapshots
    identity = entry.unique_id
    save_id = registry.async_get_entity_id(
        "switch", api.DOMAIN, f"{identity}_stream_snapshots"
    )
    assert hass.states.get(save_id).state == "on"
    # The outdoor station has its own switch, on its own device.
    unit_save_id = registry.async_get_entity_id(
        "switch", api.DOMAIN, f"{identity}_unit_20_save_images"
    )
    assert hass.states.get(unit_save_id).state == "on"
    # The call camera is the indoor station's; the unit has its fixed camera.
    unit_camera_id = registry.async_get_entity_id(
        "camera", api.DOMAIN, f"{identity}_unit_20_camera"
    )
    assert (
        registry.async_get(unit_save_id).device_id
        == registry.async_get(unit_camera_id).device_id
        != registry.async_get(save_id).device_id
        == registry.async_get(camera_id).device_id
    )
    attributes = hass.states.get(camera_id).attributes
    assert attributes["stream_snapshots"] is True
    assert attributes["snapshot_latest"] is None
    assert (
        attributes["snapshot_delay_seconds"],
        attributes["snapshot_retention_days"],
    ) == (
        5,
        14,
    )
    with BytesIO() as raw:
        Image.new("RGB", (720, 576), (40, 80, 120)).save(raw, format="JPEG")
        photo = raw.getvalue()
    changes = []
    hass.bus.async_listen(
        "bticino_c3x2_visitor_journal_changed", lambda event: changes.append(event.data)
    )
    visit = manager.ring_started("epoch-1")
    manager.ring_unit("20")
    item = await manager.ring_photo(photo)
    await hass.async_block_till_done()
    assert changes == [{"entry_id": entry.entry_id}] * 3
    device = hashlib.sha256(entry.entry_id.encode()).hexdigest()[:32]
    stored = Path(hass.config.path("media", "c3x2", "snapshots", device, item.name))
    assert re.fullmatch(r"c3x2-[0-9]{13}-[0-9a-f]{32}\.jpg", item.name)
    assert stored.read_bytes() == manager.preview
    assert stored.stat().st_mode & 0o777 == 0o600
    attributes = hass.states.get(camera_id).attributes
    assert attributes["snapshot_latest"] == item.name
    assert attributes["snapshot_captured_at"] == item.captured_at
    # The idle camera shows it.
    camera = hass.data["camera"].get_entity(camera_id)
    assert await camera.async_camera_image() == manager.preview

    admin = SimpleNamespace(is_admin=True)
    guest = SimpleNamespace(
        is_admin=False, permissions=SimpleNamespace(check_entity=lambda *_: False)
    )

    def request(user):
        return SimpleNamespace(app={"hass": hass}, get=lambda _key: user)

    view = module.SnapshotView()
    reply = await view.get(request(admin), entry.entry_id, "latest")
    assert reply.body == manager.preview and reply.content_type == "image/jpeg"
    assert reply.headers["X-Bticino-Snapshot-Id"] == item.name
    assert (
        await view.get(request(admin), entry.entry_id, item.name)
    ).body == reply.body
    for user, entry_id, name in (
        (guest, entry.entry_id, "latest"),
        (None, entry.entry_id, "latest"),
        (admin, "missing", "latest"),
        (admin, entry.entry_id, "c3x2-1700000000000-" + "0" * 32 + ".jpg"),
        (admin, entry.entry_id, "../" + item.name),
    ):
        with pytest.raises(web.HTTPNotFound):
            await view.get(request(user), entry_id, name)
    history = module.HistoryView()

    def asked(user, **query):
        return SimpleNamespace(app={"hass": hass}, query=query, get=lambda _key: user)

    listed = json.loads((await history.get(asked(admin), entry.entry_id)).body)
    scoped = json.loads(
        (await history.get(asked(admin, unit_id="20"), entry.entry_id)).body
    )
    assert "scope" not in listed and scoped["scope"] == {"unit_id": "20"}
    (shown,) = scoped["items"]
    assert sorted(shown) == ["at", "expires_at", "id", "kind", "revision"]
    assert (shown["kind"], shown["at"]) == ("image", item.captured_at)
    assert shown["expires_at"] == item.captured_at + 14 * 86400
    assert len(shown["id"]) == 64 and shown["id"] != listed["items"][0]["id"]
    assert (
        await history.get(asked(admin, unit_id="20"), entry.entry_id, shown["id"])
    ).body == reply.body
    for user, query, media in (
        (guest, {"unit_id": "20"}, None),
        (admin, {"unit_id": "21"}, None),
        (admin, {"unit_id": "20"}, "0" * 64),
        (admin, {"unit_id": "20"}, item.name),
        # The station's id does not open the entrance's list.
        (admin, {"unit_id": "20"}, listed["items"][0]["id"]),
    ):
        with pytest.raises(web.HTTPNotFound):
            await history.get(asked(user, **query), entry.entry_id, media)
    with pytest.raises(web.HTTPBadRequest):
        await history.get(asked(admin, source_id="x"), entry.entry_id)
    with pytest.raises(web.HTTPBadRequest):
        await history.get(asked(admin, station="20"), entry.entry_id)
    # The station card's list: every entrance's images, each naming its own.
    everything = json.loads(
        (await history.get(asked(admin, station="all"), entry.entry_id)).body
    )
    assert everything["scope"] == {"station": "all"}
    (named,) = everything["items"]
    assert named["description"] == manager.unit_label("20")
    assert named["id"] not in (shown["id"], listed["items"][0]["id"])
    assert (
        await history.get(asked(admin, station="all"), entry.entry_id, named["id"])
    ).body == reply.body
    # The media browser lists them in a folder titled as in the C300X source.
    base = f"media-source://{api.DOMAIN}"
    with websocket_api.current_connection.set(
        SimpleNamespace(user=admin, refresh_token_id="token")
    ):
        folder = next(
            child
            for child in (await media_source.async_browse_media(hass, base)).children
            if child.media_content_id == f"{base}/snapshot/{entry.entry_id}"
        )
        assert folder.title == f"{entry.title} - Stream images"
        (image,) = (
            await media_source.async_browse_media(hass, folder.media_content_id)
        ).children
        assert image.media_content_id == f"{folder.media_content_id}/{item.name}"
        assert image.media_content_type == "image/jpeg"
        play = await media_source.async_resolve_media(
            hass, image.media_content_id, None
        )
        assert play.url == f"/api/{api.DOMAIN}/snapshots/{entry.entry_id}/{item.name}"
        assert play.mime_type == "image/jpeg"
        for missing in (
            f"{base}/snapshot/missing",
            f"{folder.media_content_id}/c3x2-1700000000000-{'0' * 32}.jpg",
        ):
            with pytest.raises((media_source.Unresolvable, BrowseError)):
                await media_source.async_resolve_media(hass, missing, None)
    with (
        websocket_api.current_connection.set(
            SimpleNamespace(user=guest, refresh_token_id="token")
        ),
        pytest.raises(BrowseError),
    ):
        await media_source.async_browse_media(hass, folder.media_content_id)
    # A recording is listed with its visit, plays with ranges and from the
    # media browser, also without a login of its own for a signed request.
    from test_ring_actions import pictures

    from custom_components.bticino_c3x2 import capture_files, ring_capture

    clip_path = capture_files.media_root(hass) / (
        f"doorbell_20261214_120000_{'a' * 32}.mp4"
    )
    clip_path.parent.mkdir(parents=True, exist_ok=True)
    ring_capture.mux(clip_path, [(0, pictures(1)[0])], None)
    await manager.attach_clip(
        visit,
        {
            "output_path": str(clip_path),
            "captured_at": item.captured_at + 1,
            "unit_id": "20",
        },
    )
    manager.journal.set_transcript(clip_path.name, "Hello", item.captured_at + 2)
    listed = json.loads(
        (await history.get(asked(admin, unit_id="20"), entry.entry_id)).body
    )["items"]
    (video,) = [shown for shown in listed if shown["kind"] == "video"]
    assert len(listed) == 2 and video["transcript"] == "Hello"
    played = SimpleNamespace(
        app={"hass": hass},
        query={"unit_id": "20"},
        get=lambda _key: admin,
        http_range=slice(4, 8),
    )
    with pytest.MonkeyPatch.context() as patch:

        def unexpected(*args, **kwargs):
            pytest.fail("video playback scanned the archive")

        patch.setattr(manager, "history", unexpected)
        part = await history.get(played, entry.entry_id, video["id"])
        patch.setattr(manager.journal, "recordings", unexpected)
        assert (
            await history.get(played, entry.entry_id, video["id"])
        ).body == part.body
    assert part.headers["Content-Range"] == f"bytes 4-7/{clip_path.stat().st_size}"
    with pytest.raises(web.HTTPNotFound):
        await history.get(asked(admin), entry.entry_id, video["id"])
    assert (part.status, part.body) == (206, b"ftyp")
    with websocket_api.current_connection.set(
        SimpleNamespace(user=admin, refresh_token_id="token")
    ):
        (recording,) = (
            await media_source.async_browse_media(
                hass, f"{base}/capture/{entry.entry_id}"
            )
        ).children
        play = await media_source.async_resolve_media(
            hass, recording.media_content_id, None
        )
    assert play.mime_type == "video/mp4"
    # Home Assistant itself, such as an AI Task, asks without a user and
    # reads the file.
    with current_request.set(None):
        own = await media_source.async_resolve_media(
            hass, recording.media_content_id, None
        )
    assert own.url == play.url and own.path == clip_path
    with (
        websocket_api.current_connection.set(
            SimpleNamespace(user=guest, refresh_token_id="token")
        ),
        pytest.raises(media_source.Unresolvable),
    ):
        await media_source.async_resolve_media(hass, recording.media_content_id, None)
    recordings = module.RecordingView()
    assert play.url == f"/api/{api.DOMAIN}/ring-captures/{entry.entry_id}/" + (
        clip_path.name
    )
    assert (
        await recordings.get(played, entry.entry_id, clip_path.name)
    ).body == b"ftyp"
    played.get = lambda _key: guest
    with pytest.raises(web.HTTPNotFound):
        await recordings.get(played, entry.entry_id, clip_path.name)
    # Replaced on disk: no longer the recorded file, so it is not served.
    clip_path.write_bytes(b"another file")
    played.get = lambda _key: admin
    with pytest.raises(web.HTTPNotFound):
        await recordings.get(played, entry.entry_id, clip_path.name)
    clip_path.unlink()
    # Off hides the saved images everywhere and saves nothing new.
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": save_id}, blocking=True
    )
    attributes = hass.states.get(camera_id).attributes
    assert attributes["stream_snapshots"] is False
    assert attributes["snapshot_latest"] is None
    assert await manager.ring_photo(photo) is None
    with pytest.raises(web.HTTPNotFound):
        await view.get(request(admin), entry.entry_id, "latest")
    # The visit stays in the journal.
    (kept,) = manager.journal.items()
    assert kept["id"] == visit
    # Either switch alone is enough to stop saving.
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": save_id}, blocking=True
    )
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": unit_save_id}, blocking=True
    )
    assert hass.states.get(camera_id).attributes["stream_snapshots"] is False
    assert await manager.ring_photo(photo) is None
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": unit_save_id}, blocking=True
    )
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": save_id}, blocking=True
    )
    assert json.loads(
        (await module.HistoryView().get(asked(admin), entry.entry_id)).body
    ) == {"items": []}
    assert stored.exists()
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": save_id}, blocking=True
    )
    assert hass.states.get(camera_id).attributes["snapshot_latest"] == item.name


def test_installed_entry(tmp_path, monkeypatch):
    async def exercise():
        (tmp_path / "custom_components").symlink_to(
            Path(__file__).resolve().parents[1] / "custom_components"
        )
        hass = core.HomeAssistant(str(tmp_path))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        assert await bootstrap.async_load_base_functionality(hass)
        hass.auth = await auth_manager_from_config(hass, [], [])
        # Use the real HA HTTP app, camera platform and registry without a listener.
        monkeypatch.setattr(http.HomeAssistantHTTP, "async_bind", AsyncMock())
        monkeypatch.setattr(http.HomeAssistantHTTP, "start", AsyncMock())
        monkeypatch.setattr(
            http, "async_get_source_ip", AsyncMock(return_value="127.0.0.1")
        )
        try:
            from custom_components import bticino_c3x2
            from custom_components.bticino_c3x2 import config_flow
            from custom_components.bticino_c3x2 import coordinator as station

            status = api.Status({}, "00:11:22:33:44:55", "1.2.1", "0.1.2")
            read = AsyncMock(return_value=status)
            monkeypatch.setattr(station, "read_status", read)
            monkeypatch.setattr(
                station,
                "agent",
                lambda *_: SimpleNamespace(capabilities=AsyncMock(return_value={})),
            )
            # Do not disturb and the answering machine are read from the agent.
            monkeypatch.setattr(station, "read_dnd", AsyncMock(return_value=None))
            monkeypatch.setattr(station, "read_answering", AsyncMock(return_value=None))
            # So is the module list; the status read above carries its targets.
            monkeypatch.setattr(
                station, "read_modules", AsyncMock(return_value=(None, frozenset()))
            )
            monkeypatch.setattr(config_flow, "ssh_status", read)

            # The host key is taken from the station at the first connection.
            async def host_key(host, port):
                assert (host, port) == ("station", 22)
                return "fixture"

            monkeypatch.setattr(config_flow, "read_host_key", host_key)
            access = {
                "agent_port": 8477,
                "agent_token": "t" * 43,
                "agent_maintenance_token": "m" * 43,
                "agent_tls_psk": "a" * 64,
            }
            monkeypatch.setattr(
                config_flow.device_installer, "install", AsyncMock(return_value=access)
            )
            # The agent is in place; the SSH check after setup finds it so.
            installed = SimpleNamespace(
                health=AsyncMock(return_value={"version": "0.1.2"})
            )
            monkeypatch.setattr(
                bticino_c3x2.device_installer,
                "running_agent",
                AsyncMock(return_value=(installed, "0.1.2", False)),
            )
            monkeypatch.setattr(
                bticino_c3x2.device_installer,
                "ensure",
                AsyncMock(return_value=installed),
            )
            flow = await hass.config_entries.flow.async_init(
                api.DOMAIN, context={"source": "user"}
            )
            # Setup starts with the station's login.
            assert flow["step_id"] == "ssh"
            features = await hass.config_entries.flow.async_configure(
                flow["flow_id"],
                {
                    "host": "station",
                    "username": "demo",
                    "port": 22,
                    "password": "fixture",
                },
            )
            assert features["step_id"] == "features"
            # This entry starts without the live picture.
            result = await hass.config_entries.flow.async_configure(
                features["flow_id"], {"live_self_view": False}
            )
            assert result["type"] == "create_entry"
            await hass.async_block_till_done()
            entry = result["result"]
            assert entry.state is config_entries.ConfigEntryState.LOADED
            entity_id = er.async_get(hass).async_get_entity_id(
                "binary_sensor", api.DOMAIN, f"{status.identity}_connection"
            )
            assert (
                hass.states.get(entity_id).attributes["agent_version"]
                == status.agent_version
            )
            device = dr.async_get(hass).async_get_device_by_identifier(
                (api.DOMAIN, status.identity), entry.entry_id
            )
            assert device.sw_version == status.firmware

            from custom_components.bticino_c3x2 import button
            from custom_components.bticino_c3x2.targets import Target

            target = Target("BNSL", "334455-0000-000000000002", "Hall", "17")
            dispatch = AsyncMock()
            monkeypatch.setattr(button, "press_target", dispatch)

            def reading(panel=None):
                return api.Status(
                    {
                        "capabilities": [
                            "status",
                            "ring_volume",
                            "indoor_volume",
                            "outdoor_volume",
                            "ringer_control",
                            "system_metrics",
                            "panel_lit",
                            "hardware_revision",
                            "voicemail_counts",
                        ],
                        "ring_volume": 35,
                        "indoor_volume": 40,
                        "outdoor_volume": 30,
                        "panel_lit": int(panel is not None),
                        **({"panel_level": panel} if panel is not None else {}),
                        "hardware_revision": "R2",
                        "voicemail": {"total": 3, "unread": 0},
                        "metrics": {
                            "memory_available_kib": 128,
                            "memory_total_kib": 512,
                            "wifi_signal_dbm": -42,
                            "wifi_frequency_mhz": 2412,
                            "uptime_seconds": 65,
                            "cpu_temperature_millidegrees": 49125,
                            "cpu_frequency_khz": 1200000,
                        },
                    },
                    status.identity,
                    status.firmware,
                    status.agent_version,
                    (target,),
                )

            registry = er.async_get(hass)
            speaker_id = registry.async_get_entity_id(
                "media_player", api.DOMAIN, f"{status.identity}_station_speaker"
            )
            speaker = registry.async_get(speaker_id)
            assert speaker.device_id == device.id
            assert speaker.disabled_by == er.RegistryEntryDisabler.INTEGRATION
            assert hass.states.get(speaker_id) is None
            monkeypatch.setattr(
                station,
                "read_dnd",
                AsyncMock(return_value={"mode": 3, "duration": 2, "until": 5}),
            )
            monkeypatch.setattr(
                station,
                "read_answering",
                AsyncMock(return_value={"enabled": True, "greeting": False}),
            )
            read.return_value = reading(panel=50)
            assert await hass.config_entries.async_reload(entry.entry_id)
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            button_id = registry.async_get_entity_id(
                "button", api.DOMAIN, f"{status.identity}_BNSL_{target.module_id}"
            )
            assert hass.states.get(button_id) is not None
            from custom_components.bticino_c3x2 import ringer

            setting = AsyncMock()
            monkeypatch.setattr(ringer, "write_setting", setting)
            volume_control = registry.async_get_entity_id(
                "number", api.DOMAIN, f"{status.identity}_ring_volume"
            )
            memory_id = registry.async_get_entity_id(
                "sensor", api.DOMAIN, f"{status.identity}_memory_available_kib"
            )
            # Names come from the translations; the entity ids stay those the
            # English names gave before.
            names = {
                button_id: "Staircase light · Hall",
                volume_control: "Ring volume",
                entity_id: "Agent",
            }
            for named, name in names.items():
                assert hass.states.get(named).name == f"BTicino C3X2 {name}"
            assert button_id == "button.bticino_c3x2_staircase_light_hall"
            assert "icon" not in hass.states.get(button_id).attributes

            def entity_state(platform, key):
                return hass.states.get(
                    registry.async_get_entity_id(
                        platform, api.DOMAIN, f"{status.identity}_{key}"
                    )
                )

            assert dr.async_get(hass).async_get(device.id).hw_version == "R2"
            assert registry.async_get(volume_control).entity_category is None
            for key in ("indoor_volume", "outdoor_volume", "panel_brightness"):
                number_id = registry.async_get_entity_id(
                    "number", api.DOMAIN, f"{status.identity}_{key}"
                )
                assert registry.async_get(number_id).entity_category == "config"
            for platform, key in (
                ("sensor", "wifi_signal_dbm"),
                ("sensor", "memory_available_kib"),
                ("binary_sensor", "panel_lit"),
            ):
                diagnostic_id = registry.async_get_entity_id(
                    platform, api.DOMAIN, f"{status.identity}_{key}"
                )
                diagnostic = registry.async_get(diagnostic_id)
                assert diagnostic.entity_category == "diagnostic"
                assert diagnostic.disabled_by == "integration"
                registry.async_update_entity(diagnostic_id, disabled_by=None)
            panel_id = registry.async_get_entity_id(
                "number", api.DOMAIN, f"{status.identity}_panel_brightness"
            )
            registry.async_update_entity(panel_id, disabled_by=None)
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert float(hass.states.get(panel_id).state) == 50
            memory = hass.states.get(memory_id)
            assert memory.state == "128"
            assert memory.attributes["usage_percent"] == 75
            assert (
                entity_state("sensor", "wifi_signal_dbm").attributes["frequency_mhz"]
                == 2412
            )
            assert memory.attributes["state_class"] == "measurement"
            from datetime import UTC, datetime

            boot = entity_state("sensor", "uptime_seconds")
            assert boot.attributes["device_class"] == "uptime"
            assert "state_class" not in boot.attributes
            assert (
                abs(
                    (
                        datetime.now(UTC) - datetime.fromisoformat(boot.state)
                    ).total_seconds()
                    - 65
                )
                < 5
            )
            backlight = entity_state("binary_sensor", "panel_lit")
            assert (
                backlight.state == "on" and "device_class" not in backlight.attributes
            )
            read.return_value = reading()
            await entry.runtime_data.async_refresh()
            assert entity_state("binary_sensor", "panel_lit").state == "off"
            assert entity_state("sensor", "uptime_seconds").state == boot.state
            with pytest.raises(HomeAssistantError):
                await hass.services.async_call(
                    "number",
                    "set_value",
                    {"entity_id": panel_id, "value": 65},
                    blocking=True,
                )
            assert float(hass.states.get(panel_id).state) == 50
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert float(hass.states.get(panel_id).state) == 50
            assert entity_state("sensor", "voicemail_unread").attributes["total"] == 3
            assert entity_state("sensor", "voicemail_unread").state == "0"
            cpu = entity_state("sensor", "device_cpu")
            assert cpu.attributes["temperature_c"] == 49.125
            assert cpu.attributes["frequency_mhz"] == 1200
            assert float(hass.states.get(volume_control).state) == 35
            setting.assert_not_awaited()
            await hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": volume_control, "value": 60},
                blocking=True,
            )
            assert setting.await_args.args == (hass, entry, "ring_volume", 60)
            from custom_components.bticino_c3x2 import answering, dnd

            silence = AsyncMock()
            monkeypatch.setattr(dnd, "write_dnd", silence)
            dnd_select = entity_state("select", "do_not_disturb")
            dnd_hours = entity_state("number", "do_not_disturb_duration")
            assert dnd_select.state == "always"
            assert dnd_select.name == "BTicino C3X2 Do not disturb"
            assert dnd_select.attributes["options"] == ["off", "temporary", "always"]
            assert dnd_hours.state == "unavailable"
            assert registry.async_get(dnd_select.entity_id).entity_category is None
            assert registry.async_get(dnd_hours.entity_id).entity_category is None
            await hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": dnd_select.entity_id, "option": "temporary"},
                blocking=True,
            )
            silence.assert_awaited_once_with(hass, entry, 1, 2)
            # A duration is set only with a temporary silence.
            await hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": dnd_hours.entity_id, "value": 5},
                blocking=True,
            )
            silence.assert_awaited_once_with(hass, entry, 1, 2)
            station.read_dnd.return_value = {"mode": 1, "duration": 2, "until": 5}
            await entry.runtime_data.async_full_refresh()
            dnd_hours = hass.states.get(dnd_hours.entity_id)
            assert float(dnd_hours.state) == 2
            assert dnd_hours.attributes["device_class"] == "duration"
            await hass.services.async_call(
                "number",
                "set_value",
                {"entity_id": dnd_hours.entity_id, "value": 5},
                blocking=True,
            )
            assert silence.await_args.args == (hass, entry, 1, 5)
            with pytest.raises(HomeAssistantError):
                await hass.services.async_call(
                    "number",
                    "set_value",
                    {"entity_id": dnd_hours.entity_id, "value": 2.5},
                    blocking=True,
                )
            assert silence.await_count == 2
            stored = AsyncMock()
            monkeypatch.setattr(answering, "write_answering", stored)
            machine = entity_state("switch", "answering_machine")
            assert registry.async_get(machine.entity_id).entity_category is None
            assert machine.state == "on"
            assert machine.name == "BTicino C3X2 Answering machine"
            assert machine.attributes["greeting_message_enabled"] is False
            await hass.services.async_call(
                "switch", "turn_off", {"entity_id": machine.entity_id}, blocking=True
            )
            stored.assert_awaited_once_with(hass, entry, False)
            entrance = registry.async_get(
                registry.async_get_entity_id(
                    "select", api.DOMAIN, f"{status.identity}_ha_entrance_calls"
                )
            )
            assert entrance is None or entrance.entity_category is None
            assert float(hass.states.get(volume_control).state) == 35
            connection_id = registry.async_get_entity_id(
                "binary_sensor", api.DOMAIN, f"{status.identity}_connection"
            )
            assert hass.states.get(connection_id).state == "on"
            assert hass.states.get(connection_id).name == ("BTicino C3X2 Agent")
            dispatch.assert_not_awaited()
            await hass.services.async_call(
                "button", "press", {"entity_id": button_id}, blocking=True
            )
            dispatch.assert_awaited_once_with(hass, entry, target)
            # A module the station renamed reloads the entry, which names its
            # button anew; the entity keeps its id.
            shown = read.return_value
            read.return_value = replace(
                shown, targets=(replace(target, name="Stairs"),)
            )
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            assert hass.states.get(button_id).name == (
                "BTicino C3X2 Staircase light · Stairs"
            )
            assert button_id == "button.bticino_c3x2_staircase_light_hall"
            read.return_value = shown
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            assert hass.states.get(button_id).name == (
                "BTicino C3X2 Staircase light · Hall"
            )
            from custom_components.bticino_c3x2 import device_trigger

            # Without the bus feed the station offers no call events.
            assert not await device_trigger.async_get_triggers(hass, device.id)
            observed = []

            @core.callback
            def record_call(event):
                observed.append(event.data)

            hass.bus.async_listen(api.CALL_EVENT_TOPIC, record_call)
            read.side_effect = api.StationError("cannot_connect")
            await entry.runtime_data.async_refresh()
            assert hass.states.get(entity_id).state == "off"
            assert hass.states.get(button_id).state == "unavailable"
            assert hass.states.get(connection_id).state == "off"
            assert entity_state("binary_sensor", "panel_lit").state == "unavailable"
            read.side_effect = None
            await entry.runtime_data.async_refresh()
            assert (
                hass.states.get(entity_id).attributes["agent_version"]
                == status.agent_version
            )
            assert hass.states.get(connection_id).state == "on"
            read.return_value = api.Status(
                {"capabilities": ["status"]},
                status.identity,
                status.firmware,
                status.agent_version,
            )
            await entry.runtime_data.async_full_refresh()
            assert dr.async_get(hass).async_get(device.id).sw_version == status.firmware
            assert entity_state("sensor", "voicemail_unread").state == "unknown"
            assert entity_state("binary_sensor", "panel_lit").state == "unknown"
            # Feed frames through the entry's one bus subscription in its own task.
            from custom_components.bticino_c3x2 import floor_bus

            frames = asyncio.Queue()
            observed.clear()

            async def subscribe(
                hass, entry, deliver, on_frame, cursor, on_modules, on_session
            ):
                while True:
                    kind, address, received = await frames.get()
                    if kind == "frame":
                        on_session(kind, {"frame": address}, "test-1")
                    else:
                        deliver(kind, address)
                    received.set()

            observe = floor_bus.observe
            monkeypatch.setattr(floor_bus, "observe", subscribe)
            mqtt = replace(
                read.return_value,
                targets=(
                    *read.return_value.targets,
                    api.Target("BNDL", "gate", "Gate", "20#2"),
                ),
                equipment=(api.Target("BNOT", "aux", "Auxiliary", "276"),),
                raw={
                    "capabilities": ["status", "mqtt_call_events", "mqtt_door_events"],
                    "station_address": 47,
                },
            )
            read.return_value = mqtt
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            triggers = await device_trigger.async_get_triggers(hass, device.id)
            # The station's own events; the actuator's is on its own device.
            assert {t["type"] for t in triggers} == {
                "doorbell_pressed",
                "intercom_call",
                "door_unlock_started",
                "stair_light_activated",
            }
            actuator_id = registry.async_get_entity_id(
                "event",
                api.DOMAIN,
                f"{entry.unique_id}_accessory_actuator_276_activation",
            )
            actuator = registry.async_get(actuator_id)
            assert actuator.device_id != device.id
            assert [
                t["type"]
                for t in await device_trigger.async_get_triggers(
                    hass, actuator.device_id
                )
            ] == ["activation_executed"]
            # A call's outcome is its outdoor unit's, not the station's.
            assert (
                registry.async_get_entity_id(
                    "event", api.DOMAIN, f"{status.identity}_call_outcome"
                )
                is None
            )
            assert entity_state("sensor", "active_session").state == "unavailable"
            floor_id = registry.async_get_entity_id(
                "event", api.DOMAIN, f"{entry.unique_id}_floor_bell"
            )
            assert registry.async_get(floor_id).disabled_by == "integration"
            assert hass.states.get(floor_id) is None
            assert entity_state("event", "ring").state == "unavailable"
            for kind, frame in (
                ("ready", None),
                ("frame", "*8*201#1*147##"),
                ("frame", "*8*1#1#4#57*147##"),
                ("frame", "*8*9#1#4*263##"),
            ):
                received = asyncio.Event()
                frames.put_nowait((kind, frame, received))
                await asyncio.wait_for(received.wait(), 2)
            assert entity_state("sensor", "active_session").state == "outdoor_call"
            assert (
                entity_state("sensor", "active_session").attributes["phase"]
                == "ringing"
            )
            for kind in ("doorbell_pressed", "floor_bell_pressed"):
                received = asyncio.Event()
                frames.put_nowait((kind, None, received))
                await asyncio.wait_for(received.wait(), 2)
            await hass.async_block_till_done()
            assert observed == [
                {
                    "type": "doorbell_pressed",
                    "event_type": "ring",
                    "source": "entrance",
                    "device_id": device.id,
                }
            ]
            observed.clear()
            bell = entity_state("event", "ring")
            assert bell.attributes["device_class"] == "doorbell"
            assert bell.attributes["event_type"] == "ring"
            assert bell.attributes["source"] == "entrance"
            assert bell.state not in ("unknown", "unavailable")
            session = entity_state("sensor", "active_session").attributes
            assert (
                session["active_camera"] == "263"
                and session["session_origin"] == "entrance"
            )
            fields = (
                "session_origin",
                "session_duration",
                "active_camera",
                "scs_state",
                "last_answer_source",
            )
            for field in fields:
                assert field in session
                assert (
                    registry.async_get_entity_id(
                        "sensor", api.DOMAIN, f"{entry.unique_id}_{field}"
                    )
                    is None
                )
            entry.runtime_data.feed.sessions.failure("udp_bind_failed", "prepare_offer")
            problem = entity_state("sensor", "active_session")
            assert problem.attributes["last_session_error"] == "udp_bind_failed"
            assert problem.attributes["last_error_stage"] == "prepare_offer"
            assert (
                entity_state("sensor", "active_session").attributes["display_busy"]
                is True
            )
            received = asyncio.Event()
            frames.put_nowait(("frame", "*#8**35*0*0*0##", received))
            await asyncio.wait_for(received.wait(), 2)
            assert entity_state("sensor", "active_session").state == "idle"
            assert (
                entity_state("sensor", "active_session").attributes["active_camera"]
                is None
            )
            assert (
                entity_state("sensor", "active_session").attributes["display_busy"]
                is True
            )
            for _ in range(2):
                received = asyncio.Event()
                frames.put_nowait(("frame", "*8*1#7#2#148*147##", received))
                await asyncio.wait_for(received.wait(), 2)
            await hass.async_block_till_done()
            assert (
                entity_state("sensor", "active_session").attributes["intercom_peer"]
                == "148"
            )
            intercom = {
                "device_id": device.id,
                "type": "intercom_call",
                "direction": "incoming",
                "kind": "external",
                "peer": "148",
            }
            call = entity_state("event", "intercom_call").attributes
            assert call["event_type"] == "incoming" and call["peer"] == "148"
            assert observed.pop() == intercom | {
                "event_type": "incoming",
                "phase": "ringing",
            }
            # The ended call rang at no unit the station has: nothing to report.
            assert not observed
            received = asyncio.Event()
            frames.put_nowait(("frame", "*#8**35*0*0*0##", received))
            await asyncio.wait_for(received.wait(), 2)
            await hass.async_block_till_done()
            # The intercom call's end is the intercom event's, not a call outcome.
            assert observed.pop() == intercom | {
                "event_type": "ended",
                "phase": "ended",
                "reason": "station_idle",
            }
            assert not observed
            pressed = {
                "door_unlock_started": (
                    f"{entry.unique_id}_BNDL_gate_door_event",
                    "opened",
                    {"source": "agent"},
                ),
                "stair_light_activated": (
                    f"{entry.unique_id}_stair_light",
                    "activated",
                    {"source": "service", "address": "11"},
                ),
                "activation_executed": (
                    f"{entry.unique_id}_accessory_actuator_276_activation",
                    "executed",
                    {"source": "station", "address": "276"},
                ),
            }
            for kind, address, source in (
                ("door_unlock_started", "20#2", "agent"),
                ("stair_light_activated", "11", "service"),
                ("activation_executed", "276", "station"),
            ):
                received = asyncio.Event()
                details = {"address": address, "source": source}
                frames.put_nowait((kind, details, received))
                await asyncio.wait_for(received.wait(), 2)
                await hass.async_block_till_done()
                unique_id, event_type, fields = pressed[kind]
                action = registry.async_get(
                    registry.async_get_entity_id("event", api.DOMAIN, unique_id)
                )
                state = hass.states.get(action.entity_id)
                assert state.attributes["event_type"] == event_type
                assert state.attributes["source"] == source
                assert observed.pop() == {
                    "type": kind,
                    "event_type": event_type,
                    "device_id": action.device_id,
                    **fields,
                }
                # A press of a module the station does not have fires nothing.
                received = asyncio.Event()
                frames.put_nowait((kind, details | {"address": "299"}, received))
                await asyncio.wait_for(received.wait(), 2)
                await hass.async_block_till_done()
                assert not observed or kind == "stair_light_activated"
                observed.clear()
            read.side_effect = api.StationError("cannot_connect")
            await entry.runtime_data.async_refresh()
            assert entity_state("event", "stair_light").state == "unavailable"
            # The bus subscription outlived the failed status read: with the
            # next good read the entity reports again, without a new event.
            assert entry.runtime_data.feed.ready
            read.side_effect = None
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            assert entity_state("event", "stair_light").state != "unavailable"
            assert not observed
            assert entity_state("event", "ring").state == bell.state
            # Reconnect with a missed floor press, then receive a fresh one.
            observed.clear()
            replayed = asyncio.Event()
            fresh = asyncio.Event()
            received = asyncio.Event()

            async def events(last):
                await asyncio.sleep(0)
                yield None, "ready", {"broker": True, "last": 2, "epoch": "demo"}
                frame = {"frame": "*8*1#13#2*201##"}
                yield 2, "frame", frame
                replayed.set()
                await fresh.wait()
                yield 3, "frame", frame
                received.set()
                await asyncio.Event().wait()

            async def reconnect(
                hass, entry, deliver, on_frame, cursor, on_modules, on_session
            ):
                cursor["number"] = 1
                await observe(
                    hass, entry, deliver, on_frame, cursor, on_modules, on_session
                )

            client = SimpleNamespace(events=events)
            monkeypatch.setattr(floor_bus, "verified", AsyncMock(return_value=client))
            monkeypatch.setattr(floor_bus, "observe", reconnect)
            registry.async_update_entity(floor_id, disabled_by=None)
            await hass.config_entries.async_reload(entry.entry_id)
            await asyncio.wait_for(replayed.wait(), 2)
            await hass.async_block_till_done()
            assert hass.states.get(floor_id).state == "unknown"
            assert not observed
            assert "floor_bell_pressed" in {
                t["type"]
                for t in await device_trigger.async_get_triggers(hass, device.id)
            }
            monkeypatch.setattr(floor_bus, "observe", subscribe)
            fresh.set()
            await asyncio.wait_for(received.wait(), 2)
            await hass.async_block_till_done()
            floor = hass.states.get(floor_id)
            assert floor.attributes["device_class"] == "doorbell"
            assert floor.attributes["event_type"] == "ring"
            assert "camera_entity_id" not in floor.attributes
            assert "call_id" not in floor.attributes
            assert entity_state("event", "ring").state == bell.state
            assert [e["type"] for e in observed] == ["floor_bell_pressed"]
            read.return_value = status
            read.side_effect = api.StationError("invalid_auth")
            await entry.runtime_data.async_refresh()
            await hass.async_block_till_done()
            (reauth,) = entry.async_get_active_flows(hass, {"reauth"})
            read.side_effect = None
            result = await hass.config_entries.flow.async_configure(
                reauth["flow_id"], {"password": "updated"}
            )
            assert result["reason"] == "reauth_successful"
            await hass.async_block_till_done()
            assert entry.data["host_key"] == "fixture"
            assert entry.data["password"] == "updated"
            assert entry.state is config_entries.ConfigEntryState.LOADED
            # The station's video messages are browsed whenever it has them.
            read.return_value = replace(
                status, raw={"capabilities": ["status", "recording_archive"]}
            )
            await entry.runtime_data.async_refresh()
            assert "camera" not in entry.runtime_data.platforms
            playback_url, login = await check_media_browser(hass, entry, monkeypatch)
            read.return_value = status
            await entry.runtime_data.async_refresh()
            # Without the archive the address leads nowhere.
            req = make_mocked_request(
                "GET", playback_url, headers=login, app=hass.http.app
            )
            with pytest.raises(web.HTTPNotFound):
                await hass.http.app._handle(req)
            await check_entrance_video(hass, entry, read, monkeypatch)
            from custom_components.bticino_c3x2 import button as panel_button

            with monkeypatch.context() as patch:
                patch.setattr(panel_button, "BINARY", Path(__file__))
                patch.setattr(panel_button, "smart_home_configured", lambda *_: True)
                panel = SimpleNamespace(
                    start=lambda: None, close=AsyncMock(), notify=AsyncMock()
                )
                patch.setattr(panel_button, "PanelSession", lambda *_: panel)
                assert await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                notice = registry.async_get_entity_id(
                    "notify", api.DOMAIN, f"{entry.unique_id}_panel_notice"
                )
                assert notice and hass.states.get(notice)
                await hass.services.async_call(
                    "notify",
                    "send_message",
                    {"entity_id": notice, "message": "Hello"},
                    blocking=True,
                )
                panel.notify.assert_awaited_once_with("Hello", True)
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            removal = AsyncMock(return_value=True)
            monkeypatch.setattr(bticino_c3x2.device_installer, "remove", removal)
            menu = await hass.config_entries.options.async_init(entry.entry_id)
            configure = hass.config_entries.options.async_configure
            await configure(menu["flow_id"], {"next_step_id": "system"})
            await configure(menu["flow_id"], {"next_step_id": "stop_ram"})
            assert (await configure(menu["flow_id"], {}))["step_id"] == "system"
            confirm = await configure(menu["flow_id"], {"next_step_id": "stop_ram"})
            assert confirm["step_id"] == "stop_ram"
            removal.assert_not_awaited()
            stopped = await configure(menu["flow_id"], {"confirm_stop": True})
            assert stopped["reason"] == "ram_stopped"
            assert entry.disabled_by == config_entries.ConfigEntryDisabler.USER
            assert entry.state is config_entries.ConfigEntryState.NOT_LOADED
            removal.assert_awaited_once_with(hass, entry.data, entry.unique_id)
            removal.reset_mock()
            await hass.config_entries.async_remove(entry.entry_id)
            removal.assert_awaited_once()
        finally:
            await hass.async_stop()
            await hass.async_block_till_done()

    async def run():
        task = asyncio.create_task(exercise())
        async with asyncio.timeout(20):
            while not task.done():
                await asyncio.sleep(0.05)
            await task

    asyncio.run(run())


def _page(data, key):
    return next(row[key] for row in data["pages"] if key in row)
