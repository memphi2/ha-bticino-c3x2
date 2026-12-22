"""Authenticated station status over pinned SSH."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import asyncssh
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import agent_transport, contract_base
from .agent_client import DEFAULT_PORT, PROBE_ERRORS, AgentClient
from .flash import validate as validate_flash
from .manual import reserved_addresses
from .ssh_key import import_private_key
from .targets import ACTIONS, EQUIPMENT, Target, parse_modules
from .wire import load_object

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry

StationError = contract_base.StationError

DOMAIN = "bticino_c3x2"


def runtime(entry: StationConfigEntry, name: str) -> Any:
    """One part of a loaded entry's runtime data, or None."""
    return getattr(getattr(entry, "runtime_data", None), name, None)


# The probes ship inside the agent bundle; HA runs them over SSH as well.
SCRIPT = Path(__file__).parent / "device_agent" / "status.bash"


PANEL_SCRIPT = SCRIPT.with_name("panel.bash")
# The release shipped with the integration, written by the bundle build from
# native_agent/VERSION. The probe reports the version of the agent that ran it.
VERSION_FILE = SCRIPT.with_name("version")
AGENT_VERSION = re.compile(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", re.ASCII)
SUPPORTED_FIRMWARE = "1.2.1"


def shipped_version() -> str:
    """The bundled agent release (blocking file read)."""
    version = VERSION_FILE.read_text("ascii").strip()
    if not AGENT_VERSION.fullmatch(version):
        raise StationError("agent_bundle_damaged")
    return version


METRIC_LIMITS = {
    "panel_brightness_pct": (0, 100),
    "uptime_seconds": (0, 10**11 - 1),
    "uptime_centiseconds": (0, 10**13 - 1),
    "cpu_idle_centiseconds": (0, 10**13 - 1),
    "cpu_count": (1, 100),
    "memory_total_kib": (1, 10**12 - 1),
    "memory_available_kib": (0, 10**12 - 1),
    "wifi_signal_dbm": (-127, -1),
    "wifi_frequency_mhz": (1000, 9999),
    "cpu_temperature_millidegrees": (-40000, 150000),
    "cpu_frequency_khz": (1, 10000000),
}
RING_ENTITIES = {"doorbell_pressed": "ring", "floor_bell_pressed": "floor_bell"}
CALLER_EVENT = "caller_identified"
CALL_EVENT_TOPIC = f"{DOMAIN}_call"
# Everything an SSH transaction can fail with; ssh_failure() names the reason.
SSH_ERRORS = (OSError, TimeoutError, asyncssh.Error)


def ssh_failure(err: Exception) -> StationError:
    """The stable reason of a failed SSH transaction, for every SSH user."""
    if isinstance(err, asyncssh.HostKeyNotVerifiable):
        return StationError("host_key_mismatch")
    if isinstance(err, asyncssh.PermissionDenied):
        return StationError("invalid_auth")
    return StationError("cannot_connect")


def agent_script() -> str:
    """The status probe run over SSH before an agent is installed.

    Over SSH no agent passes its version: the probe reports the shipped one.
    """
    return "\n".join(
        (
            f"C3X2_AGENT_VERSION={shipped_version()}",
            *(path.read_text() for path in (PANEL_SCRIPT, SCRIPT)),
        )
    )


@dataclass(frozen=True, slots=True, eq=False)
class Status:
    raw: dict[str, Any]
    identity: str
    firmware: str
    agent_version: str

    targets: tuple[Target, ...] = ()
    outdoor_units: tuple[Target, ...] = ()
    # Actuators, intercoms and CCTV cameras of the station's modules.
    equipment: tuple[Target, ...] = ()
    # The station's module list was read; the targets above come from it.
    inventory: bool = False
    reserved: frozenset[str] = frozenset()
    manual: tuple[Target, ...] = ()
    assignments: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def mqtt_call_events(self) -> bool:
        return "mqtt_call_events" in self.raw.get("capabilities", ())


def parse_status(output: str) -> Status:
    """The status contract."""
    try:
        data = load_object(output)
    except (ValueError, RecursionError):
        raise StationError("invalid_response") from None
    if not isinstance(data, dict) or data.get("model") != "C3X2":
        raise StationError("wrong_device")
    if (
        type(data.get("protocol")) is not int
        or data["protocol"] != 1
        or data.get("firmware") != SUPPORTED_FIRMWARE
        or not isinstance(data.get("agent_version"), str)
        or not AGENT_VERSION.fullmatch(data["agent_version"])
    ):
        raise StationError("unsupported_runtime")
    capabilities = data.get("capabilities")
    allowed = (
        "status",
        "mqtt_call_events",
        "mqtt_door_events",
        "ring_volume",
        "indoor_volume",
        "outdoor_volume",
        "ringer_control",
        "system_metrics",
        "panel_level",
        "voicemail_counts",
        "hardware_revision",
        "panel_lit",
        "display_digest",
        "status_led_levels",
        "flash_writes",
        "live_self_view",
        "recording_archive",
        "station_address",
    )
    if (
        not isinstance(capabilities, list)
        or "status" not in capabilities
        or any(c not in allowed for c in capabilities)
        or len(set(capabilities)) != len(capabilities)
        or (
            "mqtt_door_events" in capabilities
            and "mqtt_call_events" not in capabilities
        )
    ):
        raise StationError("unsupported_runtime")
    for key in ("ring_volume", "indoor_volume", "outdoor_volume"):
        if key in capabilities:
            volume = data.get(key)
            if type(volume) is not int or not 0 <= volume <= 100:
                raise StationError("invalid_response")
        elif key in data:
            raise StationError("invalid_response")
    for key in ("panel_lit",):
        if key in capabilities:
            if type(data.get(key)) is not int or data[key] not in (0, 1):
                raise StationError("invalid_response")
        elif key in data:
            raise StationError("invalid_response")
    if "panel_level" in capabilities:
        level = data.get("panel_level")
        if type(level) is not int or not 1 <= level <= 100:
            raise StationError("invalid_response")
    elif "panel_level" in data:
        raise StationError("invalid_response")
    if "hardware_revision" in capabilities:
        revision = data.get("hardware_revision")
        if not isinstance(revision, str) or not re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}", revision
        ):
            raise StationError("invalid_response")
    elif "hardware_revision" in data:
        raise StationError("invalid_response")
    if "station_address" in capabilities:
        own = data.get("station_address")
        if type(own) is not int or not 0 <= own <= 99:
            raise StationError("invalid_response")
    elif "station_address" in data:
        raise StationError("invalid_response")
    if "display_ram_overlay" in data and (
        "display_digest" not in capabilities or data["display_ram_overlay"] is not True
    ):
        raise StationError("invalid_response")
    if "display_digest" in capabilities:
        digest = data.get("display_digest")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise StationError("invalid_response")
    elif "display_digest" in data:
        raise StationError("invalid_response")
    if "status_led_levels" in capabilities:
        levels = data.get("status_led_levels")
        if (
            not isinstance(levels, dict)
            or set(levels) != {"red", "green", "blue"}
            or any(
                type(value) is not int or not 0 <= value <= 0xFFFFFFFF
                for value in levels.values()
            )
        ):
            raise StationError("invalid_response")
    elif "status_led_levels" in data:
        raise StationError("invalid_response")
    if "flash_writes" in capabilities:
        validate_flash(data.get("flash_writes"))
    elif "flash_writes" in data:
        raise StationError("invalid_response")
    if "voicemail_counts" in capabilities:
        counts = data.get("voicemail")
        if (
            not isinstance(counts, dict)
            or set(counts) - {"latest_at"} != {"total", "unread"}
            or any(type(v) is not int for v in counts.values())
            or (
                "latest_at" in counts
                and (not counts["total"] or not 0 < counts["latest_at"] <= 253402300799)
            )
            or not 0 <= counts["unread"] <= counts["total"]
        ):
            raise StationError("invalid_response")
    elif "voicemail" in data:
        raise StationError("invalid_response")
    if "system_metrics" in capabilities:
        metrics = data.get("metrics")
        if (
            not isinstance(metrics, dict)
            or not metrics
            or any(
                key not in METRIC_LIMITS
                or type(value) is not int
                or not METRIC_LIMITS[key][0] <= value <= METRIC_LIMITS[key][1]
                for key, value in metrics.items()
            )
        ):
            raise StationError("invalid_response")
    elif "metrics" in data:
        raise StationError("invalid_response")
    identity = data.get("identity")
    if (
        not isinstance(identity, str)
        or not re.fullmatch(r"[0-9a-f][048c](?::[0-9a-f]{2}){5}", identity)
        or identity == "00:00:00:00:00:00"
    ):
        raise StationError("invalid_identity")
    return Status(data, identity, data["firmware"], data["agent_version"])


def with_modules(status: Status, modules: tuple[Target, ...] | None) -> Status:
    """The status with the targets of the station's modules (a parse_modules result)."""
    if modules is None:
        return status
    return replace(
        status,
        targets=tuple(module for module in modules if module.kind in ACTIONS),
        outdoor_units=tuple(module for module in modules if module.kind == "BNEU"),
        # The panel reads these addresses as one number; none carries an
        # interface.
        equipment=tuple(
            module
            for module in modules
            if module.kind in EQUIPMENT and module.address.isdecimal()
        ),
        inventory=True,
        reserved=frozenset(t.address for t in modules if t.kind != "BNEU"),
    )


async def read_modules(
    hass: HomeAssistant, config: Mapping[str, Any]
) -> tuple[tuple[Target, ...], frozenset[str]]:
    """The station's modules, read from its answering machine."""
    rows = await agent(hass, config).modules()
    return parse_modules(rows), reserved_addresses(rows)


async def read_host_key(host: str, port: int) -> str:
    """The station's public host key as it presents it now.

    Used once, at setup: the first contact is taken on trust, every later
    connection must show this key again.
    """
    try:
        async with asyncio.timeout(12):
            key = await asyncssh.get_server_host_key(host, port=port)
    except (OSError, TimeoutError, asyncssh.Error):
        raise StationError("cannot_connect") from None
    if key is None:
        raise StationError("cannot_connect")
    return key.export_public_key().decode().strip()


async def connection_options(
    hass: HomeAssistant, config: Mapping[str, Any]
) -> dict[str, Any]:
    try:
        key = asyncssh.import_public_key(config["host_key"].strip())
    except (ValueError, asyncssh.KeyImportError):
        raise StationError("invalid_host_key") from None
    password = config.get("password") or None
    private_key = config.get("private_key", "").strip()
    if not password and not private_key:
        raise StationError("invalid_auth")
    client_keys = None
    if private_key:
        try:
            client_key = await hass.async_add_executor_job(
                import_private_key, private_key, config.get("passphrase", "")
            )
        except ValueError:
            raise StationError("invalid_ssh_key") from None
        client_keys = [client_key]
    auth_methods = ["publickey"] if client_keys else []
    if password:
        auth_methods.extend(["keyboard-interactive", "password"])
    return {
        "port": config["port"],
        "username": config["username"],
        "password": password,
        "known_hosts": ([key], [], []),
        "config": None,
        "gss_auth": False,
        "gss_kex": False,
        "agent_path": None,
        "client_keys": client_keys,
        "preferred_auth": auth_methods,
        "connect_timeout": 12,
        "keepalive_interval": 10,
        "keepalive_count_max": 2,
    }


def agent(hass: HomeAssistant, config: Mapping[str, Any]) -> AgentClient:
    """The client of the agent this entry installed on its station."""
    token = config.get("agent_token")
    if not isinstance(token, str) or not token:
        raise StationError("agent_missing")
    pool = agent_transport.current(hass, config)
    tls = (
        pool.context
        if pool
        else agent_transport.tls_context(config.get("agent_tls_psk"))
    )
    return AgentClient(
        pool or async_get_clientsession(hass),
        config["host"],
        token,
        tls=tls,
        port=config.get("agent_port", DEFAULT_PORT),
        maintenance=config.get("agent_maintenance_token"),
    )


async def verified(hass: HomeAssistant, entry: StationConfigEntry) -> AgentClient:
    """The agent, once it reported the station this entry was set up for."""
    client = agent(hass, entry.data)
    if (await client.state()).get("identity") != entry.unique_id:
        raise StationError("wrong_station")
    return client


async def read_status(
    hass: HomeAssistant,
    config: Mapping[str, Any],
    *,
    include_mailbox: bool = False,
    include_display: bool = False,
    include_video: bool = False,
    include_flash_health: bool = False,
    modules: tuple[Target, ...] | None = None,
) -> Status:
    """The full status, with the targets of ``modules`` (read_modules) if given."""
    client = agent(hass, config)
    status = parse_status(
        await client.status(
            mailbox=include_mailbox,
            display=include_display,
            video=include_video,
            **({"flash_health": True} if include_flash_health else {}),
        )
    )
    return with_modules(status, modules)


async def ssh_status(hass: HomeAssistant, config: Mapping[str, Any]) -> Status:
    """The same probe over SSH: used before an agent is installed."""
    options = await connection_options(hass, config)
    script = await hass.async_add_executor_job(agent_script)
    try:
        async with (
            asyncio.timeout(12),
            asyncssh.connect(config["host"], **options) as connection,
        ):
            result = await connection.run("/bin/bash -s", input=script)
            if result.exit_status == 0 and isinstance(result.stdout, str):
                return parse_status(result.stdout)
    except SSH_ERRORS as err:
        raise ssh_failure(err) from None
    raise StationError(PROBE_ERRORS.get(result.exit_status or -1, "invalid_response"))
