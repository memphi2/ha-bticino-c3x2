"""Read-only, page-scoped view of the local visitor journal."""

import hashlib

from homeassistant.util import dt as dt_util

from .capture_files import clip_exists, valid_clip
from .smart_home import _text

MISSED_ONLY = "smart_home_missed_only"


def _photo(index, content, digest, full, encode):
    if hashlib.sha256(content).hexdigest() != digest:
        return None
    return encode(index, content, full)


class Visitors:
    def __init__(self, entry):
        self.entry = entry
        self.records = []
        self._ids = []
        self.sent = set()

    @property
    def total(self):
        return len(self._ids)

    def load(self, offset=0, *, refresh=True, overview=False):
        """Freeze ordering while browsing, keeping one adjacent row on either side of the overview."""
        manager = getattr(self.entry.runtime_data, "snapshots", None)
        journal = manager.journal if manager else None
        if refresh:
            self._ids = (
                [
                    item["id"]
                    for item in journal.items()
                    if not getattr(self.entry, "options", {}).get(MISSED_ONLY)
                    or item.get("outcome") == "missed"
                ]
                if journal and not journal.closed
                else []
            )
        if offset < 0 or offset % 2 or (offset and offset >= self.total):
            raise ValueError("Invalid visitor page")
        self.records = []
        positions = list(range(offset, min(offset + 4, self.total)))
        if overview and self.total > 4:
            positions = [offset + i for i in (0, 1, 2, 3, -2, -1, 4, 5)]
        for position in positions:
            if not 0 <= position < self.total:
                self.records.append(None)
                continue
            record = journal.current(self._ids[position]) if journal else None
            self.records.append(dict(record) if record else None)
        if refresh or not overview:
            self.sent.clear()
        else:
            self.sent.intersection_update(
                self.photo_key(i) for i in range(len(self.records))
            )

    def photo_key(self, index):
        slot = index % 8
        if slot >= len(self.records) or not (record := self.records[slot]):
            return "-"
        photo = record.get("snapshot")
        if not photo:
            return "-"
        identity = f"{record['id']}:{photo['sha256']}".encode()
        return hashlib.sha256(identity).hexdigest()[:32]

    def recording(self, index):
        slot = index % 8
        if slot >= len(self.records) or not (record := self.records[slot]):
            return None
        clip = valid_clip(record.get("clip"))
        manager = self.entry.runtime_data.snapshots
        if not clip or not manager or manager.journal.closed:
            return None
        current = manager.journal.current(record["id"])
        if current and current.get("clip") == clip:
            return clip
        return None

    async def check_recordings(self, hass, indices):
        records = self.records
        clips = [(i, clip) for i in indices if (clip := self.recording(i))]
        if not clips:
            return
        missing = await hass.async_add_executor_job(
            lambda: [i for i, clip in clips if not clip_exists(hass, clip)]
        )
        for index in missing:
            records[index % 8]["clip"] = None

    def row(self, index, de):
        slot = index % 8
        if slot >= len(self.records):
            label = "Keine Besuche" if de else "No visits"
            return f"{index}\tempty\t0\t{label}\t-\tperson\t-\t-\t-1\t0\t0\t-\t-\t-\t000000\n".encode()
        record = self.records[slot]
        if record is None:
            label = "Besuch entfernt" if de else "Visit removed"
            return f"{index}\tvisit\t0\t{label}\t-\tperson\t-\t-\t-1\t0\t0\tunknown\t-\t-\t6bcaff\n".encode()
        unit = record.get("unit")
        name = (
            self.entry.runtime_data.snapshots.unit_label(unit)
            if unit is not None
            else None
        )
        name = _text(name or ("Eingang" if de else "Entrance"))
        moment = dt_util.as_local(dt_util.utc_from_timestamp(record["at"]))
        stamp = moment.strftime("%d.%m.  %H:%M" if de else "%d %b  %H:%M")
        outcome = record["outcome"]
        status, color = {
            "missed": ("Verpasst" if de else "Missed", "ffa66b"),
            "answered": ("Angenommen" if de else "Answered", "58dcb2"),
            "unknown": ("Besuch" if de else "Visit", "6bcaff"),
        }[outcome]
        media = "clip" if self.recording(index) else "-"
        return f"{index}\tvisit\t0\t{name}\t{stamp}\tperson\t{status}\t{media}\t-1\t0\t0\t{outcome}\t{self.photo_key(index)}\t-\t{color}\n".encode()

    async def image(self, hass, index, full, encode):
        slot = index % 8
        if slot >= len(self.records):
            return None
        record = self.records[slot]
        photo = record and record.get("snapshot")
        manager = self.entry.runtime_data.snapshots
        if not photo or not manager or manager.journal.closed:
            return None
        try:
            content = await manager.read(photo["name"])
            if content:
                packet = await hass.async_add_executor_job(
                    _photo, index, content, photo["sha256"], full, encode
                )
                current = manager.journal.current(record["id"])
                if current and current.get("snapshot") == photo:
                    return packet
        except (OSError, ValueError):
            return None
        return None
