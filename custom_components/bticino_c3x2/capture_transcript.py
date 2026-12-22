"""Write down what a visitor says in a ring recording.

Ported from ``bticino_c300x`` ``capture_transcript.py``. The sound of a
finished recording is transcribed once, beside the ring and outside the call
lock. The text is kept with the visit and in the recording's metadata file;
the capture action hands it to its caller.
"""

import asyncio
import json
import logging
import time
from pathlib import Path

from homeassistant.util.file import write_utf8_file_atomic

from .api import DOMAIN
from .stt_transcribe import TranscriptionFailed, read_wav, stt_entity, transcribe

_LOGGER = logging.getLogger(__name__)


def write_metadata(path, data):
    write_utf8_file_atomic(
        str(path), json.dumps(data, indent=2, sort_keys=True) + "\n", private=True
    )


def _add_to_metadata(path, capture_id, text, at):
    """Add the text to the metadata file of exactly this recording."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("capture_id") != capture_id:
        raise ValueError("metadata belongs to another recording")
    data.update(transcript=text, transcribed_at=at)
    write_metadata(path, data)


class RingTranscriber:
    """One transcription per ring recording, stored with its visit."""

    def __init__(self, hass, entry, journal):
        self.hass = hass
        self.entry = entry
        self.journal = journal
        self.tasks = set()
        self._warned = set()
        self.closed = False

    def start(self, metadata):
        """Start the one transcription of a finished ring recording with sound."""
        entity = stt_entity(self.entry)
        if (
            self.closed
            or entity is None
            or metadata["capture_mode"] != "ring"
            or "raw_wav_path" not in metadata
        ):
            return None
        task = self.entry.async_create_background_task(
            self.hass,
            self._transcribe(entity, dict(metadata)),
            f"{DOMAIN}_ring_transcript_{metadata['capture_id']}",
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def _transcribe(self, entity, metadata):
        try:
            pcm = await self.hass.async_add_executor_job(
                read_wav, metadata["raw_wav_path"]
            )
            text = await transcribe(self.hass, entity, pcm)
        except TranscriptionFailed as err:
            self._failed(err.cause)
            return None
        self._warned.clear()
        if text is None or self.closed:
            # Nobody spoke: there is nothing to keep.
            return None
        at = time.time()
        try:
            await self.hass.async_add_executor_job(
                _add_to_metadata,
                Path(metadata["metadata_path"]),
                metadata["capture_id"],
                text,
                at,
            )
        except (OSError, ValueError):
            # The folder is gone or was replaced; the journal still keeps the text.
            _LOGGER.debug("Transcript not added to the metadata", exc_info=True)
        self.journal.set_transcript(Path(metadata["output_path"]).name, text, at)
        return {"transcript": text, "transcribed_at": at}

    def _failed(self, cause):
        """Warn once per cause until a transcription succeeds; never sound or path."""
        if cause not in self._warned and not self.closed:
            self._warned.add(cause)
            _LOGGER.warning("C3X2 ring recording could not be transcribed (%s)", cause)

    def close(self):
        self.closed = True
        for task in self.tasks:
            task.cancel()


async def with_transcript(transcriber, metadata):
    """The capture's result with what was said in it, once the entity answered.

    The transcription is the entry's own background task: a caller that stops
    waiting does not stop it, and the text still reaches the journal.
    """
    task = transcriber.start(metadata)
    if task is None:
        return metadata
    try:
        heard = await asyncio.shield(task)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if task.cancelled() and current is not None and not current.cancelling():
            # The entry was unloaded while the entity was asked.
            return metadata
        raise
    return metadata if heard is None else {**metadata, **heard}
