"""Expose the station's call camera and its outdoor units' cameras."""

import asyncio
import logging
from contextlib import aclosing
from importlib import import_module

from aiohttp import web
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import camera as camera_platform
from homeassistant.components import websocket_api
from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCError,
)
from homeassistant.components.http import KEY_HASS_USER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.http import current_request

from .api import DOMAIN, StationError
from .bus_frames import unit_address_valid
from .call_registry import (
    SIGNAL_CALLS_CHANGED,
    SIGNAL_OUTDOOR_UNITS_CHANGED,
    current_call_attributes,
    entry_call_registry,
    view_unit,
)
from .coordinator import StationConfigEntry
from .devices import ensure_station, station_device
from .door_session import (
    entrance_calls_enabled,
    entrance_supported,
    live_camera_unique_id,
    live_view_enabled,
)
from .equipment import tvcc_device
from .manual import choices, entrance_actuator, selected
from .native_session import MediaError
from .unit_entity import (
    async_track_outdoor_units,
    async_track_tvcc_units,
    unit_device_info,
    unit_unique_id,
)
from .viewer import Viewer, relay_servers

# Home Assistant 2026.11 and later: the Labs feature "Two-way audio" offers the
# microphone in its own camera view when a camera declares it.
CameraEntityCapabilities = getattr(camera_platform, "CameraEntityCapabilities", None)

# Every state comes from the coordinator and the entrance stream.
PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)


class _PanelVoice:
    """The microphone of another station's display, for the view it watches.

    It speaks the way a browser's viewer does and under the same checks as
    the pictures it came with. A ring or a call is never spoken into here.
    """

    def __init__(self, camera, stream, valid):
        self.camera = camera
        self.stream = stream
        self.peer = stream.peer
        self.valid = valid

    def current(self):
        stream = self.stream
        return (
            self.peer is not None
            and self.valid()
            and self.camera.coordinator.door_stream is stream
            and stream.peer is self.peer
            and stream.kind == "view"
        )

    async def start(self):
        if not self.current():
            return None
        try:
            await self.stream.open_sound()
        except (StationError, OSError, ValueError) as err:
            _LOGGER.debug("Shared entrance view takes no speech (%s)", err)
            return None
        return self.push if self.current() else None

    def push(self, frame):
        if not self.current():
            return False
        self.stream.voice(self, frame)
        return True

    def stop(self):
        self.stream.release_voice(self, self.peer)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    added = set()

    @callback
    def discover():
        if (
            "live" not in added
            and live_view_enabled(entry.options)
            and coordinator.last_update_success
            and entrance_supported(coordinator.data)
        ):
            added.add("live")
            ensure_station(hass, entry, coordinator.data)
            async_add_entities([DoorCamera(entry)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()
    if live_view_enabled(entry.options) and coordinator.snapshots:
        # Every outdoor unit has its fixed camera, also one that first rings later.
        async_track_outdoor_units(
            hass, entry, async_add_entities, lambda unit: [UnitCamera(entry, unit)]
        )
        async_track_tvcc_units(
            hass, entry, async_add_entities, lambda unit: [TvccCamera(entry, unit)]
        )


class StationCamera(Camera):
    _supports_talk = False
    _attr_has_entity_name = True
    # As on the C300X: the recorder keeps no history of what an image shows.
    # Identifiers and picture readings differ in every session; history keeps
    # the session kind and the call's state.
    _unrecorded_attributes = frozenset(
        {
            "snapshot_latest",
            "snapshot_captured_at",
            "snapshot_description",
            "offer_id",
            "call_id",
            "picture_session",
            "picture_profile",
            "picture_luma_percent",
            "local_pickup",
            "browser_gain",
        }
    )

    def __init__(self, entry):
        super().__init__()
        self.entry = entry
        self.coordinator = entry.runtime_data
        self._attr_device_info = station_device(entry)

        if self._supports_talk and CameraEntityCapabilities is not None:
            self._attr_camera_entity_capabilities = CameraEntityCapabilities(
                two_way_audio=True
            )

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_listener(self.async_write_ha_state)
        )

    def _active(self, request=None):
        if request is None:
            request = current_request.get()
        user = request.get(KEY_HASS_USER) if request is not None else None
        if connection := websocket_api.current_connection.get():
            user = connection.user
        if user is not None and not (
            user.is_admin or user.permissions.check_entity(self.entity_id, POLICY_READ)
        ):
            return False
        if (
            user is None
            and request is not None
            and request.query.get("token") not in self.access_tokens
        ):
            return False
        return (
            self.entry.state is ConfigEntryState.LOADED
            and live_view_enabled(self.entry.options)
            and self.entry.runtime_data is self.coordinator
            and self.available
            and self.hass.states.get(self.entity_id) is not None
        )

    async def handle_async_mjpeg_stream(self, request):
        # HA prepares the multipart response before requesting its first image.
        if not self._active(request) or await self.async_camera_image() is None:
            raise web.HTTPServiceUnavailable(reason="No current camera image")
        return await super().handle_async_mjpeg_stream(request)


class EntranceStream:
    """Picture, sound and microphone of the entrance for a browser.

    The station has one video path. The station camera opens it for the
    ringing unit, else for the default unit; a unit's own camera opens it for
    that unit, as the C300X station and unit cameras do. Each keeps the
    viewers of its own browser sessions.
    """

    _sessions = None
    _supports_talk = True

    # The outdoor unit this camera views; None is the station's own stream.
    _stream_unit = None

    def _viewable(self):
        return True

    @property
    def _viewers(self):
        if self._sessions is None:
            # The viewer behind each browser session.
            self._sessions = {}
        return self._sessions

    async def _close_viewers(self):
        viewers = list(self._viewers.values())
        self._viewers.clear()
        await asyncio.gather(*(viewer.close() for viewer in viewers))

    def _takes_speech(self):
        """Home Assistant's own answer for this camera's microphone."""
        return bool(self._supports_talk and self.hass) and (
            self.camera_capabilities.two_way_audio is True
        )

    async def panel_pictures(self, destination, sound=None, talk=None):
        """Share encoded pictures, and a view's sound, with another configured station.

        ``talk`` is offered the view's microphone when this camera takes speech.
        """
        stream = self.coordinator.door_stream

        def valid():
            return not (
                not self._active()
                or not self._viewable()
                or not destination.unique_id
                or not self.entry.unique_id
                or destination.unique_id == self.entry.unique_id
                or self.entry.unique_id != self.coordinator.data.identity
                or destination.unique_id != destination.runtime_data.data.identity
            )

        if not stream or not valid():
            return
        heard = spoken = None
        try:
            async with aclosing(stream.watch(self._stream_unit)) as pictures:
                async for picture in pictures:
                    if not valid() or self.coordinator.door_stream is not stream:
                        return
                    if sound is not None and heard is None:
                        # As for a browser: sound joins with the first picture.
                        heard = asyncio.create_task(
                            self._panel_sound(stream, sound, valid)
                        )
                    if talk is not None and spoken is None:
                        spoken = _PanelVoice(self, stream, valid)
                        if spoken.current() and self._takes_speech():
                            talk.offer(spoken)
                    yield picture
        finally:
            if spoken is not None and talk.source is spoken:
                talk.withdraw()
            if heard is not None:
                heard.cancel()
                await asyncio.gather(heard, return_exceptions=True)

    async def _panel_sound(self, stream, sound, valid):
        """Let the other station's display hear a view. It never speaks.

        The view is opened for listening only once the display wants its
        sound, the way a browser's view is. A call's sound stays with
        whoever answers the call.
        """
        peer = stream.peer
        if peer is None or stream.kind != "view":
            return

        def current():
            return (
                valid()
                and self.coordinator.door_stream is stream
                and stream.peer is peer
                and stream.kind == "view"
            )

        sound.found()
        while True:
            await sound.wanted.wait()
            if not current():
                return
            try:
                await stream.open_sound()
                break
            except (StationError, OSError, ValueError) as err:
                _LOGGER.debug("Shared entrance view has no sound (%s)", err)
                # Silent until the display asks again.
                sound.mute(True)
        if not current():
            return
        tap = peer.tap()
        try:
            while True:
                frame = await tap.recv()
                if not current():
                    return
                sound.hear(frame)
        except stream.rtc.MediaStreamError:
            pass
        finally:
            tap.stop()

    async def stream_source(self):
        # Read without a request context when HA selects its stream provider;
        # the address carries its own token and is never shown to users.
        stream = self.coordinator.door_stream
        if (
            stream is None
            or not live_view_enabled(self.entry.options)
            or not self._viewable()
        ):
            return None
        return stream.source(self._stream_unit)

    async def async_create_stream(self):
        # The stream is bare H.264 without timestamps. Home Assistant's HLS worker
        # cannot carry it, and every one of its retries would open the entrance.
        return None

    def _may(self, policy):
        """Whether the user behind the current request has this permission."""
        connection = websocket_api.current_connection.get()
        user = connection.user if connection is not None else None
        return user is not None and (
            user.is_admin or user.permissions.check_entity(self.entity_id, policy)
        )

    async def async_handle_async_webrtc_offer(
        self, offer_sdp, session_id, send_message
    ):
        """Answer the browser: picture, sound and microphone in one session."""
        stream = self.coordinator.door_stream
        if (
            stream is None
            or not live_view_enabled(self.entry.options)
            or not self._viewable()
            or not self._may(POLICY_READ)
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="entrance_not_shown"
            )
        may_talk = self._supports_talk and self._may(POLICY_CONTROL)
        servers = relay_servers(self.hass)
        rtc = await self.hass.async_add_executor_job(
            import_module, f"{__package__}.door_rtc"
        )

        if session_id in self._viewers:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="entrance_not_shown"
            )

        def failed():
            self._viewers.pop(session_id, None)
            send_message(
                WebRTCError("webrtc_offer_failed", "No entrance video available")
            )

        viewer = Viewer(
            rtc,
            stream,
            ice_servers=servers,
            may_talk=may_talk,
            failed=failed,
            unit=self._stream_unit,
        )
        self._viewers[session_id] = viewer
        try:
            answer = await viewer.answer(offer_sdp)
        except BaseException as err:
            if self._viewers.get(session_id) is viewer:
                self._viewers.pop(session_id)
            await viewer.close()
            if isinstance(err, Exception):
                if not isinstance(err, StationError):
                    reason = (
                        "browser_h264_missing"
                        if isinstance(err, rtc.BrowserCodecError)
                        else "browser_offer_invalid"
                    )
                    stream._session_error(MediaError("browser", reason))
                # SDP errors may carry addresses.
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="no_entrance_video"
                ) from None
            raise
        send_message(WebRTCAnswer(answer))

    async def async_on_webrtc_candidate(self, session_id, candidate):
        if viewer := self._viewers.get(session_id):
            await viewer.candidate(candidate)

    @callback
    def close_webrtc_session(self, session_id):
        if viewer := self._viewers.pop(session_id, None):
            viewer.end()


class DoorCamera(EntranceStream, StationCamera):
    """The indoor station's call camera, as the C300X "doorbell_camera".

    It follows whichever outdoor unit rings and shows the default unit on
    demand: the station runs while somebody watches. It belongs to the indoor
    station, whichever unit is the default.
    """

    _attr_translation_key = "doorbell_camera"
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, entry):
        super().__init__(entry)
        self._attr_unique_id = live_camera_unique_id(entry)
        self._attr_device_info = station_device(entry)
        from .ring_preview import RingPreview

        async def ring():
            if stream := self.coordinator.door_stream:
                await stream.ring(self.preview.sequence, self.preview.epoch)

        # The call registry has its own frame source (floor_bus.BusFeed).
        self.preview = RingPreview(ring)
        self._feed = None
        self._visit = None
        self._ring_saved = None
        self._ring_task = None

    @property
    def available(self):
        return self.coordinator.last_update_success and entrance_supported(
            self.coordinator.data
        )

    @property
    def extra_state_attributes(self):
        # Lets the card tell a ring's video from a view somebody opened.
        stream = self.coordinator.door_stream
        snapshots = self.coordinator.snapshots
        return {
            "session": stream.kind if stream else None,
            # The unit a view shows; a ring's unit is the call's.
            **(
                {"view_unit": stream.view_unit}
                if stream and stream.kind == "view"
                else {}
            ),
            **(
                {"offer_id": stream.offer_id}
                if stream and stream.kind == "call"
                else {}
            ),
            "answered": bool(stream and stream.answered),
            "local_pickup": bool(stream and stream.owns_call),
            "browser_gain": getattr(stream, "browser_gain", True),
            "picture_profile": getattr(stream, "picture_profile", None),
            "picture_luma_percent": getattr(stream, "picture_luma", None),
            "picture_session": getattr(stream, "picture_session", None),
            "home_call_available": bool(stream and stream.home_call_available),
            # A quick reply needs the call itself, which Home Assistant only
            # holds when it takes the entrance's calls.
            "quick_reply_supported": entrance_calls_enabled(self.entry.options),
            **(snapshots.attributes() if snapshots else {}),
            **current_call_attributes(self.entry),
        }

    @callback
    def _call_changed(self, entry_id):
        """Every ring is a visit, of the unit its caller frame or the fallback names."""
        if entry_id != self.entry.entry_id:
            return
        registry = entry_call_registry(self.entry)
        call = registry.current_call if registry is not None else None
        snapshots = self.coordinator.snapshots
        if call is not None and call.call_id is not None and snapshots:
            named = (call.call_id, call.unit)
            if self._visit is None or self._visit[0] != call.call_id:
                snapshots.ring_started(call.call_id)
            if self._visit != named and call.unit is not None:
                snapshots.ring_unit(call.unit)
            self._visit = named
        elif call is None and self._visit is not None:
            self._visit = None
            stream = self.coordinator.door_stream
            if snapshots and (stream is None or stream.kind is None):
                # A ring without a session here ends with the station's call.
                snapshots.journal.ended()
        if self.hass is not None and self.entity_id is not None:
            self.async_write_ha_state()

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if stream := self.coordinator.door_stream:
            stream.listeners.add(self.async_write_ha_state)
            self.async_on_remove(
                lambda: stream.listeners.discard(self.async_write_ha_state)
            )
        if snapshots := self.coordinator.snapshots:
            snapshots.listeners.add(self.async_write_ha_state)
            self.async_on_remove(
                lambda: snapshots.listeners.discard(self.async_write_ha_state)
            )
        for signal in (SIGNAL_CALLS_CHANGED, SIGNAL_OUTDOOR_UNITS_CHANGED):
            self.async_on_remove(
                async_dispatcher_connect(self.hass, signal, self._call_changed)
            )
        # The station's rings, from the entry's bus feed: each starts the
        # call's video and brings a photo.
        self._feed = self.coordinator.feed
        self._feed.preview = self.preview
        self._ring_task = self.entry.async_create_background_task(
            self.hass,
            self.preview.watch(self.hass, self.entry, self._ring_changed),
            "C3X2 ring preview",
        )

    def _ring_changed(self):
        image = self.preview.image
        if image is None:
            self._ring_saved = None
        elif image is not self._ring_saved:
            self._ring_saved = image
            if snapshots := self.coordinator.snapshots:
                # The call in progress names the ring's visit, also after
                # its session here ended.
                call_id = self._visit[0] if self._visit is not None else None
                self.entry.async_create_background_task(
                    self.hass, snapshots.ring_photo(image, call_id), "C3X2 ring image"
                )
        self.async_write_ha_state()

    async def async_camera_image(self, width=None, height=None):
        if not self._active():
            return None
        stream = self.coordinator.door_stream
        if stream is None:
            return None
        image = await stream.snapshot(width, height) or self.preview.current()
        if image is None:
            # Show the newer of the last view's picture and the saved image.
            saved = self.coordinator.snapshots
            latest = saved.latest if saved and saved.shown() is not None else None
            idle = None
            if stream.still_picture is not None and not (
                latest and latest.captured_at > stream.still_at
            ):
                idle = await stream.still_image()
            if idle is None:
                idle = saved.shown() if saved else None
            image = idle
        return image if self._active() else None

    async def async_will_remove_from_hass(self):
        if self._feed is not None and self._feed.preview is self.preview:
            self._feed.preview = None
        if self._ring_task:
            self._ring_task.cancel()
            await asyncio.gather(self._ring_task, return_exceptions=True)
        await self._close_viewers()
        await super().async_will_remove_from_hass()


class UnitCamera(EntranceStream, StationCamera):
    """The fixed camera of one outdoor unit, as the C300X "unit_camera".

    It shows the newest saved image of exactly this entrance and opens the
    station's one video path for this unit: the station's view start names
    the unit by its bus address. A unit a ring told to have no camera offers
    no stream.
    """

    _attr_should_poll = False
    _attr_translation_key = "unit_camera"

    def __init__(self, entry, unit):
        super().__init__(entry)
        self.unit_id = self._stream_unit = unit.id
        self._attr_unique_id = unit_unique_id(entry, unit.id, "camera")
        self._attr_device_info = unit_device_info(entry, unit)

    @property
    def available(self):
        return self.coordinator.last_update_success

    def _viewable(self):
        registry = entry_call_registry(self.entry)
        unit = registry.unit(self.unit_id) if registry is not None else None
        return bool(
            unit is not None
            and unit.video is not False
            and unit_address_valid(unit.where)
            and self.coordinator.last_update_success
            and entrance_supported(self.coordinator.data)
        )

    @property
    def supported_features(self):
        return (
            CameraEntityFeature.STREAM if self._viewable() else CameraEntityFeature(0)
        )

    @property
    def is_streaming(self):
        registry = entry_call_registry(self.entry)
        call = registry.current_call if registry is not None else None
        return call is not None and call.unit == self.unit_id

    @property
    def extra_state_attributes(self):
        registry = entry_call_registry(self.entry)
        unit = registry.unit(self.unit_id) if registry is not None else None
        attributes = {
            "unit_id": self.unit_id,
            # Every known unit with a camera is viewed by its bus address.
            "on_demand_supported": self._viewable(),
        }
        if unit is not None:
            attributes["bus_address"] = unit.where
            attributes["video"] = unit.video
            status = self.coordinator.data
            if actuator := entrance_actuator(status, unit.where):
                attributes["actuator_address"] = actuator.address
            light = selected(status, unit.where, "light")
            if light != "auto":
                target = choices(status, "light").get(light)
                attributes["stair_light_address"] = target.address if target else None
        if snapshots := self.coordinator.snapshots:
            attributes.update(snapshots.unit_attributes(self.unit_id))
        return attributes

    async def async_added_to_hass(self):
        await super().async_added_to_hass()

        @callback
        def changed(entry_id):
            if entry_id == self.entry.entry_id:
                self.async_write_ha_state()

        for signal in (SIGNAL_CALLS_CHANGED, SIGNAL_OUTDOOR_UNITS_CHANGED):
            self.async_on_remove(async_dispatcher_connect(self.hass, signal, changed))
        snapshots = self.coordinator.snapshots
        snapshots.listeners.add(self.async_write_ha_state)
        self.async_on_remove(
            lambda: snapshots.listeners.discard(self.async_write_ha_state)
        )

    async def async_will_remove_from_hass(self):
        await self._close_viewers()
        await super().async_will_remove_from_hass()

    async def async_camera_image(self, width=None, height=None):
        if not self._active():
            return None
        stream = self.coordinator.door_stream
        image = None
        if stream is not None and self._viewable() and stream.shows(self.unit_id):
            # The one video path shows this unit right now.
            image = await stream.snapshot(width, height)
        if image is None:
            image = await self.coordinator.snapshots.unit_image(self.unit_id)
        return image if self._active() else None


class TvccCamera(UnitCamera):
    """A CCTV camera of the station, as the C300X integration's named camera.

    The station opens it by the same view as an outdoor unit's, without sound.
    It carries the name of its device and never rings.
    """

    _supports_talk = False
    _attr_translation_key = "tvcc_camera"
    _attr_name = None

    def __init__(self, entry, unit):
        super().__init__(entry, unit)
        self.source_id = f"tvcc_{unit.id}"
        self._attr_unique_id = f"{entry.unique_id}_camera_{self.source_id}"
        self._attr_device_info = tvcc_device(entry, unit.where)

    def _viewable(self):
        return bool(
            view_unit(self.entry, self.unit_id) is not None
            and self.coordinator.last_update_success
            and entrance_supported(self.coordinator.data)
        )

    @property
    def is_streaming(self):
        stream = self.coordinator.door_stream
        return stream is not None and stream.shows(self.unit_id)

    @property
    def extra_state_attributes(self):
        attributes = {
            "unit_id": self.unit_id,
            "source_type": "tvcc",
            "source_id": self.source_id,
            "on_demand_supported": self._viewable(),
            "video": True,
        }
        if (unit := view_unit(self.entry, self.unit_id)) is not None:
            attributes["bus_address"] = unit.where
        if snapshots := self.coordinator.snapshots:
            attributes.update(snapshots.unit_attributes(self.unit_id))
        return attributes
