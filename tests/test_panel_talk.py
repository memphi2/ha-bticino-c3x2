"""The station microphone for the camera shown on the panel."""

import asyncio
import inspect
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock

import numpy as np
import pytest

from custom_components.bticino_c3x2 import panel_camera as cam
from custom_components.bticino_c3x2 import panel_talk
from custom_components.bticino_c3x2.api import StationError

# What a view that can speak offers: a section for the camera's sound, then
# one for speech.
TWO_WAY = "recvonly+sendonly"

PART = np.tile(np.array([1200, -7], "<i2"), panel_talk.SAMPLES).tobytes()


def microphone(parts=None):
    """A reader on the station that delivers sound until it is ended."""
    process = MagicMock(exit_status=None)
    process.terminate.side_effect = lambda: setattr(process, "exit_status", -15)

    async def read(size):
        assert size == panel_talk.PART
        await asyncio.sleep(0.002)
        if parts is not None:
            if not parts:
                raise asyncio.IncompleteReadError(b"", size)
            return parts.pop(0)
        return PART

    process.stdout.readexactly = AsyncMock(side_effect=read)
    return process


def speech(push=None, *, opens=None):
    """A camera's side of the microphone."""
    heard = []

    def take(frame):
        heard.append(frame)
        return None if push is None else push(frame)

    source = NS(
        start=AsyncMock(side_effect=opens, return_value=take),
        stop=Mock(),
    )
    return source, heard


def stage(monkeypatch, *, muted=False, readers=None, sound=True):
    """A live view with a free station, and the readers it hands out in turn."""
    readers = [microphone()] if readers is None else readers
    handed = iter(readers)
    station = NS(idle=True)
    monkeypatch.setattr(panel_talk, "speaker_idle", lambda entry: station.idle)
    view = NS(
        muted=muted,
        entry=object(),
        task=asyncio.current_task(),
        writer=NS(write=Mock()),
        _speaker=AsyncMock(side_effect=lambda stack, command: next(handed, None)),
        sound=None,
    )
    if sound:
        view.sound = NS(muted=muted)
        view.sound.mute = Mock(
            side_effect=lambda muted: setattr(view.sound, "muted", muted)
        )
    return view, panel_talk.LiveTalk(view, 48), station, readers


async def settle(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.002)


def told(view):
    return [call.args[0] for call in view.writer.write.call_args_list]


def test_the_microphone_opens_by_a_tap_and_closes_by_the_next(monkeypatch):
    async def run():
        view, talk, _, (reader,) = stage(monkeypatch)
        source, heard = speech()
        assert told(view) == []
        talk.offer(source)
        assert told(view) == [b"TALK 48 1\n"]
        await asyncio.sleep(0.02)
        # Offered is not open: nothing touched the station.
        view._speaker.assert_not_awaited()
        source.start.assert_not_awaited()
        talk.ask(True)
        await settle(lambda: len(heard) >= 3)
        assert view._speaker.await_args.args[1] == panel_talk.CAPTURE
        assert told(view)[-1] == b"TALK 48 2\n" and talk.open and talk.busy
        frame = heard[0]
        assert frame.sample_rate == 48000 and frame.layout.name == "stereo"
        assert frame.samples == panel_talk.SAMPLES
        # Only the first channel is speech.
        assert set(frame.to_ndarray().reshape(-1).tolist()) == {1200}
        # A second tap while it is open starts nothing new.
        talk.ask(True)
        assert view._speaker.await_count == 1
        talk.ask(False)
        await settle(lambda: not talk.busy)
        assert reader.terminate.called and not talk.open
        source.stop.assert_called_once_with()
        assert told(view) == [b"TALK 48 1\n", b"TALK 48 2\n", b"TALK 48 1\n"]
        await talk.close()

    asyncio.run(run())


@pytest.mark.parametrize("muted", [False, True])
def test_the_microphone_leaves_the_cameras_sound_as_it_is(monkeypatch, muted):
    async def run():
        view, talk, _, _ = stage(monkeypatch, muted=muted)
        source, heard = speech()
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: heard and talk.open)
        assert view.sound.muted is muted
        talk.ask(False)
        await settle(lambda: not talk.busy)
        view.sound.mute.assert_not_called()
        assert view.sound.muted is muted
        await talk.close()

    asyncio.run(run())


def live(monkeypatch, *, muted=False):
    """A view with the real sound and microphone of one camera on a free station."""
    from custom_components.bticino_c3x2 import media_player, panel_sound

    station = NS(idle=True)
    for module in (panel_talk, panel_sound):
        monkeypatch.setattr(module, "speaker_idle", lambda entry: station.idle)
    opened = []

    async def channel(stack, command):
        process = microphone() if command == panel_talk.CAPTURE else MagicMock()
        if command != panel_talk.CAPTURE:
            assert command == media_player.LISTEN
            process.exit_status = None
            process.stdin.drain = AsyncMock()
            process.terminate.side_effect = lambda: setattr(process, "exit_status", -15)
        opened.append((command, process))
        return process

    view = NS(
        muted=muted,
        level=60,
        remember=lambda kept: setattr(view, "level", kept),
        restore=AsyncMock(),
        delay=0.0,
        entry=object(),
        task=asyncio.current_task(),
        writer=NS(write=Mock()),
        _speaker=AsyncMock(side_effect=channel),
    )
    view.sound = panel_sound.LiveSound(view, 48)
    part = panel_sound.Samples(b"\x01\x00" * 1920)
    return view, panel_talk.LiveTalk(view, 48), station, opened, part


def played(opened):
    return [p for command, p in opened if command != panel_talk.CAPTURE]


def readers(opened):
    return [p for command, p in opened if command == panel_talk.CAPTURE]


def test_sound_plays_on_at_its_level_while_the_microphone_opens_and_closes(
    monkeypatch,
):
    from custom_components.bticino_c3x2 import panel_sound

    async def run():
        view, talk, _, opened, part = live(monkeypatch)
        sound = view.sound
        source, heard = speech()
        talk.offer(source)
        sound.offer(part)
        await settle(lambda: played(opened) and played(opened)[0].stdin.write.called)
        (speaker,) = played(opened)
        talk.ask(True)
        await settle(lambda: talk.open and heard)
        before = speaker.stdin.write.call_count
        sound.offer(part)
        await settle(lambda: speaker.stdin.write.call_count > before)
        # The same channel, the same level, and the panel was told nothing new.
        assert speaker.stdin.write.call_args.args[0] == panel_sound.scaled(part, 60)
        assert not speaker.terminate.called and not sound.muted
        assert [line for line in told(view) if line.startswith(b"SOUND")] == [
            b"SOUND 48 1 60\n"
        ]
        talk.ask(False)
        await settle(lambda: not talk.busy)
        before = speaker.stdin.write.call_count
        sound.offer(part)
        await settle(lambda: speaker.stdin.write.call_count > before)
        assert len(played(opened)) == 1 and not speaker.terminate.called
        assert readers(opened)[0].terminate.called
        await talk.close()
        await sound.close()

    asyncio.run(run())


def test_sound_asked_for_while_speaking_starts_beside_the_microphone(monkeypatch):
    async def run():
        view, talk, _, opened, part = live(monkeypatch, muted=True)
        sound = view.sound
        source, heard = speech()
        talk.offer(source)
        sound.found()
        talk.ask(True)
        await settle(lambda: talk.open and heard)
        assert not played(opened)
        # The speaker button, then the slider, during speech.
        sound.mute(False)
        sound.offer(part)
        await settle(lambda: played(opened) and played(opened)[0].stdin.write.called)
        sound.volume(30, True)
        assert sound.level == 30 and view.level == 30
        (reader,) = readers(opened)
        assert talk.open and not reader.terminate.called
        count = len(heard)
        await settle(lambda: len(heard) > count)
        # Muted while speaking, it stays muted when the speech ends.
        sound.mute(True)
        await settle(lambda: played(opened)[0].terminate.called)
        assert talk.open
        talk.ask(False)
        await settle(lambda: not talk.busy)
        assert sound.muted and len(played(opened)) == 1
        await talk.close()
        await sound.close()

    asyncio.run(run())


def test_a_ring_ends_the_sound_and_the_speech_together(monkeypatch):
    async def run():
        view, talk, station, opened, part = live(monkeypatch)
        sound = view.sound
        source, _ = speech()
        talk.offer(source)
        sound.offer(part)
        talk.ask(True)
        await settle(lambda: talk.open and played(opened))
        station.idle = False
        sound.offer(part)
        await settle(lambda: not talk.busy and sound.muted)
        assert readers(opened)[0].terminate.called
        assert played(opened)[0].terminate.called
        assert told(view)[-2:] in (
            [b"SOUND 48 0 60\n", b"TALK 48 1\n"],
            [b"TALK 48 1\n", b"SOUND 48 0 60\n"],
        )
        await talk.close()
        await sound.close()

    asyncio.run(run())


def test_a_view_without_sound_can_still_speak(monkeypatch):
    async def run():
        _view, talk, _, _ = stage(monkeypatch, sound=False)
        source, heard = speech()
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: heard)
        await talk.close()
        assert not talk.busy

    asyncio.run(run())


def test_speech_ends_by_itself_after_its_time(monkeypatch):
    async def run():
        monkeypatch.setattr(panel_talk, "TALK_SECONDS", 0.05)
        view, talk, _, (reader,) = stage(monkeypatch)
        source, heard = speech()
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: talk.open)
        await settle(lambda: not talk.busy)
        assert reader.terminate.called and heard
        assert told(view)[-1] == b"TALK 48 1\n"
        # Another tap starts anew.
        view._speaker.side_effect = None
        view._speaker.return_value = microphone()
        talk.ask(True)
        await settle(lambda: talk.open)
        await talk.close()

    asyncio.run(run())


@pytest.mark.parametrize("cause", ["ring", "lost", "ended", "refused"])
def test_a_ring_a_lost_reader_or_a_closed_camera_ends_the_speech(monkeypatch, cause):
    async def run():
        parts = [PART] * 3 if cause == "lost" else None
        view, talk, station, (reader,) = stage(monkeypatch, readers=[microphone(parts)])
        taken = []
        source, _ = speech(
            (lambda frame: taken.append(frame) or len(taken) < 3)
            if cause == "refused"
            else None
        )
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: talk.open)
        if cause == "ring":
            station.idle = False
        elif cause == "ended":
            reader.stdout.readexactly.side_effect = OSError
        await settle(lambda: not talk.busy)
        assert reader.terminate.called or reader.exit_status is not None
        assert told(view)[-1] == b"TALK 48 1\n"
        view.sound.mute.assert_not_called()
        source.stop.assert_called_once_with()
        await talk.close()

    asyncio.run(run())


def test_a_busy_station_never_opens_the_microphone(monkeypatch):
    async def run():
        view, talk, station, _ = stage(monkeypatch)
        source, heard = speech()
        talk.offer(source)
        station.idle = False
        talk.ask(True)
        await settle(lambda: not talk.busy)
        view._speaker.assert_not_awaited()
        source.start.assert_not_awaited()
        view.sound.mute.assert_not_called()
        assert told(view) == [b"TALK 48 1\n"] and not heard
        await talk.close()

    asyncio.run(run())


def test_a_reader_that_cannot_start_leaves_the_view_as_it_was(monkeypatch):
    async def run():
        view, talk, _, _ = stage(monkeypatch, readers=[])
        source, heard = speech()
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: source.stop.called)
        await settle(lambda: not talk.busy)
        assert told(view) == [b"TALK 48 1\n"] and not heard
        view.sound.mute.assert_not_called()
        await talk.close()

    asyncio.run(run())


def test_a_camera_whose_answer_takes_no_speech_gets_no_button(monkeypatch):
    async def run():
        view, talk, _, _ = stage(monkeypatch)
        line = panel_talk.Line(talk)
        line.refuse()
        assert talk.source is None and told(view) == []
        # Without a button nothing can be asked.
        talk.ask(True)
        assert not talk.busy
        view._speaker.assert_not_awaited()
        await talk.close()

    asyncio.run(run())


def test_a_camera_that_does_not_answer_in_time_is_not_spoken_to(monkeypatch):
    async def run():
        monkeypatch.setattr(panel_talk, "START_SECONDS", 0.03)
        view, talk, _, _ = stage(monkeypatch)
        source = NS(start=AsyncMock(side_effect=asyncio.Event().wait), stop=Mock())
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: source.start.await_count)
        await settle(lambda: not talk.busy)
        view._speaker.assert_not_awaited()
        assert told(view) == [b"TALK 48 1\n"]
        await talk.close()

    asyncio.run(run())


def test_leaving_the_view_ends_the_speech_and_tells_the_panel_nothing(monkeypatch):
    async def run():
        view, talk, _, (reader,) = stage(monkeypatch)
        source, _ = speech()
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: talk.open)
        before = told(view)
        view.task = object()
        await talk.close()
        assert reader.terminate.called and not talk.busy
        view.sound.mute.assert_not_called()
        assert told(view) == before

    asyncio.run(run())


def test_a_withdrawn_microphone_stops_at_once(monkeypatch):
    async def run():
        view, talk, _, (reader,) = stage(monkeypatch)
        source, _ = speech()
        talk.offer(source)
        talk.ask(True)
        await settle(lambda: talk.open)
        talk.withdraw()
        await settle(lambda: not talk.busy)
        assert reader.terminate.called
        assert told(view)[-1] == b"TALK 48 0\n"
        await talk.close()

    asyncio.run(run())


def test_the_microphone_only_changes_what_the_running_connection_sends(
    monkeypatch,
):
    async def run():
        view, talk, _, (reader,) = stage(monkeypatch)
        track = NS(push=Mock(return_value=None), clear=Mock())
        line = panel_talk.Line(talk)
        assert await line.start() is None and told(view) == []
        line.connected(track)
        assert talk.source is line and told(view) == [b"TALK 48 1\n"]
        talk.ask(True)
        await settle(lambda: track.push.call_count >= 2)
        assert talk.open and not line.cut
        talk.ask(False)
        await settle(lambda: not talk.busy)
        # Silence again at once: what still waited is dropped.
        track.clear.assert_called_once_with()
        assert reader.terminate.called
        # The same connection takes the next speech.
        assert await line.start() is track.push
        line.closed()
        assert talk.source is None and not line.cut
        assert await line.start() is None
        assert told(view)[-1] == b"TALK 48 0\n"
        await talk.close()

    asyncio.run(run())


def test_a_connection_lost_while_speaking_is_marked_and_ends_the_speech(monkeypatch):
    async def run():
        view, talk, _, (reader,) = stage(monkeypatch)
        track = NS(push=Mock(return_value=None), clear=Mock())
        line = panel_talk.Line(talk)
        line.connected(track)
        talk.ask(True)
        await settle(lambda: talk.open)
        line.closed()
        assert line.cut
        await settle(lambda: not talk.busy)
        assert reader.terminate.called and told(view)[-1] == b"TALK 48 0\n"
        view.sound.mute.assert_not_called()
        await talk.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("capabilities", "expected"),
    [
        (NS(two_way_audio=True), True),
        (NS(two_way_audio=False), False),
        (NS(two_way_audio=1), False),
        (NS(), False),
        (None, False),
    ],
)
def test_only_home_assistants_answer_offers_the_microphone(capabilities, expected):
    assert panel_talk.two_way(NS(camera_capabilities=capabilities)) is expected
    assert panel_talk.two_way(NS()) is False


def test_the_reader_guards_the_station_and_returns_its_switch():
    script = panel_talk._MIC
    # Nothing is changed before the station is known to be free.
    assert script.index("free || exit 1") < script.index("input on")
    assert script.index("off microphone EN_MIC_NOECHO") < script.index("input on")
    assert script.index("trap '") < script.index("input on")
    assert "input off' EXIT" in script
    assert "flock -n 9" in script and "pcm0c/sub0/status) == closed" in script
    for switch in ("EXT HP2 Enable", "EN_HP_RING", "EN_HP_VDE", "EN_HP_NOECHO"):
        assert switch in script
    assert f"timeout {panel_talk.TALK_SECONDS + 5} /usr/bin/arecord" in script
    assert script.count("free || exit 1") == 2
    assert panel_talk.CAPTURE.startswith("exec /bin/bash -c ")
    # No file on the station and nothing kept in Home Assistant.
    source = inspect.getsource(panel_talk)
    assert ">" not in script.replace("2>/dev/null", "").replace("exec 9<", "")
    for word in ("Store", "open(", "_LOGGER", "write_bytes"):
        assert word not in source


def test_the_reader_and_the_sound_player_do_not_stop_each_other():
    from custom_components.bticino_c3x2 import media_player

    reader, player = panel_talk._MIC, media_player._ROUTE
    # Each holds its own lock and waits for its own device only.
    assert "exec 9</proc/asound/card1\n" in reader and "card2/pcm" not in reader
    assert "exec 9</proc/asound/card2\n" in player and "card1" not in player
    # Neither takes the other's switch for a ring or a call.
    assert "'EXT HP Enable'" in player and "EXT HP Enable" not in reader
    assert "EN_MIC" not in player and "microphone" not in player
    # Both still give way to the same ring and call routes.
    for switch in ("EXT HP2 Enable", "EN_HP_RING", "EN_HP_VDE", "EN_HP_NOECHO"):
        assert switch in reader and switch in player


def view(talk=None, sound=None):
    handler = cam.CameraView(None, NS(options={}), None)
    handler.talk = talk
    handler.sound = sound
    return handler


def test_the_panels_microphone_line_reaches_the_live_view_only_when_valid():
    talk = NS(index=48, ask=Mock(), busy=False)
    handler = view(talk)
    handler.control("T 48 1")
    handler.control("T 48 0")
    assert [call.args for call in talk.ask.call_args_list] == [(True,), (False,)]
    for line in (
        "T",
        "T 48",
        "T 48 2",
        "T x 1",
        "T 48 1 1",
        "T 48 -1",
        "T 4800 1",
        "T 48 1.0",
        # Another view's slot.
        "T 49 1",
    ):
        handler.control(line)
    assert talk.ask.call_count == 2
    # No live view: nothing to open.
    handler.talk = None
    handler.control("T 48 1")


def test_the_speaker_button_and_slider_work_while_the_microphone_is_open():
    sound = NS(index=48, present=True, mute=Mock(), volume=Mock())
    handler = view(NS(index=48, busy=True), sound)
    handler.muted = True
    handler.control("S 48 1")
    assert not handler.muted
    handler.control("S 48 70 1")
    handler.control("S 48 0")
    assert handler.muted
    handler.control("S 48 0 1")
    assert [call.args for call in sound.mute.call_args_list] == [(False,), (True,)]
    assert [call.args for call in sound.volume.call_args_list] == [
        (70, True),
        (0, True),
    ]


def audio_sections(sdp):
    """The direction of each audio section of an offer or answer, in its order."""
    return [
        next(
            d
            for d in ("sendrecv", "recvonly", "sendonly", "inactive")
            if f"a={d}" in part
        )
        for part in sdp.split("\nm=")[1:]
        if part.startswith("audio")
    ]


def audio_formats(sdp):
    """The sound formats of each audio section, in its order."""
    return [
        [
            line.split(" ", 1)[1].split("/")[0]
            for line in part.splitlines()
            if line.startswith("a=rtpmap:")
        ]
        for part in sdp.split("\nm=")[1:]
        if part.startswith("audio")
    ]


def loopback(
    panel_rtc, directions, heard, *, refuse=0, two_way=True, quiet=None, answers=None
):
    """A camera that answers each offer and notes what it was asked for.

    It sends its sound in one format and takes speech only in another, each
    in the section the offer has for it. ``refuse`` counts the offers with a
    microphone it rejects first. Sound below the level of speech is counted
    in ``quiet``, and its answers are kept in ``answers``.
    """
    from aiortc import AudioStreamTrack, RTCRtpSender, VideoStreamTrack

    formats = {c.mimeType: c for c in RTCRtpSender.getCapabilities("audio").codecs}

    peers = []
    left = [refuse]

    async def listen(track):
        while True:
            frame = await track.recv()
            if np.abs(frame.to_ndarray()).max() > 500:
                heard.append(frame)
            elif quiet is not None:
                quiet.append(frame)

    async def answer(sdp, session, send):
        directions.append("+".join(audio_sections(sdp)))
        if left[0] and directions[-1] == TWO_WAY:
            left[0] -= 1
            send(panel_rtc.WebRTCError("failed", "private details"))
            return
        peer = panel_rtc.door_rtc.new_peer()
        peers.append(peer)
        tasks = []

        @peer.on("track")
        def _(track):
            if track.kind == "audio":
                tasks.append(asyncio.ensure_future(listen(track)))

        peer.tasks = tasks
        peer.addTransceiver(VideoStreamTrack(), direction="sendonly")
        peer.addTransceiver(
            AudioStreamTrack(), direction="sendonly"
        ).setCodecPreferences([formats["audio/PCMU"]])
        if directions[-1] == TWO_WAY:
            peer.addTransceiver("audio", direction="recvonly").setCodecPreferences(
                [formats["audio/PCMA"]]
            )
        await peer.setRemoteDescription(
            panel_rtc.door_rtc.RTCSessionDescription(sdp, "offer")
        )
        await peer.setLocalDescription(await peer.createAnswer())
        if answers is not None:
            answers.append(peer.localDescription.sdp)
        send(panel_rtc.WebRTCAnswer(peer.localDescription.sdp))

    async def close(only=None):
        for peer in peers if only is None else [peers[only]]:
            for task in peer.tasks:
                task.cancel()
            await peer.close()

    camera = NS(
        async_handle_async_webrtc_offer=answer,
        close_webrtc_session=Mock(),
        camera_capabilities=NS(two_way_audio=two_way),
    )
    return camera, close


async def settle_long(condition):
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


def live_view(monkeypatch, camera, waits=(0.01, 0.01)):
    """The panel's view of a C300X camera, with a free station."""
    monkeypatch.setattr(panel_talk, "speaker_idle", lambda entry: True)
    monkeypatch.setattr(cam, "LISTEN_RETRY_SECONDS", waits)
    handler = cam.CameraView(Mock(), NS(options={}), NS(write=Mock()))
    handler.task = asyncio.current_task()
    handler.platform = Mock(return_value="bticino_c300x")
    handler._speaker = AsyncMock(side_effect=lambda stack, command: microphone())
    monkeypatch.setattr(
        cam.camera, "get_camera_from_entity_id", lambda hass, key: camera
    )

    async def job(function, *args):
        return function(*args)

    handler.hass.async_add_executor_job = job
    return handler


def lines(handler):
    return [call.args[0] for call in handler.writer.write.call_args_list]


def test_a_view_can_speak_from_its_start_and_sends_silence_until_the_tap(
    monkeypatch,
):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        directions, heard, quiet, frames = [], [], [], []
        camera, close = loopback(panel_rtc, directions, heard, quiet=quiet)
        handler = live_view(monkeypatch, camera)
        state = NS(tapped=None, closed=None)

        async def send(data):
            frames.append(data)
            if state.tapped is None and len(frames) >= 2 and len(quiet) >= 5:
                # Silence arrived, nothing was spoken, the station was left alone.
                assert not heard
                handler._speaker.assert_not_awaited()
                state.tapped = len(frames)
                handler.control("T 48 1")
            elif state.tapped and heard and state.closed is None:
                state.closed = len(frames)
                handler.control("T 48 0")
            elif (
                state.closed
                and lines(handler)[-1] == b"TALK 48 1\n"
                and len(frames) > state.closed + 2
            ):
                handler.failed.set()

        handler.send = send
        try:
            async with asyncio.timeout(30):
                await handler.stream(48, "camera.x")
        finally:
            await close()
        # One offer and one session for the whole view: the tap opened nothing.
        assert directions == [TWO_WAY]
        assert camera.close_webrtc_session.call_count == 1
        assert heard and len(frames) > state.closed > state.tapped
        assert handler._speaker.await_count == 1
        told = [line for line in lines(handler) if line.startswith(b"TALK")]
        assert told == [b"TALK 48 1\n", b"TALK 48 2\n", b"TALK 48 1\n", b"TALK 48 0\n"]

    asyncio.run(run())


def test_a_view_that_can_speak_also_hears_the_camera():
    """Sound and speech of one view, each in the format the camera gives it."""
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        directions, heard, answers, frames, parts = [], [], [], [], []
        camera, close = loopback(panel_rtc, directions, heard, answers=answers)
        stop = asyncio.Event()
        found = Mock()
        line = NS(shown=False, voice=None, refuse=Mock(), closed=Mock())
        line.connected = lambda voice: setattr(line, "voice", voice)

        def check():
            if len(frames) >= 3 and parts and heard:
                stop.set()

        async def sink(data):
            frames.append(data)
            if line.voice is not None:
                line.voice.push(panel_talk.voice(PART))
            check()

        def offer(part):
            parts.append(part)
            check()

        sound = NS(listening=True, found=found, offer=offer)
        try:
            async with asyncio.timeout(20):
                await panel_rtc.receive(camera, 48, sink, stop, sound=sound, talk=line)
        finally:
            await close()
        assert directions == [TWO_WAY]
        assert audio_sections(answers[0]) == ["sendonly", "recvonly"]
        assert audio_formats(answers[0]) == [["PCMU"], ["PCMA"]]
        found.assert_called_once()
        assert parts and heard
        line.refuse.assert_not_called()
        camera.close_webrtc_session.assert_called_once()

    asyncio.run(run())


def test_a_camera_without_speech_is_only_listened_to(monkeypatch):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        directions, heard, frames = [], [], []
        camera, close = loopback(panel_rtc, directions, heard, two_way=False)
        handler = live_view(monkeypatch, camera)

        async def send(data):
            frames.append(data)
            if len(frames) == 2:
                handler.control("T 48 1")
            if len(frames) > 4:
                handler.failed.set()

        handler.send = send
        try:
            async with asyncio.timeout(20):
                await handler.stream(48, "camera.x")
        finally:
            await close()
        assert directions == ["recvonly"] and not heard
        assert not [line for line in lines(handler) if line.startswith(b"TALK")]
        handler._speaker.assert_not_awaited()

    asyncio.run(run())


def test_a_camera_that_rejects_the_microphone_is_shown_without_it(monkeypatch):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        directions, heard, frames = [], [], []
        camera, close = loopback(panel_rtc, directions, heard, refuse=1)
        handler = live_view(monkeypatch, camera)
        waited = []
        sleep = asyncio.sleep

        async def wait(seconds):
            if seconds in cam.LISTEN_RETRY_SECONDS:
                waited.append(len(directions))
            await sleep(seconds)

        monkeypatch.setattr(cam.asyncio, "sleep", wait)

        async def send(data):
            frames.append(data)
            if len(frames) == 2:
                handler.control("T 48 1")
            if len(frames) > 4:
                handler.failed.set()

        handler.send = send
        try:
            async with asyncio.timeout(20):
                await handler.stream(48, "camera.x")
        finally:
            await close()
        # One offer without the microphone, and only after a wait.
        assert directions == [TWO_WAY, "recvonly"] and waited == [1]
        assert len(frames) > 4 and not heard
        assert not [line for line in lines(handler) if line.startswith(b"TALK")]
        handler._speaker.assert_not_awaited()
        assert handler.talk is None

    asyncio.run(run())


def test_a_camera_that_stays_busy_ends_the_view_after_its_tries(monkeypatch):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        offers = []

        async def answer(sdp, session, send):
            offers.append("+".join(audio_sections(sdp)) == TWO_WAY)
            send(panel_rtc.WebRTCError("failed", "private details"))

        camera = NS(
            async_handle_async_webrtc_offer=answer,
            close_webrtc_session=Mock(),
            camera_capabilities=NS(two_way_audio=True),
        )
        handler = live_view(monkeypatch, camera, waits=(0.01, 0.01, 0.01))
        handler.send = AsyncMock()
        with pytest.raises(ConnectionError):
            async with asyncio.timeout(20):
                await handler.stream(48, "camera.x")
        assert offers == [True, False, False, False]
        handler.send.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("speaking", [True, False])
def test_a_connection_lost_while_speaking_returns_as_a_listening_view(
    monkeypatch, speaking
):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        directions, heard, frames = [], [], []
        camera, close = loopback(panel_rtc, directions, heard)
        handler = live_view(monkeypatch, camera)
        state = NS(lost=None)

        async def send(data):
            frames.append(data)
            if len(frames) == 2 and speaking:
                handler.control("T 48 1")
            ready = heard if speaking else len(frames) >= 4
            if state.lost is None and ready:
                state.lost = len(frames)
                # The camera ends the session, as when its view is stopped.
                asyncio.get_running_loop().call_soon(
                    camera.push, {"type": "closed", "reason": "doorbell_media_closed"}
                )
            if len(directions) == 2 and len(frames) > state.lost + 3:
                handler.failed.set()

        offer = camera.async_handle_async_webrtc_offer

        async def answer(sdp, session, send):
            camera.push = send
            await offer(sdp, session, send)

        camera.async_handle_async_webrtc_offer = answer
        handler.send = send
        try:
            async with asyncio.timeout(30):
                if speaking:
                    await handler.stream(48, "camera.x")
                else:
                    # A view that only showed its picture ends as it always did.
                    with pytest.raises(cam.CameraClosed):
                        await handler.stream(48, "camera.x")
        finally:
            await close()
        if speaking:
            assert directions == [TWO_WAY, "recvonly"]
            assert len(frames) > state.lost + 3
            told = [line for line in lines(handler) if line.startswith(b"TALK")]
            assert told[:2] == [b"TALK 48 1\n", b"TALK 48 2\n"]
            assert told[-1] == b"TALK 48 0\n" and told.count(b"TALK 48 0\n") == 1
        else:
            assert directions == [TWO_WAY]

    asyncio.run(run())


def test_a_view_taken_over_while_speaking_is_not_opened_again(monkeypatch):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        directions, heard, frames = [], [], []
        camera, close = loopback(panel_rtc, directions, heard)
        handler = live_view(monkeypatch, camera)
        offer = camera.async_handle_async_webrtc_offer
        state = NS(lost=False)

        async def answer(sdp, session, send):
            camera.push = send
            await offer(sdp, session, send)

        async def send(data):
            frames.append(data)
            if len(frames) == 2:
                handler.control("T 48 1")
            if heard and not state.lost:
                state.lost = True
                camera.push({"type": "closed", "reason": "view_taken_over"})

        camera.async_handle_async_webrtc_offer = answer
        handler.send = send
        try:
            async with asyncio.timeout(30):
                with pytest.raises(cam.CameraClosed) as error:
                    await handler.stream(48, "camera.x")
        finally:
            await close()
        assert error.value.reason == "view_taken_over"
        assert directions == [TWO_WAY]

    asyncio.run(run())


def test_a_listening_view_that_ran_is_not_opened_a_third_time(monkeypatch):
    from custom_components.bticino_c3x2 import panel_rtc

    async def run():
        directions, heard, frames = [], [], []
        camera, close = loopback(panel_rtc, directions, heard, refuse=1)
        handler = live_view(monkeypatch, camera)
        offer = camera.async_handle_async_webrtc_offer

        async def answer(sdp, session, send):
            camera.push = send
            await offer(sdp, session, send)

        async def send(data):
            frames.append(data)
            if len(frames) == 3:
                camera.push({"type": "closed", "reason": "doorbell_media_closed"})

        camera.async_handle_async_webrtc_offer = answer
        handler.send = send
        try:
            async with asyncio.timeout(30):
                with pytest.raises(cam.CameraClosed):
                    await handler.stream(48, "camera.x")
        finally:
            await close()
        assert directions == [TWO_WAY, "recvonly"]

    asyncio.run(run())


def shared_view(*, kind="view", opens=None, talks=True):
    """Another station's camera with one running session."""
    from custom_components.bticino_c3x2.camera import EntranceStream

    async def watch(unit):
        while True:
            yield b"picture"
            await asyncio.sleep(0.002)

    stream = NS(
        watch=watch,
        kind=kind,
        peer=NS(),
        open_sound=AsyncMock(side_effect=opens),
        voice=Mock(),
        release_voice=Mock(),
    )
    entity = EntranceStream()
    entity.entry = NS(unique_id="second")
    entity._active = lambda: True
    entity._takes_speech = lambda: talks
    entity.coordinator = NS(data=NS(identity="second"), door_stream=stream)
    panel = NS(unique_id="first", runtime_data=NS(data=NS(identity="first")))
    return entity, panel, stream


def listener():
    talk = NS(source=None)
    talk.offer = Mock(side_effect=lambda source: setattr(talk, "source", source))
    talk.withdraw = Mock(side_effect=lambda: setattr(talk, "source", None))
    return talk


def test_another_stations_view_is_spoken_to_like_from_a_browser():
    async def run():
        entity, panel, stream = shared_view()
        talk = listener()
        pictures = entity.panel_pictures(panel, None, talk)
        assert await anext(pictures) == b"picture"
        source = talk.source
        assert source is not None
        # Offered is not open: the view was not asked for its sound.
        stream.open_sound.assert_not_awaited()
        push = await source.start()
        stream.open_sound.assert_awaited_once_with()
        frame = object()
        assert push(frame) is True
        stream.voice.assert_called_once_with(source, frame)
        source.stop()
        stream.release_voice.assert_called_once_with(source, stream.peer)
        await pictures.aclose()
        talk.withdraw.assert_called_once_with()

    asyncio.run(run())


@pytest.mark.parametrize("case", ["call", "no_capability", "no_listener"])
def test_a_call_or_a_camera_without_speech_offers_no_microphone(case):
    async def run():
        entity, panel, _stream = shared_view(
            kind="call" if case == "call" else "view", talks=case != "no_capability"
        )
        talk = None if case == "no_listener" else listener()
        pictures = entity.panel_pictures(panel, None, talk)
        assert await anext(pictures) == b"picture"
        assert await anext(pictures) == b"picture"
        if talk is not None:
            talk.offer.assert_not_called()
        await pictures.aclose()
        if talk is not None:
            talk.withdraw.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("change", ["takeover", "identity", "kind", "stream"])
def test_shared_speech_ends_with_its_session(change):
    async def run():
        entity, panel, stream = shared_view()
        talk = listener()
        pictures = entity.panel_pictures(panel, None, talk)
        await anext(pictures)
        source = talk.source
        push = await source.start()
        assert push(object()) is True
        if change == "takeover":
            stream.peer = NS()
        elif change == "identity":
            entity.coordinator.data.identity = "other"
        elif change == "kind":
            stream.kind = "call"
        else:
            entity.coordinator.door_stream = NS()
        assert push(object()) is False
        assert stream.voice.call_count == 1
        assert await source.start() is None
        await pictures.aclose()

    asyncio.run(run())


def test_a_view_that_cannot_be_opened_is_not_spoken_to():
    async def run():
        entity, panel, stream = shared_view(opens=StationError("no_call"))
        talk = listener()
        pictures = entity.panel_pictures(panel, None, talk)
        await anext(pictures)
        assert await talk.source.start() is None
        stream.voice.assert_not_called()
        await pictures.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("own", ["same", "unknown"])
def test_a_stations_own_camera_offers_no_microphone(own):
    async def run():
        entity, panel, _stream = shared_view()
        if own == "same":
            panel.unique_id = panel.runtime_data.data.identity = "second"
        else:
            panel.unique_id = None
        talk = listener()
        assert [p async for p in entity.panel_pictures(panel, None, talk)] == []
        talk.offer.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("supports", "hass", "enabled", "expected"),
    [
        (True, object(), True, True),
        (True, object(), False, False),
        (True, None, True, False),
        (False, object(), True, False),
    ],
)
def test_the_entrance_camera_follows_home_assistants_answer(
    monkeypatch, supports, hass, enabled, expected
):
    from custom_components.bticino_c3x2 import camera

    entity = camera.EntranceStream()
    entity.hass = hass
    entity._supports_talk = supports
    monkeypatch.setattr(
        camera.EntranceStream,
        "camera_capabilities",
        property(lambda self: NS(two_way_audio=enabled)),
        raising=False,
    )
    assert entity._takes_speech() is expected


def test_the_view_hands_its_microphone_to_the_other_stations_camera(monkeypatch):
    async def run():
        handler = cam.CameraView(Mock(), NS(options={}), NS(write=Mock()))
        handler.task = asyncio.current_task()
        handler.platform = Mock(return_value=cam.DOMAIN)
        seen = {}

        async def station_video(index, key, sound):
            seen["talk"] = handler.talk
            seen["sound"] = sound

        handler.station_video = station_video
        await handler.stream(48, "camera.x")
        assert isinstance(seen["talk"], panel_talk.LiveTalk)
        assert seen["talk"].index == 48 and handler.talk is None

    asyncio.run(run())
