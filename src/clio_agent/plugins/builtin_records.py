"""The plugins that ship inside clio-agent, loaded once and re-stamped in the background.

Split out of :mod:`clio_agent.plugins.store`, which re-exports :func:`builtin_records`
and :data:`BUILTIN_MARKETPLACE` for its callers.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path

from clio_agent.plugins.commands import BUILTIN_ROOT
from clio_agent.plugins.loader import load_plugin
from clio_agent.plugins.package_files import source_stamp
from clio_agent.plugins.records import PluginRecord

BUILTIN_MARKETPLACE = "clio-builtin"
logger = logging.getLogger(__name__)

#: The built-in records last loaded, with the (root, file stamp) they were loaded from.
_BUILTIN_LOADED: tuple[tuple[str, str], tuple[PluginRecord, ...]] | None = None
#: When the stamp was last taken; built-ins change only in a dev checkout, so the
#: tree walk runs at most once per this many seconds, on its own thread.
_BUILTIN_RECHECK_S = 2.0
_builtin_checked_at = 0.0
_builtin_recheck = threading.Lock()  # held by the one thread re-stamping the tree
_builtin_executor: ThreadPoolExecutor | None = None
_cold_lock = threading.Lock()
_cold_loads: dict[str, tuple[int, Future[tuple[PluginRecord, ...]]]] = {}
_reading: ContextVar[bool] = ContextVar("clio_reading_builtins", default=False)


def _builtin_rechecker() -> ThreadPoolExecutor:
    # A standing worker: starting a thread per check blocks the caller until it runs.
    global _builtin_executor
    if _builtin_executor is None:
        _builtin_executor = ThreadPoolExecutor(1, thread_name_prefix="clio-builtin-plugins")
    return _builtin_executor


def _load_builtins(root: Path) -> tuple[PluginRecord, ...]:
    return tuple(
        load_plugin(child, marketplace=BUILTIN_MARKETPLACE, trusted=True)
        for child in sorted(root.iterdir())
        if (child / "plugin.json").is_file()
    )


def _recheck_builtins(root: Path) -> None:
    """Re-stamp the built-in tree and reload it if it moved (background thread)."""
    global _BUILTIN_LOADED, _builtin_checked_at
    try:
        loaded = _BUILTIN_LOADED
        if loaded is None or loaded[0][0] != str(root):
            return
        key = (str(root), source_stamp(root))
        if loaded[0] != key:
            records = _load_builtins(root)
            with _cold_lock:
                if _BUILTIN_LOADED is loaded and BUILTIN_ROOT == root:
                    _BUILTIN_LOADED = (key, records)
    except Exception:  # noqa: BLE001 - logged; loaded records stay, next due read retries
        logger.warning("built-in plugin recheck failed", exc_info=True)
    finally:
        if BUILTIN_ROOT == root:
            _builtin_checked_at = time.monotonic()
        _builtin_recheck.release()


def _read_cold(root: Path) -> tuple[PluginRecord, ...]:
    """Publish the first complete read, never a late result for a different root."""
    global _BUILTIN_LOADED, _builtin_checked_at
    token = _reading.set(True)
    try:
        key = (str(root), source_stamp(root))
        records = _load_builtins(root)
    finally:
        _reading.reset(token)
    with _cold_lock:
        loaded = _BUILTIN_LOADED
        if loaded is not None and loaded[0][0] == key[0]:
            return loaded[1]
        if BUILTIN_ROOT == root:
            _builtin_checked_at = time.monotonic()
            _BUILTIN_LOADED = (key, records)
    return records


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _cold_records(root: Path) -> tuple[PluginRecord, ...]:
    """Share a first read across workers, without locking around trusted imports."""
    name = str(root)
    ident = threading.get_ident()
    future: Future[tuple[PluginRecord, ...]] = Future()
    with _cold_lock:
        loaded = _BUILTIN_LOADED
        if loaded is not None and loaded[0][0] == name:
            return loaded[1]
        reentrant = _reading.get() or any(owner == ident for owner, _ in _cold_loads.values())
        _, pending = _cold_loads.setdefault(name, (ident, future))

    if pending is not future:
        # Trusted imports can re-enter directly or on a worker with copied context.
        # Don't wait for our own stack or publish its partial declarations.
        if reentrant:
            return _load_builtins(root)
        # A synchronous loop caller must not start waiting on a worker.
        return _read_cold(root) if _on_loop() else pending.result()

    try:
        records = _read_cold(root)
    except BaseException as exc:
        with _cold_lock:
            del _cold_loads[name]
        future.set_exception(exc)
        raise
    with _cold_lock:
        del _cold_loads[name]
    future.set_result(records)
    return records


def builtin_records() -> list[PluginRecord]:
    """Plugins that ship inside clio-agent itself (trusted like any pip package).

    Loading hashes and parses every built-in file; every catalog read (each MCP
    listing, agent resolution and doctor pass) needs them. They are loaded again
    only when the tree's file metadata (:func:`source_stamp`) moves. Once loaded, a
    due check (every :data:`_BUILTIN_RECHECK_S`) runs on one background thread and
    readers keep the loaded records meanwhile, so no request pays for the tree walk.
    """

    root = BUILTIN_ROOT
    loaded = _BUILTIN_LOADED
    if loaded is not None and loaded[0][0] == str(root):
        if time.monotonic() - _builtin_checked_at >= _BUILTIN_RECHECK_S and (
            _builtin_recheck.acquire(blocking=False)
        ):
            _builtin_rechecker().submit(_recheck_builtins, root)
        return list(loaded[1])
    if not root.is_dir():
        return []
    return list(_cold_records(root))
