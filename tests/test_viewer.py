"""A browser's single session: entrance picture and sound, microphone on demand."""

import asyncio
import json
import shutil
import wave
from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from av import AudioFrame, CodecContext, VideoFrame
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.http import KEY_HASS_USER
from homeassistant.exceptions import HomeAssistantError
from test_door_stream import Station, home
from translated import refused
from webrtc_models import RTCIceCandidateInit

from custom_components.bticino_c3x2 import camera, door_rtc, viewer
from custom_components.bticino_c3x2.api import StationError
from custom_components.bticino_c3x2.frontend import CARD, DIRECTORY


def tone(hertz, n, rate=48000, samples=960):
    wave_ = 9000 * np.sin(2 * np.pi * hertz * np.arange(n, n + samples) / rate)
    frame = AudioFrame.from_ndarray(
        wave_.astype("<i2").reshape(1, -1), format="s16", layout="mono"
    )
    frame.sample_rate = rate
    return frame


def pitch(frame):
    pcm = frame.to_ndarray().reshape(-1)[:: len(frame.layout.channels)]
    if np.max(np.abs(pcm)) < 100:
        return None
    spectrum = np.abs(np.fft.rfft(pcm * np.hanning(len(pcm))))
    return spectrum.argmax() * frame.sample_rate / len(pcm)


class Entrance:
    """A running station session: H.264 at 15 fps and, once accepted, a 500 Hz tone."""

    def __init__(self, stream, kind="view", refuse=False):
        self.stream = stream
        self.kind = kind
        self.refuse = refuse
        self.accepted = 0
        self.ended = asyncio.Event()
        self.active = self.local_pickup = True
        # A started session, not a ring's held offer: its readers end it.
        self.call_id = None
        stream._run = self.run

    async def accept(self, keep=False):
        self.accepted += 1
        if self.refuse:
            raise StationError("accept_unconfirmed")

    async def run(self, *_, **__):
        stream, task = self.stream, asyncio.current_task()
        peer = door_rtc.Receiver("127.0.0.1", "127.0.0.1", stream._picture)
        peer.answered = True
        stream.peer, stream.session, stream.rtc = peer, self, door_rtc
        stream._set(self.kind)
        encoder = CodecContext.create("libx264", "w")
        encoder.width, encoder.height, encoder.pix_fmt = 320, 240, "yuv420p"
        encoder.time_base, encoder.framerate = Fraction(1, 15), 15
        encoder.profile = "Baseline"
        encoder.options = {"tune": "zerolatency", "g": "15"}
        try:
            for n in range(100000):
                if n % 3 == 0:
                    image = np.full((240, 320, 3), n % 255, np.uint8)
                    picture = VideoFrame.from_ndarray(image)
                    picture.pts = n // 3
                    for packet in encoder.encode(picture.reformat(format="yuv420p")):
                        stream._picture(bytes(packet))
                if stream.answered:
                    for tap in tuple(peer.taps):
                        if tap.frames.full():
                            tap.frames.get_nowait()
                        tap.frames.put_nowait(tone(500, n * 960))
                await asyncio.sleep(0.02)
        finally:
            await peer.close()
            stream.peer = stream.session = None
            if stream.task is task:
                stream.task = None
            stream._set(None)
            self.ended.set()


def scene(monkeypatch, *, may=lambda policy: True, **options):
    hass, entry, stream = home(monkeypatch, Station())
    entrance = Entrance(stream, **options)
    cam = camera.DoorCamera(entry)
    cam.hass = hass
    cam.entity_id = "camera.entrance"
    hass.config.components = set()
    user = SimpleNamespace(
        is_admin=False,
        permissions=SimpleNamespace(check_entity=lambda entity, policy: may(policy)),
    )
    websocket_api.current_connection.set(SimpleNamespace(user=user))
    return cam, stream, entrance


async def watch(cam, ident, microphone=None):
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    audio = pc.addTransceiver(
        "audio", direction="sendrecv" if microphone else "recvonly"
    )
    if microphone:
        audio.sender.replaceTrack(microphone)
    video = pc.addTransceiver("video", direction="recvonly")
    await pc.setLocalDescription(await pc.createOffer())
    sent = []
    await cam.async_handle_async_webrtc_offer(
        pc.localDescription.sdp, ident, sent.append
    )
    await pc.setRemoteDescription(RTCSessionDescription(sent[0].answer, "answer"))
    return pc, audio, video


async def hear(track, hertz):
    while pitch(await track.recv()) != hertz:
        pass


class Microphone(door_rtc.Bridge):
    """Somebody speaking a 750 Hz tone."""

    async def recv(self):
        n = self._pts
        self.push(tone(750, n))
        return await super().recv()


async def spoken(stream):
    while True:
        frame = await asyncio.wait_for(stream.peer.bridge.frames.get(), 5)
        if pitch(frame) == 750:
            return


@pytest.mark.parametrize("adaptive", [False, True])
def test_view_brings_picture_and_sound_and_one_microphone_at_a_time(
    monkeypatch, adaptive
):
    async def run():
        cam, stream, entrance = scene(monkeypatch)
        stream.entry.options["mic_adaptive_buffer"] = adaptive
        first = await watch(cam, "a", Microphone())
        second = await watch(cam, "b", Microphone())
        async with asyncio.timeout(15):
            for _, audio, video in (first, second):
                assert (await video.receiver.track.recv()).width == 320
                await hear(audio.receiver.track, 500)
            await spoken(stream)
        # Both joined one session on the station, whose sound was opened once.
        assert entrance.accepted == 1
        assert stream.speaker in cam._sessions.values()
        cam.close_webrtc_session("a")
        await asyncio.sleep(0.3)
        assert not entrance.ended.is_set()
        cam.close_webrtc_session("b")
        await asyncio.wait_for(entrance.ended.wait(), 8)
        assert not stream.readers and stream.task is None
        await first[0].close()
        await second[0].close()

    asyncio.run(run())


def test_refused_sound_keeps_the_picture(monkeypatch):
    async def run():
        cam, stream, entrance = scene(monkeypatch, refuse=True)
        pc, _, video = await watch(cam, "a")
        async with asyncio.timeout(15):
            while entrance.accepted == 0:
                await asyncio.sleep(0.02)
            for _ in range(20):
                await video.receiver.track.recv()
        assert not stream.answered and not entrance.ended.is_set()
        await cam.async_will_remove_from_hass()
        await asyncio.wait_for(entrance.ended.wait(), 8)
        await pc.close()

    asyncio.run(run())


def test_watching_a_ring_neither_answers_it_nor_talks_to_it(monkeypatch):
    async def run():
        cam, stream, entrance = scene(monkeypatch, kind="call")
        entrance.local_pickup = False
        pc, _, video = await watch(cam, "a", Microphone())
        async with asyncio.timeout(15):
            for _ in range(25):
                await video.receiver.track.recv()
        assert entrance.accepted == 0 and stream.peer.bridge.frames.empty()
        # The picture's connection carries no sound of the call.
        assert not stream.peer.taps
        # Answered elsewhere: still not this browser's conversation.
        stream._answered()
        await asyncio.sleep(0.3)
        assert stream.peer.bridge.frames.empty() and not stream.peer.taps
        cam.close_webrtc_session("a")
        await asyncio.wait_for(entrance.ended.wait(), 8)
        await pc.close()

    asyncio.run(run())


def test_permissions_decide_who_watches_and_who_talks(monkeypatch):
    async def run():
        cam, stream, entrance = scene(monkeypatch, may=lambda p: p == POLICY_READ)
        pc, audio, video = await watch(cam, "a", Microphone())
        async with asyncio.timeout(15):
            await video.receiver.track.recv()
            await hear(audio.receiver.track, 500)
        assert audio.currentDirection == "recvonly"
        assert stream.peer.bridge.frames.empty()
        cam.close_webrtc_session("a")
        await asyncio.wait_for(entrance.ended.wait(), 8)
        await pc.close()

        # Without read permission a valid offer is refused before the station
        # is asked for anything.
        cam, stream, entrance = scene(monkeypatch, may=lambda p: False)
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        pc.addTransceiver("video", direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
        with refused("entrance_not_shown"):
            await cam.async_handle_async_webrtc_offer(
                pc.localDescription.sdp, "b", None
            )
        await pc.close()
        assert stream.task is None and not cam._sessions

    asyncio.run(run())


def test_camera_images_need_read_permission_or_the_token(monkeypatch):
    class Request(dict):
        def __init__(self, user=None, token=None):
            super().__init__({KEY_HASS_USER: user} if user else {})
            self.query = {"token": token} if token else {}

    async def run():
        for may, shown in (
            (lambda policy: policy == POLICY_READ, True),
            (lambda p: False, False),
        ):
            cam, _, _ = scene(monkeypatch, may=may)
            cam.hass.states = SimpleNamespace(get=lambda entity_id: object())
            assert cam._active() is shown
        # Without a login only the camera's own token opens it.
        websocket_api.current_connection.set(None)
        cam.async_update_token()
        token = cam.access_tokens[-1]
        assert not cam._active(Request(token="other"))
        assert cam._active(Request(token=token))
        reader = SimpleNamespace(
            is_admin=False,
            permissions=SimpleNamespace(check_entity=lambda entity, policy: False),
        )
        assert not cam._active(Request(user=reader, token=token))

    asyncio.run(run())


def test_bad_offer_and_early_leave_release_the_station(monkeypatch):
    async def run():
        cam, stream, entrance = scene(monkeypatch)
        with pytest.raises(HomeAssistantError):
            await cam.async_handle_async_webrtc_offer("v=0\r\n", "a", None)
        await asyncio.wait_for(entrance.ended.wait(), 8)
        assert not cam._sessions and not stream.readers

        # The browser leaves before the station has shown a picture.
        stream._picture = lambda data: None
        entrance.ended.clear()
        opening = asyncio.create_task(
            cam.async_handle_async_webrtc_offer("offer", "b", None)
        )
        await asyncio.sleep(0.2)
        cam.close_webrtc_session("b")
        with pytest.raises(HomeAssistantError):
            await asyncio.wait_for(opening, 8)
        await asyncio.wait_for(entrance.ended.wait(), 8)

    asyncio.run(run())


def test_browser_connects_while_the_station_starts(monkeypatch):
    async def run():
        cam, stream, entrance = scene(monkeypatch)
        started = asyncio.Event()
        run_session = entrance.run

        async def slow(*a, **k):
            await started.wait()
            await run_session(*a, **k)

        stream._run = slow
        # A .local address this network cannot resolve arrives before the offer.
        await cam.async_on_webrtc_candidate("a", None)
        async with asyncio.timeout(3):
            pc, audio, video = await watch(cam, "a")
        await cam.async_on_webrtc_candidate(
            "a",
            RTCIceCandidateInit(
                "candidate:1 1 udp 2113937151 "
                "0b0b0b0b-0b0b-4b0b-8b0b-0b0b0b0b0b0b.local 50000 typ host",
                sdp_mid="0",
                sdp_m_line_index=0,
            ),
        )
        assert stream.peer is None and not entrance.ended.is_set()
        started.set()
        async with asyncio.timeout(15):
            assert (await video.receiver.track.recv()).width == 320
            await hear(audio.receiver.track, 500)
        cam.close_webrtc_session("a")
        await asyncio.wait_for(entrance.ended.wait(), 8)
        await pc.close()

    asyncio.run(run())


def test_a_browser_that_never_connects_does_not_hold_the_view(monkeypatch):
    async def run():
        monkeypatch.setattr(viewer, "CONNECT_SECONDS", 1)
        cam, stream, entrance = scene(monkeypatch)
        # The browser trickles its candidates, and none of them ever arrives.
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        pc.addTransceiver("audio", direction="recvonly")
        pc.addTransceiver("video", direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
        offer = "".join(
            line + "\r\n"
            for line in pc.localDescription.sdp.splitlines()
            if not line.startswith(("a=candidate", "a=end-of-candidates"))
        )
        sent = []
        await cam.async_handle_async_webrtc_offer(offer, "a", sent.append)
        assert sent[0].answer and stream.readers
        # Its view ends although the browser never closes its session.
        await asyncio.wait_for(entrance.ended.wait(), 8)
        assert not stream.readers and stream.task is None
        await pc.close()

    asyncio.run(run())


def test_station_without_picture_is_reported_after_the_answer(monkeypatch):
    async def run():
        cam, stream, _ = scene(monkeypatch)
        # Right after a call the station starts no view of its own.
        stream.rest_until = asyncio.get_running_loop().time() + 60
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        pc.addTransceiver("audio", direction="recvonly")
        pc.addTransceiver("video", direction="recvonly")
        await pc.setLocalDescription(await pc.createOffer())
        sent = []
        await cam.async_handle_async_webrtc_offer(
            pc.localDescription.sdp, "a", sent.append
        )
        async with asyncio.timeout(8):
            while len(sent) < 2:
                await asyncio.sleep(0.02)
        assert sent[0].answer and sent[1].code == "webrtc_offer_failed"
        assert not cam._sessions and stream.task is None and not stream.readers
        await pc.close()

    asyncio.run(run())


def test_offer_keeps_only_codecs_the_station_sends():
    sdp = (
        "v=0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=rtpmap:111 opus/48000/2\r\n"
        "m=video 9 UDP/TLS/RTP/SAVPF 96 97 102 103 104\r\n"
        "a=rtpmap:96 VP8/90000\r\na=rtpmap:97 rtx/90000\r\na=fmtp:97 apt=96\r\n"
        "a=rtpmap:102 H264/90000\r\na=rtcp-fb:102 nack\r\n"
        "a=fmtp:102 packetization-mode=1;profile-level-id=42e01f\r\n"
        "a=rtpmap:103 rtx/90000\r\na=fmtp:103 apt=102\r\n"
        "a=rtpmap:104 H264/90000\r\na=fmtp:104 packetization-mode=0\r\na=mid:1\r\n"
    )
    kept = door_rtc.h264_only(sdp)
    assert "m=video 9 UDP/TLS/RTP/SAVPF 102 103\r\n" in kept
    assert "VP8" not in kept and ":104 " not in kept and "apt=96" not in kept
    assert "opus" in kept and "a=mid:1" in kept and "a=rtcp-fb:102" in kept
    with pytest.raises(ValueError):
        door_rtc.h264_only(sdp.replace("H264", "VP9"))


def test_browser_candidates_without_use_are_ignored():
    line = "candidate:1 1 {} 1 192.0.2.1 5000 typ host"
    assert door_rtc.browser_candidate(RTCIceCandidateInit("")) is None
    assert door_rtc.browser_candidate(RTCIceCandidateInit("candidate:junk")) is None
    tcp = line.format("tcp") + " tcptype active"
    assert door_rtc.browser_candidate(RTCIceCandidateInit(tcp)) is None
    item = door_rtc.browser_candidate(RTCIceCandidateInit(line.format("udp")))
    assert item.port == 5000 and item.sdpMLineIndex == 0


def test_chrome_card_shows_hears_and_talks_in_one_session(monkeypatch, tmp_path):
    browser = shutil.which("google-chrome") or shutil.which("chromium")
    if not browser:
        pytest.skip("Chromium required for the card test")
    microphone = tmp_path / "microphone.wav"
    with wave.open(str(microphone), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", ""))
        speech = 10000 * np.sin(2 * np.pi * 750 * np.arange(96000) / 48000)
        wav.writeframes(speech.astype("<i2").tobytes())

    async def exercise():
        cam, stream, entrance = scene(monkeypatch)
        connection = websocket_api.current_connection.get()
        reports = asyncio.Queue()
        offers = []

        async def page(request):
            return web.Response(
                content_type="text/html",
                text="""<body><script type="module">
                import './card.js';
                const post = async (path, body) => {
                    const r = await fetch(path, {method: 'POST', body: JSON.stringify(body)});
                    if (!r.ok) throw Error(r.status);
                    return r.json();
                };
                const camera = {state: 'idle', attributes: {session: null}};
                const hass = {
                    language: 'en',
                    devices: {
                        s1: {id: 's1', identifiers: [['bticino_c3x2', 's1']], primary_config_entry: 'lab'},
                        u1: {id: 'u1', identifiers: [['bticino_c3x2', 'u1']], via_device_id: 's1'},
                    },
                    entities: {'camera.entrance': {entity_id: 'camera.entrance', platform: 'bticino_c3x2', device_id: 'u1', translation_key: 'doorbell_camera'}},
                    states: {'camera.entrance': camera},
                    callWS: (m) => m.type.endsWith('client_config') ? Promise.resolve({configuration: {}}) : post('/ws', m),
                    connection: {subscribeMessage: async (cb, m) => {
                        cb({type: 'session', session_id: 'card'});
                        post('/ws', m).then(cb);
                        return () => post('/ws', {type: 'stop'});
                    }},
                };
                const card = document.createElement('c3x2-doorbell-card');
                card.setConfig({});
                document.body.append(card);
                card.hass = hass;
                card.shadowRoot.querySelector('.row-action').click();
                const until = async (test) => { while (!test()) await new Promise(r => setTimeout(r, 50)); };
                camera.attributes = {session: 'view'};
                card.hass = hass;
                const video = card.shadowRoot.querySelector('video');
                await until(() => video.videoWidth === 320 && video.currentTime > 0.3);
                const ctx = new AudioContext();
                const analyser = ctx.createAnalyser();
                ctx.createMediaStreamSource(video.srcObject).connect(analyser);
                const bins = new Uint8Array(analyser.frequencyBinCount);
                const peak = () => { analyser.getByteFrequencyData(bins);
                    const top = Math.max(...bins);
                    return top > 100 && Math.abs(bins.indexOf(top) * ctx.sampleRate / analyser.fftSize - 500) < 40; };
                await until(peak);
                const mic = card.shadowRoot.querySelector('.mic-action');
                // The frame takes the picture's own format.
                const box = card.shadowRoot.querySelector('.media').getBoundingClientRect();
                const shape = Math.round(100 * box.width / box.height);
                await post('/report', {heard: true, muted: video.muted, mic: !mic.hidden,
                    asked: card._stream.asked, shape});
                mic.click();
                await until(() => card._stream.mic);
                await post('/report', {talking: true});
                await new Promise(r => setTimeout(r, 1500));
                camera.attributes = {session: null};
                card.hass = hass;
                await post('/report', {closed: !card.shadowRoot.querySelector('video')});
                </script>""",
            )

        async def ws(request):
            websocket_api.current_connection.set(connection)
            msg = json.loads(await request.text())
            if msg["type"] == "camera/webrtc/offer":
                offers.append(msg["offer"])
                sent = []
                await cam.async_handle_async_webrtc_offer(
                    msg["offer"], "card", sent.append
                )
                return web.json_response(sent[0].as_dict())
            if msg["type"] == "camera/webrtc/candidate":
                await cam.async_on_webrtc_candidate(
                    msg["session_id"], RTCIceCandidateInit.from_dict(msg["candidate"])
                )
            elif msg["type"] == "stop":
                cam.close_webrtc_session("card")
            return web.json_response({})

        async def report(request):
            reports.put_nowait(json.loads(await request.text()))
            return web.json_response({})

        async def module(request):
            return web.FileResponse(DIRECTORY / CARD)

        app = web.Application()
        app.router.add_get("/", page)
        app.router.add_get("/card.js", module)
        app.router.add_post("/ws", ws)
        app.router.add_post("/report", report)
        async with TestServer(app) as server:
            proc = await asyncio.create_subprocess_exec(
                browser,
                "--headless=new",
                "--disable-background-networking",
                "--disable-sync",
                "--no-first-run",
                "--disable-component-update",
                "--autoplay-policy=no-user-gesture-required",
                f"--user-data-dir={tmp_path / 'profile'}",
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={microphone}",
                str(server.make_url("/")),
                stderr=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(30):
                    heard = await reports.get()
                    assert heard == {
                        "heard": True,
                        "muted": False,
                        "mic": True,
                        "asked": False,
                        "shape": 133,
                    }
                    # Nothing is sent to the entrance before the button.
                    assert stream.peer.bridge.frames.empty()
                    assert await reports.get() == {"talking": True}
                    await spoken(stream)
                    assert await reports.get() == {"closed": True}
                    await entrance.ended.wait()
                # Picture, sound and microphone needed this one session.
                assert len(offers) == 1 and entrance.accepted == 1
            finally:
                if proc.returncode is None:
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 4)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                await cam.async_will_remove_from_hass()

    asyncio.run(exercise())


def test_rejected_second_offer_keeps_first_camera_running(monkeypatch):
    async def run():
        cam, stream, entrance = scene(monkeypatch)
        pc, _, video = await watch(cam, "watching")
        try:
            async with asyncio.timeout(10):
                track = video.receiver.track
                first = await track.recv()
                session = stream.task
                with pytest.raises(HomeAssistantError):
                    await cam.async_handle_async_webrtc_offer(
                        "v=0\r\n", "joining", None
                    )
                assert stream.task is session and len(stream.readers) == 1
                assert not entrance.ended.is_set()
                assert (await track.recv()).pts > first.pts
        finally:
            viewer = cam._viewers["watching"]
            cam.close_webrtc_session("watching")
            await viewer.close()
            await pc.close()
        await asyncio.wait_for(entrance.ended.wait(), 8)

    asyncio.run(run())
