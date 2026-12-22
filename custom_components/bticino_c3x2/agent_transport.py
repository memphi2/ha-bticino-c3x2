"""Station-specific TLS contexts and bounded HTTP connections."""

from __future__ import annotations

import re
import ssl
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import Event, HomeAssistant
from homeassistant.util.hass_dict import HassKey

from .contract_base import StationError

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry


def tls_context(key: object) -> ssl.SSLContext:
    """Authenticate with a separate random PSK. No certificate trust store."""
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        raise StationError("agent_tls_key_missing")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False
    context.set_ecdh_curve("X25519")
    secret = key.encode("ascii")
    context.set_psk_client_callback(lambda hint: ("c3x2", secret))
    return context


class AgentPool:
    """One entry owns its sockets. A reset also affects existing client wrappers."""

    def __init__(self, key: str) -> None:
        self.context = tls_context(key)
        self._session: aiohttp.ClientSession | None = None
        self._closed = False

    @property
    def session(self) -> aiohttp.ClientSession:
        if self._closed:
            raise StationError("cannot_connect")
        if self._session is None:
            # Leave room for concurrent event streams, status and media requests.
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(limit=8, keepalive_timeout=90),
                cookie_jar=aiohttp.DummyCookieJar(),
            )
        return self._session

    async def reset(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            await session.close()

    async def close(self) -> None:
        self._closed = True
        await self.reset()


_POOLS = HassKey[dict[str, AgentPool]](__name__)


def attach(hass: HomeAssistant, entry: StationConfigEntry) -> None:
    """Own a pool only during loaded operation, including RAM recovery."""
    key = entry.data["agent_tls_psk"]
    pools = hass.data.setdefault(_POOLS, {})
    pool = pools[key] = AgentPool(key)

    async def detach(_event: Event[Any] | None = None) -> None:
        if pools.get(key) is pool:
            del pools[key]
        await pool.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, detach))
    entry.async_on_unload(detach)


def current(hass: HomeAssistant, config: Mapping[str, object]) -> AgentPool | None:
    key = config.get("agent_tls_psk")
    if not isinstance(key, str):
        return None
    pools: dict[str, AgentPool] = getattr(hass, "data", {}).get(_POOLS, {})
    return pools.get(key)
