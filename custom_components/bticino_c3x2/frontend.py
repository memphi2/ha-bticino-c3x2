"""Serve the bundled dashboard card and load it in the frontend."""

import asyncio
from contextlib import suppress
from hashlib import sha256
from pathlib import Path

from homeassistant.components import frontend
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.components.lovelace.resources import (
    ResourceStorageCollection,
    ResourceYAMLCollection,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import collection

from .api import DOMAIN

DIRECTORY = Path(__file__).with_name("frontend")
CARD = "c3x2-doorbell-card.js"
URL = f"/{DOMAIN}/frontend"
LOADED = f"{DOMAIN}_card_url"
PAGES = "c3x2-pages.js"
SELECTOR = f"{DOMAIN}_pages_url"
SERVED = f"{DOMAIN}_card_served"


def card_version(filename: str = CARD) -> str:
    """The bundle hash; it changes with any change to the card file."""
    return sha256((DIRECTORY / filename).read_bytes()).hexdigest()[:16]


def card_url() -> str:
    """The card's address; it changes with the file so browsers reload it."""
    return f"{URL}/{CARD}?v={card_version()}"


def _resources() -> dict[str, str]:
    return {LOADED: card_url(), SELECTOR: f"{URL}/{PAGES}?v={card_version(PAGES)}"}


def _lock(hass: HomeAssistant) -> asyncio.Lock:
    lock: asyncio.Lock = hass.data.setdefault(f"{DOMAIN}_frontend_lock", asyncio.Lock())
    return lock


async def async_setup_frontend(hass: HomeAssistant) -> None:
    """Serve and load the card; serialized across concurrent callers."""
    async with _lock(hass):
        await _register(hass)


async def async_remove_frontend(hass: HomeAssistant) -> None:
    """The last station is gone: no dashboard loads the card any more."""
    async with _lock(hass):
        for key in (LOADED, SELECTOR):
            if url := hass.data.pop(key, None):
                with suppress(KeyError):
                    frontend.remove_extra_js_url(hass, url)
        await _async_remove_lovelace_resource(hass)


async def _register(hass: HomeAssistant) -> None:
    resources = await hass.async_add_executor_job(_resources)
    if not hass.data.get(SERVED):
        # A path stays served until Home Assistant stops.
        await hass.http.async_register_static_paths(
            [StaticPathConfig(URL, str(DIRECTORY), False)]
        )
        hass.data[SERVED] = True
    for key, url in resources.items():
        previous = hass.data.get(key)
        if previous != url:
            if previous is not None:
                with suppress(KeyError):
                    frontend.remove_extra_js_url(hass, previous)
            with suppress(KeyError):
                frontend.add_extra_js_url(hass, url)
            hass.data[key] = url
    url = resources[LOADED]
    # Register the card as a Lovelace module resource as well, and keep that
    # resource's version in step with the file. A manually added card instance
    # loads through this resource; without the update a changed card keeps the
    # browser on the old ?v= and the dashboard never picks up the new version.
    await _async_ensure_lovelace_resource(hass, url)


async def _card_resources(
    hass: HomeAssistant,
) -> tuple[ResourceStorageCollection, list[dict[str, object]]] | None:
    """The Lovelace resources and those of this card, or None without them."""
    lovelace_data = hass.data.get(LOVELACE_DATA)
    if lovelace_data is None:
        return None
    resources = lovelace_data.resources
    if isinstance(resources, ResourceYAMLCollection):
        return None
    try:
        await resources.async_get_info()
    except (HomeAssistantError, OSError, ValueError):
        # Never write an apparently empty collection after a failed read.
        return None

    resource_url = f"{URL}/{CARD}"
    return resources, [
        item
        for item in resources.async_items()
        if isinstance(item, dict)
        and str(item.get("url", "")).split("?", maxsplit=1)[0] == resource_url
    ]


async def _async_remove_lovelace_resource(hass: HomeAssistant) -> None:
    """Delete the card's Lovelace resources."""

    found = await _card_resources(hass)
    if found is None:
        return
    await _delete_resources(*found)


async def _delete_resources(
    resources: ResourceStorageCollection, items: list[dict[str, object]]
) -> None:
    for item in items:
        item_id = item.get("id")
        if isinstance(item_id, str):
            with suppress(collection.ItemNotFound):
                await resources.async_delete_item(item_id)


async def _async_ensure_lovelace_resource(hass: HomeAssistant, module_url: str) -> None:
    """Register the bundled card as a Lovelace module resource and update it."""

    found = await _card_resources(hass)
    if found is None:
        return
    resources, matching = found

    data = {"url": module_url, "res_type": "module"}
    if not matching:
        await resources.async_create_item(data)
        return
    keeper = matching[0]
    keeper_id = keeper.get("id")
    if not isinstance(keeper_id, str):
        return
    if keeper.get("url") != module_url or keeper.get("type") != "module":
        await resources.async_update_item(keeper_id, data)
    await _delete_resources(resources, matching[1:])
