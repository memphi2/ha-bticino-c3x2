"""The station's other modules: actuators, intercoms and CCTV cameras.

A frame addresses a module by its device type and number: 2 before an
actuator or a camera, 1 before an intercom, then the module's address without
its first digit.
"""

import asyncio

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import translation
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import (
    async_dispatcher_connect,
    async_dispatcher_send,
)

from . import bus_frames
from .api import DOMAIN, runtime
from .control import current_modules, send_frames
from .devices import _beneath_station, station_device
from .session_diagnostics import MAX_AGE
from .targets import press_frames

# The C300X integration's kind of the device each module becomes; the two
# calls without a peer are buttons of the station.
MODELS = {
    "BNOT": "actuator",
    "BNINTINT": "internal_intercom",
    "BNEXTINT": "external_intercom",
    "BNTVCC": "tvcc",
}
# Call kind of each intercom module (WHO 8, WHAT 1 and 3).
SIGNAL_INTERCOM = f"{DOMAIN}_intercom"
CALL_KINDS = {"BNINTINT": 6, "BNEXTINT": 7, "BNGENINT": 6, "BNPAGER": 14}
BUTTONS = {
    "BNOT": "activate",
    "BNINTINT": "intercom_call",
    "BNEXTINT": "intercom_call",
    "BNGENINT": "intercom_general_call",
    "BNPAGER": "intercom_pager_call",
}


def own_address(status):
    """The station's number on the bus, None while the station did not name it."""
    own = status.raw.get("station_address")
    return own if type(own) is int and 0 <= own <= 99 else None


def frames(target, own):
    """The frames this module's button sends; () when it cannot be built."""
    if target.kind in ("BNGENINT", "BNPAGER"):
        if own is None:
            return ()
        return (f"*8*1#{CALL_KINDS[target.kind]}#2#1{own}*4##",)
    if target.kind == "BNOT":
        return press_frames(target.kind, target.address)
    number = target.address[1:]
    if not number.isdecimal():
        return ()
    kind = CALL_KINDS.get(target.kind)
    if kind is None or own is None:
        return ()
    peer = f"1{number}" if target.kind in ("BNINTINT", "BNEXTINT") else "4"
    return (f"*8*1#{kind}#2#1{own}*{peer}##",)


def hangup_frame(kind, own):
    return f"*8*3#{kind}#2*41{own}##"


def accessory_key(target):
    """Kind and address as the C300X integration writes them into unique ids."""
    return f"accessory_{MODELS[target.kind]}_{target.address}"


async def inventory_labels(hass):
    """Look up captions with the same translations used on device pages."""
    prefix = f"component.{DOMAIN}.selector.inventory_text.options."
    texts = await translation.async_get_translations(
        hass, hass.config.language, "selector", {DOMAIN}
    )
    return {
        key.removeprefix(prefix): text
        for key, text in texts.items()
        if key.startswith(prefix)
    }


async def async_load_labels(hass, entry):
    """The translated model names, read once before the devices are named."""
    labels = await inventory_labels(hass)
    entry.runtime_data.equipment_labels = {
        kind: labels.get(kind, kind.replace("_", " ").capitalize())
        for kind in MODELS.values()
    }


def equipment_device(entry, target) -> DeviceInfo:
    if target.kind not in MODELS:
        return station_device(entry)
    kind = MODELS[target.kind]
    model = entry.runtime_data.equipment_labels.get(
        kind, kind.replace("_", " ").capitalize()
    )
    return DeviceInfo(
        identifiers={equipment_identifier(entry, target)},
        name=target.name or f"{model} {target.address}",
        manufacturer="BTicino",
        model=f"{model} (Bus {target.address})",
        **_beneath_station(entry).as_dict(),
    )


def equipment_identifier(entry, target):
    return (DOMAIN, f"{entry.unique_id}_{accessory_key(target)}")


def present_equipment(entry):
    """The identifiers of the station's modules, or None while not fully read."""
    status = runtime(entry, "data")
    # A station always lists its outdoor units.
    if (
        status is None
        or not runtime(entry, "last_update_success")
        or runtime(entry, "modules_stale")
        or not status.inventory
        or not status.outdoor_units
    ):
        return None
    return {
        equipment_identifier(entry, t) for t in status.equipment if t.kind in MODELS
    }


def is_equipment(entry, device):
    prefix = f"{entry.unique_id}_accessory_"
    return any(
        domain == DOMAIN and name.startswith(prefix)
        for domain, name in device.identifiers
    )


@callback
def prune_equipment(hass, entry, previous=None):
    """A module taken out of the station takes its device along, as on the C300X."""
    present = present_equipment(entry)
    if present is None or present == previous:
        return previous
    registry = dr.async_get(hass)
    gone = [
        device
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
        if is_equipment(entry, device) and not device.identifiers & present
    ]
    for device in gone:
        registry.async_remove_device(device.id)
    if gone:
        # The platforms add a module once; a module put back later is found
        # again by a fresh setup.
        hass.config_entries.async_schedule_reload(entry.entry_id)
    return present


def tvcc_device(entry, address) -> DeviceInfo:
    """The device of the CCTV camera at this address."""
    target = next(
        t
        for t in entry.runtime_data.data.equipment
        if t.kind == "BNTVCC" and t.address == address
    )
    return equipment_device(entry, target)


async def press(hass, entry, target):
    """Send the module's frames and remember an intercom call for the hang-up."""
    if target in getattr(entry.runtime_data.data, "manual", ()):
        await current_modules(entry)
    status = entry.runtime_data.data
    wanted = frames(target, own_address(status)) if target else ()
    if target not in status.equipment or not wanted:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="control_target_changed"
        )
    if target.kind not in CALL_KINDS:
        if target in getattr(status, "manual", ()):
            await send_frames(
                hass,
                entry,
                wanted,
                current=lambda: (
                    entry.runtime_data.last_update_success
                    and not entry.runtime_data.modules_stale
                    and target in entry.runtime_data.data.manual
                ),
                refused="control_target_changed",
            )
        else:
            await send_frames(hass, entry, wanted)
        return
    runtime = entry.runtime_data
    own = f"1{own_address(status)}"
    request = bus_frames.intercom(wanted[0], own)
    if not request or not can_call(entry):
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="control_busy"
        )
    # Reserve before awaiting the command. An idle received during the
    # request invalidates it even if the command is confirmed later.
    pending = (request, target, own)
    runtime.intercom_pending = pending
    try:
        await send_frames(
            hass,
            entry,
            wanted,
            current=lambda: (
                runtime.intercom_pending is pending
                and runtime.feed.ready
                and runtime.last_update_success
                and not runtime.units.current_call
                and not (runtime.door_stream and runtime.door_stream.kind)
                and target in runtime.data.equipment
                and f"1{own_address(runtime.data)}" == own
            ),
            refused="control_busy",
        )
        if (
            runtime.intercom_pending is pending
            and target in runtime.data.equipment
            and f"1{own_address(runtime.data)}" == own
        ):
            _set_call(hass, entry, pending)
    finally:
        if runtime.intercom_pending is pending:
            runtime.intercom_pending = None
            if not intercom_call(entry):
                async_dispatcher_send(hass, SIGNAL_INTERCOM, entry.entry_id)
                if runtime.door_stream:
                    runtime.door_stream.notify()


def intercom_active(entry):
    runtime = getattr(entry, "runtime_data", None)
    return runtime is not None and bool(
        runtime.intercom_pending
        or runtime.intercom_call
        or runtime.intercom_ending
        or runtime.feed.sessions.intercom
    )


def can_call(entry):
    runtime = entry.runtime_data
    stream = runtime.door_stream
    return (
        runtime.feed.ready
        and runtime.last_update_success
        and own_address(runtime.data) is not None
        and not intercom_active(entry)
        and runtime.feed.sessions.kind in (None, "idle")
        and not (stream and stream.kind)
        and not runtime.units.current_call
    )


async def hang_up(hass, entry):
    """End only a confirmed request from this entry and this connection."""
    runtime = entry.runtime_data
    call = intercom_call(entry)
    own = own_address(runtime.data)
    if (
        not call
        or not runtime.feed.ready
        or call[2] != f"1{own}"
        or runtime.intercom_ending
    ):
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="no_call")
    runtime.intercom_ending = True
    try:
        await send_frames(
            hass,
            entry,
            (hangup_frame(call[0].code, own),),
            current=lambda: (
                intercom_call(entry) is call
                and runtime.feed.ready
                and own_address(runtime.data) == own
            ),
        )
        # After a failure the call stays, so that it can be ended again.
        if intercom_call(entry) is call:
            clear_intercom(hass, entry)
    finally:
        runtime.intercom_ending = False


def intercom_call(entry):
    return entry.runtime_data.intercom_call


def _set_call(hass, entry, call):
    if intercom_call(entry) != call:
        runtime = entry.runtime_data
        if timer := runtime.intercom_timeout:
            timer.cancel()
        runtime.intercom_timeout = (
            asyncio.get_running_loop().call_later(MAX_AGE, clear_intercom, hass, entry)
            if call
            else None
        )
        runtime.intercom_call = call
        if runtime.door_stream:
            runtime.door_stream.notify()
        async_dispatcher_send(hass, SIGNAL_INTERCOM, entry.entry_id)


@callback
def clear_intercom(hass, entry):
    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None:
        runtime.intercom_pending = None
        _set_call(hass, entry, None)


@callback
def watch_intercom(hass, entry, changed):
    @callback
    def moved(entry_id):
        if entry_id == entry.entry_id:
            changed()

    return async_dispatcher_connect(hass, SIGNAL_INTERCOM, moved)
