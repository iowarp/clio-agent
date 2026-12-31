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
accounts, so an entry made for one of them is there for the others that run at that time. That
is so for a stored sign-in handed to one child too: the agent's commands can read it as long as
that child holds it. The spawn records :data:`REASON_READ_SHARED`, and the sandbox's status row
says it on every computer with such accounts.

An entry is made once for a folder while the server runs. Windows carries it to what is in the
folder and to what is made there later, so nothing in a folder that is open is opened again. Each
spawn records what this took (``reads_opened_ms`` and ``reads_opened``).
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_agent.runtime.acl_parallel import FALLBACK_ERRORS, allows_read_execute
from clio_agent.runtime.fleet_runtime_paths import CODEX_SANDBOX_USERS, FleetGrant
from clio_agent.runtime.read_rules import FenceReadSpec, secret_roots

logger = logging.getLogger(__name__)

#: A child may read these paths by its rules and Windows will not let it: a spawn records them.
REASON_READ_NOT_OPENED = "read_not_opened"
#: A stored sign-in was given to one child, and the agent's commands can read it as well.
REASON_READ_SHARED = "sign_in_readable_by_commands"
#: What the sandbox's status row says of that.
SHARED_NOTE = (
    "On this computer a sign-in file CLIO gives to a plugin's server can be read by the agent's "
    "commands too: Windows runs them all under the same accounts."
)

#: Runs one ``icacls`` command: its exit code and what it printed.
Run = Callable[[list[str]], tuple[int, str]]

_LOCK = threading.RLock()
#: The paths found or made open for good, as the folder or file each was then.
_KEPT: dict[Path, tuple[int, int]] = {}
#: The paths that could not be opened, so that not every spawn tries again.
_REFUSED: dict[Path, tuple[int, int]] = {}
#: The paths open only while children run, and how many of those there are.
_HELD: dict[Path, int] = {}
#: Those of them that were handed to a child. Each file in one is closed to all but CLIO's own
#: user by itself (:func:`.clear_secrets.private_file`), so each is opened by itself too.
_HANDED: set[Path] = set()


def paths_to_open(
    reads: FenceReadSpec,
    write_roots: Sequence[Path] | Sequence[str],
    runs_from: Sequence[Path] = (),
) -> tuple[Path, ...]:
    """The paths a child reads, and may not write, inside a folder that is closed to it.

    ``runs_from`` are the folders its program is in, a plugin's own for its server.
    """

    def nearest(path: Path, covers: Sequence[Path]) -> int:
        return max((len(c.parts) for c in covers if path.is_relative_to(c)), default=0)

    writes = [Path(root).resolve() for root in write_roots]
    listed = [part for root in reads.reopened for part in _parts(Path(root).resolve(), reads)]
    return tuple(
        path
        for path in dict.fromkeys((*listed, *(folder.resolve() for folder in runs_from)))
        if (closed := nearest(path, reads.denied)) and nearest(path, writes) < closed
    )


def _parts(path: Path, reads: FenceReadSpec) -> list[Path]:
    """``path``, or the folders in it when it is one that CLIO closes whole to a plugin.

    A plugin's worker is denied the plugin store itself. That deny is on the folder, beside an
    entry made there for ordinary commands, and wins over it for as long as it stays. The
    entries inside are nearer to the files.
    """

    from clio_agent.runtime.clear_secrets import program_folders  # noqa: PLC0415
    from clio_agent.runtime.protected_folders import clio_folders  # noqa: PLC0415

    if path not in clio_folders() or path in reads.denied:
        return [path]
    shut = {*reads.denied, *(folder.resolve() for folder in program_folders())}
    try:
        return [entry for entry in path.iterdir() if entry.is_dir() and entry not in shut]
    except OSError:
        return [path]


class OpenedReads:
    """What was opened for one child, until it ends."""

    def __init__(
        self,
        held: Sequence[Path],
        failed: Sequence[Path],
        shared: Sequence[Path],
        run: Run,
        *,
        entries: int = 0,
        ms: float = 0.0,
    ) -> None:
        self._held, self._run = list(held), run
        #: How many entries were made for this child, and the milliseconds spent on its reads.
        self.entries, self.ms = entries, round(ms, 1)
        #: The stored sign-ins this child was given, which the agent's commands can read too.
        self.shared = tuple(str(path) for path in shared)
        #: The paths that could not be opened.
        self.failed = tuple(str(path) for path in failed)

    def release(self) -> None:
        """Close again what no other running child reads (idempotent)."""

        started = time.perf_counter()
        with _LOCK:
            held, self._held = self._held, []
            if not held:
                return
            for path in held:
                _HELD[path] = _HELD.get(path, 1) - 1
                if _HELD[path] <= 0:
                    del _HELD[path]
                    _close(path, self._run)
        _tell("closed", 0, started)


def open_for_child(
    reads: FenceReadSpec,
    write_roots: Sequence[Path] | Sequence[str],
    *,
    runs_from: Sequence[Path] = (),
    run: Run | None = None,
) -> OpenedReads:
    """Let the sandbox accounts read :func:`paths_to_open`; call it before the child starts."""

    from clio_agent.runtime.protected_folders import is_clio_private  # noqa: PLC0415
    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

    started, entries = time.perf_counter(), 0
    execute = run or _run_icacls
    held: list[Path] = []
    failed: list[Path] = []
    shared: list[Path] = []
    with _LOCK:
        for path in paths_to_open(reads, write_roots, runs_from):
            try:
                stat = path.stat()
            except OSError:
                continue  # it is gone; there is nothing to read
            identity = (stat.st_dev, stat.st_ino)
            handed = any(path.is_relative_to(folder) for folder in reads.handed)
            private = handed or is_clio_private(path)
            if _KEPT.get(path) == identity and not private:
                continue
            if _REFUSED.get(path) == identity:
                failed.append(path)
                continue
            if not private and _open_from_above(path, reads):
                _KEPT[path] = identity
                continue
            if not _is_open(path, execute):
                entries += 1
                if not _open(path, run):
                    _REFUSED[path] = identity
                    failed.append(path)
                    continue
            if handed:
                if path not in _HELD:
                    _HANDED.add(path)
                    files = _files(path)
                    entries += len(files)
                    failed += [file for file in files if not _open(file, run)]
                if any(path.is_relative_to(secret) for secret in secret_roots()):
                    shared.append(path)
            if private:
                _HELD[path] = _HELD.get(path, 0) + 1
                held.append(path)
            else:
                _KEPT[path] = identity
    for path in shared:
        logger.warning("sandbox read shared reason=%s path=%s", REASON_READ_SHARED, path)
    ms = _tell("opened", entries, started)
    return OpenedReads(held, failed, shared, execute, entries=entries, ms=ms)


def _tell(what: str, entries: int, started: float) -> float:
    """Log what one child's reads took, for whoever reads the log for time; the milliseconds."""

    ms = (time.perf_counter() - started) * 1000
    logger.info("sandbox reads %s entries=%d ms=%.1f", what, entries, ms)
    return ms


def _open_from_above(path: Path, reads: FenceReadSpec) -> bool:
    """Whether ``path`` has the entry of a folder around it that was opened for good.

    Not where a folder in between is closed, nor where ``path`` was moved in from elsewhere and
    kept the access list it had there.
    """

    above = [
        folder
        for folder in _KEPT
        if folder != path
        and path.is_relative_to(folder)
        and not any(
            shut.is_relative_to(folder) and path.is_relative_to(shut) for shut in reads.denied
        )
    ]
    if not above or os.name != "nt":
        return False
    try:
        return allows_read_execute(str(path), CODEX_SANDBOX_USERS, own=False)
    except FALLBACK_ERRORS:
        return False


def _files(folder: Path) -> list[Path]:
    return [path for path in folder.rglob("*") if path.is_file()]


def restored(path: Path, *, run: Run | None = None) -> None:
    """Open ``path`` again after CLIO made it its own user's alone, if a running child reads it.

    CLIO renews a sign-in by writing a new file, which starts with no entry but its user's.
    """

    with _LOCK:
        if any(path == held or path.is_relative_to(held) for held in _HELD):
            _open(path, run)


def open_new_store(store: Path) -> None:
    """Open the folders of a plugin store that has nothing in it yet.

    What is written there later inherits the entry, which costs nothing. On a full store the
    first command pays for it: Windows writes the entry on each file.
    """

    from clio_agent.runtime.sandbox_cli import _run_icacls  # noqa: PLC0415 - import cycle

    started, entries = time.perf_counter(), 0
    for folder in (store / "snapshots", store / "sources"):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            stat, empty = folder.stat(), next(folder.iterdir(), None) is None
        except OSError as exc:
            logger.warning("plugin store not opened path=%s error=%s", folder, exc)
            continue
        if not empty:
            continue
        with _LOCK:
            entries += 1
            if _is_open(folder, _run_icacls) or _open(folder, None):
                _KEPT[folder.resolve()] = (stat.st_dev, stat.st_ino)
    _tell("opened", entries, started)


def _is_open(path: Path, run: Run) -> bool:
    """Whether ``path`` has an entry of its own for each account, not one it inherits."""

    if os.name == "nt":
        try:
            return allows_read_execute(str(path), CODEX_SANDBOX_USERS, own=True)
        except FALLBACK_ERRORS as exc:
            logger.info("access list not read path=%s, using icacls: %s", path, exc)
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
    inside = _files(path) if path in _HANDED else []
    _HANDED.discard(path)
    for shut in (path, *inside):
        if not shut.exists():
            continue
        code, said = run(["icacls", str(shut), "/remove:g", *CODEX_SANDBOX_USERS, "/Q"])
        if code != 0:
            logger.warning(
                "sandbox read not closed reason=read_not_closed path=%s: %s",
                shut,
                said.strip()[:200],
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
    "REASON_READ_SHARED",
    "SHARED_NOTE",
    "OpenedReads",
    "open_for_child",
    "open_new_store",
    "paths_to_open",
    "restored",
    "used_by",
]
