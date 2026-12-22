"""Choose one picture profile per native camera capture."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .native_session import NativeSession

from .api import StationError

MODES = ("shared", "day", "night", "auto")
DEFAULT_THRESHOLD = 37


def storage_key(profile: str) -> str:
    if profile == "shared":
        return "picture_controls"
    if profile in ("day", "night"):
        return f"picture_controls_{profile}"
    raise ValueError("No active picture profile")


async def select_profile(
    session: NativeSession, options: Mapping[str, Any], meter: bool
) -> tuple[str | None, float | None]:
    mode = options.get("picture_mode", "shared")
    if mode != "auto":
        return (mode if mode in MODES else None), None
    if meter:
        try:
            async with asyncio.timeout(2):
                while session.active and session.owner is not None:
                    mean = await session.client.picture_luma(session.owner)
                    if mean is not None:
                        threshold = options.get("picture_threshold", DEFAULT_THRESHOLD)
                        return (
                            "night" if mean < threshold * 10000 else "day"
                        ), mean / 10000
                    await asyncio.sleep(0.2)
        except (StationError, TimeoutError):
            pass
    return None, None
