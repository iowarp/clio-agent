"""Which access entries CLIO made on Windows outside its own folders, for the uninstallers.

A program in a container, or under the sandbox's accounts, reads a folder because its access list
names the program's capability or account. CLIO's own folders go with CLIO. A person's stay, so
each entry on one is written down here, in the receipt of the sandbox's setup, with what has to
be taken off it. ``install/uninstall.ps1`` and CLIO Desktop's uninstaller read it and need
nothing of CLIO's to run: ``icacls <path> /remove:g <trustee>`` (with ``/T`` where files below
have entries of their own), and ``/inheritance:e`` for a
folder that CLIO had stop taking entries from the one around it.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Where the receipt keeps them.
KEY = "entries"
_LOCK = threading.Lock()
_KEPT: set[tuple[str, tuple[str, ...], bool, bool]] = set()


def receipt_path() -> Path:
    """The receipt of the sandbox's setup, in CLIO's settings."""
    from clio_agent import paths  # noqa: PLC0415 - import cycle

    return paths.user_config_dir() / "sandbox" / "codex-windows-provisioned.json"


def receipt() -> dict[str, Any]:
    """What the receipt says; empty where there is none that can be read."""
    try:
        found = json.loads(receipt_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.info("codex windows marker unreadable reason=codex_marker_unreadable error=%r", exc)
        return {}
    return found if isinstance(found, dict) else {}


def write_receipt(said: dict[str, Any]) -> Path:
    """Write what setup found, and keep what was written down here before."""
    from clio_agent.runtime import windows_container_findings as findings  # noqa: PLC0415 - cycle

    with _LOCK:
        before = receipt()
        kept = {KEY: before.get(KEY) or [], findings.KEY: before.get(findings.KEY) or {}}
        return _write({**said, **kept})


def put(part: str, name: str, row: dict[str, Any] | None) -> None:
    """Write ``row`` under ``name`` in the receipt's ``part``; ``None`` takes it away.

    Raises:
        OSError: The receipt could not be written.
    """
    with _LOCK:
        said = receipt()
        rows = {key: value for key, value in (said.get(part) or {}).items() if key != name}
        _write({**said, part: rows if row is None else {**rows, name: row}})


def _write(said: dict[str, Any]) -> Path:
    from clio_agent.platform_paths import atomic_write_text  # noqa: PLC0415

    path = receipt_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(said, indent=2))
    return path


def keep(
    path: Path, trustees: Sequence[str] = (), *, shielded: bool = False, below: bool = False
) -> None:
    """Write down that ``path``'s list names ``trustees``, or takes none from above any more.

    With ``below`` files in the folder name them in lists of their own."""
    from clio_agent.runtime.protected_folders import in_clio_folder  # noqa: PLC0415 - cycle

    known = (str(path), tuple(trustees), shielded, below)
    if known in _KEPT or in_clio_folder(path):
        return
    row = {"path": str(path), "trustees": list(trustees), "shielded": shielded, "below": below}
    with _LOCK:
        said = receipt()
        entries = said.get(KEY) or []
        if row not in entries:
            try:
                _write({**said, KEY: [*entries, row]})
            except OSError as exc:
                logger.warning("sandbox entry not recorded path=%s error=%s", path, exc)
                return
        _KEPT.add(known)


__all__ = ["KEY", "keep", "put", "receipt", "receipt_path", "write_receipt"]
