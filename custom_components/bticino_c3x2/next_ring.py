"""A single, short-lived unlock request bound to one live outdoor ring."""

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from . import bus_frames
from .api import DOMAIN, StationError, agent
from .control import press_target
from .service_target import invalid
from .unit_entity import unit_unique_id
from .unit_platforms import unit_lock


def _button(feed, unit_id):
    entity_id = er.async_get(feed.hass).async_get_entity_id(
        "button", DOMAIN, unit_unique_id(feed.entry, unit_id, "door")
    )
    state = feed.hass.states.get(entity_id) if entity_id else None
    return entity_id if state and state.state != "unavailable" else None


async def arm_next_ring(hass, target, *, minutes):
    """Arm one entrance or cancel the pending request for that entrance."""
    feed = target.entry.runtime_data.feed
    if not target.unit_id:
        raise invalid("next_ring_target")
    if not minutes:
        feed.arm_request = None
        if feed.unlock and feed.unlock.unit_id == target.unit_id:
            feed.unlock.cancel()
        return
    if feed.arm_request is not None or feed.unlock or not feed.ready:
        raise invalid("next_ring_unavailable")
    request = feed.arm_request = object()
    # Do not let a queued ring that predates arming consume the window.
    try:
        state = await agent(hass, target.entry.data).state()
    except StationError:
        raise invalid("next_ring_unavailable") from None
    finally:
        pending = feed.arm_request is request
        if pending:
            feed.arm_request = None
    if not pending:
        raise invalid("next_ring_unavailable")
    last = state.get("last_event")
    if (
        state.get("identity") != target.entry.unique_id
        or state.get("broker") is not True
        or type(last) is not int
        or last < 0
    ):
        raise invalid("next_ring_unavailable")
    unit = feed.registry.unit(target.unit_id)
    if (
        not unit
        or not (lock := unit_lock(feed.coordinator.data, unit))
        or lock.ambiguous_press
    ):
        raise invalid("next_ring_target")
    button = _button(feed, unit.id)
    if not button or feed.registry.table.unique_caller(unit.where) != unit:
        raise invalid("next_ring_target")
    if (
        feed.unlock
        or not feed.sessions.station
        or feed.registry.current_call
        or feed.sessions.kind not in (None, "idle")
        or not feed.ready
        or feed.closed
        or not feed.coordinator.last_update_success
        or feed.coordinator.modules_stale
    ):
        raise invalid("next_ring_unavailable")
    feed.unlock = NextRing(feed, unit, button, lock, minutes, last)
    feed.unlock.report("armed")


class NextRing:
    """Consume before dispatch. Never carry an arm across connections."""

    def __init__(self, feed, unit, button, lock, minutes, last):
        self.feed = feed
        self.unit_id = unit.id
        self.where = unit.where
        self.button = button
        self.lock = lock
        self.station = feed.sessions.station
        self.number = max(last, feed.cursor.get("number", -1))
        self.ring_id = None
        self.sent = False
        self.deadline = feed.hass.loop.time() + minutes * 60
        self.timer = feed.hass.loop.call_at(self.deadline, self.cancel, "expired")

    def report(self, status):
        self.feed.hass.bus.async_fire(
            f"{DOMAIN}_next_ring", {"entity_id": self.button, "status": status}
        )

    def cancel(self, status="cancelled"):
        if self.feed.unlock is self:
            self.feed.unlock = None
            self.timer.cancel()
            self.report(status)

    def observe(self, frame, event_id):
        ring = bus_frames.ring(frame)
        caller = bus_frames.caller(frame)
        if not (ring or caller):
            if self.ring_id and (
                frame == bus_frames.IDLE_STATUS or bus_frames.answer(frame)
            ):
                self.cancel()
            return
        epoch, _, number = (event_id or "").rpartition("-")
        if not epoch or not number.isdecimal() or int(number) <= self.number:
            self.cancel()
            return
        self.number = int(number)
        if ring:
            if not ring.video or ring.station != self.station:
                self.cancel()
            elif self.ring_id is None:
                self.ring_id = event_id
                self.deadline = min(self.deadline, self.feed.hass.loop.time() + 2)
                self.timer.cancel()
                self.timer = self.feed.hass.loop.call_at(
                    self.deadline, self.cancel, "expired"
                )
            return
        if not self.ring_id:
            return
        if caller != ("4", self.where) or epoch != self.ring_id.rpartition("-")[0]:
            self.cancel()
            return
        self.dispatch()

    def current(self):
        feed = self.feed
        session = feed.sessions
        call = feed.registry.current_call
        unit = feed.registry.table.unique_caller(self.where)
        return bool(
            feed.unlock is self
            and feed.ready
            and not feed.closed
            and feed.hass.loop.time() < self.deadline
            and feed.coordinator.last_update_success
            and not feed.coordinator.modules_stale
            and session.kind == "outdoor_call"
            and session.phase == "ringing"
            and session.called == self.station
            and session.camera == self.where
            and not session.end_timer
            and session.generation is not None
            and call
            and call.call_id == self.ring_id == session.ring_id
            and call.state == "ringing"
            and call.attribution == "caller_frame"
            and call.unit == self.unit_id
            and unit
            and unit.id == self.unit_id
            and unit_lock(feed.coordinator.data, unit) == self.lock
            and _button(feed, self.unit_id) == self.button
        )

    def dispatch(self):
        if self.ring_id and not self.sent and self.current():
            self.sent = True
            self.feed.entry.async_create_background_task(
                self.feed.hass, self._press(), "C3X2 next ring"
            )

    async def _press(self):
        try:
            await press_target(
                self.feed.hass, self.feed.entry, self.lock, guard=self.current
            )
        except HomeAssistantError as err:
            self.cancel(
                "unknown"
                if err.translation_key == "command_outcome_unknown"
                else "failed"
            )
        else:
            self.cancel("requested")
        finally:
            self.cancel()


async def unlock_call(hass, target, *, call_id, button):
    """Bind the physical press to the ring and entrance shown to the user."""
    feed = target.entry.runtime_data.feed
    registry = feed.registry
    unit = registry.unit(target.unit_id) if target.unit_id else None
    lock = unit_lock(feed.coordinator.data, unit) if unit else None
    generation = feed.sessions.generation

    def current():
        session = feed.sessions
        active = registry.current_call
        return bool(
            unit
            and lock
            and feed.ready
            and not feed.closed
            and feed.coordinator.last_update_success
            and not feed.coordinator.modules_stale
            and active
            and active.kind == "ring"
            and active.state in ("ringing", "answered")
            and active.call_id == call_id == session.ring_id
            and active.attribution == "caller_frame"
            and active.unit == unit.id
            and session.kind == "outdoor_call"
            and not session.end_timer
            and session.phase in ("ringing", "answered")
            and session.called == session.station
            and generation is not None
            and session.generation == generation
            and (not session.video or session.camera)
            and registry.table.unique_caller(session.camera or unit.where) == unit
            and unit_lock(feed.coordinator.data, unit) == lock
            and _button(feed, unit.id) == button
        )

    if not current():
        raise invalid("call_not_current")
    await press_target(hass, target.entry, lock, guard=current)
