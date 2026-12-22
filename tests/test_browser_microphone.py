"""Exercise the shipped card's browser microphone against the HA audio bridge."""

import asyncio
import secrets
import shutil
import wave

import numpy as np
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.bticino_c3x2 import door_rtc, talk
from custom_components.bticino_c3x2.frontend import CARD, DIRECTORY


@pytest.mark.parametrize("processed", [False, True])
def test_chrome_microphone_reaches_station_peer(tmp_path, processed):
    browser = shutil.which("google-chrome") or shutil.which("chromium")
    if not browser:
        pytest.skip("Chromium required for the card microphone test")
    microphone = tmp_path / "microphone.wav"
    with wave.open(str(microphone), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", ""))
        tone = 10000 * np.sin(2 * np.pi * 750 * np.arange(96000) / 48000)
        wav.writeframes(tone.astype("<i2").tobytes())

    async def exercise():
        legs = talk.Legs()
        peer = door_rtc.Receiver(
            "127.0.0.1",
            "127.0.0.1",
            lambda _: None,
            options={
                "mic_highpass": processed,
                "mic_adaptive_buffer": processed,
                "mic_presence": processed,
                "mic_level_mode": "compressor" if processed else "browser",
                "mic_deesser": processed,
            },
        )
        station = door_rtc.new_peer()
        audio = station.addTransceiver("audio", direction="recvonly")
        await station.setLocalDescription(await station.createOffer())
        await peer.pc.setRemoteDescription(station.localDescription)
        peer.pc.getTransceivers()[0].direction = "sendonly"
        await peer.pc.setLocalDescription(await peer.pc.createAnswer())
        await station.setRemoteDescription(peer.pc.localDescription)
        enabled = asyncio.Event()
        path = "/" + secrets.token_urlsafe(24) + "/"

        async def page(request):
            return web.Response(
                content_type="text/html",
                text="""<script type="module">
                import './card.js';
                const card = document.createElement('c3x2-doorbell-card');
                card._config = {};
                const capture = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
                navigator.mediaDevices.getUserMedia = constraints => {
                    if (constraints.audio.autoGainControl !== AUTO_GAIN ||
                        !constraints.audio.echoCancellation || !constraints.audio.noiseSuppression)
                        throw Error("wrong microphone settings");
                    return capture(constraints);
                };
                card._found = {live:'camera.live',station: {primary_config_entry: 'lab'}};
                card._els = {audio: new Audio()};
                card._hass = {states:{'camera.live':{attributes:{browser_gain:AUTO_GAIN}}},callWS: async message => {
                    const response = await fetch('./signal', {method: 'POST',
                        headers: {'Content-Type': 'application/json'}, body: JSON.stringify(message)});
                    if (!response.ok) throw Error(response.status);
                    return response.json();
                }};
                await card._startTalk('test-ring');
                </script>""".replace("AUTO_GAIN", "false" if processed else "true"),
            )

        async def module(request):
            return web.FileResponse(DIRECTORY / CARD)

        async def signalling(request):
            msg = await request.json()
            if (
                msg["type"] == "bticino_c3x2/talk/open"
                and msg.get("offer_id") == "test-ring"
            ):
                ident, sdp = await legs.open(door_rtc, peer, msg["sdp"])
                return web.json_response({"id": ident, "sdp": sdp})
            if msg["type"] == "bticino_c3x2/talk/microphone" and msg["enabled"]:
                legs.microphone(msg["leg"], True)
                enabled.set()
                return web.json_response({})
            raise web.HTTPBadRequest()

        app = web.Application()
        app.router.add_get(path, page)
        app.router.add_get(path + "card.js", module)
        app.router.add_post(path + "signal", signalling)
        async with TestServer(app) as server:
            proc = await asyncio.create_subprocess_exec(
                browser,
                "--headless=new",
                "--disable-background-networking",
                "--disable-sync",
                "--no-first-run",
                "--disable-component-update",
                f"--user-data-dir={tmp_path / 'profile'}",
                "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream",
                f"--use-file-for-fake-audio-capture={microphone}",
                str(server.make_url(path)),
                stderr=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
            )
            try:
                async with asyncio.timeout(25):
                    await enabled.wait()
                    while True:
                        frame = await audio.receiver.track.recv()
                        pcm = frame.to_ndarray().reshape(-1)[
                            :: len(frame.layout.channels)
                        ]
                        spectrum = np.abs(np.fft.rfft(pcm * np.hanning(len(pcm))))
                        peak = spectrum.argmax() * frame.sample_rate / len(pcm)
                        if peak == 750 and np.max(np.abs(pcm)) > 100:
                            if processed:
                                assert peer.bridge.mic.graph is not None
                            break
            finally:
                if proc.returncode is None:
                    proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 4)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()
                await legs.close()
                await peer.close()
                await station.close()

    asyncio.run(exercise())
