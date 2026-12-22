"""The voice assistant on the station, without a station."""

import asyncio
import json
import wave
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock

import homeassistant.components
import numpy as np
import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.bticino_c3x2 import assist
from custom_components.bticino_c3x2 import assist_satellite as platform
from custom_components.bticino_c3x2.media_player import PLAY
from custom_components.bticino_c3x2.panel_talk import CAPTURE
from custom_components.bticino_c3x2.smart_home import ASSIST


def tone(frequency=500, other=0):
    """20 ms of the microphone: whole waves of a tone on the first channel."""
    t = np.arange(960) / 48000
    samples = np.empty(1920, "<i2")
    samples[::2] = np.round(8000 * np.sin(2 * np.pi * frequency * t))
    samples[1::2] = other
    return samples.tobytes()


def spoken_file():
    buf = BytesIO()
    with wave.open(buf, "wb") as file:
        file.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        file.writeframes(b"\xff\x3f" * 960)
    return buf.getvalue()


class Microphone:
    def __init__(self, log):
        self.log = log
        self.exit_status = None
        self.parts = 0
        self.lost_after = None
        self.stdout = NS(readexactly=self.read)

    async def read(self, size):
        await asyncio.sleep(0.001)
        if self.lost_after is not None and self.parts >= self.lost_after:
            raise asyncio.IncompleteReadError(b"", size)
        self.parts += 1
        return tone()

    def terminate(self):
        self.exit_status = -15
        self.log.append("microphone closed")


class Speaker:
    def __init__(self, log):
        self.log = log
        self.exit_status = None
        self.sound = bytearray()
        self.stdin = NS(
            write=self.sound.extend, drain=AsyncMock(), write_eof=lambda: None
        )

    async def wait(self, check):
        self.exit_status = 0
        self.log.append("speaker closed")

    def terminate(self):
        self.exit_status = -15
        self.log.append("speaker closed")


class Satellite:
    """Home Assistant's side: each turn is one scripted run of the assistant."""

    def __init__(self):
        self.turns = []
        self.heard = []
        self.answered = 0
        self.over = 0
        self.voice = None
        self.lacks = None
        self.state = "idle"

    def lacking(self):
        return self.lacks

    async def listen(self, speech):
        await self.turns.pop(0)(self.voice, speech, self.heard)

    def spoken(self):
        self.answered += 1

    def ended(self):
        self.over += 1


def turn(text="light on", reply="Done", token="answer", more=False, error=None):
    async def run(voice, speech, heard):
        count = 0
        async for part in speech:
            heard.append(part)
            count += 1
            if count == 3:
                voice.event("stt-vad-end", {})
        if error:
            voice.event("error", {"code": error})
        else:
            voice.event("stt-end", {"stt_output": {"text": text}})
            if reply is not None:
                result = {
                    "response": {"speech": {"plain": {"speech": reply}}},
                    "continue_conversation": more,
                }
                voice.event("intent-end", {"intent_output": result})
                voice.event("tts-end", {"tts_output": {"token": token}})
        voice.event("run-end", None)

    return run


async def endless(voice, speech, heard):
    async for part in speech:
        heard.append(part)
    await asyncio.Event().wait()


@pytest.fixture
def station(monkeypatch):
    log = []
    lines = []
    ssh = MagicMock()
    ssh.run = AsyncMock(return_value=NS(stdout=b"station\n", exit_status=0))
    made = NS(microphones=[], speakers=[])

    @asynccontextmanager
    async def process(command, encoding):
        assert encoding is None
        if command == CAPTURE:
            log.append("microphone opened")
            made.microphones.append(Microphone(log))
            yield made.microphones[-1]
        else:
            assert command == PLAY
            log.append("speaker opened")
            made.speakers.append(Speaker(log))
            yield made.speakers[-1]

    ssh.create_process = Mock(side_effect=process)

    @asynccontextmanager
    async def acquire():
        yield ssh

    panel = NS(
        ssh=NS(acquire=acquire),
        voice=lambda data: lines.extend(data.decode().splitlines()),
        sound_in_use=lambda: False,
    )
    runtime = NS(
        last_update_success=True,
        door_stream=None,
        data=NS(firmware="1.2.1", identity="station"),
        feed=NS(
            ready=True,
            closed=False,
            listeners=set(),
            sessions=NS(kind=None, busy=False, listeners=set()),
        ),
        smart_home=panel,
        assist=None,
    )
    entry = NS(
        unique_id="station",
        runtime_data=runtime,
        data={"host_key": "key", "private_key": "secret"},
        options={ASSIST: True},
    )
    states = {}
    hass = NS(async_add_executor_job=asyncio.to_thread, states=states)
    monkeypatch.setattr(
        assist.er,
        "async_get",
        lambda hass: NS(
            async_get_entity_id=lambda domain, *_: (
                "media_player.speaker" if domain == "media_player" else None
            )
        ),
    )

    async def result():
        yield spoken_file()

    monkeypatch.setattr(
        homeassistant.components,
        "tts",
        NS(async_get_stream=lambda hass, token: NS(async_stream_result=result)),
        raising=False,
    )
    monkeypatch.setattr(assist, "ERROR_SECONDS", 0.05)
    satellite = Satellite()
    voice = satellite.voice = assist.Voice(hass, entry, satellite)
    return NS(
        voice=voice,
        satellite=satellite,
        entry=entry,
        hass=hass,
        ssh=ssh,
        log=log,
        lines=lines,
        made=made,
        runtime=runtime,
    )


async def finished(voice):
    while voice.active:
        await asyncio.sleep(0.005)


def announcement(message="Dinner", token="words", media=None, chime=None):
    return NS(
        message=message,
        tts_token=token,
        media_id=media,
        preannounce_media_id=chime,
    )


def test_speech_for_the_assistant():
    convert = assist.Speech()
    # The second channel is not speech and must not reach the assistant.
    sound = b"".join(convert(tone(other=30000)) for _ in range(50))
    samples = np.frombuffer(sound, "<i2")
    assert abs(len(samples) - 16000) <= 32
    spectrum = np.abs(np.fft.rfft(samples[-8000:]))
    assert np.argmax(spectrum) * 2 == 500
    assert 7000 < np.abs(samples[-8000:]).max() < 9000
    assert assist.peak(tone(other=30000)) == 8000
    assert assist.level(0) == 0
    assert 45 < assist.level(8000) < 55
    assert assist.level(32768) == 100


def test_tap_listens_answers_and_returns(station):
    voice, satellite = station.voice, station.satellite
    satellite.turns.append(turn())

    async def run():
        voice.tap(True)
        assert voice.active
        # A second tap on the button changes nothing while the run goes on.
        voice.tap(True)
        await finished(voice)

    asyncio.run(run())
    assert station.lines == [
        "ASSIST 1 0",
        "ASSIST 2 0",
        "SAID 0 light on",
        "ASSIST 3 0",
        "SAID 1 Done",
        "ASSIST 0 0",
    ]
    # Half duplex: the microphone is closed before the speaker opens.
    assert station.log == [
        "microphone opened",
        "microphone closed",
        "speaker opened",
        "speaker closed",
    ]
    assert len(satellite.heard) >= 3
    assert all(0 < len(part) <= 640 for part in satellite.heard)
    assert len(station.made.speakers[0].sound) == 3 * 960 * 4
    assert (satellite.answered, satellite.over) == (1, 1)
    assert voice.failure is None and voice.state == assist.IDLE


def test_volume_follows_the_speaker_entity(station):
    def loudest():
        station.satellite.turns.append(turn())

        async def run():
            station.voice.tap(True)
            await finished(station.voice)

        asyncio.run(run())
        return max(memoryview(bytes(station.made.speakers[-1].sound)).cast("h"))

    quiet = loudest()
    assert 1100 < quiet < 1200
    station.hass.states["media_player.speaker"] = NS(attributes={"volume_level": 0.8})
    assert 2 * quiet - 4 <= loudest() <= 2 * quiet + 4


def test_level_follows_the_microphone(station):
    station.satellite.turns.append(endless)

    async def run():
        station.voice.tap(True)
        while len(station.lines) < 2:
            await asyncio.sleep(0.005)
        await station.voice.stop()

    asyncio.run(run())
    assert station.lines[0] == "ASSIST 1 0"
    assert station.lines[1] == f"ASSIST 1 {assist.level(8000)}"
    assert station.lines[-1] == "ASSIST 0 0"


def test_cancel_before_first_step_releases_station(station):
    async def run():
        voice = station.voice
        voice.tap(True)
        voice.tap(False)
        await asyncio.wait_for(finished(voice), 1)
        assert not station.log
        await voice.announce(announcement())
        assert station.log == ["speaker opened", "speaker closed"]

    asyncio.run(run())


@pytest.mark.parametrize("method", ["announce", "converse"])
def test_opening_owns_sound_and_can_be_interrupted(station, method):
    voice = station.voice
    preparing = asyncio.Event()

    async def opening(request):
        preparing.set()
        await asyncio.Event().wait()

    async def run():
        voice._opening = opening
        task = asyncio.create_task(getattr(voice, method)(announcement()))
        await asyncio.wait_for(preparing.wait(), 1)
        assert voice.active
        voice.tap(True)
        await asyncio.sleep(0)
        voice.received("doorbell_pressed")
        await asyncio.wait_for(task, 1)
        assert not voice.active and not station.log
        assert station.satellite.over == 1

    asyncio.run(run())


def test_ring_while_ha_resolves_announcement(station, monkeypatch):
    async def run():
        entity = platform.StationAssist(station.entry)
        entity.voice = voice = station.voice

        async def resolve(*args, **kwargs):
            voice.tap(True)
            assert voice.active and not voice.listening
            voice.received("doorbell_pressed")
            return announcement()

        monkeypatch.setattr(entity, "_resolve_announcement_media_id", resolve)
        monkeypatch.setattr(entity, "async_write_ha_state", Mock())
        with pytest.raises(HomeAssistantError) as refused:
            await entity.async_internal_announce(message="Dinner")
        assert refused.value.translation_key == "assist_mic_device_busy"
        assert not voice.active and not station.log

    asyncio.run(run())


def test_second_tap_cancels(station):
    voice, satellite = station.voice, station.satellite
    satellite.turns.append(endless)

    async def run():
        voice.tap(True)
        while not satellite.heard:
            await asyncio.sleep(0.005)
        voice.tap(False)
        await finished(voice)

    asyncio.run(run())
    assert station.lines == ["ASSIST 1 0", "ASSIST 0 0"]
    assert station.log == ["microphone opened", "microphone closed"]
    assert (satellite.answered, satellite.over) == (0, 1)


@pytest.mark.parametrize(
    ("code", "shown"),
    [
        ("stt-no-text-recognized", assist.NOT_UNDERSTOOD),
        ("intent-failed", 3),
        ("stt-provider-missing", assist.NO_RECOGNITION),
        ("tts-not-supported", assist.NO_SPEECH),
    ],
)
def test_error_is_shown_and_clears(station, code, shown):
    voice = station.voice
    station.satellite.turns.append(turn(error=code))

    async def run():
        voice.tap(True)
        await finished(voice)
        assert station.lines == ["ASSIST 1 0", f"ASSIST 4 {shown}"]
        await asyncio.sleep(0.1)
        assert station.lines[-1] == "ASSIST 0 0"
        # A tap on the shown error puts it away at once.
        station.satellite.turns.append(turn(error=code))
        voice.tap(True)
        await finished(voice)
        voice.tap(False)
        assert station.lines[-2:] == [f"ASSIST 4 {shown}", "ASSIST 0 0"]
        await asyncio.sleep(0.1)
        assert station.lines[-1] == "ASSIST 0 0"

    asyncio.run(run())
    assert "speaker opened" not in station.log


@pytest.mark.parametrize("kind", ["doorbell_pressed", "intercom_call", "lost", "call"])
def test_ring_or_call_ends_the_run(station, kind):
    voice, satellite = station.voice, station.satellite
    satellite.turns.append(endless)

    async def run():
        voice.tap(True)
        while not satellite.heard:
            await asyncio.sleep(0.005)
        if kind == "lost":
            voice.lost()
        elif kind == "call":
            station.runtime.feed.sessions.kind = "call"
            voice.check()
        else:
            voice.received(kind, None)
        await finished(voice)

    asyncio.run(run())
    assert station.lines == ["ASSIST 1 0", "ASSIST 0 0"]
    assert station.log == ["microphone opened", "microphone closed"]
    assert voice.failure is None


def test_ring_during_the_answer_stops_the_speaker(station):
    voice = station.voice
    station.satellite.turns.append(turn())

    async def run():
        voice.tap(True)
        while "speaker opened" not in station.log:
            await asyncio.sleep(0.002)
        voice.received("floor_bell_pressed")
        await finished(voice)

    asyncio.run(run())
    assert station.log[-1] == "speaker closed"
    assert station.made.speakers[0].exit_status == -15
    assert station.lines[-1] == "ASSIST 0 0"


@pytest.mark.parametrize(
    ("reason", "key"),
    [
        (assist.NO_RECOGNITION, "assist_no_recognition"),
        (assist.NO_SPEECH, "assist_no_speech"),
        (assist.NO_ASSISTANT, "assist_not_found"),
    ],
)
def test_assistant_that_cannot_hear_or_speak_opens_nothing(
    station, caplog, reason, key
):
    voice, satellite = station.voice, station.satellite
    satellite.lacks = reason
    caplog.set_level("WARNING", logger=assist.__name__)

    async def run():
        voice.tap(True)
        await finished(voice)
        assert station.lines == [f"ASSIST 4 {reason}"]
        assert len(caplog.records) == 1
        for start in (voice.listen, lambda: voice.converse(announcement())):
            with pytest.raises(HomeAssistantError) as refused:
                await start() if start is not voice.listen else start()
            assert refused.value.translation_key == key
        assert not voice.active
        # An announcement needs no assistant.
        await voice.announce(announcement())

    asyncio.run(run())
    assert station.log == ["speaker opened", "speaker closed"]
    assert satellite.heard == []
    assert len(caplog.records) == 3
    assert all("station" in record.message for record in caplog.records)


def test_button_of_home_assistant_listens(station):
    voice, satellite = station.voice, station.satellite
    satellite.turns.append(endless)

    async def run():
        voice.listen()
        while station.lines != ["ASSIST 1 0"]:
            await asyncio.sleep(0.005)
        with pytest.raises(HomeAssistantError) as refused:
            voice.listen()
        assert refused.value.translation_key == "assist_busy"
        # The run is Home Assistant's: a closing panel leaves it.
        voice.closed()
        assert voice.active
        voice.interrupt()
        await finished(voice)
        station.runtime.feed.sessions.kind = "call"
        with pytest.raises(HomeAssistantError) as refused:
            voice.listen()
        assert refused.value.translation_key == "assist_mic_device_busy"

    asyncio.run(run())
    assert station.log == ["microphone opened", "microphone closed"]


def test_talk_button_entity(station):
    from custom_components.bticino_c3x2.button import AssistListen

    button = AssistListen(station.entry)
    assert button.unique_id == "station_assist_listen"
    assert button.translation_key == "assist_listen"

    async def run():
        with pytest.raises(HomeAssistantError) as refused:
            await button.async_press()
        assert refused.value.translation_key == "assist_satellite_not_loaded"
        station.runtime.assist = Mock()
        await button.async_press()
        station.runtime.assist.listen.assert_called_once_with()

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["call", "identity", "camera", "feed"])
def test_busy_station_opens_nothing(station, reason):
    voice = station.voice
    if reason == "call":
        station.runtime.feed.sessions.kind = "call"
    elif reason == "identity":
        station.ssh.run.return_value.stdout = b"another\n"
    elif reason == "camera":
        station.runtime.smart_home.sound_in_use = lambda: True
    else:
        station.runtime.feed.ready = False
    station.satellite.turns.append(turn())

    async def run():
        voice.tap(True)
        await finished(voice)
        if reason != "identity":
            with pytest.raises(HomeAssistantError):
                await voice.announce(announcement())
            with pytest.raises(HomeAssistantError):
                await voice.converse(announcement())

    asyncio.run(run())
    assert station.lines[0] == f"ASSIST 4 {assist.BUSY}"
    station.ssh.create_process.assert_not_called()
    assert station.satellite.heard == []


def test_lost_connection_while_listening(station):
    voice, satellite = station.voice, station.satellite

    async def cut(voice, speech, heard):
        station.made.microphones[0].lost_after = 2
        async for part in speech:
            heard.append(part)
        voice.event("error", {"code": "stt-stream-failed"})
        voice.event("run-end", None)

    satellite.turns.append(cut)

    async def run():
        voice.tap(True)
        await finished(voice)

    asyncio.run(run())
    assert len(satellite.heard) <= 2
    assert station.lines == ["ASSIST 1 0", f"ASSIST 4 {assist.FAILED}"]
    assert station.log == ["microphone opened", "microphone closed"]


def test_announcement_from_home_assistant(station):
    voice = station.voice

    async def run():
        await voice.announce(announcement())
        assert not voice.active

    asyncio.run(run())
    assert station.lines == ["ASSIST 3 0", "SAID 1 Dinner", "ASSIST 0 0"]
    assert station.log == ["speaker opened", "speaker closed"]
    assert len(station.made.speakers[0].sound) == 3 * 960 * 4
    assert station.satellite.over == 1


def test_announcement_with_chime_and_failed_speech(station, monkeypatch):
    voice = station.voice
    from homeassistant.components import assist_satellite

    async def run():
        await voice.announce(
            announcement(chime="http://ha.local" + assist_satellite.PREANNOUNCE_URL)
        )
        chimed = len(station.made.speakers[0].sound)
        assert chimed > 3 * 960 * 4
        homeassistant.components.tts.async_get_stream = lambda hass, token: None
        with pytest.raises(HomeAssistantError):
            await voice.announce(announcement())
        assert len(station.made.speakers) == 1

    asyncio.run(run())


def test_announcement_ends_a_conversation(station):
    voice, satellite = station.voice, station.satellite
    satellite.turns.append(endless)

    async def run():
        voice.tap(True)
        while not satellite.heard:
            await asyncio.sleep(0.005)
        await voice.announce(announcement())

    asyncio.run(run())
    assert station.log == [
        "microphone opened",
        "microphone closed",
        "speaker opened",
        "speaker closed",
    ]
    assert station.lines[-3:] == ["ASSIST 3 0", "SAID 1 Dinner", "ASSIST 0 0"]


def test_conversation_from_home_assistant(station):
    voice, satellite = station.voice, station.satellite
    satellite.turns.append(turn(text="yes", reply="Fine", more=True))
    satellite.turns.append(turn(text="no", reply=None))

    async def run():
        await voice.converse(announcement("Shall I?"))
        # The opening words were heard; the conversation goes on by itself.
        assert voice.active and station.log[:2] == ["speaker opened", "speaker closed"]
        assert "microphone closed" not in station.log
        await finished(voice)

    asyncio.run(run())
    assert station.lines == [
        "ASSIST 3 0",
        "SAID 1 Shall I?",
        "ASSIST 1 0",
        "ASSIST 2 0",
        "SAID 0 yes",
        "ASSIST 3 0",
        "SAID 1 Fine",
        "ASSIST 1 0",
        "ASSIST 2 0",
        "SAID 0 no",
        "ASSIST 0 0",
    ]
    assert station.log == [
        "speaker opened",
        "speaker closed",
        "microphone opened",
        "microphone closed",
        "speaker opened",
        "speaker closed",
        "microphone opened",
        "microphone closed",
    ]
    assert (satellite.answered, satellite.over) == (2, 1)


def test_closed_panel_ends_only_its_own_run(station):
    voice, satellite = station.voice, station.satellite

    async def run():
        satellite.turns.append(endless)
        voice.tap(True)
        while not satellite.heard:
            await asyncio.sleep(0.005)
        voice.closed()
        await finished(voice)
        assert station.log[-1] == "microphone closed"
        satellite.heard.clear()
        satellite.turns.append(endless)
        await voice.converse(announcement(token=None))
        while not satellite.heard:
            await asyncio.sleep(0.005)
        voice.closed()
        await asyncio.sleep(0.02)
        assert voice.active
        await voice.stop()

    asyncio.run(run())


def test_panel_opening_during_a_run(station):
    voice = station.voice
    assert voice.lines() == b""
    voice._tell(assist.THINKING, words=(0, "Wie spät ist es in Köln? " + "x" * 80))
    shown = voice.lines().decode().splitlines()
    assert shown[0] == "ASSIST 2 0"
    assert shown[1].startswith("SAID 0 Wie spät ist es in Köln? x")
    assert len(shown[1].encode()) == len("SAID 0 ") + assist.WORDS
    voice._tell(assist.SPEAKING, words=(1, "\n"))
    assert voice.lines() == b"ASSIST 3 0\n"


def test_without_a_panel(station):
    station.runtime.smart_home = None
    transport = NS(acquire=None)
    acquired = []

    @asynccontextmanager
    async def acquire():
        acquired.append(True)
        yield station.ssh

    transport.acquire = acquire
    station.voice._ssh = transport
    asyncio.run(station.voice.announce(announcement()))
    assert acquired and station.log == ["speaker opened", "speaker closed"]
    assert station.lines == []


@pytest.mark.parametrize("reason", [None, "default", "off", "firmware", "credentials"])
def test_entity_only_when_enabled_and_supported(station, reason):
    entry = station.entry
    if reason == "default":
        # An entry that never saw the switch has the assistant.
        entry.options = {}
    elif reason == "off":
        entry.options = {ASSIST: False}
    elif reason == "firmware":
        station.runtime.data.firmware = "1.0.0"
    elif reason == "credentials":
        entry.data = {"host_key": "key"}
    found = []
    asyncio.run(platform.async_setup_entry(station.hass, entry, found.extend))
    wanted = reason in (None, "default")
    assert assist.enabled(entry) is wanted
    assert len(found) == wanted


def test_entity_passes_requests_and_events(station, monkeypatch):
    from homeassistant.components.assist_pipeline import (
        PipelineEvent,
        PipelineEventType,
        PipelineStage,
    )
    from homeassistant.components.assist_satellite import AssistSatelliteEntityFeature

    found = []
    asyncio.run(platform.async_setup_entry(station.hass, station.entry, found.extend))
    (entity,) = found
    assert entity.unique_id == "station_assist"
    assert entity.supported_features == (
        AssistSatelliteEntityFeature.ANNOUNCE
        | AssistSatelliteEntityFeature.START_CONVERSATION
    )
    config = entity.async_get_configuration()
    assert config.available_wake_words == [] and config.max_active_wake_words == 0
    with pytest.raises(HomeAssistantError) as refused:
        asyncio.run(entity.async_set_configuration(config))
    assert refused.value.translation_key == "assist_wake_words_unsupported"
    entity.hass = station.hass
    assert entity.pipeline_entity_id is None
    assert entity.vad_sensitivity_entity_id is None
    # A disabled selector has no value: the preferred assistant, the default pause.
    monkeypatch.setattr(
        platform.er,
        "async_get",
        lambda hass: NS(async_get_entity_id=lambda *_: "select.assistant"),
    )
    station.hass.states["select.assistant"] = NS(state="unavailable")
    assert entity.pipeline_entity_id is None
    station.hass.states["select.assistant"] = NS(state="Kitchen")
    assert entity.pipeline_entity_id == "select.assistant"
    monkeypatch.setattr(
        platform.er, "async_get", lambda hass: NS(async_get_entity_id=lambda *_: None)
    )
    entity.voice = voice = Mock(announce=AsyncMock(), converse=AsyncMock())
    request = announcement()

    async def run():
        await entity.async_announce(request)
        await entity.async_start_conversation(request)
        accept = AsyncMock()
        monkeypatch.setattr(entity, "async_accept_pipeline_from_satellite", accept)
        await entity.listen("speech")
        accept.assert_awaited_once_with("speech", start_stage=PipelineStage.STT)
        # A question whose run ended without words gets no answer.
        entity.hass = None
        entity._ask_question_future = asyncio.get_running_loop().create_future()
        entity.ended()
        assert entity._ask_question_future.result() is None

    asyncio.run(run())
    voice.announce.assert_awaited_once_with(request)
    voice.converse.assert_awaited_once_with(request)
    entity.on_pipeline_event(
        PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "hello"}})
    )
    kind, data = voice.event.call_args.args
    assert kind == "stt-end" and data == {"stt_output": {"text": "hello"}}


def test_entity_registers_and_lets_go(station, monkeypatch):
    from homeassistant.helpers.update_coordinator import CoordinatorEntity

    found = []
    asyncio.run(platform.async_setup_entry(station.hass, station.entry, found.extend))
    (entity,) = found
    entity.hass = station.hass
    monkeypatch.setattr(CoordinatorEntity, "async_added_to_hass", AsyncMock())
    monkeypatch.setattr(CoordinatorEntity, "async_will_remove_from_hass", AsyncMock())
    feed = station.runtime.feed

    async def run():
        await entity.async_added_to_hass()
        voice = entity.voice
        assert station.runtime.assist is voice
        assert voice in feed.listeners and len(feed.sessions.listeners) == 1
        # A session of the station that begins ends the run.
        voice.check = Mock()
        for changed in feed.sessions.listeners:
            changed()
        voice.check.assert_called_once()
        await entity.async_will_remove_from_hass()
        assert station.runtime.assist is None
        assert not feed.listeners and not feed.sessions.listeners

    asyncio.run(run())


def test_switched_off_assistant_leaves_no_entities(station, monkeypatch):
    removed = []
    known = {
        ("assist_satellite", "station_assist"): "assist_satellite.station",
        ("button", "station_assist_listen"): "button.talk",
        ("select", "station-pipeline"): "select.assistant",
    }
    monkeypatch.setattr(
        assist.er,
        "async_get",
        lambda hass: NS(
            async_get_entity_id=lambda domain, _, unique: known.get((domain, unique)),
            async_remove=removed.append,
        ),
    )
    assist.forget(station.hass, station.entry)
    assert removed == ["assist_satellite.station", "button.talk", "select.assistant"]


def test_selectors_belong_to_the_station(station, monkeypatch):
    from homeassistant.components.assist_pipeline.runtime import KEY_ASSIST_PIPELINE

    from custom_components.bticino_c3x2 import select

    monkeypatch.setattr(select, "station_device", lambda entry: "the station")
    store = NS(async_items=lambda: [NS(name="Kitchen")])
    station.hass.data = {KEY_ASSIST_PIPELINE: NS(pipeline_store=store)}
    pipeline, pause = select._assist_selectors(station.hass, station.entry)
    assert pipeline.options == ["preferred", "Kitchen"]
    assert pipeline.unique_id == "station-pipeline"
    assert pause.unique_id == "station-vad_sensitivity"
    for choice in (pipeline, pause):
        assert choice.has_entity_name and choice.device_info == "the station"


@pytest.mark.parametrize(
    ("engines", "reason"),
    [
        ((None, "tts.local"), assist.NO_RECOGNITION),
        (("stt.local", None), assist.NO_SPEECH),
        ((None, None), assist.NO_RECOGNITION),
    ],
)
def test_preferred_assistant_without_speech_services(
    station, tmp_path, engines, reason
):
    pipelines = pytest.importorskip("homeassistant.components.assist_pipeline")
    from homeassistant import core
    from homeassistant.components.assist_pipeline import runtime

    async def run():
        hass = core.HomeAssistant(str(tmp_path))
        pipeline = pipelines.Pipeline(
            id="plain",
            name="Plain",
            language="en",
            conversation_engine="homeassistant",
            conversation_language="en",
            stt_engine=engines[0],
            stt_language="en" if engines[0] else None,
            tts_engine=engines[1],
            tts_language="en" if engines[1] else None,
            tts_voice=None,
            wake_word_entity=None,
            wake_word_id=None,
        )
        store = NS(
            data={"plain": pipeline},
            async_add_listener=Mock(),
            async_get_preferred_item=lambda: "plain",
        )
        hass.data[runtime.KEY_ASSIST_PIPELINE] = runtime.PipelineData(store)
        found = []
        await platform.async_setup_entry(hass, station.entry, found.extend)
        (entity,) = found
        entity.hass = hass
        entity.entity_id = "assist_satellite.station"
        entity.async_write_ha_state = lambda: None
        voice = entity.voice = assist.Voice(hass, station.entry, entity)
        try:
            assert entity.lacking() == reason
            voice.tap(True)
            await asyncio.wait_for(finished(voice), 5)
            store.data.clear()
            assert entity.lacking() == assist.NO_ASSISTANT
        finally:
            await hass.async_stop(force=True)
        assert station.lines == [f"ASSIST 4 {reason}"]
        station.ssh.create_process.assert_not_called()

    asyncio.run(run())


def test_question_through_home_assistants_own_assistant(station, tmp_path, monkeypatch):
    pipelines = pytest.importorskip("homeassistant.components.assist_pipeline")
    from homeassistant import core
    from homeassistant.components import stt
    from homeassistant.components.assist_pipeline import const, runtime
    from homeassistant.components.tts import helper

    async def run():
        hass = core.HomeAssistant(str(tmp_path))
        hass.config.components.add("assist_pipeline")
        pipeline = pipelines.Pipeline(
            id="local",
            name="Local",
            language="en",
            conversation_engine="homeassistant",
            conversation_language="en",
            stt_engine="stt.local",
            stt_language="en",
            tts_engine="tts.local",
            tts_language="en",
            tts_voice=None,
            wake_word_entity=None,
            wake_word_id=None,
        )
        store = NS(
            data={"local": pipeline},
            async_add_listener=Mock(),
            async_get_preferred_item=lambda: "local",
        )
        hass.data[runtime.KEY_ASSIST_PIPELINE] = runtime.PipelineData(store)
        hass.data[const.DATA_CONFIG] = {}
        chunks = []

        async def process(metadata, stream):
            assert (metadata.sample_rate, metadata.channel) == (16000, 1)
            async for chunk in stream:
                chunks.append(chunk)
                if len(chunks) == 6:
                    break
            return stt.SpeechResult("a parcel", stt.SpeechResultState.SUCCESS)

        engine = NS(
            platform=NS(platform_name="local"),
            available=True,
            check_metadata=lambda m: True,
            entity_id="stt.local",
            audio_processing=stt.SpeechAudioProcessing(False, False, False),
            async_get_audio_processing=lambda _: stt.SpeechAudioProcessing(
                False, False, False
            ),
            internal_async_process_audio_stream=process,
        )
        monkeypatch.setattr(stt, "async_get_speech_to_text_entity", lambda *_: engine)
        monkeypatch.setattr(helper, "get_engine_instance", lambda *_: engine)
        found = []
        await platform.async_setup_entry(hass, station.entry, found.extend)
        (entity,) = found
        entity.hass = hass
        entity.entity_id = "assist_satellite.station"
        entity.platform = NS(
            config_entry=NS(
                async_create_background_task=lambda hass, work, name: (
                    asyncio.ensure_future(work)
                )
            )
        )
        states = []
        entity.async_write_ha_state = lambda: states.append(entity.state)
        voice = entity.voice = assist.Voice(hass, station.entry, entity)
        try:
            started = asyncio.Event()

            async def previous(speech):
                started.set()
                await asyncio.Event().wait()

            async def resolve(*args, **kwargs):
                assert station.log == ["microphone opened", "microphone closed"]
                voice.tap(True)
                return announcement(token=None)

            monkeypatch.setattr(entity, "_resolve_announcement_media_id", resolve)
            with monkeypatch.context() as patch:
                patch.setattr(entity, "listen", previous)
                voice.tap(True)
                await asyncio.wait_for(started.wait(), 2)
            result = await asyncio.wait_for(
                entity.async_internal_ask_question(question="Parcel?"), 5
            )
            assert result.sentence == "a parcel"
            await asyncio.wait_for(finished(voice), 5)
        finally:
            await hass.async_stop(force=True)
        assert len(chunks) == 6
        assert station.log == ["microphone opened", "microphone closed"] * 2
        assert station.lines == [
            "ASSIST 1 0",
            "ASSIST 0 0",
            "ASSIST 1 0",
            "ASSIST 2 0",
            "SAID 0 a parcel",
            "ASSIST 0 0",
        ]
        assert "listening" in states and states[-1] == "idle"

    asyncio.run(run())


def test_diagnostics_name_the_assistant_only_by_fixed_words(station):
    voice, satellite, entry = station.voice, station.satellite, station.entry
    shown = []

    async def heard(voice, speech, heard):
        shown.append(assist.diagnostics(entry)["mic_open"])
        await turn(text="open the private door")(voice, speech, heard)

    async def run():
        # Switched on, but the entity is not there yet.
        assert assist.diagnostics(entry) == {
            "enabled": True,
            "supported": True,
            "satellite_loaded": False,
            "satellite_state": None,
            "mic_open": False,
            "assistant": None,
            "last_result": None,
        }
        station.runtime.assist = voice
        assert assist.diagnostics(entry) == {
            "enabled": True,
            "supported": True,
            "satellite_loaded": True,
            "satellite_state": "idle",
            "mic_open": False,
            "assistant": "ready",
            "last_result": None,
        }
        satellite.turns.append(heard)
        voice.tap(True)
        await finished(voice)
        report = assist.diagnostics(entry)
        assert shown == [True]
        assert (report["mic_open"], report["last_result"]) == (False, "ended")
        assert "private" not in json.dumps(report)
        # A chosen assistant that cannot hear is named, and so is the run it ends.
        satellite.lacks = assist.NO_RECOGNITION
        voice.tap(True)
        await finished(voice)
        report = assist.diagnostics(entry)
        assert report["assistant"] == report["last_result"] == "no_speech_recognition"
        await asyncio.sleep(0.1)

    asyncio.run(run())
    # Switched off, or a station whose sound paths are not known.
    entry.options = {ASSIST: False}
    station.runtime.assist = None
    off = assist.diagnostics(entry)
    assert (off["enabled"], off["supported"], off["satellite_loaded"]) == (
        False,
        True,
        False,
    )
    station.runtime.data.firmware = "1.0.0"
    assert assist.diagnostics(entry)["supported"] is False
    assert set(assist.RESULTS.values()) >= {"station_busy", "assistant_not_found"}


@pytest.mark.parametrize("options", [{}, {ASSIST: False}])
def test_talk_button_comes_and_goes_with_the_switch(station, monkeypatch, options):
    from custom_components.bticino_c3x2 import button

    class Decided(Exception):
        """The platform chose; what it sets up afterwards is not of interest."""

    entry = station.entry
    entry.options = options
    found = []

    def add(entities):
        found.extend(entities)
        raise Decided

    monkeypatch.setattr(button, "drop_smart_home_button", Mock())
    monkeypatch.setattr(button.assist, "forget", Mock(side_effect=Decided))
    with pytest.raises(Decided):
        asyncio.run(button.async_setup_entry(station.hass, entry, add))
    # An entry that never saw the switch has the button; switching off removes it.
    assert [type(e) for e in found] == ([] if options else [button.AssistListen])
    assert button.assist.forget.called is bool(options)
