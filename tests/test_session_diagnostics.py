"""Simulated session transitions and diagnostic privacy boundaries."""

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from custom_components.bticino_c3x2 import floor_bus
from custom_components.bticino_c3x2 import session_diagnostics as diag
from custom_components.bticino_c3x2.bus_frames import IDLE_STATUS

RING = "*8*1#1#4#57*147##"
VIEW = "*8*1#5#4#263*147##"


def frame(state, text, seq="epoch-1"):
    state.observe("frame", {"frame": text}, seq)


def test_idle_is_independent_of_display_and_errors_are_redacted(monkeypatch):
    async def run():
        state = diag.SessionDiagnostics()
        clock = [1]
        monkeypatch.setattr(diag, "monotonic", lambda: clock[0])
        state.reset(47)
        frame(state, "*8*201#1*148##")
        assert state.busy is None
        frame(state, "*8*201#1*147##")
        assert state.busy and state.kind is None
        frame(state, "*#8**35*6*0*0##")
        assert state.scs == 6 and state.kind == "other"
        clock[0] += 12
        frame(state, IDLE_STATUS)
        assert state.busy and state.kind == "idle" and state.scs == 0
        assert state.last_duration == 12
        frame(state, "*8*201#0*147##")
        assert state.busy is False
        state.observe(
            "local_rtc",
            {"event": "failed", "error": "session_busy", "sdp": "private"},
            None,
        )
        assert state.error == "session_busy"
        state.failure("secret")
        assert state.error == "agent_error"
        assert not any(
            key in json.dumps(state.report())
            for key in ["secret", "private", "active_camera", "epoch"]
        )
        for _ in range(30):
            frame(state, "*8*201#1*147##")
            frame(state, "*8*201#0*147##")
        assert len(state.report()["transitions"]) == 24
        state.reset()
        assert state.busy is state.kind is state.error is None
        assert len(state.history) == 1

    asyncio.run(run())


def test_assignment_is_not_acceptance_and_old_calls_cannot_claim_a_ring():
    async def run():
        state = diag.SessionDiagnostics()
        state.reset(47)
        frame(state, RING)
        frame(state, RING, "epoch-2")
        frame(state, "*8*9#1#4*263#7##")
        assert state.camera == "263#7"
        state.observe(
            "call", {"call_id": "epoch-1", "generation": 1, "recipient": "app"}, None
        )
        assert state.recipient == "app" and state.last_answer is None
        frame(state, "*8*2#1#4*148##")
        assert state.phase == "ringing"
        frame(state, "*8*2#1#4*147##")
        assert state.phase == "answered" and state.last_answer is None
        stream = SimpleNamespace(
            kind="call", ring_id="old-1", pictures=2, answered=True
        )
        state.stream_changed(stream)
        assert state.last_answer is None and not state.picture
        stream.ring_id = "epoch-1"
        state.stream_changed(stream)
        assert state.last_answer == "ha" and state.picture
        assert "263#7" not in json.dumps(state.report())
        state.observe("call", {"ended": True, "generation": 2}, None)
        assert state.kind == "outdoor_call"
        state.observe("call", {"ended": True, "generation": 1}, None)
        assert state.kind is state.camera is state.timer is None
        assert state.last_answer == "ha"
        frame(state, "*8*1#1#2#57*147##", "epoch-10")
        frame(state, "*8*9#1#2*263##")
        frame(state, "*8*2#1#2*147##")
        assert state.last_answer is state.camera is None
        state.reset()

    asyncio.run(run())


def test_camera_selection_duplicates_expiry_and_intercom(monkeypatch):
    async def run():
        clock = [0]
        monkeypatch.setattr(diag, "monotonic", lambda: clock[0])
        state = diag.SessionDiagnostics()
        state.reset(47)
        state.observe("request", {"frame": "*8*4#147*263##", "own": False}, None)
        assert state.kind is None
        frame(state, VIEW)
        clock[0] += 1
        frame(state, VIEW)
        frame(state, "*8*9#5#4*263##")
        frame(state, "*8*9#5#4*263##")
        assert state.origin == "local" and state.camera == "263"
        assert state.values()["session_duration"] == 1
        frame(state, "*8*9#5#4*264##")
        assert state.origin is None and state.camera == "264"
        frame(state, IDLE_STATUS)
        frame(state, "*8*1#6#2#148*149##")
        assert state.kind == "idle"
        frame(state, "*8*1#6#2#148*147##")
        assert state.kind == "intercom" and state.origin == "bus"
        clock[0] += diag.MAX_AGE
        state.timer.cancel()
        state._tick()
        assert state.kind is state.scs is state.timer is None
        frame(state, "*8*1#7#2#147*148##")
        assert state.origin == "station"
        state.reset(48)
        assert state.kind is state.timer is None

    asyncio.run(run())


def test_local_camera_picture_home_call_and_preemption():
    async def run():
        state = diag.SessionDiagnostics()
        state.reset(47)
        stream = SimpleNamespace(kind="view", view_where="263", pictures=0)
        state.stream_changed(stream)
        assert state.phase == "starting" and not state.picture
        frame(state, VIEW)
        frame(state, "*8*9#5#4*263##")
        stream.pictures = 1
        state.stream_changed(stream)
        assert state.phase == "picture" and state.origin == "ha"
        frame(state, RING)
        stream.kind = None
        state.stream_changed(stream)
        assert state.phase == "ringing" and not state.picture
        frame(state, IDLE_STATUS)
        stream.kind = "home_call"
        stream.answered = False
        state.stream_changed(stream)
        assert state.kind == "home_call" and state.camera is None
        stream.answered = True
        state.stream_changed(stream)
        assert state.phase == "answered"
        stream.kind = None
        state.stream_changed(stream)
        assert state.kind is None and state.timer is None

    asyncio.run(run())


def test_replay_does_not_restore_busy_or_media(monkeypatch):
    async def events(last):
        assert last == 3
        yield None, "ready", {"broker": True, "last": 6, "epoch": "new"}
        yield 4, "frame", {"frame": "*8*201#1*147##"}
        yield 5, "local_rtc", {"event": "failed", "error": "session_busy"}
        yield 6, "request", {"frame": "*8*4#147*263##", "own": True}
        yield 7, "frame", {"frame": IDLE_STATUS}

    monkeypatch.setattr(
        floor_bus, "verified", AsyncMock(return_value=SimpleNamespace(events=events))
    )
    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(data=SimpleNamespace(mqtt_call_events=True))
    )
    seen = []
    asyncio.run(
        floor_bus.observe(
            None,
            entry,
            lambda *_: None,
            cursor={"number": 3},
            on_session=lambda *args: seen.append(args),
        )
    )
    assert seen == [("frame", {"frame": IDLE_STATUS}, "new-7")]


def test_receiver_and_public_monitor_are_distinct():
    from custom_components.bticino_c3x2.door_stream import DoorStream, PictureTimeout

    async def run():
        state = diag.SessionDiagnostics()
        stream = DoorStream(None, None)
        feed = SimpleNamespace(
            ready=True,
            sessions=state,
            stream_changed=lambda: state.stream_changed(stream),
        )
        stream.diagnostic_feed = feed
        stream.view_where = "263"
        stream._set("view")
        for method in ("webrtc.onSdp", "webrtc.onIce", "webrtc.onIncomingStream"):
            state.observe(
                "monitor", {"method": method, "params": {"sdp": "private"}}, None
            )
        assert (
            not state.picture
            and state.attributes()["last_media_event"] == "webrtc_incoming_stream"
        )
        stream._session_error(PictureTimeout())
        assert state.error == "no_picture"
        stream._picture(b"frame")
        assert state.picture and state.phase == "picture"
        stream._session_error(PictureTimeout())
        assert state.error == "picture_stalled"
        state.observe("local_rtc", {"event": "ready", "owner_id": "private"}, None)
        assert state.media == "agent_ready"
        assert "private" not in json.dumps(state.report())
        stream._set(None)
        assert state.timer is None

    asyncio.run(run())


def test_pickup_correlation_and_ambiguous_evidence(monkeypatch):
    from custom_components.bticino_c3x2 import answer_source

    clock = [0]
    monkeypatch.setattr(answer_source, "monotonic", lambda: clock[0])

    async def run():
        s = diag.SessionDiagnostics()

        def begin(recipient="app"):
            s.reset(47)
            frame(s, RING)
            s.observe(
                "call",
                {"call_id": "epoch-1", "generation": 7, "recipient": recipient},
                None,
            )
            s.observe("monitor", {"method": "webrtc.onIncomingStream"}, None)

        def key(own):
            for value in ("*8*84##", "*8*85##"):
                s.observe("request", {"frame": value, "own": own}, None)

        def answer(remote):
            frame(s, f"*8*201#{int(remote)}*147##")
            frame(s, "*8*2#1#4*147##")
            frame(s, f"*#7**31#{5 if remote else 0}*39##")

        begin()
        frame(s, "*8*201#1*147##")
        s.observe("call", {"generation": 7, "ended": True}, None)
        assert s.end_timer and s.last_answer is None
        frame(s, "*8*2#1#4*147##")
        assert s.end_timer is None and s.last_answer is None
        frame(s, "*#7**31#5*39##")
        assert s.last_answer == "app"
        assert s.attributes()["answer_evidence"] == "inferred"
        frame(s, IDLE_STATUS)
        assert s.last_answer == "app"

        begin()
        key(False)
        answer(False)
        assert s.last_answer == "display"
        frame(s, "*8*2#1#4*147##")
        assert s.last_answer == "display"

        for own, remote in ((True, False), (False, True), (None, False)):
            begin()
            key(own)
            answer(remote)
            assert s.last_answer is None

        begin("ha")
        answer(True)
        assert s.last_answer is None
        begin()
        key(False)
        clock[0] += answer_source.WINDOW + 1
        answer(False)
        assert s.last_answer is None
        begin()
        frame(s, "*8*201#1*147##")
        s.observe("call", {"generation": 7, "ended": True}, None)
        timer = s.end_timer
        s.reset()
        assert timer.cancelled()
        frame(s, "*8*2#1#4*147##")
        frame(s, "*#7**31#5*39##")
        assert s.last_answer is None

    asyncio.run(run())


def test_every_failure_the_station_code_reports_has_its_own_error():
    """A reason added to the agent or its adapters must not end as agent_error."""
    from custom_components.bticino_c3x2.session_diagnostics import SESSION_ERRORS

    native = Path(__file__).resolve().parents[1] / "native_agent"
    reported = set()
    for name, calls in (
        ("src/local_session.c", "retire|finalize"),
        ("call/am_link.c", "failure"),
        ("call/am_local_session.c", "fail|failure_event"),
        ("call/am_local_hook.c", "failure|reject_init|queue_event"),
        ("media/av_owner.c", "retire"),
    ):
        source = (native / name).read_text()
        found = {
            reason
            for call in re.findall(rf"\b(?:{calls})\(([^;]*)\);", source)
            for reason in re.findall(r'"([a-z]+(?:_[a-z]+)+)"', call)
        } | set(re.findall(r'\*error = "([a-z_]+)"', source))
        assert found, name
        reported |= found
    assert {
        "native_view_rejected",
        "native_media_failed",
        "call_service_unavailable",
    } <= reported
    assert reported <= set(SESSION_ERRORS)


def test_summary_survives_idle_without_reusing_a_picture_or_address(monkeypatch):
    async def run():
        clock = [0.0]
        monkeypatch.setattr(diag, "monotonic", lambda: clock[0])
        s = diag.SessionDiagnostics()
        s.reset(47)
        frame(s, "*#8**35*1*0*0##")
        frame(s, RING)
        for code in (2, 4, 4, 6):
            frame(s, f"*#8**35*{code}*0*0##")
        assert s.attributes()["scs_context"] == "communication"
        assert s.phase == "ringing"
        frame(s, "*8*9#1#4*263#7##")
        stream = SimpleNamespace(
            kind="call", ring_id="epoch-1", pictures=1, answered=True
        )
        clock[0] = 1.25
        s.stream_changed(stream)
        clock[0] = 3.75
        s.stream_changed(stream)
        assert s.attributes()["first_picture_ms"] == 1250
        frame(s, IDLE_STATUS)
        frame(s, IDLE_STATUS)
        assert s.previous["scs_codes"] == [1, 2, 4, 6]
        assert s.previous["answer"] == "ha"
        assert s.previous["duration_ms"] == 3750
        assert s.previous["first_picture_ms"] == 1250
        assert s.previous["end"] == "idle"
        assert "263#7" not in json.dumps(s.report())
        frame(s, RING, "epoch-2")
        assert s.last_answer == "ha" and s.current_answer is None
        assert s.attributes()["first_picture_ms"] is None
        assert not s.picture and s.attributes()["scs_codes"] == []
        s.observe(
            "call", {"call_id": "epoch-2", "generation": 2, "recipient": "ha"}, None
        )
        s.observe(
            "call", {"call_id": "epoch-2", "generation": 1, "recipient": "app"}, None
        )
        assert s.recipient == "ha"
        frame(s, "*8*2#1#2*147##")
        assert s.phase == "ringing"
        s.reset()
        assert s.report()["previous_session"] is None

    asyncio.run(run())


def test_unclassified_codes_and_errors_remain_distinct_from_display_busy():
    async def run():
        s = diag.SessionDiagnostics()
        s.reset(47)
        frame(s, "*8*201#1*147##")
        for code in range(1, 14):
            frame(s, f"*#8**35*{code}*0*0##")
            assert (s.attributes()["scs_context"] is None) == (code == 13)
            assert s.kind == "other" and s.last_answer is None
        for code in range(14, 32):
            frame(s, f"*#8**35*{code}*0*0##")
        assert s.attributes()["scs_codes"] == list(range(16, 32))
        s.failure("udp_bind_failed", "prepare_offer")
        frame(s, IDLE_STATUS)
        assert s.previous["error"] == "udp_bind_failed"
        assert s.busy and s.kind == "idle"
        frame(s, RING)
        assert s.error is None
        s.reset()

    asyncio.run(run())


def test_the_station_closing_a_failed_view_keeps_its_error():
    async def run():
        state = diag.SessionDiagnostics()
        state.reset(47)
        stream = SimpleNamespace(kind="view", view_where="263", pictures=0)
        state.stream_changed(stream)
        state.failure("no_picture", "receive_picture")
        stream.kind = None
        state.stream_changed(stream)
        # The station reports that it stops the view, then idle.
        frame(state, "*#8**35*6*0*0##")
        assert state.kind is None and state.error == "no_picture"
        frame(state, IDLE_STATUS)
        assert state.error == "no_picture"
        assert state.previous["kind"] == "view"
        assert state.previous["error"] == "no_picture"
        # The next session of the station is its own again.
        frame(state, "*#8**35*1*0*0##")
        assert state.kind == "other" and state.error is None

    asyncio.run(run())


def test_the_call_outcome_reaches_the_unit_that_rang_and_a_view_is_no_call():
    from unittest.mock import Mock

    from custom_components.bticino_c3x2.call_outcome import CallOutcomes

    async def run():
        reported = []

        def unit_entity(unit):
            return SimpleNamespace(
                outcome=lambda trigger, kind, fields: reported.append(
                    (unit, trigger, kind, fields)
                ),
                async_write_ha_state=Mock(),
            )

        state = diag.SessionDiagnostics()
        state.reset(47)
        feed = SimpleNamespace(ready=True, sessions=state, listeners=set())
        registry = SimpleNamespace(
            call=None, unit_name={"gate": "Gate", "door": "Door"}.get
        )
        coordinator = SimpleNamespace(
            feed=feed,
            last_update_success=True,
            data=SimpleNamespace(mqtt_call_events=True),
            units=registry,
            snapshots=None,
        )
        outcomes = CallOutcomes(SimpleNamespace(runtime_data=coordinator))
        gate, door = unit_entity("gate"), unit_entity("door")
        outcomes.listeners.update(gate=gate, door=door)
        stop = outcomes.start()
        assert outcomes.journal is None
        stream = SimpleNamespace(kind="view", view_where="263", pictures=0)
        state.stream_changed(stream)
        state.stream_changed(stream)
        assert not reported
        # The registry named the unit that rang, as for its doorbell event.
        registry.call = SimpleNamespace(call_id="epoch-1", unit="gate")
        frame(state, RING)
        state.observe(
            "call", {"call_id": "epoch-1", "generation": 1, "recipient": "app"}, None
        )
        state.observe("monitor", {"method": "webrtc.onIncomingStream"}, None)
        frame(state, "*8*201#1*147##")
        frame(state, "*8*2#1#4*147##")
        assert outcomes.pending_answer and not reported
        frame(state, "*#7**31#5*39##")
        assert outcomes.pending_answer is None
        unit, trigger, kind, fields = reported[0]
        assert (unit, trigger, kind) == ("gate", "call_answered", "answered")
        assert fields == {
            "source": "app",
            "attribution": "inferred",
            "call_id": "epoch-1",
            "unit": "gate",
            "unit_name": "Gate",
            "session_kind": "outdoor_call",
        }
        # The next ring is another call: its unit is not the ended one's.
        registry.call = SimpleNamespace(call_id="epoch-2", unit="door")
        frame(state, IDLE_STATUS)
        frame(state, IDLE_STATUS)
        unit, trigger, kind, fields = reported[1]
        assert (unit, trigger, kind) == ("gate", "call_ended", "ended")
        assert set(fields) == {
            "call_id",
            "duration_ms",
            "unit",
            "unit_name",
            "session_kind",
        }
        assert fields["call_id"] == "epoch-1" and fields["unit_name"] == "Gate"
        # A disconnect drops the answer that was still waiting for its source.
        frame(state, RING, "epoch-2")
        frame(state, "*8*2#1#4*147##", "epoch-2")
        assert outcomes.pending_answer
        feed.ready = False
        state.reset()
        outcomes.lost()
        assert outcomes.pending_answer is None and len(reported) == 2
        assert gate.async_write_ha_state.called and door.async_write_ha_state.called
        # The feed comes back as another station: nothing of before is told.
        feed.ready = True
        state.reset(48)
        outcomes.received("ready")
        frame(state, IDLE_STATUS)
        assert len(reported) == 2
        # A unit without its entity gets nothing; the others still do.
        del outcomes.listeners["gate"]
        outcomes.missed({"call_id": "epoch-3", "unit": "gate"})
        outcomes.missed({"call_id": "epoch-4", "unit": "door"})
        assert reported[2][:3] == ("door", "call_missed", "missed")
        assert reported[2][3]["call_id"] == "epoch-4"
        stop()
        assert outcomes.session not in state.listeners
        assert outcomes not in feed.listeners

    asyncio.run(run())


def test_events_reach_the_cards_of_their_entry_as_far_as_the_user_may_read(
    monkeypatch,
):
    from custom_components.bticino_c3x2 import event as events

    def entity(entry_id, domain="event", platform="bticino_c3x2"):
        return SimpleNamespace(
            config_entry_id=entry_id, domain=domain, platform=platform
        )

    entities = {
        "event.outcome": entity("entry"),
        "event.other": entity("elsewhere"),
        "sensor.call": entity("entry", domain="sensor"),
        "event.foreign": entity("entry", platform="other"),
    }
    monkeypatch.setattr(
        events.er, "async_get", lambda hass: SimpleNamespace(async_get=entities.get)
    )

    async def run():
        log = events.EventLog()
        entry = SimpleNamespace(
            domain=events.DOMAIN, runtime_data=SimpleNamespace(event_log=log)
        )
        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_get_entry={"entry": entry}.get)
        )
        log.add({"at": "1", "entity_id": "event.outcome", "event_type": "answered"})
        log.add({"at": "2", "entity_id": "event.door", "event_type": "opened"})
        sent, results, errors = [], [], []

        def connect(*readable, admin=False):
            permissions = SimpleNamespace(check_entity=lambda e, p: e in readable)
            return SimpleNamespace(
                user=SimpleNamespace(is_admin=admin, permissions=permissions),
                subscriptions={},
                send_result=results.append,
                send_error=lambda i, code, text: errors.append((i, code)),
                send_message=sent.append,
            )

        def subscribe(connection, message_id, entity_id="event.outcome"):
            events.subscribe_events(
                hass,
                connection,
                {"id": message_id, "type": "x", "entity_id": entity_id},
            )

        subscribe(connect(), 1)
        everything = connect(admin=True)
        for number, refused in enumerate(
            ("event.other", "sensor.call", "event.foreign", "event.unknown"), 2
        ):
            subscribe(everything, number, refused)
        assert errors == [(n, "not_found") for n in range(1, 6)] and not sent
        card = connect("event.outcome")
        subscribe(card, 6)
        subscribe(everything, 7)
        assert results == [6, 7]
        rows = [[row["event_type"] for row in m["event"]["events"]] for m in sent]
        assert rows == [["answered"], ["opened", "answered"]]
        del sent[:]
        everything.subscriptions[7]()
        log.add({"at": "3", "entity_id": "event.outcome", "event_type": "ended"})
        assert [row["at"] for row in sent[0]["event"]["events"]] == ["3", "1"]
        card.subscriptions[6]()
        log.add({"at": "4", "entity_id": "event.outcome", "event_type": "missed"})
        assert len(sent) == 1
        for number in range(30):
            log.add({"at": str(number), "entity_id": "event.outcome"})
        assert len(log.recent) == 25
        # The entry is unloaded: the card is told and subscribes again later.
        subscribe(card, 8)
        log.close()
        assert sent[-1] == {"id": 8, "type": "event", "event": {"closed": True}}
        assert not log.watchers
        entry.runtime_data.event_log = None
        subscribe(card, 9)
        assert errors[-1] == (9, "not_found")

    asyncio.run(run())


def test_elapsed_time_alone_does_not_write_state(monkeypatch):
    from unittest.mock import Mock

    from custom_components.bticino_c3x2.session_entities import SessionSensor

    async def run():
        clock = [0]
        monkeypatch.setattr(diag, "monotonic", lambda: clock[0])
        state = diag.SessionDiagnostics()
        frame(state, VIEW)
        sensor = SimpleNamespace(
            feed=SimpleNamespace(sessions=state),
            available=True,
            native_value=state.kind,
            async_write_ha_state=Mock(),
            _last=None,
        )
        for n in range(100):
            clock[0] = 5 * n
            sensor.extra_state_attributes = SessionSensor.extra_state_attributes.fget(
                sensor
            )
            SessionSensor._refresh(sensor)
        sensor.async_write_ha_state.assert_called_once()
        frame(state, IDLE_STATUS)
        sensor.native_value = state.kind
        sensor.extra_state_attributes = SessionSensor.extra_state_attributes.fget(
            sensor
        )
        SessionSensor._refresh(sensor)
        assert sensor.async_write_ha_state.call_count == 2
        state.reset()

    asyncio.run(run())


def test_history_keeps_only_how_a_session_started_and_ended():
    from custom_components.bticino_c3x2.session_entities import SessionSensor

    state = diag.SessionDiagnostics()
    frame(state, VIEW)
    sensor = SimpleNamespace(feed=SimpleNamespace(sessions=state))
    attrs = SessionSensor.extra_state_attributes.fget(sensor)
    assert SessionSensor._unrecorded_attributes <= attrs.keys()
    assert attrs.keys() - SessionSensor._unrecorded_attributes == {
        "session_origin",
        "last_answer_source",
        "last_session_error",
    }
    state.reset()


def test_stale_stream_overlap_and_source_matrix(monkeypatch):
    from custom_components.bticino_c3x2 import answer_source

    clock = [0]
    monkeypatch.setattr(answer_source, "monotonic", lambda: clock[0])

    async def run():
        s = diag.SessionDiagnostics()
        s.reset(47)
        frame(s, VIEW)
        frame(s, RING)
        s.observe(
            "call", {"call_id": "epoch-1", "generation": 1, "recipient": "app"}, None
        )
        s.observe("monitor", {"method": "webrtc.onIncomingStream"}, None)
        clock[0] = 3
        frame(s, "*8*201#1*147##")
        frame(s, VIEW)
        assert s.kind == "outdoor_call" and s.busy
        assert [x["outcome"] for x in s.report()["overlaps"]] == [
            "replaced",
            "retained",
        ]
        frame(s, "*8*2#1#4*147##")
        frame(s, "*#7**31#5*39##")
        assert s.current_answer is None
        assert "remote_audio" in s.attributes()["pickup_signals"]
        for src in ("bus", "agent", "station", "service", "other"):
            s.command("door_unlock_started", src)
        assert s.report()["command_sources"]["door_unlock_started"] == dict.fromkeys(
            ("bus", "agent", "station", "service", "unknown"), 1
        )
        s.reset()
        assert not s.report()["command_sources"] and not s.report()["overlaps"]

    asyncio.run(run())


def test_pickup_keeps_the_current_station_and_call_type():
    async def run():
        s = diag.SessionDiagnostics()
        s.reset(47)
        frame(s, RING)
        s.observe(
            "call", {"call_id": "epoch-1", "generation": 1, "recipient": "app"}, None
        )
        s.observe("monitor", {"method": "webrtc.onIncomingStream"}, None)
        frame(s, "*8*201#1*147##")
        frame(s, "*8*1#1#2#57*147##", "epoch-2")
        assert s.ring_id == "epoch-2" and s.ring_type == "2"
        assert s.busy and not s.pickup.signals() and s.recipient is None
        frame(s, "*8*2#1#4*147##")
        frame(s, "*#7**31#5*39##")
        assert s.phase == "ringing" and s.current_answer is None
        frame(s, "*8*2#1#2*147##")
        assert s.phase == "answered" and s.current_answer is None
        s.reset()

    asyncio.run(run())


def test_busy_change_before_audio_invalidates_unconfirmed_pickup():
    async def run():
        for station in ("147", "148"):
            s = diag.SessionDiagnostics()
            s.reset(47)
            frame(s, RING)
            s.observe(
                "call",
                {"call_id": "epoch-1", "generation": 1, "recipient": "app"},
                None,
            )
            s.observe("monitor", {"method": "webrtc.onIncomingStream"}, None)
            frame(s, "*8*201#1*147##")
            frame(s, "*8*2#1#4*147##")
            frame(s, f"*8*201#0*{station}##")
            frame(s, "*#7**31#5*39##")
            if station == "147":
                assert s.busy is False and s.current_answer is None
                assert "conflict" in s.pickup.signals()
            else:
                assert s.busy and s.current_answer == "app"
            s.reset()

    asyncio.run(run())


def test_app_preview_can_precede_pickup_within_one_negotiation(monkeypatch):
    from custom_components.bticino_c3x2 import answer_source

    clock = [0]
    monkeypatch.setattr(answer_source, "monotonic", lambda: clock[0])

    async def run():
        for delay, interrupted, expected in (
            (6, None, "app"),
            (7, None, None),
            (5, "renegotiate", None),
            (5, "view", None),
            (5, "recipient", None),
            (5, "renegotiate_after_answer", None),
            (5, "rerouted_after_answer", None),
            (5, "overlap_after_answer", None),
        ):
            s = diag.SessionDiagnostics()
            clock[0] = 0
            s.reset(47)
            frame(s, RING)
            assignment = {"call_id": "epoch-1", "generation": 7, "recipient": "app"}
            s.observe("call", assignment, None)
            s.observe("monitor", {"method": "webrtc.onSdp"}, None)
            clock[0] = 10
            s.observe("monitor", {"method": "webrtc.onIncomingStream"}, None)
            if interrupted == "renegotiate":
                s.observe("monitor", {"method": "webrtc.onSdp"}, None)
            elif interrupted == "view":
                frame(s, VIEW)
            elif interrupted == "recipient":
                s.observe("call", dict(assignment, recipient="ha"), None)
                s.observe("call", assignment, None)
            clock[0] += delay
            frame(s, "*8*201#1*147##")
            s.observe("call", {"generation": 7, "ended": True}, None)
            frame(s, "*8*2#1#4*147##")
            assert s.current_answer is None
            if interrupted == "renegotiate_after_answer":
                s.observe("monitor", {"method": "webrtc.onSdp"}, None)
            elif interrupted == "rerouted_after_answer":
                s.observe("call", dict(assignment, recipient="ha"), None)
            elif interrupted == "overlap_after_answer":
                frame(s, VIEW)
            frame(s, "*#7**31#5*39##")
            assert s.current_answer == expected
            if interrupted in ("rerouted_after_answer", "overlap_after_answer"):
                assert "conflict" in s.pickup.signals()
            s.reset()

    asyncio.run(run())


def test_outdoor_evidence_survives_views_and_expires_on_disconnect(monkeypatch):
    from custom_components.bticino_c3x2 import answer_source

    clock = [0]
    monkeypatch.setattr(diag, "monotonic", lambda: clock[0])
    monkeypatch.setattr(answer_source, "monotonic", lambda: clock[0])

    async def run():
        s = diag.SessionDiagnostics()
        s.reset(47)
        for _ in range(8):
            frame(s, RING)
            frame(s, IDLE_STATUS)
        frame(s, RING)
        s.observe(
            "call", {"call_id": "epoch-1", "generation": 1, "recipient": "app"}, None
        )
        s.observe("monitor", {"method": "webrtc.onIncomingStream"}, None)
        clock[0] = 1
        frame(s, "*8*201#1*147##")
        frame(s, "*8*2#1#4*147##")
        clock[0] = 3.5
        frame(s, "*#7**31#5*39##")
        frame(s, IDLE_STATUS)
        frame(s, VIEW)
        frame(s, IDLE_STATUS)
        calls = s.report()["outdoor_calls"]
        assert len(calls) == 8
        assert calls[0]["offsets_ms"] == {
            "incoming_stream": -1000,
            "display": 0,
            "audio": 2500,
        }
        assert calls[0]["answer"] is calls[0]["evidence"] is None
        assert calls[1]["offsets_ms"] == {}
        assert calls[1]["scs_codes"] == []
        assert calls[1]["error"] is None
        assert "epoch" not in json.dumps(calls)
        assert "outdoor_calls" not in s.attributes()
        assert "outdoor_calls" not in s.report()["transitions"][-1]
        s.reset()
        assert s.report()["outdoor_calls"] == []

    asyncio.run(run())
