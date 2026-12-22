"""The station's outdoor units and its ring call.

Ported from ``bticino_c300x``. There the device agent keeps both and Home
Assistant mirrors them (its ``docs/dev/multi-outdoor-units.md``): the units
of ``native_agent/src/outdoor_units.c``, camera or audio only of
``unit_media.c``, the ring's unit of ``call_table.c`` and the names of
``call_registry.py``. The C3X2 agent keeps neither, so Home Assistant builds
them from the station's module inventory and from the bus frames the agent
relays.

The default unit is the inventory's unit at address 20, else its first
outdoor unit, so a station whose only entrance is not at 20 has its default;
no unit is assumed without an inventory row. A unit's door state is that of its last ``*8*65/66*<where>##`` frame.
"""

import re
from dataclasses import dataclass, replace

from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_send

from . import bus_frames
from .api import DOMAIN, runtime
from .bus_frames import IDLE_STATUS, unit_address_valid
from .door_session import FACTORY_ENTRANCE

SIGNAL_RING_UPDATED = f"{DOMAIN}_ring_updated"
SIGNAL_CALLS_CHANGED = f"{DOMAIN}_calls_changed"
SIGNAL_OUTDOOR_UNITS_CHANGED = f"{DOMAIN}_outdoor_units_changed"
SIGNAL_DOORS_CHANGED = f"{DOMAIN}_doors_changed"
CONF_OUTDOOR_UNITS = "outdoor_units"

MAX_OUTDOOR_UNITS = 16
WHERE_MAX_LENGTH = 23
# Without a caller frame the default unit stands in after this long.
CALLER_WAIT_SECONDS = 1.0
# A ring that nothing ended is over after this long without a change.
RING_TIMEOUT_SECONDS = 90.0
# An answered call ends with the station's idle frame; should that be lost,
# after the longest answered call of the C300X contract.
ANSWERED_TIMEOUT_SECONDS = 180.0

_WHERE = re.compile(r"[0-9]+(?:#[0-9]+)*\Z", re.ASCII)


def where_valid(where):
    return (
        isinstance(where, str)
        and len(where) <= WHERE_MAX_LENGTH
        and _WHERE.fullmatch(where) is not None
    )


def unit_id_from_where(where):
    """A unit's id: its where with '_' for '#' (20#2 -> 20_2)."""
    return where.replace("#", "_")


def action_where(where):
    """The plain address a unit's lock is found by (20#2 -> 20)."""
    return where.partition("#")[0]


@dataclass(frozen=True, slots=True)
class OutdoorUnit:
    """One outdoor unit of the station, with the fields of the C300X contract.

    ``video`` is False for a unit without a camera (audio only), None while
    no ring of it told.
    """

    id: str
    where: str
    action_where: str
    lock_where: str
    name: str
    source: str  # inventory, seen
    default: bool = False
    video: bool | None = None
    # More units at this plain address than the table holds.
    omitted_sibling: bool = False


@dataclass(frozen=True, slots=True)
class Call:
    """The ring in progress, with the fields of the C300X call."""

    call_id: str | None
    kind: str
    state: str
    unit: str | None
    attribution: str
    ring: bus_frames.Ring


class OutdoorUnits:
    """The unit table: the inventory's units, then the ones a frame named."""

    def __init__(self):
        self.default_where = FACTORY_ENTRANCE
        self.items = []
        self.default_index = -1
        self.loaded = False
        # Vetoes only: addresses seen outside the table. None once even
        # these could not all be kept.
        self.omitted = []

    @property
    def default(self):
        if 0 <= self.default_index < len(self.items):
            return self.items[self.default_index]
        return None

    def _note_omitted(self, where):
        if self.omitted is None or where in self.omitted:
            return
        if len(self.omitted) == MAX_OUTDOOR_UNITS:
            self.omitted = None
        else:
            self.omitted.append(where)

    def _add(self, where, name, source):
        if not where_valid(where):
            return -1
        if len(self.items) >= MAX_OUTDOOR_UNITS:
            if source == "seen":
                self._note_omitted(where)
            return -1
        plain = action_where(where)
        self.items.append(
            OutdoorUnit(
                unit_id_from_where(where), where, plain, plain, name or "", source
            )
        )
        return len(self.items) - 1

    def build(self, inventory):
        """Take the station's units as (where, name); seen units stay."""
        seen = [unit for unit in self.items if unit.source == "seen"]
        media = {unit.id: unit.video for unit in self.items}
        self.items = []
        self.default_index = -1
        if not self.loaded:
            self.omitted = []
        self.loaded = True
        left_out = []
        for where, name in inventory:
            if any(unit.where == where for unit in self.items):
                continue
            if self._add(where, name, "inventory") < 0 and where_valid(where):
                left_out.append(where)
        for where in left_out:
            for index, unit in enumerate(self.items):
                if unit.action_where == action_where(where):
                    self.items[index] = replace(unit, omitted_sibling=True)
        # The unit at the default address, else the one behind an apartment
        # interface there (20#2 for 20), is the default unit. Its id is the
        # default address's, so the unit keeps its identity.
        for exact in (True, False):
            for index, unit in enumerate(self.items):
                if self.default_index < 0 and self.default_where == (
                    unit.where if exact else unit.action_where
                ):
                    self.default_index = index
        if self.default_index >= 0:
            self.items[self.default_index] = replace(
                self.items[self.default_index],
                id=unit_id_from_where(self.default_where),
                default=True,
            )
        else:
            # No unit at the factory address: the inventory's first outdoor
            # unit is the main entrance (C300X's order when its default
            # address shows no unit). It keeps its own id.
            for index, unit in enumerate(self.items):
                if unit_address_valid(unit.where):
                    self.default_index = index
                    self.items[index] = replace(unit, default=True)
                    break
        for unit in seen:
            kept = self.find_id(unit.id)
            if kept is None:
                if len(self.items) < MAX_OUTDOOR_UNITS:
                    self.items.append(unit)
                else:
                    self._note_omitted(unit.where)
            elif kept.where != unit.where:
                self._note_omitted(unit.where)
        self.items = [
            replace(unit, video=media.get(unit.id, unit.video)) for unit in self.items
        ]

    def find_id(self, unit_id):
        return next((unit for unit in self.items if unit.id == unit_id), None)

    def unique_caller(self, where):
        """A qualified caller must match exactly, a plain one must be unique."""
        qualified = "#" in where
        if not qualified and self.omitted is None:
            return None
        found = None
        for unit in self.items:
            if (unit.where if qualified else unit.action_where) != where:
                continue
            if found is not None or (not qualified and unit.omitted_sibling):
                return None
            found = unit
        if found is not None and not qualified:
            for omitted in self.omitted:
                if action_where(omitted) == where and omitted != found.where:
                    return None
        return found

    def _find_action(self, action, want_plain):
        """The unit at this plain address, the default unit first."""
        found = -1
        for index, unit in enumerate(self.items):
            if unit.action_where != action or (
                want_plain and unit.where != unit.action_where
            ):
                continue
            if index == self.default_index:
                return index
            if found < 0:
                found = index
        return found

    def note_caller(self, where):
        """The unit a frame names, by its full or its plain address.

        A new one is added as seen. Returns the unit, or None for an invalid
        address or a full table, and whether the units changed.
        """
        if not where_valid(where):
            return None, False
        for unit in self.items:
            if unit.where == where:
                return unit, False
        action = action_where(where)
        index = self._find_action(action, action != where)
        if index >= 0:
            unit = self.items[index]
            if action != where and unit.source != "inventory":
                # A unit known without its qualifier learns the caller's.
                unit = self.items[index] = replace(unit, where=where)
                return unit, True
            if action != where:
                # The plain inventory row keeps its address.
                self._note_omitted(where)
            return unit, False
        if (unit := self.find_id(unit_id_from_where(where))) is not None:
            return unit, False
        index = self._add(where, "", "seen")
        return (self.items[index], True) if index >= 0 else (None, False)

    def learn_video(self, unit_id, video):
        """Keep whether the unit has a camera; true when that changed."""
        for index, unit in enumerate(self.items):
            if unit.id == unit_id and unit.video is not video:
                self.items[index] = replace(unit, video=video)
                return True
        return False

    def stored(self):
        """What survives a restart: the seen units and what rings told."""
        return {
            "seen": [
                [unit.id, unit.where] for unit in self.items if unit.source == "seen"
            ],
            "media": {
                unit.id: unit.video for unit in self.items if unit.video is not None
            },
        }

    def load_stored(self, raw):
        """Add the kept seen units and set every unit's camera from the store."""
        if not isinstance(raw, dict):
            return
        seen = raw.get("seen")
        for line in seen[:MAX_OUTDOOR_UNITS] if isinstance(seen, list) else ():
            if (
                not isinstance(line, list)
                or len(line) != 2
                or not isinstance(line[0], str)
                or not where_valid(line[1])
            ):
                continue
            unit_id, where = line
            plain = action_where(where)
            # Its id is its where's, or its plain address once it learned a
            # qualifier. A unit the inventory names now is not added again.
            if unit_id not in (unit_id_from_where(where), plain):
                continue
            unit = self.find_id(unit_id)
            if unit is not None:
                if unit.where != where:
                    self._note_omitted(where)
                continue
            if (where == plain and self._find_action(plain, False) >= 0) or any(
                known.where == where for known in self.items
            ):
                continue
            index = self._add(where, "", "seen")
            if index >= 0:
                self.items[index] = replace(self.items[index], id=unit_id)
        media = raw.get("media")
        for unit_id, video in media.items() if isinstance(media, dict) else ():
            if type(video) is bool:
                self.learn_video(unit_id, video)


class CallRegistry:
    """Units and the ring call of one station."""

    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.table = OutdoorUnits()
        self.call = None
        self._inventory = None
        self._timer = None
        # Set by close(): late frames of an unloaded entry change nothing.
        self.closed = False
        # Unit id -> "open" or "closed", of the units a door frame named.
        self.doors = {}

    # --- units ---------------------------------------------------------------

    @property
    def loaded(self):
        return self.table.loaded

    @property
    def units(self):
        return {unit.id: unit for unit in self.table.items}

    @property
    def default_unit(self):
        unit = self.table.default
        return unit.id if unit is not None else None

    def unit(self, unit_id):
        return self.table.find_id(unit_id) if unit_id is not None else None

    def unit_name(self, unit_id):
        """The station's name of the unit, None when it has none."""
        unit = self.unit(unit_id)
        return unit.name or None if unit is not None else None

    @callback
    def set_status(self, status):
        """Take the inventory's outdoor units of a status read."""
        inventory = tuple((unit.address, unit.name) for unit in status.outdoor_units)
        if self.table.loaded and inventory == self._inventory:
            return
        first = not self.table.loaded
        before = list(self.table.items)
        self._inventory = inventory
        self.table.build(inventory)
        if first:
            self.table.load_stored(self.entry.data.get(CONF_OUTDOOR_UNITS))
        if not first and before != self.table.items:
            self._units_changed()

    def _units_changed(self):
        stored = self.table.stored()
        # Refreshing configured units alone must not create an empty call history.
        previous = self.entry.data.get(CONF_OUTDOOR_UNITS)
        if previous != stored and (previous is not None or any(stored.values())):
            self.hass.config_entries.async_update_entry(
                self.entry, data={**self.entry.data, CONF_OUTDOOR_UNITS: stored}
            )
        async_dispatcher_send(
            self.hass, SIGNAL_OUTDOOR_UNITS_CHANGED, self.entry.entry_id
        )

    # --- the ring call -------------------------------------------------------

    @property
    def current_call(self):
        call = self.call
        return call if call is not None and call.state != "ended" else None

    def _calls_changed(self):
        # Doorbell automations may read the camera immediately on the same
        # event loop turn. Publish the call attributes before the ring event.
        async_dispatcher_send(self.hass, SIGNAL_CALLS_CHANGED, self.entry.entry_id)
        async_dispatcher_send(self.hass, SIGNAL_RING_UPDATED, self.entry.entry_id)

    def _arm(self, seconds, action):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self.closed:
            self._timer = self.hass.loop.call_later(seconds, action)

    @callback
    def close(self):
        """End for good: no timer stays, later frames are ignored."""
        self.closed = True
        self._cancel()

    def _cancel(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    @callback
    def _fallback(self):
        """No caller frame came: the default unit stands in."""
        call = self.current_call
        default = self.default_unit
        self._arm(RING_TIMEOUT_SECONDS, self._end)
        if call is None or call.unit is not None or default is None:
            return
        self.call = replace(call, unit=default, attribution="default_fallback")
        self._calls_changed()

    @callback
    def _end(self):
        self._cancel()
        if self.current_call is not None:
            self.call = replace(self.call, state="ended")
            self._calls_changed()

    @callback
    def frame(self, frame, call_id=None):
        """One bus frame as the agent relayed it; the same frame may come twice."""
        if self.closed or not isinstance(frame, str) or not self.table.loaded:
            return
        if door := bus_frames.door(frame):
            state, where = door
            # Only a known unit at exactly the frame's address has this door.
            # A lock at another address is no outdoor unit: it adds none.
            unit = next((u for u in self.table.items if u.where == where), None)
            if unit is not None and self.doors.get(unit.id) != state:
                self.doors[unit.id] = state
                async_dispatcher_send(
                    self.hass, SIGNAL_DOORS_CHANGED, self.entry.entry_id
                )
        elif ring := bus_frames.ring(frame):
            call = self.current_call
            if call is None:
                # While the ring waits for its caller frame its unit is not known.
                self.call = Call(call_id, "ring", "ringing", None, "pending", ring)
                self._arm(CALLER_WAIT_SECONDS, self._fallback)
                self._calls_changed()
            elif call.ring == ring and call.call_id is None and call_id is not None:
                self.call = replace(call, call_id=call_id)
                self._calls_changed()
        elif caller := bus_frames.caller(frame):
            self._caller(caller[1], caller[0])
        elif answer := bus_frames.answer(frame):
            if (
                (call := self.current_call) is not None
                and call.state == "ringing"
                and call.ring == answer
            ):
                self.call = replace(call, state="answered")
                self._arm(ANSWERED_TIMEOUT_SECONDS, self._end)
                self._calls_changed()
        elif frame == IDLE_STATUS:
            # The station reported that every call and view is over.
            self._end()

    def _caller(self, where, mode):
        """The caller frame names the unit of the live ring, also after the fallback."""
        call = self.current_call
        if call is None:
            return
        unit, changed = self.table.note_caller(where)
        if unit is None:
            if changed:
                self._units_changed()
            return
        # Learning needs an exact qualified address or a unique plain one.
        if (
            mode in ("2", "4")
            and (known := self.table.unique_caller(where)) is not None
            and known.id == unit.id
            and self.table.learn_video(unit.id, mode == "4")
        ):
            changed = True
        if changed:
            self._units_changed()
        if (call.unit, call.attribution) != (unit.id, "caller_frame"):
            self.call = replace(call, unit=unit.id, attribution="caller_frame")
            if call.state == "ringing":
                self._arm(RING_TIMEOUT_SECONDS, self._end)
            self._calls_changed()


def entry_call_registry(entry):
    return runtime(entry, "units")


def default_unit_id(entry):
    """The default outdoor unit, the factory entrance while there is no registry."""
    registry = entry_call_registry(entry)
    return registry.default_unit if registry is not None else FACTORY_ENTRANCE


def _status_table(entry):
    """The units of the last status read, for an entry without a registry."""
    table = OutdoorUnits()
    status = runtime(entry, "data")
    table.build(
        (unit.address, getattr(unit, "name", ""))
        for unit in getattr(status, "outdoor_units", ())
    )
    return table


def tvcc_units(entry):
    """The station's CCTV cameras as units a view can show, in inventory order.

    The station opens one by the same view as an outdoor unit's; it never
    rings and has no lock.
    """
    status = runtime(entry, "data")
    return tuple(
        OutdoorUnit(
            unit_id_from_where(module.address),
            module.address,
            module.address,
            module.address,
            module.name,
            "tvcc",
            video=True,
        )
        for module in getattr(status, "equipment", ())
        if module.kind == "BNTVCC" and unit_address_valid(module.address)
    )


def tvcc_unit(entry, unit_id):
    return next((u for u in tvcc_units(entry) if u.id == unit_id), None)


def view_unit(entry, unit_id=None):
    """The known outdoor unit a view shows: unit_id's, else the default unit.

    None for a unit nobody named, one without a camera and an address the
    station's view frame cannot carry.
    """
    registry = entry_call_registry(entry)
    table = (
        registry.table
        if registry is not None and registry.loaded
        else _status_table(entry)
    )
    unit = table.find_id(unit_id) if unit_id is not None else table.default
    if unit is None and unit_id is not None:
        unit = tvcc_unit(entry, unit_id)
    if unit is None or unit.video is False or not unit_address_valid(unit.where):
        return None
    return unit


def ringing_unit(entry):
    """The id of the unit whose ring is in progress, None while not named."""
    registry = entry_call_registry(entry)
    call = registry.current_call if registry is not None else None
    return call.unit if call is not None else None


def current_call_attributes(entry):
    """The current call and the default unit, named as on the C300X camera."""
    registry = entry_call_registry(entry)
    call = registry.current_call if registry is not None else None
    return {
        "default_unit": default_unit_id(entry),
        "call_id": call.call_id if call is not None else None,
        "call_kind": call.kind if call is not None else None,
        "call_attribution": call.attribution if call is not None else None,
        "call_state": call.state if call is not None else None,
        "call_unit": call.unit if call is not None else None,
        "call_unit_name": registry.unit_name(call.unit) if call is not None else None,
    }
