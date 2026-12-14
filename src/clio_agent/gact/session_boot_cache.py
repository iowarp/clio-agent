"""Read-through boot cache for session metadata before clio-core attaches.

During warm startup ``clio-core`` takes several seconds to attach. Without a
local read cache every ``GET /v1/sessions`` returns 503 until ``bind()`` finishes.
This module persists a compact JSON mirror of the last bound session index and
bodies so warm launches serve read-only session listings immediately (200 OK).

``clio-core`` remains the single source of truth for all writes: mutations still
require ``bind()`` and refresh this mirror after landing.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.session_index_columns import RecordColumns

logger = logging.getLogger(__name__)

BOOT_CACHE_FILENAME = "sessions_boot_cache.json"
_CACHE_VERSION = 1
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
        "rows": [dataclasses.asdict(row) for row in columns],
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
