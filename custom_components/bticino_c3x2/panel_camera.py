"""One visible panel view. Keep camera credentials and demuxing on HA."""

import asyncio
import hashlib
import io
import logging
import re
from contextlib import AsyncExitStack, aclosing
from fractions import Fraction
from importlib import import_module
from threading import Event
from time import monotonic
from typing import NamedTuple
from urllib.parse import urlsplit

import av
import probatio as vol
from homeassistant.components import camera
from homeassistant.components import image as ha_image
from homeassistant.components.camera.const import StreamType
from homeassistant.const import CONF_VERIFY_SSL
from homeassistant.core import valid_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    ObjectSelector,
    ObjectSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
)
from PIL import Image, ImageOps

from . import panel_hls, panel_jobs
from .api import DOMAIN
from .capture_files import open_clip_file
from .device_installer import check_station
from .media_player import PLAY, speaker_idle
from .panel_sound import (
    DEFAULT_LEVEL,
    GAIN,
    LiveSound,
    Samples,
    packed_samples,
    resampler,
    valid_level,
)
from .panel_sound import store as sound_store
from .panel_talk import Line, LiveTalk, two_way
from .panel_visitors import Visitors
from .picture_clock import VIDEO_RATE, Pace, PictureClock

OPTION = "panel_camera_settings"
MODES = ("auto", "still", "stream")
# The waits before a view that failed with speech is opened again without it.
LISTEN_RETRY_SECONDS = (1, 2, 4)
# How long smoothed live pictures wait for their turn.
SMOOTH_SECONDS = 0.15
# Numeric reasons for the panel's E frame. Never send provider text or URLs.
LIVE_ERRORS = {
    "no_stream_source": 1,
    "unsupported_resolution": 2,
    "unsupported_codec": 3,
    "no_video_track": 4,
    "timeout": 5,
    "connection_closed": 6,
    "provider_error": 7,
    "stream_ended": 8,
}

_LOGGER = logging.getLogger(__name__)


class CameraClosed(ConnectionError):
    """The provider ended the session. Only known reason codes enter diagnostics."""

    def __init__(self, reason):
        self.reason = (
            reason
            if reason
            in (
                "doorbell_media_closed",
                "doorbell_video_stopped",
                "view_taken_over",
                "agent_idle_reconcile",
                "view_unit_retry_wait",
                "no_stream_source",
                "no_video_track",
                "unsupported_codec",
                "unsupported_resolution",
            )
            else "provider_closed"
        )
        super().__init__(self.reason)


def fields(shown):
    devices = EntitySelector(EntitySelectorConfig(domain="camera"))
    return {
        vol.Optional(OPTION, default=shown.get(OPTION, {})): ObjectSelector(
            ObjectSelectorConfig(
                translation_key=OPTION,
                fields={
                    "interval": {
                        "selector": NumberSelector(
                            NumberSelectorConfig(
                                min=0,
                                max=120,
                                step=5,
                                mode=NumberSelectorMode.BOX,
                                unit_of_measurement="s",
                            )
                        ),
                        "default": 0,
                    },
                    "mode": {
                        "selector": SelectSelector(
                            SelectSelectorConfig(
                                options=list(MODES), translation_key="panel_playback"
                            )
                        ),
                        "default": "auto",
                    },
                    "primary": {"selector": devices},
                    "alternate": {"selector": devices},
                    "smooth": {"selector": BooleanSelector(), "default": False},
                    "muted": {"selector": BooleanSelector(), "default": False},
                },
            )
        )
    }


def validate(settings):
    if not isinstance(settings, dict) or settings.keys() - {
        "mode",
        "interval",
        "primary",
        "alternate",
        "smooth",
        "muted",
    }:
        raise ValueError
    if any(type(settings.get(k, False)) is not bool for k in ("smooth", "muted")):
        raise ValueError
    interval = settings.get("interval", 0)
    if (
        type(interval) not in (int, float)
        or not 0 <= interval <= 120
        or interval % 5
        or settings.get("mode", "auto") not in MODES
    ):
        raise ValueError
    pair = [settings.get(k) for k in ("primary", "alternate")]
    if any(pair) and (
        not all(
            isinstance(k, str) and k.startswith("camera.") and valid_entity_id(k)
            for k in pair
        )
        or pair[0] == pair[1]
    ):
        raise ValueError
    return dict(settings)


def packet(index, codec, width, height, payload, ratio=0):
    if len(payload) > 2_097_152:
        raise ValueError
    return (
        f"%{index} {codec} {width} {height} {ratio} {len(payload)}\n".encode() + payload
    )


def still(index, data, expanded):
    """Send a still as baseline JPEG. The panel decodes it to its own size."""
    with Image.open(io.BytesIO(data)) as image:
        if image.width * image.height > 16_777_216:
            raise ValueError
        image.thumbnail((960, 540) if expanded else (400, 180))
        rgb = ImageOps.exif_transpose(image).convert("RGB")
    with io.BytesIO() as jpeg:
        rgb.save(jpeg, "JPEG", quality=78)
        return packet(index, "P", rgb.width, rgb.height, jpeg.getvalue())


def changed_still(index, content, expanded, previous):
    """Keep only a fingerprint for each currently visible still."""
    digest = hashlib.sha256(content).digest()
    return digest, None if digest == previous else still(index, content, expanded)


def _native_size(w, h):
    return 16 <= w <= 1920 and 16 <= h <= 1088


def dimensions(w, h, aspect, *, resize=False):
    if not (16 <= w <= 4096 and 16 <= h <= 4096 and w * h <= 4096 * 2160):
        raise ValueError
    if not resize and not _native_size(w, h):
        raise ValueError
    scale = min(1.0, 704 / w, 400 / h)
    width, height = (max(16, round(x * scale / 16) * 16) for x in (w, h))
    ratio = float(aspect or w / h)
    if not 0.1 <= ratio <= 10:
        raise ValueError
    return width, height, ratio


def _decoder_headers(codec, extra, picture):
    """Supply Annex B parameter sets advertised separately by an RTSP server."""
    if not extra or not extra.startswith((b"\x00\x00\x01", b"\x00\x00\x00\x01")):
        return b""
    required = (7, 8) if codec == "H" else (32, 33, 34)

    def headers(data):
        result = {}
        for nal in re.split(rb"\x00\x00\x00?\x01", data)[1:]:
            if not nal:
                continue
            kind = nal[0] & 31 if codec == "H" else (nal[0] >> 1) & 63
            if kind not in required:
                break
            result[kind] = nal
        return result

    advertised = headers(extra)
    present = headers(picture)
    if not advertised or all(k in present for k in required):
        return b""
    return b"".join(
        b"\x00\x00\x00\x01" + advertised[k]
        for k in required
        if k in advertised and k not in present
    )


def _scaled(frame, index, width, height, ratio):
    """One decoded picture of a feed too large to pass on, as a JPEG."""
    rgb = frame.reformat(width=width, height=height, format="rgb24")
    with io.BytesIO() as data:
        rgb.to_image().save(data, "JPEG", quality=78)
        return packet(index, "J", width, height, data.getvalue(), round(ratio * 10000))


def demux(source, index, stop, *, verify_ssl=True, resize=False, sound=None):
    """Forward compressed video directly unless a high-resolution feed needs scaling.

    With a listener, the first sound track comes along as speaker samples,
    also beside scaled pictures.
    """
    scheme = urlsplit(source).scheme.lower()
    if scheme not in ("http", "https", "rtsp", "rtsps", "rtmp", "rtmps"):
        raise ValueError
    options = {"protocol_whitelist": "tcp,tls,rtp,udp,http,https,rtmp,rtmps,crypto"}
    if scheme.startswith("rtsp"):
        options["rtsp_transport"] = "tcp"
        # Limit the initial burst of buffered audio and video during RTSP probing.
        options["analyzeduration"] = "100000"
        if sound is None:
            options["allowed_media_types"] = "video"
    if scheme == "rtsps":
        options["tls_verify"] = "0" if verify_ssl is False else "1"
    if scheme in ("http", "https"):
        options["analyzeduration"] = "1500000"
    with av.open(
        source,
        options=options,
        timeout=(6, 5) if scheme in ("http", "https") else (4, 3),
    ) as container:
        clock = PictureClock()
        for part, chunk in _packets(container, index, stop, resize, sound=sound):
            if part is None or isinstance(chunk, Samples):
                yield chunk
                continue
            stamp = part.dts
            yield clock.picture(
                chunk,
                None
                if stamp is None or not part.time_base
                else round(float(stamp * part.time_base) * VIDEO_RATE),
                monotonic(),
            )


class _Timing(NamedTuple):
    """When a forwarded picture belongs, read before the packet is filtered."""

    pts: int | None
    dts: int | None
    time_base: Fraction | None


def _packets(
    container, index, stop, resize, *, recorded=False, sound=None, continuation=False
):
    if not container.streams.video:
        raise CameraClosed("no_video_track")
    track = container.streams.video[0]
    codec = {"h264": "H", "hevc": "V", "mjpeg": "J"}.get(track.codec_context.name)
    if not codec and track.codec_context.name not in (
        "vp8",
        "vp9",
        "av1",
        "mpeg4",
        "mpeg2video",
    ):
        raise CameraClosed("unsupported_codec")
    w, h = track.codec_context.width, track.codec_context.height
    try:
        width, height, ratio = dimensions(
            w, h, track.display_aspect_ratio, resize=resize
        )
    except ValueError:
        raise CameraClosed("unsupported_resolution") from None
    scale = not codec or not _native_size(w, h)
    if scale:
        # Bound the output rate and keep only the current frame in the executor.
        track.codec_context.thread_count = 2
        due = 0.0
    bsf = (
        None
        if scale or codec == "J"
        else av.BitStreamFilterContext(track.codec_context.name + "_mp4toannexb", track)
    )
    started = continuation
    audio = container.streams.audio[:1] if recorded or sound is not None else []
    # A recorded visit has its fixed level. A live view's slider sets its own.
    level = GAIN if recorded else 1
    pcm = resampler() if audio else None
    if audio and recorded:
        yield None, None
    heard = False
    for compressed in container.demux(track, *audio):
        if stop.is_set():
            break
        if audio and compressed.stream == audio[0]:
            if sound is not None and not sound.listening:
                # Undecoded while muted. Its presence alone offers the button.
                if not heard and compressed.size:
                    heard = True
                    yield None, Samples()
                continue
            try:
                for frame in compressed.decode():
                    for samples in pcm.resample(frame):
                        if samples.pts is not None:
                            yield samples, packed_samples(samples, level)
            except av.error.FFmpegError:
                continue
            continue
        if scale:
            for frame in compressed.decode():
                now = monotonic()
                if now >= due:
                    due = now + 0.1
                    yield compressed, _scaled(frame, index, width, height, ratio)
            continue
        if not compressed.size or not (
            started or compressed.is_keyframe or codec == "J"
        ):
            continue
        # Some PyAV releases empty the packet the filter took: keep its timing.
        timing = _Timing(compressed.pts, compressed.dts, compressed.time_base)
        for part in bsf.filter(compressed) if bsf else [compressed]:
            if part.size:
                data = memoryview(part)
                if not started and codec != "J":
                    headers = _decoder_headers(
                        codec, track.codec_context.extradata, data
                    )
                    if headers:
                        data = headers + data
                started = True
                yield (
                    timing,
                    packet(index, codec, width, height, data, round(ratio * 10000)),
                )


def _recorded(hass, clip, index, stop):
    with open_clip_file(hass, clip) as source:
        if source is None:
            raise ValueError
        with av.open(source, format="mp4", options={"enable_drefs": "0"}) as container:
            for part, chunk in _packets(container, index, stop, False, recorded=True):
                if part is None:
                    yield None, True, None
                    continue
                audio = isinstance(part, av.AudioFrame)
                stamp = part.pts if audio or part.dts is None else part.dts
                if stamp is None or not part.time_base:
                    raise ValueError
                yield float(stamp * part.time_base), audio, chunk


def remote_station(hass, panel_entry, row):
    """Only a different, identified station can supply live video to this panel."""
    if (
        row.platform != DOMAIN
        or not getattr(row, "config_entry_id", None)
        or not getattr(panel_entry, "entry_id", None)
        or row.config_entry_id == panel_entry.entry_id
    ):
        return False
    source = hass.config_entries.async_get_entry(row.config_entry_id)
    return bool(
        source
        and source.domain == row.platform
        and source.unique_id
        and panel_entry.unique_id
        and source.unique_id != panel_entry.unique_id
    )


class CameraView:
    def __init__(self, hass, entry, writer):
        self.hass = hass
        self.entry = entry
        self.writer = writer
        self.visitors = Visitors(entry)
        self.settings = validate(entry.options.get(OPTION, {}))
        self.delay = SMOOTH_SECONDS if self.settings.get("smooth") else 0.0
        # The speaker button's choice lasts for this panel window.
        self.muted = bool(self.settings.get("muted"))
        # The slider's level outlasts the window. HA keeps it.
        self.level = DEFAULT_LEVEL
        self._levels = None
        self._restoring = asyncio.Lock()
        self.sound = None
        self.talk = None
        self._pace = None
        self.task = None
        self.jobs = set()
        self.lock = asyncio.Lock()
        self.failed = asyncio.Event()
        self.report = None
        self.on_start = None

    def ended(self, reason):
        if self.report and "end" not in self.report:
            self.report.update(end=reason, seconds=round(monotonic() - self.started, 2))

    def decoder_failed(self, reason=""):
        if reason in {
            "start",
            "memory",
            "read",
            "write",
            "eof",
            "stall",
            "short",
            "queue",
            "format",
        }:
            self.ended(f"decoder_{reason}")
        else:
            self.ended("decoder_failed")
        self.failed.set()

    def select(self, visible, expanded, *, play=False):
        keys = {
            i: key
            for i, key in visible.items()
            if key.startswith(("camera.", "image.", "_visit"))
        }
        if self.task:
            if not self.task.cancelling():
                self.task.cancel()
            self.task = None
        if expanded < 0:
            keys = {i: k for i, k in keys.items() if self.preview_allowed(k)}
        if keys:
            self.task = panel_jobs.start(self.jobs, self.run(keys, expanded, play))

    async def close(self):
        self.select({}, -1)
        await asyncio.gather(*self.jobs, return_exceptions=True)

    def platform(self, key):
        row = er.async_get(self.hass).async_get(key)
        return row.platform if row else None

    def preview_allowed(self, key):
        """Skip unsupported previews before allocating a polling task."""
        if not key.startswith("camera."):
            return True
        platform = self.platform(key)
        if platform == DOMAIN:
            return False
        if platform == "bticino_c300x":
            return self.cached_preview(key)
        return platform == "unifiprotect" or bool(self.settings.get("interval"))

    def cached_preview(self, key):
        if self.platform(key) != "bticino_c300x":
            return False
        row = er.async_get(self.hass).async_get(key)
        return bool(row and row.translation_key == "doorbell_camera")

    async def send(self, data):
        if asyncio.current_task() is not self.task:
            raise asyncio.CancelledError
        self.writer.write(data)
        await self.writer.drain()
        if self.report and data[:8].partition(b" ")[2][:1] in (b"H", b"V", b"J"):
            self.report["packets_forwarded"] += 1

    async def pace(self, picture):
        """Hold a live picture until it is due, when smoothing is on."""
        due = self._pace.due(picture) if self._pace else None
        if due is not None and 0 < (wait := due - monotonic()) <= 1:
            await asyncio.sleep(wait)

    async def restore(self):
        """Take up the volume the slider was last left at, once per window."""
        async with self._restoring:
            if self._levels is not None:
                return
            levels = sound_store(self.hass, self.entry)
            saved = await levels.async_load()
            self._levels = levels
            level = saved.get("level") if isinstance(saved, dict) else None
            if valid_level(level) and level:
                self.level = level

    def remember(self, level):
        if level != self.level:
            self.level = level
            if self._levels is not None:
                self._levels.async_delay_save(lambda: {"level": self.level}, 1)

    def control(self, message):
        """A line of the panel's speaker button, volume slider or microphone button."""
        kind, *parts = message.split()
        if not all(part.isdecimal() and len(part) <= 3 for part in parts):
            return
        if kind == "T":
            if len(parts) == 2 and parts[1] in ("0", "1"):
                self.speak(int(parts[0]), parts[1] == "1")
        elif len(parts) == 2 and parts[1] in ("0", "1"):
            self.listen(int(parts[0]), parts[1] == "1")
        elif len(parts) == 3 and int(parts[1]) <= 100 and parts[2] in ("0", "1"):
            self.volume(int(parts[0]), int(parts[1]), parts[2] == "1")

    def listen(self, index, on):
        """The panel's speaker button, for the live view it belongs to."""
        sound = self.sound
        if sound is not None and sound.index == index and sound.present:
            self.muted = not on
            sound.mute(not on)

    def volume(self, index, level, final):
        """The panel's volume slider, for the live view it belongs to."""
        sound = self.sound
        if sound is not None and sound.index == index and sound.present:
            sound.volume(level, final)

    def speak(self, index, on):
        """The panel's microphone button, for the live view it belongs to."""
        talk = self.talk
        if talk is not None and talk.index == index:
            talk.ask(on)

    def remote(self, key):
        if self.platform(key) != DOMAIN or not getattr(self.entry, "entry_id", None):
            return False
        row = er.async_get(self.hass).async_get(key)
        return bool(row and remote_station(self.hass, self.entry, row))

    async def station_video(self, index, key, sound=None):
        entity = camera.get_camera_from_entity_id(self.hass, key)
        row = er.async_get(self.hass).async_get(key)
        if (
            not row
            or not remote_station(self.hass, self.entry, row)
            or entity.entry
            is not self.hass.config_entries.async_get_entry(row.config_entry_id)
        ):
            raise ValueError("Station camera changed")
        provider = await self.hass.async_add_executor_job(
            import_module, f"{__package__}.panel_rtc"
        )
        start = provider._Start()
        size = None
        async with aclosing(
            entity.panel_pictures(self.entry, sound, self.talk)
        ) as pictures:
            async with asyncio.timeout(15) as deadline:
                async for data in pictures:
                    if self.failed.is_set():
                        return
                    taken = data
                    if size is None:
                        picture = await asyncio.to_thread(start.picture, data)
                        if picture is None:
                            continue
                        size, data = picture
                    w, h, aspect = size
                    await self.pace(taken)
                    await self.send(
                        packet(index, "H", w, h, data, round(aspect * 10000))
                    )
                    deadline.reschedule(asyncio.get_running_loop().time() + 6)

    def _protect_sources(self, key, source):
        """Read active tiers from the selected Protect camera without enabling entities."""
        entity = camera.get_camera_from_entity_id(self.hass, key)
        if (
            getattr(entity, "_is_package", None) is not False
            or getattr(entity, "_disable_stream", None) is not False
        ):
            return
        camera_id = getattr(getattr(entity, "_public", None), "id", None)
        get_streams = getattr(getattr(entity, "data", None), "get_rtsps_streams", None)
        if not camera_id or not callable(get_streams):
            return
        streams = get_streams(camera_id)
        if not streams:
            return
        quality = getattr(entity, "_quality", None)
        active = streams.get_active_stream_qualities()
        original = urlsplit(source)
        seen = {source}
        for name in ("LOW", "MEDIUM"):
            tier = getattr(type(quality), name, None)
            if tier is None or tier == quality or tier not in active:
                continue
            url = streams.get_stream_url(tier, srtp=False)
            if not url or url in seen:
                continue
            address = urlsplit(url)
            if (
                address.scheme in ("rtsp", "rtsps")
                and address.scheme == original.scheme
                and address.hostname
                and address.hostname == original.hostname
            ):
                seen.add(url)
                yield url

    def _protect_substream(self, key):
        """Use only enabled main-lens streams on the same Protect camera."""
        registry = er.async_get(self.hass)
        row = registry.async_get(key)
        if not row or not row.device_id or not row.config_entry_id:
            return None
        original = camera.get_camera_from_entity_id(self.hass, key)
        if getattr(original, "_is_package", None) is not False:
            return None
        candidates = []
        for other in er.async_entries_for_device(registry, row.device_id):
            if (
                other.entity_id == key
                or other.platform != "unifiprotect"
                or other.device_id != row.device_id
                or other.config_entry_id != row.config_entry_id
                or other.domain != "camera"
                or other.disabled_by is not None
            ):
                continue
            state = self.hass.states.get(other.entity_id)
            if not state or state.state in ("unavailable", "unknown"):
                continue
            attrs = state.attributes
            w, h = attrs.get("width"), attrs.get("height")
            if not (type(w) is int and type(h) is int and _native_size(w, h)):
                continue
            if not (
                attrs.get("supported_features", 0) & camera.CameraEntityFeature.STREAM
            ):
                continue
            entity = camera.get_camera_from_entity_id(self.hass, other.entity_id)
            if getattr(entity, "_is_package", None) is False:
                candidates.append((abs(w - 704), other.entity_id))
        return min(candidates)[1] if candidates else None

    def _lower_streams(self, key):
        """Other enabled stream entities of the same camera device.

        Integrations that offer several qualities of one camera list them as
        entities of one device. Which of them fits is only known once opened.
        """
        registry = er.async_get(self.hass)
        row = registry.async_get(key)
        if not row or not row.device_id or not row.config_entry_id:
            return []
        found = []
        for other in er.async_entries_for_device(registry, row.device_id):
            if (
                other.entity_id == key
                or other.domain != "camera"
                or other.platform != row.platform
                or other.device_id != row.device_id
                or other.config_entry_id != row.config_entry_id
                or other.disabled_by is not None
            ):
                continue
            state = self.hass.states.get(other.entity_id)
            if (
                state
                and state.state not in ("unavailable", "unknown")
                and state.attributes.get("supported_features", 0)
                & camera.CameraEntityFeature.STREAM
            ):
                found.append(other.entity_id)
        return sorted(found)

    async def stream(self, index, key):
        """One live view: its pictures, and its sound while the speaker is free."""
        self._pace = Pace(self.delay)
        sound = self.sound = LiveSound(self, index)
        talk = self.talk = LiveTalk(self, index)
        try:
            await self._stream(index, key, sound)
        finally:
            if self.talk is talk:
                self.talk = None
            await talk.close()
            if self.sound is sound:
                self.sound = None
            await sound.close()

    async def _listen_only(self, provider, entity, index, sound, error):
        """Open the view again without speech, once the camera is free for it."""
        shown = False

        async def send(data):
            nonlocal shown
            shown = True
            await self.send(data)

        for wait in LISTEN_RETRY_SECONDS:
            await asyncio.sleep(wait)
            if self.failed.is_set():
                return
            try:
                await provider.receive(
                    entity, index, send, self.failed, pace=self.pace, sound=sound
                )
                return
            except (ConnectionError, TimeoutError) as err:
                # A view that ran has ended in its own right.
                if shown or getattr(err, "reason", None) == "view_taken_over":
                    raise
                error = err
        raise error

    async def _stream(self, index, key, sound):
        platform = self.platform(key)
        if platform == DOMAIN:
            await self.station_video(index, key, sound)
            return
        if platform == "bticino_c300x":
            provider = await self.hass.async_add_executor_job(
                import_module, f"{__package__}.panel_rtc"
            )
            entity = camera.get_camera_from_entity_id(self.hass, key)
            talk = self.talk
            line = Line(talk) if talk is not None and two_way(entity) else None
            try:
                await provider.receive(
                    entity,
                    index,
                    self.send,
                    self.failed,
                    pace=self.pace,
                    sound=sound,
                    talk=line,
                )
            except (ConnectionError, TimeoutError) as err:
                # Speech must never cost the picture. A view that failed
                # before its first picture with speech offered, or while the
                # microphone was open, is shown again without it.
                if (
                    line is None
                    or not (line.cut or not line.shown)
                    or getattr(err, "reason", None) == "view_taken_over"
                ):
                    raise
                await self._listen_only(provider, entity, index, sound, err)
            return
        entity = camera.get_camera_from_entity_id(self.hass, key)
        capabilities = getattr(entity, "camera_capabilities", None)
        types = getattr(capabilities, "frontend_stream_types", ())
        rtc = StreamType.WEB_RTC in types
        hls = StreamType.HLS in types and "stream" in self.hass.config.components
        speech = rtc and two_way(entity) and self.talk is not None
        direct = platform == "generic" and callable(
            getattr(entity, "stream_source", None)
        )
        prefer_rtc = rtc and (speech or (not hls and not direct))

        async def receive(talking):
            if self.report is not None:
                self.report["transport"] = "webrtc"
            provider = await self.hass.async_add_executor_job(
                import_module, f"{__package__}.panel_rtc"
            )
            line = Line(self.talk) if talking else None
            await provider.receive(
                entity,
                index,
                self.send,
                self.failed,
                pace=self.pace,
                sound=sound,
                talk=line,
                generic=True,
            )

        def ended():
            return self.failed.is_set() or bool(
                self.report and self.report["packets_forwarded"]
            )

        if prefer_rtc:
            try:
                return await receive(speech)
            except (
                HomeAssistantError,
                ConnectionError,
                TimeoutError,
                ValueError,
            ) as err:
                if ended() or isinstance(err, CameraClosed):
                    raise
                if not hls:
                    if speech:
                        return await receive(False)
                    raise
        errors = (HomeAssistantError, OSError, ValueError, av.error.FFmpegError)
        shared = hls and platform != "unifiprotect" and entity.stream
        if shared and "hls" in shared.outputs():
            try:
                return await panel_hls.play(self, shared, index, sound)
            except errors:
                if ended():
                    raise
                # Do not subscribe to the same stalled output twice.
                hls = False
        try:
            return await self._source(index, key, sound, entity if hls else None)
        except errors:
            if ended() or not rtc or prefer_rtc:
                raise
            return await receive(False)

    async def _source(self, index, key, sound, hls_entity):
        # Allow provider warmup before its own RTSP readiness deadline.
        async with asyncio.timeout(15):
            source = await camera.async_get_stream_source(self.hass, key)
        if hls_entity and panel_hls.use_provider(hls_entity, source):
            try:
                async with asyncio.timeout(15):
                    stream = await hls_entity.async_create_stream()
                if stream:
                    return await panel_hls.play(self, stream, index, sound)
            except (HomeAssistantError, OSError, ValueError, av.error.FFmpegError):
                if (
                    not source
                    or self.failed.is_set()
                    or (self.report and self.report["packets_forwarded"])
                ):
                    raise
        if self.report is not None:
            self.report["transport"] = "direct"
        if not source:
            raise CameraClosed("no_stream_source")
        protect = self.platform(key) == "unifiprotect"
        automatic = self.settings.get(
            "mode", "auto"
        ) == "auto" and key != self.settings.get("alternate")
        lower = self._lower_streams(key) if automatic and not protect else []
        if not automatic or not (protect or lower):
            await self._forward(index, key, source, resize=True, sound=sound)
            return

        async def forward(candidate, url):
            try:
                await self._forward(index, candidate, url, sound=sound)
            except CameraClosed as err:
                if err.reason != "unsupported_resolution" or (
                    self.report and self.report["packets_forwarded"]
                ):
                    raise
                return False
            return True

        # A stream that fits is passed on as it is. Scaling is the last resort.
        if await forward(key, source):
            return
        seen = {source}
        if protect:
            for url in self._protect_sources(key, source):
                seen.add(url)
                if self.report is not None:
                    self.report["substream"] = True
                if await forward(key, url):
                    return
            alternate = self._protect_substream(key)
            lower = [alternate] if alternate else []
        for candidate in lower:
            async with asyncio.timeout(15):
                url = await camera.async_get_stream_source(self.hass, candidate)
            if url and url not in seen:
                seen.add(url)
                if self.report is not None:
                    self.report["substream"] = True
                if await forward(candidate, url):
                    return
        if self.report is not None:
            self.report.pop("substream", None)
            self.report["resize_fallback"] = True
        await self._forward(index, key, source, resize=True, sound=sound)

    async def _forward(self, index, key, source, *, resize=False, sound=None):
        stop = Event()
        verify = True
        if urlsplit(source).scheme.lower() == "rtsps":
            entity = camera.get_camera_from_entity_id(self.hass, key)
            verify = entity.stream_options.get(CONF_VERIFY_SSL, True)
        iterator = demux(
            source, index, stop, verify_ssl=verify, resize=resize, sound=sound
        )
        pending = None

        async def pictures():
            nonlocal pending
            while not self.failed.is_set():
                pending = self.hass.async_add_executor_job(next, iterator, None)
                async with asyncio.timeout(9):
                    chunk = await asyncio.shield(pending)
                if chunk is None or self.failed.is_set():
                    return
                if isinstance(chunk, Samples):
                    sound.offer(chunk)
                else:
                    yield chunk

        async def fill(held, stream):
            try:
                async for chunk in stream:
                    await held.put(chunk)
                await held.put(None)
            except Exception as err:  # noqa: BLE001 - raised again by the view
                await held.put(err)

        try:
            async with aclosing(pictures()) as stream:
                if not self.delay:
                    async for chunk in stream:
                        await self.send(chunk)
                    return
                held = asyncio.Queue(maxsize=64)
                reader = asyncio.create_task(fill(held, stream))
                try:
                    while (chunk := await held.get()) is not None:
                        if isinstance(chunk, Exception):
                            raise chunk
                        await self.pace(chunk)
                        await self.send(chunk)
                finally:
                    stop.set()
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)
        finally:
            stop.set()
            if pending is not None:
                await asyncio.gather(pending, return_exceptions=True)
            await self.hass.async_add_executor_job(iterator.close)

    async def _speaker(self, stack, command=PLAY):
        panel = self.entry.runtime_data.smart_home
        if not panel or not speaker_idle(self.entry):
            return None
        try:
            async with asyncio.timeout(3):
                ssh = await stack.enter_async_context(panel.ssh.acquire())
                await check_station(ssh, self.entry.unique_id, guard=False)
                if speaker_idle(self.entry):
                    return await stack.enter_async_context(
                        ssh.create_process(command, encoding=None)
                    )
        except Exception as err:  # noqa: BLE001 - a busy speaker must not stop video
            _LOGGER.debug("Visitor speaker unavailable (%s)", type(err).__name__)
        return None

    async def _play(self, index):
        async with AsyncExitStack() as stack:
            await self._play_recording(index, stack)

    async def _play_recording(self, index, stack):
        clip = self.visitors.recording(index)
        stop = Event()
        frames = _recorded(self.hass, clip, index, stop)
        pending = origin = None
        success = shown = False
        speaker = None
        try:
            while clip and not self.failed.is_set():
                pending = self.hass.async_add_executor_job(next, frames, None)
                frame = await asyncio.shield(pending)
                if frame is None:
                    if shown:
                        if speaker and speaker.exit_status is None:
                            speaker.stdin.write_eof()
                        await asyncio.sleep(0.25)
                        success = not self.failed.is_set()
                    break
                stamp, audio, data = frame
                if stamp is None:
                    speaker = await self._speaker(stack)
                    continue
                if audio and not speaker:
                    continue
                now = monotonic()
                if origin is None:
                    origin = now - stamp
                delay = origin + stamp - now
                if delay > 5:
                    break
                if delay > 0:
                    await asyncio.sleep(delay)
                if self.failed.is_set() or self.visitors.recording(index) != clip:
                    break
                if audio:
                    if not speaker_idle(self.entry):
                        break
                    if speaker.exit_status is None:
                        try:
                            speaker.stdin.write(data)
                            async with asyncio.timeout(0.3):
                                await speaker.stdin.drain()
                        except (OSError, TimeoutError):
                            if speaker.exit_status is None:
                                speaker.terminate()
                            speaker = None
                else:
                    await self.send(data)
                    shown = True
        except (ValueError, OSError, av.error.FFmpegError):
            pass
        finally:
            stop.set()
            if speaker and speaker.exit_status is None:
                speaker.terminate()
            if pending is not None:
                await asyncio.gather(pending, return_exceptions=True)
            await self.hass.async_add_executor_job(frames.close)
        await self.send(f"CLIP_END {index} {int(success)}\n".encode())

    async def run(self, keys, expanded, play=False):
        try:
            if expanded < 0 and not next(iter(keys.values())).startswith("_visit"):
                await asyncio.sleep(panel_jobs.PAGE_SETTLE_SECONDS)
            async with self.lock:
                self.report = None
                self.failed.clear()
                if play and expanded in keys and keys[expanded].startswith("_visit"):
                    await self._play(expanded)
                else:
                    await self._run(keys, expanded)
        except Exception as err:  # noqa: BLE001 - isolate camera provider failures
            _LOGGER.debug("Panel camera closed (%s)", type(err).__name__)

    async def _thumbnail(self, index, key, expanded, previous):
        """Release the source image before awaiting a write or the next poll."""
        if key.startswith("image."):
            content = (
                await ha_image.async_get_image(self.hass, key, timeout=4)
            ).content
        else:
            content = (
                await camera.async_get_image(
                    self.hass, key, timeout=4, width=960 if expanded else 400
                )
            ).content
        return await self.hass.async_add_executor_job(
            changed_still, index, content, expanded, previous
        )

    async def _run(self, keys, expanded):
        live = expanded >= 0
        if next(iter(keys.values())).startswith("_visit"):
            for index in keys:
                key = self.visitors.photo_key(index)
                if not live and key in self.visitors.sent:
                    continue
                data = await self.visitors.image(self.hass, index, live, still)
                if data:
                    await self.send(data)
                    if not live:
                        self.visitors.sent.add(key)
            return
        mode = self.settings.get("mode", "auto")
        interval = self.settings.get("interval", 0)
        if live and not keys[expanded].startswith("image."):
            key = keys[expanded]
            if key == self.settings.get("primary"):
                key = self.settings["alternate"]
            # The station needs the display for its own entrance sessions.
            state = self.hass.states.get(keys[expanded])
            if not state or state.state in ("unavailable", "unknown"):
                return
            remote = self.remote(key)
            platform = self.platform(key)
            if mode != "still" and (remote or platform != DOMAIN):
                self.started = monotonic()
                self.report = {
                    "packets_forwarded": 0,
                    "source": "remote_station"
                    if remote
                    else "c300x"
                    if platform == "bticino_c300x"
                    else "camera",
                }
                if self.on_start:
                    self.on_start(self.report)
                try:
                    await self.stream(expanded, key)
                    self.ended("queue_full" if self.failed.is_set() else "stream_ended")
                except CameraClosed as err:
                    self.ended(err.reason)
                except asyncio.CancelledError:
                    self.ended("cancelled")
                    raise
                except Exception as err:  # noqa: BLE001 - isolate camera provider failures
                    self.ended(
                        "timeout"
                        if isinstance(err, TimeoutError)
                        else "connection_closed"
                        if isinstance(err, ConnectionError)
                        else "provider_error"
                    )
                    _LOGGER.warning("Panel stream unavailable (%s)", type(err).__name__)
            # A closed station session must not turn into polling retained stills.
            if mode == "stream" or (
                mode == "auto"
                and (
                    remote
                    or platform in ("bticino_c300x", "unifiprotect")
                    or self.platform(keys[expanded]) == "unifiprotect"
                    or self.cached_preview(keys[expanded])
                )
            ):
                reason = (self.report or {}).get("end")
                code = (
                    LIVE_ERRORS.get(reason, 9)
                    if platform == "unifiprotect"
                    or self.platform(keys[expanded]) == "unifiprotect"
                    else 0
                )
                await self.send(packet(expanded, "E", 0, 0, b"", code))
                return
        image_versions = {}
        fingerprints = {}
        errors = set()
        while True:
            for index, key in keys.items():
                state = self.hass.states.get(key)
                if not state or state.state in ("unavailable", "unknown"):
                    fingerprints.pop(index, None)
                    image_versions.pop(index, None)
                    continue
                # HA image states carry the last update time. Camera states do not.
                is_image = key.startswith("image.")
                if is_image and image_versions.get(index) == state.state:
                    continue
                try:
                    if not live and not self.preview_allowed(key):
                        continue
                    digest, data = await self._thumbnail(
                        index, key, live, fingerprints.get(index)
                    )
                    if is_image:
                        image_versions[index] = state.state
                    if data is None:
                        continue
                    errors.discard(index)
                    fingerprints[index] = digest
                except Exception as err:  # noqa: BLE001 - isolate camera provider failures
                    _LOGGER.debug("Panel image unavailable (%s)", type(err).__name__)
                    fingerprints.pop(index, None)
                    image_versions.pop(index, None)
                    if index in errors:
                        continue
                    errors.add(index)
                    data = packet(index, "E", 0, 0, b"")
                await self.send(data)
            if not live and not interval:
                keys = {i: k for i, k in keys.items() if k.startswith("image.")}
                if not keys:
                    return
            await asyncio.sleep(5 if live else interval or 15)
