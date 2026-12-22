"""Offer the bundled automation blueprints in Home Assistant's blueprint folder."""

import json
import logging
from hashlib import sha256
from pathlib import Path

from homeassistant.components import automation
from homeassistant.components.automation.helpers import async_get_blueprints
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .api import DOMAIN

_LOGGER = logging.getLogger(__name__)

SOURCE = Path(__file__).with_name("blueprints")
# The content last written for each file. A copy that differs from it was
# edited in Home Assistant and stays as it is.
MANIFEST = ".bticino_c3x2_blueprints.json"


def install(config_dir: str | Path) -> list[str]:
    """Copy new blueprints and update unedited ones; returns the names written."""
    target = Path(config_dir, "blueprints", "automation", DOMAIN)
    manifest = _load(target)
    changed = False
    written = []
    for source in sorted(SOURCE.glob("*.yaml")):
        text = source.read_bytes()
        digest = sha256(text).hexdigest()
        copy = target / source.name
        if copy.is_symlink() or (copy.exists() and not copy.is_file()):
            continue
        if copy.exists():
            current = copy.read_bytes()
            if current == text:
                changed |= manifest.get(source.name) != digest
                manifest[source.name] = digest
                continue
            if manifest.get(source.name) != sha256(current).hexdigest():
                _LOGGER.debug("Keeping edited blueprint %s", copy)
                continue
        target.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(text)
        manifest[source.name] = digest
        changed = True
        written.append(source.name)
    if changed:
        payload = {"version": 1, "files": dict(sorted(manifest.items()))}
        (target / MANIFEST).write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
    return written


def _load(target: Path) -> dict[str, str]:
    try:
        files = json.loads((target / MANIFEST).read_text(encoding="utf-8"))["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(files, dict):
        return {}
    return {
        name: digest
        for name, digest in files.items()
        if isinstance(name, str) and isinstance(digest, str)
    }


async def async_install(hass: HomeAssistant) -> list[str]:
    try:
        written: list[str] = await hass.async_add_executor_job(
            install, hass.config.config_dir
        )
    except OSError as err:
        _LOGGER.warning(
            "Could not install optional blueprints (%s)", type(err).__name__
        )
        return []
    if not written:
        return []

    async def refresh(_event: Event | None = None) -> None:
        if not hass.services.has_service("automation", "reload"):
            return
        await async_get_blueprints(hass).async_reset_cache()
        registry = er.async_get(hass)
        targets = {
            item.unique_id
            for name in written
            for key in automation.automations_with_blueprint(hass, f"{DOMAIN}/{name}")
            if (item := registry.async_get(key)) and item.unique_id
        }
        for uid in sorted(targets):
            try:
                await hass.services.async_call(
                    "automation", "reload", {"id": uid}, blocking=True
                )
            except HomeAssistantError as err:
                _LOGGER.warning(
                    "Could not refresh blueprint automation (%s)", type(err).__name__
                )

    if hass.is_running:
        await refresh()
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, refresh)
    return written
