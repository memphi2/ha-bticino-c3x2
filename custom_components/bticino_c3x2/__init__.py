"""Local BTicino C3X2 integration."""

from contextlib import AsyncExitStack
from datetime import datetime, timedelta

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from . import (
    agent_transport,
    api,
    assist,
    blueprint_installer,
    device_installer,
    message_transcript,
    services,
)
from .api import DOMAIN, StationError
from .call_registry import entry_call_registry
from .coordinator import StationConfigEntry, StationCoordinator
from .devices import unit_identifier
from .door_session import live_view_enabled
from .equipment import (
    async_load_labels,
    is_equipment,
    present_equipment,
    prune_equipment,
)
from .event import subscribe_events
from .frontend import async_remove_frontend, async_setup_frontend
from .media import async_setup_media_view, discard_media
from .repair_issues import (
    async_clear_entry_repair_issues,
    async_report_connection_error,
    async_sync_entry_repair_issues,
    async_sync_media_issue,
    async_track_card_offer,
    connection_problem,
)
from .unit_entity import unit_device_identifier

# Set up from the UI only; nothing is read from configuration.yaml.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    websocket_api.async_register_command(hass, subscribe_events)
    services.async_setup_services(hass)
    # The station's video messages, as the media browser offers them.
    async_setup_media_view(hass)
    hass.async_create_task(blueprint_installer.async_install(hass), "C3X2 blueprints")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: StationConfigEntry) -> None:
    # The card is served before the station is asked anything: dashboards
    # load it also while the station is off or its agent is installed.
    await async_setup_frontend(hass)
    live_enabled = live_view_enabled(entry.options)
    coordinator = StationCoordinator(hass, entry)
    if live_enabled:
        from .door_stream import DoorStream, register_view
        from .snapshots import Snapshots, register_views
        from .talk import register as register_talk

        register_view(hass)
        register_talk(hass)
        register_views(hass)
        coordinator.door_stream = DoorStream(hass, entry)
        coordinator.door_stream.diagnostic_feed = coordinator.feed
        coordinator.door_stream.on_media_issue = async_sync_media_issue
        coordinator.snapshots = Snapshots(hass, entry, coordinator.door_stream)
        coordinator.platforms.append("camera")
    try:
        # Check the RAM mount before exposing any station controls.
        running = await device_installer.running_agent(hass, entry)
        coordinator.shipped_version = await hass.async_add_executor_job(
            api.shipped_version
        )
    except StationError as err:
        async_report_connection_error(hass, entry, str(err))
        if str(err) == "agent_tls_key_missing":
            raise ConfigEntryError(**connection_problem(str(err))) from None
        raise ConfigEntryNotReady(**connection_problem(str(err))) from None
    if running is None:
        if device_installer.login_refused(entry):
            # The station refused this login before: no new attempt until
            # the user has entered other credentials.
            raise ConfigEntryAuthFailed(**connection_problem("invalid_auth"))
        # The agent and its overlays go into the station's RAM in the
        # background, whenever the station has lost them or for an update.
        device_installer.install_later(
            hass, entry, lambda reason: _install_failed(hass, entry, reason)
        )
        raise ConfigEntryNotReady(
            **connection_problem(
                device_installer.last_failure(entry) or "agent_installing"
            )
        )
    agent_transport.attach(hass, entry)
    coordinator.agent_release = running[1]
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        # An agent of the same release but another build answers in a way
        # this one does not accept: the installation, checked over SSH,
        # puts the shipped one in place in the background. A station that is
        # slow or out of reach waits for the next try instead.
        if not running[2] and coordinator.failure in device_installer.UNREADABLE:
            device_installer.install_later(
                hass, entry, lambda reason: _install_failed(hass, entry, reason)
            )
        raise
    entry.runtime_data = coordinator
    try:
        await _start_runtime(hass, entry, coordinator)
    except BaseException:
        # Failed setup never reaches async_unload_entry. In particular a ring
        # can have armed timers while the platforms were still loading.
        await _close_runtime(coordinator)
        raise


async def _start_runtime(
    hass: HomeAssistant, entry: StationConfigEntry, coordinator: StationCoordinator
) -> None:
    entry.async_on_unload(lambda: discard_media(hass, coordinator))
    entry.async_on_unload(coordinator.async_add_listener(coordinator.feed.sync))
    inventory = None

    @callback
    def sync_inventory() -> None:
        nonlocal inventory
        inventory = prune_equipment(hass, entry, inventory)

    entry.async_on_unload(coordinator.async_add_listener(sync_inventory))
    coordinator.feed.sync()
    if coordinator.door_stream is not None:
        # The live camera first writes its state while the entry is still
        # setting up, when no Home Call is available yet. Write it again once
        # the entry is loaded instead of with the next status poll.
        entry.async_on_unload(
            entry.async_on_state_change(coordinator.door_stream.notify)
        )
    async_sync_entry_repair_issues(hass, entry)
    if coordinator.snapshots is not None:
        await coordinator.snapshots.start()
    else:
        _expire_saved_images(hass, entry)
    # The model names of the station's modules, for every platform's devices.
    await async_load_labels(hass, entry)
    coordinator.transcripts = message_transcript.MessageTranscripts(
        hass, entry, coordinator.async_update_listeners
    )
    await coordinator.transcripts.start()
    if assist.enabled(entry):
        # First: its selectors need the assistant's component to be loaded.
        await hass.config_entries.async_forward_entry_setups(
            entry, ["assist_satellite"]
        )
    await hass.config_entries.async_forward_entry_setups(entry, coordinator.platforms)
    if assist.enabled(entry):
        coordinator.platforms.append("assist_satellite")
    if coordinator.smart_home is not None:
        await hass.config_entries.async_forward_entry_setups(entry, ["notify"])
        coordinator.platforms.append("notify")
    # The platforms registered the outdoor units' devices the hint offers.
    async_track_card_offer(hass, entry)
    # The RAM installation, its patches and the station's runtime settings
    # are checked over SSH in the background, and the panel's settings read.
    coordinator.recovery.request()
    entry.async_create_background_task(
        hass, coordinator.async_read_settings(), "bticino_c3x2 station settings"
    )


def _expire_saved_images(hass: HomeAssistant, entry: StationConfigEntry) -> None:
    """Without the live picture, kept images and visits still expire."""
    from .snapshots import expire_saved

    @callback
    def expire(_now: datetime | None = None) -> None:
        entry.async_create_background_task(
            hass, expire_saved(hass, entry), "bticino_c3x2 image retention"
        )

    expire()
    entry.async_on_unload(async_track_time_interval(hass, expire, timedelta(hours=1)))


def _install_failed(
    hass: HomeAssistant, entry: StationConfigEntry, reason: str
) -> None:
    # A login the station refuses asks for new credentials; a changed host
    # key or another station at the address gets a Repair.
    if reason == "invalid_auth":
        entry.async_start_reauth(hass)
    else:
        async_report_connection_error(hass, entry, reason)


async def async_unload_entry(hass: HomeAssistant, entry: StationConfigEntry) -> None:
    # The platforms go first; an entry whose platforms stay keeps its runtime.
    await hass.config_entries.async_unload_platforms_or_raise(
        entry, entry.runtime_data.platforms
    )
    await _close_runtime(entry.runtime_data)


async def _close_runtime(runtime: StationCoordinator) -> None:
    """Release every owner even if another close raises."""
    async with AsyncExitStack() as cleanup:
        cleanup.callback(runtime.units.close)
        cleanup.push_async_callback(runtime.feed.close)
        if runtime.door_stream is not None:
            cleanup.push_async_callback(runtime.door_stream.close)
        if runtime.smart_home is not None:
            cleanup.push_async_callback(runtime.smart_home.close)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: StationConfigEntry, device: DeviceEntry
) -> bool:
    """A unit's or module's device may go once the station no longer has it."""
    if (DOMAIN, entry.unique_id) in device.identifiers:
        return False
    if is_equipment(entry, device):
        present = present_equipment(entry)
        return present is not None and not device.identifiers & present
    registry = entry_call_registry(entry)
    if registry is None or not registry.loaded:
        # Without a status read the station's units are not known.
        return False
    current = set()
    for unit in registry.units.values():
        current.add(unit_device_identifier(entry, unit.id))
        current.add(unit_identifier(entry, unit.where))
    return not device.identifiers & current


async def async_remove_entry(hass: HomeAssistant, entry: StationConfigEntry) -> None:
    from .panel_sound import remove as remove_panel_sound
    from .snapshots import expire_saved
    from .snapshots import remove as remove_image_settings
    from .visitor_journal import remove as remove_journal

    await device_installer.forget(entry)
    await expire_saved(hass, entry, journal=False)
    await remove_journal(hass, entry)
    await remove_image_settings(hass, entry)
    await message_transcript.remove(hass, entry)
    await remove_panel_sound(hass, entry)
    async_clear_entry_repair_issues(hass, entry.entry_id)
    if not hass.config_entries.async_entries(DOMAIN):
        await async_remove_frontend(hass)
    await device_installer.remove(hass, entry.data, getattr(entry, "unique_id", None))
