"""Prepare display standby support with or without the optional shortcut."""

import asyncio
import hashlib
import logging
import re
import secrets
import shlex
import struct
from pathlib import Path

from . import api
from .device_installer import FAVOURITE_ROOT as ROOT
from .device_installer import check_station
from .display_overlay import SLOT, DisplayFiles, shortcut_slots

_LOGGER = logging.getLogger(__name__)
APP = "/usr/share/flutter/gui_c300xii/3.38.3/release/lib/libapp.so"
INPUT_SHA = "d73ef8af718b163e93e81d600fd81934654db92cab9698553b6abc4ea288f280"
CLIENT = "5c049cd41ced1e982908f020cad24a089839de837114702ebb3251aa020d4702"
STANDBY = "cc4cc082ad9cab74d81155f2b0e9129ebc88cfdd60a823dea01ea5e56238acd6"
LAUNCHER = Path(__file__).with_name("favourite.bin")
LAUNCHER_SHA = "0efc81bb23565d6a70475b77d9b8a3d005d9a7a1a0d20c918008e808dfb349f2"
CFG = "/home/bticino/cfg/extra"
FILES = (CFG + "/47/mymodules", CFG + "/0/gui_favourites.json")
# A second restore within this time ends the attempts.
RESTORE_SECONDS = 600
SOCKET = "/run/bticino-c3x2-panel/open.sock"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def launcher():
    code = LAUNCHER.read_bytes()
    if len(code) != _LAUNCHER_SIZE or digest(code) != LAUNCHER_SHA:
        raise ValueError("Unexpected Smart Home launcher")
    return code


_ENTRY = 0x9A656C
_START = 0x9D0230
_TIMER = 0x7039F0
_SKIP = 192
_LAUNCHER_SIZE = 320


def _display_ranges(shortcut):
    """Describe each write as destination, length, source, skip and both digests.

    A dash stands for no digest: the whole input and the whole result are
    checked anyway.
    """
    code_size = _LAUNCHER_SIZE if shortcut else _LAUNCHER_SIZE - _SKIP
    if shortcut:
        yield (_START, 4, "input", _ENTRY, "-", "-")
        yield (
            _START + 4,
            _LAUNCHER_SIZE,
            "launcher",
            0,
            "7b6436b0c98f62380866d9432c2af0ee08ce16a171bda6951aecd95ee1307d61",
            LAUNCHER_SHA,
        )
        yield (
            _ENTRY,
            4,
            "launcher",
            code_size + 16,
            "-",
            "d0c4ded1961ec0963dfbe893d6b51fc8431fb5e1b509b0e25181a9f9ed51b288",
        )
    else:
        yield (
            _START + 4 + _SKIP,
            _LAUNCHER_SIZE - _SKIP,
            "launcher",
            0,
            "38723a2e5e8a17aa7950dc008209944e898f69a7bd10a23c839d341e935fd5ca",
            "e2712c17d4e71f633449c4ed3ac86b9ddfde174ecff001cf9f86d54aa9367af9",
        )
    yield (
        0xD0,
        16,
        "launcher",
        code_size,
        "596aa5557e531ab98db958ac236f4c6443858dec5acc2018e800ab879a1706d0",
        "044419292356e123c6ceee455f3578a86a535fc863d8c94abaf1dee6a8fe52ca",
    )
    yield (
        _TIMER,
        4,
        "launcher",
        code_size + 20,
        "-",
        "7b4f7648c9244cf9cc166f62aacdbf08bf27e3aae897dd5feb4fffbc66094b3f",
    )


def _inventory_hash(files):
    inventory, _ = files._read()
    ids = sorted(row["id"] for row in inventory["modules"])
    if not all(
        re.fullmatch(r"[a-fA-F0-9]{6}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}", key)
        for key in ids
    ):
        raise ValueError("Unsupported module identity")
    return digest("".join(key + "\n" for key in ids).encode())


def _lease_key(entry_id, shortcut, slots):
    """Distinguish a changed layout from a different HA entry."""
    identity = digest(entry_id.encode())
    layout = digest(f"v2:{shortcut}:{slots}:{LAUNCHER_SHA}".encode())
    return f"{identity}.{layout}"


def _resume_command(owner):
    """Bridge the authenticated replacement SSH channel to the RAM owner."""
    nonce = secrets.token_hex(16)
    script = rf"""set -eu
trap '' HUP
cd {ROOT}
[[ ! -L {ROOT} && $(stat -c %u:%a .) == "$(id -u):700" ]] || exit 75
[[ -p renew && ! -L renew && -f active ]] || exit 75
exec 8<>renew
printf '%s\n' 'claim {owner} {nonce}' >&8
for ((i=0;i<80;i++)); do
    [[ -f active ]] || exit 75
    if [[ -f attached && $(<attached) == {nonce} ]]; then
        echo ACTIVE
        while IFS= read -r -t 180 message; do
            [[ -f active && -f attached && $(<attached) == {nonce} ]] || exit 75
            case "$message" in
                keep|stop|restart) printf '%s %s\n' {nonce} "$message" >&8 ;;
                *) exit 75 ;;
            esac
            [[ $message == keep ]] || exit 0
        done
        printf '%s closed\n' {nonce} >&8
        exit 0
    fi
    sleep 0.1
done
exit 75
"""
    return "/bin/bash -c " + shlex.quote(script)


def prepare(source: DisplayFiles | None, checksums="", slots=(SLOT,), owner=""):
    view = None
    if source:
        # Keep the actual input digests for the under-lock check on the station.
        sums = {}
        for line in checksums.splitlines():
            checksum, _, path = line.partition("  ")
            if path in FILES:
                if path in sums:
                    raise ValueError("Duplicate inventory digest")
                sums[path] = checksum
        base = source.without_appended_shortcut(
            *(sums.get(path) for path in FILES), slots=slots
        )
        view = base.with_smart_home(slots)
    code = launcher()
    size = _START + 4 + len(code) - 0x4D0000
    sizes = struct.pack("<QQ", size, size)
    branch = struct.pack("<I", 0x14000000 | ((_START - _ENTRY) // 4))
    lease = struct.pack("<I", 0x94000000 | ((_START + 4 + _SKIP - _TIMER) // 4))
    offset = 0 if view else _SKIP
    data = [code[offset:] + sizes + branch + lease]
    if view:
        data.extend((view.modules, view.favourites))
    ranges = "\n".join(" ".join(map(str, row)) for row in _display_ranges(bool(view)))
    header = f"""set -eu
umask 077
owner={shlex.quote(owner)}
app={APP}
cfg={CFG}
d={ROOT}
socket={SOCKET}
input_sha={INPUT_SHA}
shortcut={int(bool(view))}
candidate_sha={CLIENT if view else STANDBY}
ranges='{ranges}'
"""
    if source:
        header += f"""modules={digest(source.modules)}
favourites={digest(source.favourites)}
base_inventory={_inventory_hash(base)}
panel_inventory={_inventory_hash(view)}
repair={int(base is not source)}
"""
        if base is not source:
            data.append(base.favourites)
    for name, blob in zip(
        ("launcher", "modules", "favourites", "baseline")[: len(data)],
        data,
        strict=True,
    ):
        header += f"{name}_size={len(blob)}\n"
        header += f"{name}_sha={digest(blob)}\n"
    if source and slots != (SLOT,):
        # Both selectors start at the same address. Only change the two
        # comparison operands after verifying the complete default build.
        tailored = bytearray(code)
        for pos, slot in zip((28, 36), (slots[0], slots[-1]), strict=True):
            original = struct.unpack_from("<I", code, pos)[0]
            if original != 0xF100021F | (SLOT << 10):
                raise ValueError("Invalid selector")
            struct.pack_into("<I", tailored, pos, 0xF100021F | slot << 10)
        header += f"selectors={digest(tailored)}\n"
        data.append(bytes(tailored))
    base = Path(__file__).parent
    idle = (base / "device_agent/station-idle.sh").read_text()
    script = header + idle + (base / "panel_favourite.bash").read_text()
    return "/bin/bash -c " + shlex.quote(script), b"".join(data)


class Favourite:
    def __init__(self, session, *, shortcut=True):
        self.shortcut = shortcut
        self.ready = asyncio.Event()
        self.session = session
        self.state = "waiting"
        self.last_restore = None
        self.stop = asyncio.Event()
        self.wakeup = asyncio.Event()
        self.task = None

    def start(self):
        self.task = self.session.entry.async_create_background_task(
            self.session.hass, self._watch(), "C3X2 display support"
        )

    def request_stop(self):
        self.stop.set()
        self.wakeup.set()

    async def close(self):
        self.request_stop()
        if self.task:
            await self.task

    def can_prepare(self):
        return self.session.idle() and (
            not self.shortcut
            or self.session.waiting is not None
            or self.session.reattaching
        )

    async def _watch(self):
        clock = asyncio.get_running_loop().time
        restored = None
        while not self.stop.is_set():
            self.wakeup.clear()
            if self.can_prepare():
                try:
                    await self._connect()
                except (FileNotFoundError, ValueError):
                    self.state = "invalid_inputs"
                    _LOGGER.warning("Check Smart Home launcher and station inventory")
                    return
                except (*api.SSH_ERRORS, api.StationError) as err:
                    self.state = "disconnected"
                    _LOGGER.warning(
                        "Smart Home display support disconnected (%s)",
                        type(err).__name__,
                    )
                if self.state == "restored" and not self.stop.is_set():
                    if restored is not None and clock() - restored < RESTORE_SECONDS:
                        _LOGGER.warning(
                            "Smart Home display support restored twice, leaving the station's own display active"
                        )
                        return
                    restored = clock()
                    self.state = "waiting"
                if self.state in ("refused", "restore_failed"):
                    _LOGGER.warning(
                        "Smart Home display support stopped (%s)", self.state
                    )
                    return
            # A fresh listener has already reached the station. Retry the
            # display lease without waiting out the previous transport failure.
            delay = 30 if self.state in ("disconnected", "busy") else 1
            if self.stop.is_set():
                break
            try:
                await asyncio.wait_for(self.wakeup.wait(), delay)
            except TimeoutError:
                pass

    async def _connect(self):
        s = self.session
        entry = s.entry
        async with s.ssh.acquire() as ssh:
            try:
                await check_station(ssh, entry.unique_id)
            except api.StationError as err:
                if str(err) == "wrong_station":
                    self.state = "refused"
                    return
                raise
            async with asyncio.timeout(15):
                test_socket = (
                    f"test -S {SOCKET} || test -S {ROOT}/window.sock || exit 75; "
                    if self.shortcut
                    else ""
                )
                slots = shortcut_slots(entry.options) if self.shortcut else (SLOT,)
                owner = _lease_key(entry.entry_id, self.shortcut, slots)
                ready = await ssh.run(
                    test_socket + f"{{ test ! -e {ROOT} || "
                    f"{{ test -p {ROOT}/renew && echo resume; }}; }} || exit 1; "
                    f"if test -S {ROOT}/window.sock; then echo window; fi"
                )
                if ready.exit_status:
                    self.state = "waiting" if ready.exit_status == 75 else "busy"
                    return
                resume = ready.stdout.startswith("resume\n")
                if not self.shortcut and ready.stdout.endswith("window\n"):
                    s.listen()
            if resume:
                if self.stop.is_set() or not self.can_prepare():
                    return
                async with ssh.create_process(
                    _resume_command(owner), encoding=None
                ) as proc:
                    await self._lease(proc, None)
                return
            async with asyncio.timeout(15):
                parts = []
                for path in FILES if self.shortcut else ():
                    result = await ssh.run(
                        "head -c 262145 " + path, encoding=None, check=True
                    )
                    if len(result.stdout) > 262144:
                        raise ValueError("Oversized inventory")
                    parts.append(result.stdout)
                checksums = ""
                if self.shortcut:
                    result = await ssh.run(
                        "head -c 2048 /var/volatile/c3x2-bootguard/settings.sha256"
                    )
                    if not result.exit_status:
                        checksums = result.stdout
                cmd, data = await s.hass.async_add_executor_job(
                    prepare,
                    DisplayFiles(*parts) if self.shortcut else None,
                    checksums,
                    slots,
                    owner,
                )
            if self.stop.is_set() or not self.can_prepare():
                return
            self.state = "staging"
            async with ssh.create_process(cmd, encoding=None) as proc:
                await self._lease(proc, data)

    # Keep the normal heartbeat independent of the station restart grace period.
    KEEP_SECONDS = 20

    async def _lease(self, proc, data):
        async with asyncio.timeout(12 if data is None else 110):
            if data is not None:
                proc.stdin.write(data)
                await proc.stdin.drain()
            line = await proc.stdout.readline()
        if line != b"ACTIVE\n":
            self.state = "busy" if data is None or line == b"BUSY\n" else "refused"
            return
        self.state = "active"
        self.ready.set()
        stop = asyncio.ensure_future(self.stop.wait())
        reading = None
        try:
            while True:
                if reading is None:
                    reading = asyncio.ensure_future(proc.stdout.readline())
                done, _ = await asyncio.wait(
                    (reading, stop),
                    timeout=self.KEEP_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if reading in done:
                    break
                if stop in done:
                    return
                proc.stdin.write(b"keep\n")
                await proc.stdin.drain()
            line = reading.result()
            reasons = {
                b"RESTORED\n": "unspecified",
                b"RESTORED display\n": "display_changed",
                b"RESTORED timeout\n": "heartbeat_timeout",
                b"RESTORED closed\n": "channel_closed",
            }
            if line in reasons:
                self.last_restore = reasons[line]
                self.state = "restored"
            else:
                self.state = "disconnected" if not line else "restore_failed"
        except api.SSH_ERRORS:
            self.state = "disconnected"
            raise
        finally:
            stop.cancel()
            if reading is not None and not reading.done():
                reading.cancel()
            self.ready.clear()
            if self.session.task and not self.session.waiting:
                self.session.lost()
            if self.state == "active":
                self.state = "released"
                restarting = self.session.hass.is_stopping
                proc.stdin.write(b"restart\n" if restarting else b"stop\n")
                proc.stdin.write_eof()
                async with asyncio.timeout(2):
                    await proc.stdin.drain()
