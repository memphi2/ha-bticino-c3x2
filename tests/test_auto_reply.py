"""Run the optional reply automation with HA state changes and a fake action."""

import asyncio
from pathlib import Path

from homeassistant import bootstrap, config_entries, core, loader
from homeassistant.components.automation.config import async_validate_config_item
from homeassistant.components.blueprint import BLUEPRINT_SCHEMA
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.helpers.script import Script
from homeassistant.util.yaml import load_yaml

BLUEPRINT = (
    Path(__file__).parents[1]
    / "custom_components/bticino_c3x2/blueprints/auto_reply.yaml"
)
EVENT = "event.example"
CAMERA = "camera.example"


async def reply_config(hass, entrance="a" * 32):
    blueprint = Blueprint(load_yaml(str(BLUEPRINT)), schema=BLUEPRINT_SCHEMA)
    data = BlueprintInputs(
        blueprint,
        {
            "use_blueprint": {
                "path": BLUEPRINT.name,
                "input": {"entrance": entrance, "reply": "  One moment.  "},
            }
        },
    ).async_substitute()
    assert data["action"][1]["timeout"] == {"seconds": 10}
    data["action"][1]["timeout"] = {"milliseconds": 150}
    item = await async_validate_config_item(hass, "automation", data)
    assert item
    return item


def test_auto_reply(tmp_path):
    async def exercise():
        hass = core.HomeAssistant(str(tmp_path))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await bootstrap.async_load_base_functionality(hass)
        try:
            config = await reply_config(hass)
            received = []

            async def reply(call):
                received.append(call.data)

            hass.services.async_register("bticino_c3x2", "reply_to_call", reply)
            script = Script(hass, config["actions"], "Test reply", "automation")
            event = {
                "event_type": "ring",
                "attribution": "caller_frame",
                "call_id": "demo-1",
                "unit": "garden",
                "camera_entity_id": CAMERA,
            }
            camera = {
                "call_id": "demo-1",
                "call_kind": "ring",
                "call_state": "ringing",
                "quick_reply_supported": True,
                "call_unit": "garden",
                "call_attribution": "caller_frame",
                "answered": False,
                "local_pickup": False,
            }
            hass.states.async_set(EVENT, "unknown")
            previous = hass.states.get(EVENT)
            hass.states.async_set(EVENT, "new", event)
            trigger = {
                "platform": "event.received",
                "from_state": previous,
                "to_state": hass.states.get(EVENT),
            }
            values = config["variables"].async_render(hass, {"trigger": trigger})
            assert values["call_id"] == "demo-1"
            guard = config["actions"][0]["value_template"]
            guard.hass = hass
            assert guard.async_render(values) is True
            for change in (
                {"event_type": "floor_bell_pressed"},
                {"attribution": "fallback"},
                {"unit": None},
                {"call_id": None},
            ):
                malformed = core.State(EVENT, "new", {**event, **change})
                run = config["variables"].async_render(
                    hass, {"trigger": {**trigger, "to_state": malformed}}
                )
                assert guard.async_render(run) is False
            for change in (
                {"call_state": None},
                {"call_state": "answered"},
                {"answered": True},
                {"local_pickup": True},
                {"call_kind": "view"},
                {"call_unit": "other"},
                {"call_id": "demo-2"},
                {"call_attribution": "fallback"},
                {"quick_reply_supported": False},
                None,
            ):
                hass.states.async_set(CAMERA, "idle", camera)
                task = asyncio.create_task(
                    script.async_run(values, context=core.Context())
                )
                await asyncio.sleep(0.035)
                if change is not None:
                    hass.states.async_set(CAMERA, "idle", {**camera, **change})
                else:
                    hass.states.async_remove(CAMERA)
                await task
                assert not received, change
            hass.states.async_set(CAMERA, "idle", camera)
            await script.async_run(values, context=core.Context())
            assert received == [
                {"entity_id": [EVENT], "call_id": "demo-1", "message": "One moment."}
            ]
        finally:
            await hass.async_stop()

    asyncio.run(exercise())
