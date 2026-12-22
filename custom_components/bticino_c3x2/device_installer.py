"""Keep the agent and its file overlays in the station's RAM.

Nothing of ours is written to the station's flash. Home Assistant holds the
release and uploads it over SSH into one tmpfs directory whenever the station
is found without it, which is the case after every station restart. The
bundled ``ram-install.bash`` covers the listed station files by bind mount
and has the affected services restarted through the restart flag. A station restart is therefore the complete way back.
"""

import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import re
import secrets
import shlex
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

import asyncssh

from . import api, ram_guard
from .agent_client import (
    DEFAULT_PORT,
    INTERNET_CHECK_FEATURE,
    WIFI_POWER_SAVE,
    WIFI_POWER_SAVE_FEATURE,
    local_rtc_selected,
)
from .api import connection_options
from .contract_base import StationError
from .door_session import (
    STREAM_SETTINGS,
    entrance_calls_enabled,
    internet_check_enabled,
    live_view_enabled,
    stream_settings,
)
from .door_sound import DOOR_SOUND_PATCH, patch_values
from .ram_cleanup import INSTALL_CLEANUP
from .video import encoder_settings, station_photo_seconds

_LOGGER = logging.getLogger(__name__)
BUNDLE = Path(__file__).parent / "device_agent"
# Where this integration writes on the station: below RAM, the
# restart flag in /var/tmp/flags (both tmpfs) and, for the Smart Home
# display, its folders under /run.
RAM = "/var/volatile"
BASE = f"{RAM}/c3x2-agent"
# The display favourite's working folder; it exists while the favourite is set up.
FAVOURITE_ROOT = "/run/bticino-c3x2-favourite"
SCRIPT = "ram-install.bash"
PATCH_TABLE = "patches.conf"
MODEL_FILE = "/home/bticino/sp/dbfiles_ws.xml"
IDENTITY_FILE = "/sys/class/net/wlan0/address"
# Tests run the same commands against a fake root on this machine.
SHELL_PREFIX = ""
AUTO_UPDATE = "agent_auto_update"
STATION_PATCHES = "station_patches"
# Entry option of the free video channel, and the installer's word for it; it
# belongs to the call adapter.
FREE_CHANNEL = "free_channel"
FREE_CHANNEL_PATCH = "free-channel"
BUSY = "station_busy"
_REPORTS: dict[str, dict[str, object]] = {}


@dataclass(frozen=True, slots=True)
class Patch:
    """One entry of the patch table: files that are covered together."""

    id: str
    default: str
    targets: tuple[str, ...]
    restart: tuple[str, ...]

    @property
    def selectable(self):
        """Offered in the settings; the others follow a feature."""
        return self.default in ("on", "off")


def refused_target(target):
    """ram-install.bash's refusal: nothing carrying SSH or the firewall is covered."""
    return any(
        word in target for word in ("ssh", "dropbear", "root-access", "iptables")
    ) or target.startswith("/etc/network/")


def parse_patches(text):
    """The declarative table shipped as ``patches.conf``.

    The rules are ram-install.bash's ``load_patches``; the tests feed both the
    same refused lines.
    """
    found = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if len(fields) != 8:
            raise StationError("agent_bundle_damaged")
        name, target, digest, kind, source, result, restart, default = fields
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", name)
            or not re.fullmatch(r"/[A-Za-z0-9._/-]+", target)
            or ".." in target
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or kind not in ("wrapper", "file", "awk", "values")
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", source)
            or not re.fullmatch(r"-|[a-f0-9]{64}", result)
            or (kind == "awk") != (result != "-")
            or not re.fullmatch(r"next-start|[a-z0-9_-]+(,[a-z0-9_-]+)*", restart)
            or default not in ("on", "off", "live_view")
            or refused_target(target)
        ):
            raise StationError("agent_bundle_damaged")
        services = () if restart == "next-start" else tuple(restart.split(","))
        known = found.get(name)
        if known is not None and known.default != default:
            raise StationError("agent_bundle_damaged")
        found[name] = Patch(
            name,
            default,
            (*(known.targets if known else ()), target),
            tuple(dict.fromkeys((*(known.restart if known else ()), *services))),
        )
    return tuple(found.values())


def patch_table():
    """The table of the bundled release."""
    return parse_patches((BUNDLE / PATCH_TABLE).read_text("ascii"))


def enabled_patches(options, table):
    """What to cover on the station for these entry options.

    Ids of the table; the entrance sound's carries its numbers (``id=1,24,12``)
    and is left out while they are the station's own.
    """
    chosen = options.get(STATION_PATCHES)
    enabled = []
    for patch in table:
        if patch.default == "live_view":
            wanted = live_view_enabled(options)
            if wanted and patch.id == DOOR_SOUND_PATCH:
                if values := patch_values(options):
                    enabled.append(f"{patch.id}={values}")
                continue
        elif isinstance(chosen, (list, tuple)):
            wanted = patch.id in chosen
        else:
            wanted = patch.default == "on"
        if wanted:
            enabled.append(patch.id)
            if patch.id == "original-am" and (
                seconds := station_photo_seconds(options)
            ):
                enabled.append(f"photo-delay={seconds}")
            if patch.id == "original-am":
                enabled.extend(encoder_settings(options))
                if options.get(FREE_CHANNEL):
                    enabled.append(FREE_CHANNEL_PATCH)
    return enabled


def bundle():
    """Version, files and checksum list of the release shipped with the integration."""
    manifest = (BUNDLE / "manifest").read_bytes()
    files = {}
    for line in manifest.decode("ascii").splitlines():
        digest, _, name = line.partition("  ")
        data = (BUNDLE / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise StationError("agent_bundle_damaged")
        files[name] = data
    return files["version"].decode("ascii").strip(), files, manifest


def report(identity: str | None) -> dict[str, object] | None:
    """What the last installation on this station reported, for diagnostics."""
    return _REPORTS.get(identity) if identity else None


async def _run(connection, command, data=None, seconds=30):
    """Output of one command; a refused one names its reason when it gave one."""
    async with asyncio.timeout(seconds):
        result = await connection.run(SHELL_PREFIX + command, input=data, encoding=None)
    if result.exit_status == 0:
        return result.stdout
    detail = None
    for line in reversed((getattr(result, "stderr", b"") or b"").splitlines()):
        try:
            detail = json.loads(line)
        except ValueError:
            continue
        break
    if isinstance(detail, dict):
        if result.exit_status == 75:
            # A call, a session or another run: nothing was changed.
            raise StationError(BUSY)
        _LOGGER.warning(
            "The station refused the RAM installation: %s at step %s, way back: %s",
            detail.get("error"),
            detail.get("step"),
            detail.get("rollback"),
        )
    raise StationError("agent_install_failed")


async def _healthy(client, version, seconds):
    """Wait until the agent answers with this version."""
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        try:
            if (await client.health()).get("version") == version:
                return True
        except StationError:
            pass
        if asyncio.get_running_loop().time() >= deadline:
            return False
        await asyncio.sleep(1)


def _access(config, stored):
    """The agent's port and secrets; an entry that has them keeps them."""
    stored = stored or {}
    access = {
        "agent_port": config.get("agent_port", stored.get("agent_port", DEFAULT_PORT))
    }
    key = stored.get("agent_tls_psk")
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        key = secrets.token_hex(32)
    access["agent_tls_psk"] = key
    for name in ("agent_token", "agent_maintenance_token"):
        value = stored.get(name)
        access[name] = (
            value
            if isinstance(value, str) and len(value) >= 32
            else secrets.token_urlsafe(32)
        )
    if access["agent_token"] == access["agent_maintenance_token"]:
        access["agent_maintenance_token"] = secrets.token_urlsafe(32)
    return access


def _settings(config):
    settings = {
        "tls_psk": config["agent_tls_psk"],
        "token": config["agent_token"],
        "listen_port": str(config.get("agent_port", DEFAULT_PORT)),
        # Select the call adapter. Availability still requires
        # its authenticated live adapter; setup does not start media.
        "local_am": True,
    }
    if config.get("agent_maintenance_token"):
        settings["maintenance_token"] = config["agent_maintenance_token"]
    return json.dumps(settings).encode()


def _probe():
    """Reads only: where we would write, which station this is, what is there."""
    base, ram = shlex.quote(BASE), shlex.quote(RAM)
    return f"""
d={base}
echo "fs=$(stat -f -c %T {ram} 2>/dev/null)"
echo "identity=$(cat {shlex.quote(IDENTITY_FILE)} 2>/dev/null)"
firmware=$(sed -n 's|^[[:space:]]*<ver_webserver>\\([0-9.]*\\)</ver_webserver>[[:space:]]*$|\\1|p' {shlex.quote(MODEL_FILE)} 2>/dev/null)
if [ "$firmware" = "{api.SUPPORTED_FIRMWARE}" ]; then echo supported=yes; fi
set -- ${{SSH_CONNECTION-}}
echo "caller=${{1-}}"
# The interface that carries the address this connection arrived at.
echo "interface=$(ip -o -4 addr show 2>/dev/null | awk -v a="${{3-}}" \
    '{{split($4, x, "/")}} a != "" && x[1] == a {{print $2; exit}}')"
if [ -e "$d" ] || [ -L "$d" ]; then
    if [ -d "$d" ] && [ ! -L "$d" ] && [ "$(stat -c %u:%a "$d")" = 0:700 ]; then
        echo dir=present
        if [ -f "$d/manifest" ] && (cd "$d" && sha256sum -c manifest) > /dev/null 2>&1; then
            echo "manifest=$(sha256sum < "$d/manifest" | cut -d ' ' -f 1)"
        fi
    else
        echo dir=foreign
    fi
else
    echo dir=absent
fi
"""


def _caller(connection, seen):
    """This Home Assistant's IPv4 address as the station sees it."""
    candidates = [seen]
    extra = getattr(connection, "get_extra_info", None)
    if extra is not None:
        local = extra("sockname")
        if local:
            candidates.append(local[0])
    for candidate in candidates:
        try:
            return str(ipaddress.IPv4Address(candidate))
        except ValueError:
            continue
    _LOGGER.warning("The station does not see Home Assistant at an IPv4 address")
    raise StationError("agent_install_failed")


async def _stage(connection, version, files, manifest, *, upload, settings, activate):
    """Serialize transfers and reclaim abandoned files even on a same-version retry."""
    entries = {**files, "manifest": manifest}
    if not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name) for name in entries):
        raise StationError("agent_bundle_damaged")
    scratch = []
    for patch in parse_patches(files[PATCH_TABLE].decode("ascii")):
        for target in patch.targets:
            name = Path(target).name
            scratch.extend([f"stock/.{name}.new", f"generated/.{patch.id}.{name}.new"])
    digest = hashlib.sha256(manifest).hexdigest()
    command = f"""set -eu
umask 077
base={shlex.quote(BASE)}
test -d "$base" || mkdir "$base"
test ! -L "$base"
test "$(stat -c %u:%a "$base")" = 0:700
test "$(stat -f -c %T "$base")" = tmpfs
busy() {{ echo '{{"error":"installer_running"}}' >&2; exit 75; }}
exec 8< "$base"
flock -n 8 || busy
test ! -L "$base/lock"
exec 9>> "$base/lock"
flock -n 9 || busy
allowed={shlex.quote(" ".join(entries))}
scratch={shlex.quote(" ".join(scratch))}
{INSTALL_CLEANUP}
exec 9>&-
trap 'clean_incoming || :' EXIT
trap 'exit 1' HUP TERM INT
"""
    data = b""
    if upload:
        command += 'mkdir "$base/incoming"\n'
        for name, blob in entries.items():
            command += f'timeout 30 head -c {len(blob)} > "$base/incoming/{name}"\n'
        data = b"".join(entries.values())
        command += f"""
(cd "$base/incoming" &&
 test "$(sha256sum < manifest | cut -d ' ' -f1)" = {digest} &&
 sha256sum -c manifest > /dev/null &&
 chmod 700 c3x2-agent &&
 test "$(./c3x2-agent --version)" = {shlex.quote(version)})
trap '' HUP PIPE
/bin/bash "$base/incoming/{SCRIPT}" install </dev/null
"""
    command += f"""
test "$(sha256sum < "$base/manifest" | cut -d ' ' -f1)" = {digest}
trap 'rm -f -- "$base/config.json.new"' EXIT
timeout 30 cat > "$base/config.json.new"
test "$(wc -c < "$base/config.json.new")" -eq {len(settings)}
trap '' HUP PIPE
/bin/bash "$base/{SCRIPT}" activate {activate} </dev/null
"""
    return await _run(
        connection, command, data + settings, seconds=600 if upload else 330
    )


async def _protect(connection, *, check_only=False, options=None):
    """Refuse an unprotected agent start, including after a station reboot."""
    try:
        await _run(
            connection,
            ram_guard.command(check_only=check_only, options=options),
            seconds=60,
        )
    except (StationError, ValueError) as err:
        raise StationError("ram_protection_failed") from err


# The longest the check before a station action may take.
CHECK_SECONDS = 60


async def check_station(connection, identity, *, guard=True):
    """The check over SSH before any action on the station.

    The connection reaches the entry's station and, with guard, the RAM
    protection is in place. Raises StationError: wrong_station,
    ram_protection_failed, or why the command failed.
    """
    async with asyncio.timeout(CHECK_SECONDS):
        seen = await _run(connection, "cat " + shlex.quote(IDENTITY_FILE))
        if not identity or seen.decode().strip().lower() != identity:
            raise StationError("wrong_station")
        if guard:
            await _protect(connection, check_only=True)


async def _protected_entry(hass, entry):
    options = await connection_options(hass, entry.data)
    try:
        async with asyncssh.connect(entry.data["host"], **options) as connection:
            await check_station(connection, entry.unique_id)
    except api.SSH_ERRORS as err:
        raise api.ssh_failure(err) from None


async def _deploy(
    hass, config, identity, version, files, manifest, enabled, *, options=None
):
    """Bring the station to the bundled release with these patches covered.

    Does nothing to a station that already is in that state. Returns what
    the station's installer reported.
    """
    if any(
        not re.fullmatch(
            r"[a-z0-9][a-z0-9-]{0,31}(=[0-9]{1,3}(,[0-9]{1,3}){0,7})?", name
        )
        for name in enabled
    ):
        raise StationError("agent_install_failed")
    port = int(config.get("agent_port", DEFAULT_PORT))
    settings = _settings(config)
    login = await connection_options(hass, config)
    try:
        async with asyncssh.connect(config["host"], **login) as connection:
            seen = dict(
                line.partition("=")[::2]
                for line in (await _run(connection, _probe())).decode().splitlines()
            )
            if seen.get("identity", "").strip().lower() != identity:
                raise StationError("wrong_station")
            if seen.get("supported") != "yes":
                raise StationError("unsupported_runtime")
            if seen.get("fs") != "tmpfs" or seen.get("dir") == "foreign":
                # Never write where it would reach the flash or foreign files.
                _LOGGER.warning(
                    "%s is %s (directory: %s); nothing was written to the station",
                    RAM,
                    seen.get("fs") or "unknown",
                    seen.get("dir"),
                )
                raise StationError("agent_install_failed")
            caller = _caller(connection, seen.get("caller", ""))
            interface = seen.get("interface") or "wlan0"
            if not re.fullmatch(r"[a-z][a-z0-9]{0,14}", interface):
                raise StationError("agent_install_failed")
            # The protection's start ends with its own check.
            await _protect(connection, options=options)
            raw = await _stage(
                connection,
                version,
                files,
                manifest,
                upload=seen.get("manifest") != hashlib.sha256(manifest).hexdigest(),
                settings=settings,
                activate=shlex.join([caller, interface, str(port), *enabled]),
            )
    except api.SSH_ERRORS as err:
        raise api.ssh_failure(err) from None
    try:
        result = json.loads(raw.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise StationError("agent_install_failed") from None
    if not isinstance(result, dict) or not isinstance(result.get("patches"), dict):
        raise StationError("agent_install_failed")
    for name, state in result["patches"].items():
        if isinstance(state, str) and state.startswith("skipped:"):
            _LOGGER.warning(
                "Station patch %s was not applied: %s",
                name,
                state.removeprefix("skipped:"),
            )
    _REPORTS[identity] = result
    return result


async def install(hass, config, identity, stored=None, options=None):
    """Put the bundled release into the station's RAM and return its access data.

    ``stored`` is the data of an entry that was set up before: its port and
    secrets are used again.
    """
    version, files, manifest = await hass.async_add_executor_job(bundle)
    table = parse_patches(files.get(PATCH_TABLE, b"").decode("ascii"))
    access = _access(config, stored)
    merged = {**config, **access}
    await _deploy(
        hass,
        merged,
        identity,
        version,
        files,
        manifest,
        enabled_patches(options or {}, table),
        options=options,
    )
    client = api.agent(hass, merged)
    if not await _healthy(client, version, 30):
        raise StationError("agent_unreachable")
    if (await client.state()).get("identity") != identity:
        raise StationError("wrong_station")
    return access


async def ensure(hass, entry, deferred=None, *, sound_options=None):
    """A reachable agent of the bundled release with the entry's patches covered.

    A station that was restarted has lost all of it and gets it again.
    ``deferred`` is called with the reason when the station was not checked
    or changed and the running agent stays in use.
    """
    client = api.agent(hass, entry.data)
    version, files, manifest = await hass.async_add_executor_job(bundle)
    table = parse_patches(files.get(PATCH_TABLE, b"").decode("ascii"))
    try:
        running = (await client.health()).get("version")
    except StationError:
        running = None
    if running is None or running == version or entry.options.get(AUTO_UPDATE, True):
        try:
            report_data = await _deploy(
                hass,
                entry.data,
                entry.unique_id,
                version,
                files,
                manifest,
                enabled_patches(
                    sound_options if sound_options is not None else entry.options, table
                ),
                options=entry.options,
            )
        except StationError as err:
            # An agent that answers stays in use while the station is in a
            # call or SSH does not answer; Recovery tries again.
            if (
                sound_options is not None
                or running is None
                or str(err) not in ("cannot_connect", BUSY)
            ):
                raise
            await _protected_entry(hass, entry)
            if deferred is not None:
                deferred(str(err))
        else:
            if sound_options is not None:
                expected = "active" if patch_values(sound_options) else "off"
                if report_data["patches"].get(DOOR_SOUND_PATCH) != expected:
                    raise StationError("agent_install_failed")
            if not await _healthy(client, version, 30):
                raise StationError("agent_unreachable")
    else:
        if sound_options is not None:
            raise StationError("agent_install_failed")
        await _protected_entry(hass, entry)
    if (await client.state()).get("identity") != entry.unique_id:
        raise StationError("wrong_station")
    if entry.data.get("agent_maintenance_token"):
        caps = await client.capabilities()
        # A bundle replacement removes stream-settings after the coordinator's
        # first poll. Restore it before reporting the new RAM installation ready.
        if (
            caps.get("api") == 1
            and live_view_enabled(entry.options)
            and STREAM_SETTINGS in caps.get("features", ())
        ):
            await client.set_stream_settings(stream_settings(entry.options))
        if caps.get("api") == 1 and local_rtc_selected(caps):
            # This controls subsequent rings only. Session startup must not
            # change a recipient or take ownership away from another caller.
            recipient = (
                "ha"
                if live_view_enabled(entry.options)
                and entrance_calls_enabled(entry.options)
                else "app"
            )
            if await client.entrance_recipient() != recipient:
                await client.set_entrance_recipient(recipient)
        if WIFI_POWER_SAVE_FEATURE in caps.get("features", ()):
            # The station keeps the setting in RAM only; a restart loses it.
            wanted = bool(entry.options.get(WIFI_POWER_SAVE, True))
            if (await client.wifi())["power_save_setting"] != wanted:
                try:
                    await client.set_wifi_power_save(wanted)
                except StationError as err:
                    # Saved on the station; written once its Wi-Fi worker runs.
                    if str(err) != "wifi_worker_unavailable":
                        raise
        if INTERNET_CHECK_FEATURE in caps.get("features", ()):
            wanted = internet_check_enabled(entry.options)
            if await client.internet_check() != wanted:
                await client.set_internet_check(wanted)
    return client


async def running_agent(hass, entry):
    """The running agent and its verified RAM mount: (client, release, installed).

    installed is True right after a background installation put it there.

    None where it is missing, does not answer or is an older release that is
    to be updated: the installation then runs in the background.
    """
    client = api.agent(hass, entry.data)
    version, _, _ = await hass.async_add_executor_job(bundle)
    try:
        release = (await client.health()).get("version")
        identity = (await client.state()).get("identity") if release else None
    except StationError:
        return None
    if not isinstance(release, str):
        return None
    if identity != entry.unique_id:
        raise StationError("wrong_station")
    # After a background installation the running agent is used, even an
    # older one the station kept because it was in a call.
    state = _installs.get(entry.entry_id)
    installed = bool(state and state.completed)
    if state:
        state.completed = False
    if release != version and entry.options.get(AUTO_UPDATE, True) and not installed:
        return None
    if installed:
        # The installation that just ended checked the protection itself.
        return client, release, installed
    try:
        await _protected_entry(hass, entry)
    except StationError as err:
        if str(err) == "ram_protection_failed":
            return None
        # The agent is only ever started under the RAM protection, and both
        # last until the station restarts. Without SSH the entry is set up;
        # Recovery checks again and asks for new credentials if needed.
        if str(err) not in ("cannot_connect", "invalid_auth"):
            raise
        _LOGGER.warning("The RAM protection could not be checked: %s", err)
    return client, release, installed


@dataclass(slots=True)
class _Installation:
    task: asyncio.Task | None = None
    completed: bool = False
    refused: bytes | None = None
    failure: str | None = None


_installs: dict[str, _Installation] = {}
_login_key = secrets.token_bytes(32)


def _login_id(entry):
    """Compare only SSH settings, without retaining credentials on failure."""
    keys = (
        "host",
        "port",
        "host_key",
        "username",
        "password",
        "private_key",
        "passphrase",
    )
    return hmac.digest(
        _login_key, json.dumps([entry.data.get(k) for k in keys]).encode(), "sha256"
    )


async def forget(entry):
    """Detach first, then let an in-flight deployment settle before removal."""
    state = _installs.pop(entry.entry_id, None)
    if state and state.task:
        await asyncio.gather(state.task, return_exceptions=True)
    _REPORTS.pop(getattr(entry, "unique_id", None), None)


# What an agent of another build answers that this release cannot read. Only
# that is mended by installing again; a station that is slow or out of reach
# is not.
UNREADABLE = ("invalid_response", "unsupported_runtime")


def login_refused(entry):
    """Whether the station refused this entry's login, and it is unchanged since."""
    state = _installs.get(entry.entry_id)
    return bool(
        state and state.refused and hmac.compare_digest(state.refused, _login_id(entry))
    )


def last_failure(entry):
    """Why the entry's last background installation failed, else None."""
    state = _installs.get(entry.entry_id)
    return state.failure if state else None


def note_failure(entry, reason):
    """Keep why the installation failed, for the next setup of the entry."""
    _installs.setdefault(entry.entry_id, _Installation()).failure = reason


def login_accepted(entry):
    """The station took this entry's login: it is tried again when needed."""
    if state := _installs.get(entry.entry_id):
        state.refused = None


def install_later(hass, entry, failed):
    """Install in the background; the entry is set up again once it is in place.

    Home Assistant's start does not wait for SSH, an upload or a restart of
    the station's services.
    """
    if getattr(entry, "disabled_by", None):
        return
    state = _installs.setdefault(entry.entry_id, _Installation())
    if state.task is not None:
        return
    login = _login_id(entry)

    def current():
        return (
            _installs.get(entry.entry_id) is state
            and not getattr(entry, "disabled_by", None)
            and hass.config_entries.async_get_entry(entry.entry_id) is entry
            and login == _login_id(entry)
        )

    async def install():
        try:
            if not current():
                return
            await ensure(hass, entry)
        except StationError as err:
            if not current():
                return
            _LOGGER.warning("The station's RAM installation is not in place: %s", err)
            if str(err) == "invalid_auth":
                state.refused = login
            state.failure = str(err)
            failed(str(err))
        else:
            if current():
                state.failure = state.refused = None
                state.completed = True
                hass.config_entries.async_schedule_reload(entry.entry_id)
        finally:
            state.task = None

    state.task = hass.async_create_background_task(
        install(), "bticino_c3x2 installation", eager_start=False
    )


class Recovery:
    """Puts the RAM installation back when the agent stops answering.

    A restarted station comes back without agent and overlays. The entry's
    status poll asks for a recovery when it cannot connect; attempts run in
    the background, one at a time, with growing pauses between failures. An
    attempt that failed while the agent answers is repeated as well: the
    entry's options are not applied yet.
    """

    PAUSES = (60, 120, 300, 600, 900)
    BUSY_PAUSE = 60
    # Failures that no retry resolves: the user is asked (re-authentication
    # or a Repair) and the next attempt waits the longest pause.
    USER_ACTION = ("invalid_auth", "host_key_mismatch", "wrong_station")

    def __init__(self, hass, entry, done=None, failed=None):
        self.hass = hass
        self.entry = entry
        self.done = done
        self.failed = failed
        self.failures = 0
        self.not_before = 0.0
        self.task = None
        # The agent did not answer since the last good poll.
        self.lost = False
        # The last attempt did not check the station.
        self.pending = False

    def reachable(self):
        """The agent answered: the pauses start again from the first.

        Wi-Fi drops that heal on their own must not stretch the wait after
        the next real restart of the station. What is still pending is tried
        again, with growing pauses while the agent goes on answering.
        """
        if self.task is not None and not self.task.done():
            return
        if self.lost or not self.pending:
            self.lost = False
            self.failures = 0
            self.not_before = 0.0
        if self.pending:
            self._start()

    async def restore_sound(self):
        try:
            await ensure(self.hass, self.entry, deferred=self._postpone)
        except StationError:
            self.pending = True
            raise

    def request(self):
        """Start an attempt unless one runs or the pause has not passed."""
        self.lost = True
        return self._start()

    def _start(self):
        stream = getattr(getattr(self.entry, "runtime_data", None), "door_stream", None)
        if getattr(stream, "learning", None) is not None:
            self.pending = True
            return False
        if (self.task is not None and not self.task.done()) or (
            monotonic() < self.not_before
        ):
            return False
        self.task = self.entry.async_create_background_task(
            self.hass, self._attempt(), "bticino_c3x2 station recovery"
        )
        return True

    def _postpone(self, reason):
        """Set the pause before the next attempt."""
        self.pending = reason not in self.USER_ACTION
        if reason == BUSY:
            pause = self.BUSY_PAUSE
        elif reason in self.USER_ACTION:
            pause = self.PAUSES[-1]
            self.failures += 1
            if self.failed is not None:
                self.failed(reason)
        else:
            pause = self.PAUSES[min(self.failures, len(self.PAUSES) - 1)]
            self.failures += 1
            # The station refused the RAM protection: say so, and go on trying.
            if reason == "ram_protection_failed" and self.failed is not None:
                self.failed(reason)
        self.not_before = monotonic() + pause
        _LOGGER.log(
            logging.WARNING if self.failures <= 1 else logging.DEBUG,
            "The station's RAM installation was not checked or changed (%s); "
            "next attempt in %s s at the earliest",
            reason,
            pause,
        )

    async def _attempt(self):
        deferred = []
        try:
            client = await ensure(self.hass, self.entry, deferred.append)
        except StationError as err:
            self._postpone(str(err))
            return
        if deferred:
            # The agent answered just now: only the pause counts.
            self.lost = False
            self._postpone(deferred[0])
            if self.done is not None:
                await self.done(client)
            return
        self.pending = False
        self.failures = 0
        self.not_before = monotonic() + self.PAUSES[0]
        _LOGGER.info("The station's RAM installation is in place again")
        if self.done is not None:
            await self.done(client)


async def remove(hass, config, identity):
    """Take the RAM installation off the station; a station restart does the same."""
    base = shlex.quote(BASE)
    command = (
        f"[ ! -e {shlex.quote(FAVOURITE_ROOT)} ] || exit 1; "
        f'd={base}; [ -d "$d" ] || exit 0; '
        f'if [ -f "$d/{SCRIPT}" ]; then exec /bin/bash "$d/{SCRIPT}" deactivate; fi; '
        # Never activated: only an interrupted upload is left.
        f'[ ! -e "$d/applied" ] && rm -rf -- "$d"'
    )
    try:
        options = await connection_options(hass, config)
        for _ in range(6):
            try:
                async with asyncssh.connect(config["host"], **options) as connection:
                    await check_station(connection, identity, guard=False)
                    present = await _run(
                        connection, f"test ! -e {base} || echo present"
                    )
                    if not present.strip():
                        return True
                    await _protect(connection, check_only=True)
                    await _run(connection, command, seconds=240)
                return True
            except StationError as err:
                if str(err) != BUSY:
                    raise
            # In a call: the services are not restarted under it.
            await asyncio.sleep(10)
    except (StationError, KeyError, *api.SSH_ERRORS):
        pass
    _LOGGER.warning(
        "The RAM installation could not be removed from the station; "
        "restarting the station removes it"
    )
    return False


async def stop_mode(hass, entry):
    """Unload first so no HA recovery can race the removal."""
    from homeassistant.config_entries import ConfigEntryDisabler

    state = _installs.get(entry.entry_id)
    if state and state.task is not None:
        return "ram_busy"
    runtime = getattr(entry, "runtime_data", None)
    if runtime is None:
        return "ram_stop_failed"
    recovery = runtime.recovery.task
    if recovery is not None and not recovery.done():
        return "ram_busy"
    # The installer also checks the station directly before service restarts.
    # Entries without event subscriptions never mark the feed ready.
    if runtime.feed.closed:
        return "ram_stop_failed"
    if runtime.feed.sessions.kind not in (None, "idle") or runtime.feed.sessions.busy:
        return "ram_busy"
    if not await hass.config_entries.async_set_disabled_by(
        entry.entry_id, ConfigEntryDisabler.USER
    ):
        return "ram_stop_failed"
    await forget(entry)
    if not await remove(hass, entry.data, entry.unique_id):
        return "ram_stop_failed"
    return "ram_stopped"
