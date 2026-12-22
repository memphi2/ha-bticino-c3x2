"""Timing and payload checks for the two independent WebRTC connections."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiortc.jitterbuffer import JitterBuffer, JitterFrame
from aiortc.mediastreams import MediaStreamError
from aiortc.rtp import RtpPacket
from av import AudioFrame, Packet

from custom_components.bticino_c3x2 import door_audio as audio
from custom_components.bticino_c3x2 import speech

OPUS = SimpleNamespace(mimeType="audio/opus", clockRate=48000, channels=2)
PCMU = SimpleNamespace(mimeType="audio/PCMU", clockRate=8000, channels=1)


def sender(codec):
    return SimpleNamespace(_RTCRtpSender__codec=codec)


def pcm(pts=0, samples=960, rate=48000):
    frame = AudioFrame(format="s16", layout="stereo", samples=samples)
    frame.planes[0].update(b"\1" * frame.planes[0].buffer_size)
    frame.sample_rate = rate
    frame.time_base = audio.BASE
    frame.pts = pts
    return frame


def test_relay_requires_the_decoded_timestamp_and_both_codecs():
    async def run():
        source = audio.AudioInput(
            SimpleNamespace(
                recv=AsyncMock(
                    side_effect=[pcm(960), pcm(1920), pcm(2880, samples=480), pcm(3840)]
                )
            )
        )
        for i in range(4):
            source.put((OPUS, JitterFrame(bytes([i]), i * 960)))
        frame = await source.recv()
        assert frame.opaque == b"\1"
        for codec in (None, PCMU, OPUS):
            out = audio.Tap(lambda _: None)
            out.live(sender(codec))
            out.frames.put_nowait(frame)
            result = await out.recv()
            if codec is OPUS:
                assert isinstance(result, Packet) and bytes(result) == b"\1"
            else:
                assert isinstance(result, AudioFrame) and result.opaque is None
            assert result.pts == 0 and frame.pts == 960
        assert (await source.recv()).opaque == b"\2"
        assert (await source.recv()).opaque is None
        source.put((PCMU, JitterFrame(b"x", 3840)))
        assert (await source.recv()).opaque is None
        for n in range(100):
            source.put((OPUS, JitterFrame(b"x", n)))
        assert len(source.pending) == 32

    asyncio.run(run())


def test_station_prefetch_and_reordering():
    def first(station, order):
        track = object()
        receiver = SimpleNamespace(
            track=track,
            _RTCRtpReceiver__started=False,
            _RTCRtpReceiver__decoder_queue=None,
            _RTCRtpReceiver__jitter_buffer=JitterBuffer(capacity=16, prefetch=4),
        )
        pc = SimpleNamespace(
            getTransceivers=lambda: [SimpleNamespace(receiver=receiver)]
        )
        audio.audio_input(pc, track, station=station)
        for i, n in enumerate(order):
            packet = RtpPacket(sequence_number=n, timestamp=960 * n)
            packet._data = bytes([n])
            _, frames = receiver._RTCRtpReceiver__jitter_buffer.add(packet)
            if frames:
                assert frames[0].data == b"\0"
                return i * 20
        return None

    assert first(False, range(6)) == 80
    assert first(True, range(6)) == 40
    assert first(True, [0, 2, 1]) == 40


def test_bridge_stamps_silence_opus_and_partial_reply_without_gaps():
    async def run():
        bridge = audio.Bridge()
        bridge.sender = sender(OPUS)
        silence = await bridge.recv()
        frame = pcm()
        frame.opaque = bytes(silence)
        bridge.push(frame)
        direct = await bridge.recv()
        assert bytes(direct) == bytes(silence)
        muted = await bridge.recv()
        reply = asyncio.create_task(
            speech.speak(bridge, [pcm(samples=480)], lambda: True, preroll=0, tail=0)
        )
        async with asyncio.timeout(2):
            while bridge.frames.empty():
                await asyncio.sleep(0.001)
            last = await bridge.recv()
            assert await reply == 0.01
        assert [p.pts for p in (silence, direct, muted, last)] == [0, 960, 1920, 2880]
        assert bytes(last) != bytes(silence)

    asyncio.run(run())


def test_short_live_queues_keep_recording_separate_and_stop_wakes_waiter():
    async def run():
        bridge = audio.Bridge()
        for i in range(8):
            bridge.push(pcm(960 * i))
        assert bridge.frames.qsize() == 5
        assert bridge.frames.get_nowait().pts == 3 * 960
        bridge.clear()
        for i in range(3):
            bridge.push(pcm(160 * i, 160, 8000))
        converted = bridge.frames.get_nowait()
        assert (converted.sample_rate, converted.samples) == (48000, 960)
        recording = audio.Tap(lambda _: None)
        assert recording.frames.maxsize == 25
        live = audio.Tap(lambda _: None)
        live.live(sender(OPUS))
        assert live.frames.maxsize == 5
        waiting = asyncio.create_task(live.recv())
        await asyncio.sleep(0)
        live.stop()
        with pytest.raises(MediaStreamError):
            await asyncio.wait_for(waiting, 1)

    asyncio.run(run())
