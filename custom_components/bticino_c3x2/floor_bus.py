"""Fresh C3X2 call notifications from the station agent's event channel."""

import asyncio
import logging
from contextlib import aclosing

from homeassistant.core import callback

from . import agent_transport, bus_frames
from .action_events import ActionEvents
from .api import CALLER_EVENT, StationError, verified
from .equipment import clear_intercom
from .session_diagnostics import SessionDiagnostics

_LOGGER = logging.getLogger(__name__)


def frame_event(frame):
    """The event entity's report of a bus frame (bus_frames reads it)."""
    if bus_frames.floor_call(frame):
        return ("floor_bell_pressed", None)
    if bus_frames.ring(frame) is not None:
        return ("doorbell_pressed", None)
    if (called := bus_frames.caller(frame)) is not None:
        return (CALLER_EVENT, called[1])
    return None


def caught_up(frame):
    """What a frame missed during a lost connection still settles: a ring
    that ended meanwhile, a door's state. A missed ring is not raised late."""
    return frame == bus_frames.IDLE_STATUS or bus_frames.door(frame) is not None


async def observe(
    hass, entry, on_event, on_frame=None, cursor=None, on_modules=None, on_session=None
):
    """Report call events until the agent's channel or the broker behind it ends.

    on_frame(frame, call_id) gets every bus frame first, with the agent's
    ring identity (epoch-number) when the channel named its epoch. cursor
    holds the number of the last event across reconnects; the agent's frames
    since then come again first (its last 32), and of those only the ones
    caught_up() names are passed on, to the registry and to no event.
    on_modules() is called when the station reports changed modules, and
    after a reconnect, when such a report may have been missed.
    """
    if cursor is None:
        cursor = {}
    client = await verified(hass, entry)
    status = entry.runtime_data.data
    if not status.mqtt_call_events:
        raise StationError("wrong_station")
    actions = ActionEvents()
    epoch = None
    # Frames up to this number were sent before this connection: missed ones.
    missed = -1
    async with aclosing(client.events(cursor.get("number"))) as events:
        async for number, kind, data in events:
            # All numbered events share one sequence. Only closing frames
            # from a replay may update the registry, never live subscribers.
            if type(number) is int:
                cursor["number"] = number
                if number <= missed:
                    if kind == "frame" and on_frame and caught_up(data.get("frame")):
                        on_frame(data["frame"], None)
                    continue
            if (
                on_session
                and type(number) is int
                and kind in ("frame", "request", "call", "local_rtc", "monitor")
            ):
                on_session(kind, data, f"{epoch}-{number}" if epoch else None)
            if kind in ("ready", "link"):
                if data.get("broker") is not True:
                    raise StationError("cannot_connect")
                actions = ActionEvents()
                if kind == "ready":
                    observed = data.get("epoch")
                    epoch = observed if isinstance(observed, str) and observed else None
                    last = data.get("last")
                    if type(last) is int:
                        previous = cursor.get("number")
                        if previous is None or previous > last:
                            cursor["number"] = last
                        if previous is not None:
                            missed = last
                            if on_modules is not None:
                                on_modules()
                on_event("ready")
            elif kind in ("request", "service"):
                if number is not None:
                    actions.observe(
                        kind,
                        data,
                        entry.runtime_data.data,
                    )
            elif kind == "monitor":
                if on_modules is not None and data.get("method") == "vde.onModules":
                    on_modules()
                    actions = ActionEvents()
            elif kind == "frame":
                frame = data.get("frame")
                if on_frame is not None:
                    on_frame(
                        frame,
                        f"{epoch}-{number}" if epoch and number is not None else None,
                    )
                if number is not None:
                    action = actions.observe(
                        kind,
                        data,
                        entry.runtime_data.data,
                    )
                    if action:
                        on_event(*action)
                if event := frame_event(frame):
                    on_event(*event)


class BusFeed:
    """The one subscription of an entry to the agent's bus frames.

    It runs whenever the station reports MQTT call events, whether or not an
    event entity is enabled and through failed status polls, and feeds the
    call registry before its listeners (the event entities). The entrance
    camera's ring preview gets the live frames and monitor reports from it.
    """

    # Pauses after consecutive failed connections; a connection that reached
    # the agent starts again with the first. A good status poll ends a pause.
    RECONNECT_SECONDS = 2
    PAUSES = (10, 20, 40, 80, 160, 300)

    def __init__(self, hass, entry, coordinator, registry):
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.registry = registry
        # Objects with received(kind, address=None) and lost().
        self.listeners = set()
        self.ready = False
        self.task = None
        self.closed = False
        # Where the agent's frames stand, kept across reconnects.
        self.cursor = {}
        self.sessions = SessionDiagnostics()
        self.station_address = None
        self.unlock = None
        self.arm_request = None
        # The entrance camera's RingPreview, while the camera is added.
        self.preview = None
        self._wake = asyncio.Event()
        self.connected = asyncio.Event()

    @callback
    def _session(self, kind, data, call_id):
        if asyncio.current_task() is self.task and self.ready:
            previous = self.sessions.intercom
            self.sessions.observe(kind, data, call_id)
            if self.preview is not None and kind in ("frame", "monitor"):
                self.preview.feed(kind, data, call_id)
            if kind == "call" and self.unlock:
                if data.get("ended"):
                    self.unlock.cancel()
                else:
                    self.unlock.dispatch()
            if kind != "frame":
                return
            frame = data.get("frame")
            request = self.sessions.intercom
            current = (
                self.coordinator.intercom_call or self.coordinator.intercom_pending
            )
            if current and (
                frame == bus_frames.IDLE_STATUS
                or bus_frames.intercom_end(frame, current[2]) == current[0].code
                or (request and request != current[0])
                or self.sessions.kind in ("view", "home_call", "outdoor_call")
            ):
                clear_intercom(self.hass, self.entry)
            if request != previous and self.coordinator.door_stream:
                self.coordinator.door_stream.notify()
            if request and request != previous:
                self._event(
                    "intercom_call",
                    {
                        "direction": request.direction,
                        "call_type": request.kind,
                        "peer_address": request.peer,
                    },
                )

    @callback
    def stream_changed(self):
        if self.ready:
            self.sessions.stream_changed(self.coordinator.door_stream)

    @callback
    def sync(self):
        """Run while the last status read offers MQTT call events."""
        data = self.coordinator.data
        wanted = not self.closed and data is not None and data.mqtt_call_events
        if wanted:
            address = getattr(data, "raw", {}).get("station_address")
            if address != self.station_address:
                if self.unlock:
                    self.unlock.cancel()
                self.station_address = address
                clear_intercom(self.hass, self.entry)
                self.sessions.reset(address)
        if wanted and self.task is None:
            self.task = self.entry.async_create_background_task(
                self.hass, self._watch(), "BTicino C3X2 bus frames"
            )
        elif wanted and not self.ready and self.coordinator.last_update_success:
            # The agent answers again: no need to wait out a long pause.
            self._wake.set()
        elif not wanted and self.task is not None:
            self.task.cancel()
            self.task = None
            self._lost()

    async def close(self):
        if self.unlock:
            self.unlock.cancel()
        self.closed = True
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.ready = False
        self.connected.clear()
        clear_intercom(self.hass, self.entry)
        self.sessions.reset()

    @callback
    def _frame(self, frame, call_id):
        if asyncio.current_task() is self.task:
            self.registry.frame(frame, call_id)
            if self.unlock:
                self.unlock.observe(frame, call_id)
            if bus_frames.message_changed(frame):
                self.coordinator.messages_changed()

    @callback
    def _event(self, kind, address=None):
        if asyncio.current_task() is not self.task:
            return
        self.ready = True
        self.connected.set()
        if kind == "ready":
            clear_intercom(self.hass, self.entry)
            self.arm_request = None
            if self.unlock:
                self.unlock.cancel()
            self.sessions.reset(self.station_address)
        elif kind in (
            "door_unlock_started",
            "activation_executed",
            "stair_light_activated",
        ):
            self.sessions.command(kind, address["source"])
        for listener in tuple(self.listeners):
            listener.received(kind, address)

    @callback
    def _modules(self):
        if asyncio.current_task() is self.task:
            if self.unlock:
                self.unlock.cancel()
            self.coordinator.modules_changed()

    @callback
    def _lost(self):
        self.arm_request = None
        if self.unlock:
            self.unlock.cancel()
        self.ready = False
        self.connected.clear()
        clear_intercom(self.hass, self.entry)
        self.sessions.reset()
        if self.preview is not None:
            self.preview.lost()
        for listener in tuple(self.listeners):
            listener.lost()

    async def _watch(self):
        failures = 0
        while True:
            try:
                await observe(
                    self.hass,
                    self.entry,
                    self._event,
                    self._frame,
                    self.cursor,
                    self._modules,
                    self._session,
                )
            except StationError as err:
                _LOGGER.debug("Bus frames not received: %s", err)
            established = self.ready
            if established:
                failures = 0
                if pool := agent_transport.current(self.hass, self.entry.data):
                    await pool.reset()
            pause = (
                self.RECONNECT_SECONDS
                if established
                else self.PAUSES[min(failures, len(self.PAUSES) - 1)]
            )
            if not established:
                failures += 1
            self._lost()
            self._wake.clear()
            try:
                async with asyncio.timeout(pause):
                    await self._wake.wait()
            except TimeoutError:
                pass
