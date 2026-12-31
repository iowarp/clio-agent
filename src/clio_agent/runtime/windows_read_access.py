"""What Windows' sandbox accounts are given to read, where the fence closes a folder around it.

Without MXC, Codex runs a child under accounts of its own, and what that child reads follows
from the access lists of the files. A folder that is closed to the child carries a deny which
everything inside inherits. What stays readable inside it (a plugin's own files and packages, a
skill's script, a file the person allowed) therefore needs an entry of its own on it, which
Windows reads before an inherited one. Codex makes such entries for what a child writes; for
what it only reads, CLIO makes them here, before the child starts.

The same entry opens what was made in a private temporary folder and moved into place: on
Windows Python makes that folder for its owner alone, and what is moved out of it keeps that.

A part of CLIO that tools run from keeps its entry. A path the person was asked about, such as
CLIO's settings, has it only while a child that may read it runs. All children use the same
accounts, so an entry made for one of them is there for the others that run at that time. A
stored sign-in is for one child alone, so it is not opened here, and the spawn says so.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_agent.runtime.fleet_runtime_paths import CODEX_SANDBOX_USERS, FleetGrant
from clio_agent.runtime.read_rules import FenceReadSpec

logger = logging.getLogger(__name__)

#: A child may read these paths by its rules and Windows will not let it: a spawn records them.
REASON_READ_NOT_OPENED = "read_not_opened"

#: Runs one ``icacls`` command: its exit code and what it printed.
Run = Callable[[list[str]], tuple[int, str]]

_LOCK = threading.RLock()
#: The paths found or made open for good, as the folder or file each was then.
_KEPT: dict[Path, tuple[int, int]] = {}
#: The paths open only while children run, and how many of those there are.
_HELD: dict[Path, int] = {}


def paths_to_open(
    reads: FenceReadSpec, write_roots: Sequence[Path] | Sequence[str]
) -> tuple[Path, ...]:
    """The paths a child reads, and may not write, inside a folder that is closed to it."""

    def nearest(path: Path, covers: Sequence[Path]) -> int:
        return max((len(c.parts) for c in covers if path.is_relative_to(c)), default=0)

    writes = [Path(root).resolve() for root in write_roots]
    return tuple(
        path
        for path in dict.fromkeys(Path(root).resolve() for root in reads.reopened)
        if (closed := nearest(path, reads.denied)) and nearest(path, writes) < closed
    )


class OpenedReads:
    """What was opened for one child, until it ends."""

    def __init__(self, held: Sequence[Path], failed: Sequence[Path], run: Run) -> None:
        self._held, self._run = list(held), run
        #: The paths that could not be opened.
        self.failed = tuple(str(path) for path in failed)

    def release(self) -> None:
        """Close again what no other running child reads (idempotent)."""

        with _LOCK:
            held, self._held = self._held, []
            for path in held:
                _HELD[path] = _HELD.get(path, 1) - 1
                if _HELD[path] <= 0:
                    del _HELD[path]
                    _close(path, self._run)


def open_for_child(
    reads: FenceReadSpec,
    write_roots: Sequence[Path] | Sequence[str],
    *,
    run: Run | None = None,
) -> OpenedReads:
    """Let the sandbox accounts read :func:`paths_to_open`; call it before the child starts."""

    from clio_agent.runtime.protected_folders import is_clio_private  # noqa: PLC0415
    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

    execute = run or _run_icacls
    held: list[Path] = []
    failed: list[Path] = []
    with _LOCK:
        for path in paths_to_open(reads, write_roots):
            try:
                stat = path.stat()
            except OSError:
                continue  # it is gone; there is nothing to read
            identity = (stat.st_dev, stat.st_ino)
            private = is_clio_private(path)
            if any(path.is_relative_to(folder) for folder in reads.handed):
                logger.warning(
                    "sandbox read not opened reason=%s path=%s: a stored sign-in, and other "
                    "sandboxed programs would read it too",
                    REASON_READ_NOT_OPENED,
                    path,
                )
                failed.append(path)
                continue
            if _KEPT.get(path) == identity and not private:
                continue
            if not (_is_open(path, execute) or _open(path, run)):
                failed.append(path)
            elif private:
                _HELD[path] = _HELD.get(path, 0) + 1
                held.append(path)
            else:
                _KEPT[path] = identity
    return OpenedReads(held, failed, execute)


def _is_open(path: Path, run: Run) -> bool:
    """Whether ``path`` has an entry of its own for each account, not one it inherits."""

    code, listed = run(["icacls", str(path)])
    inherit = r"\(OI\)\(CI\)" if path.is_dir() else ""
    return code == 0 and all(
        re.search(rf"\\{re.escape(user)}:{inherit}\(RX\)", listed, re.IGNORECASE)
        for user in CODEX_SANDBOX_USERS
    )


def _open(path: Path, run: Run | None) -> bool:
    from clio_agent.runtime.sandbox_cli import grant_fleet_runtime_access  # noqa: PLC0415

    grant = FleetGrant(
        label="read_access",
        path=str(path),
        users=CODEX_SANDBOX_USERS,
        inherit=path.is_dir(),
        exists=True,
    )
    made = grant_fleet_runtime_access(
        runner=run, plan=[grant], platform="win32", combine_users=True
    )
    opened = bool(made) and all(row["status"] == "granted" for row in made)
    if not opened:
        logger.warning("sandbox read not opened reason=%s path=%s", REASON_READ_NOT_OPENED, path)
    return opened


def _close(path: Path, run: Run) -> None:
    if not path.exists():
        return
    code, said = run(["icacls", str(path), "/remove:g", *CODEX_SANDBOX_USERS, "/Q"])
    if code != 0:
        logger.warning(
            "sandbox read not closed reason=read_not_closed path=%s: %s", path, said.strip()[:200]
        )


@atexit.register
def _close_all() -> None:
    """Close what children that outlive this process still held."""

    with _LOCK:
        left = list(_HELD)
        _HELD.clear()
        if not left:
            return
        from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

        for path in left:
            _close(path, _run_icacls)


def used_by(details: Mapping[str, Any]) -> bool:
    """Whether a fence with these ``details`` runs its children under the sandbox accounts."""

    codex = details.get("codex")
    return (
        os.name == "nt"
        and isinstance(codex, dict)
        and str(codex.get("implementation") or "") == "elevated"
    )


__all__ = [
    "REASON_READ_NOT_OPENED",
    "OpenedReads",
    "open_for_child",
    "paths_to_open",
    "used_by",
]
