"""Single, addressed manufacturer request through the station agent."""

import asyncio
import logging
from contextlib import nullcontext

from homeassistant.exceptions import HomeAssistantError

from .api import DOMAIN, StationError, verified
from .targets import press_frames
from .tasks import finish

_LOGGER = logging.getLogger(__name__)
# How long a press is held before its release is sent.
PRESS_SECONDS = 0.5


async def current_modules(entry):
    """Read the module list again where a change may have been missed."""
    runtime = entry.runtime_data
    if getattr(runtime, "modules_stale", False):
        await runtime.async_refresh()


async def press_target(hass, entry, target, *, guard=None):
    """Press one inventory target exactly once."""
    await current_modules(entry)
    status = entry.runtime_data.data
    if target not in status.targets or not status.mqtt_call_events:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="control_target_changed"
        )
    current = None
    if target in getattr(status, "manual", ()) or getattr(status, "assignments", {}):

        def current():
            runtime = entry.runtime_data
            return (
                runtime.last_update_success
                and not runtime.modules_stale
                and target in runtime.data.targets
                and status.assignments == runtime.data.assignments
            )

    # Pressed, and released with the next action. A lock is opened with
    # action 19 for category 2 addresses and with action 21 for category 1.
    await send_frames(
        hass,
        entry,
        press_frames(target.kind, target.address),
        current=current
        if guard is None
        else lambda: guard() and (current is None or current()),
        refused="control_target_changed",
    )


async def send_frames(hass, entry, frames, *, current=None, refused="no_call"):
    """Send a press and, after PRESS_SECONDS, its release.

    The press decides the outcome: it has worked when only the release fails.
    ``refused`` is the error when ``current`` no longer holds.
    """
    lock = getattr(entry.runtime_data, "command_lock", None)
    async with lock or nullcontext():
        await _send_frames(hass, entry, frames, current, refused)


async def _send_frames(hass, entry, frames, current, refused):
    try:
        client = await verified(hass, entry)
    except StationError:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="station_unverified"
        ) from None
    if len(frames) == 1:
        await _transaction(client, frames, current, refused)
        return
    # Keep the command lock through release even when the caller goes away.
    await finish(
        asyncio.create_task(
            _transaction(client, frames, current, refused), eager_start=True
        )
    )


async def _transaction(client, frames, current, refused):
    if current is not None and not current():
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key=refused)
    press, *releases = frames
    await _send(client, press)
    for frame in releases:
        await asyncio.sleep(PRESS_SECONDS)
        try:
            await _send(client, frame)
        except HomeAssistantError as err:
            _LOGGER.warning("Release not confirmed: %s", err.translation_key)


async def _send(client, frame):
    try:
        confirmed = await client.frame(frame)
    except StationError as err:
        if str(err) in (
            "bus_unavailable",
            "invalid_frame",
            "invalid_auth",
            "maintenance_token_required",
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="bridge_unavailable"
            ) from None
        confirmed = None
    if confirmed is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="command_outcome_unknown"
        )
    if not confirmed:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="command_rejected"
        )
