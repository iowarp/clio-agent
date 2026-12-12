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
