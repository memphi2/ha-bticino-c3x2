"""Bounded automation sessions with ownership separate from browser sessions."""

import asyncio
from contextlib import aclosing

from .api import StationError
from .call_registry import view_unit
from .service_target import invalid


async def media_action(hass, target, *, kind, duration_seconds=None):
    entry = target.entry
    stream = entry.runtime_data.door_stream
    if not stream or (kind == "home_call" and target.unit_id):
        raise invalid("media_action_unavailable")
    current = getattr(stream, "automation", None)
    if duration_seconds is None:
        if current and current[:2] == (kind, target.unit_id):
            task = current[2]
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return
    if not entry.runtime_data.last_update_success:
        raise invalid("media_action_unavailable")
    if current or stream.task:
        raise invalid("picture_busy")
    if kind == "view" and not view_unit(entry, target.unit_id):
        raise invalid("media_action_unavailable")
    started = asyncio.Event()

    async def hold():
        try:
            async with asyncio.timeout(duration_seconds):
                if kind == "home_call":
                    task = await stream.start_home_session(started)
                    try:
                        await asyncio.shield(task)
                    finally:
                        await stream.end_home_call(task)
                else:
                    async with aclosing(
                        stream.watch(target.unit_id, exclusive=True)
                    ) as pictures:
                        async for _ in pictures:
                            started.set()
        except (TimeoutError, StationError):
            return
        finally:
            if stream.automation and stream.automation[2] is asyncio.current_task():
                stream.automation = None

    job = entry.async_create_background_task(
        hass, hold(), "C3X2 timed media", eager_start=False
    )
    stream.automation = (kind, target.unit_id, job)
    ready = asyncio.create_task(started.wait())
    try:
        await asyncio.wait((job, ready), return_when=asyncio.FIRST_COMPLETED)
        if not started.is_set():
            if not job.cancelled():
                job.result()
            raise invalid("media_action_unavailable")
    finally:
        ready.cancel()
        if not started.is_set():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            if stream.automation and stream.automation[2] is job:
                stream.automation = None
