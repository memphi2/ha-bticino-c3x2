"""Only a fresh, complete entrance call can add a missed-call event."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.bticino_c3x2 import visitor_journal as visits
from custom_components.bticino_c3x2.bus_frames import IDLE_STATUS
from custom_components.bticino_c3x2.call_outcome import CallOutcomes
from custom_components.bticino_c3x2.sensor import MissedCalls
from custom_components.bticino_c3x2.session_diagnostics import SessionDiagnostics


@pytest.mark.parametrize("free", [False, True])
def test_missed_visit_and_no_replay(monkeypatch, free):
    async def run():
        store = Mock(async_load=AsyncMock(return_value=None))
        monkeypatch.setattr(visits, "Store", lambda *a, **kw: store)
        feed = NS(sessions=SessionDiagnostics(), ready=True, listeners=set())
        station = NS(
            feed=feed,
            last_update_success=True,
            data=NS(mqtt_call_events=True),
            units=NS(call=None, unit_name=lambda unit: "Gate"),
        )
        entry = NS(entry_id="entry", unique_id="station", runtime_data=station)
        journal = visits.VisitorJournal(Mock(), entry, lambda: 3)
        station.snapshots = NS(journal=journal)
        feed.sessions.reset(7)
        await journal.load()
        sensor = MissedCalls(entry)
        outcomes = CallOutcomes(entry)
        report = Mock()
        outcomes.listeners["example"] = NS(outcome=report)
        outcomes.start()
        assert outcomes.journal is journal

        def ring():
            feed.sessions.observe("frame", {"frame": "*8*1#1#4#23*17##"}, "fresh")
            journal.ring("fresh", "example")
            if free:
                feed.sessions.observe("frame", {"frame": "*8*201#0*17##"}, "free")
            feed.sessions.observe("frame", {"frame": IDLE_STATUS}, "end")

        ring()
        ring()
        assert sensor.native_value == 1
        report.assert_called_once_with(
            "call_missed",
            "missed",
            {
                "call_id": "fresh",
                "unit": "example",
                "unit_name": "Gate",
                "session_kind": "outdoor_call",
            },
        )
        store.async_load.return_value = store.async_delay_save.call_args.args[0]()
        journal.close()
        assert feed.sessions.listeners == {outcomes.session}
        journal = visits.VisitorJournal(Mock(), entry, lambda: 3)
        station.snapshots.journal = journal
        journal.missed_listeners.add(outcomes.missed)
        await journal.load()
        ring()
        assert sensor.native_value == 1 and report.call_count == 1
        journal.items()[0]["at"] = 1
        assert sensor.native_value == 0
        journal.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "reason",
    [
        "pickup",
        "lost",
        "reset",
        "expired",
        "route",
        "busy",
        "busy_then_free",
        "keys_then_free",
        "communication",
        "displaced",
        "unknown_station",
        "unknown_call",
    ],
)
def test_uncertain_or_answered_is_not_missed(monkeypatch, reason):
    async def run():
        monkeypatch.setattr(
            visits,
            "Store",
            lambda *a, **kw: Mock(async_load=AsyncMock(return_value=None)),
        )
        s = SessionDiagnostics()
        s.reset(None if reason == "unknown_station" else 7)
        feed = NS(ready=True, sessions=s)
        journal = visits.VisitorJournal(
            Mock(), NS(entry_id="entry", runtime_data=NS(feed=feed)), lambda: 3
        )
        await journal.load()
        callback = Mock()
        journal.missed_listeners.add(callback)

        def frame(value):
            s.observe("frame", {"frame": value}, "ring")

        frame("*8*1#1#4#23*17##")
        journal.ring("other" if reason == "unknown_call" else "ring", None)
        if reason == "pickup":
            frame("*8*2#1#4*17##")
        elif reason == "lost":
            feed.ready = False
            s.reset(7)
            feed.ready = True
        elif reason == "reset":
            s.reset(7)
        elif reason == "expired":
            journal._active_until = 0
        elif reason == "route":
            s.observe(
                "call", {"call_id": "ring", "recipient": "app", "generation": 1}, None
            )
            s.observe("call", {"generation": 1, "ended": True}, None)
        elif reason in ("busy", "busy_then_free"):
            frame("*8*201#1*17##")
            if reason == "busy_then_free":
                frame("*8*201#0*17##")
        elif reason == "keys_then_free":
            for key in ("*8*84##", "*8*85##"):
                s.observe("request", {"frame": key, "own": False}, None)
            frame("*8*201#0*17##")
        elif reason == "communication":
            frame("*#8**35*6*0*0##")
        elif reason == "displaced":
            journal.ended()
        frame(IDLE_STATUS)
        callback.assert_not_called()
        assert journal.items()[0]["outcome"] == (
            "answered" if reason == "pickup" else "unknown"
        )
        journal.close()

    asyncio.run(run())


def test_an_image_finds_its_visit_also_after_a_restart(monkeypatch):
    async def run():
        store = Mock(async_load=AsyncMock(return_value=None))
        monkeypatch.setattr(visits, "Store", lambda *a, **kw: store)
        entry = NS(entry_id="entry", runtime_data=NS(feed=None))
        journal = visits.VisitorJournal(Mock(), entry, lambda: 3)
        await journal.load()
        name = "c3x2-1800000000000-" + "a" * 32 + ".jpg"
        identity = {"name": name, "signature": [1, 2, 3, 4], "sha256": "b" * 64}
        key = journal.ring("epoch-1", "20")
        assert journal.of_image(name) is None
        assert journal.attach_snapshot(key, identity)
        assert journal.of_image(name)["id"] == key
        assert journal.of_image("c3x2-1800000000000-" + "c" * 32 + ".jpg") is None
        # Loaded again from storage, the visit is still found by its image.
        store.async_load.return_value = store.async_delay_save.call_args.args[0]()
        journal.close()
        journal = visits.VisitorJournal(Mock(), entry, lambda: 3)
        await journal.load()
        assert journal.of_image(name)["id"] == key
        # An expired visit is found no more.
        journal.records[key]["at"] = 1
        journal.prune()
        assert journal.of_image(name) is None
        journal.close()

    asyncio.run(run())


def test_journal_reads_reuse_indexes_until_retention_expires(monkeypatch):
    store = Mock()
    monkeypatch.setattr(visits, "Store", lambda *a, **kw: store)
    journal = visits.VisitorJournal(Mock(), NS(entry_id="entry"), lambda: 1)
    key = journal.ring("test", None)
    journal.records[key]["outcome"] = "missed"
    start = journal.records[key]["at"]
    journal.attach_clip(key, {"name": "test"}, start - 60, None)
    store.reset_mock()
    index = journal.records
    assert journal.recording("test") is journal.captures["test"]
    assert journal.missed_count() == 1
    assert journal.items()[0]["id"] == key
    assert journal.records is index
    store.async_delay_save.assert_not_called()
    monkeypatch.setattr(visits.time, "time", lambda: start + 86400 - 60)
    assert journal.recording("test") is None
    assert journal.missed_count() == 1 and not journal.captures
    store.async_delay_save.assert_called_once()
    monkeypatch.setattr(visits.time, "time", lambda: start + 86400)
    assert journal.missed_count() == 0 and not journal.items()
    assert store.async_delay_save.call_count == 2


def test_missed_count_updates_on_delayed_answer(monkeypatch):
    monkeypatch.setattr(visits, "Store", lambda *a, **kw: Mock())
    journal = visits.VisitorJournal(Mock(), NS(entry_id="entry"), lambda: 1)
    key = journal.ring("test", None)
    journal.records[key]["outcome"] = "missed"
    journal.changed()
    assert journal.missed_count() == 1
    journal.answered()
    assert journal.missed_count() == 0


@pytest.mark.parametrize("error", ["browser_connect_failed", "browser_timeout"])
def test_a_viewer_that_could_not_connect_keeps_the_ring_missed(monkeypatch, error):
    async def run():
        monkeypatch.setattr(
            visits,
            "Store",
            lambda *a, **kw: Mock(async_load=AsyncMock(return_value=None)),
        )
        sessions = SessionDiagnostics()
        sessions.reset(7)
        feed = NS(ready=True, sessions=sessions)
        journal = visits.VisitorJournal(
            Mock(), NS(entry_id="entry", runtime_data=NS(feed=feed)), lambda: 3
        )
        await journal.load()
        sessions.observe("frame", {"frame": "*8*1#1#4#23*17##"}, "ring")
        journal.ring("ring", None)
        sessions.failure(error, "browser")
        sessions.observe("frame", {"frame": IDLE_STATUS}, "end")
        assert journal.missed_count() == 1

    asyncio.run(run())
