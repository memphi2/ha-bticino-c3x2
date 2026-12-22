"""Audio option pages. Each field belongs to one page."""

from typing import Any

from .door_sound import (
    CONF_GAIN_DB,
    CONF_GATE,
    CONF_HUM_FILTER,
    CONF_JITTER,
    CONF_NOISE_DB,
    CONF_STATS,
    CONF_SYNC,
    CONF_WIND,
    DEVICE_PROFILE,
    HUM_HZ,
    LEVEL_MODE,
    LOSS_MODE,
    MIC_BUFFER,
    MIC_GAIN,
    MIC_MODE,
    NOISE_MODE,
    NORMALIZE,
    PROFILE_SWITCHES,
    PROFILES,
    VOICE_MODE,
    audio_settings,
)

__all__ = [
    "AUDIO_KEYS",
    "AUDIO_MENU",
    "CONF_GATE",
    "CONF_HUM_FILTER",
    "CONF_NOISE_DB",
    "DEVICE_PROFILE",
    "HUM_HZ",
    "LEVEL_MODE",
    "NOISE_MODE",
    "NORMALIZE",
    "PAGES",
    "PROFILES",
    "RANGES",
    "SECTIONS",
    "recommended_audio",
]

PAGES = {
    "door_sound": (
        CONF_GAIN_DB,
        LEVEL_MODE,
        CONF_GATE,
        VOICE_MODE,
        CONF_HUM_FILTER,
        NOISE_MODE,
        CONF_NOISE_DB,
        CONF_WIND,
    ),
    "outdoor_sound": (
        MIC_GAIN,
        MIC_MODE,
        "mic_highpass",
        "mic_presence",
        "mic_deesser",
    ),
    "speech": (NORMALIZE,),
    "audio_connection": (LOSS_MODE, CONF_SYNC, CONF_JITTER, MIC_BUFFER, CONF_STATS),
    "audio_expert": PROFILE_SWITCHES,
}

SECTIONS = {
    "door_sound": {"noise": {CONF_HUM_FILTER, NOISE_MODE, CONF_NOISE_DB, CONF_WIND}},
    "outdoor_sound": {"voice": {"mic_highpass", "mic_presence", "mic_deesser"}},
    "audio_connection": {"buffers": {CONF_JITTER, MIC_BUFFER}},
}

RANGES = {
    MIC_GAIN: (-12, 12, 1, "invalid_mic_gain"),
    CONF_GAIN_DB: (0, 24, 1, "invalid_door_sound"),
    CONF_NOISE_DB: (1, 24, 1, "invalid_noise_strength"),
}

AUDIO_MENU = (
    "door_sound",
    "outdoor_sound",
    "audio_calibration",
    "audio_connection",
    "audio_expert",
    "audio_reset",
)
AUDIO_KEYS = (
    *[key for keys in PAGES.values() for key in keys],
    HUM_HZ,
    PROFILES,
    DEVICE_PROFILE,
)


def recommended_audio() -> dict[str, Any]:
    """Seed new entries and explicit resets, leaving existing installations alone."""
    return audio_settings(
        {
            CONF_GAIN_DB: 12,
            CONF_HUM_FILTER: "natural",
            NOISE_MODE: "speech",
            CONF_NOISE_DB: 18,
            VOICE_MODE: "presence",
            LEVEL_MODE: "off",
            MIC_MODE: "browser",
            NORMALIZE: True,
            LOSS_MODE: "both",
            CONF_SYNC: True,
        }
    )
