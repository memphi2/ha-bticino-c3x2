"""Home Assistant's client against the real agent program."""

import asyncio
from contextlib import asynccontextmanager

import agent_tls
import aiohttp
import pytest
from test_native_agent import (
    ACK,
    IDENTITY,
    MAINTENANCE,
    TOKEN,
    Agent,
    Broker,
    host_binary,
)

from custom_components.bticino_c3x2.agent_client import AgentClient
from custom_components.bticino_c3x2.api import StationError


@asynccontextmanager
async def linked(agent, token=TOKEN, maintenance=MAINTENANCE):
    async with aiohttp.ClientSession() as session:
        yield AgentClient(
            session,
            "127.0.0.1",
            token,
            tls=agent_tls.tls_context(agent_tls.KEY),
            port=agent.port,
            maintenance=maintenance,
        )


def test_client_speaks_to_the_agent(tmp_path):
    async def exercise():
        async with linked(agent) as client:
            assert (await client.health())["broker"] is True
            assert (await client.state())["identity"] == IDENTITY
            assert (await client.capabilities())["api"] == 1
            assert '"parts":"panel,video,"' in await client.status(video=True)
            assert await client.exchange("*8*19*4##") == (True, "*#*1##")
            broker.reply = None
            assert await client.frame("*8*21*4##") is None
            broker.reply = {"sender": "x"}
            assert await client.frame("*8*21*4##") is False
            with pytest.raises(StationError, match="maintenance_token_required"):
                await client.frame("*7*73#0#0*##")
            with pytest.raises(StationError, match="invalid_frame"):
                await client.frame("reboot")
            assert broker.frames() == ["*8*19*4##", "*8*21*4##", "*8*21*4##"]

            assert await client.entrance_recipient() == "app"
            await client.set_entrance_recipient("ha")
            assert await client.entrance_recipient() == "ha"
            await client.set_entrance_recipient("app")

            # No firmware program in this root: the refusal comes through.
            with pytest.raises(StationError, match="reboot_failed"):
                await client.reboot()
            assert (await client.wifi())["power_save_setting"] is True
            assert (await client.set_wifi_power_save(False)) == {
                **await client.wifi(),
                "power_save_setting": False,
            }
            await client.set_wifi_power_save(True)

            assert await client.internet_check() is False
            await client.set_internet_check(True)
            assert await client.internet_check() is True
            await client.set_internet_check(False)
            assert await client.internet_check() is False

            # The call state is asked on the bus and confirmed there.
            broker.reply = ACK
            assert await client.idle() and await client.panel(40)
            assert not await client.panel(13)
            assert await client.output("/ring-photo") == "absent\n"

            seen = []

            async def watch():
                async for event in client.events():
                    seen.append(event)
                    if len(seen) == 3:
                        return

            task = asyncio.create_task(watch())
            await asyncio.sleep(0.3)
            broker.publish(
                "mqttlcm",
                {
                    "sender": "mqttlcm",
                    "method": "mqttlcm.onRawFrame",
                    "params": {"rawFrame": "*8*1#13#2*201##"},
                },
            )
            await client.exchange("*8*19*4##")
            await asyncio.wait_for(task, 10)
            assert seen[0][1] == "ready" and seen[0][2]["broker"] is True
            assert len(bytes.fromhex(seen[0][2]["epoch"])) == 16
            assert type(seen[0][2]["last"]) is int
            assert seen[1][1:] == ("frame", {"frame": "*8*1#13#2*201##"})
            assert seen[2][1] == "request"
            assert seen[2][2].pop("at_ms") >= 0
            assert seen[2][2] == {
                "own": True,
                "panel_form": False,
                "frame": "*8*19*4##",
            }

            # Recordings arrive whole or are reported as cut short.
            token = "0" * 64
            async with client.stream("GET", f"/recordings/7-avi-{token}/video") as body:
                assert len(await body.read()) == 15 + 200000
            with pytest.raises(StationError, match="video_unavailable"):
                async with client.stream("GET", f"/recordings/7-exe-{token}/video"):
                    pass

        # A wrong token and an unreachable or foreign station are told apart.
        async with linked(agent, token="x" * 40) as client:
            for call in (client.state(), client.status(), client.frame("*8*19*4##")):
                with pytest.raises(StationError, match="invalid_auth"):
                    await call
            assert (await client.health())["version"]
        async with linked(agent, maintenance=None) as client:
            with pytest.raises(StationError, match="maintenance_unavailable"):
                await client.entrance_recipient()
        agent.stop()
        async with linked(agent) as client:
            for call in (client.state(), client.status(), client.frame("*8*19*4##")):
                with pytest.raises(StationError, match="cannot_connect"):
                    await call
            with pytest.raises(StationError, match="cannot_connect"):
                async for _ in client.events():
                    pass

    broker = Broker()
    agent = Agent([str(host_binary())], tmp_path, broker.port)
    try:
        agent.wait(agent.broker_up)
        agent.wait(lambda: ("sub", "MONITOR", None) in broker.log)
        asyncio.run(exercise())
    finally:
        agent.stop()
        broker.close()


def test_tls_pool_reuses_connection_and_rechecks_after_loss(tmp_path):
    from types import SimpleNamespace

    from custom_components.bticino_c3x2 import agent_transport, api

    async def exercise():
        cleanup = []
        hass = SimpleNamespace(
            data={}, bus=SimpleNamespace(async_listen_once=lambda *_: lambda: None)
        )
        config = {
            "host": "127.0.0.1",
            "agent_port": agent.port,
            "agent_token": TOKEN,
            "agent_tls_psk": agent_tls.KEY,
        }
        entry = SimpleNamespace(
            data=config, unique_id=IDENTITY, async_on_unload=cleanup.append
        )
        agent_transport.attach(hass, entry)
        pool = agent_transport.current(hass, config)
        try:
            client = await api.verified(hass, entry)
            session = client.session
            socket = next(iter(session.connector._conns.values()))[0][0].transport
            tls = socket.get_extra_info("ssl_object")
            assert tls.version() == "TLSv1.3"
            assert tls.cipher()[0] == "TLS_AES_128_GCM_SHA256"
            assert (await api.agent(hass, config).health())["broker"]
            assert (
                next(iter(session.connector._conns.values()))[0][0].transport is socket
            )
            # A different bearer must not inherit the previous request's authorization.
            with pytest.raises(StationError, match="invalid_auth"):
                await api.agent(hass, dict(config, agent_token="wrong")).state()
            feed = client.events()
            assert (await anext(feed))[1] == "ready"
            assert (await client.state())["identity"] == IDENTITY
            broker.reply = None
            pending = asyncio.create_task(client.exchange("*8*19*4##"))
            async with asyncio.timeout(3):
                while not broker.frames():
                    await asyncio.sleep(0.01)
            await pool.reset()
            with pytest.raises(StationError, match="cannot_connect"):
                await pending
            assert session.closed
            await feed.aclose()
            assert client.session is not session
            (tmp_path / "address").write_text("00:11:22:33:44:66\n")
            with pytest.raises(StationError, match="wrong_station"):
                await api.verified(hass, entry)
            (tmp_path / "address").write_text(IDENTITY + "\n")
            assert (await api.verified(hass, entry)).session is client.session
        finally:
            await cleanup.pop()()
        assert broker.frames() == ["*8*19*4##"]
        assert agent_transport.current(hass, config) is None
        with pytest.raises(StationError, match="cannot_connect"):
            await client.state()

    broker = Broker()
    agent = Agent([str(host_binary())], tmp_path, broker.port)
    try:
        agent.wait(agent.broker_up)
        asyncio.run(exercise())
    finally:
        agent.stop()
        broker.close()


def test_injected_session_status_errors_and_invalid_payloads():
    from aiohttp import web

    async def exercise():
        replies = iter(
            [
                (200, "bad"),
                (200, "[]"),
                (401, ""),
                (500, "not json"),
                (500, '{"exit":[]}'),
                (500, '{"exit":20}'),
                (200, '{"recipient":"invalid"}'),
                (200, '{"power_save_setting":1}'),
                (200, '{"enabled":null}'),
                (200, '{"modules":{}}'),
                (200, '{"enabled":true}'),
                (200, '{"enabled":false}'),
                (200, '{"modules":[]}'),
                (200, '{"output":"ok"}'),
                (200, '{"duration":2}'),
                (200, '{"mode":1}'),
            ]
        )

        async def route(request):
            status, text = next(replies)
            return web.Response(status=status, text=text)

        app = web.Application()
        app.router.add_route("*", "/api/v1/{tail:.*}", route)
        async with (
            agent_tls.tls_server(app) as server,
            aiohttp.ClientSession() as session,
        ):
            client = AgentClient(
                session,
                "127.0.0.1",
                TOKEN,
                tls=agent_tls.tls_context(agent_tls.KEY),
                port=server.port,
                maintenance=MAINTENANCE,
            )
            for fetch, reason in (
                (client.health, "invalid_response"),
                (client.state, "invalid_response"),
                (client.status, "invalid_auth"),
                (client.status, "invalid_response"),
                (client.status, "invalid_response"),
                (client.status, "wrong_device"),
                (client.entrance_recipient, "invalid_response"),
                (client.wifi, "invalid_response"),
                (client.internet_check, "invalid_response"),
                (client.modules, "invalid_response"),
            ):
                with pytest.raises(StationError, match=reason):
                    await fetch()
            assert (await client.answering())["enabled"] is True
            assert (await client.set_answering(False))["enabled"] is False
            assert await client.modules() == []
            assert await client.output("/sample") == "ok"
            assert (await client.dnd())["duration"] == 2
            assert (await client.set_dnd(1, 2))["mode"] == 1
            assert not session.closed

    asyncio.run(exercise())
