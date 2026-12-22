"""How a call of an outdoor unit went: answered, ended or missed.

One watcher per entry follows the station's sessions and the visit journal
and reports each outcome to the call outcome entity of the unit that rang.
"""

import asyncio

from homeassistant.core import callback

from .answer_source import WINDOW
from .call_registry import entry_call_registry, unit_id_from_where

# An answer whose source is read from what followed it, not confirmed.
INFERRED = ("app", "display")
CALL = "outdoor_call"
# Call ids whose unit is still kept for the end of their session.
KEPT = 4


class CallOutcomes:
    """Find the unit of each outcome; entities listen by their unit id."""

    def __init__(self, entry):
        self.entry = entry
        self.coordinator = entry.runtime_data
        self.feed = self.coordinator.feed
        # Unit id -> its call outcome entity.
        self.listeners = {}
        self.units = {}
        self.pending_answer = None
        self.answer_fields = None
        self.reset()

    @property
    def live(self):
        return bool(
            self.coordinator.last_update_success
            and self.coordinator.data.mqtt_call_events
            and self.feed.ready
        )

    @property
    def journal(self):
        snapshots = getattr(self.coordinator, "snapshots", None)
        return snapshots.journal if snapshots is not None else None

    @callback
    def start(self):
        """Listen until the returned callback stops it."""
        sessions = self.feed.sessions
        journal = self.journal
        sessions.listeners.add(self.session)
        self.feed.listeners.add(self)
        if journal is not None:
            journal.missed_listeners.add(self.missed)

        @callback
        def stop():
            self.cancel_answer()
            sessions.listeners.discard(self.session)
            self.feed.listeners.discard(self)
            if journal is not None:
                journal.missed_listeners.discard(self.missed)

        return stop

    @callback
    def reset(self):
        self.cancel_answer()
        sessions = self.feed.sessions
        self.previous = sessions.previous
        self.started = sessions.started
        self.answered = sessions.phase == "answered"

    @callback
    def received(self, kind, data=None):
        if kind == "ready":
            self.lost()

    @callback
    def lost(self):
        """The feed went or came back: no outcome of before it is reported."""
        self.reset()
        for entity in tuple(self.listeners.values()):
            entity.async_write_ha_state()

    def unit(self, call_id, camera=None):
        """The unit the call rang at, as its doorbell event named it.

        It is kept by call id while the call lasts: an ended session names
        no address.
        """
        registry = entry_call_registry(self.entry)
        call = registry.call if registry is not None else None
        if call_id and call is not None and call.call_id == call_id and call.unit:
            unit = call.unit
        elif camera and call_id not in self.units:
            unit = unit_id_from_where(camera)
        else:
            return self.units.get(call_id)
        if call_id:
            self.units.pop(call_id, None)
            self.units[call_id] = unit
            while len(self.units) > KEPT:
                del self.units[next(iter(self.units))]
        return unit

    def _report(self, unit, trigger, event_type, fields):
        entity = self.listeners.get(unit)
        if entity is None:
            return
        registry = entry_call_registry(self.entry)
        entity.outcome(
            trigger,
            event_type,
            {
                **fields,
                "unit": unit,
                "unit_name": registry.unit_name(unit) if registry else None,
                "session_kind": CALL,
            },
        )

    @callback
    def missed(self, item):
        if self.live:
            self._report(
                item["unit"], "call_missed", "missed", {"call_id": item["call_id"]}
            )

    @callback
    def cancel_answer(self):
        if self.pending_answer:
            self.pending_answer.cancel()
            self.pending_answer = None

    @callback
    def _answer(self):
        self.cancel_answer()
        if not self.answered and self.live:
            self.answered = True
            unit, fields = self.answer_fields
            self._report(unit, "call_answered", "answered", fields)

    @callback
    def session(self):
        s = self.feed.sessions
        if not self.live:
            self.reset()
            return
        if s.kind == CALL and s.ring_id:
            # Keep the unit while the call is the registry's.
            self.unit(s.ring_id, s.camera)
        if self.started != s.started and self.pending_answer:
            if s.previous is not None:
                self._answer()
            else:
                self.cancel_answer()
        if s.previous is not self.previous:
            self.previous = p = s.previous
            if p and p["kind"] == CALL and p["end"] in ("idle", "ended"):
                self._report(
                    self.unit(p["call_id"]),
                    "call_ended",
                    "ended",
                    {"call_id": p["call_id"], "duration_ms": p["duration_ms"]},
                )
        if self.started != s.started:
            self.started = s.started
            self.answered = False
        if s.kind == CALL and s.phase == "answered" and not self.answered:
            # Wait briefly for the pickup evidence that can follow an answer.
            source = s.current_answer or "unknown"
            self.answer_fields = (
                self.unit(s.ring_id, s.camera),
                {
                    "source": source,
                    "attribution": (
                        "confirmed"
                        if source == "ha"
                        else "inferred"
                        if source in INFERRED
                        else None
                    ),
                    "call_id": s.ring_id,
                },
            )
            if s.current_answer:
                self._answer()
            elif self.pending_answer is None:
                self.pending_answer = asyncio.get_running_loop().call_later(
                    WINDOW, self._answer
                )
