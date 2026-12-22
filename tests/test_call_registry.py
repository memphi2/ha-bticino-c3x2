"""Outdoor units and the ring's unit, as ported from the C300X agent."""

import asyncio
from types import SimpleNamespace

from custom_components.bticino_c3x2 import call_registry
from custom_components.bticino_c3x2.call_registry import CallRegistry, OutdoorUnits

RING = "*8*1#1#4#21*11##"
IDLE = "*#8**35*0*0*0##"


def table(*inventory):
    units = OutdoorUnits()
    units.build(inventory)
    return units


def ids(units):
    return [(unit.id, unit.where, unit.source) for unit in units.items]


def test_inventory_names_the_units_and_the_default():
    units = table(("21", "Garden"), ("20", "Gate"), ("20", "Twice"), ("x", "Bad"))
    assert ids(units) == [("21", "21", "inventory"), ("20", "20", "inventory")]
    assert units.default.id == "20" and units.default.default
    assert not units.items[0].default and units.items[0].lock_where == "21"
    # The unit behind an apartment interface at the default address keeps the
    # default address's id; another qualified unit has its own.
    units = table(("21#2", "Garden"), ("20#2", "Gate"))
    assert ids(units) == [("21_2", "21#2", "inventory"), ("20", "20#2", "inventory")]
    assert units.default.action_where == "20"
    # The exact address wins over a qualified one.
    units = table(("20#2", "Flat"), ("20", "Gate"))
    assert units.default.where == "20" and units.items[0].id == "20_2"
    # A station whose only entrance is not at the factory address: that unit
    # is the default and keeps its own id.
    units = table(("21", "Garden"))
    assert units.default.id == "21" and units.default.default
    assert ids(units) == [("21", "21", "inventory")]
    # Several units and none at the factory address: the inventory's first.
    units = table(("22#3", "Yard"), ("21", "Garden"))
    assert units.default.id == "22_3" and not units.items[1].default
    # What is no outdoor unit's address is never the default; no row, no default.
    units = table(("11", "Indoor"), ("21", "Garden"))
    assert units.default.id == "21"
    assert table(("11", "Indoor")).default is None
    assert table().default is None
    assert table().items == [] and table().loaded


def test_a_caller_names_a_known_unit_or_adds_a_seen_one():
    units = table(("20", "Gate"))
    for refused in ("", "#20", "20#", "20##2", "2a", "2" * 24, None, 21):
        assert units.note_caller(refused) == (None, False)
    assert units.note_caller("20") == (units.default, False)
    # The plain inventory row keeps its address for a qualified caller.
    assert units.note_caller("20#2") == (units.default, False)
    assert units.default.where == "20" and units.omitted == ["20#2"]
    unit, changed = units.note_caller("21")
    assert changed and (unit.id, unit.where, unit.source) == ("21", "21", "seen")
    assert unit.video is None and not unit.default
    assert units.note_caller("21") == (unit, False)
    # A seen unit known by its plain address learns the caller's qualifier
    # and keeps its id; the plain address names it afterwards.
    learned, changed = units.note_caller("21#3")
    assert changed and (learned.id, learned.where) == ("21", "21#3")
    assert units.note_caller("21") == (learned, False)
    assert len(units.items) == 2
    # Another qualifier at that address is another unit.
    other, changed = units.note_caller("21#4")
    assert changed and (other.id, other.where) == ("21_4", "21#4")
    # Seen units survive a new inventory; one the inventory names now is its.
    units.build((("20", "Gate"), ("21#4", "Yard")))
    assert ids(units) == [
        ("20", "20", "inventory"),
        ("21_4", "21#4", "inventory"),
        ("21", "21#3", "seen"),
    ]


def test_the_table_is_bounded():
    units = table(*((f"2{n}", "") for n in range(20)))
    assert len(units.items) == call_registry.MAX_OUTDOOR_UNITS
    assert units.note_caller("260") == (None, False) and units.omitted == ["260"]
    # A unit left out of the table makes its plain address ambiguous.
    units = table(*((f"2{n}#1", "") for n in range(16)), ("20#2", ""))
    assert units.items[0].omitted_sibling and units.unique_caller("20") is None
    assert units.unique_caller("20#1") is units.items[0]


def test_a_unit_s_camera_is_learned_from_a_unique_caller_only():
    units = table(("20", "Gate"), ("21#1", "A"), ("21#2", "B"))
    assert units.unique_caller("20").id == "20"
    assert units.unique_caller("21") is None
    assert units.unique_caller("21#2").id == "21_2"
    assert units.unique_caller("22") is None
    assert units.learn_video("20", False) and not units.learn_video("20", False)
    assert units.learn_video("20", True) and not units.learn_video("29", True)
    # A qualified caller at the plain row's address makes the plain one ambiguous.
    units.note_caller("20#5")
    assert units.unique_caller("20") is None


def test_seen_units_and_cameras_come_back_from_the_store():
    units = table(("20", "Gate"))
    units.note_caller("21")
    units.note_caller("21#3")
    units.note_caller("22#2")
    units.learn_video("21", False)
    units.learn_video("20", True)
    stored = units.stored()
    assert stored == {
        "seen": [["21", "21#3"], ["22_2", "22#2"]],
        "media": {"20": True, "21": False},
    }
    again = table(("20", "Gate"))
    again.load_stored(stored)
    assert again.items == units.items
    # Anything else in the store is left out.
    for raw in (None, [], {"seen": "21", "media": []}):
        other = table(("20", "Gate"))
        other.load_stored(raw)
        assert ids(other) == [("20", "20", "inventory")]
    other.load_stored(
        {
            "seen": [
                ["21", "21", "more"],
                ["9", "21"],
                [21, "21"],
                ["21", "2x"],
                ["20", "20"],
                ["20", "20#7"],
                "text",
                ["23", "23#1"],
            ],
            "media": {"20": "yes", "23": False, "99": True},
        }
    )
    assert ids(other) == [("20", "20", "inventory"), ("23", "23#1", "seen")]
    assert other.omitted == ["20#7"]
    assert (other.items[0].video, other.items[1].video) == (None, False)


class Home:
    def __init__(self, loop):
        self.loop = loop
        self.sent = []
        self.config_entries = SimpleNamespace(async_update_entry=self.update)

    def update(self, entry, data):
        entry.data = data


def registry(monkeypatch, *inventory, data=None):
    hass = Home(asyncio.get_running_loop())
    monkeypatch.setattr(
        call_registry,
        "async_dispatcher_send",
        lambda _hass, signal, entry_id: hass.sent.append(
            {
                call_registry.SIGNAL_OUTDOOR_UNITS_CHANGED: "units",
                call_registry.SIGNAL_CALLS_CHANGED: "calls",
                call_registry.SIGNAL_RING_UPDATED: "ring",
                call_registry.SIGNAL_DOORS_CHANGED: "doors",
            }[signal]
        ),
    )
    entry = SimpleNamespace(entry_id="entry", data=dict(data or {}))
    units = CallRegistry(hass, entry)
    status = SimpleNamespace(
        outdoor_units=[SimpleNamespace(address=a, name=n) for a, n in inventory]
    )
    return hass, entry, units, status


def test_a_ring_is_named_by_its_caller_frame(monkeypatch):
    async def exercise():
        hass, entry, units, status = registry(monkeypatch, ("20", "Gate"))
        # Before the inventory is read no frame counts.
        units.frame(RING)
        assert units.current_call is None and not units.loaded
        units.set_status(status)
        assert units.default_unit == "20" and list(units.units) == ["20"]
        assert hass.sent == [] and entry.data == {}
        # A caller frame without a ring, a view's caller and other frames: nothing.
        for frame in ("*8*9#1#4*21##", "*8*9#5#4*21##", "*8*1#5#4#20*11##", None, 7):
            units.frame(frame)
        assert units.current_call is None and list(units.units) == ["20"]
        assert hass.sent == []

        units.frame(RING)
        call = units.current_call
        assert (call.call_id, call.kind, call.state) == (None, "ring", "ringing")
        assert (call.unit, call.attribution) == (None, "pending")
        units.frame("*8*1#1#4#21*99##", "foreign")
        assert units.current_call == call
        # The same ring through the other channel carries its id.
        units.frame(RING, "epoch-7")
        assert units.current_call.call_id == "epoch-7"
        units.frame(RING, "epoch-8")
        assert units.current_call.call_id == "epoch-7"
        units.frame("*8*9#1#4*21##")
        call = units.current_call
        assert (call.unit, call.attribution) == ("21", "caller_frame")
        assert units.unit("21").source == "seen" and units.unit("21").video is True
        assert units.unit_name("21") is None and units.unit_name("20") == "Gate"
        assert entry.data == {
            "outdoor_units": {"seen": [["21", "21"]], "media": {"21": True}}
        }
        assert hass.sent == ["calls", "ring", "calls", "ring", "units", "calls", "ring"]
        # The frame's copy changes nothing.
        units.frame("*8*9#1#4*21##")
        assert hass.sent == ["calls", "ring", "calls", "ring", "units", "calls", "ring"]
        units.frame("*8*2#1#4*11##")
        assert units.current_call.state == "answered"
        # A later caller frame names the real unit, also when answered.
        units.frame("*8*9#1#4*20##")
        assert units.current_call.unit == "20" and units.unit("20").video is True
        units.frame(IDLE)
        assert units.current_call is None and units.call.state == "ended"
        units.frame(IDLE)
        assert hass.sent[-5:] == ["units", "calls", "ring", "calls", "ring"]

        # An audio-only unit is recognised when it rings.
        units.frame("*8*1#1#2#21*11##")
        units.frame("*8*9#1#2*22#2##")
        assert units.current_call.unit == "22_2"
        assert units.unit("22_2").video is False and units.unit("22_2").where == "22#2"
        # A mode that tells nothing of the camera leaves it unknown.
        units.frame("*8*9#1#3*24##")
        assert units.current_call.unit == "24" and units.unit("24").video is None
        units.frame(IDLE)
        # A door frame names no new unit: a lock elsewhere is no outdoor unit.
        units.frame("*8*66*25##")
        assert units.unit("25") is None and units.current_call is None
        assert current(entry, units)["call_unit"] is None

        # A restart keeps what the rings told; the inventory's unit is its own.
        again = CallRegistry(hass, entry)
        again.set_status(status)
        assert again.units == units.units
        status.outdoor_units.append(SimpleNamespace(address="21", name="Garden"))
        sent = len(hass.sent)
        again.set_status(status)
        again.set_status(status)
        assert hass.sent[sent:] == ["units"]
        assert again.unit("21").source == "inventory" and again.unit("21").video is True
        assert again.unit_name("21") == "Garden"
        assert entry.data["outdoor_units"]["seen"] == [
            ["22_2", "22#2"],
            ["24", "24"],
        ]
        units.close()
        again.close()

    asyncio.run(exercise())


def current(entry, units):
    entry.runtime_data = SimpleNamespace(units=units)
    return call_registry.current_call_attributes(entry)


def test_the_default_unit_stands_in_without_a_caller_frame(monkeypatch):
    async def exercise():
        monkeypatch.setattr(call_registry, "CALLER_WAIT_SECONDS", 0.01)
        monkeypatch.setattr(call_registry, "RING_TIMEOUT_SECONDS", 0.05)
        _, entry, units, status = registry(monkeypatch, ("20", "Gate"))
        units.set_status(status)
        assert current(entry, units) == {
            "default_unit": "20",
            "call_id": None,
            "call_kind": None,
            "call_attribution": None,
            "call_state": None,
            "call_unit": None,
            "call_unit_name": None,
        }
        units.frame(RING, "epoch-1")
        assert current(entry, units)["call_attribution"] == "pending"
        await asyncio.sleep(0.03)
        assert current(entry, units) == {
            "default_unit": "20",
            "call_id": "epoch-1",
            "call_kind": "ring",
            "call_attribution": "default_fallback",
            "call_state": "ringing",
            "call_unit": "20",
            "call_unit_name": "Gate",
        }
        # A later caller frame still names the real unit.
        units.frame("*8*9#1#4*21##")
        assert current(entry, units)["call_unit"] == "21"
        assert current(entry, units)["call_attribution"] == "caller_frame"
        # A ring that nothing ends is over after its time.
        await asyncio.sleep(0.1)
        assert units.current_call is None

        # A single entrance that is not at the factory address stands in.
        _, entry, units, status = registry(monkeypatch, ("21", "Garden"))
        units.set_status(status)
        assert current(entry, units)["default_unit"] == "21"
        units.frame(RING)
        await asyncio.sleep(0.03)
        call = units.current_call
        assert (call.unit, call.attribution) == ("21", "default_fallback")
        units.close()
        # Without any outdoor unit nothing stands in.
        _, entry, units, status = registry(monkeypatch)
        units.set_status(status)
        assert current(entry, units)["default_unit"] is None
        units.frame(RING)
        await asyncio.sleep(0.03)
        call = units.current_call
        assert (call.unit, call.attribution) == (None, "pending")
        units.close()
        # An entry that is not set up names the verified entrance.
        assert call_registry.default_unit_id(SimpleNamespace()) == "20"

    asyncio.run(exercise())


def test_closed_registry_ignores_late_frames_and_arms_no_timer():
    hass = SimpleNamespace(loop=asyncio.new_event_loop())
    try:
        registry = CallRegistry(hass, SimpleNamespace(entry_id="e", data={}))
        registry.table.build([("20", "")])
        registry.close()
        registry.frame("*8*1#1#4#21*11##", "epoch-1")
        registry.frame("*8*9#1#4*20##")
        assert registry.call is None and registry._timer is None
        registry._arm(1.0, registry._end)
        assert registry._timer is None
    finally:
        hass.loop.close()
