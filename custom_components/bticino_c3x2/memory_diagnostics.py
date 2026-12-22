"""One aggregate debug sample across all stations, using existing refreshes."""

import asyncio
import gc
import logging
from collections import Counter
from time import monotonic

from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


def _objects() -> Counter[str]:
    counts: Counter[str] = Counter()
    for item in gc.get_objects():
        cls = type(item)
        module = getattr(cls, "__module__", None)
        if isinstance(module, str) and module.startswith(__package__ + "."):
            counts[cls.__qualname__] += 1
    return counts


async def sample(hass: HomeAssistant) -> None:
    counts = await hass.async_add_executor_job(_objects)
    counts["tasks"] = sum(
        1
        for task in asyncio.all_tasks()
        if (code := getattr(task.get_coro(), "cr_code", None))
        and "/bticino_c3x2/" in code.co_filename
    )
    state = hass.data[__name__]
    previous = state.get("counts")
    growth = counts - previous if previous is not None else Counter()
    _LOGGER.debug(
        "Integration tasks=%d objects=%d growth=%s",
        counts["tasks"],
        counts.total() - counts["tasks"],
        growth.most_common(8),
    )
    state["counts"] = counts


def schedule(hass: HomeAssistant) -> None:
    if not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    state = hass.data.setdefault(__name__, {})
    now = monotonic()
    if now >= state.get("next", 0):
        state["next"] = now + 600
        hass.async_create_task(sample(hass))
