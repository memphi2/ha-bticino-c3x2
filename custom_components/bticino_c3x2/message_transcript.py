"""Write down what is said in the latest video message of the answering machine.

Ported from ``bticino_c300x`` ``message_transcript.py``. With a speech-to-text
entity chosen, the sound of a new message is transcribed once. The text is
kept per message in Home Assistant, so a restart does not send the same
message again, and the message counter names it for the latest message.
"""

import logging
import time
from io import BytesIO

from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import DOMAIN, StationError
from .recordings import CLIP_ID, archive_available, list_clips, read_clip
from .stt_transcribe import (
    MAX_PCM_BYTES,
    SAMPLE_RATE,
    TranscriptionFailed,
    stt_entity,
    transcribe,
    transcript_text,
)

MAX_MESSAGES = 50
_DECODE_SECONDS = 30
_LOGGER = logging.getLogger(__name__)


def _store(hass, entry_id):
    return Store(
        hass,
        1,
        f"{DOMAIN}.message_transcripts.{entry_id}",
        private=True,
        atomic_writes=True,
    )


def message_pcm(content):
    """A message's sound as 16 kHz mono 16-bit, at most two minutes; empty without sound."""
    import av
    from av.audio.resampler import AudioResampler

    pcm = BytesIO()

    def append(part):
        # Mono signed 16-bit samples. Exclude padding at the end of the plane.
        size = min(part.samples * 2, MAX_PCM_BYTES - pcm.tell())
        pcm.write(memoryview(part.planes[0])[:size])

    deadline = time.monotonic() + _DECODE_SECONDS
    try:
        with av.open(BytesIO(content)) as container:
            if not container.streams.audio:
                return b""
            resampler = AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            for frame in container.decode(audio=0):
                if time.monotonic() > deadline:
                    raise ValueError("audio decoding exceeded its time limit")
                for part in resampler.resample(frame):
                    append(part)
                if pcm.tell() >= MAX_PCM_BYTES:
                    break
            else:
                for part in resampler.resample(None):
                    append(part)
    except av.FFmpegError as err:
        raise ValueError("message sound could not be decoded") from err
    return pcm.getvalue()


def _record(raw):
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("id"), str)
        or not CLIP_ID.fullmatch(raw["id"])
        or (raw.get("text") is not None and transcript_text(raw["text"]) != raw["text"])
        or type(raw.get("at")) not in (int, float)
    ):
        return None
    return {"id": raw["id"], "text": raw.get("text"), "at": raw["at"]}


class MessageTranscripts:
    """One transcription per video message; a message's id names exactly its file."""

    def __init__(self, hass, entry, published):
        self.hass = hass
        self.entry = entry
        self.store = _store(hass, entry.entry_id)
        self._published = published
        # By message id: the text, or None when nobody spoke in the message.
        self.records = {}
        self.latest = None
        self.task = None
        # The message counts for which the messages were listed last.
        self._counts = None
        self._tried = set()
        self._warned = set()
        self.closed = False

    async def start(self):
        try:
            data = await self.store.async_load()
        except Exception:  # noqa: BLE001 - costs one more transcription
            data = None
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            for raw in data["messages"][-MAX_MESSAGES:]:
                if (record := _record(raw)) is not None:
                    self.records[record["id"]] = record
        self.entry.async_on_unload(self._close)
        self.entry.async_on_unload(
            self.entry.runtime_data.async_add_listener(self.check)
        )
        if not self.hass.is_running:
            # The speech-to-text entity may be set up after this integration.
            waiting = []

            @callback
            def started(_event):
                waiting.clear()
                self.check()

            waiting.append(
                self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, started)
            )

            @callback
            def stop_waiting():
                for cancel in waiting:
                    cancel()

            self.entry.async_on_unload(stop_waiting)
        self.check()

    @callback
    def check(self):
        """List the messages after their number changed, and transcribe the latest.

        Without a speech-to-text entity the list still drops the texts of
        messages deleted on the station.
        """
        entity = stt_entity(self.entry)
        data = self.entry.runtime_data.data
        counts = data.raw.get("voicemail") if data is not None else None
        if (
            self.closed
            or (entity is None and not self.records)
            or counts is None
            or counts == self._counts
            or not self.hass.is_running
            or not archive_available(self.entry)
            or (self.task is not None and not self.task.done())
        ):
            return
        self.task = self.entry.async_create_background_task(
            self.hass, self._latest(entity, counts), f"{DOMAIN}_message_transcript"
        )

    async def _latest(self, entity, counts):
        try:
            clips = await list_clips(self.hass, self.entry)
        except (StationError, TimeoutError) as err:
            _LOGGER.debug("Video messages not listed: %s", err)
            return
        self._counts = counts
        stored = {clip.identifier for clip in clips}
        self._tried.intersection_update(stored)
        if gone := self.records.keys() - stored:
            # The text goes with its message.
            for key in gone:
                del self.records[key]
            self._save()
        self.latest = clips[0].identifier if clips else None
        self._published()
        if (
            entity is None
            or self.latest is None
            or self.latest in self.records
            or self.latest in self._tried
        ):
            return
        # Try once while the message remains in the archive.
        self._tried.add(self.latest)
        await self._transcribe(entity, self.latest)

    async def _transcribe(self, entity, identifier):
        try:
            content, _ = await read_clip(self.hass, self.entry, identifier)
            # Decoding is CPU work: never on the event loop.
            pcm = await self.hass.async_add_executor_job(message_pcm, content)
            del content
            text = await transcribe(self.hass, entity, pcm) if pcm else None
        except StationError:
            self._failed("message_unavailable")
            return
        except (ValueError, OSError):
            self._failed("audio_unreadable")
            return
        except TranscriptionFailed as err:
            self._failed(err.cause)
            return
        self._warned.clear()
        self.records[identifier] = {"id": identifier, "text": text, "at": time.time()}
        for old in list(self.records)[:-MAX_MESSAGES]:
            del self.records[old]
        self._save()
        self._published()

    def _save(self):
        self.store.async_delay_save(
            lambda: {"messages": list(self.records.values())}, 1
        )

    def attributes(self):
        """What was said in the latest video message, for the message counter."""
        record = self.records.get(self.latest) or {}
        at = record.get("at")
        return {
            "latest_message_transcript": record.get("text"),
            "latest_message_transcribed_at": (
                dt_util.utc_from_timestamp(at).isoformat() if at else None
            ),
        }

    def _failed(self, cause):
        """Warn once per cause until a transcription succeeds; never sound or text."""
        if cause not in self._warned and not self.closed:
            self._warned.add(cause)
            _LOGGER.warning("C3X2 video message could not be transcribed (%s)", cause)

    def _close(self):
        self.closed = True
        if self.task is not None:
            self.task.cancel()


async def remove(hass, entry):
    """Forget the transcripts of a removed entry."""
    await _store(hass, entry.entry_id).async_remove()
