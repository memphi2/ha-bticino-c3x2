"""Local processing of outgoing microphone speech and prepared announcements."""

import logging

import numpy as np
from av import FFmpegError
from av.filter import Graph

from .audio_filters import Compressor, _pcm
from .door_sound import MIC_GAIN


class Microphone:
    """One continuous 48 kHz stereo filter chain per unmuted microphone."""

    def __init__(self, settings):
        self.gain = 10 ** (settings[MIC_GAIN] / 20)
        self.compressor = Compressor() if settings["mic_compressor"] else None
        self.ceiling = 29000 if settings["mic_limiter"] else 32767
        self.graph = None
        effects = [
            (name, args)
            for option, name, args in (
                ("mic_highpass", "highpass", "f=120:p=2:r=f64"),
                ("mic_presence", "equalizer", "f=2400:t=q:w=1:g=3:r=f64"),
                ("mic_deesser", "deesser", "i=0.4:m=0.5:f=0.5"),
            )
            if settings[option]
        ]
        if not effects:
            return
        try:
            graph = Graph()
            graph.threads = 1
            graph.link_nodes(
                graph.add_abuffer(sample_rate=48000, format="s16", layout="stereo"),
                *(graph.add(name, args) for name, args in effects),
                graph.add("aformat", "sample_fmts=flt"),
                graph.add("abuffersink"),
            )
            graph.configure()
            self.graph = graph
        except (FFmpegError, ValueError, RuntimeError):
            self._bypass_eq()

    def _bypass_eq(self):
        self.graph = None
        logging.getLogger(__name__).warning(
            "Microphone tone filters unavailable, keeping gain and dynamics",
        )

    def apply(self, frame):
        samples = frame.to_ndarray().astype(np.float32)
        if self.graph is not None:
            try:
                self.graph.push(frame)
                samples = self.graph.pull().to_ndarray() * 32768
            except (FFmpegError, ValueError, RuntimeError):
                self._bypass_eq()
        samples = samples.reshape(-1, 2) * self.gain
        if self.compressor:
            samples = self.compressor.process(samples, 48000)
        else:
            peak = float(np.max(np.abs(samples)))
            if peak > self.ceiling:
                samples *= self.ceiling / peak
        return _pcm(frame, samples)


def normalize_speech(frames):
    """Use one gain across the sentence, excluding pauses from the RMS estimate."""
    levels = []
    peak = 0
    for frame in frames:
        x = frame.to_ndarray().astype(np.float32)
        peak = max(peak, float(np.max(np.abs(x))))
        levels.append(float(np.mean(x * x)))
    if peak < 100:
        return frames
    active = [level for level in levels if level > max(levels) * 0.01]
    gain = min(10 ** (12 / 20), 29000 / peak, 32768 * 0.1 / np.sqrt(np.mean(active)))
    return [_pcm(frame, frame.to_ndarray() * gain) for frame in frames]
