"""Write down what is said in a recording with the chosen speech-to-text entity.

Ported from ``bticino_c300x`` ``stt_transcribe.py``. The sound goes to a
speech-to-text entity of Home Assistant, never to a service of this
integration's own. Nothing is sent while no entity is chosen.
"""

from __future__ import annotations

import asyncio
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import language as language_util

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .coordinator import StationConfigEntry


CONF_STT_ENTITY = "stt_entity"
MAX_TRANSCRIPT = 500
TRANSCRIBE_TIMEOUT = 60
SAMPLE_RATE = 16000
# Two minutes of 16 kHz mono 16-bit sound; a longer recording is cut there.
MAX_PCM_BYTES = 120 * SAMPLE_RATE * 2
_CHUNK_BYTES = 4096


class TranscriptionFailed(Exception):
    """Why no text came back; the cause is a short word for the log, never content."""

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause


def stt_entity(entry: StationConfigEntry) -> str | None:
    value = entry.options.get(CONF_STT_ENTITY)
    return value if isinstance(value, str) and value.startswith("stt.") else None


def one_line(value: object, limit: int) -> str | None:
    """One line of printable characters within the limit, or None when nothing is left."""
    if not isinstance(value, str):
        return None
    text = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text or None


def transcript_text(value: object) -> str | None:
    return one_line(value, MAX_TRANSCRIPT)


def entity_language(hass: HomeAssistant, supported: list[str]) -> str | None:
    """Home Assistant's language as the entity names it, or None when it cannot hear it."""
    language = hass.config.language or "en"
    if language in supported:
        return language
    found = language_util.matches(language, supported, hass.config.country)
    return found[0] if found else None


def read_wav(path: str | Path) -> bytes:
    """The sound of a ring recording: 16 kHz mono 16-bit, as the capture writes it."""
    try:
        with wave.open(str(path), "rb") as wav:
            if (wav.getsampwidth(), wav.getnchannels(), wav.getframerate()) != (
                2,
                1,
                SAMPLE_RATE,
            ):
                raise TranscriptionFailed("audio_format")
            return wav.readframes(min(wav.getnframes(), MAX_PCM_BYTES // 2))
    except (OSError, EOFError, wave.Error) as err:
        raise TranscriptionFailed("audio_unreadable") from err


async def _chunks(pcm: bytes) -> AsyncIterator[bytes]:
    for offset in range(0, len(pcm), _CHUNK_BYTES):
        yield pcm[offset : offset + _CHUNK_BYTES]


async def transcribe(hass: HomeAssistant, entity_id: str, pcm: bytes) -> str | None:
    """What the entity heard in 16 kHz mono 16-bit sound; None when it heard no words."""
    if not pcm:
        raise TranscriptionFailed("no_audio")
    try:
        # Loaded only when used: speech-to-text is optional in Home Assistant.
        from homeassistant.components import stt

        entity = stt.async_get_speech_to_text_entity(hass, entity_id)
    except (ImportError, KeyError) as err:
        raise TranscriptionFailed("stt_unavailable") from err
    if entity is None:
        raise TranscriptionFailed("entity_missing")
    language = entity_language(hass, list(entity.supported_languages))
    if language is None:
        raise TranscriptionFailed("language_unsupported")
    metadata = stt.SpeechMetadata(
        language=language,
        format=stt.AudioFormats.WAV,
        codec=stt.AudioCodecs.PCM,
        bit_rate=stt.AudioBitRates.BITRATE_16,
        sample_rate=stt.AudioSampleRates.SAMPLERATE_16000,
        channel=stt.AudioChannels.CHANNEL_MONO,
    )
    if not entity.check_metadata(metadata):
        raise TranscriptionFailed("audio_unsupported")
    try:
        async with asyncio.timeout(TRANSCRIBE_TIMEOUT):
            result = await entity.internal_async_process_audio_stream(
                metadata, _chunks(pcm[:MAX_PCM_BYTES])
            )
    except TimeoutError as err:
        raise TranscriptionFailed("timeout") from err
    except HomeAssistantError as err:
        raise TranscriptionFailed(f"refused:{type(err).__name__}") from err
    except Exception as err:
        raise TranscriptionFailed(f"error:{type(err).__name__}") from err
    if getattr(result, "result", None) != stt.SpeechResultState.SUCCESS:
        raise TranscriptionFailed("no_result")
    return transcript_text(getattr(result, "text", None))
