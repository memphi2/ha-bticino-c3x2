"""Automatic learning with synthetic sound and isolated station sessions."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest
from homeassistant.exceptions import HomeAssistantError
from test_door_audio import pcm

from custom_components.bticino_c3x2 import hum_learning as hum
from custom_components.bticino_c3x2.button import LearnHum
from custom_components.bticino_c3x2.door_sound import (
    CONF_HUM_FILTER,
    DEVICE_PROFILE,
    PROFILES,
    learned_lines,
    patch_values,
)


def feed(trial, hz, frames=1000):
    for index in range(frames):
        frame = pcm(index * 960)
        wave = 1500 * np.sin((np.arange(960) + index * 960) * hz * 2 * np.pi / 48000)
        frame.planes[0].update(np.repeat(wave.astype(np.int16), 2).tobytes())
        trial.receive(frame)


def run_tone(hz, device, frames=1000):
    trial = hum.Trial(device=device)
    feed(trial, hz, frames)
    return trial


def test_separate_processing_and_frequency_resolution():
    profile = run_tone(99.9, False).result()
    assert profile["hz"] == [99.9]
    assert profile["reduction_db"] > 10
    assert run_tone(100, True).result()["mode"] == "natural"
    assert run_tone(240, True).result()["mode"] == "strong"
    assert run_tone(360, True).result() is None
    assert run_tone(0, False).result() is None
    assert run_tone(100, True, 100).result() is None


def test_separate_profiles_and_rollback(monkeypatch):
    async def exercise():
        unit = SimpleNamespace(id="front", where="front")
        monkeypatch.setattr(hum, "view_unit", lambda *_: unit)
        monkeypatch.setattr(hum, "busy", lambda *a, **kw: False)
        deploy = AsyncMock()
        monkeypatch.setattr(hum.device_installer, "ensure", deploy)
        result = AsyncMock(return_value={"hz": [99.9], "reduction_db": 15})
        monkeypatch.setattr(hum, "measure", result)
        stream = SimpleNamespace(learning=None, task=None)
        recovery = SimpleNamespace(task=None, restore_sound=AsyncMock())
        runtime = SimpleNamespace(door_stream=stream, recovery=recovery)
        entry = SimpleNamespace(
            runtime_data=runtime,
            unique_id="station",
            options={CONF_HUM_FILTER: "natural"},
        )
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(
                async_update_entry=lambda entry, options: setattr(
                    entry, "options", options
                )
            )
        )
        await hum.learn(hass, entry, unit.id, False)
        assert patch_values(entry.options).startswith("0,")
        assert learned_lines(entry.options, "front") == [99.9]
        assert not learned_lines(entry.options, "other")
        result.return_value = {"hz": [240], "mode": "strong"}
        await hum.learn(hass, entry, unit.id, True)
        assert entry.options[DEVICE_PROFILE]["mode"] == "strong"
        assert entry.options[PROFILES]["front"]["hz"] == [99.9]
        assert not learned_lines(entry.options, "front")
        assert patch_values(entry.options).startswith("1,")
        station = LearnHum(entry, unit, device=True)
        local = LearnHum(entry, unit, device=False)
        assert station.unique_id != local.unique_id
        assert station.extra_state_attributes == {"mode": "strong", "hz": [240]}
        assert local.extra_state_attributes == {"hz": [99.9], "reduction_db": 15}
        station.async_write_ha_state = Mock()
        await station._profile_changed(hass, entry)
        station.async_write_ha_state.assert_called_once()
        assert deploy.await_args.kwargs["sound_options"][CONF_HUM_FILTER] == "strong"
        previous = dict(entry.options)
        result.return_value = None
        with pytest.raises(HomeAssistantError):
            await hum.learn(hass, entry, unit.id, False)
        assert entry.options == previous and stream.learning is None
        recovery.restore_sound.assert_awaited_once()
        result.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await hum.learn(hass, entry, unit.id, False)
        assert entry.options == previous and recovery.restore_sound.await_count == 2
        stream.task = Mock()
        with pytest.raises(HomeAssistantError):
            await hum.learn(hass, entry, unit.id, True)

    asyncio.run(exercise())


@pytest.mark.parametrize("device", [True, False])
def test_owned_measurement(device):
    async def exercise():
        bridge = SimpleNamespace(measurement=None)
        peer = SimpleNamespace(entrance_view=True, bridge=bridge)
        unit = SimpleNamespace(id="front", where="front")
        closed = []

        async def watch(unit_id, *, learning):
            assert learning and unit_id == unit.id
            try:
                yield b"picture"
            finally:
                closed.append(True)

        stream = SimpleNamespace(
            peer=peer,
            kind="view",
            view_where=unit.where,
            watch=watch,
            open_sound=AsyncMock(),
            answered=True,
        )
        task = asyncio.create_task(hum.measure(stream, unit, device))
        await asyncio.sleep(0)
        feed(bridge.measurement, 100)
        profile = await task
        assert profile["hz"] == [100]
        assert ("mode" in profile) == device
        assert ("reduction_db" in profile) != device
        assert closed == [True] and bridge.measurement is None
        closed.clear()
        task = asyncio.create_task(hum.measure(stream, unit, device))
        await asyncio.sleep(0)
        stream.kind = "call"
        bridge.measurement.finish(disconnected=True)
        with pytest.raises(hum.StationError):
            await task
        assert closed == [True] and bridge.measurement is None

    asyncio.run(exercise())


def test_reject_only_unconfirmed_or_ineffective_lines():
    trial = hum.Trial()
    trial.lines = [60, 120, 180]
    trial.eq = SimpleNamespace(failed=False)
    for index in range(20):
        raw = np.zeros(412)
        raw[60] = raw[120] = 1e6
        if index < 10:
            raw[180] = 1e6
        else:
            filtered = raw.copy()
            filtered[60] /= 10
            trial.filtered.windows.append(filtered)
        trial.raw.windows.append(raw)
    result = trial.result()
    assert result["hz"] == [60]
    assert result["reduction_db"] == 20


def test_device_selects_supported_lines_before_ranking():
    spectrum = hum.Spectrum()
    raw = np.zeros(412)
    raw[80] = 1e6
    raw[320:401:10] = 2e6
    spectrum.windows = [raw] * 20
    assert spectrum.lines(device=True) == [80]
    assert hum.device_hum_mode([80, 340]) == "natural"
    assert hum.device_hum_mode([80, 220, 340]) == "strong"
    assert hum.device_hum_mode([340]) is None


@pytest.mark.parametrize("device", [False, True])
def test_button_through_loopback_and_next_view(monkeypatch, device):
    from contextlib import aclosing

    import test_native_session_handoff as loopback
    from media_helpers import Tone, until

    async def exercise():
        monkeypatch.setattr(loopback, "Tone", lambda _: Tone(120))
        install = AsyncMock()
        monkeypatch.setattr(hum.device_installer, "ensure", install)
        async with loopback.local_home(monkeypatch) as (hass, entry, stream, station):
            runtime = entry.runtime_data
            runtime.units = SimpleNamespace(loaded=False, current_call=None)
            runtime.recovery = SimpleNamespace(task=None, restore_sound=AsyncMock())
            hass.config_entries.async_update_entry = lambda entry, options: setattr(
                entry, "options", dict(options)
            )
            unit = hum.view_unit(entry)
            button = LearnHum(entry, unit, device=device)
            button.hass = hass
            task = asyncio.create_task(button.async_press())
            await until(lambda: stream.peer and stream.peer.bridge.measurement)
            assert stream.answered
            station.rtc("ready")
            with pytest.raises(HomeAssistantError):
                await LearnHum(entry, unit, device=not device).async_press()
            assert await anext(stream.watch(), None) is None
            await task
            assert (
                stream.task is None and not stream.readers and stream.learning is None
            )
            assert len(station.offers) == 1
            assert station.peers[0].connectionState == "closed"
            assert any(
                abs(hz - 120) < 0.5 for hz in button.extra_state_attributes["hz"]
            )
            assert install.await_count == (2 if device else 1)
            assert (
                install.await_args_list[0].kwargs["sound_options"][CONF_HUM_FILTER]
                == "off"
            )
            assert entry.options[CONF_HUM_FILTER] == (
                "natural" if device else "learned"
            )
            async with aclosing(stream.watch(unit.id)) as reader:
                assert await anext(reader)
                await until(lambda: stream.peer.on_first_audio is None)
                assert not stream.session.media_ready.is_set()
                if device:
                    assert stream.peer.hum is None
                else:
                    assert (
                        stream.peer.hum.frequencies
                        == button.extra_state_attributes["hz"]
                    )
            assert stream.task is None and len(station.offers) == 2

    asyncio.run(exercise())


def test_real_loopback_ring_interrupts_measurement_without_accepting(monkeypatch):
    from media_helpers import until
    from test_native_session_handoff import EPOCH, local_home

    async def exercise():
        monkeypatch.setattr(hum.device_installer, "ensure", AsyncMock())
        async with local_home(monkeypatch) as (hass, entry, stream, station):
            runtime = entry.runtime_data
            runtime.units = SimpleNamespace(loaded=False, current_call=None)
            runtime.recovery = SimpleNamespace(task=None, restore_sound=AsyncMock())
            unit = hum.view_unit(entry)
            entry.options.update(
                {CONF_HUM_FILTER: "learned", PROFILES: {unit.where: {"hz": [80.5]}}}
            )
            previous = entry.options.copy()
            task = asyncio.create_task(hum.learn(hass, entry, unit.id, False))
            await until(lambda: stream.peer and stream.peer.bridge.measurement)
            sequence = station.record("frame", {"frame": "*8*1#1#4#21*11##"})
            station.record("call", {"generation": 15, "call_id": f"{EPOCH}-{sequence}"})
            await stream.ring(sequence, EPOCH)
            with pytest.raises(HomeAssistantError):
                await asyncio.wait_for(task, 4)
            assert stream.learning is None and entry.options == previous
            runtime.recovery.restore_sound.assert_not_awaited()
            station.record("frame", {"frame": "*8*9#1#4*20##"})
            station.record(
                "call", {"generation": 15, "ready": True, "entrance": unit.where}
            )
            await until(lambda: stream.kind == "call" and stream.pictures)
            assert not stream.answered
            await until(lambda: stream.peer.hum is not None)
            assert stream.peer.hum.frequencies == [80.5]
            assert [r[0] for r in station.requests].count("accept") == 1
            await stream.end_ring()

    asyncio.run(exercise())
