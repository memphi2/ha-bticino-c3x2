"""Saved entrance images, in the format of the C300X integration.

The files live in this integration's own folder,
``<media>/c3x2/snapshots/<device>/``, one folder per config entry, named
``c3x2-<epoch ms>-<session>.jpg`` (the C300X layout with this model's name). One
image is kept per ring or view. Limits, retention and the names of options,
switch and camera attributes are those of ``bticino_c300x`` (its
``snapshot_store.py``, ``config_snapshots.py`` and ``snapshots.py``).
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import stat
import time
from dataclasses import dataclass
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from aiohttp import web
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.http import KEY_HASS_USER, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import DOMAIN, StationError, verified
from .call_registry import default_unit_id, entry_call_registry, tvcc_units
from .capture_files import clip_exists, describe_clip, media_root, read_clip_file
from .capture_transcript import RingTranscriber
from .door_session import FACTORY_ENTRANCE, live_camera_unique_id, stream_settings
from .media import media_response, media_window
from .ring_preview import MAX_BYTES as MAX_SOURCE_BYTES
from .ring_preview import newer_photo, photo_stamp
from .stt_transcribe import one_line
from .video import (
    CONF_JPEG_QUALITY,
    CONF_PHOTO_DELAY,
    CONF_STATION_QUALITY,
    JPEG_QUALITY,
    MAX_JPEG_QUALITY,
    MIN_JPEG_QUALITY,
    jpeg_quality,
    station_photo_seconds,
)
from .visitor_ai import MAX_DESCRIPTION, VisitorDescriber
from .visitor_journal import VisitorJournal, subscribe_journal

# Images and lists are the user's: never cached, never sniffed.
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_LOGGER = logging.getLogger(__name__)

MAX_SNAPSHOT_BYTES = 512 * 1024
HISTORY_FIELDS = ("id", "kind", "at", "expires_at", "revision")
MAX_SNAPSHOT_PIXELS = 1920 * 1080
MAX_DEVICE_BYTES = 128 * 1024 * 1024
MAX_DEVICE_IMAGES = 1000
MAX_TEMP_CLEANUP = 1000
_FILE_NAME = re.compile(r"c3x2-([0-9]{13})-(?P<scoped>s?)[0-9a-f]{32}\.jpg\Z", re.ASCII)
_TEMP_FILE_NAME = re.compile(r"\.c3x2-[0-9]{13}-s?[0-9a-f]{32}\.jpg\.tmp\Z", re.ASCII)

CONF_DELAY = "snapshot_delay_seconds"
CONF_RETENTION = "snapshot_retention_days"
CONF_TIMESTAMP = "snapshot_timestamp"
# Option, default, lowest and highest value.
NUMBER_OPTIONS = {
    CONF_PHOTO_DELAY: (0, 0, 4),
    CONF_STATION_QUALITY: (None, 50, 95),
    CONF_DELAY: (3, 1, 300),
    CONF_RETENTION: (14, 1, 365),
    CONF_JPEG_QUALITY: (JPEG_QUALITY, MIN_JPEG_QUALITY, MAX_JPEG_QUALITY),
}
STATION = "station"
_UNIT_OWNER = re.compile(r"unit:[0-9]{1,23}(?:_[0-9]{1,23}){0,4}\Z", re.ASCII)
# How long a view may take to show its first picture after the delay.
STILL_WAIT_SECONDS = 15
# Reads of the station's photo, half a second apart, before the video stands in.
PHOTO_ATTEMPTS = 4


def delay_seconds(entry):
    return _number(entry, CONF_DELAY)


def retention_days(entry):
    return _number(entry, CONF_RETENTION)


def _number(entry, option):
    default, low, high = NUMBER_OPTIONS[option]
    value = entry.options.get(option, default)
    return value if type(value) is int and low <= value <= high else default


@dataclass(frozen=True, slots=True)
class StoredSnapshot:
    name: str
    captured_at: float
    size: int


def _signature(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


class SnapshotStore:
    """One entry's images on disk. Every method blocks: run it in an executor."""

    def __init__(self, hass, entry_id):
        # An opaque folder stays the same when the user renames the device.
        device = hashlib.sha256(entry_id.encode()).hexdigest()[:32]
        self.root = media_root(hass) / "snapshots" / device
        self.public_root = Path(hass.config.path("www"))

    def _check_root(self, *, create=False):
        if self.root.resolve().is_relative_to(self.public_root.resolve()):
            raise ValueError("Snapshots must not be stored under www")
        for path in (self.root.parent.parent, self.root.parent, self.root):
            if path.is_symlink():
                raise ValueError("Snapshot directory must not be a symlink")
        if create:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        return self.root.is_dir()

    def items(self, days, *, identities=None):
        """Remove expired images of ours and return the rest, newest first."""
        if not self._check_root():
            return []
        cutoff = time.time() - days * 86400
        items = []
        removed_temps = 0
        for path in self.root.iterdir():
            match = _FILE_NAME.fullmatch(path.name)
            if match is None and not (
                removed_temps < MAX_TEMP_CLEANUP
                and _TEMP_FILE_NAME.fullmatch(path.name)
            ):
                continue
            try:
                info = path.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if match is None:
                path.unlink(missing_ok=True)
                removed_temps += 1
                continue
            captured_at = int(match[1]) / 1000
            if captured_at <= cutoff or not 0 < info.st_size <= MAX_SNAPSHOT_BYTES:
                path.unlink(missing_ok=True)
                continue
            if identities is not None:
                identities[path.name] = {
                    "name": path.name,
                    "signature": _signature(info),
                    "changed_ns": info.st_ctime_ns,
                }
            items.append(StoredSnapshot(path.name, captured_at, info.st_size))
        return self._retain(items)

    def _retain(self, items):
        items.sort(key=lambda item: item.name, reverse=True)
        total = 0
        kept = []
        for item in items:
            if len(kept) >= MAX_DEVICE_IMAGES or total + item.size > MAX_DEVICE_BYTES:
                (self.root / item.name).unlink(missing_ok=True)
            else:
                kept.append(item)
                total += item.size
        return kept

    def read(self, name, days):
        """The bytes of one image that has not expired.

        Its name says when it was taken; the folder is not listed for it.
        """
        match = _FILE_NAME.fullmatch(name)
        if match is None or not self._check_root():
            return None, None
        captured_at = int(match[1]) / 1000
        if captured_at <= time.time() - days * 86400:
            return None, None
        try:
            fd = os.open(self.root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None, None
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or not 0 < info.st_size <= MAX_SNAPSHOT_BYTES
            ):
                return None, None
            content = os.read(fd, info.st_size)
        finally:
            os.close(fd)
        if len(content) != info.st_size:
            return None, None
        return StoredSnapshot(name, captured_at, len(content)), content

    def save(
        self,
        image,
        session,
        days,
        stamp=None,
        shape=None,
        quality=JPEG_QUALITY,
        visit=False,
    ):
        """Prepare once and return the actual stored bytes, identity and inventory."""
        digest = hashlib.sha256(session.encode()).hexdigest()[:32]
        items = self.items(days)
        item = next((i for i in items if i.name.endswith(f"-{digest}.jpg")), None)
        if item is not None:
            item, content = self.read(item.name, days)
            if item is None:
                raise ValueError("Missing previous snapshot")
        else:
            content = prepare(image, stamp, shape, quality)
            if len(content) > MAX_SNAPSHOT_BYTES:
                raise ValueError("Invalid snapshot size")
            item = self._write(content, digest)
            items.append(item)
            items = self._retain(items)
            if item not in items:
                raise ValueError("Snapshot outside retention window")
        identity = None
        if visit:
            info = (self.root / item.name).stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_size != len(content):
                raise ValueError("Invalid snapshot")
            identity = {
                "name": item.name,
                "signature": _signature(info),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        return item, content, identity, items

    def _write(self, content, digest):
        self._check_root(create=True)
        captured_at = int(time.time() * 1000) / 1000
        name = f"c3x2-{int(captured_at * 1000):013d}-{digest}.jpg"
        temporary = self.root / f".{name}.tmp"
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as target:
                target.write(content)
            temporary.replace(self.root / name)
        finally:
            temporary.unlink(missing_ok=True)
        return StoredSnapshot(name, captured_at, len(content))


def picture_shape(options):
    """Width and height the entrance stream is asked for, or None for the station's.

    The station photographs 720 x 576 whatever the stream is asked for; a
    saved image takes the shape of the live picture so the card shows both alike.
    """
    asked = stream_settings(options)
    if "width" not in asked and "height" not in asked:
        return None
    return asked.get("width", 720), asked.get("height", 576)


def prepare(content, stamp, shape=None, quality=JPEG_QUALITY):
    """One clean JPEG without metadata, with the capture time in its corner.

    With a shape the image is brought to that width-to-height ratio, keeping
    its height.
    """
    from PIL import Image, ImageDraw, ImageFont

    if not 0 < len(content) <= MAX_SOURCE_BYTES:
        raise ValueError("Invalid snapshot size")
    try:
        with Image.open(BytesIO(content)) as source:
            if (
                source.format != "JPEG"
                or source.width * source.height > MAX_SNAPSHOT_PIXELS
            ):
                raise ValueError("Expected a JPEG image")
            image = source.convert("RGB")
    except (OSError, Image.DecompressionBombError) as err:
        raise ValueError("Invalid JPEG image") from err
    # Comments, EXIF and profiles of the source stay behind.
    image.info.clear()
    if shape:
        width = round(image.height * shape[0] / shape[1])
        if abs(width - image.width) > 1:
            image = image.resize((width, image.height), Image.Resampling.LANCZOS)
    image.thumbnail((1920, 1080))
    if stamp:
        draw = ImageDraw.Draw(image)
        size = max(10, image.height // 24)
        try:
            font = ImageFont.load_default(size)
        except (OSError, TypeError, ValueError):
            font = ImageFont.load_default()
        _, _, right, bottom = draw.textbbox((0, 0), stamp, font=font)
        margin = max(2, size // 3)
        draw.text(
            (
                max(0, image.width - right - margin),
                max(0, image.height - bottom - margin),
            ),
            stamp,
            font=font,
            fill=(255, 255, 255),
            stroke_width=max(1, size // 12),
            stroke_fill=(0, 0, 0),
        )
    with BytesIO() as output:
        image.save(output, format="JPEG", quality=quality)
        return output.getvalue()


class Snapshots:
    """Take one image per ring or view of an entry and keep the newest at hand."""

    def __init__(self, hass, entry, stream):
        self.hass = hass
        self.entry = entry
        self.stream = stream
        self.store = SnapshotStore(hass, entry.entry_id)
        self.settings = _settings(hass, entry.entry_id)
        self.lock = asyncio.Lock()
        # "Save images" per device, as in the C300X settings: the station
        # and every outdoor unit. An image needs the station's switch and
        # the one of its unit; self.unit is the default unit's.
        self.devices = {STATION: True}
        # What a device without a stored choice does.
        self.default_saving = True
        # The unit or camera each view's image shows; a ring's is in the journal.
        self.views = {}
        self._playing = None
        self.journal = VisitorJournal(hass, entry, lambda: retention_days(entry))
        self.describer = VisitorDescriber(hass, entry, self.journal, self._notify)
        self.transcriber = RingTranscriber(hass, entry, self.journal)
        self.latest = None
        # Every saved image, newest first, as of the last refresh or save.
        self.saved = []
        self.preview = None
        self.last_failure = None
        self.listeners = set()
        self.closed = False
        # The ring or view in progress, its start and whether it has its image.
        self.cycle = None
        self.cycle_saved = False
        self._task = None
        self._was = None

    async def start(self):
        try:
            stored = await self.settings.async_load()
        except Exception:  # noqa: BLE001 - an unreadable store must not block setup
            stored = None
            self.devices = dict.fromkeys(self.devices, False)
            self.default_saving = False
        if isinstance(stored, dict) and isinstance(stored.get("devices"), dict):
            default = self.default_saving = stored.get("default", True) is True
            for owner in self.devices:
                self.devices[owner] = stored["devices"].get(owner, default) is True
            for owner, value in stored["devices"].items():
                if isinstance(owner, str) and _UNIT_OWNER.fullmatch(owner):
                    self.devices[owner] = value is True
            views = stored.get("views")
            if isinstance(views, dict):
                self.views = {
                    name: unit
                    for name, unit in views.items()
                    if isinstance(name, str)
                    and _FILE_NAME.fullmatch(name)
                    and isinstance(unit, str)
                    and _UNIT_OWNER.fullmatch(f"unit:{unit}")
                }
        await self.journal.load()
        await self.refresh()
        self.entry.async_on_unload(
            async_track_time_interval(self.hass, self.refresh, timedelta(hours=1))
        )
        if self.stream is not None:
            self.stream.listeners.add(self._stream_changed)
            self.entry.async_on_unload(
                lambda: self.stream.listeners.discard(self._stream_changed)
            )
        self.entry.async_on_unload(self._close)

    @property
    def unit(self):
        """The default unit's switch; read when asked, the registry comes later."""
        return f"unit:{default_unit_id(self.entry) or FACTORY_ENTRANCE}"

    @property
    def saving(self):
        """The station and its default unit save: what the station camera shows."""
        return self.devices[STATION] and self.saves(self.unit)

    def saves(self, owner):
        return self.devices.get(owner, self.default_saving)

    def saves_unit(self, unit_id):
        """An image of this unit needs the station's switch and the unit's."""
        return self.devices[STATION] and (
            unit_id is None or self.saves(f"unit:{unit_id}")
        )

    def knows_unit(self, unit_id):
        registry = entry_call_registry(self.entry)
        return (
            f"unit:{unit_id}" == self.unit
            or (registry is not None and registry.unit(unit_id) is not None)
            or any(camera.id == unit_id for camera in tvcc_units(self.entry))
        )

    def image_unit(self, name):
        """The unit or camera an image shows: its ring's, else its view's."""
        visit = self.journal.of_image(name)
        if visit:
            return visit["unit"]
        return self.views.get(name) or default_unit_id(self.entry)

    def unit_label(self, unit_id):
        """How an image names its entrance: the station's name, else the address."""
        registry = entry_call_registry(self.entry)
        name = registry.unit_name(unit_id) if registry is not None else None
        # A CCTV camera is named in the station's inventory.
        name = name or next(
            (c.name for c in tvcc_units(self.entry) if c.id == unit_id), None
        )
        return name or str(unit_id)

    def _visible(self, name):
        return self.saves_unit(self.image_unit(name))

    def _latest_unit(self, unit_id):
        """Use the same retained inventory for the camera state and its image."""
        if not self.saves_unit(unit_id):
            return None
        cutoff = time.time() - retention_days(self.entry) * 86400
        return next(
            (
                item
                for item in self.saved
                if item.captured_at > cutoff and self.image_unit(item.name) == unit_id
            ),
            None,
        )

    async def unit_image(self, unit_id):
        """The newest saved image of one outdoor unit."""
        item = self._latest_unit(unit_id)
        if item is None:
            return None
        content = await self.read(item.name)
        if content is None and self.saves_unit(unit_id):
            # A user may have deleted the file through the media directory.
            await self.refresh()
            item = self._latest_unit(unit_id)
            return await self.read(item.name) if item else None
        return content

    def description(self, name):
        """What the visitor's image shows, None for one nobody described."""
        visit = self.journal.of_image(name)
        return visit["description"] if visit else None

    def shown_item(self, item, every):
        """An archive item as the card gets it, with the texts that are known.

        In the station card's own scope each item also names its entrance.
        """
        shown = {key: item[key] for key in HISTORY_FIELDS}
        label = self.unit_label(item["unit"]) if every else None
        text = " · ".join(part for part in (label, item["description"]) if part)
        if text:
            shown["description"] = one_line(text, MAX_DESCRIPTION)
        if item.get("transcript"):
            shown["transcript"] = item["transcript"]
        return shown

    def capture_unit(self, capture):
        """The unit a recording shows: its ring's, else the default unit's."""
        return capture["unit"] or default_unit_id(self.entry)

    async def attach_clip(self, visit, metadata):
        """List a finished recording in the archive and with its visit."""
        try:
            clip = await self.hass.async_add_executor_job(
                describe_clip, self.hass, metadata["output_path"]
            )
        except OSError:
            return
        if clip is not None:
            self.journal.attach_clip(
                visit, clip, metadata["captured_at"], metadata["unit_id"]
            )

    def _close(self):
        self.closed = True
        self.describer.close()
        self.transcriber.close()
        self.journal.close()
        if self._task is not None:
            self._task.cancel()

    def shown(self):
        """What the idle camera and the card show: the newest image whose
        switches still let it be seen, nothing with the station's off."""
        return self.preview if self.devices[STATION] else None

    def _notify(self):
        for listener in tuple(self.listeners):
            listener()

    async def refresh(self, _now=None):
        """Drop expired images and read the newest one a switch does not hide."""
        async with self.lock:
            try:
                self.saved = await self.hass.async_add_executor_job(
                    self.store.items, retention_days(self.entry)
                )
            except OSError:
                self.saved = []
            newest = next((i.name for i in self.saved if self._visible(i.name)), None)
            item = content = None
            if newest is not None:
                try:
                    item, content = await self.hass.async_add_executor_job(
                        self.store.read, newest, retention_days(self.entry)
                    )
                except (OSError, ValueError) as err:
                    _LOGGER.debug("Saved images unreadable (%s)", type(err).__name__)
                    return
            await self._sync_views()
            if item != self.latest or content != self.preview:
                self.latest, self.preview = item, content
                self._notify()
                return True
            return False

    async def _sync_views(self, name=None, unit=None):
        if not self.views and not unit:
            return
        kept = {i.name for i in self.saved}
        views = {n: u for n, u in self.views.items() if n in kept}
        if unit and name in kept:
            views[name] = unit
        if views != self.views:
            self.views = views
            await self._store_settings()

    async def _store_settings(self):
        await self.settings.async_save(self._settings(self.devices))

    def _settings(self, devices):
        # Only an unreadable store turns the default off; it stays off.
        return {
            "devices": devices,
            "views": self.views,
            **({} if self.default_saving else {"default": False}),
        }

    async def set_saving(self, owner, enabled):
        async with self.lock:
            if self.devices.get(owner) == bool(enabled):
                return
            devices = {**self.devices, owner: bool(enabled)}
            await self.settings.async_save(self._settings(devices))
            self.devices = devices
        # The newest image shown may be one this switch hides or brings back.
        if not await self.refresh():
            self._notify()
        self.journal.notify()

    async def listing(self):
        if not self.devices[STATION]:
            return []
        async with self.lock:
            items = await self.hass.async_add_executor_job(
                self.store.items, retention_days(self.entry)
            )
        return [item for item in items if self._visible(item.name)]

    def recording_name(self, owner, unit, media_id):
        """Keep just the last playback lookup. Always recheck its scope and age."""
        if self._playing:
            previous_owner, previous_id, name, clip = self._playing
            if owner == previous_owner and media_id == previous_id:
                current = self.journal.recording(name)
                if (
                    current
                    and current["clip"] == clip
                    and (unit is None or self.capture_unit(current) == unit)
                ):
                    return name
                return None
        for capture in self.journal.recordings():
            if unit is not None and self.capture_unit(capture) != unit:
                continue
            clip = capture["clip"]
            if _history_id(owner, "video", clip)[0] == media_id:
                self._playing = (owner, media_id, clip["name"], dict(clip))
                return clip["name"]
        return None

    async def history(self, owner, unit=None, *, images_only=False):
        """The archive's items; with a unit only those of that entrance.

        The switches hide images; a recording was asked for by an action.
        """
        images = []
        if self.devices[STATION]:
            async with self.lock:
                images = await self.hass.async_add_executor_job(
                    history_items, self.store, owner, retention_days(self.entry)
                )
        items = [
            {
                **item,
                "unit": self.image_unit(item["name"]),
                "description": self.description(item["name"]),
            }
            for item in images
            if self._visible(item["name"])
        ]
        if not images_only:
            items.extend(await self.recordings(owner, unit))
        return sorted(
            (item for item in items if unit is None or item["unit"] == unit),
            key=lambda item: (item["at"], item["id"]),
            reverse=True,
        )

    async def recordings(self, owner, unit=None):
        captures = self.journal.recordings()
        if unit is not None:
            captures = [item for item in captures if self.capture_unit(item) == unit]
        if not captures:
            return []
        return [
            {**item, "unit": self.capture_unit(item["capture"])}
            for item in await self.hass.async_add_executor_job(
                clip_items, self.hass, captures, owner, retention_days(self.entry)
            )
        ]

    async def read(self, name):
        """One saved image."""
        if self.closed or not _FILE_NAME.fullmatch(name) or not self._visible(name):
            return None
        if self.latest is not None and name == self.latest.name:
            return (
                self.preview
                if self.latest.captured_at
                > time.time() - retention_days(self.entry) * 86400
                else None
            )
        async with self.lock:
            try:
                _, content = await self.hass.async_add_executor_job(
                    self.store.read, name, retention_days(self.entry)
                )
                return content if self._visible(name) and not self.closed else None
            except (OSError, ValueError):
                return None

    def _begin(self):
        if self.cycle is None:
            self.cycle = uuid4().hex
            self.cycle_saved = False
        return self.cycle

    def _stream_changed(self):
        kind = self.stream.kind
        was, self._was = self._was, kind
        if kind in ("call", "waiting") and self.stream.answered:
            self.journal.answered()
        if kind in ("view", "call", "waiting") and was is None:
            if kind == "view":
                # A view somebody opened is no part of an earlier ring.
                self.journal.ended()
                unit = self.stream.view_unit or default_unit_id(self.entry)
                if getattr(self.stream, "learning", None) or not self.saves_unit(unit):
                    return
            if not self.devices[STATION]:
                return
            cycle = self._begin()
            if self._task is None or self._task.done():
                self._task = self.entry.async_create_background_task(
                    self.hass, self._view(cycle), "C3X2 view image"
                )
        elif kind is None and was is not None:
            if self._task is not None:
                self._task.cancel()
            self.cycle = None
            # A ring ends a view first and may be in the journal already; the
            # view itself has no visit to end.
            if was in ("waiting", "call"):
                self.journal.ended()

    async def _station_photo(self, baseline=None, *, stamp=False):
        """The station's own photo of this view, read through the agent."""
        try:
            client = await verified(self.hass, self.entry)
            if stamp:
                return await photo_stamp(client)
            return await newer_photo(client, baseline)
        except (StationError, OSError, TimeoutError):
            return None

    async def _view(self, cycle):
        """The image of a view once it has settled.

        The station's own photo of the view is the image; a picture from the
        running video stands in when none arrives.
        """
        if self.cycle != cycle or self.cycle_saved or not self.devices[STATION]:
            return
        started = time.time()
        baseline = await self._station_photo(stamp=True)
        # A later automatic JPEG must get its full window before the
        # running stream can supply a fallback picture.
        await asyncio.sleep(
            max(delay_seconds(self.entry), station_photo_seconds(self.entry.options))
        )
        for attempt in range(STILL_WAIT_SECONDS * 2):
            if self.cycle != cycle or self.cycle_saved or not self.devices[STATION]:
                return
            image = None
            if baseline is not None and attempt < PHOTO_ATTEMPTS:
                image = await self._station_photo(baseline)
                if self.cycle != cycle or self.cycle_saved:
                    return
            if (
                image is None
                and (baseline is None or attempt >= PHOTO_ATTEMPTS)
                and self.stream.still_at >= started
            ):
                image = await self.stream.still_image()
                if self.cycle != cycle or self.cycle_saved:
                    return
            if image is not None:
                await self.capture(image, cycle)
                return
            await asyncio.sleep(0.5)

    def ring_started(self, source):
        """A ring: a visit, whether or not an image follows.

        Its unit is not known until the caller frame or the default fallback.
        """
        return self.journal.ring(source, None)

    def ring_unit(self, unit_id):
        """The ring in progress came from this outdoor unit."""
        self.journal.name_unit(unit_id)

    async def ring_photo(self, image, call_id=None):
        """The station's own photo of a ring: it is that ring's image.

        With the ring's call it belongs to the call's visit, also when the
        call was answered elsewhere and its session here has ended.
        """
        cycle = self._begin()
        visit = self.journal.visit_of(call_id) if call_id is not None else None
        item = await self.capture(image, cycle, visit)
        if self.stream is None or self.stream.kind is None:
            self.cycle = None
            # A ring nobody watches here ends with its photo, unless the ring
            # still goes on: its end decides whether it was missed.
            registry = entry_call_registry(self.entry)
            call = registry.current_call if registry is not None else None
            if call is None or (call_id is not None and call.call_id != call_id):
                self.journal.ended()
        return item

    async def capture(self, image, cycle, visit=None):
        visit = visit or self.journal.active
        # A ring's image is its unit's, a view's that of the unit or camera
        # it shows.
        if visit in self.journal.records:
            unit = self.journal.records[visit]["unit"]
        else:
            visit = None
            unit = (
                self.stream is not None and self.stream.view_unit
            ) or default_unit_id(self.entry)
        if (
            not self.saves_unit(unit)
            or self.closed
            or self.cycle_saved
            and cycle == self.cycle
        ):
            return None
        if cycle == self.cycle:
            self.cycle_saved = True
        stamp = (
            dt_util.now().strftime("%Y-%m-%d %H:%M:%S")
            if self.entry.options.get(CONF_TIMESTAMP, True)
            else None
        )
        async with self.lock:
            try:
                (
                    item,
                    content,
                    identity,
                    self.saved,
                ) = await self.hass.async_add_executor_job(
                    self.store.save,
                    image,
                    cycle,
                    retention_days(self.entry),
                    stamp,
                    picture_shape(self.entry.options),
                    jpeg_quality(self.entry.options),
                    bool(visit),
                )
            except (OSError, ValueError) as err:
                self.last_failure = "save_failed"
                _LOGGER.warning("Entrance image not saved (%s)", type(err).__name__)
                self._notify()
                return None
            self.last_failure = None
            self.latest, self.preview = item, content
            view = unit if visit is None else None
            await self._sync_views(item.name, view)
        if identity is not None and self.journal.attach_snapshot(visit, identity):
            self.describer.snapshot_attached(visit)
        self._notify()
        return item

    def unit_attributes(self, unit_id):
        """What a unit's camera says of its newest image, as the station's does."""
        return self._image_attributes(
            self.saves_unit(unit_id), self._latest_unit(unit_id)
        )

    def _image_attributes(self, saving, shown):
        return {
            "stream_snapshots": saving,
            CONF_DELAY: delay_seconds(self.entry),
            CONF_RETENTION: retention_days(self.entry),
            "snapshot_latest": shown.name if shown else None,
            "snapshot_captured_at": shown.captured_at if shown else None,
            "snapshot_description": self.description(shown.name) if shown else None,
        }

    def attributes(self):
        shown = self.latest if self.devices[STATION] else None
        return {
            **self._image_attributes(self.saving, shown),
            # The entrance whose images the card's archive asks for.
            "default_unit": default_unit_id(self.entry),
        }


def snapshot_url(entry_id, name):
    return f"/api/{DOMAIN}/snapshots/{entry_id}/{name}"


def _settings(hass, entry_id):
    return Store(
        hass, 1, f"{DOMAIN}.snapshots.{entry_id}", private=True, atomic_writes=True
    )


async def remove(hass, entry):
    """Forget the image settings of a removed entry."""
    await _settings(hass, entry.entry_id).async_remove()


async def expire_saved(hass, entry, journal=True):
    """Apply the retention while no image manager runs.

    With the live picture off nothing else deletes expired images and
    visits: this runs at setup and every hour. A removed entry's expired
    images go once; its visitor history is deleted anyway.
    """
    days = retention_days(entry)
    try:
        await hass.async_add_executor_job(
            SnapshotStore(hass, entry.entry_id).items, days
        )
    except (OSError, ValueError) as err:
        _LOGGER.debug("Saved images not checked (%s)", type(err).__name__)
    if journal:
        await VisitorJournal(hass, entry, lambda: days).load(observe=False)


def authorized(hass, user, entry_id):
    """The loaded entry's images for a user who may see its entrance camera."""
    entry = hass.config_entries.async_get_entry(entry_id)
    if (
        entry is None
        or entry.domain != DOMAIN
        or entry.state is not ConfigEntryState.LOADED
        or user is None
    ):
        return None
    manager = getattr(entry.runtime_data, "snapshots", None)
    camera = er.async_get(hass).async_get_entity_id(
        "camera", DOMAIN, live_camera_unique_id(entry)
    )
    if manager is None or not (
        user.is_admin or (camera and user.permissions.check_entity(camera, POLICY_READ))
    ):
        return None
    return manager


class SnapshotView(HomeAssistantView):
    """Read one saved image; "latest" is the camera's current one."""

    url = f"/api/{DOMAIN}/snapshots/{{entry_id}}/{{image_id}}"
    name = f"api:{DOMAIN}:snapshots"
    requires_auth = True

    async def get(self, request, entry_id, image_id):
        hass = request.app["hass"]
        manager = authorized(hass, request.get(KEY_HASS_USER), entry_id)
        if manager is None:
            raise web.HTTPNotFound
        headers = dict(NO_STORE)
        if image_id == "latest":
            content = manager.shown()
            if content is not None:
                headers["X-Bticino-Snapshot-Id"] = manager.latest.name
        else:
            content = await manager.read(image_id)
        if (
            content is None
            or authorized(hass, request.get(KEY_HASS_USER), entry_id) is not manager
        ):
            raise web.HTTPNotFound
        return web.Response(body=content, content_type="image/jpeg", headers=headers)


_MEDIA_ID = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


def history_items(store, owner, days):
    """The saved images as the C300X card's archive lists them, newest first.

    Ids and revisions are built as in ``bticino_c300x`` ``media_history.py``:
    the revision is the hash of the file's identity, the id that of owner,
    kind and revision. Runs in an executor: it stats every file.
    """
    identities = {}
    return [
        _history_item(owner, "image", image.captured_at, identities[image.name], days)
        for image in store.items(days, identities=identities)
    ]


def _history_id(owner, kind, identity):
    revision = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return hashlib.sha256(f"{owner}:{kind}:{revision}".encode()).hexdigest(), revision


def _history_item(owner, kind, at, identity, days):
    identifier, revision = _history_id(owner, kind, identity)
    return {
        "id": identifier,
        "kind": kind,
        "at": at,
        "expires_at": at + days * 86400,
        "revision": revision,
        "name": identity["name"],
    }


def clip_items(hass, captures, owner, days):
    """The recordings whose files are still there. Runs in an executor."""
    return [
        {
            **_history_item(owner, "video", capture["at"], capture["clip"], days),
            "capture": capture,
            "description": None,
            "transcript": capture["transcript"],
        }
        for capture in captures
        if clip_exists(hass, capture["clip"])
    ]


class HistoryView(HomeAssistantView):
    """The archive of the C300X card: list and items, per entrance.

    Without a query the station's images, with ``unit_id`` those of that
    entrance, which the answer names as its scope. ``station=all`` is the
    station card's own scope, which the C300X card does not have: the images
    of every entrance, each described by the entrance it shows. Any other
    query is refused.
    """

    url = f"/api/{DOMAIN}/media-history/{{entry_id}}"
    extra_urls = (f"/api/{DOMAIN}/media-history/{{entry_id}}/{{media_id}}",)
    name = f"api:{DOMAIN}:media-history"
    requires_auth = True

    async def get(self, request, entry_id, media_id=None):
        hass = request.app["hass"]
        query = request.query
        if query and (
            len(query) != 1 or not ("unit_id" in query or query.get("station") == "all")
        ):
            raise web.HTTPBadRequest
        unit = query.get("unit_id")
        every = "station" in query
        manager = authorized(hass, request.get(KEY_HASS_USER), entry_id)
        if (
            manager is None
            or (unit is not None and not manager.knows_unit(unit))
            or (media_id is not None and not _MEDIA_ID.fullmatch(media_id))
        ):
            raise web.HTTPNotFound
        owner = (
            f"{entry_id}:station:all"
            if every
            else entry_id
            if unit is None
            else f"{entry_id}:unit_id:{unit}"
        )
        headers = dict(NO_STORE)
        if media_id is None:
            items = await manager.history(owner, unit)
            if authorized(hass, request.get(KEY_HASS_USER), entry_id) is not manager:
                raise web.HTTPNotFound
            payload = {"items": [manager.shown_item(item, every) for item in items]}
            if unit is not None:
                payload["scope"] = {"unit_id": unit}
            if every:
                payload["scope"] = {"station": "all"}
            return self.json(payload, headers=headers)
        if name := manager.recording_name(owner, unit, media_id):
            return await _recording_response(request, entry_id, manager, name)
        items = await manager.history(owner, unit, images_only=True)
        if authorized(hass, request.get(KEY_HASS_USER), entry_id) is not manager:
            raise web.HTTPNotFound
        item = next((item for item in items if item["id"] == media_id), None)
        content = await manager.read(item["name"]) if item else None
        if (
            content is None
            or authorized(hass, request.get(KEY_HASS_USER), entry_id) is not manager
        ):
            raise web.HTTPNotFound
        return web.Response(body=content, content_type="image/jpeg", headers=headers)


def recording_url(entry_id, name):
    return f"/api/{DOMAIN}/ring-captures/{entry_id}/{name}"


class RecordingView(HomeAssistantView):
    """Play one recording of an entry's archive, for the media browser."""

    url = f"/api/{DOMAIN}/ring-captures/{{entry_id}}/{{name}}"
    name = f"api:{DOMAIN}:ring-captures"
    requires_auth = True

    async def get(self, request, entry_id, name):
        hass = request.app["hass"]
        manager = authorized(hass, request.get(KEY_HASS_USER), entry_id)
        return await _recording_response(request, entry_id, manager, name)


async def _recording_response(request, entry_id, manager, name):
    """Serve the same bounded range to the card and the media browser."""
    hass = request.app["hass"]
    capture = manager.journal.recording(name) if manager else None
    if capture is None:
        raise web.HTTPNotFound
    clip = capture["clip"]
    size = clip["size"]
    window = media_window(request, size)
    content = await hass.async_add_executor_job(read_clip_file, hass, clip, window)
    if (
        content is None
        or authorized(hass, request.get(KEY_HASS_USER), entry_id) is not manager
        or manager.journal.recording(name) is not capture
    ):
        raise web.HTTPNotFound
    response = media_response(content, "video/mp4", size, window)
    response.headers.update(NO_STORE)
    return response


def register_views(hass):
    if not hass.data.setdefault(f"{DOMAIN}_snapshot_views", False):
        hass.data[f"{DOMAIN}_snapshot_views"] = True
        hass.http.register_view(SnapshotView())
        hass.http.register_view(HistoryView())
        hass.http.register_view(RecordingView())
        websocket_api.async_register_command(hass, subscribe_journal)
