"""One entrance at a time. Only spectral measurements survive a window."""

import asyncio
from contextlib import aclosing

import numpy as np
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from . import device_installer
from .api import DOMAIN, StationError
from .audio_filters import HumFilter
from .call_registry import view_unit
from .door_sound import (
    CONF_HUM_FILTER,
    DEVICE_PROFILE,
    LEARNED,
    PROFILES,
    device_hum_mode,
    patch_values,
)
from .option_draft import busy
from .tasks import finish


class Spectrum:
    """Find persistent peaks to 0.1 Hz using one second of mono sound."""

    def __init__(self):
        self.samples = np.empty(48000)
        self.window = np.hanning(48000)
        self.used = 0
        self.windows = []

    def add(self, frame):
        mono = frame.to_ndarray().reshape(-1, len(frame.layout.channels)).mean(axis=1)
        self.samples[self.used : self.used + 960] = mono
        self.used += 960
        if self.used != len(self.samples):
            return
        self.used = 0
        spectrum = np.abs(np.fft.rfft(self.samples * self.window)[:412])
        self.windows.append(spectrum)
        self.samples.fill(0)

    def lines(self, start=0, *, device=False):
        if len(self.windows) - start < 8:
            return []
        spectra = np.asarray(self.windows[start:])
        levels = np.median(spectra, axis=0)
        candidates = []
        for hz in range(45, 401):
            if not levels[hz - 1] < levels[hz] >= levels[hz + 1]:
                continue
            floor = np.median(spectra[:, hz + np.r_[-10:-4, 5:11]], axis=1)
            stable = spectra[:, hz] > np.maximum(6 * floor, self.window.sum() * 2)
            if stable.mean() < 0.8:
                continue
            left, center, right = spectra[stable, hz - 1 : hz + 2].T
            offsets = 2 * (right - left) / (left + 2 * center + right)
            if np.percentile(offsets, 90) - np.percentile(offsets, 10) > 0.5:
                continue
            peak = round(hz + float(np.median(offsets)), 1)
            if 45 <= peak <= 400 and (not device or device_hum_mode([peak])):
                candidates.append((center.mean(), peak))
        return sorted(hz for _, hz in sorted(candidates, reverse=True)[:8])


class Trial:
    """Learn during the first half, compare the same input with and without EQ during the second."""

    def __init__(self, *, device=False):
        self.device = device
        self.raw = Spectrum()
        self.filtered = Spectrum()
        self.lines = []
        self.eq = None
        self.done = asyncio.Event()
        self.interrupted = False

    def send(self, frame):
        self.finish(disconnected=True)

    def finish(self, *, disconnected=False):
        self.interrupted = disconnected
        self.done.set()

    def receive(self, frame):
        if (
            self.done.is_set()
            or frame.sample_rate != 48000
            or frame.samples != 960
            or frame.format.name != "s16"
        ):
            return
        self.raw.add(frame)
        if self.device:
            if len(self.raw.windows) == 20:
                self.lines = self.raw.lines(device=True)
                self.finish()
        elif self.eq is not None:
            self.filtered.add(self.eq.apply(frame))
            if len(self.filtered.windows) == 10:
                self.finish()
        elif len(self.raw.windows) == 10:
            self.lines = self.raw.lines()
            if self.lines:
                self.eq = HumFilter(frequencies=self.lines)
            else:
                self.finish()

    def result(self):
        if self.interrupted or not self.lines:
            return None
        if self.device:
            return {
                "hz": self.lines,
                "mode": device_hum_mode(self.lines),
                "learned_at": dt_util.utcnow().isoformat(),
            }
        if self.eq.failed or len(self.filtered.windows) != 10:
            return None
        verified = self.raw.lines(start=10)
        bins = [round(hz) for hz in self.lines]
        before = np.asarray(self.raw.windows[10:])[:, bins]
        after = np.asarray(self.filtered.windows)[:, bins]
        reductions = np.median(20 * np.log10((before + 1) / (after + 1)), axis=0)
        return verified_profile(self.lines, verified, reductions)


def verified_profile(lines, verified, reductions):
    accepted = {
        hz: db
        for hz, db in zip(lines, reductions, strict=True)
        if np.isfinite(db)
        and db >= 6
        and any(abs(hz - other) <= 0.5 for other in verified)
    }
    if not accepted:
        return None
    return {
        "hz": list(accepted),
        "reduction_db": round(float(np.median(list(accepted.values()))), 1),
        "learned_at": dt_util.utcnow().isoformat(),
    }


async def measure(stream, unit, device):
    async with aclosing(stream.watch(unit.id, learning=True)) as pictures:
        async with asyncio.timeout(25):
            first = await anext(pictures, None)
            peer = stream.peer
            if (
                first is None
                or stream.kind != "view"
                or stream.view_where != unit.where
                or not peer
                or not peer.entrance_view
                or peer.bridge.measurement is not None
            ):
                raise StationError("no_call")
            await stream.open_sound()
            if stream.peer is not peer or stream.kind != "view" or not stream.answered:
                raise StationError("no_call")
        trial = Trial(device=device)
        peer.bridge.measurement = trial
        try:
            async with asyncio.timeout(25):
                await trial.done.wait()
            if stream.peer is not peer or stream.kind != "view" or trial.interrupted:
                raise StationError("no_call")
            return trial.result()
        finally:
            if peer.bridge.measurement is trial:
                peer.bridge.measurement = None


async def learn(hass, entry, unit_id, device):
    runtime = entry.runtime_data
    stream = runtime.door_stream
    unit = view_unit(entry, unit_id)
    recovery = runtime.recovery
    if (
        not unit
        or not stream
        or stream.learning
        or stream.task
        or busy(entry)
        or (recovery.task and not recovery.task.done())
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="control_busy"
        )
    original = dict(entry.options)
    options = {**original, CONF_HUM_FILTER: "off"}
    restore = patch_values(original) != patch_values(options)
    stream.learning = asyncio.current_task()
    try:
        try:
            await device_installer.ensure(hass, entry, sound_options=options)
            if (
                entry.runtime_data is not runtime
                or entry.options != original
                or busy(entry, allow_learning=True)
            ):
                raise StationError("station_busy")
            result = await measure(stream, unit, device)
            if (
                entry.runtime_data is not runtime
                or entry.options != original
                or busy(entry, allow_learning=True)
            ):
                raise StationError("station_busy")
            if not result:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="hum_inconclusive"
                )
            options = original.copy()
            if device:
                options[DEVICE_PROFILE] = {**result, "unit": unit.id}
                options[CONF_HUM_FILTER] = result["mode"]
                restore = True
                await device_installer.ensure(hass, entry, sound_options=options)
                if entry.runtime_data is not runtime or entry.options != original:
                    raise StationError("station_busy")
            else:
                options[CONF_HUM_FILTER] = LEARNED
                options[PROFILES] = {**original.get(PROFILES, {}), unit.where: result}
            hass.config_entries.async_update_entry(entry, options=options)
            restore = False
        finally:
            if restore:
                await finish(asyncio.create_task(recovery.restore_sound()))
    except (StationError, TimeoutError) as err:
        if str(err) == device_installer.BUSY:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="control_busy"
            ) from err
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="hum_interrupted"
        ) from err
    finally:
        stream.learning = None
