"""Station sensors: system metrics, CPU, voicemail count and bus address."""

from datetime import timedelta

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import flash
from .api import DOMAIN
from .coordinator import StationConfigEntry
from .devices import ensure_station
from .equipment import MODELS, accessory_key, equipment_device
from .session_entities import setup_sessions
from .unit_platforms import async_setup_unit_sensors
from .visitor_ai import ai_task_entity, snapshot_media_id
from .visitor_journal import EVENT_JOURNAL_CHANGED

# Every state comes from the coordinator.
PARALLEL_UPDATES = 0

METRIC_DESCRIPTIONS = {
    "uptime_seconds": (SensorDeviceClass.UPTIME, None, 1),
    "memory_available_kib": (SensorDeviceClass.DATA_SIZE, "KiB", 1),
    "wifi_signal_dbm": (SensorDeviceClass.SIGNAL_STRENGTH, "dBm", 1),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StationConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    added = set()
    versions = None

    @callback
    def discover():
        nonlocal versions
        if not coordinator.last_update_success:
            return
        status = coordinator.data
        revision = status.raw.get("hardware_revision")
        if versions != (status.firmware, revision):
            ensure_station(hass, entry, status)
            versions = (status.firmware, revision)
        metrics = coordinator.data.raw.get("metrics", {})
        for key in metrics:
            # Some readings only feed another entity.
            if key in METRIC_DESCRIPTIONS and key not in added:
                added.add(key)
                async_add_entities([SystemMetric(coordinator, key)])
        if "device_cpu" not in added and (
            cpu_reading(metrics) is not None
            or "cpu_temperature_millidegrees" in metrics
            or "cpu_frequency_khz" in metrics
        ):
            added.add("device_cpu")
            async_add_entities([CpuUsage(coordinator)])
        if "flash" not in added and "flash_writes" in status.raw:
            added.add("flash")
            async_add_entities([FlashStorage(coordinator)])
        if "voicemail" not in added and "voicemail" in coordinator.data.raw:
            added.add("voicemail")
            async_add_entities([VoicemailCount(coordinator)])

        for target in status.equipment:
            key = (target.kind, target.module_id)
            if target.kind in MODELS and key not in added:
                added.add(key)
                async_add_entities([BusAddress(coordinator, entry, target)])

    entry.async_on_unload(coordinator.async_add_listener(discover))
    discover()
    if coordinator.snapshots is not None:
        async_add_entities([MissedCalls(entry)])
    if coordinator.snapshots is not None and ai_task_entity(entry) is not None:
        async_add_entities([VisitorDescription(entry, coordinator.snapshots)])
    else:
        # The sensor comes and goes with the AI Task entity.
        registry = er.async_get(hass)
        unused = registry.async_get_entity_id(
            "sensor", DOMAIN, visitor_description_id(entry)
        )
        if unused is not None:
            registry.async_remove(unused)
    setup_sessions(entry, async_add_entities)
    async_setup_unit_sensors(hass, entry, async_add_entities)


class SystemMetric(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Derived from the state and the fixed total; history needs neither twice.
    _unrecorded_attributes = frozenset({"used_kib", "usage_percent"})

    def __init__(self, coordinator, key):
        super().__init__(coordinator)
        self.key = key
        self._boot = None
        self._uptime = None
        if key != "uptime_seconds":
            self._attr_entity_registry_enabled_default = False
            self._attr_state_class = SensorStateClass.MEASUREMENT
        identity = coordinator.data.identity
        self._attr_unique_id = f"{identity}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, identity)})
        self._attr_translation_key = key
        self._attr_device_class, self._attr_native_unit_of_measurement, self.divisor = (
            METRIC_DESCRIPTIONS[key]
        )

    @property
    def native_value(self):
        value = self.coordinator.data.raw.get("metrics", {}).get(self.key)
        if self.key == "uptime_seconds" and value is not None:
            if self._uptime == value:
                return self._boot
            # Whole-second uptime and polling latency jitter around the same boot.
            boot = dt_util.utcnow() - timedelta(seconds=value)
            if (
                self._boot is None
                or value < self._uptime
                or abs((boot - self._boot).total_seconds()) > 3
            ):
                self._boot = boot
            self._uptime = value
            return self._boot
        return (
            value / self.divisor if value is not None and self.divisor != 1 else value
        )

    @property
    def extra_state_attributes(self):
        metrics = self.coordinator.data.raw.get("metrics", {})
        if self.key == "wifi_signal_dbm":
            return {"frequency_mhz": metrics.get("wifi_frequency_mhz")}
        if self.key == "memory_available_kib":
            total = metrics.get("memory_total_kib")
            available = self.native_value
            if total and available is not None and total >= available:
                used = total - available
                return {
                    "total_kib": total,
                    "used_kib": used,
                    "usage_percent": round(100 * used / total, 1),
                }
        return None


def cpu_reading(metrics):
    """(time run, idle time of all cores, cores), or None without all three."""
    reading = tuple(
        metrics.get(key)
        for key in ("uptime_centiseconds", "cpu_idle_centiseconds", "cpu_count")
    )
    return None if None in reading else reading


def cpu_usage(before, after):
    """Percent of the cores' time spent busy between two readings."""
    if before is None or after is None or before[2] != after[2]:
        return None
    budget = (after[0] - before[0]) * after[2]
    idle = after[1] - before[1]
    # A restarted station counts from zero again.
    if budget <= 0 or idle < 0:
        return None
    # Whole percent: finer steps of a one-minute average only fill the history.
    return round(max(0.0, 100.0 * (budget - idle) / budget))


class CpuUsage(CoordinatorEntity, SensorEntity):
    """CPU usage between the last two status reads."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "%"
    _attr_suggested_display_precision = 0
    _attr_translation_key = "device_cpu"
    # Temperature and clock change with every read; the usage is the history.
    _unrecorded_attributes = frozenset({"temperature_c", "frequency_mhz"})

    def __init__(self, coordinator):
        super().__init__(coordinator)
        identity = coordinator.data.identity
        self._attr_unique_id = f"{identity}_device_cpu"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, identity)})
        self._reading = cpu_reading(coordinator.data.raw.get("metrics", {}))
        self._attr_native_value = None

    @callback
    def _handle_coordinator_update(self):
        if self.coordinator.last_update_success:
            reading = cpu_reading(self.coordinator.data.raw.get("metrics", {}))
            # The same reading delivered twice says nothing new.
            if reading != self._reading:
                self._attr_native_value = cpu_usage(self._reading, reading)
                self._reading = reading
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self):
        metrics = self.coordinator.data.raw.get("metrics", {})
        attrs = {"cpu_count": metrics.get("cpu_count")}
        for key, attr in (
            ("cpu_temperature_millidegrees", "temperature_c"),
            ("cpu_frequency_khz", "frequency_mhz"),
        ):
            if key in metrics:
                attrs[attr] = metrics[key] / 1000
        return attrs


class VoicemailCount(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"latest_message_transcript"})

    _attr_translation_key = "voicemail_unread"

    def __init__(self, coordinator):
        super().__init__(coordinator)
        identity = coordinator.data.identity
        self._attr_unique_id = f"{identity}_voicemail_unread"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, identity)})

    @property
    def native_value(self):
        return self.coordinator.data.raw.get("voicemail", {}).get("unread")

    @property
    def extra_state_attributes(self):
        counts = self.coordinator.data.raw.get("voicemail", {})
        attrs = {"total": counts.get("total")}
        if modified := counts.get("latest_at"):
            attrs["latest_message_at"] = dt_util.utc_from_timestamp(
                modified
            ).isoformat()
        if self.coordinator.transcripts and counts.get("total"):
            attrs.update(self.coordinator.transcripts.attributes())
        return attrs


def visitor_description_id(entry):
    return f"{entry.unique_id}_visitor_description"


@callback
def _listen_journal(entity):
    @callback
    def changed(event):
        if event.data.get("entry_id") == entity.entry.entry_id:
            entity.async_write_ha_state()

    entity.async_on_remove(entity.hass.bus.async_listen(EVENT_JOURNAL_CHANGED, changed))


class VisitorDescription(SensorEntity):
    """What the latest described visitor image shows; unknown until the first.

    Kept in the visitor journal: an unreachable station keeps it, and the
    sensor has it again after a restart.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "visitor_description"

    def __init__(self, entry, snapshots):
        self.entry = entry
        self.snapshots = snapshots
        self._attr_unique_id = visitor_description_id(entry)
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.unique_id)})

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        _listen_journal(self)

    @property
    def native_value(self):
        visit = self.snapshots.journal.described()
        return visit["description"] if visit else None

    @property
    def extra_state_attributes(self):
        visit = self.snapshots.journal.described() or {}
        image, at = visit.get("snapshot"), visit.get("described_at")
        return {
            "visit_id": visit.get("id"),
            "call_id": visit.get("call_id"),
            "unit": visit.get("unit"),
            "described_at": dt_util.utc_from_timestamp(at).isoformat() if at else None,
            "media_content_id": snapshot_media_id(self.entry.entry_id, image["name"])
            if image
            else None,
        }


class BusAddress(CoordinatorEntity, SensorEntity):
    """Where a module answers on the bus, as the station's inventory names it."""

    _attr_has_entity_name = True
    _attr_translation_key = "bus_address"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry, target):
        # Unavailable while the station does not answer, as on the C300X.
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.unique_id}_{accessory_key(target)}_bus_address"
        self._attr_device_info = equipment_device(entry, target)
        self._attr_native_value = target.address


class FlashStorage(CoordinatorEntity, SensorEntity):
    """Health is the reserve-block status. Write counts measure traffic only."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "flash_storage"
    _unrecorded_attributes = frozenset(
        {
            "overlay_used_bytes",
            "overlay_free_bytes",
            "overlay_usage_percent",
            *(
                f"{field}_{period}"
                for field in ("writes", "bytes", "sectors")
                for period in ("since_boot", "since_ram_protection")
            ),
        }
    )
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_options = ["normal", "warning", "critical"]
        identity = coordinator.data.identity
        self._attr_unique_id = f"{identity}_flash_storage"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, identity)})

    @property
    def native_value(self):
        return flash.condition(
            self.coordinator.data.raw.get("flash_writes", {}).get("health")
        )

    @property
    def extra_state_attributes(self):
        reading = self.coordinator.data.raw.get("flash_writes")
        return flash.attributes(reading) if reading else {}


class MissedCalls(CoordinatorEntity, SensorEntity):
    """Count only the missed outdoor calls still retained in the journal."""

    _attr_has_entity_name = True
    _attr_translation_key = "missed_calls"

    def __init__(self, entry):
        super().__init__(entry.runtime_data)
        self.entry = entry
        self._attr_unique_id = f"{entry.unique_id}_missed_calls"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.unique_id)})

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        _listen_journal(self)

    @property
    def native_value(self):
        journal = self.coordinator.snapshots.journal
        return journal.missed_count()
