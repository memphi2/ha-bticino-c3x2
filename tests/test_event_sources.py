"""Call events from the station's bus frames."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from runtime_double import idle_runtime

from custom_components.bticino_c3x2.floor_bus import frame_event


def test_bus_floor_frames():
    assert frame_event("*8*1#13#2*201##") == ("floor_bell_pressed", None)
    assert frame_event("*8*9#13#2*21##") is None
    for other in ("*8*1#1#2*201##", "*8*19*201##", "*8*1#13#2*201##suffix"):
        assert frame_event(other) is None
    # The caller is an outdoor unit's address, as the agent validates it.
    for address in ("20", "20#2", "20#9", "295"):
        assert frame_event(f"*8*9#1#4*{address}##") == ("caller_identified", address)
    for frame in (
        "*8*9#5#4*20##",
        "*8*9#1#4*0##",
        "*8*9#1#4*11##",
        "*8*9#1#4*20##junk",
    ):
        assert frame_event(frame) is None
    assert frame_event(None) is None
    # Any unit's ring: the fourth field is not compared.
    for ring in ("*8*1#1#4#21*11##", "*8*1#1#4#22*11##", "*8*1#1#2#4021*12##"):
        assert frame_event(ring) == ("doorbell_pressed", None)
    for other in ("*8*1#5#4#21*11##", "*8*2#1#4*11##", "*8*1#1#4#21*12345##"):
        assert frame_event(other) is None


def test_a_stored_or_viewed_message_is_read_at_once():
    import asyncio

    from custom_components.bticino_c3x2 import floor_bus

    async def exercise():
        coordinator = Mock()
        registry = Mock()
        feed = floor_bus.BusFeed(None, None, coordinator, registry)
        feed.task = asyncio.current_task()
        for other in (
            "*8*9#1#4*20##",
            "*8*96#1#0*##tail",
            "*8*961*##",
            "*#8**101#0#1*##",
            None,
        ):
            feed._frame(other, None)
        coordinator.messages_changed.assert_not_called()
        # A stored message.
        feed._frame("*8*96#1#0*##", "e1-9")
        coordinator.messages_changed.assert_called_once_with()
        registry.frame.assert_called_with("*8*96#1#0*##", "e1-9")
        # A message opened on the station.
        feed._frame("*#8**101#0#1*1##", "e1-10")
        assert coordinator.messages_changed.call_count == 2

    asyncio.run(exercise())


def test_a_door_contact_frame_is_no_event():
    # The door contact is a binary sensor; the registry reads its frames.
    for frame in ("*8*66*4##", "*8*65*12345##", "*8*19*4##", "*8*21*4##"):
        assert frame_event(frame) is None


def test_one_bus_feed_serves_the_registry_and_the_event_entities(monkeypatch):
    import asyncio
    from unittest.mock import Mock

    from custom_components.bticino_c3x2 import event, floor_bus
    from custom_components.bticino_c3x2.api import StationError

    async def exercise():
        sessions = []
        frames = []
        disconnects = []

        async def watch(
            hass, entry, on_event, on_frame, cursor, on_modules, on_session
        ):
            sessions.append(on_event)
            # The station reports changed modules: the coordinator reads them.
            on_modules()
            if len(sessions) == 2:
                # Another station answers at the address: no frames from it.
                raise StationError("wrong_station")
            on_event("ready")
            for frame in frames:
                on_frame(frame, "e1-7")
                if found := floor_bus.frame_event(frame):
                    on_event(*found)
            disconnects.append(asyncio.Event())
            await disconnects[-1].wait()

        monkeypatch.setattr(floor_bus, "observe", watch)
        monkeypatch.setattr(floor_bus.BusFeed, "PAUSES", (0,))
        monkeypatch.setattr(floor_bus.BusFeed, "RECONNECT_SECONDS", 0)
        coordinator = idle_runtime(
            modules_changed=Mock(),
            last_update_success=True,
            data=SimpleNamespace(
                mqtt_call_events=True,
                cursor=None,
            ),
        )

        def background(hass, coro, name):
            return asyncio.create_task(coro)

        entry = SimpleNamespace(
            data={}, runtime_data=coordinator, async_create_background_task=background
        )
        registry = Mock()
        feed = coordinator.feed = floor_bus.BusFeed(None, entry, coordinator, registry)
        frames[:] = ["*8*1#1#4#21*11##", "*8*66*4##"]
        # No event entity is enabled: the registry still gets every frame.
        feed.sync()
        feed.sync()
        for _ in range(5):
            await asyncio.sleep(0)
        assert len(sessions) == 1 and feed.ready
        coordinator.modules_changed.assert_called_once_with()
        assert [call.args for call in registry.frame.call_args_list] == [
            ("*8*1#1#4#21*11##", "e1-7"),
            ("*8*66*4##", "e1-7"),
        ]
        entry.unique_id = "sample"
        entry.options = {}
        report = Mock()
        monkeypatch.setattr(event, "report", report)
        entity = event.StairLight(entry)
        entity.async_write_ha_state = Mock()
        floor = event.StationBell(entry, "floor_bell_pressed")
        floor.async_write_ha_state = Mock()
        feed.listeners.add(floor)
        feed.listeners.add(entity)
        assert entity.available
        feed._event("floor_bell_pressed")
        report.assert_not_called()
        # A disconnect: the entities learn it, the feed reconnects, and a
        # changed station identity is refused without frames.
        frames[:] = ["*8*1#13#2*11##", "*8*65*4##"]
        disconnects[0].set()
        while len(disconnects) < 2:
            await asyncio.sleep(0)
        assert len(sessions) == 3 and feed.connected.is_set()
        for _ in range(5):
            await asyncio.sleep(0)
        assert entity.async_write_ha_state.called
        # The floor bell rang; the door contact's frame is no event.
        report.assert_called_once_with(
            floor,
            "floor_bell_pressed",
            "ring",
            {"source": "floor"},
            listed=True,
        )
        assert registry.frame.call_count == 4
        # Without MQTT call events nothing listens; entities see the loss.
        coordinator.data.mqtt_call_events = False
        feed.sync()
        assert feed.task is None and not feed.ready and not entity.available
        assert not floor.available
        feed.listeners.discard(floor)
        feed.listeners.discard(entity)
        assert feed.listeners == set()
        coordinator.data.mqtt_call_events = True
        feed.sync()
        await feed.close()
        assert feed.task is None
        feed.sync()
        assert feed.task is None

    asyncio.run(asyncio.wait_for(exercise(), 2))


def test_a_reconnected_feed_settles_what_it_missed_and_raises_no_old_ring(
    monkeypatch,
):
    import asyncio

    from custom_components.bticino_c3x2 import floor_bus

    ring, caller, idle = "*8*1#1#4#21*11##", "*8*9#1#4*20##", "*#8**35*0*0*0##"
    door = "*8*66*11##"
    connections = [
        [
            (None, "ready", {"broker": True, "epoch": "e1", "last": 5}),
            (6, "frame", {"frame": ring}),
            (7, "frame", {"frame": caller}),
        ],
        # The Wi-Fi was gone while the ring ended, a door opened and another
        # ring came and went; the agent sends these first.
        [
            (None, "ready", {"broker": True, "epoch": "e1", "last": 10}),
            (8, "frame", {"frame": idle}),
            (9, "frame", {"frame": door}),
            (10, "frame", {"frame": ring}),
            (11, "frame", {"frame": ring}),
        ],
    ]
    asked = []

    class Client:
        async def events(self, last=None):
            asked.append(last)
            for item in connections[len(asked) - 1]:
                yield item

    async def exercise():
        monkeypatch.setattr(
            floor_bus, "verified", lambda *_: asyncio.sleep(0, Client())
        )
        entry = SimpleNamespace(
            runtime_data=SimpleNamespace(data=SimpleNamespace(mqtt_call_events=True))
        )
        frames, events, cursor = [], [], {}
        for _ in connections:
            await floor_bus.observe(
                None,
                entry,
                lambda *e: events.append(e),
                lambda f, c: frames.append((f, c)),
                cursor,
            )
        assert asked == [None, 7]
        assert frames == [
            (ring, "e1-6"),
            (caller, "e1-7"),
            (idle, None),
            (door, None),
            (ring, "e1-11"),
        ]
        assert [e[0] for e in events].count("doorbell_pressed") == 2
        assert {e[0] for e in events} == {
            "ready",
            "doorbell_pressed",
            "caller_identified",
        }

    asyncio.run(exercise())


def test_changed_modules_are_reported_and_a_reconnect_may_have_missed_them(
    monkeypatch,
):
    import asyncio

    from custom_components.bticino_c3x2 import floor_bus

    changed = {"method": "vde.onModules", "params": []}
    connections = [
        [
            (None, "ready", {"broker": True, "epoch": "e1", "last": 0}),
            (1, "monitor", {"method": "webrtc.onScreenshot"}),
            (2, "frame", {"frame": "*8*66*11##"}),
            (3, "monitor", changed),
        ],
        # The second connection may have missed a report.
        [
            (None, "ready", {"broker": True, "epoch": "e1", "last": 5}),
            (4, "monitor", changed),
            (5, "monitor", changed),
        ],
        [(None, "ready", {"broker": True, "epoch": "e2", "last": 0})],
    ]
    asked = []

    class Client:
        async def events(self, last=None):
            asked.append(last)
            for item in connections[len(asked) - 1]:
                yield item

    async def exercise():
        monkeypatch.setattr(
            floor_bus, "verified", lambda *_: asyncio.sleep(0, Client())
        )
        entry = SimpleNamespace(
            runtime_data=SimpleNamespace(data=SimpleNamespace(mqtt_call_events=True))
        )
        reports, cursor = [], {}
        await floor_bus.observe(
            None, entry, lambda *e: None, None, cursor, lambda: reports.append(1)
        )
        # Only the report itself, not the first ready nor another message.
        assert reports == [1]
        await floor_bus.observe(
            None, entry, lambda *e: None, None, cursor, lambda: reports.append(2)
        )
        assert reports == [1, 2] and asked == [None, 3]
        await floor_bus.observe(None, entry, lambda *e: None, cursor=cursor)
        assert asked[-1] == 5
        assert cursor["number"] == 0

    asyncio.run(exercise())


def test_failed_connections_wait_longer_until_the_agent_answers(monkeypatch):
    import asyncio

    from custom_components.bticino_c3x2 import floor_bus
    from custom_components.bticino_c3x2.api import StationError

    async def exercise():
        attempts = []
        connect = [False]

        async def watch(
            hass, entry, on_event, on_frame, cursor, on_modules, on_session
        ):
            attempts.append(None)
            if not connect[0]:
                raise StationError("cannot_connect")
            on_event("ready")

        pauses = []
        real_timeout = asyncio.timeout

        def timeout(seconds):
            pauses.append(seconds)
            # From the seventh on, a pause lasts until something wakes it.
            return real_timeout(None if len(pauses) >= 7 else 0)

        monkeypatch.setattr(floor_bus, "observe", watch)
        monkeypatch.setattr(floor_bus.asyncio, "timeout", timeout)
        monkeypatch.setattr(floor_bus, "clear_intercom", lambda hass, entry: None)
        coordinator = SimpleNamespace(
            last_update_success=False,
            data=SimpleNamespace(mqtt_call_events=True, raw={}),
        )
        entry = SimpleNamespace(
            data={"agent_tls_psk": "test"},
            runtime_data=coordinator,
            async_create_background_task=lambda hass, coro, name: asyncio.create_task(
                coro
            ),
        )
        reset = AsyncMock()
        hass = SimpleNamespace(
            data={
                floor_bus.agent_transport.__name__: {
                    "test": SimpleNamespace(reset=reset)
                }
            }
        )
        feed = floor_bus.BusFeed(hass, entry, coordinator, Mock())
        feed.sync()
        for _ in range(200):
            if len(pauses) == 7:
                break
            await asyncio.sleep(0)
        # The station stays away: the pauses grow up to five minutes.
        assert pauses == [10, 20, 40, 80, 160, 300, 300]
        assert len(attempts) == 7
        # A failed status poll does not shorten the pause.
        feed.sync()
        for _ in range(5):
            await asyncio.sleep(0)
        assert len(attempts) == 7
        # A good one does; a connection that reached the agent starts over.
        connect[0] = True
        coordinator.last_update_success = True
        feed.sync()
        for _ in range(200):
            if len(pauses) == 8:
                break
            await asyncio.sleep(0)
        assert len(attempts) == 8 and pauses[7] == 2
        reset.assert_awaited_once_with()
        await feed.close()

    asyncio.run(exercise())
