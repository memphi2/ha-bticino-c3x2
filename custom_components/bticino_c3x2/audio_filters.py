"""Local, per-session DSP for entrance audio before it reaches listeners."""

import logging
from fractions import Fraction

import numpy as np
from av import AudioFrame, FFmpegError
from av.filter import Graph
from numpy.typing import NDArray

FREQUENCIES = range(75, 401, 25)


def _pcm(frame: AudioFrame, samples: NDArray[np.float64]) -> AudioFrame:
    clipped = np.clip(np.rint(samples), -32768, 32767).astype(np.int16)
    result = AudioFrame.from_ndarray(
        clipped.reshape(1, -1), format="s16", layout=frame.layout.name
    )
    result.pts, result.sample_rate = frame.pts, frame.sample_rate
    if frame.time_base is not None:
        result.time_base = frame.time_base
    return result


class HumDetector:
    """Check unfiltered input every half second for persistent, narrow lines."""

    def __init__(self, rate, frequencies=FREQUENCIES):
        self.frequencies = frequencies
        self.samples = np.empty(rate // 2)
        self.window = np.hanning(len(self.samples))
        self.offset = 0
        self.score = np.zeros(len(frequencies), dtype=int)
        self.active = np.zeros(len(frequencies), dtype=bool)
        self.gain = np.zeros(len(frequencies), dtype=int)

    def update(self, frame, filters=None):
        mono = frame.to_ndarray().reshape(-1, len(frame.layout.channels)).mean(axis=1)
        while len(mono):
            take = min(len(mono), len(self.samples) - self.offset)
            self.samples[self.offset : self.offset + take] = mono[:take]
            self.offset += take
            mono = mono[take:]
            if self.offset == len(self.samples):
                self.offset = 0
                self._measure()
        if filters is None:
            return
        # Change by at most 1 dB per 20 ms frame to avoid abrupt steps.
        for i in np.flatnonzero(self.gain != -18 * self.active):
            self.gain[i] += -1 if self.active[i] else 1
            filters[i].process_command("gain", str(self.gain[i]))

    def _measure(self):
        # Zero padding places both odd and even target frequencies on exact bins.
        spectrum = np.abs(
            np.fft.rfft(self.samples * self.window, n=len(self.samples) * 2)
        )
        hz = np.asarray(self.frequencies)
        around = hz[:, None] + np.r_[-10:-4, 5:11]
        floor = np.median(spectrum[around], axis=1)
        peaks = spectrum[hz]
        present = (
            (peaks > 5 * floor)
            & (peaks > self.window.sum() * 2)
            & (peaks >= spectrum[hz - 1])
            & (peaks >= spectrum[hz + 1])
        )
        self.score = np.clip(self.score + np.where(present, 1, -1), 0, 3)
        self.active[self.score == 3] = True
        self.active[self.score == 0] = False


class HumFilter:
    """One continuous bank of narrow cuts per station session, before fan-out."""

    def __init__(self, *, adaptive=False, frequencies=FREQUENCIES):
        self.frequencies = frequencies
        self.adaptive = adaptive
        self.graph = None
        self.failed = False
        self.format = None

    def _build(self, rate, layout):
        graph = Graph()
        graph.threads = 1
        source = graph.add_abuffer(
            sample_rate=rate, format="s16", layout=layout, time_base=Fraction(1, rate)
        )
        self.detector = HumDetector(rate, self.frequencies) if self.adaptive else None
        gain = 0 if self.adaptive else -18
        self.filters = [
            graph.add("equalizer", f"f={hz}:t=h:w=2:g={gain}:r=f64")
            for hz in self.frequencies
        ]
        graph.link_nodes(
            source,
            *self.filters,
            graph.add("aformat", "sample_fmts=s16"),
            graph.add("abuffersink"),
        )
        graph.configure()
        return graph

    def apply(self, frame):
        if self.failed or frame.format.name != "s16":
            return frame
        fmt = frame.sample_rate, frame.layout.name
        try:
            if fmt != self.format:
                self.graph = self._build(*fmt)
                self.format = fmt
            if self.detector:
                self.detector.update(frame, self.filters)
            self.graph.push(frame)
            filtered = self.graph.pull()
        except (FFmpegError, ValueError, AttributeError, RuntimeError):
            self.failed = True
            logging.getLogger(__name__).warning(
                "Hum filtering unavailable for this session", exc_info=True
            )
            return frame
        filtered.opaque = None
        filtered.pts, filtered.time_base = frame.pts, frame.time_base
        return filtered


class WindFilter:
    """Crossfade to a high-pass during strong low-frequency bursts."""

    def __init__(self):
        self.format = None
        self.mix = 0
        self.hold = 0
        self.failed = False

    def apply(self, frame):
        if self.failed or frame.format.name != "s16":
            return frame
        fmt = frame.sample_rate, frame.layout.name
        try:
            if self.format != fmt:
                graph = Graph()
                graph.threads = 1
                graph.link_nodes(
                    graph.add_abuffer(
                        sample_rate=fmt[0],
                        format="s16",
                        layout=fmt[1],
                        time_base=Fraction(1, fmt[0]),
                    ),
                    graph.add("highpass", "f=130:p=2:r=f64"),
                    graph.add("aformat", "sample_fmts=s16"),
                    graph.add("abuffersink"),
                )
                graph.configure()
                self.graph = graph
                self.format = fmt
                self.mix = self.hold = 0
            self.graph.push(frame)
            high = self.graph.pull()
        except (FFmpegError, ValueError, AttributeError, RuntimeError):
            self.failed = True
            logging.getLogger(__name__).warning(
                "Wind filtering unavailable for this session", exc_info=True
            )
            return frame
        dry = frame.to_ndarray().astype(np.float32).reshape(frame.samples, -1)
        wet = high.to_ndarray().astype(np.float32).reshape(frame.samples, -1)
        energy = np.mean(dry * dry)
        duration = frame.samples / frame.sample_rate
        if energy > 300**2 and np.mean(wet * wet) < 0.20 * energy:
            self.hold = 0.15
        else:
            self.hold = max(0, self.hold - duration)
        target = 1 if self.hold else max(0, self.mix - duration / 0.25)
        if target == self.mix == 0:
            return frame
        blend = np.linspace(self.mix, target, frame.samples)[:, None]
        self.mix = target
        return _pcm(frame, dry + (wet - dry) * blend)


class Compressor:
    """Linked channels, gentle speech gain and a peak ceiling without lookahead."""

    def __init__(self):
        self.gain = 1.0

    def apply(self, frame):
        if frame.format.name != "s16":
            return frame
        pcm = frame.to_ndarray().astype(np.float32).reshape(frame.samples, -1)
        return _pcm(frame, self.process(pcm, frame.sample_rate))

    def process(self, pcm, sample_rate):
        """Keep headroom until compression and peak limiting are complete."""
        rms = float(np.sqrt(np.mean(pcm * pcm)))
        # 2:1 above 2,000 RMS. Avoid boosting background in long pauses.
        target = 1 + min(1, max(0, (rms - 120) / 380)) * 0.5
        target *= min(1, (2000 / max(1, rms)) ** 0.5)
        duration = len(pcm) / sample_rate
        rate = 0.01 if target < self.gain else 0.18
        gain = target + (self.gain - target) * np.exp(-duration / rate)
        maximum = 29000 / max(1, float(np.max(np.abs(pcm))))
        curve = np.linspace(min(self.gain, maximum), min(gain, maximum), len(pcm))
        self.gain = min(gain, maximum)
        return pcm * curve[:, None]


class ClickFilter:
    """Silences the clicks with which the entrance's microphone starts.

    Works for a moment from the first sound that is not silence. Only what is
    nearly as loud as possible is taken out, with a short margin around it.
    """

    SECONDS = 1.5
    SILENT = 16
    LOUD = 14000
    MARGIN = 0.025

    def __init__(self):
        self.left = None
        self.hold = 0

    @property
    def done(self):
        return self.left == 0

    def apply(self, frame):
        if self.done or frame.format.name != "s16":
            return frame
        pcm = frame.to_ndarray().reshape(frame.samples, -1)
        level = np.abs(pcm.astype(np.int32)).max(axis=1)
        if self.left is None:
            if level.max() <= self.SILENT:
                return frame
            self.left = int(self.SECONDS * frame.sample_rate)
        self.left = max(0, self.left - frame.samples)
        margin = int(self.MARGIN * frame.sample_rate)
        gain = np.ones(frame.samples)
        gain[: self.hold] = 0
        self.hold = 0
        loud = np.flatnonzero(level > self.LOUD)
        if len(loud):
            # Neighbouring clicks become one gap.
            gain[max(0, loud[0] - margin) : loud[-1] + margin] = 0
            self.hold = max(0, int(loud[-1]) + margin - frame.samples)
        elif gain.all():
            return frame
        return _pcm(frame, pcm * gain[:, None])
