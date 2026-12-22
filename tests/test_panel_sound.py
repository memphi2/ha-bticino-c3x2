"""A live camera's sound on the station speaker, and smoothed live pictures."""

import asyncio
from itertools import pairwise
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from custom_components.bticino_c3x2 import media_player as mp
from custom_components.bticino_c3x2 import panel_camera as cam
from custom_components.bticino_c3x2 import panel_entry, panel_sound
from custom_components.bticino_c3x2.api import StationError
from custom_components.bticino_c3x2.picture_clock import Pace, Picture, PictureClock

PART = panel_sound.Samples(b"\x01\x00" * 1920)


def process():
    speaker = MagicMock(exit_status=None)
    speaker.stdin.drain = AsyncMock()
    speaker.terminate.side_effect = lambda: setattr(speaker, "exit_status", -15)
    return speaker


def stage(monkeypatch, *, muted=False, delay=0.0, speakers=None, level=100):
    """A view with a free station, and the speakers it hands out in turn."""
    speakers = [process()] if speakers is None else speakers
    handed = iter(speakers)
    station = NS(idle=True)
    monkeypatch.setattr(panel_sound, "speaker_idle", lambda entry: station.idle)
    view = NS(
        muted=muted,
        level=level,
        remember=lambda kept: setattr(view, "level", kept),
        restore=AsyncMock(),
        delay=delay,
        entry=object(),
        task=asyncio.current_task(),
        writer=NS(write=Mock()),
        _speaker=AsyncMock(side_effect=lambda stack, command: next(handed, None)),
    )
    return view, panel_sound.LiveSound(view, 48), station, speakers


async def settle(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.005)


def told(view):
    return [call.args[0] for call in view.writer.write.call_args_list]


def test_sound_plays_until_muted_and_returns_on_request(monkeypatch):
    async def run():
        first, second = process(), process()
        view, sound, _, _ = stage(monkeypatch, speakers=[first, second])
        assert sound.listening and not sound.present
        sound.offer(PART)
        await settle(lambda: first.stdin.write.called)
        view._speaker.assert_awaited_once()
        assert view._speaker.await_args.args[1] == mp.LISTEN
        first.stdin.write.assert_called_once_with(PART)
        assert told(view) == [b"SOUND 48 1 100\n"]
        sound.mute(True)
        await settle(lambda: first.terminate.called)
        assert not sound.listening
        sound.offer(PART)
        await asyncio.sleep(0.05)
        first.stdin.write.assert_called_once()
        assert view._speaker.await_count == 1
        sound.mute(False)
        sound.offer(PART)
        await settle(lambda: second.stdin.write.called)
        assert told(view) == [
            b"SOUND 48 1 100\n",
            b"SOUND 48 0 100\n",
            b"SOUND 48 1 100\n",
        ]
        await sound.close()
        second.terminate.assert_called_once()

    asyncio.run(run())


def test_a_muted_start_offers_the_button_without_taking_the_speaker(monkeypatch):
    async def run():
        view, sound, _, (speaker,) = stage(monkeypatch, muted=True)
        sound.found()
        sound.offer(PART)
        await asyncio.sleep(0.05)
        assert told(view) == [b"SOUND 48 0 100\n"]
        view._speaker.assert_not_awaited()
        sound.mute(False)
        sound.offer(PART)
        await settle(lambda: speaker.stdin.write.called)
        assert told(view) == [b"SOUND 48 0 100\n", b"SOUND 48 1 100\n"]
        await sound.close()

    asyncio.run(run())


@pytest.mark.parametrize("cause", ["ring", "ended", "stuck"])
def test_a_ring_or_a_lost_speaker_ends_the_sound_until_asked_again(monkeypatch, cause):
    async def run():
        view, sound, station, (speaker,) = stage(monkeypatch)
        sound.offer(PART)
        await settle(lambda: speaker.stdin.write.called)
        if cause == "ring":
            station.idle = False
        elif cause == "ended":
            speaker.exit_status = 1
        else:
            speaker.stdin.drain.side_effect = TimeoutError
        sound.offer(PART)
        await settle(lambda: sound.muted)
        if cause != "ended":
            speaker.terminate.assert_called_once()
        assert speaker.stdin.write.call_count == (2 if cause == "stuck" else 1)
        assert told(view) == [b"SOUND 48 1 100\n", b"SOUND 48 0 100\n"]
        sound.offer(PART)
        await asyncio.sleep(0.05)
        assert view._speaker.await_count == 1
        await sound.close()

    asyncio.run(run())


def test_a_busy_speaker_leaves_the_view_silent(monkeypatch):
    async def run():
        view, sound, _, _ = stage(monkeypatch, speakers=[])
        sound.offer(PART)
        await settle(lambda: sound.muted)
        assert told(view) == [b"SOUND 48 1 100\n", b"SOUND 48 0 100\n"]
        await sound.close()

    asyncio.run(run())


def test_a_view_that_was_left_tells_the_panel_nothing(monkeypatch):
    async def run():
        view, sound, _, _ = stage(monkeypatch)
        view.task = None
        sound.offer(PART)
        await asyncio.sleep(0.05)
        view.writer.write.assert_not_called()
        await sound.close()

    asyncio.run(run())


def test_sound_waits_with_smoothed_pictures_and_skips_what_is_stale(monkeypatch):
    async def run():
        _, sound, _, (speaker,) = stage(monkeypatch, delay=cam.SMOOTH_SECONDS)
        # The speaker's own buffer is part of the wait.
        assert sound.delay == pytest.approx(cam.SMOOTH_SECONDS - mp.BUFFER_SECONDS)
        began = asyncio.get_running_loop().time()
        sound.offer(PART)
        await settle(lambda: speaker.stdin.write.called)
        assert asyncio.get_running_loop().time() - began >= sound.delay - 0.005
        clock = panel_sound.monotonic()
        monkeypatch.setattr(panel_sound, "monotonic", lambda: clock + 5)
        sound.offer(PART)
        monkeypatch.setattr(panel_sound, "monotonic", lambda: clock + 10)
        sound.offer(PART)
        await settle(lambda: speaker.stdin.write.call_count == 2)
        await asyncio.sleep(0.05)
        # Sound that waited five seconds is dropped, the fresh part plays.
        assert speaker.stdin.write.call_count == 2
        await sound.close()
        unsmoothed = stage(monkeypatch)[1]
        assert unsmoothed.delay == 0

    asyncio.run(run())


def test_old_sound_gives_way_to_new(monkeypatch):
    async def run():
        _, sound, _, _ = stage(monkeypatch, speakers=[])
        sound.present = True  # No player: the parts stay queued.
        for n in range(panel_sound.PARTS + 20):
            sound.offer(panel_sound.Samples(bytes([n % 250, 0, 0, 0])))
        assert sound._parts.qsize() == panel_sound.PARTS
        assert sound._parts.get_nowait()[1][0] == 20

    asyncio.run(run())


def test_the_speaker_button_reaches_only_its_own_view():
    view = cam.CameraView(None, NS(options={}), None)
    view.listen(48, False)
    assert view.muted is False
    view.sound = NS(index=48, present=False, mute=Mock())
    view.listen(48, False)
    view.sound.present = True
    view.listen(49, False)
    view.sound.mute.assert_not_called()
    assert view.muted is False
    view.listen(48, False)
    view.sound.mute.assert_called_once_with(True)
    # The choice lasts for the views that follow in this window.
    assert view.muted is True
    assert panel_entry.command(b"S 48 0\n") == "S 48 0"


def test_camera_options():
    view = cam.CameraView(None, NS(options={}), None)
    assert view.delay == 0 and view.muted is False
    chosen = cam.CameraView(
        None, NS(options={cam.OPTION: {"smooth": True, "muted": True}}), None
    )
    assert chosen.delay == cam.SMOOTH_SECONDS and chosen.muted is True
    assert cam.validate({"smooth": False, "muted": False}) == {
        "smooth": False,
        "muted": False,
    }
    for settings in (
        {"smooth": 1},
        {"muted": "yes"},
        {"smooth": None},
        {"sound": True},
    ):
        with pytest.raises(ValueError):
            cam.validate(settings)


def due(delay, *arrivals, step=0.04):
    pace, clock = Pace(delay), PictureClock()
    return [
        pace.due(clock.picture(b"", None if n is None else round(n * step * 90000), at))
        for n, at in arrivals
    ]


def test_smoothing_shows_pictures_at_their_own_distances():
    # Arrival is uneven, and three pictures come in one burst.
    times = due(0.15, (0, 100.0), (1, 100.09), (2, 100.2), (3, 100.2), (4, 100.2))
    # Arrival gaps of 90, 110 and 0 ms become the sender's 40 ms. A late
    # picture may move the clock by the drift it is allowed to follow.
    assert times == pytest.approx([100.15, 100.19, 100.23, 100.27, 100.31], abs=0.005)
    assert [b - a for a, b in pairwise(times)] == pytest.approx([0.04] * 4, abs=0.003)


def test_smoothing_is_off_by_default_and_needs_a_sender_time():
    assert due(0, (0, 100.0), (1, 100.09)) == [None, None]
    assert Pace(0.15).due(b"plain") is None
    assert Pace(0.15).due(Picture.taken(b"", 100.0)) is None
    # Without the sender's time a picture is due one delay after it arrived.
    assert due(0.15, (None, 100.3)) == pytest.approx([100.45])


def test_smoothing_follows_a_slower_sender_and_starts_anew_after_a_jump():
    # The sender's clock loses 1 %: without following it, the pictures of the
    # last seconds would all be overdue.
    arrivals = [(n, 100 + n * 0.0404) for n in range(1500)]
    times = due(0.15, *arrivals)
    assert all(
        0.14 < at - arrived < 0.16
        for at, (_, arrived) in zip(times, arrivals, strict=True)
    )
    jump = due(0.15, (0, 100.0), (90000, 100.04), (90001, 100.3))
    assert jump == pytest.approx([100.15, 100.19, 100.23], abs=0.006)


def test_the_view_holds_a_picture_until_it_is_due(monkeypatch):
    async def run():
        view = cam.CameraView(None, NS(options={}), None)
        slept = AsyncMock()
        monkeypatch.setattr(cam.asyncio, "sleep", slept)
        monkeypatch.setattr(cam, "monotonic", lambda: 100.0)
        await view.pace(b"plain")
        view._pace = NS(due=Mock(side_effect=[100.12, 99.9, 150.0, None]))
        for _ in range(4):
            await view.pace(b"picture")
        # Overdue pictures and implausible waits go out at once.
        slept.assert_awaited_once()
        assert slept.await_args.args[0] == pytest.approx(0.12)

    asyncio.run(run())


def clip(tmp_path, size=(320, 192)):
    import av
    import numpy as np
    from PIL import Image

    from custom_components.bticino_c3x2.ring_capture import mux

    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = *size, "yuv420p"
    encoder.options = {"preset": "ultrafast", "tune": "zerolatency"}
    pictures = [
        (
            n / 10,
            bytes(
                encoder.encode(
                    av.VideoFrame.from_image(Image.new("RGB", size, "green"))
                )[0]
            ),
        )
        for n in range(5)
    ]
    path = tmp_path / "clip.mp4"
    mux(path, pictures, (np.sin(np.arange(24000) * 0.1) * 16000).astype("int16"))
    return path


@pytest.mark.parametrize("listening", [True, False])
def test_a_stream_carries_its_sound_only_for_a_listener(
    monkeypatch, tmp_path, listening
):
    path = clip(tmp_path)
    real_open = cam.av.open
    opened = Mock(side_effect=lambda *_a, **_kw: real_open(str(path)))
    monkeypatch.setattr(cam.av, "open", opened)
    parts = list(
        cam.demux(
            "rtsp://example.invalid/live", 48, Event(), sound=NS(listening=listening)
        )
    )
    assert "allowed_media_types" not in opened.call_args.kwargs["options"]
    sound = [part for part in parts if isinstance(part, panel_sound.Samples)]
    pictures = [part for part in parts if not isinstance(part, panel_sound.Samples)]
    assert len(pictures) == 5
    assert all(p.startswith(b"%48 H 320 192 ") for p in pictures)
    # Each picture keeps its sender's time for smoothing.
    assert [round(b.source - a.source, 3) for a, b in pairwise(pictures)] == [0.1] * 4
    assert all(p.arrived is not None for p in pictures)
    if listening:
        heard = b"".join(sound)
        assert 23000 <= len(heard) // 4 <= 26000
        # A live view's sound arrives at its own level; the slider sets the rest.
        assert 12000 < max(memoryview(heard).cast("h")) < 20000
    else:
        # Muted sound is not decoded. One empty part offers the button.
        assert sound == [b""]
    silent = list(cam.demux("rtsp://example.invalid/live", 48, Event()))
    assert len(silent) == 5
    assert not any(isinstance(part, panel_sound.Samples) for part in silent)


@pytest.mark.parametrize("listening", [True, False])
def test_a_scaled_stream_keeps_its_sound_and_its_times(
    monkeypatch, tmp_path, listening
):
    from itertools import count

    path = clip(tmp_path, (1936, 1088))
    real_open = cam.av.open
    monkeypatch.setattr(cam.av, "open", lambda *_a, **_kw: real_open(str(path)))
    # A second passes between two readings, so no picture is left out.
    clock = count(100)
    monkeypatch.setattr(cam, "monotonic", lambda: next(clock))
    address = "rtsp://example.invalid/live"
    with pytest.raises(cam.CameraClosed) as refused:
        list(cam.demux(address, 48, Event(), sound=NS(listening=listening)))
    assert refused.value.reason == "unsupported_resolution"
    parts = list(
        cam.demux(address, 48, Event(), resize=True, sound=NS(listening=listening))
    )
    sound = [part for part in parts if isinstance(part, panel_sound.Samples)]
    pictures = [part for part in parts if not isinstance(part, panel_sound.Samples)]
    assert len(pictures) == 5
    assert all(p.startswith(b"%48 J 704 400 ") for p in pictures)
    # Scaled pictures keep their sender's time for smoothing too.
    assert [round(b.source - a.source, 3) for a, b in pairwise(pictures)] == [0.1] * 4
    assert all(p.arrived is not None for p in pictures)
    if listening:
        heard = b"".join(sound)
        assert 23000 <= len(heard) // 4 <= 26000
        assert 12000 < max(memoryview(heard).cast("h")) < 20000
    else:
        assert sound == [b""]
    silent = list(cam.demux(address, 48, Event(), resize=True))
    assert len(silent) == 5
    assert not any(isinstance(part, panel_sound.Samples) for part in silent)


def test_a_view_passes_sound_to_the_speaker_and_pictures_to_the_panel(monkeypatch):
    async def run():
        def fake(source, index, stop, *, verify_ssl, resize, sound):
            yield PART
            yield cam.packet(index, "H", 320, 192, b"data")

        monkeypatch.setattr(cam, "demux", fake)
        loop = asyncio.get_running_loop()
        hass = NS(
            async_add_executor_job=lambda f, *args: loop.run_in_executor(None, f, *args)
        )
        view = cam.CameraView(hass, NS(options={}), None)
        view.send = AsyncMock()
        offered = []
        await view._forward(
            48,
            "camera.x",
            "rtsp://example.invalid/live",
            sound=NS(offer=offered.append),
        )
        assert offered == [PART]
        view.send.assert_awaited_once_with(b"%48 H 320 192 0 4\ndata")

    asyncio.run(run())


def smoothed(monkeypatch, source):
    monkeypatch.setattr(cam, "demux", source)
    loop = asyncio.get_running_loop()
    hass = NS(
        async_add_executor_job=lambda f, *args: loop.run_in_executor(None, f, *args)
    )
    view = cam.CameraView(hass, NS(options={cam.OPTION: {"smooth": True}}), None)
    view._pace = Pace(view.delay)
    return view


def test_a_smoothed_stream_keeps_reading_while_a_picture_waits(monkeypatch):
    async def run():
        read = []

        def burst(source, index, stop, *, verify_ssl, resize, sound):
            # One picture on time, then three that were held up arrive together.
            clock = PictureClock()
            read.append(0)
            yield clock.picture(b"\x00", 0, cam.monotonic())
            stop.wait(0.125)
            arrived = cam.monotonic()
            for n in range(1, 4):
                read.append(n)
                yield clock.picture(bytes([n]), n * 3600, arrived)

        view = smoothed(monkeypatch, burst)
        sent = []

        async def send(data):
            sent.append((asyncio.get_running_loop().time(), data, len(read)))

        view.send = send
        began = asyncio.get_running_loop().time()
        await view._forward(48, "camera.x", "rtsp://example.invalid/live")
        assert [data for _, data, _ in sent] == [bytes([n]) for n in range(4)]
        # Everything was read while the first picture waited for its turn.
        assert sent[0][2] == 4
        assert sent[0][0] - began >= cam.SMOOTH_SECONDS - 0.01
        gaps = [b[0] - a[0] for a, b in pairwise(sent)]
        assert gaps == pytest.approx([0.04] * 3, abs=0.015)

    asyncio.run(run())


def test_a_smoothed_stream_reports_its_end_like_a_direct_one(monkeypatch):
    async def run():
        def broken(source, index, stop, *, verify_ssl, resize, sound):
            yield cam.packet(index, "H", 320, 192, b"data")
            raise cam.CameraClosed("no_video_track")

        view = smoothed(monkeypatch, broken)
        view.send = AsyncMock()
        with pytest.raises(cam.CameraClosed, match="no_video_track"):
            await view._forward(48, "camera.x", "rtsp://example.invalid/live")
        view.send.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("listening", [True, False])
def test_the_station_camera_sound_is_decoded_only_for_a_listener(listening):
    from aiortc import AudioStreamTrack, VideoStreamTrack

    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        peer = panel_rtc.door_rtc.new_peer()
        stop = asyncio.Event()
        frames, parts, paced = [], [], []
        found = Mock()

        def check():
            if len(frames) >= 3 and found.called and (parts or not listening):
                stop.set()

        async def answer(sdp, session, send):
            await peer.setRemoteDescription(
                panel_rtc.door_rtc.RTCSessionDescription(sdp, "offer")
            )
            peer.addTrack(VideoStreamTrack())
            peer.addTrack(AudioStreamTrack())
            await peer.setLocalDescription(await peer.createAnswer())
            send(panel_rtc.WebRTCAnswer(peer.localDescription.sdp))

        camera = NS(async_handle_async_webrtc_offer=answer, close_webrtc_session=Mock())

        async def sink(data):
            frames.append(data)
            check()

        async def pace(picture):
            paced.append(picture)

        def offer(part):
            parts.append(part)
            check()

        sound = NS(listening=listening, found=found, offer=offer)
        try:
            async with asyncio.timeout(8):
                await panel_rtc.receive(camera, 48, sink, stop, pace=pace, sound=sound)
        finally:
            await peer.close()
        found.assert_called_once()
        assert len(paced) == len(frames)
        assert all(p.arrived is not None for p in paced)
        if listening:
            assert all(isinstance(p, panel_sound.Samples) for p in parts)
            assert all(len(p) and len(p) % 4 == 0 for p in parts)
        else:
            assert not parts

    asyncio.run(run())


def test_a_decoder_queue_without_a_listener_stays_empty():
    from custom_components.bticino_c3x2 import panel_rtc

    loop = Mock()
    sound = NS(listening=False, found=Mock())
    gate = panel_rtc._Audio(sound, loop)
    for _ in range(50):
        gate.put((object(), b"audio"))
    assert gate.empty()
    loop.call_soon_threadsafe.assert_called_once_with(sound.found)
    sound.listening = True
    gate.put((object(), b"audio"))
    assert gate.qsize() == 1
    gate.put(None)
    assert gate.qsize() == 2


def test_the_speaker_commands_differ_only_in_their_limit():
    assert mp.LISTEN != mp.PLAY
    assert mp.LISTEN.replace(str(mp.LISTEN_SECONDS), "45") == mp.PLAY
    assert "--buffer-time=100000" in mp.PLAY


LOUD = panel_sound.Samples(b"\x00\x04" * 1920)


def test_the_slider_maps_to_a_level_that_stays_in_range():
    assert panel_sound.gain(0) == 0
    assert panel_sound.gain(50) == 0.25
    assert panel_sound.gain(100) == 1
    assert panel_sound.DEFAULT_LEVEL == 50
    # Half way up is clearly above the level of a recorded visit.
    assert panel_sound.gain(panel_sound.DEFAULT_LEVEL) > 2 * panel_sound.GAIN
    edge = b"\x00\x80\xff\x7f" * 4
    assert panel_sound.scaled(edge, 100) == edge
    assert panel_sound.scaled(edge, 0) == bytes(len(edge))
    assert panel_sound.scaled(LOUD, 50) == b"\x00\x01" * 1920
    half = memoryview(panel_sound.scaled(edge, 71)).cast("h")
    assert all(-32768 <= value <= 32767 for value in half)


@pytest.mark.parametrize("level", [True, -1, 101, 5.0, "5", None])
def test_a_level_outside_the_slider_is_rejected(level):
    assert not panel_sound.valid_level(level)
    assert panel_sound.valid_level(0) and panel_sound.valid_level(100)


def test_burst_keeps_volume_adjustable_until_playback(monkeypatch):
    async def run():
        _, sound, _, (speaker,) = stage(monkeypatch)
        sound.offer(LOUD * 12)
        await settle(lambda: speaker.stdin.write.called)
        written = speaker.stdin.write.call_count
        assert written < 10
        sound.volume(50, False)
        await settle(lambda: speaker.stdin.write.call_count > written)
        assert speaker.stdin.write.call_args.args[0] == b"\x00\x01" * (
            panel_sound.MAX_WRITE // 2
        )
        sound.mute(True)
        await settle(lambda: speaker.terminate.called)
        await sound.close()

    asyncio.run(run())


def test_the_slider_changes_the_level_of_the_playing_sound(monkeypatch):
    async def run():
        view, sound, _, (speaker,) = stage(monkeypatch, level=50)
        sound.offer(LOUD)
        await settle(lambda: speaker.stdin.write.call_count == 1)
        assert speaker.stdin.write.call_args.args[0] == b"\x00\x01" * 1920
        # Dragged: the same speaker goes on at the new level, nothing is kept.
        sound.volume(100, False)
        sound.offer(LOUD)
        await settle(lambda: speaker.stdin.write.call_count == 2)
        assert speaker.stdin.write.call_args.args[0] == LOUD
        assert view._speaker.await_count == 1 and view.level == 50
        assert told(view) == [b"SOUND 48 1 50\n"]
        # Let go: the view keeps the level and the panel hears it.
        sound.volume(80, True)
        assert view.level == 80 and sound.level == 80
        assert told(view)[-1] == b"SOUND 48 1 80\n"
        speaker.terminate.assert_not_called()
        await sound.close()

    asyncio.run(run())


def test_the_bottom_of_the_slider_mutes_and_keeps_the_level(monkeypatch):
    async def run():
        first, second = process(), process()
        view, sound, _, _ = stage(monkeypatch, level=50, speakers=[first, second])
        sound.offer(LOUD)
        await settle(lambda: first.stdin.write.call_count == 1)
        # Passing the bottom while dragging is silence, not yet a mute.
        sound.volume(0, False)
        sound.offer(LOUD)
        await settle(lambda: first.stdin.write.call_count == 2)
        assert first.stdin.write.call_args.args[0] == bytes(len(LOUD))
        assert not sound.muted
        sound.volume(0, True)
        await settle(lambda: first.terminate.called)
        assert sound.muted and view.muted and view.level == 50
        assert told(view) == [b"SOUND 48 1 50\n", b"SOUND 48 0 50\n"]
        # The speaker button brings the sound back at the level from before.
        sound.mute(False)
        sound.offer(LOUD)
        await settle(lambda: second.stdin.write.called)
        assert second.stdin.write.call_args.args[0] == b"\x00\x01" * 1920
        await sound.close()

    asyncio.run(run())


def test_raising_the_slider_ends_a_muted_start(monkeypatch):
    async def run():
        view, sound, _, (speaker,) = stage(monkeypatch, muted=True, level=50)
        sound.found()
        await settle(lambda: told(view))
        view.restore.assert_awaited_once()
        assert told(view) == [b"SOUND 48 0 50\n"]
        sound.volume(100, False)
        assert sound.listening and not view.muted and view.level == 50
        sound.offer(LOUD)
        await settle(lambda: speaker.stdin.write.called)
        assert speaker.stdin.write.call_args.args[0] == LOUD
        sound.volume(100, True)
        assert view.level == 100
        assert told(view) == [
            b"SOUND 48 0 50\n",
            b"SOUND 48 1 50\n",
            b"SOUND 48 1 100\n",
        ]
        await sound.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("saved", "level"),
    [
        ({"level": 70}, 70),
        ({"level": 100}, 100),
        (None, 50),
        ({}, 50),
        ([], 50),
        ({"level": 0}, 50),
        ({"level": 101}, 50),
        ({"level": "70"}, 50),
        ({"level": True}, 50),
    ],
)
def test_the_level_outlasts_the_window(monkeypatch, saved, level):
    async def run():
        kept = NS(async_load=AsyncMock(return_value=saved), async_delay_save=Mock())
        opened = Mock(return_value=kept)
        monkeypatch.setattr(cam, "sound_store", opened)
        entry = NS(options={})
        view = cam.CameraView("hass", entry, None)
        assert view.level == 50
        await view.restore()
        opened.assert_called_once_with("hass", entry)
        assert view.level == level
        # Asked once per window.
        await view.restore()
        kept.async_load.assert_awaited_once()
        view.remember(level)
        kept.async_delay_save.assert_not_called()
        view.remember(33)
        assert view.level == 33
        assert kept.async_delay_save.call_args.args[0]() == {"level": 33}

    asyncio.run(run())


def test_the_level_is_kept_in_ha_per_entry():
    hass = NS()
    with pytest.MonkeyPatch.context() as patch:
        made = Mock()
        patch.setattr(panel_sound, "Store", made)
        panel_sound.store(hass, NS(entry_id="abc"))
    made.assert_called_once_with(hass, 1, "bticino_c3x2.panel_sound.abc")


def test_the_panels_sound_lines_reach_the_live_view_only_when_valid():
    view = cam.CameraView(None, NS(options={}), None)
    view.sound = NS(index=48, present=True, mute=Mock(), volume=Mock())
    view.control("S 48 0")
    view.sound.mute.assert_called_once_with(True)
    assert view.muted
    view.control("S 48 1")
    assert view.sound.mute.call_args.args == (False,) and not view.muted
    view.control("S 48 70 0")
    view.control("S 48 0 1")
    view.control("S 48 100 1")
    assert [call.args for call in view.sound.volume.call_args_list] == [
        (70, False),
        (0, True),
        (100, True),
    ]
    for line in (
        "S",
        "S 48",
        "S 48 2",
        "S x 1",
        "S 48 101 1",
        "S 48 50 2",
        "S 48 -1 1",
        "S 48 50 1 1",
        "S 4800 1",
        "S 48 1.0",
        # Another view's slot.
        "S 49 1",
        "S 49 50 1",
    ):
        view.control(line)
    assert view.sound.mute.call_count == 2 and view.sound.volume.call_count == 3
    # No live sound: nothing to set.
    view.sound = None
    view.control("S 48 50 1")


def test_the_first_sound_of_a_window_plays_at_the_kept_level(monkeypatch):
    async def run():
        view, sound, _, (speaker,) = stage(monkeypatch, level=50)

        async def restore():
            view.level = 100

        view.restore = AsyncMock(side_effect=restore)
        sound.offer(LOUD)
        await settle(lambda: speaker.stdin.write.called)
        assert speaker.stdin.write.call_args.args[0] == LOUD
        assert told(view) == [b"SOUND 48 1 100\n"]
        await sound.close()

    asyncio.run(run())


def frame(value=1000):
    import av
    import numpy as np

    sound = av.AudioFrame.from_ndarray(
        np.full((1, 1920), value, "<i2"), format="s16", layout="stereo"
    )
    sound.sample_rate = 48000
    return sound


class MediaEnded(Exception):
    pass


def shared_view(*, kind="view", opens=None):
    """Another station's camera with one running session, and what it hands out."""
    from custom_components.bticino_c3x2.camera import EntranceStream

    frames = asyncio.Queue()
    taps = []

    class Tap:
        stopped = False

        async def recv(self):
            item = await frames.get()
            if item is None:
                raise MediaEnded
            return item

        def stop(self):
            self.stopped = True

    def tap():
        taps.append(Tap())
        return taps[-1]

    async def watch(unit):
        while True:
            yield b"picture"
            await asyncio.sleep(0.005)

    stream = NS(
        watch=watch,
        kind=kind,
        peer=NS(tap=tap),
        rtc=NS(MediaStreamError=MediaEnded),
        open_sound=AsyncMock(side_effect=opens),
    )
    entity = EntranceStream()
    entity.entry = NS(unique_id="second")
    entity._active = lambda: True
    entity.coordinator = NS(data=NS(identity="second"), door_stream=stream)
    panel = NS(unique_id="first", runtime_data=NS(data=NS(identity="first")))
    return entity, panel, stream, frames, taps


def listener(*, muted=False):
    heard = []
    sound = NS(
        muted=muted,
        wanted=asyncio.Event(),
        found=Mock(),
        hear=heard.append,
    )

    def mute(muted):
        sound.muted = muted
        sound.wanted.clear() if muted else sound.wanted.set()

    sound.mute = mute
    mute(muted)
    return sound, heard


def test_another_stations_view_is_heard_like_a_browsers():
    async def run():
        entity, panel, stream, frames, taps = shared_view()
        sound, heard = listener()
        pictures = entity.panel_pictures(panel, sound)
        assert await anext(pictures) == b"picture"
        sound.found.assert_not_called()
        assert await anext(pictures) == b"picture"
        await settle(lambda: taps)
        sound.found.assert_called_once_with()
        stream.open_sound.assert_awaited_once_with()
        first = frame()
        frames.put_nowait(first)
        await anext(pictures)
        await settle(lambda: heard)
        assert heard == [first]
        await pictures.aclose()
        assert taps[0].stopped and len(taps) == 1

    asyncio.run(run())


def test_a_muted_display_does_not_open_the_views_sound():
    async def run():
        entity, panel, stream, _, taps = shared_view()
        sound, _ = listener(muted=True)
        pictures = entity.panel_pictures(panel, sound)
        for _ in range(4):
            await anext(pictures)
        # The button is offered. The station is asked for nothing.
        sound.found.assert_called_once_with()
        stream.open_sound.assert_not_awaited()
        assert not taps
        sound.mute(False)
        await anext(pictures)
        await settle(lambda: taps)
        stream.open_sound.assert_awaited_once_with()
        await pictures.aclose()

    asyncio.run(run())


def test_a_call_keeps_its_sound_from_the_other_display():
    async def run():
        entity, panel, stream, _, taps = shared_view(kind="call")
        sound, _ = listener()
        pictures = entity.panel_pictures(panel, sound)
        for _ in range(4):
            await anext(pictures)
        sound.found.assert_not_called()
        stream.open_sound.assert_not_awaited()
        assert not taps
        await pictures.aclose()

    asyncio.run(run())


def test_a_view_that_cannot_be_heard_stays_silent_until_asked_again():
    async def run():
        entity, panel, stream, _, taps = shared_view(
            opens=[StationError("no_call"), None]
        )
        sound, _ = listener()
        pictures = entity.panel_pictures(panel, sound)
        for _ in range(4):
            await anext(pictures)
        assert sound.muted and not taps
        assert stream.open_sound.await_count == 1
        sound.mute(False)
        await anext(pictures)
        await settle(lambda: taps)
        assert stream.open_sound.await_count == 2
        await pictures.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("change", ["takeover", "identity", "ended"])
def test_shared_sound_ends_with_its_session(change):
    async def run():
        entity, panel, stream, frames, taps = shared_view()
        sound, heard = listener()
        pictures = entity.panel_pictures(panel, sound)
        for _ in range(3):
            await anext(pictures)
        await settle(lambda: taps)
        if change == "takeover":
            stream.peer = NS(tap=Mock())
            frames.put_nowait(frame())
            await settle(lambda: taps[0].stopped)
            assert not heard
            stream.peer.tap.assert_not_called()
        elif change == "identity":
            entity.coordinator.data.identity = "other"
            assert [p async for p in pictures] == []
            assert taps[0].stopped
        else:
            frames.put_nowait(None)
            await settle(lambda: taps[0].stopped)
            # The pictures of the view go on without its sound.
            assert await anext(pictures) == b"picture"
        await pictures.aclose()
        assert len(taps) == 1

    asyncio.run(run())


@pytest.mark.parametrize("own", ["first", None])
def test_a_stations_own_camera_shares_neither_picture_nor_sound(own):
    async def run():
        entity, panel, stream, _, taps = shared_view()
        entity.entry.unique_id = own
        entity.coordinator.data.identity = own
        sound, _ = listener()
        assert [p async for p in entity.panel_pictures(panel, sound)] == []
        sound.found.assert_not_called()
        stream.open_sound.assert_not_awaited()
        assert not taps

    asyncio.run(run())


def test_decoded_sound_is_converted_only_for_a_listener(monkeypatch):
    async def run():
        _, sound, _, (speaker,) = stage(monkeypatch, muted=True)
        made = Mock(side_effect=panel_sound.resampler)
        monkeypatch.setattr(panel_sound, "resampler", made)
        sound.hear(frame())
        made.assert_not_called()
        assert not sound.present and not sound.wanted.is_set()
        sound.found()
        sound.mute(False)
        assert sound.wanted.is_set()
        sound.hear(frame())
        sound.hear(frame())
        made.assert_called_once_with()
        await settle(lambda: speaker.stdin.write.called)
        assert speaker.stdin.write.call_args.args[0] == frame().to_ndarray().tobytes()
        sound.mute(True)
        assert not sound.wanted.is_set()
        await sound.close()

    asyncio.run(run())


def test_the_view_hands_its_sound_to_the_other_stations_camera(monkeypatch):
    async def run():
        seen = []

        class Entity:
            entry = "source"

            async def panel_pictures(self, destination, sound=None, talk=None):
                seen.append((destination, sound, talk))
                return
                yield

        row = NS(platform=cam.DOMAIN, config_entry_id="remote")
        monkeypatch.setattr(cam.er, "async_get", lambda _: NS(async_get=lambda _: row))
        monkeypatch.setattr(cam, "remote_station", lambda *_: True)
        monkeypatch.setattr(
            cam.camera, "get_camera_from_entity_id", lambda *_: Entity()
        )
        loop = asyncio.get_running_loop()
        hass = NS(
            async_add_executor_job=lambda f, *args: loop.run_in_executor(
                None, f, *args
            ),
            config_entries=NS(async_get_entry=lambda _: "source"),
        )
        view = cam.CameraView(hass, NS(options={}), None)
        view.platform = Mock(return_value=cam.DOMAIN)
        sound = object()
        view.talk = talk = object()
        await view._stream(48, "camera.x", sound)
        assert seen == [(view.entry, sound, talk)]

    asyncio.run(run())


def test_packed_samples_exclude_plane_padding():
    import av

    frame = av.AudioFrame(format="s16", layout="stereo", samples=13, align=64)
    plane = frame.planes[0]
    assert plane.buffer_size > frame.samples * 4
    plane.update(bytes(range(plane.buffer_size)))
    for level in (1, panel_sound.GAIN):
        expected = (frame.to_ndarray() * level).astype("<i2").tobytes()
        actual = panel_sound.packed_samples(frame, level)
        assert isinstance(actual, panel_sound.Samples)
        assert actual == expected
