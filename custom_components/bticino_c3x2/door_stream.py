"""Entrance video and sound, shared by everyone who watches.

A view starts with its first reader and ends with its last one. A ring runs
without readers, and an answered call ends only when one side hangs up.
"""

import asyncio
import hmac
import ipaddress
import logging
import secrets
import socket
from contextlib import aclosing, suppress
from importlib import import_module
from time import time

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.network import NoURLAvailableError, get_url

from . import api
from .agent_client import ORIGINAL_AM_HOME_CALL, PICTURE_RANGES, local_rtc_available
from .api import DOMAIN, StationError, verified
from .call_registry import ringing_unit, view_unit
from .door_session import (
    entrance_calls_enabled,
    entrance_supported,
    live_view_enabled,
)
from .door_sound import (
    MIC_BUFFER,
    MIC_GAIN,
    MIC_MODE,
    MIC_SWITCHES,
    audio_settings,
    learned_lines,
)
from .equipment import intercom_active
from .native_session import MediaError, NativeSession
from .picture_buffer import PictureBuffer
from .picture_profiles import select_profile, storage_key
from .talk import Legs
from .tasks import finish
from .video import LiveStill, jpeg_quality, live_jpeg

_LOGGER = logging.getLogger(__name__)
PREFIX = f"/api/{DOMAIN}/door"
VIEW_REGISTERED = f"{DOMAIN}_door_view"
# Upper bound for one station session; a reader that stays is served a new one.
MAX_SECONDS = 600
FIRST_PICTURE_SECONDS = 20
STALL_SECONDS = 5
# After a call ended, a reconnecting player gets nothing for this long.
CALL_REST_SECONDS = 2
VIEW_SOUND_WAIT_SECONDS = 10
# After a view of another unit ended, the station may take this long to be idle.
VIEW_SETTLE_SECONDS = 8
# A silent microphone gives the entrance back to the others after this long.
# A call answered in a browser ends this long after its last browser left.
ORPHAN_SECONDS = 5
VOICE_HOLD_SECONDS = 1
# Samples no louder than this are a muted microphone, not speech.
VOICE_FLOOR = 8


class PictureTimeout(TimeoutError):
    """The receiver did not get a complete frame before its deadline."""


class DoorStream:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.token = secrets.token_urlsafe(32)
        self.lock = asyncio.Lock()
        self.snapshot_lock = asyncio.Lock()
        # Decodes each picture of the running group once for all requests.
        self.live_still = LiveStill()
        self.sound_lock = asyncio.Lock()
        self.learning = None
        # The viewer whose microphone the entrance hears, and until when.
        self.speaker = None
        self.speaker_until = 0.0
        self.task = None
        # The connection that placed the running home call: it may end it
        # before the station answers.
        self.home_caller = None
        # The running picture's last key picture and when it came: the idle
        # camera shows it, and a view's saved image is taken from it. Its JPEG
        # is made once, when somebody asks for it (still_image).
        self.still_picture = None
        self.still_at = 0.0
        self._still_jpeg = (None, None)
        self.native_home_available = False
        self.picture_profile = self.picture_luma = None
        self.picture_session = None
        self.browser_gain = True
        self.buffer = PictureBuffer()
        self.pictures = 0
        self.seen = 0.0
        # "view" for a session we started; for a ring "waiting" until the
        # station offers its media and "call" once its picture runs, accepted
        # or not; "home_call"; None when nothing runs.
        # The media peer and audio connections of the running call.
        self.peer = None
        self.rtc = None
        # The running call's session, so a browser can accept the call through it.
        self.session = None
        self.legs = Legs()
        self.legs.on_empty = self._legs_left
        # The call a browser answered, and the wait before it ends without one.
        self.browser_offer_id = None
        self.orphan = None
        self.kind = None
        # The bus address of the outdoor unit the running view was opened
        # for; a ring's video is the calling unit's instead.
        self.view_where = None
        # The id of the unit or camera the running view shows.
        self.view_unit = None
        self.offer_id = None
        # The call somebody answered without a browser; a recording that
        # accepted it as well does not hang it up.
        self.wanted_offer_id = None
        self.ending_offer_id = None
        self.ring_epoch = None
        self.ring_sequence = None
        # True once somebody accepted the running call.
        self.answered = False
        self.listeners = set()
        self.diagnostic_feed = None
        self.automation = None
        self.repair_reason = None
        self.on_media_issue = None
        # No view is started before this time (seconds of the loop clock).
        self.rest_until = 0.0

    @property
    def readers(self):
        return self.buffer.readers

    def _session_error(self, err):
        stage = err.stage if isinstance(err, MediaError) else "preflight"
        if isinstance(err, PictureTimeout):
            stage = "receive_picture"
            reason = "picture_stalled" if self.pictures else "no_picture"
        elif isinstance(err, TimeoutError):
            reason = "timeout"
        elif isinstance(err, StationError):
            reason = str(err)
        elif isinstance(err, ImportError):
            reason = "media_dependency"
        elif isinstance(err, ValueError):
            reason = "invalid_media_data"
        else:
            reason = "operation_failed"
        if self.diagnostic_feed and self.diagnostic_feed.ready:
            self.diagnostic_feed.sessions.failure(reason, stage)
        if reason in (
            "unknown_unit",
            "route_unavailable",
            "udp_bind_failed",
            "station_dns_failed",
            "ambiguous_udp_route",
            "media_dependency",
            "local_rtc_unavailable",
        ):
            self._repair(reason)

    def _repair(self, reason):
        if self.repair_reason != reason:
            if self.on_media_issue:
                self.on_media_issue(self.hass, self.entry, reason)
            self.repair_reason = reason

    def _set(self, kind):
        if kind != self.kind:
            if self.kind in ("waiting", "call") and kind is None:
                self.rest_until = asyncio.get_running_loop().time() + CALL_REST_SECONDS
            self.browser_offer_id = None
            self.speaker = None
            self.speaker_until = 0.0
            self.answered = False
            self.offer_id = secrets.token_urlsafe(16) if kind == "call" else None
            self.kind = kind
            if self.diagnostic_feed:
                self.diagnostic_feed.stream_changed()
            self.notify()

    def notify(self):
        for listener in tuple(self.listeners):
            listener()

    def shows(self, unit_id):
        """Whether the running picture is this outdoor unit's."""
        if self.task is None:
            return False
        if self.kind == "view":
            unit = view_unit(self.entry, unit_id)
            return unit is not None and unit.where == self.view_where
        return ringing_unit(self.entry) == unit_id

    def source(self, unit=None):
        """Address from which the go2rtc on this host reads the stream.

        Without a unit it is the station's: the ringing unit, else the
        default unit on demand. With one it is that outdoor unit's view.
        """
        api = self.hass.config.api
        if api is not None and not api.use_ssl:
            base = f"http://127.0.0.1:{api.port}"
        else:
            try:
                base = get_url(self.hass, allow_external=False, allow_cloud=False)
            except NoURLAvailableError:
                return None
        address = f"{base}{PREFIX}/{self.entry.entry_id}.h264?token={self.token}"
        return address if unit is None else f"{address}&unit={unit}"

    async def watch(self, unit=None, *, learning=False, exclusive=False):
        """Yield Annex-B pictures, beginning at a point a decoder can start from.

        ``unit`` is the id of the outdoor unit to view, None for the default
        unit. A ring's video is the calling unit's whatever is asked; a
        unit's own stream joins it only for that unit's ring. A running view
        of another unit is ended first, as on the C300X.
        """
        queue = asyncio.Queue()
        async with self.lock:
            if exclusive and self.task:
                return
            if learning and (self.task or self.learning is not asyncio.current_task()):
                return
            if not learning and self.learning and self.kind != "call":
                return
            if self.kind in ("waiting", "home_call") or (
                self.task is None and intercom_active(self.entry)
            ):
                return
            target = view_unit(self.entry, unit)
            settle = False
            if self.task is not None and self.kind == "call":
                if unit is not None and ringing_unit(self.entry) != unit:
                    return
            elif self.task is not None:
                if target is None:
                    self._session_error(StationError("unknown_unit"))
                    return
                if target.where != self.view_where:
                    self.buffer.end()
                    await self._stop()
                    settle = True
            if self.task is None:
                if target is None:
                    self._session_error(StationError("unknown_unit"))
                    return
                self.view_where = target.where
                self.view_unit = target.id
                if asyncio.get_running_loop().time() < self.rest_until:
                    # A player that lost a call's video reconnects at once; that
                    # must not start a view of its own on the station.
                    return
                self.buffer.group = None
                self.pictures = 0
                self.task = self.entry.async_create_background_task(
                    self.hass,
                    self._run(where=target.where, settle=settle),
                    "C3X2 entrance video",
                    eager_start=False,
                )
                self._set("view")
            self.buffer.join(queue)
        try:
            while True:
                # A reader that joined between two key pictures may wait in vain.
                async with asyncio.timeout(FIRST_PICTURE_SECONDS + 10):
                    picture = await queue.get()
                if picture is None:
                    return
                yield picture
        except TimeoutError:
            return
        finally:
            await self._leave(queue)

    async def snapshot(self, width=None, height=None):
        """Decode a fresh frame already received from an active stream."""
        clock = asyncio.get_running_loop().time
        async with self.snapshot_lock:
            task, seen, group = self.task, self.seen, self.buffer.group
            if task is None or not group or clock() - seen >= STALL_SECONDS:
                return None
            jpeg = await self.hass.async_add_executor_job(
                self.live_still.jpeg_of,
                group,
                tuple(group),
                width,
                height,
                jpeg_quality(self.entry.options),
            )
            return (
                jpeg if self.task is task and clock() - seen < STALL_SECONDS else None
            )

    def _home_call_audio(self, peer):
        if self.kind == "home_call" and peer is self.peer:
            self._answered()

    def _answered(self):
        if not self.answered:
            self.answered = True
            if self.diagnostic_feed:
                self.diagnostic_feed.stream_changed()
            for listener in tuple(self.listeners):
                listener()

    async def open_sound(self):
        """Let a view somebody opened be heard. A ring is never accepted here."""
        async with self.sound_lock:
            kind, task, session, peer = self.kind, self.task, self.session, self.peer
            if self.answered or kind != "view":
                return
            if getattr(session, "tvcc", False):
                # A CCTV camera has no sound to hear and nothing to accept.
                return
            if session is None or peer is None or not peer.answered:
                raise StationError("no_call")
            await session.accept(keep=True)
            if (
                self.task is not task
                or self.session is not session
                or self.kind != kind
            ):
                raise StationError("no_call")
            self._answered()

    def release_voice(self, viewer, peer):
        """End this viewer's speech without interrupting another speaker."""
        if self.speaker is not viewer:
            return
        self.speaker = None
        self.speaker_until = 0.0
        if (
            peer is not None
            and peer is self.peer
            and not any(leg.speaking for leg in self.legs.items.values())
        ):
            peer.bridge.clear()

    def voice(self, viewer, frame):
        """Pass one viewer's microphone to the entrance while it may be heard."""
        if self.learning and self.kind == "view":
            return
        if not self.answered or self.peer is None:
            return
        if self.kind != "view" and not self.owns_call:
            return
        if any(leg.speaking for leg in self.legs.items.values()):
            return
        now = asyncio.get_running_loop().time()
        if self.speaker not in (None, viewer) and now < self.speaker_until:
            return
        samples = frame.to_ndarray()
        if samples.max() > VOICE_FLOOR or samples.min() < -VOICE_FLOOR:
            self.speaker, self.speaker_until = viewer, now + VOICE_HOLD_SECONDS
        elif self.speaker is not viewer or now >= self.speaker_until:
            self.speaker = None
            return
        self.peer.bridge.push(frame)

    async def talk(self, sdp, offer_id=None, ice_servers=()):
        """Connect one browser to the sound of the running call or view.

        For a ring that accepts the call; its picture runs before.
        """
        if self.learning and self.kind == "view":
            raise StationError("station_busy")
        if self.offer_id != offer_id or self.kind == "home_call":
            raise StationError("no_call")
        return await self._native_talk(sdp, offer_id, ice_servers)

    def _native_matches(self, session, peer, task, kind):
        return bool(
            self.task is task
            and task is not None
            and self.kind == kind
            and self.session is session
            and self.peer is peer
            and session.active
        )

    async def _native_talk(self, sdp, offer_id, ice_servers=()):
        """Validate the browser leg before the native owner answers or accepts.

        A refused browser offer leaves the ring as it was.
        """
        session, peer, task, kind = self.session, self.peer, self.task, self.kind
        if kind not in ("view", "call"):
            raise StationError("no_call")
        with suppress(TimeoutError):
            async with asyncio.timeout(VIEW_SOUND_WAIT_SECONDS):
                while (
                    self._native_matches(session, peer, task, kind)
                    and not peer.answered
                ):
                    await asyncio.sleep(0.1)
        if (
            not self._native_matches(session, peer, task, kind)
            or not peer.answered
            or self.offer_id != offer_id
        ):
            raise StationError("no_call")
        ident, answer = await self.legs.open(self.rtc, peer, sdp, ice_servers)
        try:
            if (
                not self._native_matches(session, peer, task, kind)
                or self.offer_id != offer_id
                or ident not in self.legs.items
            ):
                raise StationError("no_call")
            await session.accept()
            if (
                not self._native_matches(session, peer, task, kind)
                or self.offer_id != offer_id
                or ident not in self.legs.items
                or not session.local_pickup
            ):
                raise StationError("no_call")
            self._answered()
            if kind == "call":
                self.wanted_offer_id = offer_id
                self.browser_offer_id = offer_id
        except BaseException:
            await self.legs.close(ident)
            raise
        return ident, answer

    def _legs_left(self):
        """The last browser left: a call answered in one ends unless one returns."""
        offer_id = self.browser_offer_id
        if offer_id is None or offer_id != self.offer_id or not self.owns_call:
            return
        if self.orphan is not None:
            self.orphan.cancel()

        async def end():
            await asyncio.sleep(ORPHAN_SECONDS)
            if self.legs.items or self.browser_offer_id != offer_id:
                return
            with suppress(StationError):
                await self.end_call(offer_id)

        self.orphan = asyncio.get_running_loop().create_task(end())

    @property
    def owns_call(self):
        return bool(
            self.kind == "call"
            and self.session is not None
            and self.session.active
            and self.session.local_pickup
        )

    async def end_call(self, offer_id):
        """End the displayed, locally accepted call once, even after an uncertain reply."""
        if (
            not offer_id
            or self.offer_id != offer_id
            or not self.owns_call
            or not self.answered
        ):
            raise StationError("no_call")
        if self.ending_offer_id == offer_id:
            raise StationError("station_busy")
        self.ending_offer_id = offer_id
        session, peer, task, kind = self.session, self.peer, self.task, self.kind
        async with self.lock:
            if (
                not self._native_matches(session, peer, task, kind)
                or self.offer_id != offer_id
                or not self.owns_call
            ):
                raise StationError("no_call")
            await self._stop()

    @property
    def ring_id(self):
        """The call id of the ring taken last, as the call registry names it."""
        if self.ring_epoch is None or self.ring_sequence is None:
            return None
        return f"{self.ring_epoch}-{self.ring_sequence}"

    async def accept_call(self):
        """Accept the ringing call without a browser; an accepted one stays."""
        session, peer, task, kind = self.session, self.peer, self.task, self.kind
        if session is None or kind != "call":
            raise StationError("no_call")
        if self.answered:
            return
        await session.accept()
        if not self._native_matches(session, peer, task, kind):
            raise StationError("no_call")

    async def end_ring(self):
        """End the accepted call, or leave the ring without accepting it."""
        if self.kind == "call" and self.answered:
            await self.end_call(self.offer_id)
            return
        task = self.task
        async with self.lock:
            if self.task is not task or self.kind not in ("waiting", "call"):
                raise StationError("no_call")
            await self._stop()

    async def ring(self, sequence=None, epoch=None):
        """The entrance rings: take the station's media offer for its picture.

        The picture runs while it rings; the call is accepted only by a
        pickup in HA. The ring photo is the station's own capture.
        """
        if not entrance_calls_enabled(self.entry.options):
            return
        if sequence is None or not epoch:
            return
        async with self.lock:
            if self.task is not None and self.kind == "view":
                # A ring ends the view first, as on the C300X: the station
                # ends its view itself, and the ring is taken, also when the
                # view's end arrives after the ring.
                self.buffer.end()
                await self._stop()
            if self.task is None:
                self.ring_epoch = epoch
                self.ring_sequence = sequence
                self.buffer.group = None
                self.pictures = 0
                self.task = self.entry.async_create_background_task(
                    self.hass,
                    self._run(call=True),
                    "C3X2 entrance call",
                    eager_start=False,
                )
                self._set("waiting")

    @property
    def home_call_available(self):
        return bool(
            self.entry.state is ConfigEntryState.LOADED
            and live_view_enabled(self.entry.options)
            and self.entry.runtime_data.last_update_success
            and self.entry.runtime_data.data.firmware == api.SUPPORTED_FIRMWARE
            and not self.learning
            and self.native_home_available
            and not intercom_active(self.entry)
            and self.task is None
        )

    async def start_home_session(self, connected, caller=None):
        async with self.lock:
            if not self.home_call_available:
                raise StationError("station_busy")
            self.home_caller = caller
            self.task = task = self.entry.async_create_background_task(
                self.hass,
                self._native_home_run(connected),
                "C3X2 Home Call",
                eager_start=False,
            )
            self._set("home_call")
            return task

    async def home_call(self, sdp, ice_servers=(), caller=None):
        """Start an authenticated Home Call to this indoor station."""
        connected = asyncio.Event()
        task = await self.start_home_session(connected, caller)
        try:
            async with asyncio.timeout(FIRST_PICTURE_SECONDS + VIEW_SOUND_WAIT_SECONDS):
                # A call hung up or ended while it still rings answers at once.
                waiting = asyncio.ensure_future(connected.wait())
                try:
                    await asyncio.wait(
                        (waiting, task), return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    waiting.cancel()
                peer = self.peer
                if not connected.is_set() or self.task is not task or peer is None:
                    raise StationError("no_call")
                ident, answer = await self.legs.open(self.rtc, peer, sdp, ice_servers)
                if self.task is not task or ident not in self.legs.items:
                    await self.legs.close(ident)
                    raise StationError("no_call")
        except BaseException:
            await finish(asyncio.create_task(self.end_home_call(task)))
            raise
        return ident, answer, task

    async def end_home_call(self, task):
        async with self.lock:
            if self.task is task and self.kind == "home_call":
                await self._stop()

    async def hang_up_home_call(self, caller):
        """The caller hangs up its home call, also while it still rings."""
        async with self.lock:
            if (
                self.kind == "home_call"
                and caller is not None
                and self.home_caller is caller
            ):
                await self._stop()

    async def _native_home_run(self, connected):
        task = asyncio.current_task()
        peer = None
        try:
            async with asyncio.timeout(MAX_SECONDS):
                client = await verified(self.hass, self.entry)
                caps = await client.capabilities()
                if ORIGINAL_AM_HOME_CALL not in caps.get(
                    "features", ()
                ) or not local_rtc_available(caps):
                    raise StationError("local_rtc_unavailable")
                rtc = await self.hass.async_add_executor_job(
                    import_module, f"{__package__}.door_rtc"
                )
                local, station = await self.hass.async_add_executor_job(
                    route, self.entry.data["host"]
                )
                peer = rtc.Receiver(
                    local,
                    station,
                    self._picture,
                    self._home_call_audio,
                    # Home Call plays indoors. Keep the entrance microphone
                    # adjustments out of this connection.
                    options={
                        k: v
                        for k, v in self.entry.options.items()
                        if k not in (MIC_GAIN, MIC_BUFFER, MIC_MODE, *MIC_SWITCHES)
                    },
                    video_payload=rtc.VIEW_VIDEO_PAYLOAD,
                )
                self.peer, self.rtc = peer, rtc
                await NativeSession(
                    client,
                    peer,
                    self.entry.unique_id,
                    home_call=True,
                    on_ready=connected.set,
                ).run()
        except Exception as err:  # noqa: BLE001 - report only classified media errors
            self._session_error(err)
            _LOGGER.debug("Local Home Call ended (%s)", type(err).__name__)
        finally:

            async def release():
                try:
                    await self.legs.close()
                finally:
                    try:
                        if peer is not None:
                            await peer.close()
                    finally:
                        if self.task is task:
                            self.task = None
                            self.peer = self.rtc = self.buffer.group = None
                            self._set(None)

            await finish(asyncio.create_task(release()))

    async def close(self):
        if self.orphan is not None:
            self.orphan.cancel()
        if self.repair_reason:
            self._repair(None)
        if self.automation:
            task = self.automation[2]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self.learning:
            self.learning.cancel()
            await asyncio.gather(self.learning, return_exceptions=True)
        async with self.lock:
            self.buffer.end()
            await self._stop()

    async def _leave(self, queue):
        async with self.lock:
            self.readers.pop(queue, None)
            if (
                not self.readers
                and self.kind != "waiting"
                and not (self.session is not None and self.session.call_id is not None)
            ):
                await self._stop()

    async def _stop(self):
        if task := self.task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if self.task is task:
                # Cancelled before its first step: the task's own cleanup never ran.
                self.task = None
                self.buffer.group = None
                self.live_still = LiveStill()
                self._set(None)

    def _picture(self, data):
        """Take one complete picture from the receiver (event loop thread)."""
        self.seen = asyncio.get_running_loop().time()
        self.pictures += 1
        if self.pictures == 1 and self.repair_reason:
            self._repair(None)
        if self.pictures == 1 and self.diagnostic_feed:
            self.diagnostic_feed.stream_changed()
        if self.buffer.push(data):
            self.still_picture, self.still_at = data, time()

    async def still_image(self):
        """JPEG of what the entrance showed last, decoded once per key picture."""
        picture = self.still_picture
        if picture is None:
            return None
        made, jpeg = self._still_jpeg
        if made is not picture:
            try:
                jpeg = await asyncio.to_thread(
                    live_jpeg, (picture,), quality=jpeg_quality(self.entry.options)
                )
            except Exception:  # noqa: BLE001 - a still is a convenience, never an error
                jpeg = None
            self._still_jpeg = (picture, jpeg)
        return jpeg

    async def _run(self, call=False, *, where=None, settle=False):
        task = asyncio.current_task()
        try:
            async with asyncio.timeout(MAX_SECONDS):
                # A ring's unit comes with its caller frame; a view has its own.
                target = () if call else (where, settle)
                await self._session(call, *target)
        except Exception as err:  # noqa: BLE001 - SSH and SDP errors may carry addresses or keys
            self._session_error(err)
            _LOGGER.debug("Entrance video ended (%s)", type(err).__name__)
        finally:
            if self.task is task:
                self.task = None
                # The decoder and its pictures belong to the ended session.
                self.live_still = LiveStill()
                self.buffer.end()
                self._set(None)

    async def _session(self, call=False, where=None, settle=False):
        hass, entry = self.hass, self.entry
        # The coordinator's status already says whether the entrance can be shown;
        # a fresh probe would delay the first picture by more than a second.
        if not entrance_supported(entry.runtime_data.data):
            raise StationError("wrong_station")
        if not call and where is None:
            raise StationError("unknown_unit")
        # Both agent reads are independent. Never reserve a session before
        # checking the identity and live adapter on this same client.
        client = api.agent(hass, entry.data)
        state, caps, rtc, addresses = await asyncio.gather(
            client.state(),
            client.capabilities(),
            hass.async_add_executor_job(import_module, f"{__package__}.door_rtc"),
            hass.async_add_executor_job(route, entry.data["host"]),
        )
        if state.get("identity") != entry.unique_id:
            raise StationError("wrong_station")
        if caps.get("api") != 1:
            raise StationError("invalid_response")
        if settle:
            # The view of another unit was just ended; its end must settle.
            deadline = asyncio.get_running_loop().time() + VIEW_SETTLE_SECONDS
            while not await client.idle():
                if asyncio.get_running_loop().time() >= deadline:
                    raise StationError("station_busy")
                await asyncio.sleep(0.3)
        if not live_view_enabled(entry.options) or (
            call and not entrance_calls_enabled(entry.options)
        ):
            raise StationError("video_unavailable")
        # Only the live call adapter carries the entrance video; a
        # configured one that is not live authorizes no reservation.
        if not local_rtc_available(caps):
            raise StationError("local_rtc_unavailable")
        try:
            await self._native_session(
                client,
                call,
                where,
                "camera_picture_v1" in caps["features"],
                "picture_luma_v1" in caps["features"],
                rtc,
                addresses,
            )
        finally:
            if self.picture_session or self.picture_profile:
                self.picture_profile = self.picture_luma = None
                self.picture_session = None
                self.notify()

    async def _native_session(
        self, client, call, where, picture_controls, meter, rtc, addresses
    ):
        task = asyncio.current_task()
        # A ring names its unit with its caller frame; a view has its unit.
        modules = {
            unit.address: unit.module_id
            for unit in self.entry.runtime_data.data.outdoor_units
            if unit.module_id
        }
        call_id = None
        if call:
            if (
                not isinstance(self.ring_epoch, str)
                or type(self.ring_sequence) is not int
                or self.ring_sequence < 1
            ):
                raise StationError("no_call")
            call_id = f"{self.ring_epoch}-{self.ring_sequence}"
        if not call:
            # A CCTV camera is opened by the station's own entry for it.
            cameras = {
                module.address: module.module_id
                for module in self.entry.runtime_data.data.equipment
                if module.kind == "BNTVCC"
            }
            modules.update(cameras)

        local, station = addresses
        self.browser_gain = audio_settings(self.entry.options)[MIC_MODE] == "browser"
        peer = rtc.Receiver(
            local,
            station,
            self._picture,
            options=self.entry.options,
            video_payload=rtc.STATION_VIDEO_PAYLOAD if call else rtc.VIEW_VIDEO_PAYLOAD,
            entrance_view=not call and where not in cameras,
        )

        def accepted():
            if self.task is task and self.session is session and self.peer is peer:
                self._answered()

        def offered():
            if self.task is task and self.session is session and self.kind == "waiting":
                self._set("call")

        adjustment = None

        async def apply_picture():
            profile, mean = await select_profile(session, self.entry.options, meter)
            if self.session is not session or not session.active:
                return
            if profile is None:
                self.picture_profile = "unavailable"
                self.notify()
                return
            saved = self.entry.options.get(storage_key(profile), {})
            for control, allowed in PICTURE_RANGES.items():
                value = saved.get(control)
                if type(value) is not int or value not in allowed:
                    continue
                if self.session is not session or not session.active:
                    return
                try:
                    await client.camera_picture(
                        session.owner, control=control, value=value
                    )
                except StationError:
                    _LOGGER.debug("Could not apply saved picture control %s", control)
                    continue
            if self.session is session and session.active:
                self.picture_profile, self.picture_luma = profile, mean
                self.picture_session = secrets.token_hex(12)
                self.notify()

        def first_audio(receiver):
            if (
                not session.tvcc
                and self.peer is receiver
                and (call or not self.learning)
                and (lines := learned_lines(receiver.initial_audio, session.entrance))
            ):
                receiver.hum = rtc.HumFilter(frequencies=lines)

        def ready():
            nonlocal adjustment
            if (
                picture_controls
                and self.session is session
                and self.task is task
                and not session.tvcc
                and adjustment is None
            ):
                adjustment = asyncio.create_task(apply_picture())

        session = NativeSession(
            client,
            peer,
            None if call else modules.get(where),
            tvcc=not call and where in cameras,
            on_ready=ready,
            call_id=call_id,
            entrance=None if call else where,
            modules=modules,
            on_answer=accepted,
            on_offer=offered if call else None,
        )
        peer.on_first_audio = first_audio
        self.peer, self.rtc, self.session = peer, rtc, session
        if not call:
            self._set("view")
        try:
            await self._supervise(session)
        finally:

            async def release():
                try:
                    if adjustment is not None:
                        adjustment.cancel()
                        await asyncio.gather(adjustment, return_exceptions=True)
                    await session.close()
                    if self.session is session:
                        await self.legs.close()
                finally:
                    await peer.close()
                    if self.session is session:
                        self.peer = None
                        self.rtc = None
                        self.session = None

            await finish(asyncio.create_task(release()))

    async def _supervise(self, session):
        """Run the session until it ends or its pictures stop arriving."""
        clock = asyncio.get_running_loop().time
        run = asyncio.create_task(session.run())
        self.seen = clock()
        try:
            while not run.done():
                await asyncio.wait([run], timeout=1)
                limit = STALL_SECONDS if self.pictures else FIRST_PICTURE_SECONDS
                if self.kind == "waiting":
                    limit = 45
                if self.kind == "call" and self.answered:
                    # A conversation goes on without its picture, as on the
                    # station; it ends when one side hangs up.
                    continue
                if clock() - self.seen > limit:
                    raise PictureTimeout("No pictures from the station")
            run.result()
        finally:
            # Cancelling makes the session send its end frame.
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)


def route(host):
    """This host's address towards the station and the station's own, both IPv4."""
    try:
        station = socket.gethostbyname(host)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((station, 9))  # selects the route; nothing is sent
            local = probe.getsockname()[0]
    except socket.gaierror:
        raise StationError("station_dns_failed") from None
    except OSError:
        raise StationError("route_unavailable") from None
    return str(ipaddress.IPv4Address(local)), str(ipaddress.IPv4Address(station))


def register_view(hass):
    if not hass.data.get(VIEW_REGISTERED):
        hass.http.register_view(DoorStreamView(hass))
        hass.data[VIEW_REGISTERED] = True


class DoorStreamView(HomeAssistantView):
    """Serve the stream to go2rtc, which cannot log in to Home Assistant."""

    name = f"api:{DOMAIN}:door"
    url = PREFIX + "/{entry_id}.h264"
    requires_auth = False

    def __init__(self, hass):
        self.hass = hass

    def _stream(self, request, entry_id):
        entry = self.hass.config_entries.async_get_entry(entry_id)
        stream = (
            getattr(entry.runtime_data, "door_stream", None)
            if entry is not None
            and entry.domain == DOMAIN
            and entry.state is ConfigEntryState.LOADED
            and live_view_enabled(entry.options)
            else None
        )
        token = request.query.get("token", "")
        if stream is None or not hmac.compare_digest(
            token.encode(), stream.token.encode()
        ):
            raise web.HTTPNotFound()
        return stream

    async def get(self, request, entry_id):
        stream = self._stream(request, entry_id)
        response = web.StreamResponse(
            headers={"Content-Type": "video/h264", "Cache-Control": "no-store"}
        )
        async with aclosing(stream.watch(request.query.get("unit"))) as pictures:
            # The headers leave with the first picture: an idle or busy station
            # answers 503 instead of an empty video.
            try:
                async for picture in pictures:
                    if not response.prepared:
                        await response.prepare(request)
                    await response.write(picture)
            except ConnectionError:
                # The reader left; closing the generator ends the session.
                return response
        if not response.prepared:
            raise web.HTTPServiceUnavailable()
        return response
