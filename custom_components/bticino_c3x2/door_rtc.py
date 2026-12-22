"""Negotiate one receive-only H.264 track with the station and pass it on undecoded."""

import asyncio
import queue
import re
import time
import warnings
from contextlib import contextmanager
from fractions import Fraction

# aiortc computes CRC32C only for SCTP data channels; these sessions carry
# audio and video only, so the slower pure-Python fallback that
# google-crc32c warns about on import is never on their path.
with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore", message=".*google-crc32c.*", category=RuntimeWarning
    )
    from aiortc import (
        RTCConfiguration,
        RTCIceServer,
        RTCPeerConnection,
        RTCRtpReceiver,
        RTCSessionDescription,
    )
    from aiortc.jitterbuffer import JitterBuffer
    from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
    from aiortc.sdp import candidate_from_sdp, candidate_to_sdp
import dns.rdata
import dns.rdataclass
import dns.rdatatype as rdtype
from aioice.mdns import MDNS_RDCLASS
from av import Packet

from .audio_filters import ClickFilter, Compressor, HumFilter, WindFilter
from .audio_network import PauseFilter, Recovery, request_fec
from .contract_base import StationError
from .door_audio import (
    DECODER_QUEUE,
    Bridge,
    Sound,  # noqa: F401 - exposed to Viewer through the lazy RTC import
    Tap,
    audio_input,
)
from .door_sound import (
    ADAPTIVE,
    CONF_COMPRESS,
    CONF_DYNAMIC,
    CONF_FEC,
    CONF_GATE,
    CONF_HUM_FILTER,
    CONF_JITTER,
    CONF_PLC,
    CONF_SPECTRAL,
    CONF_STATS,
    CONF_SYNC,
    CONF_WIND,
    HUM_HZ,
    MEASURED,
    MIC_BUFFER,
    PRECISE,
    audio_settings,
    door_sound,
)
from .media_sdp import (
    AUDIO_PAYLOAD,
    STATION_VIDEO_PAYLOAD,
    VIEW_VIDEO_PAYLOAD,
    validate_view_offer,
)
from .picture_clock import VIDEO_RATE, PictureClock, taken_at
from .spectral_audio import SpeechSpectrum

VIDEO_BASE = Fraction(1, VIDEO_RATE)


def _prepare_mdns():
    """Resolve common DNS-SD decoders before aioice receives its first packet."""
    # HA loads this module in an executor. dnspython caches decoder classes
    # separately for ordinary IN records and mDNS records with cache flush.
    for cls in (dns.rdataclass.IN, MDNS_RDCLASS):
        for kind in (
            rdtype.PTR,
            rdtype.TXT,
            rdtype.SRV,
            rdtype.A,
            rdtype.AAAA,
            rdtype.NSEC,
        ):
            dns.rdata.get_rdata_class(cls, kind)


_prepare_mdns()


class Pictures(MediaStreamTrack):
    """The entrance's H.264 pictures for one viewer, sent on without encoding."""

    kind = "video"

    def __init__(self, first, pictures, ended):
        super().__init__()
        self._first = first
        self._pictures = pictures
        self._ended = ended
        self._started = time.monotonic()
        self._pts = -1
        self._first_sent = self._last_sent = None
        self._last_picture = None

    async def _pace_start(self, picture):
        """Space a burst per viewer without holding the first frame or a cached GOP."""
        now = time.monotonic()
        if self._first_sent is None:
            self._first_sent = now
        if now - self._first_sent >= 2:
            self._last_picture = None
            return
        previous, self._last_picture = self._last_picture, picture
        # The clock anchor can move as new frames arrive. Compare both capture
        # times now, and cap extra lag at one 25 fps frame even after a stall.
        if previous is not None and self._last_sent is not None:
            at = taken_at(picture, now)
            step = at - taken_at(previous, now)
            if 0 < step <= 0.1:
                due = min(self._last_sent + step * 0.8, at + 0.04, now + 0.04)
                if due > now:
                    await asyncio.sleep(due - now)
                    if self.readyState != "live":
                        raise MediaStreamError
        self._last_sent = time.monotonic()

    async def recv(self):
        if self.readyState != "live":
            raise MediaStreamError
        # The first picture is awaited while the browser already connects.
        first, self._first = self._first, None
        try:
            if first is not None:
                data = await first
            else:
                data = await anext(self._pictures, None)
        except Exception:  # noqa: BLE001 - a station without picture ends the view
            data = None
        if data is None:
            self.stop()
            self._ended()
            raise MediaStreamError
        await self._pace_start(data)
        packet = Packet(data)
        # Pictures kept for a late viewer are older than the view; time still
        # moves on.
        at = taken_at(data, time.monotonic())
        elapsed = int((at - self._started) * VIDEO_RATE)
        self._pts = max(self._pts + 1, elapsed)
        packet.pts = self._pts
        packet.time_base = VIDEO_BASE
        return packet


class BrowserCodecError(ValueError):
    """The browser cannot receive this H.264 stream."""


def h264_only(sdp):
    """The browser's offer without the codecs the station does not send.

    aiortc settles on a codec while it reads the offer, so the choice has to be
    made before. The station's pictures are not transcoded.
    """
    head, *media = re.split(r"(?m)^(?=m=)", sdp)
    for at, section in enumerate(media):
        if not section.startswith("m=video "):
            continue
        h264 = set(re.findall(r"(?mi)^a=rtpmap:(\d+) H264/90000", section))
        # Single-NAL mode cannot carry the station's larger pictures.
        h264 &= set(re.findall(r"(?m)^a=fmtp:(\d+) .*packetization-mode=1\b", section))
        kept = h264 | {
            number
            for number, of in re.findall(r"(?m)^a=fmtp:(\d+) apt=(\d+)", section)
            if of in h264
        }
        if not h264:
            raise BrowserCodecError("Offer carries no H.264")
        lines = section.splitlines(keepends=True)
        fields = lines[0].split()
        lines[0] = " ".join(fields[:3] + [n for n in fields[3:] if n in kept]) + "\r\n"
        media[at] = "".join(
            line
            for line in lines
            if not (found := re.match(r"a=(?:rtpmap|fmtp|rtcp-fb):(\d+) ", line))
            or found[1] in kept
        )
    return head + "".join(media)


def browser_candidate(candidate):
    """Home Assistant's candidate for aiortc, or None when it is of no use."""
    value = candidate.candidate.removeprefix("candidate:")
    if not value:
        return None
    try:
        item = candidate_from_sdp(value)
    except (AssertionError, IndexError, ValueError):
        return None
    if item.protocol.lower() != "udp":
        return None
    item.sdpMid = candidate.sdp_mid
    item.sdpMLineIndex = candidate.sdp_m_line_index
    if item.sdpMid is None and item.sdpMLineIndex is None:
        item.sdpMLineIndex = 0
    return item


def new_peer(ice_servers=()):
    return RTCPeerConnection(
        RTCConfiguration(
            iceServers=[
                RTCIceServer(
                    urls=server.urls,
                    username=server.username,
                    credential=server.credential,
                )
                for server in ice_servers
            ]
        )
    )


def host_candidate(value, address):
    if not isinstance(value, str) or not value.startswith("candidate:"):
        raise ValueError("Missing ICE candidate")
    candidate = candidate_from_sdp(value.removeprefix("candidate:"))
    if not (
        candidate.ip == address
        and candidate.protocol.lower() == "udp"
        and candidate.type == "host"
        and candidate.component == 1
        and 0 < candidate.port < 65536
    ):
        return None
    candidate.sdpMLineIndex = 0
    return candidate


class ViewStartBuffer(JitterBuffer):
    """Bound the initial wait for missing station video packets on one peer."""

    def __init__(self, capacity):
        super().__init__(capacity=capacity, is_video=True)
        self._startup_until = None
        self._gap = None
        self._since = 0.0

    def _is_overdue(self, packet):
        # aiortc 1.17.2 calls this after releasing contiguous frames. Keep
        # its normal loss handling, including partial-frame removal and PLI.
        if super()._is_overdue(packet):
            return True
        now = time.monotonic()
        if self._startup_until is None:
            self._startup_until = now + 2
        if now >= self._startup_until:
            return False
        if self._packets[packet.sequence_number % self.capacity] is not packet:
            return False
        # Only shorten the wait for an actual hole. A large keyframe still
        # being assembled must not be discarded just because it takes time.
        distance = (packet.sequence_number - self._origin) & 0xFFFF
        if distance >= self.capacity:
            return False
        for offset in range(distance):
            seq = (self._origin + offset) & 0xFFFF
            if self._packets[seq % self.capacity] is None:
                if seq != self._gap:
                    self._gap, self._since = seq, now
                return now - self._since >= 0.12
        return False


class _Undecoded(queue.Queue):
    """Stand in for the decoder queue: forward pictures, decode nothing."""

    def __init__(self, sink):
        super().__init__()
        self.sink = sink
        self.clock = PictureClock()

    def put(self, item, block=True, timeout=None):
        if item is None:
            # Lets aiortc's idle decoder thread end with the receiver.
            super().put(item, block, timeout)
        else:
            frame = item[1]
            self.sink(self.clock.picture(frame.data, frame.timestamp, time.monotonic()))


# The payload types the station accepts: a ring's video on 96, the video of
# our own offer for a view or a Home Call on 100, Opus on 111 (media_sdp).


_FINGERPRINT = re.compile(r"a=fingerprint:sha-256 (?:[\da-fA-F]{2}:){31}[\da-fA-F]{2}")


def _station_lines(lines, station_ip):
    """The station's SDP lines with only its own host candidates; a foreign
    connection address or a preselected route is refused."""
    kept = []
    for line in lines:
        if (
            line.startswith("a=candidate:")
            and host_candidate(line[2:], station_ip) is None
        ):
            continue
        if line.startswith("c=") and line not in (
            "c=IN IP4 0.0.0.0",
            "c=IN IP4 " + station_ip,
        ):
            raise ValueError("Unexpected SDP connection address")
        if line.startswith("a=remote-candidates:"):
            raise ValueError("Unexpected preselected route")
        kept.append(line)
    return kept


def _renumber(sdp, kind, number):
    """Give the one codec of a media section the payload type ``number``."""
    out, inside = [], False
    for line in sdp.split("\r\n"):
        if line.startswith("m="):
            inside = line.startswith(f"m={kind} ")
            if inside:
                line = re.sub(r"\d+$", str(number), line)
        elif inside:
            line = re.sub(r"^(a=(?:rtpmap|rtcp-fb|fmtp):)\d+", rf"\g<1>{number}", line)
        out.append(line)
    return "\r\n".join(out)


@contextmanager
def _station_route(pc, local_ip):
    """Bind each station transport to the OS route, even on unlisted interfaces.

    aiortc 1.17.2 has no local-address option. Scope the address selection to
    this peer's gatherers during setLocalDescription. BUNDLE may share one
    connection. Browser peers and other integrations keep their own routing.
    """
    connections = {
        trx.receiver.transport.transport.iceGatherer._connection
        for trx in pc.getTransceivers()
    }
    overrides = []
    try:
        for connection in connections:
            gather = connection.get_component_candidates

            async def routed(component, addresses, timeout=5, *, original=gather):
                return await original(
                    component=component, addresses=[local_ip], timeout=timeout
                )

            connection.get_component_candidates = routed
            overrides.append(connection)
        yield
    finally:
        for connection in overrides:
            del connection.get_component_candidates


async def make_offer(
    pc, local_ip, sink, video_payload=STATION_VIDEO_PAYLOAD, *, entrance_view=False
):
    """Return the offer and the single UDP host candidate for local_ip.

    The offer asks for sound in both directions ahead of the video. Nothing
    is sent until speak().
    """
    sound = pc.addTransceiver("audio", direction="sendrecv")
    opus = [
        c
        for c in RTCRtpReceiver.getCapabilities("audio").codecs
        if c.mimeType == "audio/opus"
    ]
    if not opus:
        raise StationError("opus_unavailable")
    sound.setCodecPreferences(opus)
    trx = pc.addTransceiver("video", direction="recvonly")
    if not hasattr(trx.receiver, DECODER_QUEUE):
        raise StationError("unsupported_receiver")
    if entrance_view:
        original = trx.receiver._RTCRtpReceiver__jitter_buffer
        trx.receiver._RTCRtpReceiver__jitter_buffer = ViewStartBuffer(original.capacity)
    setattr(trx.receiver, DECODER_QUEUE, _Undecoded(sink))
    codecs = [
        c
        for c in RTCRtpReceiver.getCapabilities("video").codecs
        if c.mimeType == "video/H264"
        and c.parameters.get("profile-level-id") == "42e01f"
    ]
    if not codecs:
        raise StationError("h264_unavailable")
    trx.setCodecPreferences(codecs)
    offer = await pc.createOffer()
    offer_sdp = _renumber(offer.sdp, "video", video_payload)
    offer_sdp = _renumber(offer_sdp, "audio", AUDIO_PAYLOAD)
    with _station_route(pc, local_ip):
        await pc.setLocalDescription(RTCSessionDescription(offer_sdp, "offer"))
    return _local_description(pc, local_ip, "offer")


async def accept_answer(
    pc,
    sdp,
    station_ip,
    video_payload=STATION_VIDEO_PAYLOAD,
    *,
    audio_required=False,
):
    """Validate the station's answer and keep only its LAN candidates."""
    lines = sdp.splitlines()
    media = [line for line in lines if line.startswith("m=")]
    lower = [line.lower() for line in lines]
    video = rf"m=video [1-9]\d* UDP/TLS/RTP/SAVPF {video_payload}"
    if audio_required:
        expected = [
            r"m=audio [1-9]\d* UDP/TLS/RTP/SAVPF 111",
            rf"(?:{video}|m=video 0 UDP/TLS/RTP/SAVPF {video_payload})",
        ]
    else:
        # A port of 0 declines the sound and leaves the video as it was.
        expected = [r"m=audio (?:0 .*|[1-9]\d* UDP/TLS/RTP/SAVPF 111)", video]
    first_media = lines.index(media[0]) if media else len(lines)
    next_media = lines.index(media[1]) if len(media) > 1 else len(lines)
    if not (
        len(media) == len(expected)
        and all(re.fullmatch(e, m) for e, m in zip(expected, media, strict=True))
        and (media[0].startswith("m=audio 0 ") or "a=rtpmap:111 opus/48000/2" in lower)
        and (audio_required or f"a=rtpmap:{video_payload} h264/90000" in lower)
        and "a=rtcp-mux" in lines
        and (
            "a=sendrecv" in lines[first_media:next_media]
            if audio_required
            else "a=sendonly" in lines
        )
        and any(_FINGERPRINT.fullmatch(line) for line in lines)
    ):
        raise ValueError("Answer does not negotiate the offered tracks")
    kept = _station_lines(lines, station_ip)
    await pc.setRemoteDescription(
        RTCSessionDescription("\r\n".join(kept) + "\r\n", "answer")
    )


def _local_description(pc, local_ip, kind):
    """The local SDP without candidates, and the one UDP host candidate for local_ip."""
    lines, candidates, section = [], [], 0
    for line in pc.localDescription.sdp.splitlines():
        if line.startswith("m="):
            section += 1
            # The usable endpoint is carried only in ICE. aiortc may put its
            # gathered UDP port into this field: send the discard port.
            line = re.sub(r"^(m=(?:audio|video) )\d+", r"\g<1>9", line)
        if line.startswith("a=candidate:"):
            # Bundled media travel on the first section's transport; an offer
            # still lists one transport per section.
            if (
                section == 1
                and host_candidate(line[2:], local_ip) is not None
                and line[2:] not in candidates
            ):
                candidates.append(line[2:])
        elif line.startswith("c=IN "):
            lines.append("c=IN IP4 " + local_ip)
        elif line != "a=end-of-candidates":
            lines.append(line)
    if not candidates:
        raise StationError("udp_bind_failed")
    if len(candidates) != 1:
        raise StationError("ambiguous_udp_route")
    return {"type": kind, "sdp": "\r\n".join(lines) + "\r\n"}, candidates[0]


async def accept_offer(pc, sdp, local_ip, station_ip, sink):
    """Answer the station's own offer for a call.

    Its video is taken, its sound agreed in both directions.
    """
    lines = sdp.splitlines()
    media = [line for line in lines if line.startswith("m=")]
    video_first = media and media[0].startswith("m=video ")
    expected = (
        [
            r"m=video [1-9]\d* UDP/TLS/RTP/SAVPF 96",
            r"m=audio [1-9]\d* UDP/TLS/RTP/SAVPF \d+(?: \d+)*",
        ]
        if video_first
        else [
            r"m=audio [1-9]\d* UDP/TLS/RTP/SAVPF 111",
            r"m=video [1-9]\d* UDP/TLS/RTP/SAVPF 96",
        ]
    )
    if len(media) == 1:
        expected = [r"m=video [1-9]\d* UDP/TLS/RTP/SAVPF 96"]
    if not (
        1 <= len(media) <= 2
        and all(
            re.fullmatch(pattern, item)
            for pattern, item in zip(expected, media, strict=True)
        )
        and f"a=rtpmap:{STATION_VIDEO_PAYLOAD} h264/90000"
        in [line.lower() for line in lines]
        and (
            len(media) == 1
            or video_first
            or f"a=rtpmap:{AUDIO_PAYLOAD} opus/48000/2"
            in [line.lower() for line in lines]
        )
        and "a=sendonly" in lines
        and any(_FINGERPRINT.fullmatch(line) for line in lines)
    ):
        raise ValueError("Offer does not send a single H.264 track")
    kept = _station_lines(lines, station_ip)
    await pc.setRemoteDescription(
        RTCSessionDescription("\r\n".join(kept) + "\r\n", "offer")
    )
    video = [t for t in pc.getTransceivers() if t.kind == "video"]
    if len(video) != 1 or not hasattr(video[0].receiver, DECODER_QUEUE):
        raise StationError("unsupported_receiver")
    setattr(video[0].receiver, DECODER_QUEUE, _Undecoded(sink))
    for trx in pc.getTransceivers():
        if trx.kind == "video":
            trx.direction = "recvonly"
        else:
            # Agreed, but silent until speak(): nothing reaches the entrance
            # before somebody has answered.
            trx.direction = "sendrecv"
    with _station_route(pc, local_ip):
        await pc.setLocalDescription(await pc.createAnswer())
    return _local_description(pc, local_ip, "answer")


class Receiver:
    """Media peer of one door session: receives H.264 and never decodes it."""

    def __init__(
        self,
        local_ip,
        station_ip,
        sink,
        on_first_audio=None,
        *,
        video_payload=STATION_VIDEO_PAYLOAD,
        entrance_view=False,
        options=None,
    ):
        self.pc = new_peer()
        self.initial_audio = audio_settings(options or {})
        self.sound = door_sound(options or {})
        mode = self.sound[CONF_HUM_FILTER]
        self.hum = (
            HumFilter(frequencies=self.sound[HUM_HZ])
            if mode == MEASURED
            else HumFilter(adaptive=mode == ADAPTIVE)
            if mode in (PRECISE, ADAPTIVE)
            else None
        )
        self.adaptive_mic = (options or {}).get(MIC_BUFFER) is True
        self.spectrum = (
            SpeechSpectrum(self.sound[CONF_SPECTRAL], self.sound[CONF_DYNAMIC])
            if self.sound[CONF_SPECTRAL] or self.sound[CONF_DYNAMIC]
            else None
        )
        self.clicks = ClickFilter()
        self.wind = WindFilter() if self.sound[CONF_WIND] else None
        self.compressor = Compressor() if self.sound[CONF_COMPRESS] else None
        self.filter = PauseFilter() if self.sound[CONF_GATE] else None
        self.recovery = None
        self.audio_source = None
        self.dropped = 0
        self.local_ip = local_ip
        self.station_ip = station_ip
        self.sink = sink
        self.answered = False
        self.early = []
        # Sound of a call: what the station hears, and who listens to the entrance.
        self.bridge = Bridge(options)
        self.taps = set()
        # Told once when the entrance's sound first arrives (a Home Call is
        # answered then).
        self.on_first_audio = on_first_audio
        self.video_payload = video_payload
        self.entrance_view = entrance_view
        self._pump = None
        self.pc.on("track", self._track)

    def _track(self, track):
        if track.kind == "audio" and self._pump is None:
            self.audio_source = audio_input(
                self.pc,
                track,
                station=True,
                adaptive=self.sound[CONF_JITTER],
                recover=self.recovery is not None,
            )
            self._pump = asyncio.ensure_future(self._listen(self.audio_source))

    async def _listen(self, track):
        """Drain the entrance sound so it never piles up, and hand it to listeners."""
        try:
            while True:
                frame = await track.recv()
                if self.bridge.measurement is not None:
                    self.bridge.measurement.receive(frame)
                if self.on_first_audio is not None:
                    first, self.on_first_audio = self.on_first_audio, None
                    first(self)
                if self.recovery is not None:
                    payload = frame.opaque if isinstance(frame.opaque, bytes) else None
                    missing = self.recovery.recover(
                        frame, payload, lost=getattr(track, "lost", False)
                    )
                    if missing is not None:
                        self._deliver(missing)
                self._deliver(frame)
        except MediaStreamError:
            pass
        finally:
            for tap in tuple(self.taps):
                if tap.frames.full():
                    tap.frames.get_nowait()
                tap.frames.put_nowait(None)

    def _deliver(self, frame):
        frame = self.clicks.apply(frame)
        if self.hum:
            frame = self.hum.apply(frame)
        if self.wind:
            frame = self.wind.apply(frame)
        if self.spectrum:
            frame = self.spectrum.apply(frame)
        if self.filter:
            frame = self.filter.apply(frame)
        if self.compressor:
            frame = self.compressor.apply(frame)
        for tap in tuple(self.taps):
            if tap.frames.full():
                self.dropped += 1
                tap.frames.get_nowait()
            tap.frames.put_nowait(frame)

    async def audio_stats(self):
        if not self.sound[CONF_STATS]:
            return None
        report = {
            "tap_drops": self.dropped,
            "fec_available": bool(self.recovery and self.recovery.fec),
            "plc_available": bool(self.recovery and self.recovery.plc),
            "plc_concealed": self.recovery.concealed if self.recovery else 0,
            "fec_repaired": self.recovery.repaired if self.recovery else 0,
        }
        if buffer := getattr(self.audio_source, "buffer", None):
            report["prefetch_packets"] = buffer._keep + 1
            report["last_decode_queue_ms"] = self.audio_source.decode_ms
        for stat in (await self.pc.getStats()).values():
            if getattr(stat, "kind", None) != "audio":
                continue
            if stat.type == "inbound-rtp":
                report.update(
                    received=stat.packetsReceived,
                    lost=stat.packetsLost,
                    jitter_ms=round(stat.jitter * 1000, 1),
                )
            if stat.type == "remote-inbound-rtp" and stat.roundTripTime is not None:
                report["round_trip_ms"] = round(stat.roundTripTime * 1000, 1)
        return report

    def speak(self):
        """Start sending to the station once the call has been answered."""
        for trx in self.pc.getTransceivers():
            if trx.kind == "audio" and trx.sender.track is None:
                self.bridge.sender = trx.sender
                trx.sender.replaceTrack(self.bridge)

    def tap(self):
        """A track that carries the entrance sound from now on."""
        item = Tap(self.taps.discard)
        item.sync = self.sound[CONF_SYNC]
        self.taps.add(item)
        return item

    async def _prepare_audio(self):
        if (self.sound[CONF_FEC] or self.sound[CONF_PLC]) and self.recovery is None:
            self.recovery = await asyncio.to_thread(
                Recovery.open, fec=self.sound[CONF_FEC], plc=self.sound[CONF_PLC]
            )

    def advertise(self, description, candidates, address):
        """Signal the HA address observed for this session, keeping the bound socket."""
        if address == self.local_ip:
            return description, candidates
        # The station accepts one bundled UDP endpoint. ICE checks sent by HA
        # let the station discover the return port even when NAT maps it too.
        if (
            len(candidates) != 1
            or (item := host_candidate(candidates[0], self.local_ip)) is None
        ):
            raise ValueError("Unexpected local media route")
        item.ip = address
        sdp = description["sdp"].replace(
            f"\r\nc=IN IP4 {self.local_ip}\r\n", f"\r\nc=IN IP4 {address}\r\n"
        )
        return {**description, "sdp": sdp}, ["candidate:" + candidate_to_sdp(item)]

    async def offer(self):
        await self._prepare_audio()
        offer, candidate = await make_offer(
            self.pc,
            self.local_ip,
            self.sink,
            self.video_payload,
            entrance_view=self.entrance_view,
        )
        if self.recovery and self.recovery.fec:
            offer["sdp"] = request_fec(offer["sdp"])
        if self.video_payload == VIEW_VIDEO_PAYLOAD:
            validate_view_offer(offer["sdp"])
        return offer, [candidate]

    async def accept(self, sdp):
        """Answer an offer of the station; returns the answer and its candidates."""
        await self._prepare_audio()
        answer, candidate = await accept_offer(
            self.pc, sdp, self.local_ip, self.station_ip, self.sink
        )
        if self.recovery and self.recovery.fec:
            answer["sdp"] = request_fec(answer["sdp"])
        self.answered = True
        for item in self.early:
            await self.pc.addIceCandidate(item)
        self.early.clear()
        return answer, [candidate]

    async def answer(self, sdp, *, audio_required=False):
        await accept_answer(
            self.pc,
            sdp,
            self.station_ip,
            video_payload=self.video_payload,
            audio_required=audio_required,
        )
        self.answered = True
        for item in self.early:
            await self.pc.addIceCandidate(item)
        self.early.clear()

    async def candidate(self, value):
        item = host_candidate(value, self.station_ip)
        if item is None:
            return
        if self.answered:
            await self.pc.addIceCandidate(item)
        elif len(self.early) < 8:
            self.early.append(item)
        else:
            raise ValueError("Too many pending candidates")

    async def close(self):
        if self.bridge.measurement is not None:
            self.bridge.measurement.finish(disconnected=True)
        self.bridge.stop()
        if self._pump is not None:
            self._pump.cancel()
            await asyncio.gather(self._pump, return_exceptions=True)
        for tap in tuple(self.taps):
            tap.stop()
        await self.pc.close()
