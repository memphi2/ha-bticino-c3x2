"""Optional station-side WebRTC receive policies, scoped to one HA peer."""

import ctypes as ct
import time

from aiortc.jitterbuffer import JitterBuffer, JitterFrame
from av import AudioFrame


class AdaptiveBuffer(JitterBuffer):
    """Raise playout reserve on jitter and reduce it slowly after stability."""

    def __init__(self, *, adaptive=True, clock_rates=None):
        self.clock_rates = clock_rates or {}
        super().__init__(capacity=16, prefetch=2)
        self.adaptive = adaptive
        self.last = None
        self.stable = 0
        self.sources = {}

    def add(self, packet, retransmitted=False):
        # Remember RTP identity until aiortc releases each complete frame.
        self.sources[packet.timestamp] = (packet.ssrc, packet.sequence_number)
        if len(self.sources) > self.capacity * 2:
            self.sources.pop(next(iter(self.sources)))
        now = time.monotonic()
        if self.adaptive and self.last is not None and not retransmitted:
            previous, stamp = self.last
            clock = self.clock_rates.get(packet.payload_type, 48000)
            elapsed = ((packet.timestamp - stamp) & 0xFFFFFFFF) / clock
            if elapsed <= 0.12 and abs(now - previous - elapsed) > 0.012:
                self._keep = min(3, self._keep + 1)
                self.stable = 0
            elif 0 < elapsed <= 0.12:
                self.stable += 1
                if self.stable >= 100:
                    self._keep = max(1, self._keep - 1)
                    self.stable = 0
        if not retransmitted:
            self.last = now, packet.timestamp
        # A lost audio packet would otherwise stall until all 16 slots fill.
        # Let reordering use the current reserve, then skip the missing slot.
        pli, frames = super().add(packet, retransmitted)
        while self._origin is not None:
            distance = (packet.sequence_number - self._origin) & 0xFFFF
            if not self._keep + 2 <= distance < self.capacity:
                break
            # Opus carries a complete frame in each packet. A gap hides
            # the timestamp boundary of the last good packet before it.
            first = self._packets[self._origin % self.capacity]
            if first is not None:
                frames.append(JitterFrame(first._data, first.timestamp))
            self.remove(1)
            frames.extend(self._remove_frames(keep=self._keep))
        for frame in frames:
            frame.rtp_source = self.sources.pop(frame.timestamp, None)
        return pli, frames


class PauseFilter:
    """Track low energy between utterances and attenuate sustained pauses."""

    def __init__(self):
        self.floor = 32.0
        self.hold = 0
        self.gain = 1.0

    def apply(self, frame):
        if frame.format.name != "s16":
            return frame
        import numpy as np

        pcm = frame.to_ndarray().astype(np.float32)
        rms = float(np.sqrt(np.mean(pcm * pcm)))
        duration = frame.samples / frame.sample_rate
        if rms > max(64, self.floor * 3):
            self.hold = 0.25
        else:
            self.hold = max(0, self.hold - duration)
            self.floor += (min(rms, 256) - self.floor) * (
                0.15 if rms < self.floor else 0.03
            )
        gain = 1.0 if self.hold else max(0.25, self.gain - duration * 5)
        if self.gain == gain == 1:
            return frame
        ramp = np.linspace(self.gain, gain, frame.samples, dtype=np.float32)
        self.gain = gain
        pcm *= np.repeat(ramp, len(frame.layout.channels))
        result = AudioFrame.from_ndarray(
            pcm.astype(np.int16), format="s16", layout=frame.layout.name
        )
        result.pts, result.time_base, result.sample_rate = (
            frame.pts,
            frame.time_base,
            frame.sample_rate,
        )
        return result


class Recovery:
    """Keep a private Opus decoder for 20 ms loss recovery only."""

    @classmethod
    def open(cls, *, fec=True, plc=False):
        # PLC works even on hosts without redundancy detection.
        try:
            lib = ct.CDLL("libopus.so.0")
            for name, args in (
                ("opus_decoder_get_size", [ct.c_int]),
                ("opus_decoder_init", [ct.c_void_p, ct.c_int, ct.c_int]),
                (
                    "opus_decode",
                    [
                        ct.c_void_p,
                        ct.c_char_p,
                        ct.c_int,
                        ct.c_void_p,
                        ct.c_int,
                        ct.c_int,
                    ],
                ),
            ):
                getattr(lib, name).argtypes = args
            fec = fec and hasattr(lib, "opus_packet_has_lbrr")
            if fec:
                lib.opus_packet_has_lbrr.argtypes = [ct.c_char_p, ct.c_int]
            return cls(lib, fec, plc) if fec or plc else None
        except (OSError, AttributeError, ValueError):
            return None

    def __init__(self, lib, fec, plc):
        self.fec = fec
        self.plc = plc
        self.concealed = 0
        self.lib = lib
        self.state = ct.create_string_buffer(lib.opus_decoder_get_size(2))
        self.reset()
        self.repaired = 0

    def reset(self):
        if self.lib.opus_decoder_init(self.state, 48000, 2):
            raise ValueError("Opus decoder unavailable")
        self.last = None

    def recover(self, frame, payload, *, lost):
        if not payload or frame.pts is None:
            self.reset()
            return None
        gap = frame.pts - self.last if self.last is not None else 960
        found = (
            self.fec
            and lost
            and gap == 1920
            and self.lib.opus_packet_has_lbrr(payload, len(payload)) == 1
        )
        # Timestamp jumps alone can also mean silence suppression. Require
        # a single missing sequence number in the same RTP stream for PLC.
        conceal = self.plc and lost and gap == 1920 and not found
        if gap != 960 and not (found or conceal):
            self.reset()
        pcm = ct.create_string_buffer(960 * 4)
        missing = None
        if (found or conceal) and self.lib.opus_decode(
            self.state,
            payload if found else None,
            len(payload) if found else 0,
            pcm,
            960,
            int(found),
        ) == 960:
            missing = AudioFrame(format="s16", layout="stereo", samples=960)
            missing.planes[0].update(pcm.raw)
            missing.pts, missing.time_base, missing.sample_rate = (
                frame.pts - 960,
                frame.time_base,
                48000,
            )
            if found:
                self.repaired += 1
            else:
                self.concealed += 1
        if self.lib.opus_decode(self.state, payload, len(payload), pcm, 960, 0) == 960:
            self.last = frame.pts
        else:
            self.reset()
        return missing


def request_fec(sdp):
    """Signal receive capability only for Opus in the audio section."""
    lines = sdp.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith("m=audio "):
            continue
        end = next(
            (k for k in range(i + 1, len(lines)) if lines[k].startswith("m=")),
            len(lines),
        )
        for k in range(i + 1, end):
            if lines[k].lower().endswith(" opus/48000/2") and lines[k].startswith(
                "a=rtpmap:"
            ):
                pt = lines[k].split()[0].split(":")[1]
                prefix = f"a=fmtp:{pt} "
                pos = next(
                    (j for j in range(i + 1, end) if lines[j].startswith(prefix)), None
                )
                if pos is None:
                    lines.insert(k + 1, prefix + "useinbandfec=1")
                else:
                    other = [
                        p
                        for p in lines[pos][len(prefix) :].split(";")
                        if not p.strip().lower().startswith("useinbandfec=")
                    ]
                    lines[pos] = prefix + ";".join([*other, "useinbandfec=1"])
                return "\r\n".join(lines) + "\r\n"
    return sdp
