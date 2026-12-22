"""One local, opt-in measurement on an already audible entrance view."""

import asyncio
import math
from dataclasses import dataclass
from time import monotonic

import numpy as np
import probatio as vol
from homeassistant.helpers.selector import SelectSelector

from .audio_filters import HumDetector
from .door_sound import (
    CONF_GAIN_DB,
    CONF_HUM_FILTER,
    HUM_FILTERS,
    HUM_GRID,
    HUM_HZ,
    LEVEL_MODE,
    MEASURED,
    MIC_GAIN,
    audio_settings,
)

SECONDS = 12


@dataclass(frozen=True)
class Result:
    level: int
    peak: float
    gain: int


class Meter:
    """Keep scalar levels only. Reject quiet, constant and too short inputs."""

    def __init__(self):
        self.levels = []
        self.peak = 0.0

    def add(self, frame):
        if (
            len(self.levels) >= SECONDS * 50
            or frame.samples != 960
            or frame.sample_rate != 48000
        ):
            return
        if frame.format.name not in ("s16", "s16p", "flt", "fltp"):
            return
        x = frame.to_ndarray().astype(np.float32)
        if frame.format.name.startswith("s16"):
            x /= 32768
        peak = float(np.max(np.abs(x)))
        if not math.isfinite(peak):
            return
        self.peak = max(self.peak, peak)
        self.levels.append(10 * math.log10(max(float(np.mean(x * x)), 1e-10)))

    def result(self, gain, *, microphone=False):
        if len(self.levels) < 100:
            return None
        floor, loud = np.percentile(self.levels, [10, 90])
        if loud < -45 or loud - floor < 9:
            return None
        speech = [v for v in self.levels if v >= max(-50, floor + 6, loud - 15)]
        if len(speech) < 50:
            return None
        level = round(float(np.median(speech)))
        peak = 20 * math.log10(self.peak)
        # Mic samples precede HA gain. Station samples already include device gain.
        offset = 0 if microphone else gain
        target = min(-20 - level, math.floor(-3 - peak)) + offset
        low, high = (-12, 12) if microphone else (0, 24)
        return Result(
            level, round(peak, 1), max(low, gain - 6, min(high, gain + 6, target))
        )


class Measurement:
    def __init__(self, bridge):
        self.detector = HumDetector(48000, HUM_GRID)
        self.lines = []
        self.incoming = Meter()
        self.microphone = Meter()
        self.started = monotonic()
        self.finished = False
        self.bridge = bridge
        bridge.measurement = self
        self.timer = asyncio.get_running_loop().call_later(SECONDS, self.finish)

    def receive(self, frame):
        elapsed = monotonic() - self.started
        if (
            elapsed < 2
            and frame.samples == 960
            and frame.sample_rate == 48000
            and frame.format.name == "s16"
        ):
            self.detector.update(frame)
        if elapsed < 7:
            self.incoming.add(frame)

    def send(self, frame):
        elapsed = monotonic() - self.started
        if elapsed < 2 or 7 <= elapsed < SECONDS:
            self.microphone.add(frame)

    def finish(self, *, disconnected=False):
        if self.finished:
            return
        if disconnected:
            self.incoming = Meter()
            self.microphone = Meter()
        elif self.detector is not None:
            self.lines = [
                hz
                for hz, active in zip(HUM_GRID, self.detector.active, strict=True)
                if active
            ]
        self.detector = None
        self.timer.cancel()
        if self.bridge.measurement is self:
            self.bridge.measurement = None
        self.finished = True
        self.bridge = None


class CalibrationFlow:
    _measurement = None

    async def async_step_audio_calibration(self, user_input=None):
        errors = {}
        if user_input is not None:
            if not user_input.get("start"):
                return await self.async_step_audio()
            entry = self.config_entry
            stream = getattr(getattr(entry, "runtime_data", None), "door_stream", None)
            peer = getattr(stream, "peer", None)
            if not (
                peer
                and stream.kind == "view"
                and stream.answered
                and peer.entrance_view
            ):
                errors["base"] = "calibration_view"
            elif (
                getattr(stream, "learning", None) or peer.bridge.measurement is not None
            ):
                errors["base"] = "calibration_busy"
            elif audio_settings(self._area_options) != audio_settings(
                entry.options
            ) or peer.initial_audio != audio_settings(entry.options):
                errors["base"] = "calibration_changed"
            else:
                self._baseline = audio_settings(entry.options)
                self._measurement = Measurement(peer.bridge)
                return await self.async_step_audio_measure()
        return self.async_show_form(
            step_id="audio_calibration",
            errors=errors,
            data_schema=vol.Schema({vol.Required("start", default=False): bool}),
        )

    async def async_step_audio_measure(self, user_input=None):
        m = self._measurement
        if user_input is not None and m.finished:
            return await self.async_step_audio_result()
        return self.async_show_form(
            step_id="audio_measure",
            data_schema=vol.Schema({}),
            errors={"base": "calibration_wait"} if user_input is not None else {},
        )

    async def async_step_audio_result(self, user_input=None):
        m = self._measurement
        base = self._baseline
        if audio_settings(self.config_entry.options) != base:
            return self.async_show_form(
                step_id="audio_calibration",
                errors={"base": "calibration_changed"},
                data_schema=vol.Schema({vol.Required("start", default=False): bool}),
            )
        results = {
            CONF_GAIN_DB: None
            if base[LEVEL_MODE].startswith("agc")
            else m.incoming.result(base[CONF_GAIN_DB]),
            MIC_GAIN: m.microphone.result(base[MIC_GAIN], microphone=True),
        }
        # A running device EQ can mask lines. Only tune from an unfiltered profile.
        device_filtered = bool(HUM_FILTERS[base[CONF_HUM_FILTER]])
        lines = m.lines
        modes = ["keep"]
        if lines and not device_filtered:
            modes.append(MEASURED)
        if user_input is not None:
            mode = user_input.get("hum", "keep")
            hum = {}
            if mode != "keep" and mode in modes:
                hum = {CONF_HUM_FILTER: mode, HUM_HZ: lines}
            self._measurement = None
            return await self._area_saved(
                "audio_calibration",
                hum
                | {
                    key: r.gain
                    for key, r in results.items()
                    if r
                    and user_input.get("apply_" + key) is True
                    and r.gain != base[key]
                },
            )
        changes = {}
        labels = {
            "lines": ", ".join(map(str, lines)) + " Hz" if lines else "—",
            "device_eq": "✓" if device_filtered else "—",
        }
        if len(modes) > 1:
            changes[vol.Required("hum", default="keep")] = SelectSelector(
                {"options": modes, "translation_key": "hum_result", "mode": "dropdown"}
            )
        for key, r in results.items():
            labels[key] = "—"
            if r:
                labels[key] = (
                    f"{r.level} dBFS / {r.peak} dBFS · {base[key]} → {r.gain} dB"
                )
                if r.gain != base[key]:
                    changes[vol.Required("apply_" + key, default=False)] = bool
        return self.async_show_form(
            step_id="audio_result",
            description_placeholders=labels,
            data_schema=vol.Schema(changes),
        )
