"""A browser without microphone permission names no usable address."""

import asyncio

from custom_components.bticino_c3x2 import door_rtc, talk

LOCAL = "a=candidate:1 1 udp 2113937151 3f6a1b2c-1111-4222-8333-444455556666.local 50000 typ host"


def test_open_offer_drops_only_unresolvable_addresses():
    host = "a=candidate:2 1 udp 2113937151 192.0.2.7 50000 typ host"
    media = "m=audio 9 UDP/TLS/RTP/SAVPF 0"
    sdp = f"v=0\r\n{media}\r\n{LOCAL}\r\n{host}\r\na=end-of-candidates\r\n"
    assert talk.open_offer(sdp).split("\r\n") == [
        "v=0",
        "m=audio 9 UDP/TLS/RTP/SAVPF 0",
        host,
        "",
    ]


def test_leg_connects_to_a_browser_naming_only_a_local_address():
    async def exercise():
        legs = talk.Legs()
        peer = door_rtc.Receiver("127.0.0.1", "127.0.0.1", lambda _: None)
        browser = door_rtc.new_peer()
        browser.addTransceiver("audio", direction="sendrecv")
        await browser.setLocalDescription(await browser.createOffer())
        lines = [
            line
            for line in browser.localDescription.sdp.split("\r\n")
            if not line.startswith("a=candidate")
        ]
        lines.insert(lines.index("a=end-of-candidates"), LOCAL)
        try:
            ident, answer = await legs.open(door_rtc, peer, "\r\n".join(lines))
            assert "a=candidate:" in answer
            await browser.setRemoteDescription(
                door_rtc.RTCSessionDescription(answer, "answer")
            )
            leg = legs.items[ident]
            async with asyncio.timeout(10):
                while leg.pc.connectionState != "connected":
                    await asyncio.sleep(0.05)
            assert browser.connectionState == "connected"
            assert ident in legs.items
        finally:
            await legs.close()
            await browser.close()
            await peer.close()

    asyncio.run(exercise())


def test_leg_that_never_connects_is_given_up(monkeypatch):
    monkeypatch.setattr(talk, "CONNECT_SECONDS", 0.2)

    async def exercise():
        legs = talk.Legs()
        peer = door_rtc.Receiver("127.0.0.1", "127.0.0.1", lambda _: None)
        browser = door_rtc.new_peer()
        browser.addTransceiver("audio", direction="sendrecv")
        await browser.setLocalDescription(await browser.createOffer())
        lines = [
            line
            for line in browser.localDescription.sdp.split("\r\n")
            if not line.startswith("a=candidate")
        ]
        home = asyncio.create_task(asyncio.sleep(30))
        try:
            ident, _ = await legs.open(door_rtc, peer, "\r\n".join(lines))
            legs.items[ident].home_task = home
            await asyncio.sleep(0.6)
            assert ident not in legs.items
            assert home.cancelled() or home.cancelling()
        finally:
            home.cancel()
            await legs.close()
            await browser.close()
            await peer.close()

    asyncio.run(exercise())


def test_a_call_answered_in_a_browser_ends_after_its_last_browser_left(monkeypatch):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock

    from custom_components.bticino_c3x2 import door_stream
    from custom_components.bticino_c3x2.talk import Legs

    monkeypatch.setattr(door_stream, "ORPHAN_SECONDS", 0.05)

    class FakeLeg:
        on_close = None
        speaking = False

        async def close(self):
            pass

    async def run(rejoin, browser):
        stream = object.__new__(door_stream.DoorStream)
        stream.legs = Legs()
        stream.legs.on_empty = stream._legs_left
        stream.offer_id = "o1"
        stream.browser_offer_id = "o1" if browser else None
        stream.kind = "call"
        stream.session = NS(active=True, local_pickup=True)
        stream.orphan = None
        stream.end_call = AsyncMock()
        stream.legs.items = {"a": FakeLeg(), "b": FakeLeg()}
        await stream.legs.close("a")
        assert stream.orphan is None
        await stream.legs.close("b")
        if rejoin:
            stream.legs.items["c"] = FakeLeg()
        await asyncio.sleep(0.1)
        return stream.end_call.await_args_list

    from unittest.mock import call

    assert asyncio.run(run(rejoin=False, browser=True)) == [call("o1")]
    # A browser that returns in time keeps the call.
    assert asyncio.run(run(rejoin=True, browser=True)) == []
    # A call answered without a browser is not the browser's to end.
    assert asyncio.run(run(rejoin=False, browser=False)) == []


def test_a_browser_answer_arms_the_end_and_a_new_call_disarms_it(monkeypatch):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock

    from custom_components.bticino_c3x2 import door_stream
    from custom_components.bticino_c3x2.talk import Legs

    monkeypatch.setattr(door_stream, "ORPHAN_SECONDS", 0.05)

    class FakeLeg:
        on_close = None
        speaking = False

        async def close(self):
            pass

    async def run(kind, new_call):
        stream = object.__new__(door_stream.DoorStream)
        stream.legs = Legs()
        stream.legs.on_empty = stream._legs_left

        async def open_leg(*_args):
            stream.legs.items["a"] = FakeLeg()
            return "a", "answer"

        stream.legs.open = open_leg
        stream.rtc = None
        stream.learning = False
        stream.kind = kind
        stream.offer_id = "o1"
        stream.browser_offer_id = None
        stream.wanted_offer_id = None
        stream.orphan = None
        stream.session = NS(active=True, local_pickup=True, accept=AsyncMock())
        stream.peer = NS(answered=True)
        stream.task = object()
        stream._answered = lambda: None
        stream.end_call = AsyncMock()
        assert await stream._native_talk("sdp", "o1") == ("a", "answer")
        if new_call:
            # The next call starts with nothing a browser answered.
            stream.diagnostic_feed, stream.listeners = None, ()
            stream._set(None)
            stream.offer_id = "o1"
            stream.kind = kind
        await stream.legs.close("a")
        await asyncio.sleep(0.1)
        return stream.end_call.await_args_list

    from unittest.mock import call

    assert asyncio.run(run("call", new_call=False)) == [call("o1")]
    # A view answered in a browser is not a call to end.
    assert asyncio.run(run("view", new_call=False)) == []
    assert asyncio.run(run("call", new_call=True)) == []
