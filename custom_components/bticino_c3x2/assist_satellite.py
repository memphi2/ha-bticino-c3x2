"""The station as a voice satellite of Home Assistant, without a wake word."""

from contextlib import asynccontextmanager

from homeassistant.components.assist_pipeline import (
    PipelineNotFound,
    PipelineStage,
    async_get_pipeline,
)
from homeassistant.components.assist_satellite import (
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityFeature,
    SatelliteBusyError,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import DOMAIN
from .assist import NO_ASSISTANT, NO_RECOGNITION, NO_SPEECH, Voice, enabled
from .coordinator import StationConfigEntry
from .devices import station_device

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    if enabled(entry):
        async_add_entities([StationAssist(entry)])


class StationAssist(CoordinatorEntity, AssistSatelliteEntity):
    """Announcements and conversations on the station's speaker and microphone."""

    _attr_has_entity_name = True
    _attr_translation_key = "assist"
    _attr_supported_features = (
        AssistSatelliteEntityFeature.ANNOUNCE
        | AssistSatelliteEntityFeature.START_CONVERSATION
    )

    def __init__(self, entry):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self._attr_device_info = station_device(entry)
        self._attr_unique_id = f"{entry.unique_id}_assist"
        self.voice = None

    def _selector(self, key):
        """The selector of this station, while it is enabled and has a value."""
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "select", DOMAIN, f"{self.entry.unique_id}-{key}"
        )
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in ("unavailable", "unknown"):
            # Disabled by the user: the preferred assistant, the default pause.
            return None
        return entity_id

    def lacking(self):
        """What the assistant a run would use lacks to hear and to speak.

        It is the one chosen with the Assistant select, else the preferred
        one. None when it has speech recognition and speech output.
        """
        try:
            pipeline = async_get_pipeline(self.hass, self._resolve_pipeline())
        except PipelineNotFound:
            return NO_ASSISTANT
        if not pipeline.stt_engine:
            return NO_RECOGNITION
        return None if pipeline.tts_engine else NO_SPEECH

    @property
    def pipeline_entity_id(self):
        return self._selector("pipeline")

    @property
    def vad_sensitivity_entity_id(self):
        return self._selector("vad_sensitivity")

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.voice = Voice(self.hass, self.entry, self)
        self.coordinator.assist = self.voice
        feed = self.coordinator.feed
        feed.listeners.add(self.voice)
        feed.sessions.listeners.add(self._station_changed)

    async def async_will_remove_from_hass(self):
        feed = self.coordinator.feed
        feed.listeners.discard(self.voice)
        feed.sessions.listeners.discard(self._station_changed)
        if self.coordinator.assist is self.voice:
            self.coordinator.assist = None
        await self.voice.stop()
        await super().async_will_remove_from_hass()

    @callback
    def _station_changed(self, *_):
        self.voice.check()

    @callback
    def _handle_coordinator_update(self):
        self.voice.check()
        super()._handle_coordinator_update()

    @callback
    def async_get_configuration(self):
        return AssistSatelliteConfiguration(
            available_wake_words=[], active_wake_words=[], max_active_wake_words=0
        )

    async def async_set_configuration(self, config):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="assist_wake_words_unsupported"
        )

    @callback
    def on_pipeline_event(self, event):
        self.voice.event(event.type, event.data)

    @asynccontextmanager
    async def _request(self):
        """Finish the previous turn before HA installs a new answer future."""
        voice = self.voice
        if voice.reserved:
            raise SatelliteBusyError
        voice.reserved = True
        voice.interrupted = False
        try:
            await voice.finish_run()
            yield
        except BaseException:
            await voice.stop()
            raise
        finally:
            voice.reserved = False

    async def async_internal_ask_question(self, *args, **kwargs):
        async with self._request():
            return await super().async_internal_ask_question(*args, **kwargs)

    async def async_internal_announce(self, *args, **kwargs):
        async with self._request():
            await super().async_internal_announce(*args, **kwargs)

    async def async_internal_start_conversation(self, *args, **kwargs):
        async with self._request():
            await super().async_internal_start_conversation(*args, **kwargs)

    async def async_announce(self, announcement):
        await self.voice.announce(announcement)

    async def async_start_conversation(self, start_announcement):
        await self.voice.converse(start_announcement)

    async def listen(self, speech):
        """Run the assistant on the microphone's speech until it has answered."""
        await self.async_accept_pipeline_from_satellite(
            speech, start_stage=PipelineStage.STT
        )

    @callback
    def spoken(self):
        """The answer was heard."""
        self.tts_response_finished()

    @callback
    def ended(self):
        """A run is over. A question still waiting for its answer gets none."""
        waiting = getattr(self, "_ask_question_future", None)
        if waiting is not None and not waiting.done():
            waiting.set_result(None)
        if self.hass and self.entity_id:
            self.tts_response_finished()
