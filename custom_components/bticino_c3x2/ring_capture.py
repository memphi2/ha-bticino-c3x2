"""Record a short clip of a ring, or of the entrance on demand.

The action, its result and its files follow ``bticino_c300x``
(``use_cases/ring_capture.py`` and ``ring_capture.py``). Here the pictures
are those of the running WebRTC connection: the H.264 goes into the MP4 as it
is, the sound is taken from the same connection. A ring is accepted only for
its sound or an announcement; the picture runs while it rings.
"""

import asyncio
import logging
import shutil
import wave
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fractions import Fraction
from io import BytesIO
from uuid import uuid4

from . import capture_files as files
from .api import StationError
from .call_actions import accept, held_call
from .call_registry import entry_call_registry
from .capture_transcript import with_transcript, write_metadata
from .door_sound import NORMALIZE
from .picture_buffer import has_unit, starts_picture_group
from .picture_clock import VIDEO_RATE, taken_at
from .service_target import invalid
from .speech import decode, speak
from .stt_transcribe import SAMPLE_RATE
from .video import JPEG_QUALITY

_LOGGER = logging.getLogger(__name__)
MODES = ("ring", "on_demand")
MIN_SECONDS, MAX_SECONDS, DEFAULT_SECONDS = 1, 15, 5
FIRST_PICTURE_SECONDS = 25
# An announcement may run on this long after the recording.
ANNOUNCEMENT_TAIL_SECONDS = 2
SOUND_RATE = 48000
# A view switches the camera and the microphone on: this much of its start is
# not recorded.
VIEW_START_SECONDS = 3
FRAME_START_SECONDS = 1.0
FRAME_END_MARGIN_SECONDS = 0.2
# Sound that arrives this much later than its place is a gap, not jitter.
GAP_SECONDS = 0.1
# The sound's own times keep gaps of up to a second. A frame this much later
# than its place in them came after a longer gap: the sound goes on from its
# arrival, so that the gap stays silent in its place.
LATE_SECONDS = 0.75


@dataclass
class Recording:
    """What arrived, each with its time in seconds since the first picture.

    ``lead`` is how long before the recording the first picture was taken,
    ``seconds`` the length with it.
    """

    lead: float = 0.0
    seconds: float = 0.0
    pictures: list = field(default_factory=list)
    sound: list = field(default_factory=list)
    sync: bool = False


_OUTPUTS = set()


async def capture(hass, entry, **options):
    """Record a clip and, with a speech-to-text entity, say what was said in it.

    The transcription waits outside the call lock: the next recording or a
    reply can start meanwhile.
    """
    snapshots = entry.runtime_data.snapshots
    if snapshots is None:
        raise invalid("live_view_off")
    metadata = await _record(hass, entry, snapshots, **options)
    return await with_transcript(snapshots.transcriber, metadata)


async def _record(
    hass,
    entry,
    snapshots,
    *,
    capture_mode="ring",
    unit_id=None,
    call_id=None,
    output_path=None,
    wav_output_dir=None,
    duration_seconds=DEFAULT_SECONDS,
    include_audio=True,
    announcement_path=None,
):
    ring = capture_mode == "ring"
    if not ring and (unit_id is not None or call_id is not None):
        raise invalid("call_not_current")
    if not ring and announcement_path is not None:
        raise invalid("capture_announcement_requires_ring")
    lock = entry.runtime_data.call_lock
    if lock.locked():
        # Refused at once: a second automation reacting to the same ring must
        # not start its own recording once the first one is done.
        raise invalid("ring_capture_busy")
    async with lock:
        target = await hass.async_add_executor_job(files.output_path, hass, output_path)
        root = await hass.async_add_executor_job(files.work_root, hass, wav_output_dir)
        announcement = None
        if announcement_path is not None:
            announcement = await hass.async_add_executor_job(
                _announcement,
                hass,
                announcement_path,
                entry.options.get(NORMALIZE) is True,
            )
        # One writer per clip, also from two stations.
        if target in _OUTPUTS:
            raise files.failed("capture_output_in_use")
        _OUTPUTS.add(target)
        try:
            visit = None
            if ring:
                recording, started, details = await _ring(
                    entry,
                    call_id,
                    unit_id,
                    duration_seconds,
                    include_audio,
                    announcement,
                )
                visit = snapshots.journal.visit_of(details["call_id"])
            else:
                recording, started = await _on_demand(
                    entry, duration_seconds, include_audio
                )
                details = {"call_id": None, "unit_id": None}
            metadata = {
                "capture_id": uuid4().hex,
                "created_at": datetime.now(UTC).isoformat(),
                "captured_at": started,
                "kind": "doorbell_ring_capture",
                "capture_mode": capture_mode,
                "entry_id": entry.entry_id,
                "output_path": str(target),
                "duration_seconds": duration_seconds,
                "include_audio": include_audio,
                "announcement_used": announcement is not None,
                **details,
            }
            saving = hass.async_add_executor_job(
                _save, recording, target, root, metadata
            )
            try:
                metadata = await asyncio.shield(saving)
            except (OSError, ValueError) as err:
                _LOGGER.warning("Recording not saved (%s)", type(err).__name__)
                raise files.failed("ring_capture_failed") from err
        finally:
            _OUTPUTS.discard(target)
        if output_path is None:
            await snapshots.attach_clip(visit, metadata)
        return metadata


def _announcement(hass, path, normalize=False):
    try:
        frames = decode(files.announcement_path(hass, path).read_bytes(), normalize)
    except (OSError, ValueError) as err:
        # PyAV's errors are ValueErrors or OSErrors as well.
        raise files.failed("announcement_unreadable") from err
    if not frames:
        raise files.failed("announcement_silent")
    return frames


async def _ring(entry, call_id, unit_id, seconds, include_audio, announcement):
    """Record the ring in progress; a call accepted here is hung up again."""
    stream, call = await held_call(entry, call_id, unit_id)
    call_id = call.call_id
    peer, offer_id = stream.peer, stream.offer_id
    joins = include_audio or announcement is not None
    if joins and stream.legs.items:
        raise invalid("ring_capture_call_in_use")
    if joins and stream.answered:
        raise invalid("ring_capture_call_answered")

    def running():
        return stream.peer is peer and stream.owns_call

    said = None
    try:
        if joins:
            await accept(stream)
        if announcement is not None:
            said = asyncio.ensure_future(
                speak(peer.bridge, announcement, running, preroll=0, tail=0)
            )
        recording, started = await _collect(
            stream.watch(), seconds, peer if include_audio else None
        )
        if said is not None:
            try:
                async with asyncio.timeout(ANNOUNCEMENT_TAIL_SECONDS):
                    await said
            except TimeoutError:
                raise files.failed("announcement_unfinished") from None
        # The unit is known once its caller frame came; a default that only
        # stands in for it proves nothing.
        registry = entry_call_registry(entry)
        now = registry.current_call if registry is not None else None
        if now is not None and now.call_id == call_id:
            call = now
        proven = call.attribution == "caller_frame"
        details = {"call_id": call_id, "unit_id": call.unit if proven else None}
        return recording, started, details
    finally:
        if said is not None:
            said.cancel()
        # Somebody who answered it meanwhile, or joined from a card, keeps it.
        if (
            joins
            and running()
            and not stream.legs.items
            and stream.wanted_offer_id != offer_id
        ):
            try:
                await stream.end_call(offer_id)
            except StationError as err:
                _LOGGER.debug("The recorded call was already ending: %s", err)


async def _on_demand(entry, seconds, include_audio):
    """Record the default outdoor unit without a ring; nothing else may run."""
    stream = entry.runtime_data.door_stream
    registry = entry_call_registry(entry)
    if (
        stream is None
        or stream.task is not None
        # Right after a call the stream starts no view.
        or asyncio.get_running_loop().time() < stream.rest_until
        or (registry is not None and registry.current_call is not None)
    ):
        raise invalid("on_demand_capture_busy")

    async def sound():
        # The view's sound opens once the station has answered it.
        deadline = asyncio.get_running_loop().time() + FIRST_PICTURE_SECONDS
        while stream.peer is None or not stream.peer.answered:
            if asyncio.get_running_loop().time() >= deadline:
                raise StationError("no_call")
            await asyncio.sleep(0.1)
        await stream.open_sound()
        return stream.peer

    return await _collect(
        stream.watch(), seconds, sound if include_audio else None, view=stream
    )


async def _collect(pictures, seconds, sound=None, view=None):
    """Take pictures and sound for this long.

    Pictures a running stream already had come ahead of that, each at its own
    time. A ``view`` opened for the recording is left out until it has settled.
    ``sound`` is the media peer, or for a view a coroutine function that opens
    its sound and returns the peer.
    """
    clock = asyncio.get_running_loop().time
    recording = Recording()
    tap = listening = None
    began = settled = None
    arrivals = []
    started = datetime.now(UTC).timestamp()

    async def listen():
        anchor = None
        while True:
            frame = await tap.recv()
            if began is not None:
                at = clock()
                if getattr(tap, "sync", False) and frame.pts is not None:
                    if anchor is None or (
                        at - (anchor + frame.pts / SOUND_RATE) > LATE_SECONDS
                    ):
                        anchor = at - frame.pts / SOUND_RATE
                    at = anchor + frame.pts / SOUND_RATE
                    recording.sync = True
                recording.sound.append((at, frame))

    try:
        async with aclosing(pictures) as arriving:
            try:
                async with asyncio.timeout(FIRST_PICTURE_SECONDS) as limit:
                    async for picture in arriving:
                        if began is None:
                            if view is not None and view.kind != "view":
                                # A ring took the place of the view.
                                break
                            if sound is not None and tap is None:
                                peer = await sound() if callable(sound) else sound
                                tap = peer.tap()
                                listening = asyncio.ensure_future(listen())
                            if view is not None:
                                if settled is None:
                                    settled = clock() + VIEW_START_SECONDS
                                if clock() < settled or not starts_picture_group(
                                    picture
                                ):
                                    continue
                            began = clock()
                            started = datetime.now(UTC).timestamp()
                            limit.reschedule(began + seconds)
                        arrivals.append((clock(), picture))
            except TimeoutError:
                # The recording is complete, or no picture ever came.
                pass
            except StationError:
                arrivals.clear()
    finally:
        if listening is not None:
            listening.cancel()
            await asyncio.gather(listening, return_exceptions=True)
        if tap is not None:
            tap.stop()
    if not arrivals or began is None:
        raise files.failed("ring_capture_failed")
    # Only now is it known which picture was held up least.
    taken = [(taken_at(picture, at), picture) for at, picture in arrivals]
    first = min(taken[0][0], began)
    recording.lead = began - first
    recording.seconds = recording.lead + seconds
    recording.pictures = [(max(0, at - first), picture) for at, picture in taken]
    recording.sound = [(at - first, frame) for at, frame in recording.sound]
    return recording, started


def _save(recording, target, root, metadata):
    """Write clip, sound, frames and metadata; a failed run leaves nothing behind.

    The clip appears under its name only when it is complete. Runs in an
    executor, also to its end when the caller stops waiting.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    work_dir = files.prepare_workspace(root, metadata["capture_id"])
    partial = target.with_name(f".{target.name}.{metadata['capture_id']}.tmp")
    try:
        samples = join_sound(
            [s for s in recording.sound if s[0] < recording.seconds],
            recording.seconds,
            sync=recording.sync,
        )
        mux(partial, recording.pictures, samples)
        metadata = {**metadata, "metadata_path": str(work_dir / files.METADATA_NAME)}
        if samples is not None:
            wav = work_dir / files.WAV_NAME
            write_wav(wav, samples)
            metadata["raw_wav_path"] = str(wav)
        metadata["frames"] = [
            str(path)
            for path in write_frames(work_dir, recording.pictures, recording.lead)
        ]
        write_metadata(work_dir / files.METADATA_NAME, metadata)
        partial.replace(target)
    except BaseException:
        partial.unlink(missing_ok=True)
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    files.publish_latest(root, work_dir)
    return metadata


def join_sound(sound, seconds, *, sync=False):
    """The frames as one run of mono 48 kHz samples, gaps filled with silence."""
    import numpy as np
    from av.audio.resampler import AudioResampler

    if not sound:
        return None
    resampler = AudioResampler(format="s16", layout="mono", rate=SOUND_RATE)
    parts, length = [], 0
    for at, frame in sound:
        missing = int(at * SOUND_RATE) - length
        if missing > (1 if sync else GAP_SECONDS * SOUND_RATE):
            parts.append(np.zeros(missing, dtype=np.int16))
            length += missing
        frame.pts = None
        for part in resampler.resample(frame):
            samples = part.to_ndarray().reshape(-1)
            parts.append(samples)
            length += len(samples)
    return np.concatenate(parts)[: int(seconds * SOUND_RATE)]


def _sound_frames(samples, size):
    from av import AudioFrame

    for at in range(0, len(samples), size):
        frame = AudioFrame.from_ndarray(
            samples[None, at : at + size], format="s16", layout="mono"
        )
        frame.sample_rate = SOUND_RATE
        frame.pts = at
        frame.time_base = Fraction(1, SOUND_RATE)
        yield frame


def mux(path, pictures, samples):
    """Write an MP4 of the station's own H.264 pictures, with the sound as AAC."""
    import av

    base = Fraction(1, VIDEO_RATE)
    # The stream's parameters are read from its first picture.
    with (
        av.open(BytesIO(pictures[0][1]), format="h264") as first,
        av.open(
            str(path), "w", format="mp4", options={"movflags": "+faststart"}
        ) as container,
    ):
        video = container.add_stream_from_template(first.streams.video[0])
        video.time_base = base
        audio = None
        if samples is not None:
            audio = container.add_stream("aac", rate=SOUND_RATE)
            audio.codec_context.layout = "mono"
            audio.codec_context.bit_rate = 64000
        last = -1
        packets = []
        for at, picture in pictures:
            last = max(last + 1, int(at * VIDEO_RATE))
            packets.append((last, picture))
        for index, (pts, picture) in enumerate(packets):
            packet = av.Packet(picture)
            packet.stream = video
            packet.time_base = base
            packet.pts = packet.dts = pts
            following = (
                packets[index + 1][0] if index + 1 < len(packets) else pts + 3600
            )
            packet.duration = following - pts
            packet.is_keyframe = is_key(picture)
            container.mux(packet)
        if audio is not None:
            for frame in _sound_frames(samples, 1024):
                container.mux(audio.encode(frame))
            container.mux(audio.encode(None))


def is_key(picture):
    """Whether this picture has an IDR slice, where a player can jump to."""
    return has_unit(picture, (5,))


def write_wav(path, samples):
    """The sound as speech-to-text takes it: 16 kHz mono 16-bit."""
    from av.audio.resampler import AudioResampler

    resampler = AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        for frame in (*_sound_frames(samples, 1024), None):
            for part in resampler.resample(frame):
                wav.writeframes(part.to_ndarray().tobytes())


def frame_times(duration):
    """Early, middle and late in the clip, as the C300X takes its stills."""
    first = FRAME_START_SECONDS if duration > FRAME_START_SECONDS else duration / 2
    last = max(first, duration - FRAME_END_MARGIN_SECONDS)
    return first, first + (last - first) / 2, last


def write_frames(work_dir, pictures, lead=0):
    """Three stills of the clip after its lead, for automations that look at it."""
    import av

    times = [lead + at for at in frame_times(max(0, pictures[-1][0] - lead))]
    wanted = list(zip(times, files.FRAME_NAMES, strict=True))
    decoder = av.CodecContext.create("h264", "r")
    decoder.thread_count = 1
    written = []
    shown = None

    def write():
        path = work_dir / wanted.pop(0)[1]
        shown.to_image().save(path, format="JPEG", quality=JPEG_QUALITY)
        written.append(path)

    for at, picture in pictures:
        for frame in decoder.decode(av.Packet(picture)):
            shown = frame
        while wanted and at >= wanted[0][0] and shown is not None:
            write()
    for frame in decoder.decode(None):
        shown = frame
    if shown is None:
        raise ValueError("no decodable picture")
    while wanted:
        write()
    return written
