// Doorbell card for the BTicino C3X2, in the layout of the C300X card:
// picture on top, one round action button, title and status, door and light.
const PLATFORM = "bticino_c3x2";
const RING_SECONDS = 60;
// The defaults of the C300X card.
const DEFAULT_CONFIG = { mode: "auto", ringback_tone: true, ringback_volume: 12 };
const TEXT = {
  en: {
    ringing: "Ringing",
    connected: "In call",
    live: "Live",
    idle: "Ready",
    unavailable: "Unavailable",
    no_picture: "No picture",
    stream: "Show entrance",
    answer: "Answer",
    hang_up: "End",
    home_call: "Call indoor station",
    home_call_unavailable: "Home Call unavailable",
    calling_home: "Calling indoor station",
    door: "Open door",
    light: "Light",
    station: "Indoor station",
    title: "Title",
    missing: "No BTicino C3X2 station found",
    failed: "Not confirmed by the station",
    talk: "Talk to the entrance",
    mute: "Mute microphone",
    unmute: "Unmute microphone",
    no_mic: "Listening only: the browser gives no microphone (needs HTTPS)",
    mic_unavailable: "Microphone unavailable",
    no_sound: "No call sound available",
    card_type: "Card type",
    type_station: "Station (indoor monitor)",
    type_outdoor_unit: "Outdoor entrance",
    type_audio_unit: "Outdoor entrance without camera (audio only)",
    type_actuator: "Actuator",
    type_intercom: "Intercom",
    type_camera: "Camera",
    type_diagnostics: "Session diagnostics",
    missing_sensor: "Diagnostic sensor missing",
    end_expired: "Observation expired", end_replaced: "Replaced", end_ended: "Ended",
    intercom_call: "Call",
    bus_address: "Bus address",
    device_id: "Device",
    unit_id: "Pinned entrance",
    missing_unit: "Entrance not found",
    missing_device: "Device not found",
    mode: "Mode",
    mode_auto: "Doorstation + Home Call",
    mode_doorbell_call: "Doorstation only",
    mode_home_call: "Home Call only",
    home_call_name: "C3X2 Home Call",
    ringback_tone: "Home Call ringback tone",
    ringback_volume: "Home Call ringback volume",
    show_door_unlock: "Show door button",
    show_stair_light: "Show stair light",
    show_webrtc_stats: "Show browser WebRTC statistics",
    show_picture_controls: "Show picture controls for supported live video",
    show_event_history: "Show station event history",
    show_media_history: "Browse saved media",
    quick_replies: "Quick replies: sentences Home Assistant says to the visitor while a call rings",
    reply_sending: "Saying the reply to the visitor…",
    reply_sent: "Reply said",
    reply_call_ended: "The call ended before the reply",
    door_unlock_entity: "Door button",
    stair_light_entity: "Stair light",
  },
  de: {
    ringing: "Es klingelt",
    connected: "Im Gespräch",
    live: "Live",
    idle: "Bereit",
    unavailable: "Nicht verfügbar",
    no_picture: "Kein Bild",
    stream: "Eingang zeigen",
    answer: "Annehmen",
    hang_up: "Beenden",
    home_call: "Innenstation anrufen",
    home_call_unavailable: "Anruf zur Innenstation nicht verfügbar",
    calling_home: "Innenstation wird angerufen",
    door: "Tür öffnen",
    light: "Licht",
    station: "Innenstation",
    title: "Titel",
    missing: "Keine BTicino-C3X2-Station gefunden",
    failed: "Von der Station nicht bestätigt",
    talk: "Mit der Außenstelle sprechen",
    mute: "Mikrofon stumm schalten",
    unmute: "Mikrofon einschalten",
    no_mic: "Nur Hören: Der Browser gibt kein Mikrofon frei (braucht HTTPS)",
    mic_unavailable: "Mikrofon nicht verfügbar",
    no_sound: "Kein Ton vom Ruf verfügbar",
    card_type: "Kartentyp",
    type_station: "Station (Monitor im Haus)",
    type_outdoor_unit: "Außenstelle",
    type_audio_unit: "Außenstelle ohne Kamera (nur Ton)",
    type_actuator: "Aktor",
    type_intercom: "Sprechverbindung",
    type_camera: "Kamera",
    type_diagnostics: "Sitzungsdiagnose",
    missing_sensor: "Diagnosesensor fehlt",
    end_expired: "Beobachtung abgelaufen", end_replaced: "Abgelöst", end_ended: "Beendet",
    intercom_call: "Anrufen",
    bus_address: "Busadresse",
    device_id: "Gerät",
    unit_id: "Fester Eingang",
    missing_unit: "Außenstelle nicht gefunden",
    missing_device: "Gerät nicht gefunden",
    mode: "Modus",
    mode_auto: "Türstation und Innenstation",
    mode_doorbell_call: "Nur Türstation",
    mode_home_call: "Nur Innenstation anrufen",
    home_call_name: "C3X2 · Innenstation",
    ringback_tone: "Freizeichen beim Anruf zur Innenstation",
    ringback_volume: "Lautstärke des Freizeichens",
    show_door_unlock: "Türöffner anzeigen",
    show_stair_light: "Treppenlicht anzeigen",
    show_webrtc_stats: "WebRTC-Statistik des Browsers anzeigen",
    show_picture_controls: "Bildregler für unterstütztes Livevideo anzeigen",
    show_event_history: "Ereignisverlauf der Station anzeigen",
    show_media_history: "Gespeicherte Medien durchblättern",
    quick_replies: "Schnellantworten: Sätze, die Home Assistant dem Besucher sagt, solange ein Ruf klingelt",
    reply_sending: "Antwort wird dem Besucher gesagt…",
    reply_sent: "Antwort gesagt",
    reply_call_ended: "Der Ruf endete vor der Antwort",
    door_unlock_entity: "Türöffner",
    stair_light_entity: "Treppenlicht",
  },
};

// Card types of one accessory device. Their card names no station: the
// device does.
const EQUIPMENT_CARDS = ["actuator", "intercom", "camera"];
export function cardStation(config) {
  return EQUIPMENT_CARDS.includes(config?.card_type) ? config.device_id || config.station : config?.station;
}

// The indoor stations of this integration among the registry's devices.
function stationDevices(devices) {
  return Object.values(devices).filter(
    (d) => !d.via_device_id && (d.identifiers || []).some((i) => i[0] === PLATFORM),
  );
}

// A device's name as the user sees it.
const deviceName = (device) => device?.name_by_user || device?.name || "";

// The devices an accessory card can show, over all stations:
// [{ value: device, label: "name / address / station" }].
export function equipmentChoices(hass, type) {
  const devices = hass.devices || {};
  const stations = stationDevices(devices);
  return stations.flatMap((station) => {
    const found = resolve(hass, station.id);
    const rows = type === "camera"
      ? stationUnits(hass, { units: found.cameras }).map((u) => [u.device, u.attrs.bus_address])
      : cardButtons(found, type).filter(([kind]) => kind !== "hangup")
        .map(([, id]) => [found.owner[id], hass.states[id]?.attributes.scs_address]);
    return [...new Map(rows).entries()].map(([device, address]) => ({
      value: device,
      label: [deviceName(devices[device]) || device, device === station.id ? "" : address, deviceName(station)]
        .filter(Boolean).join(" / "),
    }));
  }).sort((a, b) => a.label.localeCompare(b.label) || a.value.localeCompare(b.value));
}

// The model of the indoor station's device, as the integration registers it.
const STATION_MODEL = "Classe 300X2";

// The entities of one indoor station and of the outdoor stations beneath it.
function stationScope(devices, stationId) {
  const stations = stationDevices(devices);
  // A card whose station is gone must not open another station's door.
  // A device below a station names that station.
  const named = stationId ? devices[stationId]?.via_device_id || stationId : null;
  const station = named ? stations.find((d) => d.id === named) : stations[0];
  if (!station) return { station, own: new Set() };
  const own = new Set([station.id]);
  for (const d of Object.values(devices)) {
    if (d.via_device_id === station.id) own.add(d.id);
  }
  return { station, own };
}

export function resolve(hass, stationId) {
  const devices = hass.devices || {};
  const { station, own } = stationScope(devices, stationId);
  const found = {
    station,
    live: null,
    events: [], historyEvent: null,
    locks: [],
    lights: [],
    // The fixed camera of every outdoor unit: { camera, device }.
    units: [],
    // The station's CCTV cameras: { camera, device }.
    cameras: [],
    // Actuators and intercom calls: [kind, button].
    equipment: [],
    // Device of each door, light and equipment button.
    owner: {},
  };
  if (!station) return found;
  for (const entry of Object.values(hass.entities || {})) {
    if (entry.platform !== PLATFORM || !own.has(entry.device_id)) continue;
    const id = entry.entity_id;
    const state = hass.states[id];
    if (!state) continue;
    const key = entry.translation_key;
    if (id.startsWith("camera.")) {
      if (key === "doorbell_camera") found.live = id;
      else if (key === "unit_camera" && entry.device_id !== station.id) {
        found.units.push({ camera: id, device: entry.device_id });
      } else if (state.attributes.source_type === "tvcc" && entry.device_id !== station.id) {
        found.cameras.push({ camera: id, device: entry.device_id });
      }
    } else if (id.startsWith("sensor.") && key === "active_session" && entry.device_id === station.id) {
      found.sessionError = id;
    } else if (id.startsWith("event.")) {
      // Every event of the station's entry comes with the subscription of its ring.
      if (key === "ring" && entry.device_id === station.id) {
        found.events.push(id);
        found.historyEvent = id;
      }
    } else if (id.startsWith("button.")) {
      if (key === "door" || key === "open_door") found.locks.push(id);
      else if (key === "staircase_light") found.lights.push(id);
      else if (EQUIPMENT_KEYS[key || state.attributes.equipment]) {
        found.equipment.push([EQUIPMENT_KEYS[key || state.attributes.equipment], id]);
      }
      found.owner[id] = entry.device_id;
    }
  }
  return found;
}

// Translation key of an equipment button and the kind of button the card makes of it.
const EQUIPMENT_KEYS = {
  activate: "activate",
  intercom_call: "call",
  intercom_general_call: "call",
  intercom_pager_call: "call",
  intercom_hangup: "hangup",
};
const DEVICE_ICONS = {
  door: "mdi:door-open",
  light: "mdi:lightbulb-on-outline",
  activate: "mdi:gesture-tap-button",
  pager: "mdi:bullhorn",
  general: "mdi:phone-in-talk",
};

const UNIT_ID = /^[0-9]+(?:_[0-9]+)*$/;
export const CARD_TYPES = ["station", "outdoor_unit", "audio_unit", "actuator", "intercom", "camera", "diagnostics"];

// The card's type; an unknown or missing one is the station card.
const cardType = (config) => (CARD_TYPES.includes(config?.card_type) ? config.card_type : "station");

// Card types that show the buttons of one device, and the button kinds each shows.
const BUTTON_CARDS = {
  actuator: ["door", "light", "activate"],
  intercom: ["call", "hangup"],
};
// The buttons of a card type: [kind, entity]. An intercom's hang-up is the station's.
function cardButtons(found, type, device) {
  const kinds = BUTTON_CARDS[type] || [];
  const all = [
    ...found.locks.map((id) => ["door", id]),
    ...found.lights.map((id) => ["light", id]),
    ...found.equipment,
  ].filter(([kind]) => kinds.includes(kind));
  if (device === undefined) return all;
  const own = all.filter(([kind, id]) => kind !== "hangup" && found.owner[id] === device);
  if (type !== "intercom") return own;
  // The calls to every unit and the pager have no device: they are the station's.
  return own.length ? [...own, ...all.filter(([kind]) => kind === "hangup")] : [];
}

// The outdoor units of a station as the card offers them, from their fixed
// cameras' attributes: [{ unit, camera, device, name, video, viewable }].
export function stationUnits(hass, found) {
  return (found?.units || []).flatMap(({ camera, device }) => {
    const attrs = hass.states[camera]?.attributes;
    const unit = attrs?.unit_id;
    if (typeof unit !== "string" || unit.length > 23 || !UNIT_ID.test(unit)) return [];
    const named = hass.devices?.[device];
    return [{
      unit, camera, device, attrs,
      name: deviceName(named) || attrs.friendly_name || unit,
      video: attrs.video !== false,
      viewable: attrs.on_demand_supported === true,
    }];
  });
}

// The unit a card is pinned to: an outdoor-unit card by its device, a station
// card by "unit_id" (the C300X card's pinned entrance); null for the station.
export function pinnedUnit(hass, found, config) {
  const type = config?.card_type;
  if (type === "outdoor_unit" || type === "audio_unit") {
    return stationUnits(hass, found).find((u) => u.device === config.device_id) || null;
  }
  // A CCTV camera is viewed as an outdoor unit is; it has no door and no ring.
  if (type === "camera") {
    return stationUnits(hass, { units: found?.cameras }).find((u) => u.device === config.device_id) || null;
  }
  if (BUTTON_CARDS[type] || config?.unit_id == null) return null;
  return stationUnits(hass, found).find((u) => u.unit === config.unit_id) || null;
}

// Whether what the station does now belongs to this unit: a call names its
// unit, a view the user opened is the default unit's.
export function unitOwns(unit, attrs) {
  // Only a caller frame names the unit; a guessed default is nobody's ring.
  if (attrs?.call_id) return attrs.call_attribution === "caller_frame" && attrs.call_unit === unit.unit;
  // A call to the indoor station is no entrance's.
  if (attrs?.session === "home_call") return false;
  // A view names the unit or camera it shows.
  if (attrs?.session === "view" && attrs.view_unit) return attrs.view_unit === unit.unit;
  return attrs?.default_unit === unit.unit;
}

// Milliseconds since the newest ring event, or Infinity.
export function ringAge(hass, events, now) {
  let newest = -Infinity;
  for (const id of events) {
    const event = hass.states[id];
    if (event?.attributes?.event_type !== "ring") continue;
    const at = Date.parse(event.state);
    if (!Number.isNaN(at)) newest = Math.max(newest, at);
  }
  return now - newest;
}

// Whether the card should open ("open") or close ("close") the view on its own.
// A hidden page opens nothing; closing still follows the station.
export function autoView({ live, auto, ringing, session, was, hidden = false }) {
  if (!live) {
    // Only when the station really carries the call's video; never start a view.
    return !hidden && session === "call" && was !== "call" ? "open" : null;
  }
  if (auto && session !== "call" && (was === "call" || !ringing)) return "close";
  return null;
}

// Whether the browser shows the page; without a document it counts as shown.
export function pageHidden() {
  return typeof document !== "undefined" && document.hidden === true;
}

// Ported from the C300X card (c300x-hass-changes.js).
// Home Assistant hands every card a new `hass` object for every state change
// of the whole instance, and keeps the identity of everything that did not
// change. The card reads the states of the integration's own entities (found
// by registry platform) and of the entities its configuration names, nothing
// else.
const ENTITY_ID = /^[a-z0-9_]+\.[a-z0-9_]+$/;

export class C3X2HassChanges {
  constructor(scoped = false) {
    this.scoped = scoped;
  }

  // The next object is processed whatever it holds: after a new
  // configuration and after the card was attached or detached.
  reset() {
    this.ids = null;
  }

  collect(hass, configs) {
    this.devices = hass?.devices;
    this.entities = hass?.entities;
    if (!this.entities || typeof this.entities !== "object") {
      // Without the registry nothing proves which states the card reads.
      this.ids = null;
      return;
    }
    const settings = configs();
    // Editors watch all stations so their device picker stays current.
    const own = this.scoped && this.devices && settings.length === 1
      ? stationScope(this.devices, cardStation(settings[0])).own : null;
    const ids = new Set();
    for (const id in this.entities) {
      const row = this.entities[id];
      if (row?.platform !== PLATFORM || (own && !own.has(row.device_id))) continue;
      if (id.startsWith("camera.") || id.startsWith("event.") || id.startsWith("button.")
          || row.translation_key === "active_session") ids.add(id);
    }
    for (const config of settings) {
      for (const value of Object.values(config || {})) {
        if (typeof value === "string" && ENTITY_ID.test(value)) ids.add(value);
      }
    }
    this.ids = [...ids];
  }

  // False only when `hass` shows the card exactly what `previous` did.
  relevant(previous, hass, configs) {
    const forced = !this.ids;
    if (forced || this.entities !== hass?.entities || this.devices !== hass?.devices) this.collect(hass, configs);
    // The same object again is a caller's request to look again.
    if (forced || !this.ids || !previous || !hass || previous === hass) return true;
    const keys = Object.keys(hass);
    if (keys.length !== Object.keys(previous).length) return true;
    for (const key of keys) {
      if (key !== "states" && hass[key] !== previous[key]) return true;
    }
    const before = previous.states, now = hass.states;
    // Home Assistant never sends a new object that differs in nothing; one
    // that does is processed rather than trusted.
    if (before === now || !before || !now) return true;
    for (const id of this.ids) {
      if (before[id] !== now[id]) return true;
    }
    return false;
  }
}

// Sessions somebody opened to look outside, as opposed to a ring.
const VIEWS = ["view"];

// The call this browser tab picked up, per station camera, as the C300X card
// keeps it: a reloaded page joins it once more. Each call is joined by one
// card of the page only.
const ANSWERED = "c3x2_answered_call:";
const claimedCalls = new Set();

function tabStore() {
  try {
    return globalThis.sessionStorage || null;
  } catch {
    return null;
  }
}

export function rememberAnswered(camera, offerId) {
  if (!camera || !offerId) return;
  claimedCalls.add(`${camera}#${offerId}`);
  try {
    tabStore()?.setItem(ANSWERED + camera, offerId);
  } catch {}
}

export function answeredHere(camera) {
  try {
    return (camera && tabStore()?.getItem(ANSWERED + camera)) || null;
  } catch {
    return null;
  }
}

export function forgetAnswered(camera) {
  try {
    tabStore()?.removeItem(ANSWERED + camera);
  } catch {}
}

function claimAnswered(camera, offerId) {
  const key = `${camera}#${offerId}`;
  if (claimedCalls.has(key)) return false;
  claimedCalls.add(key);
  return true;
}

// What the round action button does and how the card describes itself.
export function viewModel({ available, live, ringing, session, answered, canTalk }) {
  const call = session === "call";
  let action;
  if (session === "waiting") action = live ? "close" : "unavailable";
  else if (call && answered) action = canTalk ? "end_call" : live ? "close" : "stream";
  else if (call || ringing) action = canTalk && call ? "answer" : live ? "close" : "stream";
  else if (live) action = "close";
  else action = available ? "stream" : "unavailable";
  const status =
    call && answered
      ? "connected"
      : call || ringing || session === "waiting"
        ? "ringing"
        : live
          ? "live"
          : available
            ? "idle"
            : "unavailable";
  return {
    action,
    status,
    icon:
      action === "answer"
        ? "mdi:phone-in-talk"
        : action === "end_call" || action === "close"
          ? "mdi:phone-hangup"
          : action === "unavailable"
            ? "mdi:phone-off"
            : "mdi:play",
    label: session === "waiting" && action === "unavailable" ? "ringing" : action === "answer" ? "answer" : action === "stream" ? "stream" : "hang_up",
    answerable: action === "answer",
    recording: action === "end_call" || action === "close",
    blocked: action === "unavailable",
  };
}

// The saved-media controls of the C300X card (bticino_c300x at f172cebd), with
// the integration's name and the texts of the languages this card speaks:
// texts, archive, control bar, the still of the newest saved image and the
// remembered picture shape. They live in this one file so that the card's
// version covers them.
// ---- from bticino_c300x frontend/c300x-media-translations.js ----
export const C3X2_MEDIA_TRANSLATIONS = {
  en: {
    picture: "Adjust camera picture", brightness: "Brightness", contrast: "Contrast", saturation: "Colour saturation",
    picture_day: "Day", picture_night: "Night",
    sharpness: "Sharpness", hue: "Hue", picture_reset: "Driver defaults",
    picture_unavailable: "Picture settings are not available right now.",
    picture_not_applied: "The station did not apply this setting.", picture_busy: "The station is busy. Try again.",
    previous: "Older media", next: "Newer media",
    play: "Play", pause: "Pause", mute: "Mute", unmute: "Unmute", volume: "Volume",
    fullscreen: "Full screen", exit_fullscreen: "Exit full screen", seek: "Playback position",
    image: "Snapshot", video: "Recording", live: "Live",
    loading: "Loading media", empty: "No saved media", unavailable: "Media unavailable",
    controls: "Media controls", expand: "Open large view", close: "Close",
  },
  de: {
    picture: "Kamerabild einstellen", brightness: "Helligkeit", contrast: "Kontrast", saturation: "Farbsättigung",
    picture_day: "Tag", picture_night: "Nacht",
    sharpness: "Schärfe", hue: "Farbton", picture_reset: "Treibervorgaben",
    picture_unavailable: "Die Bildeinstellungen sind gerade nicht verfügbar.",
    picture_not_applied: "Die Station hat diese Einstellung nicht übernommen.", picture_busy: "Die Station ist beschäftigt. Bitte erneut versuchen.",
    previous: "\u00c4ltere Medien", next: "Neuere Medien",
    play: "Wiedergabe", pause: "Pause", mute: "Stummschalten", unmute: "Ton einschalten", volume: "Lautst\u00e4rke",
    fullscreen: "Vollbild", exit_fullscreen: "Vollbild beenden", seek: "Wiedergabeposition",
    image: "Schnappschuss", video: "Aufnahme", live: "Live",
    loading: "Medien werden geladen", empty: "Keine gespeicherten Medien", unavailable: "Medien nicht verf\u00fcgbar",
    controls: "Mediensteuerung", expand: "Gro\u00dfe Ansicht \u00f6ffnen", close: "Schlie\u00dfen",
  },
};

// The card speaks the languages of its own texts; the media controls follow
// it, so one card never mixes two languages.
export function mediaLanguage(hass) {
  const language = String(hass?.language || hass?.locale?.language || "en").toLowerCase().split("-")[0];
  return TEXT[language] ? language : "en";
}

export function mediaLocalize(hass, key) {
  return C3X2_MEDIA_TRANSLATIONS[mediaLanguage(hass)]?.[key] || C3X2_MEDIA_TRANSLATIONS.en[key] || key;
}

// The time as it is written into an image: date and time in the zone of Home Assistant.
export function mediaStamp(hass, at) {
  const date = new Date(at * 1000), options = { hourCycle: "h23", year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" };
  let parts;
  if (!Number.isFinite(date.getTime())) return "";
  try { parts = new Intl.DateTimeFormat("en-CA", { ...options, timeZone: hass?.config?.time_zone }).formatToParts(date); }
  catch { parts = new Intl.DateTimeFormat("en-CA", options).formatToParts(date); }
  const part = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return `${part.year}-${part.month}-${part.day} ${part.hour}:${part.minute}:${part.second}`;
}

// ---- from bticino_c300x frontend/c300x-media-history.js ----
const BASE = "/api/bticino_c3x2/media-history/";
const SUBSCRIBE = "bticino_c3x2/visitor_journal/subscribe";
// The journal retains up to 1000 images and 1000 recordings independently.
const LIMITS = { list: 6 * 1024 * 1024, image: 512 * 1024, video: 64 * 1024 * 1024 };
const TYPES = { list: "application/json", image: "image/jpeg", video: "video/mp4" };

function scopeQuery(scope) {
  if (!scope || typeof scope !== "object" || Object.keys(scope).length !== 1) return "";
  const [[key, value]] = Object.entries(scope);
  if (typeof value !== "string") return "";
  // Not in the C300X card: the station card's list of every entrance's images.
  if (key === "station") return value === "all" ? "station=all" : "";
  return key === "unit_id" && value.length <= 23 && /^[0-9]+(?:_[0-9]+)*$/.test(value)
    ? new URLSearchParams([[key, value]]).toString() : "";
}

export function scopedHistoryItems(data, query) {
  // A list the server made for another scope than the one asked for is refused.
  if (!query || scopeQuery(data?.scope) !== query) throw new Error("scope");
  return historyItems(data);
}

export const archiveRefusal = error => error?.message === "scope" || (error?.status >= 400 && error.status < 500);

export async function fetchHistory(hass, entryId, query, item, signal) {
  if (!entryId || !query) throw new Error("scope");
  const path = BASE + encodeURIComponent(entryId) + (item ? "/" + item.id : "") + "?" + query;
  const response = await hass.fetchWithAuth(path, {signal, cache: "no-store"});
  return mediaBlob(response, item?.kind || "list", signal);
}

export function mediaKey(item) {
  return item ? JSON.stringify([item.id, item.kind, item.revision]) : "";
}

export function historyItems(data, now = Date.now()) {
  if (!Array.isArray(data?.items) || data.items.length > 2000) throw new Error("items");
  const seen = new Set();
  return data.items.filter((item) => {
    if (!item || typeof item.id !== "string" || !/^[a-f0-9]{64}$/.test(item.id) || !["image", "video"].includes(item.kind)
      || !Number.isFinite(item.at) || item.at < 0 || !Number.isFinite(new Date(item.at * 1000).getTime())
      || !Number.isFinite(item.expires_at) || !Number.isFinite(new Date(item.expires_at * 1000).getTime())
      || item.expires_at * 1000 <= now || typeof item.revision !== "string"
      || !item.revision.length || item.revision.length > 1024) return false;
    if (seen.has(item.id)) throw new Error("duplicate");
    seen.add(item.id);
    return true;
  }).map(({ id, kind, at, expires_at, revision, description, transcript }) => ({ id, kind, at, expires_at, revision,
    // What the AI Task said the visit's image shows; plain text, shown as it is.
    ...(typeof description === "string" && description && description.length <= 255 ? { description } : {}),
    // What was said in the recording, as the speech-to-text entity heard it; plain text as well.
    ...(typeof transcript === "string" && transcript && transcript.length <= 500 ? { transcript } : {}) }))
    .sort((a, b) => b.at - a.at || a.id.localeCompare(b.id));
}

export async function mediaBlob(response, kind, signal) {
  const limit = LIMITS[kind];
  if (!limit || !response.ok || signal.aborted
    || response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() !== TYPES[kind]
    || Number(response.headers.get("Content-Length")) > limit || !response.body) {
    await response.body?.cancel().catch(() => {});
    const error = new Error("media");
    error.status = response.status;
    if (response.status === 429) error.retryAfter = response.headers.get("Retry-After");
    throw error;
  }
  const reader = response.body.getReader(), chunks = [];
  const abort = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener("abort", abort, { once: true });
  let size = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (signal.aborted) throw new Error("aborted");
      if (done) break;
      size += value.byteLength;
      if (size > limit) throw new Error("size");
      chunks.push(value);
    }
    if (!size) throw new Error("empty");
    return new Blob(chunks, { type: TYPES[kind] });
  } finally {
    signal.removeEventListener("abort", abort);
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export class C3X2MediaHistory {
  constructor(onChange = () => {}, onRefused = () => {}) {
    this.onChange = onChange;
    this.onRefused = onRefused;
    this.items = [];
    this.selected = null;
    this.url = "";
    this.generation = 0;
    this.navigation = 0;
    this.dirty = true;
    this.version = 0;
  }

  configure({ hass, entryId, scope, enabled = true, connected = false, busy = false, stillAt = null }) {
    // The capture time of the last image while the card shows it as its still.
    this.stillAt = Number.isFinite(stillAt) ? stillAt : null;
    const identity = JSON.stringify([hass?.user?.id, hass?.user?.is_admin, hass?.user?.is_owner]);
    const query = scopeQuery(scope);
    if (this.query !== query || this.entryId !== entryId || this.connection !== hass?.connection
      || this.auth !== hass?.auth || this.identity !== identity) this.deactivate();
    Object.assign(this, { hass, entryId, query, connection: hass?.connection, auth: hass?.auth, identity, busy });
    if (!enabled || !connected || !query || !entryId || typeof hass?.fetchWithAuth !== "function") {
      this.deactivate(); return;
    }
    if (busy) this.clearMedia();
    if (!this.active) this.activate();
  }

  activate() {
    this.active = true;
    const generation = ++this.generation, connection = this.connection, entryId = this.entryId;
    if (typeof connection?.subscribeMessage !== "function") return;
    Promise.resolve().then(() => {
      if (!this.active || generation !== this.generation) return null;
      return connection.subscribeMessage((event) => {
        if (!this.active || generation !== this.generation || event?.entry_id !== entryId) return;
        if (event.closed) this.deactivate();
        else this.markDirty();
      }, { type: SUBSCRIBE, entry_id: entryId });
    }).then((unsubscribe) => {
      if (typeof unsubscribe !== "function") return;
      if (!this.active || generation !== this.generation) this.release(unsubscribe);
      else this.unsubscribe = unsubscribe;
    }).catch(() => {
      // The optional station-wide notification has different permissions than
      // the scoped archive. Without it, revalidate on the next user action.
    });
  }

  release(unsubscribe) {
    try { Promise.resolve(unsubscribe?.()).catch(() => {}); } catch { /* Already disconnected. */ }
  }

  markDirty() {
    this.dirty = true;
    this.version++;
    if (this.selected && !this.busy) void this.load();
    this.onChange();
  }

  async fetch(item, controller) {
    const timer = setTimeout(() => controller.abort(), item?.kind === "video" ? 30000 : 10000);
    try {
      return await fetchHistory(this.hass, this.entryId, this.query, item, controller.signal);
    } finally { clearTimeout(timer); }
  }

  load() {
    if (!this.active || this.busy) return Promise.resolve(false);
    if (this.listPromise) return this.listPromise;
    if (!this.dirty && this.unsubscribe) { this.expire(); return Promise.resolve(true); }
    const controller = this.listAbort = new AbortController(), generation = this.generation;
    const current = () => this.active && generation === this.generation
      && this.listAbort === controller && !controller.signal.aborted;
    const promise = (async () => {
      try {
        do {
          const version = this.version;
          const blob = await this.fetch(null, controller);
          const data = JSON.parse(await blob.text());
          if (!current()) return false;
          if (version !== this.version) continue;
          this.items = scopedHistoryItems(data, this.query);
          this.dirty = false;
          this.error = "";
          this.expire();
        } while (this.dirty && current());
        return current();
      } catch (error) {
        if (this.listAbort === controller && generation === this.generation) {
          this.items = [];
          this.clearSelection();
          this.error = "unavailable";
          if (archiveRefusal(error)) this.onRefused();
        }
        return false;
      } finally {
        if (this.listAbort === controller) {
          this.listAbort = null;
          this.listPromise = null;
          this.onChange();
        }
      }
    })();
    this.listPromise = promise;
    this.onChange();
    return promise;
  }

  expire() {
    clearTimeout(this.expiryTimer);
    const now = Date.now();
    this.items = this.items.filter((item) => item.expires_at * 1000 > now);
    if (this.selected) {
      const item = this.items.find((entry) => entry.id === this.selected.id);
      if (!item || mediaKey(item) !== mediaKey(this.selected)) this.clearSelection();
      else this.selected = item;
    }
    if (this.active && this.items.length) {
      const next = Math.min(...this.items.map((item) => item.expires_at * 1000));
      this.expiryTimer = setTimeout(() => this.expire(), Math.min(Math.max(1, next - now), 2147483647));
    }
    this.onChange();
  }

  async step(direction) {
    if (!this.active || this.busy || ![1, -1].includes(direction)) return;
    if (direction === -1 && !this.selected) return;
    const navigation = ++this.navigation, selected = this.selected?.id;
    if (!await this.load() || navigation !== this.navigation || this.busy || !this.active) return;
    if (selected && !this.selected) return;
    const next = this.neighbour(direction);
    if (next < 0) { this.clearMedia(); return; }
    if (next < this.items.length) await this.select(this.items[next]);
    else { this.error = this.items.length ? "" : "empty"; this.onChange(); }
  }

  // The card shows one saved image as its still already, wherever it sits
  // among the items; browsing steps over that one.
  neighbour(direction) {
    const still = this.stillAt === null ? null
      : this.items.find((item) => item.kind === "image" && Math.abs(item.at - this.stillAt) < 0.001);
    let index = this.selected ? this.items.findIndex((item) => item.id === this.selected.id) : -1;
    do index += direction; while (still && this.items[index] === still);
    return index;
  }

  async select(item) {
    if (!this.active || this.busy || item.expires_at * 1000 <= Date.now()
      || !this.items.some((entry) => mediaKey(entry) === mediaKey(item))) return;
    this.clearSelection(false);
    this.selected = item;
    this.error = "";
    const controller = this.mediaAbort = new AbortController();
    this.onChange();
    try {
      const blob = await this.fetch(item, controller);
      if (controller !== this.mediaAbort || controller.signal.aborted || !this.active) return;
      if (this.selected.expires_at * 1000 <= Date.now()) { this.expire(); return; }
      this.url = URL.createObjectURL(blob);
    } catch (error) {
      if (controller === this.mediaAbort) {
        if (archiveRefusal(error)) {
          this.onRefused();
          this.deactivate();
          this.error = "unavailable";
        } else this.mediaUnavailable();
      }
    } finally {
      if (controller === this.mediaAbort) this.mediaAbort = null;
      this.onChange();
    }
  }

  mediaUnavailable() {
    // Keep the chronological cursor so an unreadable item can be skipped.
    this.clearSelection(false, true);
    this.error = "unavailable";
    this.onChange();
  }

  clearSelection(notify = true, keepCursor = false) {
    this.mediaAbort?.abort();
    this.mediaAbort = null;
    if (!keepCursor) this.selected = null;
    const url = this.url;
    this.url = "";
    if (notify) this.onChange();
    if (url) URL.revokeObjectURL(url);
  }

  clearMedia() {
    const changed = !!(this.selected || this.url || this.mediaAbort
      || this.listAbort || this.listPromise || this.error);
    // Even an empty view can have navigation awaiting a cached list promise.
    this.navigation++;
    this.listAbort?.abort();
    if (this.listAbort) this.dirty = true;
    this.listAbort = this.listPromise = null;
    this.error = "";
    this.clearSelection(changed);
    return changed;
  }

  deactivate() {
    const changed = !!this.active || this.items.length > 0 || !this.dirty;
    this.active = false;
    this.generation++;
    this.release(this.unsubscribe);
    this.unsubscribe = null;
    clearTimeout(this.expiryTimer);
    this.expiryTimer = null;
    this.items = [];
    this.dirty = true;
    const mediaChanged = this.clearMedia();
    if (changed && !mediaChanged) this.onChange();
  }
}

// ---- from bticino_c300x frontend/c300x-media-controls-template.js ----
const button = (name, icon) => `<button class="${name}" type="button"><ha-icon icon="mdi:${icon}" aria-hidden="true"></ha-icon></button>`;

export const MEDIA_CONTROLS_TEMPLATE = `
  <style>
    :host { position: absolute; inset: 0; display: block; pointer-events: none; container-type: inline-size;
      color: #fff; font: var(--ha-font-body-m, 14px/1.4 var(--ha-font-family-body, var(--primary-font-family, sans-serif))); letter-spacing: 0; }
    :host([hidden]), [hidden] { display: none !important; }
    * { box-sizing: border-box; }
    .archive { position: absolute; inset: 0; pointer-events: auto;
      background: #111; overflow: hidden; }
    .archive img, .archive video { display: block; width: 100%; height: 100%; object-fit: contain; }
    .stage { position: absolute; inset: 0; pointer-events: none; }
    /* Text on the picture has no plate: white with a dark outline, as the time written into an image. */
    .stamp, .info, .elapsed, .caption { color: #fff; text-shadow: 0 0 2px #000, 0 0 2px #000, 0 1px 3px #000; }
    /* The time of a video sits where an image carries its own: lower right, same size. */
    /* Without container units the time keeps a fixed size. */
    .stamp, .toolbar, .nav, .caption { --c3x2-stamp-size: 12px; }
    @supports (width: 1cqw) { .stamp, .toolbar, .nav, .caption { --c3x2-stamp-size: max(10px, 2.5cqw); } }
    .stamp { position: absolute; right: calc(var(--c3x2-stamp-size) / 3);
      bottom: calc(var(--c3x2-stamp-size) / 3); max-width: calc(100% - 16px); margin: 0;
      font-size: var(--c3x2-stamp-size); line-height: 1.15; white-space: nowrap; font-variant-numeric: tabular-nums; }
    /* What the image shows: at most two lines above the line of the time, above the bar when it shows. */
    .caption { position: absolute; inset-inline: 8px; bottom: calc(var(--c3x2-stamp-size) * 1.5 + 8px); margin: 0;
      font-size: max(12px, var(--c3x2-stamp-size)); line-height: 1.25; overflow: hidden; overflow-wrap: anywhere;
      display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; }
    /* Above the bar there is one line, between the arrows of a small card. */
    .caption[data-raised] { bottom: calc(var(--c3x2-stamp-size) * 1.5 + 52px); inset-inline: 48px;
      -webkit-line-clamp: 1; line-clamp: 1; }
    .info { position: absolute; top: 8px; left: 8px; max-width: calc(100% - 112px); display: flex;
      align-items: center; gap: 6px; padding: 2px 4px; }
    .mode, .status { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; min-width: 0; font-size: 12px; }
    .status { opacity: .8; }
    /* One row in a bar of its own; with a video it leaves the line of the time free below it. */
    .toolbar { position: absolute; bottom: 8px; inset-inline: 8px; display: flex; align-items: center; gap: 2px;
      padding: 0 6px; pointer-events: auto; background: transparent; }
    .toolbar[data-dated] { bottom: calc(var(--c3x2-stamp-size) * 1.5 + 8px); }
    /* Under the open picture panel; hidden this way its controls leave the focus order too. */
    :host([picture-open]) .toolbar { visibility: hidden; }
    .timeline { order: 1; flex: 1; display: flex; align-items: center; gap: 8px; min-width: 0; padding: 0 4px; }
    .buttons { display: contents; }
    .play { order: 0; } .spacer, .mute, .volume { order: 2; }
    .timeline:not([hidden]) ~ .buttons .spacer { display: none; }
    .elapsed { white-space: nowrap; font-size: 12px; font-variant-numeric: tabular-nums; }
    .spacer { flex: 1; }
    button { width: 40px; height: 40px; flex: 0 0 40px; display: inline-flex; align-items: center;
      justify-content: center; padding: 0; border: 0; border-radius: 50%; background: none; cursor: pointer;
      color: #fff; pointer-events: auto; -webkit-tap-highlight-color: transparent; }
    button:enabled:hover ha-icon { filter: drop-shadow(0 0 2px #000) drop-shadow(0 0 1px #fff); }
    button:disabled { opacity: .4; cursor: default; }
    button:focus-visible, input:focus-visible { outline: 2px solid var(--primary-color); outline-offset: -2px; }
    button[aria-pressed="true"] { color: var(--primary-color); }
    ha-icon { --mdc-icon-size: 24px; pointer-events: none; filter: drop-shadow(0 1px 2px #000); }
    input[type="range"] { min-width: 0; height: 24px; margin: 0; accent-color: var(--primary-color); cursor: pointer; }
    .seek { flex: 1; width: 0; }
    .volume { width: 64px; flex: 0 1 64px; }
    .stage > button { position: absolute; }
    .expand { inset: 0; width: 100%; height: 100%; border-radius: 0; cursor: zoom-in; }
    .expand:hover { background: none; }
    .nav, .close, .fullscreen { transition: opacity 140ms ease; }
    /* The arrows sit in the middle above the room of the bar, the same for images and videos. */
    .nav { --c3x2-bar: calc(var(--c3x2-stamp-size) * 1.5 + 48px); top: calc((100% - var(--c3x2-bar)) / 2 - 20px); }
    .nav:disabled { opacity: 0; pointer-events: none; }
    .previous { left: 8px; }
    .next, .close { right: 8px; }
    .close, .fullscreen { top: 8px; }
    .fullscreen { right: 56px; }
    /* A narrow card gives the row to the seek bar: first the volume slider goes, then the times. */
    @container (max-width: 340px) { .timeline:not([hidden]) ~ .buttons .volume { display: none; } }
    @container (max-width: 280px) { .elapsed { display: none; } .volume { width: 40px; flex-basis: 40px; } button { width: 32px; height: 32px; flex-basis: 32px; }
      .nav { top: calc((100% - var(--c3x2-bar)) / 2 - 16px); } .fullscreen { right: 48px; } }
    /* A very small card has no free line above the bar. */
    @container (max-width: 199px) { .caption[data-raised] { display: none; } }
  </style>
  <div class="archive" hidden>
    <img hidden alt="">
    <video hidden playsinline preload="metadata"></video>
  </div>
  <div class="stage">
    <button class="expand" type="button"></button>
    ${button("previous nav", "chevron-left")}${button("next nav", "chevron-right")}${button("fullscreen", "fullscreen")}${button("close", "close")}
    <div class="info"><span class="mode"></span><span class="status" role="status" aria-live="polite"></span></div>
    <p class="caption" hidden></p>
    <time class="stamp" hidden></time>
  </div>
  <div class="toolbar" role="group">
    <div class="timeline" hidden><input class="seek" type="range" min="0" max="0" step="0.1" value="0"><span class="elapsed">0:00 / 0:00</span></div>
    <div class="buttons">
      ${button("play", "play")}
      <span class="spacer"></span>
      ${button("mute", "volume-high")}<input class="volume" type="range" min="0" max="1" step="0.05" value="1">
    </div>
  </div>`;

// ---- from bticino_c300x frontend/c300x-media-controls.js ----
const boundedVolume = (value) => Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : 1;
const time = (value) => {
  const seconds = Math.floor(Number.isFinite(value) && value > 0 ? value : 0);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
};

// iOS leaves the volume of media elements to the hardware keys: a value
// written to it is ignored. Only mute works there, so the slider is not shown.
function volumeFixed() {
  try {
    const probe = document.createElement("video");
    probe.volume = 0.5;
    return probe.volume !== 0.5;
  } catch (_error) {
    return false;
  }
}

export class C3X2MediaControls extends HTMLElement {
  constructor() {
    super();
    this.config = { enabled: true, busy: false, live: false, hasAudio: false,
      volume: 1, muted: false, fullscreenAvailable: false, fullscreen: false,
      expandAvailable: false, expanded: false, still: false, caption: "" };
    this.history = new C3X2MediaHistory(() => this.changed(), () => this.dispatchEvent(new Event("archive-refused")));
    this.archiveVolume = 1;
    this.archiveMuted = false;
    this.wasBrowsing = false;
    this.renderedUrl = "";
    this.configuring = false;
    this.historyChanged = false;
  }

  get browsing() { return !!this.history.selected; }

  connectedCallback() {
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" }).innerHTML = MEDIA_CONTROLS_TEMPLATE;
      this.nodes = Object.fromEntries(["archive", "stamp", "caption", "toolbar", "mode", "status", "timeline", "seek",
        "elapsed", "info", "previous", "next", "play", "mute", "volume", "fullscreen", "expand", "close"]
        .map((name) => [name, this.shadowRoot.querySelector(`.${name}`)]));
      this.video = this.shadowRoot.querySelector("video");
      this.volumeFixed = volumeFixed();
      this.img = this.shadowRoot.querySelector("img");
      const on = (name, event, callback) => this.nodes[name].addEventListener(event, callback);
      // A disabled arrow lets clicks through to the picture; a quick second
      // tap on an arrow that just became disabled must not open the window.
      const step = (offset) => { this.navigatedAt = Date.now(); void this.history.step(offset); };
      on("previous", "click", () => step(1));
      on("next", "click", () => step(-1));
      on("play", "click", () => void this.togglePlay());
      on("mute", "click", () => this.setVolume(this.audioVolume, !this.audioMuted));
      on("volume", "input", (event) => this.setVolume(Number(event.target.value), false));
      on("seek", "input", (event) => {
        const value = Number(event.target.value), duration = this.video.duration;
        if (this.isVideo && this.history.url && Number.isFinite(value) && Number.isFinite(duration)) {
          this.video.currentTime = Math.min(duration, Math.max(0, value));
          this.renderTransport();
        }
      });
      const send = (name) => this.dispatchEvent(new Event(name, { bubbles: true, composed: true }));
      on("expand", "click", () => {
        if (this.history.listPromise || Date.now() - (this.navigatedAt || 0) < 700) return;
        if (this.config.expandAvailable && !this.config.expanded) send("media-expand");
      });
      on("close", "click", () => send("media-collapse"));
      on("fullscreen", "click", () => {
        if (this.config.fullscreenAvailable) this.dispatchEvent(new Event("media-fullscreen", { bubbles: true, composed: true }));
      });
      for (const event of ["timeupdate", "durationchange", "loadedmetadata", "play", "pause", "ended", "volumechange"]) {
        this.video.addEventListener(event, () => this.renderTransport());
      }
      for (const media of [this.video, this.img]) media.addEventListener("error", () => {
        if (this.history.url && media.getAttribute("src") === this.history.url) {
          this.history.mediaUnavailable();
        }
      });
    }
    this.configure(this.config);
  }

  configure({ hass, entryId, scope, enabled = true, busy = false, live = false, hasAudio = false,
    volume = 1, muted = false, fullscreenAvailable = false, fullscreen = false,
    expandAvailable = false, expanded = false, still = false, stillAt = null, caption = "" } = {}) {
    const next = { hass, entryId, scope, enabled, busy, live, hasAudio, volume: boundedVolume(volume),
      muted: !!muted, fullscreenAvailable, fullscreen,
      expandAvailable: !!expandAvailable, expanded: !!expanded, still: !!still, stillAt,
      caption: typeof caption === "string" ? caption : "" };
    this.config = next;
    // Always refresh transport/auth, but batch its synchronous invalidations.
    const wasActive = this.history.active;
    this.configuring = true;
    try { this.history.configure({ ...next, connected: this.isConnected }); }
    finally { this.configuring = false; }
    if (!this.nodes) return;
    const signature = JSON.stringify([enabled, busy, live, hasAudio, next.volume,
      next.muted, fullscreenAvailable, fullscreen, next.expandAvailable, next.expanded, next.still, next.stillAt, next.caption, this.history.active,
      hass?.language || hass?.locale?.language || "en"]);
    const changed = this.historyChanged || wasActive !== this.history.active
      || signature !== this.configureSignature;
    this.historyChanged = false;
    this.configureSignature = signature;
    if (changed) this.changed();
  }

  changed() {
    if (this.configuring) { this.historyChanged = true; return; }
    this.render();
    const browsing = this.browsing;
    if (browsing !== this.wasBrowsing) {
      this.wasBrowsing = browsing;
      this.dispatchEvent(new Event("archive-changed", { bubbles: true, composed: true }));
    }
  }

  deactivate() { this.history.deactivate(); }
  get isVideo() { return this.history.selected?.kind === "video"; }
  get audioVolume() { return this.browsing ? this.archiveVolume : this.config.volume; }
  get audioMuted() { return this.browsing ? this.archiveMuted : this.config.muted; }
  label(key) { return mediaLocalize(this.config.hass, key); }

  buttonLabel(name, key) {
    const text = this.label(key);
    this.nodes[name].setAttribute("aria-label", text);
    this.nodes[name].title = text;
  }

  setVolume(value, muted) {
    const volume = boundedVolume(value);
    if (this.browsing) {
      if (!this.isVideo) return;
      this.archiveVolume = volume;
      this.archiveMuted = !!muted;
      this.video.volume = volume;
      this.video.muted = !!muted;
    } else if (this.config.hasAudio) {
      this.config.volume = volume;
      this.config.muted = !!muted;
      this.dispatchEvent(new CustomEvent("media-volume", { detail: { volume, muted: !!muted }, bubbles: true, composed: true }));
    }
    this.renderTransport();
  }

  async togglePlay() {
    if (!this.isVideo || !this.history.url || this.config.busy) return;
    const url = this.history.url;
    if (!this.video.paused) this.video.pause();
    else {
      try { await this.video.play(); }
      catch {
        if (this.history.url === url) {
          this.history.error = "unavailable";
          this.render();
        }
      }
    }
  }

  resetMedia() {
    this.renderedUrl = "";
    this.video.pause();
    this.video.removeAttribute("src");
    this.video.load();
    this.img.removeAttribute("src");
    this.video.hidden = this.img.hidden = true;
  }

  render() {
    if (!this.nodes) return;
    const { history: h, nodes: n, config: c } = this;
    if (this.renderedUrl !== h.url) {
      this.resetMedia();
      this.renderedUrl = h.url;
      if (h.url && h.selected) {
        const media = this.isVideo ? this.video : this.img;
        if (this.isVideo) { media.volume = this.archiveVolume; media.muted = this.archiveMuted; }
        media.src = h.url;
        media.hidden = false;
      }
    }
    n.archive.hidden = !this.browsing;
    n.archive.setAttribute("aria-busy", String(!!h.mediaAbort));
    const available = c.enabled && h.active && !c.busy;
    n.previous.hidden = !available;
    n.next.hidden = !available;
    n.previous.disabled = !!h.listPromise || (!!h.unsubscribe && !h.dirty && h.neighbour(1) >= h.items.length);
    n.next.disabled = !this.browsing || !!h.listPromise;
    n.expand.hidden = !c.expandAvailable || c.expanded;
    n.close.hidden = !c.expanded;
    this.buttonLabel("expand", "expand");
    this.buttonLabel("close", "close");
    n.fullscreen.hidden = !c.fullscreenAvailable;
    n.fullscreen.disabled = !c.fullscreenAvailable;
    n.fullscreen.setAttribute("aria-pressed", String(!!c.fullscreen));
    n.fullscreen.querySelector("ha-icon").setAttribute("icon", c.fullscreen ? "mdi:fullscreen-exit" : "mdi:fullscreen");
    n.toolbar.setAttribute("aria-label", this.label("controls"));
    for (const name of ["previous", "next"]) this.buttonLabel(name, name);
    this.buttonLabel("fullscreen", c.fullscreen ? "exit_fullscreen" : "fullscreen");
    n.mode.textContent = this.browsing ? this.label(h.selected.kind)
      : c.live ? this.label("live") : c.still ? this.label("image") : "";
    n.mode.title = n.mode.textContent;
    n.status.textContent = h.error ? this.label(h.error) : h.mediaAbort || h.listPromise ? this.label("loading") : "";
    n.status.title = n.status.textContent;
    n.status.hidden = !n.status.textContent;
    n.info.hidden = !n.mode.textContent && !n.status.textContent;
    // A saved item says what it shows itself; the still, what the card was told about it.
    // A recording with speech shows the words, in quotation marks; otherwise what the picture shows.
    const said = this.browsing && h.selected.transcript;
    const caption = said ? `\u201c${said}\u201d` : this.browsing ? h.selected.description || "" : c.still ? c.caption : "";
    n.caption.textContent = n.caption.title = caption;
    n.caption.hidden = !caption;
    n.stamp.hidden = !this.isVideo;
    if (this.isVideo) n.toolbar.setAttribute("data-dated", "");
    else n.toolbar.removeAttribute("data-dated");
    if (h.selected) {
      const date = mediaStamp(c.hass, h.selected.at), label = `${this.label(h.selected.kind)}: ${date}`;
      this.img.alt = label;
      this.video.setAttribute("aria-label", label);
      if (this.isVideo) {
        n.stamp.textContent = mediaStamp(c.hass, h.selected.at);
        n.stamp.dateTime = new Date(h.selected.at * 1000).toISOString();
      }
    }
    this.renderTransport();
  }

  renderTransport() {
    if (!this.nodes) return;
    const { nodes: n, video, config: c } = this;
    const isVideo = this.isVideo, audio = isVideo || (!this.browsing && c.hasAudio);
    n.play.hidden = n.timeline.hidden = !isVideo;
    n.play.disabled = !this.history.url || c.busy;
    const playing = isVideo && !video.paused && !video.ended;
    this.buttonLabel("play", playing ? "pause" : "play");
    n.play.querySelector("ha-icon").setAttribute("icon", playing ? "mdi:pause" : "mdi:play");
    n.mute.hidden = !audio;
    n.volume.hidden = !audio || this.volumeFixed;
    this.buttonLabel("mute", this.audioMuted ? "unmute" : "mute");
    n.mute.setAttribute("aria-pressed", String(!!this.audioMuted));
    n.mute.querySelector("ha-icon").setAttribute("icon", this.audioMuted || !this.audioVolume ? "mdi:volume-off" : "mdi:volume-high");
    n.volume.value = String(this.audioVolume);
    n.volume.setAttribute("aria-label", this.label("volume"));
    n.volume.title = this.label("volume");
    const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : 0;
    n.seek.max = String(duration);
    n.seek.disabled = !isVideo || !duration || !this.history.url;
    n.seek.value = String(Math.min(duration, video.currentTime || 0));
    n.seek.setAttribute("aria-label", this.label("seek"));
    n.seek.setAttribute("aria-valuetext", `${time(video.currentTime)} / ${time(duration)}`);
    n.elapsed.textContent = `${time(video.currentTime)} / ${time(duration)}`;
    n.toolbar.hidden = n.play.hidden && n.mute.hidden;
    if (n.toolbar.hidden) n.caption.removeAttribute("data-raised");
    else n.caption.setAttribute("data-raised", "");
  }
}

if (!customElements.get("c3x2-media-controls")) customElements.define("c3x2-media-controls", C3X2MediaControls);

// ---- from bticino_c300x frontend/c300x-stream-snapshots.js ----
async function waitForBusyPreview(seconds, signal) {
  if (seconds === "0" || signal.aborted) return;
  await new Promise(resolve => {
    const done = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", done);
      resolve();
    };
    const timer = setTimeout(done, Number(seconds) * 1000);
    signal.addEventListener("abort", done, {once: true});
  });
}

// Snapshot metadata triggers a read; the archive still proves the source.
export class C3X2StreamSnapshots {
  constructor({ getHass, showPreview, onRefused }) {
    this.getHass = getHass;
    this.showPreview = showPreview;
    this.onRefused = onRefused;
    this.previewKey = "";
    this.url = "";
  }

  update({ entryId, scope, stationPreview = false, attributes = {} }) {
    const hass = this.getHass();
    const capturedAt = attributes.stream_snapshots === true && attributes.snapshot_latest ? Number(attributes.snapshot_captured_at) : 0;
    const station = stationPreview === true && capturedAt > 0;
    const query = station ? "station-latest" : scopeQuery(scope);
    const retention = Math.min(365, Math.max(1, Number(attributes.snapshot_retention_days) || 14));
    const expires = capturedAt * 1000 + retention * 86400000;
    const key = entryId && query && capturedAt > 0 && Number.isFinite(expires) && expires > Date.now()
      ? JSON.stringify([entryId, query, attributes.snapshot_latest, capturedAt, expires,
        hass?.user?.id, hass?.user?.is_admin, hass?.user?.is_owner]) : "";
    if (key === this.previewKey && (!key || this.auth === hass?.auth && this.connection === hass?.connection)) return;

    this.clearPreview(false);
    // Commit the new key before notifying the card, which can render synchronously.
    this.previewKey = key;
    this.auth = hass?.auth;
    this.connection = hass?.connection;
    this.showPreview("", 0);
    if (!key || this.previewKey !== key) return;
    void this.loadPreview(hass, entryId, query, retention, key, {station, capturedAt, expires, id: attributes.snapshot_latest});
  }

  expireAt(key, expires) {
    // Long retention periods exceed the browser timer limit. Expiration is
    // entirely local and never fetches another image.
    const expire = () => {
      if (this.previewKey !== key) return;
      if (expires <= Date.now()) this.clearPreview();
      else this.expiryTimer = setTimeout(expire, Math.min(expires - Date.now(), 2147483647));
    };
    expire();
  }

  async loadPreview(hass, entryId, query, retention, key, preview) {
    const controller = new AbortController();
    this.previewAbort = controller;
    const timeout = setTimeout(() => controller.abort(), 10000);
    controller.signal.addEventListener("abort", () => clearTimeout(timeout), { once: true });
    try {
      const current = () => !controller.signal.aborted && this.previewKey === key;
      let retried = false;
      const fetchScoped = async item => {
        const fetch = () => fetchHistory(hass, entryId, query, item, controller.signal);
        try {
          return await fetch();
        } catch (error) {
          if (retried || error?.status !== 429 || !/^[012]$/.test(error.retryAfter) || !current()) throw error;
          retried = true;
          await waitForBusyPreview(error.retryAfter, controller.signal);
          if (!current() || preview.expires <= Date.now()) throw error;
          return fetch();
        }
      };
      if (preview.station) {
        const url = `/api/bticino_c3x2/snapshots/${encodeURIComponent(entryId)}/latest`;
        const response = await hass.fetchWithAuth(url, {signal: controller.signal});
        if (!response.ok || response.headers.get("Content-Type")?.split(";")[0] !== "image/jpeg"
          || response.headers.get("X-Bticino-Snapshot-Id") !== preview.id) return;
        const blob = await response.blob();
        if (!current() || preview.expires <= Date.now()) return;
        this.url = URL.createObjectURL(blob);
        this.showPreview(this.url, preview.capturedAt);
        this.expireAt(key, preview.expires);
        return;
      }
      const list = await fetchScoped(null);
      const items = scopedHistoryItems(JSON.parse(await list.text()), query);
      const image = items.find(item => item.kind === "image");
      if (!current() || !image) return;
      const expires = Math.min(image.expires_at, image.at + retention * 86400) * 1000;
      if (expires <= Date.now()) return;
      const blob = await fetchScoped(image);
      if (!current() || expires <= Date.now()) return;
      this.url = URL.createObjectURL(blob);
      this.showPreview(this.url, image.at);
      this.expireAt(key, expires);
    } catch (error) {
      if (!controller.signal.aborted && this.previewKey === key && error?.status !== 429
        && archiveRefusal(error)) this.onRefused?.();
    } finally {
      clearTimeout(timeout);
    }
  }

  clearPreview(notify = true, keepKey = false) {
    this.previewAbort?.abort();
    this.previewAbort = null;
    clearTimeout(this.expiryTimer);
    this.expiryTimer = null;
    if (this.url) URL.revokeObjectURL(this.url);
    this.url = "";
    if (!keepKey) this.previewKey = "";
    if (notify) this.showPreview("", 0);
  }

  // A card taken off the page keeps a loaded image for when it is shown
  // again; a download still running is given up and starts again then.
  suspend() {
    if (!this.url) this.clearPreview(false);
  }

  dispose() {
    this.clearPreview();
  }
}

// Adapted from bticino_c300x frontend/c300x-picture-controls.js for scoped live sessions.
const pictureRanges = {
  brightness: [0, 100, 10], contrast: [0, 100, 10], saturation: [0, 100, 10],
  sharpness: [-1, 3, 1], hue: [-128, 127, 1],
};
const pictureKeys = Object.keys(pictureRanges);

export class C3X2PictureControls extends HTMLElement {
  constructor() {
    super();
    this.generation = 0;
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `<style>
      :host {position:absolute;inset:4px 8px;pointer-events:none;z-index:2;color:white;font:inherit}
      :host([hidden]),[hidden]{display:none!important}
      button,section {pointer-events:auto;color:white}
      button {background:#202124;position:absolute;left:0;bottom:clamp(0px,100% - 36px,48px);border:0;border-radius:50%;width:36px;height:36px;cursor:pointer}
      section {position:absolute;bottom:clamp(0px,100% - 225px,48px);left:42px;
        box-sizing:border-box;width:min(200px,100% - 42px);max-height:min(225px,100%);
        overflow:auto;overscroll-behavior:contain;padding:4px;border-radius:6px;background:#202124}
      :host([live]) section {background:rgb(32 33 36/.5);text-shadow:0 0 2px #000,0 0 2px #000,0 1px 3px #000}
      label {display:grid;grid-template-columns:1fr auto;font-size:12px}
      input {grid-column:1/-1;width:100%;margin:0}
      section button {position:static;width:100%;height:30px;border-radius:4px;background:#ffffff25;font:inherit;font-size:12px}
      p {margin:0;font-size:12px}
    </style><button type="button" aria-expanded="false" aria-controls="settings"><ha-icon icon="mdi:tune"></ha-icon></button>
    <section id="settings" hidden><small hidden></small><p role="status"></p>${pictureKeys.map(k =>
      `<label><span></span><output></output><input type="range" data-key="${k}"></label>`).join("")}<button type="button" hidden></button></section>`;
    this.button = root.querySelector("button");
    this.panel = root.querySelector("section");
    this.status = root.querySelector("p");
    this.resetButton = this.panel.querySelector("button");
    this.resetButton.onclick = () => void this.request({reset:true});
    this.inputs = [...root.querySelectorAll("input")];
    this.button.onclick = () => {
      if (this.open) { this.close(); return; }
      this.setOpen(true);
      void this.request({});
    };
    for (const input of this.inputs) {
      const [min, max, step] = pictureRanges[input.dataset.key];
      Object.assign(input, {min, max, step});
      input.oninput = () => { input.previousElementSibling.value = input.value + (step === 10 ? "%" : ""); };
      input.onchange = () => void this.request({control: input.dataset.key, value: Number(input.value)});
    }
  }

  configure(hass, cameraId, session) {
    if (cameraId !== this.cameraId || session !== this.session) this.close();
    this.session = session;
    this.hass = hass;
    this.cameraId = cameraId;
    // Called on every Home Assistant update: touch the DOM only for a change.
    if (this.hidden !== !session) this.hidden = !session;
    const title = mediaLocalize(hass, "picture");
    const profile = hass.states?.[cameraId]?.attributes?.picture_profile;
    const caption = this.panel.querySelector("small");
    const name = ["day", "night"].includes(profile) ? mediaLocalize(hass, "picture_" + profile) : "";
    if (caption.textContent !== name) caption.textContent = name;
    if (caption.hidden !== !name) caption.hidden = !name;
    const reset = mediaLocalize(hass, "picture_reset");
    if (this.resetButton.textContent !== reset) this.resetButton.textContent = reset;
    if (this.button.title !== title) this.button.title = title;
    if (this.button.getAttribute("aria-label") !== title) this.button.setAttribute("aria-label", title);
    for (const input of this.inputs) {
      const label = input.parentElement.firstElementChild;
      const text = mediaLocalize(hass, input.dataset.key);
      if (label.textContent !== text) label.textContent = text;
    }
  }

  disconnectedCallback() { this.close(); }
  close() {
    this.generation++;
    this.values = null;
    this.setOpen(false);
  }

  get open() { return !this.panel.hidden; }
  // Every open and close, also the ones the panel does on its own, is told:
  // the card hides the media toolbar under the open panel.
  setOpen(open) {
    this.panel.hidden = !open;
    this.button.setAttribute("aria-expanded", String(open));
    this.dispatchEvent(new Event("picture-toggle"));
  }

  async request(fields) {
    if (this.panel.hidden || !this.cameraId) return;
    const generation = ++this.generation;
    this.resetButton.disabled = true;
    this.resetButton.hidden = !this.values;
    for (const input of this.inputs) {
      input.disabled = true;
      input.parentElement.hidden = !this.values || !(input.dataset.key in this.values);
    }
    this.status.textContent = mediaLocalize(this.hass, "loading");
    try {
      const result = await this.hass.callWS({type:"call_service",domain:"bticino_c3x2",
        service:"camera_picture",service_data:{entity_id:this.cameraId,picture_session:this.session,...fields},return_response:true});
      if (generation !== this.generation) return;
      const values = result?.response;
      const keys = pictureKeys.filter(k => Object.hasOwn(values || {}, k));
      if (!keys.length || !keys.every(k => {
        const [min, max, step] = pictureRanges[k];
        return Number.isInteger(values[k]) && values[k] >= min && values[k] <= max && (values[k] - min) % step === 0;
      })) throw Error();
      this.status.textContent = "";
      this.show(this.values = values);
    } catch (error) {
      if (generation !== this.generation) return;
      // Not applied or busy: the station kept the last confirmed values, so
      // the sliders stay; anything else ends them.
      const key = error?.translation_key;
      const kept = key === "picture_not_applied" || key === "picture_busy";
      this.status.textContent = mediaLocalize(this.hass, kept ? key : "picture_unavailable");
      this.show(kept && this.values);
    }
  }

  show(values) {
    this.resetButton.hidden = this.resetButton.disabled = !values;
    for (const input of this.inputs) {
      input.parentElement.hidden = input.disabled = !values || !Object.hasOwn(values, input.dataset.key);
      if (input.disabled) continue;
      input.value = values[input.dataset.key];
      input.oninput();
    }
  }
}
if (!customElements.get("c3x2-picture-controls")) customElements.define("c3x2-picture-controls", C3X2PictureControls);

// ---- from bticino_c300x frontend/c300x-picture-frame.js ----
// The card's picture frame has the shape of the camera picture. Only the
// playing stream knows its size, which depends on the camera settings of the
// device, so the browser remembers it per camera: the card then has the right
// shape before the next stream starts and does not jump when it does.
// The CSS fallback matches the station's 720x576 pictures. A stream sets its
// measured ratio; saved and archive images never change it.
const PROPERTY = "--c3x2-picture-ratio";
const storageKey = (entityId) => `c3x2-picture-ratio:${entityId}`;

export function c3x2PictureRatio(width, height) {
  const ratio = Number(width) / Number(height);
  return width > 0 && height > 0 && ratio >= 0.5 && ratio <= 3
    ? Math.round(ratio * 10000) / 10000 : null;
}

function stored(entityId) {
  try {
    const ratio = Number(globalThis.localStorage?.getItem(storageKey(entityId)));
    return ratio >= 0.5 && ratio <= 3 ? ratio : null;
  } catch (_error) {
    return null;
  }
}

function remember(entityId, ratio) {
  try {
    globalThis.localStorage?.setItem(storageKey(entityId), String(ratio));
  } catch (_error) {
    // Private windows and full storage: the frame still follows this stream.
  }
}

// `entityId` is a function: the camera is known only once Home Assistant is,
// and the card can be given another one. The card applies the stored shape of
// a new camera itself.
export function c3x2FollowPictureSize(host, video, entityId) {
  let shown = "";
  const apply = (ratio) => {
    if (ratio) host.style.setProperty(PROPERTY, String(ratio));
    else host.style.removeProperty(PROPERTY);
  };
  const follow = () => {
    const ratio = c3x2PictureRatio(video.videoWidth, video.videoHeight);
    if (!ratio) return;
    apply(ratio);
    const id = entityId();
    if (id && stored(id) !== ratio) remember(id, ratio);
  };
  const sync = () => {
    const id = entityId() || "";
    if (id === shown) return;
    shown = id;
    apply(id ? stored(id) : null);
  };
  sync();
  video.addEventListener("loadedmetadata", follow);
  video.addEventListener("resize", follow);
}


// ---- from bticino_c300x frontend/c300x-ringback-tone.js ----
const C3X2_RINGBACK_DEFAULT_VOLUME = 0.12;
const C3X2_RINGBACK_ON_MS = 700;
const C3X2_RINGBACK_OFF_MS = 1300;

function c3x2AudioContext() {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  return AudioContextClass ? new AudioContextClass() : null;
}

function c3x2RingbackVolume(value) {
  const numberValue = Number(value);
  if (!Number.isFinite(numberValue)) {
    return C3X2_RINGBACK_DEFAULT_VOLUME;
  }
  return Math.min(Math.max(numberValue / 100, 0), 1);
}

export class C3X2RingbackTone {
  constructor({ getEnabled, getVolume } = {}) {
    this._getEnabled = getEnabled || (() => true);
    this._getVolume = getVolume || (() => C3X2_RINGBACK_DEFAULT_VOLUME * 100);
    this._context = null;
    this._gain = null;
    this._oscillators = [];
    this._timer = null;
    this._active = false;
  }

  start() {
    if (this._active || !this._getEnabled()) {
      return;
    }
    this._context = this._context || c3x2AudioContext();
    if (!this._context) {
      return;
    }
    this._active = true;
    this._playPulse();
  }

  stop() {
    this._active = false;
    if (this._timer) {
      window.clearTimeout(this._timer);
      this._timer = null;
    }
    this._stopOscillators();
  }

  dispose() {
    this.stop();
    const context = this._context;
    this._context = null;
    context?.close().catch(() => undefined);
  }

  _playPulse() {
    if (!this._active || !this._context) {
      return;
    }
    if (this._context.state === "suspended") {
      this._context.resume().catch(() => undefined);
    }
    this._stopOscillators();
    this._gain = this._context.createGain();
    this._gain.gain.value = c3x2RingbackVolume(this._getVolume());
    this._gain.connect(this._context.destination);
    this._oscillators = [440, 480].map((frequency) => {
      const oscillator = this._context.createOscillator();
      oscillator.type = "sine";
      oscillator.frequency.value = frequency;
      oscillator.connect(this._gain);
      oscillator.start();
      return oscillator;
    });
    this._timer = window.setTimeout(() => {
      this._stopOscillators();
      this._timer = window.setTimeout(() => this._playPulse(), C3X2_RINGBACK_OFF_MS);
    }, C3X2_RINGBACK_ON_MS);
  }

  _stopOscillators() {
    for (const oscillator of this._oscillators) {
      try {
        oscillator.stop();
      } catch (_err) {
        // Already stopped.
      }
      oscillator.disconnect();
    }
    this._oscillators = [];
    if (this._gain) {
      this._gain.disconnect();
      this._gain = null;
    }
  }
}

const TEMPLATE = `
  <style>
    :host { display: block; height: auto; container-type: inline-size; }
    dialog.window {
      display: block; position: static; width: auto; height: auto; max-width: none;
      max-height: none; margin: 0; padding: 0; border: 0; background: none;
      color: inherit; overflow: visible;
    }
    dialog.window[open] {
      position: fixed; inset: 0; margin: auto;
      --dialog-ratio: var(--c3x2-picture-ratio, 720 / 576);
      width: min(96vw, 1280px, calc((94vh - 64px) * var(--dialog-ratio)));
      height: fit-content; max-height: 94vh; container-type: inline-size;
    }
    dialog.window::backdrop { background: rgb(0 0 0 / .72); }
    dialog.window[open]:has(.snapshot-preview:not([hidden])) {
      --dialog-ratio: var(--snapshot-ratio, var(--c3x2-picture-ratio, 720 / 576));
    }
    ha-card { overflow: hidden; height: auto; display: flex; flex-direction: column; }
    .media {
      position: relative; width: 100%; flex: 0 0 auto; aspect-ratio: var(--c3x2-picture-ratio, 720 / 576);
      background: #111; min-height: 0;
    }
    c3x2-media-controls { position: absolute; inset: 0; z-index: 1; }
    ha-card:fullscreen {
      width: 100%; height: 100%; border-radius: 0;
      background: var(--card-background-color, #fff);
    }
    ha-card:fullscreen .media { flex: 1 1 0; aspect-ratio: auto; }
    .media > .player { position: absolute; inset: 0; display: block; width: 100%; height: 100%; object-fit: contain; }
    .empty {
      position: absolute; inset: 0; display: flex; align-items: center;
      justify-content: center; color: var(--secondary-text-color); font-size: 14px;
      pointer-events: none;
    }
    .snapshot-preview {
      position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain;
      pointer-events: none; z-index: 1;
    }
    /* Ring video can have a different shape from the saved picture. */
    ha-card:not(:fullscreen) .media:has(> .snapshot-preview:not([hidden])) {
      aspect-ratio: var(--snapshot-ratio, var(--c3x2-picture-ratio, 720 / 576));
    }
    dialog.window[open] ha-card:not(:fullscreen) .media:has(> .snapshot-preview:not([hidden])) {
      aspect-ratio: var(--dialog-ratio);
    }
    [hidden] { display: none !important; }
    .body {
      min-height: 48px; padding: 4px 16px; display: grid;
      grid-template-columns: auto minmax(0, 1fr) auto;
      grid-template-areas: "controls text devices";
      align-items: center; flex: 0 0 auto; gap: 8px;
    }
    .row-actions { grid-area: controls; display: flex; align-items: center; gap: 8px; }
    .row-action, .device-action {
      display: flex; align-items: center; justify-content: center; width: 40px;
      height: 40px; margin: 0; padding: 0; border: 0; color: var(--state-icon-color);
      background: color-mix(in srgb, var(--state-icon-color) 14%, transparent);
      flex: 0 0 auto; --mdc-icon-size: 24px; border-radius: 50%; cursor: pointer;
      font: inherit;
      transition: background-color 140ms ease, color 140ms ease, transform 140ms ease;
    }
    .device-actions { grid-area: devices; display: flex; gap: 8px; justify-self: end; }
    .light-action[data-time] { position: relative; color: var(--warning-color); }
    .light-action[data-time]::after { content: attr(data-time); position: absolute; bottom: -5px; background: var(--card-background-color); font-size: 11px; }
    .rtc-stats { padding: 4px 12px; font-size: 12px; font-variant-numeric: tabular-nums; }
    .device-action:disabled { color: var(--disabled-text-color); cursor: default; }
    .device-action[aria-busy="true"] { color: var(--primary-color); }
    .row-action.answerable {
      color: var(--warning-color, var(--primary-color));
      background: color-mix(in srgb, var(--warning-color, var(--primary-color)) 20%, transparent);
      animation: c3x2-ring 900ms ease-in-out infinite, c3x2-answer-glow 1400ms ease-in-out infinite;
    }
    .row-action.recording {
      position: relative; color: var(--error-color);
      background: color-mix(in srgb, var(--error-color) 18%, transparent);
      animation: c3x2-record-breathe 1300ms ease-in-out infinite;
    }
    .row-action.blocked {
      color: var(--disabled-text-color);
      background: color-mix(in srgb, var(--disabled-text-color) 14%, transparent);
      cursor: default;
    }
    .row-action.recording::after {
      content: ""; position: absolute; top: 7px; right: 7px; width: 8px; height: 8px;
      border-radius: 50%; background: var(--error-color);
      animation: c3x2-record-dot 1100ms ease-out infinite;
    }
    @keyframes c3x2-ring {
      0%, 100% { transform: rotate(0deg) scale(1); }
      18% { transform: rotate(-12deg) scale(1.03); }
      36% { transform: rotate(10deg) scale(1.03); }
      54% { transform: rotate(-7deg) scale(1.02); }
      72% { transform: rotate(5deg) scale(1.01); }
    }
    @keyframes c3x2-answer-glow {
      0%, 100% { box-shadow: 0 0 0 0 color-mix(in srgb, var(--warning-color, var(--primary-color)) 0%, transparent); }
      45% { box-shadow: 0 0 0 8px color-mix(in srgb, var(--warning-color, var(--primary-color)) 18%, transparent); }
    }
    @keyframes c3x2-record-breathe { 0%, 100% { transform: scale(1); } 50% { transform: scale(1.05); } }
    @keyframes c3x2-record-dot {
      0% { opacity: 1; box-shadow: 0 0 0 0 color-mix(in srgb, var(--error-color) 45%, transparent); }
      100% { opacity: .35; box-shadow: 0 0 0 8px color-mix(in srgb, var(--error-color) 0%, transparent); }
    }
    .mic-action {
      display: flex; align-items: center; justify-content: center; width: 36px; height: 36px;
      margin: 0; padding: 0; border: 0; color: var(--state-icon-color);
      background: color-mix(in srgb, var(--state-icon-color) 14%, transparent);
      flex: 0 0 auto; --mdc-icon-size: 22px; border-radius: 50%; cursor: pointer; font: inherit;
    }
    .mic-action.muted {
      color: var(--warning-color, var(--primary-color));
      background: color-mix(in srgb, var(--warning-color, var(--primary-color)) 18%, transparent);
    }
    .mic-action.blocked { color: var(--disabled-text-color); cursor: default; }
    .remote-audio { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }
    .row-action:focus-visible, .mic-action:focus-visible, .device-action:focus-visible {
      outline: 2px solid var(--primary-color); outline-offset: 2px;
    }
    .entity-text { grid-area: text; min-width: 0; }
    .title {
      font-size: 14px; font-weight: 400; line-height: 20px; color: var(--primary-text-color);
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .secondary {
      min-width: 0; min-height: 18px; color: var(--secondary-text-color); font-size: 13px;
      line-height: 18px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .secondary.error { color: var(--error-color); white-space: normal; overflow-wrap: anywhere; }
    .secondary.notice { color: var(--warning-color, var(--secondary-text-color)); }
    @container (max-width: 420px) {
      .body { padding-inline: 12px; gap: 6px; }
      .row-actions, .device-actions { gap: 6px; }
      .row-action, .device-action { width: 36px; height: 36px; --mdc-icon-size: 22px; }
    }
    @container (max-width: 280px) {
      .body { padding-inline: 8px; }
      .row-actions, .device-actions { gap: 4px; }
      .row-action, .device-action { width: 32px; height: 32px; --mdc-icon-size: 20px; }
    }
    @container (max-width: 239px) {
      .body {
        grid-template-columns: minmax(0, 1fr) auto;
        grid-template-areas: "text text" "controls devices"; row-gap: 4px;
      }
    }
    .quick-replies { display: flex; flex-wrap: wrap; gap: 8px; padding: 0 16px 12px; }
    .quick-replies[hidden] { display: none; }
    .quick-reply {
      max-width: 100%; min-height: 32px; padding: 4px 12px;
      border: 1px solid var(--divider-color, rgba(127, 127, 127, .4));
      border-radius: 16px; background: none; color: var(--primary-text-color);
      font: inherit; font-size: 14px; line-height: 20px;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; cursor: pointer;
    }
    .quick-reply:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
    dialog[open] .event-history, ha-card:fullscreen .event-history {display:none}
    .event-history {border-top:1px solid var(--divider-color);padding:10px 16px}
    .event-history summary {cursor:pointer;font-weight:500}
    .event-history ol {list-style:none;padding:0;margin:6px 0 0;max-height:240px;overflow:auto}
    .event-history li {display:grid;grid-template-columns:auto 1fr;gap:2px 12px;padding:7px 0}
    .event-history time,.event-history small {color:var(--secondary-text-color);font-variant-numeric:tabular-nums}
    .event-history small {grid-column:2;overflow-wrap:anywhere}
    .quick-reply:disabled { opacity: .5; cursor: default; }
  </style>
  <dialog class="window" role="none">
    <ha-card>
      <audio class="remote-audio" autoplay playsinline></audio>
      <div class="media">
        <div class="empty"></div>
        <img class="snapshot-preview" alt="" hidden>
        <c3x2-picture-controls hidden></c3x2-picture-controls>
        <c3x2-media-controls></c3x2-media-controls>
      </div>
      <div class="body">
        <div class="row-actions">
          <button class="row-action" type="button">
            <ha-icon class="action-icon" icon="mdi:play"></ha-icon>
          </button>
          <button class="mic-action" type="button" hidden>
            <ha-icon class="mic-icon" icon="mdi:microphone"></ha-icon>
          </button>
          <button class="device-action home-call-action" type="button" hidden>
            <ha-icon class="home-call-icon" icon="mdi:phone-outgoing"></ha-icon>
          </button>
        </div>
        <div class="entity-text">
          <div class="title"></div>
          <div class="secondary"></div>
        </div>
        <div class="device-actions"></div>
      </div>
      <div class="quick-replies" hidden></div>
      <div class="rtc-stats" hidden></div>
      <details class="event-history" hidden><summary></summary><ol></ol></details>
    </ha-card>
  </dialog>
`;

// ---- from bticino_c300x frontend/c300x-quick-replies.js ----
// Sentences Home Assistant says to the visitor while a call rings: one button
// each, from the card's `quick_replies`. A tap answers the call, says the
// sentence and hangs up (action bticino_c3x2.reply_to_call).
const QUICK_REPLY_LIMIT = 5;
const QUICK_REPLY_LENGTH = 200;
const NOTICE_MS = 5000;

export function quickReplies(config) {
  const list = Array.isArray(config?.quick_replies) ? config.quick_replies : [];
  const seen = new Set();
  return list
    .map((text) => (typeof text === "string" ? text.replace(/\s+/g, " ").trim() : ""))
    .filter((text) => text && text.length <= QUICK_REPLY_LENGTH && !seen.has(text) && seen.add(text))
    .slice(0, QUICK_REPLY_LIMIT);
}

// Home Assistant sends an action's error in English; its translation is asked
// for separately, like Home Assistant's own pages do.
async function translatedError(hass, err) {
  const { translation_domain: domain, translation_key: key } = err || {};
  if (domain && key) {
    try {
      const localize = await hass.loadBackendTranslation("exceptions", domain);
      const text = localize(`component.${domain}.exceptions.${key}.message`, err.translation_placeholders);
      if (text) return text;
    } catch { /* the English message below */ }
  }
  return err?.message || `${err}`;
}

// ---- from bticino_c300x frontend/c300x-doorbell-call-card.js ----
// The call notification opens the dashboard with this parameter, naming the
// station's camera: the first card that shows its call answers it, once.
const LAUNCH_PARAM = "c3x2_ring_answer";

export function launchTarget(search) {
  return (new URLSearchParams(search || "").get(LAUNCH_PARAM) || "").trim();
}

// The call that rang when a card first took the link, null for none. The link
// is for that call alone; another call uses it up.
let launchCall;

// Taken out of the address before the call is answered: no second card and no
// reload of the page answers again.
function consumeLaunch() {
  launchCall = undefined;
  const url = new URL(globalThis.location.href);
  url.searchParams.delete(LAUNCH_PARAM);
  globalThis.history.replaceState(globalThis.history.state, "", `${url.pathname}${url.search}${url.hash}`);
}

// A passive station view. Only read state objects available to this dashboard.
// The diagnostics card shows the "Active session" sensor in the words Home
// Assistant uses for it: its state, attribute names and attribute values.
export function sessionPanel(hass, config) {
  const found = resolve(hass, config.station);
  const text = TEXT[mediaLanguage(hass)];
  const active = found.sessionError && hass.states[found.sessionError];
  const panel = { title: config.title || [deviceName(found.station), text.type_diagnostics].filter(Boolean).join(" · "), rows: [] };
  if (!found.station || !active || active.state === "unavailable") {
    panel.status = !found.station ? text.missing : !active ? text.missing_sensor : text.unavailable;
    return panel;
  }
  const a = active.attributes || {};
  const known = value => value != null && !["unknown", "unavailable"].includes(value);
  const label = key => hass.formatEntityAttributeName?.(active, key) || key;
  const value = (key, shown) => known(shown) ? String(hass.formatEntityAttributeValue?.(active, key, shown) ?? shown) : "";
  const state = shown => hass.formatEntityState?.(active, shown) || shown;
  const yes = shown => hass.localize?.(shown ? "ui.common.yes" : "ui.common.no") || String(shown);
  panel.status = [state(active.state), a.phase && value("phase", a.phase)].filter(Boolean).join(" · ");
  const row = (key, shown, warning = false) => {
    if (known(shown) && shown !== "") panel.rows.push([label(key), String(shown), warning]);
  };
  const number = new Intl.NumberFormat(mediaLanguage(hass), { maximumFractionDigits: 2 });
  const time = ms => Number.isFinite(ms) ? number.format(ms / 1000) + " s" : null;
  if (Number.isFinite(a.session_duration)) {
    const updated = Date.parse(active.last_updated);
    panel.started = (Number.isFinite(updated) ? updated : Date.now()) - a.session_duration * 1000;
    panel.elapsed = () => number.format(Math.max(0, Math.floor((Date.now() - panel.started) / 1000)));
    row("session_duration", panel.elapsed());
  }
  row("session_origin", value("session_origin", a.session_origin));
  if (a.recipient) row("recipient", value("recipient", a.recipient));
  if (a.phase === "answered" && active.state === "outdoor_call") {
    const hint = a.answer_evidence === "inferred" ? " (" + value("answer_evidence", a.answer_evidence) + ")" : "";
    row("answer_source", value("answer_source", a.answer_source) + hint);
  }
  if (known(a.last_answer_source) && !a.answer_source) row("last_answer_source", value("last_answer_source", a.last_answer_source));
  if (a.intercom_kind) {
    row("intercom_kind", [value("intercom_kind", a.intercom_kind), value("intercom_direction", a.intercom_direction)]
      .filter(Boolean).join(" · "));
  }
  row("intercom_peer", a.intercom_peer);
  row("active_camera", a.active_camera);
  if (a.display_busy != null) row("display_busy", yes(a.display_busy), a.display_busy === true);
  if (known(a.scs_state)) {
    row("scs_state", [a.scs_state, a.scs_context && value("scs_context", a.scs_context)].filter(Boolean).join(" · "));
  }
  if (a.scs_codes?.length > 1) row("scs_codes", a.scs_codes.join(" → "));
  if (active.state === "view" || (active.state === "outdoor_call" && (a.recipient === "ha" || a.ha_picture_received))) {
    row("ha_picture_received", yes(!!a.ha_picture_received));
    row("first_picture_ms", value("first_picture_ms", a.first_picture_ms));
  }
  if (a.last_media_event) row("last_media_event", value("last_media_event", a.last_media_event));
  if (known(a.last_session_error)) {
    row("last_session_error", value("last_session_error", a.last_session_error), true);
    if (a.last_error_stage) row("last_error_stage", value("last_error_stage", a.last_error_stage));
  }
  const prev = a.previous_session;
  if (prev) {
    // How a session ended has no attribute of its own: the card names it.
    const details = [state(prev.kind), time(prev.duration_ms), prev.answer && value("answer_source", prev.answer),
      prev.end !== "idle" && (text["end_" + prev.end] || prev.end),
      prev.first_picture_ms != null && label("first_picture_ms") + " " + value("first_picture_ms", prev.first_picture_ms),
      prev.scs_codes?.length && "SCS " + prev.scs_codes.join(" → "),
      prev.error && value("last_session_error", prev.error)];
    row("previous_session", details.filter(Boolean).join(" · "));
  }
  return panel;
}

const EVENT_HISTORY = "bticino_c3x2/events/subscribe";

// The station's recent events, which Home Assistant sends only to a card that
// shows them. A subscription that ended or was refused is asked for again
// only once the entity's state changes, as after a reload.
export class C3X2EventHistory {
  constructor(onChange = () => {}) {
    this.onChange = onChange;
    this.events = [];
    this.version = 0;
    this.generation = 0;
  }

  configure(hass, entityId) {
    const state = entityId ? hass?.states?.[entityId] : null;
    const connection = state && state.state !== "unavailable" ? hass.connection : null;
    if (connection === this.connection && entityId === this.entityId && (this.active || state === this.ended)) return;
    this.release();
    Object.assign(this, { connection, entityId });
    if (typeof connection?.subscribeMessage !== "function") return;
    this.active = true;
    const generation = this.generation;
    const end = () => {
      if (generation !== this.generation) return;
      this.release();
      this.ended = state;
      this.onChange();
    };
    connection.subscribeMessage((message) => {
      if (generation !== this.generation) return;
      if (message?.closed) end();
      else if (Array.isArray(message?.events)) {
        this.events = message.events.slice(0, 25);
        this.version++;
        this.onChange();
      }
    }, { type: EVENT_HISTORY, entity_id: entityId }).then((unsubscribe) => {
      if (generation === this.generation) this.unsubscribe = unsubscribe;
      else Promise.resolve(unsubscribe?.()).catch(() => {});
    }, end);
  }

  release() {
    this.generation++;
    this.active = false;
    this.ended = null;
    const unsubscribe = this.unsubscribe;
    this.unsubscribe = null;
    try { Promise.resolve(unsubscribe?.()).catch(() => {}); } catch { /* Already disconnected. */ }
    if (this.events.length) this.version++;
    this.events = [];
  }
}

// One row per event: when, which entity reported what, and its details.
// Each value is worded by the entity that reported the event.
export function eventRows(hass, sensor, events = []) {
  if (!sensor || sensor.state === "unavailable") return [];
  const clock = new Intl.DateTimeFormat(mediaLanguage(hass), { dateStyle: "short", timeStyle: "medium", timeZone: hass.config?.time_zone });
  return events.slice(0, 25).map(e => {
    const entity = hass.states?.[e.entity_id];
    const format = (key, value) => value && ((entity && hass.formatEntityAttributeValue?.(entity, key, value)) || value);
    const what = [entity?.attributes?.friendly_name, format("event_type", e.event_type)].filter(Boolean).join(" · ");
    const info = [e.event_type !== "ring" && e.unit_name, e.address, format("source", e.source),
      e.attribution === "inferred" && format("attribution", e.attribution), format("kind", e.kind), e.peer,
      format("reason", e.reason), Number.isFinite(e.duration_ms) && Math.round(e.duration_ms / 1000) + " s"];
    return [clock.format(new Date(e.at)), what, info.filter(Boolean).join(" · ")];
  });
}

function renderEvents(root, hass, sensor, log) {
  if (!root) return;
  root.hidden = !sensor || sensor.state === "unavailable";
  if (root.hidden) {
    if (root.cacheKey) root.querySelector("ol").replaceChildren();
    root.cacheKey = null;
    return;
  }
  const key = [sensor.entity_id, sensor.state, hass.language, hass.config?.time_zone, log.version].join("|");
  if (key === root.cacheKey) return;
  root.cacheKey = key;
  const rows = eventRows(hass, sensor, log.events);
  root.querySelector("summary").textContent = (mediaLanguage(hass) === "de" ? "Ereignisse" : "Events") + " (" + rows.length + ")";
  root.querySelector("ol").replaceChildren(...rows.map(values => {
    const item = document.createElement("li");
    ["time", "span", "small"].forEach((tag, i) => {
      const field = document.createElement(tag);
      field.textContent = values[i];
      item.append(field);
    });
    return item;
  }));
}

function renderSession(root, panel) {
  if (!root.querySelector(".session-panel")) {
    root.innerHTML = `<style>
      .session-panel {display:block;padding:18px;color:var(--primary-text-color);font-size:14px}
      h2 {font:inherit;font-weight:500;margin:0;color:var(--secondary-text-color);overflow-wrap:anywhere}
      strong {display:block;font-size:19px;margin:6px 0 12px}
      dl {margin:0;display:grid;grid-template-columns:minmax(0, 2fr) minmax(0, 3fr)}
      dt,dd {border-top:1px solid var(--divider-color,#8883);margin:0;padding:8px 0;overflow-wrap:anywhere}
      dt {color:var(--secondary-text-color);padding-right:8px} dd {text-align:right;font-variant-numeric:tabular-nums}
      .warning {color:var(--warning-color,#bf7200);font-weight:500}
    </style><ha-card class="session-panel"><h2></h2><strong></strong><dl></dl></ha-card>`;
  }
  root.querySelector("h2").textContent = panel.title;
  root.querySelector("strong").textContent = panel.status;
  const list = root.querySelector("dl");
  list.replaceChildren();
  for (const [label, value, warn] of panel.rows) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = value;
    if (warn) dd.className = "warning";
    list.append(dt, dd);
  }
}

function rtcSummary(row, last, de) {
  const values = [row.kind || row.mediaType || "RTP"];
  const frames = row.framesDecoded - last?.framesDecoded;
  const dt = row.timestamp - last?.timestamp;
  const fps = row.framesPerSecond ?? (dt > 0 && frames >= 0 ? frames * 1000 / dt : NaN);
  if (Number.isFinite(fps)) values.push(fps.toFixed(1) + " fps");
  if (Number.isFinite(row.packetsLost)) values.push((de ? "Verloren " : "Lost ") + row.packetsLost);
  if (Number.isFinite(row.jitter)) values.push("Jitter " + (1000 * row.jitter).toFixed(1) + " ms");
  if (Number.isFinite(row.framesDecoded)) values.push((de ? "Dekodiert " : "Decoded ") + row.framesDecoded);
  if (Number.isFinite(row.framesDropped)) values.push((de ? "Verworfen " : "Dropped ") + row.framesDropped);
  const elapsed = row.totalDecodeTime - last?.totalDecodeTime;
  if (frames > 0 && elapsed >= 0) values.push("Decoder " + (1000 * elapsed / frames).toFixed(1) + " ms");
  return values.join(" ");
}

class C3x2DoorbellCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._live = false;
    // True while the view was opened by a ring and not by the user.
    this._auto = false;
    this._player = null;
    this._view = null;
    // The picture's connection: { pc, sender, mic, asked, stop, video }. It carries the
    // entrance's sound too, and the microphone once somebody asks to talk.
    this._stream = null;
    // The browser refused sound without a tap; the picture runs muted.
    this._silent = false;
    this._timer = null;
    this._busy = new Set();
    this._error = null;
    // The audio connection of an accepted call:
    // { pc, sender, mic, asked, id, entry, homeCall, offerId, switching }.
    this._talk = null;
    // The newest saved image, shown while no picture runs (C300X card).
    this._snapshotUrl = "";
    this._snapshotCapturedAt = 0;
    this._volume = 1;
    this._muted = false;
  }

  static getStubConfig() {
    return { ...DEFAULT_CONFIG };
  }

  static getConfigElement() {
    return document.createElement("c3x2-doorbell-card-editor");
  }

  static text(hass) {
    return TEXT[mediaLanguage(hass)];
  }

  setConfig(config) {
    const invalid = (key) => {
      const language = mediaLanguage(this._hass || { language: globalThis.navigator?.language });
      throw new Error((language === "de" ? "Ungültige Kartenoption: " : "Invalid card option: ") + key);
    };
    if (!config || typeof config !== "object" || Array.isArray(config)) invalid("config");
    if ("card_type" in config && !CARD_TYPES.includes(config.card_type)) invalid("card_type");
    if ("mode" in config && !["auto", "doorbell_call", "home_call"].includes(config.mode)) invalid("mode");
    for (const key of ["show_door_unlock", "show_stair_light", "show_picture_controls", "show_event_history",
      "show_media_history", "show_webrtc_stats", "ringback_tone"]) {
      if (key in config && typeof config[key] !== "boolean") invalid(key);
    }
    for (const key of ["device_id", "station", "door_unlock_entity", "stair_light_entity"]) {
      if (key in config && (typeof config[key] !== "string" || !config[key].trim())) invalid(key);
    }
    if ("unit_id" in config && (typeof config.unit_id !== "string" ||
        config.unit_id.length > 23 || !UNIT_ID.test(config.unit_id))) invalid("unit_id");
    if ("ringback_volume" in config && (!Number.isFinite(config.ringback_volume) ||
        config.ringback_volume < 0 || config.ringback_volume > 100)) invalid("ringback_volume");
    if ("quick_replies" in config && (!Array.isArray(config.quick_replies) ||
        config.quick_replies.some(value => typeof value !== "string"))) invalid("quick_replies");
    const next = { ...DEFAULT_CONFIG, ...config };
    if (this._config && ["station", "device_id", "unit_id", "card_type", "mode"].some(
      key => this._config[key] !== next[key])) this._resetTarget();
    this._config = next;
    this._hassChanges().reset();
    this._render();
  }

  getCardSize() {
    return this._small() ? 2 : 7;
  }

  _small() {
    const type = cardType(this._config);
    return !!BUTTON_CARDS[type] || (type === "station" && this._config?.unit_id == null && this._homeCallMode());
  }

  // As on the C300X card: "home_call" is a card that only calls the indoor
  // station, "doorbell_call" one without that button, "auto" has both.
  _homeCallMode() {
    return this._config?.mode === "home_call";
  }

  // Same footprint as the C300X card: one section wide, never the whole row.
  getGridOptions() {
    if (cardType(this._config) === "diagnostics" || this._config?.show_event_history) return { columns: 12, min_columns: 6, rows: "auto" };
    if (this._small()) {
      return { rows: 2, columns: 6, min_rows: 2, max_rows: 2, min_columns: 3 };
    }
    return { columns: 12, min_rows: 6, max_rows: 10, min_columns: 6 };
  }

  set hass(hass) {
    const previous = this._hass;
    this._hass = hass;
    // Everything the card shows is derived from what it reads of `hass` and
    // from its own state, which renders on its own (as on the C300X card).
    if (!this._hassChanges().relevant(previous, hass, () => [this._config])) return;
    this._render();
  }

  _hassChanges() {
    return (this._hassChangeFilter ||= new C3X2HassChanges(true));
  }

  // The call this card picked up is still on.
  _holdsCall() {
    const attrs = this._hass?.states[this._found?.live]?.attributes;
    return !!this._talk && !this._talk.homeCall && attrs?.session === "call" &&
      attrs.answered === true && attrs.local_pickup === true && attrs.offer_id === this._talk.offerId;
  }

  connectedCallback() {
    this._detachGeneration = (this._detachGeneration || 0) + 1;
    this._hassChanges().reset();
    this._onVisibility ||= () => this._visibilityChanged();
    if (typeof document !== "undefined") document.addEventListener?.("visibilitychange", this._onVisibility);
    this._render();
  }

  // A picture nobody sees is not kept running. A conversation (an answered
  // call, a home call, a view somebody talks into) goes on in the background,
  // as it does on the C300X card, which has no visibility handling at all.
  _visibilityChanged() {
    if (!pageHidden()) {
      this._render();
      return;
    }
    clearInterval(this._lightTimer);
    clearInterval(this._elapsedTimer);
    this._stats();
    if (!this._live || this._talk || this._stream?.mic) return;
    // A ring still on when the page shows again opens its view once more.
    const ring = this._session === "call";
    this._close();
    this._deferredRing = ring;
  }

  disconnectedCallback() {
    // As on the C300X card: a dashboard that rebuilds its columns (window
    // resized, phone rotated) detaches the card and attaches it again in the
    // same step. What goes is decided only after that step; a move in one DOM
    // call reports the removal when the card is already attached again.
    if (this.isConnected === true) return;
    if (this.isConnected === false && typeof queueMicrotask === "function") {
      const generation = (this._detachGeneration = (this._detachGeneration || 0) + 1);
      queueMicrotask(() => {
        if (generation === this._detachGeneration && !this.isConnected) this._detached();
      });
      return;
    }
    this._detached();
  }

  _detached() {
    this._stats();
    clearInterval(this._lightTimer);
    clearInterval(this._elapsedTimer);
    if (this._onVisibility && typeof document !== "undefined") {
      document.removeEventListener?.("visibilitychange", this._onVisibility);
    }
    this._releaseMedia();
  }

  _releaseMedia() {
    this._hassChanges().reset();
    // A ring still on when the card is shown again opens its view once more,
    // as after a hidden page.
    this._deferredRing = this._session === "call";
    // As on the C300X card, a card attached again joins the call it had
    // picked up once more.
    this._rejoin = this._talk && !this._talk.homeCall ? this._talk.offerId : null;
    clearTimeout(this._timer);
    this._timer = null;
    // Leaving the dashboard ends the view; the station's session follows.
    this._setPlayer(null);
    this._disconnect();
    this._view = null;
    this._live = false;
    this._auto = false;
    this._stopTalk();
    this._snapshots?.suspend();
    this._events?.release();
    this._ringback?.dispose();
    this._els?.controls.deactivate?.();
    if (this._els?.dialog.open) this._els.dialog.close();
    this.style.removeProperty("min-height");
    this._fullscreenExit();
  }

  _resetTarget() {
    this._resetting = true;
    try {
      if (this._els) this._releaseMedia();
      this._snapshots?.dispose();
    } finally { this._resetting = false; }
    this._els = this._found = this._snapshots = this._ringback = null;
    this._session = this._deviceKey = this._equipment = this._model = null;
    this._rejoin = this._error = this._mediaAttempt = null;
    this._deferredRing = false;
  }

  // One session for picture, sound and microphone.
  async _connect(entity, video) {
    const hass = this._hass;
    const stream = (this._stream = {
      pc: null, sender: null, mic: null, asked: false, stop: null, video,
    });
    const current = () => this._stream === stream;
    const config = await hass
      .callWS({ type: "camera/webrtc/get_client_config", entity_id: entity })
      .catch(() => ({}));
    if (!current()) return;
    const pc = (stream.pc = new RTCPeerConnection(config.configuration));
    this._stats();
    // Both directions from the start, so the microphone can join later.
    stream.sender = pc.addTransceiver("audio", { direction: "sendrecv" }).sender;
    pc.addTransceiver("video", { direction: "recvonly" });
    const media = new MediaStream();
    video.srcObject = media;
    pc.ontrack = (event) => {
      media.addTrack(event.track);
      this._play(video);
    };
    let session = null;
    const local = [];
    const remote = [];
    const trickle = (candidate) =>
      hass
        .callWS({
          type: "camera/webrtc/candidate", entity_id: entity, session_id: session,
          candidate: candidate.toJSON(),
        })
        .catch(() => {});
    pc.onicecandidate = (event) => {
      if (!event.candidate?.candidate) return;
      if (session) trickle(event.candidate);
      else local.push(event.candidate);
    };
    const lost = () => current() && this._close(C3x2DoorbellCard.text(this._hass).no_picture);
    let grace;
    pc.onconnectionstatechange = () => {
      clearTimeout(grace);
      if (["failed", "closed"].includes(pc.connectionState)) lost();
      else if (pc.connectionState === "disconnected") grace = setTimeout(lost, 5000);
    };
    await pc.setLocalDescription(await pc.createOffer());
    const stop = await hass.connection.subscribeMessage(
      async (event) => {
        if (!current()) return;
        if (event.type === "session") {
          session = event.session_id;
          local.splice(0).forEach(trickle);
        } else if (event.type === "answer") {
          await pc.setRemoteDescription({ type: "answer", sdp: event.answer });
          for (const item of remote.splice(0)) await pc.addIceCandidate(item).catch(() => {});
        } else if (event.type === "candidate") {
          if (pc.remoteDescription) pc.addIceCandidate(event.candidate).catch(() => {});
          else remote.push(event.candidate);
        } else if (event.type === "error") lost();
      },
      { type: "camera/webrtc/offer", entity_id: entity, offer: pc.localDescription.sdp },
      // As on the C300X card: an offer sent again after a lost connection
      // would open the entrance with nobody watching.
      { resubscribe: false },
    );
    if (current()) stream.stop = stop;
    else stop();
  }

  _disconnect() {
    const stream = this._stream;
    if (!stream) return;
    this._stream = null;
    this._stats();
    this._silent = false;
    stream.mic?.getTracks().forEach((track) => track.stop());
    if (stream.pc) {
      stream.pc.onconnectionstatechange = null;
      stream.pc.close();
    }
    stream.stop?.();
    stream.video.srcObject = null;
  }

  _play(video) {
    video.play?.().catch((err) => {
      // Browsers play sound only after a tap: show the picture meanwhile.
      if (err?.name !== "NotAllowedError" || video.muted) return;
      this._silent = true;
      video.muted = true;
      video.play().catch(() => {});
      this._render();
    });
  }

  // The connection whose microphone the button switches.
  _channel() {
    return this._talk || (VIEWS.includes(this._session) && this._stream?.pc ? this._stream : null);
  }

  // Answer a ring or call home: sound in both directions beside the picture.
  async _startTalk(offerId, homeCall = false) {
    const hass = this._hass;
    const entry = this._entry();
    if (this._talk || !entry || typeof RTCPeerConnection === "undefined") return;
    if (!offerId && !homeCall) return;
    const talk = (this._talk = {
      pc: new RTCPeerConnection(),
      mic: null,
      asked: false,
      sender: null,
      id: null,
      entry,
      homeCall,
      offerId,
    });
    this._stats();
    try {
      // Both directions from the start, so the microphone can join later.
      talk.sender = talk.pc.addTransceiver("audio", { direction: "sendrecv" }).sender;
      await this._addMic(talk);
      if (this._talk !== talk) throw new Error("closed");
      // The relays Home Assistant gives the live view, so that the sound also
      // connects from outside the house. Asked for after the microphone,
      // which the browser only grants inside the tap.
      const live = this._found?.live;
      const config = live
        ? await hass.callWS({ type: "camera/webrtc/get_client_config", entity_id: live }).catch(() => ({}))
        : {};
      if (this._talk !== talk) throw new Error("closed");
      if (config.configuration) talk.pc.setConfiguration(config.configuration);
      talk.pc.ontrack = (event) => {
        this._els.audio.srcObject = event.streams[0] || new MediaStream([event.track]);
        this._els.audio.play?.().catch(() => {});
      };
      await talk.pc.setLocalDescription(await talk.pc.createOffer());
      await new Promise((done) => {
        if (talk.pc.iceGatheringState === "complete") return done();
        const check = () => talk.pc.iceGatheringState === "complete" && done();
        talk.pc.addEventListener("icegatheringstatechange", check);
        setTimeout(done, 2000);
      });
      if (this._talk !== talk) throw new Error("closed");
      const reply = await hass.callWS({
        type: "bticino_c3x2/talk/open",
        ...(offerId ? {offer_id: offerId} : {}),
        ...(homeCall ? {home_call: true} : {}),
        entry_id: entry,
        sdp: talk.pc.localDescription.sdp,
      });
      talk.id = reply.id;
      if (this._talk !== talk) throw new Error("closed");
      await talk.pc.setRemoteDescription({ type: "answer", sdp: reply.sdp });
      if (talk.mic) await this._microphone(talk, true);
    } catch (err) {
      if (this._talk === talk) {
        this._stopTalk();
        this._error = C3x2DoorbellCard.text(hass).no_sound;
      } else {
        this._release(talk);
      }
    }
    this._render();
  }

  async _addMic(talk) {
    talk.asked = true;
    try {
      talk.mic = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: talk.homeCall || this._hass?.states?.[this._found?.live]?.attributes?.browser_gain !== false },
      });
    } catch (err) {
      talk.mic = null; // no microphone or no secure page: listen only
    }
    const track = talk.mic?.getAudioTracks()[0];
    if (this._talk !== talk && this._stream !== talk) talk.mic?.getTracks().forEach((t) => t.stop());
    else if (track) {
      track.enabled = false;
      await talk.sender.replaceTrack(track);
    }
  }

  async _microphone(talk, enabled) {
    const track = talk.mic?.getAudioTracks()[0];
    if (track && talk === this._stream) {
      track.enabled = enabled;
      this._render();
      return;
    }
    if (!track || !talk.id || this._talk !== talk || talk.switching) return;
    talk.switching = true;
    track.enabled = false;
    try {
      await this._hass.callWS({
        type: "bticino_c3x2/talk/microphone", entry_id: talk.entry, leg: talk.id, enabled,
      });
      if (this._talk === talk) track.enabled = enabled;
    } catch {
      this._error = C3x2DoorbellCard.text(this._hass).mic_unavailable;
    } finally {
      talk.switching = false;
      this._render();
    }
  }

  _release(talk) {
    talk.mic?.getTracks().forEach((track) => track.stop());
    talk.pc.close();
    if (talk.homeCall) {
      // Once: a late reply to a call hung up already must not end the next one.
      if (talk.hungUp) return;
      talk.hungUp = true;
      // The caller hangs up, also while the station still rings and no leg
      // exists yet.
      this._hass
        ?.callWS({ type: "bticino_c3x2/talk/home_end", entry_id: talk.entry })
        .catch(() => {});
    } else if (talk.id) {
      this._hass
        ?.callWS({ type: "bticino_c3x2/talk/close", entry_id: talk.entry, leg: talk.id })
        .catch(() => {});
    }
  }

  _stopTalk() {
    const talk = this._talk;
    if (!talk) return;
    this._talk = null;
    this._stats();
    this._release(talk);
    if (this._els) this._els.audio.srcObject = null;
  }

  _toggleMic() {
    const talk = this._channel();
    if (!talk) return;
    if (!talk.asked) {
      // A view only listens until somebody asks to talk.
      this._addMic(talk).then(() => this._microphone(talk, true)).finally(() => this._render());
      return;
    }
    const track = talk.mic?.getAudioTracks()[0];
    if (!track) return;
    this._microphone(talk, !track.enabled);
  }

  _build() {
    const root = this.shadowRoot;
    root.innerHTML = TEMPLATE;
    this._els = {
      stats: root.querySelector(".rtc-stats"),
      events: root.querySelector(".event-history"),
      dialog: root.querySelector("dialog"),
      media: root.querySelector(".media"),
      empty: root.querySelector(".empty"),
      snapshot: root.querySelector(".snapshot-preview"),
      picture: root.querySelector("c3x2-picture-controls"),
      controls: root.querySelector("c3x2-media-controls"),
      card: root.querySelector("ha-card"),
      action: root.querySelector(".row-action"),
      audio: root.querySelector(".remote-audio"),
      mic: root.querySelector(".mic-action"),
      micIcon: root.querySelector(".mic-icon"),
      homeCall: root.querySelector(".home-call-action"),
      homeCallIcon: root.querySelector(".home-call-icon"),
      actionIcon: root.querySelector(".action-icon"),
      title: root.querySelector(".title"),
      secondary: root.querySelector(".secondary"),
      devices: root.querySelector(".device-actions"),
      replies: root.querySelector(".quick-replies"),
    };
    this._els.action.addEventListener("click", () => this._act());
    const controls = this._els.controls;
    this._els.picture.addEventListener("picture-toggle", (event) => {
      controls.toggleAttribute("picture-open", event.currentTarget.open);
    });
    controls.addEventListener("media-expand", () => this._setExpanded(true));
    controls.addEventListener("media-collapse", () => this._setExpanded(false));
    controls.addEventListener("archive-changed", () => this._render());
    controls.addEventListener("archive-refused", () => this._snapshots.clearPreview(true, true));
    controls.addEventListener("media-volume", (event) => {
      event.stopPropagation();
      const volume = Number(event.detail?.volume);
      if (!Number.isFinite(volume)) return;
      this._volume = boundedVolume(volume);
      this._muted = event.detail?.muted === true;
      this._silent = false;
      this._render();
    });
    controls.addEventListener("media-fullscreen", () => this._toggleFullscreen());
    this._els.card.addEventListener("fullscreenchange", () => this._render());
    this._els.dialog.addEventListener("close", (event) => {
      event.currentTarget.setAttribute("role", "none");
      event.currentTarget.removeAttribute("aria-label");
      this.style.removeProperty("min-height");
      this._fullscreenExit();
      this._render();
    });
    this._ringback = new C3X2RingbackTone({
      getEnabled: () => this._config?.ringback_tone !== false,
      getVolume: () => this._config?.ringback_volume,
    });
    this._snapshots = new C3X2StreamSnapshots({
      getHass: () => this._hass,
      showPreview: (url, capturedAt) => {
        const changed = this._snapshotUrl !== url || this._snapshotCapturedAt !== capturedAt;
        this._snapshotUrl = url;
        this._snapshotCapturedAt = capturedAt;
        if (!changed) return;
        if (url) this._els.snapshot.src = url;
        else this._els.snapshot.removeAttribute("src");
        this._render();
      },
    });
    this._els.snapshot.addEventListener("load", () => {
      if (!this._els) return;
      const { naturalWidth, naturalHeight } = this._els.snapshot;
      if (naturalHeight && naturalWidth) {
        this.style.setProperty("--snapshot-ratio", String(naturalWidth / naturalHeight));
      }
    });
    this._els.mic.addEventListener("click", () => this._toggleMic());
    this._els.homeCall.addEventListener("click", () => {
      if (this._talk?.homeCall) {
        this._stopTalk();
        this._render();
      } else {
        this._error = null;
        this._beginMedia();
        this._startTalk(undefined, true);
        this._render();
      }
    });
    this._els.dialog.addEventListener("click", (event) => {
      if (event.target === this._els.dialog) this._els.dialog.close();
    });
  }

  _entry() {
    const station = this._found?.station;
    return station?.primary_config_entry || station?.config_entries?.[0];
  }

  // The card itself becomes the window, as on the C300X card: its media
  // elements never move, so a running picture is not interrupted.
  _setExpanded(expanded) {
    const dialog = this._els.dialog;
    if (expanded && this._silent) {
      this._silent = false;
      this._render();
      return;
    }
    if (typeof dialog.showModal !== "function" || expanded === dialog.open) return;
    if (expanded) {
      // The card keeps its place in the dashboard while it is the window.
      this.style.setProperty("min-height", `${this.offsetHeight || 0}px`);
      dialog.setAttribute("role", "dialog");
      dialog.setAttribute("aria-label", this._els.title.textContent || C3x2DoorbellCard.text(this._hass).station);
      dialog.showModal();
    } else dialog.close();
    this._render();
  }

  _showFullscreenButton(browsing) {
    const { card, dialog } = this._els;
    if (!dialog.open || typeof card.requestFullscreen !== "function") return false;
    const host = card.ownerDocument.defaultView;
    return browsing || !(host.externalAppV2 || host.externalApp || host.webkit?.messageHandlers?.getExternalAuth);
  }

  _fullscreenExit() {
    if (this._els && this.shadowRoot?.fullscreenElement === this._els.card) {
      this._els.card.ownerDocument.exitFullscreen?.().catch?.(() => {});
    }
  }

  async _toggleFullscreen() {
    const card = this._els.card;
    try {
      if (this.shadowRoot.fullscreenElement === card) await card.ownerDocument.exitFullscreen?.();
      else await card.requestFullscreen?.();
    } catch {
      // Refused full screen leaves the picture as it is.
    }
    this._render();
  }

  _setPlayer(player) {
    if (this._player) this._player.remove();
    this._player = player;
    if (player && this._els) {
      player.classList.add("player");
      this._els.media.prepend(player);
      // The frame takes the shape of the playing picture and remembers it.
      c3x2FollowPictureSize(this, player, () => this._found?.live);
      // The still gives way to the first picture.
      player.addEventListener("resize", () => this._render());
    }
  }

  // Only surface a new error from the station this card just asked for.
  _beginMedia() {
    this._mediaAttempt = {
      station: this._found?.station?.id,
      previous: this._hass?.states?.[this._found?.sessionError],
    };
  }

  _mediaError() {
    const attempt = this._mediaAttempt;
    if (!attempt || !this._found?.sessionError || attempt.station !== this._found.station?.id) return null;
    const sensor = this._hass?.states?.[this._found.sessionError];
    const error = sensor?.attributes?.last_session_error;
    if (!error || sensor.state === "unavailable" ||
        (error === attempt.previous?.attributes?.last_session_error &&
         sensor.attributes.error_sequence === attempt.previous?.attributes?.error_sequence)) return null;
    return this._hass.formatEntityAttributeValue?.(sensor, "last_session_error") || error;
  }

  async _open(auto) {
    const found = this._found;
    if (this._live || !found?.live) return;
    this._beginMedia();
    const view = (this._view = Symbol());
    this._live = true;
    this._auto = auto;
    this._error = null;
    this._render();
    const player = document.createElement("video");
    player.autoplay = true;
    player.playsInline = true;
    player.muted = !VIEWS.includes(this._session);
    this._setPlayer(player);
    try {
      // A unit's or camera's card views its own camera, as on the C300X card;
      // during its own ring that camera joins the ring's picture.
      const pinned = pinnedUnit(this._hass, found, this._config);
      await this._connect(pinned ? pinned.camera : found.live, player);
    } catch {
      if (this._view === view) this._close(C3x2DoorbellCard.text(this._hass).no_picture);
      return;
    }
    if (this._view === view) this._render();
  }

  _close(error = null) {
    this._view = null;
    this._live = false;
    this._auto = false;
    this._error = error;
    // A conversation goes on without its picture.
    if (!this._holdsCall()) this._stopTalk();
    this._setPlayer(null);
    this._disconnect();
    if (this._els?.dialog.open) this._els.dialog.close();
    this._render();
  }

  async _press(id, ring = null) {
    if (this._busy.has(id)) return;
    this._busy.add(id);
    this._error = null;
    this._render();
    try {
      if (ring) {
        await this._hass.callService("bticino_c3x2", "unlock_call",
          { call_id: ring }, { entity_id: id });
      } else {
        await this._hass.callService("button", "press", { entity_id: id });
      }
    } catch (err) {
      this._error = C3x2DoorbellCard.text(this._hass).failed;
    } finally {
      this._busy.delete(id);
      this._render();
    }
  }

  async _act() {
    if (BUTTON_CARDS[this._config?.card_type]) {
      if (this._equipment) await this._press(this._equipment);
      return;
    }
    const action = this._model?.action;
    if (action === "stream") this._open(false);
    else if (action === "close") this._close();
    else if (action === "answer") {
      // Opening the sound accepts the call on the station. Asked for here,
      // inside the tap, so the browser lets sound play.
      const offerId = this._renderedOfferId;
      rememberAnswered(this._found?.live, offerId);
      await this._startTalk(offerId);
      this._render();
    } else if (action === "end_call") {
      const station = this._found.station;
      const offerId = this._renderedOfferId;
      const entry = this._entry();
      if (!entry || !offerId || this._endingOffer === offerId) return;
      const view = this._view;
      this._endingOffer = offerId;
      this._error = null;
      this._render();
      try {
        await this._hass.callWS({
          type: "bticino_c3x2/talk/end", entry_id: entry, offer_id: offerId,
        });
        if (this._found.station?.id === station.id && this._view === view &&
            (!this._renderedOfferId || this._renderedOfferId === offerId)) this._close();
      } catch {
        this._error = C3x2DoorbellCard.text(this._hass).failed;
      } finally {
        if (this._endingOffer === offerId) this._endingOffer = null;
        this._render();
      }
    }
  }

  // The sentences are offered only while the call this card shows rings.
  _renderReplies(attrs, session) {
    const element = this._els.replies;
    const callId = ["waiting", "call"].includes(session) && attrs.call_state === "ringing"
      && attrs.quick_reply_supported === true && this._hass.services?.bticino_c3x2?.reply_to_call
      ? attrs.call_id : null;
    this._replyCall = callId;
    const replies = callId ? quickReplies(this._config) : [];
    const signature = JSON.stringify([replies, callId, !!this._replying]);
    if (signature === this._renderedReplies) return;
    this._renderedReplies = signature;
    element.hidden = !replies.length;
    element.replaceChildren(...replies.map((text) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "quick-reply";
      button.textContent = button.title = text;
      button.disabled = !!this._replying;
      button.addEventListener("click", () => this._reply(text, callId));
      return button;
    }));
  }

  async _reply(message, callId) {
    // The button was drawn for another call than the one that rings now.
    if (this._replying || !callId || this._replyCall !== callId) return;
    const text = C3x2DoorbellCard.text(this._hass);
    this._replying = true;
    this._error = null;
    this._notice = text.reply_sending;
    this._render();
    try {
      const result = await this._hass.callService("bticino_c3x2", "reply_to_call",
        { call_id: callId, message }, { entity_id: this._found.live }, false, true);
      const notice = (this._notice = text[result?.response?.played === false ? "reply_call_ended" : "reply_sent"]);
      setTimeout(() => {
        if (this._notice !== notice) return;
        this._notice = null;
        this._render();
      }, NOTICE_MS);
    } catch (err) {
      this._notice = null;
      this._error = await translatedError(this._hass, err);
    } finally {
      this._replying = false;
      this._render();
    }
  }

  // Opened by the call notification: answer as a tap on the button does.
  _launchAnswer(model, attrs) {
    const target = launchTarget(globalThis.location?.search);
    if (!target || target !== this._found.live || this._launching) return;
    const call = attrs.call_id || null;
    if (launchCall === undefined) launchCall = call;
    else if (call !== launchCall) {
      // A link opened for one ring does not answer the next.
      consumeLaunch();
      return;
    }
    const offerId = attrs.offer_id;
    const answerable = model.action === "answer" && !model.blocked;
    // The notification's own action may have answered the call already.
    const joinable = attrs.session === "call" && attrs.answered === true && attrs.local_pickup === true;
    if (this._talk || !offerId || !(answerable || joinable)) {
      // Nothing rings any more: a later ring is not answered by an old link.
      if (!attrs.call_id && !attrs.session) consumeLaunch();
      return;
    }
    consumeLaunch();
    this._launching = true;
    rememberAnswered(this._found.live, offerId);
    Promise.resolve(this._startTalk(offerId)).finally(() => {
      this._launching = false;
      this._render();
    });
  }

  // An actuator or intercom card: the buttons of one device, nothing
  // else. An intercom card adds the station's hang-up; the station's own
  // device carries the call to every unit and the pager.
  _renderActuator(found, text) {
    const els = this._els;
    const hass = this._hass;
    const device = this._hass.devices?.[this._config.device_id];
    els.media.hidden = els.action.hidden = els.homeCall.hidden = els.mic.hidden = els.replies.hidden = true;
    els.title.textContent = this._config.title || deviceName(device) || text.missing_device;
    els.secondary.textContent = this._error || "";
    els.secondary.className = "secondary" + (this._error ? " error" : "");
    const type = this._config.card_type;
    const buttons = this._config.device_id ? cardButtons(found, type, this._config.device_id) : [];
    this._equipment = null;
    if (type === "actuator") {
      this._deviceButtons(buttons, text);
      return;
    }
    const calls = buttons.filter(([kind]) => kind === "call").map(([, id]) => id);
    const hangup = buttons.find(([kind]) => kind === "hangup")?.[1];
    const active = calls.find(id => hass.states[id]?.attributes.calling === true);
    const call = active || calls[0];
    const calling = !!active && !!hangup;
    const labelOf = id => hass.states[id]?.attributes.friendly_name || text.intercom_call;
    if (calls.length > 1 && !active) {
      this._deviceButtons(calls.map(id => [
        hass.entities[id]?.translation_key === "intercom_pager_call" ? "pager" : "general", id
      ]), text);
      els.secondary.textContent = this._error || calls.map(labelOf).join(" · ");
      return;
    }
    this._deviceButtons([], text);
    const id = calling ? hangup : call;
    const state = id && hass.states[id];
    const label = calling ? "hang_up" : "intercom_call";
    const address = hass.states[call]?.attributes.scs_address;
    els.secondary.textContent = this._error ||
      (address ? `${text.bus_address}: ${address}` : "");
    els.action.hidden = !id;
    els.action.disabled = !state || state.state === "unavailable" || this._busy.has(id) ||
      (!calling && (!!active || state.attributes.can_call === false));
    els.action.className = "row-action";
    els.action.title = calling ? text[label] : labelOf(call);
    els.action.setAttribute("aria-label", els.action.title);
    els.actionIcon.setAttribute("icon", calling ? "mdi:phone-hangup" : "mdi:phone-outgoing");
    this._equipment = id || null;
  }

  _render() {
    const hass = this._hass;
    if (!hass || !this._config || !this.isConnected || this._resetting) return;
    clearInterval(this._lightTimer);
    clearInterval(this._elapsedTimer);
    if (cardType(this._config) === "diagnostics") {
      if (this._els) this._resetTarget();
      const panel = sessionPanel(hass, this._config);
      renderSession(this.shadowRoot, panel);
      if (panel.elapsed && !pageHidden()) {
        const duration = this.shadowRoot.querySelector("dl dd");
        this._elapsedTimer = setInterval(() => {
          if (!document.hidden) duration.textContent = panel.elapsed();
        }, 1000);
      }
      return;
    }
    const found = resolve(hass, cardStation(this._config));
    // A registry removal or editor change can leave controls for a different door.
    if (this._found?.station && this._found.station.id !== found.station?.id) this._resetTarget();
    this._found = found;
    if (!this._els) this._build();
    const els = this._els;
    const text = C3x2DoorbellCard.text(hass);
    const history = this._config.show_event_history === true && cardType(this._config) === "station"
      && this._config.unit_id == null && found.station ? found.historyEvent : null;
    this._events ||= new C3X2EventHistory(() => this._render());
    this._events.configure(hass, history);
    renderEvents(els.events, hass, history ? hass.states[history] : null, this._events);
    if (!found.station) {
      // A card of a device the station no longer has names that device.
      const type = this._config.card_type;
      const gone = this._config.device_id && !hass.devices?.[this._config.device_id];
      els.picture?.configure(hass, null, null);
      els.title.textContent = !gone || !type || type === "station" ? text.missing
        : ["outdoor_unit", "audio_unit"].includes(type) ? text.missing_unit : text.missing_device;
      els.secondary.textContent = "";
      els.empty.textContent = text.no_picture;
      els.action.disabled = true;
      els.homeCall.hidden = true;
      return;
    }
    const liveObj = found.live ? hass.states[found.live] : null;
    const attrs = liveObj?.attributes || {};
    const type = cardType(this._config);
    if (BUTTON_CARDS[type]) {
      this._renderActuator(found, text);
      return;
    }
    const pinned = pinnedUnit(hass, found, this._config);
    const fixed = type !== "station" || this._config.unit_id != null;
    // A unit's card stays quiet while another unit rings or is on view.
    const foreign = fixed && !(pinned && unitOwns(pinned, liveObj?.attributes));
    const session = foreign ? null : attrs.session ?? null;
    const previousSession = this._session;
    const answered = attrs.answered === true;
    let homeCall = this._talk?.homeCall === true;
    const age = ringAge(hass, found.events, Date.now());
    if (["call", "waiting"].includes(this._session) && !session) this._over = Date.now();
    // A call the station has ended no longer rings, whatever the clock says.
    // The camera names the call's state; only without it the ring's age decides.
    const ringing = !foreign && (attrs.call_state === undefined || attrs.call_state === "ringing") &&
      age >= 0 && age < RING_SECONDS * 1000 && !(this._over && this._over >= Date.now() - age);
    clearTimeout(this._timer);
    if (ringing) {
      this._timer = setTimeout(() => this._render(), RING_SECONDS * 1000 - age + 50);
    }
    const hidden = pageHidden();
    // A ring that came or stayed on while the page was hidden is still new
    // when the page shows again.
    const was = this._deferredRing ? null : this._session;
    const step = autoView({ live: this._live, auto: this._auto, ringing, session, was, hidden });
    this._deferredRing = hidden && !this._live && session === "call" && was !== "call";
    this._session = session;
    if (!session) {
      // A home call is only torn down once a home_call session has actually
      // ended: its leg opens before the session shows "home_call".
      if (this._talk && (!homeCall || previousSession === "home_call")) {
        if (homeCall) this._error = this._mediaError();
        this._stopTalk();
        homeCall = false;
      }
    }
    // A view is heard right away. A ring stays silent until it is answered, and
    // then its sound comes over the call's own connection.
    // A call's sound has its own element, also without a picture.
    if (this._els.audio.volume !== this._volume) this._els.audio.volume = this._volume;
    if (this._els.audio.muted !== this._muted) this._els.audio.muted = this._muted;
    if (this._player) {
      const muted = this._silent || this._muted || !!this._talk || !VIEWS.includes(session);
      if (this._player.volume !== this._volume) this._player.volume = this._volume;
      if (this._player.muted !== muted) {
        this._player.muted = muted;
        if (!muted) this._play(this._player);
      }
    }
    const homeMode = !fixed && this._homeCallMode();
    // An outdoor unit without a camera has no picture to show or browse.
    const soundOnly = fixed && (type === "audio_unit" || pinned?.video === false);
    els.media.hidden = homeMode || soundOnly;
    if (step === "open" && !homeMode && !soundOnly) {
      this._open(true);
      return;
    }
    // The station ended what was on show, or the call it belonged to is over.
    // A home call in progress keeps its own session and must not be torn down
    // by a stale view/live state left over from an earlier video call.
    if (!this._talk?.homeCall && (step === "close" || (this._live && previousSession && !session))) {
      this._close(this._mediaError());
      return;
    }
    const available = !!liveObj && liveObj.state !== "unavailable" && (!fixed || !!pinned);
    const model = (this._model = viewModel({
      available,
      live: this._live,
      ringing,
      session,
      answered,
      canTalk: answered ? attrs.local_pickup === true : typeof RTCPeerConnection !== "undefined",
    }));

    this._renderedOfferId = attrs.offer_id;
    if (session) this._renderReplies(attrs, session);
    else this._renderReplies({}, null);
    if (!homeMode && !foreign) this._launchAnswer(model, attrs);
    // While nothing rings, any card uses up a link whose ring is over, also
    // one for another unit: that unit's next ring must not be answered by it.
    else if (!attrs.call_id && !attrs.session && launchTarget(globalThis.location?.search) === found.live) {
      consumeLaunch();
    }
    const held = session === "call" && answered && attrs.local_pickup === true;
    // As on the C300X card: after a reload the card that picked up the call
    // in this tab joins it once more; the tab remembers it until the call
    // ends, also while the station has not yet confirmed the pickup.
    const remembered = answeredHere(found.live);
    // The station's own state, not this card's view of it: a unit's card
    // that does not show the call must not forget it.
    if (remembered && !(attrs.session === "call" && remembered === attrs.offer_id)) {
      forgetAnswered(found.live);
    } else if (remembered && held && !this._talk && !this._rejoin && claimAnswered(found.live, remembered)) {
      this._rejoin = remembered;
    }
    if (this._rejoin) {
      const same = held && this._renderedOfferId === this._rejoin;
      if (same && !this._talk && !hidden) this._startTalk(this._rejoin);
      if (!same || this._talk) this._rejoin = null;
    }
    // As on the C300X card, a unit's or camera's card starts its own view;
    // not while another unit rings or is on a call.
    const busy = !!attrs.call_id || ["call", "waiting", "home_call"]
      .includes(attrs.session);
    const noView = fixed && model.action === "stream" && !(pinned?.viewable && (!foreign || !busy));
    els.action.disabled = noView || homeCall || session === "home_call" || model.blocked ||
      (model.action === "end_call" && this._endingOffer === this._renderedOfferId);
    els.action.className =
      "row-action" +
      (model.answerable ? " answerable" : "") +
      (model.recording ? " recording" : "") +
      (model.blocked ? " blocked" : "");
    els.action.title = text[model.label];
    els.action.setAttribute("aria-label", text[model.label]);
    els.actionIcon.setAttribute("icon", model.icon);
    const homeReady = attrs.home_call_available === true;
    els.homeCall.hidden = fixed || this._config.mode === "doorbell_call";
    els.action.hidden = homeMode;
    // The caller hears the ringback; other open cards stay silent.
    if (homeCall && session === "home_call" && !answered) this._ringback.start();
    else this._ringback.stop();
    els.homeCall.disabled = !homeCall && (!homeReady || !available || this._live || !!session || !!this._talk || ringing || typeof RTCPeerConnection === "undefined");
    els.homeCall.title = text[homeCall ? "hang_up" : homeReady ? "home_call" : "home_call_unavailable"];
    els.homeCall.setAttribute("aria-label", els.homeCall.title);
    els.homeCallIcon.setAttribute("icon", homeCall ? "mdi:phone-hangup" : "mdi:phone-outgoing");

    const channel = this._channel();
    const micTrack = channel?.mic?.getAudioTracks()[0];
    const muted = !!micTrack && !micTrack.enabled;
    // Listening only until asked: the button then offers to talk.
    const offer = !!channel && !channel.asked;
    els.mic.hidden = !channel;
    els.mic.className =
      "mic-action" + (muted ? " muted" : "") + (micTrack || offer ? "" : " blocked");
    els.mic.title = offer ? text.talk : micTrack ? text[muted ? "unmute" : "mute"] : text.no_mic;
    els.mic.setAttribute("aria-label", els.mic.title);
    els.micIcon.setAttribute(
      "icon",
      offer ? "mdi:microphone-off" : micTrack && !muted ? "mdi:microphone" : "mdi:microphone-off",
    );

    // As on the C300X card: the station card is named after its camera, with
    // the calling unit's name while a ring rings or is answered.
    const name = attrs.friendly_name || deviceName(found.station) || "C3X2";
    const caller = /^(ringing|answered)$/.test(attrs.call_state || "")
      ? liveObj.attributes.call_unit_name : "";
    els.title.textContent =
      this._config.title || (homeMode ? text.home_call_name : fixed ? pinned?.name || (this._config.card_type === "camera" ? text.missing_device : text.missing_unit)
        : caller ? `${name} · ${caller}` : name);
    const detail = this._error === text.no_picture || this._error === text.no_sound
      ? this._mediaError() : null;
    els.secondary.textContent = detail || this._error || this._notice || text[homeCall || session === "home_call" ? (answered ? "connected" : "calling_home") : model.status];
    els.secondary.className =
      "secondary" + (this._error ? " error" : model.status === "ringing" ? " notice" : "");

    // As on the C300X card: the newest saved image stands in while no picture
    // runs, and the controls on the picture browse the entrance's saved images.
    const entry = this._entry();
    if (this._shaped !== found.live) {
      this._shaped = found.live;
      // The shape this camera's picture had last time, before a stream runs.
      const ratio = found.live ? stored(found.live) : null;
      if (ratio) this.style.setProperty(PROPERTY, String(ratio));
      else this.style.removeProperty(PROPERTY);
    }
    // The station's card browses the unit that rings, else its default unit;
    // a unit's card its own.
    const rings = attrs.call_id && attrs.call_kind === "ring" && attrs.call_attribution === "caller_frame";
    // While idle, the station's card browses the visitors of every entrance.
    // During a view it is the default unit's; a ring nobody named has none.
    const entrance = fixed ? pinned?.unit : rings ? attrs.call_unit : session ? attrs.default_unit : null;
    // A card that only calls the indoor station shows no picture and browses none.
    const scope = !available || !entry || soundOnly || homeMode ? null
      : typeof entrance === "string" ? { unit_id: entrance }
        : fixed || attrs.call_id || session ? null : { station: "all" };
    const shows = !!this._player && this._player.videoWidth > 0;
    // Home Assistant reports the start before the first picture arrives; the
    // still it would withdraw then is kept for that wait, and one is loaded
    // only if there is none. While the picture runs the still is hidden: the
    // newest one is loaded once, after the picture ends.
    const shownAttrs = fixed ? pinned?.attrs || {} : attrs;
    if (!this._live || (!shows && !this._snapshotUrl)) {
      this._snapshots.update({
        entryId: entry, scope, stationPreview: !fixed && !homeMode && available && !session,
        attributes: shownAttrs,
      });
    }
    const browsing = els.controls.browsing === true;
    const adjustable = available && shows && !homeMode && !soundOnly && !browsing
      && (session === "call" || session === "view") && this._config.show_picture_controls !== false;
    els.picture?.configure(hass, found.live, adjustable ? attrs.picture_session || null : null);
    els.picture?.toggleAttribute("live", adjustable);
    const still = !!this._snapshotUrl && !shows && !browsing;
    els.snapshot.hidden = !still;
    const sounds = [this._player, els.audio].some(
      (media) => media?.srcObject?.getAudioTracks?.().length > 0,
    );
    const fullscreen = this.shadowRoot.fullscreenElement === els.card;
    els.controls.configure({
      hass, entryId: entry, scope,
      enabled: !!scope && this._config.show_media_history !== false,
      // Whatever the station does, also for another entrance, stops browsing.
      busy: this._live || !!this._talk || !!attrs.session || !!attrs.call_id,
      live: shows && !still,
      hasAudio: sounds, volume: this._volume, muted: this._muted || this._silent,
      // Only for the image the still shows: the camera names its latest one.
      still, caption: this._snapshotUrl && typeof shownAttrs.snapshot_description === "string"
        && Math.abs(Number(shownAttrs.snapshot_captured_at) - this._snapshotCapturedAt) < 0.001
        ? shownAttrs.snapshot_description : "",
      // While browsing the still is hidden, but it is what the card returns to.
      stillAt: this._snapshotUrl && (still || browsing) ? this._snapshotCapturedAt : null,
      expandAvailable: typeof els.dialog.showModal === "function", expanded: els.dialog.open,
      fullscreenAvailable: this._showFullscreenButton(browsing),
      fullscreen,
    });
    els.empty.hidden = this._live || still || browsing;
    els.empty.textContent = available ? "" : text.unavailable;

    // Shown unless switched off; a chosen entity stands for all of its kind,
    // and a chosen one that is gone for none: as on the C300X card, a
    // physical action never falls back to another device.
    const chosen = (list, show, pick) => this._config[show] === false ? []
      : !this._config[pick] ? list : list.includes(this._config[pick]) ? [this._config[pick]] : [];
    // A unit's card opens that unit's door only.
    // The station's card the door of the unit that rings, else the default
    // unit's; without unit devices to tell them apart, every door.
    const units = stationUnits(hass, found);
    const facing = fixed ? pinned
      : units.find((u) => u.unit === (rings ? attrs.call_unit : attrs.default_unit));
    // Until a ring's caller frame names its unit, no door of several is offered.
    const unnamed = !fixed && attrs.call_id && attrs.call_kind === "ring" && !rings && units.length > 1;
    const doors = unnamed ? [] : fixed || facing ? found.locks.filter((id) => found.owner[id] === facing?.device) : found.locks;
    // As on the C300X card: the station card's chosen door holds while idle;
    // during a call it shows only if it is the named calling unit's own door.
    // Physical actions never fall back to a different device's door.
    const explicit = this._config.door_unlock_entity;
    const station = !fixed && found.locks.includes(explicit)
      ? (attrs.call_id && !(rings && found.owner[explicit] === facing?.device) ? [] : [explicit]) : null;
    const assigned = facing?.attrs?.stair_light_address;
    const lights = assigned === undefined ? (fixed ? [] : found.lights)
      : found.lights.filter(id => assigned && hass.states[id]?.attributes.scs_address === assigned);
    const wanted = homeMode ? [] : [
      ...(this._config.show_door_unlock === false ? [] : station
        ?? chosen(doors, "show_door_unlock", "door_unlock_entity")).map((id) => ["door", id]),
      ...chosen(lights, "show_stair_light", "stair_light_entity").map((id) => ["light", id]),
    ];
    // A door press belongs to the ring only at the named ringing unit's own
    // door; any other door opens as a plain press.
    const ringingDevice = rings ? units.find((u) => u.unit === attrs.call_unit)?.device : undefined;
    const bound = new Set(ringingDevice === undefined ? [] : found.locks.filter((id) => found.owner[id] === ringingDevice));
    this._deviceButtons(wanted, text, attrs.call_id, bound);
    if (!pageHidden() && this._lights()) {
      this._lightTimer = setInterval(() => {
        if (!this._lights()) clearInterval(this._lightTimer);
      }, 1000);
    }
    this._stats();
  }

  _lights() {
    let active = false;
    for (const button of this._els.devices.children) {
      const until = this._hass.states[button.dataset.entity]?.attributes.estimated_on_until;
      const seconds = Math.ceil((Date.parse(until) - Date.now()) / 1000);
      if (seconds > 0) {
        button.dataset.time = "~" + Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
        active = true;
      } else delete button.dataset.time;
    }
    return active;
  }

  _stats() {
    const node = this._els?.stats;
    const pc = node && this.isConnected && this._config?.show_webrtc_stats && !pageHidden()
      ? this._stream?.pc || this._talk?.pc : null;
    if (pc && this._sampling?.pc === pc && this._sampling.node === node) return;
    if (this._sampling) clearTimeout(this._sampling.timer);
    this._sampling = null;
    if (node) node.hidden = true;
    if (!pc?.getStats) return;
    const token = this._sampling = { pc, node };
    const poll = async () => {
      try {
        const report = await pc.getStats();
        if (this._sampling !== token) return;
        const lines = [];
        report.forEach((row) => {
          if (row.type !== "inbound-rtp") return;
          const previous = token.last?.get(row.id);
          lines.push(rtcSummary(row, previous, this._hass.language === "de"));
        });
        token.last = report;
        node.textContent = lines.join(" · ");
        node.hidden = !lines.length;
      } catch {
        if (this._sampling === token) node.hidden = true;
      }
      if (this._sampling === token) token.timer = setTimeout(poll, 2000);
    };
    poll();
  }

  _deviceButtons(wanted, text, ring, bound = new Set()) {
    const els = this._els;
    const hass = this._hass;
    const key = JSON.stringify(wanted);
    if (key !== this._deviceKey) {
      this._deviceKey = key;
      els.devices.textContent = "";
      for (const [kind, id] of wanted) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = `device-action ${kind}-action`;
        button.dataset.entity = id;
        const icon = document.createElement("ha-icon");
        icon.setAttribute("icon", DEVICE_ICONS[kind] || DEVICE_ICONS.light);
        button.append(icon);

        els.devices.append(button);
      }
    }
    for (const button of els.devices.children) {
      const id = button.dataset.entity;
      const state = hass.states[id];
      const name = state?.attributes.friendly_name || text[button.classList.contains("door-action") ? "door" : "light"];
      const door = button.classList.contains("door-action");
      button.onclick = () => this._press(id, door && bound.has(id) ? ring : null);
      button.title = name;
      button.setAttribute("aria-label", name);
      button.disabled = !state || state.state === "unavailable" || this._busy.has(id) || state.attributes.can_call === false;
      button.setAttribute("aria-busy", this._busy.has(id) ? "true" : "false");
    }
  }
}

// The card's editor, laid out as the C300X card's: the fields follow the card
// type, the mode and what the station has.
class C3x2DoorbellCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = { ...config };
    this._changes?.reset();
    this._render();
  }

  set hass(hass) {
    const previous = this._hass;
    this._hass = hass;
    this._changes ||= new C3X2HassChanges();
    if (this._form && !this._changes.relevant(previous, hass, () => [this._config])) {
      this._form.hass = hass;
      return;
    }
    this._render();
  }

  _type() {
    return cardType(this._config);
  }

  _render() {
    if (!this._config || !this._hass) return;
    if (!this._form) {
      const root = this.attachShadow({ mode: "open" });
      root.innerHTML = "<ha-form></ha-form>";
      this._form = root.querySelector("ha-form");
      this._form.computeLabel = (schema) => C3x2DoorbellCard.text(this._hass)[schema.name];
      this._form.addEventListener("value-changed", (event) => this._changed(event.detail.value || {}));
    }
    const form = this._form;
    form.hass = this._hass;
    const station = this._type() === "station";
    form.data = {
      ...(station && this._config.unit_id == null ? DEFAULT_CONFIG : {}),
      ...this._config,
      card_type: this._type(),
      show_door_unlock: this._config.show_door_unlock !== false,
      show_stair_light: this._config.show_stair_light !== false,
      show_picture_controls: this._config.show_picture_controls !== false,
      show_webrtc_stats: this._config.show_webrtc_stats === true,
      show_event_history: this._config.show_event_history === true,
      show_media_history: this._config.show_media_history !== false,
    };
    const schema = editorSchema(this._hass, this._config);
    const key = JSON.stringify(schema);
    // The form is made once and only gets a new schema when its fields change,
    // or the field being edited would lose the focus.
    if (key !== this._schemaKey) {
      this._schemaKey = key;
      form.schema = schema;
    }
  }

  _changed(value) {
    const next = editorConfig(this._config, value);
    if (JSON.stringify(next) === JSON.stringify(this._config)) return;
    this._config = next;
    this._changes?.reset();
    this.dispatchEvent(new CustomEvent("config-changed", {
      detail: { config: next }, bubbles: true, composed: true,
    }));
    this._render();
  }
}

// The fields the editor shows for a config.
export function editorSchema(hass, config) {
  const text = C3x2DoorbellCard.text(hass);
  const type = cardType(config);
  const dropdown = (name, options, required = false) => ({
    name, required, selector: { select: { mode: "dropdown", options } },
  });
  const flag = (name) => ({ name, selector: { boolean: {} } });
  const replies = { name: "quick_replies", selector: { text: { multiple: true } } };
  const named = (id) => ({ value: id, label: hass.states[id]?.attributes.friendly_name || id });
  const fields = [
    dropdown("card_type", CARD_TYPES.map((value) => ({ value, label: text["type_" + value] })), true),
    // Only the indoor station: its outdoor units and accessories are chosen
    // below, as the card's device.
    { name: "station", selector: { device: { filter: [{ integration: PLATFORM, model: STATION_MODEL }] } } },
  ];
  if (type === "diagnostics") return [...fields, { name: "title", selector: { text: {} } }];
  if (EQUIPMENT_CARDS.includes(type)) {
    // As on the C300X card: the device alone, named with its address and
    // station; it tells the station.
    return [fields[0], dropdown("device_id", equipmentChoices(hass, type), true),
      { name: "title", selector: { text: {} } },
      ...(type === "camera" ? [flag("show_media_history")] : [])];
  }
  const found = resolve(hass, cardStation(config));
  const units = stationUnits(hass, found);
  if (type !== "station") {
    // An outdoor unit without a camera has no pictures to browse.
    const offered = units.filter((u) => (type === "audio_unit") === !u.video || u.device === config.device_id);
    return [...fields, dropdown("device_id", offered.map((u) => ({ value: u.device, label: u.name })), true),
      { name: "title", selector: { text: {} } }, flag("show_door_unlock"),
      ...(type === "outdoor_unit" ? [flag("show_media_history"), flag("show_picture_controls"), flag("show_webrtc_stats")] : []), replies];
  }
  const pin = units.length > 0 || config?.unit_id != null
    ? [dropdown("unit_id", units.map((u) => ({ value: u.unit, label: u.name })))] : [];
  if (config?.unit_id != null) {
    return [...fields, { name: "title", selector: { text: {} } }, ...pin,
      flag("show_door_unlock"), flag("show_media_history"), flag("show_picture_controls"), flag("show_webrtc_stats"), replies];
  }
  const choice = (name, ids) => ids.length > 1 || config?.[name] ? [dropdown(name, ids.map(named))] : [];
  return [
    ...fields,
    dropdown("mode", ["auto", "doorbell_call", "home_call"].map(
      (value) => ({ value, label: text["mode_" + value] })), true),
    { name: "title", selector: { text: {} } },
    ...pin,
    flag("show_door_unlock"), flag("show_stair_light"), flag("show_event_history"), flag("show_media_history"), flag("show_picture_controls"), flag("show_webrtc_stats"), replies,
    ...choice("door_unlock_entity", found.locks), ...choice("stair_light_entity", found.lights),
    ...(config?.mode === "doorbell_call" ? [] : [
      flag("ringback_tone"),
      { name: "ringback_volume", selector: { number: { min: 0, max: 100, step: 1, mode: "slider", unit_of_measurement: "%" } } },
    ]),
  ];
}

// The config a change in the editor leads to. Another card type starts anew
// and keeps only the station; options left at their default are not stored.
export function editorConfig(previous, value) {
  const was = cardType(previous);
  if (CARD_TYPES.includes(value.card_type) && value.card_type !== was) {
    const next = { type: previous.type, card_type: value.card_type };
    if (previous.station) next.station = previous.station;
    if (value.card_type === "station") next.mode = "auto";
    return next;
  }
  const next = { ...previous, ...value };
  if (!next.show_webrtc_stats) delete next.show_webrtc_stats;
  if (!next.show_event_history || next.unit_id) delete next.show_event_history;
  if (!previous?.card_type && next.card_type === "station") delete next.card_type;
  for (const key of ["show_door_unlock", "show_stair_light", "show_media_history", "show_picture_controls"]) {
    if (next[key] !== false) delete next[key];
  }
  for (const key of ["title", "station", "unit_id", "device_id", "door_unlock_entity", "stair_light_entity"]) {
    if (next[key] == null || next[key] === "") delete next[key];
  }
  // An empty row stays while the user types; the card shows no button for it.
  if (!next.quick_replies?.length) delete next.quick_replies;
  if (next.mode === "doorbell_call") {
    delete next.ringback_tone;
    delete next.ringback_volume;
  }
  // Another station has other entrances, doors and lights.
  if (next.station !== previous?.station) {
    for (const key of ["unit_id", "device_id", "door_unlock_entity", "stair_light_entity"]) delete next[key];
  }
  // Another entrance has another door.
  if (next.unit_id !== previous?.unit_id) delete next.door_unlock_entity;
  return next;
}

if (!customElements.get("c3x2-doorbell-card-editor")) {
  customElements.define("c3x2-doorbell-card-editor", C3x2DoorbellCardEditor);
}

if (!customElements.get("c3x2-doorbell-card")) {
  customElements.define("c3x2-doorbell-card", C3x2DoorbellCard);
  window.customCards = window.customCards || [];
  const cardText = () => mediaLanguage(globalThis.document?.querySelector("home-assistant")?.hass
    || { language: globalThis.navigator?.language });
  window.customCards.push({
    type: "c3x2-doorbell-card",
    get name() { return cardText() === "de" ? "BTicino C3X2 Türklingel" : "BTicino C3X2 Doorbell"; },
    get description() {
      return cardText() === "de"
        ? "Eingang anzeigen, Anrufe annehmen und beenden, Tür öffnen und Licht einschalten."
        : "View the entrance, answer and end calls, unlock the door and switch on the light.";
    },
    documentationURL: "https://github.com/memphi2/ha-bticino-c3x2/blob/HEAD/docs/c3x2/2-use.md#doorbell-card",
    preview: false,
  });
}
