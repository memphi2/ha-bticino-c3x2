"""Media helpers shared by the native session tests: a test tone, picture and sound checks."""

import asyncio
from fractions import Fraction

import av
import numpy as np
import pytest
from aiortc import AudioStreamTrack


class Tone(AudioStreamTrack):
    """Paced non-silent audio, so silence cannot pass the speech assertions."""

    def __init__(self, frequency):
        super().__init__()
        self.frequency = frequency
        self.pts = 0
        self.started = None

    async def recv(self):
        now = asyncio.get_running_loop().time
        if self.started is None:
            self.started = now()
        await asyncio.sleep(max(0, self.started + self.pts / 48000 - now()))
        samples = self.pts + np.arange(960)
        tone = (6000 * np.sin(2 * np.pi * self.frequency * samples / 48000)).astype(
            np.int16
        )
        frame = av.AudioFrame.from_ndarray(
            np.repeat(tone, 2).reshape(1, -1), format="s16", layout="stereo"
        )
        frame.sample_rate = 48000
        frame.pts = self.pts
        frame.time_base = Fraction(1, 48000)
        self.pts += 960
        return frame


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.005)


async def decoded_picture(reader):
    decoder = av.CodecContext.create("h264", "r")
    async with asyncio.timeout(8):
        async for picture in reader:
            frames = decoder.decode(av.Packet(picture))
            if frames:
                return frames[0]
    pytest.fail("The real WebRTC peer supplied no decodable H.264 picture")


async def audible(queue):
    async with asyncio.timeout(5):
        while True:
            frame = await queue.get()
            if np.max(np.abs(frame.to_ndarray().astype(np.int32))) > 1000:
                return frame
