"""Local audio measurements using synthetic PCM on the live audio paths."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest
from aiortc.mediastreams import MediaStreamError
from test_door_audio import pcm
from test_options import options_flow

from custom_components.bticino_c3x2 import audio_calibration as calibration
from custom_components.bticino_c3x2 import door_rtc
from custom_components.bticino_c3x2.door_sound import CONF_GAIN_DB, LEVEL_MODE, MIC_GAIN


def tone(amp):
    f = pcm()
    wave = amp * np.sin(np.arange(960) * np.pi / 48)
    f.planes[0].update(np.repeat(wave.astype(np.int16), 2).tobytes())
    return f


def test_reject_noise_silence_short_and_limit_gain():
    m = calibration.Meter()
    for _ in range(120):
        m.add(tone(0))
    assert m.result(12) is None
    for _ in range(200):
        m.add(tone(1000))
    assert m.result(12).gain == 18
    assert m.result(23).gain == 24
    assert m.result(-9, microphone=True).gain == -3
    m.add(tone(32767))
    assert m.result(12).gain == 9
    m = calibration.Meter()
    for _ in range(650):
        m.add(tone(1000))
    assert len(m.levels) == 600
    assert m.result(12) is None


def test_live_calibration_draft_both_directions(monkeypatch):
    async def run():
        clock = [0]
        monkeypatch.setattr(calibration, "monotonic", lambda: clock[0])
        opts = {CONF_GAIN_DB: 12, MIC_GAIN: 0}
        flow, entry, _ = options_flow(opts)
        start = {"start": True}
        assert (await flow.async_step_audio_calibration(start))["errors"][
            "base"
        ] == "calibration_view"
        peer = door_rtc.Receiver(
            "127.0.0.1", "127.0.0.1", lambda _: None, entrance_view=True, options=opts
        )
        stream = SimpleNamespace(peer=peer, kind="view", answered=True)
        entry.runtime_data = SimpleNamespace(door_stream=stream)
        try:
            assert (await flow.async_step_audio_calibration(start))[
                "step_id"
            ] == "audio_measure"
            assert (await flow.async_step_audio_calibration(start))["errors"][
                "base"
            ] == "calibration_busy"
            assert (await flow.async_step_audio_measure({}))["errors"][
                "base"
            ] == "calibration_wait"
            frames = [tone(0 if i < 50 else 1000) for i in range(150)]
            await peer._listen(
                SimpleNamespace(
                    recv=AsyncMock(side_effect=[*frames, MediaStreamError()])
                )
            )
            for _ in range(50):
                peer.bridge.push(tone(0))
            clock[0] = 4
            peer.bridge.push(tone(32767))
            clock[0] = 8
            flow._measurement.receive(tone(32767))
            for _ in range(100):
                peer.bridge.push(tone(18000))
            peer.bridge.push(tone(32767), announcement=True)
            assert len(flow._measurement.microphone.levels) == 150
            flow._measurement.finish()
            assert peer.bridge.measurement is None
            result = await flow.async_step_audio_measure({})
            assert result["data_schema"]({}) == {
                "apply_door_gain_db": False,
                "apply_mic_gain_db": False,
            }
            await flow.async_step_audio_result(
                {"apply_door_gain_db": True, "apply_mic_gain_db": True}
            )
            assert flow._area_options == {CONF_GAIN_DB: 18, MIC_GAIN: -6}
            assert entry.options == opts
            assert (await flow.async_step_audio_calibration(start))["errors"][
                "base"
            ] == "calibration_changed"
        finally:
            await peer.close()

    asyncio.run(run())


def test_timer_agc_and_disconnect(monkeypatch):
    async def run():
        opts = {LEVEL_MODE: "agc18"}
        flow, entry, _ = options_flow(opts)
        peer = door_rtc.Receiver(
            "127.0.0.1", "127.0.0.1", lambda _: None, entrance_view=True, options=opts
        )
        entry.runtime_data = SimpleNamespace(
            door_stream=SimpleNamespace(peer=peer, kind="view", answered=True)
        )
        monkeypatch.setattr(calibration, "SECONDS", 0.01)
        await flow.async_step_audio_calibration({"start": True})
        await asyncio.sleep(0.03)
        assert peer.bridge.measurement is None
        assert (await flow.async_step_audio_measure({}))["data_schema"]({}) == {}
        await flow.async_step_audio_result({})
        await flow.async_step_audio_calibration({"start": True})
        await peer.close()
        assert peer.bridge.measurement is None
        assert flow._measurement.finished

    asyncio.run(run())


def test_hum_measurement_and_exclusive_filters():
    from custom_components.bticino_c3x2.door_sound import (
        CONF_HUM_FILTER,
        HUM_HZ,
        audio_settings,
        patch_values,
    )

    async def run():
        for hz, mode, profile in (
            (100, "natural", "2"),
            (240, "strong", "1"),
            (60, "measured", "0"),
            (350, "measured", "0"),
        ):
            flow, entry, _ = options_flow({CONF_HUM_FILTER: "off"})
            flow._baseline = audio_settings(entry.options)
            m = flow._measurement = calibration.Measurement(SimpleNamespace())
            for i in range(90):
                f = pcm()
                samples = (
                    np.sin((np.arange(960) + 960 * i) * 2 * np.pi * hz / 48000) * 1000
                )
                f.planes[0].update(np.repeat(samples.astype(np.int16), 2).tobytes())
                m.receive(f)
            m.finish()
            assert m.detector is None and m.lines == [hz]
            form = await flow.async_step_audio_result()
            assert form["data_schema"]({}) == {"hum": "keep"}
            if mode != "measured":
                # The station's own filter is learned on the entrance, not here.
                with pytest.raises(calibration.vol.Invalid):
                    form["data_schema"]({"hum": mode})
            await flow.async_step_audio_result({"hum": "measured"})
            opts = flow._area_options
            assert opts[HUM_HZ] == [hz] and opts[CONF_HUM_FILTER] == "measured"
            chosen = {**opts, CONF_HUM_FILTER: mode}
            assert patch_values(chosen).split(",")[0] == profile
            for key in ("precise", "adaptive", "measured", mode):
                peer = door_rtc.Receiver(
                    "127.0.0.1",
                    "127.0.0.1",
                    lambda _: None,
                    options={**opts, CONF_HUM_FILTER: key},
                )
                try:
                    if key in ("precise", "adaptive", "measured"):
                        assert peer.hum and patch_values(peer.initial_audio).startswith(
                            "0,"
                        )
                        if key == "measured":
                            assert peer.hum.frequencies == [hz]
                            peer.hum.apply(f)
                            assert not peer.hum.failed and len(peer.hum.filters) == 1
                    else:
                        assert peer.hum is None
                finally:
                    await peer.close()
        for bad in ([True], [0], [-60], [60.1], [500], "100"):
            assert (
                audio_settings({HUM_HZ: bad, CONF_HUM_FILTER: "measured"})[
                    CONF_HUM_FILTER
                ]
                == "off"
            )

    asyncio.run(run())
