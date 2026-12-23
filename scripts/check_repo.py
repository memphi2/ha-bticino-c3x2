#!/usr/bin/env python3
"""Legal, payload and private-value gate for the repository.

Only files that are tracked or would be added (untracked and not ignored) are
checked: nothing that is not the project's own may land in the repository.
Reports name the rule and the path, never the matched text.
"""

from __future__ import annotations

import ast
import hashlib
import io
import ipaddress
import itertools
import re
import subprocess
import sys
import tokenize
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import audit_github_privacy as privacy

COMPONENT = "custom_components/bticino_c3x2"
# Only the source scripts and version are kept in the checkout.
AGENT_BUNDLE = f"{COMPONENT}/device_agent"
BRAND_ICON = f"{COMPONENT}/brand/icon.png"
# Project-owned artwork shared with the C300X project; see docs/legal.md.
PROJECT_OWNED_BRAND_HASH = (
    "cd64c8c333ae2cfde2f32a8681054c1a5755a2edafadec1183501cd774088834"
)

# The licence text as the project ships it.
LICENSE_HASH = "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"
# What the repository consists of: its top-level entries and the kinds of
# file the project writes itself. Anything else needs a decision here.
TOP_LEVEL = {
    ".github",
    ".gitignore",
    "AGENTS.md",
    "LICENSE",
    "NOTICE",
    "PRIVACY.md",
    "README.md",
    "SECURITY.md",
    "THIRD_PARTY_NOTICES",
    "custom_components",
    "docs",
    "hacs.json",
    "native_agent",
    "panel",
    "pytest.ini",
    "requirements-dev.txt",
    "scripts",
    "tests",
}
OWN_SUFFIXES = {
    ".S",
    ".awk",
    ".bash",
    ".c",
    ".conf",
    ".h",
    ".ini",
    ".js",
    ".json",
    ".md",
    ".png",
    ".py",
    ".sh",
    ".txt",
    ".webp",
    ".yaml",
    ".yml",
}
OWN_NAMES = {
    ".gitignore",
    "LICENSE",
    "Makefile",
    "NOTICE",
    "THIRD_PARTY_NOTICES",
    "VERSION",
    "version",
    "wrapper-am",
    "wrapper-av",
}
# Licence texts and notices of other works live in the notice files only.
NOTICE_FILES = {"LICENSE", "NOTICE", "THIRD_PARTY_NOTICES"}
LICENCE_FILE = re.compile(
    r"(?i)^(?:un)?(?:licen[cs]e|copying|copyright|notice|authors)(?:-[a-z0-9.-]+)?(?:\.(?:txt|md|rst))?$"
)
FOREIGN_HEADER = re.compile(
    r"(?i)\bcopyright" + r"\s+(?:\(c\)|©|[12][0-9]{3})"
    r"|SPDX-License-Identifier|@licen[cs]e\b|Permission" + r" is hereby granted"
    r"|\(c\)\s*(?:[A-Za-z][\w .-]*,?\s*)?(?:19|20)[0-9]{2}|\bMIT"
    + r" License\b|@author\b"
    r"|\bBSD[- ](?:[234]-Clause|License)\b"
)
# Licence wording that needs no year; documents may name a licence.
LICENCE_WORDING = re.compile(
    r"(?i)\ball" + r"\s+rights\s+reserved\b|\blicensed" + r"\s+under\b"
    r"|\bgeneral" + r"\s+public\s+licen[cs]e\b"
    r"|\bfree" + r"\s+software;\s+you\s+can\s+redistribute\b"
)
# The folders the project's source, test, documentation and workflow trees
# consist of.
OWN_DIRECTORIES = {
    "panel": set(),
    "native_agent": {"call", "media", "scripts", "src", "tests"},
    "custom_components": {"bticino_c3x2"},
    COMPONENT: {"blueprints", "brand", "device_agent", "frontend", "translations"},
    ".github": {"ISSUE_TEMPLATE", "codeql", "release-notes", "workflows"},
    "docs": {"c3x2", "dev", "images"},
    "scripts": set(),
    "tests": set(),
}
# Every file of those trees, by folder. A new file is added here.
OWN_FILES = {
    COMPONENT: {
        "__init__.py",
        "action_events.py",
        "agent_client.py",
        "agent_transport.py",
        "answer_source.py",
        "assist.py",
        "assist_satellite.py",
        "answering.py",
        "api.py",
        "audio_calibration.py",
        "audio_filters.py",
        "audio_network.py",
        "audio_options.py",
        "binary_sensor.py",
        "blueprint_installer.py",
        "bus_frames.py",
        "button.py",
        "call_actions.py",
        "call_outcome.py",
        "call_registry.py",
        "camera.py",
        "capture_files.py",
        "capture_transcript.py",
        "card_targets.py",
        "chimes.py",
        "config_flow.py",
        "contract_base.py",
        "control.py",
        "coordinator.py",
        "device_installer.py",
        "device_trigger.py",
        "devices.py",
        "diagnostics.py",
        "display_builds.json",
        "display_overlay.py",
        "dnd.py",
        "door_audio.py",
        "door_rtc.py",
        "door_session.py",
        "door_sound.py",
        "door_stream.py",
        "picture_buffer.py",
        "equipment.py",
        "event.py",
        "event_report.py",
        "flash.py",
        "floor_bus.py",
        "frontend.py",
        "hum_learning.py",
        "icons.json",
        "inventory.py",
        "inventory_flow.py",
        "manifest.json",
        "manual.py",
        "media.py",
        "media_actions.py",
        "media_cache.py",
        "media_player.py",
        "media_sdp.py",
        "media_source.py",
        "memory_diagnostics.py",
        "message_transcript.py",
        "native_session.py",
        "next_ring.py",
        "notify.py",
        "number.py",
        "option_draft.py",
        "outdoor_audio.py",
        "panel.py",
        "panel_access.py",
        "panel_boards.py",
        "panel_camera.py",
        "panel_canvas.py",
        "panel_card_flow.py",
        "panel_catalog.py",
        "panel_choices.py",
        "panel_command.py",
        "panel_conditions.py",
        "panel_render.py",
        "panel_controls.py",
        "panel_design.py",
        "panel_design_canvas.py",
        "panel_design_insert.py",
        "panel_design_pages.py",
        "panel_design_search.py",
        "panel_design_validation.py",
        "panel_design_view.py",
        "panel_drawing.py",
        "panel_details.py",
        "panel_energy.py",
        "panel_power_stats.py",
        "panel_entry.py",
        "panel_extras.py",
        "panel_favourite.bash",
        "panel_favourite.py",
        "panel_features.py",
        "panel_flow.py",
        "panel_gauge.py",
        "panel_history.py",
        "panel_hls.py",
        "panel_jobs.py",
        "panel_language.py",
        "panel_map.py",
        "panel_map_tiles.py",
        "panel_order.py",
        "panel_page_selector.py",
        "panel_pages.py",
        "panel_power.py",
        "panel_rtc.py",
        "panel_scripts.py",
        "panel_session.py",
        "panel_launch.py",
        "panel_sound.py",
        "panel_ssh.py",
        "panel_status.py",
        "panel_talk.py",
        "panel_tile_import.py",
        "panel_tiles.py",
        "panel_timers.py",
        "panel_todo.py",
        "panel_visitors.py",
        "picture_clock.py",
        "picture_profiles.py",
        "ram_cleanup.py",
        "ram_guard.py",
        "reception.py",
        "recordings.py",
        "repair_issues.py",
        "repairs.py",
        "ring_capture.py",
        "ring_decision.py",
        "ring_preview.py",
        "ringer.py",
        "select.py",
        "sensor.py",
        "service_target.py",
        "services.py",
        "services.yaml",
        "session_diagnostics.py",
        "session_entities.py",
        "smart_home.py",
        "snapshots.py",
        "spectral_audio.py",
        "speech.py",
        "ssh_key.py",
        "strings.json",
        "stt_transcribe.py",
        "switch.py",
        "talk.py",
        "targets.py",
        "tasks.py",
        "unit_entity.py",
        "unit_platforms.py",
        "video.py",
        "video_messages.py",
        "viewer.py",
        "visitor_ai.py",
        "visitor_journal.py",
        "wire.py",
    },
    f"{COMPONENT}/blueprints": {
        "auto_reply.yaml",
        "calendar_display_reminder.yaml",
        "doorbell_call_android.yaml",
        "doorbell_call_ios.yaml",
        "doorbell_notification.yaml",
        "ring_capture.yaml",
        "visitor_description_announcement.yaml",
    },
    f"{COMPONENT}/brand": {
        "icon.png",
    },
    f"{COMPONENT}/device_agent": {
        "panel.bash",
        "patch-connman.awk",
        "patch-door-sound.awk",
        "patch-wifi.awk",
        "patches.conf",
        "ram-install.bash",
        "recordings.bash",
        "station-idle.sh",
        "status.bash",
        "version",
        "wrapper-am",
        "wrapper-av",
    },
    f"{COMPONENT}/frontend": {
        "c3x2-doorbell-card.js",
        "c3x2-pages.js",
    },
    f"{COMPONENT}/translations": {
        "de.json",
        "en.json",
    },
    "native_agent": {
        "Makefile",
        "build-lock.json",
        "README.md",
        "VERSION",
    },
    "native_agent/call": {
        "am_address.h",
        "am_build.c",
        "am_build.h",
        "am_link.c",
        "am_local_hook.c",
        "am_local_session.c",
        "am_local_session.h",
        "call_dispatch.c",
        "call_dispatch.h",
        "call_owner.c",
        "call_owner.h",
        "code_patch.c",
        "code_patch.h",
        "recipient.h",
        "unit_address.h",
    },
    "native_agent/media": {
        "av_adapter_entry.c",
        "av_owner.c",
        "av_owner.h",
    },
    "native_agent/scripts": {
        "panel.bash",
        "patch-connman.awk",
        "patch-door-sound.awk",
        "patch-wifi.awk",
        "patches.conf",
        "ram-install.bash",
        "recordings.bash",
        "station-idle.sh",
        "status.bash",
        "wrapper-am",
        "wrapper-av",
    },
    "native_agent/src": {
        "agent.h",
        "bus.c",
        "config.c",
        "files.c",
        "http.c",
        "transport.c",
        "transport.h",
        "json.c",
        "local_session.c",
        "main.c",
        "mqtt.c",
        "netcheck.c",
        "picture.c",
        "private_files.c",
        "private_files.h",
        "recipient.c",
        "script.c",
        "stream_limits.h",
        "stream_settings.c",
        "wifi_nl80211.c",
        "wifi_nl80211.h",
        "wifi_worker.c",
    },
    "native_agent/tests": {
        "test_am_local_hook.c",
        "test_am_local_session.c",
        "test_av_owner.c",
        "test_code_patch.c",
        "test_dispatch.c",
        "test_picture.c",
    },
    "panel": {
        "Makefile",
        "build-lock.json",
        "access.h",
        "build-release.sh",
        "cameras.h",
        "charts.h",
        "assist.h",
        "check_listener.py",
        "check_live.py",
        "check_wayland.sh",
        "color_wheel.h",
        "controls.h",
        "design.h",
        "detail_slide.h",
        "design_list.h",
        "dev.c",
        "direct_video.c",
        "direct_video.h",
        "entry.h",
        "entry_date.h",
        "entry_font.h",
        "extras.h",
        "energy.h",
        "favourite.S",
        "guard.c",
        "launcher.c",
        "live.c",
        "live.h",
        "lv_conf.h",
        "main.c",
        "map.h",
        "navigation.h",
        "neighbor.h",
        "playback.h",
        "shades.h",
        "symbols.c",
        "symbols.h",
        "tile_style.h",
        "tiles.h",
        "view.c",
        "view.h",
        "visit_scroll.h",
    },
    ".github": set(),
    ".github/codeql": {
        "codeql-config.yml",
    },
    ".github/ISSUE_TEMPLATE": {
        "bug_report.yml",
        "config.yml",
        "feature_request.yml",
        "support_question.yml",
    },
    ".github/release-notes": {
        "v0.9.1.md",
        "v0.9.2.md",
    },
    ".github/workflows": {
        "codeql.yml",
        "release.yml",
        "validate.yml",
    },
    "docs": {
        "README.md",
        "legal.md",
        "reference.md",
    },
    "docs/c3x2": {
        "1-setup.md",
        "2-use.md",
        "3-troubleshooting.md",
        "4-update-and-removal.md",
        "auto-reply.md",
        "chimes.md",
        "configuration.md",
        "de.md",
        "missed-calls.md",
        "native-talk.md",
        "panel-cards.md",
        "panel-entities.md",
        "smart-home.md",
        "verification.md",
    },
    "docs/dev": {
        "architecture.md",
        "quality.md",
        "native-agent.md",
        "panel.md",
    },
    "docs/images/panel": {
        "add-event.png",
        "agenda.webp",
        "alarmo.webp",
        "climate.webp",
        "energy.webp",
        "flow.webp",
        "forecast.webp",
        "lighting.webp",
        "media.png",
        "notice.webp",
        "shades.png",
        "tiles.webp",
        "today.webp",
        "water-heater.png",
    },
    "docs/images/readme": {
        "ha-doorbell-card-en.webp",
        "ha-garden-gate-card-en.webp",
        "support-ko-fi.webp",
    },
    "scripts": {
        "audit_github_privacy.py",
        "check_release.py",
        "check_repo.py",
        "package.py",
        "release.sh",
        "relink.sh",
        "verify-release.sh",
    },
    "tests": {
        "agent_double.py",
        "agent_tls.py",
        "media_helpers.py",
        "ram_station.py",
        "runtime_double.py",
        "test_action_events.py",
        "test_agent_link.py",
        "test_agent_modules.py",
        "test_am_adapter_contract.py",
        "test_am_link.py",
        "test_assist.py",
        "test_audio_calibration.py",
        "test_audio_network.py",
        "test_auto_reply.py",
        "test_av_adapter_contract.py",
        "test_blueprints.py",
        "test_browser_microphone.py",
        "test_bus_frames.py",
        "test_call_registry.py",
        "test_config_flow.py",
        "test_controls.py",
        "test_cpu_usage.py",
        "test_device_installer.py",
        "test_device_triggers.py",
        "test_discovery.py",
        "test_display_overlay.py",
        "test_door_audio.py",
        "test_door_sound.py",
        "test_door_stream.py",
        "test_equipment.py",
        "test_event_report.py",
        "test_event_sources.py",
        "test_flash.py",
        "test_free_channel.py",
        "test_frontend.py",
        "test_github_privacy_audit.py",
        "test_ha_entry.py",
        "test_hum_learning.py",
        "test_indoor_speaker.py",
        "test_intercom.py",
        "test_inventory.py",
        "test_lifecycle.py",
        "test_live_still.py",
        "test_local_recipient.py",
        "test_media.py",
        "test_media_cache.py",
        "test_media_sdp.py",
        "test_missed_calls.py",
        "test_native_agent.py",
        "test_native_am_session.py",
        "test_native_camera_talk.py",
        "test_native_session.py",
        "test_native_session_handoff.py",
        "test_next_ring.py",
        "test_options.py",
        "test_outdoor_audio.py",
        "test_package.py",
        "test_panel_access.py",
        "test_panel_actions.py",
        "test_panel_boards.py",
        "test_panel_c300x_end.py",
        "test_panel_camera.py",
        "test_panel_canvas_layout.py",
        "test_panel_catalog.py",
        "test_panel_climate_range.py",
        "test_panel_controls.py",
        "test_panel_design.py",
        "test_panel_design_validation.py",
        "test_panel_domain_matrix.py",
        "test_panel_energy.py",
        "test_panel_entity_features.py",
        "test_panel_entry.py",
        "test_panel_extras.py",
        "test_panel_features.py",
        "test_panel_gauge.py",
        "test_panel_history.py",
        "test_panel_layout_options.py",
        "test_panel_power.py",
        "test_panel_scripts.py",
        "test_panel_sound.py",
        "test_panel_sources.py",
        "test_panel_status.py",
        "test_panel_talk.py",
        "test_panel_tile_editor.py",
        "test_panel_tiles.py",
        "test_panel_timers.py",
        "test_panel_todo.py",
        "test_panel_umlauts.py",
        "test_panel_visitors.py",
        "test_picture_clock.py",
        "test_picture_controls.py",
        "test_ram_backup.py",
        "test_ram_cleanup.py",
        "test_ram_install.py",
        "test_reception.py",
        "test_recordings.py",
        "test_relay_servers.py",
        "test_release_checks.py",
        "test_repairs.py",
        "test_repo_gate.py",
        "test_ring_actions.py",
        "test_ringer_refresh.py",
        "test_rtc_mdns.py",
        "test_service_access.py",
        "test_session_diagnostics.py",
        "test_smart_home.py",
        "test_snapshots.py",
        "test_spectral_audio.py",
        "test_ssh_errors.py",
        "test_station_features.py",
        "test_status.py",
        "test_stream_limits.py",
        "test_talk_offer.py",
        "test_translations.py",
        "test_unit_platforms.py",
        "test_view_start.py",
        "test_viewer.py",
        "test_wlan_patch.py",
        "translated.py",
    },
}
REQUIRED_PATHS = (
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES",
    "PRIVACY.md",
    "README.md",
    "docs/legal.md",
    "docs/reference.md",
    BRAND_ICON,
)
FORBIDDEN_REPO_DIRS = {
    "backups",
    "captures",
    "dist",
    "external",
    "extracted",
    "firmware",
    "node_modules",
    "original_firmware",
    "rootfs",
    "third_party",
    "vendor",
}
FORBIDDEN_PAYLOAD_SUFFIXES = {
    ".7z",
    ".a",
    ".apk",
    ".bin",
    ".bz2",
    ".deb",
    ".elf",
    ".eot",
    ".ext4",
    ".fwz",
    ".gz",
    ".har",
    ".ico",
    ".img",
    ".ipk",
    ".o",
    ".otf",
    ".pcap",
    ".pcapng",
    ".pdf",
    ".rpm",
    ".so",
    ".squashfs",
    ".svg",
    ".tar",
    ".tgz",
    ".ttf",
    ".ubi",
    ".woff",
    ".woff2",
    ".xz",
    ".zip",
}
PAYLOAD_MAGIC = {
    b"\x7fELF": "ELF executable or library",
    b"PK\x03\x04": "zip archive",
    b"\x1f\x8b": "gzip data",
    b"\xfd7zXZ\x00": "xz data",
    b"7z\xbc\xaf\x27\x1c": "7z archive",
    b"hsqs": "squashfs image",
    b"UBI#": "UBI image",
    b"\xd4\xc3\xb2\xa1": "packet capture",
    b"\x0a\x0d\x0d\x0a": "packet capture",
}
# Pictures, recordings and logs: only the project's own documentation images, by
# their hash, and the brand icon, which has its own check. A camera still, a
# recording or a log of a station never belongs here.
OWN_PICTURES = {
    "docs/images/panel/water-heater.png": (
        "90388c7b0431ce7e958bdb4d657e0da7c20e08e413c046d6d585b789193af1b5"
    ),
    "docs/images/panel/shades.png": (
        "a0b81131073ae47726b9dadb08bc322e6cdcc126eb2a3fe80fb965a7c6ff519c"
    ),
    "docs/images/panel/media.png": (
        "3f54a75b46e5c1fa6d84d91723352840dd204d8792c29d32a0db5c6974fa4de0"
    ),
    "docs/images/panel/add-event.png": (
        "ffe64fdc5915d5fbb5b41551708781916cb87f09ece554d8110bbc64c68d4c06"
    ),
    "docs/images/panel/notice.webp": (
        "b9b08be2700bcab91682eac78e2f99f72725e585b5a4b1afabdcdf49fb77cd47"
    ),
    "docs/images/panel/flow.webp": (
        "22fe685c8443b6691d1e63493cfe0ead7a2a46812af9c47f7ac91c7bdd80870f"
    ),
    "docs/images/panel/today.webp": (
        "38835094398569cfd42a8b2b0019eb81e64c9b7e0ac7122538dda75d28cbbb17"
    ),
    "docs/images/panel/forecast.webp": (
        "790b38e4e7998a120fa86ca74800fa13e815118e4594806bebcc8d12fa0639cc"
    ),
    "docs/images/panel/agenda.webp": (
        "4b7921c0bdca3fa1b703261bf39b4b1638eb2e44ab36fc3f7b5ec6c7a6c0dc45"
    ),
    "docs/images/panel/alarmo.webp": (
        "fc47f7872a1188078507299fa4227e0ac661df19890f718d0aea9d799f6c5394"
    ),
    "docs/images/panel/climate.webp": (
        "79b9030e17e0f048e0db4c08232af6a723524f3d2018b2188f5ee9c5aa875498"
    ),
    "docs/images/panel/energy.webp": (
        "3427c4a5220864500e574597078457feda6ce4765717bce61ee81ddfd9ee32fc"
    ),
    "docs/images/panel/lighting.webp": (
        "ebd473d4ca7e031eec05733d98c233f20f0342f47510e7327942b9cd8670ecbe"
    ),
    "docs/images/panel/tiles.webp": (
        "c8ac160f1e08d38dc8ec0f028d3dd272fbaaa1504e02a3c0e324f27edfe6f735"
    ),
    "docs/images/readme/ha-doorbell-card-en.webp": (
        "96e3845e07123e689cabe42ec769eea70f42479796eba6f1fb658914e2010f66"
    ),
    "docs/images/readme/ha-garden-gate-card-en.webp": (
        "eabf3c7bce27daa871bc6cf638d8eb62d5b371bba1830eb564fd839f951a78bb"
    ),
    "docs/images/readme/support-ko-fi.webp": (
        "6b86af4a59d2ff2e5ad09a20210b5f640f9f900a06e60c118641a80f12156286"
    ),
}
MEDIA_SUFFIXES = {
    ".avi",
    ".bmp",
    ".flac",
    ".gif",
    ".h264",
    ".h265",
    ".jpeg",
    ".jpg",
    ".log",
    ".m4a",
    ".mkv",
    ".mov",
    ".mp3",
    ".mp4",
    ".ogg",
    ".opus",
    ".png",
    ".wav",
    ".webm",
    ".webp",
}
MEDIA_MAGIC = (
    b"\xff\xd8\xff",
    b"\x89PNG",
    b"GIF8",
    b"RIFF",
    b"OggS",
    b"ID3",
    b"fLaC",
    b"\x1a\x45\xdf\xa3",
)
TEXT_SUFFIXES = {
    "",
    ".awk",
    ".bash",
    ".c",
    ".cc",
    ".cfg",
    ".conf",
    ".cpp",
    ".dart",
    ".h",
    ".hpp",
    ".htm",
    ".html",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".kt",
    ".md",
    ".pl",
    ".py",
    ".qml",
    ".S",
    ".sh",
    ".smali",
    ".toml",
    ".txt",
    ".xml",
    ".yaml",
    ".yml",
}
CODE_SUFFIXES = {".bash", ".c", ".h", ".js", ".pl", ".py", ".S", ".sh"}

FIRMWARE_EXCERPT_PATTERNS = {
    "generated-symbol": re.compile(
        r"\b(?:FUN|DAT|LAB|PTR|thunk_FUN)_[0-9a-fA-F]{6,}\b"
        r"|\b(?:param|local)_[0-9]+\b(?=[^\n]{0,40}(?:\)|=|;))"
        r"|\b(?:undefined[1248]|[iulbcps]Var[0-9]+)\b"
        r"|\b(?:sub|loc|off|unk|byte|dword|qword)_[0-9A-Fa-f]{4,}\b"
        r"|\b__(?:fastcall|thiscall)\b|\b_(?:DWORD|QWORD|BYTE|WORD|OWORD)\b"
    ),
    "instruction-listing": re.compile(
        r"^\s*(?:0x)?[0-9a-fA-F]{5,16}:?\s+(?:[0-9a-fA-F]{2}\s){4}\s*[a-z]{2,6}\b"
        r"|^\s*(?:0x)?[0-9a-fA-F]{4,16}:\s+[0-9a-fA-F]{8}\s+[a-z]{2,6}\b",
        re.MULTILINE,
    ),
    # A field read at a fixed distance from a pointer, as recovered code has it.
    "pointer-arithmetic": re.compile(
        r"\*\s*\(\s*(?:unsigned\s+)?(?:long|int|short|char|u?int[0-9]+_t)\s*\*\s*\)"
        r"\s*\(\s*\w+\s*\+\s*0[xX][0-9a-fA-F]+\s*\)"
    ),
}
HEX_ADDRESS = re.compile(r"\b0[xX]([0-9a-fA-F]{4,})\b")
# Structure offsets below 0x1000 likewise stay in code: no comment names one
# as "<base> + 0x..", and documents name no hexadecimal value at all.
HEX_VALUE = re.compile(r"\b0[xX]([0-9a-fA-F]{2,})\b")
STRUCTURE_OFFSET = re.compile(r"\+\s*0[xX]([0-9a-fA-F]+)\b")
# Documents describe what the project does, not how the station's programs
# work inside: they name neither those programs' files nor the functions the
# adapters bind to: every name the code resolves at run time.
DOCUMENT_SUFFIXES = {".md"}
DOCUMENT_NAMES = {"NOTICE"}
FIRMWARE_PROGRAM = re.compile(r"\bbt_[a-z][a-z0-9_]*\b")
FIRMWARE_SYMBOLS = (
    "buf_to_openmsg",
    "free_json_msg",
    "free_message",
    "init_mqtt",
    "init_mqtt_ext",
    "init_mqtt_with_name_and_time",
    "jsonbuf_to_jsonmsg",
    "jsonmsg_to_jsonbuf",
    "mqtt_publish",
    "mqtt_publish_ext_to",
    "mqtt_register_subscribe_callback",
    "new_id",
    "new_openmsg_cmd",
    "openmsg_to_buf",
    "send_msg_to_mon",
    "send_msg_to_stack_op_cmd",
)
FIRMWARE_SYMBOL = re.compile(r"\b(?:" + "|".join(FIRMWARE_SYMBOLS) + r")\b")
C_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"')
# The programs the installer and the agent address at run time.
RUNTIME_PROGRAMS = {
    "bt_" + "answering_machine",
    "bt_" + "av_media",
    "bt_" + "daemon",
    "bt_" + "netatmo",
}
C_COMMENT = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
HASH_COMMENT = re.compile(r"(?m)(?:^|[ \t])#[^\n]*")
PY_DOCSTRING = re.compile(r'""".*?"""|\'\'\'.*?\'\'\'', re.DOTALL)
C_SUFFIXES = {".c", ".cc", ".cpp", ".dart", ".h", ".hpp", ".js", ".kt", ".qml", ".S"}
HASH_SUFFIXES = {
    ".awk",
    ".bash",
    ".cfg",
    ".conf",
    ".ini",
    ".pl",
    ".py",
    ".sh",
    ".toml",
    ".yaml",
    ".yml",
}
# Private values that must never appear: vendor-assigned station MAC
# addresses (the manufacturer's OUI), tokens and the maintainer's identity
# outside the public repository URL.
OWNER = "mem" + "phi2"
PUBLIC_REPOSITORY_URL = "https://github.com/" + OWNER + "/ha-bticino-c3x2"
# Public repositories of the maintainer that the documentation links to.
PUBLIC_REPOSITORY_URLS = (
    PUBLIC_REPOSITORY_URL,
    "https://github.com/" + OWNER + "/ha-bticino-c300x",
)
# Between the words of a note: spaces, line breaks, comment marks and quotes,
# so that a note wrapped over comment lines or quoted is still one note.
_GAP = r"[\s#*/;'\"`-]+"
# The maintainer's public GitHub handle, as the manifest's code owner.
PUBLIC_MAINTAINER = re.compile(r"(?<![\w@])@" + OWNER + r"(?![\w-])")
DENY_PATTERNS = {
    "station-mac": re.compile(r"(?i)\b00[.:-]?03[.:-]?50(?:[.:-]?[0-9a-f]{2}){3}\b"),
    # A module id holds part of the station's MAC address; a synthetic one ends
    # in a small number.
    "station-module-id": re.compile(
        r"(?i)\b[0-9a-f]{6}-[0-9a-f]{4}-(?!00000000)[0-9a-f]{12}\b"
    ),
    # Where and how something was found out belongs in the research notes
    # outside this repository.
    "development-note": re.compile(
        r"(?i)\bverified" + _GAP + r"installation\b"
        r"|\b(?:reverse[- ]engineer(?:ing|ed)?|firmware analysis|binary analysis|"
        r"disassembl\w*|decompil\w*|sniffed" + _GAP + r"(?:with|on|from))\b"
        r"|\ban"
        + _GAP
        + r"der"
        + _GAP
        + r"Station"
        + _GAP
        + r"(?:gemessen|belegt|beobachtet|mitgeschnitten)\b"
        r"|\b(?:we|i)" + _GAP + r"found" + _GAP + r"(?:out" + _GAP + r")?that\b"
        r"|\btraced" + _GAP + r"(?:in|through|from)" + _GAP + r"the\b"
        r"|\bmeasured" + _GAP + r"on" + _GAP + r"a\b"
        r"|\bim" + _GAP + r"Mitschnitt\b|\bdurch" + _GAP + r"Ausprobieren\b"
        r"|\bmitgeschnitten\b|\bherausgefunden\b"
        r"|\b(?:as|like)" + _GAP + r"bt_[a-z]"
        r"|\bread" + _GAP + r"from" + _GAP + r"firmware\b"
        r"|\b(?:recorded|captured|seen|observed|measured)"
        + _GAP
        + r"(?:on|at)"
        + _GAP
        + r"(?:(?:a|the)"
        + _GAP
        + r"(?:(?:real|physical)"
        + _GAP
        + r")?station|firmware)\b"
    ),
    # Authorship lines of a tool belong in no file.
    "authorship-trailer": re.compile(
        r"(?im)^[\s#*/-]*co-authored-by:|generated"
        + _GAP
        + r"with"
        + _GAP
        + r"\[?claude"
    ),
    "jwt-token": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."),
    "home-assistant-token": re.compile(r"\b" + "LL" + r"AT\b"),
    "personal-owner": re.compile(
        r"(?i)\b" + OWNER + r"\b|noreply\.github\.com|@gmail\.com"
    ),
    # How the station's software works, or when something was tried on it.
    "analysis-note": re.compile(
        r"(?i)\bmemory" + _GAP + r"(?:dump|image)s?\b|\bdumped" + _GAP + r"order\b"
        r"|\boriginal" + _GAP + r"(?:binary|program|firmware)\b"
        r"|\b(?:the|die)" + _GAP + r"firmware" + _GAP + r"(?:sends|checks|expects|"
        r"stores|writes|reads|keeps|sendet|prüft|prueft|erwartet|speichert)\b"
        r"|\b(?:bus|network|packet|serial|uart|usb|wifi|wlan)" + _GAP + r"capture\b"
        r"|\bAnalyse" + _GAP + r"der\b|\bMitschnitt\b"
        r"|\btest" + _GAP + r"build\b"
        r"|\bconfirmed" + _GAP + r"(?:on|at)" + _GAP + r"the" + _GAP + r"station\b"
        r"|\bon\s+20[0-9]{2}-[0-9]{2}-[0-9]{2}\s+at\s+[0-9]{2}:[0-9]{2}\b"
        r"|\b(?:factory(?:"
        + _GAP
        + r"root)?|default"
        + _GAP
        + r"root)"
        + _GAP
        + r"password\b"
        r"|\blibbt[a-z0-9_]*\.so\b"
        r"|\bstrings" + _GAP + r"of" + _GAP + r"the\b"
        r"|\bpreload(?:ing|ed)?"
        + _GAP
        + r"(?:a|the|our)"
        + _GAP
        + r"\w+"
        + _GAP
        + r"into\b"
        r"|\b(?:im|in" + _GAP + r"the)" + _GAP + r"(?:sys)?log" + _GAP + r"gesehen\b"
        r"|\binternally,?" + _GAP + r"the" + _GAP + r"(?:station|firmware|manufacturer)"
        r"|\b(?:averaged|measured)" + _GAP + r"over" + _GAP + r"[0-9]+\b"
        r"|\bgemittelt" + _GAP + r"über" + _GAP + r"[0-9]+\b"
        # Decompiler output indexes numbered variables through casts.
        r"|\(\((?:unsigned\s+)?(?:int|long|char|short|u?int[0-9]+_t)\s*\*\)\s*[av][0-9]+\)\[[0-9]+\]"
    ),
    # Keep version history in the release notes.
    "history-note": re.compile(
        r"(?i)\b(?:changed|added|removed|renamed|introduced|deprecated)"
        + _GAP
        + r"in"
        + _GAP
        + r"(?:v|version"
        + _GAP
        + r")?[0-9]+\.[0-9]+"
        r"|\b(?:it|this|that|they|we|which)" + _GAP + r"used" + _GAP + r"to\b"
        r"|\b(?:earlier|previous|former)" + _GAP + r"(?:versions?|releases?)\b"
        r"|\bpreviously\b|\bsince" + _GAP + r"(?:v|version" + _GAP + r")?[0-9]+\.[0-9]+"
        r"|\bseit" + _GAP + r"v?[0-9]+\.[0-9]"
        r"|\b(?:frühere|früheren|ältere|älteren)" + _GAP + r"Versionen?\b"
    ),
    # Notes, harnesses and results of a test setup stay outside.
    "lab-reference": re.compile(
        r"(?i)\blab(?:oratory)?"
        + _GAP
        + r"(?:checkout|repo(?:sitory)?|notes?|images?|setup|harness)\b"
        r"|/var/tmp/c3x2-[\w.-]*20[0-9]{6}|/tmp/claude-[0-9]"
    ),
    "open-task": re.compile(r"\b(?:TODO|FIXME|XXX)\b"),
    "authorship-note": re.compile(
        r"(?i)\b(?:written|generated|reviewed|created|drafted)"
        + _GAP
        + r"(?:by|with)"
        + _GAP
        + r"(?:claude|chatgpt|copilot|codex|gemini|gpt-?[0-9])"
    ),
    "personal-data": re.compile(
        r"\bssh-(?:ed25519|rsa|dss|ecdsa-sha2-nistp[0-9]+)\s+AAAA[0-9A-Za-z+/]{20,}"
        r"|\$(?:1|5|6|y|2[aby])\$[./0-9A-Za-z]{2,}\$"
        r"|(?i:\b(?:psk|ssid|wpa_passphrase)\b[\"']?\s*[:=]\s*[\"'][^\"'\n]{3,}[\"'])"
        r"|(?i:\b\w*(?:mac|wlan|eth|hwaddr|bssid)\w*\s*[:=]\s*[\"'][0-9a-f]{12}[\"'])"
        r"|(?i:\b[\w-]+\.(?:fritz\.box|home\.arpa|speedport\.ip)\b)"
        r"|\b[A-ZÄÖÜ][a-zäöüß]+(?:weg|straße|strasse|gasse|allee|platz)\s+[0-9]+"
        r"|(?i:\b(?:S/N|serial\s*(?:no\.?|number)|Seriennummer)\s*[:#]?\s*[A-Z0-9][A-Z0-9-]{5,})"
        r"|(?i:\b\w*serial\w*[\"']?\s*[:=]\s*[\"'][A-Z0-9][A-Z0-9-]{7,}[\"'])"
        r"|(?<![\w+])\+[0-9]{1,3}[ /-]?\(?[0-9]{2,5}\)?[ /-]?[0-9]{3,}"
        r"|(?i:\b(?:lat(?:itude)?|lon(?:gitude)?|lng)\b[\"']?\s*[:=]\s*-?[0-9]{1,3}\.[0-9]{4,})"
        r"|(?im:^\s*Passphrase\s*=\s*\S)"
        r"|[\"'](?i:key|psk|passphrase|password|secret)[\"']\s*:\s*[\"']"
        r"(?=[^\"']*[0-9])(?=[^\"']*[A-Za-z])[^\"'\s]{8,}[\"']"
        r"|(?i:[\"'][a-z0-9-]+\.(?:lan|localdomain|intranet)[\"'])"
        r"|(?i:\b[\w.-]+\s*(?:\(at\)|\[at\])\s*[\w-]+\.(?:de|com|org|net|eu|at|ch)\b)"
        # A token of mixed case and digits, as generated for a real entry.
        r"|[\"'](?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])"
        r"(?=[A-Za-z0-9_-]*[_-])"
        r"[A-Za-z0-9_-]{40,}[\"']"
        # A system log line names a host, a process and its id.
        r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) [ 0-3][0-9] "
        r"[0-9]{2}:[0-9]{2}:[0-9]{2} \S+ [\w.-]+\[[0-9]+\]:"
    ),
    # Startup scripts, configuration and paths of a station image.
    "foreign-material": re.compile(
        r"BEGIN INIT" + r" INFO"
        r"|(?i:\b(?:unpacked|extracted|rootfs)[-/][\w./-]*?(?:home|usr|etc)/)"
        r"|(?m:(?:^\s*map\s+\w+\s+set\b[^\n]*\n){3,})"
        r"|(?m:^```qml\b)|\bSettings\.value\("
        r"|(?m:^\[service_(?:wifi|ethernet)_|^Favorite=(?:true|false)$)"
        r"|(?m:^\[Unit\]\s*$|^\s*ExecStart\s*=)"
        # Path data of drawn icons.
        r"|[\"']M\s?-?[0-9][0-9.,\s-]*(?:[LlHhVvCcSsQqTtAaZz]\s?-?[0-9.][0-9.,\s-]*){3,}"
        r"|<path\b[^>]*\bd="
        # A hex dump lists offsets and grouped bytes.
        r"|(?m:^[0-9a-f]{8}: (?:[0-9a-f]{4} ){4})"
    ),
    # How the station's own programs behave, told as a fact about them.
    "vendor-behaviour": re.compile(
        r"(?i)\b(?:stock|original)\s+(?:Flutter|app|UI|firmware|program|daemon|client)\b"
        r"|\b(?:station's|display program|daemon|client)\s+(?:\w+\s+)?calls\s+\w+\(\)"
        r"|\bQ?Settings(?:\.|::)value\("
    ),
    # Where or when something was found out, in English or German.
    "found-out": re.compile(
        r"(?i)\b(?:we|our\s+tests?)\s+(?:discovered|found\s+out|showed|observed|measured)\b"
        r"|\b(?:values?|data|readings?)\s+from\s+the\s+station\s+of\b"
        r"|\b(?:im|aus\s+dem)\s+Image\s+(?:\w+\s+){0,3}(?:gefunden|gesehen|steht)\b"
        r"|\b(?:laut|in\s+der|aus\s+der)\s+Firmware\b"
        r"|\ban\s+der\s+Station\s+(?:\S+\s+){0,3}gesehen\b"
    ),
    # Network names, adapter addresses and host names of a real station.
    "station-network": re.compile(
        r"(?i)\b(?:ssid|wi-?fi\s+name|network\s+name|netzwerkname|wlan-name|network)"
        r"\s*[=:]\s*[^\s\"'<{$`*|]"
        r"|\b(?:mac|adapter|wlan|wifi)\b[^\n]{0,20}\b[0-9a-f]{12}\b"
        r"|\bBTicino-C3X2-[0-9A-F]{4,}\b"
    ),
    "maintainer-name": re.compile(r"\b" + "Ol" + r"li\b"),
}
# Documents describe what our code does, not where the station keeps things.
STATION_PATH = re.compile(r"/home/bticino/")
# Addresses of other people or services: only reserved example domains.
MAIL_ADDRESS = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,})\b")
EXAMPLE_DOMAIN = re.compile(
    r"(?i)(?:^|\.)(?:example\.(?:com|org|net)|[\w-]+\.(?:invalid|example|test))$"
)
# Links to GitHub: the project's own repositories and the upstream sources
# the notices and build name.
GITHUB_LINK = re.compile(r"https?://github\.com/([\w.-]+/[\w.-]+)")
GITHUB_PROJECTS = {
    OWNER + "/ha-bticino-c3x2",
    OWNER + "/ha-bticino-c300x",
    "example/repo",
    "lvgl/lvgl",
    "lvgl/lvgl.git",
    "openssl/openssl",
    "xkbcommon/libxkbcommon",
}
# Code says what it does itself, not whose behaviour it follows.
FOLLOWS_THE_APP = re.compile(
    r"(?i)(?<![a-z])as[\s_]+the[\s_]+app[\s_]+(?:does|did|sends|reads|switches)"
)
# A hardware address is synthetic when four neighbouring bytes repeat one
# digit each, as 00:11:22:33:44:55 does; any other one may be a real device's.
HARDWARE_ADDRESS = re.compile(
    r"(?i)(?<![0-9a-f:.-])(?:(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}"
    r"|[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4})(?![0-9a-f:.-])"
)
# Addresses outside the documentation, private, local and multicast ranges
# may be a real host's. The ones tests name on purpose are listed.
NETWORK_ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w]|\.\d)")
PUBLIC_ADDRESSES = {"1.1.1.1"}
GLOBAL_6 = ipaddress.ip_network("2000::/3")
DOCUMENTATION_6 = ipaddress.ip_network("2001:db8::/32")
# Encoded data: longer than any hash the project names.
ENCODED_BLOCK = re.compile(
    r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{200,}|(?<![0-9a-fA-F])[0-9a-fA-F]{129,}"
    # The same data wrapped over lines, as byte lists, escapes or data words.
    r"|(?m:(?:^[ \t\"']*[A-Za-z0-9+/]{56,}={0,2}[\"'\\, \t]*\n){3,})"
    r"|(?:\b0[xX][0-9a-fA-F]{2}\b[\s,]*){24,}"
    r"|(?:\\x[0-9a-fA-F]{2}){24,}"
    r"|(?m:(?:^\s*\.(?:word|long|quad|byte|inst)\b[^\n]*\n){6,})"
    # Tables of wider values, as checksum or lookup tables.
    r"|(?:\b0[xX][0-9a-fA-F]{3,8}\b\s*,\s*){32,}"
    # Base64 wrapped in shorter lines.
    r"|(?m:(?:^[ \t\"']*[A-Za-z0-9+/]{32,}={0,2}[\"'\\, \t]*\n){8,})"
    r"|(?m:(?:^[ \t\"']*(?=[A-Za-z0-9+/]*[a-z])(?=[A-Za-z0-9+/]*[A-Z])"
    r"[A-Za-z0-9+/]{40,}={0,2}[\"'\\, \t]*\n){4,})"
    r"|(?:\b(?:25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\s*,\s*){48,}"
    # Shorter Base64 of mixed case and digits.
    r"|(?<![A-Za-z0-9+/])(?=[A-Za-z0-9+/]*[0-9])(?=[A-Za-z0-9+/]*[a-z])"
    r"(?=[A-Za-z0-9+/]*[A-Z])[A-Za-z0-9+/]{100,}={0,2}"
)
# A device, home or cloud id written as 12 or 24 hex digits, as a hardware
# address without separators or an object id is.
DEVICE_ID = re.compile(
    r"(?i)\b\w*(?:id|identity|mac|serial|device|station|unit|module|raw|addr|"
    r"cloud|home)\w*[\"']?\s*[:=]\s*[\"']([0-9a-f]{12}|[0-9a-f]{24})[\"']"
)
# A global IPv6 address may be a real host's; the documentation range is not.
NETWORK_ADDRESS_6 = re.compile(
    r"(?i)(?<![0-9a-f:.])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![0-9a-f:.])"
)
# The permission the LGPL asks a combined work to state, in its own words.
RELINK_PERMISSION = (
    "permit modification of the work for the customer's own use and "
    "reverse " + "engineering for debugging such modifications"
)
# Findings that are deliberate, with the reason.
PRIVACY_EXCEPTIONS = {
    # The detector's own network ranges.
    ("scripts/audit_github_privacy.py", "private-network-address"),
    # A link-local ICE candidate the session test must reject.
    ("tests/test_native_am_session.py", "private-network-address"),
    # Synthetic samples of the privacy audit's own tests.
    ("tests/test_github_privacy_audit.py", "private-key"),
    ("tests/test_github_privacy_audit.py", "url-credentials"),
    ("tests/test_github_privacy_audit.py", "personal-home-path"),
    ("tests/test_github_privacy_audit.py", "private-network-address"),
    ("tests/test_github_privacy_audit.py", "credential-shaped-value"),
}
# The gate and its tests name what they reject.
SELF_DESCRIBING = {
    "scripts/check_repo.py",
    "scripts/audit_github_privacy.py",
    "tests/test_repo_gate.py",
    "tests/test_github_privacy_audit.py",
}
# Third-party projects are credited in documentation, never in code.
REFERENCE_MARKERS = (
    "slyoldfox",
    "c300x-controller",
    "bticinoClasse300x",
    "davemajor",
    "bticino-c300x-usb-root",
)
# The last line of the licence text the notices reproduce.
LICENCE_END = "END OF TERMS " + "AND CONDITIONS"
LEGAL_PHRASES = (
    "Trademark notice",
    "not affiliated with, endorsed by, sponsored by, or certified by",
    "No firmware or APK payloads",
    "No vendored third-party code",
    "Media codecs and patents",
    "Repository gate",
    "Apache License, Version 2.0",
)
NOTICE_PHRASES = (
    "not affiliated with, endorsed by, sponsored by, or certified by",
    "trademarks or names of their respective owners",
)


def candidate_files(root: Path = ROOT) -> list[str]:
    """Tracked files plus untracked files that are not ignored."""
    result = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ],
        capture_output=True,
        check=True,
    )
    names = {name for name in result.stdout.decode().split("\0") if name}
    return sorted(
        name for name in names if (root / name).is_file() or (root / name).is_symlink()
    )


def _in_bundle(name: str) -> bool:
    return PurePosixPath(name).parent.as_posix() == AGENT_BUNDLE


def check_payloads(root: Path, names: list[str]) -> list[str]:
    failures = []
    for name in names:
        path = PurePosixPath(name)
        if any(part in FORBIDDEN_REPO_DIRS for part in path.parts[:-1]):
            failures.append(
                f"file inside a forbidden foreign/runtime directory: {name}"
            )
        if (root / name).is_symlink():
            failures.append(f"symbolic link: {name}")
            continue
        if path.suffix.lower() in FORBIDDEN_PAYLOAD_SUFFIXES:
            failures.append(f"binary/firmware/archive/capture payload: {name}")
            continue
        with (root / name).open("rb") as source:
            head = source.read(12)
        for magic, kind in PAYLOAD_MAGIC.items():
            if head.startswith(magic):
                failures.append(f"{kind} payload: {name}")
        media = (
            path.suffix.lower() in MEDIA_SUFFIXES
            or head.startswith(MEDIA_MAGIC)
            or head[4:8] == b"ftyp"
        )
        if (
            media
            and name != BRAND_ICON
            and OWN_PICTURES.get(name)
            != hashlib.sha256((root / name).read_bytes()).hexdigest()
        ):
            failures.append(f"picture, recording or log: {name}")
    return failures


def check_own_files(root: Path, names: list[str]) -> list[str]:
    """Only the project's own top-level entries and kinds of file, and no
    licence text or header of another work outside the notice files."""
    failures = []
    for name in names:
        path = PurePosixPath(name)
        if path.parts[0] not in TOP_LEVEL:
            failures.append(f"unexpected top-level entry: {name}")
        if path.suffix not in OWN_SUFFIXES and path.name not in OWN_NAMES:
            failures.append(f"file kind the project does not write: {name}")
        if name not in NOTICE_FILES and LICENCE_FILE.match(path.name):
            failures.append(f"licence or notice file of another work: {name}")
        if path.name.lower().endswith((".min.js", ".min.css")):
            failures.append(f"minified file the project does not write: {name}")
        for tree, folders in OWN_DIRECTORIES.items():
            inside = path.parts[len(PurePosixPath(tree).parts) : -1]
            if tree == "custom_components" and path.is_relative_to(COMPONENT):
                continue  # The component has its own folder and file lists.
            if path.is_relative_to(tree) and inside and inside[0] not in folders:
                failures.append(f"unexpected folder in {tree}: {name}")
            elif path.is_relative_to(tree) and path.name not in OWN_FILES.get(
                path.parent.as_posix(), ()
            ):
                failures.append(f"file not listed for {tree}: {name}")
        if name in NOTICE_FILES or name in SELF_DESCRIBING:
            continue
        data = _text(root, name)
        if data is None:
            continue
        text = data.decode("utf-8", errors="ignore")
        if FOREIGN_HEADER.search(text) or (
            not _is_document(name) and LICENCE_WORDING.search(text)
        ):
            failures.append(f"copyright or licence header of another work: {name}")
    return failures


def check_text_encoding(root: Path, names: list[str]) -> list[str]:
    """A file named as text holds UTF-8 text, not binary data."""
    failures = []
    for name in names:
        if PurePosixPath(name).suffix not in TEXT_SUFFIXES:
            continue
        data = (root / name).read_bytes()
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            failures.append(f"binary data in a text file: {name}")
            continue
        if b"\0" in data:
            failures.append(f"binary data in a text file: {name}")
    return failures


def check_agent_bundle(root: Path, names: list[str]) -> list[str]:
    """The checkout contains only source copies used by the HA modules."""
    failures = []
    for name in names:
        if not _in_bundle(name):
            continue
        leaf = PurePosixPath(name).name
        source = (
            root
            / "native_agent"
            / ("VERSION" if leaf == "version" else f"scripts/{leaf}")
        )
        if not source.is_file():
            failures.append(f"unexpected agent bundle file: {name}")
        elif source.read_bytes() != (root / name).read_bytes():
            kind = "version" if leaf == "version" else "script"
            failures.append(f"agent bundle {kind} differs from its source: {name}")
    return failures


def _text(root: Path, name: str) -> bytes | None:
    if PurePosixPath(name).suffix not in TEXT_SUFFIXES:
        return None
    data = (root / name).read_bytes()
    return None if data.startswith(b"\x7fELF") else data


def check_private_values(root: Path, names: list[str]) -> list[str]:
    failures = []
    for name in names:
        data = (root / name).read_bytes()
        kinds = privacy.scan_project_file(name.removeprefix(COMPONENT + "/"), data)
        for kind in sorted(kinds):
            if (name, kind) not in PRIVACY_EXCEPTIONS:
                failures.append(f"possible private value ({kind}) in {name}")
        if name in SELF_DESCRIBING:
            continue
        text = data.decode("utf-8", errors="ignore")
        if name == "AGENTS.md":
            text = text.replace("no disassembly or decompiled code", "")
        if name == "THIRD_PARTY_NOTICES":
            text = " ".join(text.split()).replace(RELINK_PERMISSION, "")
        for url in PUBLIC_REPOSITORY_URLS:
            text = text.replace(url, "")
        text = PUBLIC_MAINTAINER.sub("", text)
        for kind, pattern in DENY_PATTERNS.items():
            if kind == "history-note" and re.fullmatch(
                r"\.github/release-notes/v[0-9]+\.[0-9]+\.[0-9]+\.md", name
            ):
                continue
            if pattern.search(text):
                failures.append(f"possible private value ({kind}) in {name}")
        if name.endswith(".md") and STATION_PATH.search(text):
            failures.append(f"possible private value (station-path) in {name}")
        if FOLLOWS_THE_APP.search(text):
            failures.append(f"possible private value (development-note) in {name}")
        if any(
            not EXAMPLE_DOMAIN.search(domain) for domain in MAIL_ADDRESS.findall(text)
        ):
            failures.append(f"possible private value (mail-address) in {name}")
        if set(GITHUB_LINK.findall(text)) - GITHUB_PROJECTS:
            failures.append(f"possible private value (foreign-repository) in {name}")
    return failures


def _synthetic_hardware_address(value: str) -> bool:
    digits = re.sub(r"[^0-9a-f]", "", value.lower())
    pairs = [digits[i : i + 2] for i in range(0, 12, 2)]
    return any(all(p[0] == p[1] for p in pairs[i : i + 4]) for i in range(3))


def _public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if address.version == 6:
        return address in GLOBAL_6 and address not in DOCUMENTATION_6
    return (
        address.is_global and not address.is_multicast and value not in PUBLIC_ADDRESSES
    )


def _synthetic_id(value: str) -> bool:
    """Counting or repeating digits, as written by hand for a test."""
    digits = [int(c, 16) for c in value.lower()]
    steps = [b - a for a, b in itertools.pairwise(digits)]
    return sum(step in (0, 1) for step in steps) >= len(steps) - 2


def check_device_values(root: Path, names: list[str]) -> list[str]:
    """Hardware and network addresses that may be a real device's, and
    encoded data."""
    failures = []
    for name in names:
        if name in SELF_DESCRIBING or _in_bundle(name):
            continue
        data = _text(root, name)
        if data is None:
            continue
        text = data.decode("utf-8", errors="ignore")
        if any(
            not _synthetic_hardware_address(found)
            for found in HARDWARE_ADDRESS.findall(text)
        ):
            failures.append(f"possible private value (hardware-address) in {name}")
        if any(
            _public_address(found)
            for found in NETWORK_ADDRESS.findall(text) + NETWORK_ADDRESS_6.findall(text)
        ):
            failures.append(f"possible private value (public-address) in {name}")
        if any(not _synthetic_id(found) for found in DEVICE_ID.findall(text)):
            failures.append(f"possible private value (device-id) in {name}")
        if ENCODED_BLOCK.search(text):
            failures.append(f"encoded data block in {name}")
    return failures


def _comments(name: str, text: str) -> str:
    """The comments of a code file; of Python its comments and docstrings,
    not the scripts it holds as text."""
    if PurePosixPath(name).suffix != ".py":
        return _prose(name, text)
    found = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.COMMENT:
                found.append(token.string)
        for node in ast.walk(ast.parse(text)):
            if isinstance(
                node,
                ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
            ):
                found.append(ast.get_docstring(node) or "")
    except (SyntaxError, ValueError, tokenize.TokenError):
        return _prose(name, text)
    return "\n".join(found)


def check_firmware_names_in_comments(root: Path, names: list[str]) -> list[str]:
    """Code names a station program where it must; its comments, the strings
    of C code and JSON data do not, except the names listed as needed."""
    failures = []
    for name in names:
        path = PurePosixPath(name)
        suffix = path.suffix
        script = not suffix and path.name not in NOTICE_FILES
        if name in SELF_DESCRIBING or _in_bundle(name):
            continue
        if suffix == ".json" or suffix in {".c", ".h"}:
            text = (root / name).read_text(encoding="utf-8", errors="ignore")
            quoted = text if suffix == ".json" else "\n".join(C_STRING.findall(text))
            if set(FIRMWARE_PROGRAM.findall(quoted)) - RUNTIME_PROGRAMS:
                failures.append(f"firmware program name in data: {name}")
        if not script and suffix not in C_SUFFIXES | HASH_SUFFIXES:
            continue
        text = (root / name).read_text(encoding="utf-8", errors="ignore")
        comments = (
            "\n".join(HASH_COMMENT.findall(text)) if script else _comments(name, text)
        )
        if FIRMWARE_PROGRAM.search(comments):
            failures.append(f"firmware program name in a comment: {name}")
        # C adapters name the function they bind; other code does not.
        if suffix not in {".c", ".h", ".S"} and FIRMWARE_SYMBOL.search(comments):
            failures.append(f"firmware function name in a comment: {name}")
    return failures


def check_test_strings(root: Path, names: list[str]) -> list[str]:
    """Test data names only the station programs and functions the code
    addresses itself."""
    failures = []
    for name in names:
        if name in SELF_DESCRIBING or not (
            name.startswith("tests/") and name.endswith(".py")
        ):
            continue
        try:
            tree = ast.parse((root / name).read_text(encoding="utf-8"))
        except (SyntaxError, ValueError, UnicodeDecodeError):
            failures.append(f"cannot inspect test strings: {name}")
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if set(FIRMWARE_PROGRAM.findall(node.value)) - RUNTIME_PROGRAMS:
                failures.append(f"firmware program name in test data: {name}")
                break
            if FIRMWARE_SYMBOL.search(node.value):
                failures.append(f"firmware function name in test data: {name}")
                break
    return failures


def _script_lines(text: str) -> set[str]:
    return {
        line
        for raw in text.splitlines()
        if len(line := " ".join(raw.split())) >= 12 and not line.startswith("#")
    }


def check_firmware_excerpts(
    root: Path, names: list[str], scripts: tuple[set[str], ...] = ()
) -> list[str]:
    failures = []
    for name in names:
        if name in SELF_DESCRIBING or _in_bundle(name):
            continue
        data = _text(root, name)
        if data is None:
            continue
        text = data.decode("utf-8", errors="ignore")
        if scripts:
            lines = _script_lines(text)
            if name.endswith(".py"):
                try:
                    tree = ast.parse(data)
                except (SyntaxError, ValueError):
                    failures.append(f"cannot check Python literals in {name}")
                    continue
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        lines.update(_script_lines(node.value))
            if any(len(lines & source) >= 2 for source in scripts):
                failures.append(f"possible external startup script in {name}")
        for kind, pattern in FIRMWARE_EXCERPT_PATTERNS.items():
            if pattern.search(text):
                failures.append(f"possible firmware excerpt ({kind}) in {name}")
    return failures


def _prose(name: str, text: str) -> str:
    """The comments of a code file, or all of a document."""
    suffix = PurePosixPath(name).suffix
    if suffix in C_SUFFIXES:
        return "\n".join(C_COMMENT.findall(text))
    if suffix in HASH_SUFFIXES:
        found = HASH_COMMENT.findall(text)
        if suffix == ".py":
            found += PY_DOCSTRING.findall(text)
        return "\n".join(found)
    return text


def check_firmware_addresses(root: Path, names: list[str]) -> list[str]:
    failures = []
    for name in names:
        if name in SELF_DESCRIBING or _in_bundle(name):
            continue
        data = _text(root, name)
        if data is None:
            continue
        prose = _prose(name, data.decode("utf-8", errors="ignore"))
        if any(int(value, 16) >= 0x1000 for value in HEX_ADDRESS.findall(prose)):
            failures.append(f"firmware address in a comment or document: {name}")
    return failures


def _is_document(name: str) -> bool:
    path = PurePosixPath(name)
    return path.suffix in DOCUMENT_SUFFIXES or path.name in DOCUMENT_NAMES


def check_firmware_offsets(root: Path, names: list[str]) -> list[str]:
    """Small offsets: after a "+" in comments, any hexadecimal in documents.
    Values of 0x1000 and above are check_firmware_addresses' findings."""
    failures = []
    for name in names:
        if name in SELF_DESCRIBING or _in_bundle(name):
            continue
        data = _text(root, name)
        if data is None:
            continue
        prose = _prose(name, data.decode("utf-8", errors="ignore"))
        pattern = HEX_VALUE if _is_document(name) else STRUCTURE_OFFSET
        if any(int(value, 16) < 0x1000 for value in pattern.findall(prose)):
            failures.append(f"firmware offset in a comment or document: {name}")
    return failures


def check_firmware_internals(root: Path, names: list[str]) -> list[str]:
    failures = []
    for name in names:
        if name in SELF_DESCRIBING or not _is_document(name):
            continue
        text = (root / name).read_text(encoding="utf-8", errors="ignore")
        if FIRMWARE_PROGRAM.search(text) or FIRMWARE_SYMBOL.search(text):
            failures.append(f"firmware program or function name in a document: {name}")
    return failures


def check_reference_markers(root: Path, names: list[str]) -> list[str]:
    failures = []
    for name in names:
        path = PurePosixPath(name)
        if (
            name in SELF_DESCRIBING
            or _in_bundle(name)
            or path.suffix not in CODE_SUFFIXES
        ):
            continue
        text = (root / name).read_text(encoding="utf-8", errors="ignore").lower()
        for marker in REFERENCE_MARKERS:
            if marker.lower() in text:
                failures.append(
                    f"third-party reference {marker!r} belongs in docs, not code: {name}"
                )
    return failures


def check_legal_documents(root: Path) -> list[str]:
    failures = [
        f"missing required path: {p}"
        for p in REQUIRED_PATHS
        if not (root / p).is_file()
    ]
    licence = root / "LICENSE"
    if (
        licence.is_file()
        and hashlib.sha256(licence.read_bytes()).hexdigest() != LICENSE_HASH
    ):
        failures.append("LICENSE differs from the project's licence text")
    legal = root / "docs/legal.md"
    if legal.is_file():
        text = legal.read_text(encoding="utf-8")
        failures += [
            f"docs/legal.md must mention {p!r}" for p in LEGAL_PHRASES if p not in text
        ]
    third = root / "THIRD_PARTY_NOTICES"
    if third.is_file() and LICENCE_END not in third.read_text(encoding="utf-8"):
        failures.append("THIRD_PARTY_NOTICES must hold the complete licence text")
    notice = root / "NOTICE"
    if notice.is_file():
        text = " ".join(notice.read_text(encoding="utf-8").split())
        failures += [
            f"NOTICE must mention {p!r}" for p in NOTICE_PHRASES if p not in text
        ]
    icon = root / BRAND_ICON
    if (
        icon.is_file()
        and hashlib.sha256(icon.read_bytes()).hexdigest() != PROJECT_OWNED_BRAND_HASH
    ):
        failures.append(
            f"{BRAND_ICON} differs from the project-owned artwork; update docs/legal.md"
        )
    return failures


def _literal_string(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal_string(node.left), _literal_string(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _reads_external_program(tree):
    """Follow paths through local aliases without touching the filesystem."""
    aliases = {}
    system = re.compile(r"(?:^|/)(?:usr/)?(?:s?bin|lib)(?:/|$)")

    def target(node):
        for item in ast.walk(node):
            if isinstance(item, ast.Name) and aliases.get(item.id):
                return True
            if (value := _literal_string(item)) and system.search(value):
                return True
        return False

    for node in sorted(ast.walk(tree), key=lambda n: getattr(n, "lineno", 0)):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
            for dest in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(dest, ast.Name):
                    aliases[dest.id] = target(node.value)
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if (
            isinstance(fn, ast.Attribute)
            and fn.attr in {"open", "read_bytes", "read_text", "glob", "rglob"}
            and target(fn.value)
        ):
            return True
        if (
            isinstance(fn, ast.Name)
            and fn.id == "open"
            and node.args
            and target(node.args[0])
        ):
            return True
    return False


# A public test takes no station address from the environment and opens no
# shell on one.
STATION_TARGET = re.compile(
    r"(?:\benviron(?:\.get)?|\bgetenv)\s*[(\[]\s*[\"'][A-Z0-9_]*"
    r"(?:STATION|HOST|DEVICE|TARGET|ADDRESS|_IP)[A-Z0-9_]*[\"']"
)
REMOTE_SHELL = re.compile(
    r"\basyncssh\.connect\s*\(|\bparamiko\b|[\[(]\s*[\"']ssh[\"']"
)


def check_public_tests(root: Path, names: list[str]) -> list[str]:
    """Keep local image lookups and target emulators out of public checks."""
    failures = []
    forbidden = re.compile(
        r"(?i)\b(?:[a-z0-9_]*rootfs(?:[-_/][\w.-]*)?|"
        r"qemu-(?:arm|aarch64)(?:-static)?|[a-z0-9_]*(?:firmware_root|sysroot|firmware_dir)|"
        r"[a-z0-9]+[-_]labs?|[a-z0-9]+[-_]fwpatch|firmware[-_]tests)\b"
    )
    for name in names:
        path = PurePosixPath(name)
        if not (
            name.startswith(("tests/", ".github/workflows/", "native_agent/tests/"))
            or path.name.startswith(("test_", "check_"))
        ):
            continue
        if name in SELF_DESCRIBING or path.suffix not in TEXT_SUFFIXES:
            continue
        text = (root / name).read_text(errors="replace")
        if STATION_TARGET.search(text) and REMOTE_SHELL.search(text):
            failures.append(f"public test connects to a station: {name}")
        if path.suffix == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                failures.append(f"cannot inspect public test: {name}")
                continue
            parts = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    parts.append(node.value)
                elif isinstance(node, ast.Name):
                    parts.append(node.id)
                elif isinstance(node, ast.BinOp) and (value := _literal_string(node)):
                    parts.append(value)
            if _reads_external_program(tree):
                failures.append(f"public test reads a target program: {name}")
            text = "\n".join([text, *parts])
        if forbidden.search(text):
            failures.append(
                f"public test references external firmware or emulation: {name}"
            )
    return failures


def check(root: Path = ROOT, names: list[str] | None = None) -> list[str]:
    names = candidate_files(root) if names is None else names
    return [
        *check_legal_documents(root),
        *check_public_tests(root, names),
        *check_own_files(root, names),
        *check_payloads(root, names),
        *check_text_encoding(root, names),
        *check_agent_bundle(root, names),
        *check_private_values(root, names),
        *check_device_values(root, names),
        *check_firmware_excerpts(root, names),
        *check_firmware_addresses(root, names),
        *check_firmware_offsets(root, names),
        *check_firmware_internals(root, names),
        *check_firmware_names_in_comments(root, names),
        *check_test_strings(root, names),
        *check_reference_markers(root, names),
    ]


def main() -> int:
    failures = check()
    for failure in failures:
        sys.stderr.write(f"FAIL: {failure}\n")
    if failures:
        return 1
    sys.stdout.write("Repository gate passed\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
