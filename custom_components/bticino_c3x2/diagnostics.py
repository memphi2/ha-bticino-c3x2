"""Allowlisted support data without addresses, keys or credentials."""

import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

from . import assist, device_installer
from .api import StationError, read_status
from .coordinator import StationConfigEntry
from .flash import flash_report
from .stt_transcribe import stt_entity
from .visitor_ai import ai_task_entity


def _known_display_builds() -> dict[str, str]:
    builds: dict[str, str] = json.loads(
        Path(__file__).with_name("display_builds.json").read_text()
    )
    return builds


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: StationConfigEntry
) -> dict[str, Any]:
    coordinator = getattr(entry, "runtime_data", None)
    if coordinator is None or coordinator.data is None:
        return {"reachable": None}
    status = coordinator.data
    report: dict[str, Any] = {
        "reachable": coordinator.last_update_success,
        "firmware": status.firmware,
        "agent_version": status.agent_version,
        "capabilities": status.raw.get("capabilities", ["status"]),
        "door_buttons": sum(t.kind == "BNDL" for t in status.targets),
        "staircase_light_buttons": sum(t.kind == "BNSL" for t in status.targets),
        "outdoor_units": len(status.outdoor_units),
        # Only whether one is chosen, never which.
        "visitor_ai_configured": bool(ai_task_entity(entry)),
        "stt_configured": bool(stt_entity(entry)),
    }
    stream = getattr(coordinator, "door_stream", None)
    report["media_readiness"] = {
        "live_enabled": stream is not None,
        "station_reachable": coordinator.last_update_success,
        "outdoor_unit_configured": bool(status.outdoor_units),
        "event_feed_ready": bool(
            getattr(getattr(coordinator, "feed", None), "ready", False)
        ),
        "session_active": bool(getattr(stream, "task", None)),
        "last_setup_problem": getattr(stream, "repair_reason", None),
    }
    # Fixed words only: no assistant's name and nothing that was said.
    report["assist"] = assist.diagnostics(entry)
    panel = getattr(coordinator, "smart_home", None)
    if version := getattr(panel, "panel_version", None):
        report["panel_version"] = version
    if panel and isinstance(getattr(panel, "last_camera", None), dict):
        report["smart_home_camera"] = dict(panel.last_camera)
    if panel and panel.last_exit:
        report["smart_home_last_exit"] = panel.last_exit
        report["smart_home_last_seconds"] = panel.last_seconds
        if failure := getattr(panel, "last_failure", None):
            report["smart_home_last_failure"] = failure
        if heartbeat := getattr(panel, "last_heartbeat", None):
            report["smart_home_heartbeat"] = heartbeat
    if panel and getattr(panel, "display", None):
        report["smart_home_display"] = panel.display.state
    if panel and panel.favourite:
        report["smart_home_favourite"] = panel.favourite.state
        report["smart_home_last_restore"] = panel.favourite.last_restore
    if (feed := getattr(coordinator, "feed", None)) and feed.ready:
        report["session"] = feed.sessions.report()
    peer = getattr(getattr(coordinator, "door_stream", None), "peer", None)
    if peer is not None and (audio := await peer.audio_stats()):
        report["station_audio"] = audio
    if installed := device_installer.report(entry.unique_id):
        # What the station's RAM installer covered or skipped, and why.
        report["station_install"] = {
            "version": installed.get("version"),
            "patches": installed.get("patches"),
        }
    if coordinator.last_update_success:
        try:
            current = await read_status(hass, entry.data, include_display=True)
        except StationError:
            report["display_build"] = {"status": "unavailable"}
        else:
            if current.identity != entry.unique_id:
                report["display_build"] = {"status": "station_changed"}
                return report
            if flash := current.raw.get("flash_writes"):
                report["flash_writes"] = flash_report(flash)
                report["flash_storage"] = flash["health"]
            if levels := current.raw.get("status_led_levels"):
                report["status_led_levels"] = levels
            if digest := current.raw.get("display_digest"):
                if current.raw.get("display_ram_overlay"):
                    build_status = "ram_overlay"
                else:
                    known = await hass.async_add_executor_job(_known_display_builds)
                    build_status = (
                        "expected"
                        if known.get(current.firmware) == digest
                        else "different"
                    )
                report["display_build"] = {
                    "status": build_status,
                    "firmware": current.firmware,
                    "sha256": digest,
                }
            else:
                report["display_build"] = {"status": "unavailable"}
    return report
