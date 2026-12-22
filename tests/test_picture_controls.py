"""Live picture controls, from HA action to a simulated video device."""

import asyncio
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import HomeAssistantError
from translated import refused

from custom_components.bticino_c3x2 import picture_profiles, services
from custom_components.bticino_c3x2.agent_client import AgentClient, LocalSessionOwner
from custom_components.bticino_c3x2.contract_base import StationError


def test_picture_read_write_and_keep(tmp_path):
    if not shutil.which("cc"):
        pytest.skip("no C compiler")
    exe = tmp_path / "picture"
    subprocess.run(
        [
            "cc",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Wl,--wrap=open,--wrap=close,--wrap=ioctl",
            "tests/test_picture.c",
            "src/json.c",
            "-o",
            str(exe),
        ],
        cwd=Path(__file__).resolve().parents[1] / "native_agent",
        check=True,
    )
    subprocess.run([exe], check=True)


def test_service_fields_are_paired_and_on_grid():
    schemas = {}

    def register(domain, name, handler, schema, **options):
        schemas[name] = schema

    services.async_setup_services(
        SimpleNamespace(services=SimpleNamespace(async_register=register))
    )
    schema = schemas["camera_picture"]
    for fields in ({}, {"exclude": {"entity_id": "camera.entrance"}}):
        with pytest.raises(services.vol.Invalid):
            schema(fields)

    def validate(data):
        validated = schema({"entity_id": "camera.entrance", **data})
        validated.pop("entity_id")
        return validated

    assert validate({}) == {}
    assert validate({"control": "contrast", "value": 70.0})["value"] == 70
    for control, value in (
        ("hue", -128),
        ("hue", 127),
        ("sharpness", -1),
        ("sharpness", 3),
    ):
        assert validate({"control": control, "value": value})["value"] == value
    assert validate({"reset": True}) == {"reset": True}
    for data in (
        {"control": "sharpness", "value": 4},
        {"control": "hue", "value": -129},
        {"control": "hue", "value": 128},
        {"control": "sharpness", "value": 1.5},
        {"control": "hue", "value": 0, "reset": True},
        {"control": "brightness"},
        {"value": 20},
        {"control": "other", "value": 20},
        *({"control": "brightness", "value": v} for v in (False, 13, -10, 110, "10")),
    ):
        with pytest.raises(services.vol.Invalid):
            validate(data)


def test_service_stays_with_one_stream():
    async def exercise():
        client = AgentClient(None, "localhost", "test", tls=None)
        values = {"brightness": 40, "contrast": 70, "saturation": 100}
        client._expect = AsyncMock(return_value={"ok": True, **values})
        owner = LocalSessionOwner("a" * 32, "b" * 32, 3, 0)
        session = SimpleNamespace(client=client, owner=owner, active=True, tvcc=False)
        stream = SimpleNamespace(session=session, kind="view", picture_session="a" * 24)
        target = SimpleNamespace(
            unit_id=None,
            entry=SimpleNamespace(
                options={}, runtime_data=SimpleNamespace(door_stream=stream)
            ),
        )
        with pytest.raises(HomeAssistantError):
            await services._picture(None, target, picture_session="b" * 24)
        client._expect.assert_not_awaited()
        assert await services._picture(None, target) == values
        client._expect.assert_awaited_once_with(
            "POST",
            f"/local-sessions/{owner.owner_id}/picture",
            owner.scope(),
            seconds=4,
        )

        def update(entry, *, options):
            entry.options = options

        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_update_entry=update)
        )
        stream.kind = "call"
        assert (
            await services._picture(hass, target, control="contrast", value=70)
            == values
        )
        assert target.entry.options == {"picture_controls": {"contrast": 70}}
        with refused("picture_not_applied"):
            await services._picture(None, target, control="contrast", value=30)
        client._expect.return_value.update(hue=-12, sharpness=3)
        await services._picture(hass, target, control="hue", value=-12)
        assert target.entry.options["picture_controls"]["hue"] == -12
        with refused("picture_not_applied"):
            await services._picture(hass, target, reset=True)
        assert target.entry.options["picture_controls"]["hue"] == -12
        client._expect.return_value.update(
            brightness=50, contrast=50, saturation=50, sharpness=0, hue=0
        )
        await services._picture(hass, target, reset=True)
        assert not target.entry.options
        stream.picture_profile = "night"
        await services._picture(hass, target, control="contrast", value=50)
        assert target.entry.options["picture_controls_night"]["brightness"] == 50
        stream.picture_profile = "day"
        client._expect.return_value["contrast"] = 40
        await services._picture(hass, target, control="contrast", value=40)
        assert target.entry.options["picture_controls_day"]["contrast"] == 40
        night = target.entry.options["picture_controls_night"]
        # Day keeps the driver's values, to set them at its next view.
        client._expect.return_value["contrast"] = 50
        await services._picture(hass, target, reset=True)
        assert target.entry.options == {
            "picture_controls_night": night,
            "picture_controls_day": {
                "brightness": 50,
                "contrast": 50,
                "saturation": 50,
                "sharpness": 0,
                "hue": 0,
            },
        }
        # A busy station keeps its values; an unreadable answer ends the controls.
        client._expect.side_effect = StationError("media_busy")
        with refused("picture_busy"):
            await services._picture(None, target)
        client._expect.side_effect = None
        client._expect.return_value["brightness"] = True
        with refused("picture_unavailable"):
            await services._picture(None, target)
        stream.kind = "home_call"
        with refused("picture_unavailable"):
            await services._picture(None, target)

    asyncio.run(exercise())


def test_picture_panel_in_browser(tmp_path):
    browser = shutil.which("google-chrome") or shutil.which("chromium")
    if not browser:
        pytest.skip("Chrome or Chromium required")
    card = (
        Path(__file__).resolve().parents[1]
        / "custom_components/bticino_c3x2/frontend/c3x2-doorbell-card.js"
    )
    page = tmp_path / "panel.html"
    page.write_text(
        '<!doctype html><meta charset="utf-8"><body><script type="module">'
        + card.read_text()
        + """
try {
const panel = document.createElement("c3x2-picture-controls");
document.body.append(panel);
const requests = [];
const state = {brightness: 50, contrast: 60, saturation: 40};
const ha = {language:"de", async callWS(request) {
  requests.push(request);
  if (ha.fail) { const error = ha.fail; ha.fail = null; throw error; }
  const {control, value} = request.service_data;
  if (control) state[control] = value;
  if (request.service_data.reset) Object.assign(state, {brightness:50, contrast:50, saturation:50, hue:0, sharpness:0});
  return {response:state};
}};
const check = value => { if (!value) throw Error("unexpected panel state"); };
panel.configure(ha,"camera.live",null);
check(panel.hidden);
ha.states = {"camera.live":{attributes:{picture_profile:"night"}}};
panel.configure(ha,"camera.live","a".repeat(24));
check(panel.panel.querySelector("small").textContent === "Nacht");
check(!panel.hidden && panel.button.title === "Kamerabild einstellen");
panel.button.click();
await Promise.resolve();
check(panel.open && requests.length === 1 && !requests[0].service_data.control);
check(panel.inputs[3].disabled && panel.inputs[4].parentElement.hidden);
Object.assign(state, {hue:-16, sharpness:2});
const slider = panel.inputs[1];
check(slider.value === "60" && slider.step === "10" && !slider.disabled);
slider.value = "80";
slider.dispatchEvent(new Event("input"));
check(requests.length === 1);
slider.dispatchEvent(new Event("change"));
await Promise.resolve();
const write = requests[1];
check(write.domain === "bticino_c3x2" && write.service === "camera_picture");
check(write.service_data.control === "contrast" && write.service_data.value === 80);
check(write.service_data.picture_session === "a".repeat(24));
check(slider.previousElementSibling.value === "80%");
const [sharp, hue] = panel.inputs.slice(3);
check(sharp.min === "-1" && sharp.max === "3" && sharp.value === "2" && sharp.step === "1");
check(hue.value === "-16" && hue.min === "-128" && hue.max === "127" && !hue.disabled);
check(sharp.parentElement.firstElementChild.textContent === "Schärfe");
hue.value = "-65";
hue.dispatchEvent(new Event("change"));
await Promise.resolve();
check(requests[2].service_data.value === -65 && hue.previousElementSibling.value === "-65");
panel.resetButton.click();
await Promise.resolve();
check(requests[3].service_data.reset && hue.value === "0" && sharp.value === "0");
// A setting the station kept leaves the sliders; anything else ends them.
const settle = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };
ha.fail = {code:"home_assistant_error", message:"x", translation_key:"picture_not_applied"};
hue.value = "-30";
hue.dispatchEvent(new Event("change"));
await settle();
check(panel.status.textContent === "Die Station hat diese Einstellung nicht übernommen.");
check(!hue.disabled && hue.value === "0");
ha.fail = {code:"home_assistant_error", message:"x", translation_key:"picture_unavailable"};
hue.dispatchEvent(new Event("change"));
await settle();
check(panel.status.textContent === "Die Bildeinstellungen sind gerade nicht verfügbar." && hue.disabled);
panel.configure(ha,"camera.live","b".repeat(24));
check(!panel.open);
panel.configure(ha,"camera.live",null);
check(panel.hidden);
const card = document.createElement("c3x2-doorbell-card");
card.setConfig({station:"s"});
const attributes = {session:"view", picture_session:"d".repeat(24)};
card.hass = {...ha, devices:{s:{id:"s",identifiers:[["bticino_c3x2","s"]]}},
  entities:{"camera.live":{entity_id:"camera.live",platform:"bticino_c3x2",device_id:"s",translation_key:"doorbell_camera"}},
  states:{"camera.live":{state:"streaming",attributes}}};
document.body.append(card);
const video = document.createElement("video");
Object.defineProperty(video,"videoWidth",{value:640});
card._setPlayer(video);
card._live = true;
card._render();
check(!card._els.picture.hidden);
card._els.picture.button.click();
await Promise.resolve();
check(card._els.controls.hasAttribute("picture-open"));
card.setConfig({station:"s",show_picture_controls:false});
check(card._els.picture.hidden && !card._els.controls.hasAttribute("picture-open"));
document.body.dataset.result="passed";
} catch (error) { document.body.dataset.result = error.stack; }
</script>"""
    )
    result = subprocess.run(
        [
            browser,
            "--headless",
            "--disable-gpu",
            "--disable-background-networking",
            f"--user-data-dir={tmp_path / 'profile'}",
            "--dump-dom",
            page.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    assert '<body data-result="passed">' in result.stdout, result.stdout.split(
        "<body", 1
    )[1][:500]


def test_profile_uses_only_the_current_measurement():
    async def exercise():
        client = AgentClient(None, "localhost", "test", tls=None)
        owner = LocalSessionOwner("a" * 32, "b" * 32, 3, 0)
        session = SimpleNamespace(client=client, owner=owner, active=True)
        select = picture_profiles.select_profile
        with pytest.raises(ValueError):
            picture_profiles.storage_key("auto")
        assert await select(
            SimpleNamespace(active=True, owner=None), {"picture_mode": "auto"}, True
        ) == (None, None)
        auto = {"picture_mode": "auto"}
        assert await select(session, auto, False) == (None, None)
        assert await select(session, {"picture_mode": "day"}, True) == ("day", None)
        for value, expected in (
            (370000, "day"),
            (369999, "night"),
            (0, "night"),
            (1000000, "day"),
            (True, None),
            (-1, None),
            (1000001, None),
        ):
            client._expect = AsyncMock(return_value={"ok": True, "luma": value})
            assert (await select(session, auto, True))[0] == expected
        client._expect = AsyncMock(
            side_effect=[{"ok": True, "luma": None}, {"ok": True, "luma": 440000}]
        )
        assert await select(session, {**auto, "picture_threshold": 45}, True) == (
            "night",
            44,
        )
        client._expect = AsyncMock(side_effect=TimeoutError)
        assert await select(session, auto, True) == (None, None)

    asyncio.run(exercise())
