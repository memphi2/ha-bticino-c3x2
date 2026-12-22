"""Sound of an entrance call for one browser: it hears the entrance and may talk."""

import asyncio
import secrets

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.decorators import (
    async_response,
    websocket_command,
)
from homeassistant.helpers import entity_registry as er

from .api import DOMAIN, StationError, runtime
from .door_session import live_camera_unique_id
from .viewer import CONNECT_SECONDS, relay_servers

MAX_LEGS = 4
TALK_REGISTERED = f"{DOMAIN}_talk_commands"


def open_offer(sdp):
    """The browser's offer, left open for the addresses it does not name.

    Without microphone permission a browser names only ``.local`` addresses,
    which Home Assistant may be unable to resolve. Declared complete, such an
    offer fails at once ("no candidate pairs") and ends the call it
    belongs to. Left open,
    Home Assistant offers its own addresses and the browser connects to them.
    """
    kept = []
    for line in sdp.splitlines():
        if line == "a=end-of-candidates":
            continue
        if line.startswith("a=candidate:"):
            fields = line.split()
            if len(fields) > 4 and fields[4].lower().endswith(".local"):
                continue
        kept.append(line)
    return "\r\n".join(kept) + "\r\n"


class Leg:
    """One browser's audio connection to Home Assistant during a call."""

    def __init__(self, rtc, receiver, ice_servers=()):
        self.rtc = rtc
        self.receiver = receiver
        self.pc = rtc.new_peer(ice_servers)
        self.tap = receiver.tap()
        self.feed = None
        self.speaking = False
        self.connection = None
        self.on_close = None
        self.home_task = None
        self.watch = None

    async def answer(self, sdp):
        pc = self.pc

        @pc.on("track")
        def _(track):
            if track.kind == "audio" and self.feed is None:
                self.feed = asyncio.ensure_future(
                    self._talk(
                        self.rtc.audio_input(
                            pc, track, adaptive=self.receiver.adaptive_mic
                        )
                    )
                )

        await pc.setRemoteDescription(
            self.rtc.RTCSessionDescription(open_offer(sdp), "offer")
        )
        if not any(t.kind == "audio" for t in pc.getTransceivers()):
            raise ValueError("Offer carries no audio")
        self.tap.live(pc.addTrack(self.tap))
        await pc.setLocalDescription(await pc.createAnswer())
        return pc.localDescription.sdp

    async def _talk(self, track):
        """Pass the browser's microphone on to the station."""
        try:
            while True:
                frame = await track.recv()
                if self.speaking:
                    self.receiver.bridge.push(frame)
        except self.rtc.MediaStreamError:
            pass

    async def close(self):
        if self.watch is not None:
            self.watch.cancel()
        if self.feed is not None:
            self.feed.cancel()
            await asyncio.gather(self.feed, return_exceptions=True)
        self.tap.stop()
        await self.pc.close()


class Legs:
    """The audio connections of the running call."""

    def __init__(self):
        self.items = {}
        # Told when the last connection of the call closed.
        self.on_empty = None

    async def open(self, rtc, receiver, sdp, ice_servers=()):
        if len(self.items) >= MAX_LEGS:
            raise ValueError("Too many listeners")
        leg = Leg(rtc, receiver, ice_servers)
        ident = secrets.token_urlsafe(16)
        self.items[ident] = leg

        @leg.pc.on("connectionstatechange")
        async def state_changed():
            if leg.pc.connectionState in ("failed", "closed"):
                if leg.home_task and self.items.get(ident) is leg:
                    leg.home_task.cancel()
                await self.close(ident)

        async def give_up():
            # An open offer never reports failure by itself.
            await asyncio.sleep(CONNECT_SECONDS)
            if leg.pc.connectionState != "connected" and self.items.get(ident) is leg:
                leg.watch = None
                if leg.home_task:
                    leg.home_task.cancel()
                await self.close(ident)

        try:
            answer = await leg.answer(sdp)
            if self.items.get(ident) is not leg:
                raise ValueError("Call ended during negotiation")
        except BaseException:
            await self.close(ident)
            raise
        leg.watch = asyncio.create_task(give_up())
        return ident, answer

    def microphone(self, ident, enabled):
        leg = self.items.get(ident)
        if leg is None:
            raise ValueError("Call ended")
        if enabled and any(
            item.speaking for item in self.items.values() if item is not leg
        ):
            raise ValueError("Microphone in use")
        if enabled and not leg.speaking:
            leg.receiver.speak()
        if not enabled and leg.speaking:
            leg.receiver.bridge.clear()
        leg.speaking = enabled

    async def close(self, ident=None):
        """Close one connection, or all of them when the call ends."""
        for key in [ident] if ident is not None else list(self.items):
            if leg := self.items.pop(key, None):
                if leg.on_close is not None:
                    leg.on_close()
                if leg.speaking:
                    leg.speaking = False
                    leg.receiver.bridge.clear()
                await leg.close()
                if not self.items and ident is not None and self.on_empty:
                    self.on_empty()


def _stream(hass, entry_id):
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        return None
    return runtime(entry, "door_stream")


def _controlled(hass, connection, msg):
    """The station's stream when this user may control its camera; else the
    error is sent and None returned."""
    stream = _stream(hass, msg["entry_id"])
    if stream is None:
        connection.send_error(msg["id"], "not_found", "No such station")
        return None
    if not _can_control(hass, connection, stream.entry):
        connection.send_error(
            msg["id"], "unauthorized", "Camera control permission required"
        )
        return None
    return stream


def _can_control(hass, connection, entry):
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "camera", DOMAIN, live_camera_unique_id(entry)
    )
    entity = registry.async_get(entity_id) if entity_id else None
    return (
        entity is not None
        and entity.config_entry_id == entry.entry_id
        and not entity.disabled_by
        and connection.user.permissions.check_entity(entity_id, POLICY_CONTROL)
    )


@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/talk/end",
        vol.Required("entry_id"): str,
        vol.Required("offer_id"): vol.All(str, vol.Length(min=1, max=64)),
    }
)
@async_response
async def end_call(hass, connection, msg):
    if (stream := _controlled(hass, connection, msg)) is None:
        return
    try:
        await stream.end_call(msg["offer_id"])
    except StationError:
        connection.send_error(msg["id"], "not_available", "Could not end the call")
        return
    connection.send_result(msg["id"], {})


@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/talk/open",
        vol.Required("entry_id"): str,
        vol.Optional("offer_id"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Optional("home_call", default=False): bool,
        vol.Required("sdp"): vol.All(str, vol.Length(min=10, max=20000)),
    }
)
@async_response
async def open_talk(hass, connection, msg):
    if (stream := _controlled(hass, connection, msg)) is None:
        return
    key = (DOMAIN, msg["id"])
    connection.subscriptions[key] = asyncio.current_task().cancel
    home_task = None
    # Read before the first await: the request belongs to this message.
    servers = relay_servers(hass)
    try:
        if msg.get("home_call"):
            ident, sdp, home_task = await stream.home_call(
                msg["sdp"], servers, caller=connection
            )
        else:
            ident, sdp = await stream.talk(msg["sdp"], msg.get("offer_id"), servers)
    except Exception:  # noqa: BLE001 - SDP errors may carry addresses
        connection.send_error(msg["id"], "not_available", "No call sound available")
        return
    finally:
        connection.subscriptions.pop(key, None)
    leg = stream.legs.items[ident]
    leg.connection = connection
    leg.on_close = lambda: connection.subscriptions.pop(key, None)
    leg.home_task = home_task
    connection.subscriptions[key] = lambda: hass.async_create_task(
        stream.end_home_call(home_task) if home_task else stream.legs.close(ident),
        eager_start=False,
    )
    connection.send_result(msg["id"], {"id": ident, "sdp": sdp})


@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/talk/close",
        vol.Required("entry_id"): str,
        # Not "id": that is the number of the websocket message itself.
        vol.Required("leg"): vol.All(str, vol.Length(min=1, max=64)),
    }
)
@async_response
async def close_talk(hass, connection, msg):
    stream = _stream(hass, msg["entry_id"])
    leg = stream.legs.items.get(msg["leg"]) if stream else None
    if leg is not None and leg.connection is connection:
        if leg.home_task:
            await stream.end_home_call(leg.home_task)
        else:
            await stream.legs.close(msg["leg"])
    connection.send_result(msg["id"], {})


@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/talk/home_end",
        vol.Required("entry_id"): str,
    }
)
@async_response
async def home_end(hass, connection, msg):
    """Hang up the home call this connection placed, also while it rings."""
    if (stream := _controlled(hass, connection, msg)) is None:
        return
    await stream.hang_up_home_call(connection)
    connection.send_result(msg["id"], {})


@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/talk/microphone",
        vol.Required("entry_id"): str,
        vol.Required("leg"): vol.All(str, vol.Length(min=1, max=64)),
        vol.Required("enabled"): bool,
    }
)
@async_response
async def microphone(hass, connection, msg):
    stream = _stream(hass, msg["entry_id"])
    leg = stream.legs.items.get(msg["leg"]) if stream else None
    if leg is None or leg.connection is not connection:
        connection.send_error(msg["id"], "not_found", "No such audio connection")
        return
    try:
        stream.legs.microphone(msg["leg"], msg["enabled"])
    except ValueError:
        connection.send_error(msg["id"], "not_available", "Microphone unavailable")
        return
    connection.send_result(msg["id"], {})


def register(hass):
    """Register the call commands once per Home Assistant, like the views."""
    if hass.data.get(TALK_REGISTERED):
        return
    hass.data[TALK_REGISTERED] = True
    websocket_api.async_register_command(hass, end_call)
    websocket_api.async_register_command(hass, microphone)
    websocket_api.async_register_command(hass, open_talk)
    websocket_api.async_register_command(hass, close_talk)
    websocket_api.async_register_command(hass, home_end)
