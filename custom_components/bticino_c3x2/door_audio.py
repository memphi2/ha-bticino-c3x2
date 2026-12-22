"""Relay compatible Opus while keeping decoded audio for recordings and speech."""

import asyncio
import queue
import time
from fractions import Fraction

from aiortc.codecs.opus import OpusEncoder
from aiortc.jitterbuffer import JitterBuffer
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from av import AudioFrame, AudioResampler, Packet

from .audio_network import AdaptiveBuffer
from .door_sound import MIC_GAIN, MIC_SWITCHES, outdoor_sound
from .outdoor_audio import Microphone

RATE = 48000
SAMPLES = 960
BASE = Fraction(1, RATE)
LIVE_FRAMES = 5
DECODER_QUEUE = "_RTCRtpReceiver__decoder_queue"


def _opus(codec):
    return (
        codec is not None
        and codec.mimeType.lower() == "audio/opus"
        and codec.clockRate == RATE
        and codec.channels == 2
    )


class AudioInput(queue.Queue):
    """Match complete Opus payloads with the frames aiortc actually decoded.

    aiortc 1.17.2 puts depacketized frames on the queue from the event loop.
    Its decoder thread consumes the unchanged queue. Only the event loop
    touches the short history, so a failed decode never shifts the pairing.
    """

    def __init__(self, track):
        super().__init__()
        self.track = track
        self.pending = {}
        self.buffer = None
        self.decode_ms = None
        self.previous = None
        self.lost = False

    def put(self, item, block=True, timeout=None):
        if item is not None:
            codec, encoded = item
            if _opus(codec) and encoded.data:
                self.pending[encoded.timestamp] = (
                    encoded.data,
                    time.monotonic(),
                    getattr(encoded, "rtp_source", None),
                )
                if len(self.pending) > 32:
                    oldest = next(iter(self.pending))
                    self.pending.pop(oldest)
            else:
                self.pending.clear()
        super().put(item, block, timeout)

    async def recv(self):
        frame = await self.track.recv()
        payload, queued, source = self.pending.pop(frame.pts, (None, None, None))
        self.lost = False
        if source and self.previous and source[0] == self.previous[0]:
            self.lost = ((source[1] - self.previous[1]) & 0xFFFF) == 2
        self.previous = source
        if queued is not None:
            self.decode_ms = round((time.monotonic() - queued) * 1000, 1)
        if (
            payload
            and frame.sample_rate == RATE
            and frame.samples == SAMPLES
            and frame.time_base == BASE
        ):
            frame.opaque = payload
        return frame


def audio_input(pc, track, *, station=False, adaptive=False, recover=False):
    """Attach before the decoder starts. Keep the browser default unless adaptive playout is requested."""
    transceiver = next(
        (t for t in pc.getTransceivers() if t.receiver.track is track), None
    )
    if transceiver is None:
        return track
    receiver = transceiver.receiver
    if not hasattr(receiver, DECODER_QUEUE) or getattr(
        receiver, "_RTCRtpReceiver__started", True
    ):
        return track
    source = AudioInput(track)
    setattr(receiver, DECODER_QUEUE, source)
    if station or adaptive:
        source.buffer = (
            AdaptiveBuffer(
                adaptive=adaptive,
                clock_rates={
                    codec.payloadType: codec.clockRate
                    for codec in getattr(transceiver, "_codecs", ())
                },
            )
            if adaptive or recover
            else JitterBuffer(capacity=16, prefetch=2)
        )
        receiver._RTCRtpReceiver__jitter_buffer = source.buffer
    return source


class Output(MediaStreamTrack):
    """Use one sample clock per listener, including silence and spoken replies."""

    kind = "audio"

    def __init__(self):
        super().__init__()
        self.sender = None
        self._pts = 0
        self._encoder = None

    def _encode(self, frame):
        if self._encoder is None:
            self._encoder = OpusEncoder()
        return self._encoder.encode(frame)[0][0]

    async def output(self, frame):
        pts = self._pts
        self._pts += frame.samples * RATE // frame.sample_rate
        opus = _opus(getattr(self.sender, "_RTCRtpSender__codec", None))
        if (
            opus
            and frame.sample_rate == RATE
            and frame.samples == SAMPLES
            and isinstance(frame.opaque, bytes)
        ):
            data = frame.opaque
            self._encoder = None
        else:
            # Several listeners may be reading the same decoded frame.
            copy = AudioFrame.from_ndarray(
                frame.to_ndarray(), format=frame.format.name, layout=frame.layout.name
            )
            copy.sample_rate = frame.sample_rate
            copy.pts, copy.time_base = pts, BASE
            if not opus or frame.sample_rate != RATE or frame.samples != SAMPLES:
                return copy
            # The encoder keeps a private clock across gaps. Stamp its payload
            # ourselves so a switch between microphone and silence never rewinds.
            data = await asyncio.to_thread(self._encode, copy)
        packet = Packet(data)
        packet.pts, packet.time_base = pts, BASE
        return packet


class Bridge(Output):
    """What the station hears once the call has been answered."""

    def __init__(self, options=None):
        super().__init__()
        self.measurement = None
        settings = outdoor_sound(options or {})
        self.settings = (
            settings
            if settings[MIC_GAIN] or any(settings[k] for k in MIC_SWITCHES)
            else None
        )
        self.mic = None
        self.frames = asyncio.Queue(maxsize=LIVE_FRAMES)
        self._next = None
        self._resampler = self._format = None

    def clear(self):
        self.mic = None
        self._resampler = self._format = None
        while not self.frames.empty():
            self.frames.get_nowait()

    def push(self, frame, *, announcement=False):
        """Keep up to 100 ms of speech. Normalize other microphone codecs."""
        if announcement:
            self.mic = None
            self._resampler = self._format = None
            self._put(frame)
            return
        if self.measurement is not None:
            self.measurement.send(frame)
        if self.settings and self.mic is None:
            self.mic = Microphone(self.settings)
        if (
            frame.sample_rate == RATE
            and frame.samples == SAMPLES
            and (
                not self.mic
                or (frame.format.name == "s16" and frame.layout.name == "stereo")
            )
        ):
            self._resampler = self._format = None
            self._put(frame)
            return
        fmt = frame.sample_rate, frame.format.name, frame.layout.name
        if fmt != self._format:
            self._format = fmt
            self._resampler = AudioResampler(
                format="s16", layout="stereo", rate=RATE, frame_size=SAMPLES
            )
        for part in self._resampler.resample(frame):
            self._put(part)

    def _put(self, frame):
        if self.frames.full():
            self.frames.get_nowait()
        self.frames.put_nowait(self.mic.apply(frame) if self.mic else frame)

    async def recv(self):
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        if self._next is not None and self._next > now:
            await asyncio.sleep(self._next - now)
        if self.readyState != "live":
            raise MediaStreamError
        now = time.monotonic()
        if self._next is None or now - self._next >= SAMPLES / RATE:
            self._next = now
        self._next += SAMPLES / RATE
        try:
            frame = self.frames.get_nowait()
        except asyncio.QueueEmpty:
            frame = AudioFrame(format="s16", layout="stereo", samples=SAMPLES)
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.sample_rate = RATE
        return await self.output(frame)


class Tap(Output):
    """One listener, or a PCM recording with more room for scheduling delays."""

    def __init__(self, leave):
        super().__init__()
        self.frames = asyncio.Queue(maxsize=25)
        self._leave = leave
        self.sync = False
        self._origin = None

    def live(self, sender):
        self.sender = sender
        self.frames = asyncio.Queue(maxsize=LIVE_FRAMES)

    async def recv(self):
        if self.readyState != "live":
            raise MediaStreamError
        frame = await self.frames.get()
        if frame is None or self.readyState != "live":
            self.stop()
            raise MediaStreamError
        if self.sync and frame.pts is not None and frame.time_base == BASE:
            if self._origin is None:
                self._origin = frame.pts
            relative = frame.pts - self._origin
            if self._pts <= relative <= self._pts + RATE:
                self._pts = relative
            else:
                self._origin = frame.pts - self._pts
        return await self.output(frame)

    def stop(self):
        if self.readyState == "live":
            super().stop()
            self._leave(self)
            if self.frames.empty():
                self.frames.put_nowait(None)


class Sound(MediaStreamTrack):
    """A listener's place in the answer before the station's session exists."""

    kind = "audio"

    def __init__(self):
        super().__init__()
        self.sender = None
        self._tap = None
        self._ready = asyncio.Event()

    def join(self, tap):
        if self.readyState == "live":
            tap.live(self.sender)
            self._tap = tap
            self._ready.set()
        else:
            tap.stop()

    async def recv(self):
        await self._ready.wait()
        if self._tap is None or self.readyState != "live":
            raise MediaStreamError
        return await self._tap.recv()

    def stop(self):
        super().stop()
        tap, self._tap = self._tap, None
        self._ready.set()
        if tap is not None:
            tap.stop()
