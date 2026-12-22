"""Recording metadata and read state."""

import asyncio

from agent_double import FakeAgent, Hass, install, make_entry

from custom_components.bticino_c3x2 import recordings
from custom_components.bticino_c3x2.api import StationError


def test_a_message_is_marked_read(monkeypatch, caplog):
    clip = "7-avi-" + "c" * 64

    async def exercise():
        fake = install(monkeypatch, FakeAgent())
        entry = make_entry(fake)
        monkeypatch.setattr(recordings, "archive_available", lambda _entry: True)
        replies = {
            (True, "*#*1##"): True,
            (False, "*#8**101#0#7*1##"): True,
            (False, "*#*0##"): False,
            (None, ""): False,
        }
        for reply, marked in replies.items():
            fake.frames.clear()

            async def exchange(frame, reply=reply):
                fake.frames.append(frame)
                return reply

            fake.exchange = exchange
            assert await recordings.mark_read(Hass(), entry, clip) is marked
            assert fake.frames == ["*#8**#101#0#7*1##"]

        async def refused(_frame):
            raise StationError("bus_unavailable")

        fake.exchange = refused
        assert await recordings.mark_read(Hass(), entry, clip) is False

    asyncio.run(exercise())
    assert "bus_unavailable" in caplog.text
