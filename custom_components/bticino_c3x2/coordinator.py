"""The station's status poll and the runtime one config entry holds."""

import asyncio
import logging
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from time import monotonic
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import agent_transport, device_installer, memory_diagnostics
from .agent_client import ORIGINAL_AM_HOME_CALL, AgentClient
from .answering import read_answering
from .api import DOMAIN, StationError, Status, agent, read_modules, read_status
from .call_registry import CallRegistry
from .dnd import read_dnd
from .door_session import STREAM_SETTINGS, stream_settings
from .flash import condition
from .floor_bus import BusFeed
from .manual import apply_functions
from .repair_issues import (
    async_clear_connection_issues,
    async_report_connection_error,
    async_sync_agent_version_issue,
    async_sync_flash_issue,
    connection_problem,
)

if TYPE_CHECKING:
    from .assist import Voice
    from .door_stream import DoorStream
    from .event_report import EventLog
    from .message_transcript import MessageTranscripts
    from .panel_session import PanelSession
    from .snapshots import Snapshots
    from .targets import Target

_LOGGER = logging.getLogger(__package__)

PLATFORMS = [
    "sensor",
    "media_player",
    "event",
    "button",
    "number",
    "select",
    "switch",
    "binary_sensor",
]


type StationConfigEntry = ConfigEntry[StationCoordinator]


class StationCoordinator(DataUpdateCoordinator[Status]):
    """Reads the station's status; between full reads only its call events."""

    config_entry: StationConfigEntry

    def __init__(self, hass: HomeAssistant, entry: StationConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=60),
        )
        self.event_log: EventLog | None = None
        self.smart_home: PanelSession | None = None
        # The voice assistant on the station, while its entity exists.
        self.assist: Voice | None = None
        self._last_success: float | None = None
        # Why the last status read failed, None after one that succeeded.
        self.failure: str | None = None
        self._next_mailbox_check = 0.0
        self._next_flash_check = 0.0
        # Sent once per setup; a new RAM installation gets them from ensure().
        self._stream_settings_sent = False
        self.recovery = device_installer.Recovery(
            hass, entry, self._reinstalled, self._recovery_failed
        )
        self.units = CallRegistry(hass, entry)
        # The registry's one frame source, independent of the event entities.
        self.feed = BusFeed(hass, entry, self, self.units)
        self.shipped_version: str | None = None
        self.agent_release: str | None = None
        self.ringer_lock = asyncio.Lock()
        self.settings_revision = 0
        # Do not disturb and the answering machine, read with the mailbox.
        self.dnd = None
        self.answering = None
        # The station's modules (parse_modules), read again after it reports
        # a change (vde.onModules) or the bus feed was lost.
        self.modules: tuple[Target, ...] | None = None
        self.reserved: frozenset[str] = frozenset()
        self.modules_stale = True
        self.platforms = list(PLATFORMS)
        self.door_stream: DoorStream | None = None
        self.snapshots: Snapshots | None = None
        # What was said in the answering machine's video messages.
        self.transcripts: MessageTranscripts | None = None
        # This entry's intercom request: reserved while it is sent, then
        # confirmed with its expiry, and being ended.
        self.intercom_pending = None
        self.intercom_call = None
        self.intercom_timeout = None
        self.intercom_ending = False
        # The translated model names of the station's modules.
        self.equipment_labels: dict[str, str] = {}
        # A reply and a ring recording each own the call while they run.
        self.call_lock = asyncio.Lock()
        # One command is on its way to the station's bus at a time.
        self.command_lock = asyncio.Lock()

    @callback
    def modules_changed(self) -> None:
        """The station changed its modules, or a change may have been missed."""
        self.modules_stale = True
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def messages_changed(self) -> None:
        """A message was stored or read: count and list them now."""
        self._next_mailbox_check = 0
        self.hass.async_create_task(self.async_request_refresh())

    async def async_full_refresh(self) -> None:
        """Refresh all settings after an uncertain write."""
        self._next_mailbox_check = 0
        await self.async_refresh()

    async def _async_update_data(self) -> Status:
        hass, entry = self.hass, self.config_entry
        now = monotonic()
        check_flash = self._last_success is None or now >= self._next_flash_check
        check_mailbox = self._last_success is None or now >= self._next_mailbox_check
        self._last_success = None
        modules, reserved = self.modules, self.reserved
        if self.modules_stale:
            self.modules_stale = False
            try:
                modules, reserved = await read_modules(hass, entry.data)
            except StationError as err:
                self.modules_stale = True
                # Without the answering machine the modules held stay; the
                # status read below reports a lost agent.
                _LOGGER.debug("Module list not read: %s", err)
        try:
            status: Status = await read_status(
                hass,
                entry.data,
                include_mailbox=check_mailbox,
                # The message archive is listed whenever the station has one.
                include_video=True,
                include_flash_health=check_flash,
                modules=modules,
            )
        except StationError as err:
            self.modules_stale = True
            self.failure = str(err)
            if str(err) == "invalid_auth":
                raise ConfigEntryAuthFailed(**connection_problem(str(err))) from None
            if str(err) == "cannot_connect":
                # A restarted station has lost its RAM installation: it is put
                # back in the background, with pauses between failed attempts.
                if pool := agent_transport.current(hass, entry.data):
                    await pool.reset()
                self.recovery.request()
            raise UpdateFailed(**connection_problem(str(err))) from None
        if status.identity != entry.unique_id:
            self.modules_stale = True
            self.failure = "wrong_station"
            async_report_connection_error(hass, entry, "wrong_station")
            raise UpdateFailed(**connection_problem("wrong_station"))
        if flash := status.raw.get("flash_writes"):
            if check_flash:
                state = condition(flash["health"])
                async_sync_flash_issue(hass, entry, state)
                self._next_flash_check = now + (86400 if state else 3600)
            elif self.data is not None:
                previous = self.data.raw.get("flash_writes")
                if previous:
                    flash["health"] = previous["health"]
                else:
                    self._next_flash_check = 0
        self.modules, self.reserved = modules, reserved
        if status.inventory and reserved:
            status = replace(status, reserved=status.reserved | reserved)
        status = apply_functions(status, entry.options)
        self.failure = None
        async_clear_connection_issues(hass, entry)
        self.recovery.reachable()
        async_sync_agent_version_issue(
            hass, entry, status.agent_version, self.shipped_version
        )
        # The inventory's outdoor units; units a ring named stay.
        self.units.set_status(status)
        # Home Call support is asked on the mailbox cycle, which includes the
        # first update, so the card's Home Call button is there right after setup.
        if check_mailbox and self.door_stream is not None:
            try:
                features = (await agent(hass, entry.data).capabilities()).get(
                    "features", ()
                )
            except StationError:
                features = ()
            if (
                not self._stream_settings_sent
                and isinstance(features, list)
                and STREAM_SETTINGS in features
            ):
                with suppress(StationError):
                    await agent(hass, entry.data).set_stream_settings(
                        stream_settings(entry.options)
                    )
                    self._stream_settings_sent = True
            self.door_stream.native_home_available = (
                isinstance(features, (list, tuple))
                and ORIGINAL_AM_HOME_CALL in features
            )
        if check_mailbox:
            # Not with the first read: the entry's setup does not wait for
            # the panel, it reads them in the background right after.
            if self.data is not None:
                await self._read_settings()
            # Below the 60 s interval, so that every scheduled poll reads them.
            self._next_mailbox_check = monotonic() + 55
        elif (counts := self.data.raw.get("voicemail")) is not None:
            # Reads between two mailbox checks keep the most recent sample.
            raw = dict(status.raw, voicemail=counts)
            raw["capabilities"] = [*status.raw["capabilities"], "voicemail_counts"]
            status = replace(status, raw=raw)
        self._last_success = monotonic()
        memory_diagnostics.schedule(hass)
        return status

    async def _read_settings(self) -> bool:
        # A poll started before a write must not overwrite its confirmation.
        revision = self.settings_revision
        if self.ringer_lock.locked():
            return False
        config = self.config_entry.data
        dnd = await read_dnd(self.hass, config)
        if self.ringer_lock.locked() or revision != self.settings_revision:
            return False
        answering = await read_answering(self.hass, config)
        if self.ringer_lock.locked() or revision != self.settings_revision:
            return False
        changed = (dnd, answering) != (self.dnd, self.answering)
        self.dnd, self.answering = dnd, answering
        return changed

    async def async_read_settings(self) -> None:
        """Read do not disturb and the answering machine outside a poll."""
        if await self._read_settings():
            self.async_update_listeners()

    async def _reinstalled(self, client: AgentClient) -> None:
        # Without an answer the release of the next good poll is shown.
        self.agent_release = None
        with suppress(StationError):
            release = (await client.health()).get("version")
            self.agent_release = release if isinstance(release, str) else None
        await self.async_request_refresh()

    @callback
    def _recovery_failed(self, reason: str) -> None:
        # A login the station refuses asks for new credentials; a changed
        # host key or another station at the address gets a Repair.
        if reason == "invalid_auth":
            self.config_entry.async_start_reauth(self.hass)
        elif reason == "ram_protection_failed":
            # Without the protection the agent is not started. While the
            # entities are unavailable, setting the entry up again shows why
            # below the integration and goes on trying there.
            if not self.last_update_success:
                device_installer.note_failure(self.config_entry, reason)
                self.hass.config_entries.async_schedule_reload(
                    self.config_entry.entry_id
                )
        else:
            async_report_connection_error(self.hass, self.config_entry, reason)
