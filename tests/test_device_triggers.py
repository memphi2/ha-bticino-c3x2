"""Device, type and attribute filters of a real HA automation subscription."""

import asyncio
from types import SimpleNamespace

import pytest
from homeassistant import core

from custom_components.bticino_c3x2 import device_trigger, devices


def test_unidentified_entry_cannot_link_an_outdoor_station():
    assert devices.registered_station(None, SimpleNamespace(unique_id=None)) is None


@pytest.mark.parametrize(
    ("kind", "field", "attribute", "value", "other_value", "other_kind"),
    [
        ("intercom_call", "peer_address", "peer", "138", "137", "doorbell_pressed"),
        (
            "intercom_call",
            "direction",
            "direction",
            "incoming",
            "outgoing",
            "floor_bell_pressed",
        ),
        ("intercom_call", "call_type", "kind", "external", "internal", "call_ended"),
        ("intercom_call", "phase", "phase", "ended", "ringing", "call_answered"),
        (
            "stair_light_activated",
            "address",
            "address",
            "11",
            "14",
            "door_unlock_started",
        ),
    ],
)
def test_attribute_filter(
    tmp_path, kind, field, attribute, value, other_value, other_kind
):
    async def exercise():
        hass = core.HomeAssistant(str(tmp_path))
        actions = []

        async def action(variables, context):
            actions.append(variables["trigger"]["event"].data)

        rule = {
            "device_id": "a" * 32,
            "platform": "device",
            "domain": device_trigger.DOMAIN,
            "type": kind,
            field: value,
        }
        unsubscribe = await device_trigger.async_attach_trigger(
            hass, rule, action, {"trigger_data": {}, "variables": {}}
        )
        try:
            event = {"device_id": rule["device_id"], "type": kind, attribute: value}
            for message in (
                event | {"device_id": "b" * 32},
                event | {"type": other_kind},
                event | {attribute: other_value},
                event,
            ):
                hass.bus.async_fire(device_trigger.CALL_EVENT_TOPIC, message)
            await hass.async_block_till_done()
            assert actions == [event]
            for refused in (
                {"type": other_kind},
                {field: "*"},
                {"type": "camera_view"},
            ):
                with pytest.raises(device_trigger.vol.Invalid):
                    await device_trigger.async_validate_trigger_config(
                        hass, rule | refused
                    )
        finally:
            unsubscribe()
            await hass.async_stop()

    asyncio.run(exercise())


def test_combined_source_and_address_filter(tmp_path):
    async def exercise():
        hass = core.HomeAssistant(str(tmp_path))
        actions = []

        async def action(variables, context):
            actions.append(variables["trigger"]["event"].data)

        rule = {
            "device_id": "a" * 32,
            "platform": "device",
            "domain": device_trigger.DOMAIN,
            "type": "stair_light_activated",
            "source": "agent",
            "address": "11",
        }
        unsubscribe = await device_trigger.async_attach_trigger(
            hass, rule, action, {"trigger_data": {}, "variables": {}}
        )
        try:
            event = {
                key: value
                for key, value in rule.items()
                if key not in ("domain", "platform")
            }
            for item in (
                event | {"source": "bus"},
                event | {"address": "21"},
                event,
            ):
                hass.bus.async_fire(device_trigger.CALL_EVENT_TOPIC, item)
            await hass.async_block_till_done()
            assert actions == [event]
            with pytest.raises(device_trigger.vol.Invalid):
                await device_trigger.async_validate_trigger_config(
                    hass, rule | {"source": "other"}
                )
        finally:
            unsubscribe()
            await hass.async_stop()

    asyncio.run(exercise())


def test_source_filter_matches_the_event():
    async def run():
        for kind in device_trigger.TYPES:
            allowed = device_trigger.SOURCES.get(kind, ())
            rule = {
                "device_id": "a" * 32,
                "domain": device_trigger.DOMAIN,
                "type": kind,
                "platform": "device",
            }
            fields = (await device_trigger.async_get_trigger_capabilities(None, rule))[
                "extra_fields"
            ]
            assert ("source" in fields.schema) == bool(allowed)
            for source in set().union(*device_trigger.SOURCES.values()):
                test = rule | {"source": source}
                if source in allowed:
                    await device_trigger.async_validate_trigger_config(None, test)
                else:
                    with pytest.raises(device_trigger.vol.Invalid):
                        await device_trigger.async_validate_trigger_config(None, test)

    asyncio.run(run())


def test_a_device_offers_the_triggers_of_its_enabled_event_entities(monkeypatch):
    def entity(key, domain="event", platform=device_trigger.DOMAIN, disabled=None):
        return SimpleNamespace(
            domain=domain,
            platform=platform,
            disabled_by=disabled,
            translation_key=key,
            config_entry_id="entry",
        )

    devices = {
        "station": [
            entity("ring"),
            entity(None),
            SimpleNamespace(**(vars(entity("door")) | {"config_entry_id": None})),
            entity("floor_bell", disabled="integration"),
            entity("stair_light"),
            entity("intercom_call"),
            entity("door", platform="other"),
        ],
        "entrance": [
            entity("doorbell_event"),
            entity("door"),
            entity("call_outcome"),
            entity("call_outcome", domain="sensor"),
        ],
        "actuator": [entity("activation"), entity("activate", domain="button")],
        "silent": [entity("door", disabled="user")],
    }
    runtime = SimpleNamespace(last_update_success=True, snapshots=None)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_entry=lambda entry_id: SimpleNamespace(runtime_data=runtime)
        )
    )
    monkeypatch.setattr(device_trigger.er, "async_get", lambda hass: None)
    monkeypatch.setattr(
        device_trigger.er,
        "async_entries_for_device",
        lambda registry, device_id: devices.get(device_id, []),
    )

    async def offered(device_id):
        triggers = await device_trigger.async_get_triggers(hass, device_id)
        assert all(
            t | {"type": None}
            == {
                "platform": "device",
                "device_id": device_id,
                "domain": device_trigger.DOMAIN,
                "type": None,
            }
            for t in triggers
        )
        return [t["type"] for t in triggers]

    async def run():
        station = ["doorbell_pressed", "stair_light_activated", "intercom_call"]
        entrance = [
            "doorbell_pressed",
            "door_unlock_started",
            "call_answered",
            "call_ended",
        ]
        assert await offered("station") == station
        # A missed call needs the visit journal.
        assert await offered("entrance") == entrance
        runtime.snapshots = object()
        assert await offered("entrance") == [*entrance, "call_missed"]
        assert await offered("station") == station
        assert await offered("actuator") == ["activation_executed"]
        assert await offered("silent") == [] and await offered("unknown") == []
        # A station that does not answer offers nothing.
        runtime.last_update_success = False
        assert await offered("station") == []

    asyncio.run(run())
