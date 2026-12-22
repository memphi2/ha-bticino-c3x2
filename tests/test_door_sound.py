"""The entrance sound's numbers as they go to the station."""

import pytest

from custom_components.bticino_c3x2 import device_installer
from custom_components.bticino_c3x2.door_session import LIVE_VIEW
from custom_components.bticino_c3x2.door_sound import patch_values


def numbers(hum_filter, noise, gain, level=False):
    return {
        "door_hum_filter": hum_filter,
        "door_noise_reduction_db": noise,
        "door_gain_db": gain,
        "door_level_mode": "agc18" if level is True else "off",
    }


@pytest.mark.parametrize(
    ("options", "values"),
    [
        ({}, "1,24,12,0"),
        (numbers("strong", 24, 12), "1,24,12,0"),
        ({**numbers("off", 12, 24), "door_noise_mode": "off"}, "0,0,24,0"),
        (numbers("off", 12, 6, True), "0,12,6,1"),
        (numbers("strong", 18, 12), "1,18,12,0"),
        (numbers("natural", 24, 12, True), "2,24,12,1"),
        (numbers("natural", 12, 6), "2,12,6,0"),
        (numbers("off", 18, 6, True), "0,18,6,1"),
        ({**numbers("off", 12, 6), "door_voice_mode": "presence"}, "0,12,6,0,1,0"),
        ({"door_noise_mode": "speech"}, "1,24,12,0,0,1"),
        (
            {"door_voice_mode": "presence", "door_noise_mode": "speech"},
            "1,24,12,0,1,1",
        ),
        (
            {"door_voice_mode": 1, "door_noise_mode": "true"},
            "1,24,12,0",
        ),
        (
            {
                "door_duplex": True,
                "door_disable_postfilter": True,
                "door_disable_cng": True,
            },
            "1,24,12,0,0,0,18,7",
        ),
        ({"door_level_mode": "off"}, "1,24,12,0"),
        ({"door_level_mode": "agc16"}, "1,24,12,1,0,0,16,0"),
        ({"door_level_mode": "agc18"}, "1,24,12,1"),
        (
            {
                **numbers("off", 12, 6),
                "door_loss_mode": "fec",
                "door_adaptive_gate": True,
            },
            None,
        ),
        # The station's own numbers need no overlay.
        (numbers("off", 12, 6), None),
        ({"door_level_mode": "agc20"}, "1,24,12,1,0,0,20,0"),
        (
            {
                **numbers("adaptive", 12, 6),
                "door_wind_filter": True,
                "door_level_mode": "compressor",
            },
            None,
        ),
        (numbers("precise", 12, 6), None),
        (numbers("precise", 24, 12, True), "0,24,12,1"),
        (
            {**numbers("precise", 24, 12), "door_voice_mode": "presence"},
            "0,24,12,0,1,0",
        ),
        # What is not one of our values is the default.
        (numbers("unknown", 25, True, 1), "1,24,12,0"),
        (numbers([], 24, 12), "1,24,12,0"),
    ],
)
def test_saved_settings_become_the_numbers_of_the_patch(options, values):
    assert patch_values(options) == values
    chosen = device_installer.enabled_patches(options, device_installer.patch_table())
    sound = [name for name in chosen if name.startswith("door-sound")]
    assert sound == ([f"door-sound={values}"] if values else [])


def test_without_the_live_picture_the_station_keeps_its_own_sound():
    chosen = device_installer.enabled_patches(
        {LIVE_VIEW: False}, device_installer.patch_table()
    )
    assert chosen == ["wlan-keepalive"]
