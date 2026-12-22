"""The call blueprints find the station's selector and its call, and nothing else."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1] / "custom_components/bticino_c3x2"
CALLS = ("doorbell_call_android.yaml", "doorbell_call_ios.yaml")


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!input", lambda loader, node: ("input", node.value))


def load(name):
    return yaml.load((ROOT / "blueprints" / name).read_text(), Loader)


def steps(node):
    if isinstance(node, list):
        for item in node:
            yield from steps(item)
    elif isinstance(node, dict):
        yield node
        for value in node.values():
            yield from steps(value)


def test_blueprints_use_only_actions_and_fields_of_this_integration():
    services = yaml.safe_load((ROOT / "services.yaml").read_text())
    used = set()
    for path in (ROOT / "blueprints").glob("*.yaml"):
        assert "c300x" not in path.read_text().lower()
        for step in steps(load(path.name)):
            name = step.get("service", "")
            if isinstance(name, str) and name.startswith("bticino_c3x2."):
                name = name.partition(".")[2]
                used.add(name)
                assert set(step["data"]) <= set(services[name]["fields"]), path.name
    assert used == {
        "answer_call",
        "panel_message",
        "hangup_call",
        "reply_to_call",
        "capture_doorbell_call",
        "evaluate_ring_analysis",
    }


@pytest.mark.parametrize(
    "name",
    [*CALLS, "ring_capture.yaml", "doorbell_notification.yaml", "auto_reply.yaml"],
)
def test_a_doorbell_blueprint_triggers_on_the_ring_of_a_chosen_entrance(name):
    import probatio as vol
    from homeassistant.components.event.trigger import EVENT_RECEIVED_TRIGGER_SCHEMA

    from custom_components.bticino_c3x2.devices import OUTDOOR_UNIT_MODEL

    document = load(name)
    (trigger,) = document["trigger"]
    assert trigger["trigger"] == "event.received"
    assert trigger["target"] == {"device_id": ("input", "entrance")}
    assert trigger["options"] == {"event_type": "ring"}
    chosen = {"target": {"device_id": ["a" * 32]}}
    EVENT_RECEIVED_TRIGGER_SCHEMA(chosen | {"options": trigger["options"]})
    with pytest.raises(vol.Invalid):
        EVENT_RECEIVED_TRIGGER_SCHEMA(chosen | {"options": {"event_type": []}})
    # Only outdoor units are offered: the station's ring names no entrance.
    selector = document["blueprint"]["input"]["entrance"]["selector"]["device"]
    assert selector["filter"] == [
        {"integration": "bticino_c3x2", "model": OUTDOOR_UNIT_MODEL}
    ]


@pytest.mark.parametrize(
    ("change", "compared"),
    [
        ({}, True),
        ({"expected_phrase": "  "}, False),
        ({"capture": None}, False),
        ({"call_id": "other"}, False),
        ({"entry_id": "other"}, False),
        ({"transcript": ""}, False),
        ({"transcript": None}, False),
        ({"include_audio": False}, False),
        ({"capture_mode": "on_demand"}, False),
        ({"capture_id": "../x"}, False),
        ({"metadata_path": "/media/c3x2/latest.capture.json"}, False),
    ],
)
def test_the_phrase_is_compared_only_with_this_rings_own_recording(change, compared):
    import re

    from jinja2 import Environment

    capture_id = "0123456789abcdef0123456789abcdef"
    capture = {
        "capture_mode": "ring",
        "include_audio": True,
        "entry_id": "entry",
        "call_id": "x",
        "transcript": "open sesame",
        "capture_id": capture_id,
        "metadata_path": f"/media/c3x2/captures/{capture_id}/latest.capture.json",
    }
    values = {"expected_phrase": "open sesame", "entry_id": "entry", "call_id": "x"}
    for key, value in change.items():
        if key == "capture":
            capture = value
        elif key in values:
            values[key] = value
        else:
            capture[key] = value
    env = Environment()
    env.tests["match"] = lambda value, pattern: re.match(pattern, value) is not None
    document = load("ring_capture.yaml")
    capture_step, decision = document["action"]
    assert capture_step["response_variable"] == "capture"
    condition = decision["if"][0]["value_template"]
    result = env.from_string(condition).render(capture=capture, **values).strip()
    assert (result == "True") is compared
    (evaluate,) = decision["then"]
    assert evaluate["service"] == "bticino_c3x2.evaluate_ring_analysis"
    # Unlocking is off unless chosen.
    inputs = document["blueprint"]["input"]["phrase_decision"]["input"]
    assert inputs["unlock_on_match"]["default"] is False
    assert inputs["expected_phrase"]["default"] == ""


@pytest.mark.parametrize("name", [*CALLS, "ring_capture.yaml"])
@pytest.mark.parametrize("state", ["ha", "app", "unavailable", "unknown"])
def test_a_ring_alerts_only_while_home_assistant_takes_the_calls(name, state):
    from jinja2 import Environment

    attributes = {
        "select.anrufe": {"handles": "entrance_calls"},
        "switch.bilder": {},
        "camera.live": {"call_id": "x"},
    }
    document = load(name)
    env = Environment(extensions=["jinja2.ext.do"])
    env.globals.update(
        state_attr=lambda entity, key: attributes.get(entity, {}).get(key),
        is_state=lambda entity, value: entity == "select.anrufe" and value == state,
    )
    found = env.from_string(document["variables"]["entrance_calls_entity"]).render(
        c3x2_entities=list(attributes)
    )
    assert found.strip() == "select.anrufe"
    values = {
        "entry_id": "entry",
        "call_id": "x",
        "entrance_calls_entity": found.strip(),
    }
    passed = [
        env.from_string(item["value_template"]).render(**values).strip() == "True"
        for item in document["condition"]
    ]
    assert all(passed) is (state == "ha")


@pytest.mark.parametrize("name", CALLS)
def test_the_answer_link_names_the_camera_for_the_card(name):
    from jinja2 import Environment

    env = Environment()
    template = load(name)["variables"]["answer_dashboard_path"]
    for path, expected in (
        ("/lovelace/door", "/lovelace/door?c3x2_ring_answer=camera.live"),
        ("/a?b=1#top", "/a?b=1&c3x2_ring_answer=camera.live#top"),
    ):
        link = env.from_string(template).render(
            dashboard_path=path, camera_entity="camera.live"
        )
        assert link.strip() == expected
    card = (ROOT / "frontend/c3x2-doorbell-card.js").read_text()
    assert 'LAUNCH_PARAM = "c3x2_ring_answer"' in card


def test_the_android_alert_only_wakes_the_screen():
    wakes = [
        step
        for step in steps(load("doorbell_call_android.yaml"))
        if isinstance(step.get("data"), dict)
        and step["data"].get("message") == "command_screen_on"
    ]
    assert wakes
    for step in wakes:
        assert step["data"]["data"] == {"priority": "high", "ttl": 0}


@pytest.mark.parametrize(
    ("before", "announced"),
    [
        ({"state": "A courier", "attributes": {"described_at": "09:00:00"}}, True),
        ({"state": "unknown", "attributes": {}}, True),
        # A reload or restart brings back the description of the last visit.
        ({"state": "unavailable", "attributes": {"restored": True}}, False),
        (None, False),
    ],
)
def test_a_description_is_announced_once(before, announced):
    from datetime import datetime

    from jinja2 import Environment

    def stamp(value, default=None):
        try:
            return datetime.fromisoformat(f"2026-01-01T{value}+00:00").timestamp()
        except (TypeError, ValueError):
            return default

    document = load("visitor_description_announcement.yaml")
    env = Environment()
    env.globals.update(
        now=lambda: "10:02:00",
        as_timestamp=lambda value, default=None: stamp(value, default),
    )
    trigger = {
        "from_state": before,
        "to_state": {"state": "A visitor", "attributes": {"described_at": "10:01:30"}},
    }
    values = {
        name: env.from_string(template).render(trigger=trigger)
        for name, template in document["variables"].items()
        if isinstance(template, str)
    }
    condition = document["condition"][0]["value_template"]
    assert (env.from_string(condition).render(**values).strip() == "True") is announced


@pytest.mark.parametrize("name", CALLS)
def test_an_alert_watches_only_the_door_of_the_ringing_unit(name):
    from jinja2 import Environment

    devices = {
        "unit-20": ["event.unit_20_ring", "event.unit_20_door", "lock.unit_20"],
        "unit-21": ["event.unit_21_door"],
    }
    types = {
        "event.unit_20_ring": ["ring"],
        "event.unit_20_door": ["opened"],
        "event.unit_21_door": ["opened"],
    }
    env = Environment()
    env.globals.update(
        device_entities=lambda device: devices.get(device, []),
        state_attr=lambda entity, key: (
            types.get(entity) if key == "event_types" else None
        ),
    )
    template = load(name)["variables"]["door_events"]
    found = env.from_string(template).render(doorbell_device="unit-20")
    assert found.strip() == "['event.unit_20_door']"


@pytest.mark.parametrize("name", CALLS)
def test_a_failed_answer_brings_the_alert_back_while_it_rings(name):
    from jinja2 import Environment

    document = load(name)
    found = list(steps(document["action"]))
    answers = [s for s in found if s.get("service") == "bticino_c3x2.answer_call"]
    assert answers and all(s.get("continue_on_error") is True for s in answers)
    (answered,) = [
        s["variables"]["answered"]
        for s in found
        if isinstance(s.get("variables"), dict) and "answered" in s["variables"]
    ]
    camera = {}
    env = Environment()
    env.globals.update(
        states=lambda entity: "idle",
        state_attr=lambda entity, key: camera.get(key),
    )

    def render(**attributes):
        camera.clear()
        camera.update(attributes)
        text = env.from_string(answered).render(camera_entity="camera.live")
        return text.strip() == "True"

    assert render(answered=True, call_id="x", call_state="answered")
    assert not render(answered=False, call_id="x", call_state="ringing")
    # The alert comes back with the failure's own text.
    failures = {
        s["variables"]["failed_message"]
        for s in found
        if isinstance(s.get("variables"), dict) and "failed_message" in s["variables"]
    }
    assert failures == {
        "",
        "{{ reply_failed_message }}",
        "{{ answer_failed_message }}",
    }
    assert document["variables"]["answer_failed_message"] == (
        "input",
        "answer_failed_message",
    )
    (until,) = document["action"][-1]["repeat"]["until"]
    assert until["value_template"] == "{{ failed_round != repeat.index }}"


def test_the_ios_alert_first_clears_the_call_shown_as_active():
    first = load("doorbell_call_ios.yaml")["action"][1]
    assert first["data"] == {
        "message": "clear_notification",
        "data": {"tag": "{{ active_tag }}"},
    }


def test_calendar_reminder():
    from datetime import UTC, datetime, timedelta, timezone

    from homeassistant.components.blueprint import BLUEPRINT_SCHEMA
    from homeassistant.components.blueprint.models import Blueprint
    from homeassistant.util.yaml import load_yaml
    from jinja2 import Environment

    path = ROOT / "blueprints/calendar_display_reminder.yaml"
    Blueprint(
        load_yaml(str(path)), expected_domain="automation", schema=BLUEPRINT_SCHEMA
    )
    doc = load(path.name)
    assert doc["blueprint"]["input"]["wake"]["default"] is False
    assert doc["mode"] == "queued" and doc["action"][1]["delay"] == "00:00:12"
    env = Environment()
    env.globals.update(
        as_datetime=datetime.fromisoformat,
        as_local=lambda value: value.astimezone(timezone(timedelta(hours=2))),
    )
    msg = env.from_string(doc["action"][0]["data"]["message"])

    def render(title, day):
        event = {
            "summary": title,
            "all_day": day,
            "start": "2026-01-01"
            if day
            else datetime(2026, 1, 1, 8, 30, tzinfo=UTC).isoformat(),
        }
        return msg.render(trigger={"calendar_event": event}).strip()

    assert render("  A\n B ", False) == "10:30 A B"
    assert render("ü" * 60, False) == "10:30 " + "ü" * 42
    assert render("Birthday", True) == "Birthday"
    assert render(None, True) == "Calendar"


def test_optional_install_refreshes_only_referencing_automations(monkeypatch, tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from custom_components.bticino_c3x2 import blueprint_installer as bp

    hass = Mock(is_running=True)
    hass.config.config_dir = str(tmp_path)
    hass.async_add_executor_job = AsyncMock(side_effect=PermissionError)
    hass.services.async_call = AsyncMock()
    assert asyncio.run(bp.async_install(hass)) == []
    hass.services.async_call.assert_not_awaited()
    hass.async_add_executor_job = AsyncMock(return_value=["example.yaml"])
    cache = AsyncMock()
    monkeypatch.setattr(bp, "async_get_blueprints", lambda _: cache)
    lookup = Mock(return_value=["automation.one", "automation.two"])
    monkeypatch.setattr(bp.automation, "automations_with_blueprint", lookup)
    registry = Mock()
    registry.async_get.side_effect = [Mock(unique_id="one"), None]
    monkeypatch.setattr(bp.er, "async_get", lambda _: registry)
    assert asyncio.run(bp.async_install(hass)) == ["example.yaml"]
    lookup.assert_called_once_with(hass, "bticino_c3x2/example.yaml")
    cache.async_reset_cache.assert_awaited_once()
    hass.services.async_call.assert_awaited_once_with(
        "automation", "reload", {"id": "one"}, blocking=True
    )
