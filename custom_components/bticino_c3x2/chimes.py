"""Browse and fetch station-local sounds for one playback."""

import shlex
import wave
from io import BytesIO

from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaType,
)

TONES = {f"chime:{i}": f"/home/bticino/ringtones/ring{i}.wav" for i in range(1, 16)}
RINGS = {
    f"ring:{i}": f"/var/tmp/ringtones/{name}.wav"
    for i, name in enumerate(
        ("call1", "call2", "call3", "call4", "interc", "interf", "door"), 8
    )
}
MAX_BYTES = 400000


def browse(media_id: str | None, language: str) -> BrowseMedia:
    de = language.startswith("de")
    root = "Stationsgongs" if de else "Station chimes"
    folders = {
        "rings": "Zugeordnete Ruftöne" if de else "Assigned ringtones",
        "chimes": "Gong auswählen" if de else "Choose a chime",
    }
    if media_id in (None, "", "station_sounds"):
        media_id = "station_sounds"
        items = folders
    elif media_id == "rings":
        names = (
            ("Ruf 1", "Ruf 2", "Ruf 3", "Ruf 4", "Intercom C", "Intercom F", "Tür")
            if de
            else (
                "Call 1",
                "Call 2",
                "Call 3",
                "Call 4",
                "Intercom C",
                "Intercom F",
                "Door",
            )
        )
        items = dict(zip(RINGS, names, strict=True))
    elif media_id == "chimes":
        items = {
            key: ("Gong " if de else "Chime ") + key.split(":")[1] for key in TONES
        }
    else:
        raise BrowseError("Unknown station sound folder")
    directory = media_id == "station_sounds"
    kind = MediaClass.DIRECTORY if directory else MediaClass.TRACK
    return BrowseMedia(
        media_class=MediaClass.DIRECTORY,
        media_content_id=media_id,
        media_content_type=MediaClass.DIRECTORY,
        title=folders.get(media_id, root),
        can_play=False,
        can_expand=True,
        children_media_class=kind,
        children=[
            BrowseMedia(
                media_class=kind,
                media_content_id=key,
                media_content_type=MediaClass.DIRECTORY
                if directory
                else MediaType.MUSIC,
                title=title,
                can_play=not directory,
                can_expand=directory,
            )
            for key, title in items.items()
        ],
    )


def command(media_id: str) -> str:
    path = RINGS.get(media_id) or TONES[media_id]
    allowed = "|".join(TONES.values())
    return (
        f"p=$(readlink -f {shlex.quote(path)}) || exit 1; "
        f'case "$p" in {allowed}) [ -f "$p" ] && exec head -c {MAX_BYTES + 1} "$p" ;; '
        "*) exit 1 ;; esac"
    )


def validate(sound: bytes) -> bytes:
    if not sound or len(sound) > MAX_BYTES:
        raise ValueError("Invalid chime size")
    with wave.open(BytesIO(sound), "rb") as wav:
        if (
            wav.getnchannels() != 2
            or wav.getframerate() != 16000
            or wav.getsampwidth() != 2
            or not 0 < wav.getnframes() <= MAX_BYTES // 4
            or len(wav.readframes(wav.getnframes())) != 4 * wav.getnframes()
        ):
            raise ValueError("Invalid chime format")
    return sound
