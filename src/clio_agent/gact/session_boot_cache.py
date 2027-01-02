"""Read-through boot cache for session metadata before clio-core attaches.

During warm startup ``clio-core`` takes several seconds to attach. Without a
local read cache every ``GET /v1/sessions`` returns 503 until ``bind()`` finishes.
This module persists a compact JSON mirror of the last bound session index and
bodies so warm launches serve read-only session listings immediately (200 OK).

``clio-core`` remains the single source of truth for all writes: mutations still
require ``bind()`` and mark this mirror stale after landing. The mirror holds every
session, so it is not written for each change: :class:`BootCacheWriter` writes it a
moment later, once for all the changes made meanwhile, and releasing clio-core at a
stop writes what is left. After a crash the list shown before ``bind()`` can miss the
last moments; ``bind()`` replaces it with clio-core's own.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.session_index_columns import RecordColumns

logger = logging.getLogger(__name__)

BOOT_CACHE_FILENAME = "sessions_boot_cache.json"
_CACHE_VERSION = 1
#: How long a change waits for others before the mirror is written again, in seconds.
REFRESH_SECONDS = 2.0
#: A large mirror waits this many times what its last write took, so writing it stays a
#: small share of the server's time however many sessions there are.
REFRESH_PACE = 20.0
_COLUMN_FIELDS = tuple(f.name for f in dataclasses.fields(RecordColumns))


def is_fresh_home(cache_path: Path) -> bool:
    """Return True when the CLIO home has no persisted sessions or ARC/CTE store yet.

    A freshly created home cannot contain any sessions, so ``GET /v1/sessions``
    can answer ``200 OK`` with an empty list before ``clio-core`` finishes binding
    instead of returning ``503``. An existing home that predates the boot cache
    still has either ``sessions.json`` or a non-empty ARC/CTE data directory and
    continues waiting for ``bind()`` so it never flashes a false empty list.
    """
    if cache_path.exists():
        return False
    if cache_path.with_name("sessions.json").exists():
        return False
    from clio_agent import paths  # noqa: PLC0415

    arc_dir = paths.arc_data_dir()
    if arc_dir.exists():
        try:
            if any(arc_dir.iterdir()):
                return False
        except OSError:
            return False
    cte_dir = paths.user_data_dir() / "cte"
    if cte_dir.exists():
        try:
            if any(cte_dir.iterdir()):
                return False
        except OSError:
            return False
    return True


def load_boot_cache(path: Path) -> tuple[list[RecordColumns], dict[str, str]] | None:
    """Load cached session columns and bodies from ``path``, or ``None`` if absent/invalid."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != _CACHE_VERSION:
        return None
    rows_raw = raw.get("rows")
    bodies_raw = raw.get("bodies")
    if not isinstance(rows_raw, list) or not isinstance(bodies_raw, dict):
        return None
    rows: list[RecordColumns] = []
    for item in rows_raw:
        if not isinstance(item, dict):
            continue
        try:
            kwargs = {k: item[k] for k in _COLUMN_FIELDS if k in item}
            rows.append(RecordColumns(**kwargs))
        except (TypeError, ValueError):
            return None
    bodies = {str(k): str(v) for k, v in bodies_raw.items() if isinstance(v, str)}
    return rows, bodies


def save_boot_cache(
    path: Path,
    columns: Iterable[RecordColumns],
    bodies: Mapping[str, str],
) -> None:
    """Atomically persist session columns and bodies to ``path``."""
    payload: dict[str, Any] = {
        "version": _CACHE_VERSION,
        "rows": [{name: getattr(row, name) for name in _COLUMN_FIELDS} for row in columns],
        "bodies": dict(bodies),
    }
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        logger.debug("session boot cache write skipped path=%s error=%r", path, exc)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


class BootCacheWriter:
    """Writes the mirror behind the changes: :meth:`mark` is cheap, :meth:`flush` is now.

    Args:
        path: Where the mirror is.
        snapshot: The rows and bodies to write, read when a write starts.
    """

    def __init__(
        self, path: Path, snapshot: Callable[[], tuple[list[RecordColumns], dict[str, str]]]
    ) -> None:
        self._path, self._snapshot = path, snapshot
        self._lock = threading.Lock()
        self._writing = threading.Lock()
        self._stale = False
        self._running = False
        self._last_write_s = 0.0

    def mark(self) -> None:
        """A session changed: the mirror is written again shortly."""
        with self._lock:
            self._stale = True
            if self._running:
                return
            self._running = True
        threading.Thread(target=self._run, name="clio-session-boot-cache", daemon=True).start()

    def flush(self) -> None:
        """Write the mirror now if a change is not in it yet."""
        with self._writing:  # a later caller writes what an earlier write missed
            with self._lock:
                if not self._stale:
                    return
                self._stale = False
            started = time.monotonic()
            save_boot_cache(self._path, *self._snapshot())
            self._last_write_s = time.monotonic() - started

    def _run(self) -> None:
        while True:
            time.sleep(max(REFRESH_SECONDS, REFRESH_PACE * self._last_write_s))
            self.flush()
            with self._lock:
                if not self._stale:
                    self._running = False
                    return
