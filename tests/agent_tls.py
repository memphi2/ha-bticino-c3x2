"""TLS peers for synthetic agent requests."""

import http.client
import ssl
from contextlib import asynccontextmanager

from aiohttp.test_utils import TestServer

from custom_components.bticino_c3x2.agent_transport import tls_context

KEY = "a" * 64


def connection(host, port, timeout=5):
    return http.client.HTTPSConnection(
        host, port, context=tls_context(KEY), timeout=timeout
    )


@asynccontextmanager
async def tls_server(app):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.set_psk_server_callback(
        lambda identity: KEY.encode() if identity == "c3x2" else b""
    )
    server = TestServer(app)
    await server.start_server(ssl=context)
    try:
        yield server
    finally:
        await server.close()
