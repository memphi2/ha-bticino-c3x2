"""HA's HTTP/SSE contract with the call adapter, with real loopback audio and video.

The station below models the authenticated AM adapter and the two
SDP roles. Synthetic media tests do not execute AM, AV or physical SCS.
"""

import asyncio
import json
from contextlib import aclosing, asynccontextmanager
from dataclasses import asdict, replace
from io import BytesIO
from types import SimpleNamespace

import agent_tls
import aiohttp
import numpy as np
import pytest
from aiohttp import web
from aiortc import RTCRtpSender, RTCSessionDescription, VideoStreamTrack
from aiortc.mediastreams import MediaStreamError
from aiortc.sdp import candidate_from_sdp
from media_helpers import Tone, audible, decoded_picture, until
from PIL import Image
from test_door_stream import IDENTITY, home, settled
from test_native_session import EPOCH, LocalAgent

from custom_components.bticino_c3x2 import door_rtc, door_stream, native_session
from custom_components.bticino_c3x2.agent_client import (
    ORIGINAL_AM,
    ORIGINAL_AM_HOME_CALL,
    AgentClient,
)
from custom_components.bticino_c3x2.api import StationError
from custom_components.bticino_c3x2.camera import DoorCamera
from custom_components.bticino_c3x2.door_session import HA_ENTRANCE_CALLS, LIVE_VIEW
from custom_components.bticino_c3x2.native_session import NativeSession


class MediaAgent(LocalAgent):
    def __init__(self):
        super().__init__()
        self.offers = []
        self.station_offers = []
        self.peers = []
        self.sources = []
        self.pumps = []
        self.paths = []
        self.observed_addresses = {}
        self.heard = asyncio.Queue()
        self.stream = None
        self.auto_accept = True
        self.home_call = False
        self.home_microphone = None
        self.open_handler = self.original_open

    async def capabilities(self):
        caps = await super().capabilities()
        return {
            **caps,
            "features": [
                *caps["features"],
                ORIGINAL_AM_HOME_CALL,
                "camera_picture_v1",
                "picture_luma_v1",
            ],
        }

    def station_peer(self):
        peer = door_rtc.new_peer()
        self.peers.append(peer)

        @peer.on("track")
        def on_track(track):
            async def drain():
                try:
                    while True:
                        self.heard.put_nowait(await track.recv())
                except MediaStreamError:
                    pass

            if track.kind == "audio":
                self.pumps.append(asyncio.create_task(drain()))

        return peer

    async def original_open(self, owner):
        if owner.role != "answerer":
            return
        peer = self.station_peer()
        for kind, source, direction in (
            ("audio", Tone(440), "sendrecv"),
            ("video", VideoStreamTrack(), "sendonly"),
        ):
            self.sources.append(source)
            transceiver = peer.addTransceiver(source, direction=direction)
            transceiver.setCodecPreferences(
                [
                    codec
                    for codec in RTCRtpSender.getCapabilities(kind).codecs
                    if codec.mimeType.lower()
                    == f"{kind}/{'opus' if kind == 'audio' else 'h264'}"
                    and (
                        kind == "audio"
                        or codec.parameters.get("profile-level-id") == "42e01f"
                    )
                ]
            )
        offer = await peer.createOffer()
        sdp = door_rtc._renumber(offer.sdp, "audio", 111)
        sdp = door_rtc._renumber(sdp, "video", 96)
        await peer.setLocalDescription(RTCSessionDescription(sdp, "offer"))
        sdp = await self.publish_description(owner, peer, "offer", wait_early=False)
        self.station_offers.append(sdp)

    async def local_offer(self, owner, sdp):
        self.requests.append(("offer", owner, sdp))
        self.offers.append(sdp)
        peer = self.station_peer()
        await peer.setRemoteDescription(RTCSessionDescription(sdp, "offer"))
        for transceiver in peer.getTransceivers():
            if transceiver.kind == "audio":
                if self.home_call:
                    self.home_microphone = transceiver.sender
                    transceiver.direction = "sendrecv"
                    continue
                source = Tone(440)
                transceiver.direction = "sendrecv"
            else:
                if self.home_call:
                    transceiver.direction = "inactive"
                    continue
                source = VideoStreamTrack()
                transceiver.direction = "sendonly"
            self.sources.append(source)
            transceiver.sender.replaceTrack(source)
        await peer.setLocalDescription(await peer.createAnswer())
        await self.publish_description(owner, peer, "answer", wait_early=True)

    async def publish_description(self, owner, peer, event, *, wait_early):
        lines = peer.localDescription.sdp.splitlines()
        self.rtc(
            "ice",
            owner=owner,
            candidate=next(
                line[2:] for line in lines if line.startswith("a=candidate:")
            ),
            mline=0,
        )
        if wait_early:
            await until(lambda: bool(self.stream.peer and self.stream.peer.early))
        sdp = (
            "\r\n".join(
                line
                for line in lines
                if not line.startswith(("a=candidate:", "a=end-of-candidates"))
            )
            + "\r\n"
        )
        self.rtc(event, owner=owner, sdp=sdp)
        return sdp

    async def local_answer(self, owner, sdp):
        await super().local_answer(owner, sdp)
        await self.peers[-1].setRemoteDescription(RTCSessionDescription(sdp, "answer"))

    async def local_ice(self, owner, candidate, mline=0):
        await super().local_ice(owner, candidate, mline)
        parsed = candidate_from_sdp(candidate.removeprefix("candidate:"))
        parsed.sdpMLineIndex = mline
        await self.peers[-1].addIceCandidate(parsed)
        if self.home_call:
            self.rtc("ready", owner=owner)

    async def close_local_session(self, owner):
        await super().close_local_session(owner)
        if self.peers:
            await self.peers[-1].close()

    async def close(self):
        for source in self.sources:
            source.stop()
        for peer in self.peers:
            await peer.close()
        for pump in self.pumps:
            pump.cancel()
        await asyncio.gather(*self.pumps, return_exceptions=True)

    async def route(self, request):
        assert request.headers["Authorization"] == "Bearer local-owner-token"
        assert "X-Maintenance-Token" not in request.headers
        path = request.path.removeprefix("/api/v1")
        self.paths.append(path)
        if path == "/events":
            return await self.event_stream(request)
        if path == "/state":
            return web.json_response(await self.state())
        if path == "/status":
            return web.Response(text=await self.status())
        if path == "/capabilities":
            return web.json_response(await self.capabilities())
        if path == "/video/idle":
            return web.json_response({"ok": True})
        data = await request.json()
        try:
            if path == "/local-sessions" or path.endswith("/local-session"):
                call_id = path.split("/")[2] if path.startswith("/calls/") else None
                self.home_call = data.get("mode") == "home"
                assert data["entrance"] != "0" or self.home_call
                assert data["backend"] == ORIGINAL_AM
                if call_id is None:
                    assert data["mode"] in ("view", "home")
                if self.home_call:
                    assert data["module_id"] == IDENTITY
                owner = await self.open_local_session(
                    data.get("module_id"),
                    entrance=data["entrance"],
                    call_id=call_id,
                )
                self.owner = replace(
                    owner,
                    ha_address=self.observed_addresses.get(owner.role, request.remote),
                )
                return web.json_response({**asdict(self.owner), "backend": ORIGINAL_AM})
            assert path.startswith(f"/local-sessions/{self.owner.owner_id}/")
            assert {
                key: data[key] for key in ("epoch", "generation")
            } == self.owner.scope()
            operation = path.rsplit("/", 1)[1]
            if operation == "luma":
                return web.json_response({"ok": True, "luma": 367910})
            if operation == "picture":
                self.picture_owner = self.owner
                assert data["control"] == "contrast" and data["value"] == 70
                return web.json_response(
                    {"ok": True, "brightness": 50, "contrast": 70, "saturation": 40}
                )
            if operation == "offer":
                await self.local_offer(self.owner, data["sdp"])
            elif operation == "answer":
                await self.local_answer(self.owner, data["sdp"])
            elif operation == "ice":
                await self.local_ice(self.owner, data["candidate"], data["mline"])
            elif operation == "accept":
                await self.accept_local_session(self.owner)
            else:
                assert operation == "close"
                await self.close_local_session(self.owner)
            return web.json_response({"ok": True})
        except StationError as err:
            return web.json_response({"error": str(err)}, status=409)

    async def event_stream(self, request):
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        after = int(request.headers["Last-Event-ID"])
        pending = None
        events = self.events(after)
        try:
            while True:
                pending = asyncio.create_task(anext(events))
                while not pending.done():
                    await asyncio.wait((pending,), timeout=0.05)
                    if not pending.done():
                        await response.write(b": alive\n\n")
                number, kind, data = pending.result()
                prefix = f"id: {number}\n" if number is not None else ""
                await response.write(
                    f"{prefix}event: {kind}\ndata: {json.dumps(data)}\n\n".encode()
                )
        except (ConnectionError, StopAsyncIteration):
            pass
        finally:
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            await events.aclose()
        return response


@asynccontextmanager
async def local_home(monkeypatch, options=None):
    station = MediaAgent()
    app = web.Application()
    app.router.add_route("*", "/api/v1/{tail:.*}", station.route)
    async with agent_tls.tls_server(app) as server, aiohttp.ClientSession() as http:
        client = AgentClient(
            http,
            "127.0.0.1",
            "local-owner-token",
            tls=agent_tls.tls_context(agent_tls.KEY),
            port=server.port,
        )
        hass, entry, stream = home(monkeypatch, client)
        station.stream = stream
        entry.options.update(options or {})
        try:
            yield hass, entry, stream, station
        finally:
            await stream.close()
            await station.close()


@pytest.mark.parametrize("listed", [[], ["127.0.0.1"] * 2, ["127.0.0.1"]])
def test_home_call_uses_authenticated_agent_and_carries_browser_audio(
    monkeypatch, listed
):
    original = door_rtc.Receiver.offer

    async def offer(receiver):
        # Only HA's station peer sees this interface list during offer creation.
        with monkeypatch.context() as patch:
            patch.setattr("aioice.ice.get_host_addresses", lambda **_: listed)
            return await original(receiver)

    monkeypatch.setattr(door_rtc.Receiver, "offer", offer)

    async def exercise():
        browser = door_rtc.new_peer()
        microphone = Tone(880)
        try:
            async with local_home(
                monkeypatch, {"mic_gain_db": 12, "mic_highpass": True}
            ) as (_, _, stream, station):
                stream.native_home_available = True
                browser.addTrack(microphone)
                await browser.setLocalDescription(await browser.createOffer())
                leg, answer, task = await stream.home_call(browser.localDescription.sdp)
                await browser.setRemoteDescription(
                    RTCSessionDescription(answer, "answer")
                )
                assert not stream.answered and stream.kind == "home_call"
                assert stream.peer.bridge.settings is None
                stream.legs.microphone(leg, True)
                await audible(station.heard)
                source = Tone(440)
                station.sources.append(source)
                station.home_microphone.replaceTrack(source)
                await until(lambda: stream.answered)
                await stream.end_home_call(task)
                assert stream.task is None and not stream.legs.items
                assert not station.effects
                assert [call[0] for call in station.requests] == [
                    "open",
                    "offer",
                    "ice",
                    "close",
                ]
        finally:
            microphone.stop()
            await browser.close()

    asyncio.run(exercise())


@pytest.mark.parametrize("ended_by", ["reader", "station"])
def test_call_view_has_real_media_and_fresh_owner_on_reopen(monkeypatch, ended_by):
    async def exercise():
        async with local_home(monkeypatch) as (
            _,
            entry,
            stream,
            station,
        ):
            first = None
            for attempt in range(2):
                async with aclosing(stream.watch()) as reader:
                    frame = await decoded_picture(reader)
                    assert (frame.width, frame.height) == (640, 480)
                    assert isinstance(stream.session, NativeSession)
                    owner = stream.session.owner
                    assert owner != first
                    station.rtc("ready")
                    await until(lambda: bool(stream.picture_session))
                    if attempt == 0:
                        assert stream.picture_profile == "shared"
                        entry.options.update(
                            picture_mode="auto", picture_controls_night={"contrast": 70}
                        )
                        assert not hasattr(station, "picture_owner")
                    else:
                        assert station.picture_owner == owner
                        assert stream.picture_profile == "night"
                        assert stream.picture_luma == 36.791
                    if first is not None:
                        pictures = stream.pictures
                        station.rtc("ended", owner=first)
                        await until(
                            lambda previous=pictures: stream.pictures > previous + 2
                        )
                        assert stream.session.owner == owner
                    assert (
                        station.requests[0][1]
                        == entry.runtime_data.data.outdoor_units[0].module_id
                    )
                    assert [
                        line
                        for line in station.offers[-1].splitlines()
                        if line.startswith("m=")
                    ] == [
                        "m=audio 9 UDP/TLS/RTP/SAVPF 111",
                        "m=video 9 UDP/TLS/RTP/SAVPF 100",
                    ]
                    assert stream.peer.answered and not stream.peer.early
                    assert not station.effects
                    if ended_by == "station":
                        station.rtc("ended")
                        async with asyncio.timeout(3):
                            async for _ in reader:
                                pass
                    first = owner
                await settled(stream)
                assert stream.picture_session is None
                await until(lambda: not station.subscribers)
                assert (
                    not stream.readers
                    and stream.session is None
                    and stream.peer is None
                )
                assert not stream.legs.items
                assert station.peers[attempt].connectionState == "closed"
            assert [r[0] for r in station.requests].count("close") == 2
            assert not any(
                "webrtc" in path or "/bus/" in path for path in station.paths
            )

    asyncio.run(exercise())


@pytest.mark.parametrize("processed", [False, True])
def test_call_browser_audio_requires_same_owner_acceptance(monkeypatch, processed):
    async def exercise():
        browser = door_rtc.new_peer()
        source = Tone(880)
        heard = asyncio.Queue()
        pumps = []

        @browser.on("track")
        def on_track(track):
            async def drain():
                try:
                    while True:
                        heard.put_nowait(await track.recv())
                except MediaStreamError:
                    pass

            pumps.append(asyncio.create_task(drain()))

        try:
            options = (
                {
                    "mic_gain_db": -6,
                    "mic_highpass": True,
                    "mic_adaptive_buffer": True,
                    "door_noise_mode": "spectral",
                    "door_voice_mode": "dynamic",
                    "door_loss_mode": "plc",
                    "door_hum_filter": "adaptive",
                    "door_level_mode": "compressor",
                }
                if processed
                else {}
            )
            async with local_home(monkeypatch, options) as (_, _, stream, station):
                async with aclosing(stream.watch()) as reader:
                    assert await decoded_picture(reader)
                    owner = stream.session.owner
                    browser.addTrack(source)
                    await browser.setLocalDescription(await browser.createOffer())
                    leg, answer = await stream.talk(browser.localDescription.sdp)
                    await browser.setRemoteDescription(
                        RTCSessionDescription(answer, "answer")
                    )
                    assert await audible(heard)
                    async with asyncio.timeout(5):
                        for _ in range(4):
                            sample = await station.heard.get()
                            assert (
                                np.max(np.abs(sample.to_ndarray().astype(np.int32)))
                                < 10
                            )
                    stream.legs.microphone(leg, True)
                    assert await audible(station.heard)
                    # Five frames in a row at the expected level. The first
                    # frames after the microphone opens rise towards it, and a
                    # frame delivered late on a loaded machine drops below it.
                    expected = 2100 if processed else 4200

                    def settled(levels):
                        return len(levels) >= 5 and all(
                            expected * 0.8 < level < expected * 1.2
                            for level in levels[-5:]
                        )

                    levels = []
                    async with asyncio.timeout(5):
                        while len(levels) < 100 and not settled(levels):
                            frame = await station.heard.get()
                            levels.append(np.std(frame.to_ndarray()))
                    assert settled(levels), [round(float(level)) for level in levels]
                    assert await audible(heard)
                    assert stream.session.owner == owner
                    assert stream.answered and not stream.owns_call
                    assert [r[0] for r in station.requests].count("accept") == 1
                    assert not station.effects
                assert not stream.legs.items and stream.task is None
        finally:
            source.stop()
            await browser.close()
            for pump in pumps:
                pump.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)

    asyncio.run(exercise())


@pytest.mark.parametrize("pickup", ["card", "action"])
def test_native_ring_shows_its_picture_before_pickup_and_hangup_is_owned(
    monkeypatch, pickup
):
    async def exercise():
        async with local_home(monkeypatch) as (_, _, stream, station):
            sequence = station.record("frame", {"frame": "*8*1#1#4#21*11##"})
            call_id = f"{EPOCH}-{sequence}"
            station.record("call", {"generation": 15, "call_id": call_id})
            await stream.ring(sequence, EPOCH)
            assert stream.kind == "waiting"
            await until(lambda: bool(station.subscribers))
            assert not station.requests
            station.record("frame", {"frame": "*8*9#1#4*20##"})
            station.record("call", {"generation": 15, "ready": True, "entrance": "20"})
            await until(lambda: stream.kind == "call")
            # The station's offer is answered for the picture; nobody has
            # accepted the call.
            assert station.requests[0][3] == call_id
            assert stream.session.owner.role == "answerer"
            assert station.station_offers and not station.offers
            assert [r[0] for r in station.requests].count("answer") == 1
            assert "accept" not in [r[0] for r in station.requests]
            assert not stream.answered and not stream.owns_call
            async with aclosing(stream.watch()) as reader:
                # The picture runs while it rings.
                assert await decoded_picture(reader)
                station.rtc("ready")
                await until(lambda: bool(stream.picture_session))
                assert (
                    await stream.session.client.camera_picture(
                        stream.session.owner, control="contrast", value=70
                    )
                )["contrast"] == 70
                assert not any(r[0] == "accept" for r in station.requests)
            assert stream.kind == "call" and not stream.answered
            if pickup == "card":
                # The card's pickup with a real browser offer.
                browser = door_rtc.new_peer()
                browser.addTransceiver("audio", direction="sendrecv")
                try:
                    await browser.setLocalDescription(await browser.createOffer())
                    await stream.talk(browser.localDescription.sdp, stream.offer_id)
                finally:
                    await browser.close()
            else:
                # The answer_call action accepts through the stream.
                await stream.accept_call()
            assert stream.kind == "call"
            assert stream.owns_call and stream.answered
            assert [r[0] for r in station.requests].count("answer") == 1
            offer_id = stream.offer_id
            async with aclosing(stream.watch()) as reader:
                assert await decoded_picture(reader)
            assert stream.task is not None and stream.owns_call
            await stream.end_call(offer_id)
            assert stream.task is None and not stream.owns_call
            assert not stream.legs.items and not station.effects
            assert [r[0] for r in station.requests].count("accept") == 1
            assert [r[0] for r in station.requests].count("close") == 1

    asyncio.run(exercise())


def test_a_picked_up_call_goes_on_without_its_picture(monkeypatch):
    picture = door_stream.DoorStream._picture

    def arrives(stream, data):
        if not stalled.is_set():
            picture(stream, data)

    monkeypatch.setattr(door_stream.DoorStream, "_picture", arrives)
    stalled = asyncio.Event()

    async def exercise():
        async with local_home(monkeypatch) as (_, _, stream, station):
            sequence = station.record("frame", {"frame": "*8*1#1#4#21*11##"})
            station.record("call", {"generation": 15, "call_id": f"{EPOCH}-{sequence}"})
            await stream.ring(sequence, EPOCH)
            await until(lambda: bool(station.subscribers))
            station.record("frame", {"frame": "*8*9#1#4*20##"})
            station.record("call", {"generation": 15, "ready": True, "entrance": "20"})
            await until(lambda: stream.kind == "call")
            browser = door_rtc.new_peer()
            browser.addTransceiver("audio", direction="sendrecv")
            await browser.setLocalDescription(await browser.createOffer())
            try:
                await stream.talk(browser.localDescription.sdp, stream.offer_id)
                assert stream.answered
                await until(lambda: stream.pictures > 0)
                monkeypatch.setattr(door_stream, "STALL_SECONDS", 0.2)
                # No picture for longer than a view is allowed: the visitor
                # stays on the line.
                stalled.set()
                await asyncio.sleep(2.5)
                assert stream.owns_call and stream.task is not None
                assert [r[0] for r in station.requests].count("close") == 0
                await stream.end_call(stream.offer_id)
            finally:
                await browser.close()

    asyncio.run(exercise())


def test_ring_without_its_call_identity_is_not_taken(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (_, _, stream, station):
            for sequence, epoch in ((None, EPOCH), (1, None), (1, "")):
                await stream.ring(sequence, epoch)
                assert stream.task is None and stream.kind is None
            assert not station.requests and not station.paths

    asyncio.run(exercise())


def test_native_snapshot_only_reads_an_already_running_stream(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (
            hass,
            entry,
            stream,
            station,
        ):
            hass.states = SimpleNamespace(get=lambda _: object())
            camera = DoorCamera(entry)
            camera.hass = hass
            assert await camera.async_camera_image() is None
            assert not station.paths
            assert stream.task is None
            async with aclosing(stream.watch()) as reader:
                await asyncio.wait_for(anext(reader), 15)
                # The card learns which unit the view shows.
                assert camera.extra_state_attributes["view_unit"] == "20"
                image = await camera.async_camera_image(width=80, height=80)
                assert image is not None
                with Image.open(BytesIO(image)) as picture:
                    assert picture.width <= 80 and picture.height <= 80
            assert stream.task is None
            assert "view_unit" not in camera.extra_state_attributes
            # Idle again, the camera shows the last still without a new start.
            paths = list(station.paths)
            still = await camera.async_camera_image()
            assert still == await stream.still_image()
            assert still.startswith(b"\xff\xd8")
            assert station.paths == paths and stream.task is None
            assert not station.effects

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["session_busy", "local_rtc_unavailable"])
def test_managed_open_failure_never_falls_back_to_stock_handlers(monkeypatch, failure):
    monkeypatch.setattr(native_session, "BUSY_SECONDS", 0.7)

    async def exercise():
        async with local_home(monkeypatch) as (
            _,
            _,
            stream,
            station,
        ):
            station.open_error = failure
            async with aclosing(stream.watch()) as reader:
                assert [picture async for picture in reader] == []
            assert not station.effects and not station.offers
            # A busy station is asked again until the wait is over.
            opens = [r[0] for r in station.requests]
            assert set(opens) == {"open"}
            assert (len(opens) > 1) == (failure == "session_busy")
            assert not any(
                "webrtc" in path or "/bus/" in path for path in station.paths
            )
            assert stream.task is None and stream.peer is None

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["station_busy", "native_session_busy"])
def test_a_view_reopened_at_once_waits_for_the_last_one_to_end(monkeypatch, failure):
    async def exercise():
        async with local_home(monkeypatch) as (_, _, stream, station):
            station.open_error = failure

            async def settled():
                await asyncio.sleep(1)
                station.open_error = None

            settling = asyncio.create_task(settled())
            async with aclosing(stream.watch()) as reader:
                assert await decoded_picture(reader)
            await settling
            assert [r[0] for r in station.requests].count("open") > 1

    asyncio.run(exercise())


def test_a_ring_takes_over_from_a_view_still_waiting_for_the_station(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (_, _, stream, station):
            station.open_error = "station_busy"

            async def watch():
                async with aclosing(stream.watch()) as reader:
                    return [picture async for picture in reader]

            viewer = asyncio.create_task(watch())
            await until(lambda: bool(station.requests))
            assert stream.kind == "view"
            station.open_error = None
            sequence = station.record("frame", {"frame": "*8*1#1#4#21*11##"})
            station.record("call", {"generation": 15, "call_id": f"{EPOCH}-{sequence}"})
            await stream.ring(sequence, EPOCH)
            assert await asyncio.wait_for(viewer, 3) == []
            assert stream.kind == "waiting" and stream.task is not None
            station.record("frame", {"frame": "*8*9#1#4*20##"})
            station.record("call", {"generation": 15, "ready": True, "entrance": "20"})
            await until(lambda: stream.kind == "call")

    asyncio.run(exercise())


@pytest.mark.parametrize("translated", [False, True])
def test_a_ring_ends_a_running_view_and_is_taken(monkeypatch, translated):
    async def exercise():
        async with local_home(monkeypatch) as (_, _, stream, station):
            if translated:
                station.observed_addresses = {
                    "offerer": "127.0.0.2",
                    "answerer": "127.0.0.3",
                }

            async def watch():
                async with aclosing(stream.watch()) as reader:
                    assert await decoded_picture(reader)
                    return [picture async for picture in reader]

            viewer = asyncio.create_task(watch())
            await until(lambda: stream.pictures > 0)
            sequence = station.record("frame", {"frame": "*8*1#1#4#21*11##"})
            station.record("call", {"generation": 15, "call_id": f"{EPOCH}-{sequence}"})
            await stream.ring(sequence, EPOCH)
            await asyncio.wait_for(viewer, 3)
            assert stream.kind == "waiting" and stream.task is not None
            station.record("frame", {"frame": "*8*9#1#4*20##"})
            station.record("call", {"generation": 15, "ready": True, "entrance": "20"})
            await until(lambda: stream.kind == "call")
            assert stream.offer_id
            async with aclosing(stream.watch()) as reader:
                assert await decoded_picture(reader)
            for role, command in (("offerer", "offer"), ("answerer", "answer")):
                address = station.observed_addresses.get(role, "127.0.0.1")
                [sdp] = [r[2] for r in station.requests if r[0] == command]
                assert sdp.count(f"c=IN IP4 {address}\r\n") == 2
                [ice] = [
                    r[2]
                    for r in station.requests
                    if r[0] == "ice" and r[1].role == role
                ]
                assert door_rtc.host_candidate(ice, address)

    asyncio.run(exercise())


def test_unreachable_selection_returns_unavailable(monkeypatch):
    from unittest.mock import AsyncMock

    from test_native_session import LocalAgent

    async def exercise():
        station = LocalAgent()
        station.capabilities = AsyncMock(side_effect=StationError("cannot_connect"))
        _, _, stream = home(monkeypatch, station)
        async with aclosing(stream.watch()) as reader:
            assert [picture async for picture in reader] == []
        assert await stream.snapshot() is None
        assert not station.effects and not station.requests and stream.task is None

    asyncio.run(exercise())


def test_configured_native_without_hook_never_uses_the_global_peer(monkeypatch):
    from unittest.mock import AsyncMock

    async def exercise():
        async with local_home(monkeypatch) as (
            _,
            _,
            stream,
            station,
        ):
            station.capabilities = AsyncMock(
                return_value={
                    "api": 1,
                    "local_rtc_configured": True,
                    "local_rtc_backend": ORIGINAL_AM,
                    "features": [],
                }
            )
            station.open_error = "local_rtc_unavailable"
            async with aclosing(stream.watch()) as reader:
                assert [picture async for picture in reader] == []
            assert not station.requests
            assert not station.effects and not station.offers
            assert stream.task is None and stream.peer is None

    asyncio.run(exercise())


def test_native_capability_still_obeys_live_view_and_call_options(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch, {HA_ENTRANCE_CALLS: False}) as (
            _,
            entry,
            stream,
            station,
        ):
            await stream.ring(1, EPOCH)
            assert stream.task is None and not station.requests
            entry.options[LIVE_VIEW] = False
            async with aclosing(stream.watch()) as reader:
                assert [picture async for picture in reader] == []
            assert not station.requests and not station.effects

    asyncio.run(exercise())


def test_call_view_uses_verified_entrance_without_inventory_id(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (_, entry, stream, station):
            state = entry.runtime_data.data
            unit = replace(state.outdoor_units[0], module_id="")
            entry.runtime_data.data = replace(state, outdoor_units=(unit,))
            async with aclosing(stream.watch()) as reader:
                assert await decoded_picture(reader)
                assert stream.session.owner.role == "offerer"
                assert station.requests[0] == ("open", None, "20", None)
                assert not station.effects

    asyncio.run(exercise())


def with_units(entry, *wheres):
    """Give the station these outdoor units, each with its own module."""
    from dataclasses import replace

    from custom_components.bticino_c3x2.targets import Target

    entry.runtime_data.data = replace(
        entry.runtime_data.data,
        outdoor_units=tuple(
            Target("BNEU", f"module-{where}", f"Unit {where}", where)
            for where in wheres
        ),
    )


def opened(station):
    """The (module, entrance) of every session the station was asked to open."""
    return [call[1:3] for call in station.requests if call[0] == "open"]


def test_every_known_unit_is_viewed_by_its_own_address(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (_, entry, stream, station):
            with_units(entry, "20", "21", "20#2")
            # The station's stream is the default unit's, each unit's its own.
            for unit, where in ((None, "20"), ("21", "21"), ("20_2", "20#2")):
                async with aclosing(stream.watch(unit)) as reader:
                    assert await decoded_picture(reader)
                    assert stream.view_where == where and stream.kind == "view"
                    # The card is told which unit the view shows.
                    assert stream.view_unit == (unit or "20")
                    assert stream.session.entrance == where
                    shown = {u: stream.shows(u) for u in ("20", "21", "20_2")}
                    assert shown == {
                        "20": where == "20",
                        "21": where == "21",
                        "20_2": where == "20#2",
                    }
                await settled(stream)
                assert not stream.shows(unit or "20")
            assert opened(station) == [
                ("module-20", "20"),
                ("module-21", "21"),
                ("module-20#2", "20#2"),
            ]
            assert not station.effects

    asyncio.run(exercise())


def test_a_unit_nobody_named_or_without_a_camera_is_not_viewed(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (_, entry, stream, station):
            with_units(entry, "20", "21", "11")
            for refused in ("24", "20_2", "11", "", "../20", "20#2", "x" * 40):
                assert [p async for p in stream.watch(refused)] == []
            assert stream.task is None and not station.requests
            assert stream.source("21").endswith(f"?token={stream.token}&unit=21")

    asyncio.run(exercise())


def test_a_single_entrance_that_is_not_at_20_is_the_default_view(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (_, entry, stream, station):
            with_units(entry, "21")
            async with aclosing(stream.watch()) as reader:
                assert await decoded_picture(reader)
                assert stream.view_where == "21" and stream.shows("21")
            await settled(stream)
            assert opened(station) == [("module-21", "21")]
            # Without any outdoor unit there is nothing to view.
            with_units(entry)
            assert [p async for p in stream.watch()] == []
            assert opened(station) == [("module-21", "21")]

    asyncio.run(exercise())


def test_viewing_another_unit_ends_the_running_view_first(monkeypatch):
    async def exercise():
        async with local_home(monkeypatch) as (_, entry, stream, station):
            with_units(entry, "20", "21")
            async with aclosing(stream.watch()) as first:
                assert await decoded_picture(first)
                owner = stream.session.owner
                # The same unit joins the running view.
                async with aclosing(stream.watch("20")) as joined:
                    assert await decoded_picture(joined)
                    assert stream.session.owner == owner
                async with aclosing(stream.watch("21")) as second:
                    assert await decoded_picture(second)
                    assert stream.view_where == "21"
                    assert stream.session.owner != owner
                    # The first reader was told that its view is over.
                    async with asyncio.timeout(3):
                        assert [p async for p in first] == []
                    assert stream.task is not None and stream.shows("21")
            await settled(stream)
            assert [call[0] for call in station.requests].count("close") == 2
            assert opened(station) == [("module-20", "20"), ("module-21", "21")]

    asyncio.run(exercise())


@pytest.mark.parametrize("home_call", [False, True])
def test_udp_bind_failure_is_reported_without_posting_an_offer(monkeypatch, home_call):
    async def exercise():
        from custom_components.bticino_c3x2.session_diagnostics import (
            SessionDiagnostics,
        )

        async with local_home(monkeypatch) as (_, _, stream, station):
            stream.native_home_available = True
            state = SessionDiagnostics()
            stream.diagnostic_feed = SimpleNamespace(
                ready=True,
                sessions=state,
                stream_changed=lambda: state.stream_changed(stream),
            )
            loop = asyncio.get_running_loop()

            async def unavailable(*args, **kwargs):
                raise OSError("private network error")

            tasks = []
            create = stream.entry.async_create_background_task

            def capture(*args, **kwargs):
                task = create(*args, **kwargs)
                tasks.append(task)
                return task

            monkeypatch.setattr(stream.entry, "async_create_background_task", capture)
            monkeypatch.setattr(loop, "create_datagram_endpoint", unavailable)
            if home_call:
                with pytest.raises(StationError, match="no_call"):
                    await stream.home_call("unused")
            else:
                async with aclosing(stream.watch()) as reader:
                    assert await anext(reader, None) is None
            assert [r[0] for r in station.requests] == ["open", "close"]
            assert stream.task is stream.peer is None
            (task,) = tasks
            assert await asyncio.wait_for(task, 2) is None
            report = state.report()
            assert report["last_session_error"] == "udp_bind_failed"
            assert report["last_error_stage"] == "prepare_offer"
            assert "private" not in json.dumps(report)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("operation", "reason"),
    [("local_offer", "offer_rejected"), ("local_ice", "ice_rejected")],
)
def test_agent_rejection_identifies_the_exact_operation(monkeypatch, operation, reason):
    async def exercise():
        from custom_components.bticino_c3x2.session_diagnostics import (
            SessionDiagnostics,
        )

        async with local_home(monkeypatch) as (_, _, stream, station):
            state = SessionDiagnostics()
            stream.diagnostic_feed = SimpleNamespace(
                ready=True,
                sessions=state,
                stream_changed=lambda: state.stream_changed(stream),
            )

            async def refused(*args):
                raise StationError("invalid_request")

            monkeypatch.setattr(station, operation, refused)
            async with aclosing(stream.watch()) as reader:
                assert await anext(reader, None) is None
            assert state.error == reason
            assert state.error_stage == operation.replace("local_", "send_")
            assert station.requests[-1][0] == "close"

    asyncio.run(exercise())
