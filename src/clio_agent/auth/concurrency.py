"""Swarm-safe concurrency primitives for unified sign-in, refresh, and probing.

Two-level coordination prevents races when tens or hundreds of agent tasks or worker
processes sign in, refresh rotating tokens, or probe the same subject concurrently:

1. **In-process singleflight** (``SubjectCoordinator``): coalesces concurrent ``probe``
   and ``refresh`` coroutines per ``subject_id`` into a single in-flight ``Future``.
2. **Cross-process FileLock + credential-revision CAS**: acquires a per-subject file lock
   at ``<secret_dir>/locks/<sha256>.lock`` before mutating or refreshing credentials and
   computes a deterministic SHA-256 revision digest of the stored secret so a worker
   never refreshes a token that another process already rotated.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, TypeVar

from filelock import FileLock

from clio_agent.vault.store.windows_acl import ensure_private_dir

T = TypeVar("T")


def credential_revision(payload: Any) -> str:
    """Stable SHA-256 digest of a credential payload for compare-and-swap rotation checks."""
    if payload is None:
        return ""
    if isinstance(payload, str):
        raw = payload.encode("utf-8")
    else:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
    return hashlib.sha256(raw).hexdigest()[:24]


class SubjectCoordinator:
    """Per-subject in-process singleflight + cross-process FileLock coordinator."""

    def __init__(self, locks_dir: Path) -> None:
        self._locks_dir = locks_dir
        self._inflight: dict[tuple[str, str], asyncio.Future[Any]] = {}
        self._async_locks: dict[str, asyncio.Lock] = {}

    def _lock_path(self, subject_id: str) -> Path:
        digest = hashlib.sha256(subject_id.encode("utf-8")).hexdigest()[:24]
        return self._locks_dir / f"{digest}.lock"

    @contextmanager
    def process_lock(self, subject_id: str, *, timeout: float = 30.0) -> Iterator[None]:
        """Acquire the cross-process lock for ``subject_id`` (safe across Windows/macOS/Linux)."""
        ensure_private_dir(self._locks_dir)
        lock = FileLock(str(self._lock_path(subject_id)), timeout=timeout)
        with lock:
            yield

    def subject_lock(self, subject_id: str) -> asyncio.Lock:
        lock = self._async_locks.get(subject_id)
        if lock is None:
            lock = asyncio.Lock()
            self._async_locks[subject_id] = lock
        return lock

    async def singleflight(
        self,
        subject_id: str,
        operation: str,
        coro_factory: Callable[[], Awaitable[T]],
    ) -> T:
        """Coalesce concurrent calls to ``(subject_id, operation)`` into one in-flight future."""
        key = (subject_id, operation)
        existing = self._inflight.get(key)
        if existing is not None and not existing.done():
            return await asyncio.shield(existing)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()
        self._inflight[key] = future
        try:
            result = await coro_factory()
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
            raise
        else:
            if not future.done():
                future.set_result(result)
            return result
        finally:
            if self._inflight.get(key) is future:
                self._inflight.pop(key, None)
