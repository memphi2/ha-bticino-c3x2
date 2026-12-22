"""Loopback DSP, packet loss and discontinuities without a station."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest
from aiortc.codecs.opus import OpusEncoder
from aiortc.rtp import RtpPacket
from test_audio_network import tone
from test_door_audio import OPUS, pcm

from custom_components.bticino_c3x2 import audio_network, door_audio, door_rtc
from custom_components.bticino_c3x2.spectral_audio import SpeechSpectrum


def test_spectral_noise_reduces_background_and_preserves_a_new_tone():
    filt = SpeechSpectrum(True, False)
    rng = np.random.default_rng(42)
    ratios = []
    for i in range(101):
        frame = tone(i, (1250, 6000 if i >= 95 else 0))
        data = frame.to_ndarray().ravel() + rng.normal(0, 350, 1920)
        frame.planes[0].update(data.astype(np.int16).tobytes())
        out = filt.apply(frame)
        assert out.opaque is None and out.pts == frame.pts
        ratios.append(np.std(out.to_ndarray()) / np.std(data))
    assert np.mean(ratios[75:95]) < 0.8
    assert ratios[-1] > 0.85
    short = pcm(samples=480)
    assert filt.apply(short) is short


def test_dynamic_eq_is_conditional_and_releases():
    filt = SpeechSpectrum(False, True)
    for i in range(40):
        result = filt.apply(tone(i, (450, 4000), (2500, 500)))
    amplitude = abs(np.fft.rfft(result.to_ndarray().ravel()[::2])) / 480
    assert 600 < amplitude[50] < 710
    assert amplitude[9] < 4400
    for i in range(40, 100):
        result = filt.apply(tone(i, (2500, 500)))
    assert 490 < result.to_ndarray().max() < 510


@pytest.mark.parametrize(
    ("sequence_gap", "ssrc", "expected"), [(2, 1, 1), (1, 1, 0), (2, 2, 0), (3, 1, 0)]
)
def test_opus_plc_checks_sequence_wrap_source_and_silence(sequence_gap, ssrc, expected):
    async def exercise():
        recovery = audio_network.Recovery.open(fec=False, plc=True)
        if not recovery:
            pytest.skip("local libopus required")
        encoder = OpusEncoder()
        buf = audio_network.AdaptiveBuffer(adaptive=False)
        track = SimpleNamespace(recv=AsyncMock())
        source = door_audio.AudioInput(track)
        output = []
        for i in range(15):
            frame = tone(i, (500, 4000))
            payload = encoder.encode(frame)[0][0]
            if i == 7:
                continue
            seq = 65529 + i + (sequence_gap - 2 if i > 7 else 0)
            packet = RtpPacket(
                sequence_number=seq & 65535,
                ssrc=ssrc if i > 7 else 1,
                timestamp=i * 960,
            )
            packet._data = payload
            for encoded in buf.add(packet)[1]:
                source.put((OPUS, encoded))
                track.recv.return_value = pcm(encoded.timestamp)
                samples = await source.recv()
                gap = recovery.recover(samples, samples.opaque, lost=source.lost)
                if gap:
                    output.append(gap)
        assert recovery.concealed == len(output) == expected
        if expected:
            assert output[0].pts == 7 * 960 and output[0].samples == 960
            assert np.std(output[0].to_ndarray()) > 100

    asyncio.run(exercise())


def test_plc_only_does_not_request_fec(monkeypatch):
    async def run():
        monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **_: ["127.0.0.1"])
        peer = door_rtc.Receiver(
            "127.0.0.1",
            "127.0.0.1",
            lambda _: None,
            options={"door_loss_mode": "plc", "door_audio_stats": True},
        )
        try:
            offer, _ = await peer.offer()
            assert "useinbandfec=1" not in offer["sdp"]
            stats = await peer.audio_stats()
            assert not stats["fec_available"] and stats["plc_concealed"] == 0
        finally:
            await peer.close()

    asyncio.run(run())


def test_mic_buffer_uses_negotiated_clock_and_preserves_opaque_packets(monkeypatch):
    now = 0
    monkeypatch.setattr(audio_network, "time", SimpleNamespace(monotonic=lambda: now))
    buf = audio_network.AdaptiveBuffer(clock_rates={0: 8000})
    for i in range(210):
        now += 0.02 if i not in (4, 5) else 0.05
        packet = RtpPacket(payload_type=0, sequence_number=i, timestamp=i * 160)
        packet._data = bytes([i])
        for released in buf.add(packet)[1]:
            assert released.data == bytes([released.timestamp // 160])
        if i == 3:
            assert buf._keep == 1
        if i == 105:
            assert buf._keep == 2
        if i == 5:
            assert buf._keep == 3
    assert buf._keep == 1
