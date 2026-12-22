"""One browser watching the entrance: picture, sound and microphone in one WebRTC session.

The station serves a single session. Its H.264 reaches every viewer undecoded,
its sound is heard from the start, and a viewer's microphone joins on demand.
"""

import asyncio
import ipaddress
import logging
import time
from contextlib import suppress

from homeassistant.components.web_rtc import async_get_ice_servers
from homeassistant.helpers.http import current_request
from homeassistant.helpers.network import is_cloud_connection

from .api import StationError
from .door_sound import MIC_BUFFER
from .native_session import MediaError

_LOGGER = logging.getLogger(__name__)
MAX_CANDIDATES = 64
# A browser whose connection has not come up by then is given up: an open
# offer never reports failure by itself, and its picture would keep the
# entrance's view running.
CONNECT_SECONDS = 20


def relay_servers(hass):
    """Relays for a browser outside the house; at home nothing waits for them."""
    try:
        outside = ipaddress.ip_address(current_request.get().remote).is_global
    except (AttributeError, LookupError, ValueError):
        outside = False
    if not outside and not is_cloud_connection(hass):
        return ()
    return tuple(async_get_ice_servers(hass))


class Viewer:
    def __init__(
        self, rtc, stream, *, ice_servers=(), may_talk=False, failed=None, unit=None
    ):
        self.rtc = rtc
        self.stream = stream
        self.may_talk = may_talk
        self.failed = failed
        self.pc = rtc.new_peer(ice_servers)
        # unit: the outdoor unit to view; None is the station's own stream.
        self.pictures = stream.watch() if unit is None else stream.watch(unit)
        self.early = []
        self.described = False
        self.closed = False
        self._first = None
        self._picture_peer = None
        self._sound = None
        self._audio_peer = None
        self._tasks = set()
        self._closing = None

    def _task(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _first_picture(self):
        picture = await anext(self.pictures, None)
        self._picture_peer = self.stream.peer
        return picture

    async def answer(self, sdp):
        """Answer the browser's offer while the station starts or shares its session.

        The browser connects during the station's start; a station without a
        picture is reported through ``failed`` afterwards.
        """
        self._first = asyncio.create_task(self._first_picture())

        @self.pc.on("track")
        def _(track):
            if track.kind == "audio" and self.may_talk:
                self._task(
                    self._microphone(
                        self.rtc.audio_input(
                            self.pc,
                            track,
                            adaptive=self.stream.entry.options.get(MIC_BUFFER) is True,
                        )
                    )
                )

        @self.pc.on("connectionstatechange")
        def _():
            if self.pc.connectionState == "failed" and not self.closed:
                self.stream._session_error(
                    MediaError("browser", "browser_connect_failed")
                )
            if self.pc.connectionState in ("failed", "closed"):
                self.end()

        await self.pc.setRemoteDescription(
            self.rtc.RTCSessionDescription(self.rtc.h264_only(sdp), "offer")
        )
        sections = {trx.kind: trx for trx in self.pc.getTransceivers()}
        if "video" not in sections:
            raise ValueError("Offer carries no video")
        self.pc.addTrack(self.rtc.Pictures(self._first, self.pictures, self.end))
        if "audio" in sections:
            self._sound = self.rtc.Sound()
            self._sound.sender = self.pc.addTrack(self._sound)
            if not self.may_talk:
                sections["audio"].direction = "sendonly"
        self.described = True
        # A browser's .local address may take a second to resolve or never
        # resolve: the answer does not wait for it.
        for candidate in self.early:
            self._task(self._add(candidate))
        self.early.clear()
        await self.pc.setLocalDescription(await self.pc.createAnswer())
        if self.closed:
            raise StationError("no_call")
        self._task(self._start())
        self._task(self._give_up())
        return self.pc.localDescription.sdp

    async def _give_up(self):
        await asyncio.sleep(CONNECT_SECONDS)
        if not self.closed and self.pc.connectionState != "connected":
            self.stream._session_error(MediaError("browser", "browser_timeout"))
            self.end()

    async def _start(self):
        """Join the sound once the station shows its first picture."""
        try:
            first = await asyncio.shield(self._first)
        except (StationError, OSError, ValueError):
            first = None
        if first is None:
            if self.failed is not None and not self.closed:
                self.failed()
            self.end()
            return
        if self.closed or self._picture_peer is not self.stream.peer:
            self.end()
            return
        peer = self._picture_peer
        if self._sound is not None and peer is not None:
            # Only a view is heard over its picture's connection; a call's
            # sound reaches whoever answers it over the call's own (talk.py).
            if self.stream.kind == "view":
                self._sound.join(peer.tap())
            self._audio_peer = peer
        await self._hear()

    async def _hear(self):
        """Open the sound of a view; without it the picture still runs."""
        try:
            await self.stream.open_sound()
        except (StationError, OSError, ValueError) as err:
            _LOGGER.debug("Entrance view has no sound (%s)", err)

    async def _microphone(self, track):
        try:
            while not self.closed:
                frame = await track.recv()
                # Ignore early audio. A new picture source needs a new offer.
                if self._audio_peer is None:
                    continue
                if self.closed or self._audio_peer is not self.stream.peer:
                    return
                self.stream.voice(self, frame)
        except self.rtc.MediaStreamError:
            pass
        finally:
            self.stream.release_voice(self, self._audio_peer)

    async def candidate(self, candidate):
        if self.closed:
            return
        if self.described:
            self._task(self._add(candidate))
        elif len(self.early) < MAX_CANDIDATES:
            self.early.append(candidate)

    async def _add(self, candidate):
        item = self.rtc.browser_candidate(candidate)
        if item is not None:
            with suppress(ValueError):
                await self.pc.addIceCandidate(item)

    def end(self):
        """Close from a callback; returns the one closing task."""
        if self._closing is None:
            self.closed = True
            self.stream.release_voice(self, self._audio_peer)
            self._closing = asyncio.create_task(self._close())
        return self._closing

    async def close(self):
        await asyncio.shield(self.end())

    async def _close(self):
        if self._first is not None and not self._first.done():
            self._first.cancel()
            await asyncio.gather(self._first, return_exceptions=True)
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._sound is not None:
            self._sound.stop()
        await self.pc.close()
        # Leaves the stream; the last viewer ends a view, not a call. The
        # sender may still be letting go of the generator.
        until = time.monotonic() + 5
        while True:
            try:
                await self.pictures.aclose()
                return
            except RuntimeError:
                if time.monotonic() > until:
                    raise
                await asyncio.sleep(0.05)
