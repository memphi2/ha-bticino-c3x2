"""CPU usage between two status reads, from the kernel's idle time."""

from types import SimpleNamespace

import pytest

from custom_components.bticino_c3x2 import sensor


@pytest.mark.parametrize(
    "before,after,expected",
    [
        # 10 s on four cores, 30 of the 40 core seconds idle.
        ((1000, 3000, 4), (2000, 6000, 4), 25.0),
        ((1000, 3000, 4), (2000, 7000, 4), 0.0),
        ((1000, 3000, 1), (2000, 3000, 1), 100.0),
        # Whole percent: 24.75 % busy.
        ((1000, 3000, 4), (2000, 6010, 4), 25),
        # Rounding of the kernel's figures never goes below zero.
        ((1000, 3000, 4), (2000, 7001, 4), 0.0),
        # No first reading, no time passed, a restarted station, other cores.
        (None, (2000, 6000, 4), None),
        ((2000, 6000, 4), (2000, 6000, 4), None),
        ((2000, 6000, 4), (100, 300, 4), None),
        ((1000, 3000, 2), (2000, 6000, 4), None),
    ],
)
def test_cpu_usage_needs_two_comparable_readings(before, after, expected):
    assert sensor.cpu_usage(before, after) == expected


def test_incomplete_metrics_are_no_reading():
    full = {"uptime_centiseconds": 1, "cpu_idle_centiseconds": 2, "cpu_count": 4}
    assert sensor.cpu_reading(full) == (1, 2, 4)
    for missing in full:
        assert (
            sensor.cpu_reading({k: v for k, v in full.items() if k != missing}) is None
        )


def test_sensor_reports_the_usage_since_the_previous_read():
    def status(ran, idle):
        return SimpleNamespace(
            identity="00:11:22:33:44:55",
            raw={
                "metrics": {
                    "uptime_centiseconds": ran,
                    "cpu_idle_centiseconds": idle,
                    "cpu_count": 4,
                }
            },
        )

    coordinator = SimpleNamespace(data=status(1000, 3000), last_update_success=True)
    coordinator.async_add_listener = lambda *args: lambda: None
    cpu = sensor.CpuUsage(coordinator)
    cpu.async_write_ha_state = lambda: None
    assert cpu.native_value is None
    assert cpu.extra_state_attributes == {"cpu_count": 4}
    coordinator.data = status(2000, 6000)
    cpu._handle_coordinator_update()
    assert cpu.native_value == 25.0
    # The same status again keeps the value.
    cpu._handle_coordinator_update()
    assert cpu.native_value == 25.0
    coordinator.data = status(3000, 6000)
    cpu._handle_coordinator_update()
    assert cpu.native_value == 100.0


def test_history_keeps_only_the_usage_and_the_memory_figures():
    assert sensor.CpuUsage._unrecorded_attributes == {"temperature_c", "frequency_mhz"}
    assert sensor.SystemMetric._unrecorded_attributes == {"used_kib", "usage_percent"}
