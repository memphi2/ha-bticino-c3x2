"""The dashboard card: registration in Home Assistant and its entity logic."""

import asyncio
import hashlib
import json
import re
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from custom_components.bticino_c3x2 import frontend

CARD = frontend.DIRECTORY / frontend.CARD


def test_card_is_served_and_loaded_once_and_reloaded_when_it_changes(monkeypatch):
    async def exercise():
        added, removed = [], []
        monkeypatch.setattr(
            frontend.frontend, "add_extra_js_url", lambda h, u: added.append(u)
        )
        monkeypatch.setattr(
            frontend.frontend, "remove_extra_js_url", lambda h, u: removed.append(u)
        )

        async def job(f, *a):
            return f(*a)

        hass = SimpleNamespace(
            data={},
            async_add_executor_job=job,
            http=SimpleNamespace(async_register_static_paths=AsyncMock()),
        )

        async def register(paths):
            await asyncio.sleep(0)

        hass.http.async_register_static_paths.side_effect = register
        await asyncio.gather(*(frontend.async_setup_frontend(hass) for _ in range(2)))
        (path,) = hass.http.async_register_static_paths.await_args.args[0]
        assert path.url_path == "/bticino_c3x2/frontend"
        assert added == list(frontend._resources().values()) and not removed
        assert added[0].startswith("/bticino_c3x2/frontend/c3x2-doorbell-card.js?v=")
        # The page list selector of the options form is loaded with the card.
        assert any(
            u.startswith("/bticino_c3x2/frontend/c3x2-pages.js?v=") for u in added
        )
        monkeypatch.setattr(frontend, "card_url", lambda: "/new")
        await frontend.async_setup_frontend(hass)
        assert removed == [added[0]] and added[-1] == "/new"
        hass.http.async_register_static_paths.assert_awaited_once()

    asyncio.run(exercise())


def test_the_last_station_takes_the_card_along(monkeypatch):
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    async def exercise():
        removed = []
        monkeypatch.setattr(
            frontend.frontend, "remove_extra_js_url", lambda h, u: removed.append(u)
        )
        url = frontend.card_url()
        items = [
            {"id": "a", "url": url, "type": "module"},
            {"id": "b", "url": "/local/other.js", "type": "module"},
            {"id": "c", "url": "/bticino_c3x2/frontend/c3x2-doorbell-card.js?v=old"},
        ]

        async def delete(item_id):
            items[:] = [item for item in items if item["id"] != item_id]

        resources = SimpleNamespace(
            async_get_info=AsyncMock(),
            async_items=lambda: list(items),
            async_delete_item=delete,
        )
        hass = SimpleNamespace(
            data={
                LOVELACE_DATA: SimpleNamespace(resources=resources),
                frontend.LOADED: url,
                frontend.SELECTOR: "/pages",
                frontend.SERVED: True,
            }
        )
        await frontend.async_remove_frontend(hass)
        assert removed == [url, "/pages"] and frontend.LOADED not in hass.data
        assert [item["id"] for item in items] == ["b"]
        # The path stays served for a station added again.
        assert hass.data[frontend.SERVED]
        # A failed read of the resources deletes nothing.
        items.append({"id": "d", "url": url})
        resources.async_get_info.side_effect = OSError
        await frontend.async_remove_frontend(hass)
        assert [item["id"] for item in items] == ["b", "d"]

    asyncio.run(exercise())


def test_failed_resource_read_does_not_replace_storage():
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    resources = SimpleNamespace(
        async_get_info=AsyncMock(side_effect=OSError),
        async_items=list,
        async_create_item=AsyncMock(),
    )
    hass = SimpleNamespace(data={LOVELACE_DATA: SimpleNamespace(resources=resources)})
    asyncio.run(frontend._async_ensure_lovelace_resource(hass, frontend.card_url()))
    resources.async_create_item.assert_not_awaited()


def test_picture_frame_has_the_station_picture_shape_until_a_stream_measures_one():
    fallbacks = re.findall(r"var\(--c3x2-picture-ratio, ([^)]*)\)", CARD.read_text())
    assert fallbacks and set(fallbacks) == {"720 / 576"}


SCRIPT = """
globalThis.HTMLElement = class {};
const elements = new Map();
globalThis.customElements = { get: (name) => elements.get(name), define: (name, value) => elements.set(name, value) };
globalThis.window = {};
const { eventRows, sessionPanel, resolve, ringAge, autoView, viewModel, C3X2MediaHistory, C3X2StreamSnapshots, C3X2EventHistory,
  historyItems, stationUnits, pinnedUnit, unitOwns, editorSchema, editorConfig } = await import(process.argv[2]);
const hass = JSON.parse(process.argv[3]);
const now = Date.parse("2026-12-09T12:00:30Z");
{
  const log = {state: "ok", attributes: {}};
  const events = Array(28).fill({
    at: new Date(now).toISOString(), entity_id:"event.gate_door", event_type:"opened", source:"bus", call_id:"e-1"});
  // Each row is worded by the entity that reported it; one that is gone leaves the raw values.
  const worded = { language:"en", states: {"event.gate_door": {attributes: {friendly_name:"Gate Door"}}},
    formatEntityAttributeValue: (_,key,value) => key + ":" + value };
  const rows = eventRows(worded, log, events);
  if (rows.length !== 25 || rows[0][1] !== "Gate Door · event_type:opened" || rows[0][2] !== "source:bus") throw Error("event history");
  const raw = eventRows({ ...worded, states: {} }, log, [
    { at: new Date(now).toISOString(), entity_id:"event.gone", event_type:"answered", unit_name:"Gate", source:"app", attribution:"inferred" },
    { at: new Date(now).toISOString(), entity_id:"event.gone", event_type:"ended", duration_ms: 12400 },
    { at: new Date(now).toISOString(), entity_id:"event.gone", event_type:"ring", unit_name:"Gate" }]);
  if (raw[0][1] !== "answered" || raw[0][2] !== "Gate · app · inferred" || raw[1][2] !== "12 s" || raw[2][2] !== "") throw Error("event details");
  if (eventRows(hass, { ...log, state:"unavailable" }, events).length) throw Error("offline event history");
  if (ringAge({states: {light:log}}, ["light"], now) !== Infinity) throw Error("false ring");
  if (editorConfig({}, {show_event_history:true}).show_event_history !== true ||
      "show_event_history" in editorConfig({}, {show_event_history:false})) throw Error("event history option");
}
{
  // The list comes only from a subscription, while a card shows it. One that
  // ended is asked for again only once the entity's state changed.
  const subscribed = [], dropped = [], changes = [];
  let deliver;
  const connection = { subscribeMessage(callback, message) {
    subscribed.push(message);
    deliver = callback;
    return Promise.resolve(() => dropped.push(message.entity_id));
  } };
  const log = new C3X2EventHistory(() => changes.push(log.events.length));
  const state = { state: "2026-12-09T12:00:29Z", attributes: {} };
  const shown = { connection, states: { "event.history": state } };
  log.configure(shown, "event.history");
  log.configure(shown, "event.history");
  await null;
  deliver({ events: Array(30).fill({ event_type: "door_unlock_started" }) });
  if (subscribed.length !== 1 || subscribed[0].type !== "bticino_c3x2/events/subscribe"
    || subscribed[0].entity_id !== "event.history" || log.events.length !== 25 || log.version !== 1) throw Error("event subscription");
  deliver({ closed: true });
  log.configure(shown, "event.history");
  if (subscribed.length !== 1 || log.events.length || dropped.length !== 1 || changes.join() !== "25,0") throw Error("closed subscription");
  shown.states = { "event.history": { ...state } };
  log.configure(shown, "event.history");
  await null;
  log.configure(shown, null);
  if (subscribed.length !== 2 || dropped.length !== 2) throw Error("hidden list");
  log.configure({ connection, states: { "event.history": { state: "unavailable" } } }, "event.history");
  const refusing = { connection: { subscribeMessage: () => Promise.reject(new Error("not_found")) }, states: shown.states };
  log.configure(refusing, "event.history");
  await null; await null;
  log.configure(refusing, "event.history");
  if (subscribed.length !== 2 || log.active) throw Error("refused subscription");
}
const prototype = elements.get("c3x2-doorbell-card").prototype;
{
  const calls = [];
  const node = {};
  const sample = new Map([["v", {id:"v",type:"inbound-rtp",kind:"video",framesPerSecond:25,
    packetsLost:3,jitter:0.005,framesDecoded:100,framesDropped:2}]]);
  const card = Object.assign(Object.create(prototype), {
    isConnected: true, _busy: new Set(), _render() {}, _config: {}, _els: {stats:node},
    _hass: {language:"en",callService:async (...args)=>calls.push(args)},
    _stream: {pc:{getStats:async ()=>sample}},
  });
  card._stats();
  if (!node.hidden) throw Error("statistics default");
  card._config.show_webrtc_stats=true;
  card._stats(); await null;
  if (node.hidden || !node.textContent.includes("25.0 fps Lost 3 Jitter 5.0 ms Decoded 100 Dropped 2")) throw Error("statistics");
  card._stream=null; card._stats();
  if (!node.hidden || card._sampling) throw Error("stats teardown");
  await card._press("button.lock","active");
  await card._press("button.lock");
  if (calls.length!==2 || calls[0][1]!=="unlock_call" || calls[0][2].call_id!=="active" ||
      calls[0][3].entity_id!=="button.lock" || calls[1][1]!=="press") throw Error("call unlock");
}
const element = () => ({ setAttribute() {} });
const configured = [], previewed = [], rung = [];
const controls = Object.assign(Object.create(prototype), {
  _config: {}, _hass: hass, isConnected: true, _busy: new Set(),
  _deviceKey: JSON.stringify([["door", "button.lock"], ["light", "button.light"]]),
  _els: {
    title: element(), secondary: element(), empty: element(), snapshot: element(),
    action: element(), actionIcon: element(), homeCall: element(), homeCallIcon: element(),
    mic: element(), micIcon: element(), devices: { children: [] },
    audio: element(), dialog: element(), card: element(), media: element(),
    replies: { ...element(), replaceChildren() {} },
    controls: { configure(config) { configured.push(config); } },
  },
  style: { setProperty() {}, removeProperty() {} }, shadowRoot: {},
  _snapshots: { update(state) { previewed.push(state); }, suspend() {} },
  _ringback: { start() { rung.push(true); }, stop() { rung.push(false); } },
  _snapshotUrl: "",
});
{
  const data = structuredClone(hass);
  data.language = "de";
  const config = { station: "s1", card_type: "diagnostics" };
  const schema = editorSchema(data, config).map(field => field.name).join();
  if (schema !== "card_type,station,title") throw Error("diagnostics editor");
  for (const [device, state] of [["s1", "outdoor_call"], ["s2", "home_call"]]) {
    const id = "sensor.session_" + device;
    data.entities[id] = { entity_id:id, platform:"bticino_c3x2", translation_key:"active_session", device_id:device };
    data.states[id] = { state, attributes:{ recipient:"app", phase:"ringing", scs_codes:[1,2,4] } };
  }
  // Home Assistant's words for the sensor, as the integration's German
  // translation has them: a name or value without one fails the test.
  const words = JSON.parse(process.argv[4]);
  const attribute = key => {
    if (!words.state_attributes[key]) throw Error("no attribute name: " + key);
    return words.state_attributes[key];
  };
  const word = (table, value, what) => {
    if (!(value in table)) throw Error(`no ${what}: ${value}`);
    return table[value];
  };
  data.formatEntityState = (sensor, value = sensor.state) => word(words.state, value, "state");
  data.formatEntityAttributeName = (sensor, key) => attribute(key).name;
  data.formatEntityAttributeValue = (sensor, key, value) => attribute(key).state
    ? word(attribute(key).state, value, key) : typeof value === "number" ? new Intl.NumberFormat("de").format(value) : String(value);
  data.localize = key => ({ "ui.common.yes": "Ja", "ui.common.no": "Nein" })[key];
  const panel = () => sessionPanel(data,config);
  if (panel().status !== "Außenruf · Klingelt" || panel().rows.some(([key]) => key === "Angenommen von")) throw Error("assignment is not pickup");
  const session = data.states["sensor.session_s1"];
  Object.assign(session.attributes, {phase:"answered",answer_source:"display",ha_picture_received:true,first_picture_ms:1250,
    session_duration:0,session_origin:"entrance",active_camera:"263",scs_state:6,scs_context:"communication",
    answer_evidence:"inferred",display_busy:false,last_media_event:"webrtc_sdp",intercom_kind:"general",
    intercom_direction:"incoming",intercom_peer:"15",last_session_error:"station_busy",last_error_stage:"send_offer"});
  const rows = Object.fromEntries(panel().rows);
  if (rows["Angenommen von"] !== "Stationsdisplay (Abgeleitet)" || rows["Zeit bis zum ersten Bild (ms)"] !== "1.250"
    || rows["Verlauf der Buszustände"] !== "1 → 2 → 4" || rows["Bild in Home Assistant empfangen"] !== "Ja") throw Error("diagnostic rows");
  if (rows["Beobachtete Sitzungsdauer (s)"] !== "0" || rows.Sitzungsquelle !== "Außenstation" || rows.Kameraadresse !== "263"
    || rows["SCS-Sitzungscode"] !== "6 · Gespräch" || rows["Display besetzt"] !== "Nein" || rows.Rufart !== "Sammelruf · Eingehend"
    || rows.Gegenstelle !== "15" || rows["Letztes Medienereignis"] !== "Medienbeschreibung") throw Error("missing session attributes");
  if (rows["Letzter Sitzungsfehler"] !== words.state_attributes.last_session_error.state.station_busy
    || rows["Letzter fehlgeschlagener Schritt"] !== "Angebot senden") throw Error("session error");
  session.last_updated = new Date(Date.now() - 15000).toISOString();
  if (Object.fromEntries(panel().rows)["Beobachtete Sitzungsdauer (s)"] !== "15") throw Error("local session clock");
  session.attributes.previous_session = { kind:"home_call", end:"expired", answer:"ha", duration_ms:1500,
    first_picture_ms:900, error:"native_home_channel_rejected" };
  if (Object.fromEntries(panel().rows)["Vorherige Sitzung"] !== "Anruf zur Innenstation · 1,5 s · Home Assistant · "
    + "Beobachtung abgelaufen · Zeit bis zum ersten Bild (ms) 900 · "
    + words.state_attributes.last_session_error.state.native_home_channel_rejected) throw Error("previous session");
  for (const language of ["de", "en"]) {
    data.language = language;
    const labels = elements.get("c3x2-doorbell-card").text(data);
    for (const {value:card_type} of editorSchema(data,config)[0].selector.select.options) {
      for (const field of editorSchema(data, {station:"s1", card_type})) {
        if (!labels[field.name] || field.selector.select?.options.some(option => !option.label)) throw Error(field.name);
      }
    }
  }
  session.state = "unavailable";
  if (panel().rows.length) throw Error("stale diagnostics");
  delete data.states["sensor.session_s1"];
  data.language = "de";
  if (panel().status !== "Diagnosesensor fehlt") throw Error("missing sensor");
  config.station = "gone";
  if (panel().rows.length) throw Error("foreign station");
}
globalThis.RTCPeerConnection = class {};
{
  const group = structuredClone(hass);
  for (const [id, key] of [["button.general", "general_call"], ["button.pager", "pager_call"], ["button.end", "hangup"]]) {
    group.entities[id] = { entity_id: id, platform: "bticino_c3x2", translation_key: "intercom_" + key, device_id: "s1" };
    group.states[id] = { state: "unknown", attributes: { friendly_name: key } };
  }
  const card = Object.assign(Object.create(prototype), {
    _hass: group, _config: { card_type: "intercom", device_id: "s1" },
    _els: controls._els, _busy: new Set(), _deviceButtons(buttons) { this.list = buttons; }
  });
  const render = () => card._renderActuator(resolve(group, "s1"), { hang_up: "End", intercom_call: "Call" });
  render();
  if (card.list.map(([kind]) => kind).sort().join() !== "general,pager") throw Error("missing broadcast");
  group.states["button.pager"].attributes.calling = true;
  render();
  if (card._equipment !== "button.end" || card.list.length || card._els.action.disabled) throw Error("missing hangup");
  for (const card_type of ["intercom", "actuator"]) {
    card._config = {card_type};
    render();
    if (card.list.length || card._equipment) throw Error("actions without a selected device");
  }
}
controls._render();
const homeUnavailable = [controls._els.homeCall.hidden, controls._els.homeCall.disabled];
hass.entities["sensor.problem"] = { entity_id: "sensor.problem", platform: "bticino_c3x2",
  translation_key: "active_session", device_id: "s1" };
hass.states["sensor.problem"] = { state: "idle", attributes:{last_session_error:"timeout"} };
hass.formatEntityAttributeValue = (sensor) => sensor.attributes.last_session_error === "udp_bind_failed" ? "UDP unavailable" : "old";
controls._render();
controls._beginMedia();
controls._error = "No picture";
controls._render();
const mediaErrors = [controls._els.secondary.textContent];
hass.states["sensor.problem"] = { state: "idle", attributes:{last_session_error:"udp_bind_failed"} };
controls._render();
mediaErrors.push(controls._els.secondary.textContent);
controls._error = null;
delete hass.entities["sensor.problem"];
delete hass.states["sensor.problem"];
delete hass.formatEntityAttributeValue;
hass.states["camera.live"].attributes.home_call_available = true;
controls._render();
const homeReady = [controls._els.homeCall.hidden, controls._els.homeCall.disabled];
// "doorbell_call" has no button for the indoor station; "home_call" has
// nothing else: no picture, no door action, no door or light.
controls._config = { mode: "doorbell_call" };
controls._render();
const doorOnly = [controls._els.homeCall.hidden, controls._els.action.hidden, controls._els.media.hidden];
controls._config = { mode: "home_call" };
controls._deviceKey = "[]";
controls._render();
const homeOnly = [controls._els.homeCall.hidden, controls._els.action.hidden, controls._els.media.hidden,
  controls._els.title.textContent, controls.getCardSize()];
// The ringback sounds only for the card that calls, until somebody answers.
controls._talk = { homeCall: true };
controls._render();
const dialling = rung.at(-1);
hass.states["camera.live"].attributes.session = "home_call";
controls._render();
const calling = rung.at(-1);
hass.states["camera.live"].attributes.answered = true;
controls._render();
const answeredCall = rung.at(-1);
// Hanging up a home call reaches HA also while it rings and has no leg yet;
// other calls close only a leg they have.
const hungUp = [];
const ownHass = controls._hass;
controls._hass = { callWS: (msg) => { hungUp.push(msg); return Promise.resolve({}); } };
const shut = () => ({ close() {} });
// A late reply to a call hung up already releases it again: sent once only.
const ringingCall = { pc: shut(), homeCall: true, id: null, entry: "entry" };
controls._release(ringingCall);
controls._release(ringingCall);
controls._release({ pc: shut(), homeCall: true, id: "leg", entry: "entry" });
controls._release({ pc: shut(), homeCall: false, id: "leg", entry: "entry" });
controls._release({ pc: shut(), homeCall: false, id: null, entry: "entry" });
controls._hass = ownHass;
delete hass.states["camera.live"].attributes.answered;
delete hass.states["camera.live"].attributes.session;
controls._talk = null;
controls._session = null;
controls._config = {};
controls._deviceKey = JSON.stringify([["door", "button.lock"], ["light", "button.light"]]);
delete hass.states["camera.live"].attributes.home_call_available;

// Several outdoor units, as the C300X card has them: each has its fixed
// camera, a card can be pinned to one, and a unit's card keeps quiet while
// another unit is on.
const multi = structuredClone(hass);
multi.devices.u1.name = "Front door";
multi.devices.s1.primary_config_entry = "entry";
multi.devices.u2 = { id: "u2", identifiers: [["bticino_c3x2", "u2"]], via_device_id: "s1", name: "Garden" };
const add = (id, device, key, attributes) => {
  multi.entities[id] = { platform: "bticino_c3x2", device_id: device, translation_key: key, entity_id: id };
  multi.states[id] = { state: "idle", attributes };
};
add("camera.unit1", "u1", "unit_camera", { unit_id: "20", video: true, on_demand_supported: true });
add("camera.unit2", "u2", "unit_camera", { unit_id: "21", video: false });
add("camera.bad", "u2", "unit_camera", { unit_id: "2 1" });
add("button.lock2", "u2", "door", {});
add("camera.extra", "u2", "tvcc_camera", { unit_id: "30", source_type: "tvcc" });
const many = resolve(multi, "s1");
if (many.cameras[0]?.camera !== "camera.extra" || many.units.some(u => u.camera === "camera.extra")) throw Error("camera type");
const names = (config) => editorSchema(multi, config).map((field) => field.name);
const options = (config, name) => editorSchema(multi, config)
  .find((field) => field.name === name).selector.select.options.map((option) => option.value);
const units = {
  list: stationUnits(multi, many).map((u) => [u.unit, u.name, u.video, u.viewable]),
  pinned: [
    pinnedUnit(multi, many, { card_type: "outdoor_unit", device_id: "u2" })?.unit,
    pinnedUnit(multi, many, { unit_id: "20" })?.unit,
    pinnedUnit(multi, many, { unit_id: "99" }),
    pinnedUnit(multi, many, {}),
    pinnedUnit(multi, many, { card_type: "actuator", unit_id: "20" }),
  ],
  owns: [
    unitOwns({ unit: "21" }, { call_id: "c", call_unit: "21", call_attribution: "caller_frame", default_unit: "20" }),
    unitOwns({ unit: "20" }, { call_id: "c", call_unit: "21", call_attribution: "caller_frame", default_unit: "20" }),
    unitOwns({ unit: "20" }, { default_unit: "20" }),
    unitOwns({ unit: "21" }, { default_unit: "20" }),
    unitOwns({ unit: "20" }, { call_id: "c", call_unit: null, default_unit: "20" }),
    // A guessed default unit and a call to the indoor station are nobody's.
    unitOwns({ unit: "20" }, { call_id: "c", call_unit: "20", call_attribution: "default_fallback" }),
    unitOwns({ unit: "20" }, { session: "home_call", default_unit: "20" }),
    // A view names the unit it shows.
    unitOwns({ unit: "21" }, { session: "view", view_unit: "21", default_unit: "20" }),
    unitOwns({ unit: "20" }, { session: "view", view_unit: "21", default_unit: "20" }),
  ],
  fields: {
    station: names({}), doorOnly: names({ mode: "doorbell_call" }), pinned: names({ unit_id: "20" }),
    unit: names({ card_type: "outdoor_unit" }), audio: names({ card_type: "audio_unit" }),
    actuator: names({ card_type: "actuator" }),
  },
  choices: {
    pin: options({}, "unit_id"), unit: options({ card_type: "outdoor_unit" }, "device_id"),
    audio: options({ card_type: "audio_unit" }, "device_id"),
    actuator: options({ card_type: "actuator" }, "device_id").sort(),
    doors: options({}, "door_unlock_entity"),
  },
  changed: [
    editorConfig({ type: "t", station: "s1", mode: "home_call", title: "x" }, { card_type: "outdoor_unit" }),
    editorConfig({ type: "t" }, { card_type: "station", mode: "doorbell_call", ringback_tone: true,
      show_door_unlock: true, show_stair_light: false, title: "" }),
    editorConfig({ type: "t", unit_id: "20", door_unlock_entity: "button.lock" }, { unit_id: "21" }),
    editorConfig({ type: "t", station: "s1", unit_id: "20", stair_light_entity: "button.light" },
      { station: "s2", unit_id: "20", stair_light_entity: "button.light" }),
  ],
};
controls._hass = multi;
controls._config = { card_type: "outdoor_unit", device_id: "u2" };
controls._deviceKey = JSON.stringify([["door", "button.lock2"]]);
controls._render();
units.audioCard = [controls._els.media.hidden, controls._els.homeCall.hidden, controls._els.action.disabled,
  controls._els.title.textContent];
controls._config = {};
controls._deviceKey = JSON.stringify([["door", "button.lock"], ["door", "button.lock2"], ["light", "button.light"]]);
controls._render();
units.stationIdle = previewed.at(-1).scope;
// A card that only calls the indoor station loads no saved images.
const stationButtons = controls._deviceKey;
controls._config = { mode: "home_call" };
controls._deviceKey = "[]";
controls._render();
units.homeCallPreview = [previewed.at(-1).scope, previewed.at(-1).stationPreview, configured.at(-1).enabled];
controls._config = {};
controls._deviceKey = stationButtons;
// While the picture of a view runs its still is hidden and none is loaded;
// before the first picture one is, if the card has none to show.
{
  const before = previewed.length;
  multi.states["camera.live"].attributes.session = "view";
  Object.assign(controls, { _live: true, _player: { videoWidth: 640, volume: 1, muted: true }, _play() {} });
  controls._render();
  const running = previewed.length - before;
  controls._player.videoWidth = 0;
  controls._snapshotUrl = "blob:still";
  controls._render();
  const kept = previewed.length - before;
  controls._snapshotUrl = "";
  controls._render();
  units.livePreview = [running, kept, previewed.length - before];
  delete multi.states["camera.live"].attributes.session;
  Object.assign(controls, { _live: false, _player: null });
  delete controls._play;
}
Object.assign(multi.states["camera.live"].attributes, { call_id: "c", call_kind: "ring",
  call_attribution: "caller_frame", call_unit: "21" });
// The station's card then offers the door of the unit that rings.
controls._deviceKey = JSON.stringify([["door", "button.lock2"], ["light", "button.light"]]);
controls._render();
units.stationRing = [previewed.at(-1).scope, configured.at(-1).busy];
for (const key of ["call_id", "call_kind", "call_attribution", "call_unit"]) {
  delete multi.states["camera.live"].attributes[key];
}
controls._config = { unit_id: "20" };
controls._deviceKey = JSON.stringify([["door", "button.lock"]]);
multi.states["camera.live"].attributes.default_unit = "20";
controls._render();
units.pinnedCard = [controls._els.media.hidden, controls._els.action.disabled, controls._els.title.textContent,
  previewed.at(-1).scope, previewed.at(-1).stationPreview];
// A unit that is not the default starts its own view, as on the C300X card.
multi.states["camera.live"].attributes.default_unit = "21";
controls._config = { card_type: "outdoor_unit", device_id: "u1" };
controls._render();
units.otherUnit = controls._els.action.disabled;
// It opens its own camera, also while it rings; the station card the station's.
const connected = [];
const opener = Object.assign(Object.create(prototype), {
  _hass: multi, _found: resolve(multi, "s1"), _render() {}, _setPlayer() {},
  async _connect(entity) { connected.push(entity); },
});
globalThis.document = { createElement: () => ({}) };
opener._config = { card_type: "outdoor_unit", device_id: "u1" };
await opener._open(false);
opener._live = false;
multi.states["camera.live"].attributes.call_id = "c";
await opener._open(false);
delete multi.states["camera.live"].attributes.call_id;
opener._live = false;
opener._config = {};
await opener._open(false);
delete globalThis.document;
units.connected = connected;
multi.states["camera.live"].attributes.default_unit = "20";
controls._config = { unit_id: "20" };
// A ring at the other unit leaves the pinned card alone.
Object.assign(multi.states["camera.live"].attributes, { session: "call", call_id: "c", call_unit: "21",
  call_attribution: "caller_frame" });
controls._render();
units.foreign = [controls._els.action.disabled, controls._session];
controls._config = { card_type: "actuator", device_id: "u2" };
controls._deviceKey = JSON.stringify([["door", "button.lock2"]]);
controls._render();
units.actuator = [controls._els.media.hidden, controls._els.action.hidden, controls._els.title.textContent, controls.getCardSize()];
// The station card's chosen door: shown while unit 21 rings, as it is that
// unit's door; while idle too, although unit 20 is the default; not while
// unit 20 rings, and no other door stands in for it (as on the C300X card).
const chosenDoor = (key) => {
  controls._deviceKey = JSON.stringify(key);
  try { controls._render(); return controls._deviceKey === JSON.stringify(key); } catch { return false; }
};
controls._config = { door_unlock_entity: "button.lock2" };
delete multi.states["camera.live"].attributes.session;
controls._session = null;
multi.states["camera.live"].attributes.call_kind = "ring";
units.chosenDoor = [chosenDoor([["door", "button.lock2"], ["light", "button.light"]])];
for (const key of ["call_id", "call_kind", "call_attribution", "call_unit"]) {
  delete multi.states["camera.live"].attributes[key];
}
units.chosenDoor.push(chosenDoor([["door", "button.lock2"], ["light", "button.light"]]));
Object.assign(multi.states["camera.live"].attributes, { call_id: "c", call_kind: "ring",
  call_attribution: "caller_frame", call_unit: "20" });
units.chosenDoor.push(chosenDoor([["light", "button.light"]]));
// Nor while a ring has not named its unit yet.
Object.assign(multi.states["camera.live"].attributes, { call_attribution: "pending", call_unit: null });
units.chosenDoor.push(chosenDoor([["light", "button.light"]]));
for (const key of ["call_id", "call_kind", "call_attribution", "call_unit"]) {
  delete multi.states["camera.live"].attributes[key];
}
// A chosen door or light that is gone, renamed or removed, shows none.
controls._config = { door_unlock_entity: "button.renamed" };
units.chosenDoor.push(chosenDoor([["light", "button.light"]]));
controls._config = { stair_light_entity: "button.renamed" };
units.chosenDoor.push(chosenDoor([["door", "button.lock"]]));
// A unit's card whose chosen door is another unit's shows none either.
controls._config = { card_type: "outdoor_unit", device_id: "u1", door_unlock_entity: "button.lock2" };
units.chosenDoor.push(chosenDoor([]));
// An explicit light belongs to this entrance. A missing target must never
// substitute the station's other light.
controls._config = { card_type: "outdoor_unit", device_id: "u1" };
multi.states["camera.unit1"].attributes.stair_light_address = "175#3";
multi.states["button.light"].attributes.scs_address = "175#3";
units.assignedLight = [chosenDoor([["door", "button.lock"], ["light", "button.light"]])];
multi.states["button.light"].attributes.scs_address = "175";
units.assignedLight.push(chosenDoor([["door", "button.lock"]]));
controls._config = {};
multi.states["camera.unit1"].attributes.stair_light_address = null;
units.assignedLight.push(chosenDoor([["door", "button.lock"]]));
delete multi.states["camera.unit1"].attributes.stair_light_address;
delete multi.states["button.light"].attributes.scs_address;
// The station card is named after its camera, with the calling unit's name
// while it rings (as on the C300X card), never after another device.
multi.states["camera.live"].attributes.friendly_name = "Doorbell";
controls._config = {};
controls._deviceKey = JSON.stringify([["door", "button.lock"], ["light", "button.light"]]);
controls._render();
units.titles = [controls._els.title.textContent];
Object.assign(multi.states["camera.live"].attributes, { call_id: "c", call_kind: "ring",
  call_attribution: "caller_frame", call_unit: "21", call_state: "ringing", call_unit_name: "Garden" });
controls._deviceKey = JSON.stringify([["door", "button.lock2"], ["light", "button.light"]]);
controls._render();
units.titles.push(controls._els.title.textContent);
for (const key of ["call_id", "call_kind", "call_attribution", "call_unit", "call_state", "call_unit_name",
  "friendly_name"]) {
  delete multi.states["camera.live"].attributes[key];
}
// A card whose camera or entrance the station no longer has says which.
const template = controls._els;
let released = 0;
controls._snapshots.dispose = () => { released++; };
controls._ringback.dispose = () => {};
const rebuild = { _els: template, _ringback: controls._ringback, _snapshots: controls._snapshots };
controls._build = () => { Object.assign(controls, rebuild); };
for (const card_type of ["camera", "outdoor_unit"]) {
  controls._config = { card_type, device_id: "gone" };
  controls._deviceKey = "[]";
  controls._render();
  units.titles.push(controls._els.title.textContent);
}
if (released !== 1 || controls._deviceKey !== "[]" || controls._equipment || !controls._els.action.disabled)
  throw Error("missing target retained actions");
controls._hass = hass;
controls._config = {};
controls._session = null;
controls._els.action.hidden = controls._els.media.hidden = false;
controls._deviceKey = JSON.stringify([["door", "button.lock"], ["light", "button.light"]]);

const commands = [];
let confirmEnd;
const card = Object.assign(Object.create(prototype), {
  _model: { action: "end_call" },
  _found: { station: { id: "s1", primary_config_entry: "entry" } },
  _renderedOfferId: "ring-1",
  _view: Symbol(),
  _hass: { callWS: (msg) => { commands.push(msg); return new Promise((ok) => { confirmEnd = ok; }); } },
  _render() {},
  _close() { this.closed = true; },
});
const ending = card._act();
await card._act();
card._renderedOfferId = undefined;
confirmEnd();
await ending;
const closed = card.closed;
card.closed = false;
card._renderedOfferId = "ring-2";
const previous = card._act();
card._renderedOfferId = "ring-3";
card._view = Symbol();
confirmEnd();
await previous;

globalThis.document = { createElement: () => ({}) };
const view = Object.assign(Object.create(prototype), {
  _found: { live: "camera.live" }, _hass: hass, _render() {},
  _setPlayer(player) { this._player = player; },
});
const pending = [];
view._connect = () => new Promise((ok, fail) => pending.push(fail));
const firstView = view._open(false);
view._close();
const secondView = view._open(false);
const shown = view._player;
pending[0](new Error("late"));
await firstView;
// The failure of a view already closed leaves its successor alone.
const survived = view._live && view._player === shown && view._error === null;
pending[1](new Error("refused"));
await secondView;

// The saved media as on the C300X card: the newest image is the still, read
// with the user's login and shown only when it is the one the camera names;
// the archive lists the entrance's images and steps over the one shown.
const freed = [];
globalThis.URL = { createObjectURL: (blob) => `blob:${blob.size}`, revokeObjectURL: (url) => freed.push(url) };
const fetched = [];
const id = (letter) => letter.repeat(64);
const far = Date.now() / 1000 + 86400;
const items = [
  { id: id("b"), kind: "image", at: 200, expires_at: far, revision: "r2" },
  { id: id("a"), kind: "image", at: 100, expires_at: far, revision: "r1" },
  { id: "short", kind: "image", at: 150, expires_at: far, revision: "bad" },
];
const mixed = Array.from({length: 2000}, (_, i) => ({
  ...items[0], kind: i % 2 ? "video" : "image", id: i.toString(16).padStart(64, "0")
}));
if (historyItems({items: mixed}).length !== 2000) throw Error("mixed archive lost");
let oversizedArchive = false;
try { historyItems({items: [...mixed, items[0]]}); } catch (e) { oversizedArchive = e.message === "items"; }
if (!oversizedArchive) throw Error("missing archive bound");
const bytes = { latest: "22", [id("b")]: "22", [id("a")]: "1" };
const archive = { fetchWithAuth: async (path) => {
  fetched.push(path);
  const [route, query] = path.split("?");
  if (route.endsWith("/media-history/entry")) {
    return new Response(JSON.stringify({ items, scope: { unit_id: query.split("=")[1] } }),
      { headers: { "Content-Type": "application/json" } });
  }
  const name = route.split("/").pop();
  return new Response(bytes[name] || "", { status: name in bytes ? 200 : 404, headers: {
    "Content-Type": "image/jpeg", "X-Bticino-Snapshot-Id": "c3x2-2.jpg" } });
} };
const settle = () => new Promise((done) => setTimeout(done, 20));
const previews = [];
const stills = new C3X2StreamSnapshots({
  getHass: () => archive, showPreview: (url, at) => previews.push([url, at]),
});
const camera = { stream_snapshots: true, snapshot_latest: "c3x2-2.jpg",
  snapshot_captured_at: Date.now() / 1000 - 60, snapshot_retention_days: 14 };
stills.update({ entryId: "entry", scope: { unit_id: "20" }, stationPreview: true, attributes: camera });
await settle();
const poster = previews.at(-1)[0];
// An image other than the one the camera names is not shown.
stills.update({ entryId: "entry", scope: { unit_id: "20" }, stationPreview: true,
  attributes: { ...camera, snapshot_latest: "c3x2-3.jpg" } });
await settle();
const outdated = previews.at(-1)[0];
const history = new C3X2MediaHistory();
history.configure({ hass: archive, entryId: "entry", scope: { unit_id: "20" }, connected: true, stillAt: 200 });
await history.step(1);
const older = [history.selected.id === id("a"), history.url, history.items.length];
await history.step(1);
const end = [history.selected.id === id("a"), history.error];
await history.step(-1);
const back = history.selected;
// Leaving releases what was shown and ends the timers of expiry.
history.deactivate();
stills.dispose();
// A card taken off the page keeps a loaded still; one still loading is
// given up and loaded again when the card is shown again.
const kept = [], keptShown = [];
const keeper = { fetchWithAuth: async (path) => {
  kept.push(path);
  return new Response("22", { headers: { "Content-Type": "image/jpeg", "X-Bticino-Snapshot-Id": "c3x2-2.jpg" } });
} };
const still = new C3X2StreamSnapshots({ getHass: () => keeper, showPreview: (url) => keptShown.push(url) });
const newest = { entryId: "entry", scope: null, stationPreview: true, attributes: camera };
still.update(newest);
still.suspend();
await settle();
still.update(newest);
await settle();
still.suspend();
still.update(newest);
await settle();
const detached = [kept.length, still.url, keptShown.at(-1)];
const revoke = URL.revokeObjectURL;
URL.revokeObjectURL = () => {};
still.dispose();
URL.revokeObjectURL = revoke;
// Another entrance's list is refused, and so is a foreign scope.
const refused = [scopeOf({ source_id: "x" }), scopeOf({ unit_id: "20", more: "1" }), scopeOf({ unit_id: "20" }),
  scopeOf({ station: "all" }), scopeOf({ station: "20" })];
// The phone's Answer link of a ring that is over: the idle card of another
// unit uses it up, so that it cannot answer the unit's next ring.
const blobURL = globalThis.URL;
globalThis.URL = (await import("node:url")).URL;
const at = (query) => { globalThis.location = { href: `http://ha/door${query}`, search: query }; };
globalThis.history = { state: null, replaceState(_s, _t, url) {
  at(url.includes("?") ? url.slice(url.indexOf("?")) : ""); } };
at("?c3x2_ring_answer=camera.live");
multi.states["camera.live"].attributes.default_unit = "20";
for (const key of ["session", "call_id", "call_unit", "call_attribution", "offer_id"]) {
  delete multi.states["camera.live"].attributes[key];
}
const shownHass = controls._hass;
controls._hass = multi;
controls._config = { unit_id: "21" };
controls._deviceKey = JSON.stringify([["door", "button.lock2"]]);
controls._session = null;
controls._render();
units.staleLink = location.search;
// While another unit rings, its link stays for that unit's card.
at("?c3x2_ring_answer=camera.live");
Object.assign(multi.states["camera.live"].attributes, { session: "call", call_id: "c3", call_unit: "20",
  call_attribution: "caller_frame" });
controls._render();
units.otherRingLink = location.search;
for (const key of ["session", "call_id", "call_unit", "call_attribution"]) {
  delete multi.states["camera.live"].attributes[key];
}
delete globalThis.location;
delete globalThis.history;
globalThis.URL = blobURL;
controls._hass = shownHass;
function scopeOf(scope) {
  const other = new C3X2MediaHistory();
  other.configure({ hass: archive, entryId: "entry", scope, connected: true });
  const active = other.active === true;
  other.deactivate();
  return active;
}

console.log(JSON.stringify({
  saved: { poster, outdated, older, end, back, refused, fetched, freed, detached },
  bar: [configured[0], previewed[0]],
  modes: { doorOnly, homeOnly, dialling, calling, answeredCall, hungUp },
  units,
  first: resolve(hass, undefined),
  second: resolve(hass, "s2"),
  unknown: resolve(hass, "gone").station ?? null,
  none: resolve({ devices: {}, entities: {}, states: {} }, undefined).station ?? null,
  age: ringAge(hass, ["event.ring", "event.caller"], now),
  never: ringAge(hass, ["event.unknown", "event.missing"], now) === Infinity,
  auto: [
    autoView({ live: false, auto: false, ringing: true, session: "call", was: null }),
    autoView({ live: false, auto: false, ringing: true, session: "call", was: "call" }),
    autoView({ live: false, auto: false, ringing: true, session: null, was: null }),
    autoView({ live: false, auto: false, ringing: false, session: "view", was: null }),
    autoView({ live: true, auto: true, ringing: true, session: "call", was: "call" }),
    autoView({ live: true, auto: true, ringing: true, session: null, was: "call" }),
    autoView({ live: true, auto: true, ringing: false, session: null, was: null }),
    autoView({ live: true, auto: false, ringing: false, session: null, was: "call" }),
    autoView({ live: true, auto: false, ringing: false, session: "view", was: null }),
  ],
  models: [
    { available: true, live: false, ringing: true, session: "waiting", answered: false, canTalk: true },
    { available: true, live: false, ringing: true, session: "call", answered: false, canTalk: true },
    { available: true, live: false, ringing: false, session: null, answered: false, canTalk: true },
    { available: false, live: false, ringing: false, session: null, answered: false, canTalk: true },
    { available: true, live: true, ringing: false, session: "view", answered: false, canTalk: true },
    { available: true, live: true, ringing: true, session: "call", answered: false, canTalk: true },
    { available: true, live: true, ringing: true, session: "call", answered: true, canTalk: true },
    { available: true, live: true, ringing: true, session: "call", answered: false, canTalk: false },
    { available: true, live: false, ringing: true, session: null, answered: false, canTalk: true },
    { available: true, live: true, ringing: true, session: "waiting", answered: false, canTalk: true },
    { available: true, live: true, ringing: true, session: "call", answered: false, canTalk: false },
  ].map((m) => { const v = viewModel(m); return [v.action, v.status, v.icon]; }),
  end: { commands, closed, replacementClosed: card.closed },
  home: { homeUnavailable, homeReady }, mediaErrors,
  players: [survived, view._live, view._player, view._error],
  cards: window.customCards.map((c) => c.type),
}));
"""


def _device(ident, via=None, domain="bticino_c3x2"):
    return {"id": ident, "identifiers": [[domain, ident]], "via_device_id": via}


def _entity(device, key=None, platform="bticino_c3x2"):
    return {"platform": platform, "device_id": device, "translation_key": key}


def _state(state="idle"):
    return {"state": state, "attributes": {}}


@pytest.mark.skipif(not shutil.which("node"), reason="install node for the card test")
def test_card_groups_entities_by_station_and_recognises_a_ring(tmp_path):
    hass = {
        "devices": {
            "s1": _device("s1"),
            "u1": _device("u1", "s1"),
            "s2": _device("s2"),
            "x": _device("x", domain="other"),
        },
        "entities": {
            "camera.live": _entity("s1", "doorbell_camera"),
            "camera.clip": _entity("s1", "recording"),
            "event.ring": _entity("s1", "ring"),
            "event.floor": _entity("s1", "floor_bell"),
            # A unit's call outcome is no source of the station's history.
            "event.history": _entity("u1", "call_outcome"),
            # A unit's door, a lock module's button and a light, by their keys.
            "button.lock": _entity("u1", "door"),
            "button.light": _entity("s1", "staircase_light"),
            "button.other": _entity("s2", "open_door"),
            "button.gone": _entity("s1", "door"),
            "button.foreign": _entity("s1", "door", platform="other"),
        },
        "states": {
            "camera.live": _state(),
            "camera.clip": _state(),
            "event.ring": {
                "state": "2026-12-09T12:00:10Z",
                "attributes": {"event_type": "ring"},
            },
            "event.caller": _state("2026-12-09T12:00:10Z"),
            "event.unknown": _state("unknown"),
            "event.floor": _state("2026-12-09T12:00:29Z"),
            "event.history": _state("2026-12-09T12:00:29Z"),
            "button.lock": _state("x"),
            "button.light": _state("x"),
            "button.other": _state("x"),
            "button.foreign": _state("x"),
        },
    }
    for entity_id, entry in hass["entities"].items():
        entry["entity_id"] = entity_id
    script = tmp_path / "check.mjs"
    script.write_text(SCRIPT)
    module = tmp_path / "card.mjs"
    module.write_text(CARD.read_text())
    words = json.loads((frontend.DIRECTORY.parent / "translations/de.json").read_text())
    out = subprocess.run(
        [
            "node",
            str(script),
            str(module),
            json.dumps(hass),
            json.dumps(words["entity"]["sensor"]["active_session"]),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    result = json.loads(out.stdout)
    first = result["first"]
    assert first["station"]["id"] == "s1"
    assert first["live"] == "camera.live" and "ring" not in first
    saved = result["saved"]
    assert saved["poster"] == "blob:2" and saved["outdated"] == ""
    # Browsing steps over the image shown as the still and ends at the oldest.
    assert saved["older"] == [True, "blob:1", 2]
    assert saved["end"] == [True, ""] and saved["back"] is None
    # The station card may ask for every entrance's images.
    assert saved["refused"] == [False, False, True, True, False]
    assert saved["fetched"] == [
        "/api/bticino_c3x2/snapshots/entry/latest",
        "/api/bticino_c3x2/snapshots/entry/latest",
        "/api/bticino_c3x2/media-history/entry?unit_id=20",
        "/api/bticino_c3x2/media-history/entry/" + "a" * 64 + "?unit_id=20",
        "/api/bticino_c3x2/media-history/entry?unit_id=20",
        "/api/bticino_c3x2/media-history/entry?unit_id=20",
    ]
    assert saved["freed"] == ["blob:2", "blob:1"]
    assert saved["detached"] == [2, "blob:2", "blob:2"]
    units = result["units"]
    # A unit camera with a malformed id is not offered.
    assert units["list"] == [
        ["20", "Front door", True, True],
        ["21", "Garden", False, False],
    ]
    assert units["pinned"] == ["21", "20", None, None, None]
    # A call names its unit; without one the default unit owns the view.
    assert units["owns"] == [True, False, True, False, False, False, False, True, False]
    fields = units["fields"]
    assert fields["station"] == [
        "card_type",
        "station",
        "mode",
        "title",
        "unit_id",
        "show_door_unlock",
        "show_stair_light",
        "show_event_history",
        "show_media_history",
        "show_picture_controls",
        "show_webrtc_stats",
        "quick_replies",
        "door_unlock_entity",
        "ringback_tone",
        "ringback_volume",
    ]
    assert "ringback_tone" not in fields["doorOnly"] and "mode" in fields["doorOnly"]
    assert fields["pinned"] == [
        "card_type",
        "station",
        "title",
        "unit_id",
        "show_door_unlock",
        "show_media_history",
        "show_picture_controls",
        "show_webrtc_stats",
        "quick_replies",
    ]
    assert fields["unit"] == [
        "card_type",
        "station",
        "device_id",
        "title",
        "show_door_unlock",
        "show_media_history",
        "show_picture_controls",
        "show_webrtc_stats",
        "quick_replies",
    ]
    assert fields["audio"] == [
        f
        for f in fields["unit"]
        if f not in ("show_media_history", "show_picture_controls", "show_webrtc_stats")
    ]
    assert fields["actuator"] == ["card_type", "device_id", "title"]
    assert units["choices"] == {
        "pin": ["20", "21"],
        "unit": ["u1"],
        # An accessory card names no station: it offers the devices of all.
        "audio": ["u2"],
        "actuator": ["s1", "s2", "u1", "u2"],
        "doors": ["button.lock", "button.lock2"],
    }
    assert units["changed"] == [
        {"type": "t", "card_type": "outdoor_unit", "station": "s1"},
        {"type": "t", "mode": "doorbell_call", "show_stair_light": False},
        {"type": "t", "unit_id": "21"},
        # Another station has other entrances and lights.
        {"type": "t", "station": "s2"},
    ]
    # Idle, the station's card browses every entrance; a ring narrows it.
    assert units["stationIdle"] == {"station": "all"}
    assert units["homeCallPreview"] == [None, False, False]
    assert units["livePreview"] == [0, 0, 1]
    assert units["stationRing"] == [{"unit_id": "21"}, True]
    # No camera: no picture; not the default unit: no view to start.
    assert units["audioCard"] == [True, True, True, "Garden"]
    assert units["pinnedCard"] == [False, False, "Front door", {"unit_id": "20"}, False]
    assert units["foreign"] == [True, None]
    assert units["staleLink"] == ""
    assert units["otherRingLink"] == "?c3x2_ring_answer=camera.live"
    assert units["otherUnit"] is False
    assert units["connected"] == ["camera.unit1", "camera.unit1", "camera.live"]
    assert units["actuator"] == [True, True, "Garden", 2]
    assert units["chosenDoor"] == [True] * 7
    assert units["assignedLight"] == [True] * 3
    assert units["titles"] == [
        "Doorbell",
        "Doorbell · Garden",
        "Device not found",
        "Entrance not found",
    ]
    modes = result["modes"]
    assert modes["doorOnly"] == [True, False, False]
    assert modes["homeOnly"] == [False, True, True, "C3X2 Home Call", 2]
    # Not before the station reports the call ringing.
    assert modes["dialling"] is False
    assert modes["calling"] is True and modes["answeredCall"] is False
    assert modes["hungUp"] == [
        {"type": "bticino_c3x2/talk/home_end", "entry_id": "entry"},
        {"type": "bticino_c3x2/talk/home_end", "entry_id": "entry"},
        {"type": "bticino_c3x2/talk/close", "entry_id": "entry", "leg": "leg"},
    ]
    # Without the camera naming its entrance there is nothing to browse.
    bar, preview = result["bar"]
    assert (bar["enabled"], bar["busy"], bar["live"], bar["still"]) == (
        False,
        False,
        False,
        False,
    )
    assert preview["scope"] is None and preview["stationPreview"] is True
    # The floor bell is not an entrance ring; foreign and vanished entities stay out.
    assert first["historyEvent"] == "event.ring"
    assert sorted(first["events"]) == ["event.ring"]
    assert first["locks"] == ["button.lock"] and first["lights"] == ["button.light"]
    second = result["second"]
    assert second["station"]["id"] == "s2" and second["locks"] == ["button.other"]
    assert second["live"] is None and second["events"] == []
    # A card of a station that is gone finds none, never another one.
    assert result["unknown"] is None and result["none"] is None
    assert result["age"] == 20000 and result["never"] is True
    # A ring's video opens once and closes with the call; a view the user opened,
    # a ring without video and a closed card after the user's choice are left alone.
    assert result["auto"] == [
        "open",
        None,
        None,
        None,
        None,
        "close",
        "close",
        None,
        None,
    ]
    assert result["models"] == [
        ["unavailable", "ringing", "mdi:phone-off"],
        ["answer", "ringing", "mdi:phone-in-talk"],
        ["stream", "idle", "mdi:play"],
        ["unavailable", "unavailable", "mdi:phone-off"],
        ["close", "live", "mdi:phone-hangup"],
        ["answer", "ringing", "mdi:phone-in-talk"],
        ["end_call", "connected", "mdi:phone-hangup"],
        # Without the talk key the button only closes the picture.
        ["close", "ringing", "mdi:phone-hangup"],
        # A ring without the call's video is never answered blindly.
        ["stream", "ringing", "mdi:play"],
        ["close", "ringing", "mdi:phone-hangup"],
        ["close", "ringing", "mdi:phone-hangup"],
    ]
    assert result["end"] == {
        "commands": [
            {"type": "bticino_c3x2/talk/end", "entry_id": "entry", "offer_id": offer}
            for offer in ("ring-1", "ring-2")
        ],
        "closed": True,
        "replacementClosed": False,
    }
    assert result["home"] == {
        "homeUnavailable": [False, True],
        "homeReady": [False, False],
    }
    assert result["mediaErrors"] == ["No picture", "UDP unavailable"]
    assert result["players"] == [True, False, None, "No picture"]
    assert result["cards"] == ["c3x2-doorbell-card"]


QUIET_SCRIPT = """
import assert from "node:assert/strict";
globalThis.HTMLElement = class {};
const elements = new Map();
globalThis.customElements = { get: (name) => elements.get(name), define: (name, value) => elements.set(name, value) };
globalThis.window = {};
const listeners = new Map();
globalThis.document = {
  hidden: false,
  createElement: () => ({}),
  addEventListener: (type, fn) => listeners.set(type, fn),
  removeEventListener: (type, fn) => { if (listeners.get(type) === fn) listeners.delete(type); },
};
const { autoView, C3X2HassChanges } = await import(process.argv[2]);
const prototype = elements.get("c3x2-doorbell-card").prototype;
const camera = Object.assign(Object.create(prototype), {
  _els: { dialog: { open: true }, card: { requestFullscreen() {}, ownerDocument: document } },
});
document.defaultView = window;
assert.equal(camera._showFullscreenButton(false), true);
for (const app of [{externalAppV2: {}}, {externalApp: {}}, {webkit: {messageHandlers: {getExternalAuth: {}}}}]) {
  document.defaultView = app;
  assert.equal(camera._showFullscreenButton(false), false);
  assert.equal(camera._showFullscreenButton(true), true);
}
document.defaultView = window;
camera._els.dialog.open = false;
assert.equal(camera._showFullscreenButton(false), false);
const own = (key) => ({ platform: "bticino_c3x2", device_id: "s1", translation_key: key });
const base = {
  language: "en", locale: {}, user: {},
  devices: { s1: { id: "s1", identifiers: [["bticino_c3x2", "s1"]], via_device_id: null, primary_config_entry: "entry" } },
  entities: { "camera.live": { ...own("doorbell_camera"), entity_id: "camera.live" },
    "sensor.other": { platform: "other", entity_id: "sensor.other" } },
  states: { "camera.live": { state: "idle", attributes: {} }, "sensor.other": { state: "1" } },
};
const withState = (hass, id, state) => ({ ...hass, states: { ...hass.states, [id]: state } });

// A hidden page opens nothing; the station still closes what it ended.
const auto = [
  autoView({ live: false, auto: false, ringing: true, session: "call", was: null, hidden: true }),
  autoView({ live: false, auto: false, ringing: true, session: "call", was: null, hidden: false }),
  autoView({ live: true, auto: true, ringing: false, session: null, was: "call", hidden: true }),
];

const both = { ...base,
  devices: { ...base.devices, s2: { ...base.devices.s1, id: "s2" } },
  entities: { ...base.entities, "camera.other": { ...own("doorbell_camera"), device_id: "s2", entity_id: "camera.other" } },
};
const local = new C3X2HassChanges(true);
const conf = () => [{ station: "s1" }];
local.relevant(null, both, conf);
if (local.relevant(both, withState(both, "camera.other", {state:"idle"}), conf)) throw Error("foreign station rendered");
const reassigned = { ...both, devices: { ...both.devices, s2: { ...both.devices.s2, via_device_id: "s1" } } };
local.relevant(both, reassigned, conf);
if (!local.relevant(reassigned, withState(reassigned, "camera.other", {state:"idle"}), conf)) throw Error("child lost");

// The filter as on the C300X card.
const filter = new C3X2HassChanges();
const config = { door_unlock_entity: "button.door" };
const first = filter.relevant(undefined, base, () => [config]);
const filtered = {
  first,
  other: filter.relevant(base, withState(base, "sensor.other", { state: "2" }), () => [config]),
  own: filter.relevant(base, withState(base, "camera.live", { state: "streaming", attributes: {} }), () => [config]),
  named: filter.relevant(base, withState(base, "button.door", { state: "x" }), () => [config]),
  language: filter.relevant(base, { ...base, language: "de", states: { ...base.states } }, () => [config]),
  user: filter.relevant(base, { ...base, user: {}, states: { ...base.states } }, () => [config]),
  same: filter.relevant(base, base, () => [config]),
};

const diagnostic = {
  ...base, entities: {...base.entities,
    "sensor.cpu": {...own("device_cpu"), entity_id:"sensor.cpu"},
    "sensor.session": {...own("active_session"), entity_id:"sensor.session"}},
};
const editor = Object.assign(Object.create(elements.get("c3x2-doorbell-card-editor").prototype),
  { _form: {}, _config: {}, count: 0, _render() { this.count++; } });
editor.hass = diagnostic;
const cpu = withState(diagnostic, "sensor.cpu", {state:"12"});
editor.hass = cpu;
if (editor.count !== 1 || editor._form.hass !== cpu) throw Error("unrelated metric rebuilt the form");
editor.hass = withState(cpu, "camera.live", {state:"streaming"});
if (editor.count !== 2) throw Error("camera change lost");
const scoped = new C3X2HassChanges();
scoped.relevant(null, diagnostic, () => []);
if (scoped.relevant(diagnostic, cpu, () => [])) throw Error("unrelated metric rendered");
if (!scoped.relevant(cpu, withState(cpu, "sensor.session", {state:"view"}), () => [])) throw Error("session change lost");

// The card renders only when Home Assistant changed something it reads.
let renders = 0;
const card = Object.assign(Object.create(prototype), { _render() { renders += 1; } });
card.setConfig({});
for (const invalid of [null, [], {station: false}, {mode: "bad"}, {card_type:"unknown"},
    {unit_id: "bad"}, {show_door_unlock:"false"}, {ringback_volume:-1}, {quick_replies:[null]}]) {
  let error;
  try { card.setConfig(invalid); } catch (e) { error = e; }
  if (!(error instanceof Error) || card._config.mode !== "auto") throw Error("invalid config");
}
if (!window.customCards[0].documentationURL?.endsWith("#doorbell-card")) throw Error("documentation");
renders = 0;
card.hass = base;
const afterFirst = renders;
let current = withState(base, "sensor.other", { state: "3" });
card.hass = current;
const afterOther = renders;
current = withState(current, "camera.live", { state: "idle", attributes: { session: "call" } });
card.hass = current;
const afterOwn = renders;
current = { ...current, locale: { language: "de" }, states: { ...current.states } };
card.hass = current;
const afterLocale = renders;
const rendering = [afterFirst, afterOther, afterOwn, afterLocale];

// Hiding the page ends a picture nobody watches, never a conversation, and
// the listener goes with the card.
const closes = [];
const watcher = Object.assign(Object.create(prototype), {
  _render() {}, _close() { closes.push(this._session); this._live = false; },
});
watcher.connectedCallback();
const registered = listeners.get("visibilitychange") === watcher._onVisibility;
watcher._live = true; watcher._session = "call";
document.hidden = true;
listeners.get("visibilitychange")();
const ringClosed = [closes.length, watcher._live, watcher._deferredRing];
watcher._live = true; watcher._session = "call"; watcher._talk = { id: "leg" };
listeners.get("visibilitychange")();
const talkKept = [closes.length, watcher._live];
watcher._talk = null; watcher._stream = { mic: {} }; watcher._session = "view";
listeners.get("visibilitychange")();
const micKept = [closes.length, watcher._live];
watcher._stream = null;
listeners.get("visibilitychange")();
const viewClosed = [closes.length, watcher._live, watcher._deferredRing];
document.hidden = false;
watcher._render = () => {};
watcher._setPlayer = () => {}; watcher._disconnect = () => {}; watcher._stopTalk = () => {};
watcher._fullscreenExit = () => {}; watcher.style = { removeProperty() {} };
watcher.disconnectedCallback();
const removed = !listeners.has("visibilitychange");

// A ring while the page is hidden opens its view once the page shows again.
const element = () => ({ setAttribute() {} });
const opened = [];
const ring = withState(base, "camera.live", { state: "idle", attributes: { session: "call" } });
const viewer = Object.assign(Object.create(prototype), {
  _config: {}, _hass: ring, isConnected: true, _busy: new Set(), _deviceKey: "[]",
  _els: {
    title: element(), secondary: element(), empty: element(), snapshot: element(),
    action: element(), actionIcon: element(), homeCall: element(), homeCallIcon: element(),
    mic: element(), micIcon: element(), devices: { children: [] },
    audio: element(), dialog: element(), card: element(), media: element(),
    replies: { ...element(), replaceChildren() {} },
    controls: { configure() {} },
  },
  style: { setProperty() {}, removeProperty() {} }, shadowRoot: {},
  _snapshots: { update() {} }, _ringback: { start() {}, stop() {} }, _snapshotUrl: "",
  _open(automatic) { opened.push(automatic); },
});
document.hidden = true;
viewer._render();
viewer._render();
const whileHidden = [opened.length, viewer._deferredRing];
document.hidden = false;
viewer._render();
const shown = [...opened];
viewer._render();
const once = opened.length;
// Leaving the dashboard during the ring and coming back opens it again.
Object.assign(viewer, { _setPlayer() {}, _disconnect() {}, _stopTalk() {}, _fullscreenExit() {},
  _snapshots: { update() {}, suspend() {} }, _ringback: { start() {}, stop() {}, dispose() {} } });
viewer.isConnected = false;
viewer.disconnectedCallback();
await null;
viewer.isConnected = true;
viewer._render();
const returned = opened.length;
// A call picked up in the card: a move in one step leaves it alone; a card
// attached again joins it once more, and not a later call.
const joined = [];
let stopped = 0;
const picked = { session: "call", answered: true, local_pickup: true, offer_id: "o1" };
viewer._hass = withState(base, "camera.live", { state: "idle", attributes: picked });
Object.assign(viewer, {
  _talk: { offerId: "o1" }, _stopTalk() { stopped++; this._talk = null; },
  _startTalk(offerId) { joined.push(offerId); this._talk = { offerId }; },
});
viewer.isConnected = true;
viewer.disconnectedCallback();
// Taken out and put back in the same step, as a dashboard rebuilding its
// columns does.
viewer.isConnected = false;
viewer.disconnectedCallback();
viewer.isConnected = true;
await null;
const moved = [stopped, !!viewer._talk];
viewer.isConnected = false;
viewer.disconnectedCallback();
await null;
viewer.isConnected = true;
viewer._render();
viewer._render();
viewer._stopTalk();
viewer._rejoin = "o1";
viewer._hass = withState(base, "camera.live", { state: "idle", attributes: { ...picked, offer_id: "o2" } });
viewer._render();
const rejoined = { moved, joined: [...joined] };
// A lost picture leaves the sound of the call alone.
viewer._hass = withState(base, "camera.live", { state: "idle", attributes: picked });
viewer._talk = { offerId: "o1" };
Object.assign(viewer, { _setPlayer() {}, _disconnect() {} });
viewer._close();
rejoined.keptByClose = !!viewer._talk;
viewer._talk = null;
// After a reload the tab remembers the call it picked up: one card of the
// page joins it once; the memory goes with the call.
const tab = new Map([["c3x2_answered_call:camera.live", "o1"]]);
globalThis.sessionStorage = {
  getItem: (key) => tab.get(key) ?? null, setItem: (key, value) => tab.set(key, value),
  removeItem: (key) => tab.delete(key),
};
joined.length = 0;
// Another unit's card on the page leaves the memory alone.
const ownConfig = viewer._config;
viewer._config = { card_type: "outdoor_unit", unit_id: "21" };
viewer._hass = withState(base, "camera.live", {
  state: "idle", attributes: { ...picked, call_unit: "20", call_attribution: "caller_frame" },
});
viewer._render();
const keptByOther = tab.size;
viewer._config = ownConfig;
// Before the station confirms the pickup the memory stays.
viewer._hass = withState(base, "camera.live", { state: "idle", attributes: { ...picked, answered: false, local_pickup: false } });
viewer._render();
const keptUnconfirmed = tab.size;
viewer._hass = withState(base, "camera.live", { state: "idle", attributes: picked });
viewer._render();
viewer._stopTalk();
viewer._render();
const other = Object.assign(Object.create(prototype), viewer, { _talk: null, _rejoin: null });
other._render();
viewer._hass = withState(base, "camera.live", { state: "idle", attributes: {} });
viewer._render();
rejoined.reloaded = [keptByOther, keptUnconfirmed, [...joined], tab.size];
delete globalThis.sessionStorage;

console.log(JSON.stringify({
  auto, filtered, rendering, registered, ringClosed, talkKept, micKept, viewClosed, removed,
  whileHidden, shown, once, returned, rejoined,
}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="install node for the card test")
def test_card_stays_quiet_while_hidden_and_for_foreign_states(tmp_path):
    script = tmp_path / "quiet.mjs"
    script.write_text(QUIET_SCRIPT)
    module = tmp_path / "card.mjs"
    module.write_text(CARD.read_text())
    out = subprocess.run(
        ["node", str(script), str(module)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    result = json.loads(out.stdout)
    assert result["auto"] == [None, "open", "close"]
    assert result["filtered"] == {
        "first": True,
        # Another integration's entity is not read by the card.
        "other": False,
        "own": True,
        # An entity the configuration names is read as well.
        "named": True,
        "language": True,
        "user": True,
        "same": True,
    }
    # First object, foreign state skipped, own state and locale rendered.
    assert result["rendering"] == [1, 1, 2, 3]
    assert result["registered"] is True
    assert result["ringClosed"] == [1, False, True]
    # An answered call and a view somebody talks into go on while hidden.
    assert result["talkKept"] == [1, True]
    assert result["micKept"] == [1, True]
    assert result["viewClosed"] == [2, False, False]
    assert result["removed"] is True
    assert result["whileHidden"] == [0, True]
    assert result["shown"] == [True]
    assert result["once"] == 1
    assert result["returned"] == 2
    assert result["rejoined"] == {
        "moved": [0, True],
        "joined": ["o1"],
        "keptByClose": True,
        "reloaded": [1, 1, ["o1"], 0],
    }


CALL_SCRIPT = """
import assert from "node:assert";
globalThis.HTMLElement = class {};
globalThis.window = { customCards: [] };
const defined = new Map();
globalThis.customElements = { get: (n) => defined.get(n), define: (n, c) => defined.set(n, c) };
globalThis.document = { hidden: false, createElement: () => ({}), addEventListener() {}, removeEventListener() {} };
await import(process.argv[2]);
const proto = defined.get("c3x2-doorbell-card").prototype;

// A lost connection never sends the offer of a view again.
globalThis.RTCPeerConnection = class {
  addTransceiver() { return { sender: {} }; }
  createOffer() { return { type: "offer", sdp: "v=0" }; }
  setLocalDescription(value) { this.localDescription = value; }
};
globalThis.MediaStream = class {};
const subscribed = [];
await Object.assign(Object.create(proto), { _hass: {
  callWS: async () => ({}),
  connection: { subscribeMessage: async (...args) => { subscribed.push(args); return () => {}; } },
} })._connect("camera.live", {});
assert.equal(subscribed[0][1].type, "camera/webrtc/offer");
assert.deepEqual(subscribed[0][2], { resubscribe: false });

const own = (device, key, id) => ({ platform: "bticino_c3x2", device_id: device, translation_key: key, entity_id: id });
const device = (id, via) => ({ id, identifiers: [["bticino_c3x2", id]], via_device_id: via, primary_config_entry: "entry" });
const element = () => ({ setAttribute() {} });
const render = (attributes, { config = {}, video = true, age = 5000 } = {}) => {
  const opened = [];
  let wanted = null;
  let binding = {};
  const unit = (id) => ({ state: "idle", attributes: { unit_id: id, unit_address: id } });
  const card = Object.assign(Object.create(proto), {
    _config: config, isConnected: true, _busy: new Set(),
    _hass: {
      language: "en", locale: {}, user: {},
      devices: { s1: device("s1", null), u20: device("u20", "s1"), u21: device("u21", "s1") },
      entities: {
        "camera.live": own("s1", "doorbell_camera", "camera.live"),
        "event.ring": own("s1", "ring", "event.ring"),
        "camera.u20": own("u20", "unit_camera", "camera.u20"),
        "camera.u21": own("u21", "unit_camera", "camera.u21"),
        "button.d20": own("u20", "door", "button.d20"),
        "button.d21": own("u21", "door", "button.d21"),
      },
      states: {
        "camera.live": { state: "idle", attributes: { default_unit: "20", ...attributes } },
        "event.ring": { state: new Date(Date.now() - age).toISOString(), attributes: {event_type:"ring"} },
        "camera.u20": unit("20"), "camera.u21": { ...unit("21"), attributes: { ...unit("21").attributes, video } },
        "button.d20": { state: "x", attributes: {} }, "button.d21": { state: "x", attributes: {} },
      },
    },
    _els: {
      title: element(), secondary: element(), empty: element(), snapshot: element(),
      action: element(), actionIcon: element(), homeCall: element(), homeCallIcon: element(),
      mic: element(), micIcon: element(), devices: { children: [] },
      audio: element(), dialog: element(), card: element(), media: element(),
      replies: { ...element(), replaceChildren() {} }, controls: { configure() {} },
    },
    style: { setProperty() {}, removeProperty() {} }, shadowRoot: {},
    _snapshots: { update() {} }, _ringback: { start() {}, stop() {} }, _snapshotUrl: "",
    _open() { opened.push(true); },
    _deviceButtons(value, _text, call, bound) {
      wanted = value;
      binding = Object.fromEntries((value || []).filter(([kind]) => kind === "door")
        .map(([, id]) => [id, bound?.has(id) ? call : null]));
    },
  });
  card._render();
  clearTimeout(card._timer);
  return { opened: opened.length, status: card._model?.status, binding,
    doors: (wanted || []).filter(([kind]) => kind === "door").map(([, id]) => id) };
};
const ring = { call_id: "c1", call_kind: "ring", call_state: "ringing" };
const named = { ...ring, call_attribution: "caller_frame", call_unit: "21" };
const idle = { call_id: null, call_kind: null, call_state: null };

// The camera's call state ends the ringing, not the clock.
assert.equal(render(named).status, "ringing");
assert.equal(render(idle).status, "idle");
assert.equal(render({}).status, "ringing");

// No door before the ring names its unit; then that unit's, idle the default's.
assert.deepEqual(render({ ...ring, call_attribution: "pending" }).doors, []);
assert.deepEqual(render({ ...ring, call_attribution: "default_fallback", call_unit: "20" }).doors, []);
assert.deepEqual(render(named).doors, ["button.d21"]);
assert.deepEqual(render(idle).doors, ["button.d20"]);

// Only the ringing unit's own door is pressed as part of the ring; another
// entrance's door opens as a plain press while it rings elsewhere.
assert.deepEqual(render(named).binding, { "button.d21": "c1" });
const other = { config: { card_type: "outdoor_unit", station: "s1", device_id: "u20" } };
assert.deepEqual(render(named, other).binding, { "button.d20": null });
assert.deepEqual(render(idle).binding, { "button.d20": null });

// The button itself presses its door with the ring only when it is bound.
{
  const pressed = [];
  const button = (kind, id) => ({ dataset: { entity: id }, classList: { contains: (c) => c === `${kind}-action` },
    setAttribute() {} });
  const wanted = [["door", "button.d20"], ["door", "button.d21"], ["light", "button.l"]];
  const buttons = wanted.map(([kind, id]) => button(kind, id));
  const card = Object.assign(Object.create(proto), {
    _hass: { states: {} }, _busy: new Set(), _deviceKey: JSON.stringify(wanted),
    _els: { devices: { children: buttons } }, _press(id, call) { pressed.push([id, call]); },
  });
  card._deviceButtons(wanted, { door: "Door", light: "Light" }, "c1", new Set(["button.d21", "button.l"]));
  buttons.forEach((b) => b.onclick());
  assert.deepEqual(pressed, [["button.d20", null], ["button.d21", "c1"], ["button.l", null]]);
}

// A unit without a camera opens no picture when its call comes.
const unit = { config: { card_type: "outdoor_unit", station: "s1", device_id: "u21" } };
assert.equal(render({ ...named, session: "call" }, unit).opened, 1);
const sound = { config: { card_type: "audio_unit", station: "s1", device_id: "u21" } };
assert.equal(render({ ...named, session: "call" }, sound).opened, 0);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="install node for the card test")
def test_a_call_on_the_card_follows_the_station(tmp_path):
    script = tmp_path / "call.mjs"
    script.write_text(CALL_SCRIPT)
    module = tmp_path / "card.mjs"
    module.write_text(CARD.read_text())
    done = subprocess.run(
        ["node", str(script), str(module)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr[-1500:]


def test_blueprints_are_copied_once_and_again_only_when_they_change(tmp_path):
    import yaml

    from custom_components.bticino_c3x2 import blueprint_installer

    class Loader(yaml.SafeLoader):
        pass

    Loader.add_constructor("!input", lambda loader, node: ("input", node.value))
    names = [
        "auto_reply.yaml",
        "calendar_display_reminder.yaml",
        "doorbell_call_android.yaml",
        "doorbell_call_ios.yaml",
        "doorbell_notification.yaml",
        "ring_capture.yaml",
        "visitor_description_announcement.yaml",
    ]
    assert blueprint_installer.install(tmp_path) == names
    folder = tmp_path / "blueprints/automation/bticino_c3x2"
    for name in names:
        document = yaml.load((folder / name).read_text(), Loader)
        # A section holds its inputs one level down.
        inputs = {
            key
            for section, value in document["blueprint"]["input"].items()
            for key in (value.get("input") or [section])
        }
        used = {v[1] for v in _walk(document) if isinstance(v, tuple)}
        # Every input is used and nothing refers to one that does not exist.
        assert used == inputs, name
        assert document["blueprint"]["domain"] == "automation"
    copy = folder / "ring_capture.yaml"
    assert blueprint_installer.install(tmp_path) == []
    # A blueprint edited in Home Assistant stays as it is.
    copy.write_text("edited")
    assert blueprint_installer.install(tmp_path) == []
    assert copy.read_text() == "edited"
    # An unedited copy of an older version is updated, a removed one restored.
    shipped = (blueprint_installer.SOURCE / "auto_reply.yaml").read_bytes()
    older = folder / "auto_reply.yaml"
    older.write_bytes(b"older")
    manifest = folder / blueprint_installer.MANIFEST
    data = json.loads(manifest.read_text())
    data["files"]["auto_reply.yaml"] = hashlib.sha256(b"older").hexdigest()
    manifest.write_text(json.dumps(data))
    (folder / "doorbell_notification.yaml").unlink()
    assert blueprint_installer.install(tmp_path) == [
        "auto_reply.yaml",
        "doorbell_notification.yaml",
    ]
    assert older.read_bytes() == shipped
    assert copy.read_text() == "edited"


def _walk(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)
    else:
        yield node


LAUNCH_SCRIPT = """
import assert from "node:assert";
globalThis.HTMLElement = class {};
globalThis.window = { customCards: [] };
const defined = new Map();
globalThis.customElements = { get: (n) => defined.get(n), define: (n, c) => defined.set(n, c) };
const store = new Map();
globalThis.sessionStorage = { getItem: (k) => store.get(k) ?? null,
  setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) };
globalThis.document = { createElement: () => ({ addEventListener(_n, f) { this.tap = f; } }) };
const at = (query) => {
  globalThis.location = { href: `http://ha/door${query}`, search: query };
};
globalThis.history = { state: null, replaceState(_s, _t, url) {
  at(url.includes("?") ? url.slice(url.indexOf("?")) : ""); } };
const { quickReplies } = await import(process.argv[2]);
const proto = defined.get("c3x2-doorbell-card").prototype;
const started = [];
const card = () => Object.assign(Object.create(proto), {
  _found: { live: "camera.live" }, _render() {}, _startTalk(offer) { started.push(offer); return Promise.resolve(); },
});
const answer = { action: "answer", blocked: false };
const ring = { session: "call", offer_id: "o1", call_id: "c1" };

// Another camera's link is not this card's; the own one answers once.
at("?c3x2_ring_answer=camera.other");
card()._launchAnswer(answer, ring);
assert.deepEqual(started, []);
at("?x=1&c3x2_ring_answer=camera.live");
card()._launchAnswer({ action: "unavailable", blocked: true }, { session: "waiting", call_id: "c1" });
assert.deepEqual(started, []);
card()._launchAnswer(answer, ring);
card()._launchAnswer(answer, ring);
assert.deepEqual(started, ["o1"]);
assert.equal(location.search, "?x=1");
// The notification's action has answered the call already: the card joins it.
at("?c3x2_ring_answer=camera.live");
card()._launchAnswer({ action: "end_call" }, { ...ring, answered: true, local_pickup: true });
assert.equal(started.length, 2);
// An old link does not answer a later ring.
at("?c3x2_ring_answer=camera.live");
card()._launchAnswer({ action: "stream" }, {});
card()._launchAnswer(answer, ring);
assert.equal(started.length, 2);
// Nor does a link opened while another call rang.
at("?c3x2_ring_answer=camera.live");
card()._launchAnswer({ action: "unavailable", blocked: true }, { session: "waiting", call_id: "c1" });
card()._launchAnswer(answer, { ...ring, call_id: "c2", offer_id: "o2" });
assert.equal(started.length, 2);
assert.equal(location.search, "");
// A link that is used up binds the next one afresh.
at("?c3x2_ring_answer=camera.live");
card()._launchAnswer(answer, { ...ring, call_id: "c2", offer_id: "o2" });
assert.deepEqual(started.slice(2), ["o2"]);

assert.deepEqual(quickReplies({ quick_replies: [" a  b ", "a b", "", 3, "x".repeat(201), "c"] }), ["a b", "c"]);
const calls = [];
const replies = { hidden: true, replaceChildren(...all) { this.children = all; } };
const talker = Object.assign(card(), {
  _config: { quick_replies: ["Komme gleich"] }, _els: { replies },
  _hass: { language: "de", services: { bticino_c3x2: { reply_to_call: {} } },
    callService: async (...args) => { calls.push(args); return { response: { played: true } }; } },
});
globalThis.setTimeout = () => 0;
const ringing = { call_id: "c1", call_state: "ringing", quick_reply_supported: true };
talker._renderReplies(ringing, "call");
assert.equal(replies.hidden, false);
await replies.children[0].tap();
assert.deepEqual(calls[0].slice(0, 4), ["bticino_c3x2", "reply_to_call",
  { call_id: "c1", message: "Komme gleich" }, { entity_id: "camera.live" }]);
assert.equal(talker._notice, "Antwort gesagt");
// Answered, or a call Home Assistant does not take: no sentence is offered.
talker._renderReplies({ ...ringing, call_state: "answered" }, "call");
assert.equal(replies.hidden, true);
talker._renderReplies({ ...ringing, quick_reply_supported: false }, "call");
assert.equal(replies.hidden, true);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="install node for the card test")
def test_the_answer_link_answers_once_and_replies_name_their_call(tmp_path):
    script = tmp_path / "launch.mjs"
    script.write_text(LAUNCH_SCRIPT)
    module = tmp_path / "card.mjs"
    module.write_text(CARD.read_text())
    done = subprocess.run(
        ["node", str(script), str(module)],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr[-1500:]


PAGES_HELPER_SCRIPT = """
globalThis.HTMLElement = class {};
globalThis.window = { customCards: [] };
const defined = new Map();
globalThis.customElements = { get: (n) => defined.get(n), define: (n, c) => defined.set(n, c) };
const element = (tag) => ({
  tag, children: [], style: {}, setAttribute() {}, addEventListener() {},
  querySelectorAll: () => [], append(...items) { this.children.push(...items); },
});
globalThis.document = { hidden: false, createElement: element, addEventListener() {}, removeEventListener() {} };
await import(process.argv[2]);
const proto = defined.get("ha-selector-c3x2-pages").prototype;
const pages = Object.assign(Object.create(proto), {
  _rows: ["one","two"].map(name => ({name, [name]: {[name + "_items"]: ["light.desk"]}})),
  _config: {definitions: {one:{key:"one"}, two:{key:"two"}},editor:{
    values: {"light.desk": {entity:"light.desk", name:"Desk"}},
    fields:{features:{selector:{select:{options:["auto","toggle","cover"]}}}},
    features:{toggle:["light"],cover:["cover"]},
  }},
  _change(rows) { this._rows = rows; },
});
const assert = (await import("node:assert/strict")).default;
assert.deepEqual(pages._tileSelector("features","light").select.options, ["auto","toggle"]);
pages._config.editor.content = {effect:"light",direction:"fan"};
pages._config.editor.fields.visibility_attribute = {selector:{select:{options:["state","effect","direction"]}}};
assert.deepEqual(pages._tileSelector("visibility_attribute","light").select.options, ["state","effect"]);
assert.deepEqual(pages._tileValue("light.desk"), {name:"Desk"});
pages._saveTile("light.desk", {name:"Lamp"});
for (const row of pages._rows) assert.equal(row.tile_edits["light.desk"].name, "Lamp");
pages._saveTile("light.desk", {});
assert.deepEqual(pages._tileValue("light.desk"), {});
const spec = JSON.parse((await import("node:fs")).readFileSync(process.argv[3],"utf8"));
const alarm = "alarm_control_panel.demo";
const inputs = {};
const edit = Object.assign(Object.create(proto), {
  _schedule() {},
  _change(rows) { this._rows = rows; },
  _hass: {language:"de"},
  _config: {editor:spec, definitions:{Alarm:{key:"alarm"}}},
  _rows: [{name:"Alarm",alarm:{alarm_items:[alarm]}}],
  _input(selector, value, label, helper, change) {
    return inputs[label] = {selector, value, change};
  }
});
const dialog = edit._tileEditor(alarm);
assert.equal(inputs.alarm_modes.hidden, false);
assert.equal(inputs.alarm_modes.selector.select.multiple, true);
assert.deepEqual(inputs.alarm_modes.value, ["armed_home","disarmed"]);
inputs.alarm_modes.change(["armed_night","disarmed"]);
dialog.children.at(-1).children.at(-1).onclick();
assert.deepEqual(edit._tileValue(alarm).alarm_modes, ["armed_night","disarmed"]);
const reopened = edit._tileEditor(alarm);
inputs.features.change("none");
assert.equal(inputs.alarm_modes.hidden, true);
reopened.children.at(-1).children.at(-1).onclick();
assert.equal(Object.hasOwn(edit._tileValue(alarm),"alarm_modes"), false);
const climate = "climate.room";
edit._hass.states = {[climate]:{attributes:{hvac_modes:["heat","cool"],fan_modes:["auto","low"]}}};
edit._tileEditor(climate);
inputs.features.change("climate-hvac-modes");
assert.deepEqual(inputs.first_choices.selector.select.options, ["heat","cool"]);
inputs.first_choices.change(["cool"]);
inputs.secondary.change("climate-fan-modes");
assert.deepEqual(inputs.second_choices.selector.select.options, ["auto","low"]);
inputs.second_display.change("dropdown");
inputs.features.change("none");
assert.equal(inputs.second_display.hidden, true);
assert.equal(inputs.first_choices.value, undefined);
const shown = (helper) => {
  let parts = [];
  const pages = Object.assign(Object.create(proto), {
    helper, label: "Pages", _rows: [], _open: new Set(),
    _config: { add: { object: { fields: { name: { selector: { select: { options: [] } } } } } } },
    _input: () => element("ha-selector"),
    shadowRoot: { querySelectorAll: () => [], replaceChildren: (...items) => { parts = items; } },
  });
  pages._render();
  const small = parts.find((item) => item.tag === "small");
  return small.children.map((item) => [item.tag, item.content, item.breaks]);
};
console.log(JSON.stringify({
  // Home Assistant hands over the description as a Markdown template.
  template: shown({ strings: ["<ha-markdown breaks .content=", "></ha-markdown>"], values: ["Drag to **reorder**."] }),
  text: shown("Plain help"),
  none: shown(undefined),
}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="install node for the card test")
def test_page_list_description_and_alarm_tile_editor(tmp_path):
    from custom_components.bticino_c3x2.panel_page_selector import tile_editor
    from custom_components.bticino_c3x2.panel_tiles import TILES

    spec = tmp_path / "fields.json"
    item = {
        "entity": "alarm_control_panel.demo",
        "features": "alarm-modes",
        "alarm_modes": ["armed_home", "disarmed"],
    }
    spec.write_text(
        json.dumps(
            tile_editor(
                SimpleNamespace(
                    translations={}, tabs=[], rows=[], options={TILES: [item]}
                )
            )
        )
    )
    script = tmp_path / "helper.mjs"
    script.write_text(PAGES_HELPER_SCRIPT)
    module = tmp_path / "card.mjs"
    module.write_text((frontend.DIRECTORY / frontend.PAGES).read_text())
    out = subprocess.run(
        ["node", str(script), str(module), str(spec)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    result = json.loads(out.stdout)
    assert result["template"] == [["ha-markdown", "Drag to **reorder**.", True]]
    assert result["text"] == [["ha-markdown", "Plain help", True]]
    assert result["none"] == []


def test_yaml_resources_are_left_to_the_user():
    from unittest.mock import Mock

    from homeassistant.components.lovelace.const import LOVELACE_DATA

    resources = Mock(spec=frontend.ResourceYAMLCollection)
    hass = SimpleNamespace(data={LOVELACE_DATA: SimpleNamespace(resources=resources)})
    asyncio.run(frontend._async_ensure_lovelace_resource(hass, frontend.card_url()))
    asyncio.run(frontend._async_remove_lovelace_resource(hass))
    assert resources.mock_calls == []


def test_storage_updates_only_our_resource_and_removes_duplicates():
    from homeassistant.components.lovelace.const import LOVELACE_DATA

    items = [
        {"id": key, "url": url}
        for key, url in (
            ("x", "/other.js"),
            ("y", frontend.card_url() + "old"),
            ("z", frontend.card_url()),
        )
    ]
    resources = SimpleNamespace(
        async_get_info=AsyncMock(),
        async_items=lambda: items,
        async_create_item=AsyncMock(),
        async_update_item=AsyncMock(),
        async_delete_item=AsyncMock(),
    )
    hass = SimpleNamespace(data={LOVELACE_DATA: SimpleNamespace(resources=resources)})
    url = frontend.card_url()
    asyncio.run(frontend._async_ensure_lovelace_resource(hass, url))
    resources.async_update_item.assert_awaited_once_with(
        "y", {"url": url, "res_type": "module"}
    )
    resources.async_delete_item.assert_awaited_once_with("z")
    resources.async_create_item.assert_not_awaited()
