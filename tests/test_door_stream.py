"""Entrance video: start on the first reader, undecoded H.264, end with the last."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from homeassistant.config_entries import ConfigEntryState
from media_helpers import until
from runtime_double import idle_runtime

from custom_components.bticino_c3x2 import api, camera, door_stream, picture_buffer
from custom_components.bticino_c3x2.api import (
    DOMAIN,
    parse_modules,
    parse_status,
    with_modules,
)
from custom_components.bticino_c3x2.door_session import CALL, LIVE_VIEW, AgentBroker
from custom_components.bticino_c3x2.door_stream import (
    DoorStream,
    DoorStreamView,
)
from custom_components.bticino_c3x2.picture_buffer import starts_picture_group

IDENTITY = "00:11:22:33:44:55"


# The station's module list as its answering machine reports it.
MODULES = [
    {
        "type": "BNEU",
        "subSystem": "SCS",
        "id": "445566-0000-000000000001",
        "name": "Haustür",
        "hidden": False,
        "pvtAddr": "20",
    }
]


def status(identity=IDENTITY, firmware="1.2.1"):
    return json.dumps(
        {
            "protocol": 1,
            "model": "C3X2",
            "firmware": firmware,
            "agent_version": "0.1.2",
            "identity": identity,
            "capabilities": [
                "status",
                "mqtt_call_events",
                LIVE_VIEW,
            ],
        }
    )


class Station:
    """An agent double without the live call adapter."""

    def __init__(self, identity=IDENTITY):
        self.identity = identity
        self.effects = []
        self.connections = 0

    async def state(self):
        self.connections += 1
        return {"identity": self.identity}

    async def status(self, **flags):
        return status(self.identity)

    async def modules(self):
        return MODULES

    async def capabilities(self):
        return {"api": 1, "features": []}

    async def idle(self):
        return True

    async def frame(self, frame):
        self.effects.append(frame)
        return True


def home(monkeypatch, station):
    """A loaded entry whose stream reaches the station double."""
    monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **_: ["127.0.0.1"])
    monkeypatch.setattr(api, "agent", lambda hass, config: station)
    monkeypatch.setattr(door_stream, "route", lambda host: ("127.0.0.1", "127.0.0.1"))
    entry = SimpleNamespace(
        entry_id="station",
        domain=DOMAIN,
        unique_id=IDENTITY,
        data={"host": "station.invalid"},
        options={LIVE_VIEW: True},
        state=ConfigEntryState.LOADED,
        async_create_background_task=lambda hass, coro, name, **kw: asyncio.create_task(
            coro
        ),
    )
    hass = SimpleNamespace(
        async_add_executor_job=asyncio.to_thread,
        # The camera asks Home Assistant's labs settings, kept in hass.data.
        data={},
        config=SimpleNamespace(api=SimpleNamespace(use_ssl=False, port=8123)),
        config_entries=SimpleNamespace(
            async_get_entry=lambda ident: entry if ident == "station" else None
        ),
    )
    stream = DoorStream(hass, entry)
    entry.runtime_data = idle_runtime(
        door_stream=stream,
        snapshots=None,
        data=with_modules(parse_status(status()), parse_modules(MODULES)),
        last_update_success=True,
        config_entry=entry,
    )
    return hass, entry, stream


@asynccontextmanager
async def served(hass):
    app = web.Application()
    view = DoorStreamView(hass)

    async def handle(request):
        return await view.get(request, request.match_info["entry_id"])

    app.router.add_get(view.url, handle)
    async with TestClient(TestServer(app)) as client:
        yield client


async def settled(stream):
    async with asyncio.timeout(5):
        while stream.task is not None:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("code", [b"\x00\x00\x01", b"\x00\x00\x00\x01"])
def test_picture_group_starts_at_parameter_set_or_idr(code):
    assert starts_picture_group(
        code + b"\x67\x42" + code + b"\x68\xce" + code + b"\x65"
    )
    assert starts_picture_group(code + b"\x65\x88")
    assert not starts_picture_group(code + b"\x41\x9a")
    assert not starts_picture_group(code + b"\x06\x05" + code + b"\x41\x9a")
    assert not starts_picture_group(b"")
    assert not starts_picture_group(code)
    # A recording marks only pictures with an IDR slice as key pictures.
    from custom_components.bticino_c3x2.ring_capture import is_key

    assert is_key(code + b"\x65\x88") and not is_key(code + b"\x67\x42")


def test_view_offer_asks_for_sound_ahead_of_the_video(monkeypatch):
    from custom_components.bticino_c3x2 import door_rtc

    async def run():
        monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **_: ["127.0.0.1"])
        peer = door_rtc.Receiver("127.0.0.1", "127.0.0.1", lambda data: None)
        try:
            offer, candidates = await peer.offer()
            lines = offer["sdp"].splitlines()
            media = [line for line in lines if line.startswith("m=")]
            # The answer keeps the offer's order and payload types: Opus 111, then H.264.
            assert [m.split()[0] for m in media] == ["m=audio", "m=video"]
            assert media[0].endswith(" 111") and media[1].endswith(" 96")
            assert "a=rtpmap:111 opus/48000/2" in lines
            assert "a=group:BUNDLE 0 1" in lines
            assert lines.index("a=sendrecv") < lines.index("a=recvonly")
            assert len(candidates) == 1
            # Nothing is sent towards the entrance before somebody opens the sound.
            assert peer.pc.getTransceivers()[0].sender.track is None
            for bad in (
                "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
                "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n",
            ):
                with pytest.raises(ValueError, match="offered tracks"):
                    await peer.answer(bad)
        finally:
            await peer.close()

    asyncio.run(run())


def test_view_offer_uses_the_expected_video_payload(monkeypatch):
    from custom_components.bticino_c3x2 import door_rtc

    async def run():
        monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **_: ["127.0.0.1"])
        peer = door_rtc.Receiver(
            "127.0.0.1",
            "127.0.0.1",
            lambda data: None,
            video_payload=door_rtc.VIEW_VIDEO_PAYLOAD,
        )
        try:
            offer, _ = await peer.offer()
            assert "m=video 9 UDP/TLS/RTP/SAVPF 100" in offer["sdp"]
            assert "a=rtpmap:100 H264/90000" in offer["sdp"]
            assert "a=recvonly" in offer["sdp"]
        finally:
            await peer.close()

    asyncio.run(run())


def test_a_ring_photo_names_the_call_in_progress(monkeypatch):
    async def run():
        hass, entry, _ = home(monkeypatch, Station())
        given = []

        async def ring_photo(image, call_id=None):
            given.append((image, call_id))

        entry.runtime_data.snapshots = SimpleNamespace(ring_photo=ring_photo)
        cam = camera.DoorCamera(entry)
        cam.hass, cam.async_write_ha_state = hass, lambda: None
        cam._visit = ("epoch-7", "20")
        cam.preview.image = b"photo"
        cam._ring_changed()
        cam._ring_changed()
        cam.preview.image = None
        cam._ring_changed()
        assert cam._ring_saved is None
        # Without a call in progress the photo goes to the active visit.
        cam._visit, cam.preview.image = None, b"later"
        cam._ring_changed()
        await asyncio.sleep(0)
        assert given == [(b"photo", "epoch-7"), (b"later", None)]

    asyncio.run(run())


def test_browsers_are_offered_webrtc_only_and_hls_never_opens_the_entrance(monkeypatch):
    from homeassistant.components.camera import StreamType

    async def run():
        station = Station()
        hass, entry, stream = home(monkeypatch, station)
        cam = camera.DoorCamera(entry)
        cam.hass = hass
        # Home Assistant's HLS worker cannot read this stream; it is never created.
        assert cam.camera_capabilities.frontend_stream_types == {StreamType.WEB_RTC}
        assert await cam.async_create_stream() is None
        # None of this started anything on the station.
        assert not station.effects and stream.task is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("token", "state", "enabled", "known"),
    [
        ("wrong", ConfigEntryState.LOADED, True, True),
        ("", ConfigEntryState.LOADED, True, True),
        (None, ConfigEntryState.UNLOAD_IN_PROGRESS, True, True),
        (None, ConfigEntryState.LOADED, False, True),
        (None, ConfigEntryState.LOADED, True, False),
    ],
)
def test_stream_refused_without_token_loaded_entry_or_option(
    monkeypatch, token, state, enabled, known
):
    async def run():
        station = Station()
        hass, entry, stream = home(monkeypatch, station)
        entry.state = state
        entry.options = {LIVE_VIEW: enabled}
        ident = "station" if known else "other"
        token_ = stream.token if token is None else token
        async with (
            served(hass) as client,
            client.get(
                f"/api/bticino_c3x2/door/{ident}.h264", params={"token": token_}
            ) as reply,
        ):
            assert reply.status == 404
        assert not station.effects and station.connections == 0

    asyncio.run(run())


@pytest.mark.parametrize(
    "identity",
    [
        # Another device answers on the configured address.
        "66:77:88:99:aa:bb",
        # The station's own agent, but without the live call adapter.
        IDENTITY,
    ],
)
def test_station_not_started_without_its_original_am_adapter(monkeypatch, identity):
    async def run():
        station = Station(identity)
        hass, _, stream = home(monkeypatch, station)
        path = stream.source().partition(":8123")[2]
        async with served(hass) as client, client.get(path) as reply:
            assert reply.status == 503
        await settled(stream)
        assert station.effects == []
        assert not stream.readers and stream.session is None

    asyncio.run(run())


def test_entrance_frames_name_only_an_outdoor_unit_address():
    from custom_components.bticino_c3x2.bus_frames import (
        ENTRANCE_CALLER,
        entrance_ring,
        unit_address_valid,
    )

    refused = ("", "0", "2", "11", "30", "2a", "20#", "#20", "20##2", "20 ", "../20")
    for where in (*refused, "2" * 16, None, 20, b"20"):
        assert not unit_address_valid(where)
    # The ring's fourth field is the station's own; the caller frame names the unit.
    for ring in ("*8*1#1#4#21*11##", "*8*1#1#4#22*12##", "*8*1#1#4#4021*11##"):
        assert entrance_ring(ring)
    for other in ("*8*1#5#4#20*11##", "*8*1#1#2#21*11##", "*8*1#1#4#*11##"):
        assert not entrance_ring(other)
    assert ENTRANCE_CALLER.fullmatch("*8*9#1#4*20#2##")[1] == "20#2"
    for other in ("*8*9#1#4*11##", "*8*9#5#4*20##", "*8*9#1#2*20##", "*8*9#1#4*##"):
        assert not ENTRANCE_CALLER.fullmatch(other)


def _tone_track(hertz):
    from fractions import Fraction

    import numpy
    from aiortc.mediastreams import AudioStreamTrack
    from av import AudioFrame

    class ToneTrack(AudioStreamTrack):
        """Send an identifiable tone continuously across frame boundaries."""

        async def recv(self):
            frame = await super().recv()
            t = (frame.pts + numpy.arange(frame.samples)) / frame.sample_rate
            wave = (8000 * numpy.sin(2 * numpy.pi * hertz * t)).astype(numpy.int16)
            loud = AudioFrame.from_ndarray(wave[None, :], format="s16", layout="mono")
            loud.sample_rate = frame.sample_rate
            loud.pts = frame.pts
            loud.time_base = Fraction(1, frame.sample_rate)
            return loud

    return ToneTrack()


async def _hear_tone(track, hertz):
    import numpy

    while True:
        frame = await track.recv()
        samples = frame.to_ndarray().reshape(-1)[:: len(frame.layout.channels)]
        if numpy.max(numpy.abs(samples)) > 1000:
            spectrum = numpy.abs(numpy.fft.rfft(samples * numpy.hanning(len(samples))))
            peak = spectrum.argmax() * frame.sample_rate / len(samples)
            if abs(peak - hertz) <= frame.sample_rate / len(samples):
                return


def test_agent_broker_keeps_native_call_ownership_and_caller_events():
    async def events():
        yield None, "ready", {"broker": True, "epoch": "a" * 32, "last": 0}
        yield (
            1,
            "call",
            {
                "generation": 1,
                "recipient": "ha",
                "call_id": "a" * 32 + "-1",
            },
        )
        yield 2, "call", {"generation": 1, "entrance": "20", "ready": True}

    async def exercise():
        broker = AgentBroker(SimpleNamespace(events=events))
        assert await broker.event() == ("ready", {})
        assert await broker.event() == (
            CALL,
            {
                "generation": 1,
                "recipient": "ha",
                "call_id": "a" * 32 + "-1",
            },
        )
        assert await broker.event() == (
            CALL,
            {"generation": 1, "entrance": "20", "ready": True},
        )

    asyncio.run(exercise())


def test_call_delivers_h264_and_distinct_tones_in_both_directions(monkeypatch):
    import re

    import av
    from aioice import ice
    from aiortc import RTCPeerConnection, RTCRtpSender, RTCSessionDescription
    from aiortc.mediastreams import VideoStreamTrack
    from aiortc.sdp import candidate_from_sdp

    from custom_components.bticino_c3x2 import door_rtc

    # Inspect the completed payloads before each peer's own SRTP encryption.
    packets = {}
    encode = RTCRtpSender._next_encoded_frame

    async def observe(sender, codec, track):
        result = await encode(sender, codec, track)
        if result is not None and codec.mimeType.lower() == "audio/opus":
            packets.setdefault(track, []).extend(result.payloads)
        return result

    monkeypatch.setattr(RTCRtpSender, "_next_encoded_frame", observe)
    # All three peers gather only loopback, including the browser return channel.
    monkeypatch.setattr(ice, "get_host_addresses", lambda **kwargs: ["127.0.0.1"])

    async def exercise():
        station = RTCPeerConnection(door_rtc.RTCConfiguration(iceServers=[]))
        video = station.addTransceiver(VideoStreamTrack(), direction="sendonly")
        video.setCodecPreferences(
            [
                c
                for c in RTCRtpSender.getCapabilities("video").codecs
                if c.mimeType == "video/H264"
                and c.parameters.get("profile-level-id") == "42e01f"
            ]
        )
        entrance = _tone_track(750)
        station.addTransceiver(entrance, direction="sendrecv")
        await station.setLocalDescription(await station.createOffer())
        sdp = station.localDescription.sdp
        kind = re.search(r"m=video \d+ UDP/TLS/RTP/SAVPF (\d+)", sdp).group(1)
        # The offer of this test carries the picture on payload type 96.
        sdp = re.sub(rf"(?m)^(m=video [^\r\n]+ ){kind}(?=\r?$)", r"\g<1>96", sdp)
        sdp = re.sub(rf"(?m)^(a=(?:rtpmap|rtcp-fb|fmtp):){kind}\b", r"\g<1>96", sdp)
        address = re.search(r"c=IN IP4 (\S+)", sdp).group(1)
        pictures = []
        first_audio = []
        peer = door_rtc.Receiver(address, address, pictures.append, first_audio.append)
        other = door_rtc.Receiver(address, address, pictures.append)
        try:
            for bad in (
                sdp.replace("a=sendonly", "a=sendrecv", 1),
                sdp.replace("c=IN IP4 " + address, "c=IN IP4 203.0.113.9"),
                sdp.replace("m=video", "m=application", 1),
                sdp.replace("H264/90000", "VP8/90000"),
                "v=0\r\n",
            ):
                with pytest.raises(ValueError):
                    await other.accept(bad)
            answer, (candidate,) = await peer.accept(sdp)
            assert answer["type"] == "answer"
            lines = answer["sdp"].splitlines()
            directions = ("a=recvonly", "a=inactive", "a=sendrecv", "a=sendonly")
            assert [line for line in lines if line in directions] == [
                "a=recvonly",
                "a=sendrecv",
            ]
            assert not any(line.startswith("a=candidate:") for line in lines)
            await station.setRemoteDescription(
                RTCSessionDescription(answer["sdp"], "answer")
            )
            ours = candidate_from_sdp(candidate.removeprefix("candidate:"))
            ours.sdpMid = station.getTransceivers()[0].mid
            ours.sdpMLineIndex = 0
            await station.addIceCandidate(ours)
            async with asyncio.timeout(15):
                while not pictures:
                    await asyncio.sleep(0.05)
            decoder = av.CodecContext.create("h264", "r")
            decoded = [
                frame
                for picture in pictures
                for frame in decoder.decode(av.Packet(picture))
            ]
            decoded.extend(decoder.decode(None))
            assert decoded and (decoded[0].width, decoded[0].height) == (640, 480)

            # A browser joins: it hears the entrance, and the station hears it.
            from custom_components.bticino_c3x2.talk import Legs

            heard_by_station = station.getTransceivers()[1].receiver.track
            # Until somebody answers, nothing is sent: sound would accept the call.
            sender = peer.pc.getTransceivers()[1].sender
            assert sender.track is None
            legs = Legs()
            browser = RTCPeerConnection(door_rtc.RTCConfiguration(iceServers=[]))
            microphone = _tone_track(1250)
            browser.addTrack(microphone)
            from_entrance = []

            @browser.on("track")
            def _(track):
                from_entrance.append(track)

            await browser.setLocalDescription(await browser.createOffer())
            with pytest.raises(ValueError):
                await legs.open(door_rtc, peer, "v=0\r\n")
            assert not legs.items and not peer.taps and sender.track is None
            ident, reply = await legs.open(door_rtc, peer, browser.localDescription.sdp)
            assert sender.track is None
            legs.microphone(ident, True)
            await browser.setRemoteDescription(RTCSessionDescription(reply, "answer"))
            async with asyncio.timeout(15):
                await asyncio.gather(
                    _hear_tone(from_entrance[0], 750),
                    _hear_tone(heard_by_station, 1250),
                )
            assert first_audio == [peer] and len(peer.taps) == 1
            assert sender.track is peer.bridge
            tap = legs.items[ident].tap
            assert len(set(packets[entrance]) & set(packets[tap])) >= 2
            assert len(set(packets[microphone]) & set(packets[peer.bridge])) >= 2
            await legs.close(ident)
            assert not legs.items and not peer.taps
            await browser.close()
        finally:
            await peer.close()
            await other.close()
            await station.close()

    asyncio.run(exercise())


def test_reconnect_after_a_call_starts_no_view_of_its_own(monkeypatch):
    async def exercise():
        hass = SimpleNamespace()
        entry = SimpleNamespace(async_create_background_task=AsyncMock())
        stream = door_stream.DoorStream(hass, entry)
        changes = []
        stream.listeners.add(lambda: changes.append(stream.kind))
        stream._set("call")
        stream._set(None)
        assert changes == ["call", None]
        # The player of the ended call comes back: it gets no picture, no session.
        # That is no session error.
        unit = SimpleNamespace(id="20", where="20")
        monkeypatch.setattr(door_stream, "view_unit", lambda *_: unit)
        failure = Mock()
        stream.diagnostic_feed = SimpleNamespace(
            ready=True, sessions=SimpleNamespace(failure=failure)
        )
        assert [p async for p in stream.watch()] == []
        assert stream.task is None and not stream.readers
        failure.assert_not_called()
        stream.diagnostic_feed = None
        entry.async_create_background_task.assert_not_called()
        # A view that merely ended imposes no rest.
        stream.rest_until = 0.0
        stream._set("view")
        stream._set(None)
        assert stream.rest_until == 0.0

    asyncio.run(exercise())


def test_microphone_owner_releases_queued_speech_before_handoff():
    from custom_components.bticino_c3x2.talk import Legs

    async def exercise():
        receiver = SimpleNamespace(bridge=SimpleNamespace(clear=Mock()), speak=Mock())
        legs = Legs()
        for ident in ("first", "second"):
            legs.items[ident] = SimpleNamespace(
                receiver=receiver, speaking=False, on_close=None, close=AsyncMock()
            )
        legs.microphone("first", True)
        with pytest.raises(ValueError):
            legs.microphone("second", True)
        legs.microphone("second", False)
        receiver.bridge.clear.assert_not_called()
        legs.microphone("first", False)
        receiver.bridge.clear.assert_called_once()
        legs.microphone("second", True)
        await legs.close("second")
        assert receiver.bridge.clear.call_count == 2
        with pytest.raises(ValueError):
            legs.microphone("second", True)
        legs.microphone("first", True)
        await legs.close()

    asyncio.run(exercise())


def test_audio_control_is_bound_to_the_opening_websocket(monkeypatch):
    from custom_components.bticino_c3x2 import talk

    async def exercise():
        own, other = Mock(), Mock()
        own.subscriptions = {}
        stream = SimpleNamespace(
            entry=SimpleNamespace(unique_id="station", entry_id="test"),
            legs=talk.Legs(),
        )
        leg = SimpleNamespace(receiver=Mock(), close=AsyncMock(), speaking=False)
        stream.legs.items["secret"] = leg
        stream.talk = AsyncMock(return_value=("secret", "answer"))
        monkeypatch.setattr(talk, "_stream", lambda *args: stream)
        registry = Mock()
        registry.async_get.return_value = SimpleNamespace(
            config_entry_id="test", disabled_by=None
        )
        monkeypatch.setattr(talk.er, "async_get", lambda hass: registry)
        hass = SimpleNamespace(
            async_create_task=lambda coro, **kwargs: asyncio.create_task(coro)
        )
        msg = {"id": 8, "entry_id": "test", "sdp": "offer"}
        relays = (object(),)
        monkeypatch.setattr(talk, "relay_servers", lambda hass: relays)
        stream.end_call = AsyncMock()
        ending = {"id": 7, "entry_id": "test", "offer_id": "displayed-call"}
        other.user.permissions.check_entity.return_value = False
        await talk.end_call.__wrapped__(hass, other, ending)
        stream.end_call.assert_not_awaited()
        other.send_error.assert_called_once()
        other.send_error.reset_mock()
        await talk.end_call.__wrapped__(hass, own, ending)
        registry.async_get_entity_id.assert_called_with(
            "camera", talk.DOMAIN, talk.live_camera_unique_id(stream.entry)
        )
        stream.end_call.assert_awaited_once_with("displayed-call")
        await talk.open_talk.__wrapped__(hass, own, msg)
        # The sound gets the live view's relays, so it connects from outside.
        stream.talk.assert_awaited_once_with("offer", None, relays)
        control = {"id": 9, "entry_id": "test", "leg": "secret", "enabled": True}
        await talk.microphone.__wrapped__(hass, other, control)
        other.send_error.assert_called_once()
        await talk.close_talk.__wrapped__(hass, other, control)
        assert not leg.speaking and "secret" in stream.legs.items
        await talk.microphone.__wrapped__(hass, own, control)
        assert leg.speaking
        for unsubscribe in list(own.subscriptions.values()):
            await unsubscribe()
        assert not stream.legs.items and not own.subscriptions
        leg.close.assert_awaited_once()

        # Closing the dashboard while the station is still considering pickup.
        pending = asyncio.Event()

        async def waiting(*args):
            pending.set()
            await asyncio.Future()

        stream.talk = waiting
        task = asyncio.create_task(talk.open_talk.__wrapped__(hass, own, msg))
        await pending.wait()
        for unsubscribe in list(own.subscriptions.values()):
            unsubscribe()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not own.subscriptions and not stream.legs.items

    asyncio.run(exercise())


def test_accepting_acts_only_through_the_running_call_session(monkeypatch):
    async def exercise():
        verified = AsyncMock()
        monkeypatch.setattr(door_stream, "verified", verified)
        stream = door_stream.DoorStream(SimpleNamespace(), SimpleNamespace())
        notified = []
        stream.listeners.add(lambda: notified.append((stream.kind, stream.answered)))
        for kind in (None, "view"):
            stream.kind = kind
            with pytest.raises(api.StationError, match="no_call"):
                await stream.accept_call()
        stream.kind = None
        stream._set("call")
        # Without its session the call has no owner to act through.
        with pytest.raises(api.StationError, match="no_call"):
            await stream.accept_call()
        verified.assert_not_awaited()
        stream.task, stream.peer = object(), object()
        stream.session = SimpleNamespace(
            active=True, accept=AsyncMock(), local_pickup=False
        )
        await stream.accept_call()
        stream.session.accept.assert_awaited_once()
        stream._answered()
        stream._answered()
        assert notified == [("call", False), ("call", True)]
        # A session that ended meanwhile is reported, not acted on again.
        stream.answered = False
        stream.session.active = False
        with pytest.raises(api.StationError, match="no_call"):
            await stream.accept_call()
        verified.assert_not_awaited()

    asyncio.run(exercise())


def test_only_the_displayed_locally_owned_call_can_end_once():
    async def exercise():
        stream = DoorStream(None, None)
        stream._set("call")
        old = stream.offer_id
        stream._set(None)
        stream._set("call")
        stream._answered()
        stream.task = asyncio.create_task(asyncio.sleep(3600))
        stream.peer = object()
        stream.session = SimpleNamespace(active=True, local_pickup=False)
        with pytest.raises(api.StationError, match="no_call"):
            await stream.end_call(stream.offer_id)
        stream.session.local_pickup = True
        with pytest.raises(api.StationError, match="no_call"):
            await stream.end_call(old)
        task, current = stream.task, stream.offer_id
        await stream.end_call(current)
        assert task.cancelled() and stream.task is None and stream.kind is None
        with pytest.raises(api.StationError, match="no_call"):
            await stream.end_call(current)

    asyncio.run(exercise())


def test_a_ringing_home_call_is_hung_up_by_its_caller_only():
    async def exercise():
        stream = DoorStream(None, None)
        caller, other = object(), object()
        stream.home_caller = caller
        stream._set("home_call")
        # Still ringing: no leg yet, the call waits for the station's answer.
        stream.task = task = asyncio.create_task(asyncio.sleep(3600))
        await stream.hang_up_home_call(other)
        await stream.hang_up_home_call(None)
        assert not task.done() and stream.kind == "home_call"
        await stream.hang_up_home_call(caller)
        assert task.cancelled() and stream.task is None and stream.kind is None
        # A view is not a home call: the same caller cannot end it.
        stream._set("view")
        stream.task = view = asyncio.create_task(asyncio.sleep(3600))
        await stream.hang_up_home_call(caller)
        assert not view.done() and stream.kind == "view"
        view.cancel()
        await asyncio.gather(view, return_exceptions=True)

    asyncio.run(exercise())


def test_hanging_up_while_it_rings_answers_the_open_call_at_once(monkeypatch):
    async def exercise():
        entry = SimpleNamespace(
            state=ConfigEntryState.LOADED,
            options={},
            runtime_data=idle_runtime(
                last_update_success=True, data=SimpleNamespace(firmware="1.2.1")
            ),
            async_create_background_task=lambda hass, coro, name, **kw: (
                asyncio.create_task(coro)
            ),
        )
        stream = DoorStream(None, entry)
        stream.native_home_available = True
        monkeypatch.setattr(door_stream, "live_view_enabled", lambda options: True)

        async def ringing(connected):
            await asyncio.Future()  # the station never answers

        stream._native_home_run = ringing
        caller = object()
        opening = asyncio.create_task(stream.home_call("offer", caller=caller))
        await until(lambda: stream.kind == "home_call")
        await stream.hang_up_home_call(caller)
        async with asyncio.timeout(1):
            with pytest.raises(api.StationError, match="no_call"):
                await opening
        assert stream.task is None and stream.kind is None

    asyncio.run(exercise())


def test_home_end_needs_control_of_the_station(monkeypatch):
    from custom_components.bticino_c3x2 import talk

    async def exercise():
        own, other = Mock(), Mock()
        stream = SimpleNamespace(
            entry=SimpleNamespace(unique_id="station", entry_id="test"),
            hang_up_home_call=AsyncMock(),
        )
        monkeypatch.setattr(talk, "_stream", lambda *args: stream)
        registry = Mock()
        registry.async_get.return_value = SimpleNamespace(
            config_entry_id="test", disabled_by=None
        )
        monkeypatch.setattr(talk.er, "async_get", lambda hass: registry)
        msg = {"id": 3, "entry_id": "test"}
        other.user.permissions.check_entity.return_value = False
        await talk.home_end.__wrapped__(None, other, msg)
        stream.hang_up_home_call.assert_not_awaited()
        other.send_error.assert_called_once()
        await talk.home_end.__wrapped__(None, own, msg)
        stream.hang_up_home_call.assert_awaited_once_with(own)
        own.send_result.assert_called_once_with(3, {})
        monkeypatch.setattr(talk, "_stream", lambda *args: None)
        await talk.home_end.__wrapped__(None, own, msg)
        own.send_error.assert_called_once()

    asyncio.run(exercise())


def test_new_call_rejects_previous_call_id_before_pickup():
    async def exercise():
        stream = DoorStream(None, None)
        stream._set("call")
        first = stream.offer_id
        stream._set("call")
        assert first and stream.offer_id == first
        stream._set(None)
        stream._set("call")
        assert stream.offer_id and stream.offer_id != first
        stream.session = AsyncMock()
        stream.peer = SimpleNamespace(answered=True)
        for stale in (first, None):
            with pytest.raises(api.StationError, match="no_call"):
                await stream.talk("sdp", stale)
        stream.session.accept.assert_not_awaited()

    asyncio.run(exercise())


def test_manual_pickup_rejects_stale_browser_and_replay_gap():
    async def exercise():
        stream = DoorStream(None, None)
        stream._set("call")
        old = stream.offer_id
        stream._set(None)
        stream._set("call")
        assert old != stream.offer_id
        with pytest.raises(api.StationError, match="no_call"):
            await stream.talk("sdp", old)
        with pytest.raises(api.StationError, match="no_call"):
            await stream.talk("sdp")
        assert not [picture async for picture in stream.watch()]

        async def replay(last):
            assert last == 10
            yield None, "ready", {"broker": True, "last": 51}
            yield 20, "monitor", {}

        broker = AgentBroker(SimpleNamespace(events=replay), 10)
        await broker.event()
        with pytest.raises(api.StationError, match="no_call"):
            await broker.event()

    asyncio.run(exercise())


def test_ring_replay_rejects_an_identical_cursor_on_another_broker_connection():
    async def events(after):
        assert after == 10
        yield None, "ready", {"broker": True, "epoch": "a" * 32, "last": 11}
        yield 11, "monitor", {"method": "webrtc.onSdp"}

    async def exercise():
        broker = AgentBroker(SimpleNamespace(events=events), 10, "b" * 32)
        with pytest.raises(api.StationError, match="no_call"):
            await broker.event()
        await broker.close()
        broker = AgentBroker(SimpleNamespace(events=events), 10, "a" * 32)
        assert await broker.event() == ("ready", {})
        assert await broker.event() == ("MONITOR", {"method": "webrtc.onSdp"})
        await broker.close()

    asyncio.run(exercise())


def test_running_picture_leaves_a_still(monkeypatch):
    from custom_components.bticino_c3x2 import door_stream

    decoded = []

    def jpeg(pictures, **kwargs):
        assert kwargs["quality"] == 90
        decoded.append(pictures)
        return (
            b"\xff\xd8" + pictures[0] + b"\xff\xd9" if pictures[0] != b"bad" else None
        )

    monkeypatch.setattr(door_stream, "live_jpeg", jpeg)
    monkeypatch.setattr(
        picture_buffer, "starts_picture_group", lambda data: data != b"p"
    )

    async def exercise():
        stream = door_stream.DoorStream(SimpleNamespace(), SimpleNamespace(options={}))
        stream.kind = "view"
        assert await stream.still_image() is None
        stream._picture(b"key1")
        stream._picture(b"p")
        stream._picture(b"key2")
        # Key pictures are only kept: nothing is decoded until asked for.
        assert decoded == [] and stream.still_at > 0
        assert await stream.still_image() == b"\xff\xd8key2\xff\xd9"
        # The same key picture is decoded once, however often it is asked for.
        assert await stream.still_image() == b"\xff\xd8key2\xff\xd9"
        assert decoded == [(b"key2",)]
        stream._picture(b"key3")
        assert await stream.still_image() == b"\xff\xd8key3\xff\xd9"
        # A key picture that cannot be decoded gives no still.
        stream._picture(b"bad")
        assert await stream.still_image() is None
        assert len(decoded) == 3

    asyncio.run(exercise())


def test_an_ended_session_lets_go_of_its_decoder(monkeypatch):
    from custom_components.bticino_c3x2 import door_stream

    async def exercise():
        stream = door_stream.DoorStream(SimpleNamespace(), SimpleNamespace(options={}))
        stream._set = lambda kind: None
        before = stream.live_still
        before.jpeg = b"held"

        async def session(*args):
            stream.buffer.group = [b"key"]

        stream._session = session
        stream.task = asyncio.current_task()
        await stream._run()
        assert stream.live_still is not before and stream.live_still.jpeg is None
        assert stream.buffer.group is None and stream.task is None

    asyncio.run(exercise())


def test_view_prepares_route_during_capability_check(monkeypatch):
    async def exercise():
        station = Station()
        hass, _, stream = home(monkeypatch, station)
        routed = asyncio.Event()
        started = asyncio.Event()

        async def route_job(func, *args):
            if func is door_stream.route:
                await started.wait()
                routed.set()
            return await asyncio.to_thread(func, *args)

        async def capabilities():
            started.set()
            await routed.wait()
            return {"api": 1, "features": []}

        station.capabilities = capabilities
        hass.async_add_executor_job = route_job
        stream._native_session = AsyncMock()
        async with asyncio.timeout(3):
            with pytest.raises(api.StationError, match="local_rtc_unavailable"):
                await stream._session(where="20")
        stream._native_session.assert_not_awaited()

    asyncio.run(exercise())


def test_station_sees_only_its_observed_ha_route(monkeypatch):
    from custom_components.bticino_c3x2 import door_rtc

    async def exercise():
        local, other, public = "127.0.0.1", "127.0.0.2", "192.0.2.35"
        monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **_: [other, local])
        peer = door_rtc.Receiver(local, "192.0.2.80", lambda data: None)
        try:
            offer, candidates = await peer.offer()
            assert peer.advertise(offer, candidates, local) == (offer, candidates)
            mapped, route = peer.advertise(offer, candidates, public)
            assert mapped["sdp"].count(f"c=IN IP4 {public}\r\n") == 2
            assert "a=candidate:" not in mapped["sdp"]
            assert route == [candidates[0].replace(local, public)]
            assert peer.local_ip == local
            assert door_rtc.host_candidate(candidates[0], local)
            for invalid in ([], candidates * 2, [candidates[0].replace(local, other)]):
                with pytest.raises(ValueError):
                    peer.advertise(offer, invalid, public)
        finally:
            await peer.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "listed", [[], ["127.0.0.2"], ["127.0.0.1"] * 2, ["127.0.0.2", "127.0.0.1"]]
)
def test_station_binds_only_the_selected_route_without_changing_browser(
    monkeypatch, listed
):
    async def exercise():
        from custom_components.bticino_c3x2 import door_rtc

        monkeypatch.setattr("aioice.ice.get_host_addresses", lambda **_: listed)
        local = "127.0.0.1"
        receiver = door_rtc.Receiver(local, "127.0.0.2", lambda data: None)
        browser = door_rtc.new_peer()
        browser.addTransceiver("video")
        try:
            (offer, candidates), _ = await asyncio.gather(
                receiver.offer(),
                browser.setLocalDescription(await browser.createOffer()),
            )
            assert len(candidates) == 1
            assert door_rtc.host_candidate(candidates[0], local)
            assert offer["sdp"].count(f"c=IN IP4 {local}") == 2
            for trx in receiver.pc.getTransceivers():
                gatherer = trx.receiver.transport.transport.iceGatherer
                assert [item.ip for item in gatherer.getLocalCandidates()] == [local]
                assert "get_component_candidates" not in vars(gatherer._connection)
            assert browser.localDescription.sdp.count("a=candidate:") == len(listed)
        finally:
            await receiver.close()
            await browser.close()

    asyncio.run(exercise())


def test_refuse_ambiguous_station_transport():
    from custom_components.bticino_c3x2 import door_rtc

    pc = SimpleNamespace(
        localDescription=SimpleNamespace(
            sdp=(
                "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n"
                "a=candidate:a 1 udp 1 127.0.0.1 10001 typ host\r\n"
                "a=candidate:b 1 udp 1 127.0.0.1 10002 typ host\r\n"
            )
        )
    )
    with pytest.raises(api.StationError, match="ambiguous_udp_route"):
        door_rtc._local_description(pc, "127.0.0.1", "offer")


def test_a_cctv_view_is_not_accepted_for_sound():
    from unittest.mock import AsyncMock

    async def run(tvcc):
        stream = object.__new__(door_stream.DoorStream)
        stream.sound_lock = asyncio.Lock()
        stream.answered = False
        stream.kind = "view"
        stream.task = object()
        stream.peer = SimpleNamespace(answered=True)
        stream.session = SimpleNamespace(tvcc=tvcc, accept=AsyncMock())
        stream._answered = lambda: setattr(stream, "answered", True)
        await stream.open_sound()
        return stream.session.accept.await_count, stream.answered

    # An entrance view is accepted for its sound; a CCTV camera is not.
    assert asyncio.run(run(False)) == (1, True)
    assert asyncio.run(run(True)) == (0, False)


def test_camera_requires_station_identity():
    from custom_components.bticino_c3x2.door_session import live_camera_unique_id

    with pytest.raises(api.StationError, match="wrong_station"):
        live_camera_unique_id(SimpleNamespace(unique_id=None))


@pytest.mark.parametrize(
    ("kind", "data", "error", "reason"),
    [
        (None, {}, RuntimeError, "subscription closed"),
        (
            "ready",
            {"broker": True, "epoch": "bad", "last": 10},
            api.StationError,
            "no_call",
        ),
        ("ready", {"broker": True, "last": 9}, api.StationError, "no_call"),
        ("link", {"broker": False}, RuntimeError, "not connected"),
        ("call", {"generation": 0}, api.StationError, "invalid_response"),
        (
            "call",
            {"generation": 1, "call_id": "bad"},
            api.StationError,
            "invalid_response",
        ),
    ],
)
def test_subscription_refuses_unusable_events(kind, data, error, reason):
    async def events(after):
        if kind:
            yield after + 1, kind, data

    async def exercise():
        broker = AgentBroker(SimpleNamespace(events=events), 10)
        try:
            with pytest.raises(error, match=reason):
                await broker.event()
        finally:
            await broker.close()

    asyncio.run(exercise())
