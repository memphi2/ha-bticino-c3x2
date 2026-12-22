"""Browse the station's video messages and saved images in HA's media browser.

Video messages are listed as in ``bticino_c300x``: for every loaded station
that has them, played through the authenticated view in ``media.py``.
"""

from datetime import UTC, datetime

from homeassistant.components import websocket_api
from homeassistant.components.http import KEY_HASS_REFRESH_TOKEN_ID, KEY_HASS_USER
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    PlayMedia,
    Unresolvable,
)
from homeassistant.helpers import translation
from homeassistant.helpers.http import current_request

from . import snapshots
from .api import DOMAIN, StationError
from .capture_files import media_root
from .media import async_setup_media_view, may_read, runtime_entry
from .recordings import CLIP_ID, list_clips
from .video_messages import (
    VIDEO_MESSAGE_PLAYBACK_MIME_TYPE,
    video_message_media_url,
    video_message_title,
)


def _request_session():
    if connection := websocket_api.current_connection.get():
        return connection.user, connection.refresh_token_id
    if (request := current_request.get()) is not None:
        return request.get(KEY_HASS_USER), request.get(KEY_HASS_REFRESH_TOKEN_ID)
    return None, None


def _folder(title, identifier, children):
    return BrowseMediaSource(
        domain=DOMAIN,
        identifier=identifier,
        title=title,
        media_class=MediaClass.DIRECTORY,
        media_content_type="",
        can_expand=True,
        can_play=False,
        children=children,
    )


async def async_get_media_source(hass):
    return StationMedia(hass)


class StationMedia(MediaSource):
    name = "BTicino C3X2"

    def __init__(self, hass):
        super().__init__(DOMAIN)
        self.hass = hass

    async def _error(self, kind, key):
        """The media browser shows an error's own text, which HA keeps English."""
        texts = await translation.async_get_translations(
            self.hass, self.hass.config.language, "exceptions", {DOMAIN}
        )
        text = texts.get(f"component.{DOMAIN}.exceptions.{key}.message")
        return kind(
            *([text] if text else []), translation_domain=DOMAIN, translation_key=key
        )

    async def async_browse_media(self, item):
        user, _ = _request_session()
        if not item.identifier:
            entries = self.hass.config_entries.async_entries(DOMAIN)
            archives = [
                e for e in entries if snapshots.authorized(self.hass, user, e.entry_id)
            ]
            return _folder(
                self.name,
                None,
                [
                    *(
                        _folder(e.title, e.entry_id, [])
                        for e in entries
                        if self._messages(e.entry_id) is not None
                    ),
                    # Saved entrance images, titled as in the C300X source.
                    *(
                        _folder(
                            f"{e.title} - Stream images", f"snapshot/{e.entry_id}", []
                        )
                        for e in archives
                    ),
                    *(
                        _folder(
                            f"{e.title} - Ring captures", f"capture/{e.entry_id}", []
                        )
                        for e in archives
                    ),
                ],
            )
        if item.identifier.startswith("snapshot/"):
            entry_id = item.identifier.removeprefix("snapshot/")
            manager = snapshots.authorized(self.hass, user, entry_id)
            if manager is None:
                raise await self._error(BrowseError, "images_unavailable")
            items = await manager.listing()
            if snapshots.authorized(self.hass, user, entry_id) is not manager:
                raise await self._error(BrowseError, "images_unavailable")
            return _folder(
                f"{manager.entry.title} - Stream images",
                item.identifier,
                [
                    BrowseMediaSource(
                        domain=DOMAIN,
                        identifier=f"snapshot/{entry_id}/{image.name}",
                        title=datetime.fromtimestamp(image.captured_at, UTC).isoformat(
                            timespec="seconds"
                        ),
                        media_class=MediaClass.IMAGE,
                        media_content_type="image/jpeg",
                        can_expand=False,
                        can_play=True,
                        thumbnail=snapshots.snapshot_url(entry_id, image.name),
                    )
                    for image in items
                ],
            )
        if item.identifier.startswith("capture/"):
            entry_id = item.identifier.removeprefix("capture/")
            manager = snapshots.authorized(self.hass, user, entry_id)
            if manager is None:
                raise await self._error(BrowseError, "recordings_unavailable")
            clips = await manager.recordings(entry_id)
            if snapshots.authorized(self.hass, user, entry_id) is not manager:
                raise await self._error(BrowseError, "recordings_unavailable")
            return _folder(
                f"{manager.entry.title} - Ring captures",
                item.identifier,
                [
                    BrowseMediaSource(
                        domain=DOMAIN,
                        identifier=f"capture/{entry_id}/{clip['name']}",
                        title=datetime.fromtimestamp(clip["at"], UTC).isoformat(
                            timespec="seconds"
                        ),
                        media_class=MediaClass.VIDEO,
                        media_content_type="video/mp4",
                        can_expand=False,
                        can_play=True,
                    )
                    for clip in clips
                ],
            )
        entry = self._messages(item.identifier)
        if entry is None:
            raise await self._error(BrowseError, "messages_unavailable")
        runtime = entry.runtime_data
        try:
            clips = await list_clips(self.hass, entry)
        except (StationError, TimeoutError) as err:
            raise await self._error(BrowseError, "messages_unreadable") from err
        if (
            self._messages(item.identifier) is not entry
            or entry.runtime_data is not runtime
        ):
            raise await self._error(BrowseError, "messages_unavailable")
        return _folder(
            entry.title,
            entry.entry_id,
            [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"{entry.entry_id}/{clip.identifier}",
                    title=video_message_title(clip),
                    media_class=MediaClass.VIDEO,
                    media_content_type=VIDEO_MESSAGE_PLAYBACK_MIME_TYPE,
                    can_expand=False,
                    can_play=True,
                )
                for clip in clips
            ],
        )

    def _messages(self, entry_id):
        """The station whose messages the asking user may play; None without
        a user."""
        entry = runtime_entry(self.hass, entry_id)
        user, _ = _request_session()
        return entry if entry and may_read(self.hass, user, entry) else None

    def _images(self, entry_id):
        """The images a user may see; Home Assistant itself asks without one."""
        if (
            websocket_api.current_connection.get() is None
            and current_request.get() is None
        ):
            entry = self.hass.config_entries.async_get_entry(entry_id)
            if entry is None or entry.domain != DOMAIN:
                return None
            return getattr(getattr(entry, "runtime_data", None), "snapshots", None)
        user, _ = _request_session()
        return snapshots.authorized(self.hass, user, entry_id)

    async def async_resolve_media(self, item):
        parts = (item.identifier or "").split("/")
        if parts[0] == "snapshot":
            manager = self._images(parts[1]) if len(parts) == 3 else None
            if manager is None or await manager.read(parts[2]) is None:
                raise await self._error(Unresolvable, "image_unavailable")
            # The path lets a local reader such as an AI Task take the file.
            return PlayMedia(
                snapshots.snapshot_url(parts[1], parts[2]),
                "image/jpeg",
                path=manager.store.root / parts[2],
            )
        if parts[0] == "capture":
            manager = self._images(parts[1]) if len(parts) == 3 else None
            capture = manager.journal.recording(parts[2]) if manager else None
            if capture is None:
                raise await self._error(Unresolvable, "recording_unavailable")
            # The path lets a local reader such as an AI Task take the file.
            return PlayMedia(
                snapshots.recording_url(parts[1], parts[2]),
                "video/mp4",
                path=media_root(self.hass) / capture["clip"]["name"],
            )
        entry_id, _, clip = (item.identifier or "").partition("/")
        if not CLIP_ID.fullmatch(clip) or self._messages(entry_id) is None:
            raise await self._error(Unresolvable, "message_unavailable")
        async_setup_media_view(self.hass)
        return PlayMedia(
            video_message_media_url(entry_id, clip), VIDEO_MESSAGE_PLAYBACK_MIME_TYPE
        )
