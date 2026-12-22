"""Optional station audio receive processing on real frames and packets."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import av
import numpy as np
import pytest
from aiortc.rtp import RtpPacket
from test_door_audio import pcm

from custom_components.bticino_c3x2 import audio_network as network
from custom_components.bticino_c3x2 import door_rtc, ring_capture
from custom_components.bticino_c3x2.audio_filters import (
    ClickFilter,
    Compressor,
    HumFilter,
    WindFilter,
)


def test_repair_one_missing_opus_frame_with_real_redundancy():
    recovery = network.Recovery.open()
    if not recovery:
        pytest.skip("libopus with LBRR detection required")
    encoder = av.CodecContext.create("libopus", "w")
    encoder.format = "s16"
    encoder.layout = "mono"
    encoder.sample_rate = 48000
    encoder.bit_rate = 18000
    encoder.time_base = pcm().time_base
    encoder.options = {"application": "voip", "fec": "1", "packet_loss": "25"}
    repaired = []
    for i in range(12):
        samples = (np.sin(np.arange(960) * np.pi / 120) * 4000).astype(np.int16)
        frame = av.AudioFrame.from_ndarray(
            samples[None, :], format="s16", layout="mono"
        )
        frame.sample_rate = 48000
        frame.pts = i * 960
        frame.time_base = encoder.time_base
        data = bytes(encoder.encode(frame)[0])
        if i not in (5, 8, 9) and (found := recovery.recover(frame, data, lost=i == 6)):
            repaired.append(found)
    assert recovery.repaired == 1
    assert [f.pts for f in repaired] == [4800]
    assert np.max(np.abs(repaired[0].to_ndarray())) > 100


def test_pause_gain_speech_and_unmodified_payload():
    gate = network.PauseFilter()
    quiet = pcm()
    quiet.planes[0].update(np.full(1920, 20, dtype=np.int16).tobytes())
    quiet.opaque = b"original"
    for _ in range(12):
        lowered = gate.apply(quiet)
    assert lowered.to_ndarray().max() == 5 and lowered.opaque is None
    loud = pcm()
    assert gate.apply(loud).to_ndarray()[0, -1] == 257
    assert gate.apply(loud) is loud
    assert gate.apply(quiet) is quiet


def test_jitter_reserve_shrinks_and_missing_packet_does_not_stall(monkeypatch):
    now = 0
    monkeypatch.setattr(network, "time", SimpleNamespace(monotonic=lambda: now))
    buf = network.AdaptiveBuffer()
    seen = []
    for i in range(210):
        now += 0.05 if i in (2, 3) else 0.02
        if i == 6:
            continue
        p = RtpPacket(sequence_number=i, timestamp=i * 960)
        p._data = bytes([i])
        seen.extend(f.timestamp // 960 for f in buf.add(p)[1])
        if i == 3:
            assert buf._keep == 3
        if i == 13:
            assert 7 in seen and 6 not in seen
    assert buf._keep == 1
    assert seen == [i for i in range(208) if i != 6]


def test_fec_request_is_scoped_to_opus_and_idempotent():
    sdp = "m=video 9 RTP/AVP 111\r\na=rtpmap:111 H264/90000\r\nm=audio 9 RTP/AVP 111\r\na=rtpmap:111 opus/48000/2\r\na=fmtp:111 minptime=10;useinbandfec=0\r\n"
    got = network.request_fec(sdp)
    assert network.request_fec(got) == got == sdp.replace("fec=0", "fec=1")


def test_sync_and_anonymous_statistics(monkeypatch):
    async def run():
        opts = {
            "door_recording_sync": True,
            "door_audio_stats": True,
            "door_loss_mode": "fec",
        }
        peer = door_rtc.Receiver("127.0.0.1", "127.0.0.1", lambda _: None, options=opts)
        try:
            monkeypatch.setattr(
                "aioice.ice.get_host_addresses", lambda **_: ["127.0.0.1"]
            )
            offer, _ = await peer.offer()
            assert ("useinbandfec=1" in offer["sdp"]) == (peer.recovery is not None)
            tap = peer.tap()
            peer._deliver(pcm(4800))
            peer._deliver(pcm(6720))
            frames = [await tap.recv(), await tap.recv()]
            assert [f.pts for f in frames] == [0, 1920]
            samples = ring_capture.join_sound(
                [(f.pts / 48000, f) for f in frames], 1, sync=True
            )
            assert len(samples) == 2880 and not samples[960:1920].any()
            peer.pc.getStats = AsyncMock(
                return_value={
                    "private": SimpleNamespace(
                        type="inbound-rtp",
                        kind="audio",
                        packetsReceived=100,
                        packetsLost=3,
                        jitter=0.007,
                    ),
                    "other": SimpleNamespace(
                        type="remote-inbound-rtp", kind="audio", roundTripTime=0.016
                    ),
                }
            )
            stats = await peer.audio_stats()
            assert stats["round_trip_ms"] == 16 and stats["jitter_ms"] == 7
            assert stats["lost"] == 3 and "private" not in str(stats)
        finally:
            await peer.close()

    asyncio.run(run())


def test_precise_filter_cuts_only_the_hum_grid_and_preserves_the_clock():
    filt = HumFilter()
    centers = np.arange(75, 401, 25)
    other = np.array([112, 187, 312, 511, 2000])
    t = np.arange(96000) / 48000
    signal = np.sum(
        [900 * np.sin(2 * np.pi * f * t) for f in [*centers, *other]], axis=0
    ).astype(np.int16)
    samples = []
    for i, block in enumerate(signal.reshape(-1, 960)):
        frame = pcm(960 * i)
        frame.planes[0].update(np.repeat(block, 2).tobytes())
        frame.opaque = b"unfiltered"
        result = filt.apply(frame)
        assert result.opaque is None and frame.opaque == b"unfiltered"
        assert result.pts == frame.pts and result.time_base == frame.time_base
        assert result.samples == 960 and result.sample_rate == 48000
        samples.append(result.to_ndarray().ravel()[::2])
    spectrum = np.abs(np.fft.rfft(np.concatenate(samples)[-48000:]))
    original = np.abs(np.fft.rfft(signal[-48000:]))
    assert np.all(spectrum[centers] < original[centers] * 0.14)
    assert np.all(spectrum[other] > original[other] * 0.90)


def test_precise_failure_keeps_audio_and_only_tries_once(monkeypatch):
    filt = HumFilter()
    calls = []

    def unavailable(*args):
        calls.append(args)
        raise ValueError("unavailable")

    monkeypatch.setattr(filt, "_build", unavailable)
    frame = pcm()
    assert filt.apply(frame) is frame and filt.apply(frame) is frame
    assert len(calls) == 1


def test_precise_filters_once_for_all_listeners_and_leaves_return_audio_alone():
    async def run():
        for mode in ("strong", "precise", "adaptive"):
            peer = door_rtc.Receiver(
                "127.0.0.1",
                "127.0.0.1",
                lambda _: None,
                options={"door_hum_filter": mode},
            )
            try:
                taps = [peer.tap(), peer.tap()]
                frame = pcm()
                frame.opaque = b"original"
                peer._deliver(frame)
                a, b = [tap.frames.get_nowait() for tap in taps]
                assert a is b
                assert a.opaque == (None if mode != "strong" else b"original")
                assert peer.bridge.frames.empty()
            finally:
                await peer.close()

    asyncio.run(run())


def tone(i, *tones):
    frame = pcm(i * 960)
    t = (np.arange(960) + i * 960) / 48000
    signal = sum(level * np.sin(2 * np.pi * f * t) for f, level in tones)
    frame.planes[0].update(np.repeat(signal.astype(np.int16), 2).tobytes())
    frame.opaque = b"original"
    return frame


def test_adaptive_filters_only_persistent_lines_then_releases():
    filt = HumFilter(adaptive=True)
    samples = []
    for i in range(150):
        frame = tone(i, (100, 4000), (187, 2000), (150, 3000 if i < 50 else 0))
        result = filt.apply(frame)
        assert not filt.failed
        if i < 74:
            assert not filt.detector.active.any()
        samples.append(result.to_ndarray().ravel()[::2])
    assert np.flatnonzero(filt.detector.active).tolist() == [1]
    spectrum = np.abs(np.fft.rfft(np.concatenate(samples)[-48000:])) / 24000
    assert spectrum[100] < 4000 * 0.14
    assert spectrum[187] > 2000 * 0.9
    for i in range(150, 260):
        filt.apply(tone(i, (187, 2000)))
    assert not filt.detector.gain.any()
    restored = filt.apply(tone(260, (100, 4000)))
    assert restored.to_ndarray().max() > 3900


def test_wind_reduces_rumble_and_releases_clean_audio():
    filt = WindFilter()
    for i in range(25):
        result = filt.apply(tone(i, (50, 5000)))
    assert not filt.failed and result.opaque is None
    assert np.max(np.abs(result.to_ndarray())) < 1000
    for i in range(25, 55):
        frame = tone(i, (800, 5000))
        result = filt.apply(frame)
    assert result is frame


def test_compressor_lifts_quiet_audio_limits_peak_and_preserves_clock():
    filt = Compressor()
    for i in range(40):
        result = filt.apply(tone(i, (800, 1000)))
    assert 1450 < result.to_ndarray().max() <= 1500
    frame = tone(40, (800, 32000))
    result = filt.apply(frame)
    assert 0 < np.abs(result.to_ndarray().astype(float)).max() <= 29000
    assert result.opaque is None and frame.opaque == b"original"
    assert result.pts == frame.pts and result.time_base == frame.time_base


def test_clicks_at_the_start_are_silenced_and_later_loud_sound_stays():
    filt = ClickFilter()
    silence = tone(0, (800, 0))
    assert filt.apply(silence) is silence and filt.left is None
    quiet = tone(0, (800, 1000))
    assert filt.apply(quiet) is quiet
    clicking = tone(1, (800, 1000))
    samples = clicking.to_ndarray().copy()
    samples[0, 1800:1804] = 32000
    clicking.planes[0].update(samples.tobytes())
    result = filt.apply(clicking)
    heard = result.to_ndarray().reshape(-1, 2)
    assert result.opaque is None and result.pts == clicking.pts
    assert np.abs(heard).max() <= 1000 and not heard[900:].any()
    # The margin goes on into the next frame and ends there.
    following = filt.apply(tone(2, (800, 1000))).to_ndarray().reshape(-1, 2)
    assert not following[:900].any()
    last = filt.apply(tone(3, (800, 1000))).to_ndarray().reshape(-1, 2)
    assert last[:1000].any()
    for i in range(4, 80):
        filt.apply(tone(i, (800, 1000)))
    shout = tone(80, (800, 32000))
    assert filt.done and filt.apply(shout) is shout
