"""Chimes and Home Assistant speech announcements on the indoor station."""

import asyncio
import shlex

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import chimes
from .api import DOMAIN, SUPPORTED_FIRMWARE
from .coordinator import StationConfigEntry
from .device_installer import check_station
from .devices import station_device
from .panel_ssh import PanelSSH
from .speech import MAX_SPEECH_BYTES, MAX_SPEECH_SECONDS, RATE, SPEECH_TIMEOUT, decode

PARALLEL_UPDATES = 0
# A camera's sound ends with its view. The limit only bounds a lost session.
LISTEN_SECONDS = 3600
# What the speaker holds before it plays.
BUFFER_SECONDS = 0.1


def _pcm(seconds):
    return (
        f"/usr/bin/timeout {seconds} /usr/bin/aplay "
        f"-q -D HP_BEEP -t raw -f S16_LE -c 2 -r {RATE} "
        f"--buffer-time={round(BUFFER_SECONDS * 1_000_000)}"
    )


# Hold an advisory lock on an existing directory. Never create a lock file.
_ROUTE = r"""
set -eu
exec 9</proc/asound/card2
/usr/bin/flock -n 9
[[ $(cat /proc/asound/card2/id) == tas ]]
[[ $(cat /proc/asound/card2/pcm0p/sub0/status) == closed ]]
off() {
    /usr/bin/amixer -c tas cget "name=$1" | grep -Eq 'values=off(,off)?$'
}
idle() {
    off 'EXT HP2 Enable' && off EN_HP_RING && off EN_HP_VDE && off EN_HP_NOECHO
}
output() {
    /usr/bin/amixer -q -c tas cset 'name=EXT HP Enable' "$1"
}
idle || exit 1
off 'EXT HP Enable'
trap 'if idle; then output off; fi' EXIT
trap 'exit 1' HUP TERM INT
output on
"""
PLAY = "exec /bin/bash -c " + shlex.quote(_ROUTE + _pcm(MAX_SPEECH_SECONDS + 5))
LISTEN = "exec /bin/bash -c " + shlex.quote(_ROUTE + _pcm(LISTEN_SECONDS))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if (
        entry.runtime_data.data.firmware == SUPPORTED_FIRMWARE
        and entry.data.get("host_key")
        and (entry.data.get("private_key") or entry.data.get("password"))
    ):
        async_add_entities([IndoorSpeaker(entry)])


def speaker_idle(entry):
    station = entry.runtime_data
    feed = station.feed
    return (
        station.last_update_success
        and station.data.firmware == SUPPORTED_FIRMWARE
        and station.data.identity == entry.unique_id
        and feed.ready
        and not feed.closed
        and feed.sessions.kind in (None, "idle")
        and not feed.sessions.busy
        and (station.door_stream is None or station.door_stream.kind is None)
    )


def _samples(sound, chime=False):
    if chime:
        chimes.validate(sound)
    if not sound or len(sound) > MAX_SPEECH_BYTES:
        raise ValueError("Invalid announcement size")
    frames = decode(sound)
    if not frames:
        raise ValueError("No audio")
    return [frame.to_ndarray().reshape(-1) for frame in frames]


class _Volume(ExtraStoredData):
    def __init__(self, volume):
        self.volume = volume

    def as_dict(self):
        return {"volume_level": self.volume}


class IndoorSpeaker(CoordinatorEntity, MediaPlayerEntity, RestoreEntity):
    """The volume applies only to these announcements."""

    _attr_entity_registry_enabled_default = False
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_has_entity_name = True
    _attr_translation_key = "station_speaker"
    _attr_state = MediaPlayerState.IDLE
    _attr_volume_level = 0.4
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
        | MediaPlayerEntityFeature.STOP
        | MediaPlayerEntityFeature.VOLUME_SET
    )

    def __init__(self, entry):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self._attr_device_info = station_device(entry)
        self._attr_unique_id = f"{entry.unique_id}_station_speaker"
        self._task = None

    def _idle(self):
        return speaker_idle(self.entry)

    @property
    def extra_restore_state_data(self):
        # Kept also while the station is unavailable, unlike the attributes.
        return _Volume(self._attr_volume_level)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        # The chosen volume outlasts a restart of Home Assistant.
        if (last := await self.async_get_last_extra_data()) is not None:
            volume = last.as_dict().get("volume_level")
            if isinstance(volume, (int, float)) and 0 <= volume <= 1:
                self._attr_volume_level = float(volume)

    async def async_set_volume_level(self, volume):
        self._attr_volume_level = max(0.0, min(1.0, volume))
        self.async_write_ha_state()

    async def async_browse_media(self, media_content_type=None, media_content_id=None):
        return chimes.browse(media_content_id, self.hass.config.language)

    async def async_play_media(self, media_type, media_id, **kwargs):
        if (
            media_id not in chimes.RINGS
            and media_id not in chimes.TONES
            and not media_id.startswith("media-source://tts/")
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="speaker_source"
            )
        if self._task is not None or not self._idle():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="control_busy"
            )
        self._attr_state = MediaPlayerState.BUFFERING
        self.async_write_ha_state()
        self._task = self.hass.async_create_task(self._announce(media_id))
        try:
            await self._task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="speaker_failed"
            ) from err
        finally:
            self._task = None
            self._attr_state = MediaPlayerState.IDLE
            if self.hass and self.entity_id:
                self.async_write_ha_state()

    async def _speech(self, media_id):
        if "tts" not in self.hass.config.components:
            raise ValueError("Text-to-speech is not loaded")
        from homeassistant.components import tts

        async with asyncio.timeout(SPEECH_TIMEOUT):
            _, sound = await tts.async_get_media_source_audio(self.hass, media_id)
            return await self.hass.async_add_executor_job(_samples, sound)

    def _silenced(self):
        station = self.coordinator
        return (
            station.ringer_lock.locked()
            or station.dnd is None
            or station.dnd["mode"] != 0
            or not station.data.raw.get("ring_volume")
        )

    async def _announce(self, media_id):
        chime = media_id in chimes.RINGS or media_id in chimes.TONES
        frames = None if chime else await self._speech(media_id)
        gain = 1.0
        panel = self.coordinator.smart_home
        transport = panel.ssh if panel else PanelSSH(self.hass, self.entry)
        async with asyncio.timeout(MAX_SPEECH_SECONDS + 10), transport.acquire() as ssh:
            await check_station(ssh, self.entry.unique_id, guard=False)
            if not self._idle():
                return
            if chime:
                source = await ssh.run(
                    chimes.command(media_id), check=True, encoding=None
                )
                frames = await self.hass.async_add_executor_job(
                    _samples, source.stdout, True
                )
                # Ring volume and do-not-disturb as the last status poll read them.
                if self._silenced():
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="chime_silent"
                    )
                gain = self.coordinator.data.raw["ring_volume"] / 100
                if not self._idle():
                    return
            async with ssh.create_process(PLAY, encoding=None) as process:
                try:
                    self._attr_state = MediaPlayerState.PLAYING
                    self.async_write_ha_state()
                    for samples in frames:
                        if not self._idle():
                            return
                        if chime and self._silenced():
                            return
                        # Limit peak amplitude to a quarter of full scale.
                        pcm = (samples * (self.volume_level * gain * 0.25)).astype(
                            "<i2"
                        )
                        process.stdin.write(pcm.tobytes())
                        await process.stdin.drain()
                        await asyncio.sleep(samples.size / (2 * RATE))
                    process.stdin.write_eof()
                    await process.wait(check=True)
                finally:
                    if process.exit_status is None:
                        process.terminate()

    async def async_media_stop(self):
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def async_will_remove_from_hass(self):
        await self.async_media_stop()
        await super().async_will_remove_from_hass()
