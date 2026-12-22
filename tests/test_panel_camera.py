"""Camera selection, isolation and playback with synthetic sources."""

import asyncio
import io
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.camera.const import DATA_COMPONENT
from PIL import Image

from custom_components.bticino_c3x2 import panel_camera as cam
from custom_components.bticino_c3x2.smart_home import selection


def test_camera_selection():
    assert selection({"favorites": ["camera.x"]}) == {"favorites": ["camera.x"]}
    for ids in (
        ["sensor.outside"],
        ["camera.x"] * 2,
        [f"camera.c{i}" for i in range(17)],
    ):
        with pytest.raises(ValueError):
            selection({"cameras": ids})
    for settings in (
        {"mode": "bad"},
        {"interval": 1},
        {"primary": "camera.x"},
        {"primary": "camera.x", "alternate": "camera.x"},
        {"url": "secret"},
    ):
        with pytest.raises(ValueError):
            cam.validate(settings)
    for source in ("file:///tmp/test", "pipe:1", "concat:http://example.com"):
        with pytest.raises(ValueError):
            next(cam.demux(source, 1, Event()))


def sample():
    buf = io.BytesIO()
    Image.new("RGB", (800, 400), (0, 10, 40)).save(buf, "PNG")
    return SimpleNamespace(content=buf.getvalue())


@pytest.mark.parametrize("expanded,size", [(False, (360, 180)), (True, (960, 480))])
def test_stills_are_sent_as_baseline_jpeg(expanded, size):
    content = io.BytesIO()
    Image.new("RGB", (1600, 800), (0, 10, 40)).save(content, "PNG")
    head, jpeg = cam.still(48, content.getvalue(), expanded).split(b"\n", 1)
    assert head == f"%48 P {size[0]} {size[1]} 0 {len(jpeg)}".encode()
    with Image.open(io.BytesIO(jpeg)) as image:
        assert image.format == "JPEG" and image.size == size
        assert image.mode == "RGB" and not image.info.get("progressive")
        red, green, blue = image.getpixel((size[0] // 2, size[1] // 2))
        assert abs(red) <= 3 and abs(green - 10) <= 3 and abs(blue - 40) <= 3
    # A fraction of the raw pixels crosses the station link.
    assert len(jpeg) < size[0] * size[1] // 20


@pytest.mark.parametrize("expanded", [False, True])
def test_the_panel_decodes_the_stills_ha_sends(expanded):
    import os
    import subprocess
    from pathlib import Path

    binary = (
        Path(os.environ.get("C3X2_PANEL_CACHE", Path.home() / ".cache/c3x2-panel"))
        / "build/9.6.1/host/c3x2-panel-dev"
    )
    if not binary.is_file():
        pytest.skip("Build the host panel with make -C panel dev first")
    source = Image.new("RGB", (1600, 900), (220, 30, 20))
    source.paste((20, 40, 230), (800, 0, 1600, 900))
    content = io.BytesIO()
    source.save(content, "PNG")
    head, jpeg = cam.still(5, content.getvalue(), expanded).split(b"\n", 1)
    w, h = head.split()[2:4]

    def decode(data, width=w):
        return subprocess.run(
            [binary, "--still", width, h], input=data, capture_output=True, check=False
        )

    done = decode(jpeg)
    assert done.returncode == 0
    with (
        Image.open(io.BytesIO(done.stdout)) as panel,
        Image.open(io.BytesIO(jpeg)) as reference,
    ):
        assert panel.size == reference.size == (int(w), int(h))
        middle = panel.width // 2
        for x in (4, middle - 20, middle + 20, panel.width - 4):
            for y in (4, panel.height // 2, panel.height - 4):
                expected = reference.getpixel((x, y))
                actual = panel.getpixel((x, y))
                assert all(abs(a - b) <= 4 for a, b in zip(actual, expected))
    # A cut-off picture or a size other than announced shows no image.
    assert decode(jpeg[: len(jpeg) // 2]).returncode == 1
    assert decode(jpeg, str(int(w) + 16)).returncode == 1
    assert decode(b"not a picture").returncode == 1


def view(settings):
    loop = asyncio.get_running_loop()
    hass = SimpleNamespace(
        data={
            DATA_COMPONENT: SimpleNamespace(
                get_entity=lambda key: SimpleNamespace(is_on=True)
            )
        },
        config=SimpleNamespace(components=set()),
        states={"camera.x": SimpleNamespace(state="idle")},
        async_add_executor_job=lambda f, *args: loop.run_in_executor(None, f, *args),
    )
    writer = SimpleNamespace(write=Mock(), drain=AsyncMock())
    handler = cam.CameraView(
        hass, SimpleNamespace(options={cam.OPTION: settings}), writer
    )
    handler.platform = Mock(return_value="generic")
    # The stand-in hass has no registry: a camera with one stream entity.
    handler._lower_streams = Mock(return_value=[])
    return handler


async def wait_for_write(handler):
    async with asyncio.timeout(2):
        while not handler.writer.write.called:
            await asyncio.sleep(0.01)
    return handler.writer.write.call_args.args[0]


def test_preview_and_local_exclusion(monkeypatch):
    async def run():
        snapshot = AsyncMock(return_value=sample())
        source = AsyncMock(return_value=None)
        monkeypatch.setattr(cam.camera, "async_get_image", snapshot)
        monkeypatch.setattr(cam.camera, "async_get_stream_source", source)
        handler = view({})
        handler.select({48: "camera.x"}, -1)
        assert not handler.task
        handler.settings = {"interval": 5}
        handler.platform.return_value = "bticino_c3x2"
        handler.select({48: "camera.x"}, -1)
        assert handler.task is None and not handler.jobs
        snapshot.assert_not_awaited()
        handler.select({48: "camera.x"}, 48)
        assert (await wait_for_write(handler)).startswith(b"%48 P")
        source.assert_not_awaited()
        await handler.close()
        assert not handler.jobs

    asyncio.run(run())


def test_stream_switch_and_cleanup(monkeypatch):
    async def run():
        closed = Event()

        def fake(source, index, stop, *, verify_ssl, resize, sound):
            assert resize
            assert verify_ssl is True
            assert sound is handler.sound and sound.index == index
            try:
                yield cam.packet(index, "H", 320, 192, b"data")
                stop.wait(1)
            finally:
                closed.set()

        monkeypatch.setattr(cam, "demux", fake)
        source = AsyncMock(return_value="rtsp://example.invalid/path")
        monkeypatch.setattr(cam.camera, "async_get_stream_source", source)
        handler = view({"primary": "camera.x", "alternate": "camera.low"})
        handler.select({48: "camera.x"}, 48)
        assert await wait_for_write(handler) == b"%48 H 320 192 0 4\ndata"
        source.assert_awaited_once_with(handler.hass, "camera.low")
        handler.select({0: "sensor.x"}, -1)
        await handler.close()
        assert closed.is_set()

    asyncio.run(run())


@pytest.mark.parametrize(
    "mode,expected", [("auto", b"%48 P"), ("stream", b"%48 E"), ("still", b"%48 P")]
)
def test_playback_policy(monkeypatch, mode, expected):
    async def run():
        snapshot = AsyncMock(return_value=sample())
        source = AsyncMock(side_effect=TimeoutError)
        monkeypatch.setattr(cam.camera, "async_get_image", snapshot)
        monkeypatch.setattr(cam.camera, "async_get_stream_source", source)
        handler = view({"mode": mode})
        handler.select({48: "camera.x"}, 48)
        assert (await wait_for_write(handler)).startswith(expected)
        assert snapshot.await_count == int(mode != "stream")
        assert source.await_count == int(mode != "still")
        await handler.close()

    asyncio.run(run())


def test_cached_doorbell_preview_before_live(monkeypatch):
    async def run():
        handler = view({})
        handler.platform.return_value = "bticino_c300x"
        row = SimpleNamespace(translation_key="doorbell_camera")
        monkeypatch.setattr(
            cam.er, "async_get", lambda hass: SimpleNamespace(async_get=lambda key: row)
        )
        snapshot = AsyncMock(return_value=sample())
        monkeypatch.setattr(cam.camera, "async_get_image", snapshot)
        handler.stream = AsyncMock(side_effect=TimeoutError)
        handler.select({48: "camera.x"}, -1)
        await asyncio.wait_for(handler.task, 2)
        assert handler.writer.write.call_args.args[0].startswith(b"%48 P")
        snapshot.assert_awaited_once()
        handler.stream.assert_not_awaited()
        handler.select({48: "camera.x"}, 48)
        await asyncio.wait_for(handler.task, 2)
        assert handler.writer.write.call_args.args[0].startswith(b"%48 E")
        snapshot.assert_awaited_once()
        handler.stream.assert_awaited_once_with(48, "camera.x")
        await handler.close()
        row.translation_key = "other"
        handler.select({48: "camera.x"}, -1)
        assert handler.task is None

    asyncio.run(run())


def test_rtsp_only_requests_video(monkeypatch):
    opened = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(cam.av, "open", opened)
    with pytest.raises(TimeoutError):
        next(cam.demux("rtsp://example.invalid/live", 48, Event()))
    assert opened.call_args.kwargs["options"]["allowed_media_types"] == "video"


def test_c300x_uses_camera_offer_and_closes_on_refusal(monkeypatch):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        handler = view({})
        handler.platform.return_value = "bticino_c300x"
        camera = Mock()

        async def reject(sdp, session, send):
            assert "m=video" in sdp and "a=recvonly" in sdp
            assert sdp.index("m=video") < sdp.index("m=audio")
            assert sdp.count("a=recvonly") == 2
            assert "a=sendrecv" not in sdp and "a=sendonly" not in sdp
            send(panel_rtc.WebRTCError("failed", "private details"))

        camera.async_handle_async_webrtc_offer = AsyncMock(side_effect=reject)
        monkeypatch.setattr(
            cam.camera, "get_camera_from_entity_id", lambda hass, key: camera
        )
        direct = AsyncMock()
        monkeypatch.setattr(cam.camera, "async_get_stream_source", direct)
        with pytest.raises(ConnectionError, match="rejected"):
            await handler.stream(48, "camera.x")
        direct.assert_not_awaited()
        camera.close_webrtc_session.assert_called_once_with(
            camera.async_handle_async_webrtc_offer.call_args.args[1]
        )

    asyncio.run(run())


def test_panel_rtc_receives_h264():
    from aiortc import AudioStreamTrack, VideoStreamTrack

    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        peer = panel_rtc.door_rtc.new_peer()
        stop = asyncio.Event()

        async def answer(sdp, session, send):
            await peer.setRemoteDescription(
                panel_rtc.door_rtc.RTCSessionDescription(sdp, "offer")
            )
            peer.addTrack(VideoStreamTrack())
            peer.addTrack(AudioStreamTrack())
            await peer.setLocalDescription(await peer.createAnswer())
            send(panel_rtc.WebRTCAnswer(peer.localDescription.sdp))

        camera = SimpleNamespace(
            async_handle_async_webrtc_offer=answer, close_webrtc_session=Mock()
        )
        frames = []

        async def sink(data):
            frames.append(data)
            if len(frames) == 3:
                stop.set()

        try:
            async with asyncio.timeout(8):
                await panel_rtc.receive(camera, 48, sink, stop)
            assert len(frames) == 3
            assert frames[0].startswith(b"%48 H ")
            camera.close_webrtc_session.assert_called_once()
        finally:
            await peer.close()

    asyncio.run(run())


def test_cancel_panel_offer_closes_session():
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        opened = asyncio.Event()
        sessions = []

        async def offer(sdp, session, send):
            sessions.append(session)
            opened.set()
            await asyncio.Future()

        entity = SimpleNamespace(
            async_handle_async_webrtc_offer=offer, close_webrtc_session=Mock()
        )
        task = asyncio.create_task(
            panel_rtc.receive(entity, 48, AsyncMock(), asyncio.Event())
        )
        await asyncio.wait_for(opened.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        entity.close_webrtc_session.assert_called_once_with(sessions[0])

    asyncio.run(run())


def test_panel_audio_does_not_accumulate():
    from custom_components.bticino_c3x2 import panel_rtc

    muted = panel_rtc._Audio()
    for _ in range(500):
        muted.put((object(), b"audio"))
    assert muted.empty()
    muted.put(None)
    assert muted.get_nowait() is None


def encoded_picture():
    import av

    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height = 640, 360
    encoder.pix_fmt = "yuv420p"
    encoder.options = {"tune": "zerolatency"}
    frame = av.VideoFrame(640, 360, "yuv420p")
    for plane in frame.planes:
        plane.update(bytes(plane.buffer_size))
    return b"".join(bytes(p) for p in encoder.encode(frame) + encoder.encode(None))


def test_split_rtc_headers():
    import re
    from base64 import b64encode

    from custom_components.bticino_c3x2.panel_rtc import _Start

    data = encoded_picture()
    units = re.split(rb"\x00\x00\x00?\x01", data)[1:]
    sps, pps = [n for n in units if n[0] & 31 in (7, 8)]
    idr = b"".join(b"\0\0\1" + n for n in units if n[0] & 31 == 5)
    start = _Start()
    assert start.picture(idr) is None
    assert start.picture(b"\0\0\1" + sps) is None
    assert start.picture(b"\0\0\1" + pps) is None
    size, video = start.picture(idr)
    assert size[:2] == (640, 352)
    assert video.endswith(idr)
    other = _Start()
    headers = ",".join(b64encode(n).decode() for n in [sps, pps])
    other.from_answer("a=fmtp:96 packetization-mode=1;sprop-parameter-sets=" + headers)
    assert other.picture(idr) == (size, video)


def test_second_station_video(monkeypatch):
    from custom_components.bticino_c3x2.camera import EntranceStream
    from custom_components.bticino_c3x2.panel_session import PanelSession

    async def run():
        handler = view({})
        handler.mapping = {48: "camera.x"}
        handler.entry.entry_id = "local"
        handler.entry.unique_id = "first"
        handler.entry.runtime_data = SimpleNamespace(
            data=SimpleNamespace(identity="first")
        )
        row = SimpleNamespace(platform="bticino_c3x2", config_entry_id="remote")
        remote = SimpleNamespace(domain=row.platform, unique_id="second")
        handler.platform.return_value = row.platform
        handler.hass.config_entries = SimpleNamespace(async_get_entry=lambda _: remote)
        monkeypatch.setattr(
            cam.er, "async_get", lambda _: SimpleNamespace(async_get=lambda _: row)
        )
        entity = EntranceStream()
        entity.entry = remote
        entity._active = lambda: True
        entity._stream_unit = "selected"
        events = []
        data = encoded_picture()

        async def watch(unit):
            events.append(unit)
            try:
                yield data
                await asyncio.Event().wait()
            finally:
                events.append("closed")

        entity.coordinator = SimpleNamespace(
            data=SimpleNamespace(identity="second"),
            door_stream=SimpleNamespace(watch=watch, peer=None, kind="view"),
        )
        monkeypatch.setattr(cam.camera, "get_camera_from_entity_id", lambda *_: entity)
        for key in (None, "first"):
            remote.unique_id = key
            assert not PanelSession._needs_handover(handler, 48)
            assert not [p async for p in entity.panel_pictures(handler.entry)]
        remote.unique_id = "second"
        row.config_entry_id = "local"
        assert not PanelSession._needs_handover(handler, 48)
        row.config_entry_id = "remote"
        assert PanelSession._needs_handover(handler, 48)
        assert events == []
        handler.select(handler.mapping, 48)
        try:
            packet = await wait_for_write(handler)
            assert packet.startswith(b"%48 H 640 352 ")
            assert packet.endswith(data)
        finally:
            await handler.close()
        assert events == ["selected", "closed"]

    asyncio.run(run())


def test_unchanged_thumbnail_skips_conversion(monkeypatch):
    content = sample().content
    digest, first = cam.changed_still(48, content, False, None)
    assert first.startswith(b"%48 P")
    render = Mock(wraps=cam.still)
    monkeypatch.setattr(cam, "still", render)
    assert cam.changed_still(48, content, False, digest) == (digest, None)
    render.assert_not_called()
    assert cam.changed_still(48, content, False, None)[1] == first


def test_image_entity_no_stream(monkeypatch):
    async def run():
        handler = view({"mode": "stream"})
        handler.hass.states["image.test"] = SimpleNamespace(state="ready")
        handler.stream = AsyncMock()
        fetch = AsyncMock(return_value=sample())
        monkeypatch.setattr(cam.ha_image, "async_get_image", fetch)
        for detail in (-1, 48):
            handler.writer.write.reset_mock()
            handler.select({48: "image.test"}, detail)
            assert (await wait_for_write(handler)).startswith(b"%48 P")
            await handler.close()
        assert fetch.await_count == 2
        handler.stream.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("queue", "decoder_queue"),
        ("short", "decoder_short"),
        ("stall", "decoder_stall"),
        ("eof", "decoder_eof"),
        ("unknown", "decoder_failed"),
        ("", "decoder_failed"),
    ],
)
def test_first_stream_stop_reason_survives_cleanup(code, expected):
    async def run():
        handler = view({"mode": "stream"})

        async def decoder(index, key):
            await handler.send(cam.packet(index, "H", 320, 240, b"demo"))
            handler.decoder_failed(code)

        handler.stream = decoder
        handler.select({48: "camera.x"}, 48)
        await asyncio.wait_for(handler.task, 2)
        handler.ended("navigation")
        await handler.close()
        assert handler.report["end"] == expected
        assert handler.report["packets_forwarded"] == 1
        assert "camera.x" not in repr(handler.report)

    asyncio.run(run())


@pytest.mark.parametrize("verify,expected", [(True, "1"), (False, "0"), (None, "1")])
def test_rtsps_uses_only_explicit_entity_tls_option(monkeypatch, verify, expected):
    async def run():
        handler = view({})
        handler.platform.return_value = "unifiprotect"
        monkeypatch.setattr(
            cam.camera,
            "async_get_stream_source",
            AsyncMock(return_value="rtsps://example.invalid/live"),
        )
        entity = SimpleNamespace(
            stream_options={} if verify is None else {"verify_ssl": verify}
        )
        monkeypatch.setattr(
            cam.camera, "get_camera_from_entity_id", Mock(return_value=entity)
        )
        opened = Mock(side_effect=TimeoutError)
        monkeypatch.setattr(cam.av, "open", opened)
        with pytest.raises(TimeoutError):
            await handler.stream(48, "camera.x")
        opened.assert_called_once()
        opts = opened.call_args.kwargs["options"]
        # A live view may listen, so its session also carries the sound.
        assert opts["tls_verify"] == expected and "allowed_media_types" not in opts

    asyncio.run(run())


@pytest.mark.parametrize("codec,types", [("H", (7, 8)), ("V", (64, 66, 68))])
def test_parameter_sets_from_rtsp(codec, types):
    prefix = b"\0\0\0\1"
    extra = b"".join(prefix + bytes([kind]) + b"x" for kind in types)
    picture = prefix + b"\x65frame"
    assert cam._decoder_headers(codec, extra, picture) == extra
    assert cam._decoder_headers(codec, extra, extra + picture) == b""
    assert cam._decoder_headers(codec, None, picture) == b""
    assert cam._decoder_headers(codec, b"\1avcc", picture) == b""


def test_unifi_overview_once_then_live_without_still_fallback(monkeypatch):
    async def run():
        handler = view({})
        handler.platform.return_value = "unifiprotect"
        snapshot = AsyncMock(return_value=sample())
        monkeypatch.setattr(cam.camera, "async_get_image", snapshot)
        handler.stream = AsyncMock(
            side_effect=cam.CameraClosed("unsupported_resolution")
        )
        handler.select({48: "camera.x"}, -1)
        await asyncio.wait_for(handler.task, 2)
        assert handler.writer.write.call_args.args[0].startswith(b"%48 P")
        handler.stream.assert_not_awaited()
        handler.select({48: "camera.x"}, 48)
        await asyncio.wait_for(handler.task, 2)
        snapshot.assert_awaited_once()
        handler.stream.assert_awaited_once_with(48, "camera.x")
        assert handler.writer.write.call_args.args[0] == b"%48 E 0 0 2 0\n"
        assert handler.report["end"] == "unsupported_resolution"
        await handler.close()

    asyncio.run(run())


def test_protect_lower_stream_only_for_same_main_camera(monkeypatch):
    async def run():
        handler = view({})
        handler.platform.return_value = "unifiprotect"
        rows = {}
        entities = {}
        for name in ("x", "low", "other", "package", "disabled", "foreign", "unknown"):
            key = "camera." + name
            rows[key] = SimpleNamespace(
                entity_id=key,
                domain="camera",
                platform="unifiprotect",
                config_entry_id="other" if name == "foreign" else "entry",
                disabled_by="user" if name == "disabled" else None,
                device_id="other" if name == "other" else "device",
            )
            entities[key] = SimpleNamespace(_is_package=name == "package")
            handler.hass.states[key] = SimpleNamespace(
                state="idle",
                attributes={
                    "width": 640 if name == "low" else 704,
                    "height": 360,
                    "supported_features": cam.camera.CameraEntityFeature.STREAM,
                },
            )
        del entities["camera.unknown"]._is_package
        registry = SimpleNamespace(async_get=rows.get)
        monkeypatch.setattr(cam.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            cam.er, "async_entries_for_device", lambda *_: list(rows.values())
        )
        monkeypatch.setattr(
            cam.camera, "get_camera_from_entity_id", lambda hass, key: entities[key]
        )
        monkeypatch.setattr(
            cam.camera,
            "async_get_stream_source",
            AsyncMock(side_effect=lambda hass, key: "rtsp://example.invalid/" + key),
        )
        handler._forward = AsyncMock(
            side_effect=[cam.CameraClosed("unsupported_resolution"), None]
        )
        await handler.stream(48, "camera.x")
        assert [c.args[1] for c in handler._forward.await_args_list] == [
            "camera.x",
            "camera.low",
        ]
        handler.hass.states["camera.low"].state = "unavailable"
        assert handler._protect_substream("camera.x") is None
        handler.hass.states["camera.low"].state = "idle"
        assert handler._protect_substream("camera.package") is None
        handler.settings = {"mode": "stream"}
        handler._forward = AsyncMock(
            side_effect=cam.CameraClosed("unsupported_resolution")
        )
        with pytest.raises(cam.CameraClosed):
            await handler.stream(48, "camera.x")
        handler._forward.assert_awaited_once()

    asyncio.run(run())


def test_protect_uses_active_tier_without_secondary_entities(monkeypatch):
    from enum import Enum

    class Tier(Enum):
        HIGH = 1
        MEDIUM = 2
        LOW = 3
        PACKAGE = 4

    async def run():
        handler = view({})
        handler.platform.return_value = "unifiprotect"
        source = "rtsps://camera.invalid/high"
        urls = {
            Tier.LOW: "rtsps://camera.invalid/low",
            Tier.MEDIUM: "rtsps://camera.invalid/medium",
        }
        streams = SimpleNamespace(
            get_active_stream_qualities=lambda: list(Tier),
            get_stream_url=lambda tier, *, srtp: urls[tier] if not srtp else None,
        )
        entity = SimpleNamespace(
            _quality=Tier.HIGH,
            _is_package=False,
            _disable_stream=False,
            _public=SimpleNamespace(id="cam"),
            data=SimpleNamespace(get_rtsps_streams=Mock(return_value=streams)),
        )
        monkeypatch.setattr(cam.camera, "get_camera_from_entity_id", lambda *_: entity)
        monkeypatch.setattr(
            cam.camera, "async_get_stream_source", AsyncMock(return_value=source)
        )
        handler._protect_substream = Mock(side_effect=AssertionError)
        handler._forward = AsyncMock(
            side_effect=[cam.CameraClosed("unsupported_resolution"), None]
        )
        await handler.stream(48, "camera.x")
        assert [c.args[2] for c in handler._forward.await_args_list] == [
            source,
            urls[Tier.LOW],
        ]
        entity.data.get_rtsps_streams.assert_called_once_with("cam")
        urls[Tier.LOW] = "rtsps://other.invalid/live"
        assert list(handler._protect_sources("camera.x", source)) == [urls[Tier.MEDIUM]]
        entity._is_package = True
        assert not list(handler._protect_sources("camera.x", source))
        entity._is_package = False
        entity._disable_stream = True
        assert not list(handler._protect_sources("camera.x", source))

    asyncio.run(run())


@pytest.mark.parametrize("platform", ["unifiprotect", "generic"])
def test_scale_live_4k_when_no_lower_tier(monkeypatch, platform):
    buffer = io.BytesIO()
    with cam.av.open(buffer, "w", format="mp4") as output:
        stream = output.add_stream("libx264", rate=10)
        stream.codec_context.width, stream.codec_context.height = 3840, 2160
        stream.codec_context.options = {"preset": "ultrafast", "threads": "2"}
        for color in ("red", "green", "blue"):
            image = Image.new("RGB", (3840, 2160), color)
            for pkt in stream.encode(cam.av.VideoFrame.from_image(image)):
                output.mux(pkt)
        for pkt in stream.encode():
            output.mux(pkt)
    real_open = cam.av.open
    data = buffer.getvalue()
    opened = Mock(side_effect=lambda *_a, **_kw: real_open(io.BytesIO(data)))
    monkeypatch.setattr(cam.av, "open", opened)
    # Each decoded picture reads the clock, and each one sent on its arrival.
    clock = iter((1, 1, 1.05, 1.2, 1.2))
    monkeypatch.setattr(cam, "monotonic", lambda: next(clock))

    async def run():
        handler = view({})
        handler.platform.return_value = platform
        handler._protect_sources = Mock(return_value=[])
        handler._protect_substream = Mock(return_value=None)
        handler.send = AsyncMock()
        monkeypatch.setattr(
            cam.camera,
            "async_get_stream_source",
            AsyncMock(return_value="rtsp://example.invalid/high"),
        )
        await handler.stream(48, "camera.x")
        assert opened.call_count == (2 if platform == "unifiprotect" else 1)
        assert handler.send.await_count == 2
        for call, channel in zip(handler.send.await_args_list, (0, 2), strict=True):
            header, jpeg = call.args[0].split(b"\n", 1)
            assert header == f"%48 J 704 400 17778 {len(jpeg)}".encode()
            with Image.open(io.BytesIO(jpeg)) as image:
                assert image.size == (704, 400)
                assert image.getpixel((10, 10))[channel] > 220

    asyncio.run(run())


def test_lower_stream_of_the_same_device_before_scaling(monkeypatch):
    async def run():
        handler = view({})
        del handler._lower_streams
        stream = cam.camera.CameraEntityFeature.STREAM
        rows = {}
        for name in (
            "x",
            "sub",
            "elsewhere",
            "foreign",
            "vendor",
            "disabled",
            "offline",
            "still",
        ):
            key = "camera." + name
            rows[key] = SimpleNamespace(
                entity_id=key,
                domain="camera",
                platform="other" if name == "vendor" else "generic",
                config_entry_id="other" if name == "foreign" else "entry",
                disabled_by="user" if name == "disabled" else None,
                device_id="other" if name == "elsewhere" else "device",
            )
            handler.hass.states[key] = SimpleNamespace(
                state="unavailable" if name == "offline" else "idle",
                attributes={"supported_features": 0 if name == "still" else stream},
            )
        rows["sensor.sub"] = SimpleNamespace(
            entity_id="sensor.sub",
            domain="sensor",
            platform="generic",
            config_entry_id="entry",
            disabled_by=None,
            device_id="device",
        )
        registry = SimpleNamespace(async_get=rows.get)
        monkeypatch.setattr(cam.er, "async_get", lambda hass: registry)
        monkeypatch.setattr(
            cam.er, "async_entries_for_device", lambda *_: list(rows.values())
        )
        monkeypatch.setattr(
            cam.camera,
            "async_get_stream_source",
            AsyncMock(side_effect=lambda hass, key: "rtsp://example.invalid/" + key),
        )
        assert handler._lower_streams("camera.x") == ["camera.sub"]
        assert handler._lower_streams("camera.unknown") == []

        def calls():
            return [
                (c.args[1], c.kwargs.get("resize", False))
                for c in handler._forward.await_args_list
            ]

        too_large = cam.CameraClosed("unsupported_resolution")
        # The lower stream fits and is passed on as it is.
        handler._forward = AsyncMock(side_effect=[too_large, None])
        await handler.stream(48, "camera.x")
        assert calls() == [("camera.x", False), ("camera.sub", False)]
        # The selected stream fits: nothing else is opened.
        handler._forward = AsyncMock()
        await handler.stream(48, "camera.x")
        assert calls() == [("camera.x", False)]
        # Nothing fits: the selected stream is scaled.
        handler._forward = AsyncMock(side_effect=[too_large, too_large, None])
        await handler.stream(48, "camera.x")
        assert calls() == [
            ("camera.x", False),
            ("camera.sub", False),
            ("camera.x", True),
        ]
        # Any other failure of the lower stream ends the view.
        handler._forward = AsyncMock(
            side_effect=[too_large, cam.CameraClosed("no_video_track")]
        )
        with pytest.raises(cam.CameraClosed) as failed:
            await handler.stream(48, "camera.x")
        assert failed.value.reason == "no_video_track"
        # A fixed stream and a chosen substream are shown as selected.
        for settings, key in (
            ({"mode": "stream"}, "camera.x"),
            ({"primary": "camera.y", "alternate": "camera.x"}, "camera.x"),
        ):
            handler.settings = settings
            handler._forward = AsyncMock()
            await handler.stream(48, key)
            assert calls() == [(key, True)]
        # Only one stream entity: opened once, scaled when needed.
        handler.settings = {}
        handler.hass.states["camera.sub"].state = "unavailable"
        handler._forward = AsyncMock()
        await handler.stream(48, "camera.x")
        assert calls() == [("camera.x", True)]

    asyncio.run(run())


def test_large_camera_boundaries():
    with pytest.raises(ValueError):
        cam.dimensions(3840, 2160, None)
    for size in [(0, 0), (4096, 4096), (7680, 4320)]:
        with pytest.raises(ValueError):
            cam.dimensions(*size, None, resize=True)


@pytest.mark.parametrize("detail", [-1, 48])
def test_image_provider_only_on_change_retry_or_recovery(monkeypatch, detail):
    async def run():
        handler = view({})
        handler.task = asyncio.current_task()
        state = SimpleNamespace(state="2026-01-01T12:00:00+00:00")
        handler.hass.states["image.test"] = state
        first = state.state
        second = "2026-01-01T12:01:00+00:00"
        reads = []

        async def fetch(*args, **kwargs):
            reads.append(state.state)
            if len(reads) == 2:
                raise TimeoutError
            return sample()

        ticks = iter([first, second, second, second, "unavailable", second, None])

        async def tick(seconds):
            assert seconds == (5 if detail >= 0 else 15)
            state.state = next(ticks)
            if state.state is None:
                raise asyncio.CancelledError

        monkeypatch.setattr(cam.ha_image, "async_get_image", fetch)
        monkeypatch.setattr(cam.asyncio, "sleep", tick)
        with pytest.raises(asyncio.CancelledError):
            await handler._run({48: "image.test"}, detail)
        assert reads == [first, second, second, second]

    asyncio.run(run())


def test_swipe_past_preview_then_open_live_directly(monkeypatch):
    async def run():
        handler = view({})
        handler.platform.return_value = "unifiprotect"
        snapshot = AsyncMock(return_value=sample())
        monkeypatch.setattr(cam.camera, "async_get_image", snapshot)
        monkeypatch.setattr(cam.panel_jobs, "PAGE_SETTLE_SECONDS", 60)
        handler.stream = AsyncMock()
        handler.select({48: "camera.x"}, -1)
        await asyncio.sleep(0)
        handler.select({48: "camera.x"}, 48)
        await asyncio.wait_for(handler.task, 1)
        await handler.close()
        snapshot.assert_not_awaited()
        handler.stream.assert_awaited_once_with(48, "camera.x")
        assert not handler.jobs

    asyncio.run(run())


def test_recorded_pictures_keep_their_time(tmp_path):
    import av

    from custom_components.bticino_c3x2.ring_capture import mux

    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 320, 192, "yuv420p"
    encoder.options = {"preset": "ultrafast", "tune": "zerolatency"}
    pictures = [
        (
            i / 10,
            bytes(
                encoder.encode(
                    av.VideoFrame.from_image(Image.new("RGB", (320, 192), "green"))
                )[0]
            ),
        )
        for i in range(3)
    ]
    path = tmp_path / "visit.mp4"
    mux(path, pictures, None)
    with av.open(str(path), format="mp4") as container:
        parts = [
            part
            for part, _chunk in cam._packets(container, 144, Event(), False)
            if part is not None
        ]
    # The station shows each picture at its own time.
    assert [float(p.dts * p.time_base) for p in parts] == pytest.approx([0, 0.1, 0.2])
