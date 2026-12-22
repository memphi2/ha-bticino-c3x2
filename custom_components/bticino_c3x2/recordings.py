"""The station's video messages (the AM's own files), read and marked as read."""

import asyncio
import logging
import re
from dataclasses import dataclass
from io import BytesIO

import aiohttp
from homeassistant.config_entries import ConfigEntryState

from .api import StationError, verified
from .media_cache import MAX_MEDIA_BYTES

_LOGGER = logging.getLogger(__name__)
MAX_BYTES = MAX_MEDIA_BYTES
# The reader accepts AVI and MKV; the listing names a message with a
# number, its container and a token for exactly that file.
CLIP_ID = re.compile(r"([0-9]{1,10})-(avi|mkv)-([0-9a-f]{64})")
CONTENT_TYPES = {"avi": "video/x-msvideo", "mkv": "video/x-matroska"}


@dataclass(frozen=True)
class Clip:
    identifier: str
    number: str
    modified: int


def archive_available(entry):
    """Whether this loaded entry's station reported its message archive."""
    runtime = getattr(entry, "runtime_data", None)
    return bool(
        runtime
        and entry.state is ConfigEntryState.LOADED
        and runtime.last_update_success
        and runtime.data is not None
        and "recording_archive" in runtime.data.raw.get("capabilities", ())
    )


async def _client(hass, entry):
    if not archive_available(entry):
        raise StationError("video_unavailable")
    try:
        return await verified(hass, entry)
    except StationError as err:
        raise StationError(
            "wrong_station" if str(err) == "wrong_station" else "video_unavailable"
        ) from None


async def read_clip(hass, entry, identifier):
    """The bytes of one message and their content type, as the station keeps them."""
    match = CLIP_ID.fullmatch(identifier or "")
    if match is None:
        raise StationError("invalid_recording")
    runtime = entry.runtime_data
    client = await _client(hass, entry)
    content = BytesIO()
    try:
        async with (
            asyncio.timeout(30),
            client.stream("GET", f"/recordings/{identifier}/video") as body,
        ):
            while chunk := await body.read(65536):
                if content.tell() + len(chunk) > MAX_BYTES:
                    raise StationError("recording_too_large")
                content.write(chunk)
    except (aiohttp.ClientError, TimeoutError):
        # A stream the station cut short or stalled is no message.
        raise StationError("video_unavailable") from None
    if not archive_available(entry) or entry.runtime_data is not runtime:
        raise StationError("video_unavailable")
    return content.getvalue(), CONTENT_TYPES[match[2]]


async def mark_read(hass, entry, identifier):
    """Mark a message played here as read on the station.

    The agent sends the request; the change arrives on the bus, which reads
    the counts again.
    """
    number = CLIP_ID.fullmatch(identifier)[1]
    try:
        client = await _client(hass, entry)
        confirmed, reply = await client.exchange(f"*#8**#101#0#{number}*1##")
    except StationError as err:
        _LOGGER.warning("Video message not marked as read (%s)", err)
        return False
    # The station confirms or echoes the dimension it stored.
    if confirmed or reply == f"*#8**101#0#{number}*1##":
        return True
    _LOGGER.warning("The station did not confirm a video message as read")
    return False


async def list_clips(hass, entry):
    """The station's messages, newest first."""
    client = await _client(hass, entry)
    listing = await client.output("/recordings")
    if listing is None:
        raise StationError("video_unavailable")
    clips = []
    for row in listing.encode().splitlines():
        try:
            number, extension, size, modified, token = row.decode("ascii").split()
            identifier = f"{number}-{extension}-{token}"
            if (
                not CLIP_ID.fullmatch(identifier)
                or not 12 < int(size) <= MAX_BYTES
                or not 0 <= int(modified) <= 253402300799
            ):
                raise ValueError
            clips.append(Clip(identifier, number, int(modified)))
        except ValueError:
            raise StationError("invalid_recording") from None
    return sorted(clips, key=lambda clip: (clip.modified, clip.number), reverse=True)
