"""One-shot admission with a simulated station and no physical commands."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import ServiceValidationError
from runtime_double import idle_runtime

from custom_components.bticino_c3x2 import control, next_ring
from custom_components.bticino_c3x2.floor_bus import BusFeed
from custom_components.bticino_c3x2.targets import Target

RING = "*8*1#1#4#57*147##"
CALLER = "*8*9#1#4*263##"


async def setup(monkeypatch):
    loop = asyncio.get_running_loop()
    hass = NS(loop=loop, bus=Mock())
    tasks = []
    unit = NS(id="front", where="263", lock_where="263")
    lock = Target("BNDL", "example", "Door", "263")
    data = NS(targets=[lock], mqtt_call_events=True)
    station = idle_runtime(
        data=data,
        last_update_success=True,
        modules_stale=False,
        command_lock=asyncio.Lock(),
        door_stream=None,
    )
    entry = NS(
        runtime_data=station,
        async_create_background_task=lambda h, c, n: tasks.append(loop.create_task(c)),
    )
    registry = NS(
        current_call=None,
        unit=lambda key: unit,
        table=NS(unique_caller=lambda where: unit),
    )
    feed = station.feed = BusFeed(hass, entry, station, registry)
    feed.ready = True
    feed.task = asyncio.current_task()
    feed.sessions.reset(47)
    entry.data = {}
    entry.unique_id = "station"
    feed.cursor["number"] = 1
    state = {"last_event": 3, "identity": "station", "broker": True}
    monkeypatch.setattr(
        next_ring, "agent", lambda *_: NS(state=AsyncMock(return_value=state))
    )
    target = NS(entry=entry, unit_id=unit.id)
    monkeypatch.setattr(next_ring, "_button", lambda *_: "button.front")
    await next_ring.arm_next_ring(hass, target, minutes=1)

    def frame(text, event_id):
        feed.sessions.observe("frame", {"frame": text}, event_id)
        if text == RING:
            registry.current_call = NS(
                state="ringing", attribution="pending", unit=None, call_id=event_id
            )
        if text == CALLER and registry.current_call:
            registry.current_call.unit = "front"
            registry.current_call.attribution = "caller_frame"

    registry.frame = frame
    return feed, target, tasks


@pytest.mark.parametrize(
    "reason",
    [
        "ok",
        "duplicate",
        "no_generation",
        "different_unit",
        "lost",
        "cancel",
        "timeout",
        "wrong_station",
        "expired",
        "replay",
        "other_epoch",
        "reassigned",
        "answered",
        "unknown",
    ],
)
def test_arm_next_ring(monkeypatch, reason):
    async def run():
        feed, target, tasks = await setup(monkeypatch)
        client = NS(frame=AsyncMock(return_value=True))
        monkeypatch.setattr(control, "verified", AsyncMock(return_value=client))
        monkeypatch.setattr(control, "PRESS_SECONDS", 0)
        with pytest.raises(ServiceValidationError):
            await next_ring.arm_next_ring(feed.hass, target, minutes=1)
        if reason == "timeout":
            client.frame.side_effect = control.StationError("cannot_connect")
        if reason == "expired":
            feed.unlock.deadline = 0
        feed._frame(
            RING if reason != "wrong_station" else RING.replace("147", "148"),
            "e-3" if reason == "replay" else "e-4",
        )
        if reason != "no_generation":
            feed._session(
                "call", {"call_id": "e-4", "generation": 1, "recipient": "ha"}, "e-5"
            )
        if reason == "unknown":
            feed.registry.table.unique_caller = lambda _: None
        feed._frame(
            CALLER if reason != "different_unit" else CALLER.replace("263", "264"),
            "z-6" if reason == "other_epoch" else "e-6",
        )
        if reason == "duplicate":
            feed._frame(CALLER, "e-7")
        if reason == "cancel":
            await next_ring.arm_next_ring(feed.hass, target, minutes=0)
        if reason == "lost":
            feed._lost()
        if reason == "answered":
            feed._frame("*8*2#1#4*147##", "e-7")
        if reason == "reassigned":
            feed.coordinator.data.targets = []
        await asyncio.gather(*tasks)
        if reason in ("ok", "duplicate"):
            assert client.frame.await_count == 2
            assert feed.hass.bus.async_fire.call_args.args[1]["status"] == "requested"
        elif reason == "timeout":
            assert client.frame.await_count == 1
            assert feed.hass.bus.async_fire.call_args.args[1]["status"] == "unknown"
        else:
            assert not client.frame.called
        if feed.unlock:
            feed.unlock.cancel()
        feed.sessions.reset()

    asyncio.run(run())


def test_cancel_during_station_check(monkeypatch):
    async def run():
        feed, target, tasks = await setup(monkeypatch)
        await next_ring.arm_next_ring(feed.hass, target, minutes=0)

        async def state():
            await next_ring.arm_next_ring(feed.hass, target, minutes=0)
            return {"identity": "station", "last_event": 4, "broker": True}

        monkeypatch.setattr(next_ring, "agent", lambda *_: NS(state=state))
        with pytest.raises(ServiceValidationError):
            await next_ring.arm_next_ring(feed.hass, target, minutes=1)
        assert not tasks and feed.unlock is None

    asyncio.run(run())


@pytest.mark.parametrize("queued", [False, True])
def test_reload_discards_armed_window_and_pending_press(monkeypatch, queued):
    async def run():
        feed, target, tasks = await setup(monkeypatch)
        client = NS(frame=AsyncMock(return_value=True))
        monkeypatch.setattr(control, "verified", AsyncMock(return_value=client))
        if queued:
            feed._frame(RING, "e-4")
            feed._session(
                "call", {"call_id": "e-4", "generation": 1, "recipient": "ha"}, "e-5"
            )
            feed._frame(CALLER, "e-6")
            assert len(tasks) == 1
        timer = feed.unlock.timer
        # The fixture uses this test task as the reader until shutdown.
        feed.task = asyncio.create_task(asyncio.sleep(60))
        await feed.close()
        assert timer.cancelled() and feed.unlock is None
        station = target.entry.runtime_data
        new = station.feed = BusFeed(feed.hass, target.entry, station, feed.registry)
        assert new.unlock is None
        await asyncio.gather(*tasks)
        client.frame.assert_not_called()
        await new.close()

    asyncio.run(run())


def test_card_unlock_rechecks_identity_under_command_lock(monkeypatch):
    async def run():
        feed, target, _ = await setup(monkeypatch)
        feed.unlock.cancel()
        feed._frame(RING, "e-4")
        feed._session(
            "call", {"call_id": "e-4", "generation": 1, "recipient": "ha"}, "e-5"
        )
        feed._frame(CALLER, "e-6")
        feed.registry.current_call.kind = "ring"
        pressed = []

        async def submit(hass, entry, lock, *, guard):
            assert guard()
            feed.sessions.generation += 1
            assert not guard()
            pressed.append(lock.address)

        monkeypatch.setattr(next_ring, "press_target", submit)
        for key, button in [("expired", "button.front"), ("e-4", "button.other")]:
            with pytest.raises(ServiceValidationError):
                await next_ring.unlock_call(
                    feed.hass, target, call_id=key, button=button
                )
        await next_ring.unlock_call(
            feed.hass, target, call_id="e-4", button="button.front"
        )
        assert pressed == ["263"]
        feed.sessions.reset()

    asyncio.run(run())
