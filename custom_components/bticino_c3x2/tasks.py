"""Complete bounded operations before releasing their owner."""

import asyncio


async def finish[T](task: asyncio.Task[T]) -> T:
    """Keep ownership cleanup alive through repeated caller cancellation."""
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result
