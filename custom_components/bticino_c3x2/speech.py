"""One sentence of Home Assistant's text-to-speech, as the entrance hears it.

Engine and language follow ``bticino_c300x`` ``notify_speech.py``. The sound
goes into the call's own WebRTC connection (``door_rtc.Bridge``).
"""

import asyncio
from io import BytesIO
from itertools import chain

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import language as language_util

from .api import DOMAIN
from .door_sound import NORMALIZE

CONF_TTS_ENGINE = "tts_engine"
CONF_TTS_LANGUAGE = "tts_language"
# A sentence of the longest message takes about 15 seconds to say.
SPEECH_TIMEOUT = 20
MAX_SPEECH_BYTES = 8 * 1024 * 1024
MAX_SPEECH_SECONDS = 40
# The entrance plays the first and last word whole between these silences.
PREROLL_SECONDS = 1.0
TAIL_SECONDS = 1.0
RATE = 48000
SAMPLES = 960  # 20 ms, as Bridge takes them


def engine_language(hass, engine, language):
    """The language as the engine names it, or None when it cannot speak it.

    Where the engine cannot be asked the language stays as it is and the
    engine itself decides.
    """
    try:
        from homeassistant.components import tts
        from homeassistant.components.tts.helper import get_engine_instance

        resolved = tts.async_resolve_engine(hass, engine)
        instance = get_engine_instance(hass, resolved) if resolved else None
    except (ImportError, KeyError):
        return language
    supported = list(getattr(instance, "supported_languages", None) or [])
    if not supported or language in supported:
        return language
    found = language_util.matches(language, supported, hass.config.country)
    return found[0] if found else None


async def make_speech(hass, entry, message, engine=None, language=None, voice=None):
    """The sentence as 20 ms frames; an error while the call is still untouched.

    An engine named in the action speaks in the action's language or its own;
    otherwise the engine and language of the settings are used, and without
    any, Home Assistant's default engine.
    """
    if engine is None:
        engine = entry.options.get(CONF_TTS_ENGINE)
        language = language or entry.options.get(CONF_TTS_LANGUAGE)
    if language is not None:
        spoken = engine_language(hass, engine, language)
        if spoken is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="reply_language_unsupported",
                translation_placeholders={"language": language},
            )
        language = spoken
    try:
        # Loaded only when used: text-to-speech is optional in Home Assistant.
        from homeassistant.components import tts

        media_id = tts.generate_media_source_id(
            hass,
            message,
            engine=engine,
            language=language,
            **({"options": {"voice": voice}} if voice else {}),
        )
        async with asyncio.timeout(SPEECH_TIMEOUT):
            _, sound = await tts.async_get_media_source_audio(hass, media_id)
        if not sound or len(sound) > MAX_SPEECH_BYTES:
            raise ValueError("no sound")
        frames = await hass.async_add_executor_job(
            decode, bytes(sound), entry.options.get(NORMALIZE) is True
        )
        if not frames:
            raise ValueError("no sound")
    except Exception as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="reply_speech_unavailable"
        ) from err
    return frames


def decode(sound, normalize=False):
    """Any sound file as 48 kHz stereo frames of 20 ms. Runs in an executor."""
    import av
    from av.audio.fifo import AudioFifo
    from av.audio.resampler import AudioResampler

    fifo = AudioFifo()
    frames = []
    limit = MAX_SPEECH_SECONDS * RATE // SAMPLES
    resampler = AudioResampler(format="s16", layout="stereo", rate=RATE)
    with av.open(BytesIO(sound)) as container:
        if not container.streams.audio:
            raise ValueError("no sound")
        for frame in chain(container.decode(audio=0), (None,)):
            if len(frames) >= limit:
                break
            for part in resampler.resample(frame):
                part.pts = None
                fifo.write(part)
            while len(frames) < limit:
                piece = fifo.read(SAMPLES, partial=frame is None)
                if piece is None:
                    break
                frames.append(piece)
    if normalize and frames:
        from .outdoor_audio import normalize_speech

        return normalize_speech(frames)
    return frames


async def speak(bridge, frames, running, *, preroll=PREROLL_SECONDS, tail=TAIL_SECONDS):
    """Play the frames into the call; the seconds said before it ended.

    The bridge sends one frame every 20 ms and drops the oldest of a full
    queue, so the next is only given once there is room.
    """
    await asyncio.sleep(preroll)
    said = 0
    for frame in frames:
        while running() and bridge.frames.full():
            await asyncio.sleep(0.01)
        if not running():
            break
        said += frame.samples
        if frame.samples < SAMPLES:
            # The final syllable may occupy only part of a 20 ms packet.
            from av import AudioFrame

            last = AudioFrame(format="s16", layout="stereo", samples=SAMPLES)
            last.sample_rate = RATE
            last.planes[0].update(
                frame.to_ndarray().tobytes().ljust(SAMPLES * 4, b"\0")
            )
            frame = last
        bridge.push(frame, announcement=True)
    while running() and not bridge.frames.empty():
        await asyncio.sleep(0.01)
    if running():
        await asyncio.sleep(tail)
    return said / RATE
