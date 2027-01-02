"""A file of the person's that CLIO cannot read is kept beside the one that takes its place.

The stores that are one file on disk start empty when theirs cannot be read, and the next save
would write over it. :func:`keep_aside` renames it first, to ``<name>.unreadable-<time><suffix>``,
and says so once: in the log, and in the ``unreadable_files`` row of ``GET /v1/health``.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from clio_agent.runtime.status import IntegrationState, IntegrationStatus

logger = logging.getLogger(__name__)

FILE_KEPT_ASIDE = "unreadable_file_kept_aside"
_lock = threading.Lock()
#: Where each file kept aside since this process started is, by the file it was.
_kept: dict[str, str] = {}


class FileNotOpened(OSError):
    """A file of the person's is there and cannot be opened. What is in it may be right, so it
    stays, and nothing is written over it."""

    code = "file_not_opened"


def read_object(path: Path) -> dict[str, Any] | None:
    """The JSON object in ``path``; ``None`` when it was not one, and is kept aside now.

    Raises:
        FileNotOpened: It could not be opened, after a few tries.
    """

    for wait in (0.1, 0.3, None):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except OSError as exc:
            if wait is None:
                raise FileNotOpened(
                    f"{path} cannot be opened ({exc}). Let CLIO read it, then start CLIO again"
                ) from exc
            time.sleep(wait)  # another program, such as an antivirus, may hold it
            continue
        except ValueError as exc:
            keep_aside(path, str(exc))
            return None
        break
    if isinstance(data, dict):
        return data
    keep_aside(path, f"it holds a {type(data).__name__}, not an object")
    return None


def keep_aside(path: Path, why: str) -> Path:
    """Rename ``path``, which could not be read because of ``why``, and say where it is.

    Raises:
        OSError: It could not be renamed. Nothing may be written over it.
    """

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    kept = path.with_name(f"{path.stem}.unreadable-{stamp}{path.suffix}")
    path.rename(kept)
    with _lock:
        _kept[str(path)] = str(kept)
    logger.error(
        "file not read reason=%s path=%s kept=%s: %s; CLIO starts without it",
        *(FILE_KEPT_ASIDE, path, kept, why),
    )
    return kept


def health_rows() -> list[IntegrationStatus]:
    """The row that names the files kept aside since this process started; none without one."""

    with _lock:
        kept = dict(_kept)
    if not kept:
        return []
    said = "; ".join(f"{path} is kept as {aside}" for path, aside in kept.items())
    return [
        IntegrationStatus(
            name="unreadable_files",
            state=IntegrationState.DEGRADED,
            summary=f"CLIO could not read a file of yours and started without it: {said}",
            config_source=", ".join(kept),
            next_action="Correct the kept file and put it back under its name with CLIO stopped, "
            "or delete it.",
            details={"reason": FILE_KEPT_ASIDE, "files": kept, "kept": ", ".join(kept.values())},
        )
    ]


__all__ = ["FILE_KEPT_ASIDE", "FileNotOpened", "health_rows", "keep_aside", "read_object"]
