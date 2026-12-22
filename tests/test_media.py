"""The authenticated video message view and its PyAV conversion.

Ported from ``bticino_c300x`` (tests/test_media.py): the C3X2 reads the
message through its agent and keeps it as AVI or MKV.
"""

import asyncio
import builtins
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from homeassistant.config_entries import ConfigEntryState

from custom_components.bticino_c3x2 import media as media_module
from custom_components.bticino_c3x2.api import DOMAIN, StationError
from custom_components.bticino_c3x2.media import (
    VideoMessageMediaView,
    _should_transcode_video_message,
    async_setup_media_view,
    runtime_entry,
)
from custom_components.bticino_c3x2.video_messages import (
    video_message_media_url,
)

CLIP = "7-avi-" + "c" * 64
MKV = "8-mkv-" + "d" * 64


def test_video_message_view_exposes_playable_mp4_route():
    assert VideoMessageMediaView.url == (
        f"/api/{DOMAIN}/video-messages/{{entry_id}}/{{message_id}}/video"
    )
    assert VideoMessageMediaView.extra_urls == (
        f"/api/{DOMAIN}/video-messages/{{entry_id}}/{{message_id}}/video.mp4",
    )
    assert VideoMessageMediaView.requires_auth
    assert video_message_media_url("entry 1", CLIP) == (
        f"/api/{DOMAIN}/video-messages/entry%201/{CLIP}/video.mp4"
    )


@pytest.mark.parametrize(
    ("range_header", "body"),
    [("bytes=2-4", b"234"), ("bytes=-3", b"789"), ("bytes=8-", b"89")],
)
def test_media_range_response(range_header, body):
    response = media_module._media_response(
        make_mocked_request("GET", "/", headers={"Range": range_header}),
        b"0123456789",
        "video/mp4",
    )
    assert response.status == 206
    assert response.body == body
    assert response.headers["Content-Range"].endswith("/10")
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize(
    "range_header", ["bytes=99-", "bytes=4-2", "bytes=0-1,3-4", "broken"]
)
def test_media_range_rejects_invalid_request(range_header):
    with pytest.raises(web.HTTPRequestRangeNotSatisfiable):
        media_module._media_response(
            make_mocked_request("GET", "/", headers={"Range": range_header}),
            b"0123456789",
            "video/mp4",
        )


def test_video_message_transcode_decision_targets_non_browser_containers():
    assert _should_transcode_video_message("video/x-msvideo")
    assert _should_transcode_video_message("video/x-matroska; charset=binary")
    assert _should_transcode_video_message("application/octet-stream")
    assert not _should_transcode_video_message("video/mp4")


def test_media_view_registration_is_idempotent():
    registered = []
    hass = SimpleNamespace(
        data={},
        http=SimpleNamespace(register_view=registered.append),
    )
    async_setup_media_view(hass)
    async_setup_media_view(hass)
    assert [type(view) for view in registered] == [VideoMessageMediaView]


def test_runtime_entry_requires_loaded_entry_with_archive():
    loaded = _fake_entry()
    entries = {
        "loaded": loaded,
        "no-runtime": SimpleNamespace(domain=DOMAIN, state=ConfigEntryState.LOADED),
        "other": _fake_entry(domain="other"),
        "unloading": _fake_entry(state=ConfigEntryState.UNLOAD_IN_PROGRESS),
        "offline": _fake_entry(success=False),
        "no-archive": _fake_entry(capabilities=["status"]),
    }
    hass = _fake_hass(entries)
    assert runtime_entry(hass, "loaded") is loaded
    for refused in ("no-runtime", "other", "unloading", "offline", "no-archive"):
        assert runtime_entry(hass, refused) is None
    assert runtime_entry(hass, "missing") is None


def test_video_message_view_serves_the_original_file(monkeypatch):
    reads = _read(monkeypatch, (b"avi-bytes", "video/x-msvideo"))
    hass = _fake_hass({"entry1": _fake_entry()})
    response = asyncio.run(
        VideoMessageMediaView().get(_request(hass, "entry1", CLIP), "entry1", CLIP)
    )
    assert response.body == b"avi-bytes"
    assert response.content_type == "video/x-msvideo"
    assert response.headers["Cache-Control"] == "no-store"
    assert reads == [CLIP]


def test_a_played_message_is_marked_read_once(monkeypatch):
    _read(monkeypatch, (b"avi-bytes", "video/x-msvideo"))
    marks = []
    outcomes = iter([False, True])

    async def mark_read(_hass, _entry, identifier):
        marks.append(identifier)
        return next(outcomes)

    monkeypatch.setattr(media_module, "mark_read", mark_read)
    entry = _fake_entry()
    counts = entry.runtime_data.data.raw["voicemail"] = {"total": 2, "unread": 0}
    hass = _fake_hass({"entry1": entry})

    async def play():
        await VideoMessageMediaView().get(
            _request(hass, "entry1", CLIP), "entry1", CLIP
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def run():
        # Nothing is unread: nothing is written.
        await play()
        assert marks == []
        counts["unread"] = 1
        # A failed attempt is repeated with the next playback, a done one never.
        for expected in (1, 2, 2):
            await play()
            assert marks == [CLIP] * expected

    asyncio.run(run())


@pytest.mark.parametrize(
    ("clip", "content_type"),
    [(CLIP, "video/x-msvideo"), (MKV, "video/x-matroska")],
)
def test_video_message_view_transcodes_both_station_containers(
    monkeypatch, clip, content_type
):
    _read(monkeypatch, (b"original", content_type))

    async def async_add_executor_job(func, content):
        assert content == b"original"
        assert func.__name__ == "_convert_video_message_to_mp4"
        return b"mp4-bytes"

    hass = _fake_hass({"entry1": _fake_entry()})
    hass.async_add_executor_job = async_add_executor_job
    response = asyncio.run(
        VideoMessageMediaView().get(
            _request(hass, "entry1", clip, mp4=True), "entry1", clip
        )
    )
    assert response.body == b"mp4-bytes"
    assert response.content_type == "video/mp4"


def test_video_cache_is_shared_until_the_entry_reloads(monkeypatch):
    reads = _read(monkeypatch, (b"video", "video/x-msvideo"))
    entry = _fake_entry()
    hass = _fake_hass({"entry1": entry})

    async def run():
        view = VideoMessageMediaView()
        await view.get(_request(hass, "entry1", CLIP), "entry1", CLIP)
        await view.get(_request(hass, "entry1", CLIP), "entry1", CLIP)
        assert len(reads) == 1
        entry.runtime_data = SimpleNamespace(**vars(entry.runtime_data))
        await view.get(_request(hass, "entry1", CLIP), "entry1", CLIP)
        assert len(reads) == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    ("entry_id", "message_id"),
    [
        ("missing", CLIP),
        ("entry1", "../bad"),
        ("entry1", "message_1"),
        ("entry1", "7-mp4-" + "c" * 64),
        ("entry1", CLIP + "/x"),
    ],
)
def test_video_message_view_rejects_unknown_or_invalid_request(
    monkeypatch, entry_id, message_id
):
    reads = _read(monkeypatch, (b"", "video/x-msvideo"))
    hass = _fake_hass({"entry1": _fake_entry()})
    with pytest.raises(web.HTTPNotFound):
        asyncio.run(
            VideoMessageMediaView().get(
                _request(hass, entry_id, message_id), entry_id, message_id
            )
        )
    assert not reads


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (StationError("invalid_recording"), web.HTTPNotFound),
        (StationError("wrong_station"), web.HTTPNotFound),
        (StationError("video_unavailable"), web.HTTPBadGateway),
        (StationError("recording_too_large"), web.HTTPBadGateway),
        (ValueError("broken file"), web.HTTPBadGateway),
    ],
)
def test_video_message_view_maps_station_errors_to_http_responses(
    monkeypatch, error, expected
):
    _read(monkeypatch, error)
    hass = _fake_hass({"entry1": _fake_entry()})
    with pytest.raises(expected):
        asyncio.run(
            VideoMessageMediaView().get(_request(hass, "entry1", CLIP), "entry1", CLIP)
        )


def test_a_reload_during_the_read_releases_nothing(monkeypatch):
    entry = _fake_entry()
    hass = _fake_hass({"entry1": entry})

    async def read_clip(_hass, _entry, _identifier):
        entry.runtime_data = SimpleNamespace(**vars(entry.runtime_data))
        return b"old", "video/x-msvideo"

    monkeypatch.setattr(media_module, "read_clip", read_clip)
    with pytest.raises(web.HTTPNotFound):
        asyncio.run(
            VideoMessageMediaView().get(_request(hass, "entry1", CLIP), "entry1", CLIP)
        )


def test_convert_video_message_to_mp4_muxes_video_and_audio(monkeypatch):
    av_module, resampler_module, output = _install_fake_av(monkeypatch)
    av_module.open = lambda target, **kwargs: (
        _FakeInputContainer()
        if kwargs["mode"] == "r"
        else _FakeOutputContainer(target, output)
    )
    converted = media_module._convert_video_message_to_mp4(b"avi")
    assert converted == b"mp4" * 5
    # The picture is copied, the sound becomes AAC.
    assert output.added == [("copy", "video"), ("aac", 44100)]
    assert output.audio.codec_context.layout == "mono"
    assert resampler_module.created == [("fltp", "mono", 44100)]
    pictures = [packet for packet in output.muxed if not isinstance(packet, bytes)]
    assert [(p._payload, p.stream, p.dts, p.pts) for p in pictures] == [
        ("video", output.video, 0, 0),
        ("video", output.video, 1, 1),
    ]
    assert [packet for packet in output.muxed if isinstance(packet, bytes)] == [
        b"audio",
        b"audio",
        b"audio-flush",
    ]


def test_convert_video_message_to_mp4_keeps_a_silent_message(monkeypatch):
    av_module, resampler_module, output = _install_fake_av(monkeypatch)
    av_module.open = lambda target, **kwargs: (
        _FakeInputContainer(audio=False)
        if kwargs["mode"] == "r"
        else _FakeOutputContainer(target, output)
    )
    assert media_module._convert_video_message_to_mp4(b"avi") == b"mp4" * 2
    assert output.added == [("copy", "video")] and not resampler_module.created


def test_convert_video_message_to_mp4_rejects_other_codecs(monkeypatch):
    av_module, _, output = _install_fake_av(monkeypatch)
    source = _FakeInputContainer()
    source.video.codec_context = SimpleNamespace(name="mjpeg", width=640, height=480)
    av_module.open = lambda target, **kwargs: (
        source if kwargs["mode"] == "r" else _FakeOutputContainer(target, output)
    )
    with pytest.raises(ValueError, match="not H.264"):
        media_module._convert_video_message_to_mp4(b"avi")
    assert output.added == []


def test_convert_video_message_to_mp4_rejects_missing_video_stream(monkeypatch):
    av_module, _, _ = _install_fake_av(monkeypatch)
    av_module.open = lambda target, **kwargs: (
        _FakeInputContainer(video=False)
        if kwargs["mode"] == "r"
        else _FakeOutputContainer(target, _FakeOutputState())
    )
    with pytest.raises(ValueError, match="does not contain a video stream"):
        media_module._convert_video_message_to_mp4(b"audio-only")


@pytest.mark.parametrize("size", [(0, 480), (640, 0), (3840, 2160)])
def test_convert_video_message_to_mp4_rejects_unsupported_sizes(monkeypatch, size):
    av_module, _, _ = _install_fake_av(monkeypatch)
    source = _FakeInputContainer()
    source.video.codec_context = SimpleNamespace(
        name="h264", width=size[0], height=size[1]
    )
    av_module.open = lambda target, **kwargs: (
        source
        if kwargs["mode"] == "r"
        else _FakeOutputContainer(target, _FakeOutputState())
    )
    with pytest.raises(ValueError, match="unsupported video dimensions"):
        media_module._convert_video_message_to_mp4(b"avi")


def test_converted_output_is_bounded(monkeypatch):
    monkeypatch.setattr(media_module, "MAX_MEDIA_BYTES", 5)
    target = media_module._BoundedOutput()
    target.write(b"12345")
    with pytest.raises(ValueError, match="size limit"):
        target.write(b"6")


def test_convert_video_message_to_mp4_maps_missing_pyav(monkeypatch):
    for module_name in ("av", "av.audio", "av.audio.resampler"):
        monkeypatch.delitem(sys.modules, module_name, raising=False)
    original_import = builtins.__import__

    def fake_import(name, globals_=None, locals_=None, fromlist=(), level=0):
        if name == "av" or name.startswith("av."):
            raise ImportError("missing PyAV")
        return original_import(name, globals_, locals_, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(media_module.MediaDependencyError, match="PyAV is not"):
        media_module._convert_video_message_to_mp4(b"avi")


def test_real_pyav_converts_a_station_shaped_avi():
    av = pytest.importorskip("av")
    from io import BytesIO

    from av import VideoFrame

    source = BytesIO()
    with av.open(source, mode="w", format="avi") as container:
        stream = container.add_stream("h264", rate=15)
        (
            stream.codec_context.width,
            stream.codec_context.height,
            stream.codec_context.pix_fmt,
        ) = 480, 288, "yuv420p"
        # No B-frames, as the reader expects.
        stream.codec_context.max_b_frames = 0
        for number in range(15):
            frame = VideoFrame(480, 288, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes([number * 8 % 256]) * plane.buffer_size)
            frame.pts = number
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    converted = media_module._convert_video_message_to_mp4(source.getvalue())
    with av.open(BytesIO(converted)) as result:
        (video,) = result.streams.video
        assert result.format.name.startswith("mov,mp4")
        assert (video.codec_context.width, video.codec_context.height) == (480, 288)
        assert sum(1 for _ in result.decode(video)) == 15


def test_real_pyav_copies_the_picture_and_converts_the_sound():
    av = pytest.importorskip("av")
    from io import BytesIO

    import numpy as np
    from av import AudioFrame, VideoFrame

    source = BytesIO()
    with av.open(source, mode="w", format="avi") as container:
        stream = container.add_stream("h264", rate=15)
        (
            stream.codec_context.width,
            stream.codec_context.height,
            stream.codec_context.pix_fmt,
        ) = 480, 288, "yuv420p"
        stream.codec_context.max_b_frames = 0
        sound = container.add_stream("pcm_s16le", rate=8000)
        sound.codec_context.layout = "mono"
        for number in range(15):
            frame = VideoFrame(480, 288, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes([number * 8 % 256]) * plane.buffer_size)
            frame.pts = number
            for packet in stream.encode(frame):
                container.mux(packet)
            samples = AudioFrame.from_ndarray(
                np.zeros((1, 533), np.int16), format="s16", layout="mono"
            )
            samples.sample_rate, samples.pts = 8000, number * 533
            for packet in sound.encode(samples):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
        for packet in sound.encode():
            container.mux(packet)

    def pictures(data):
        with av.open(BytesIO(data)) as container:
            return [
                frame.to_ndarray().tobytes()
                for frame in container.decode(container.streams.video[0])
            ]

    converted = media_module._convert_video_message_to_mp4(source.getvalue())
    with av.open(BytesIO(converted)) as result:
        assert [s.codec_context.name for s in result.streams] == ["h264", "aac"]
    # Copied, not encoded again: every picture decodes to the same pixels.
    original = pictures(source.getvalue())
    assert len(original) == 15 and pictures(converted) == original


@pytest.mark.parametrize("data", [b"random data here", b"RIFF1234AVI broken"])
def test_bad_files_never_make_an_mp4(data):
    pytest.importorskip("av")
    with pytest.raises(Exception):  # noqa: B017 - PyAV raises its own errors
        media_module._convert_video_message_to_mp4(data)


def _read(monkeypatch, result):
    reads = []

    async def read_clip(_hass, _entry, identifier):
        reads.append(identifier)
        if isinstance(result, Exception):
            raise result
        return result

    async def mark_read(_hass, _entry, _identifier):
        return True

    monkeypatch.setattr(media_module, "read_clip", read_clip)
    monkeypatch.setattr(media_module, "mark_read", mark_read)
    return reads


def _request(hass, entry_id, message_id, mp4=False):
    suffix = "video.mp4" if mp4 else "video"
    return SimpleNamespace(
        app={"hass": hass},
        path=f"/api/{DOMAIN}/video-messages/{entry_id}/{message_id}/{suffix}",
        get=lambda key: SimpleNamespace(is_admin=True),
    )


def _fake_entry(
    *,
    domain=DOMAIN,
    state=ConfigEntryState.LOADED,
    success=True,
    capabilities=("status", "recording_archive"),
):
    return SimpleNamespace(
        domain=domain,
        entry_id="entry1",
        state=state,
        async_create_background_task=lambda _hass, work, name: asyncio.create_task(
            work, name=name
        ),
        runtime_data=SimpleNamespace(
            last_update_success=success,
            data=SimpleNamespace(raw={"capabilities": list(capabilities)}),
        ),
    )


def _fake_hass(entries):
    async def async_add_executor_job(func, *args):
        return func(*args)

    return SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(async_get_entry=entries.get),
        async_add_executor_job=async_add_executor_job,
    )


def _install_fake_av(monkeypatch):
    av_module = types.ModuleType("av")
    audio_module = types.ModuleType("av.audio")
    resampler_module = types.ModuleType("av.audio.resampler")
    output = _FakeOutputState()

    class AudioResampler:
        def __init__(self, *, format, layout, rate):
            resampler_module.created.append((format, layout, rate))

        def resample(self, frame):
            return [_FakeFrame("audio-flush" if frame is None else "audio")]

    resampler_module.AudioResampler = AudioResampler
    resampler_module.created = []
    audio_module.resampler = resampler_module
    av_module.audio = audio_module
    monkeypatch.setitem(sys.modules, "av", av_module)
    monkeypatch.setitem(sys.modules, "av.audio", audio_module)
    monkeypatch.setitem(sys.modules, "av.audio.resampler", resampler_module)
    return av_module, resampler_module, output


class _FakeCodecContext:
    name = "h264"
    width = 640
    height = 480


class _FakeStream:
    def __init__(self, stream_type):
        self.type = stream_type
        self.average_rate = 2
        self.codec_context = _FakeCodecContext()


class _FakeFrame:
    def __init__(self, payload):
        self.payload = payload


class _FakePacket:
    def __init__(self, stream, payload, dts=0, pts=0):
        self.stream = stream
        self._payload = payload
        self.dts = dts
        self.pts = pts

    def decode(self):
        return [_FakeFrame(self._payload)]


class _FakeInputContainer:
    def __init__(self, *, video=True, audio=True):
        self.video = _FakeStream("video") if video else None
        self.audio = _FakeStream("audio") if audio else None
        self.streams = [s for s in (self.video, self.audio) if s is not None]

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def demux(self, streams):
        packets = [_FakePacket(stream, stream.type) for stream in streams]
        if self.video is not None:
            # A picture without its own pts, then the demuxer's closing packet.
            packets.insert(1, _FakePacket(self.video, "video", dts=1, pts=None))
            packets.append(_FakePacket(self.video, "end", dts=None, pts=None))
        return packets


class _FakeOutputState:
    def __init__(self):
        self.added = []
        self.muxed = []
        self.video = None
        self.audio = None


class _FakeOutputStream:
    def __init__(self, codec, rate):
        self.codec = codec
        self.rate = rate
        self.codec_context = SimpleNamespace()

    def encode(self, frame=None):
        if self.codec == "h264":
            return [b"video-flush" if frame is None else b"video"]
        return [b"audio-flush" if frame is None else b"audio"]


class _FakeOutputContainer:
    def __init__(self, target, output):
        self._target = target
        self._output = output

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def add_stream_from_template(self, template):
        self._output.added.append(("copy", template.type))
        stream = _FakeOutputStream("copy", None)
        self._output.video = stream
        return stream

    def add_stream(self, codec, *, rate):
        self._output.added.append((codec, rate))
        stream = _FakeOutputStream(codec, rate)
        if codec == "h264":
            self._output.video = stream
        else:
            self._output.audio = stream
        return stream

    def mux(self, packet):
        self._output.muxed.append(packet)
        self._target.write(b"mp4")


def _media_hass(monkeypatch, entries):
    from custom_components.bticino_c3x2 import media_source, snapshots

    hass = _fake_hass({e.entry_id: e for e in entries})
    hass.config_entries.async_entries = lambda domain: list(entries)
    hass.http = SimpleNamespace(register_view=lambda view: None)
    monkeypatch.setattr(snapshots, "authorized", lambda *args: None)

    async def texts(_hass, language, category, integrations):
        assert category == "exceptions" and integrations == {DOMAIN}
        strings = Path(media_source.__file__).parent / f"translations/{language}.json"
        return {
            f"component.{DOMAIN}.exceptions.{key}.message": value["message"]
            for key, value in json.loads(strings.read_text())["exceptions"].items()
        }

    hass.config = SimpleNamespace(language="de")
    monkeypatch.setattr(media_source.translation, "async_get_translations", texts)
    # The browsing user is an administrator.
    monkeypatch.setattr(
        media_source,
        "_request_session",
        lambda: (SimpleNamespace(is_admin=True), "token"),
    )
    return hass, media_source


def test_media_browser_lists_and_plays_messages_of_stations_with_an_archive(
    monkeypatch,
):
    from custom_components.bticino_c3x2.recordings import Clip

    entry = _fake_entry()
    entry.title = "Front"
    other = _fake_entry(capabilities=["status"])
    other.entry_id, other.title = "entry2", "Back"
    hass, media_source = _media_hass(monkeypatch, [entry, other])

    async def list_clips(_hass, listed):
        assert listed is entry
        return [Clip(CLIP, "7", 1700000000)]

    monkeypatch.setattr(media_source, "list_clips", list_clips)

    async def run():
        source = await media_source.async_get_media_source(hass)
        root = await source.async_browse_media(SimpleNamespace(identifier=""))
        assert [child.identifier for child in root.children] == ["entry1"]
        folder = await source.async_browse_media(SimpleNamespace(identifier="entry1"))
        (item,) = folder.children
        assert item.identifier == f"entry1/{CLIP}"
        assert item.title == "2023-11-14 22:13 UTC · #7"
        assert item.can_play and item.media_content_type == "video/mp4"
        play = await source.async_resolve_media(item)
        assert play.url == video_message_media_url("entry1", CLIP)
        assert play.mime_type == "video/mp4"
        for refused in (f"entry2/{CLIP}", "entry1/../x", "entry1/", "missing/x"):
            with pytest.raises(media_source.Unresolvable):
                await source.async_resolve_media(SimpleNamespace(identifier=refused))
        with pytest.raises(media_source.BrowseError):
            await source.async_browse_media(SimpleNamespace(identifier="entry2"))

    asyncio.run(run())


def test_media_browser_reports_a_failed_listing(monkeypatch):
    hass, media_source = _media_hass(monkeypatch, [_fake_entry()])

    async def list_clips(*_args):
        raise StationError("video_unavailable")

    monkeypatch.setattr(media_source, "list_clips", list_clips)

    async def run():
        source = await media_source.async_get_media_source(hass)
        # Home Assistant passes the error's own text on to the media browser.
        with pytest.raises(media_source.BrowseError, match="konnten nicht gelesen"):
            await source.async_browse_media(SimpleNamespace(identifier="entry1"))

    asyncio.run(run())


def test_played_messages_are_bounded_per_runtime(monkeypatch):
    entry = _fake_entry()
    hass = _fake_hass({"entry1": entry})
    marks = []

    async def mark_read(_hass, _entry, identifier):
        marks.append(identifier)
        return True

    monkeypatch.setattr(media_module, "mark_read", mark_read)
    monkeypatch.setattr(media_module, "_MAX_READ_MARKS", 2)

    async def run():
        for identifier in "abaca":
            media_module._played(hass, entry, identifier)
            await asyncio.sleep(0)
        assert marks == list("abc")
        assert list(entry.runtime_data.played_messages) == ["c", "a"]

    asyncio.run(run())


def test_clip_rechecks_access_before_serving(monkeypatch):
    _read(monkeypatch, (b"original", "video/x-msvideo"))
    hass = _fake_hass({"entry1": _fake_entry()})
    rights = iter([True, False])
    monkeypatch.setattr(media_module, "may_read", lambda *_: next(rights))
    with pytest.raises(web.HTTPNotFound):
        asyncio.run(
            VideoMessageMediaView().get(_request(hass, "entry1", CLIP), "entry1", CLIP)
        )


def test_media_browser_rejects_listing_after_reload(monkeypatch):
    entry = _fake_entry()
    hass, media_source = _media_hass(monkeypatch, [entry])

    async def list_clips(*_args):
        entry.runtime_data = SimpleNamespace(**vars(entry.runtime_data))
        return []

    monkeypatch.setattr(media_source, "list_clips", list_clips)

    async def run():
        source = await media_source.async_get_media_source(hass)
        with pytest.raises(media_source.BrowseError):
            await source.async_browse_media(SimpleNamespace(identifier="entry1"))

    asyncio.run(run())
