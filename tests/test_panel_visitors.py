"""Saved visitor cards never request a live camera."""

import asyncio
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

from test_panel_camera import sample, view


def test_visitor_cards_follow_the_saved_photo_identity():
    async def run():
        handler = view({})
        handler.platform.side_effect = AssertionError
        data = sample().content
        visit = {
            "id": "a",
            "at": 1800000000,
            "outcome": "missed",
            "unit": None,
            "snapshot": {"sha256": hashlib.sha256(data).hexdigest(), "name": "a.jpg"},
        }
        records = [visit]
        manager = SimpleNamespace(
            journal=SimpleNamespace(
                closed=False,
                items=lambda: records,
                current=lambda key: next((x for x in records if x["id"] == key), None),
            ),
            read=AsyncMock(return_value=data),
            unit_label=lambda i: "Entrance",
        )
        handler.entry.runtime_data = SimpleNamespace(snapshots=manager)
        pages = handler.visitors
        pages.load()
        assert b"Verpasst" in pages.row(144, True)
        assert b"No visits" in pages.row(145, False)
        handler.select({144: "_visit0", 145: "_visit1"}, -1)
        await asyncio.wait_for(handler.task, 1)
        assert handler.writer.write.call_args.args[0].startswith(b"%144 P")
        records.insert(0, dict(visit, id="b", snapshot=None))
        handler.select({144: "_visit0"}, 144)
        await asyncio.wait_for(handler.task, 1)
        assert handler.writer.write.call_count == 2
        manager.read.return_value = b"unrelated"
        handler.select({144: "_visit0"}, 144)
        await asyncio.wait_for(handler.task, 1)
        manager.read.return_value = data
        records.clear()
        handler.select({144: "_visit0"}, 144)
        await asyncio.wait_for(handler.task, 1)
        assert handler.writer.write.call_count == 2
        manager.journal.closed = True
        pages.load()
        assert b"No visits" in pages.row(144, False)
        await handler.close()

    asyncio.run(run())


def test_visitor_pages_keep_order_and_exclude_deleted_photos():
    import pytest

    from custom_components.bticino_c3x2.panel_visitors import Visitors

    visitors = Visitors(SimpleNamespace())
    items = [
        {"id": str(i), "at": 1800000000 - i, "outcome": "missed"} for i in range(9)
    ]
    visitors.entry.runtime_data = SimpleNamespace(
        snapshots=SimpleNamespace(
            journal=SimpleNamespace(
                closed=False,
                items=lambda: items,
                current=lambda key: next((x for x in items if x["id"] == key), None),
            )
        )
    )
    visitors.load()
    assert visitors.total == 9 and len(visitors.records) == 4
    items.insert(0, dict(items[0], id="new"))
    items.pop(6)
    visitors.load(4, refresh=False)
    assert [row and row["id"] for row in visitors.records] == ["4", None, "6", "7"]
    assert b"Visit removed" in visitors.row(145, False)
    visitors.load(8, refresh=False)
    assert visitors.records == [items[-1]]
    assert b"No visits" in visitors.row(145, False)
    for offset in (-4, 1, 12):
        with pytest.raises(ValueError):
            visitors.load(offset, refresh=False)
    visitors.load()
    assert visitors.records[0]["id"] == "new"


def test_visit_lookup_expires_without_a_full_refresh(monkeypatch):
    from custom_components.bticino_c3x2 import visitor_journal as journal

    index = object.__new__(journal.VisitorJournal)
    index.closed = False
    index.records = {"a": {"at": 100}}
    index.retention_days = lambda: 1
    monkeypatch.setattr(journal.time, "time", lambda: 86499)
    assert index.current("a") is index.records["a"]
    assert index.current("removed") is None
    index.closed = True
    assert index.current("a") is None
    index.closed = False
    monkeypatch.setattr(journal.time, "time", lambda: 86500)
    assert index.current("a") is None


def test_visit_recording_playback(tmp_path):
    import io

    import av
    from PIL import Image

    from custom_components.bticino_c3x2.capture_files import describe_clip, output_path

    async def run():
        handler = view({})
        handler.hass.config = SimpleNamespace(media_dirs={"local": str(tmp_path)})
        path = output_path(handler.hass)
        path.parent.mkdir()
        with av.open(str(path), "w", format="mp4") as output:
            stream = output.add_stream("libx264", rate=10)
            stream.codec_context.width, stream.codec_context.height = 320, 192
            stream.codec_context.options = {
                "preset": "ultrafast",
                "tune": "zerolatency",
            }
            for color in ("red", "green", "blue", "white"):
                for pkt in stream.encode(
                    av.VideoFrame.from_image(Image.new("RGB", (320, 192), color))
                ):
                    output.mux(pkt)
            for pkt in stream.encode():
                output.mux(pkt)
        visit = {
            "id": "a",
            "at": 1800000000,
            "outcome": "answered",
            "clip": describe_clip(handler.hass, path),
        }
        journal = SimpleNamespace(
            closed=False, items=lambda: [visit], current=lambda k: visit
        )
        handler.entry.runtime_data = SimpleNamespace(
            snapshots=SimpleNamespace(journal=journal)
        )
        pages = handler.visitors
        pages.load()
        await pages.check_recordings(handler.hass, [144])
        assert b"\tclip\t" in pages.row(144, True)
        visible = {144: "_visit0"}
        handler.select(visible, 144)
        await handler.task
        handler.writer.write.assert_not_called()
        start = asyncio.get_running_loop().time()
        handler.select(visible, 144, play=True)
        await asyncio.wait_for(handler.task, 3)
        chunks = [c.args[0] for c in handler.writer.write.call_args_list]
        assert chunks and chunks.pop() == b"CLIP_END 144 1\n"
        assert asyncio.get_running_loop().time() - start >= 0.3
        assert len(chunks) == 4 and all(c.startswith(b"%144 H ") for c in chunks)
        with av.open(
            io.BytesIO(b"".join(c.split(b"\n", 1)[1] for c in chunks)), format="h264"
        ) as decoded:
            assert len(list(decoded.decode(video=0))) == 4
        handler.writer.write.reset_mock()
        handler.select(visible, 144, play=True)
        async with asyncio.timeout(2):
            while not handler.writer.write.called:
                await asyncio.sleep(0.01)
        await handler.close()
        assert handler.writer.write.call_count == 1
        path.unlink()
        await pages.check_recordings(handler.hass, [144])
        assert b"\tclip\t" not in pages.row(144, False)
        handler.select(visible, 144, play=True)
        await handler.task
        assert handler.writer.write.call_args.args[0] == b"CLIP_END 144 0\n"

    asyncio.run(run())


def test_missed_filter_does_not_change_the_journal():
    from custom_components.bticino_c3x2.panel_visitors import MISSED_ONLY, Visitors

    items = [
        {"id": str(i), "outcome": status}
        for i, status in enumerate(("missed", "answered", "unknown", "missed"))
    ]
    journal = SimpleNamespace(
        closed=False, items=lambda: items, current=lambda key: items[int(key)]
    )
    entry = SimpleNamespace(
        options={MISSED_ONLY: True},
        runtime_data=SimpleNamespace(snapshots=SimpleNamespace(journal=journal)),
    )
    pages = Visitors(entry)
    pages.load()
    assert [r["id"] for r in pages.records] == ["0", "3"]
    entry.options.clear()
    pages.load()
    assert pages.records == items and pages.total == 4
