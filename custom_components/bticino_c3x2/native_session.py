"""One locally authenticated AM session over agent HTTP and scoped SSE.

The station's call service keeps its own call and media transitions. HA
negotiates the role returned for that owner and publishes no global signal.
A ring's offer is answered at once; accepting the call is a separate step.
"""

import asyncio
import re
from contextlib import aclosing, contextmanager, suppress

from .agent_client import LOCAL_SDP_MAX, LocalSessionOwner, ice_valid
from .api import StationError
from .bus_frames import (
    ENTRANCE_CALLER,
    IDLE_STATUS,
    floor_release,
    unit_address_valid,
)
from .door_session import CALL, AgentBroker
from .media_sdp import validate_station_offer
from .tasks import finish

SETUP_SECONDS = 10
ACCEPT_SECONDS = 10
# How long a view waits for the end of the one before it to settle.
BUSY_SECONDS = 8
# The agent asks the station one question at a time: a settings poll that runs
# just then answers a view with "bus_unavailable".
BUSY = ("station_busy", "session_busy", "native_session_busy", "bus_unavailable")


class MediaError(StationError):
    """The failed media operation and a code, without any signalling data."""

    def __init__(self, stage, reason):
        super().__init__(reason)
        self.stage = stage


@contextmanager
def _operation(stage):
    try:
        yield
    except MediaError:
        raise
    except StationError as err:
        reason = str(err)
        if reason == "invalid_request":
            reason = {
                "reserve": "reservation_rejected",
                "send_offer": "offer_rejected",
                "send_answer": "answer_rejected",
                "send_ice": "ice_rejected",
            }.get(stage, reason)
        raise MediaError(stage, reason) from None
    except TimeoutError:
        raise MediaError(stage, "timeout") from None
    except ValueError:
        raise MediaError(stage, "invalid_media_data") from None
    except ImportError:
        raise MediaError(stage, "media_dependency") from None
    except Exception:  # noqa: BLE001 - errors can include SDP and IP addresses
        raise MediaError(stage, "operation_failed") from None


class NativeSession:
    """Negotiate the call's role, then accept only this owner's call."""

    def __init__(
        self,
        client,
        peer,
        module_id,
        *,
        call_id=None,
        home_call=False,
        tvcc=False,
        entrance=None,
        modules=None,
        on_answer=None,
        on_offer=None,
        on_ready=None,
    ):
        self.client = client
        self.peer = peer
        self.module_id = module_id
        # The outdoor unit: given for a view, named by the agent for a ring.
        # modules maps a unit's address to its module id, for a ring whose
        # unit is not known before its caller frame.
        self.entrance = entrance
        self.modules = modules or {}
        if call_id is None and not home_call and not unit_address_valid(entrance):
            raise ValueError("a view needs its outdoor unit")
        self.call_id = call_id
        self.home_call = home_call
        self.tvcc = tvcc
        self.on_answer = on_answer
        self.on_offer = on_offer
        self.on_ready = on_ready
        self.owner = None
        self.active = True
        self.local_pickup = False
        self.accept_requested = False
        self.confirmation = asyncio.Event()
        self.media_ready = asyncio.Event()
        self._subscribed = asyncio.Event()
        self._replay_end = 0
        self._remote_offer_ready = asyncio.Event()
        self._answer_applied = asyncio.Event()
        self._remote_offer = None
        self._stopped = asyncio.Event()
        self._accept_lock = asyncio.Lock()
        self._started = False
        self._offered = False
        self._answered = False
        self._confirmed = False
        self._close_task = None

    def check_active(self):
        if not self.active or self._stopped.is_set() or self.owner is None:
            raise StationError("no_call")

    async def _open(self):
        if self.call_id is not None:
            await self._wait_caller()
        clock = asyncio.get_running_loop().time
        deadline = clock() + BUSY_SECONDS
        while True:
            try:
                await self._open_once()
                break
            except StationError as err:
                # A view reopened right after its end finds the station, the
                # agent or the call service still busy with it for a moment.
                if (
                    self.call_id is not None
                    or self.home_call
                    or str(err) not in BUSY
                    or clock() >= deadline
                ):
                    raise
            await asyncio.sleep(0.3)
        self.check_active()
        expected = "answerer" if self.call_id is not None else "offerer"
        if not isinstance(self.owner, LocalSessionOwner) or self.owner.role != expected:
            raise StationError("invalid_response")

    async def _open_once(self):
        # A cancelled HTTP request may already have reserved the native owner.
        # Retain its result so finally can close that exact owner, not a successor.
        opening = asyncio.create_task(
            self.client.open_local_session(
                self.module_id or self.modules.get(self.entrance),
                entrance=self.entrance,
                call_id=self.call_id,
                **({"home_call": True} if self.home_call else {}),
                **({"tvcc": True} if self.tvcc else {}),
            )
        )
        cancelled = False
        while True:
            try:
                self.owner = await asyncio.shield(opening)
                break
            except asyncio.CancelledError:
                if opening.cancelled():
                    raise
                cancelled = True
            except StationError:
                # Closed while the station answered busy: no further attempt.
                if cancelled:
                    raise asyncio.CancelledError from None
                raise
        if cancelled:
            raise asyncio.CancelledError

    async def _wait_caller(self):
        match = (
            re.fullmatch(r"([a-f0-9]{32})-([1-9][0-9]{0,19})", self.call_id)
            if isinstance(self.call_id, str)
            else None
        )
        if match is None:
            raise StationError("no_call")
        broker = AgentBroker(self.client, int(match[2]), match[1])
        generation = None
        caller = None
        try:
            async with asyncio.timeout(SETUP_SECONDS):
                while True:
                    topic, data = await broker.event()
                    if topic == CALL:
                        if generation is not None and data["generation"] != generation:
                            raise StationError("no_call")
                        if data.get("call_id") is not None:
                            if data["call_id"] != self.call_id:
                                raise StationError("no_call")
                            generation = data["generation"]
                        if data.get("ended"):
                            raise StationError("no_call")
                        if data.get("ready") is True:
                            entrance = data.get("entrance")
                            if (
                                generation is None
                                or not unit_address_valid(entrance)
                                or caller not in (None, entrance)
                                or self.entrance not in (None, entrance)
                            ):
                                raise StationError("no_call")
                            self.entrance = entrance
                            return
                    elif topic == "mqttlcm":
                        frame = data.get("params", {}).get("rawFrame", "")
                        if not isinstance(frame, str):
                            continue
                        if frame == IDLE_STATUS:
                            raise StationError("no_call")
                        if frame.startswith("*8*9#") and not floor_release(frame):
                            # One ring has one caller, an outdoor unit.
                            named = ENTRANCE_CALLER.fullmatch(frame)
                            if named is None or caller not in (None, named[1]):
                                raise StationError("no_call")
                            caller = named[1]
        finally:
            await broker.close()

    async def run(self):
        if self._started:
            raise StationError("no_call")
        self._started = True
        tasks = []
        prepared = None
        try:
            # Only prepare local SDP/ICE while reserving the entrance. The
            # offer stays private until the owner and event replay are valid.
            if self.call_id is None and not self.home_call and not self.tvcc:
                prepared = asyncio.create_task(self.peer.offer())
                tasks.append(prepared)
            with _operation("reserve"):
                await self._open()
            reading = asyncio.create_task(self._events())
            offering = asyncio.create_task(self._negotiate(prepared))
            stopping = asyncio.create_task(self._stopped.wait())
            running = (reading, offering, stopping)
            tasks.extend(running)
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            if reading in done:
                reading.result()
                return
            if stopping in done:
                return
            if offering in done:
                offering.result()
                done, _ = await asyncio.wait(
                    (reading, stopping), return_when=asyncio.FIRST_COMPLETED
                )
            if reading in done:
                reading.result()
        finally:
            self.active = False
            self.confirmation.set()
            self._subscribed.set()

            async def release():
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await self.close()

            await finish(asyncio.create_task(release()))

    async def _negotiate(self, prepared):
        with _operation("subscribe"):
            async with asyncio.timeout(SETUP_SECONDS):
                await self._subscribed.wait()
        self.check_active()
        if self.owner.role == "answerer":
            with _operation("receive_offer"):
                async with asyncio.timeout(SETUP_SECONDS):
                    await self._remote_offer_ready.wait()
            self.check_active()
            with _operation("prepare_answer"):
                description, candidates = await self.peer.accept(self._remote_offer)
        else:
            with _operation("prepare_offer"):
                description, candidates = await (
                    prepared if prepared is not None else self.peer.offer()
                )
        self.check_active()
        with _operation("advertise"):
            description, candidates = self.peer.advertise(
                description, candidates, self.owner.ha_address
            )
        if self.owner.role == "answerer":
            # A ring's picture is negotiated before anyone accepts the call.
            with _operation("send_answer"):
                await self.client.local_answer(self.owner, description["sdp"])
            self.check_active()
            self._answered = True
            self._answer_applied.set()
        else:
            self._offered = True  # An answer may arrive during the POST.
            with _operation("send_offer"):
                await self.client.local_offer(self.owner, description["sdp"])
            with _operation("receive_answer"):
                async with asyncio.timeout(SETUP_SECONDS):
                    await self._answer_applied.wait()
        for candidate in candidates:
            self.check_active()
            with _operation("send_ice"):
                await self.client.local_ice(self.owner, candidate, 0)
        if self.owner.role == "answerer" and self.on_offer:
            self.on_offer()

    async def _events(self):
        try:
            with _operation("subscribe"):
                try:
                    await self._read_events()
                except StationError as err:
                    # Re-read the same reservation once, from its original cursor.
                    # Never skip a gap, replay an incoming call or re-send an offer.
                    if (
                        isinstance(err, MediaError)
                        or self.owner.role != "offerer"
                        or self._subscribed.is_set()
                        or self._offered
                        or not self.active
                        or str(err) not in ("event_gap", "cannot_connect")
                    ):
                        raise
                    await self._read_events()
        finally:
            self.active = False
            self._subscribed.set()
            self.confirmation.set()

    async def _read_events(self):
        owner = self.owner
        cursor = owner.cursor
        cutoff = None
        async with aclosing(self.client.events(cursor)) as events:
            async for number, kind, data in events:
                if not isinstance(data, dict):
                    raise StationError("invalid_response")
                if kind == "ready":
                    last = data.get("last")
                    if cutoff is not None or type(last) is not int:
                        raise StationError("invalid_response")
                    if data.get("broker") is not True:
                        raise StationError("broker_disconnected")
                    if data.get("epoch") != owner.epoch:
                        raise StationError("event_epoch_changed")
                    if last < max(cursor, self._replay_end):
                        raise StationError("event_gap")
                    cutoff = self._replay_end = last
                    if cursor == cutoff:
                        self._subscribed.set()
                    continue
                if kind == "link":
                    raise StationError("broker_disconnected")
                if cutoff is None or type(number) is not int or number != cursor + 1:
                    raise StationError("event_gap")
                cursor = number
                if kind == "local_rtc" and data.get("owner_id") == owner.owner_id:
                    if type(data.get("generation")) is not int or not owner.matches(
                        data
                    ):
                        raise StationError("owner_changed")
                    with _operation("station_report"):
                        if not await self._event(data):
                            return
                if cursor >= cutoff:
                    self._subscribed.set()
        raise StationError("cannot_connect")

    async def _event(self, data):
        self.check_active()
        event = data.get("event")
        if event == "offer":
            sdp = data.get("sdp")
            if (
                self.owner.role != "answerer"
                or self._offered
                or not isinstance(sdp, str)
                or not 1 <= len(sdp.encode()) <= LOCAL_SDP_MAX
            ):
                raise StationError("invalid_response")
            try:
                validate_station_offer(sdp)
            except ValueError as err:
                raise StationError("invalid_response") from err
            # Store only until initial replay has drained. An ended/foreign
            # generation later in that replay must prevent sending an answer.
            self._remote_offer = sdp
            self._offered = True
            self._remote_offer_ready.set()
        elif event == "answer":
            sdp = data.get("sdp")
            if (
                self.owner.role != "offerer"
                or not self._offered
                or self._answered
                or not isinstance(sdp, str)
                or not 1 <= len(sdp.encode()) <= LOCAL_SDP_MAX
            ):
                raise StationError("invalid_response")
            with _operation("apply_answer"):
                if self.home_call:
                    await self.peer.answer(sdp, audio_required=True)
                    self.peer.speak()
                else:
                    await self.peer.answer(sdp)
            self.check_active()
            self._answered = True
            self._answer_applied.set()
        elif event == "ice":
            candidate, mline = data.get("candidate"), data.get("mline")
            if (not self._offered and self.owner.role != "answerer") or not ice_valid(
                candidate, mline
            ):
                raise StationError("invalid_response")
            if mline == 0:
                with _operation("apply_ice"):
                    await self.peer.candidate(candidate)
        elif event == "ready":
            if not self.media_ready.is_set():
                self.media_ready.set()
                if self.on_ready:
                    self.on_ready()
        elif event == "accepted":
            if not self.accept_requested or not self._answered:
                raise StationError("station_busy")
            self._confirmed = True
            self.confirmation.set()
        elif event == "ended":
            return False
        elif event == "failed":
            error = data.get("error")
            raise StationError(
                error
                if isinstance(error, str) and re.fullmatch(r"[a-z_]{1,64}", error)
                else "video_unavailable"
            )
        else:
            raise StationError("invalid_response")
        return True

    async def accept(self, *, keep=False):
        """Accept once. With ``keep`` a refusal leaves the picture running."""
        async with self._accept_lock:
            self.check_active()
            if not self._answered or not self.peer.answered:
                raise StationError("no_call")
            if self.local_pickup:
                return
            if self.accept_requested:
                raise StationError("accept_unconfirmed")
            self.accept_requested = True
            try:
                await self.client.accept_local_session(self.owner)
                self.check_active()
                # This sends silence until a separately authorized browser
                # microphone action supplies audio to Receiver.bridge.
                self.peer.speak()
                async with asyncio.timeout(ACCEPT_SECONDS):
                    await self.confirmation.wait()
                self.check_active()
                if not self._confirmed:
                    raise StationError("accept_unconfirmed")
                self.local_pickup = True
                if self.on_answer:
                    self.on_answer()
            except TimeoutError:
                if not keep:
                    await self.close()
                raise StationError("accept_unconfirmed") from None
            except BaseException:
                if not keep:
                    await self.close()
                raise

    async def close(self):
        self.active = False
        self.local_pickup = False
        self._stopped.set()
        self.confirmation.set()
        self._subscribed.set()
        if self.owner is None:
            return
        if self._close_task is None:

            async def release():
                with suppress(StationError):
                    await self.client.close_local_session(self.owner)

            self._close_task = asyncio.create_task(release())
        await finish(self._close_task)
