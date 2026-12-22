"""Keep panel tasks reachable through cancellation until cleanup completes."""

import asyncio
from collections.abc import Coroutine
from typing import Any

# Allow brief navigation past a page without querying external providers.
PAGE_SETTLE_SECONDS = 0.15


def start[T](
    jobs: set[asyncio.Task[T]], coroutine: Coroutine[Any, Any, T]
) -> asyncio.Task[T]:
    task = asyncio.create_task(coroutine)
    jobs.add(task)
    task.add_done_callback(jobs.discard)
    return task
