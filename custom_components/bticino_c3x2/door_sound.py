"""Entrance sound settings for the station profile and local HA filters.

The numbers are an equalizer, a noise reduction, a gain behind both and a
level control. The ``door-sound`` patch covers the sound profile with them
from RAM; a change counts from the next view or call.
"""

from collections.abc import Iterable, Mapping
from typing import Any

DOOR_SOUND_PATCH = "door-sound"
CONF_HUM_FILTER = "door_hum_filter"
CONF_NOISE_DB = "door_noise_reduction_db"
CONF_GAIN_DB = "door_gain_db"
CONF_LEVEL_CONTROL = "door_level_control"
CONF_PRESENCE = "door_voice_presence"
CONF_SPEECH_NR = "door_speech_noise_reduction"
CONF_TARGET = "door_agc_target"
CONF_NO_CNG = "door_disable_cng"
CONF_DUPLEX = "door_duplex"
CONF_NO_POST = "door_disable_postfilter"
CONF_WIND = "door_wind_filter"
CONF_COMPRESS = "door_compressor"
CONF_SPECTRAL = "door_spectral_noise"
CONF_DYNAMIC = "door_dynamic_eq"
CONF_PLC = "door_opus_plc"
MIC_BUFFER = "mic_adaptive_buffer"
CONF_GATE = "door_adaptive_gate"
CONF_JITTER = "door_adaptive_jitter"
CONF_FEC = "door_opus_fec"
CONF_STATS = "door_audio_stats"
CONF_SYNC = "door_recording_sync"
PROFILE_SWITCHES = (CONF_NO_CNG, CONF_DUPLEX, CONF_NO_POST)
MIC_GAIN = "mic_gain_db"
NORMALIZE = "normalize_replies"
MIC_MODE = "mic_level_mode"
LEVEL_MODE = "door_level_mode"
VOICE_MODE = "door_voice_mode"
NOISE_MODE = "door_noise_mode"
LOSS_MODE = "door_loss_mode"
MIC_FILTERS = ("mic_highpass", "mic_presence", "mic_deesser")
MIC_SWITCHES = (*MIC_FILTERS, "mic_compressor", "mic_limiter")
PRECISE = "precise"
ADAPTIVE = "adaptive"
LEARNED = "learned"
PROFILES = "hum_profiles"
DEVICE_PROFILE = "device_hum_profile"
MEASURED = "measured"
HUM_HZ = "door_hum_hz"
HUM_GRID = tuple(sorted(set(range(50, 401, 25)) | set(range(60, 401, 60))))
HUM_FILTERS = {
    "strong": 1,
    MEASURED: 0,
    LEARNED: 0,
    "natural": 2,
    PRECISE: 0,
    ADAPTIVE: 0,
    "off": 0,
}
# First choice is the fallback for a missing or invalid value.
CHOICES = {
    CONF_HUM_FILTER: tuple(HUM_FILTERS),
    NOISE_MODE: ("station", "speech", "spectral", "off"),
    VOICE_MODE: ("off", "presence", "dynamic"),
    LEVEL_MODE: ("off", "agc20", "agc18", "agc16", "compressor"),
    MIC_MODE: ("browser", "off", "limiter", "compressor"),
    LOSS_MODE: ("off", "fec", "plc", "both"),
}
_STATION_VALUES = (0, 12, 6, 0)


def audio_settings(options: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the stored options before building either audio path."""
    settings: dict[str, Any] = {
        key: options.get(key) is True
        for key in (
            *PROFILE_SWITCHES,
            CONF_WIND,
            CONF_GATE,
            CONF_JITTER,
            CONF_STATS,
            CONF_SYNC,
            *MIC_FILTERS,
            MIC_BUFFER,
            NORMALIZE,
        )
    }
    for key, choices in CHOICES.items():
        value = options.get(key)
        settings[key] = value if value in choices else choices[0]
    for key, low, high, default in (
        (CONF_NOISE_DB, 1, 24, 24),
        (CONF_GAIN_DB, 0, 24, 12),
        (MIC_GAIN, -12, 12, 0),
    ):
        value = options.get(key)
        settings[key] = (
            value if type(value) is int and low <= value <= high else default
        )
    device = options.get(DEVICE_PROFILE)
    settings[DEVICE_PROFILE] = device if isinstance(device, dict) else {}
    profiles = options.get(PROFILES)
    settings[PROFILES] = profiles if isinstance(profiles, dict) else {}
    raw = options.get(HUM_HZ)
    if (
        isinstance(raw, (list, tuple))
        and 0 < len(raw) <= len(HUM_GRID)
        and all(type(v) is int and v in HUM_GRID for v in raw)
    ):
        settings[HUM_HZ] = sorted(set(raw))
    else:
        settings[HUM_HZ] = []
    if settings[CONF_HUM_FILTER] == MEASURED and not settings[HUM_HZ]:
        settings[CONF_HUM_FILTER] = "off"
    return settings


def device_hum_mode(lines: Iterable[float]) -> str | None:
    """Select the station EQ using only frequencies it can attenuate."""
    highest = max((hz for hz in lines if 45 <= hz <= 312), default=None)
    if highest is None:
        return None
    return "strong" if highest >= 188 else "natural"


def learned_lines(options: Mapping[str, Any], entrance: str | None) -> list[float]:
    if options.get(CONF_HUM_FILTER) != LEARNED or not entrance:
        return []
    profiles = options.get(PROFILES)
    profile = profiles.get(entrance) if isinstance(profiles, dict) else None
    lines = profile.get("hz") if isinstance(profile, dict) else None
    if (
        isinstance(lines, list)
        and 0 < len(lines) <= 8
        and all(type(hz) in (float, int) and 45 <= hz <= 400 for hz in lines)
    ):
        return lines
    return []


def door_sound(options: Mapping[str, Any]) -> dict[str, Any]:
    """Expand exclusive receive modes into station and HA processing flags."""
    sound = audio_settings(options)
    level = sound[LEVEL_MODE]
    agc = level.startswith("agc")
    noise = sound[NOISE_MODE]
    return {
        **sound,
        CONF_LEVEL_CONTROL: agc,
        CONF_TARGET: -int(level[3:]) if agc else -18,
        CONF_COMPRESS: level == "compressor",
        CONF_GATE: sound[CONF_GATE] and not agc,
        CONF_NOISE_DB: sound[CONF_NOISE_DB] if noise in ("station", "speech") else 0,
        CONF_SPEECH_NR: noise == "speech",
        CONF_SPECTRAL: noise == "spectral",
        CONF_PRESENCE: sound[VOICE_MODE] == "presence",
        CONF_DYNAMIC: sound[VOICE_MODE] == "dynamic",
        CONF_FEC: sound[LOSS_MODE] in ("fec", "both"),
        CONF_PLC: sound[LOSS_MODE] in ("plc", "both"),
    }


def patch_values(options: Mapping[str, Any]) -> str | None:
    """The patch's numbers, or None while the station's own file says the same."""
    sound = door_sound(options)
    values: tuple[int, ...] = (
        HUM_FILTERS[sound[CONF_HUM_FILTER]],
        sound[CONF_NOISE_DB],
        sound[CONF_GAIN_DB],
        int(sound[CONF_LEVEL_CONTROL]),
    )
    target = sound[CONF_TARGET] if sound[CONF_LEVEL_CONTROL] else -18
    flags = sum(1 << i for i, key in enumerate(PROFILE_SWITCHES) if sound[key])
    extended = flags or target != -18
    if extended or sound[CONF_PRESENCE] or sound[CONF_SPEECH_NR]:
        values += (int(sound[CONF_PRESENCE]), int(sound[CONF_SPEECH_NR]))
    if extended:
        values += (-target, flags)
    return None if values == _STATION_VALUES else ",".join(map(str, values))


def outdoor_sound(options: Mapping[str, Any]) -> dict[str, int | bool]:
    """Only the compressor or the standalone limiter can own microphone peaks."""
    sound = audio_settings(options)
    return {
        **{key: sound[key] for key in (MIC_GAIN, *MIC_FILTERS, MIC_BUFFER, NORMALIZE)},
        "mic_compressor": sound[MIC_MODE] == "compressor",
        "mic_limiter": sound[MIC_MODE] == "limiter",
    }
