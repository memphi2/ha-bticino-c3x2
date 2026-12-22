"""Authenticated HA media proxy for the station's video messages.

Ported from ``bticino_c300x`` (media.py): the station's file is converted to
MP4 with PyAV in Home Assistant. The C3X2 also keeps messages as MKV; both
containers are converted the same way.
"""

from collections import OrderedDict
from io import BytesIO
from time import monotonic
from urllib.parse import unquote

from aiohttp import web
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView
from homeassistant.helpers import entity_registry as er

from .api import DOMAIN, StationError
from .door_session import live_camera_unique_id
from .media_cache import MAX_MEDIA_BYTES, MediaBusyError, MediaCache
from .recordings import CLIP_ID, archive_available, mark_read, read_clip
from .video_messages import VIDEO_MESSAGE_PLAYBACK_MIME_TYPE

_MAX_READ_MARKS = 128
_CACHE = f"{DOMAIN}_media_cache"
_VIEW_REGISTERED = f"{DOMAIN}_video_message_view"
_MESSAGE_VIDEO_CONTENT_TYPES = {
    "application/octet-stream",
    "video/x-msvideo",
    "video/x-matroska",
}


class MediaDependencyError(RuntimeError):
    """Raised when an optional Home Assistant media dependency is unavailable."""


def discard_media(hass, runtime):
    if cache := hass.data.get(_CACHE):
        cache.discard(lambda key: key[1] == id(runtime))


def async_setup_media_view(hass):
    """Register the authenticated video message view once."""
    if hass.data.get(_VIEW_REGISTERED):
        return
    hass.http.register_view(VideoMessageMediaView())
    hass.data[_VIEW_REGISTERED] = True


class VideoMessageMediaView(HomeAssistantView):
    """Serve the station's video messages through HA auth."""

    url = f"/api/{DOMAIN}/video-messages/{{entry_id}}/{{message_id}}/video"
    extra_urls = (
        f"/api/{DOMAIN}/video-messages/{{entry_id}}/{{message_id}}/video.mp4",
    )
    name = f"api:{DOMAIN}:video_message"
    requires_auth = True

    async def get(self, request, entry_id, message_id):
        """Return the message, as MP4 on the .mp4 address."""
        hass = request.app["hass"]
        entry = runtime_entry(hass, unquote(entry_id))
        message_id = unquote(message_id)
        if (
            entry is None
            or not CLIP_ID.fullmatch(message_id)
            or not may_read(hass, request.get(KEY_HASS_USER), entry)
        ):
            raise web.HTTPNotFound()
        transcode_to_mp4 = request.path.endswith("/video.mp4")
        runtime = entry.runtime_data

        async def load():
            content, content_type = await read_clip(hass, entry, message_id)
            if transcode_to_mp4 and _should_transcode_video_message(content_type):
                content = await hass.async_add_executor_job(
                    _convert_video_message_to_mp4, content
                )
                content_type = VIDEO_MESSAGE_PLAYBACK_MIME_TYPE
            return content, content_type

        if (cache := hass.data.get(_CACHE)) is None:
            cache = hass.data[_CACHE] = MediaCache()
        key = (entry.entry_id, id(runtime), message_id, transcode_to_mp4)
        try:
            content, content_type = await cache.get(key, load)
        except MediaBusyError as err:
            raise web.HTTPServiceUnavailable(headers={"Retry-After": "2"}) from err
        except StationError as err:
            if str(err) in ("invalid_recording", "wrong_station"):
                raise web.HTTPNotFound() from err
            raise web.HTTPBadGateway() from err
        except Exception as err:
            raise web.HTTPBadGateway(
                text="C3X2 video message could not be prepared"
            ) from err
        if (
            runtime_entry(hass, entry.entry_id) is not entry
            or entry.runtime_data is not runtime
            or not may_read(hass, request.get(KEY_HASS_USER), entry)
        ):
            raise web.HTTPNotFound()
        response = _media_response(request, content, content_type)
        _played(hass, entry, message_id)
        return response


def _played(hass, entry, message_id):
    """Mark an unread message as read once, not with every range a player asks for."""
    counts = entry.runtime_data.data.raw.get("voicemail")
    if counts is not None and not counts["unread"]:
        return
    runtime = entry.runtime_data
    if not hasattr(runtime, "played_messages"):
        runtime.played_messages = OrderedDict()
    marked = runtime.played_messages
    if message_id in marked:
        marked.move_to_end(message_id)
        return
    if len(marked) >= _MAX_READ_MARKS:
        marked.popitem(last=False)
    token = marked[message_id] = object()

    async def mark():
        confirmed = False
        try:
            if entry.runtime_data is runtime:
                confirmed = await mark_read(hass, entry, message_id)
        finally:
            if not confirmed and marked.get(message_id) is token:
                del marked[message_id]

    entry.async_create_background_task(hass, mark(), f"{DOMAIN}_mark_read")


def may_read(hass, user, entry):
    """Messages are for users who may see the entrance camera, as the saved
    images are."""
    if user is None:
        return False
    if user.is_admin:
        return True
    camera = er.async_get(hass).async_get_entity_id(
        "camera", DOMAIN, live_camera_unique_id(entry)
    )
    return bool(camera and user.permissions.check_entity(camera, POLICY_READ))


def runtime_entry(hass, entry_id):
    """A loaded C3X2 entry whose station has a message archive."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or not archive_available(entry):
        return None
    return entry


def _should_transcode_video_message(content_type):
    normalized = content_type.split(";", 1)[0].strip().lower()
    return normalized in _MESSAGE_VIDEO_CONTENT_TYPES


def media_window(request, size):
    """Return the requested byte range of a file of this size, None for all of it."""
    try:
        requested = getattr(request, "http_range", slice(None))
    except ValueError as err:
        raise web.HTTPRequestRangeNotSatisfiable(
            headers={"Content-Range": f"bytes */{size}"}
        ) from err
    if requested.start is None and requested.stop is None:
        return None
    start = requested.start or 0
    if start < 0:
        start = max(0, size + start)
    stop = min(size, requested.stop if requested.stop is not None else size)
    if start >= size or stop <= start:
        raise web.HTTPRequestRangeNotSatisfiable(
            headers={"Content-Range": f"bytes */{size}"}
        )
    return start, stop


def _media_response(request, content, content_type):
    """Answer with the content or the requested range of it."""
    size = len(content)
    window = media_window(request, size)
    if window is not None:
        content = content[slice(*window)]
    return media_response(content, content_type, size, window)


def media_response(content, content_type, size, window):
    """Reply with already selected bytes and the original resource size."""
    headers = {"Cache-Control": "no-store", "Accept-Ranges": "bytes"}
    if window is not None:
        start, stop = window
        headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    return web.Response(
        body=content,
        status=206 if window else 200,
        content_type=content_type,
        headers=headers,
    )


class _BoundedOutput(BytesIO):
    def write(self, buffer):
        if self.tell() + len(buffer) > MAX_MEDIA_BYTES:
            raise ValueError("converted media exceeds size limit")
        return super().write(buffer)


def _convert_video_message_to_mp4(content):
    """Put the station's AVI or MKV video message into a browser-playable MP4.

    The H.264 picture is copied as it is; only the sound becomes AAC.
    """
    try:
        import av
        from av.audio.resampler import AudioResampler
    except ImportError as err:
        raise MediaDependencyError("PyAV is not installed on Home Assistant") from err

    source = BytesIO(content)
    target = _BoundedOutput()
    deadline = monotonic() + 30
    with av.open(source, mode="r") as input_container:
        video_stream = next(
            (stream for stream in input_container.streams if stream.type == "video"),
            None,
        )
        if video_stream is None:
            raise ValueError("video message does not contain a video stream")
        codec_context = video_stream.codec_context
        if codec_context.name != "h264":
            raise ValueError("video message is not H.264")
        if not (0 < codec_context.width <= 1920 and 0 < codec_context.height <= 1080):
            raise ValueError("unsupported video dimensions")
        audio_stream = next(
            (stream for stream in input_container.streams if stream.type == "audio"),
            None,
        )

        # The whole MP4 is served from memory with byte ranges, so the index
        # may stay at its end (moving it needs a file).
        with av.open(target, mode="w", format="mp4") as output_container:
            output_video = output_container.add_stream_from_template(video_stream)

            output_audio = None
            resampler = None
            if audio_stream is not None:
                output_audio = output_container.add_stream("aac", rate=44100)
                output_audio.codec_context.layout = "mono"
                resampler = AudioResampler(format="fltp", layout="mono", rate=44100)

            streams = [video_stream]
            if audio_stream is not None:
                streams.append(audio_stream)
            for packet in input_container.demux(streams):
                if monotonic() > deadline:
                    raise ValueError("video conversion exceeded time limit")
                if packet.stream.type == "video":
                    # The demuxer's closing packet carries no picture.
                    if packet.dts is None:
                        continue
                    if packet.pts is None:
                        packet.pts = packet.dts
                    packet.stream = output_video
                    output_container.mux(packet)
                elif output_audio is not None and resampler is not None:
                    for frame in packet.decode():
                        for resampled_frame in resampler.resample(frame):
                            for output_packet in output_audio.encode(resampled_frame):
                                output_container.mux(output_packet)

            if output_audio is not None and resampler is not None:
                for resampled_frame in resampler.resample(None):
                    for output_packet in output_audio.encode(resampled_frame):
                        output_container.mux(output_packet)
                for output_packet in output_audio.encode():
                    output_container.mux(output_packet)

    converted = target.getvalue()
    if not converted:
        raise ValueError("video message conversion produced no data")
    return converted
