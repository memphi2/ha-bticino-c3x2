"""Station-scoped intercom requests on a synthetic event feed."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError
from runtime_double import idle_runtime

from custom_components.bticino_c3x2 import (
    bus_frames,
    control,
    device_trigger,
    equipment,
    floor_bus,
)
from custom_components.bticino_c3x2 import event as events


def setup_call(monkeypatch, kind="BNINTINT", address="138"):
    target = SimpleNamespace(kind=kind, address=address, module_id="test")
    runtime = idle_runtime(
        data=SimpleNamespace(equipment=(target,), raw={"station_address": 37}),
        door_stream=None,
        last_update_success=True,
        units=SimpleNamespace(current_call=None),
    )
    entry = SimpleNamespace(entry_id="test", runtime_data=runtime)
    feed = runtime.feed = floor_bus.BusFeed(None, entry, runtime, None)
    feed.ready = True
    feed.task = asyncio.current_task()
    feed.sessions.reset(37)
    client = SimpleNamespace(frame=AsyncMock(return_value=True))
    monkeypatch.setattr(control, "verified", AsyncMock(return_value=client))
    monkeypatch.setattr(equipment, "async_dispatcher_send", Mock())
    return entry, feed, target, client


@pytest.mark.parametrize(
    "kind,address,code,category",
    [
        ("BNINTINT", "138", 6, "internal"),
        ("BNEXTINT", "138", 7, "external"),
        ("BNGENINT", "4", 6, "general"),
        ("BNPAGER", "4", 14, "pager"),
    ],
)
def test_intercom_single_request_and_hangup(monkeypatch, kind, address, code, category):
    async def run():
        entry, feed, target, client = setup_call(monkeypatch, kind, address)
        listener = Mock()
        feed.listeners.add(listener)
        await equipment.press(None, entry, target)
        request = f"*8*1#{code}#2#137*{address}##"
        client.frame.assert_awaited_once_with(request)
        for _ in range(2):
            feed._session("frame", {"frame": request}, None)
        listener.received.assert_called_once_with(
            "intercom_call",
            {
                "call_type": category,
                "direction": "outgoing",
                "peer_address": None if address == "4" else address,
            },
        )
        assert equipment.intercom_active(entry)
        assert not equipment.can_call(entry)
        assert "peer_address" not in str(feed.sessions.report())
        with pytest.raises(HomeAssistantError):
            await equipment.press(None, entry, target)
        await equipment.hang_up(None, entry)
        end = f"*8*3#{code}#2*4137##"
        client.frame.assert_awaited_with(end)
        feed._session("frame", {"frame": end}, None)
        with pytest.raises(HomeAssistantError):
            await equipment.hang_up(None, entry)
        assert client.frame.await_count == 2 and equipment.can_call(entry)

    asyncio.run(run())


@pytest.mark.parametrize("change", ["idle", "disconnect", "identity", "expire"])
def test_late_confirmations_and_stale_hangup(monkeypatch, change):
    async def run():
        entry, feed, target, client = setup_call(monkeypatch)

        async def send(frame):
            with pytest.raises(HomeAssistantError):
                await equipment.press(None, entry, target)
            if change == "idle":
                feed._session("frame", {"frame": bus_frames.IDLE_STATUS}, None)
            if change == "disconnect":
                feed._lost()
            return True

        client.frame.side_effect = send
        if change == "identity":

            async def verify(*args):
                entry.runtime_data.data.raw["station_address"] = 39
                return client

            monkeypatch.setattr(control, "verified", verify)
            with pytest.raises(HomeAssistantError):
                await equipment.press(None, entry, target)
            client.frame.assert_not_called()
        else:
            monkeypatch.setattr(equipment, "MAX_AGE", 0)
            await equipment.press(None, entry, target)
            if change == "expire":
                assert equipment.intercom_call(entry)
                await asyncio.sleep(0.01)
            client.frame.assert_awaited_once()
        assert not equipment.intercom_active(entry)
        with pytest.raises(HomeAssistantError):
            await equipment.hang_up(None, entry)

    asyncio.run(run())


def test_incoming_request_is_not_owned(monkeypatch):
    async def run():
        entry, feed, target, client = setup_call(monkeypatch)
        for invalid in (
            "*8*1#7#2#138*139##",
            "*8*1#14#2#138*4##",
            "*8*1#6#2#138*137##junk",
            None,
        ):
            assert not bus_frames.intercom(invalid, "137")
        feed._session("frame", {"frame": "*8*1#7#2#138*137##"}, None)
        assert feed.sessions.intercom.direction == "incoming"
        assert feed.sessions.intercom.peer == "138"
        with pytest.raises(HomeAssistantError):
            await equipment.hang_up(None, entry)
        with pytest.raises(HomeAssistantError):
            await equipment.press(None, entry, target)
        client.frame.assert_not_called()
        feed._lost()
        assert not equipment.intercom_active(entry)

    asyncio.run(run())


def test_the_intercom_call_event_reports_a_request_and_its_end(monkeypatch):
    async def run():
        entry, feed, _target, _client = setup_call(monkeypatch)
        entry.unique_id = "station"
        entry.runtime_data.data.mqtt_call_events = True
        reported = []
        monkeypatch.setattr(
            events,
            "report",
            lambda entity, trigger, kind, fields: reported.append(
                (trigger, kind, fields)
            ),
        )
        call = events.IntercomCall(entry)
        call.async_write_ha_state = Mock()
        assert call.event_types == ["incoming", "outgoing", "ended"]
        feed.listeners.add(call)
        feed.sessions.listeners.add(call._session)
        incoming = {"direction": "incoming", "kind": "external", "peer": "138"}
        # The request repeated is one call; a foreign hang-up ends nothing.
        for frame in ("*8*1#7#2#138*137##", "*8*1#7#2#138*137##", "*8*3#7#2*4139##"):
            feed._session("frame", {"frame": frame}, None)
        assert reported == [
            ("intercom_call", "incoming", incoming | {"phase": "ringing"})
        ]
        feed._session("frame", {"frame": "*8*3#7#2*4137##"}, None)
        assert reported[1:] == [
            (
                "intercom_call",
                "ended",
                incoming | {"phase": "ended", "reason": "end_frame"},
            )
        ]
        # A call the station places ends with the station going idle.
        feed._session("frame", {"frame": "*8*1#6#2#137*138##"}, None)
        feed._session("frame", {"frame": bus_frames.IDLE_STATUS}, None)
        outgoing = {"direction": "outgoing", "kind": "internal", "peer": "138"}
        assert reported[2:] == [
            ("intercom_call", "outgoing", outgoing | {"phase": "ringing"}),
            (
                "intercom_call",
                "ended",
                outgoing | {"phase": "ended", "reason": "station_idle"},
            ),
        ]
        # A disconnect forgets the call: its end is not reported afterwards.
        feed._session("frame", {"frame": "*8*1#6#2#137*138##"}, None)
        feed._lost()
        assert len(reported) == 5 and call.call is None

    asyncio.run(run())


def test_trigger_filters_are_scoped():
    async def run():
        config = {
            "platform": "device",
            "domain": "bticino_c3x2",
            "device_id": "a" * 32,
            "type": "intercom_call",
            "direction": "incoming",
            "call_type": "internal",
            "peer_address": "138",
            "phase": "ended",
        }
        validate = device_trigger.async_validate_trigger_config
        assert (await validate(None, config))["peer_address"] == "138"
        for key, value in (
            ("peer_address", "*"),
            ("direction", "other"),
            ("call_type", "other"),
            ("phase", "answered"),
            ("type", "doorbell_pressed"),
        ):
            with pytest.raises(device_trigger.vol.Invalid):
                await validate(None, {**config, key: value})

    asyncio.run(run())


def test_a_failed_hangup_can_be_repeated(monkeypatch):
    async def run():
        entry, _feed, target, client = setup_call(monkeypatch)
        await equipment.press(None, entry, target)
        client.frame.return_value = False
        with pytest.raises(HomeAssistantError):
            await equipment.hang_up(None, entry)
        assert equipment.intercom_call(entry)
        client.frame.return_value = True
        # One missed status poll does not keep the call from being ended.
        entry.runtime_data.last_update_success = False
        await equipment.hang_up(None, entry)
        assert not equipment.intercom_call(entry)
        assert client.frame.await_count == 3

    asyncio.run(run())
