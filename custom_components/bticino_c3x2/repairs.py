"""Lovelace card setup repair flow, ported from the C300X integration."""

import probatio as vol
from homeassistant.components.lovelace.const import ConfigNotFound
from homeassistant.components.repairs import RepairsFlow
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import selector

from .api import DOMAIN
from .card_targets import card_offer
from .frontend import async_setup_frontend
from .repair_issues import (
    FRONTEND_CARD_SETUP_HINT_ISSUE,
    card_setup_handled,
    mark_card_setup_handled,
    repair_issue_id,
)

CARD_TYPE = "custom:c3x2-doorbell-card"
_LOVELACE_DASHBOARD_FIELD = "dashboard_path"
_LOVELACE_DEFAULT_DASHBOARD_VALUE = "__default__"
_LOVELACE_VIEW_FIELD = "view_path"
_LOVELACE_C3X2_VIEW_PATH = "c3x2"
_LOVELACE_C3X2_VIEW_TITLE = "C3X2"
_UNIT_CARDS_FIELD = "include_unit_cards"
# The card types of one outdoor unit; audio_unit is a unit without a camera.
_UNIT_CARD_TYPES = ("outdoor_unit", "audio_unit")


async def async_create_fix_flow(hass, issue_id, data):
    """Create a C3X2 repair flow."""
    if (
        data is not None
        and data.get("issue_type") == FRONTEND_CARD_SETUP_HINT_ISSUE
        and isinstance(data.get("entry_id"), str)
    ):
        return FrontendCardSetupRepairFlow(hass, str(data["entry_id"]))
    raise ValueError(f"unknown repair issue: {issue_id}")


class FrontendCardSetupRepairFlow(RepairsFlow):
    """Repair flow that adds the bundled C3X2 Lovelace card."""

    def __init__(self, hass, entry_id):
        self.hass = hass
        self._entry_id = entry_id
        self._offered = None

    async def async_step_init(self, user_input=None):
        """Start the repair flow."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_loaded")
        return self.async_show_menu(
            step_id="init",
            menu_options=("confirm", "ignore"),
            description_placeholders=_frontend_card_setup_placeholders(entry),
        )

    def _show_offer(self, entry, offer, submitted, errors=None):
        self._offered = offer
        return self.async_show_form(
            step_id="confirm",
            data_schema=_frontend_card_setup_schema(
                self.hass,
                dashboard_path=_submitted_dashboard_path(submitted),
                view_path=_submitted_view_path(submitted),
                has_units=bool(offer.keys),
                include_units=submitted.get(_UNIT_CARDS_FIELD, True),
            ),
            errors=errors,
            description_placeholders={
                **_frontend_card_setup_placeholders(entry),
                **offer.placeholders(),
            },
        )

    async def async_step_confirm(self, user_input=None):
        """Add the C3X2 cards to a storage Lovelace dashboard."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_loaded")
        offer = card_offer(self.hass, entry)
        # Another entrance since the form was shown: show what is offered now.
        if user_input is None or (self._offered is not None and self._offered != offer):
            return self._show_offer(entry, offer, user_input or {})
        self._offered = offer
        try:
            dashboard_path, view_path = _normalize_lovelace_target(
                user_input.get(_LOVELACE_DASHBOARD_FIELD),
                user_input.get(_LOVELACE_VIEW_FIELD),
            )
            await async_setup_frontend(self.hass)
            created_path = await _async_setup_lovelace_cards(
                self.hass,
                entry,
                dashboard_path=dashboard_path,
                view_path=view_path,
                units=offer.units if user_input.get(_UNIT_CARDS_FIELD, True) else (),
            )
        except _OfferChanged:
            if self.hass.config_entries.async_get_entry(self._entry_id) is not entry:
                return self.async_abort(reason="entry_not_loaded")
            return self._show_offer(entry, card_offer(self.hass, entry), user_input)
        except _LovelaceCardSetupError as err:
            return self._show_offer(entry, offer, user_input, {"base": err.error_key})
        if self.hass.config_entries.async_get_entry(self._entry_id) is not entry:
            return self.async_abort(reason="entry_not_loaded")
        mark_card_setup_handled(self.hass, entry, offer.keys)
        current = card_offer(self.hass, entry)
        if not card_setup_handled(entry, current.keys):
            return self._show_offer(entry, current, user_input)
        self._delete_hint()
        return self.async_create_entry(data={"dashboard_path": created_path})

    def _delete_hint(self):
        ir.async_delete_issue(
            hass=self.hass,
            domain=DOMAIN,
            issue_id=repair_issue_id(FRONTEND_CARD_SETUP_HINT_ISSUE, self._entry_id),
        )

    async def async_step_ignore(self, user_input=None):
        """Persistently ignore the Lovelace card setup hint."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_not_loaded")
        mark_card_setup_handled(self.hass, entry, card_offer(self.hass, entry).keys)
        self._delete_hint()
        return self.async_create_entry(data={"ignored": True})


class _LovelaceCardSetupError(Exception):
    """Raised when the Lovelace card cannot be added automatically."""

    def __init__(self, error_key):
        super().__init__(error_key)
        self.error_key = error_key


class _OfferChanged(Exception):
    """The entry, its station device or an entrance changed during dashboard loading."""


async def _async_setup_lovelace_cards(
    hass,
    entry,
    *,
    dashboard_path=None,
    view_path=_LOVELACE_C3X2_VIEW_PATH,
    units=None,
):
    """Add the C3X2 cards to a storage Lovelace dashboard."""
    station = _resolve_station_device_id(hass, entry)
    if station is None:
        raise _LovelaceCardSetupError("station_device_missing")
    selected = card_offer(hass, entry).units if units is None else units

    dashboard_path, dashboard = _storage_lovelace_dashboard(hass, dashboard_path)
    try:
        config = await dashboard.async_load(False)
    except ConfigNotFound:
        config = {"views": []}
    except Exception as err:
        raise _LovelaceCardSetupError("lovelace_config_invalid") from err
    if not isinstance(config, dict):
        raise _LovelaceCardSetupError("lovelace_config_invalid")
    # Storage I/O can yield to entry removal, a replaced station device or a
    # new unit inventory. Check ownership before mutating even the in-memory
    # config.
    if (
        hass.config_entries.async_get_entry(entry.entry_id) is not entry
        or _resolve_station_device_id(hass, entry) != station
        or not set(selected).issubset(card_offer(hass, entry).units)
    ):
        raise _OfferChanged
    views = config.setdefault("views", [])
    if not isinstance(views, list):
        raise _LovelaceCardSetupError("lovelace_config_invalid")

    config_changed = False
    view = _c3x2_view(views, view_path)
    if view is None:
        view = _empty_placeholder_view(views)
        if view is None:
            view = _new_c3x2_view(view_path)
            views.append(view)
        else:
            view.clear()
            view.update(_new_c3x2_view(view_path))
        config_changed = True
    else:
        config_changed = _remove_empty_placeholder_views(views, keep=view)

    missing = _missing_cards(hass, entry, config, station, selected)
    if missing:
        _cards_for_view(view).extend(missing)
    if config_changed or missing:
        await dashboard.async_save(config)
    return _lovelace_dashboard_path(dashboard_path, view_path)


def _storage_lovelace_dashboard(hass, requested_path=None):
    """Return the preferred storage Lovelace dashboard."""
    dashboards, storage_mode = _storage_lovelace_dashboards(hass)
    paths = _visible_dashboard_paths(dashboards)
    if requested_path in (_LOVELACE_DEFAULT_DASHBOARD_VALUE, "lovelace"):
        paths = paths[:1]
    elif requested_path is not None:
        paths = (requested_path,)
    for path in paths:
        dashboard = dashboards.get(path)
        if (
            getattr(dashboard, "mode", None) == storage_mode
            and hasattr(dashboard, "async_load")
            and hasattr(dashboard, "async_save")
        ):
            return path, dashboard
    raise _LovelaceCardSetupError("lovelace_storage_unavailable")


def _visible_dashboard_paths(dashboards):
    """Match the Overview store selected by HA's Lovelace WebSocket API."""
    overview = "lovelace" if "lovelace" in dashboards else None
    return (
        overview,
        *sorted(path for path in dashboards if path not in (None, overview)),
    )


def _storage_lovelace_dashboards(hass):
    """Return Lovelace dashboards and the storage mode sentinel."""
    try:
        from homeassistant.components.lovelace.const import (
            LOVELACE_DATA,
            MODE_STORAGE,
        )
    except (ImportError, ModuleNotFoundError) as err:
        raise _LovelaceCardSetupError("lovelace_unavailable") from err
    lovelace_data = hass.data.get(LOVELACE_DATA) if hasattr(hass, "data") else None
    dashboards = getattr(lovelace_data, "dashboards", None)
    if not isinstance(dashboards, dict):
        raise _LovelaceCardSetupError("lovelace_unavailable")
    return dashboards, MODE_STORAGE


def _resolve_station_device_id(hass, entry):
    """Resolve the station device the card's `station` key names."""
    if not entry.unique_id:
        return None
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, entry.unique_id), entry.entry_id
    )
    if device is None or device.disabled_by:
        return None
    return device.id


def _c3x2_view(views, view_path):
    """Return the existing C3X2 Lovelace view."""
    for view in views:
        if not isinstance(view, dict):
            continue
        if view.get("path") == view_path or (
            view_path == _LOVELACE_C3X2_VIEW_PATH
            and view.get("title") == _LOVELACE_C3X2_VIEW_TITLE
        ):
            return view
    return None


def _new_c3x2_view(view_path):
    """Return a Home Assistant sections view for the C3X2 card."""
    return {
        "type": "sections",
        "title": _LOVELACE_C3X2_VIEW_TITLE,
        "path": view_path,
        "sections": [{"type": "grid", "cards": []}],
    }


def _empty_placeholder_view(views):
    """Return the first empty HA-created placeholder view."""
    for view in views:
        if isinstance(view, dict) and _is_empty_placeholder_view(view):
            return view
    return None


def _remove_empty_placeholder_views(views, *, keep):
    """Remove HA-created placeholder views before an existing C3X2 view."""
    original_len = len(views)
    views[:] = [
        view
        for view in views
        if view is keep
        or not (isinstance(view, dict) and _is_empty_placeholder_view(view))
    ]
    return len(views) != original_len


def _is_empty_placeholder_view(view):
    """Return true for HA's empty default sections view."""
    if view.get("path") or view.get("title"):
        return False
    sections = view.get("sections")
    if not isinstance(sections, list):
        return False
    if not sections:
        return True
    for section in sections:
        if not isinstance(section, dict):
            return False
        cards = section.get("cards")
        if not isinstance(cards, list):
            return False
        for card in cards:
            if not isinstance(card, dict):
                return False
            if card.get("type") != "heading":
                return False
            heading = str(card.get("heading") or "").strip().lower()
            if heading not in {"", "new section"}:
                return False
    return True


def _cards_for_view(view):
    """Return the card list where generated cards should be added."""
    if view.get("type") == "sections":
        sections = view.setdefault("sections", [])
        if not isinstance(sections, list):
            raise _LovelaceCardSetupError("lovelace_config_invalid")
        if not sections:
            sections.append({"type": "grid", "cards": []})
        section = sections[0]
        if not isinstance(section, dict):
            raise _LovelaceCardSetupError("lovelace_config_invalid")
        cards = section.setdefault("cards", [])
    else:
        cards = view.setdefault("cards", [])
    if isinstance(cards, list):
        return cards
    raise _LovelaceCardSetupError("lovelace_config_invalid")


def _missing_cards(hass, entry, config, station, units=()):
    """The station card and the entrances' cards the dashboard does not hold yet."""
    by_device = {unit.device_id: unit.id for unit in units}
    # None for the station card, else the id of the unit a card shows.
    covered = set()
    for card in _iter_lovelace_cards(config):
        if card.get("type") != CARD_TYPE:
            continue
        role = card.get("card_type")
        # An actuator's card is neither the station's nor an entrance's.
        if role not in (None, "station", *_UNIT_CARD_TYPES):
            continue
        owner = card.get("station")
        pin = card.get("unit_id")
        if owner:
            if owner != station:
                continue
        else:
            # A card without a station shows the first one the frontend finds;
            # it only counts while this entry is the only station, and never
            # for a pinned entrance.
            entries = hass.config_entries.async_entries(DOMAIN)
            if (
                pin is not None
                or len(entries) != 1
                or entries[0].entry_id != entry.entry_id
            ):
                continue
        if role in _UNIT_CARD_TYPES:
            # An entrance's card names the unit by its device.
            if card.get("device_id") in by_device:
                covered.add(by_device[card["device_id"]])
        elif isinstance(pin, str) and pin:
            # A station card pinned to an entrance is that entrance's card.
            covered.add(pin)
        elif not pin:
            covered.add(None)
    return ([] if None in covered else [_doorstation_card(station)]) + [
        _unit_card(station, unit) for unit in units if unit.id not in covered
    ]


def _iter_lovelace_cards(value):
    """Yield cards from a Lovelace config tree."""
    if isinstance(value, dict):
        if "type" in value:
            yield value
        for key in ("views", "sections", "cards", "card", "entities"):
            yield from _iter_lovelace_cards(value.get(key))
        return
    if isinstance(value, list):
        for item in value:
            yield from _iter_lovelace_cards(item)


def _doorstation_card(station):
    """Return the generated station Lovelace card config."""
    return {
        "type": CARD_TYPE,
        "card_type": "station",
        "station": station,
        "mode": "auto",
        "grid_options": {"columns": 12},
    }


def _unit_card(station, unit):
    """Return the generated Lovelace card config of one additional entrance."""
    return {
        "type": CARD_TYPE,
        "card_type": "outdoor_unit" if unit.video else "audio_unit",
        "station": station,
        "device_id": unit.device_id,
        "grid_options": {"columns": 12},
    }


def _lovelace_dashboard_path(path, view_path=_LOVELACE_C3X2_VIEW_PATH):
    """Return the frontend path to the created C3X2 view."""
    dashboard_path = "lovelace" if path is None else path
    return f"/{dashboard_path}/{view_path}"


def _frontend_card_setup_schema(
    hass,
    *,
    dashboard_path=None,
    view_path=_LOVELACE_C3X2_VIEW_PATH,
    has_units=False,
    include_units=True,
):
    """Return the Lovelace card setup repair form schema."""
    dashboard_default = _dashboard_selector_value(dashboard_path)
    options = _dashboard_select_options(hass)
    if not any(option["value"] == dashboard_default for option in options):
        dashboard_default = options[0]["value"]
    return vol.Schema(
        {
            vol.Required(
                _LOVELACE_DASHBOARD_FIELD, default=dashboard_default
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options, mode=selector.SelectSelectorMode.DROPDOWN
                )
            ),
            vol.Required(
                _LOVELACE_VIEW_FIELD, default=view_path or _LOVELACE_C3X2_VIEW_PATH
            ): selector.TextSelector(selector.TextSelectorConfig()),
            **(
                {vol.Optional(_UNIT_CARDS_FIELD, default=include_units): bool}
                if has_units
                else {}
            ),
        }
    )


def _dashboard_select_options(hass):
    """Return storage-mode dashboard options for the repair form."""
    fallback = [
        {"value": _LOVELACE_DEFAULT_DASHBOARD_VALUE, "label": "Lovelace (/lovelace)"}
    ]
    try:
        dashboards, storage_mode = _storage_lovelace_dashboards(hass)
    except _LovelaceCardSetupError:
        return fallback
    options = []
    for path in _visible_dashboard_paths(dashboards):
        dashboard = dashboards.get(path)
        if getattr(dashboard, "mode", None) != storage_mode:
            continue
        config = getattr(dashboard, "config", None)
        label = (
            config.get("title")
            if isinstance(config, dict) and isinstance(config.get("title"), str)
            else None
        ) or ("Lovelace" if path is None else str(path))
        options.append(
            {
                "value": _dashboard_selector_value(path),
                "label": f"{label} ({_lovelace_dashboard_path(path, '').rstrip('/')})",
            }
        )
    return options or fallback


def _dashboard_selector_value(path):
    """Return the repair-form value for a Lovelace dashboard path."""
    return _LOVELACE_DEFAULT_DASHBOARD_VALUE if path is None else path


def _normalize_lovelace_target(dashboard_path, view_path):
    """Normalize dashboard and view input from the repair flow."""
    # Keep the explicit default selector distinct from an unspecified dashboard.
    dashboard = str(dashboard_path or "").strip().strip("/") or None
    view = str(view_path or _LOVELACE_C3X2_VIEW_PATH).strip()
    if view.startswith("/"):
        parts = [part for part in view.strip("/").split("/") if part]
        if len(parts) >= 2:
            dashboard = (
                _LOVELACE_DEFAULT_DASHBOARD_VALUE
                if parts[0] == "lovelace"
                else parts[0]
            )
            view = parts[1]
        elif parts:
            view = parts[0]
    view = view.strip("/")
    if not view or "/" in view:
        raise _LovelaceCardSetupError("lovelace_config_invalid")
    return dashboard, view


def _submitted_dashboard_path(user_input):
    """Return the submitted dashboard path for form defaults."""
    try:
        dashboard, _view = _normalize_lovelace_target(
            user_input.get(_LOVELACE_DASHBOARD_FIELD), None
        )
    except _LovelaceCardSetupError:
        return None
    return dashboard


def _submitted_view_path(user_input):
    """Return the submitted view path for form defaults."""
    value = str(user_input.get(_LOVELACE_VIEW_FIELD) or "").strip().strip("/")
    return value or _LOVELACE_C3X2_VIEW_PATH


def _frontend_card_setup_placeholders(entry):
    """Return Lovelace card setup repair description placeholders."""
    return {
        "dashboard_path": _lovelace_dashboard_path(None),
        "entry_title": str(getattr(entry, "title", "") or entry.entry_id),
    }
