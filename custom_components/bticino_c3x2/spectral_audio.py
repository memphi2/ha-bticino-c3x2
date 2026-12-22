"""Causal receive equalization with one shared gain curve for both channels."""

import numpy as np
from av import AudioFrame
from numpy.typing import NDArray

from .audio_filters import _pcm

DELAY = 120  # 2.5 ms at 48 kHz


class SpeechSpectrum:
    """Estimate stationary noise and lift weak consonants without lookahead."""

    def __init__(self, noise: bool, presence: bool) -> None:
        self.noise = noise
        self.presence = presence
        self.history = np.zeros((50, 481))
        self.count = 0
        self.gain = np.ones(481)
        hz = np.fft.rfftfreq(960, 1 / 48000)
        self.voice = (hz >= 250) & (hz <= 4000)
        self.clarity = np.exp(-0.5 * ((hz - 2500) / 950) ** 2)
        self.window = np.hanning(960)
        self.tail: NDArray[np.float64] | None = None
        self.fade = np.linspace(0, 1, 960)
        self.taper = np.hanning(2 * DELAY + 1)

    def apply(self, frame: AudioFrame) -> AudioFrame:
        if (
            frame.sample_rate != 48000
            or frame.samples != 960
            or frame.format.name != "s16"
        ):
            self.tail = None
            return frame
        raw = frame.to_ndarray().reshape(960, -1).astype(float)
        power = np.mean(
            abs(np.fft.rfft(raw * self.window[:, None], axis=0)) ** 2, axis=1
        )
        # Smooth over neighbouring bins so isolated peaks do not whistle.
        power = np.convolve(power, [0.1, 0.2, 0.4, 0.2, 0.1], mode="same")
        target = np.ones_like(power)
        if self.noise:
            self.history[self.count % 50] = power
            self.count += 1
            if self.count >= 25:
                # The lower fifth of the last second estimates the background.
                if self.count % 5 == 0:
                    n = min(50, self.count)
                    self.floor = np.partition(self.history[:n], n // 5, axis=0)[n // 5]
                target *= np.sqrt(np.clip(1 - 1.6 * self.floor / (power + 1), 0.25, 1))
        if self.presence and np.mean(raw**2) > 120**2:
            voice = power[self.voice].sum()
            # At most +3 dB when the speech band is dominated by low tones.
            fraction = (power * self.clarity).sum() / (voice + 1)
            lift = np.clip((0.55 - fraction) * 2, 0, 1) * np.clip(
                voice / (power.sum() + 1) * 2, 0, 1
            )
            target *= 1 + 0.41 * lift * self.clarity
        self.gain += (target - self.gain) * np.where(target > self.gain, 0.55, 0.15)
        # Convert the smooth response to a short linear-phase FIR. Use only
        # past samples at frame boundaries, sharing a short group delay.
        kernel = (
            np.fft.fftshift(np.fft.irfft(self.gain))[480 - DELAY : 481 + DELAY]
            * self.taper
        )
        if self.tail is None or self.tail.shape[1] != raw.shape[1]:
            self.tail = np.zeros((2 * DELAY, raw.shape[1]))
            self.previous = kernel
        joined = np.vstack((self.tail, raw))
        self.tail = raw[-2 * DELAY :].copy()
        fade = self.fade
        output = np.empty_like(raw)
        for i, channel in enumerate(joined.T):
            output[:, i] = (
                np.convolve(channel, self.previous, "valid") * (1 - fade)
                + np.convolve(channel, kernel, "valid") * fade
            )
        self.previous = kernel
        output *= min(1, 32767 / max(1, np.max(np.abs(output))))
        return _pcm(frame, output)
