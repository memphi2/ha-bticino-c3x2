"""The card setup hint and its repair flow keep stored dashboards intact."""

import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.lovelace.const import ConfigNotFound

from custom_components.bticino_c3x2 import card_targets, repair_issues, repairs
from custom_components.bticino_c3x2.api import DOMAIN
from custom_components.bticino_c3x2.call_registry import SIGNAL_OUTDOOR_UNITS_CHANGED
from custom_components.bticino_c3x2.door_session import LIVE_VIEW

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "bticino_c3x2"
ISSUE_ID = "frontend_card_setup_hint_entry"
CARD = {
    "type": "custom:c3x2-doorbell-card",
    "card_type": "station",
    "station": "device-1",
    "mode": "auto",
    "grid_options": {"columns": 12},
}


def _entry(**data):
    return SimpleNamespace(
        entry_id="entry", unique_id="station-1", title="Door", data=data, options={}
    )


def _hass(entry, dashboards=None, entries=None):
    def update_entry(current, *, data):
        current.data = data

    return SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_get_entry=lambda entry_id: (
                entry if entry and entry_id == entry.entry_id else None
            ),
            async_update_entry=update_entry,
            async_entries=lambda domain: entries or [entry],
        ),
        dashboards=dashboards,
    )


def _dashboard(config, mode="storage"):
    load = (
        AsyncMock(side_effect=ConfigNotFound)
        if config is None
        else AsyncMock(return_value=config)
    )
    return SimpleNamespace(mode=mode, async_load=load, async_save=AsyncMock())


@pytest.fixture
def registry(monkeypatch):
    """The issue registry calls of both modules."""
    calls = SimpleNamespace(create=Mock(), delete=Mock())
    monkeypatch.setattr(repair_issues.ir, "async_create_issue", calls.create)
    monkeypatch.setattr(repair_issues.ir, "async_delete_issue", calls.delete)
    return calls


@pytest.fixture
def flow(monkeypatch, registry):
    """A flow for one entry with one storage dashboard and a known station."""

    def build(entry, dashboards, entries=None):
        hass = _hass(entry, dashboards, entries)
        monkeypatch.setattr(
            repairs, "_storage_lovelace_dashboards", lambda _: (dashboards, "storage")
        )
        monkeypatch.setattr(
            repairs, "_resolve_station_device_id", lambda *_: "device-1"
        )
        monkeypatch.setattr(repairs, "async_setup_frontend", AsyncMock())
        created = repairs.FrontendCardSetupRepairFlow(hass, "entry")
        for name in (
            "async_show_form",
            "async_show_menu",
            "async_create_entry",
            "async_abort",
        ):
            monkeypatch.setattr(
                created, name, lambda _name=name, **kwargs: {"type": _name, **kwargs}
            )
        return created

    return build


def test_first_setup_creates_the_fixable_hint(registry):
    entry = _entry()
    repair_issues.async_sync_entry_repair_issues(_hass(entry), entry)
    registry.delete.assert_not_called()
    created = registry.create.call_args.kwargs
    assert created["domain"] == DOMAIN
    assert created["issue_id"] == ISSUE_ID
    assert created["is_fixable"] is True
    assert created["is_persistent"] is False
    assert created["translation_key"] == "frontend_card_setup_hint"
    assert created["translation_placeholders"] == {"entry_title": "Door"}
    assert created["data"] == {
        "entry_id": "entry",
        "issue_type": "frontend_card_setup_hint",
    }


def test_handled_entry_gets_no_hint_and_removal_clears_it(registry):
    entry = _entry()
    hass = _hass(entry)
    repair_issues.mark_card_setup_handled(hass, entry, ())
    assert entry.data == {
        "frontend_card_setup_dismissed": True,
        "frontend_card_setup_repair_version": "entrance-camera-cards-v1",
    }
    repair_issues.async_sync_entry_repair_issues(hass, entry)
    registry.create.assert_not_called()
    assert registry.delete.call_args.kwargs["issue_id"] == ISSUE_ID
    registry.delete.reset_mock()
    repair_issues.async_clear_entry_repair_issues(hass, "entry")
    assert {call.kwargs["issue_id"] for call in registry.delete.call_args_list} == {
        ISSUE_ID,
        "agent_tls_key_missing_entry",
        "ssh_host_key_changed_entry",
        "station_identity_changed_entry",
        "agent_version_mismatch_entry",
        "flash_critical_entry",
        "media_setup_entry",
    }
    assert all(
        call.kwargs["hass"] is hass and call.kwargs["domain"] == DOMAIN
        for call in registry.delete.call_args_list
    )


def test_another_agent_release_is_reported_only_without_updates(registry):
    entry = _entry()
    hass = _hass(entry)
    # With updates on, a postponed one is tried again by itself.
    entry.options = {}
    repair_issues.async_sync_agent_version_issue(hass, entry, "0.1.0", "0.2.0")
    registry.create.assert_not_called()
    entry.options = {"agent_auto_update": False}
    repair_issues.async_sync_agent_version_issue(hass, entry, "0.1.0", "0.2.0")
    registry.create.assert_called_once()


def test_marker_of_another_version_offers_the_hint_again(registry):
    entry = _entry(frontend_card_setup_repair_version="older")
    repair_issues.async_sync_entry_repair_issues(_hass(entry), entry)
    registry.create.assert_called_once()


def test_unknown_issue_type_is_not_deleted(registry):
    repair_issues.async_delete_repair_issue(_hass(_entry()), "entry", "other")
    registry.delete.assert_not_called()


def test_fix_flow_only_for_the_card_hint():
    data = {"entry_id": "entry", "issue_type": "frontend_card_setup_hint"}
    created = asyncio.run(repairs.async_create_fix_flow(None, ISSUE_ID, data))
    assert isinstance(created, repairs.FrontendCardSetupRepairFlow)
    for rejected in (
        None,
        {"entry_id": "entry", "issue_type": "other"},
        {**data, "entry_id": 1},
    ):
        with pytest.raises(ValueError, match="unknown repair issue"):
            asyncio.run(repairs.async_create_fix_flow(None, ISSUE_ID, rejected))


def test_flow_starts_with_a_menu_and_aborts_without_entry(flow):
    menu = asyncio.run(flow(_entry(), {}).async_step_init())
    assert menu["menu_options"] == ("confirm", "ignore")
    assert menu["description_placeholders"] == {
        "dashboard_path": "/lovelace/c3x2",
        "entry_title": "Door",
    }
    removed = flow(None, {})
    for step in (
        removed.async_step_init,
        removed.async_step_confirm,
        removed.async_step_ignore,
    ):
        assert asyncio.run(step()) == {
            "type": "async_abort",
            "reason": "entry_not_loaded",
        }


def test_confirm_adds_the_card_once_and_clears_the_hint(flow, registry):
    entry = _entry()
    dashboard = _dashboard(None)
    created = flow(entry, {None: dashboard})
    form = asyncio.run(created.async_step_confirm())
    assert form["step_id"] == "confirm"
    assert form["data_schema"]({}) == {
        "dashboard_path": "__default__",
        "view_path": "c3x2",
    }
    dashboard.async_save.assert_not_awaited()
    registry.delete.assert_not_called()

    result = asyncio.run(
        created.async_step_confirm(
            {"dashboard_path": "__default__", "view_path": "c3x2"}
        )
    )
    assert result == {
        "type": "async_create_entry",
        "data": {"dashboard_path": "/lovelace/c3x2"},
    }
    saved = dashboard.async_save.await_args.args[0]
    assert saved == {
        "views": [
            {
                "type": "sections",
                "title": "C3X2",
                "path": "c3x2",
                "sections": [{"type": "grid", "cards": [CARD]}],
            }
        ]
    }
    assert repair_issues.card_setup_handled(entry)
    assert registry.delete.call_args.kwargs["issue_id"] == ISSUE_ID

    # A second run finds its card and leaves the dashboard alone.
    dashboard.async_load = AsyncMock(return_value=saved)
    dashboard.async_save.reset_mock()
    asyncio.run(created.async_step_confirm({"view_path": "c3x2"}))
    dashboard.async_save.assert_not_awaited()


@pytest.mark.parametrize("view_type", [None, "sections"])
def test_confirm_appends_to_an_existing_view_and_keeps_its_cards(flow, view_type):
    kept = {"type": "entities", "entities": ["light.kitchen"]}
    view = {"path": "home", "title": "Home"}
    if view_type:
        view |= {"type": view_type, "sections": [{"type": "grid", "cards": [kept]}]}
    else:
        view["cards"] = [kept]
    other = {"path": "other", "cards": [{"type": "markdown", "content": "Keep"}]}
    dashboard = _dashboard({"views": [view, deepcopy(other)]})
    result = asyncio.run(
        flow(_entry(), {"wall": dashboard}).async_step_confirm(
            {"dashboard_path": "wall", "view_path": "/wall/home"}
        )
    )
    assert result["data"] == {"dashboard_path": "/wall/home"}
    saved = dashboard.async_save.await_args.args[0]
    cards = saved["views"][0]["sections"][0]["cards"] if view_type else view["cards"]
    assert cards == [kept, CARD]
    assert saved["views"][1] == other


@pytest.mark.parametrize(
    ("dashboards", "user_input", "error"),
    [
        (
            {None: _dashboard({"views": []}, mode="yaml")},
            {},
            "lovelace_storage_unavailable",
        ),
        (
            {"wall": _dashboard({"views": []})},
            {"dashboard_path": "__default__"},
            "lovelace_storage_unavailable",
        ),
        ({None: _dashboard({"views": {}})}, {}, "lovelace_config_invalid"),
        ({None: _dashboard([])}, {}, "lovelace_config_invalid"),
        (
            {None: _dashboard({"views": []})},
            {"view_path": "a/b"},
            "lovelace_config_invalid",
        ),
        (
            {
                None: _dashboard(
                    {"views": [{"path": "c3x2", "type": "sections", "sections": {}}]}
                )
            },
            {},
            "lovelace_config_invalid",
        ),
    ],
)
def test_rejected_dashboards_are_never_saved(
    flow, registry, dashboards, user_input, error
):
    entry = _entry()
    result = asyncio.run(flow(entry, dashboards).async_step_confirm(user_input))
    assert result["type"] == "async_show_form"
    assert result["errors"] == {"base": error}
    for dashboard in dashboards.values():
        dashboard.async_save.assert_not_awaited()
    assert not repair_issues.card_setup_handled(entry)
    registry.delete.assert_not_called()


def test_read_failure_never_overwrites_the_dashboard(flow, registry):
    dashboard = _dashboard({"views": []})
    dashboard.async_load = AsyncMock(side_effect=OSError("read failure"))
    entry = _entry()
    result = asyncio.run(flow(entry, {None: dashboard}).async_step_confirm({}))
    assert result["errors"] == {"base": "lovelace_config_invalid"}
    dashboard.async_save.assert_not_awaited()
    assert not repair_issues.card_setup_handled(entry)


def test_missing_station_device_is_reported(flow, monkeypatch):
    dashboard = _dashboard({"views": []})
    created = flow(_entry(), {None: dashboard})
    monkeypatch.setattr(repairs, "_resolve_station_device_id", lambda *_: None)
    result = asyncio.run(created.async_step_confirm({}))
    assert result["errors"] == {"base": "station_device_missing"}
    dashboard.async_load.assert_not_awaited()


def test_identity_change_or_removal_while_loading_saves_nothing(
    flow, monkeypatch, registry
):
    entry = _entry()
    dashboard = _dashboard({"views": []})
    created = flow(entry, {None: dashboard})
    devices = iter(["device-1", "device-2"])
    monkeypatch.setattr(repairs, "_resolve_station_device_id", lambda *_: next(devices))
    result = asyncio.run(created.async_step_confirm({"view_path": "doors"}))
    assert result["type"] == "async_show_form"
    assert result["data_schema"]({})["view_path"] == "doors"
    dashboard.async_save.assert_not_awaited()

    # The entry disconnects from Home Assistant while the dashboard loads.
    monkeypatch.setattr(repairs, "_resolve_station_device_id", lambda *_: "device-1")
    lookups = iter([entry, None, None])
    created.hass.config_entries.async_get_entry = lambda _: next(lookups)
    result = asyncio.run(created.async_step_confirm({}))
    assert result == {"type": "async_abort", "reason": "entry_not_loaded"}
    dashboard.async_save.assert_not_awaited()
    assert not repair_issues.card_setup_handled(entry)
    registry.delete.assert_not_called()


@pytest.mark.parametrize(
    ("existing", "stations", "added"),
    [
        ({"type": CARD["type"], "station": "device-1"}, 2, False),
        ({"type": CARD["type"], "station": "device-2"}, 1, True),
        ({"type": CARD["type"]}, 1, False),
        ({"type": CARD["type"]}, 2, True),
        ({"type": "custom:other-card", "station": "device-1"}, 1, True),
        # A card pinned to an entrance, an entrance's or an actuator's card
        # is not the station card.
        ({"type": CARD["type"], "station": "device-1", "unit_id": "20"}, 1, True),
        (
            {"type": CARD["type"], "station": "device-1", "card_type": "actuator"},
            1,
            True,
        ),
        (
            {"type": CARD["type"], "station": "device-1", "card_type": "station"},
            1,
            False,
        ),
    ],
)
def test_existing_card_counts_only_for_its_station(flow, existing, stations, added):
    entry = _entry()
    entries = [entry, SimpleNamespace(entry_id="other")][:stations]
    view = {"path": "c3x2", "title": "C3X2", "cards": [existing]}
    dashboard = _dashboard({"views": [view]})
    asyncio.run(flow(entry, {None: dashboard}, entries).async_step_confirm({}))
    assert view["cards"] == ([existing, CARD] if added else [existing])
    assert dashboard.async_save.await_count == added


def test_ignore_marks_the_hint_handled_without_touching_dashboards(flow, registry):
    entry = _entry()
    dashboard = _dashboard({"views": []})
    result = asyncio.run(flow(entry, {None: dashboard}).async_step_ignore())
    assert result == {"type": "async_create_entry", "data": {"ignored": True}}
    dashboard.async_load.assert_not_awaited()
    dashboard.async_save.assert_not_awaited()
    assert repair_issues.card_setup_handled(entry)
    assert registry.delete.call_args.kwargs["issue_id"] == ISSUE_ID


def test_station_device_must_belong_to_the_entry(monkeypatch):
    entry = _entry()
    device = SimpleNamespace(id="device-1", disabled_by=None)
    lookup = Mock(return_value=device)
    monkeypatch.setattr(
        repairs.dr,
        "async_get",
        lambda _: SimpleNamespace(async_get_device_by_identifier=lookup),
    )
    assert repairs._resolve_station_device_id(None, entry) == "device-1"
    # Only the station device of this entry is looked up.
    assert lookup.call_args.args == ((DOMAIN, "station-1"), entry.entry_id)
    device.disabled_by = "user"
    assert repairs._resolve_station_device_id(None, entry) is None
    lookup.return_value = None
    assert repairs._resolve_station_device_id(None, entry) is None


def test_card_type_is_the_bundled_card():
    source = (ROOT / "frontend" / "c3x2-doorbell-card.js").read_text(encoding="utf-8")
    name = repairs.CARD_TYPE.removeprefix("custom:")
    assert f'customElements.define("{name}"' in source
    assert '{ name: "station", selector: { device:' in source


def test_issue_texts_match_the_flow():
    strings = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))
    english = json.loads(
        (ROOT / "translations" / "en.json").read_text(encoding="utf-8")
    )
    german = json.loads((ROOT / "translations" / "de.json").read_text(encoding="utf-8"))
    assert strings["issues"] == english["issues"]

    def keys(value):
        if not isinstance(value, dict):
            return None
        return {key: keys(item) for key, item in value.items()}

    assert keys(german["issues"]) == keys(strings["issues"])
    assert (
        "lovelace" in json.loads((ROOT / "manifest.json").read_text())["dependencies"]
    )
    for texts in (strings, german):
        flow_texts = texts["issues"]["frontend_card_setup_hint"]["fix_flow"]
        assert set(flow_texts["step"]) == {"init", "confirm"}
        assert set(flow_texts["step"]["init"]["menu_options"]) == {"confirm", "ignore"}
        assert set(flow_texts["step"]["confirm"]["data"]) == {
            "dashboard_path",
            "view_path",
            "include_unit_cards",
        }
        # The confirm form names the offer; the menu has no such placeholder.
        assert "{additional_units}" in flow_texts["step"]["confirm"]["description"]
        assert "{additional_units}" not in flow_texts["step"]["init"]["description"]
        assert set(flow_texts["error"]) == {
            "station_device_missing",
            "lovelace_config_invalid",
            "lovelace_storage_unavailable",
            "lovelace_unavailable",
        }
        assert set(flow_texts["abort"]) == {"entry_not_loaded"}
        assert "{dashboard_path}" in flow_texts["step"]["init"]["description"]


def _unit_card(device, card_type="outdoor_unit"):
    return {
        "type": CARD["type"],
        "card_type": card_type,
        "station": "device-1",
        "device_id": device,
        "grid_options": {"columns": 12},
    }


def _units_entry(units, live=True, default="20", **data):
    """An entry whose registry knows these units: {unit id: video}."""
    table = {
        unit_id: SimpleNamespace(id=unit_id, video=video)
        for unit_id, video in units.items()
    }
    entry = _entry(**data)
    entry.options = {LIVE_VIEW: live}
    entry.runtime_data = SimpleNamespace(
        units=SimpleNamespace(
            loaded=True, default_unit=default, units=table, unit=table.get
        ),
        snapshots=object(),
    )
    return entry


@pytest.fixture
def unit_devices(monkeypatch):
    """The device registry: every unit of this set has its device."""
    known = {"20", "21", "22"}

    def lookup(identifier, config_entry_id):
        domain, value = identifier
        unit_id = value.removeprefix("station-1_unit_")
        if domain != DOMAIN or unit_id not in known or config_entry_id != "entry":
            return None
        return SimpleNamespace(id=f"unit-{unit_id}", disabled_by=None)

    monkeypatch.setattr(
        card_targets.dr,
        "async_get",
        lambda _: SimpleNamespace(async_get_device_by_identifier=lookup),
    )
    return known


def test_offer_names_the_additional_entrances_with_a_device(unit_devices):
    entry = _units_entry({"20": True, "22": False, "21": None, "23": True})
    assert card_targets.additional_units(entry) == ("21", "22", "23")
    offer = card_targets.card_offer(None, entry)
    # The default unit is the station card's; a unit without a device is not offered.
    assert offer.units == (
        card_targets.UnitCard("21", "unit-21", True),
        card_targets.UnitCard("22", "unit-22", False),
    )
    assert offer.keys == ("21", "22")
    assert offer.placeholders() == {"additional_units": "2"}
    # Without the fixed unit cameras, a default unit or a loaded table: none.
    for refused in (
        _units_entry({"20": True, "21": True}, live=False),
        _units_entry({"20": True, "21": True}, default=None),
        _entry(),
    ):
        assert card_targets.card_offer(None, refused) == card_targets.CardOffer()
    unloaded = _units_entry({"20": True, "21": True})
    unloaded.runtime_data.units.loaded = False
    assert card_targets.additional_units(unloaded) == ()
    no_images = _units_entry({"20": True, "21": True})
    no_images.runtime_data.snapshots = None
    assert card_targets.additional_units(no_images) == ()


def test_marker_names_the_entrances_and_a_new_one_offers_the_hint_again(
    registry, unit_devices
):
    entry = _units_entry({"20": True, "21": True})
    hass = _hass(entry)
    repair_issues.async_sync_entry_repair_issues(hass, entry)
    registry.create.assert_called_once()
    repair_issues.mark_card_setup_handled(hass, entry, ("21",))
    marker = "frontend_card_setup_repair_version"
    assert entry.data[marker] == "entrance-camera-cards-v1:21"
    assert repair_issues.card_setup_handled(entry)
    assert repair_issues.card_setup_handled(entry, ())
    assert not repair_issues.card_setup_handled(entry, ("21", "22"))
    registry.create.reset_mock()
    repair_issues.async_sync_entry_repair_issues(hass, entry)
    registry.create.assert_not_called()

    # The station learns another entrance.
    entry.runtime_data.units.units["22"] = SimpleNamespace(id="22", video=False)
    assert not repair_issues.card_setup_handled(entry)
    repair_issues.async_sync_entry_repair_issues(hass, entry)
    registry.create.assert_called_once()
    # Handling it keeps the entrances handled before.
    repair_issues.mark_card_setup_handled(hass, entry, ("22",))
    assert entry.data[marker] == "entrance-camera-cards-v1:21,22"
    # An entrance without a device is not offered: no hint for it.
    entry.runtime_data.units.units["23"] = SimpleNamespace(id="23", video=True)
    registry.create.reset_mock()
    repair_issues.async_sync_entry_repair_issues(hass, entry)
    registry.create.assert_not_called()
    # A marker of another version does not count, whatever it names.
    entry.data = {marker: "older:21,22"}
    assert not repair_issues.card_setup_handled(entry, ("21",))


def test_confirm_offers_and_adds_the_entrance_cards(flow, registry, unit_devices):
    entry = _units_entry({"20": True, "21": True, "22": False})
    dashboard = _dashboard(None)
    created = flow(entry, {None: dashboard})
    form = asyncio.run(created.async_step_confirm())
    assert form["description_placeholders"] == {
        "dashboard_path": "/lovelace/c3x2",
        "entry_title": "Door",
        "additional_units": "2",
    }
    assert form["data_schema"]({}) == {
        "dashboard_path": "__default__",
        "view_path": "c3x2",
        "include_unit_cards": True,
    }
    result = asyncio.run(created.async_step_confirm({"view_path": "c3x2"}))
    assert result["type"] == "async_create_entry"
    saved = dashboard.async_save.await_args.args[0]
    assert saved["views"][0]["sections"][0]["cards"] == [
        CARD,
        _unit_card("unit-21"),
        _unit_card("unit-22", "audio_unit"),
    ]
    assert (
        entry.data["frontend_card_setup_repair_version"]
        == "entrance-camera-cards-v1:21,22"
    )
    assert registry.delete.call_args.kwargs["issue_id"] == ISSUE_ID

    # A second run finds its cards and leaves the dashboard alone.
    dashboard.async_load = AsyncMock(return_value=saved)
    dashboard.async_save.reset_mock()
    asyncio.run(created.async_step_confirm({"view_path": "c3x2"}))
    dashboard.async_save.assert_not_awaited()


def test_declined_entrance_cards_are_not_added_but_count_as_handled(flow, unit_devices):
    entry = _units_entry({"20": True, "21": True})
    dashboard = _dashboard(None)
    result = asyncio.run(
        flow(entry, {None: dashboard}).async_step_confirm(
            {"view_path": "c3x2", "include_unit_cards": False}
        )
    )
    assert result["type"] == "async_create_entry"
    saved = dashboard.async_save.await_args.args[0]
    assert saved["views"][0]["sections"][0]["cards"] == [CARD]
    assert repair_issues.card_setup_handled(entry, ("21",))


@pytest.mark.parametrize(
    ("existing", "added"),
    [
        (_unit_card("unit-21"), False),
        # Either unit card type shows the entrance.
        (_unit_card("unit-21", "audio_unit"), False),
        # A station card pinned to the entrance is that entrance's card.
        ({"type": CARD["type"], "station": "device-1", "unit_id": "21"}, False),
        (
            {
                "type": CARD["type"],
                "card_type": "station",
                "station": "device-1",
                "unit_id": "21",
            },
            False,
        ),
        # Another entrance's, another station's, an actuator's and a foreign
        # card do not show it; neither does a pinned card without a station.
        (_unit_card("unit-22"), True),
        (_unit_card("unit-21") | {"station": "device-2"}, True),
        (_unit_card("unit-21", "actuator"), True),
        (_unit_card("unit-21") | {"type": "custom:other-card"}, True),
        ({"type": CARD["type"], "station": "device-1", "unit_id": "22"}, True),
        ({"type": CARD["type"], "unit_id": "21"}, True),
        ({"type": CARD["type"], "station": "device-1", "unit_id": 21}, True),
    ],
)
def test_existing_entrance_card_is_not_added_twice(flow, unit_devices, existing, added):
    entry = _units_entry({"20": True, "21": True})
    view = {"path": "c3x2", "title": "C3X2", "cards": [CARD, existing]}
    dashboard = _dashboard({"views": [view]})
    asyncio.run(flow(entry, {None: dashboard}).async_step_confirm({}))
    wanted = [CARD, existing, _unit_card("unit-21")] if added else [CARD, existing]
    assert view["cards"] == wanted
    assert dashboard.async_save.await_count == added


def test_unit_card_without_station_counts_only_for_the_only_station(flow, unit_devices):
    existing = {
        "type": CARD["type"],
        "card_type": "outdoor_unit",
        "device_id": "unit-21",
    }
    for entries, added in ((1, False), (2, True)):
        entry = _units_entry({"20": True, "21": True})
        view = {"path": "c3x2", "cards": [CARD, dict(existing)]}
        dashboard = _dashboard({"views": [view]})
        others = [entry, SimpleNamespace(entry_id="other")][:entries]
        asyncio.run(flow(entry, {None: dashboard}, others).async_step_confirm({}))
        assert (len(view["cards"]) == 3) is added


def test_entrance_that_appears_or_changes_is_offered_before_anything_is_saved(
    flow, registry, unit_devices
):
    entry = _units_entry({"20": True, "21": True})
    dashboard = _dashboard({"views": []})
    created = flow(entry, {None: dashboard})
    asyncio.run(created.async_step_confirm())
    # Another entrance rings between the form and its confirmation.
    entry.runtime_data.units.units["22"] = SimpleNamespace(id="22", video=True)
    form = asyncio.run(created.async_step_confirm({"view_path": "doors"}))
    assert form["type"] == "async_show_form"
    assert form["description_placeholders"]["additional_units"] == "2"
    assert form["data_schema"]({})["view_path"] == "doors"
    dashboard.async_load.assert_not_awaited()

    # An offered entrance loses its device while the dashboard loads.
    async def load(_force):
        unit_devices.discard("21")
        return {"views": []}

    dashboard.async_load = load
    form = asyncio.run(created.async_step_confirm({"view_path": "doors"}))
    assert form["type"] == "async_show_form"
    assert form["description_placeholders"]["additional_units"] == "1"
    dashboard.async_save.assert_not_awaited()
    assert "frontend_card_setup_repair_version" not in entry.data
    registry.delete.assert_not_called()


def test_ignore_marks_the_offered_entrances_handled(flow, unit_devices):
    entry = _units_entry({"20": True, "21": True})
    asyncio.run(flow(entry, {}).async_step_ignore())
    assert (
        entry.data["frontend_card_setup_repair_version"]
        == "entrance-camera-cards-v1:21"
    )


def test_changed_units_sync_the_hint_of_their_loaded_entry(tmp_path, monkeypatch):
    from homeassistant import core
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.helpers.dispatcher import async_dispatcher_send

    async def exercise():
        hass = core.HomeAssistant(str(tmp_path))
        synced = Mock()
        monkeypatch.setattr(
            repair_issues, "async_sync_frontend_card_setup_hint_issue", synced
        )
        unload = []
        entry = _units_entry({"20": True})
        entry.state = ConfigEntryState.LOADED
        entry.async_on_unload = unload.append
        try:
            repair_issues.async_track_card_offer(hass, entry)
            # Once after setup, when the platforms registered the devices.
            synced.assert_not_called()
            await asyncio.sleep(0)
            synced.assert_called_once_with(hass, entry)
            synced.reset_mock()
            # Several changes in one loop turn are one check.
            for _ in range(3):
                async_dispatcher_send(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, "entry")
            async_dispatcher_send(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, "other")
            synced.assert_not_called()
            await asyncio.sleep(0)
            synced.assert_called_once_with(hass, entry)
            synced.reset_mock()
            # Another entry's units, an entry that unloads meanwhile and one
            # whose runtime was replaced are not checked.
            async_dispatcher_send(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, "other")
            await asyncio.sleep(0)
            async_dispatcher_send(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, "entry")
            entry.state = ConfigEntryState.NOT_LOADED
            await asyncio.sleep(0)
            entry.state = ConfigEntryState.LOADED
            async_dispatcher_send(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, "entry")
            entry.runtime_data = SimpleNamespace()
            await asyncio.sleep(0)
            synced.assert_not_called()
            for remove in unload:
                remove()
            async_dispatcher_send(hass, SIGNAL_OUTDOOR_UNITS_CHANGED, "entry")
            await asyncio.sleep(0)
            synced.assert_not_called()
        finally:
            await hass.async_stop(force=True)

    asyncio.run(exercise())


def test_flash_issue_survives_unknown_health(registry):
    entry = _entry()
    hass = _hass(entry)
    repair_issues.async_sync_flash_issue(hass, entry, "critical")
    assert registry.create.call_args.kwargs["issue_id"] == "flash_critical_entry"
    repair_issues.async_sync_flash_issue(hass, entry, None)
    registry.delete.assert_not_called()
    repair_issues.async_sync_flash_issue(hass, entry, "normal")
    registry.delete.assert_called_once_with(
        hass=hass, domain=DOMAIN, issue_id="flash_critical_entry"
    )


def test_media_failure_is_actionable_and_clears(registry):
    from custom_components.bticino_c3x2.door_stream import DoorStream, StationError

    stream = DoorStream(_hass(_entry()), _entry())
    stream.on_media_issue = repair_issues.async_sync_media_issue
    stream._session_error(StationError("station_busy"))
    registry.create.assert_not_called()
    for _ in range(2):
        stream._session_error(StationError("route_unavailable"))
    registry.create.assert_called_once()
    assert (
        registry.create.call_args.kwargs["translation_placeholders"]["reason"]
        == "route_unavailable"
    )
    stream._repair(None)
    assert registry.delete.call_args.kwargs["issue_id"] == "media_setup_entry"
