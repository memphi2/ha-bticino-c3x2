"""HA camera capabilities and the lifetime of a browser microphone."""

import asyncio
from types import SimpleNamespace

from homeassistant.components.camera import entity
from test_viewer import Microphone, scene, spoken, tone, watch

from custom_components.bticino_c3x2 import camera, door_rtc
from custom_components.bticino_c3x2.call_registry import view_unit
from custom_components.bticino_c3x2.door_audio import Bridge


def outdoor_camera(station):
    unit = view_unit(station.entry)
    station.coordinator.units = SimpleNamespace(loaded=False, unit=lambda key: unit)
    cam = camera.UnitCamera(station.entry, unit)
    cam.entity_id = "camera.outdoor"
    cam.hass = station.hass
    return cam


def test_camera_labs_feature_requires_an_entrance_and_stream(monkeypatch):
    async def run():
        station, _, _ = scene(monkeypatch)
        unit = outdoor_camera(station)
        monkeypatch.setattr(camera, "tvcc_device", lambda *args: {})
        cctv = camera.TvccCamera(station.entry, view_unit(station.entry))
        cctv.hass = station.hass
        monkeypatch.setattr(cctv, "_viewable", lambda: True)

        def enabled(hass, domain, name):
            assert (hass, domain, name) == (station.hass, "camera", "two_way_audio")
            return active

        monkeypatch.setattr(entity, "async_is_preview_feature_enabled", enabled)
        for active in (False, True):
            assert station.camera_capabilities.two_way_audio is active
            assert unit.camera_capabilities.two_way_audio is active
            assert not cctv.camera_capabilities.two_way_audio
        station.coordinator.last_update_success = False
        assert not unit.camera_capabilities.two_way_audio

    asyncio.run(run())


def test_outdoor_camera_close_releases_voice_synchronously(monkeypatch):
    async def run():
        station, stream, entrance = scene(monkeypatch)
        unit = outdoor_camera(station)
        browser, _, video = await watch(unit, "front", Microphone())
        try:
            async with asyncio.timeout(10):
                await video.receiver.track.recv()
                await spoken(stream)
            assert stream.speaker is unit._viewers["front"]
            bridge = stream.peer.bridge
            bridge.push(tone(750, 0))
            unit.close_webrtc_session("front")
            assert stream.speaker is None and bridge.frames.empty()
            await asyncio.wait_for(entrance.ended.wait(), 8)
        finally:
            unit.close_webrtc_session("front")
            await browser.close()

    asyncio.run(run())


def test_browser_microphone_cannot_follow_a_replaced_peer(monkeypatch):
    async def run():
        _, stream, _ = scene(monkeypatch)
        viewer = camera.Viewer(door_rtc, stream, may_talk=True)
        stream._set("view")
        stream.answered = True
        old = viewer._audio_peer = stream.peer = SimpleNamespace(bridge=Bridge())
        new = SimpleNamespace(bridge=Bridge())
        stream.voice(viewer, tone(750, 0))
        assert stream.speaker is viewer

        async def recv():
            stream.peer = new
            new.bridge.push(tone(500, 0))
            return tone(750, 0)

        try:
            await asyncio.wait_for(viewer._microphone(SimpleNamespace(recv=recv)), 1)
            assert stream.speaker is None
            assert new.bridge.frames.qsize() == 1
            assert old.bridge.frames.qsize() == 1
        finally:
            await viewer.close()

    asyncio.run(run())


def test_audio_does_not_bind_after_peer_switch_during_negotiation(monkeypatch):
    async def run():
        _, stream, _ = scene(monkeypatch)
        viewer = camera.Viewer(door_rtc, stream, may_talk=True)
        viewer._first = asyncio.get_running_loop().create_future()
        viewer._first.set_result(b"picture")
        viewer._picture_peer = object()
        stream.peer = object()
        await viewer._start()
        assert viewer.closed and viewer._audio_peer is None
        await viewer.close()

    asyncio.run(run())
