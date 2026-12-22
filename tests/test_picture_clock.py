"""Pictures keep the time they were taken, however they arrive."""

import asyncio
import time
from itertools import pairwise
from types import SimpleNamespace

import pytest
from aiortc.jitterbuffer import JitterFrame

from custom_components.bticino_c3x2 import door_rtc, ring_capture
from custom_components.bticino_c3x2.picture_clock import Picture, PictureClock
from tests.test_live_still import h264

av = pytest.importorskip("av")
STEP = 3600  # 25 pictures a second


def placed(*arrivals):
    """The times of pictures given as (number, arrival), read at the end."""
    clock = PictureClock()
    pictures = [
        clock.picture(b"", None if n is None else n * STEP, at) for n, at in arrivals
    ]
    return [picture.at for picture in pictures]


def test_a_burst_keeps_the_distances_of_its_pictures():
    # Three pictures held up on the way arrive together.
    times = placed((0, 100.0), (1, 100.04), (2, 100.2), (3, 100.2), (4, 100.2))
    assert times == pytest.approx([100.0, 100.04, 100.08, 100.12, 100.16])


def test_late_first_pictures_find_their_place_afterwards():
    times = placed((0, 100.5), (1, 100.5), (25, 101.0), (26, 101.3))
    assert times == pytest.approx([100.0, 100.04, 101.0, 101.04])


@pytest.mark.parametrize("jump", [900 * 25, -900 * 25])
def test_a_jumping_timestamp_starts_anew_at_its_arrival(jump):
    times = placed((0, 100.0), (jump, 100.04), (jump + 1, 100.3))
    assert times == pytest.approx([100.0, 100.04, 100.08])


def test_a_missing_timestamp_gives_the_arrival():
    assert placed((0, 100.0), (None, 100.3)) == pytest.approx([100.0, 100.3])


def test_the_receiver_passes_each_picture_on_with_its_time(monkeypatch):
    arrived = []
    queue = door_rtc._Undecoded(arrived.append)
    now = iter((50.0, 50.2, 50.2))
    monkeypatch.setattr(door_rtc, "time", SimpleNamespace(monotonic=lambda: next(now)))
    for n in range(3):
        queue.put((None, JitterFrame(bytes([n]), n * STEP)))
    assert arrived == [b"\x00", b"\x01", b"\x02"]
    assert [p.at for p in arrived] == pytest.approx([50.0, 50.04, 50.08])


def test_a_recording_and_a_viewer_get_even_pictures_from_bursts(tmp_path):
    pictures = h264(30)
    running = 15

    async def stream():
        began = time.monotonic() - running * 0.04
        # What the running stream already had, then bursts of three.
        for n, picture in enumerate(pictures):
            if n >= running and n % 3 == 0:
                await asyncio.sleep(max(0, began + n * 0.04 - time.monotonic()))
            yield Picture.taken(picture, began + n * 0.04)

    async def exercise():
        recording, _ = await ring_capture._collect(stream(), 2)
        source = stream()
        track = door_rtc.Pictures(None, source, lambda: None)
        sent = [(await track.recv()).pts for _ in pictures]
        await source.aclose()
        return recording, sent

    recording, sent = asyncio.run(exercise())
    # The clip is longer by what came before, nothing is cut at its end.
    assert recording.lead == pytest.approx(running * 0.04, abs=0.05)
    assert recording.seconds == pytest.approx(2 + recording.lead)
    ring_capture.mux(tmp_path / "clip.mp4", recording.pictures, None)
    with av.open(str(tmp_path / "clip.mp4")) as clip:
        base = clip.streams.video[0].time_base
        times = [float(p.pts * base) for p in clip.demux(video=0) if p.pts is not None]
    assert len(times) == len(pictures)
    live = [pts / 90000 for pts in sent[running + 1 :]]
    for seconds in (times, live):
        steps = [b - a for a, b in pairwise(seconds)]
        assert steps == pytest.approx([0.04] * len(steps), abs=0.002)


def test_a_view_is_recorded_once_it_has_settled(monkeypatch):
    monkeypatch.setattr(ring_capture, "VIEW_START_SECONDS", 0.2)
    monkeypatch.setattr(
        ring_capture, "starts_picture_group", lambda picture: picture.startswith(b"k")
    )
    opened = []

    class Heard:
        def __init__(self):
            self.frames = asyncio.Queue()

        async def recv(self):
            await asyncio.sleep(0.02)
            return SimpleNamespace(pts=None)

        def stop(self):
            opened.append("stopped")

    async def sound():
        opened.append("opened")
        return SimpleNamespace(tap=Heard)

    async def stream():
        for n in range(40):
            yield Picture.taken(b"k%d" % n if n % 10 == 0 else b"p", time.monotonic())
            await asyncio.sleep(0.03)

    view = SimpleNamespace(kind="view")
    recording, _ = asyncio.run(ring_capture._collect(stream(), 0.3, sound, view))
    # The sound opens once, at the first picture: its start passes unheard.
    assert opened == ["opened", "stopped"]
    assert recording.pictures[0] == (0, b"k10")
    assert recording.lead == pytest.approx(0, abs=0.02)
    assert 0 <= recording.sound[0][0] < 0.1


def test_viewer_spaces_startup_bursts_without_accumulating_delay(monkeypatch):
    async def exercise():
        now = 100.0

        async def sleep(delay):
            nonlocal now
            now += delay

        monkeypatch.setattr(door_rtc, "time", SimpleNamespace(monotonic=lambda: now))
        monkeypatch.setattr(door_rtc, "asyncio", SimpleNamespace(sleep=sleep))
        track = door_rtc.Pictures(None, None, lambda: None)

        async def send(at):
            await track._pace_start(Picture.taken(b"x", at))
            return now

        assert await send(100.0) == 100
        now = 100.09
        assert await send(100.04) == 100.09
        assert await send(100.08) == pytest.approx(100.12)
        assert await send(100.12) == pytest.approx(100.152)
        now = 100.16
        assert await send(100.16) == pytest.approx(100.184)
        now = 100.20
        assert await send(100.20) == pytest.approx(100.216)
        now = 100.24
        assert await send(100.24) == pytest.approx(100.248)
        now = 100.28
        assert await send(100.28) == pytest.approx(100.28)
        now = 101.5
        for n in range(25):
            assert await send(100.32 + n * 0.04) == 101.5
        assert await send(101.5) == 101.5
        now = 102.2
        assert await send(102.2) == 102.2
        assert await send(102.24) == 102.2

    asyncio.run(exercise())


def test_start_pacing_keeps_h264_and_stops_cleanly(monkeypatch):
    async def exercise():
        arrived = asyncio.Event()

        async def hold(delay):
            assert 0 < delay <= 0.041
            arrived.set()
            await asyncio.sleep(0)
            track.stop()

        async def frames():
            yield Picture.taken(b"next", 50.04)

        monkeypatch.setattr(door_rtc, "time", SimpleNamespace(monotonic=lambda: 50.0))
        monkeypatch.setattr(door_rtc, "asyncio", SimpleNamespace(sleep=hold))
        first = asyncio.get_running_loop().create_future()
        first.set_result(Picture.taken(b"first", 50))
        track = door_rtc.Pictures(first, frames(), lambda: None)
        assert bytes(await track.recv()) == b"first"
        assert not arrived.is_set()
        with pytest.raises(door_rtc.MediaStreamError):
            await track.recv()
        assert arrived.is_set()

    asyncio.run(exercise())


def test_a_long_sound_gap_stays_silent_in_its_place():
    from fractions import Fraction

    import numpy as np

    rate = ring_capture.SOUND_RATE

    def sound(n):
        frame = av.AudioFrame.from_ndarray(
            np.full((1, 960), 1000, dtype=np.int16), format="s16", layout="mono"
        )
        frame.sample_rate, frame.pts, frame.time_base = rate, n * 960, Fraction(1, rate)
        return frame

    class Tap:
        sync = True

        def __init__(self):
            self.count, self.start = 0, None

        async def recv(self):
            # A second of sound, 1.5 s without any, then the rest. Its own
            # times go on as if nothing was missing, as the tap gives them.
            loop = asyncio.get_running_loop()
            self.start = self.start or loop.time()
            due = self.start + self.count * 0.02 + (1.5 if self.count >= 50 else 0)
            await asyncio.sleep(max(0, due - loop.time()))
            self.count += 1
            return sound(self.count - 1)

        def stop(self):
            pass

    async def stream():
        while True:
            yield Picture.taken(b"p", time.monotonic())
            await asyncio.sleep(0.04)

    recording, _ = asyncio.run(
        ring_capture._collect(stream(), 3, SimpleNamespace(tap=Tap))
    )
    samples = ring_capture.join_sound(
        [part for part in recording.sound if part[0] < recording.seconds],
        recording.seconds,
        sync=recording.sync,
    )
    assert recording.sync and len(samples) >= int(2.9 * rate)
    assert samples[int(0.1 * rate) : int(0.9 * rate)].all()
    assert not samples[int(1.2 * rate) : int(2.3 * rate)].any()
    assert samples[int(2.7 * rate) : int(2.9 * rate)].all()
