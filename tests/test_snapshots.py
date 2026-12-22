"""Saved entrance images: the C300X folder and file format, one image per cycle."""

import asyncio
import hashlib
import os
import re
import time
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from custom_components.bticino_c3x2 import snapshots, visitor_journal

ENTRY = "01JC3X2ENTRY"


def jpeg(size=(720, 576), colour=(40, 80, 120)):
    with BytesIO() as raw:
        Image.new("RGB", size, colour).save(raw, format="JPEG")
        return raw.getvalue()


def home(tmp_path, media_dirs=None):
    config = SimpleNamespace(
        media_dirs={"local": str(tmp_path / "media")}
        if media_dirs is None
        else media_dirs,
        path=lambda *parts: str(tmp_path.joinpath("config", *parts)),
    )

    async def job(function, *args):
        return function(*args)

    return SimpleNamespace(config=config, async_add_executor_job=job, data={})


def test_files_use_the_c3x2_folder_and_name(tmp_path):
    hass = home(tmp_path)
    store = snapshots.SnapshotStore(hass, ENTRY)
    device = hashlib.sha256(ENTRY.encode()).hexdigest()[:32]
    assert store.root == tmp_path / "media" / "c3x2" / "snapshots" / device
    # Without a local media directory the folder lies under the configuration.
    assert snapshots.media_root(home(tmp_path, {})) == tmp_path / "config/media/c3x2"
    assert store.items(14) == []
    image = jpeg()
    item, content, identity, kept = store.save(image, "session", 14)
    assert kept == [item] and identity is None
    digest = hashlib.sha256(b"session").hexdigest()[:32]
    assert re.fullmatch(rf"c3x2-[0-9]{{13}}-{digest}\.jpg", item.name)
    assert abs(item.captured_at - time.time()) < 5
    path = store.root / item.name
    assert path.read_bytes() == content == snapshots.prepare(image, None)
    assert path.stat().st_mode & 0o777 == 0o600
    assert store.root.stat().st_mode & 0o777 == 0o700
    assert [p.name for p in store.root.iterdir()] == [item.name]
    # One image per session; another entry has another folder.
    assert store.save(jpeg(colour=(1, 2, 3)), "session", 14) == (
        item,
        content,
        None,
        kept,
    )
    assert snapshots.SnapshotStore(hass, "other").root != store.root
    assert store.read(item.name, 14) == (item, content)
    assert store.read("c3x2-1700000000000-" + "0" * 32 + ".jpg", 14) == (None, None)
    # Read by its name: no other name, no expired image, no folder or link.
    assert store.read(item.name, 0) == (None, None)
    for name in ("user.jpg", "../" + item.name, item.name + "/"):
        assert store.read(name, 14) == (None, None)
    now = int(time.time() * 1000)
    folder = store.root / f"c3x2-{now:013d}-{'e' * 32}.jpg"
    folder.mkdir()
    link = store.root / f"c3x2-{now:013d}-{'f' * 32}.jpg"
    link.symlink_to(path)
    empty = store.root / f"c3x2-{now:013d}-{'1' * 32}.jpg"
    empty.write_bytes(b"")
    fifo = store.root / f"c3x2-{now:013d}-{'2' * 32}.jpg"
    os.mkfifo(fifo)
    for name in (folder.name, link.name, empty.name, fifo.name):
        assert store.read(name, 14) == (None, None)


def test_kept_images_and_visits_expire_without_the_live_picture(tmp_path, monkeypatch):
    hass = home(tmp_path)
    store = snapshots.SnapshotStore(hass, ENTRY)
    fresh, *_ = store.save(jpeg(), "fresh", 14)
    old = f"c3x2-{int((time.time() - 15 * 86400) * 1000):013d}-{'a' * 32}.jpg"
    (store.root / old).write_bytes(jpeg())
    (store.root / "user.jpg").write_bytes(jpeg())
    saved = {}

    class Store:
        def __init__(self, *args, **kwargs):
            pass

        async def async_load(self):
            return {
                "visits": [
                    {"id": "1" * 32, "at": time.time(), "source": "e-1"},
                    {"id": "2" * 32, "at": time.time() - 15 * 86400, "source": "e-2"},
                ]
            }

        def async_delay_save(self, data, delay):
            saved["data"] = data()

    monkeypatch.setattr(visitor_journal, "Store", Store)
    entry = SimpleNamespace(entry_id=ENTRY, options={}, runtime_data=None)
    asyncio.run(snapshots.expire_saved(hass, entry))
    assert sorted(p.name for p in store.root.iterdir()) == sorted(
        [fresh.name, "user.jpg"]
    )
    assert [visit["id"] for visit in saved["data"]["visits"]] == ["1" * 32]
    # A removed entry: only its expired images go, its history is deleted anyway.
    saved.clear()
    (store.root / old).write_bytes(jpeg())
    asyncio.run(snapshots.expire_saved(hass, entry, journal=False))
    assert not (store.root / old).exists() and (store.root / fresh.name).exists()
    assert saved == {}
    # Without the folder there is nothing to do.
    other = SimpleNamespace(entry_id="other", options={}, runtime_data=None)
    asyncio.run(snapshots.expire_saved(hass, other, journal=False))


def test_only_bounded_jpegs_are_stored(tmp_path):
    store = snapshots.SnapshotStore(home(tmp_path), ENTRY)
    with BytesIO() as raw:
        Image.new("RGB", (8, 8)).save(raw, format="PNG")
        png = raw.getvalue()
    for rejected in (
        b"",
        b"<html>",
        png,
        jpeg((1921, 1081)),
        b"\xff\xd8" + b"0" * 600000,
    ):
        with pytest.raises(ValueError):
            store.save(rejected, "s", 14)
    assert not store.root.exists() or not list(store.root.iterdir())


def test_retention_limits_and_foreign_files(tmp_path, monkeypatch):
    store = snapshots.SnapshotStore(home(tmp_path), ENTRY)
    image = jpeg((64, 64))
    store.save(image, "new", 14)
    now = time.time()
    old = f"c3x2-{int((now - 15 * 86400) * 1000):013d}-{'a' * 32}.jpg"
    scoped = f"c3x2-{int((now - 60) * 1000):013d}-s{'b' * 32}.jpg"
    for name in (
        old,
        scoped,
        "user.jpg",
        f".c3x2-{int(now * 1000):013d}-{'c' * 32}.jpg.tmp",
    ):
        (store.root / name).write_bytes(image)
    (store.root / f"c3x2-{int(now * 1000):013d}-{'d' * 32}.jpg").write_bytes(b"")
    names = [item.name for item in store.items(14)]
    # Expired, empty and interrupted files of ours go; anything else stays.
    assert len(names) == 2 and scoped in names
    assert sorted(p.name for p in store.root.iterdir()) == sorted([*names, "user.jpg"])
    monkeypatch.setattr(snapshots, "MAX_DEVICE_IMAGES", 1)
    assert len(store.items(14)) == 1 and (store.root / "user.jpg").exists()


def test_symlinked_or_public_folders_are_refused(tmp_path):
    hass = home(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "c3x2").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        snapshots.SnapshotStore(hass, ENTRY).save(jpeg(), "s", 14)
    public = home(tmp_path, {"local": str(tmp_path / "config" / "www")})
    with pytest.raises(ValueError):
        snapshots.SnapshotStore(public, ENTRY).save(jpeg(), "s", 14)
    assert not list((tmp_path / "elsewhere").iterdir())


def test_prepare_strips_metadata_and_stamps(tmp_path):
    with BytesIO() as raw:
        Image.new("RGB", (720, 576), (0, 0, 0)).save(
            raw, format="JPEG", comment=b"secret"
        )
        source = raw.getvalue()
    plain = snapshots.prepare(source, None)
    stamped = snapshots.prepare(source, "2026-12-12 17:00:00")
    assert b"secret" not in plain and plain != stamped
    with Image.open(BytesIO(stamped)) as image:
        assert image.format == "JPEG" and image.size == (720, 576)
        # The stamp is in the lower right corner only.
        assert max(image.getpixel((10, 10))) < 16
        assert max(max(image.getpixel((x, 560))) for x in range(500, 715)) > 128
    for quality, step in ((50, 16), (95, 2)):
        with Image.open(BytesIO(snapshots.prepare(source, None, None, quality))) as i:
            # The first entry of the brightness table: 16 at quality 50.
            assert i.quantization[0][0] == step
    with pytest.raises(ValueError):
        snapshots.prepare(b"\x89PNG\r\n", None)
    # A 720 x 576 photo: the saved image takes the shape of
    # the live picture that was asked for, an untouched stream leaves it alone.
    assert snapshots.picture_shape({}) is None
    assert snapshots.picture_shape({"stream_width": 960}) == (960, 576)
    assert snapshots.picture_shape({"stream_width": 1920, "stream_height": 1080}) == (
        1920,
        1080,
    )
    for shape, size in (((960, 576), (960, 576)), ((1920, 1080), (1024, 576))):
        with Image.open(BytesIO(snapshots.prepare(source, None, shape))) as image:
            assert image.size == size


SAVED = {}
EVENTS = []


class Stream(SimpleNamespace):
    """The door stream as the image manager sees it."""

    async def still_image(self):
        return self.still


class FakeStore:
    def __init__(self, hass, version, key, **_):
        self.key = key

    async def async_load(self):
        return SAVED.get(self.key)

    async def async_save(self, data):
        SAVED[self.key] = data

    def async_delay_save(self, data, _delay):
        SAVED[self.key] = data()


def manager(tmp_path, monkeypatch, options=None, stream=None):
    monkeypatch.setattr(snapshots, "Store", FakeStore)
    monkeypatch.setattr(visitor_journal, "Store", FakeStore)
    monkeypatch.setattr(snapshots, "async_track_time_interval", lambda *_: lambda: None)
    hass = home(tmp_path)
    hass.bus = SimpleNamespace(
        async_fire=lambda name, data: EVENTS.append((name, data))
    )
    tasks = []
    entry = SimpleNamespace(
        entry_id=ENTRY,
        options=options or {},
        async_on_unload=lambda _: None,
        async_create_background_task=lambda _hass, coro, _name: (
            tasks.append(asyncio.ensure_future(coro)) or tasks[-1]
        ),
    )
    return snapshots.Snapshots(hass, entry, stream), tasks


def test_one_image_per_ring_or_view(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        EVENTS.clear()
        stream = Stream(
            kind=None,
            still=None,
            still_at=0.0,
            listeners=set(),
            answered=False,
            view_unit=None,
        )
        saved, tasks = manager(
            tmp_path, monkeypatch, {"snapshot_delay_seconds": 1}, stream
        )
        changes = []
        saved.listeners.add(lambda: changes.append(saved.latest))
        await saved.start()
        assert saved.saving and saved.latest is None and saved.shown() is None
        assert stream.listeners == {saved._stream_changed}
        monkeypatch.setattr(
            snapshots.asyncio, "sleep", lambda _s, _real=asyncio.sleep: _real(0)
        )

        # A view: the station's own photo of it, read against the photo that
        # was there before the view began.
        photos = {"stamp": "1:2:3:2026-12-12 17:00:00", "new": None, "asked": []}

        async def station(baseline=None, *, stamp=False):
            photos["asked"].append("stamp" if stamp else baseline)
            return photos["stamp"] if stamp else photos["new"]

        saved._station_photo = station
        stream.still, stream.still_at = jpeg(colour=(9, 9, 9)), time.time() + 1
        photos["new"] = jpeg(colour=(200, 0, 0))
        stream.kind = "view"
        saved._stream_changed()
        await tasks[-1]
        first = saved.latest
        assert photos["asked"] == ["stamp", photos["stamp"]]
        with Image.open(BytesIO(saved.preview)) as image:
            assert image.getpixel((10, 10))[0] > 150
        assert saved.shown() == saved.preview
        # Another start of the same view changes nothing.
        saved._stream_changed()
        await asyncio.sleep(0)
        assert saved.latest is first and len(tasks) == 1
        stream.kind = None
        saved._stream_changed()

        # No photo from the station: a picture of the running video stands in,
        # but never one from before the view.
        photos["new"], photos["asked"] = None, []
        stream.still, stream.still_at = jpeg(colour=(9, 9, 9)), time.time() - 60
        stream.kind = "view"
        saved._stream_changed()
        for _ in range(20):
            await asyncio.sleep(0)
        assert saved.latest is first and not tasks[-1].done()
        stream.still, stream.still_at = jpeg(colour=(0, 200, 0)), time.time() + 1
        await tasks[-1]
        fallback = saved.latest
        assert fallback.name != first.name
        assert photos["asked"] == [
            "stamp",
            *[photos["stamp"]] * snapshots.PHOTO_ATTEMPTS,
        ]
        with Image.open(BytesIO(saved.preview)) as image:
            assert image.getpixel((10, 10))[1] > 150
        stream.kind = None
        saved._stream_changed()

        # Neither view is a visit.
        journal = saved.journal
        assert journal.items() == [] and EVENTS == []

        # A ring: a visit; the station's photo is its image, the video adds none.
        visit = saved.ring_started("epoch-7")
        assert visit == hashlib.sha256(b"epoch-7").hexdigest()[:32]
        assert saved.ring_started("epoch-7") == visit and len(journal.items()) == 1
        # Its outdoor unit is not known until the caller frame names it.
        assert journal.items()[0]["unit"] is None
        saved.ring_unit("20")
        saved.ring_unit(None)
        stream.kind = "call"
        saved._stream_changed()
        second = await saved.ring_photo(jpeg(colour=(0, 0, 200)))
        (record,) = journal.items()
        identity = record["snapshot"]
        assert identity["name"] == second.name and record["outcome"] == "unknown"
        info = (saved.store.root / second.name).stat()
        assert identity["signature"] == [
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
        ]
        assert identity["sha256"] == hashlib.sha256(saved.preview).hexdigest()
        assert (record["unit"], record["call_id"], record["clip"]) == (
            "20",
            "epoch-7",
            None,
        )
        # Somebody answers: that is the visit's outcome.
        stream.kind, stream.answered = "call", True
        saved._stream_changed()
        assert journal.items()[0]["outcome"] == "answered"
        stream.answered = False
        stream.still, stream.still_at = jpeg(), time.time() + 3
        await tasks[-1]
        assert saved.latest is second and second.name != first.name
        stream.kind = None
        saved._stream_changed()
        assert journal.active is None
        # A ring nobody watched keeps its photo as well, and stays unanswered.
        saved.ring_started("epoch-8")
        saved.ring_unit("20")
        third = await saved.ring_photo(jpeg(colour=(7, 7, 7)))
        newest, older = journal.items()
        assert (newest["snapshot"]["name"], newest["outcome"]) == (
            third.name,
            "unknown",
        )
        assert older["id"] == visit and journal.active is None
        assert journal.of_image(third.name) is newest
        assert journal.of_image(first.name) is None
        assert {name for name, _ in EVENTS} == {"bticino_c3x2_visitor_journal_changed"}
        assert all(data == {"entry_id": ENTRY} for _, data in EVENTS)
        # A ring without photo and without video is a visit all the same.
        saved.ring_started("epoch-9")
        assert journal.items()[0]["snapshot"] is None and journal.active
        stream.kind = "view"
        saved._stream_changed()
        assert journal.active is None
        tasks[-1].cancel()
        stream.kind = None
        saved._stream_changed()
        assert third.name not in (first.name, second.name, fallback.name)
        assert saved.cycle is None
        assert [i.name for i in await saved.listing()] == sorted(
            (first.name, fallback.name, second.name, third.name), reverse=True
        )
        assert changes[-1] is third

        # Off: nothing is saved, nothing is shown; the choice is kept.
        await saved.set_saving("unit:20", False)
        assert (
            saved.saves("station") and not saved.saves("unit:20") and not saved.saving
        )
        # The two views' images are the default unit's.
        assert SAVED[f"bticino_c3x2.snapshots.{ENTRY}"] == {
            "devices": {"station": True, "unit:20": False},
            "views": dict.fromkeys(saved.views, "20"),
        }
        assert len(saved.views) == 2
        assert await saved.ring_photo(jpeg()) is None
        assert saved.shown() is None and await saved.listing() == []
        assert await saved.read(third.name) is None
        assert saved.attributes()["snapshot_latest"] is None
        again, _ = manager(tmp_path, monkeypatch)
        await again.start()
        # Hidden images are not shown after a restart either.
        assert not again.saving and again.latest is None
        # The journal came back from its store, newest first, three visits.
        assert [item["source"] for item in again.journal.items()] == [
            "epoch-9",
            "epoch-8",
            "epoch-7",
        ]
        assert again.journal.items()[2]["outcome"] == "answered"
        await again.set_saving("unit:20", True)
        assert again.shown() == again.preview
        assert await again.read(first.name) is not None
        assert await again.read("../" + first.name) is None
        assert again.attributes() == {
            "stream_snapshots": True,
            "snapshot_delay_seconds": 3,
            "snapshot_retention_days": 14,
            "snapshot_latest": third.name,
            "snapshot_captured_at": third.captured_at,
            "snapshot_description": None,
            "default_unit": "20",
        }

    asyncio.run(exercise())


def test_a_ring_that_ends_a_view_keeps_its_visit(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        stream = Stream(
            kind=None,
            still=None,
            still_at=0.0,
            listeners=set(),
            answered=False,
            view_unit="20",
        )
        saved, tasks = manager(tmp_path, monkeypatch, stream=stream)
        await saved.start()
        stream.kind = "view"
        saved._stream_changed()
        # The ring is in the journal before the view has finished closing.
        saved.journal.ring("call-1", "21")
        stream.kind = None
        saved._stream_changed()
        assert saved.journal.active is not None
        # The end of the call itself still ends its visit.
        stream.kind = "call"
        saved._stream_changed()
        stream.kind = None
        saved._stream_changed()
        assert saved.journal.active is None
        for task in tasks:
            task.cancel()

    asyncio.run(exercise())


def test_a_call_answered_elsewhere_keeps_its_late_photo(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        stream = Stream(
            kind=None,
            still=None,
            still_at=0.0,
            listeners=set(),
            answered=False,
            view_unit=None,
        )
        saved, tasks = manager(tmp_path, monkeypatch, stream=stream)
        await saved.start()
        visit = saved.ring_started("call-1")
        saved.ring_unit("20")
        stream.kind = "call"
        saved._stream_changed()
        # Answered at the station: the session here ends before the photo.
        stream.kind = None
        saved._stream_changed()
        assert saved.journal.active is None
        item = await saved.ring_photo(jpeg(), "call-1")
        record = saved.journal.records[visit]
        assert record["snapshot"]["name"] == item.name
        assert saved.journal.of_image(item.name) is record
        assert item.name not in saved.views
        for task in tasks:
            task.cancel()

    asyncio.run(exercise())


def test_saving_stays_off_after_an_unreadable_store(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        saved, _ = manager(tmp_path, monkeypatch)

        async def broken():
            raise OSError

        saved.settings.async_load = broken
        await saved.start()
        assert not saved.saves("unit:21")
        await saved.set_saving(snapshots.STATION, True)
        again, _ = manager(tmp_path, monkeypatch)
        await again.start()
        assert again.saves(snapshots.STATION) and not again.saves("unit:21")

    asyncio.run(exercise())


def test_journal_drops_expired_and_invalid_visits(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        EVENTS.clear()
        now = time.time()
        good = {
            "description": None,
            "described_at": None,
            "transcript": None,
            "transcribed_at": None,
            "id": "a" * 32,
            "at": now - 60,
            "source": "e-1",
            "outcome": "answered",
            "snapshot": None,
            "clip": None,
            "call_id": "e-1",
            "unit": "20",
        }
        SAVED[f"bticino_c3x2.visitor_journal.{ENTRY}"] = {
            "visits": [
                good,
                {**good, "id": "b" * 32, "at": now - 15 * 86400},
                {**good, "id": "not an id"},
                {**good, "id": "c" * 32, "outcome": "missed"},
                {**good, "id": "d" * 32, "snapshot": {"name": "../x.jpg"}},
                "text",
            ]
        }
        saved, _ = manager(tmp_path, monkeypatch)
        await saved.start()
        assert saved.journal.items() == [good]
        saved.journal.close()
        assert saved.journal.ring("e-2", "20") is None
        assert saved.journal.items() == [good]

    asyncio.run(exercise())


def test_a_failed_write_is_reported_and_not_shown(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        EVENTS.clear()
        saved, _ = manager(tmp_path, monkeypatch, {"snapshot_timestamp": False})
        await saved.start()
        assert await saved.ring_photo(b"not a picture") is None
        assert saved.last_failure == "save_failed" and saved.latest is None
        image = jpeg()
        item = await saved.ring_photo(image)
        assert saved.last_failure is None
        # Without the stamp the picture is still written once, clean.
        path = Path(saved.store.root) / item.name
        assert path.read_bytes() == saved.preview and os.path.getsize(path) > 0

    asyncio.run(exercise())


def test_images_belong_to_the_outdoor_unit_that_rang(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        EVENTS.clear()
        # Stored switches of outdoor units come back; anything else does not.
        SAVED[f"bticino_c3x2.snapshots.{ENTRY}"] = {
            "devices": {
                "station": True,
                "unit:20": True,
                "unit:22": False,
                "unit:../x": False,
                "source:tvcc_1": False,
                7: False,
            }
        }
        saved, _ = manager(tmp_path, monkeypatch, {"snapshot_timestamp": False})
        await saved.start()
        assert saved.devices == {"station": True, "unit:20": True, "unit:22": False}
        # A unit without a stored choice saves; only known units are listed.
        assert saved.saves("unit:21") and saved.saves_unit("21") and saved.saving
        assert not saved.saves_unit("22") and saved.saves_unit(None)
        assert saved.knows_unit("20") and not saved.knows_unit("21")

        async def ring(source, unit, colour):
            saved.ring_started(source)
            if unit:
                saved.ring_unit(unit)
            return await saved.ring_photo(jpeg(colour=colour))

        gate = await ring("e-1", "20", (200, 0, 0))
        garden = await ring("e-2", "21", (0, 200, 0))
        # A unit whose switch is off keeps no image; its ring is a visit.
        assert await ring("e-3", "22", (0, 0, 200)) is None
        # A ring whose unit nobody named needs the station's switch only.
        unnamed = await ring("e-4", None, (9, 9, 9))
        assert [visit["unit"] for visit in saved.journal.items()] == [
            None,
            "22",
            "21",
            "20",
        ]
        assert (
            saved.image_unit(gate.name),
            saved.image_unit(garden.name),
            saved.image_unit(unnamed.name),
        ) == ("20", "21", None)
        assert await saved.unit_image("20") == await saved.read(gate.name)
        assert await saved.unit_image("21") == await saved.read(garden.name)
        assert await saved.unit_image("22") is None
        assert await saved.unit_image("23") is None

        async def names(unit=None):
            return [item["name"] for item in await saved.history("owner", unit)]

        assert await names() == [unnamed.name, garden.name, gate.name]
        assert await names("20") == [gate.name]
        assert await names("21") == [garden.name]
        assert await names("22") == [] and await names("23") == []

        # One unit's switch hides that unit's images and no other's.
        await saved.set_saving("unit:21", False)
        assert saved.saving and await saved.read(garden.name) is None
        assert await saved.unit_image("21") is None
        assert await saved.unit_image("20") is not None
        assert await names() == [unnamed.name, gate.name]
        assert await names("21") == []
        assert [item.name for item in await saved.listing()] == [
            unnamed.name,
            gate.name,
        ]
        assert await ring("e-5", "21", (1, 2, 3)) is None
        # The station's switch hides everything.
        await saved.set_saving("unit:21", True)
        await saved.set_saving("station", False)
        assert await names() == [] and await names("20") == []
        assert await saved.listing() == [] and await saved.unit_image("20") is None
        assert await saved.read(gate.name) is None
        assert await ring("e-6", "20", (4, 5, 6)) is None

    asyncio.run(exercise())


def test_a_views_image_belongs_to_the_unit_or_camera_it_shows(tmp_path, monkeypatch):
    async def exercise():
        SAVED.clear()
        EVENTS.clear()
        stream = SimpleNamespace(
            kind=None, view_unit=None, listeners=set(), answered=False
        )
        saved, _ = manager(tmp_path, monkeypatch, {"snapshot_timestamp": False}, stream)
        monkeypatch.setattr(
            snapshots,
            "tvcc_units",
            lambda _entry: [SimpleNamespace(id="230", name="Garage camera")],
        )
        await saved.start()
        # The station card's view shows the default unit.
        default = await saved.capture(jpeg(colour=(1, 1, 1)), saved._begin())
        saved.cycle = None
        stream.view_unit = "21"
        garden = await saved.capture(jpeg(colour=(2, 2, 2)), saved._begin())
        saved.cycle = None
        stream.view_unit = "230"
        camera = await saved.capture(jpeg(colour=(3, 3, 3)), saved._begin())
        saved.cycle = None
        assert [saved.image_unit(i.name) for i in (default, garden, camera)] == [
            "20",
            "21",
            "230",
        ]
        assert await saved.unit_image("21") == await saved.read(garden.name)
        assert await saved.unit_image("230") == await saved.read(camera.name)
        assert saved.knows_unit("230")
        assert saved.unit_label("230") == "Garage camera"
        # Only the shown camera's own switch decides.
        await saved.set_saving("unit:20", False)
        assert await saved.unit_image("230") is not None
        await saved.set_saving("unit:20", True)
        await saved.set_saving("unit:230", False)
        # The station card and camera show the newest image still allowed.
        assert saved.latest.name == garden.name
        assert saved.attributes()["snapshot_latest"] == garden.name
        assert await saved.capture(jpeg(colour=(4, 4, 4)), saved._begin()) is None
        await saved.set_saving("unit:230", True)
        # After a restart the images still belong where they were.
        again, _ = manager(tmp_path, monkeypatch, {}, stream)
        await again.start()
        assert again.image_unit(garden.name) == "21"
        assert again.image_unit(camera.name) == "230"
        # The default unit is read when asked: the registry that names it
        # comes after the manager.
        monkeypatch.setattr(snapshots, "default_unit_id", lambda _entry: "21")
        await again.set_saving("unit:21", False)
        assert again.unit == "unit:21" and not again.saving

    asyncio.run(exercise())


def test_archive_keeps_only_retained_views_and_skips_unrelated_io(
    tmp_path, monkeypatch
):
    from unittest.mock import Mock

    async def exercise():
        SAVED.clear()
        monkeypatch.setattr(snapshots, "MAX_DEVICE_IMAGES", 1)
        saved, _ = manager(tmp_path, monkeypatch)
        await saved.start()
        scan = Mock(wraps=saved.store.items)
        monkeypatch.setattr(saved.store, "items", scan)
        first = await saved.capture(jpeg(), "view1")
        monkeypatch.setattr(snapshots.time, "time", lambda: first.captured_at + 1)
        second = await saved.capture(jpeg(), "view2")
        assert scan.call_count == 2
        assert saved.saved == [second]
        assert first.name not in saved.views
        assert not (saved.store.root / first.name).exists()
        assert await saved.recordings("test") == []
        assert await saved.unit_image(saved.image_unit(second.name)) == saved.preview
        monkeypatch.setattr(
            snapshots.time, "time", lambda: second.captured_at + 15 * 86400
        )
        assert await saved.unit_image(saved.image_unit(second.name)) is None
        assert await saved.read(second.name) is None
        assert scan.call_count == 2
        notify = Mock()
        saved.listeners.add(notify)
        save_journal = Mock()
        monkeypatch.setattr(saved.journal, "_save", save_journal)
        await saved.set_saving("station", False)
        await saved.set_saving("station", False)
        notify.assert_called_once()
        save_journal.assert_not_called()
        assert scan.call_count == 3

    asyncio.run(exercise())


def test_audio_only_learning_and_disabled_views_do_not_request_photos(
    tmp_path, monkeypatch
):
    async def run():
        SAVED.clear()
        stream = Stream(kind=None, view_unit="20", listeners=set(), answered=False)
        saved, tasks = manager(tmp_path, monkeypatch, stream=stream)
        await saved.start()

        def session(kind):
            stream.kind = kind
            saved._stream_changed()
            stream.kind = None
            saved._stream_changed()

        session("home_call")
        stream.learning = True
        session("view")
        stream.learning = None
        await saved.set_saving("unit:20", False)
        session("view")
        await saved.set_saving("station", False)
        session("waiting")
        assert not tasks
        assert saved.cycle is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("current", "call_id", "ended"),
    [
        ("call-1", "call-1", False),
        ("call-1", None, False),
        ("call-2", "call-1", True),
        (None, "call-1", True),
    ],
)
def test_a_ring_photo_leaves_a_ringing_visit_open(current, call_id, ended):
    """In app mode the photo arrives while it still rings; the end decides."""
    saved = object.__new__(snapshots.Snapshots)
    call = None if current is None else SimpleNamespace(call_id=current)
    saved.entry = SimpleNamespace(
        runtime_data=SimpleNamespace(units=SimpleNamespace(current_call=call))
    )
    saved.stream = SimpleNamespace(kind=None)
    saved.cycle = 1
    saved._begin = lambda: 1
    saved.journal = SimpleNamespace(visit_of=lambda _call: None, ended=Mock())

    async def capture(image, cycle, visit=None):
        return "item"

    saved.capture = capture
    assert asyncio.run(saved.ring_photo(b"jpeg", call_id)) == "item"
    assert saved.journal.ended.called is ended and saved.cycle is None
