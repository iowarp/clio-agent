"""Stale-while-revalidate async read cache for Code discovery endpoints."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Generic, TypeVar

logger = logging.getLogger(__name__)
T = TypeVar("T")


class StaleWhileRevalidateCache(Generic[T]):
    """In-memory TTL cache keyed by an external revision that refreshes stale hits in the background.

    A revision mismatch invalidates immediately (synchronous recompute). Past ``ttl_s``
    under the same revision, the cached value is served immediately while one background
    task refreshes it; a background failure logs a structured warning and keeps serving
    the stale entry until the next retry or revision change.
    """

    def __init__(self, name: str, *, ttl_s: float) -> None:
        self.name = name
        self.ttl_s = ttl_s
        self._entry: tuple[float, Any, T] | None = None
        self._refresh_task: asyncio.Task[None] | None = None

    async def get(
        self,
        key_fn: Callable[[], Any],
        loader: Callable[[], Awaitable[T]],
    ) -> T:
        key = key_fn()
        entry = self._entry
        if entry is not None and entry[1] == key:
            if time.monotonic() - entry[0] < self.ttl_s:
                return entry[2]
            self._schedule_refresh(key_fn, loader)
            return entry[2]
        value = await loader()
        self._entry = (time.monotonic(), key_fn(), value)
        return value

    def set(self, key: Any, value: T) -> None:
        self._entry = (time.monotonic(), key, value)

    def invalidate(self) -> None:
        self._entry = None

    def cancel(self) -> None:
        task = self._refresh_task
        if task is not None and not task.done():
            task.cancel()
        self._refresh_task = None

    def _schedule_refresh(
        self,
        key_fn: Callable[[], Any],
        loader: Callable[[], Awaitable[T]],
    ) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            return

        async def _run() -> None:
            try:
                value = await loader()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - background refresh logs and keeps stale value
                logger.warning(
                    "code_read_cache_refresh_failed cache=%s reason=%s error=%s",
                    self.name,
                    getattr(exc, "reason", "") or type(exc).__name__,
                    exc,
                )
                return
            self._entry = (time.monotonic(), key_fn(), value)

        self._refresh_task = asyncio.create_task(_run())
