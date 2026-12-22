"""An in-memory station agent for tests of the Home Assistant modules."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

from homeassistant.config_entries import ConfigEntryState

from custom_components.bticino_c3x2 import api
from custom_components.bticino_c3x2.api import (
    StationError,
    parse_modules,
    parse_status,
    with_modules,
)

IDENTITY = "00:11:22:33:44:55"
LOCK = {
    "id": "334455-0000-000000000001",
    "subSystem": "SCS",
    "type": "BNDL",
    "name": "Entrance",
    "hidden": False,
    "secureLock": False,
    "pvtAddr": "22",
}
UNIT = LOCK | {
    "type": "BNEU",
    "id": "334455-0000-000000000004",
    "name": "Gate",
    "pvtAddr": "20",
}


class StatusText(str):
    """A status probe's text, with the module list the agent answers alongside."""

    modules = None


def status_text(*capabilities, identity=IDENTITY, modules=None, **fields):
    data = {
        "protocol": 1,
        "model": "C3X2",
        "firmware": "1.2.1",
        "agent_version": "0.1.2",
        "identity": identity,
        "capabilities": ["status", *capabilities],
        **fields,
    }
    text = StatusText(json.dumps(data))
    text.modules = modules
    return text


class Bytes:
    """The part of aiohttp's stream reader the integration uses."""

    def __init__(self, data, fail=False):
        self.data = data
        self.fail = fail

    async def read(self, size=-1):
        if not self.data and self.fail:
            raise TimeoutError
        size = len(self.data) if size < 0 else size
        chunk, self.data = self.data[:size], self.data[size:]
        return chunk

    async def readexactly(self, size):
        if len(self.data) < size:
            raise asyncio.IncompleteReadError(self.data, size)
        return await self.read(size)


class FakeAgent:
    def __init__(self, text=None, identity=IDENTITY):
        self.identity = identity
        self.text = text or status_text()
        # The module list the agent returns; None: no answer.
        self.module_list = getattr(self.text, "modules", None)
        self.module_reads = 0
        self.reply = (True, "*#*1##")
        self.frames = []
        self.levels = []
        self.silences = []
        self.dnd_reply = None
        # The panel's do not disturb; a change it takes shows on the next read.
        self.panel_dnd = {"mode": 0, "duration": 1, "until": 5}
        self.panel_takes = True
        self.switched = []
        self.answering_reply = None
        # The answering machine's state as the agent returns it.
        self.machine = {"enabled": False, "greeting": False}
        self.status_calls = []
        self.outputs = {}
        self.streams = {}
        self.requested = []
        self.is_idle = True
        self.panel_ok = True
        self.down = False
        self.queue = asyncio.Queue()
        self.watchers = 0

    def _check(self):
        if self.down:
            raise StationError("cannot_connect")

    async def health(self):
        self._check()
        return {"agent": "c3x2", "version": "0.0.0", "broker": True}

    async def state(self):
        self._check()
        return {"identity": self.identity}

    async def status(self, **flags):
        self._check()
        self.status_calls.append(flags)
        text = self.text(len(self.status_calls)) if callable(self.text) else self.text
        if isinstance(text, Exception):
            raise text
        return text

    async def modules(self):
        self._check()
        self.module_reads += 1
        if self.module_list is None:
            raise StationError("no_reply")
        return self.module_list

    async def exchange(self, frame):
        self._check()
        self.frames.append(frame)
        if isinstance(self.reply, Exception):
            raise self.reply
        reply = self.reply(frame) if callable(self.reply) else self.reply
        self.queue.put_nowait((None, "request", {"own": True, "frame": frame}))
        return reply

    async def frame(self, frame):
        return (await self.exchange(frame))[0]

    async def idle(self):
        self._check()
        return self.is_idle

    async def dnd(self):
        self._check()
        if isinstance(self.dnd_reply, Exception):
            raise self.dnd_reply
        return self.dnd_reply or dict(self.panel_dnd)

    async def set_dnd(self, mode, duration):
        self._check()
        self.silences.append((mode, duration))
        if self.panel_takes:
            self.panel_dnd = {"mode": mode, "duration": duration, "until": 9}
        return {"mode": mode, "duration": duration, "until": 9}

    async def answering(self):
        self._check()
        if isinstance(self.machine, Exception):
            raise self.machine
        return self.machine

    async def set_answering(self, enabled):
        self._check()
        self.switched.append(enabled)
        if isinstance(self.answering_reply, Exception):
            raise self.answering_reply
        self.machine = {**self.machine, "enabled": bool(enabled)}
        return {"ok": True}

    async def panel(self, level):
        self._check()
        self.levels.append(level)
        return self.panel_ok

    async def output(self, path):
        self._check()
        self.requested.append(path)
        value = self.outputs.get(path)
        return value.pop(0) if isinstance(value, list) else value

    @asynccontextmanager
    async def stream(self, method, path, body=None):
        self.requested.append((path, body))
        data = self.streams.get(path)
        if self.down or data is None:
            raise StationError("video_unavailable")
        yield data if isinstance(data, Bytes) else Bytes(data)

    async def events(self, last=None):
        self._check()
        self.watchers += 1
        try:
            yield None, "ready", {"broker": True, "last": 0}
            while (item := await self.queue.get()) is not None:
                yield item
        finally:
            self.watchers -= 1

    def emit(self, kind, **data):
        self.queue.put_nowait((1, kind, data))

    def frame_seen(self, frame):
        self.emit("frame", frame=frame)


def install(monkeypatch, fake):
    monkeypatch.setattr(api, "agent", lambda hass, config: fake)
    return fake


def make_entry(fake, **options):
    """A loaded entry whose coordinator holds the agent's present status."""
    text = fake.text if isinstance(fake.text, str) else status_text()
    status = parse_status(text)
    if fake.module_list is not None:
        status = with_modules(status, parse_modules(fake.module_list))
    return SimpleNamespace(
        data={"host": "192.0.2.1", "agent_token": "t" * 40},
        unique_id=IDENTITY,
        options=options,
        entry_id="entry",
        state=ConfigEntryState.LOADED,
        runtime_data=SimpleNamespace(data=status),
    )


class Hass:
    async def async_add_executor_job(self, function, *args):
        return function(*args)
