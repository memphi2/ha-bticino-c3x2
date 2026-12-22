"""Measure the outgoing signal without opening a physical call."""

import asyncio

import numpy as np
import pytest
from test_audio_network import tone
from test_door_audio import OPUS, pcm, sender

from custom_components.bticino_c3x2 import outdoor_audio
from custom_components.bticino_c3x2.door_audio import Bridge


@pytest.mark.parametrize(
    ("option", "hz", "low", "high"),
    [
        ("mic_highpass", 50, 0.12, 0.20),
        ("mic_highpass", 500, 0.98, 1.02),
        ("mic_presence", 2400, 1.39, 1.43),
        ("mic_deesser", 6000, 0.1, 0.9),
        ("mic_deesser", 500, 0.98, 1.02),
        ("mic_level_mode", 500, 0.75, 0.85),
    ],
)
def test_frequency_response_and_clock(option, hz, low, high):
    bridge = Bridge({option: "compressor" if option == "mic_level_mode" else True})
    for i in range(10):
        frame = tone(i, (hz, 10000))
        bridge.push(frame)
        out = bridge.frames.get_nowait()
        assert out.pts == frame.pts and out.time_base == frame.time_base
        assert out.opaque is None and frame.opaque == b"original"
    ratio = np.std(out.to_ndarray()) / np.std(frame.to_ndarray())
    assert low < ratio < high


def test_gain_before_limiter_and_no_filter_memory_after_mute():
    for mode in ("limiter", "compressor"):
        bridge = Bridge(
            {"mic_level_mode": mode, "mic_gain_db": 12, "mic_highpass": True}
        )
        bridge.push(tone(0, (800, 30000)))
        data = bridge.frames.get_nowait().to_ndarray().astype(float)
        assert 0 < np.max(np.abs(data)) <= 29000
        bridge.clear()
        bridge.push(tone(1, (800, 0)))
        assert not bridge.frames.get_nowait().to_ndarray().any()


def test_only_modified_microphone_requires_reencoding():
    from custom_components.bticino_c3x2.audio_options import recommended_audio

    async def run():
        for gain in (0, -6):
            bridge = Bridge({**recommended_audio(), "mic_gain_db": gain})
            bridge.sender = sender(OPUS)
            frame = tone(0, (500, 4000))
            bridge.push(frame)
            packet = await bridge.recv()
            assert (bytes(packet) == frame.opaque) == (gain == 0)
            bridge.push(frame, announcement=True)
            assert bridge.frames.get_nowait() is frame

    asyncio.run(run())


def test_unavailable_eq_keeps_mic_gain(monkeypatch):
    def missing():
        raise ValueError("unavailable")

    monkeypatch.setattr(outdoor_audio, "Graph", missing)
    bridge = Bridge({"mic_gain_db": -6, "mic_presence": True})
    bridge.push(tone(0, (500, 4000)))
    assert 1990 < bridge.frames.get_nowait().to_ndarray().max() < 2020


def test_sentence_normalization_preserves_dynamics_and_silence():
    frames = [tone(i, (500, level)) for i, level in enumerate([0, 1000, 2000])]
    out = outdoor_audio.normalize_speech(frames)
    assert not out[0].to_ndarray().any()
    assert out[1].to_ndarray().max() > 1000
    assert abs(out[1].to_ndarray().max() * 2 - out[2].to_ndarray().max()) <= 1
    assert outdoor_audio.normalize_speech(frames[:1]) == frames[:1]
    assert outdoor_audio.normalize_speech([pcm(samples=480)])[0].samples == 480


def test_resampled_microphone_is_processed():
    bridge = Bridge({"mic_gain_db": 6})
    for i in range(5):
        bridge.push(pcm(i * 160, 160, 8000))
    result = bridge.frames.get_nowait()
    assert result.sample_rate == 48000 and result.samples == 960
    assert 500 < result.to_ndarray().mean() < 520
