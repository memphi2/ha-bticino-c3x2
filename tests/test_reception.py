"""One explicitly selected local speech pipeline on a synthetic door call."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.core import Context
from test_ring_actions import CALL, Peer, Stream, home, tone
from translated import refused

from custom_components.bticino_c3x2 import reception

FIELDS = {
    "context": Context(),
    "call_id": CALL,
    "pipeline_id": "local",
    "greeting": "Hello",
    "phrase": "a parcel",
    "reply": "Leave it here",
    "fallback": "Please wait",
}


@pytest.mark.parametrize(
    "heard,match",
    [
        ("A parcel!", True),
        ("It's a parcel for you", True),
        ("a parcelshop", False),
        ("", False),
    ],
)
def test_visitor_response_is_bound_to_the_same_ring(
    tmp_path, monkeypatch, heard, match
):
    async def run():
        stream = Stream()
        stream.speaker = None
        hass, entry, _ = home(tmp_path, stream)
        pipeline = SimpleNamespace(tts_engine="tts.local", tts_language="en")
        monkeypatch.setattr(
            reception, "prepare", AsyncMock(return_value=(None, pipeline, None))
        )
        monkeypatch.setattr(
            reception,
            "make_speech",
            AsyncMock(side_effect=lambda h, e, text, **kw: text),
        )
        monkeypatch.setattr(reception, "listen", AsyncMock(return_value=heard))
        said = []

        async def speak(bridge, frames, running, **kwargs):
            assert running()
            said.append(frames)

        monkeypatch.setattr(reception, "speak", speak)
        target = SimpleNamespace(entry=entry, unit_id="20")
        result = await reception.receive(hass, target, **FIELDS)
        assert result == {"call_id": CALL, "matched": match, "played": True}
        assert said == ["Hello", FIELDS["reply" if match else "fallback"]]
        assert stream.did == ["accept", "end"]

    asyncio.run(run())


@pytest.mark.parametrize(
    "failure", ["wrong", "takeover", "unavailable", "replace", "cancel"]
)
def test_reception_does_not_take_another_call(tmp_path, monkeypatch, failure):
    async def run():
        stream = Stream()
        stream.speaker = None
        hass, entry, _ = home(tmp_path, stream)
        pipeline = SimpleNamespace(tts_engine="tts.local", tts_language="en")
        if failure != "unavailable":
            monkeypatch.setattr(
                reception, "prepare", AsyncMock(return_value=(None, pipeline, None))
            )
        else:
            hass.config.components = set()

        async def prepare(*args, **kwargs):
            if failure == "replace":
                stream.offer_id = "changed"
            return []

        monkeypatch.setattr(reception, "make_speech", prepare)
        monkeypatch.setattr(reception, "speak", AsyncMock())

        async def hear(*args):
            if failure == "cancel":
                raise asyncio.CancelledError
            stream.legs.items["browser"] = True
            return "a parcel"

        monkeypatch.setattr(reception, "listen", hear)
        target = SimpleNamespace(entry=entry, unit_id="20")
        if failure == "wrong":
            stream.ring_id = "different"
        work = reception.receive(hass, target, **FIELDS)
        if failure == "takeover":
            assert not (await work)["played"]
            assert stream.did == ["accept"]
        elif failure == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await work
            assert stream.did == ["accept", "end"]
        else:
            with refused(
                "reception_unavailable"
                if failure == "unavailable"
                else "call_not_current"
            ):
                await work
            assert stream.did == []
        assert not entry.runtime_data.call_lock.locked()

    asyncio.run(run())


def test_real_assist_pipeline_stops_after_speech_recognition(tmp_path, monkeypatch):
    assist = pytest.importorskip("homeassistant.components.assist_pipeline")
    from homeassistant import core
    from homeassistant.components import stt
    from homeassistant.components.assist_pipeline import const, runtime
    from homeassistant.components.tts import helper

    async def run():
        hass = core.HomeAssistant(str(tmp_path))
        hass.config.components.add("assist_pipeline")
        pipeline = assist.Pipeline(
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
        data = runtime.PipelineData(
            SimpleNamespace(data={"local": pipeline}, async_add_listener=Mock())
        )
        hass.data[runtime.KEY_ASSIST_PIPELINE] = data
        hass.data[const.DATA_CONFIG] = {}
        chunks = []

        async def process(metadata, stream):
            async for chunk in stream:
                chunks.append(chunk)
                if len(chunks) == 6:
                    break
            return stt.SpeechResult("a parcel", stt.SpeechResultState.SUCCESS)

        entity = SimpleNamespace(
            platform=SimpleNamespace(platform_name="wyoming"),
            available=True,
            check_metadata=lambda m: True,
            entity_id="stt.local",
            audio_processing=stt.SpeechAudioProcessing(False, False, False),
            async_get_audio_processing=lambda _: stt.SpeechAudioProcessing(
                False, False, False
            ),
            internal_async_process_audio_stream=process,
        )
        monkeypatch.setattr(stt, "async_get_speech_to_text_entity", lambda *_: entity)
        monkeypatch.setattr(helper, "get_engine_instance", lambda *_: entity)
        peer = Peer()
        try:
            prepared = await reception.prepare(hass, "local")
            work = asyncio.create_task(
                reception.listen(hass, Context(), prepared, peer, lambda: True, 3)
            )
            await asyncio.sleep(0)
            for _ in range(12):
                next(iter(peer.taps)).frames.put_nowait(tone())
            assert await work == "a parcel"
            assert len(chunks) == 6 and all(len(c) == 320 for c in chunks)
            assert not peer.taps
            events = [
                event.type
                for item in data.pipeline_debug["local"].values()
                for event in item.events
            ]
            assert assist.PipelineEventType.STT_END in events
            assert assist.PipelineEventType.INTENT_START not in events
            entity.platform.platform_name = "cloud"
            with refused("reception_unavailable"):
                await reception.prepare(hass, "local")
        finally:
            await hass.async_stop(force=True)

    asyncio.run(run())


def test_audio_disconnect_detaches_listener():
    from aiortc.mediastreams import MediaStreamError

    async def run():
        pipeline = SimpleNamespace(id="local")
        tap = SimpleNamespace(recv=AsyncMock(side_effect=MediaStreamError), stop=Mock())

        async def consume(hass, *, stt_stream, **kwargs):
            await anext(stt_stream)

        assist = SimpleNamespace(
            async_get_pipeline=lambda *_: pipeline,
            async_pipeline_from_audio_stream=consume,
            PipelineStage=SimpleNamespace(STT="stt"),
        )
        with refused("reception_unavailable"):
            await reception.listen(
                None,
                Context(),
                (assist, pipeline, None),
                SimpleNamespace(tap=lambda: tap),
                lambda: True,
                1,
            )
        tap.stop.assert_called_once()

    asyncio.run(run())


def test_speech_is_recognized_after_the_listening_time():
    async def run():
        pipeline = SimpleNamespace(id="local")
        peer = Peer()
        heard = []

        async def consume(hass, *, stt_stream, event_callback, **kwargs):
            async for chunk in stt_stream:
                heard.append(chunk)
            # A slow engine: longer than the listening time itself.
            await asyncio.sleep(0.2)
            event_callback(
                SimpleNamespace(type="end", data={"stt_output": {"text": "a parcel"}})
            )

        assist = SimpleNamespace(
            async_get_pipeline=lambda *_: pipeline,
            async_pipeline_from_audio_stream=consume,
            PipelineStage=SimpleNamespace(STT="stt"),
            PipelineEventType=SimpleNamespace(ERROR="error", STT_END="end"),
        )
        work = asyncio.create_task(
            reception.listen(
                None, Context(), (assist, pipeline, None), peer, lambda: True, 0.1
            )
        )
        await asyncio.sleep(0)
        for _ in range(3):
            next(iter(peer.taps)).frames.put_nowait(tone())
        assert await asyncio.wait_for(work, 2) == "a parcel"
        assert heard and not peer.taps

    asyncio.run(run())


@pytest.mark.parametrize("ended", [True, False])
def test_a_call_ended_while_listening_is_no_failure(ended):
    from aiortc.mediastreams import MediaStreamError

    async def run():
        pipeline = SimpleNamespace(id="local")
        live = [True]
        tap = SimpleNamespace(stop=Mock())

        async def recv():
            # The resident hangs up: the call ends, then the audio.
            live[0] = not ended
            raise MediaStreamError

        tap.recv = recv

        async def consume(hass, *, stt_stream, event_callback, **kwargs):
            async for _ in stt_stream:
                pass
            event_callback(
                SimpleNamespace(type="error", data={"code": "stt-stream-failed"})
            )

        assist = SimpleNamespace(
            async_get_pipeline=lambda *_: pipeline,
            async_pipeline_from_audio_stream=consume,
            PipelineStage=SimpleNamespace(STT="stt"),
            PipelineEventType=SimpleNamespace(ERROR="error", STT_END="end"),
        )
        work = reception.listen(
            None,
            Context(),
            (assist, pipeline, None),
            SimpleNamespace(tap=lambda: tap),
            lambda: live[0],
            1,
        )
        if ended:
            assert await work == ""
        else:
            with refused("reception_unavailable"):
                await work
        tap.stop.assert_called_once()

    asyncio.run(run())
