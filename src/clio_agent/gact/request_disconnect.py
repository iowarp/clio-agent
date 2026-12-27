"""Bind a request-owned operation to the lifetime of its HTTP connection."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

from fastapi import Request
from starlette.requests import ClientDisconnect


async def while_connected[T](request: Request, operation: Coroutine[Any, Any, T]) -> T:
    """Cancel only this operation on disconnect, after any request body has been read."""
    task = asyncio.create_task(operation)
    disconnected = False

    async def watch() -> None:
        nonlocal disconnected
        # A zero-time is_disconnected() poll can miss the event behind middleware.
        try:
            while (await request.receive())["type"] != "http.disconnect":
                pass
            disconnected = not task.done() and not task.cancelling()
        finally:
            task.cancel()

    watcher = asyncio.create_task(watch())
    try:
        return await task
    except asyncio.CancelledError as exc:
        caller = asyncio.current_task()
        if not disconnected or (caller is not None and caller.cancelling()):
            raise
        raise ClientDisconnect from exc
    finally:
        watcher.cancel()
        await asyncio.wait({watcher})
        if not watcher.cancelled():
            watcher.result()
