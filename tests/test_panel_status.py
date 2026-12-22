"""State summaries for the panel in both supported languages."""

from datetime import UTC, datetime

import pytest
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.core import State
from homeassistant.util import dt

from custom_components.bticino_c3x2.panel_details import details
from custom_components.bticino_c3x2.panel_status import ACTIVITY
from custom_components.bticino_c3x2.smart_home import tile

WHEN = datetime(2026, 1, 1, 20, 45, tzinfo=UTC)
STAMP = dt.as_local(WHEN).strftime("%d.%m. %H:%M")


def labels(state, de=False):
    row = tile(0, state.entity_id, state, de=de).decode().rstrip().split("\t")
    assert len(row) == 15
    return row[4], row[6], row[7]


@pytest.mark.parametrize("kind", list(BinarySensorDeviceClass))
def test_binary_labels(kind):
    states = [
        State("binary_sensor.demo", raw, {"device_class": kind})
        for raw in ("on", "off")
    ]
    for de in (False, True):
        on, off = (labels(state, de)[1] for state in states)
        assert on != off and {on, off}.isdisjoint({"On", "Off", "An", "Aus"})


@pytest.mark.parametrize("domain", sorted(ACTIVITY))
def test_last_activity(domain):
    key = f"{domain}.example"
    assert labels(State(key, WHEN.isoformat()))[:2] == (STAMP, STAMP)
    assert labels(State(key, "unknown"), True)[2] == "-"
    assert labels(State(key, "unavailable"), True)[0] == "Nicht verfügbar"


def test_action_event_with_inferred_source():
    event = State(
        "event.example",
        WHEN.isoformat(),
        {
            "event_type": "answered",
            "source": "app",
            "attribution": "inferred",
            "unit_name": "Gate",
        },
    )
    assert labels(event) == ("Answered", "Answered", "App? / Gate")
    assert labels(event, True)[1] == "Angenommen"
    assert labels(State("event.example", "unknown"), True)[1] == "Kein Ereignis"


@pytest.mark.parametrize(
    ("domain", "raw", "attrs", "expected"),
    [
        ("counter", "42", {"step": 3}, "Schritt 3"),
        ("group", "on", {"entity_id": ["switch.a", "switch.b"]}, "Entitäten 2"),
        ("automation", "on", {"last_triggered": WHEN.isoformat()}, "Zuletzt " + STAMP),
        ("script", "off", {"last_triggered": WHEN}, "Zuletzt " + STAMP),
        ("schedule", "off", {"next_event": WHEN}, "Wechsel " + STAMP),
        ("air_quality", "10", {"air_quality_index": 0}, "AQI 0"),
        ("todo", "0", {}, "Offene Aufgaben"),
    ],
)
def test_extra_information(domain, raw, attrs, expected):
    state = State(f"{domain}.example", raw, attrs)
    assert labels(state, True)[2] == expected
    assert details(state)[6] == raw
