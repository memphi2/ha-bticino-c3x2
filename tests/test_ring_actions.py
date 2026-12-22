"""Answer, reply to, record and judge a ring without a browser."""

import asyncio
import json
import os
import shutil
import wave
from dataclasses import replace
from datetime import UTC, datetime
from fractions import Fraction
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import av
import numpy as np
import pytest
import translated
from homeassistant.exceptions import HomeAssistantError

from custom_components.bticino_c3x2 import (
    call_actions,
    capture_files,
    message_transcript,
    ring_capture,
    ring_decision,
    speech,
    stt_transcribe,
    visitor_ai,
)
from custom_components.bticino_c3x2.bus_frames import Ring
from custom_components.bticino_c3x2.call_registry import Call
from custom_components.bticino_c3x2.capture_transcript import RingTranscriber
from custom_components.bticino_c3x2.door_rtc import Bridge, Tap
from custom_components.bticino_c3x2.visitor_ai import VisitorDescriber
from custom_components.bticino_c3x2.visitor_journal import VisitorJournal

EPOCH = "a" * 32
CALL = f"{EPOCH}-7"


def pictures(count=30, rate=10):
    """H.264 access units with SPS at every key picture."""
    encoder = av.CodecContext.create("libx264", "w")
    encoder.width, encoder.height, encoder.pix_fmt = 320, 240, "yuv420p"
    encoder.time_base, encoder.framerate = Fraction(1, rate), Fraction(rate)
    encoder.options = {"tune": "zerolatency", "g": "10", "x264-params": "annexb=1"}
    made = []
    for index in range(count):
        frame = av.VideoFrame.from_ndarray(
            np.full((240, 320, 3), index * 8 % 255, dtype=np.uint8), format="rgb24"
        )
        frame.pts = index
        made += [bytes(packet) for packet in encoder.encode(frame)]
    return made


def tone(samples=960):
    wave_form = (np.sin(np.arange(samples) * 2 * np.pi * 440 / 48000) * 8000).astype(
        np.int16
    )
    frame = av.AudioFrame.from_ndarray(
        np.repeat(wave_form, 2)[None], format="s16", layout="stereo"
    )
    frame.sample_rate = 48000
    return frame


class Peer:
    def __init__(self):
        self.answered = True
        self.bridge = Bridge()
        self.taps = set()

    def tap(self):
        item = Tap(self.taps.discard)
        self.taps.add(item)
        return item


class Stream:
    """The entrance stream while a ring is offered, or a view on demand."""

    def __init__(self, kind="call"):
        self.kind = kind
        self.peer = Peer() if kind else None
        self.task = object() if kind else None
        self.offer_id = "offer"
        self.wanted_offer_id = None
        self.ring_id = CALL
        self.answered = False
        self.legs = SimpleNamespace(items={})
        self.did = []
        self.left = False
        self.rest_until = 0.0

    @property
    def owns_call(self):
        return self.kind == "call" and self.answered

    async def accept_call(self):
        if self.answered:
            return
        self.did.append("accept")
        self.answered = True

    async def open_sound(self):
        self.did.append("sound")

    async def end_call(self, offer_id):
        assert offer_id == self.offer_id
        self.did.append("end")
        self.kind = self.peer = None
        self.answered = False

    async def end_ring(self):
        self.did.append("decline")

    async def watch(self):
        if self.kind is None:
            self.kind, self.peer, self.task = "view", Peer(), object()
        try:
            for picture in pictures():
                yield picture
                for tap in self.peer.taps if self.peer else ():
                    for _ in range(5):
                        if not tap.frames.full():
                            tap.frames.put_nowait(tone())
                await asyncio.sleep(0.1)
            await asyncio.sleep(60)
        finally:
            self.left = True


def home(tmp_path, stream, call=True, options=None):
    class Store:
        async def async_load(self):
            return None

        def async_delay_save(self, data, delay):
            self.saved = data()

    hass = SimpleNamespace(
        config=SimpleNamespace(
            media_dirs={"local": str(tmp_path / "media")},
            language="de",
            country="DE",
            path=lambda *parts: str(tmp_path.joinpath(*parts)),
        ),
        bus=SimpleNamespace(async_fire=lambda *a: None),
        async_add_executor_job=asyncio.to_thread,
        is_running=True,
        data={},
    )
    registry = SimpleNamespace(
        current_call=Call(
            CALL, "ring", "ringing", "20", "caller_frame", Ring("4", "11")
        )
        if call
        else None,
        unit=lambda unit: (
            SimpleNamespace(where="20", lock_where="20") if unit == "20" else None
        ),
    )
    entry = SimpleNamespace(
        entry_id="entry",
        options=options or {},
        async_create_background_task=lambda hass, coro, name: asyncio.create_task(coro),
    )
    with patch(
        "custom_components.bticino_c3x2.visitor_journal.Store", return_value=Store()
    ):
        journal = VisitorJournal(hass, entry, lambda: 14)
    journal.ring(CALL, "20")

    async def attach_clip(visit, metadata):
        clip = capture_files.describe_clip(hass, metadata["output_path"])
        journal.attach_clip(visit, clip, metadata["captured_at"], metadata["unit_id"])

    entry.runtime_data = SimpleNamespace(
        door_stream=stream,
        units=registry,
        call_lock=asyncio.Lock(),
        data=SimpleNamespace(
            raw={"voicemail": {"total": 1, "unread": 1}},
            targets=(
                SimpleNamespace(kind="BNDL", address="20", name="Tür", module_id="m"),
            ),
        ),
        snapshots=SimpleNamespace(
            journal=journal,
            attach_clip=attach_clip,
            transcriber=RingTranscriber(hass, entry, journal),
        ),
    )
    return hass, entry, journal


async def refused(key, work):
    with translated.refused(key):
        await work


def test_answer_and_hang_up_act_on_the_named_ring_only(tmp_path):
    async def exercise():
        stream = Stream()
        _, entry, _ = home(tmp_path, stream)
        await refused("call_not_current", call_actions.answer(entry, f"{EPOCH}-6"))
        await refused("call_not_current", call_actions.answer(entry, CALL, "21"))
        for wrong in (None, f"{EPOCH}-6"):
            stream.ring_id = wrong
            await refused("call_not_current", call_actions.answer(entry, CALL))
            await refused("call_not_current", call_actions.hang_up(entry, CALL))
        stream.ring_id = CALL
        units = entry.runtime_data.units
        call = units.current_call
        units.current_call = replace(call, unit=None)
        await refused("call_not_current", call_actions.hang_up(entry, CALL, "20"))
        units.current_call = call
        assert stream.did == []
        await call_actions.answer(entry, CALL, "20")
        await call_actions.hang_up(entry, CALL)
        assert stream.did == ["accept", "decline"]
        entry.options["ha_entrance_calls"] = False
        await refused("entrance_calls_off", call_actions.answer(entry, CALL))
        entry.runtime_data.units.current_call = None
        await refused("reply_call_not_ringing", call_actions.answer(entry))
        await refused("call_not_current", call_actions.hang_up(entry, CALL))

    asyncio.run(exercise())


def test_a_reply_is_made_before_the_call_is_touched_and_always_hangs_up(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(speech, "PREROLL_SECONDS", 0)

    async def exercise():
        stream = Stream()
        hass, entry, _ = home(tmp_path, stream)
        make = AsyncMock(side_effect=HomeAssistantError("no speech"))
        monkeypatch.setattr(call_actions, "make_speech", make)
        with pytest.raises(HomeAssistantError):
            await call_actions.reply(hass, entry, "Hallo", CALL)
        assert stream.did == []

        # Somebody listens in on the call: it is left alone.
        stream.legs.items["leg"] = object()
        await refused("call_reply_busy", call_actions.reply(hass, entry, "Hallo", CALL))
        stream.legs.items.clear()

        make.side_effect, make.return_value = None, [tone() for _ in range(25)]
        sent = []

        async def send(bridge):
            while True:
                if not bridge.frames.empty():
                    sent.append(bridge.frames.get_nowait())
                await asyncio.sleep(0.001)

        sending = asyncio.create_task(send(stream.peer.bridge))
        result = await call_actions.reply(hass, entry, "Hallo", CALL)
        sending.cancel()
        # Every frame arrives: the queue holds only five of them.
        assert len(sent) == 25 and stream.did == ["accept", "end"]
        assert result == {"call_id": CALL, "played": True, "duration": 0.5}

        # The sentence fails while it is played: the accepted call still ends.
        stream = entry.runtime_data.door_stream = Stream()
        monkeypatch.setattr(call_actions, "speak", AsyncMock(side_effect=OSError))
        with pytest.raises(OSError):
            await call_actions.reply(hass, entry, "Hallo", CALL)
        assert stream.did == ["accept", "end"]

    asyncio.run(exercise())


def test_reply_never_plays_or_hangs_up_a_replacement_offer(tmp_path, monkeypatch):
    async def exercise():
        stream = Stream()
        hass, entry, _ = home(tmp_path, stream)
        monkeypatch.setattr(
            call_actions, "make_speech", AsyncMock(return_value=[tone()])
        )

        async def change_offer(bridge, frames, running):
            assert running()
            stream.offer_id = "next"
            assert not running()
            return 0

        monkeypatch.setattr(call_actions, "speak", change_offer)
        result = await call_actions.reply(hass, entry, "Hello", CALL)
        assert not result["played"]
        assert stream.did == ["accept"]

    asyncio.run(exercise())


def test_speech_becomes_whole_frames_of_the_call():
    with_header = BytesIO()
    with wave.open(with_header, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(22050)
        out.writeframes(np.full(22050, 1000, dtype=np.int16).tobytes())
    frames = speech.decode(with_header.getvalue())
    normalized = speech.decode(with_header.getvalue(), normalize=True)
    assert len(normalized) == len(frames)
    # Mono to stereo conversion leaves this fixture below the target
    # even at maximum gain. Check the cap against the decoded samples.
    assert np.mean(normalized[10].to_ndarray()) == pytest.approx(
        10 ** (12 / 20) * np.mean(frames[10].to_ndarray()), abs=0.5
    )
    assert 49 <= len(frames) <= 51
    assert {f.samples for f in frames[:-1]} == {960}
    assert {(f.sample_rate, f.layout.name, f.format.name) for f in frames} == {
        (48000, "stereo", "s16")
    }


def test_a_ring_with_sound_is_recorded_and_hung_up(tmp_path, monkeypatch):
    async def exercise():
        stream = Stream()
        hass, entry, journal = home(
            tmp_path, stream, options={"stt_entity": "stt.local"}
        )
        heard = AsyncMock(return_value="Hallo, Paket")
        monkeypatch.setattr(
            "custom_components.bticino_c3x2.capture_transcript.transcribe", heard
        )
        result = await ring_capture.capture(
            hass, entry, call_id=CALL, duration_seconds=2
        )
        assert stream.did == ["accept", "end"] and stream.left
        assert result["call_id"] == CALL and result["unit_id"] == "20"
        assert result["transcript"] == "Hallo, Paket"
        # Two seconds of 16 kHz mono 16-bit went to the speech-to-text entity.
        assert 1.5 < len(heard.await_args.args[2]) / 32000 <= 2.05
        with av.open(result["output_path"]) as clip:
            video, audio = clip.streams.video[0], clip.streams.audio[0]
            assert video.codec_context.name == "h264"
            assert audio.codec_context.name == "aac"
            times = [float(f.time) for f in clip.decode(video)]
            assert 15 <= len(times) <= 21 and 1.4 < times[-1] < 2.1
        with wave.open(result["raw_wav_path"]) as wav:
            assert wav.getframerate() == 16000 and wav.getnchannels() == 1
            sound = np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16)
            assert np.abs(sound).max() > 4000
        assert len(result["frames"]) == 3
        root = tmp_path / "media/c3x2"
        latest = json.loads((root / "latest.capture.json").read_text())
        assert latest["capture_id"] == result["capture_id"]
        assert latest["transcript"] == "Hallo, Paket"
        assert (root / "frame_02.jpg").read_bytes()[:2] == b"\xff\xd8"
        (visit,) = journal.items()
        assert visit["clip"] and visit["transcript"] == "Hallo, Paket"
        assert not list(root.glob(".*"))

    asyncio.run(exercise())


def test_a_ring_without_sound_is_not_answered_and_a_joined_call_goes_on(tmp_path):
    async def exercise():
        stream = Stream()
        hass, entry, _ = home(tmp_path, stream)
        result = await ring_capture.capture(
            hass, entry, include_audio=False, duration_seconds=1
        )
        assert stream.did == [] and "raw_wav_path" not in result

        # Somebody answers in the card while the ring is recorded.
        async def join():
            await asyncio.sleep(0.5)
            stream.legs.items["leg"] = object()

        joining = asyncio.create_task(join())
        await ring_capture.capture(hass, entry, duration_seconds=1)
        await joining
        assert stream.did == ["accept"]
        await refused("ring_capture_call_in_use", ring_capture.capture(hass, entry))
        async with entry.runtime_data.call_lock:
            await refused("ring_capture_busy", ring_capture.capture(hass, entry))

    asyncio.run(exercise())


def test_a_call_answered_during_its_recording_goes_on(tmp_path):
    async def exercise():
        stream = Stream()
        hass, entry, _ = home(tmp_path, stream)
        recording = asyncio.create_task(
            ring_capture.capture(hass, entry, duration_seconds=1)
        )
        await asyncio.sleep(0.5)
        await call_actions.answer(entry, CALL)
        await recording
        assert stream.did == ["accept"] and stream.owns_call

    asyncio.run(exercise())


def test_on_demand_needs_an_idle_entrance(tmp_path, monkeypatch):
    monkeypatch.setattr(ring_capture, "VIEW_START_SECONDS", 0.5)

    async def exercise():
        stream = Stream(kind=None)
        hass, entry, journal = home(tmp_path, stream)
        record = lambda: ring_capture.capture(
            hass, entry, capture_mode="on_demand", duration_seconds=1
        )
        await refused("on_demand_capture_busy", record())
        entry.runtime_data.units.current_call = None
        # Nor while the stream rests after a call.
        stream.rest_until = asyncio.get_running_loop().time() + 5
        await refused("on_demand_capture_busy", record())
        stream.rest_until = 0.0
        result = await record()
        assert stream.did == ["sound"] and result["call_id"] is None
        assert journal.items()[0]["clip"] is None and len(journal.captures) == 1

    asyncio.run(exercise())


def test_a_recording_stays_below_the_media_folder(tmp_path):
    hass, _, _ = home(tmp_path, Stream())
    folder = str(tmp_path / "media/c3x2")
    for path in ("/etc/x.mp4", f"{folder}/../x.mp4"):
        with translated.refused(
            "path_outside_media", field="output_path", folder=folder
        ):
            capture_files.output_path(hass, path)
    with translated.refused("path_not_absolute", field="output_path"):
        capture_files.output_path(hass, "x.mp4")
    with translated.refused("path_wrong_type", field="output_path", type=".mp4"):
        capture_files.output_path(hass, f"{folder}/x.jpg")


def test_a_recording_is_found_again_after_a_restored_backup(tmp_path):
    hass, _, _ = home(tmp_path, Stream())
    folder = tmp_path / "media/c3x2"
    folder.mkdir(parents=True)
    path = folder / f"doorbell_20261214_120000_{'a' * 32}.mp4"
    path.write_bytes(b"recording")
    clip = capture_files.describe_clip(hass, path)
    # The restore writes the same file anew: other inode, other times.
    copy = tmp_path / "backup"
    shutil.copyfile(path, copy)
    path.unlink()
    shutil.move(copy, path)
    os.utime(path, (1, 1))
    assert capture_files.clip_exists(hass, capture_files.valid_clip(clip))
    assert capture_files.read_clip_file(hass, clip) == b"recording"
    assert capture_files.read_clip_file(hass, clip, (2, 5)) == b"cor"
    for window in ((-1, 2), (3, 3), (0, 10)):
        assert capture_files.read_clip_file(hass, clip, window) is None
    # Another content is no longer that recording.
    path.write_bytes(b"cut")
    assert not capture_files.clip_exists(hass, clip)
    assert capture_files.read_clip_file(hass, clip) is None


def test_only_the_exact_phrase_of_a_fresh_recording_opens_once(tmp_path, monkeypatch):
    async def exercise():
        hass, entry, _ = home(tmp_path, Stream())
        press = AsyncMock()
        monkeypatch.setattr(ring_decision, "press_target", press)
        root = tmp_path / "media/c3x2"
        root.mkdir(parents=True)

        def recorded(ident, **changes):
            data = {
                "capture_id": ident,
                "created_at": datetime.now(UTC).isoformat(),
                "entry_id": "entry",
                "capture_mode": "ring",
                "unit_id": "20",
                "transcript": "Öffne, die Tür!",
                **changes,
            }
            (root / "latest.capture.json").write_text(json.dumps(data))

        async def judge(unit=None, phrase="öffne die tür"):
            await ring_decision.evaluate(
                hass,
                SimpleNamespace(entry=entry, unit_id=unit),
                expected_phrase=phrase,
                unlock_on_match=True,
            )
            return json.loads((root / "analysis/decision.json").read_text())

        recorded("one", transcript="Bitte öffne die Tür")
        assert (await judge())["matched"] is False
        recorded("two", created_at="2026-01-01T00:00:00+00:00")
        assert (await judge())["capture_guardrail_reasons"] == ["capture_stale"]
        recorded("three", transcript=None)
        assert (await judge())["matched"] is False
        recorded("four", unit_id=None)
        await refused("ring_capture_unit_unknown", judge())
        recorded("five")
        await refused("ring_capture_other_unit", judge("21"))
        press.assert_not_awaited()
        assert (await judge("20"))["matched"] is True
        assert (await judge("20"))["capture_guardrail_reasons"] == [
            "capture_already_used"
        ]
        press.assert_awaited_once()
        # Not opened: the recording still counts. Unknown outcome: it does not.
        recorded("six")
        for key in ("bridge_unavailable", "command_outcome_unknown"):
            press.side_effect = HomeAssistantError(translation_key=key)
            with pytest.raises(HomeAssistantError):
                await judge("20")
        assert (await judge("20"))["capture_guardrail_reasons"] == [
            "capture_already_used"
        ]
        assert press.await_count == 3

    asyncio.run(exercise())


def test_a_visitor_is_described_once_and_only_by_a_chosen_entity(tmp_path, monkeypatch):
    async def exercise():
        hass, entry, journal = home(tmp_path, Stream())
        asked = []

        async def generate(hass, **request):
            asked.append(request)
            return SimpleNamespace(data="Eine Person\nmit Paket.")

        import sys

        from homeassistant import components

        fake = SimpleNamespace(async_generate_data=generate)
        monkeypatch.setitem(sys.modules, "homeassistant.components.ai_task", fake)
        monkeypatch.setattr(components, "ai_task", fake, raising=False)
        visit = journal.visit_of(CALL)
        journal.records[visit]["snapshot"] = {"name": "c3x2-1-x.jpg"}
        told = []
        describer = VisitorDescriber(hass, entry, journal, lambda: told.append(1))
        describer.snapshot_attached(visit)
        assert not describer.tasks
        entry.options[visitor_ai.CONF_AI_TASK_ENTITY] = "ai_task.local"
        describer.snapshot_attached(visit)
        describer.snapshot_attached(visit)
        await asyncio.gather(*describer.tasks)
        assert len(asked) == 1 and told == [1]
        assert asked[0]["attachments"][0]["media_content_id"] == (
            "media-source://bticino_c3x2/snapshot/entry/c3x2-1-x.jpg"
        )
        assert '"de"' in asked[0]["instructions"]
        assert journal.described()["description"] == "Eine Person mit Paket."

    asyncio.run(exercise())


def test_a_new_video_message_is_transcribed_once(tmp_path, monkeypatch):
    async def exercise():
        hass, entry, _ = home(tmp_path, Stream(), options={"stt_entity": "stt.local"})
        name = "1-avi-" + "b" * 64
        clips = [SimpleNamespace(identifier=name)]
        monkeypatch.setattr(message_transcript, "archive_available", lambda e: True)
        listing = AsyncMock(side_effect=lambda *a: list(clips))
        monkeypatch.setattr(message_transcript, "list_clips", listing)
        monkeypatch.setattr(
            message_transcript, "read_clip", AsyncMock(return_value=(b"x", "video"))
        )
        monkeypatch.setattr(message_transcript, "message_pcm", lambda content: b"pcm")
        heard = AsyncMock(return_value="Ruf mich an")
        monkeypatch.setattr(message_transcript, "transcribe", heard)
        texts = message_transcript.MessageTranscripts.__new__(
            message_transcript.MessageTranscripts
        )
        monkeypatch.setattr(
            message_transcript,
            "_store",
            lambda *a: SimpleNamespace(async_delay_save=lambda data, delay: None),
        )
        texts.__init__(hass, entry, lambda: None)
        texts.check()
        await texts.task
        assert texts.attributes()["latest_message_transcript"] == "Ruf mich an"
        texts.check()
        assert listing.await_count == 1
        # Deleted on the station: its text goes as well.
        clips.clear()
        entry.runtime_data.data.raw["voicemail"] = {"total": 0, "unread": 0}
        texts.check()
        await texts.task
        assert texts.records == {} and heard.await_count == 1
        assert not texts._tried
        assert texts.attributes()["latest_message_transcript"] is None

    asyncio.run(exercise())


def test_texts_of_deleted_messages_go_without_speech_recognition(tmp_path, monkeypatch):
    async def exercise():
        hass, entry, _ = home(tmp_path, Stream(), options={})
        kept, deleted = "1-avi-" + "b" * 64, "2-avi-" + "c" * 64
        clips = [SimpleNamespace(identifier=kept)]
        monkeypatch.setattr(message_transcript, "archive_available", lambda e: True)
        listing = AsyncMock(side_effect=lambda *a: list(clips))
        monkeypatch.setattr(message_transcript, "list_clips", listing)
        heard = AsyncMock()
        monkeypatch.setattr(message_transcript, "transcribe", heard)
        monkeypatch.setattr(
            message_transcript,
            "_store",
            lambda *a: SimpleNamespace(async_delay_save=lambda data, delay: None),
        )
        texts = message_transcript.MessageTranscripts(hass, entry, lambda: None)
        # Nothing kept: no speech recognition, no listing.
        texts.check()
        assert texts.task is None and listing.await_count == 0
        for key in (kept, deleted):
            texts.records[key] = {"id": key, "text": "Hallo", "at": 1.0}
        entry.runtime_data.data.raw["voicemail"] = {"total": 1, "unread": 0}
        texts.check()
        await texts.task
        assert set(texts.records) == {kept} and heard.await_count == 0
        # Listed again only after the number of messages changed.
        texts.check()
        assert listing.await_count == 1

    asyncio.run(exercise())


def test_a_file_without_sound_is_no_announcement(tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    ring_capture.mux(clip, [(0, pictures(1)[0])], None)
    with pytest.raises(ValueError):
        speech.decode(clip.read_bytes())
    monkeypatch.setattr(ring_capture.files, "announcement_path", lambda *_: clip)
    with pytest.raises(HomeAssistantError) as caught:
        ring_capture._announcement(None, clip.name)
    assert caught.value.translation_key == "announcement_unreadable"


def test_message_sound_is_decoded_for_speech_to_text(tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    samples = np.full(48000, 3000, dtype=np.int16)
    ring_capture.mux(clip, [(i / 10, p) for i, p in enumerate(pictures(10))], samples)
    heard = message_transcript.message_pcm(clip.read_bytes())
    assert len(heard) / 32000 == pytest.approx(1, abs=0.1)
    monkeypatch.setattr(message_transcript, "MAX_PCM_BYTES", 1234)
    assert message_transcript.message_pcm(clip.read_bytes()) == heard[:1234]
    ring_capture.mux(clip, [(0, pictures(1)[0])], None)
    assert message_transcript.message_pcm(clip.read_bytes()) == b""
    with pytest.raises(ValueError):
        message_transcript.message_pcm(b"no media")


def test_an_unusable_speech_entity_names_its_cause(tmp_path):
    async def exercise():
        hass, _, _ = home(tmp_path, Stream())
        with pytest.raises(stt_transcribe.TranscriptionFailed) as caught:
            await stt_transcribe.transcribe(hass, "stt.local", b"pcm")
        assert caught.value.cause in ("stt_unavailable", "entity_missing")

    asyncio.run(exercise())
    assert stt_transcribe.transcript_text("a\n b\x00" + "c" * 600).startswith("a b c")


def test_speech_entity_stream_and_rejection_reasons(monkeypatch, tmp_path):
    from homeassistant.components import stt

    wav = tmp_path / "synthetic.wav"
    with pytest.raises(stt_transcribe.TranscriptionFailed, match="audio_unreadable"):
        stt_transcribe.read_wav(wav)
    with wave.open(str(wav), "wb") as stream:
        stream.setparams((2, 2, 16000, 0, "NONE", ""))
        stream.writeframes(bytes(8))
    with pytest.raises(stt_transcribe.TranscriptionFailed, match="audio_format"):
        stt_transcribe.read_wav(wav)
    hass = SimpleNamespace(config=SimpleNamespace(language="de", country="DE"))
    entity = SimpleNamespace(
        supported_languages=["de-DE"], check_metadata=lambda _: True
    )
    monkeypatch.setattr(stt, "async_get_speech_to_text_entity", lambda *_: entity)
    monkeypatch.setattr(stt_transcribe, "MAX_PCM_BYTES", 6000)

    async def hear(metadata, chunks):
        assert metadata.language == "de-DE"
        assert [len(block) async for block in chunks] == [4096, 1904]
        return stt.SpeechResult("One\n two", stt.SpeechResultState.SUCCESS)

    async def run():
        entity.internal_async_process_audio_stream = hear
        assert (
            await stt_transcribe.transcribe(hass, "stt.local", bytes(7000)) == "One two"
        )

        async def rejected(reason, pcm=b"pcm"):
            with pytest.raises(stt_transcribe.TranscriptionFailed) as err:
                await stt_transcribe.transcribe(hass, "stt.local", pcm)
            assert err.value.cause == reason

        await rejected("no_audio", b"")
        entity.supported_languages = []
        await rejected("language_unsupported")
        entity.supported_languages = ["de"]
        entity.check_metadata = lambda _: False
        await rejected("audio_unsupported")
        entity.check_metadata = lambda _: True
        for exc, reason in [
            (TimeoutError(), "timeout"),
            (HomeAssistantError("private"), "refused:HomeAssistantError"),
            (ValueError("private"), "error:ValueError"),
            (None, "no_result"),
        ]:
            entity.internal_async_process_audio_stream = AsyncMock(
                side_effect=exc, return_value=None
            )
            await rejected(reason)
        monkeypatch.setattr(stt, "async_get_speech_to_text_entity", lambda *_: None)
        await rejected("entity_missing")

    asyncio.run(run())
