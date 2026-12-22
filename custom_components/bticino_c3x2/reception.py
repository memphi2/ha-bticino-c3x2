"""One optional, local question and response on an identified entrance call."""

import asyncio
import re
from contextlib import aclosing
from importlib import import_module

from homeassistant.exceptions import HomeAssistantError

from . import call_actions
from .api import StationError
from .service_target import invalid
from .speech import make_speech, speak


def words(text):
    return tuple(re.findall(r"\w+", text.casefold()))


def matches(text, phrase):
    heard, expected = words(text), words(phrase)
    return bool(expected) and any(
        heard[i : i + len(expected)] == expected for i in range(len(heard))
    )


async def prepare(hass, pipeline_id):
    """Use only the selected Wyoming engines. Never pass input to an intent handler."""
    if "assist_pipeline" not in hass.config.components:
        raise invalid("reception_unavailable")
    try:
        assist = await hass.async_add_executor_job(
            import_module, "homeassistant.components.assist_pipeline"
        )
        from homeassistant.components import stt
        from homeassistant.components.tts.helper import get_engine_instance

        if pipeline_id.startswith("conversation."):
            raise ValueError
        pipeline = assist.async_get_pipeline(hass, pipeline_id)
        mic = (
            stt.async_get_speech_to_text_entity(hass, pipeline.stt_engine)
            if pipeline.stt_engine
            else None
        )
        voice = (
            get_engine_instance(hass, pipeline.tts_engine)
            if pipeline.tts_engine
            else None
        )
        if not all(
            engine and engine.platform.platform_name == "wyoming" and engine.available
            for engine in (mic, voice)
        ):
            raise ValueError
        metadata = stt.SpeechMetadata(
            language=pipeline.stt_language or pipeline.language,
            format=stt.AudioFormats.WAV,
            codec=stt.AudioCodecs.PCM,
            bit_rate=stt.AudioBitRates.BITRATE_16,
            sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
            channel=stt.AudioChannels.CHANNEL_MONO,
        )
        if not mic.check_metadata(metadata):
            raise ValueError
    except (ImportError, AttributeError, HomeAssistantError, KeyError, ValueError):
        raise invalid("reception_unavailable") from None
    return assist, pipeline, metadata


# How long the speech engine may take after the listening time.
RECOGNITION_SECONDS = 15


async def _audio(tap, running, deadline):
    """Give Assist 10 ms chunks until the deadline. No audio files or recording tasks."""
    from aiortc.mediastreams import MediaStreamError
    from av.audio.resampler import AudioResampler

    resample = AudioResampler(format="s16", layout="mono", rate=16000)
    pending = bytearray()
    while running():
        try:
            async with asyncio.timeout_at(deadline):
                frame = await tap.recv()
        except TimeoutError:
            return
        except MediaStreamError:
            # The call was ended or taken over: the audio simply ends.
            if running():
                raise
            return
        for part in resample.resample(frame):
            pending.extend(bytes(part.planes[0])[: part.samples * 2])
            while len(pending) >= 320 and running():
                yield bytes(pending[:320])
                del pending[:320]


async def listen(hass, context, prepared, peer, running, seconds):
    from aiortc.mediastreams import MediaStreamError

    assist, pipeline, metadata = prepared
    if assist.async_get_pipeline(hass, pipeline.id) != pipeline:
        raise invalid("reception_unavailable")
    heard = ""
    failed = False

    def event(item):
        nonlocal heard, failed
        if item.type == assist.PipelineEventType.ERROR:
            failed = item.data.get("code") != "stt-no-text-recognized"
        if item.type == assist.PipelineEventType.STT_END:
            heard = item.data["stt_output"]["text"]

    tap = peer.tap()
    deadline = asyncio.get_running_loop().time() + seconds
    try:
        # The audio ends at the deadline; what was said is still recognized.
        async with (
            aclosing(_audio(tap, running, deadline)) as chunks,
            asyncio.timeout_at(deadline + RECOGNITION_SECONDS),
        ):
            await assist.async_pipeline_from_audio_stream(
                hass,
                context=context,
                event_callback=event,
                pipeline_id=pipeline.id,
                stt_metadata=metadata,
                stt_stream=chunks,
                start_stage=assist.PipelineStage.STT,
                end_stage=assist.PipelineStage.STT,
            )
    except TimeoutError:
        return ""
    except (
        MediaStreamError,
        HomeAssistantError,
        KeyError,
        ValueError,
        RuntimeError,
        OSError,
    ):
        if not running():
            return ""
        raise invalid("reception_unavailable") from None
    finally:
        tap.stop()
    if failed:
        if not running():
            return ""
        raise invalid("reception_unavailable")
    return heard


async def receive(
    hass,
    target,
    *,
    context,
    call_id,
    pipeline_id,
    greeting,
    phrase,
    reply,
    fallback,
    listen_seconds=8,
):
    """A human taking over always keeps the call."""
    entry = target.entry
    lock = entry.runtime_data.call_lock
    if lock.locked():
        raise invalid("call_reply_busy")
    async with lock:
        stream, call = await call_actions.held_call(entry, call_id, target.unit_id)
        call_actions._free(stream)
        if (
            stream.ring_id != call_id
            or not stream.offer_id
            or not words(phrase)
            or (target.unit_id and call.attribution != "caller_frame")
        ):
            raise invalid("call_not_current")
        peer, offer = stream.peer, stream.offer_id
        prepared = await prepare(hass, pipeline_id)
        pipeline = prepared[1]
        try:
            async with asyncio.TaskGroup() as group:
                prompts = {}
                for text in dict.fromkeys((greeting, reply, fallback)):
                    prompts[text] = group.create_task(
                        make_speech(
                            hass,
                            entry,
                            text,
                            engine=pipeline.tts_engine,
                            language=pipeline.tts_language,
                            voice=getattr(pipeline, "tts_voice", None),
                        )
                    )
        except ExceptionGroup:
            raise invalid("reception_unavailable") from None
        current, call = await call_actions.held_call(entry, call_id, target.unit_id)
        if (
            current is not stream
            or stream.peer is not peer
            or stream.offer_id != offer
            or stream.ring_id != call_id
            or (target.unit_id and call.attribution != "caller_frame")
        ):
            raise invalid("call_not_current")
        call_actions._free(stream)

        if (
            prepared[0]
            and prepared[0].async_get_pipeline(hass, pipeline_id) != pipeline
        ):
            raise invalid("reception_unavailable")
        taken = False

        def running():
            nonlocal taken
            if (
                stream.legs.items
                or stream.wanted_offer_id == offer
                or stream.speaker is not None
            ):
                taken = True
            return (
                not taken
                and stream.peer is peer
                and stream.offer_id == offer
                and stream.owns_call
            )

        result = {"call_id": call_id, "matched": False, "played": False}
        try:
            async with asyncio.timeout(60):
                await call_actions.accept(stream)
                await speak(peer.bridge, prompts[greeting].result(), running)
                if not running():
                    return result
                heard = await listen(
                    hass, context, prepared, peer, running, listen_seconds
                )
                if not running():
                    return result
                result["matched"] = matches(heard, phrase)
                answer = reply if result["matched"] else fallback
                await speak(peer.bridge, prompts[answer].result(), running, preroll=0)
                result["played"] = running()
                return result
        except TimeoutError:
            raise invalid("reception_unavailable") from None
        finally:
            if running():
                try:
                    await stream.end_call(offer)
                except StationError:
                    pass
