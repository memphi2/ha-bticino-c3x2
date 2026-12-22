"""Read the station's new photo of one addressed entrance call."""

import asyncio
import re
from time import monotonic

import aiohttp

from . import bus_frames
from .api import StationError, agent
from .door_session import entrance_supported

MAX_BYTES = 2 * 1024 * 1024
PHOTO_TTL = 45
CALL_PREFIXES = ("*8*1#", "*8*3#", "*8*4#", "*8*6#", "*8*9#", "*7*219", "*#8**35*0*")
# Device, inode, length and nanosecond mtime distinguish consecutive captures.
STAMP = re.compile(r"[0-9]+:[0-9]+:[0-9]+:[0-9]+\.[0-9]{9}")


async def photo_stamp(client):
    """Identify the station's current photo, so that a newer one can be told."""
    stamp = ((await client.output("/ring-photo")) or "").strip()
    return stamp if stamp == "absent" or STAMP.fullmatch(stamp) else None


async def newer_photo(client, baseline):
    """The complete JPEG the station wrote since the baseline, or nothing."""
    try:
        async with client.stream(
            "POST", "/ring-photo/read", {"after": baseline}
        ) as content:
            try:
                await content.readexactly(MAX_BYTES + 1)
            except asyncio.IncompleteReadError as eof:
                image = eof.partial
            else:
                return None  # Over the limit; close without draining the body.
    except (StationError, aiohttp.ClientError, TimeoutError):
        return None
    if 4 < len(image) and image.startswith(b"\xff\xd8") and image.endswith(b"\xff\xd9"):
        return image
    return None


class RingPreview:
    """The entrance camera's view of the entry's bus feed (floor_bus.BusFeed).

    The feed hands over live frames and monitor reports; watch() handles them
    in order, apart from the feed, so a photo read never holds up the
    registry or the event entities.
    """

    def __init__(self, on_ring=None):
        self.on_ring = on_ring
        self.epoch = None
        self.sequence = None
        # (kind, data, call id) from the feed; None: its connection ended.
        self.queue = asyncio.Queue(maxsize=32)
        self.reset()

    def feed(self, kind, data, call_id):
        if kind == "frame":
            frame = data.get("frame")
            if not isinstance(frame, str) or not frame.startswith(CALL_PREFIXES):
                return
            data = {"frame": frame}
        elif kind == "monitor" and data.get("method") == "webrtc.onScreenshot":
            data = {"method": "webrtc.onScreenshot"}
        else:
            return
        if self.queue.full():
            self.lost()
        self.queue.put_nowait((kind, data, call_id))

    def lost(self):
        # After overflow a partial call sequence cannot identify a photo.
        if self.queue.full():
            while not self.queue.empty():
                self.queue.get_nowait()
        self.queue.put_nowait(None)

    def reset(self):
        self.baseline = None
        self.caller = False
        self.since = 0.0
        self.image = None

    def current(self):
        return self.image if monotonic() - self.since < PHOTO_TTL else None

    async def read_new(self, client):
        """The photo taken since the baseline, or nothing."""
        return await newer_photo(client, self.baseline)

    async def event(self, client, kind, data):
        if kind == "frame":
            frame = data["frame"]
            if bus_frames.entrance_ring(frame):
                self.reset()
                self.since = monotonic()
                if self.on_ring is not None:
                    # The call's video offer follows the ring.
                    await self.on_ring()
                self.baseline = await photo_stamp(client)
            elif bus_frames.entrance_caller(frame) is not None:
                self.caller = self.baseline is not None
            elif bus_frames.floor_call(frame) or bus_frames.floor_release(frame):
                # The floor bell takes nothing from the entrance call.
                return
            elif frame.startswith(CALL_PREFIXES):
                self.reset()
        elif (
            kind == "monitor"
            and data.get("method") == "webrtc.onScreenshot"
            and self.caller
            and monotonic() - self.since < 10
        ):
            # The photo may not be complete yet when the report comes: read
            # it up to three times.
            for delay in (0, 0.15, 0.35):
                await asyncio.sleep(delay)
                image = await self.read_new(client)
                if image is not None:
                    self.image = image
                    break
            self.caller = False

    async def watch(self, hass, entry, changed):
        def expire():
            self.reset()
            changed()

        loop = asyncio.get_running_loop()
        expiry = None
        try:
            while True:
                item = await self.queue.get()
                since = self.since
                previous = self.image
                if item is None:
                    self.reset()
                # The outdoor units come from the station's module list, which
                # the coordinator holds.
                elif entrance_supported(entry.runtime_data.data):
                    kind, data, call_id = item
                    epoch, _, number = (call_id or "").rpartition("-")
                    self.epoch = epoch or None
                    self.sequence = int(number) if number.isdigit() else None
                    try:
                        async with asyncio.timeout(4):
                            await self.event(agent(hass, entry.data), kind, data)
                    except (OSError, RuntimeError, ValueError, StationError):
                        self.reset()
                if self.since != since:
                    if expiry is not None:
                        expiry.cancel()
                        expiry = None
                    if self.since:
                        remaining = PHOTO_TTL - (monotonic() - self.since)
                        expiry = loop.call_later(max(0, remaining), expire)
                if item is None or previous is not self.image:
                    changed()
                del previous
        finally:
            if expiry is not None:
                expiry.cancel()
            self.reset()
