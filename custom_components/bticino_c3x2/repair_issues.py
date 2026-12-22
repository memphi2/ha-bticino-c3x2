"""Repairs issues of one config entry, ported from the C300X integration."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .api import DOMAIN
from .call_registry import SIGNAL_OUTDOOR_UNITS_CHANGED
from .card_targets import additional_units, card_offer
from .device_installer import AUTO_UPDATE

FRONTEND_CARD_SETUP_HINT_ISSUE = "frontend_card_setup_hint"
SSH_HOST_KEY_CHANGED_ISSUE = "ssh_host_key_changed"
STATION_IDENTITY_CHANGED_ISSUE = "station_identity_changed"
MEDIA_SETUP = "media_setup"
FLASH_CRITICAL = "flash_critical"
AGENT_VERSION_MISMATCH_ISSUE = "agent_version_mismatch"
# Connection failures only the user can resolve; anything else is retried.
CONNECTION_ISSUES = {
    "agent_tls_key_missing": "agent_tls_key_missing",
    "host_key_mismatch": SSH_HOST_KEY_CHANGED_ISSUE,
    "wrong_station": STATION_IDENTITY_CHANGED_ISSUE,
}
# Why an entry cannot be set up or read, as Home Assistant shows it below the
# integration; each has its text in the translations.
CONNECTION_PROBLEMS = frozenset(
    {
        "agent_tls_key_missing",
        "agent_installing",
        "ram_protection_failed",
        "cannot_connect",
        "invalid_auth",
        "wrong_station",
        "wrong_device",
        "invalid_identity",
        "invalid_response",
        "unsupported_runtime",
        "agent_bundle_damaged",
    }
)
ALL_REPAIR_ISSUES = frozenset(
    {
        FRONTEND_CARD_SETUP_HINT_ISSUE,
        *CONNECTION_ISSUES.values(),
        FLASH_CRITICAL,
        MEDIA_SETUP,
        AGENT_VERSION_MISMATCH_ISSUE,
    }
)

# The entry data keys and the marker value the C300X integration writes.
CONF_FRONTEND_CARD_SETUP_DISMISSED = "frontend_card_setup_dismissed"
CONF_FRONTEND_CARD_SETUP_REPAIR_VERSION = "frontend_card_setup_repair_version"
FRONTEND_CARD_SETUP_REPAIR_VERSION = "entrance-camera-cards-v1"


def connection_problem(reason):
    """The translated text of a failure, for the exceptions Home Assistant shows."""
    known = reason in CONNECTION_PROBLEMS
    return {
        "translation_domain": DOMAIN,
        "translation_key": reason if known else "station_error",
    }


def repair_issue_id(issue_type, entry_id):
    """Return the stable Repairs issue ID for one config entry and issue type."""
    return f"{issue_type}_{entry_id}"


def card_setup_handled(entry, units=None):
    """Whether the user created the cards of these entrances or dismissed the hint.

    The marker names the additional entrances it was handled for
    (``entrance-camera-cards-v1:21,22``); another one offers the hint again.
    """
    wanted = set(additional_units(entry) if units is None else units)
    for store in (entry.data, entry.options):
        marker = store.get(CONF_FRONTEND_CARD_SETUP_REPAIR_VERSION)
        if isinstance(marker, str):
            version, _, ids = marker.partition(":")
            if version == FRONTEND_CARD_SETUP_REPAIR_VERSION and wanted.issubset(
                ids.split(",")
            ):
                return True
    return False


def mark_card_setup_handled(hass, entry, units):
    if card_setup_handled(entry, units):
        return
    version = FRONTEND_CARD_SETUP_REPAIR_VERSION
    handled = set(units)
    for store in (entry.data, entry.options):
        marker = store.get(CONF_FRONTEND_CARD_SETUP_REPAIR_VERSION)
        if isinstance(marker, str) and marker.startswith(version + ":"):
            handled.update(filter(None, marker[len(version) + 1 :].split(",")))
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            CONF_FRONTEND_CARD_SETUP_DISMISSED: True,
            CONF_FRONTEND_CARD_SETUP_REPAIR_VERSION: version
            + (":" + ",".join(sorted(handled)) if handled else ""),
        },
    )


@callback
def async_sync_entry_repair_issues(hass, entry):
    """Synchronize actionable Repairs issues for a loaded config entry."""
    async_sync_frontend_card_setup_hint_issue(hass, entry)


@callback
def async_clear_entry_repair_issues(hass, entry_id):
    """Clear all Repairs issues for a config entry."""
    for issue_type in ALL_REPAIR_ISSUES:
        async_delete_repair_issue(hass, entry_id, issue_type)


@callback
def async_delete_repair_issue(hass, entry_id, issue_type):
    """Delete one C3X2 Repairs issue."""
    if issue_type not in ALL_REPAIR_ISSUES:
        return
    ir.async_delete_issue(
        hass=hass,
        domain=DOMAIN,
        issue_id=repair_issue_id(issue_type, entry_id),
    )


def _entry_issue(hass, entry, issue_type, severity, **placeholders):
    ir.async_create_issue(
        hass=hass,
        domain=DOMAIN,
        issue_id=repair_issue_id(issue_type, entry.entry_id),
        is_fixable=False,
        is_persistent=False,
        severity=severity,
        translation_key=issue_type,
        translation_placeholders={
            "entry_title": str(getattr(entry, "title", "") or entry.entry_id),
            **placeholders,
        },
        data={"entry_id": entry.entry_id, "issue_type": issue_type},
    )


@callback
def async_report_connection_error(hass, entry, reason):
    """Show the Repair of a failure the user must resolve; True when it has one.

    Reconfigure the entry to replace missing credentials or confirm access
    after a change of address or host key.
    """
    issue_type = CONNECTION_ISSUES.get(reason)
    if issue_type is None:
        return False
    _entry_issue(
        hass,
        entry,
        issue_type,
        ir.IssueSeverity.ERROR,
        host=str(entry.data.get("host", "")),
    )
    return True


@callback
def async_clear_connection_issues(hass, entry):
    """The station answered as the entry's own: no connection Repair is left."""
    for issue_type in CONNECTION_ISSUES.values():
        async_delete_repair_issue(hass, entry.entry_id, issue_type)


@callback
def async_sync_agent_version_issue(hass, entry, running, shipped):
    """Tell when the station runs another agent release than the shipped one.

    Happens only with "Keep the station agent up to date" off: the running
    agent stays in use, as documented, and this Repair names both releases.
    """
    # With it on, a postponed update is tried again and needs nobody.
    updates = entry.options.get(AUTO_UPDATE, True)
    if updates or not running or not shipped or running == shipped:
        async_delete_repair_issue(hass, entry.entry_id, AGENT_VERSION_MISMATCH_ISSUE)
        return
    _entry_issue(
        hass,
        entry,
        AGENT_VERSION_MISMATCH_ISSUE,
        ir.IssueSeverity.WARNING,
        running=str(running),
        shipped=str(shipped),
    )


@callback
def async_sync_frontend_card_setup_hint_issue(hass, entry):
    """Offer card setup for the station and entrances the user has not considered."""
    if card_setup_handled(entry, card_offer(hass, entry).keys):
        async_delete_repair_issue(hass, entry.entry_id, FRONTEND_CARD_SETUP_HINT_ISSUE)
        return
    ir.async_create_issue(
        hass=hass,
        domain=DOMAIN,
        issue_id=repair_issue_id(FRONTEND_CARD_SETUP_HINT_ISSUE, entry.entry_id),
        is_fixable=True,
        is_persistent=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=FRONTEND_CARD_SETUP_HINT_ISSUE,
        translation_placeholders={
            "entry_title": str(getattr(entry, "title", "") or entry.entry_id),
        },
        data={
            "entry_id": entry.entry_id,
            "issue_type": FRONTEND_CARD_SETUP_HINT_ISSUE,
        },
    )


@callback
def async_track_card_offer(hass, entry):
    """Offer the hint again when the station learns another entrance.

    Called once the platforms are set up, and checked then as well. Each
    check waits one loop turn: the unit's device is registered by the
    platforms that hear the same signal.
    """
    active = (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.LOADED)
    runtime = entry.runtime_data
    pending = False

    @callback
    def sync():
        nonlocal pending
        pending = False
        if getattr(entry, "runtime_data", None) is runtime and entry.state in active:
            async_sync_frontend_card_setup_hint_issue(hass, entry)

    @callback
    def units_changed(entry_id):
        nonlocal pending
        if entry_id != entry.entry_id or pending:
            return
        pending = True
        hass.loop.call_soon(sync)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, units_changed)
    )
    units_changed(entry.entry_id)


@callback
def async_sync_flash_issue(hass, entry, state):
    if state == "critical":
        _entry_issue(hass, entry, FLASH_CRITICAL, ir.IssueSeverity.ERROR)
    elif state in ("normal", "warning"):
        async_delete_repair_issue(hass, entry.entry_id, FLASH_CRITICAL)


@callback
def async_sync_media_issue(hass, entry, reason):
    if reason:
        _entry_issue(hass, entry, MEDIA_SETUP, ir.IssueSeverity.WARNING, reason=reason)
    else:
        async_delete_repair_issue(hass, entry.entry_id, MEDIA_SETUP)
