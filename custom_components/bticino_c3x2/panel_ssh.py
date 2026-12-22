"""One SSH transport for the overlapping lifetimes of two panel channels."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

import asyncssh
from homeassistant.core import HomeAssistant

from . import api

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry


@dataclass
class _Transport:
    ssh: asyncssh.SSHClientConnection
    stack: AsyncExitStack
    config: object
    users: int = 0


class PanelSSH:
    """Share only within one entry. Each caller still verifies its channel."""

    def __init__(self, hass: HomeAssistant, entry: StationConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._lock = asyncio.Lock()
        self._current: _Transport | None = None

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[asyncssh.SSHClientConnection]:
        await api.verified(self.hass, self.entry)
        async with self._lock:
            current = self._current
            config = self.entry.data
            if (
                current is None
                or current.config is not config
                or current.ssh.is_closed()
            ):
                options = await api.connection_options(self.hass, config)
                stack = AsyncExitStack()
                ssh = await stack.enter_async_context(
                    asyncssh.connect(config["host"], **options)
                )
                current = self._current = _Transport(ssh, stack, config)
            current.users += 1
        try:
            yield current.ssh
        finally:
            # Drop the reference before awaiting shutdown. A late exit from
            # a lost connection must never close its replacement.
            current.users -= 1
            if not current.users:
                if self._current is current:
                    self._current = None
                await current.stack.aclose()
