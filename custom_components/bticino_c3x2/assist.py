"""Home Assistant's voice assistant on the station's microphone and speaker.

The microphone opens for a tap on the panel's button, or for a conversation
that Home Assistant starts. Its sound goes to the assistant chosen for the
station and nowhere else; nothing is recorded or kept here. Microphone and
speaker are never open together.
"""

from __future__ import annotations

import asyncio
import logging
import math
from contextlib import AsyncExitStack
from pathlib import Path
from typing import TYPE_CHECKING

import av
import numpy as np
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CALLER_EVENT, DOMAIN, SUPPORTED_FIRMWARE
from .device_installer import check_station
from .media_player import PLAY, _samples, speaker_idle
from .panel_ssh import PanelSSH
from .panel_talk import CAPTURE, PART, TALK_SECONDS
from .smart_home import ASSIST, _text
from .speech import MAX_SPEECH_BYTES, MAX_SPEECH_SECONDS, RATE, SAMPLES, SPEECH_TIMEOUT

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry


_LOGGER = logging.getLogger(__name__)

# What the panel shows, as its lines name it.
IDLE, LISTENING, THINKING, SPEAKING, ERROR = range(5)
# Why a run failed, for the panel's wording.
NOT_UNDERSTOOD, BUSY, FAILED, NO_RECOGNITION, NO_SPEECH, NO_ASSISTANT = range(1, 7)
# What the assistant reports, as the reason the panel names.
REASONS = {
    "stt-no-text-recognized": NOT_UNDERSTOOD,
    "stt-provider-missing": NO_RECOGNITION,
    "tts-not-supported": NO_SPEECH,
}
# How a diagnostics download names the end of a run.
RESULTS = {
    None: "ended",
    NOT_UNDERSTOOD: "not_understood",
    BUSY: "station_busy",
    FAILED: "failed",
    NO_RECOGNITION: "no_speech_recognition",
    NO_SPEECH: "no_speech_output",
    NO_ASSISTANT: "assistant_not_found",
}
# A chosen assistant that cannot hear or speak, for the log and for a request
# of Home Assistant.
LACKING = {
    NO_RECOGNITION: ("assist_no_recognition", "has no speech recognition"),
    NO_SPEECH: ("assist_no_speech", "has no speech output"),
    NO_ASSISTANT: ("assist_not_found", "was not found"),
}
# The assistant takes speech at this rate: one channel of 16 bit.
PIPELINE_RATE = 16000
# The panel's level follows the microphone five times a second.
LEVEL_PARTS = 10
# One second of speech may wait for the assistant. Older speech gives way.
WAITING_PARTS = 50
# Microphone and speaker get this long to open.
START_SECONDS = 5
# An answer may take this long to become sound.
ANSWER_SECONDS = 60
# The panel shows a failure this long.
ERROR_SECONDS = 4
# The words the panel shows in one line.
WORDS = 64
# The speaker entity's volume when it is not in use.
VOLUME = 0.4
# A ring, a call or a restart of the station ends a run at once.
CALL_EVENTS = (
    "floor_bell_pressed",
    "doorbell_pressed",
    "intercom_call",
    "ready",
    CALLER_EVENT,
)


def supported(entry: StationConfigEntry) -> bool:
    """The station is one whose sound paths are known, and SSH reaches it."""
    return bool(
        entry.runtime_data.data is not None
        and entry.runtime_data.data.firmware == SUPPORTED_FIRMWARE
        and entry.data.get("host_key")
        and (entry.data.get("private_key") or entry.data.get("password"))
    )


def enabled(entry):
    """The option is on, as it is by default, and the station is supported."""
    return bool(entry.options.get(ASSIST, True)) and supported(entry)


def diagnostics(entry: StationConfigEntry) -> dict[str, object]:
    """The assistant's state for a diagnostics download: never sound or words.

    Only fixed words: which assistant is chosen and what was said stay out.
    """
    voice = getattr(entry.runtime_data, "assist", None)
    lacking = voice.satellite.lacking() if voice else None
    return {
        "enabled": bool(entry.options.get(ASSIST, True)),
        "supported": supported(entry),
        "satellite_loaded": voice is not None,
        "satellite_state": str(voice.satellite.state) if voice else None,
        "mic_open": bool(voice and voice.listening),
        "assistant": (RESULTS[lacking] if lacking else "ready") if voice else None,
        "last_result": voice.last_result if voice else None,
    }


def forget(hass, entry):
    """Remove the entities of an assistant that was switched off."""
    registry = er.async_get(hass)
    for domain, unique_id in (
        ("assist_satellite", f"{entry.unique_id}_assist"),
        ("button", f"{entry.unique_id}_assist_listen"),
        ("select", f"{entry.unique_id}-pipeline"),
        ("select", f"{entry.unique_id}-vad_sensitivity"),
    ):
        if entity_id := registry.async_get_entity_id(domain, DOMAIN, unique_id):
            registry.async_remove(entity_id)


class Speech:
    """The microphone's parts as the assistant takes them."""

    def __init__(self):
        self._convert = av.AudioResampler(
            format="s16", layout="mono", rate=PIPELINE_RATE
        )

    def __call__(self, data):
        """One part of two channels at 48 kHz. Only its first channel is speech."""
        samples = np.ascontiguousarray(np.frombuffer(data, "<i2")[::2])
        frame = av.AudioFrame.from_ndarray(
            samples.reshape(1, -1), format="s16", layout="mono"
        )
        frame.sample_rate = RATE
        return b"".join(
            bytes(memoryview(part.planes[0])[: part.samples * 2])
            for part in self._convert.resample(frame)
        )


def peak(data):
    """The loudest sample of the first channel."""
    return int(np.abs(np.frombuffer(data, "<i2")[::2].astype(np.int32)).max())


def level(loudest):
    """0 to 100 for the panel. The root keeps quiet speech visible."""
    return min(100, round(100 * math.sqrt(loudest / 32768)))


class _Problem(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


async def _parts(queue):
    while (part := await queue.get()) is not None:
        yield part


class Voice:
    """One run at a time: an announcement, or a conversation of several turns.

    The satellite entity starts the assistant and passes its events on. The
    panel, when it is open, is told the state and asks by its button.
    """

    def __init__(self, hass, entry, satellite):
        self.hass = hass
        self.entry = entry
        self.satellite = satellite
        self.state = IDLE
        self.value = 0
        self.words = None
        self.failure = None
        # How the last run ended, for a diagnostics download.
        self.last_result = None
        self.reserved = False
        self.interrupted = False
        self._ssh = None
        self._task = None
        self._tapped = False
        self._pump = None
        self._clearing = None
        self._token = None
        self._answer = None
        self._more = False
        self._error = None

    @property
    def active(self):
        return self.reserved or self._task is not None

    @property
    def listening(self):
        """The station's microphone is open for the assistant."""
        return self._pump is not None

    def free(self):
        """The station is free, and no camera view on the panel uses its sound."""
        panel = self.entry.runtime_data.smart_home
        return speaker_idle(self.entry) and not (panel and panel.sound_in_use())

    def lines(self):
        """The current state for a panel that opens during a run."""
        if self.state == IDLE:
            return b""
        said = f"SAID {self.words[0]} {self.words[1]}\n" if self.words else ""
        return f"ASSIST {self.state} {self.value}\n{said}".encode()

    def _send(self, data):
        panel = self.entry.runtime_data.smart_home
        if panel:
            panel.voice(data)

    def _tell(self, state, value=0, words=None):
        if self._clearing:
            self._clearing.cancel()
            self._clearing = None
        if words:
            text = _text(words[1], WORDS)
            words = None if text == "-" else (words[0], text)
        if (state, value, words) == (self.state, self.value, self.words):
            return
        self.state, self.value, self.words = state, value, words
        self._send(self.lines() or b"ASSIST 0 0\n")

    def tap(self, on):
        """The panel's button starts a conversation; its surface ends the run."""
        if not on:
            self.interrupt()
        elif not self.active:
            self._tapped = True
            self._begin(None, True)

    def interrupt(self):
        """End the run now, without waiting for it."""
        if self.reserved:
            self.interrupted = True
        if self._task is not None:
            self._cancel_run()
        elif self.state != IDLE:
            self._tell(IDLE)

    def check(self):
        if self.active and not self.free():
            self.interrupt()

    def received(self, kind, address=None):
        """A line of the station's bus."""
        if kind in CALL_EVENTS:
            self.interrupt()

    def lost(self):
        """The station's bus is gone."""
        self.interrupt()

    def closed(self):
        """The panel closed: a run that began with its button ends with it."""
        if self._tapped:
            self.interrupt()

    def _cancel_run(self):
        if not self._task.cancelling():
            self._task.cancel()

    async def stop(self):
        self.interrupt()
        await self.finish_run()

    async def finish_run(self):
        """Close the old sound path without cancelling a new HA request."""
        task = self._task
        if task is not None:
            self._cancel_run()
            await asyncio.gather(task, return_exceptions=True)

    def _refuse(self):
        if (self.reserved and self.interrupted) or not self.free():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="assist_mic_device_busy"
            )

    def _lacking(self):
        """What the chosen assistant lacks for a conversation, logged once here."""
        reason = self.satellite.lacking()
        if reason:
            _LOGGER.warning(
                "The assistant chosen for the station %s", LACKING[reason][1]
            )
        return reason

    def listen(self):
        """A conversation without opening words, for Home Assistant's own button."""
        if self.active:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="assist_busy"
            )
        self._refuse()
        if reason := self._lacking():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key=LACKING[reason][0]
            )
        self._begin(None, True, checked=True)

    async def announce(self, announcement):
        """Play the announcement and return when it was heard."""
        await self.finish_run()
        self._refuse()
        await asyncio.gather(self._begin(announcement, False), return_exceptions=True)
        self._raise()

    async def converse(self, announcement):
        """Play the opening words, then listen. Returns when listening begins."""
        await self.finish_run()
        self._refuse()
        if reason := self._lacking():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key=LACKING[reason][0]
            )
        spoken = asyncio.Event()
        task = self._begin(announcement, True, spoken, checked=True)
        waiting = asyncio.ensure_future(spoken.wait())
        try:
            await asyncio.wait([task, waiting], return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            if task is self._task:
                await self.stop()
            raise
        finally:
            waiting.cancel()
        if task.done():
            self._raise()

    def _raise(self):
        if self.failure is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="assist_mic_device_busy"
                if self.failure == BUSY
                else "speaker_failed",
            )

    def _begin(self, announcement, listen, spoken=None, checked=False):
        if self._task is not None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="assist_busy"
            )
        self.failure = None
        self._task = asyncio.create_task(
            self._run(announcement, listen, spoken, checked), eager_start=False
        )
        # Cancellation before the first coroutine step skips its finally block.
        self._task.add_done_callback(self._finished)
        return self._task

    async def _run(self, announcement, listen, spoken, checked):
        try:
            # The panel's button asks here, before the microphone opens.
            if listen and not checked and (reason := self._lacking()):
                raise _Problem(reason)
            if announcement is not None:
                frames = await self._opening(announcement)
                if frames:
                    message = announcement.message
                    self._tell(SPEAKING, words=(1, message) if message else None)
                    await self._play(frames)
            if spoken:
                spoken.set()
            while listen:
                listen = await self._turn()
        except _Problem as problem:
            self.failure = problem.code
        except asyncio.CancelledError:
            # Home Assistant ends the assistant's run for a new request.
            if asyncio.current_task().cancelling():
                raise
        except Exception as err:  # noqa: BLE001 - a failed run must end as one
            _LOGGER.debug("Voice assistant run failed (%s)", type(err).__name__)
            self.failure = FAILED

    def _finished(self, task):
        if task is not self._task:
            return
        self._task = None
        self._tapped = False
        self.last_result = RESULTS[self.failure]
        if self.failure is None:
            self._tell(IDLE)
        else:
            self._tell(ERROR, self.failure)
            self._clearing = asyncio.get_running_loop().call_later(
                ERROR_SECONDS, self._clear
            )
        self.satellite.ended()

    def _clear(self):
        self._clearing = None
        if self._task is None:
            self._tell(IDLE)

    async def _turn(self):
        """Listen once and say the answer. True when the assistant asks back."""
        self._token = self._answer = self._error = None
        self._more = False
        queue = asyncio.Queue(maxsize=WAITING_PARTS)
        opened = asyncio.get_running_loop().create_future()
        self._pump = pump = asyncio.ensure_future(self._hear(queue, opened))
        try:
            if not await opened:
                raise _Problem(BUSY)
            self._tell(LISTENING)
            await self.satellite.listen(_parts(queue))
        finally:
            self._pump = None
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
        if self._error is not None:
            raise _Problem(REASONS.get(self._error, FAILED))
        if self._token:
            frames = await self._speech(self._token, ANSWER_SECONDS)
            self._tell(SPEAKING, words=(1, self._answer) if self._answer else None)
            await self._play(frames)
        self.satellite.spoken()
        return self._more and self.free()

    def event(self, kind, data):
        """One step of the assistant's run, as Home Assistant reports it."""
        data = data or {}
        # The microphone closes with the last word, before any answer.
        ended = kind in ("stt-vad-end", "stt-end", "error", "run-end")
        if ended and self._pump is not None:
            self._pump.cancel()
        if kind == "stt-end":
            text = (data.get("stt_output") or {}).get("text")
            self._tell(THINKING, words=(0, text) if text else None)
        elif kind == "intent-end":
            result = data.get("intent_output") or {}
            self._more = result.get("continue_conversation") is True
            speech = ((result.get("response") or {}).get("speech") or {}).get("plain")
            self._answer = (speech or {}).get("speech")
        elif kind == "tts-end":
            self._token = (data.get("tts_output") or {}).get("token")
        elif kind == "error":
            self._error = data.get("code") or "error"

    async def _hear(self, queue, opened):
        """The microphone, until the last word, the limit or a busy station."""
        convert = Speech()
        try:
            async with AsyncExitStack() as stack, asyncio.timeout(TALK_SECONDS):
                microphone = await self._process(stack, CAPTURE)
                if microphone is None:
                    return
                try:
                    count = loudest = 0
                    while self.free():
                        async with asyncio.timeout(1):
                            data = await microphone.stdout.readexactly(PART)
                        if not opened.done():
                            opened.set_result(True)
                        loudest = max(loudest, peak(data))
                        count += 1
                        if count == LEVEL_PARTS:
                            if self.state == LISTENING:
                                self._tell(LISTENING, level(loudest))
                            count = loudest = 0
                        if queue.full():
                            queue.get_nowait()
                        queue.put_nowait(convert(data))
                finally:
                    if microphone.exit_status is None:
                        microphone.terminate()
        except (OSError, TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            if not opened.done():
                opened.set_result(False)
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(None)

    async def _process(self, stack, command):
        panel = self.entry.runtime_data.smart_home
        if panel is None and self._ssh is None:
            self._ssh = PanelSSH(self.hass, self.entry)
        transport = panel.ssh if panel else self._ssh
        try:
            async with asyncio.timeout(START_SECONDS):
                ssh = await stack.enter_async_context(transport.acquire())
                await check_station(ssh, self.entry.unique_id, guard=False)
                if self.free():
                    return await stack.enter_async_context(
                        ssh.create_process(command, encoding=None)
                    )
        except Exception as err:  # noqa: BLE001 - a busy station is one answer
            _LOGGER.debug("Station sound unavailable (%s)", type(err).__name__)
        return None

    def _volume(self):
        """The volume of the station's speaker entity, also while that is disabled."""
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "media_player", DOMAIN, f"{self.entry.unique_id}_station_speaker"
        )
        state = self.hass.states.get(entity_id) if entity_id else None
        volume = state.attributes.get("volume_level") if state else None
        return volume if type(volume) in (int, float) else VOLUME

    async def _play(self, frames):
        # Limit peak amplitude to a quarter of full scale.
        gain = self._volume() * 0.25
        async with AsyncExitStack() as stack:
            speaker = await self._process(stack, PLAY)
            if speaker is None:
                raise _Problem(BUSY)
            try:
                for samples in frames:
                    if not self.free():
                        raise _Problem(BUSY)
                    speaker.stdin.write((samples * gain).astype("<i2").tobytes())
                    await speaker.stdin.drain()
                    await asyncio.sleep(samples.size / (2 * RATE))
                speaker.stdin.write_eof()
                await speaker.wait(check=True)
            finally:
                if speaker.exit_status is None:
                    speaker.terminate()

    async def _decoded(self, sound):
        return await self.hass.async_add_executor_job(_samples, bytes(sound))

    async def _speech(self, token, seconds=SPEECH_TIMEOUT):
        """The sound Home Assistant's text-to-speech made, by its token."""
        from homeassistant.components import tts

        stream = tts.async_get_stream(self.hass, token)
        if stream is None:
            raise ValueError("no speech")
        sound = bytearray()
        async with asyncio.timeout(seconds):
            async for chunk in stream.async_stream_result():
                sound += chunk
                if len(sound) > MAX_SPEECH_BYTES:
                    raise ValueError("speech too long")
        return await self._decoded(sound)

    async def _sound(self, url):
        """A sound file by the address Home Assistant resolved it to."""
        from homeassistant.components.assist_satellite import const as satellite_const

        if url.partition("?")[0].endswith(satellite_const.PREANNOUNCE_URL):
            chime = Path(satellite_const.__file__).with_name(
                satellite_const.PREANNOUNCE_FILENAME
            )
            return await self._decoded(
                await self.hass.async_add_executor_job(chime.read_bytes)
            )
        sound = bytearray()
        async with (
            asyncio.timeout(SPEECH_TIMEOUT),
            async_get_clientsession(self.hass).get(url) as response,
        ):
            response.raise_for_status()
            async for chunk in response.content.iter_chunked(65536):
                sound += chunk
                if len(sound) > MAX_SPEECH_BYTES:
                    raise ValueError("sound too long")
        return await self._decoded(sound)

    async def _opening(self, announcement):
        """The chime and the words before a run, within the speaker's limit."""
        frames = []
        if announcement.preannounce_media_id:
            try:
                frames += await self._sound(announcement.preannounce_media_id)
            except Exception as err:  # noqa: BLE001 - the words matter, not the chime
                _LOGGER.debug("No chime (%s)", type(err).__name__)
        try:
            if announcement.tts_token:
                frames += await self._speech(announcement.tts_token)
            elif announcement.media_id:
                frames += await self._sound(announcement.media_id)
        except HomeAssistantError:
            raise
        except Exception as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="speaker_failed"
            ) from err
        return frames[: MAX_SPEECH_SECONDS * RATE // SAMPLES]
