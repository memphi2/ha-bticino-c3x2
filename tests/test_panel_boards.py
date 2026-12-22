"""Synthetic page data through the native display protocol."""

import io
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from homeassistant.core import State
from PIL import Image, ImageChops, ImageStat

from custom_components.bticino_c3x2 import (
    panel_boards,
    panel_camera,
    panel_canvas,
    panel_pages,
)


def scene(kind):
    now = datetime(2026, 8, 12, 14, 30, tzinfo=UTC)
    rows = []
    data = {}
    background = io.BytesIO()
    Image.new("RGB", (900, 400), "#485666").save(background, "PNG")
    for n, (name, value) in enumerate(
        [("Kitchen", 33), ("Office", 62), ("Garden", 17)]
    ):
        key = f"sensor.example_{n}"
        attrs = {
            "latitude": 10 + n * 0.002,
            "longitude": 20 + n * 0.006,
            "unit_of_measurement": "W",
        }
        state = State(
            key, "on" if kind == "alert" else str(value), attrs, last_updated=now
        )
        rows.append(
            (112 + n, key, name, "On" if kind == "alert" else f"{value} W", state)
        )
        if kind == "map":
            data[key] = [panel_boards.point(state)]
            continue
        data[key] = [
            {"start": (now - timedelta(hours=h)).timestamp(), "mean": value + h % 4 * 3}
            if kind in ("statistics-graph", "statistic")
            else State(
                key,
                str(value + h % 4 * 3),
                attrs,
                last_updated=now - timedelta(hours=h),
            )
            for h in range(23 if kind == "statistics-graph" else 6, 0, -1)
        ]
    opts = {
        "markdown": {
            "content": "# Overview\n- Kitchen {sensor.example_0}\n- Office {sensor.example_1}"
        },
        "picture-elements": {"image": "image.plan"},
        "picture-glance": {"image": "image.plan"},
        "conditional": {"entity": rows[0][1], "state": "33"},
        "clock": {"analog": True},
        "gauge": {"yellow": 30, "red": 60},
    }.get(kind, {})
    room = {
        "name": kind,
        "entities": [] if kind in ("clock", "date") else [r[1] for r in rows],
        "card": kind,
        "settings": opts,
    }
    assert panel_pages.layout({panel_pages.ROOMS: [room]})[1][0]["card"] == kind
    return panel_canvas.render(
        kind,
        opts,
        rows,
        now,
        False,
        data,
        panel_canvas.fit_background(background.getvalue())
        if kind in ("picture-elements", "picture-glance")
        else None,
        None,
        0,
        (0, 0),
        0,
    )


def preview(kind, jpeg, *, detail=False):
    binary = (
        Path(os.environ.get("C3X2_PANEL_CACHE", Path.home() / ".cache/c3x2-panel"))
        / "build/9.6.1/host/c3x2-panel-dev"
    )
    if not binary.is_file():
        pytest.skip("Build host panel first")
    command = "MAP 7\t" if kind == "map" else "BOARD 7"
    layout = f"!E00000003000000:7:0060\n~7\tstar\t{kind}\n{command}\n+\n".encode()
    slot = 112
    if detail:
        layout = b"!E10000000000000:0:0060\nMAP 0\tDemo\n+\n"
        slot = 0
    ppm = subprocess.run(
        [binary, "--detail" if detail else "--preview"],
        input=layout + panel_camera.packet(slot, "B", 988, 424, jpeg, 1),
        capture_output=True,
        check=True,
        timeout=5,
    ).stdout
    return Image.open(io.BytesIO(ppm))


@pytest.mark.parametrize("kind", panel_boards.KINDS[1:])
def test_card(kind):
    jpeg, targets = scene(kind)
    image = Image.open(io.BytesIO(jpeg))
    assert image.size == (988, 424)
    assert max(ImageStat.Stat(image).stddev) > 6
    if kind not in ("markdown", "date", "clock"):
        assert any(action == 112 for _, action in targets)


@pytest.mark.parametrize("kind", panel_boards.KINDS[1:])
def test_display(kind):
    jpeg, _ = scene(kind)
    actual = preview(kind, jpeg).crop((18, 78, 1006, 502))
    diff = ImageChops.difference(Image.open(io.BytesIO(jpeg)), actual)
    assert max(ImageStat.Stat(diff).mean) < 6


@pytest.mark.parametrize(
    ("kind", "opts"),
    [
        ("map", {"tiles": True}),
        ("map", {"zoom": 0}),
        ("map", {"url": "external"}),
        ("grid", {"columns": 0}),
        ("gauge", {"min": 100}),
        ("conditional", {"entity": "sensor.other", "state": "on"}),
        ("picture-elements", {"image": "file.path"}),
        ("markdown", {"content": ""}),
    ],
)
def test_bad_options(kind, opts):
    with pytest.raises(ValueError):
        panel_boards.validate({"card": kind, "settings": opts}, ["sensor.x"])


def test_native_person_detail_map():
    jpeg, _ = scene("map")
    actual = preview("map", jpeg, detail=True).crop((18, 78, 1006, 502))
    diff = ImageChops.difference(Image.open(io.BytesIO(jpeg)), actual)
    assert max(ImageStat.Stat(diff).mean) < 6


def test_offline_map(tmp_path):
    folder = tmp_path / "1" / "1"
    folder.mkdir(parents=True)
    Image.new("RGB", (256, 256), "#ff0000").save(folder / "1.png")
    state = State("person.a", "home", {"latitude": 0, "longitude": 0})
    jpeg, hits = panel_canvas.render(
        "map",
        {"tiles": True, "attribution": "Example", "zoom": 1},
        [(112, "person.a", "Test", "home", state)],
        datetime.now(UTC),
        False,
        {},
        None,
        tmp_path,
        0,
        (0, 0),
        0,
    )
    assert Image.open(io.BytesIO(jpeg)).getpixel((600, 300))[0] > 230
    assert {"+", "-", "reset", 112}.issubset({action for _, action in hits})


def test_navigation_is_bound_to_the_displayed_frame():
    import asyncio

    feed = panel_boards.Boards(
        None, {}, asyncio.Event(), True, {7: {"card": "map", "settings": {}}}
    )
    feed.select(7, {112: "sensor.example_0"})
    feed.serial = 2
    _, feed.targets = scene("map")

    def tap(action, serial=2):
        left, top, right, bottom = next(
            box for box, target in feed.targets if target == action
        )
        return feed.touch(serial, (left + right) // 2, (top + bottom) // 2)

    assert tap(112, 1) is None
    assert tap(112) == 112
    tap("+")
    assert feed.zoom == 1
    tap((220, 0))
    assert feed.pan == (220, 0)
    tap("reset")
    assert feed.pan == (0, 0) and feed.zoom == 0
    feed.select(None, {})
    assert not feed.targets and feed.update() is None


def test_private_and_hidden_entities(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    draw = Mock(return_value=(b"frame", []))
    monkeypatch.setattr(panel_boards, "render", draw)

    async def run():
        states = {
            "input_text.pin": State("input_text.pin", "123", {"mode": "password"}),
            "light.office": State("light.office", "off"),
        }
        feed = panel_boards.Boards(
            SimpleNamespace(states=states, async_add_executor_job=asyncio.to_thread),
            {"light.office": {"visibility": "state", "states": ["on"]}},
            asyncio.Event(),
            False,
            {7: {"card": "entities", "settings": {}}},
        )
        feed.select(7, {112: "input_text.pin", 113: "light.office"})
        assert feed.update() is None
        await feed.job
        assert feed.update() == b"frame"
        assert draw.call_args.args[2] == []
        feed.next_draw = 0
        assert feed.update() is None
        assert feed.job is None
        await feed.close()

    asyncio.run(run())


def test_empty_clock_has_tab():
    mapping = {}
    tabs, _, _ = panel_pages.navigation(
        {panel_pages.ROOMS: [{"name": "Time", "card": "clock"}]}, mapping
    )
    assert tabs == [7] and mapping == {112: "_empty"}


def test_trails_include_position_changes(monkeypatch):
    from unittest.mock import Mock

    from homeassistant.components.recorder import history

    samples = [
        State("person.a", "home", {"latitude": 0, "longitude": i}) for i in range(130)
    ]
    query = Mock(return_value={"person.a": samples})
    monkeypatch.setattr(history, "get_significant_states", query)
    data = panel_boards._history(None, ["person.a"], 1, True)
    assert query.call_args.kwargs["significant_changes_only"] is False
    assert data["person.a"] == [panel_boards.point(s) for s in samples[2:]]


def test_area_switch_only_for_pinned_selected_entities():
    import asyncio
    from types import SimpleNamespace

    key = "switch.example"
    opts = {"area_controls": [key]}
    state = State(key, "on")
    rooms = {7: panel_boards.validate({"card": "area", "settings": opts}, [key])}
    hass = SimpleNamespace(states={key: state})
    feed = panel_boards.Boards(hass, {}, asyncio.Event(), False, rooms)
    feed.select(7, {112: key})
    rows = [(112, key, "Outlet", "On", state)]
    _, feed.targets = panel_canvas.render(
        "area", opts, rows, datetime.now(UTC), False, {}, None, None, 0, (0, 0), 0
    )
    rect, action = feed.targets[-1]
    assert action == ("power", 112, "on")
    assert feed.touch(0, rect[0], rect[1]) == action
    assert feed.touch(1, rect[0], rect[1]) is None
    hass.states[key] = State(key, "off")
    assert feed.touch(0, rect[0], rect[1]) is None
    for target in ("switch.other", "lock.example", "switch.all"):
        with pytest.raises(ValueError):
            panel_boards.validate(
                {"card": "area", "settings": {"area_controls": [target]}},
                [key, "lock.example", "switch.all"],
            )


def test_picture_reuses_scaled_background_until_image_changes(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    source = io.BytesIO()
    Image.new("RGB", (1600, 800)).save(source, "PNG")
    fetch = AsyncMock(return_value=SimpleNamespace(content=source.getvalue()))
    monkeypatch.setattr(panel_boards.ha_image, "async_get_image", fetch)

    async def run():
        states = {"image.plan": State("image.plan", "1")}
        feed = panel_boards.Boards(
            SimpleNamespace(states=states, async_add_executor_job=asyncio.to_thread),
            {},
            asyncio.Event(),
            False,
            {7: {"card": "picture-elements", "settings": {"image": "image.plan"}}},
        )
        feed.select(7, {112: "sensor.temp"})
        for value in ("20", "21", "22"):
            states["image.plan"] = State(
                "image.plan", "2" if value == "22" else "1", {"label": value}
            )
            states["sensor.temp"] = State("sensor.temp", value)
            feed.next_draw = 0
            assert feed.update() is None
            await feed.job
            assert feed.update()
            assert feed.background.size == (848, 424)
            assert fetch.await_count == (2 if value == "22" else 1)
        await feed.close()
        assert feed.background is None

    asyncio.run(run())


def test_recorder_result_survives_navigation_only_within_its_window(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    async def run():
        query = AsyncMock(return_value={})
        recorder = SimpleNamespace(async_add_executor_job=query)
        monkeypatch.setattr(panel_boards, "get_instance", lambda _: recorder)
        monkeypatch.setattr(panel_boards, "render", lambda *_: (b"ok", []))
        now = 0
        monkeypatch.setattr(panel_boards, "monotonic", lambda: now)
        states = {k: State(k, "1") for k in ("sensor.a", "sensor.b")}
        feed = panel_boards.Boards(
            SimpleNamespace(states=states, async_add_executor_job=asyncio.to_thread),
            {},
            asyncio.Event(),
            False,
            {7: {"card": "history-graph", "settings": {}}},
        )
        for now, key, count in (
            (1, "sensor.a", 1),
            (4, "sensor.a", 1),
            (65, "sensor.a", 2),
            (66, "sensor.b", 3),
        ):
            feed.select(7, {112: key})
            feed.update()
            await feed.job
            assert query.await_count == count
            feed.select(1, {})
        await feed.close()
        assert feed.history is None

    asyncio.run(run())


def test_statistics_redraws_at_compilation_or_label_change(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    async def run():
        now = datetime(2026, 8, 12, 12, 0, 10, tzinfo=UTC)
        monkeypatch.setattr(panel_boards.dt, "now", lambda: now)
        monkeypatch.setattr(panel_boards, "monotonic", lambda: now.timestamp())
        fetch = AsyncMock(return_value={})
        draw = Mock(return_value=(b"frame", []))
        monkeypatch.setattr(panel_boards.panel_history, "fetch", fetch)
        monkeypatch.setattr(panel_boards, "render", draw)
        key = "sensor.test"
        states = {}
        feed = panel_boards.Boards(
            SimpleNamespace(states=states, async_add_executor_job=asyncio.to_thread),
            {},
            asyncio.Event(),
            False,
            {7: {"card": "statistics-graph", "settings": {}}},
        )
        feed.select(7, {112: key})
        for second, name, draws, queries in (
            (10, "Power", 1, 1),
            (11, "Power", 1, 1),
            (12, "Meter", 2, 1),
            (16, "Meter", 3, 2),
        ):
            now = now.replace(second=second)
            states[key] = State(
                key, str(second), {"friendly_name": name}, last_updated=now
            )
            feed.update()
            if feed.job:
                await feed.job
            assert draw.call_count == draws
            assert fetch.await_count == queries
        assert [call.args[2].hour for call in fetch.await_args_list] == [11, 12]
        await feed.close()

    asyncio.run(run())


def test_late_picture_cannot_replace_background_after_navigation(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    async def run():
        started = asyncio.Event()

        async def late(*args, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return SimpleNamespace(content=b"late")

        monkeypatch.setattr(panel_boards.ha_image, "async_get_image", late)
        key = "image.plan"
        feed = panel_boards.Boards(
            SimpleNamespace(
                states={key: State(key, "1")}, async_add_executor_job=asyncio.to_thread
            ),
            {},
            asyncio.Event(),
            False,
            {7: {"card": "picture-elements", "settings": {"image": key}}},
        )
        feed.select(7, {})
        feed.update()
        await asyncio.wait_for(started.wait(), 1)
        old = feed.job
        feed.select(None, {})
        await old
        assert feed.image_version is None and feed.background is None
        await feed.close()

    asyncio.run(run())


def test_map_detail_scoped_and_frame_bound():
    import asyncio
    from types import SimpleNamespace

    key = "person.demo"
    hass = SimpleNamespace(
        states={key: State(key, "home", {"latitude": 0, "longitude": 0})}
    )
    opts = {"hours": 3, "zoom": 12}
    feed = panel_boards.Boards(
        hass,
        {},
        asyncio.Event(),
        False,
        {7: {"card": "map", "settings": opts, "entities": [key]}},
    )
    feed.location({1: "sensor.demo"})
    assert not feed.room
    feed.location({1: key})
    assert feed.room["settings"] == {"hours": 0, "zoom": 12} and opts["hours"] == 3
    feed.serial = 2
    _, feed.targets = scene("map")
    for args in (
        (1, 1, 400, 200, 0, 0),
        (2, 9, 400, 200, 0, 0),
        (2, 1, 998, 200, 0, 0),
    ):
        feed.gesture(*args)
        assert not feed.changed.is_set()
    feed.gesture(2, 1, 480, 222, 10, 5)
    assert feed.pan == (10, 5) and feed.zoom == 1
    feed.gesture(2, -1, 490, 227, -10, -5)
    assert feed.pan == (0, 0) and feed.zoom == 0
    feed.turn(2, 1)
    assert feed.index == 0
    feed.targets = [((0, 0, 10, 10), "next")]
    feed.turn(1, 1)
    assert feed.index == 0
    feed.turn(2, 1)
    assert feed.index == 1
    feed.select(None, {})
    hass.states[key] = State(key, "home")
    feed.location({1: key})
    assert not feed.room


def test_online_map_viewport_cache_and_attribution(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from custom_components.bticino_c3x2 import panel_map_tiles as provider

    requests = []
    output = io.BytesIO()
    Image.new("RGB", (256, 256), "red").save(output, "PNG")

    class Response:
        content_type = "image/png"

        def __init__(self, status):
            self.status = status
            self.headers = {"ETag": '"abc"', "Cache-Control": "max-age=300"}
            self.content = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def iter_chunked(self, size):
            yield output.getvalue()

    def request(url, **kwargs):
        requests.append((url, kwargs))
        return Response(304 if "If-None-Match" in kwargs["headers"] else 200)

    async def run():
        from unittest.mock import Mock

        hass = Mock(data={})
        version = json.loads(
            (Path(provider.__file__).parent / "manifest.json").read_text()
        )["version"]
        monkeypatch.setattr(
            provider, "async_get_clientsession", lambda _: SimpleNamespace(get=request)
        )
        loaded = Mock(return_value=SimpleNamespace(version=version))
        monkeypatch.setattr(provider, "async_get_loaded_integration", loaded)
        cache = provider.cache(hass)
        loaded.assert_called_once_with(hass, "bticino_c3x2")
        rows = [
            (
                112,
                "person.a",
                "Test",
                "home",
                State("person.a", "home", {"latitude": 0, "longitude": 0}),
            )
        ]
        args = (hass, {"zoom": 1}, rows, {}, 0, (0, 0))
        data = await provider.visible_tiles(*args)
        assert len(data) == len(requests) == 4
        assert await provider.visible_tiles(*args) == data
        assert len(requests) == 4
        cache.entries[1, 0, 0].until = 0
        assert await provider.visible_tiles(*args) == data
        assert len(requests) == 5
        url, options = requests[-1]
        assert url == "https://tile.openstreetmap.org/1/0/0.png"
        assert not options["allow_redirects"]
        assert options["headers"]["If-None-Match"] == '"abc"'
        credit = "© OpenStreetMap contributors · openstreetmap.org/copyright"
        drawn = []
        text = panel_canvas.Canvas.text

        def record(canvas, x, y, label, *args, **kwargs):
            if label == credit:
                drawn.append((x, y))
            text(canvas, x, y, label, *args, **kwargs)

        monkeypatch.setattr(panel_canvas.Canvas, "text", record)
        jpeg, _ = panel_canvas.render(
            "map", args[1], rows, datetime.now(UTC), False, {}, None, data, 0, (0, 0), 0
        )
        assert Image.open(io.BytesIO(jpeg)).getpixel((600, 300))[0] > 230
        assert drawn == [(22, 401)]
        first = requests.copy()
        requests.clear()
        # At the equator and prime meridian, zoom 5 centres on tile boundary 16.
        await provider.visible_tiles(hass, {"zoom": 5}, rows, {}, 0, (0, 0))
        assert {url for url, _ in requests} == {
            f"https://tile.openstreetmap.org/5/{x}/{y}.png"
            for x in range(14, 19)
            for y in (15, 16)
        }
        for _, kwargs in first + requests:
            headers = kwargs["headers"]
            assert headers["User-Agent"] == f"BTicino-C3X2-Panel/{version}"
            assert not {"referer", "cache-control", "pragma"}.intersection(
                k.lower() for k in headers
            )
            assert kwargs["allow_redirects"] is False
        assert provider._freshness({}) == 604800
        assert provider._freshness({"cache-control": "no-store"}) is None
        assert provider._freshness({"cache-control": "max-age=60", "age": "15"}) == 45

    asyncio.run(run())


def test_online_map_stops_when_hidden(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    async def run():
        started = asyncio.Event()

        async def fetch(*args):
            started.set()
            await asyncio.Future()

        monkeypatch.setattr(panel_boards, "visible_tiles", fetch)
        hass = SimpleNamespace(async_add_executor_job=asyncio.to_thread)
        board = panel_boards.Boards(
            hass, {}, asyncio.Event(), False, {7: {"card": "map", "settings": {}}}
        )
        board.select(7, {})
        board.job = asyncio.create_task(board.load([], datetime.now(UTC), None))
        await board.job
        assert not started.is_set()
        board.online_maps = True
        board.job = job = asyncio.create_task(board.load([], datetime.now(UTC), None))
        await asyncio.wait_for(started.wait(), 1)
        board.select(None, {})
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(run())


def test_slow_street_tiles_fill_visible_map_and_retry_only_missing(monkeypatch):
    import asyncio

    from custom_components.bticino_c3x2 import panel_map_tiles as provider

    async def run():
        store = provider.TileCache(None, "1.2.3")
        monkeypatch.setattr(provider, "cache", lambda hass: store)
        rows = [
            (
                112,
                "person.a",
                "Test",
                "home",
                State("person.a", "home", {"latitude": 0, "longitude": 0}),
            )
        ]
        args = (None, {"zoom": 1}, rows, {}, 0, (0, 0))
        ready = asyncio.Event()
        frames = []
        retries = []
        calls = []

        async def fetch(key):
            calls.append(key)
            if len(calls) > 1:
                await ready.wait()
            if len(calls) == 4 and key == calls[-1]:
                return None
            store.entries[key] = provider.Tile(b"tile", {}, float("inf"))
            return b"tile"

        async def preview(data):
            frames.append(data)
            ready.set()

        store.get = fetch
        result = await provider.visible_tiles(*args, preview, retries.append)
        assert len(frames) == 1 and len(frames[0]) == 1
        assert len(result) == 3 and retries == [0]
        assert len(await provider.visible_tiles(*args, preview, retries.append)) == 4
        assert len(calls) == 5 and calls[3] == calls[4]

    asyncio.run(run())


def test_pan_acknowledges_new_position_even_on_uniform_map(monkeypatch):
    import asyncio
    from types import SimpleNamespace

    async def run():
        feed = panel_boards.Boards(
            SimpleNamespace(async_add_executor_job=asyncio.to_thread),
            {},
            asyncio.Event(),
            False,
            {7: {"card": "map", "settings": {}}},
        )
        feed.select(7, {})
        targets = panel_boards.MapTargets(12)
        targets.append(((0, 0, 10, 10), "+"))
        monkeypatch.setattr(panel_boards, "render", lambda *args: (b"uniform", targets))
        for dx, expected in [(0, 1), (-180, 2), (90, 3), (0, 3)]:
            if dx:
                feed.gesture(feed.serial, 0, 460, 212, dx, 0)
            feed.job = asyncio.create_task(feed.load([], datetime.now(UTC), None))
            await feed.job
            assert feed.serial == expected
        assert feed.pan == (90, 0)

    asyncio.run(run())


def test_conditional_navigation_changes_with_state():
    key = "binary_sensor.gate"
    opts = {"entity": key, "state": "on"}
    rooms = {7: {"card": "conditional", "settings": opts}}
    for value, expected in [
        ("off", [0]),
        ("on", [7, 0]),
        ("unknown", [0]),
        ("unavailable", [0]),
    ]:
        assert (
            panel_boards.visible_tabs([7, 0], rooms, {key: State(key, value)})
            == expected
        )
    assert panel_boards.visible_tabs([7], rooms, {}) == [7]
    assert not panel_boards.condition(
        {"state_not": "a"}, State("input_text.pin", "b", {"mode": "password"})
    )


def test_overlay_filter_mixed_stack_and_text(monkeypatch):
    now = datetime(2026, 1, 1, 13, 5, tzinfo=UTC)
    rows = [
        (112 + i, key, key, str(i), State(key, str(i)))
        for i, key in enumerate(["sensor.a", "sensor.b", "sensor.c"])
    ]

    def draw(kind, opts):
        return panel_canvas.render(
            kind, opts, rows, now, False, {}, None, None, 0, (0, 0), 0
        )

    assert [a for _, a in draw("entity-filter", {"state": "1"})[1]] == [113]
    assert [a for _, a in draw("entity-filter", {"state_not": "1"})[1]] == [112, 114]
    assert not draw("entity-filter", {"state": "4"})[1]
    opts = {
        "clock": True,
        "children": {
            "sensor.a": "heading",
            "sensor.b": "history-graph",
            "sensor.c": "gauge",
        },
    }
    jpeg, targets = draw("vertical-stack", opts)
    assert [a for _, a in targets] == [113, 114]
    assert preview("vertical-stack", jpeg).size == (1024, 600)
    with pytest.raises(ValueError):
        panel_boards.validate({"card": "grid", "settings": opts}, ["sensor.a"])
    labels = []
    monkeypatch.setattr(
        panel_canvas.Canvas,
        "text",
        lambda self, x, y, label, *args, **kwargs: labels.append(label),
    )
    draw(
        "markdown",
        {
            "content": "{{ states('sensor.a') }} {sensor.b} {{ states('sensor.foreign') }}"
        },
    )
    assert labels == ["0 1 —"]
    labels.clear()
    draw("clock", {"hide_date": True, "twelve": True})
    assert labels == ["01:05 PM"]
    labels.clear()
    draw("clock", {"seconds": True, "time_zone": "Pacific/Auckland"})
    assert labels == ["02:05:00", "2026-01-02"]
    with pytest.raises(ValueError):
        panel_boards.validate(
            {"card": "clock", "settings": {"time_zone": "../bad"}}, []
        )


def test_statistic_uses_recorder_extremes_and_counter_endpoints(monkeypatch):
    now = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)
    end = now.replace(minute=0).timestamp()
    key = "sensor.demo"
    rows = [(112, key, "Example", "0", State(key, "0", {"unit_of_measurement": "W"}))]
    data = {
        key: [
            {
                "start": end - h * 3600,
                "max": 80 + h,
                "min": 10 - h,
                "mean": 20 + h,
                "sum": 110 - h * 5,
            }
            for h in (3, 2, 1)
        ]
    }
    observed = []
    monkeypatch.setattr(
        panel_canvas,
        "lists",
        lambda c, kind, values, opts, index: observed.append(values[0][3]),
    )
    for agg in ("mean", "max", "min", "change", "change"):
        panel_canvas.statistic(None, rows, {"aggregate": agg, "hours": 2}, data, 0, now)
        if agg == "change":
            data[key] = data[key][1:]
    assert observed == ["21.5 W", "82 W", "8 W", "10 W", "—"]


def test_calendar_moves_across_year_and_returns_today(monkeypatch):
    from unittest.mock import Mock

    now = datetime(2026, 1, 15, tzinfo=UTC)
    labels = []
    monkeypatch.setattr(
        panel_canvas.Canvas,
        "text",
        lambda self, x, y, label, *args, **kwargs: labels.append(label),
    )
    board = panel_boards.Boards(Mock(), {}, Mock(), False, {})
    board.room = {"card": "date", "settings": {}}
    board.serial = 1
    board.index = 0
    for x, label in [
        (80, "12 / 2025"),
        (908, "01 / 2026"),
        (908, "02 / 2026"),
        (494, "01 / 2026"),
    ]:
        c = panel_canvas.Canvas(False)
        panel_canvas.calendar(c, now, board.index)
        board.targets = c.targets
        board.touch(1, x, 27)
        labels.clear()
        panel_canvas.calendar(panel_canvas.Canvas(False), now, board.index)
        assert label in labels
        if label == "02 / 2026":
            assert 28 in labels and 29 not in labels


def test_hourly_bars_do_not_bridge_missing_counters():
    now = datetime(2026, 1, 1, 12, 30, tzinfo=UTC)
    end = now.replace(minute=0).timestamp()
    samples = [
        {"start": end - h * 3600, "sum": v}
        for h, v in ((5, 10), (4, 16), (2, 30), (1, 24))
    ]
    points = dict(panel_canvas.hourly_points(samples, "change", end - 14400, end))
    assert points == {end - 14400: 6, end - 7200: None, end - 3600: -6}
    rows = [(112 + i, f"sensor.x{i}", "Meter", "0", None) for i in range(8)]
    frame, targets = panel_canvas.render(
        "statistics-graph",
        {"aggregate": "change", "bars": True},
        rows,
        now,
        False,
        {row[1]: samples for row in rows},
        None,
        None,
        0,
        (0, 0),
        0,
    )
    assert len(targets) == 8
    assert preview("statistics-graph", frame).size == (1024, 600)


def test_conditional_page_with_dynamic_limits_and_alternatives():
    key, limit, mode = "sensor.temp", "input_number.limit", "select.mode"
    states = {
        key: State(key, "21"),
        limit: State(limit, "20"),
        mode: State(mode, "eco"),
    }
    settings = {
        "entity": key,
        "above": limit,
        "below": "24",
        "rules": [{"entity": mode, "operator": "state", "value": "auto, eco"}],
    }
    page = panel_boards.validate(
        {"card": "conditional", "settings": settings}, list(states)
    )

    def shown():
        return panel_boards.visible_tabs([7, 0], {7: page}, states) == [7, 0]

    assert shown()
    assert panel_boards.visible_tabs(
        [7, 0],
        {7: page},
        states,
        {limit: {"visibility": "state", "states": ["hidden"]}},
    ) == [0]
    states[limit] = State(limit, "21")
    assert not shown()
    settings["match_any"] = True
    states[key] = State(key, "unavailable")
    assert shown()
    states[mode] = State(mode, "off")
    assert not shown()
    settings["rules"][0]["operator"] = "state_not"
    assert shown()
    states[mode] = State(mode, "unavailable")
    assert not shown()
    for value in ("sensor.unselected", "nan", ""):
        with pytest.raises(ValueError):
            panel_boards.validate(
                {"card": "conditional", "settings": {**settings, "above": value}},
                list(states),
            )


@pytest.mark.parametrize(
    "layout",
    ["entities", "glance", "grid", "gauge", "horizontal-stack", "vertical-stack"],
)
def test_filter_each_value_with_ranges_and_or(layout):
    rows = [
        (112 + i, f"sensor.v{i}", "Meter", value, State(f"sensor.v{i}", value))
        for i, value in enumerate(("9", "10", "11", "12", "unavailable"))
    ]
    opts = {"above": "9", "below": "12", "content_layout": layout}

    def targets():
        _, hits = panel_canvas.render(
            "entity-filter",
            opts,
            rows,
            datetime.now(UTC),
            False,
            {},
            None,
            None,
            0,
            (0, 0),
            0,
        )
        return [s for _, s in hits]

    assert targets() == [113, 114]
    opts.update(above="11", below="10", match_any=True)
    assert targets() == [112, 115]
    opts["rules"] = [{"operator": "state", "value": "10,11"}]
    assert targets() == [112, 113, 114, 115]
    with pytest.raises(ValueError):
        panel_boards.validate(
            {"card": "entity-filter", "settings": {**opts, "above": "sensor.other"}},
            ["sensor.a"],
        )


def test_panel_rules_without_primary_comparison():
    from custom_components.bticino_c3x2 import panel_conditions as rules

    key, limit = "sensor.load", "input_number.limit"
    states = {key: State(key, "2"), limit: State(limit, "3")}
    opts = {
        "entity": key,
        "rules": [{"entity": key, "operator": "above", "value": limit}],
    }
    rules.validate(opts, list(states), True)
    assert set(rules.dependencies(opts)) == {key, limit}
    assert not rules.condition(opts, states[key], states)
    states[limit] = State(limit, "1")
    assert rules.condition(opts, states[key], states)
    states[limit] = State(limit, "unavailable")
    assert not rules.condition(opts, states[key], states)
    assert not rules.condition(opts, states[key], {})
    filtered = {"rules": [{"operator": "state", "value": "off"}]}
    rules.validate(filtered, [key], False)
    assert not list(rules.dependencies(filtered))
    assert rules.condition(filtered, State(key, "off"))
    assert not rules.condition(filtered, states[key])
    for invalid in (
        {"state": "on,"},
        {"content_layout": "invalid"},
        {"state": " "},
        {"rules": [{}]},
    ):
        with pytest.raises(ValueError):
            rules.validate(invalid, [key], False)


@pytest.mark.parametrize("op", ["at_most", "at_least"])
def test_attribute_comparisons_use_raw_values_and_exact_thresholds(op):
    from custom_components.bticino_c3x2 import panel_conditions

    entity = "light.test"
    limit = "number.threshold"
    rule = {"operator": op, "attribute": "brightness", "value": "128"}
    opts = {"rules": [rule]}
    panel_conditions.validate(opts, [entity], False)
    state = State(entity, "off", {"brightness": 128})
    assert panel_conditions.condition(opts, state)
    for invalid in (None, False, "unknown", [], "not numeric"):
        assert not panel_conditions.condition(
            opts, State(entity, "on", {"brightness": invalid})
        )
    rule.update(entity=entity, value=limit)
    opts["entity"] = entity
    room = panel_boards.validate(
        {"card": "conditional", "settings": opts}, [entity, limit]
    )
    states = {entity: state, limit: State(limit, "128")}
    assert panel_boards.visible_tabs([0, 7], {7: room}, states) == [0, 7]
    states[limit] = State(limit, "127" if op == "at_most" else "129")
    assert panel_boards.visible_tabs([0, 7], {7: room}, states) == [0]
    rule["attribute"] = "access_token"
    with pytest.raises(ValueError):
        panel_conditions.validate(opts, [entity, limit], True)
    assert not panel_conditions.condition(opts, state, states)


def test_attribute_filter_rendering_and_hit_targets():
    opts = {
        "rules": [
            {"attribute": "hvac_action", "operator": "state_not", "value": "idle,off"}
        ]
    }
    rows = [
        (
            112 + i,
            f"climate.v{i}",
            "Room",
            "heat",
            State(f"climate.v{i}", "heat", attrs),
        )
        for i, attrs in enumerate(
            ({}, {"hvac_action": "idle"}, {"hvac_action": "heating"})
        )
    ]
    image, hits = panel_canvas.render(
        "entity-filter",
        opts,
        rows,
        datetime.now(UTC),
        False,
        {},
        None,
        None,
        0,
        (0, 0),
        0,
    )
    assert image and [slot for _, slot in hits] == [114]


def test_conditional_rules_only_roundtrip():
    from custom_components.bticino_c3x2 import panel_card_flow

    key = "switch.entry"
    room = {"card": "conditional", "entities": [key], "settings": {}}
    rule = {"entity": key, "operator": "state", "value": "on"}
    panel_card_flow.save(room, panel_card_flow.form(room)({"rules": [rule]}))
    opts = room["settings"]
    assert "entity" not in opts
    for value, visible in [("on", True), ("off", False)]:
        state = State(key, value)
        tabs = panel_boards.visible_tabs([1, 2], {2: room}, {key: state})
        assert (2 in tabs) is visible
        _, hits = panel_canvas.render(
            "conditional",
            opts,
            [(7, key, "Entry", value, state)],
            datetime.now(UTC),
            False,
            {},
            None,
            None,
            0,
            (0, 0),
            0,
        )
        assert bool(hits) is visible
    with pytest.raises(ValueError):
        panel_card_flow.save(room, {"above": "5", "rules": [rule]})


def test_graph_keeps_old_peaks_gaps_and_recent_changes(monkeypatch):
    from homeassistant.components.recorder import history

    now = datetime.now(UTC)
    key = "sensor.meter"
    samples = [
        State(
            key,
            {2: "99", 3: "unavailable", 4: "-15"}.get(i, "4"),
            last_updated=now - timedelta(seconds=1800 - i),
        )
        for i in range(1800)
    ]

    def read(hass, start, end, entity, **kwargs):
        assert kwargs["no_attributes"]
        return {entity: samples[::-1][: kwargs["limit"]]}

    monkeypatch.setattr(history, "state_changes_during_period", read)
    data = panel_boards._history(None, [key, "text.secret"], 1, False, True)
    kept = data[key]
    assert set(data) == {key}
    assert kept[0] is samples[0] and kept[-1] is samples[-1]
    assert [s.state for s in kept if s.state != "4"] == ["99", "unavailable", "-15"]
    assert len(kept) <= 640
    assert panel_boards._history(None, [key], 1, False)[key] == samples[-128:]
    assert panel_boards._graph_samples(samples[:12], now.timestamp(), 1) == samples[:12]


@pytest.mark.parametrize("status", [403, 429, 503])
def test_tile_pause_and_size_limit(monkeypatch, status):
    import asyncio
    from unittest.mock import Mock

    from custom_components.bticino_c3x2 import panel_map_tiles as provider

    class Reply:
        content_type = "image/png"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def iter_chunked(self, size):
            yield b"\x89PNG\r\n\x1a\n"
            for _ in range(16):
                yield bytes(size)

    async def run():
        reply = Reply()
        reply.status = status
        reply.headers = {"Retry-After": "120"}
        reply.content = reply
        client = Mock()
        client.get.return_value = reply
        cache = provider.TileCache(client, "1")
        monkeypatch.setattr(provider, "monotonic", lambda: 10)
        assert await cache.get((1, 0, 0)) is None
        assert cache.pause_until == 130
        assert await cache.get((1, 1, 1)) is None
        assert client.get.call_count == 1
        monkeypatch.setattr(provider, "monotonic", lambda: 131)
        reply.status = 200
        assert await cache.get((1, 1, 1)) is None
        assert client.get.call_count == 2 and not cache.entries and cache.size == 0

    asyncio.run(run())
