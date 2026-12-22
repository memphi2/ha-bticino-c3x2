"""Helpers for the station's video messages, as in ``bticino_c300x``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import quote

from .api import DOMAIN

if TYPE_CHECKING:
    from .recordings import Clip

VIDEO_MESSAGE_PLAYBACK_MIME_TYPE = "video/mp4"


def video_message_media_url(entry_id: str, message_id: str) -> str:
    """The authenticated Home Assistant URL of the playable MP4."""
    return (
        f"/api/{DOMAIN}/video-messages/"
        f"{quote(entry_id, safe='')}/{quote(message_id, safe='')}/video.mp4"
    )


def video_message_title(clip: Clip) -> str:
    """A stable title: when the station wrote the message, and its number."""
    return f"{datetime.fromtimestamp(clip.modified, UTC):%Y-%m-%d %H:%M UTC} · #{clip.number}"
