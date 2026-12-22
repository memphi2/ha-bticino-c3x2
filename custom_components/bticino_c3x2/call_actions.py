"""Answer, hang up or reply to the ring in progress, without a browser.

The actions and their checks follow ``bticino_c300x`` (``use_cases/
ring_call.py`` and ``use_cases/call_reply.py``). The call is the one the
entrance stream holds: accepting and ending it take the card's own path.
"""

import asyncio
import logging

from homeassistant.exceptions import HomeAssistantError

from .api import DOMAIN, StationError
from .call_registry import entry_call_registry
from .door_session import entrance_calls_enabled
from .service_target import invalid
from .speech import make_speech, speak

_LOGGER = logging.getLogger(__name__)
# How long a ring waits for its media offer.
OFFER_SECONDS = 10
MAX_MESSAGE = 200


def current_call(entry, call_id=None, unit_id=None):
    """The ring in progress; refused when it is not the one asked for."""
    registry = entry_call_registry(entry)
    call = registry.current_call if registry is not None else None
    if call_id is not None and (call is None or call.call_id != call_id):
        raise invalid("call_not_current")
    if call is None:
        raise invalid("reply_call_not_ringing")
    if unit_id is not None and call.unit is not None and call.unit != unit_id:
        raise invalid("call_not_current")
    return call


async def held_call(entry, call_id=None, unit_id=None):
    """The entrance stream once it holds this ring and can accept it."""
    call = current_call(entry, call_id, unit_id)
    stream = entry.runtime_data.door_stream
    if stream is None or not entrance_calls_enabled(entry.options):
        raise invalid("entrance_calls_off")
    deadline = asyncio.get_running_loop().time() + OFFER_SECONDS
    while True:
        if (
            stream.kind == "call"
            and stream.peer is not None
            and stream.peer.answered
            and (unit_id is None or current_call(entry).unit is not None)
        ):
            break
        if asyncio.get_running_loop().time() >= deadline:
            raise _station_error()
        await asyncio.sleep(0.1)
        current_call(entry, call.call_id, unit_id)
    call = current_call(entry, call.call_id, unit_id)
    if stream.ring_id != call.call_id:
        raise invalid("call_not_current")
    if call.state == "answered" and not stream.answered:
        # Somebody talks to the visitor at the station or in its app.
        raise invalid("station_in_call")
    return stream, call


def _station_error():
    return HomeAssistantError(
        translation_domain=DOMAIN, translation_key="call_action_failed"
    )


async def accept(stream):
    """Accept the ring the stream holds, or say that it failed."""
    try:
        await stream.accept_call()
    except StationError:
        raise _station_error() from None


async def answer(entry, call_id=None, unit_id=None):
    """Accept the ring; the card or another viewer then joins its sound."""
    stream, _ = await held_call(entry, call_id, unit_id)
    await accept(stream)
    stream.wanted_offer_id = stream.offer_id


async def hang_up(entry, call_id=None, unit_id=None):
    """End the answered call, or turn down the ring.

    A ring turned down goes on at the station until it ends there.
    """
    call = current_call(entry, call_id, unit_id)
    stream = entry.runtime_data.door_stream
    if (
        stream is None
        or stream.kind not in ("waiting", "call")
        or stream.ring_id != call.call_id
        or (unit_id is not None and call.unit != unit_id)
    ):
        raise invalid("call_not_current")
    try:
        await stream.end_ring()
    except StationError:
        raise _station_error() from None


async def reply(hass, entry, message, call_id=None, unit_id=None, **voice):
    """Accept the ring, say one sentence at the entrance and hang up.

    Everything that can fail without the call is done before: a sentence that
    cannot be made leaves the call ringing. An accepted call is always ended.
    """
    lock = entry.runtime_data.call_lock
    if lock.locked():
        raise invalid("call_reply_busy")
    async with lock:
        stream, call = await held_call(entry, call_id, unit_id)
        _free(stream)
        frames = await make_speech(hass, entry, message, **voice)
        # Making the sentence took a moment: the visitor may have left, or
        # somebody answered meanwhile.
        stream, call = await held_call(entry, call.call_id, unit_id)
        _free(stream)
        peer, offer_id = stream.peer, stream.offer_id

        def running():
            return (
                stream.peer is peer
                and stream.offer_id == offer_id
                and stream.ring_id == call.call_id
                and stream.owns_call
            )

        try:
            await accept(stream)
            seconds = await speak(peer.bridge, frames, running)
            played = running()
        finally:
            if running():
                try:
                    await stream.end_call(offer_id)
                except StationError as err:
                    _LOGGER.debug("The replied call was already ending: %s", err)
        return {
            "call_id": call.call_id,
            "played": played,
            "duration": round(seconds, 1),
        }


def _free(stream):
    """A call somebody talks or listens in is left alone."""
    if stream.answered or stream.legs.items:
        raise invalid("call_reply_busy")
