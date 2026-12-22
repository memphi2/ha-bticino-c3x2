"""Receive camera pictures and sound through the camera's Home Assistant WebRTC session."""

import asyncio
import queue
import re
from base64 import b64decode
from binascii import Error as Base64Error
from time import monotonic

import av
from homeassistant.components.camera.webrtc import (
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCError,
)
from homeassistant.util.ulid import ulid

from . import door_audio, door_rtc, panel_sound
from .panel_camera import CameraClosed, _scaled, dimensions, packet


class Voice(door_audio.Bridge):
    """The track towards the camera: silence, and the station microphone while it is open."""

    def push(self, frame, *, announcement=False):
        if self.readyState != "live":
            return False
        super().push(frame, announcement=announcement)
        return None


def _sends(transceiver):
    return transceiver.currentDirection in ("sendonly", "sendrecv")


class _Video(door_rtc._Undecoded):
    """Keep H.264 compressed. Pass VP8 to a bounded-rate image converter."""

    def put(self, item, block=True, timeout=None):
        if item is not None and item[0].mimeType.lower() == "video/vp8":
            self.sink(("vp8", item[1].data))
        else:
            super().put(item, block, timeout)


class _Convert:
    def __init__(self, codec):
        self.codec = codec
        self.decoder = None
        self.due = 0

    def picture(self, data, index):
        if self.decoder is None:
            self.decoder = av.CodecContext.create(self.codec, "r")
            self.decoder.thread_count = 2
        for frame in self.decoder.decode(av.Packet(data)):
            now = monotonic()
            if now >= self.due:
                self.due = now + 0.1
                w, h, ratio = dimensions(frame.width, frame.height, None, resize=True)
                return _scaled(frame, index, w, h, ratio)
        return None


class _Audio(queue.Queue):
    """Decode compressed audio only for a listener, retaining the shutdown sentinel."""

    def __init__(self, sound=None, loop=None):
        super().__init__()
        self.sound = sound
        self.loop = loop
        self.found = False

    def put(self, item, block=True, timeout=None):
        if item is None:
            super().put(None, block, timeout)
        elif self.sound is not None:
            if not self.found:
                # Muted sound stays undecoded. Its presence offers the button.
                self.found = True
                self.loop.call_soon_threadsafe(self.sound.found)
            if self.sound.listening:
                super().put(item, block, timeout)


async def _listen(track, sound):
    """Hand the camera's decoded sound to the speaker until the track ends."""
    convert = panel_sound.resampler()
    try:
        while True:
            sound.offer(panel_sound.samples(convert, await track.recv()))
    except door_rtc.MediaStreamError:
        pass


class _Start:
    """Collect parameter sets separately until the first complete IDR picture."""

    def __init__(self):
        self.headers = {}

    def from_answer(self, sdp):
        for line in sdp.splitlines():
            if not line.startswith("a=fmtp:"):
                continue
            match = re.search(r"\bsprop-parameter-sets=([^;\s]+)", line)
            if not match:
                continue
            for value in match[1].split(","):
                if len(value) > 65536:
                    continue
                try:
                    self._header(b64decode(value, validate=True))
                except Base64Error:
                    continue

    def _header(self, nal):
        if nal and len(nal) <= 65536 and (kind := nal[0] & 31) in (7, 8):
            self.headers[kind] = b"\x00\x00\x00\x01" + nal

    def picture(self, data):
        headers = set()
        key = False
        for nal in re.split(rb"\x00\x00\x00?\x01", data)[1:]:
            if not nal:
                continue
            kind = nal[0] & 31
            if kind in (7, 8):
                self._header(nal)
                headers.add(kind)
            if kind == 5:
                key = True
        if not key or len(self.headers) != 2:
            return None
        if len(headers) != 2:
            data = self.headers[7] + self.headers[8] + data
        parser = av.CodecContext.create("h264", "r")
        parser.parse(data)
        parser.parse(None)
        if not parser.width or not parser.height:
            return None
        return dimensions(
            parser.width, parser.height, parser.display_aspect_ratio
        ), data


async def receive(
    entity, index, send, failed, *, pace=None, sound=None, talk=None, generic=False
):
    """Own exactly one peer until navigation or camera failure.

    The peer only receives, unless ``talk`` is given: then it also offers a
    section of its own with a track that sends silence, and the station
    microphone while that is open.
    """
    session_id = ulid()
    config = entity.async_get_webrtc_client_configuration() if generic else None
    pc = door_rtc.new_peer(config.configuration.ice_servers if config else ())
    events = asyncio.Queue(maxsize=32)
    closed = None
    listener = None
    voice = Voice() if talk is not None else None

    def push(event):
        nonlocal closed
        if closed is not None:
            return
        if isinstance(event, dict) and event.get("type") == "closed":
            # The provider has already stopped. Discard its pending frames.
            while not events.empty():
                events.get_nowait()
            closed = event = CameraClosed(event.get("reason"))
        if events.full():
            failed.set()
        else:
            events.put_nowait(event)

    @pc.on("connectionstatechange")
    def connection_changed():
        if pc.connectionState in ("failed", "closed"):
            push(WebRTCError("disconnected", ""))

    @pc.on("track")
    def track_added(track):
        nonlocal listener
        if track.kind == "audio" and sound is not None and listener is None:
            listener = asyncio.ensure_future(_listen(track, sound))

    try:
        if config and config.data_channel:
            pc.createDataChannel(config.data_channel)
        video = pc.addTransceiver("video", direction="recvonly")
        video.setCodecPreferences(
            [
                c
                for mime in (
                    ("video/H264", "video/VP8") if generic else ("video/H264",)
                )
                for c in door_rtc.RTCRtpReceiver.getCapabilities("video").codecs
                if c.mimeType == mime
            ]
        )
        if not hasattr(video.receiver, door_rtc.DECODER_QUEUE):
            raise RuntimeError("Unsupported WebRTC receiver")
        setattr(
            video.receiver,
            door_rtc.DECODER_QUEUE,
            _Video(push) if generic else door_rtc._Undecoded(push),
        )
        # Native cameras generally share one audio section. The doorbell
        # can use distinct codecs in the two directions.
        if generic and voice is not None:
            speech = audio = pc.addTransceiver(voice, direction="sendrecv")
            voice.sender = speech.sender
        else:
            audio = pc.addTransceiver("audio", direction="recvonly")
            speech = None
            if voice is not None:
                speech = pc.addTransceiver(voice, direction="sendonly")
                voice.sender = speech.sender
        if not hasattr(audio.receiver, door_rtc.DECODER_QUEUE):
            raise RuntimeError("Unsupported audio receiver")
        setattr(
            audio.receiver,
            door_rtc.DECODER_QUEUE,
            _Audio(sound, asyncio.get_running_loop()),
        )
        async with asyncio.timeout(15):
            await pc.setLocalDescription(await pc.createOffer())
            # A provider may cancel its opening offer on takeover. Keep that
            # cancellation separate from navigation cancelling the panel.
            offer = asyncio.create_task(
                entity.async_handle_async_webrtc_offer(
                    pc.localDescription.sdp, session_id, push
                )
            )
            try:
                await offer
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                raise closed or CameraClosed(None) from None
        pending = []
        size = None
        start = _Start()
        converter = None
        async with asyncio.timeout(15) as deadline:
            while not failed.is_set():
                event = await events.get()
                if isinstance(event, CameraClosed):
                    raise event
                if isinstance(event, WebRTCError):
                    if event.code == "view_unit_retry_wait":
                        raise CameraClosed(event.code)
                    raise ConnectionError("Camera rejected the offer")
                if isinstance(event, WebRTCCandidate):
                    candidate = door_rtc.browser_candidate(event.candidate)
                    if candidate:
                        if pc.remoteDescription:
                            await pc.addIceCandidate(candidate)
                        elif len(pending) < 32:
                            pending.append(candidate)
                    continue
                if isinstance(event, WebRTCAnswer):
                    start.from_answer(event.answer)
                    await pc.setRemoteDescription(
                        door_rtc.RTCSessionDescription(event.answer, "answer")
                    )
                    for candidate in pending:
                        await pc.addIceCandidate(candidate)
                    pending.clear()
                    if voice is not None:
                        if _sends(speech) and (
                            not generic
                            or re.search(r"^m=audio [1-9]", event.answer, re.MULTILINE)
                        ):
                            talk.connected(voice)
                        else:
                            talk.refuse()
                    continue
                if isinstance(event, tuple):
                    if converter is None:
                        converter = _Convert(event[0])
                    picture = await asyncio.to_thread(
                        converter.picture, event[1], index
                    )
                    if picture:
                        await send(picture)
                        if talk is not None:
                            talk.shown = True
                        deadline.reschedule(asyncio.get_running_loop().time() + 6)
                    continue
                if not isinstance(event, bytes):
                    continue
                taken = event
                if size is None:
                    picture = await asyncio.to_thread(start.picture, event)
                    if picture is None:
                        continue
                    size, event = picture
                w, h, aspect = size
                # Pictures that arrive in one burst must not pile up behind a wait.
                if pace is not None and events.qsize() < 8:
                    await pace(taken)
                await send(packet(index, "H", w, h, event, round(aspect * 10000)))
                if talk is not None:
                    talk.shown = True
                deadline.reschedule(asyncio.get_running_loop().time() + 6)
    finally:
        if talk is not None:
            talk.closed()
        tasks = [] if listener is None else [listener]
        for task in tasks:
            task.cancel()
        if voice is not None:
            voice.stop()
        try:
            # Close as the card does, also after the time limit or going back.
            entity.close_webrtc_session(session_id)
        finally:
            await pc.close()
            await asyncio.gather(*tasks, return_exceptions=True)
