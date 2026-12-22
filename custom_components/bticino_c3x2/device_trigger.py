"""Device triggers for the events this device's event entities report."""

import probatio as vol
from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import SelectSelector
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .api import CALL_EVENT_TOPIC, DOMAIN
from .event_report import TRIGGERS
from .targets import ADDRESS

TYPES = tuple(dict.fromkeys(kind for kinds in TRIGGERS.values() for kind in kinds))
# Offer only request paths that the selected event can actually emit.
SOURCES = {
    "door_unlock_started": ("agent", "station", "service", "bus", "unknown"),
    "stair_light_activated": ("agent", "station", "service", "bus", "unknown"),
    "activation_executed": ("agent", "station", "bus", "unknown"),
    "call_answered": ("ha", "display", "app", "unknown"),
}
# The intercom filters and the attribute of the event each one compares.
INTERCOM_FIELDS = {
    "direction": (
        "direction",
        SelectSelector(
            {
                "options": ["incoming", "outgoing"],
                "translation_key": "intercom_direction",
            }
        ),
    ),
    "call_type": (
        "kind",
        SelectSelector(
            {
                "options": ["internal", "external", "general", "pager"],
                "translation_key": "intercom_kind",
            }
        ),
    ),
    "peer_address": ("peer", vol.All(str, vol.Match(r"^1[0-9]{1,2}\Z"))),
    "phase": (
        "phase",
        SelectSelector(
            {"options": ["ringing", "ended"], "translation_key": "intercom_phase"}
        ),
    ),
}
INTERCOM_SCHEMA = {
    vol.Optional(key): field for key, (_, field) in INTERCOM_FIELDS.items()
}

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {
        **INTERCOM_SCHEMA,
        vol.Optional("source"): str,
        vol.Required("type"): vol.In(TYPES),
        vol.Optional("address"): vol.All(str, vol.Match(ADDRESS.pattern + r"\Z")),
    }
)


async def async_get_triggers(hass: HomeAssistant, device_id: str) -> list[ConfigType]:
    """The trigger types of the enabled event entities on this device."""
    types: dict[str, None] = {}
    for entity in er.async_entries_for_device(er.async_get(hass), device_id):
        if entity.domain != "event" or entity.platform != DOMAIN or entity.disabled_by:
            continue
        if not entity.config_entry_id or not entity.translation_key:
            continue
        entry = hass.config_entries.async_get_entry(entity.config_entry_id)
        coordinator = getattr(entry, "runtime_data", None)
        if not coordinator or not coordinator.last_update_success:
            continue
        for trigger in TRIGGERS.get(entity.translation_key, ()):
            # A missed call comes from the visit journal.
            if trigger != "call_missed" or getattr(coordinator, "snapshots", None):
                types[trigger] = None
    return [
        {
            "platform": "device",
            "device_id": device_id,
            "domain": DOMAIN,
            "type": trigger,
        }
        for trigger in types
    ]


async def async_get_trigger_capabilities(
    hass: HomeAssistant, config: ConfigType
) -> dict[str, vol.Schema]:
    fields: dict[vol.Optional, object] = {}
    kind = config["type"]
    if kind in SOURCES:
        fields[vol.Optional("source")] = SelectSelector(
            {"options": list(SOURCES[kind]), "translation_key": "event_source"}
        )
    if kind == "intercom_call":
        fields.update(INTERCOM_SCHEMA)
    if kind == "stair_light_activated":
        fields[vol.Optional("address")] = str
    return {"extra_fields": vol.Schema(fields)}


async def async_validate_trigger_config(
    hass: HomeAssistant, config: ConfigType
) -> ConfigType:
    validated: ConfigType = TRIGGER_SCHEMA(config)
    kind = validated["type"]
    if "source" in validated and validated["source"] not in SOURCES.get(kind, ()):
        raise vol.Invalid("Source does not apply to this event")
    if "address" in validated and kind != "stair_light_activated":
        raise vol.Invalid("Address requires a stair light event")
    if kind != "intercom_call" and INTERCOM_FIELDS.keys() & validated.keys():
        raise vol.Invalid("Intercom filters require an intercom call")
    return validated


async def async_attach_trigger(
    hass: HomeAssistant,
    config: ConfigType,
    action: TriggerActionType,
    trigger_info: TriggerInfo,
) -> CALLBACK_TYPE:
    config = await async_validate_trigger_config(hass, config)
    filters = {"device_id": config["device_id"], "type": config["type"]}
    for key in ("address", "source"):
        if key in config:
            filters[key] = config[key]
    for key, (attribute, _) in INTERCOM_FIELDS.items():
        if key in config:
            filters[attribute] = config[key]
    subscription = event.TRIGGER_SCHEMA(
        {
            "platform": "event",
            "event_type": CALL_EVENT_TOPIC,
            "event_data": filters,
        }
    )
    return await event.async_attach_trigger(
        hass, subscription, action, trigger_info, platform_type="device"
    )
