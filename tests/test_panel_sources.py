"""Camera provider selection with local media and isolated peers."""

import asyncio
import io
import re
from itertools import pairwise
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import av
import pytest
from homeassistant.components.camera.webrtc import WebRTCClientConfiguration
from test_panel_camera import view
from test_panel_sound import clip
from test_panel_talk import audio_sections

from custom_components.bticino_c3x2 import panel_camera as cam
from custom_components.bticino_c3x2 import panel_rtc


def fragmented(path):
    data = io.BytesIO()
    with (
        av.open(path) as source,
        av.open(
            data,
            "w",
            format="mp4",
            options={
                "movflags": "frag_keyframe+empty_moov+default_base_moof",
                "frag_duration": "200000",
            },
        ) as output,
    ):
        tracks = {t.index: output.add_stream_from_template(t) for t in source.streams}
        for item in source.demux():
            if item.dts is not None:
                item.stream = tracks[item.stream.index]
                output.mux(item)
    buf = data.getvalue()
    offsets = [m.start() - 4 for m in re.finditer(b"moof", buf)] + [len(buf)]
    assert len(offsets) > 2
    return NS(
        init=buf[: offsets[0]],
        parts=[NS(data=buf[a:b]) for a, b in pairwise(offsets)],
        sequence=1,
        stream_id=1,
        complete=True,
    )


def test_shared_stream_parts(monkeypatch, tmp_path):
    segment = fragmented(clip(tmp_path))

    async def run():
        handler = view({})
        handler.hass.config.components.add("stream")
        handler.task = asyncio.current_task()
        handler.report = {"packets_forwarded": 0}
        sound = NS(listening=True, offer=Mock())

        async def finish(timeout):
            handler.failed.set()
            return True

        output = NS(last_segment=segment, idle_timer=Mock(), part_recv=finish)
        stream = NS(
            add_provider=Mock(return_value=output),
            start=AsyncMock(),
            outputs=lambda: {"hls": output},
        )
        entity = NS(
            camera_capabilities=NS(frontend_stream_types={"hls"}), stream=stream
        )
        monkeypatch.setattr(cam.camera, "get_camera_from_entity_id", lambda *_: entity)
        await handler._stream(48, "camera.x", sound)
        assert handler.report["packets_forwarded"] == 5
        assert sound.offer.called
        assert output.idle_timer.awake.call_count == len(segment.parts)
        stream.add_provider.assert_called_once_with("hls")

    asyncio.run(run())


@pytest.mark.parametrize(
    "enabled,accepted,codec",
    [(True, True, "H264"), (True, False, "VP8"), (False, True, "H264")],
)
def test_native_rtc(monkeypatch, enabled, accepted, codec):
    from aiortc import AudioStreamTrack, RTCRtpSender, VideoStreamTrack

    async def run():
        handler = view({})
        handler.task = asyncio.current_task()
        handler.talk = Mock()
        sound = NS(listening=True, offer=Mock(), found=Mock())
        peer = panel_rtc.door_rtc.new_peer()

        async def answer(sdp, session, send):
            assert audio_sections(sdp) == ["sendrecv" if enabled else "recvonly"]
            video = peer.addTransceiver(VideoStreamTrack(), direction="sendonly")
            video.setCodecPreferences(
                [
                    c
                    for c in RTCRtpSender.getCapabilities("video").codecs
                    if c.mimeType == "video/" + codec
                ]
            )
            peer.addTransceiver(
                AudioStreamTrack(), direction="sendrecv" if accepted else "sendonly"
            )
            await peer.setRemoteDescription(
                panel_rtc.door_rtc.RTCSessionDescription(sdp, "offer")
            )
            await peer.setLocalDescription(await peer.createAnswer())
            send(panel_rtc.WebRTCAnswer(peer.localDescription.sdp))

        entity = NS(
            camera_capabilities=NS(
                frontend_stream_types={"web_rtc"}, two_way_audio=enabled
            ),
            async_get_webrtc_client_configuration=WebRTCClientConfiguration,
            async_handle_async_webrtc_offer=answer,
            close_webrtc_session=Mock(),
        )
        monkeypatch.setattr(cam.camera, "get_camera_from_entity_id", lambda *_: entity)

        async def picture(packet):
            assert packet.startswith(b"%48 H " if codec == "H264" else b"%48 J ")
            if sound.offer.called:
                handler.failed.set()

        handler.send = picture
        try:
            async with asyncio.timeout(6):
                await handler._stream(48, "camera.x", sound)
            assert handler.talk.offer.called == (enabled and accepted)
            assert sound.offer.called
            entity.close_webrtc_session.assert_called_once()
        finally:
            await peer.close()

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["rejected", "cancelled", "playing", "taken"])
def test_provider_change_before_first_picture_only(monkeypatch, reason):
    async def run():
        handler = view({})
        handler.report = {"packets_forwarded": 0}
        handler.hass.config.components.add("stream")
        handler.talk = Mock()
        entity = NS(
            camera_capabilities=NS(
                frontend_stream_types={"web_rtc", "hls"}, two_way_audio=True
            ),
            stream=None,
        )
        monkeypatch.setattr(cam.camera, "get_camera_from_entity_id", lambda *_: entity)
        handler._source = AsyncMock()

        async def receive(*args, **kwargs):
            if reason == "playing":
                handler.report["packets_forwarded"] = 1
            if reason == "cancelled":
                handler.failed.set()
            if reason == "taken":
                raise cam.CameraClosed("view_taken_over")
            raise ConnectionError

        monkeypatch.setattr(panel_rtc, "receive", receive)
        if reason == "rejected":
            await handler._stream(48, "camera.x", None)
            handler._source.assert_awaited_once()
        else:
            with pytest.raises(ConnectionError):
                await handler._stream(48, "camera.x", None)
            handler._source.assert_not_awaited()

    asyncio.run(run())


def test_playlist_uses_shared_provider_without_sending_url(monkeypatch):
    async def run():
        handler = view({})
        handler.hass.config.components.add("stream")
        entity = NS(
            camera_capabilities=NS(frontend_stream_types={"hls"}),
            stream=None,
            async_create_stream=AsyncMock(return_value=object()),
        )
        monkeypatch.setattr(cam.camera, "get_camera_from_entity_id", lambda *_: entity)
        monkeypatch.setattr(
            cam.camera,
            "async_get_stream_source",
            AsyncMock(return_value="https://example.invalid/cam.m3u8?secret=hidden"),
        )
        play = AsyncMock()
        monkeypatch.setattr(cam.panel_hls, "play", play)
        await handler._stream(48, "camera.x", None)
        play.assert_awaited_once_with(
            handler, entity.async_create_stream.return_value, 48, None
        )
        handler.writer.write.assert_not_called()

    asyncio.run(run())


def test_stalled_shared_provider_tries_direct_once(monkeypatch):
    async def run():
        handler = view({})
        handler.report = {"packets_forwarded": 0}
        handler.hass.config.components.add("stream")
        output = NS(last_segment=None, part_recv=AsyncMock(return_value=False))
        stream = NS(
            outputs=lambda: {"hls": output},
            add_provider=Mock(return_value=output),
            start=AsyncMock(),
        )
        entity = NS(
            camera_capabilities=NS(frontend_stream_types={"hls"}), stream=stream
        )
        monkeypatch.setattr(cam.camera, "get_camera_from_entity_id", lambda *_: entity)
        source = "https://example.invalid/live.m3u8"
        monkeypatch.setattr(
            cam.camera, "async_get_stream_source", AsyncMock(return_value=source)
        )
        handler._forward = AsyncMock()
        await handler._stream(48, "camera.x", None)
        handler._forward.assert_awaited_once_with(
            48, "camera.x", source, resize=True, sound=None
        )
        stream.start.assert_awaited_once()
        assert handler.report["transport"] == "direct"

    asyncio.run(run())


def test_the_desktop_panel_run_imports():
    import importlib

    assert importlib.import_module("panel.check_live").exercise
