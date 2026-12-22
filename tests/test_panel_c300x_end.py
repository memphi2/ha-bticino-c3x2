"""Remote camera end notices stop the panel reader and prohibit automatic retry."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from test_panel_camera import view

from custom_components.bticino_c3x2 import panel_camera, panel_rtc


@pytest.mark.parametrize(
    ("notice", "end"),
    [
        ({"type": "closed", "reason": "view_taken_over"}, "view_taken_over"),
        (
            {"type": "closed", "reason": "doorbell_media_closed"},
            "doorbell_media_closed",
        ),
        ({"type": "closed", "reason": "private text"}, "provider_closed"),
        (
            panel_rtc.WebRTCError("view_unit_retry_wait", "private text"),
            "view_unit_retry_wait",
        ),
    ],
)
def test_c300x_end_is_immediate_and_sanitized(monkeypatch, notice, end):
    async def run():
        handler = view({})
        handler.platform.return_value = "bticino_c300x"
        snapshot = AsyncMock()
        monkeypatch.setattr(panel_camera.camera, "async_get_image", snapshot)
        opened = asyncio.Event()
        session = None
        callback = None

        async def offer(sdp, sid, send):
            nonlocal session, callback
            session, callback = sid, send
            opened.set()

        entity = SimpleNamespace(
            async_handle_async_webrtc_offer=AsyncMock(side_effect=offer),
            close_webrtc_session=Mock(),
        )
        monkeypatch.setattr(
            panel_camera.camera, "get_camera_from_entity_id", lambda *args: entity
        )
        handler.select({48: "camera.x"}, 48)
        try:
            await asyncio.wait_for(opened.wait(), 3)
            callback(notice)
            await asyncio.wait_for(handler.task, 2)
            assert handler.report["end"] == end
            assert "private" not in repr(handler.report)
            handler.writer.write.assert_called_once_with(
                panel_camera.packet(48, "E", 0, 0, b"")
            )
            snapshot.assert_not_awaited()
            entity.async_handle_async_webrtc_offer.assert_awaited_once()
        finally:
            await handler.close()
        entity.close_webrtc_session.assert_called_once_with(session)

    asyncio.run(run())


def test_provider_cancelling_offer_does_not_cancel_panel(monkeypatch):
    async def run():
        handler = view({})
        handler.platform.return_value = "bticino_c300x"

        async def offer(sdp, sid, send):
            asyncio.current_task().cancel()
            send({"type": "closed", "reason": "doorbell_video_stopped"})
            await asyncio.sleep(0)

        entity = SimpleNamespace(
            async_handle_async_webrtc_offer=offer,
            close_webrtc_session=Mock(),
        )
        monkeypatch.setattr(
            panel_camera.camera, "get_camera_from_entity_id", lambda *args: entity
        )
        handler.select({48: "camera.x"}, 48)
        await asyncio.wait_for(handler.task, 3)
        assert handler.report["end"] == "doorbell_video_stopped"
        handler.writer.write.assert_called_once_with(
            panel_camera.packet(48, "E", 0, 0, b"")
        )
        entity.close_webrtc_session.assert_called_once()
        await handler.close()

    asyncio.run(run())


def test_c300x_view_has_no_time_limit():
    async def run():
        handler = view({})
        handler.platform.return_value = "bticino_c300x"
        release = asyncio.Event()
        started = asyncio.Event()

        async def stream(index, key):
            started.set()
            await release.wait()

        handler.stream = stream
        handler.select({48: "camera.x"}, 48)
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.sleep(0.3)
        assert not handler.task.done()
        handler.writer.write.assert_not_called()
        release.set()
        await asyncio.wait_for(handler.task, 1)
        assert handler.report["end"] == "stream_ended"
        await handler.close()

    asyncio.run(run())


def test_provider_timeout_ends_the_view():
    async def run():
        handler = view({})
        handler.platform.return_value = "bticino_c300x"
        handler.stream = AsyncMock(side_effect=TimeoutError)
        handler.select({48: "camera.x"}, 48)
        await asyncio.wait_for(handler.task, 2)
        assert handler.report["end"] == "timeout"
        handler.writer.write.assert_called_once_with(
            panel_camera.packet(48, "E", 0, 0, b"")
        )
        await handler.close()

    asyncio.run(run())


def test_camera_switch_closes_only_the_original_view():
    async def run():
        handler = view({})
        handler.hass.states["camera.y"] = SimpleNamespace(state="idle")
        handler.platform.side_effect = lambda key: (
            "bticino_c300x" if key == "camera.x" else "generic"
        )
        started = asyncio.Queue()
        closed = []

        async def stream(index, key):
            started.put_nowait(index)
            try:
                await asyncio.Event().wait()
            finally:
                closed.append(index)

        handler.stream = stream
        try:
            for index, key in [(48, "camera.x"), (49, "camera.y")]:
                handler.select({index: key}, index)
                assert await asyncio.wait_for(started.get(), 1) == index
            await asyncio.sleep(0.2)
            assert closed == [48]
            assert not handler.task.done()
            handler.writer.write.assert_not_called()
        finally:
            await handler.close()
        assert closed == [48, 49]

    asyncio.run(run())


@pytest.mark.parametrize("end", ["navigation", "panel_exit"])
def test_panel_closes_c300x_like_the_card(monkeypatch, end):
    async def run():
        handler = view({})
        handler.platform.return_value = "bticino_c300x"
        ready = asyncio.Event()
        active = {}

        async def offer(sdp, sid, send):
            active[sid] = SimpleNamespace(
                owner="doorbell",
                ready=True,
                ring_preview=False,
                ring_call=False,
                send_message=send,
            )
            asyncio.get_running_loop().call_soon(ready.set)

        entity = SimpleNamespace(
            async_handle_async_webrtc_offer=offer,
            _webrtc_sessions=SimpleNamespace(active=active),
            _async_close_webrtc_session=AsyncMock(),
            close_webrtc_session=Mock(),
        )
        monkeypatch.setattr(
            panel_camera.camera, "get_camera_from_entity_id", lambda *_: entity
        )
        handler.select({48: "camera.x"}, 48)
        try:
            await asyncio.wait_for(ready.wait(), 3)
            handler.ended(end)
        finally:
            await handler.close()
        entity.close_webrtc_session.assert_called_once_with(next(iter(active)))
        entity._async_close_webrtc_session.assert_not_awaited()

    asyncio.run(run())
