"""Where ring recordings live on Home Assistant, and which file is whose.

Ported from ``bticino_c300x`` (``ring_capture.py``, ``capture_artifacts.py``
and ``visitor_journal_media.py``): clips lie in ``/media/c3x2/``, each
recording has its own folder below ``captures/`` for sound, frames and
metadata, and ``latest.*`` points to the newest one. Everything here blocks:
run it in an executor.
"""

import os
import re
import shutil
import stat
import time
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

from homeassistant.exceptions import HomeAssistantError

from .api import DOMAIN
from .media_cache import MAX_MEDIA_BYTES

MAX_WORKSPACES = 64
WORKSPACE_TTL = 3600
METADATA_NAME = "latest.capture.json"
WAV_NAME = "latest.raw.wav"
FRAME_NAMES = ("frame_01.jpg", "frame_02.jpg", "frame_03.jpg")
_LOCK = Lock()
_WORKSPACE = re.compile(r"[0-9a-f]{32}")
_CLIP = re.compile(r"doorbell_[0-9]{8}_[0-9]{6}_[0-9a-f]{32}\.mp4\Z", re.ASCII)


def failed(key, **placeholders):
    """A recording error, named by its text in strings.json."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def media_root(hass):
    """This integration's media folder: under the local media directory when there is one."""
    media_dirs = getattr(hass.config, "media_dirs", None)
    if isinstance(media_dirs, Mapping):
        for value in (media_dirs.get("local"), *media_dirs.values()):
            if isinstance(value, str) and value:
                return Path(value) / "c3x2"
    return Path(hass.config.path("media", "c3x2"))


def safe_path(hass, target, name):
    """The resolved path, refused unless it lies below this integration's media folder.

    ``name`` is the action's field or the file the error names.
    """
    target = Path(target).expanduser()
    if not target.is_absolute():
        raise failed("path_not_absolute", field=name)
    try:
        resolved = target.resolve(strict=False)
        root = media_root(hass).resolve(strict=False)
    except (OSError, ValueError) as err:
        raise failed("path_invalid", field=name) from err
    if resolved != root and root not in resolved.parents:
        raise failed("path_outside_media", field=name, folder=str(media_root(hass)))
    return resolved


def output_path(hass, requested=None):
    """The clip to write: the path asked for, else a new file with a time stamp."""
    if requested is None:
        now = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        requested = media_root(hass) / f"doorbell_{now}_{uuid4().hex}.mp4"
    path = safe_path(hass, requested, "output_path")
    if path.suffix.lower() != ".mp4":
        raise failed("path_wrong_type", field="output_path", type=".mp4")
    return path


def work_root(hass, requested=None):
    """The folder that holds ``captures/`` and the ``latest.*`` pointers."""
    path = safe_path(hass, requested or media_root(hass), "wav_output_dir")
    if path.suffix:
        raise failed("capture_directory_is_file")
    return path


def announcement_path(hass, requested):
    path = safe_path(hass, requested, "announcement_path")
    if not path.is_file():
        raise failed("announcement_missing")
    return path


def prepare_workspace(root, capture_id):
    """A private folder for one recording; folders of ours older than an hour go."""
    parent = root / "captures"
    with _LOCK:
        if parent.is_symlink():
            raise failed("capture_workspace_symlink")
        parent.mkdir(parents=True, exist_ok=True)
        count = 0
        for path in parent.iterdir():
            if (
                not _WORKSPACE.fullmatch(path.name)
                or path.is_symlink()
                or not path.is_dir()
            ):
                continue
            if time.time() - path.stat().st_mtime > WORKSPACE_TTL:
                shutil.rmtree(path)
            else:
                count += 1
        if count >= MAX_WORKSPACES:
            raise failed("capture_workspace_full")
        target = parent / capture_id
        target.mkdir(mode=0o700)
        return target


def publish_latest(root, work_dir):
    """Point ``latest.*`` at this recording; its metadata last."""
    for name in (WAV_NAME, *FRAME_NAMES, METADATA_NAME):
        source, alias = work_dir / name, root / name
        if not source.is_file():
            alias.unlink(missing_ok=True)
            continue
        temporary = alias.with_name(f".{name}.{uuid4().hex}")
        try:
            temporary.symlink_to(os.path.relpath(source, root))
            os.replace(temporary, alias)
        finally:
            temporary.unlink(missing_ok=True)


def valid_clip(raw):
    """A clip's identity as stored: its name and size.

    The name carries a random number of its own. Inode and times are left out:
    a restored backup writes the same file anew.
    """
    if (
        not isinstance(raw, dict)
        or set(raw) != {"name", "size"}
        or not isinstance(raw["name"], str)
        or not _CLIP.fullmatch(raw["name"])
        or type(raw["size"]) is not int
        or not 0 < raw["size"] <= MAX_MEDIA_BYTES
    ):
        return None
    return {"name": raw["name"], "size": raw["size"]}


def describe_clip(hass, path):
    """The identity of a finished clip with a generated name, else None."""
    path = Path(path)
    if path.parent != media_root(hass).resolve() or not _CLIP.fullmatch(path.name):
        return None
    info = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        return None
    return valid_clip({"name": path.name, "size": info.st_size})


def clip_exists(hass, clip):
    """Whether the recorded file is still there."""
    try:
        return describe_clip(hass, media_root(hass).resolve() / clip["name"]) == clip
    except OSError:
        return False


@contextmanager
def open_clip_file(hass, clip):
    """Keep a verified file descriptor for the whole read or playback."""
    clip = valid_clip(clip)
    if clip is None:
        yield None
        return
    try:
        fd = os.open(
            media_root(hass) / clip["name"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        )
    except OSError:
        yield None
        return
    try:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and info.st_size == clip["size"]:
            with os.fdopen(fd, "rb", closefd=False) as source:
                yield source
        else:
            yield None
    finally:
        os.close(fd)


def read_clip_file(hass, clip, window=None):
    """The bytes of an unchanged clip, else None."""
    with open_clip_file(hass, clip) as source:
        if source is None:
            return None
        start, stop = window if window is not None else (0, clip["size"])
        if not 0 <= start < stop <= clip["size"]:
            return None
        source.seek(start)
        data = source.read(stop - start)
        return data if len(data) == stop - start else None
