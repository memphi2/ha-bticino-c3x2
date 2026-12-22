"""Diagnostic entities sharing the station's live bus feed."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .devices import station_device

SESSION_TYPES = (
    "idle",
    "outdoor_call",
    "view",
    "home_call",
    "intercom",
    "other",
)

SESSION_FIELDS = (
    "last_session_error",
    "display_busy",
    "session_origin",
    "session_duration",
    "active_camera",
    "scs_state",
    "last_answer_source",
)


def setup_sessions(entry, add):
    coordinator = entry.runtime_data
    added = False

    @callback
    def discover():
        nonlocal added
        if (
            added
            or not coordinator.last_update_success
            or not coordinator.data.mqtt_call_events
        ):
            return
        added = True
        add([SessionSensor(entry)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()


class SessionSensor(CoordinatorEntity, SensorEntity):
    # History keeps a session's kind with how it started and ended
    # (session_origin, last_answer_source, last_session_error); its single
    # steps stay live attributes.
    _unrecorded_attributes = frozenset(
        {
            "session_duration",
            "scs_codes",
            "pickup_signals",
            "previous_session",
            "phase",
            "scs_context",
            "scs_state",
            "answer_source",
            "answer_evidence",
            "first_picture_ms",
            "intercom_kind",
            "intercom_direction",
            "intercom_peer",
            "recipient",
            "ha_picture_received",
            "last_media_event",
            "last_error_stage",
            "last_duration_seconds",
            "error_sequence",
            "display_busy",
            "active_camera",
        }
    )
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry):
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_options = list(SESSION_TYPES)
        super().__init__(entry.runtime_data)
        self.feed = self.coordinator.feed
        self._attr_translation_key = "active_session"
        self._attr_unique_id = f"{entry.unique_id}_active_session"
        self._attr_device_info = station_device(entry)
        self._last = None

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        listeners = self.feed.sessions.listeners
        listeners.add(self._refresh)
        self.async_on_remove(lambda: listeners.discard(self._refresh))

    @property
    def available(self):
        return super().available and self.feed.ready

    @callback
    def _refresh(self):
        value = self.native_value
        attrs = self.extra_state_attributes
        # A ticking clock alone must not create another Recorder state.
        attrs.pop("session_duration")
        snapshot = (self.available, value, attrs, self.feed.sessions.started)
        if snapshot != self._last:
            self._last = snapshot
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self):
        self._refresh()

    @property
    def native_value(self):
        return self.feed.sessions.kind

    @property
    def extra_state_attributes(self):
        state = self.feed.sessions
        values = state.values()
        return {
            **state.attributes(),
            "error_sequence": state.error_sequence,
            **{key: values[key] for key in SESSION_FIELDS},
            "previous_session": state.previous,
            "intercom_peer": state.intercom.peer if state.intercom else None,
        }
