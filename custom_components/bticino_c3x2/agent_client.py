"""HTTP client of the agent that runs on the station."""

import asyncio
import json
import re
import ssl
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from typing import Any, Self

import aiohttp

from .agent_transport import AgentPool
from .bus_frames import unit_address_valid
from .contract_base import StationError

type Payload = dict[str, Any]

PICTURE_RANGES = {
    "brightness": range(0, 101, 10),
    "contrast": range(0, 101, 10),
    "saturation": range(0, 101, 10),
    "sharpness": range(-1, 4),
    "hue": range(-128, 128),
}
DEFAULT_PORT = 8477
PROBE_ERRORS = {
    20: "wrong_device",
    21: "unsupported_runtime",
    22: "invalid_identity",
    126: "unsupported_runtime",
    127: "unsupported_runtime",
}
TRANSPORT = (aiohttp.ClientError, asyncio.TimeoutError, OSError)
ORIGINAL_AM_RTC = "original_am_rtc_v1"
ORIGINAL_AM_HOME_CALL = "original_am_home_call_v1"
INTERNET_CHECK_FEATURE = "internet_check_v1"
WIFI_POWER_SAVE_FEATURE = "wifi_power_save_v1"
# The entry option behind the Wi-Fi power save switch; on is the default.
WIFI_POWER_SAVE = "wifi_power_save"
ORIGINAL_AM = "original_am"
LOCAL_SDP_MAX = 49152


def local_rtc_selected(capabilities: Mapping[str, object]) -> bool:
    """Keep the configured call service selected while its adapter is unavailable."""
    features = capabilities.get("features", ())
    return capabilities.get("local_rtc_configured") is True or (
        isinstance(features, (list, tuple)) and ORIGINAL_AM_RTC in features
    )


def local_rtc_available(capabilities: Mapping[str, object]) -> bool:
    """Whether the call adapter may take a session now."""
    features = capabilities.get("features", ())
    return (
        capabilities.get("local_rtc_backend") == ORIGINAL_AM
        and isinstance(features, (list, tuple))
        and ORIGINAL_AM_RTC in features
    )


def ice_valid(candidate: object, mline: object) -> bool:
    """One printable ICE candidate of at most 2048 bytes for the first two media lines."""
    return (
        isinstance(candidate, str)
        and 1 <= len(candidate.encode()) <= 2048
        and all(32 <= ord(char) <= 126 for char in candidate)
        and type(mline) is int
        and mline in (0, 1)
    )


@dataclass(frozen=True, slots=True)
class LocalSessionOwner:
    """Immutable native owner and the HA role selected by its controller."""

    owner_id: str
    epoch: str
    generation: int
    cursor: int
    role: str = "offerer"
    ha_address: str | None = field(default=None, repr=False)

    @classmethod
    def _identity(cls, value: object) -> tuple[str, str, int, int]:
        if (
            not isinstance(value, dict)
            or any(
                not isinstance(value.get(key), str)
                or re.fullmatch(r"[a-f0-9]{32}", value[key]) is None
                for key in ("owner_id", "epoch")
            )
            or type(value.get("generation")) is not int
            or not 1 <= value["generation"] <= 999999999
            or type(value.get("cursor")) is not int
            or not 0 <= value["cursor"] <= 2**64 - 1
        ):
            raise StationError("invalid_response")
        return value["owner_id"], value["epoch"], value["generation"], value["cursor"]

    @classmethod
    def parse(cls, value: dict[str, Any]) -> Self:
        identity = cls._identity(value)
        if value.get("backend") != ORIGINAL_AM or value.get("role") not in (
            "offerer",
            "answerer",
        ):
            raise StationError("invalid_response")
        address = value.get("ha_address")
        if not isinstance(address, str):
            raise StationError("invalid_response")
        try:
            ip = IPv4Address(address)
        except ValueError:
            raise StationError("invalid_response") from None
        if ip.is_multicast or ip.is_unspecified or ip.is_reserved:
            raise StationError("invalid_response")
        return cls(*identity, value["role"], address)

    def scope(self) -> dict[str, str | int]:
        return {"epoch": self.epoch, "generation": self.generation}

    def matches(self, event: dict[str, Any]) -> bool:
        return event.get("owner_id") == self.owner_id and all(
            event.get(key) == value for key, value in self.scope().items()
        )


class AgentClient:
    """One authenticated station, sharing its connection pool across requests."""

    def __init__(
        self,
        session: aiohttp.ClientSession | AgentPool,
        host: str,
        token: str,
        *,
        tls: ssl.SSLContext,
        port: int = DEFAULT_PORT,
        maintenance: str | None = None,
    ) -> None:
        self.transport = session
        self.tls = tls
        self.base = f"https://{host}:{port}/api/v1"
        self.token = token
        self.maintenance = maintenance

    @property
    def session(self) -> aiohttp.ClientSession:
        if isinstance(self.transport, AgentPool):
            return self.transport.session
        return self.transport

    def _headers(self, maintenance: bool) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.token}"}
        if maintenance:
            if not self.maintenance:
                raise StationError("maintenance_unavailable")
            headers["X-Maintenance-Token"] = self.maintenance
        return headers

    async def _call(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        *,
        maintenance: bool = False,
        seconds: float = 15,
    ) -> tuple[int, Payload]:
        """Status and decoded JSON object of one request."""
        try:
            async with (
                asyncio.timeout(seconds),
                self.session.request(
                    method,
                    self.base + path,
                    ssl=self.tls,
                    allow_redirects=False,
                    json=body,
                    headers=self._headers(maintenance),
                ) as reply,
            ):
                text = await reply.text()
                status = reply.status
        except TRANSPORT:
            raise StationError("cannot_connect") from None
        if status == 401:
            raise StationError("invalid_auth")
        try:
            payload = json.loads(text)
        except ValueError:
            raise StationError("invalid_response") from None
        if not isinstance(payload, dict):
            raise StationError("invalid_response")
        return status, payload

    async def _expect(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None = None,
        *,
        maintenance: bool = False,
        seconds: float = 15,
    ) -> Payload:
        status, payload = await self._call(
            method, path, body, maintenance=maintenance, seconds=seconds
        )
        if status != 200:
            raise StationError(str(payload.get("error") or "invalid_response"))
        return payload

    async def health(self) -> Payload:
        return await self._expect("GET", "/health", seconds=6)

    async def state(self) -> Payload:
        return await self._expect("GET", "/state", seconds=6)

    async def capabilities(self) -> Payload:
        return await self._expect("GET", "/capabilities", seconds=6)

    async def status(
        self,
        *,
        mailbox: bool = False,
        display: bool = False,
        video: bool = False,
        flash_health: bool = False,
    ) -> str:
        """The probe's status text, verified by the caller's parser."""
        body = {"mailbox": mailbox, "display": display, "video": video}
        if flash_health:
            body["flash_health"] = True
        try:
            async with (
                asyncio.timeout(15),
                self.session.post(
                    self.base + "/status",
                    ssl=self.tls,
                    allow_redirects=False,
                    json=body,
                    headers=self._headers(False),
                ) as reply,
            ):
                text = await reply.text()
                status = reply.status
        except TRANSPORT:
            raise StationError("cannot_connect") from None
        if status == 200:
            return text
        if status == 401:
            raise StationError("invalid_auth")
        try:
            code = json.loads(text).get("exit")
        except (ValueError, AttributeError):
            code = None
        raise StationError(
            PROBE_ERRORS.get(code, "invalid_response")
            if type(code) is int
            else "invalid_response"
        )

    async def exchange(self, frame: str) -> tuple[bool | None, str]:
        """(confirmed, reply frame) as the station answered; (None, "") without answer."""
        status, payload = await self._call("POST", "/bus/frames", {"frame": frame})
        if status == 504:
            return None, ""
        reply = payload.get("reply")
        if (
            status != 200
            or type(payload.get("confirmed")) is not bool
            or not isinstance(reply, str)
        ):
            raise StationError(str(payload.get("error") or "invalid_response"))
        return payload["confirmed"], reply

    async def frame(self, frame: str) -> bool | None:
        """True or False as the station answered; None when no answer came."""
        return (await self.exchange(frame))[0]

    async def open_local_session(
        self,
        module_id: str | None,
        *,
        entrance: str | None = None,
        call_id: str | None = None,
        home_call: bool = False,
        tvcc: bool = False,
    ) -> LocalSessionOwner:
        """Reserve a call service owner; a ring's owner answers, others offer."""
        if (
            (not home_call and not unit_address_valid(entrance))
            or (tvcc and (home_call or call_id is not None))
            or (home_call and (call_id is not None or not module_id))
            or (
                module_id is not None
                and (
                    not isinstance(module_id, str)
                    or not 1 <= len(module_id) <= 128
                    or any(ord(char) < 33 or ord(char) > 126 for char in module_id)
                )
            )
        ):
            raise ValueError("invalid local media target")
        fields: Payload = {
            "backend": ORIGINAL_AM,
            "entrance": "0" if home_call else entrance,
        }
        if module_id is not None:
            fields["module_id"] = module_id
        if tvcc:
            fields["tvcc"] = True
        if call_id is None:
            path = "/local-sessions"
            fields["mode"] = "home" if home_call else "view"
        elif isinstance(call_id, str) and re.fullmatch(
            r"[a-f0-9]{32}-[1-9][0-9]{0,19}", call_id
        ):
            path = f"/calls/{call_id}/local-session"
        else:
            raise ValueError("invalid local call identity")
        role = "answerer" if call_id is not None else "offerer"
        value = await self._expect("POST", path, fields)
        try:
            owner = LocalSessionOwner.parse(value)
            if owner.role != role:
                raise StationError("invalid_response")
        except StationError:
            # A malformed negotiation reply does not undo the reservation. The
            # validated identity still permits releasing this owner, never a
            # successor. A malformed identity itself must not be used to close.
            owner = LocalSessionOwner(*LocalSessionOwner._identity(value), role)
            await self._release_failed_open(owner)
            raise
        return owner

    async def _release_failed_open(self, owner: LocalSessionOwner) -> None:
        async def release() -> None:
            with suppress(StationError):
                await self.close_local_session(owner)

        closing = asyncio.create_task(release())
        cancelled = False
        while True:
            try:
                await asyncio.shield(closing)
                break
            except asyncio.CancelledError:
                if closing.cancelled():
                    raise
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def _local_command(
        self,
        owner: LocalSessionOwner,
        command: str,
        fields: Mapping[str, object] | None = None,
    ) -> Payload:
        if not isinstance(owner, LocalSessionOwner):
            raise TypeError("native session owner required")
        result = await self._expect(
            "POST",
            f"/local-sessions/{owner.owner_id}/{command}",
            {**owner.scope(), **(fields or {})},
            seconds=4,
        )
        if result.get("ok") is not True:
            raise StationError("invalid_response")
        return result

    async def picture_luma(self, owner: LocalSessionOwner) -> int | None:
        result = await self._local_command(owner, "luma")
        value = result.get("luma", -1)
        if value is not None and (type(value) is not int or not 0 <= value <= 1000000):
            raise StationError("invalid_response")
        return value

    async def camera_picture(
        self, owner: LocalSessionOwner, **fields: str | int
    ) -> dict[str, int]:
        result = await self._local_command(owner, "picture", fields)
        values = {}
        for key, allowed in PICTURE_RANGES.items():
            if key not in result:
                continue
            value = result[key]
            if type(value) is not int or value not in allowed:
                raise StationError("invalid_response")
            values[key] = value
        if not values:
            raise StationError("invalid_response")
        if "control" in fields and (
            not isinstance(fields["control"], str)
            or values.get(fields["control"]) != fields["value"]
        ):
            raise StationError("picture_not_applied")
        if fields.get("reset") and any(
            value != (50 if PICTURE_RANGES[key].step == 10 else 0)
            for key, value in values.items()
        ):
            raise StationError("picture_not_applied")
        return values

    async def local_offer(self, owner: LocalSessionOwner, sdp: str) -> None:
        await self._local_sdp(owner, "offer", "offerer", sdp)

    async def local_answer(self, owner: LocalSessionOwner, sdp: str) -> None:
        await self._local_sdp(owner, "answer", "answerer", sdp)

    async def _local_sdp(
        self, owner: LocalSessionOwner, command: str, role: str, sdp: str
    ) -> None:
        if (
            not isinstance(owner, LocalSessionOwner)
            or owner.role != role
            or not isinstance(sdp, str)
            or not 1 <= len(sdp.encode()) <= LOCAL_SDP_MAX
            or "\0" in sdp
        ):
            raise ValueError("invalid local SDP")
        await self._local_command(owner, command, {"sdp": sdp})

    async def local_ice(
        self, owner: LocalSessionOwner, candidate: str, mline: int = 0
    ) -> None:
        if not ice_valid(candidate, mline):
            raise ValueError("invalid local ICE candidate")
        await self._local_command(
            owner, "ice", {"candidate": candidate, "mline": mline}
        )

    async def accept_local_session(self, owner: LocalSessionOwner) -> None:
        """Request acceptance; only a matching native event confirms its outcome."""
        await self._local_command(owner, "accept")

    async def close_local_session(self, owner: LocalSessionOwner) -> None:
        """Release this exact owner, never an unscoped bus or microphone resource."""
        await self._local_command(owner, "close")

    async def idle(self) -> bool:
        status, _ = await self._call("GET", "/video/idle", seconds=8)
        return status == 200

    async def entrance_recipient(self) -> str:
        """Return the station-side app/HA recipient selection."""
        value = (
            await self._expect(
                "GET", "/maintenance/entrance-recipient", maintenance=True
            )
        ).get("recipient")
        if not isinstance(value, str) or value not in ("app", "ha"):
            raise StationError("invalid_response")
        return value

    async def reboot(self) -> None:
        """Restart the station; everything in its RAM goes with it."""
        await self._expect(
            "POST",
            "/maintenance/reboot",
            {"confirm": "reboot"},
            maintenance=True,
            seconds=8,
        )

    async def wifi(self) -> Payload:
        """The Wi-Fi power save setting saved on the station."""
        return self._wifi(
            await self._expect("GET", "/maintenance/wifi", maintenance=True)
        )

    async def set_wifi_power_save(self, enabled: bool) -> Payload:
        """Save and apply the Wi-Fi power save setting; True is the default."""
        return self._wifi(
            await self._expect(
                "POST",
                "/maintenance/wifi",
                {"power_save": bool(enabled)},
                maintenance=True,
                seconds=8,
            )
        )

    @staticmethod
    def _wifi(value: Payload) -> Payload:
        if not isinstance(value.get("power_save_setting"), bool):
            raise StationError("invalid_response")
        return value

    async def internet_check(self) -> bool:
        """Whether the station's reachability request is answered locally."""
        value = (
            await self._expect("GET", "/maintenance/internet-check", maintenance=True)
        ).get("enabled")
        if not isinstance(value, bool):
            raise StationError("invalid_response")
        return value

    async def set_internet_check(self, enabled: bool) -> None:
        """Answer the station's reachability request locally, or stop doing so."""
        await self._expect(
            "POST",
            "/maintenance/internet-check",
            {"enabled": bool(enabled)},
            maintenance=True,
            seconds=8,
        )

    async def set_entrance_recipient(self, recipient: str) -> None:
        """Select the recipient for the next entrance call."""
        if recipient not in ("app", "ha"):
            raise ValueError("invalid entrance recipient")
        await self._expect(
            "POST",
            "/maintenance/entrance-recipient",
            {"recipient": recipient},
            maintenance=True,
            seconds=8,
        )

    async def set_stream_settings(self, settings: Mapping[str, object]) -> None:
        """Ask for this picture size, frame rate and bitrate from the next start."""
        stored = await self._expect("POST", "/stream-settings", settings, seconds=8)
        if stored != settings:
            raise StationError("invalid_response")

    async def dnd(self) -> Payload:
        """Do not disturb as the station's panel holds it."""
        return await self._expect("GET", "/dnd", seconds=12)

    async def set_dnd(self, mode: int, duration: int) -> Payload:
        """Announce a do-not-disturb change to the panel; the agent reads it back."""
        return await self._expect(
            "POST", "/dnd", {"mode": mode, "duration": duration}, seconds=12
        )

    async def modules(self) -> list[object]:
        """The station's modules as its answering machine lists them."""
        modules = (await self._expect("GET", "/modules", seconds=12)).get("modules")
        if not isinstance(modules, list):
            raise StationError("invalid_response")
        return modules

    async def answering(self) -> Payload:
        """The answering machine's state as the agent reads it."""
        return await self._expect("GET", "/answering", seconds=12)

    async def set_answering(self, enabled: bool) -> Payload:
        """Switch the answering machine; it confirms the request."""
        return await self._expect(
            "POST", "/answering", {"enabled": enabled}, seconds=12
        )

    async def panel(self, level: int) -> bool:
        status, _ = await self._call("POST", "/panel", {"level": level}, seconds=8)
        return status == 200

    async def output(self, path: str) -> str | None:
        """Text a bundled script printed, or None when it refused."""
        status, payload = await self._call("GET", path, seconds=20)
        text = payload.get("output")
        return text if status == 200 and isinstance(text, str) else None

    @asynccontextmanager
    async def stream(
        self, method: str, path: str, body: Mapping[str, object] | None = None
    ) -> AsyncIterator[aiohttp.StreamReader]:
        """Bytes of a recording or picture; raises unless the station started one."""
        try:
            async with self.session.request(
                method,
                self.base + path,
                ssl=self.tls,
                allow_redirects=False,
                json=body,
                headers=self._headers(False),
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=8, sock_read=30),
            ) as reply:
                if reply.status != 200:
                    raise StationError(
                        "invalid_auth" if reply.status == 401 else "video_unavailable"
                    )
                yield reply.content
        except TRANSPORT:
            raise StationError("video_unavailable") from None

    async def events(
        self, last: int | None = None
    ) -> AsyncGenerator[tuple[int | None, str, Payload]]:
        """Yields (number or None, kind, data) until the connection ends."""
        headers = self._headers(False)
        if last is not None:
            headers["Last-Event-ID"] = str(last)
        try:
            async with self.session.get(
                self.base + "/events",
                ssl=self.tls,
                allow_redirects=False,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=8, sock_read=40),
            ) as reply:
                if reply.status != 200:
                    raise StationError(
                        "invalid_auth" if reply.status == 401 else "cannot_connect"
                    )
                fields = {}
                async for raw in reply.content:
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith(":"):
                        continue
                    if line:
                        key, _, value = line.partition(": ")
                        fields[key] = value
                        continue
                    if "event" in fields and "data" in fields:
                        try:
                            data = json.loads(fields["data"])
                            number = int(fields["id"]) if "id" in fields else None
                        except ValueError:
                            raise StationError("invalid_response") from None
                        if isinstance(data, dict):
                            yield number, fields["event"], data
                    fields = {}
        except TRANSPORT:
            raise StationError("cannot_connect") from None
