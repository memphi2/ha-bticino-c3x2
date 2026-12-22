"""One diagnostic entity for eMMC health and station-wide writes."""

from types import SimpleNamespace

import pytest

from custom_components.bticino_c3x2 import flash
from custom_components.bticino_c3x2.sensor import FlashStorage


@pytest.fixture
def reading():
    return {
        "current": {"writes": 9, "sectors": 32},
        "baseline": {"writes": 7, "sectors": 16},
        "active": True,
        "health": {"model": "sample", "life_a": 1, "life_b": 11, "pre_eol": 1},
        "overlay": {"total": 4096, "free": 1024},
    }


@pytest.mark.parametrize(
    "code,state",
    [
        (1, "normal"),
        (2, "warning"),
        (3, "critical"),
        (0, None),
        (255, None),
        (None, None),
    ],
)
def test_reserve_status_is_primary(reading, code, state):
    if code is None:
        reading["health"] = None
    else:
        reading["health"]["pre_eol"] = code
    flash.validate(reading)
    coordinator = SimpleNamespace(
        data=SimpleNamespace(identity="sample", raw={"flash_writes": reading}),
        last_update_success=True,
    )
    entity = FlashStorage(coordinator)
    assert entity.native_value == state
    assert entity.available
    attrs = entity.extra_state_attributes
    assert attrs["writes_since_ram_protection"] == 2
    assert attrs["sectors_since_boot"] == 32
    assert attrs["bytes_since_ram_protection"] == 8192
    assert attrs["overlay_usage_percent"] == 75
    if code is not None:
        assert attrs["life_time_a"] == "0–10%"
        assert attrs["life_time_b"] == ">100%"
    coordinator.last_update_success = False
    assert not entity.available


def test_counter_reset_and_missing_baseline(reading):
    reading["baseline"]["writes"] = 10
    assert flash.attributes(reading)["counter_status"] == "counter_reset"
    assert flash.attributes(reading)["writes_since_ram_protection"] is None
    reading["baseline"] = None
    assert flash.attributes(reading)["bytes_since_ram_protection"] is None
    reading["baseline"] = reading["current"].copy()
    assert flash.attributes(reading)["bytes_since_ram_protection"] == 0


@pytest.mark.parametrize(
    "field,key,value",
    [
        ("current", "writes", True),
        ("health", "pre_eol", 256),
        ("overlay", "free", 4097),
    ],
)
def test_invalid_reading(reading, field, key, value):
    reading[field][key] = value
    with pytest.raises(flash.StationError):
        flash.validate(reading)


def test_live_counters_do_not_expand_history(reading):
    live = flash.attributes(reading)
    assert len(FlashStorage._unrecorded_attributes) == 9
    assert FlashStorage._unrecorded_attributes <= live.keys()
    saved = live.keys() - FlashStorage._unrecorded_attributes
    assert {"ram_protection", "counter_status", "pre_eol"} <= saved


def test_boot_time_ignores_poll_jitter(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from custom_components.bticino_c3x2 import sensor

    now = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(sensor.dt_util, "utcnow", lambda: now)
    metrics = {"uptime_seconds": 50}
    station = SimpleNamespace(
        data=SimpleNamespace(identity="sample", raw={"metrics": metrics})
    )
    uptime = sensor.SystemMetric(station, "uptime_seconds")
    initial = uptime.native_value
    now += timedelta(seconds=60.4)
    metrics["uptime_seconds"] = 110
    assert uptime.native_value == initial
    metrics["uptime_seconds"] = 10
    assert uptime.native_value == now - timedelta(seconds=10)
