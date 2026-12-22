"""Passive observations scoped to one uninterrupted station feed."""

import asyncio
import re
from collections import deque
from time import monotonic

from . import bus_frames
from .answer_source import WINDOW, AnswerSource

_BUSY = re.compile(r"\*8\*201#([01])\*(1[0-9]{1,2})##")
_STATE = re.compile(r"\*#8\*\*35\*([1-9][0-9]{0,2})\*0\*0##")
_VIEW = re.compile(r"\*8\*1#5#4#[0-9]{1,5}\*([0-9]{1,4})##")
SESSION_ERRORS = (
    "station_busy",
    "session_busy",
    "native_session_busy",
    "media_busy",
    "bus_unavailable",
    "broker_disconnected",
    "call_service_disconnected",
    "close_unconfirmed",
    "accept_unconfirmed",
    "cannot_connect",
    "state_unknown",
    "local_rtc_unavailable",
    "video_unavailable",
    "session_expired",
    "timeout",
    "picture_stalled",
    "no_picture",
    "invalid_auth",
    "wrong_station",
    "unknown_unit",
    "no_call",
    "no_session",
    "invalid_request",
    "invalid_response",
    "wrong_role",
    "duplicate_offer",
    "reservation_rejected",
    "offer_rejected",
    "answer_rejected",
    "ice_rejected",
    "event_epoch_changed",
    "event_gap",
    "owner_changed",
    "owner_unavailable",
    "owner_lease_changed",
    "ownership_lost",
    "peer_replaced",
    "capture_in_use",
    "capture_replaced",
    "capture_withdrawn",
    "event_overflow",
    "invalid_command",
    "local_ice_unavailable",
    "media_event_invalid",
    "station_ice_invalid",
    "station_sdp_invalid",
    "signalling_rejected",
    "worker_disconnected",
    "worker_exited",
    "worker_failed",
    "worker_protocol",
    "station_dns_failed",
    "route_unavailable",
    "udp_bind_failed",
    "ambiguous_udp_route",
    "unsupported_receiver",
    "opus_unavailable",
    "h264_unavailable",
    "browser_h264_missing",
    "browser_offer_invalid",
    "browser_connect_failed",
    "browser_timeout",
    "invalid_media_data",
    "media_dependency",
    "operation_failed",
    "call_service_unavailable",
    "call_service_handshake_failed",
    "allocation_failed",
    "ice_limit",
    "invalid_init",
    "invalid_mode",
    "invalid_module_id",
    "local_claim_rejected",
    "local_command_rejected",
    "media_disconnected",
    "media_retired",
    "owner_lease_failed",
    "owner_revoked",
    "remote_answer_rejected",
    "remote_ice_rejected",
    "native_accept_rejected",
    "media_service_disconnected",
    "media_service_unavailable",
    "native_bind_failed",
    "native_buffer_rejected",
    "native_capture_mismatch",
    "native_capture_replaced",
    "native_end_rejected",
    "native_home_channel_rejected",
    "native_incoming_rejected",
    "native_json_failed",
    "native_media_failed",
    "native_media_rejected",
    "native_media_retired",
    "native_offer_missing",
    "native_ownership_lost",
    "native_request_failed",
    "native_rpc_timeout",
    "native_start_failed",
    "native_view_rejected",
    "native_view_send_failed",
    "native_view_unanswered",
    "agent_error",
)
_STAGES = {
    "preflight",
    "reserve",
    "subscribe",
    "receive_offer",
    "prepare_answer",
    "prepare_offer",
    "advertise",
    "send_offer",
    "send_answer",
    "receive_answer",
    "apply_answer",
    "send_ice",
    "apply_ice",
    "station_report",
    "receive_picture",
    "browser",
}
MAX_AGE = 600

_MEDIA_EVENTS = {
    "webrtc.onIncomingStream": "webrtc_incoming_stream",
    "webrtc.onSdp": "webrtc_sdp",
    "webrtc.onIce": "webrtc_ice",
    "webrtc.onBufferTrigger": "webrtc_buffer_trigger",
}

# Context for the numeric observation, never evidence of a particular caller.
_SCS_LABELS = {
    0: "idle",
    1: "starting",
    2: "call_setup",
    3: "camera_view",
    4: "waiting",
    5: "outgoing",
    6: "communication",
    7: "answering_machine",
    8: "greeting",
    9: "recording",
    10: "stopping",
    11: "alarm_recording",
    12: "media",
}


class SessionDiagnostics:
    """Track independent display, call and media observations without polling."""

    def __init__(self):
        self.listeners = set()
        self.timer = None
        self.end_timer = None
        self.error_sequence = 0
        self.history = deque(maxlen=24)
        self.reset()

    def reset(self, station=None):
        self.station = (
            f"1{station}" if type(station) is int and 0 <= station <= 99 else None
        )
        self.history.clear()
        self.command_sources = {}
        self.overlaps = deque(maxlen=8)
        self.outdoor_calls = deque(maxlen=8)
        self.busy = self.error = self.error_stage = self.media = None
        self.last_answer = self.last_duration = self.previous = None
        self._clear()
        self._notify()

    def command(self, kind, source):
        if kind in (
            "door_unlock_started",
            "activation_executed",
            "stair_light_activated",
        ):
            counts = self.command_sources.setdefault(kind, {})
            if source not in ("agent", "station", "service", "bus"):
                source = "unknown"
            counts[source] = counts.get(source, 0) + 1

    def _overlap(self, incoming, outcome):
        if self.kind == "outdoor_call" and outcome == "retained":
            self.pickup.reset_stream()
        self.overlaps.append(
            {
                "active": self.kind,
                "incoming": incoming,
                "outcome": outcome,
                "display_busy": self.busy,
            }
        )

    def _clear(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.end_timer:
            self.end_timer.cancel()
        self.end_timer = None
        self.intercom = None
        self.pickup = AnswerSource()
        self.scs = self.kind = self.started = self.origin = self.camera = None
        self.phase = self.recipient = self.ring_id = self.generation = None
        self.called = self.ring_type = self.pending = None
        # HA ended its own session; the station may still be closing it.
        self.closing = False
        self.video = self.picture = False
        self.first_picture_ms = self.current_answer = self.current_error = None
        self.codes = deque(maxlen=16)

    def _notify(self):
        snapshot = self._snapshot()
        if not self.history or self.history[-1][1] != snapshot:
            self.history.append((monotonic(), snapshot))
        for listener in tuple(self.listeners):
            listener()

    def _tick(self):
        self.timer = None
        if self.started is None:
            return
        if monotonic() - self.started >= MAX_AGE:
            # Missing an end signal does not establish idle.
            self._end(reason="expired")
        else:
            remaining = MAX_AGE - (monotonic() - self.started)
            self.timer = asyncio.get_running_loop().call_later(remaining, self._tick)
            return
        self._notify()

    def _start(self, kind, origin=None):
        # A status frame can precede the request that identifies the session.
        identifying = self.kind == "other" and self.scs == 1 and kind != "other"
        if self.started is not None and not identifying:
            self._overlap(kind, "replaced")
            self._end(reason="replaced")
        if not identifying:
            self._clear()
            self.started = monotonic()
            self.timer = asyncio.get_running_loop().call_later(MAX_AGE, self._tick)
        self.kind = kind
        self.origin = origin
        self.media = self.error = self.error_stage = None

    def _end(self, *, idle=False, reason="ended"):
        if self.started is not None:
            elapsed = monotonic() - self.started
            self.last_duration = int(elapsed)
            self.previous = {
                "kind": self.kind,
                "call_id": self.ring_id,
                "origin": self.origin,
                "phase": self.phase,
                "duration_ms": round(elapsed * 1000),
                "end": "idle" if idle else reason,
                "picture": self.picture,
                "first_picture_ms": self.first_picture_ms,
                "answer": self.current_answer,
                "pickup_signals": self.pickup.signals(),
                "recipient": self.recipient,
                "error": self.current_error,
                "error_stage": self.error_stage if self.current_error else None,
                "scs_codes": list(self.codes),
            }
            if self.kind == "outdoor_call":
                self.outdoor_calls.appendleft(
                    (
                        self.started,
                        {
                            "phase": self.phase,
                            "recipient": self.recipient,
                            "answer": self.current_answer,
                            "evidence": self.attributes()["answer_evidence"],
                            "signals": self.pickup.signals(),
                            "scs_codes": list(self.codes),
                            "error": self.current_error,
                            "offsets_ms": self.pickup.timings(),
                            "duration_ms": self.previous["duration_ms"],
                            "end": self.previous["end"],
                        },
                    )
                )
        origin = self.origin
        self._clear()
        if idle:
            self.kind = "idle"
            self.scs = 0
        elif origin == "ha":
            self.closing = True

    def _expire_release(self):
        self.end_timer = None
        self._end()
        self._notify()

    def failure(self, reason, stage="station_report"):
        self.error_sequence += 1
        self.error = (
            reason
            if isinstance(reason, str) and reason in SESSION_ERRORS
            else "agent_error"
        )
        if self.started is not None:
            self.current_error = self.error
        self.error_stage = (
            stage if isinstance(stage, str) and stage in _STAGES else None
        )
        self._notify()

    def observe(self, kind, data, call_id):
        """Keep only classified fields. Global media signals cannot identify a caller."""
        if kind == "frame" and isinstance(frame := data.get("frame"), str):
            if frame.startswith("*#7**31#"):
                before = self.pickup.channel
                source = self.pickup.audio(frame)
                if source and self.last_answer is None:
                    self.current_answer = self.last_answer = source
                if before != self.pickup.channel:
                    self._notify()
                return
            if not frame.startswith(("*8*", "*#8**35*")):
                return
            self._frame(frame, call_id)
        elif kind == "request" and self.station:
            if self.phase == "ringing":
                self.pickup.request(data.get("frame"), data.get("own"))
            where = bus_frames.frame_unit(data.get("frame"), f"*8*4#{self.station}*")
            if where and type(data.get("own")) is bool:
                self.pending = (where, monotonic(), "agent" if data["own"] else "local")
            return
        elif kind == "call" and self.kind == "outdoor_call":
            generation = data.get("generation")
            if type(generation) is not int or (
                self.generation is not None and generation != self.generation
            ):
                return
            if data.get("ended") is True:
                if generation != self.generation:
                    return
                # A routing release can precede the answer. Wait briefly for it.
                if self.phase == "ringing" and self.pickup.remote_pending():
                    if not self.end_timer:
                        self.end_timer = asyncio.get_running_loop().call_later(
                            WINDOW, self._expire_release
                        )
                else:
                    self._end()
            elif (
                self.ring_id
                and data.get("call_id") == self.ring_id
                and data.get("recipient") in ("ha", "app", "none")
            ):
                if self.recipient != data["recipient"]:
                    self.pickup.reset_stream()
                self.recipient = data["recipient"]
                self.generation = generation
            else:
                return
        elif kind == "local_rtc":
            event = data.get("event")
            if event not in ("offer", "answer", "ready", "accepted", "failed", "ended"):
                return
            self.media = f"agent_{event}"
            if event == "failed":
                self.failure(data.get("error"))
                return
        elif kind == "monitor":
            method = data.get("method")
            if not isinstance(method, str) or method not in _MEDIA_EVENTS:
                return
            if self.recipient == "app":
                if method == "webrtc.onSdp" and (
                    self.phase == "ringing" or self.pickup.candidate == "app"
                ):
                    self.pickup.reset_stream(negotiated=True)
                elif self.phase == "ringing" and method == "webrtc.onIncomingStream":
                    self.pickup.incoming_stream()
            self.media = _MEDIA_EVENTS[method]
        else:
            return
        self._notify()

    def _frame(self, frame, call_id):
        own = self.station
        if m := _BUSY.fullmatch(frame):
            if own == m[2]:
                self.busy = m[1] == "1"
                if self.kind == "outdoor_call":
                    self.pickup.indicate(self.busy)
        elif frame == bus_frames.IDLE_STATUS:
            self._end(idle=True)
        elif m := _STATE.fullmatch(frame):
            # Until idle, the station's frames after HA's own session belong
            # to it; a new session starts with state 1.
            if self.kind in (None, "idle") and (not self.closing or m[1] == "1"):
                self._start("other")
            self.scs = int(m[1])
            if not self.codes or self.codes[-1] != self.scs:
                self.codes.append(self.scs)
        elif ring := bus_frames.ring(frame):
            if own and ring.station != own:
                return
            if (
                self.kind != "outdoor_call"
                or self.called != ring.station
                or self.ring_type != ring.type
                or self.end_timer
            ):
                self._start("outdoor_call", "entrance")
                self.ring_id = call_id
                self.called = ring.station
                self.ring_type = ring.type
                self.phase = "ringing"
                self.video = ring.video
        elif caller := bus_frames.caller(frame):
            if (
                self.kind == "outdoor_call"
                and self.video
                and caller[0] == "4"
                and self.camera is None
            ):
                self.camera = caller[1]
        elif answer := bus_frames.answer(frame):
            if (
                self.kind == "outdoor_call"
                and answer.station == self.called
                and answer.type == self.ring_type
            ):
                if self.end_timer:
                    self.end_timer.cancel()
                    self.end_timer = None
                if self.phase != "answered":
                    self.last_answer = None
                    if self.video and answer.video:
                        self.pickup.answer(self.recipient)
                self.phase = "answered"
        elif m := _VIEW.fullmatch(frame):
            if own and m[1] == own and self.kind != "view":
                if self.kind in ("outdoor_call", "home_call"):
                    self._overlap("view", "retained")
                    return
                pending = self.pending
                self._start("view")
                self.pending = pending
                self.phase = "requested"
        elif where := bus_frames.frame_unit(frame, "*8*9#5#4*"):
            if self.kind == "view" and self.origin != "ha":
                if self.camera == where and not self.pending:
                    return
                self.camera = where
                self.origin = None
                if (
                    self.pending
                    and self.pending[0] == where
                    and monotonic() - self.pending[1] <= 2
                ):
                    self.origin = self.pending[2]
                self.pending = None
        elif request := bus_frames.intercom(frame, own):
            if self.kind in ("outdoor_call", "home_call", "view"):
                self._overlap("intercom", "retained")
                return
            if request != self.intercom:
                self._start(
                    "intercom", "station" if request.direction == "outgoing" else "bus"
                )
                self.intercom = request
                self.phase = "requested"
        elif (
            self.intercom and bus_frames.intercom_end(frame, own) == self.intercom.code
        ):
            self._end()

    def _picture_received(self, stream):
        if not self.picture and stream.pictures > 0:
            self.picture = True
            self.first_picture_ms = round((monotonic() - self.started) * 1000)

    def stream_changed(self, stream):
        """Keep the incoming ring distinct from the participant answering it."""
        kind = stream.kind
        if kind == "waiting" and self.kind != "outdoor_call":
            self.error = self.error_stage = self.media = None
        if kind in ("view", "home_call"):
            if self.kind in (None, "idle", "other") or (
                self.kind == kind and self.origin == "ha"
            ):
                if self.kind != kind:
                    self._start(kind, "ha")
                if kind == "view":
                    self.camera = stream.view_where
                    self._picture_received(stream)
                    self.phase = "picture" if self.picture else "starting"
                else:
                    self.phase = "answered" if stream.answered else "starting"
        elif kind == "call" and self.kind == "outdoor_call":
            if self.ring_id and self.ring_id == stream.ring_id:
                self._picture_received(stream)
                if stream.answered:
                    if self.end_timer:
                        self.end_timer.cancel()
                        self.end_timer = None
                    self.current_answer = self.last_answer = "ha"
                    self.phase = "answered"
        elif kind is None and self.origin == "ha":
            self._end()
        self._notify()

    def values(self):
        return {
            "active_session": self.kind,
            "session_origin": self.origin,
            "session_duration": None
            if self.started is None
            else int(monotonic() - self.started),
            "active_camera": self.camera,
            "scs_state": self.scs,
            "display_busy": self.busy,
            "last_session_error": self.error,
            "last_answer_source": self.last_answer,
        }

    def attributes(self):
        return {
            "phase": self.phase,
            "scs_context": _SCS_LABELS.get(self.scs),
            "scs_codes": list(self.codes),
            "answer_source": self.current_answer,
            "pickup_signals": self.pickup.signals(),
            "answer_evidence": (
                "confirmed"
                if self.current_answer == "ha"
                else "inferred"
                if self.current_answer
                else None
            ),
            "first_picture_ms": self.first_picture_ms,
            "intercom_kind": self.intercom.kind if self.intercom else None,
            "intercom_direction": self.intercom.direction if self.intercom else None,
            "recipient": self.recipient,
            "ha_picture_received": self.picture,
            "last_media_event": self.media,
            "last_error_stage": self.error_stage,
            "last_duration_seconds": self.last_duration,
        }

    def _snapshot(self):
        values = self.values()
        del values["active_camera"], values["session_duration"]
        return {**values, **self.attributes()}

    def report(self):
        now = monotonic()
        return {
            **self._snapshot(),
            "previous_session": self.previous,
            "outdoor_calls": [
                {"started_seconds_ago": round(now - at, 1), **call}
                for at, call in self.outdoor_calls
            ],
            "command_sources": {k: dict(v) for k, v in self.command_sources.items()},
            "overlaps": list(self.overlaps),
            "session_duration": self.values()["session_duration"],
            "transitions": [
                {"seconds_ago": round(now - at, 1), **state}
                for at, state in self.history
            ],
        }
