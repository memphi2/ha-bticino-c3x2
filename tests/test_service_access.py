"""Who may use the actions and the journal, and which station they reach."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized, UnknownUser
from translated import refused

from custom_components.bticino_c3x2 import (
    service_target,
    services,
    snapshots,
    visitor_journal,
)
from custom_components.bticino_c3x2.api import DOMAIN

IDENTITY = "00:11:22:33:44:55"
ENTRY = SimpleNamespace(unique_id=IDENTITY)
ENABLED = SimpleNamespace(disabled_by=None)


def user(admin=False, *policies):
    return SimpleNamespace(
        is_admin=admin,
        permissions=SimpleNamespace(
            check_entity=lambda entity, policy: policy in policies
        ),
    )


USERS = {
    "admin": user(True),
    "controls": user(False, POLICY_READ, POLICY_CONTROL),
    "watches": user(False, POLICY_READ),
}


def access(monkeypatch, camera=ENABLED):
    registry = SimpleNamespace(
        async_get_entity_id=lambda domain, platform, unique_id: "camera.entrance",
        async_get=lambda entity_id: camera,
    )
    monkeypatch.setattr(services.er, "async_get", lambda hass: registry)
    return SimpleNamespace(
        auth=SimpleNamespace(async_get_user=AsyncMock(side_effect=USERS.get))
    )


def call(user_id):
    return SimpleNamespace(context=Context(user_id=user_id), data={})


@pytest.mark.parametrize(
    ("user_id", "camera_control", "allowed"),
    [
        # An automation, an administrator, and somebody who controls the camera.
        (None, True, True),
        (None, False, True),
        ("admin", True, True),
        ("admin", False, True),
        ("controls", True, True),
        # Files and the decision that opens the door are for administrators.
        ("controls", False, False),
        # Watching is not answering.
        ("watches", True, False),
    ],
)
def test_actions_need_camera_control_and_files_an_administrator(
    monkeypatch, user_id, camera_control, allowed
):
    hass = access(monkeypatch)

    async def run():
        await services._authorize(hass, call(user_id), ENTRY, camera_control)

    if allowed:
        asyncio.run(run())
    else:
        with pytest.raises(Unauthorized):
            asyncio.run(run())


def test_a_refused_user_reaches_no_action(monkeypatch):
    action = AsyncMock()
    monkeypatch.setattr(
        services,
        "resolve_service_target",
        lambda hass, call: service_target.ServiceTarget(ENTRY, None),
    )

    async def run(hass, user_id, camera_control=True):
        await services._handle(hass, action, camera_control, call(user_id))

    with pytest.raises(UnknownUser):
        asyncio.run(run(access(monkeypatch), "gone"))
    # A camera that is gone or disabled leaves only administrators.
    for camera in (None, SimpleNamespace(disabled_by="user")):
        with pytest.raises(Unauthorized):
            asyncio.run(run(access(monkeypatch, camera), "controls"))
    with pytest.raises(Unauthorized):
        asyncio.run(run(access(monkeypatch), "controls", camera_control=False))
    action.assert_not_awaited()
    asyncio.run(run(access(monkeypatch), "controls"))
    action.assert_awaited_once()


def station_world(monkeypatch, *, state=ConfigEntryState.LOADED):
    entry = SimpleNamespace(
        entry_id="entry", domain=DOMAIN, unique_id=IDENTITY, state=state
    )
    devices = {
        "station": SimpleNamespace(
            config_entry_id="entry", identifiers={(DOMAIN, IDENTITY)}
        ),
        "unit": SimpleNamespace(
            config_entry_id="entry", identifiers={(DOMAIN, f"{IDENTITY}_unit_20")}
        ),
        "gate": SimpleNamespace(
            config_entry_id="entry", identifiers={(DOMAIN, f"{IDENTITY}_actuator_5")}
        ),
        "foreign": SimpleNamespace(config_entry_id="other", identifiers=set()),
    }
    entities = {
        "button.door": SimpleNamespace(platform=DOMAIN, device_id="unit"),
        "light.kitchen": SimpleNamespace(platform="hue", device_id="lamp"),
    }
    monkeypatch.setattr(
        service_target,
        "dr",
        SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=devices.get)),
    )
    monkeypatch.setattr(
        service_target,
        "er",
        SimpleNamespace(async_get=lambda hass: SimpleNamespace(async_get=entities.get)),
    )
    other = SimpleNamespace(entry_id="other", domain="hue")
    return SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_entry={"entry": entry, "other": other}.get,
        )
    ), entry


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({}, "entry_id_required"),
        ({"device_id": []}, "entry_id_required"),
        ({"entity_id": "none"}, "entry_id_required"),
        ({"area_id": "garden"}, "target_unsupported"),
        ({"device_id": "all"}, "target_unsupported"),
        ({"device_id": "gate"}, "target_unsupported"),
        ({"device_id": ["station", "unit"]}, "target_ambiguous"),
        ({"device_id": "missing"}, "unknown_entry"),
        ({"device_id": "foreign"}, "unknown_entry"),
        ({"entity_id": "light.kitchen"}, "unknown_entry"),
    ],
)
def test_an_unclear_target_is_refused_with_its_reason(monkeypatch, data, key):
    hass, _ = station_world(monkeypatch)
    with refused(key, ServiceValidationError):
        service_target.resolve_service_target(hass, SimpleNamespace(data=data))


def test_a_target_names_the_station_or_its_unit(monkeypatch):
    hass, entry = station_world(monkeypatch)
    resolve = service_target.resolve_service_target
    station, unit = (
        service_target.ServiceTarget(entry, None),
        service_target.ServiceTarget(entry, "20"),
    )
    assert resolve(hass, SimpleNamespace(data={"device_id": "station"})) == station
    assert resolve(hass, SimpleNamespace(data={"device_id": "unit"})) == unit
    assert resolve(hass, SimpleNamespace(data={"entity_id": "button.door"})) == unit
    hass, _ = station_world(monkeypatch, state=ConfigEntryState.SETUP_RETRY)
    with refused("entry_not_loaded", ServiceValidationError):
        resolve(hass, SimpleNamespace(data={"device_id": "unit"}))


def test_only_users_who_may_see_the_camera_follow_the_journal(monkeypatch):
    manager = SimpleNamespace(
        journal=SimpleNamespace(closed=False),
        entry=SimpleNamespace(async_on_state_change=lambda changed: Mock()),
    )
    monkeypatch.setattr(
        snapshots,
        "authorized",
        lambda hass, user, entry_id: manager if user.is_admin else None,
    )
    hass = SimpleNamespace(bus=SimpleNamespace(async_listen=lambda kind, cb: Mock()))
    message = {"id": 7, "type": f"{DOMAIN}/visitor_journal/subscribe", "entry_id": "e"}

    def connection(who):
        return SimpleNamespace(
            user=who,
            subscriptions={},
            send_error=Mock(),
            send_result=Mock(),
            send_message=Mock(),
        )

    refused_user = connection(USERS["watches"])
    visitor_journal.subscribe_journal(hass, refused_user, message)
    refused_user.send_error.assert_called_once()
    assert refused_user.send_error.call_args.args[:2] == (7, "not_found")
    refused_user.send_result.assert_not_called()
    assert not refused_user.subscriptions
    admin = connection(USERS["admin"])
    visitor_journal.subscribe_journal(hass, admin, message)
    admin.send_result.assert_called_once_with(7)
    assert 7 in admin.subscriptions


@pytest.mark.parametrize(
    ("who", "allowed"),
    [
        (USERS["admin"], True),
        (USERS["watches"], True),
        (user(False), False),
        (None, False),
    ],
)
def test_video_messages_are_for_users_who_may_see_the_camera(monkeypatch, who, allowed):
    import test_media
    from aiohttp import web

    from custom_components.bticino_c3x2 import media, media_source

    registry = SimpleNamespace(
        async_get_entity_id=lambda domain, platform, unique_id: "camera.entrance"
    )
    monkeypatch.setattr(media.er, "async_get", lambda hass: registry)
    reads = test_media._read(monkeypatch, (b"avi-bytes", "video/x-msvideo"))
    entry = test_media._fake_entry()
    entry.unique_id, entry.title = IDENTITY, "Front"
    hass = test_media._fake_hass({"entry1": entry})
    hass.config_entries.async_entries = lambda domain: [entry]
    request = test_media._request(hass, "entry1", test_media.CLIP)
    request.get = lambda key: who
    source = media_source.StationMedia(hass)
    connection = SimpleNamespace(user=who, refresh_token_id="token")

    async def run():
        with media_source.websocket_api.current_connection.set(connection):
            root = await source.async_browse_media(SimpleNamespace(identifier=""))
            listed = [child.identifier for child in root.children]
            assert ("entry1" in listed) is allowed
            assert (source._messages("entry1") is entry) is allowed
        if allowed:
            response = await media.VideoMessageMediaView().get(
                request, "entry1", test_media.CLIP
            )
            assert response.body == b"avi-bytes"
        else:
            with pytest.raises(web.HTTPNotFound):
                await media.VideoMessageMediaView().get(
                    request, "entry1", test_media.CLIP
                )
            assert reads == []

    monkeypatch.setattr(
        media_source.snapshots, "authorized", lambda hass, user, entry_id: None
    )
    asyncio.run(run())


def test_video_messages_are_not_listed_or_played_without_a_user(monkeypatch):
    import test_media

    from custom_components.bticino_c3x2 import media, media_source

    session = media_source._request_session
    entry = test_media._fake_entry()
    entry.unique_id, entry.title = IDENTITY, "Front"
    hass, _ = test_media._media_hass(monkeypatch, [entry])
    monkeypatch.setattr(media_source, "_request_session", session)
    registry = SimpleNamespace(
        async_get_entity_id=lambda domain, platform, unique_id: "camera.entrance"
    )
    monkeypatch.setattr(media.er, "async_get", lambda hass: registry)
    source = media_source.StationMedia(hass)

    async def run():
        root = await source.async_browse_media(SimpleNamespace(identifier=""))
        assert root.children == []
        assert source._messages("entry1") is None
        with media_source.websocket_api.current_connection.set(
            SimpleNamespace(user=user(False), refresh_token_id="token")
        ):
            assert source._messages("entry1") is None

    asyncio.run(run())
