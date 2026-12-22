"""Controls, settings, events and media of the integration through the agent."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agent_double import (
    IDENTITY,
    LOCK,
    UNIT,
    Bytes,
    FakeAgent,
    Hass,
    install,
    make_entry,
    status_text,
)
from runtime_double import idle_runtime
from translated import refused

from custom_components.bticino_c3x2 import (
    answering,
    api,
    control,
    dnd,
    floor_bus,
    panel,
    recordings,
    ring_preview,
    ringer,
)
from custom_components.bticino_c3x2.api import StationError

BRIDGE = ("mqtt_call_events", "mqtt_door_events")


def test_status_read_maps_the_agent_and_rejects_bad_replies(monkeypatch):
    async def exercise():
        fake = install(monkeypatch, FakeAgent(status_text(*BRIDGE)))
        status = await api.read_status(Hass(), {}, include_video=True)
        assert status.identity == IDENTITY and status.mqtt_call_events
        assert fake.status_calls == [
            {"mailbox": False, "display": False, "video": True}
        ]
        for text, reason in (
            ("{", "invalid_response"),
            (status_text().replace("C3X2", "C300X"), "wrong_device"),
            (StationError("unsupported_runtime"), "unsupported_runtime"),
        ):
            fake.text = text
            with pytest.raises(StationError, match=reason):
                await api.read_status(Hass(), {})
        fake.down = True
        with pytest.raises(StationError, match="cannot_connect"):
            await api.read_status(Hass(), {})
        monkeypatch.undo()
        with pytest.raises(StationError, match="agent_missing"):
            api.agent(Hass(), {"host": "192.0.2.1"})

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("module", "address", "action"),
    [
        (LOCK, "22", 19),
        (LOCK | {"pvtAddr": "22#2"}, "22#2", 19),
        (LOCK | {"type": "BNVL", "pvtAddr": "17"}, "17", 21),
        (LOCK | {"type": "BNSL", "pvtAddr": "17"}, "17", 21),
    ],
)
def test_press_sends_one_addressed_press_and_its_release(
    monkeypatch, module, address, action
):
    monkeypatch.setattr(control, "PRESS_SECONDS", 0)

    async def exercise():
        fake = install(monkeypatch, FakeAgent(status_text(*BRIDGE, modules=[module])))
        entry = make_entry(fake)
        (target,) = entry.runtime_data.data.targets
        await control.press_target(Hass(), entry, target)
        assert fake.frames == [
            f"*8*{action}*{address}##",
            f"*8*{action + 1}*{address}##",
        ]
        # A release the station refuses does not undo the press.
        fake.frames.clear()
        answers = iter([(True, ""), (False, "*#*0##")])
        frame = fake.frame

        async def next_answer(value):
            fake.reply = next(answers)
            return await frame(value)

        fake.frame = next_answer
        await control.press_target(Hass(), entry, target)
        fake.frame = frame
        assert len(fake.frames) == 2
        fake.frames.clear()

        for reply, message in (
            ((False, "*#*0##"), "command_rejected"),
            ((None, ""), "command_outcome_unknown"),
            (StationError("cannot_connect"), "command_outcome_unknown"),
            (StationError("bus_unavailable"), "bridge_unavailable"),
        ):
            fake.reply = reply
            with refused(message):
                await control.press_target(Hass(), entry, target)
        # Each attempt reached the station exactly once and was never repeated.
        assert fake.frames == [f"*8*{action}*{address}##"] * 4

        # Nothing is sent to another station, without a bridge or to a gone target.
        fake.frames.clear()
        fake.identity = "00:11:22:33:44:66"
        with refused("station_unverified"):
            await control.press_target(Hass(), entry, target)
        fake.identity = IDENTITY
        fake.down = True
        with refused("station_unverified"):
            await control.press_target(Hass(), entry, target)
        fake.down = False
        other = make_entry(FakeAgent(status_text(modules=[module])))
        with refused("control_target_changed"):
            await control.press_target(Hass(), other, target)
        gone = make_entry(FakeAgent(status_text(*BRIDGE, modules=[])))
        with refused("control_target_changed"):
            await control.press_target(Hass(), gone, target)
        assert not fake.frames

    asyncio.run(exercise())


RINGER = ("ringer_control", "ring_volume", "indoor_volume")


@pytest.mark.parametrize(
    ("key", "old", "new", "dimension"),
    [("ring_volume", 30, 60, 41), ("indoor_volume", 30, 0, 45)],
)
def test_ringer_is_written_once_and_read_back(monkeypatch, key, old, new, dimension):
    async def exercise():
        pause = asyncio.sleep
        monkeypatch.setattr(ringer.asyncio, "sleep", lambda _: pause(0))
        values = {"ring_volume": 30, "indoor_volume": 30}
        fake = install(monkeypatch, FakeAgent())
        fake.text = lambda _: status_text(*RINGER, **values)
        entry = make_entry(fake)
        frame = f"*#8**#{dimension}*{new}##"

        def stores(reply):
            def answer(_):
                values[key] = new
                return reply

            return answer

        for reply in ((True, "*#*1##"), (False, f"*#8**{dimension}*{new}##")):
            values[key] = old
            fake.frames.clear()
            fake.reply = stores(reply)
            await ringer.write_setting(Hass(), entry, key, new)
            assert fake.frames == [frame]
        # Already set: nothing is sent.
        fake.frames.clear()
        await ringer.write_setting(Hass(), entry, key, new)
        assert not fake.frames

        for reply, message in (
            ((False, "*#*0##"), "ringer_rejected"),
            ((False, f"*#8**{dimension + 1}*{new}##"), "ringer_unconfirmed"),
            ((None, ""), "ringer_unconfirmed"),
            ((True, "*#*1##"), "ringer_unconfirmed"),  # confirmed but not stored
            (StationError("cannot_connect"), "ringer_unconfirmed"),
        ):
            values[key] = old
            fake.frames.clear()
            fake.reply = reply
            with refused(message):
                await ringer.write_setting(Hass(), entry, key, new)
            assert fake.frames == [frame]

        fake.frames.clear()
        for bad in (-1, 101, "1", True, 1.0):
            with refused("invalid_ringer_setting"):
                await ringer.write_setting(Hass(), entry, key, bad)
        with refused("invalid_ringer_setting"):
            await ringer.write_setting(Hass(), entry, "other", 1)
        fake.identity = "00:11:22:33:44:66"
        with refused("station_unverified"):
            await ringer.write_setting(Hass(), entry, key, new)
        fake.identity = IDENTITY
        fake.text = lambda _: status_text("ring_volume", "indoor_volume", **values)
        with refused("ringer_unavailable"):
            await ringer.write_setting(Hass(), entry, key, new)
        assert not fake.frames

    asyncio.run(exercise())


def test_do_not_disturb_is_set_through_the_panel_and_read_back(monkeypatch):
    async def exercise():
        pause = asyncio.sleep
        monkeypatch.setattr(dnd.asyncio, "sleep", lambda _: pause(0))
        fake = install(monkeypatch, FakeAgent())
        entry = make_entry(fake)
        assert await dnd.read_dnd(Hass(), {}) == {"mode": 0, "duration": 1, "until": 5}
        await dnd.write_dnd(Hass(), entry, 1, 4)
        assert fake.silences == [(1, 4)]
        assert not fake.frames
        # A change the panel does not take is not confirmed.
        fake.panel_takes = False
        with refused("dnd_unconfirmed"):
            await dnd.write_dnd(Hass(), entry, 3, 4)
        fake.panel_takes = True
        for reply in (
            StationError("no_reply"),
            {"mode": 5, "duration": 1, "until": 0},
            {"mode": 0, "duration": 1},
            {"mode": True, "duration": 1, "until": 0},
        ):
            fake.dnd_reply = reply
            assert await dnd.read_dnd(Hass(), {}) is None
        fake.dnd_reply = None
        fake.silences.clear()
        for mode, hours in ((2, 1), (4, 1), (0, 0), (0, 13), (True, 1), (0, 1.0)):
            with refused("invalid_dnd_setting"):
                await dnd.write_dnd(Hass(), entry, mode, hours)
        fake.identity = "00:11:22:33:44:66"
        with refused("dnd_unconfirmed"):
            await dnd.write_dnd(Hass(), entry, 3, 1)
        assert not fake.silences

    asyncio.run(exercise())


def test_answering_machine_is_switched(monkeypatch):
    async def exercise():
        pause = asyncio.sleep
        monkeypatch.setattr(answering.asyncio, "sleep", lambda _: pause(0))
        fake = install(monkeypatch, FakeAgent())
        entry = make_entry(fake)
        assert await answering.read_answering(Hass(), entry.data) == {
            "enabled": False,
            "greeting": False,
        }
        await answering.write_answering(Hass(), entry, True)
        assert fake.machine == {"enabled": True, "greeting": False}
        await answering.write_answering(Hass(), entry, False)
        assert fake.switched == [1, 0]
        # Asked but not reported as switched: not confirmed.
        fake.set_answering = AsyncMock(return_value={"ok": True})
        with refused("answering_unconfirmed"):
            await answering.write_answering(Hass(), entry, True)
        # A state the answering machine does not report is none.
        for state in ({"enabled": 1, "greeting": False}, {"enabled": True}, None):
            fake.machine = state
            assert await answering.read_answering(Hass(), entry.data) is None
        fake.machine = StationError("no_reply")
        assert await answering.read_answering(Hass(), entry.data) is None
        del fake.set_answering
        fake.machine = {"enabled": False, "greeting": False}
        fake.switched.clear()
        fake.answering_reply = StationError("rejected")
        with refused("answering_unconfirmed"):
            await answering.write_answering(Hass(), entry, True)
        assert fake.switched == [1]
        fake.answering_reply = None
        fake.switched.clear()
        with refused("answering_unconfirmed"):
            await answering.write_answering(Hass(), entry, 1)
        fake.identity = "00:11:22:33:44:66"
        with refused("answering_unconfirmed"):
            await answering.write_answering(Hass(), entry, True)
        assert not fake.switched

    asyncio.run(exercise())


def test_panel_level_is_scoped_to_the_verified_station(monkeypatch):
    async def exercise():
        fake = install(
            monkeypatch, FakeAgent(status_text("panel_level", panel_level=50))
        )
        entry = make_entry(fake)
        await panel.set_panel_level(Hass(), entry, 40)
        assert fake.levels == [40]
        fake.panel_ok = False
        with refused("panel_unconfirmed"):
            await panel.set_panel_level(Hass(), entry, 41)
        fake.levels.clear()
        for bad in (0, 101, "40", True, 1.5):
            with refused("invalid_panel_level"):
                await panel.set_panel_level(Hass(), entry, bad)
        fake.identity = "00:11:22:33:44:66"
        with refused("panel_unconfirmed"):
            await panel.set_panel_level(Hass(), entry, 40)
        asleep = make_entry(FakeAgent())
        with refused("panel_unavailable"):
            await panel.set_panel_level(Hass(), asleep, 40)
        assert not fake.levels

    asyncio.run(exercise())


def test_call_events_follow_the_agent_channel(monkeypatch):
    async def exercise():
        fake = install(monkeypatch, FakeAgent(status_text(*BRIDGE)))
        entry = make_entry(fake)
        seen = []
        frames = []
        task = asyncio.create_task(
            floor_bus.observe(
                Hass(),
                entry,
                lambda *event: seen.append(event),
                lambda *frame: frames.append(frame),
            )
        )
        fake.frame_seen("*8*1#13#2*201##")
        fake.frame_seen("*8*9#1#4*20##")
        fake.frame_seen("*8*66*4##")
        fake.frame_seen("*7*73#0#0*##")  # not a call event
        fake.emit("request", own=False, frame="*8*1#13#2*201##")  # a request, no event
        fake.emit("monitor", method="webrtc.onScreenshot")
        fake.emit("link", broker=False)
        with pytest.raises(StationError, match="cannot_connect"):
            await asyncio.wait_for(task, 5)
        assert seen == [
            ("ready",),
            ("floor_bell_pressed", None),
            ("caller_identified", "20"),
        ]
        # Every bus frame, a call event or not, reaches the call registry's
        # hook; the agent's ready event named no epoch, so no ring identity.
        assert frames == [
            ("*8*1#13#2*201##", None),
            ("*8*9#1#4*20##", None),
            ("*8*66*4##", None),
            ("*7*73#0#0*##", None),
        ]
        assert not fake.frames and fake.watchers == 0

        # A closed channel ends the observation; another station is never observed.
        fake.queue.put_nowait(None)
        await asyncio.wait_for(floor_bus.observe(Hass(), entry, seen.append), 5)
        fake.identity = "00:11:22:33:44:66"
        with pytest.raises(StationError, match="wrong_station"):
            await floor_bus.observe(Hass(), entry, seen.append)
        fake.identity = IDENTITY
        without = make_entry(FakeAgent())
        with pytest.raises(StationError, match="wrong_station"):
            await floor_bus.observe(Hass(), without, seen.append)

    asyncio.run(exercise())


def test_recordings_recheck_station_and_capability(monkeypatch):
    async def exercise():
        token = "a" * 64
        clip = f"7-avi-{token}"
        fake = install(monkeypatch, FakeAgent(status_text("recording_archive")))
        fake.outputs["/recordings"] = f"7 avi 13 5 {token}\n"
        fake.streams[f"/recordings/{clip}/video"] = b"RIFF" + bytes(20)
        entry = make_entry(fake)
        entry.runtime_data.last_update_success = True
        hass = Hass()
        assert recordings.archive_available(entry)
        assert [c.identifier for c in await recordings.list_clips(hass, entry)] == [
            clip
        ]
        assert await recordings.read_clip(hass, entry, clip) == (
            b"RIFF" + bytes(20),
            "video/x-msvideo",
        )
        # A stream the station cut short is a failure, not a short message.
        fake.streams[f"/recordings/{clip}/video"] = Bytes(b"RIFF", fail=True)
        with pytest.raises(StationError, match="video_unavailable"):
            await recordings.read_clip(hass, entry, clip)

        fake.requested.clear()
        for identifier in ("7-avi-zz", None, "", f"7-mp4-{token}", f"../{clip}"):
            with pytest.raises(StationError, match="invalid_recording"):
                await recordings.read_clip(hass, entry, identifier)
        fake.identity = "00:11:22:33:44:66"
        with pytest.raises(StationError, match="wrong_station"):
            await recordings.read_clip(hass, entry, clip)
        with pytest.raises(StationError, match="wrong_station"):
            await recordings.list_clips(hass, entry)
        fake.identity = IDENTITY
        without = make_entry(FakeAgent())  # capability gone
        without.runtime_data.last_update_success = True
        stale = make_entry(fake)  # last refresh failed
        stale.runtime_data.last_update_success = False
        for other in (without, stale):
            assert not recordings.archive_available(other)
            with pytest.raises(StationError, match="video_unavailable"):
                await recordings.read_clip(hass, other, clip)
            with pytest.raises(StationError, match="video_unavailable"):
                await recordings.list_clips(hass, other)
        fake.down = True
        with pytest.raises(StationError, match="video_unavailable"):
            await recordings.read_clip(hass, entry, clip)
        assert not [item for item in fake.requested if item != "/recordings"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "row",
    [
        "7 avi 12 5 " + "a" * 64,  # too small to be a message
        "7 mp4 13 5 " + "a" * 64,
        "7 avi 13 -1 " + "a" * 64,
        "7 avi 13 5 " + "A" * 64,
        "7 avi 13 5",
        "x avi 13 5 " + "a" * 64,
    ],
)
def test_a_bad_listing_row_is_refused(monkeypatch, row):
    async def exercise():
        fake = install(monkeypatch, FakeAgent(status_text("recording_archive")))
        fake.outputs["/recordings"] = row + "\n"
        entry = make_entry(fake)
        entry.runtime_data.last_update_success = True
        with pytest.raises(StationError, match="invalid_recording"):
            await recordings.list_clips(Hass(), entry)

    asyncio.run(exercise())


JPEG = bytes.fromhex("ffd80102ffd9")
STAMP = "1:2:6:1765270800.000000000"


def test_ring_photo_is_read_for_the_addressed_call():
    async def exercise():
        fake = FakeAgent()
        fake.outputs["/ring-photo"] = "absent\n"
        fake.streams["/ring-photo/read"] = JPEG
        preview = ring_preview.RingPreview()

        async def frame(value):
            await preview.event(fake, "frame", {"frame": value})

        async def screenshot():
            await preview.event(fake, "monitor", {"method": "webrtc.onScreenshot"})

        await frame("*8*1#1#4#21*11##")
        await frame("*8*9#1#4*20##")
        await screenshot()
        assert preview.current() == JPEG
        assert fake.requested[-1] == ("/ring-photo/read", {"after": "absent"})
        # Another outdoor unit's ring brings its photo just the same.
        for caller in ("*8*9#1#4*21##", "*8*9#1#4*20#2##"):
            await frame("*8*1#1#4#21*11##")
            await frame(caller)
            await screenshot()
            assert preview.current() == JPEG

        # A unit without a camera, a view's caller, a malformed address, a
        # stale file or no image: nothing kept.
        for caller, data in (
            ("*8*9#1#2*21##", JPEG),
            ("*8*9#5#4*20##", JPEG),
            ("*8*9#1#4*20#", JPEG),
            ("*8*9#1#4*20##", b"not a jpeg"),
            ("*8*9#1#4*20##", None),
        ):
            fake.outputs["/ring-photo"] = STAMP + "\n"
            fake.streams["/ring-photo/read"] = data
            await frame("*8*1#1#4#21*11##")
            assert preview.current() is None and preview.baseline == STAMP
            await preview.event(fake, "frame", {"frame": caller})
            await screenshot()
            assert preview.current() is None
        # Without a usable baseline no later picture is attributed to the call.
        fake.outputs["/ring-photo"] = "$(id)\n"
        fake.streams["/ring-photo/read"] = JPEG
        await frame("*8*1#1#4#21*11##")
        await frame("*8*9#1#4*20##")
        await screenshot()
        assert preview.current() is None
        # The end of the call drops a held picture.
        fake.outputs["/ring-photo"] = "absent\n"
        await frame("*8*1#1#4#21*11##")
        await frame("*8*9#1#4*20##")
        await screenshot()
        assert preview.current() == JPEG
        await frame("*8*3#1#4*11##")
        assert preview.current() is None
        # Answered before its photo came, the call still gets the photo.
        await frame("*8*1#1#4#21*11##")
        await frame("*8*9#1#4*20##")
        await frame("*8*2#1#4*20##")
        await screenshot()
        assert preview.current() == JPEG
        # The floor bell, pressed and released meanwhile, takes nothing.
        await frame("*8*1#1#4#21*11##")
        await frame("*8*9#1#4*20##")
        await frame("*8*1#13#2*11##")
        await frame("*8*9#13#2*11##")
        await screenshot()
        assert preview.current() == JPEG

    asyncio.run(exercise())


def test_stream_options_become_station_settings_one_by_one():
    from custom_components.bticino_c3x2.door_session import stream_settings

    assert stream_settings({}) == {}
    assert stream_settings(
        {
            "stream_width": 960,
            "stream_height": 576.0,
            "stream_fps": 25,
            "stream_bitrate": 3000,
        }
    ) == {"width": 960, "height": 576, "fps": 25, "bitrate": 3000000}
    assert stream_settings({"stream_fps": 30}) == {"fps": 30}
    # A value outside what the station takes is left out, the others stay.
    assert (
        stream_settings(
            {
                "stream_width": 961,
                "stream_height": 62,
                "stream_fps": 31,
                "stream_bitrate": 30721,
            }
        )
        == {}
    )
    assert stream_settings(
        {"stream_width": "960", "stream_fps": True, "stream_bitrate": 100}
    ) == {"bitrate": 100000}


def test_the_ring_watcher_knows_the_outdoor_units_from_the_module_list(monkeypatch):
    """A ring reaches the door stream only through this watcher; it reads the
    station's outdoor units from the coordinator's module list."""

    async def exercise():
        fake = FakeAgent(status_text("mqtt_call_events", "live_self_view"))
        fake.outputs["/ring-photo"] = "absent\n"
        monkeypatch.setattr(ring_preview, "agent", lambda hass, config: fake)
        for modules, reaches in (([UNIT], True), (None, False)):
            fake.module_list = modules
            entry = make_entry(fake)
            rings = []
            preview = ring_preview.RingPreview()

            async def ring(preview=preview, rings=rings):
                rings.append((preview.epoch, preview.sequence))

            preview.on_ring = ring
            changed = asyncio.Event()
            task = asyncio.ensure_future(preview.watch(None, entry, changed.set))
            preview.feed("frame", {"frame": "*8*1#1#4#21*11##"}, f"{'a' * 32}-7")
            preview.lost()
            await asyncio.wait_for(changed.wait(), 1)
            assert rings == ([("a" * 32, 7)] if reaches else [])
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(exercise())


def test_the_ring_watcher_follows_the_shared_bus_feed(monkeypatch):
    """The entry's one bus subscription hands live frames to the preview and
    tells it about a lost connection; a detached preview gets nothing."""

    async def exercise():
        preview = ring_preview.RingPreview()
        coordinator = idle_runtime(
            last_update_success=True,
            data=SimpleNamespace(mqtt_call_events=True, raw={}),
            door_stream=None,
        )
        entry = SimpleNamespace(runtime_data=coordinator)
        feed = floor_bus.BusFeed(None, entry, coordinator, None)
        feed.task = asyncio.current_task()
        feed.ready = True
        monkeypatch.setattr(floor_bus, "clear_intercom", lambda hass, entry: None)
        feed.preview = preview
        feed._session("frame", {"frame": "*8*1#1#4#21*11##"}, "e-3")
        feed._session("monitor", {"method": "webrtc.onScreenshot"}, "e-4")
        feed._session("call", {"generation": 1}, "e-5")
        feed._lost()
        assert [preview.queue.get_nowait() for _ in range(3)] == [
            ("frame", {"frame": "*8*1#1#4#21*11##"}, "e-3"),
            ("monitor", {"method": "webrtc.onScreenshot"}, "e-4"),
            None,
        ]
        assert preview.queue.empty()
        feed.preview = None
        feed.ready = True
        feed._session("frame", {"frame": "*8*1#1#4#21*11##"}, "e-6")
        feed._lost()
        assert preview.queue.empty()
        feed.sessions.reset()

    asyncio.run(exercise())


def test_preview_filters_noise_and_resets_before_overflowing():
    preview = ring_preview.RingPreview()
    for _ in range(100):
        preview.feed("monitor", {"method": "unrelated"}, None)
        preview.feed("frame", {"frame": "*8*65*20##"}, None)
    assert preview.queue.empty()
    assert 0 < preview.queue.maxsize <= 32
    for _ in range(preview.queue.maxsize):
        preview.feed("monitor", {"method": "webrtc.onScreenshot"}, None)
    ring = {"frame": "*8*1#1#4#21*11##"}
    preview.feed("frame", ring, "a-1")
    assert preview.queue.get_nowait() is None
    assert preview.queue.get_nowait() == ("frame", ring, "a-1")
    assert preview.queue.empty()
