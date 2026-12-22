"""The free video channel: an option that the RAM installation applies."""

import asyncio
from types import SimpleNamespace

from runtime_double import idle_runtime
from test_options import options_flow

from custom_components.bticino_c3x2 import device_installer, switch
from custom_components.bticino_c3x2.device_installer import (
    FREE_CHANNEL,
    FREE_CHANNEL_PATCH,
)
from custom_components.bticino_c3x2.door_session import LIVE_VIEW


def fields(flow):
    form = asyncio.run(flow.async_step_video_channel())
    return form["data_schema"]({})


def saved(flow, **values):
    asyncio.run(flow.async_step_video_channel(values))
    return asyncio.run(flow.async_step_done({"apply": True}))


def test_the_option_is_off_by_default_with_the_live_picture():
    flow, _entry, _hass = options_flow({LIVE_VIEW: True})
    assert fields(flow) == {FREE_CHANNEL: False}


def test_the_option_is_hidden_without_the_live_picture():
    flow, _entry, _hass = options_flow({LIVE_VIEW: False})
    assert "video_channel" not in asyncio.run(flow.async_step_video())["menu_options"]
    assert (
        asyncio.run(flow.async_step_video_channel({FREE_CHANNEL: True}))["step_id"]
        == "video"
    )
    assert not flow._changes()


def test_on_and_off_are_kept_and_applied_by_a_reload():
    flow, entry, hass = options_flow({LIVE_VIEW: True})
    saved(flow, **{FREE_CHANNEL: True})
    assert entry.options == {LIVE_VIEW: True, FREE_CHANNEL: True}
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")

    flow, entry, hass = options_flow(entry.options)
    assert fields(flow)[FREE_CHANNEL] is True
    saved(flow, **{FREE_CHANNEL: False})
    assert entry.options[FREE_CHANNEL] is False
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_a_busy_station_keeps_its_choice_until_idle():
    flow, entry, hass = options_flow({LIVE_VIEW: True})
    entry.runtime_data = idle_runtime(
        units=SimpleNamespace(current_call=None),
        door_stream=SimpleNamespace(kind="view"),
    )
    assert saved(flow, **{FREE_CHANNEL: True})["step_id"] == "retry_save"
    assert FREE_CHANNEL not in entry.options
    hass.config_entries.async_update_entry.assert_not_called()
    hass.config_entries.async_schedule_reload.assert_not_called()

    entry.runtime_data.door_stream.kind = None
    asyncio.run(flow.async_step_done({"apply": True}))
    assert entry.options[FREE_CHANNEL] is True
    hass.config_entries.async_schedule_reload.assert_called_once_with("entry")


def test_no_switch_entity_is_offered(monkeypatch):
    async def exercise():
        monkeypatch.setattr(switch, "setup_answering", lambda *args: None)
        config = SimpleNamespace(
            entry_id="entry",
            unique_id="station",
            data={},
            options={LIVE_VIEW: True, FREE_CHANNEL: True},
        )
        config.runtime_data = SimpleNamespace(door_stream=object(), snapshots=None)
        entities = []
        await switch.async_setup_entry(SimpleNamespace(), config, entities.extend)
        return entities

    assert asyncio.run(exercise()) == []
    assert not hasattr(switch, "FreeChannel")


def test_the_installer_is_asked_only_together_with_the_original_am():
    shipped = device_installer.patch_table()
    choose = device_installer.enabled_patches
    assert FREE_CHANNEL_PATCH not in choose({}, shipped)
    assert FREE_CHANNEL_PATCH not in choose({FREE_CHANNEL: False}, shipped)
    chosen = choose({FREE_CHANNEL: True}, shipped)
    assert chosen.index(FREE_CHANNEL_PATCH) > chosen.index("original-am")
    # Without the live picture there is no call adapter to set.
    assert choose({FREE_CHANNEL: True, LIVE_VIEW: False}, shipped) == ["wlan-keepalive"]
