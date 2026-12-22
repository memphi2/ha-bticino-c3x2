"""Who rang, when, with which image and whether somebody answered.

Store name, record fields, limits, the event and the two addresses follow the
visitor journal of the C300X integration (its ``visitor_journal.py``,
``visitor_journal_http.py`` and ``visitor_journal_ws.py``). A visit is one
ring of the entrance; a view somebody opened is not a visit.
"""

import hashlib
import re
import time

import probatio as vol
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.decorators import websocket_command
from homeassistant.core import callback
from homeassistant.helpers.storage import Store

from .api import DOMAIN
from .capture_files import valid_clip
from .stt_transcribe import transcript_text
from .visitor_ai import description_text

EVENT_JOURNAL_CHANGED = f"{DOMAIN}_visitor_journal_changed"
MAX_VISITS = 1000
MAX_CAPTURES = 1000
# A ring without video and without a photo stops taking media after this long.
MAX_ACTIVE_SECONDS = 120
SAVE_DELAY = 2
_ID = re.compile(r"[0-9a-f]{32}\Z")


def visit_id(source):
    return hashlib.sha256(source.encode()).hexdigest()[:32]


def valid_snapshot(raw):
    """An image identity as stored: name, file signature and content hash."""
    from .snapshots import _FILE_NAME, MAX_SNAPSHOT_BYTES

    if not isinstance(raw, dict) or set(raw) != {"name", "signature", "sha256"}:
        return None
    signature = raw["signature"]
    if (
        not isinstance(raw["name"], str)
        or not _FILE_NAME.fullmatch(raw["name"])
        or not isinstance(signature, list)
        or len(signature) != 4
        or any(type(part) is not int or not 0 <= part < 2**64 for part in signature)
        or not 0 < signature[2] <= MAX_SNAPSHOT_BYTES
        or not isinstance(raw["sha256"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", raw["sha256"])
    ):
        return None
    return {"name": raw["name"], "signature": list(signature), "sha256": raw["sha256"]}


def _text(raw, field, at_field, clean):
    """A stored sentence and its time, or neither."""
    text, at = raw.get(field), raw.get(at_field)
    if text is None or clean(text) != text or type(at) not in (int, float):
        return {field: None, at_field: None}
    return {field: text, at_field: float(at)}


def _capture(raw):
    """A finished recording: when, its file, its unit and what was said in it."""
    if (
        not isinstance(raw, dict)
        or type(raw.get("at")) not in (int, float)
        or (clip := valid_clip(raw.get("clip"))) is None
    ):
        return None
    return {
        "at": float(raw["at"]),
        "clip": clip,
        "unit": raw.get("unit") if isinstance(raw.get("unit"), str) else None,
        "visit": raw.get("visit") if isinstance(raw.get("visit"), str) else None,
        **_text(raw, "transcript", "transcribed_at", transcript_text),
    }


def _record(raw):
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("id"), str)
        or not _ID.fullmatch(raw["id"])
        or type(raw.get("at")) not in (int, float)
        or not isinstance(raw.get("source"), str)
        or raw.get("outcome", "unknown") not in ("unknown", "answered", "missed")
        or (
            raw.get("outcome") == "missed"
            and (
                raw["id"] != visit_id(raw["source"])
                or raw.get("call_id") != raw["source"]
            )
        )
        or (raw.get("snapshot") is not None and valid_snapshot(raw["snapshot"]) is None)
    ):
        return None
    return {
        "id": raw["id"],
        "at": float(raw["at"]),
        "source": raw["source"],
        "outcome": raw.get("outcome", "unknown"),
        "snapshot": valid_snapshot(raw.get("snapshot")),
        "clip": valid_clip(raw.get("clip")),
        **_text(raw, "description", "described_at", description_text),
        **_text(raw, "transcript", "transcribed_at", transcript_text),
        "call_id": raw.get("call_id") if isinstance(raw.get("call_id"), str) else None,
        "unit": raw.get("unit") if isinstance(raw.get("unit"), str) else None,
    }


class VisitorJournal:
    def __init__(self, hass, entry, retention_days):
        self.hass = hass
        self.entry = entry
        self.retention_days = retention_days
        self.store = Store(
            hass,
            1,
            f"{DOMAIN}.visitor_journal.{entry.entry_id}",
            private=True,
            atomic_writes=True,
        )
        self.records = {}
        self._missed = None
        # Image file name -> visit id, for the visits that have an image.
        self._by_image = {}
        # Every finished recording by its file name, also those made without a
        # ring: the media folder itself says nothing about whose a file is.
        self.captures = {}
        self.closed = False
        self._active = None
        self._active_until = 0.0
        self.missed_listeners = set()
        self._observed = None
        self._feed = None

    @property
    def active(self):
        """The ring in progress, to which an image and an answer belong."""
        return self._active if time.monotonic() < self._active_until else None

    async def load(self, observe=True):
        """Read the stored visits; observe: follow the entry's call sessions."""
        try:
            data = await self.store.async_load()
        except Exception:  # noqa: BLE001 - an unreadable journal starts empty
            data = None
        if isinstance(data, dict) and isinstance(data.get("visits"), list):
            for raw in data["visits"][-MAX_VISITS:]:
                if (item := _record(raw)) is not None:
                    self.records[item["id"]] = item
        if isinstance(data, dict) and isinstance(data.get("captures"), list):
            for raw in data["captures"][-MAX_CAPTURES:]:
                if (item := _capture(raw)) is not None:
                    self.captures[item["clip"]["name"]] = item
        if self.prune():
            self._save()
        if not observe:
            return
        self._feed = getattr(getattr(self.entry, "runtime_data", None), "feed", None)
        if self._feed is not None:
            self._feed.sessions.listeners.add(self._session)

    def close(self):
        self.closed = True
        if self._feed is not None:
            self._feed.sessions.listeners.discard(self._session)
        self.missed_listeners.clear()

    @callback
    def _session(self):
        """Complete only a live, continuously observed visit of this station."""
        if not self._observed:
            return
        key, start, previous = self._observed
        session = self._feed.sessions
        item = self.records.get(key)
        if not self._feed.ready or not item or item["outcome"] != "unknown":
            self._observed = None
            return
        if session.started == start and session.ring_id == item["call_id"]:
            if session.phase == "answered":
                self._observed = None
                item["outcome"] = "answered"
                self.changed()
            return
        self._observed = None
        end = session.previous
        if (
            self.active != key
            or not end
            or end is previous
            or session.kind != "idle"
            or end["end"] != "idle"
            or end["kind"] != "outdoor_call"
            or end["phase"] != "ringing"
            # A viewer that could not connect says nothing about an answer.
            or (end["error"] and end["error_stage"] != "browser")
            or end["answer"]
            # A free display alone does not mean someone answered.
            or any(signal != "free" for signal in end["pickup_signals"])
            or not set(end["scs_codes"]) <= {1, 2, 4, 10}
        ):
            return
        item["outcome"] = "missed"
        self.changed()
        for listener in tuple(self.missed_listeners):
            listener(item)

    def prune(self):
        cutoff = time.time() - self.retention_days() * 86400
        kept = sorted(
            (item for item in self.records.values() if item["at"] > cutoff),
            key=lambda item: (item["at"], item["id"]),
        )[-MAX_VISITS:]
        captures = sorted(
            (item for item in self.captures.values() if item["at"] > cutoff),
            key=lambda item: (item["at"], item["clip"]["name"]),
        )[-MAX_CAPTURES:]
        changed = len(kept) != len(self.records) or len(captures) != len(self.captures)
        self.records = {item["id"]: item for item in kept}
        self._missed = None
        self._by_image = {
            item["snapshot"]["name"]: item["id"] for item in kept if item["snapshot"]
        }
        self.captures = {item["clip"]["name"]: item for item in captures}
        return changed

    def _expire(self):
        """Both indexes are sorted on insertion and load. Check the oldest first."""
        cutoff = time.time() - self.retention_days() * 86400
        for index in (self.records, self.captures):
            if index and next(iter(index.values()))["at"] <= cutoff:
                if self.prune():
                    self._save()
                break

    def missed_count(self):
        """Count retained missed visits without rebuilding the history."""
        self._expire()
        if self._missed is None:
            self._missed = sum(
                item["outcome"] == "missed" for item in self.records.values()
            )
        return self._missed

    def recording(self, name):
        """Check retention even when a player skips the archive listing."""
        if self.closed:
            return None
        self._expire()
        return self.captures.get(name)

    def recordings(self):
        """Unexpired clips, newest first, independent of the image archive."""
        self._expire()
        return [dict(item) for item in reversed(self.captures.values())]

    def items(self):
        """The visits that have not expired, newest first."""
        self._expire()
        # prune builds the index in ascending timestamp and ID order.
        return list(reversed(self.records.values()))

    def current(self, key):
        """Look up one unexpired visit without sorting the journal."""
        item = self.records.get(key)
        if (
            not self.closed
            and item
            and item["at"] > time.time() - self.retention_days() * 86400
        ):
            return item
        return None

    def _save(self):
        self.store.async_delay_save(
            lambda: {
                "visits": list(self.records.values()),
                "captures": list(self.captures.values()),
            },
            SAVE_DELAY,
        )

    @callback
    def changed(self):
        self._missed = None
        if self.closed:
            return
        self._save()
        self.notify()

    @callback
    def notify(self):
        """Refresh subscribers even when only archive visibility changed."""
        if self.closed:
            return
        self.hass.bus.async_fire(
            EVENT_JOURNAL_CHANGED, {"entry_id": self.entry.entry_id}
        )

    @callback
    def ring(self, source, unit):
        """One ring of the entrance, named by the station's own call counter."""
        if self.closed or not isinstance(source, str) or not source:
            self._active = None
            return None
        key = visit_id(source)
        self._active, self._active_until = key, time.monotonic() + MAX_ACTIVE_SECONDS
        if key not in self.records:
            self._observed = None
            if self._feed and self._feed.ready:
                session = self._feed.sessions
                if (
                    session.kind == "outdoor_call"
                    and session.ring_id == source
                    and session.station
                    and session.station == session.called
                    and session.phase == "ringing"
                ):
                    self._observed = (key, session.started, session.previous)
            self.records[key] = {
                "id": key,
                "at": time.time(),
                "source": source,
                "outcome": "unknown",
                "snapshot": None,
                "clip": None,
                "description": None,
                "described_at": None,
                "transcript": None,
                "transcribed_at": None,
                "call_id": source,
                "unit": unit,
            }
            self.prune()
            self.changed()
        return key

    @callback
    def name_unit(self, unit):
        """The caller frame or the default fallback names the ring's outdoor unit."""
        item = self.records.get(self.active or "")
        if item is not None and isinstance(unit, str) and item["unit"] != unit:
            item["unit"] = unit
            self.changed()

    @callback
    def answered(self):
        item = self.records.get(self.active or "")
        if item is not None and item["outcome"] != "answered":
            item["outcome"] = "answered"
            self.changed()

    @callback
    def ended(self):
        self._active = None

    @callback
    def attach_snapshot(self, key, identity):
        item = self.records.get(key or "")
        identity = valid_snapshot(identity)
        if self.closed or item is None or identity is None or item["snapshot"]:
            return False
        item["snapshot"] = identity
        self._by_image[identity["name"]] = key
        self.changed()
        return True

    @callback
    def set_description(self, key, text, at):
        """Keep what the visitor's image shows; also for a visit that is over."""
        item = self.records.get(key)
        if self.closed or item is None or item["snapshot"] is None:
            return False
        item["description"], item["described_at"] = text, at
        self.changed()
        return True

    def described(self):
        """The latest visit that has a description."""
        self._expire()
        return next(
            (item for item in reversed(self.records.values()) if item["description"]),
            None,
        )

    def visit_of(self, call_id):
        """The visit of this call, None for a call the journal did not see."""
        key = visit_id(call_id) if isinstance(call_id, str) else None
        return key if key in self.records else None

    @callback
    def attach_clip(self, key, clip, at, unit):
        """List a finished recording and link it with the visit it was made for."""
        if self.closed:
            return
        item = self.records.get(key or "")
        self.captures[clip["name"]] = {
            "at": at,
            "clip": clip,
            "unit": item["unit"] if item is not None else unit,
            "visit": key if item is not None else None,
            "transcript": None,
            "transcribed_at": None,
        }
        # While the visit lasts a newer recording replaces the one before it.
        if item is not None and (item["clip"] is None or key == self.active):
            item["clip"] = clip
            item["transcript"] = item["transcribed_at"] = None
        self.prune()
        self.changed()

    @callback
    def set_transcript(self, name, text, at):
        """Keep what was said in the recording with this file name."""
        capture = self.captures.get(name)
        if self.closed or capture is None:
            return
        capture["transcript"], capture["transcribed_at"] = text, at
        item = self.records.get(capture["visit"] or "")
        if item is not None and item["clip"] and item["clip"]["name"] == name:
            item["transcript"], item["transcribed_at"] = text, at
        self.changed()

    def of_image(self, name):
        """The visit whose image this file is."""
        return self.records.get(self._by_image.get(name, ""))


@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/visitor_journal/subscribe",
        vol.Required("entry_id"): str,
    }
)
@callback
def subscribe_journal(hass, connection, msg):
    """Tell a card that the journal changed; it then reads it again."""
    from .snapshots import authorized

    entry_id, message_id = msg["entry_id"], msg["id"]
    manager = authorized(hass, connection.user, entry_id)
    if manager is None or manager.journal.closed:
        connection.send_error(message_id, "not_found", "Visitor journal unavailable")
        return

    @callback
    def refresh(event):
        if event.data.get("entry_id") != entry_id:
            return
        if authorized(hass, connection.user, entry_id) is not manager:
            stop()
            return
        connection.send_message(
            websocket_api.event_message(message_id, {"entry_id": entry_id})
        )

    @callback
    def closed():
        if authorized(hass, connection.user, entry_id) is not manager:
            connection.send_message(
                websocket_api.event_message(
                    message_id, {"entry_id": entry_id, "closed": True}
                )
            )
            stop()

    @callback
    def stop():
        # Ends both listeners; an unload after that finds nothing to tell.
        for cancel in cancels:
            cancel()
        cancels.clear()

    cancels = [
        hass.bus.async_listen(EVENT_JOURNAL_CHANGED, refresh),
        manager.entry.async_on_state_change(closed),
    ]
    connection.subscriptions[message_id] = stop
    connection.send_result(message_id)
    # The first event makes a card that reconnected read the list again.
    connection.send_message(
        websocket_api.event_message(message_id, {"entry_id": entry_id})
    )


async def remove(hass, entry):
    """Forget the visits of a removed entry.

    Its images stay in the media folder; only those past their retention
    are deleted when the entry is removed (snapshots.expire_saved).
    """
    await Store(hass, 1, f"{DOMAIN}.visitor_journal.{entry.entry_id}").async_remove()
