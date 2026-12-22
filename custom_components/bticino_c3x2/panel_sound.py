"""Sound of the camera shown on the panel, on the station speaker."""

import asyncio
import sys
from contextlib import AsyncExitStack
from time import monotonic

import av
import numpy as np
from homeassistant.helpers.storage import Store

from .api import DOMAIN
from .media_player import BUFFER_SECONDS, LISTEN, RATE, speaker_idle

# Share of full scale for recorded visits.
GAIN = 0.1
# The live volume as the panel's slider sets it, in percent.
DEFAULT_LEVEL = 50
# One second of sound in 20 ms parts. Older sound gives way to newer.
PARTS = 50
PCM_PER_SECOND = RATE * 4
# Keep gain adjustable until shortly before playback.
WRITE_AHEAD = 0.06
MAX_WRITE = PCM_PER_SECOND // 40
# Sound that waited longer than this is skipped instead of played late.
STALE_SECONDS = 0.5


class Samples(bytes):
    """Sound for the speaker: 16 bit, stereo. Empty when only its presence is known."""


def resampler():
    return av.AudioResampler(format="s16", layout="stereo", rate=RATE)


def packed_samples(part, level=1):
    """Packed stereo s16 from resampler(), excluding any plane padding."""
    data = memoryview(part.planes[0])[: part.samples * 4]
    if level == 1 and sys.byteorder == "little":
        return Samples(data)
    values = np.frombuffer(data, np.int16)
    if level != 1:
        values = values * level
    return Samples(values.astype("<i2", copy=False))


def samples(convert, frame):
    parts = convert.resample(frame)
    if len(parts) == 1:
        return packed_samples(parts[0])
    return Samples(b"".join(packed_samples(part) for part in parts))


def gain(level):
    """Share of full scale for a slider position.

    Squared, so that equal steps of the slider sound like equal steps. The
    top of the slider plays the camera's sound as it arrived.
    """
    return (level / 100) ** 2


def scaled(data, level):
    """Samples at the slider's level. They never leave the 16 bit range."""
    if level >= 100:
        return data
    if level <= 0:
        return bytes(len(data))
    # A gain below one can only reduce the magnitude.
    return (np.frombuffer(data, "<i2") * gain(level)).astype("<i2").tobytes()


def valid_level(level):
    return type(level) is int and 0 <= level <= 100


def store(hass, entry):
    return Store(hass, 1, f"{DOMAIN}.panel_sound.{entry.entry_id}")


async def remove(hass, entry):
    """Forget the volume of a removed entry."""
    await store(hass, entry).async_remove()


class LiveSound:
    """The sound of one live view.

    The speaker is held only while the view is unmuted and the station is
    free. A ring, a call or another sound ends it until it is asked for again.
    """

    def __init__(self, view, index):
        self.view = view
        self.index = index
        self.muted = view.muted
        # The level of the sound being played. It follows the slider while it
        # is dragged; the view keeps the level that was last let go.
        self.level = view.level
        # The speaker plays what it gets one buffer later. With smoothing on,
        # sound waits for the rest of the pictures' delay.
        self.delay = max(0.0, view.delay - BUFFER_SECONDS)
        self.present = False
        # Set while somebody listens, for a source that opens its sound on demand.
        self.wanted = asyncio.Event()
        if not self.muted:
            self.wanted.set()
        self._convert = None
        self._owner = asyncio.current_task()
        self._parts = asyncio.Queue(maxsize=PARTS)
        self._task = None
        self._told = None

    @property
    def listening(self):
        """Whether sound is worth decoding. Read from decoder threads too."""
        return not self.muted

    def found(self):
        """The camera delivers sound: offer the panel its button."""
        if self.present:
            return
        self.present = True
        self._task = asyncio.create_task(self._run())

    def offer(self, part):
        self.found()
        if self.muted or not part:
            return
        now = monotonic()
        for start in range(0, len(part), MAX_WRITE):
            if self._parts.full():
                self._parts.get_nowait()
            self._parts.put_nowait((now, part[start : start + MAX_WRITE]))

    def hear(self, frame):
        """One decoded frame of a source that decodes its sound anyway."""
        if self.muted:
            return
        if self._convert is None:
            self._convert = resampler()
        self.offer(samples(self._convert, frame))

    def volume(self, level, final):
        """The slider: sound follows it at once, the view keeps where it stops.

        Let go at the bottom it mutes, and the level from before stays.
        """
        if not level:
            if final:
                self.view.muted = True
                self.mute(True)
            else:
                self.level = 0
            return
        if final:
            self.view.remember(level)
        if self.muted:
            self.view.muted = False
            self.mute(False)
        self.level = level
        if final:
            self._tell()

    def mute(self, muted):
        self.muted = muted
        if muted:
            self.wanted.clear()
            while not self._parts.empty():
                self._parts.get_nowait()
            # Wake the player so that it gives the speaker back.
            self._parts.put_nowait(None)
        else:
            self.wanted.set()
            self.level = self.view.level
        self._tell()

    def _tell(self):
        state = (int(not self.muted), self.view.level)
        if self.present and state != self._told and self.view.task is self._owner:
            self._told = state
            self.view.writer.write(
                f"SOUND {self.index} {state[0]} {state[1]}\n".encode()
            )

    async def _run(self):
        # The first sound of a window fetches the level HA kept.
        await self.view.restore()
        self.level = self.view.level
        self._tell()
        while True:
            part = await self._parts.get()
            if part is None or self.muted:
                continue
            async with AsyncExitStack() as stack:
                speaker = await self.view._speaker(stack, LISTEN)
                due = 0.0
                lost = True
                try:
                    while speaker and speaker.exit_status is None:
                        if part is None or self.muted:
                            lost = False
                            break
                        arrived, data = part
                        # SSH drain only measures transport backpressure.
                        wait = (
                            max(arrived + self.delay, due - WRITE_AHEAD) - monotonic()
                        )
                        if wait > 0:
                            await asyncio.sleep(wait)
                        now = monotonic()
                        if self.muted:
                            lost = False
                            break
                        if not speaker_idle(self.view.entry):
                            break
                        if now - arrived - self.delay < STALE_SECONDS:
                            due = max(now, due) + len(data) / PCM_PER_SECOND
                            speaker.stdin.write(scaled(data, self.level))
                            async with asyncio.timeout(0.3):
                                await speaker.stdin.drain()
                        part = await self._parts.get()
                except (OSError, TimeoutError):
                    pass
                finally:
                    if speaker and speaker.exit_status is None:
                        speaker.terminate()
            if lost and not self.muted:
                # Never take the speaker back unasked.
                self.mute(True)

    async def close(self):
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
