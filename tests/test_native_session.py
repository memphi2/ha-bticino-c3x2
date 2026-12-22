"""Call roles over authenticated commands and generation-bound events."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace

import agent_tls
import aiohttp
import pytest
from aiohttp import web
from test_door_stream import Station
from test_media_sdp import STATION_OFFER

from custom_components.bticino_c3x2 import native_session
from custom_components.bticino_c3x2.agent_client import (
    ORIGINAL_AM,
    ORIGINAL_AM_RTC,
    AgentClient,
    LocalSessionOwner,
    local_rtc_available,
    local_rtc_selected,
)
from custom_components.bticino_c3x2.api import StationError
from custom_components.bticino_c3x2.native_session import NativeSession

EPOCH = "a" * 32
MODULE = "445566-0000-000000000001"
OWNER = {
    "owner_id": "b" * 32,
    "epoch": EPOCH,
    "generation": 7,
    "cursor": 0,
    "backend": ORIGINAL_AM,
    "role": "offerer",
    "ha_address": "192.0.2.10",
}


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.001)


class LocalAgent(Station):
    """An event journal shared by preflight and independent media subscriptions."""

    def __init__(self):
        super().__init__()
        self.journal = []
        self.subscribers = set()
        self.subscriptions = []
        self.requests = []
        self.generation = 0
        self.owner = None
        self.auto_accept = False
        self.opening = None
        self.offer_handler = None
        self.answer_handler = None
        self.open_handler = None
        self.open_error = None

    async def capabilities(self):
        return {
            "api": 1,
            "local_rtc_backend": ORIGINAL_AM,
            "features": [ORIGINAL_AM_RTC],
        }

    def record(self, kind, data):
        item = len(self.journal) + 1, kind, data
        self.journal.append(item)
        for queue in tuple(self.subscribers):
            queue.put_nowait(item)
        return item[0]

    def rtc(self, event, *, owner=None, **fields):
        owner = owner or self.owner
        return self.record(
            "local_rtc",
            {"owner_id": owner.owner_id, **owner.scope(), "event": event, **fields},
        )

    async def events(self, after=None):
        queue = asyncio.Queue()
        self.subscribers.add(queue)
        self.subscriptions.append(after)
        replay = [item for item in self.journal if item[0] > (after or 0)]
        try:
            yield (
                None,
                "ready",
                {
                    "epoch": EPOCH,
                    "broker": True,
                    "last": len(self.journal),
                },
            )
            for item in replay:
                yield item
            while (item := await queue.get()) is not None:
                yield item
        finally:
            self.subscribers.discard(queue)

    async def open_local_session(self, module_id, *, entrance="20", call_id=None):
        self.requests.append(("open", module_id, entrance, call_id))
        if self.opening is not None:
            await self.opening.wait()
        if self.open_error:
            raise StationError(self.open_error)
        self.generation += 1
        self.owner = LocalSessionOwner(
            f"{self.generation:032x}",
            EPOCH,
            self.generation,
            len(self.journal),
            "answerer" if call_id is not None else "offerer",
            OWNER["ha_address"],
        )
        if self.open_handler:
            await self.open_handler(self.owner)
        elif self.owner.role == "answerer":
            self.rtc("ice", candidate="early ICE", mline=0)
            self.rtc("offer", sdp=STATION_OFFER)
        return self.owner

    async def local_offer(self, owner, sdp):
        self.requests.append(("offer", owner, sdp))
        if self.offer_handler:
            await self.offer_handler(owner, sdp)
        else:
            self.rtc("ice", candidate="early ICE", mline=0)
            self.rtc("answer", sdp="station SDP")

    async def local_ice(self, owner, candidate, mline=0):
        self.requests.append(("ice", owner, candidate, mline))

    async def local_answer(self, owner, sdp):
        self.requests.append(("answer", owner, sdp))
        if self.answer_handler:
            await self.answer_handler(owner, sdp)

    async def accept_local_session(self, owner):
        self.requests.append(("accept", owner))
        if self.auto_accept:
            self.rtc("accepted", owner=owner)

    async def close_local_session(self, owner):
        self.requests.append(("close", owner))


class Peer:
    def __init__(self, client):
        self.client = client
        self.answered = False
        self.events = []
        self.closed = False

    def advertise(self, description, candidates, address):
        assert address == OWNER["ha_address"]
        return description, candidates

    async def offer(self):
        self.events.append("offer")
        return {"type": "offer", "sdp": "HA SDP"}, ["local ICE"]

    async def answer(self, sdp):
        self.events.append(("answer", sdp))
        self.answered = True

    async def accept(self, sdp):
        self.events.append(("accept", sdp))
        self.answered = True
        return {"type": "answer", "sdp": "HA answer"}, ["local ICE"]

    async def candidate(self, candidate):
        self.events.append(("ice", candidate))

    def speak(self):
        assert any(request[0] == "accept" for request in self.client.requests)
        self.events.append("speak")

    async def close(self):
        self.closed = True


async def start(client=None, *, call_id=None):
    client = client or LocalAgent()
    peer = Peer(client)
    session = NativeSession(
        client, peer, MODULE, call_id=call_id, entrance=None if call_id else "20"
    )
    task = asyncio.create_task(session.run())
    # A ring's offer and a view are both answered at once.
    await until(
        lambda: (
            (session._remote_offer_ready.is_set() if call_id else peer.answered)
            or task.done()
        )
    )
    if task.done():
        task.result()
    return client, peer, session, task


async def stop(session, task):
    await session.close()
    await task


def test_client_authenticates_every_command_and_keeps_owner_scope():
    async def exercise():
        seen = []

        async def route(request):
            seen.append((request.path, request.headers, await request.json()))
            if request.path.endswith(("/local-sessions", "/local-session")):
                return web.json_response(
                    {
                        **OWNER,
                        "role": "answerer"
                        if request.path.endswith("/local-session")
                        else "offerer",
                    }
                )
            return web.json_response({"ok": True})

        app = web.Application()
        app.router.add_post("/api/v1/{tail:.*}", route)
        async with agent_tls.tls_server(app) as server, aiohttp.ClientSession() as http:
            client = AgentClient(
                http,
                "127.0.0.1",
                "agent-secret",
                tls=agent_tls.tls_context(agent_tls.KEY),
                port=server.port,
            )
            owner = await client.open_local_session(MODULE, entrance="20")
            await client.local_offer(owner, "v=0\r\n")
            await client.local_ice(owner, "candidate:host", 1)
            await client.accept_local_session(owner)
            await client.close_local_session(owner)
            call_id = f"{EPOCH}-12"
            incoming = await client.open_local_session(
                MODULE, entrance="20", call_id=call_id
            )
            assert incoming.role == "answerer"
            await client.local_answer(incoming, "v=0\r\n")
            await client.close_local_session(incoming)
        assert [item[0] for item in seen] == [
            "/api/v1/local-sessions",
            *[
                f"/api/v1/local-sessions/{owner.owner_id}/{op}"
                for op in ("offer", "ice", "accept", "close")
            ],
            f"/api/v1/calls/{call_id}/local-session",
            f"/api/v1/local-sessions/{incoming.owner_id}/answer",
            f"/api/v1/local-sessions/{incoming.owner_id}/close",
        ]
        assert all(item[1]["Authorization"] == "Bearer agent-secret" for item in seen)
        assert all("X-Maintenance-Token" not in item[1] for item in seen)
        assert seen[0][2] == {
            "backend": ORIGINAL_AM,
            "mode": "view",
            "entrance": "20",
            "module_id": MODULE,
        }
        assert seen[5][2] == {
            "backend": ORIGINAL_AM,
            "entrance": "20",
            "module_id": MODULE,
        }
        assert seen[1][2] == {**owner.scope(), "sdp": "v=0\r\n"}
        assert seen[2][2] == {
            **owner.scope(),
            "candidate": "candidate:host",
            "mline": 1,
        }
        assert seen[3][2] == seen[4][2] == owner.scope()
        assert seen[6][2] == {**incoming.scope(), "sdp": "v=0\r\n"}

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "field,value",
    [
        ("owner_id", "bad"),
        ("epoch", "../foreign"),
        ("generation", True),
        ("generation", 0),
        ("cursor", -1),
        ("cursor", True),
        ("cursor", 2**64),
        ("backend", "unknown"),
        ("backend", None),
        ("role", "station"),
        ("role", None),
        ("ha_address", "192.0.2.1\r\na=invalid"),
        ("ha_address", "::1"),
        ("ha_address", None),
        ("ha_address", "0.0.0.0"),
        ("ha_address", "239.1.1.1"),
        ("ha_address", "255.255.255.255"),
    ],
)
def test_invalid_owner_reply_is_rejected(field, value):
    with pytest.raises(StationError, match="invalid_response"):
        LocalSessionOwner.parse({**OWNER, field: value})


@pytest.mark.parametrize(
    "candidate,mline",
    [
        ("", 0),
        ("a\nb", 0),
        ("a\0b", 0),
        ("ä", 0),
        ("x" * 2049, 0),
        ("candidate", True),
        ("candidate", 2),
    ],
)
def test_invalid_ice_never_reaches_transport(candidate, mline):
    client = AgentClient(
        SimpleNamespace(),
        "local.invalid",
        "secret",
        tls=agent_tls.tls_context(agent_tls.KEY),
    )
    with pytest.raises(ValueError):
        asyncio.run(client.local_ice(LocalSessionOwner.parse(OWNER), candidate, mline))


def test_owned_sdp_early_ice_and_acceptance_once():
    async def exercise():
        client, peer, session, task = await start()
        try:
            assert peer.events == [
                "offer",
                ("ice", "early ICE"),
                ("answer", "station SDP"),
            ]
            assert client.subscriptions == [0]
            assert not client.effects
            client.rtc("ready")
            await until(session.media_ready.is_set)
            assert not session.local_pickup and not session.confirmation.is_set()
            first = asyncio.create_task(session.accept())
            second = asyncio.create_task(session.accept())
            await until(lambda: "speak" in peer.events)
            assert not first.done() and not second.done()
            retired = LocalSessionOwner("f" * 32, EPOCH, 99, 0)
            client.rtc("accepted", owner=retired)
            await asyncio.sleep(0)
            assert not session.local_pickup
            client.rtc("accepted")
            await asyncio.gather(first, second)
            assert session.local_pickup and session.confirmation.is_set()
            assert peer.events.count("speak") == 1
            assert len([r for r in client.requests if r[0] == "accept"]) == 1
        finally:
            await stop(session, task)
        await session.close()
        assert len([r for r in client.requests if r[0] == "close"]) == 1
        assert not client.subscribers

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "failure", ["epoch", "generation", "gap", "disconnect", "unsolicited_accept"]
)
def test_changed_identity_or_transport_retires_only_owned_session(failure):
    async def exercise():
        client, _, session, task = await start()
        owner = session.owner
        if failure in ("epoch", "generation"):
            changed = LocalSessionOwner(
                owner.owner_id,
                "f" * 32 if failure == "epoch" else owner.epoch,
                999 if failure == "generation" else owner.generation,
                owner.cursor,
            )
            client.rtc("accepted", owner=changed)
        elif failure == "gap":
            for queue in client.subscribers:
                queue.put_nowait((len(client.journal) + 2, "frame", {}))
        elif failure == "disconnect":
            for queue in client.subscribers:
                queue.put_nowait(None)
        else:
            client.rtc("accepted")
        with pytest.raises(StationError):
            await task
        assert not session.active and not session.local_pickup
        assert client.requests[-1] == ("close", owner)
        assert not client.subscribers and not client.effects

    asyncio.run(exercise())


def test_accept_timeout_closes_owner_without_repeating_request(monkeypatch):
    monkeypatch.setattr(native_session, "ACCEPT_SECONDS", 0.02)

    async def exercise():
        client, peer, session, task = await start()
        with pytest.raises(StationError, match="accept_unconfirmed"):
            await session.accept()
        await task
        assert [r[0] for r in client.requests].count("accept") == 1
        assert peer.events.count("speak") == 1
        assert (
            not session.active and not session.local_pickup and not client.subscribers
        )

    asyncio.run(exercise())


def test_repeated_cancel_during_open_still_releases_allocated_owner():
    async def exercise():
        client = LocalAgent()
        client.opening = asyncio.Event()
        session = NativeSession(client, Peer(client), MODULE, entrance="20")
        task = asyncio.create_task(session.run())
        await until(lambda: bool(client.requests))
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        client.opening.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert session.owner is not None
        assert client.requests == [
            ("open", MODULE, "20", None),
            ("close", session.owner),
        ]
        assert not client.subscribers

    asyncio.run(exercise())


def test_a_view_closed_while_the_station_answers_busy_is_not_opened_again():
    async def exercise():
        client = LocalAgent()
        client.opening = asyncio.Event()
        client.open_error = "station_busy"
        session = NativeSession(client, Peer(client), MODULE, entrance="20")
        task = asyncio.create_task(session.run())
        await until(lambda: bool(client.requests))
        task.cancel()
        await asyncio.sleep(0)
        client.opening.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert client.requests == [("open", MODULE, "20", None)]

    asyncio.run(exercise())


def test_a_view_waits_while_the_agent_asks_the_station_something_else():
    async def exercise():
        client = LocalAgent()
        client.open_error = "bus_unavailable"
        session = NativeSession(client, Peer(client), MODULE, entrance="20")
        task = asyncio.create_task(session.run())
        await until(lambda: len(client.requests) > 1)
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)

    asyncio.run(exercise())


def test_ring_waits_for_exact_current_caller_before_reserving_media():
    async def exercise():
        client = LocalAgent()
        sequence = client.record("frame", {"frame": "*8*1#1#4#21*11##"})
        call_id = f"{EPOCH}-{sequence}"
        session = NativeSession(client, Peer(client), MODULE, call_id=call_id)
        task = asyncio.create_task(session.run())
        try:
            await until(lambda: bool(client.subscribers))
            assert not client.requests
            client.record(
                "call", {"generation": 12, "call_id": call_id, "recipient": "ha"}
            )
            # The floor bell, pressed and released, is no caller.
            client.record("frame", {"frame": "*8*1#13#2*11##"})
            client.record("frame", {"frame": "*8*9#13#2*11##"})
            client.record("frame", {"frame": "*8*9#1#4*20##"})
            assert not client.requests
            ready = client.record(
                "call", {"generation": 12, "ready": True, "entrance": "20"}
            )
            await until(lambda: session._remote_offer_ready.is_set())
            assert client.requests[0] == ("open", MODULE, "20", call_id)
            assert [r[0] for r in client.requests].count("open") == 1
            assert client.subscriptions == [sequence, ready]
            assert len(client.subscribers) == 1
        finally:
            await stop(session, task)

    asyncio.run(exercise())


@pytest.mark.parametrize("conflict", ["new_call", "generation", "caller", "idle"])
def test_ring_conflict_prevents_any_local_open(conflict):
    async def exercise():
        client = LocalAgent()
        sequence = client.record("frame", {"frame": "*8*1#1#4#21*11##"})
        call_id = f"{EPOCH}-{sequence}"
        client.record("call", {"generation": 12, "call_id": call_id})
        if conflict == "new_call":
            client.record("call", {"generation": 13, "call_id": f"{EPOCH}-3"})
        elif conflict == "generation":
            client.record("call", {"generation": 13, "call_id": call_id})
        else:
            client.record(
                "frame",
                {
                    "frame": "*8*9#1#4*21##"
                    if conflict == "caller"
                    else "*#8**35*0*0*0##"
                },
            )
        client.record("call", {"generation": 12, "ready": True, "entrance": "20"})
        session = NativeSession(client, Peer(client), MODULE, call_id=call_id)
        with pytest.raises(StationError):
            await session.run()
        assert not client.requests and not client.subscribers

    asyncio.run(exercise())


def test_cancel_accept_closes_reader_and_never_grants_microphone():
    async def exercise():
        client, _, session, task = await start()
        accepting = asyncio.create_task(session.accept())
        await until(lambda: session.accept_requested)
        accepting.cancel()
        with suppress(asyncio.CancelledError):
            await accepting
        await task
        assert (
            not session.local_pickup and not session.active and not client.subscribers
        )
        assert [r[0] for r in client.requests].count("close") == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "change",
    [
        {"backend": None},
        {"backend": "prototype_peer"},
        {"backend": "unknown"},
        {"role": None},
        {"role": "answerer"},
        {"role": ["offerer"]},
        {"ha_address": "invalid"},
        {},
    ],
)
def test_invalid_negotiation_releases_reserved_owner_without_sdp(change):
    async def exercise():
        seen = []

        async def route(request):
            seen.append((request.path, await request.json()))
            if request.path.endswith("/local-sessions"):
                reply = {**OWNER, **change}
                if not change:
                    del reply["ha_address"]
                return web.json_response(reply)
            return web.json_response({"ok": True})

        app = web.Application()
        app.router.add_post("/api/v1/{tail:.*}", route)
        async with agent_tls.tls_server(app) as server, aiohttp.ClientSession() as http:
            client = AgentClient(
                http,
                "127.0.0.1",
                "secret",
                tls=agent_tls.tls_context(agent_tls.KEY),
                port=server.port,
            )
            with pytest.raises(StationError, match="invalid_response"):
                await client.open_local_session(MODULE, entrance="20")
        assert [path for path, _ in seen] == [
            "/api/v1/local-sessions",
            f"/api/v1/local-sessions/{OWNER['owner_id']}/close",
        ]
        assert seen[-1][1] == {"epoch": EPOCH, "generation": OWNER["generation"]}

    asyncio.run(exercise())


def test_invalid_role_cleanup_survives_repeated_cancellation():
    async def exercise():
        closing = asyncio.Event()
        finish = asyncio.Event()
        closed = []

        async def route(request):
            if request.path.endswith("/local-sessions"):
                return web.json_response({**OWNER, "role": None})
            closing.set()
            await finish.wait()
            closed.append(await request.json())
            return web.json_response({"ok": True})

        app = web.Application()
        app.router.add_post("/api/v1/{tail:.*}", route)
        async with agent_tls.tls_server(app) as server, aiohttp.ClientSession() as http:
            client = AgentClient(
                http,
                "127.0.0.1",
                "secret",
                tls=agent_tls.tls_context(agent_tls.KEY),
                port=server.port,
            )
            opening = asyncio.create_task(
                client.open_local_session(MODULE, entrance="20")
            )
            await closing.wait()
            for _ in range(2):
                opening.cancel()
                await asyncio.sleep(0)
            assert not opening.done()
            finish.set()
            with pytest.raises(asyncio.CancelledError):
                await opening
        assert closed == [{"epoch": EPOCH, "generation": OWNER["generation"]}]

    asyncio.run(exercise())


@pytest.mark.parametrize("incoming", [False, True])
def test_client_refuses_sdp_operation_for_other_role(incoming):
    owner = LocalSessionOwner.parse(
        {**OWNER, "role": "answerer" if incoming else "offerer"}
    )
    client = AgentClient(
        SimpleNamespace(),
        "local.invalid",
        "secret",
        tls=agent_tls.tls_context(agent_tls.KEY),
    )
    operation = client.local_offer if incoming else client.local_answer
    with pytest.raises(ValueError):
        asyncio.run(operation(owner, "v=0\r\n"))


@pytest.mark.parametrize(
    "caps",
    [
        {"local_rtc_configured": True, "features": []},
        {
            "local_rtc_backend": ORIGINAL_AM,
            "local_rtc_configured": True,
            "features": [],
        },
        {"local_rtc_backend": "prototype_peer", "features": [ORIGINAL_AM_RTC]},
        {"local_rtc_backend": None, "features": [ORIGINAL_AM_RTC]},
    ],
)
def test_selected_but_unavailable_adapter_does_not_authorize_another_peer(caps):
    assert local_rtc_selected(caps)
    assert not local_rtc_available(caps)


@pytest.mark.parametrize(
    "caps",
    [
        {"features": ["local_rtc_v1"]},
        {"local_rtc_backend": "prototype_peer", "features": ["local_rtc_v1"]},
        {"features": "original_am_rtc_v1"},
    ],
)
def test_only_the_original_am_is_a_local_path(caps):
    assert not local_rtc_selected(caps)
    assert not local_rtc_available(caps)


def test_call_is_available_with_its_live_adapter():
    caps = {"local_rtc_backend": ORIGINAL_AM, "features": [ORIGINAL_AM_RTC]}
    assert local_rtc_selected(caps) and local_rtc_available(caps)


def current_ring(client):
    sequence = client.record("frame", {"frame": "*8*1#1#4#21*11##"})
    call_id = f"{EPOCH}-{sequence}"
    client.record("call", {"generation": 12, "call_id": call_id, "recipient": "ha"})
    client.record("frame", {"frame": "*8*9#1#4*20##"})
    client.record("call", {"generation": 12, "ready": True, "entrance": "20"})
    return call_id


def test_call_ring_answers_the_offer_at_once_and_accepts_separately():
    async def exercise():
        client = LocalAgent()
        offered = []
        session = NativeSession(
            client,
            Peer(client),
            MODULE,
            call_id=current_ring(client),
            on_offer=lambda: offered.append(True),
        )
        peer = session.peer
        task = asyncio.create_task(session.run())
        try:
            await until(lambda: offered)
            # The ring's media offer is answered for its picture; that
            # accepts nothing.
            assert session.owner.role == "answerer"
            assert peer.events == [
                ("ice", "early ICE"),
                ("accept", STATION_OFFER),
            ]
            assert [r[0] for r in client.requests] == ["open", "answer", "ice"]
            assert session._answered and not session.local_pickup
            client.auto_accept = True
            await session.accept()
            assert peer.events == [
                ("ice", "early ICE"),
                ("accept", STATION_OFFER),
                "speak",
            ]
            assert [r[0] for r in client.requests] == [
                "open",
                "answer",
                "ice",
                "accept",
            ]
            assert client.requests[1] == ("answer", session.owner, "HA answer")
            assert session.local_pickup and offered == [True]
            # A second accept sends nothing.
            await session.accept()
            assert [r[0] for r in client.requests].count("accept") == 1
        finally:
            await stop(session, task)
        assert not client.subscribers and not client.effects

    asyncio.run(exercise())


@pytest.mark.parametrize("ending", ["ended", "duplicate", "wrong_answer", "bad_offer"])
def test_initial_ring_replay_conflict_prevents_any_sdp_response(ending):
    async def exercise():
        client = LocalAgent()

        async def opened(owner):
            client.rtc("ice", owner=owner, candidate="early ICE", mline=0)
            client.rtc(
                "offer",
                owner=owner,
                sdp="v=0\r\n" if ending == "bad_offer" else STATION_OFFER,
            )
            if ending == "duplicate":
                client.rtc("offer", owner=owner, sdp=STATION_OFFER)
            elif ending == "wrong_answer":
                client.rtc("answer", owner=owner, sdp="answer from wrong role")
            elif ending == "ended":
                client.rtc("ended", owner=owner)

        client.open_handler = opened
        session = NativeSession(
            client, Peer(client), MODULE, call_id=current_ring(client)
        )
        if ending == "ended":
            await session.run()
        else:
            with pytest.raises(StationError, match="invalid_response"):
                await session.run()
        assert [r[0] for r in client.requests] == ["open", "close"]
        assert not session.peer.answered and not client.subscribers

    asyncio.run(exercise())


def test_call_view_does_not_send_ice_before_am_answer():
    async def exercise():
        client = LocalAgent()

        async def offered(owner, _):
            client.rtc("ice", owner=owner, candidate="early ICE", mline=0)

        client.offer_handler = offered
        session = NativeSession(client, Peer(client), MODULE, entrance="20")
        task = asyncio.create_task(session.run())
        try:
            await until(lambda: len(session.peer.events) == 2)
            assert [r[0] for r in client.requests] == ["open", "offer"]
            client.rtc("answer", sdp="station SDP")
            await until(lambda: any(r[0] == "ice" for r in client.requests))
            assert session.peer.answered
        finally:
            await stop(session, task)

    asyncio.run(exercise())


def test_call_does_not_require_a_manufacturer_inventory_identifier():
    async def exercise():
        seen = []

        async def route(request):
            seen.append(await request.json())
            return web.json_response(OWNER)

        app = web.Application()
        app.router.add_post("/api/v1/local-sessions", route)
        async with agent_tls.tls_server(app) as server, aiohttp.ClientSession() as http:
            client = AgentClient(
                http,
                "127.0.0.1",
                "secret",
                tls=agent_tls.tls_context(agent_tls.KEY),
                port=server.port,
            )
            owner = await client.open_local_session(None, entrance="20")
            assert owner.role == "offerer"
        assert seen == [{"backend": ORIGINAL_AM, "entrance": "20", "mode": "view"}]

    asyncio.run(exercise())


@pytest.mark.parametrize("unit", ["21", "20#2"])
def test_a_ring_is_opened_for_the_unit_its_caller_names(unit):
    async def exercise():
        client = LocalAgent()
        sequence = client.record("frame", {"frame": "*8*1#1#4#21*11##"})
        call_id = f"{EPOCH}-{sequence}"
        # The module of a ringing unit is looked up once its address is known.
        session = NativeSession(
            client,
            Peer(client),
            None,
            call_id=call_id,
            modules={"20": "module-20", unit: f"module-{unit}"},
        )
        task = asyncio.create_task(session.run())
        try:
            await until(lambda: bool(client.subscribers))
            client.record(
                "call", {"generation": 12, "call_id": call_id, "recipient": "ha"}
            )
            client.record("frame", {"frame": f"*8*9#1#4*{unit}##"})
            assert not client.requests
            client.record("call", {"generation": 12, "ready": True, "entrance": unit})
            await until(lambda: session._remote_offer_ready.is_set())
            assert client.requests[0] == ("open", f"module-{unit}", unit, call_id)
            assert "accept" not in [r[0] for r in client.requests]
            assert session.entrance == unit
        finally:
            await stop(session, task)

    asyncio.run(exercise())


@pytest.mark.parametrize("entrance", ["", "0", "11", "2a", "20#", "2" * 16, None, 20])
def test_a_ring_whose_caller_is_no_outdoor_unit_opens_nothing(entrance):
    async def exercise():
        client = LocalAgent()
        sequence = client.record("frame", {"frame": "*8*1#1#4#21*11##"})
        call_id = f"{EPOCH}-{sequence}"
        client.record("call", {"generation": 12, "call_id": call_id})
        client.record("call", {"generation": 12, "ready": True, "entrance": entrance})
        session = NativeSession(client, Peer(client), MODULE, call_id=call_id)
        with pytest.raises(StationError):
            await session.run()
        assert not client.requests and not client.subscribers

    asyncio.run(exercise())


def test_a_view_needs_an_outdoor_unit_and_the_client_sends_no_other():
    for refused in (None, "", "0", "11", "2", "2a", "20#", "#20", "../20", "2" * 16):
        with pytest.raises(ValueError):
            NativeSession(LocalAgent(), None, MODULE, entrance=refused)

    async def exercise():
        async with aiohttp.ClientSession() as http:
            client = AgentClient(
                http,
                "127.0.0.1",
                "secret",
                tls=agent_tls.tls_context(agent_tls.KEY),
                port=1,
            )
            for refused in (None, "", "0", "11", "2a", "20#", "../20", "2" * 16, 20):
                with pytest.raises(ValueError):
                    await client.open_local_session(MODULE, entrance=refused)
                with pytest.raises(ValueError):
                    await client.open_local_session(
                        MODULE, entrance=refused, call_id=f"{EPOCH}-1"
                    )

    asyncio.run(exercise())


def test_view_prepares_locally_but_waits_for_owner_and_subscription():
    async def exercise():
        client = LocalAgent()
        client.opening = asyncio.Event()
        allow_events = asyncio.Event()
        original_events = client.events

        async def delayed(after):
            await allow_events.wait()
            async for event in original_events(after):
                yield event

        client.events = delayed
        peer = Peer(client)
        session = NativeSession(client, peer, MODULE, entrance="20")
        task = asyncio.create_task(session.run())
        try:
            await until(lambda: peer.events == ["offer"] and client.requests)
            assert session.owner is None
            client.opening.set()
            await until(lambda: session.owner is not None)
            assert [r[0] for r in client.requests] == ["open"]
            allow_events.set()
            await until(lambda: client.requests[-1][0] == "ice")
            assert [r[0] for r in client.requests] == ["open", "offer", "ice"]
            assert peer.events.count("offer") == 1
        finally:
            client.opening.set()
            allow_events.set()
            await stop(session, task)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "failure", ["gap", "disconnect", "before_ready", "stale_cursor"]
)
def test_resync_reads_the_same_reservation_once_before_posting(failure):
    async def exercise():
        client = LocalAgent()
        subscriptions = []
        original = client.events
        client.record("frame", {})

        async def events(after):
            subscriptions.append(after)
            if len(subscriptions) == 1:
                if failure == "before_ready":
                    raise StationError("cannot_connect")
                if failure in ("gap", "disconnect"):
                    client.record("frame", {})
                    client.record("frame", {})
                yield (
                    None,
                    "ready",
                    {
                        "broker": True,
                        "epoch": EPOCH,
                        "last": 0 if failure == "stale_cursor" else 3,
                    },
                )
                if failure == "gap":
                    yield 3, "frame", {}
                return
            async for record in original(after):
                yield record

        client.events = events
        _, peer, session, task = await start(client)
        await until(lambda: client.requests[-1][0] == "ice")
        await stop(session, task)
        assert subscriptions == [1, 1]
        assert peer.events.count("offer") == 1
        assert [r[0] for r in client.requests] == ["open", "offer", "ice", "close"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("failure", "reason", "attempts"),
    [
        ("epoch", "event_epoch_changed", 1),
        ("gap", "event_gap", 2),
        ("rewind", "event_gap", 2),
        ("station_failure", "cannot_connect", 1),
        ("disconnect", "cannot_connect", 2),
        ("broker", "broker_disconnected", 1),
        ("auth", "invalid_auth", 1),
    ],
)
def test_failed_resync_never_opens_a_second_session(failure, reason, attempts):
    async def exercise():
        client = LocalAgent()

        async def events(after):
            client.subscriptions.append(after)
            if failure == "auth":
                raise StationError("invalid_auth")
            yield (
                None,
                "ready",
                {
                    "broker": failure != "broker",
                    "epoch": "f" * 32 if failure == "epoch" else EPOCH,
                    "last": 0
                    if failure == "rewind" and len(client.subscriptions) == 2
                    else 2,
                },
            )
            if failure == "station_failure":
                client.rtc("failed", error="cannot_connect")
                yield client.journal[-1]
            if failure == "gap":
                yield 2, "frame", {}

        client.events = events
        session = NativeSession(client, Peer(client), MODULE, entrance="20")
        with pytest.raises(native_session.MediaError, match=reason) as failure_info:
            await session.run()
        assert failure_info.value.stage == (
            "station_report" if failure == "station_failure" else "subscribe"
        )
        assert client.subscriptions == [0] * attempts
        assert [r[0] for r in client.requests] == ["open", "close"]

    asyncio.run(exercise())
