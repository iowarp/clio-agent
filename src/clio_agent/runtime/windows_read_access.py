"""What Windows' sandbox accounts are given to read, where the fence closes a folder around it.

Without MXC, Codex runs a child under accounts of its own, and what that child reads follows
from the access lists of the files. A folder that is closed to the child carries a deny which
everything inside inherits. What stays readable inside it (a plugin's own files and packages, a
skill's script, a file the person allowed) therefore needs an entry of its own on it, which
Windows reads before an inherited one. Codex makes such entries for what a child writes; for
what it only reads, CLIO makes them here, before the child starts.

A deny made for one child is there for the others as well, and stays. So no child is denied what
another one needs (:func:`same_for_all`): a plugin's worker, closed off from CLIO's caches, kept
every tool server from starting out of them.

A program also looks at each folder on the way to a file. Windows tells it nothing of one that is
closed inside a closed one, and Git, uv or Node then stop. The folders on the way to what a child
reads or writes are therefore open to be listed, and nothing in them is (:func:`_on_the_way`).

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
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from clio_agent.runtime import windows_entries
from clio_agent.runtime.acl_parallel import FALLBACK_ERRORS, allows_read_execute
from clio_agent.runtime.fleet_runtime_paths import CODEX_SANDBOX_USERS, FleetGrant
from clio_agent.runtime.read_rules import FenceReadSpec, secret_roots

logger = logging.getLogger(__name__)

#: A child may read these paths by its rules and Windows will not let it: a spawn records them.
REASON_READ_NOT_OPENED = "read_not_opened"
#: A stored sign-in was given to one child, and the agent's commands can read it as well.
REASON_READ_SHARED = "sign_in_readable_by_commands"
#: What the sandbox's status row says while that is so.
SHARED_NOTE = (
    "A sign-in file CLIO gave to a plugin's server can now be read by the agent's commands too: "
    "the server's program does not run in a container of its own, and Windows runs it under the "
    "same accounts as they."
)

#: Runs one ``icacls`` command: its exit code and what it printed.
Run = Callable[[list[str]], tuple[int, str]]

_LOCK = threading.RLock()
#: The paths found or made open for good, as the folder or file each was then.
_KEPT: dict[Path, tuple[int, int]] = {}
#: The folders that can be listed, on the way to a path.
_LISTED: dict[Path, tuple[int, int]] = {}
#: The paths that could not be opened, so that not every spawn tries again.
_REFUSED: dict[Path, tuple[int, int]] = {}
#: The paths open only while children run, and how many of those there are.
_HELD: dict[Path, int] = {}
#: Those of them that were handed to a child. Each file in one is closed to all but CLIO's own
#: user by itself (:func:`.clear_secrets.private_file`), so each is opened by itself too.
_HANDED: set[Path] = set()


def same_for_all(reads: FenceReadSpec) -> FenceReadSpec:
    """``reads`` without the folders that must stay readable to CLIO's other children.

    What is left closed is closed to every child: sign-ins, CLIO's settings and records, what
    plugins and services keep, and for a plugin's worker the person's keys. A worker can so read
    CLIO's caches and the code of other plugins, as a command can. The folder in which a plugin
    keeps a sign-in of its own is not denied either: its server would lose it.
    """

    from clio_agent.runtime.clear_secrets import plugin_data_root  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.protected_folders import clio_closed, clio_folders  # noqa: PLC0415

    closed = {folder.resolve() for folder in clio_closed()[0]}
    needed = {folder for folder in clio_folders() if folder not in closed}
    if (data := plugin_data_root().resolve()) in reads.denied:
        needed |= {path for path in reads.denied if data in path.parents}
    inside = [folder for folder in closed if folder.exists()]
    denied = [path for path in reads.denied if path not in needed]
    if len(denied) < len(reads.denied):  # a folder closed whole: close its private parts
        lost = [path for path in reads.denied if path in needed]
        denied += [p for p in inside if any(p.is_relative_to(path) for path in lost)]
    return replace(reads, denied=tuple(dict.fromkeys(denied)))


def paths_to_open(
    reads: FenceReadSpec,
    write_roots: Sequence[Path] | Sequence[str],
    runs_from: Sequence[Path] = (),
) -> tuple[Path, ...]:
    """The paths a child reads inside a folder that is closed to it.

    Those it writes are among them: Codex lets it write there and leaves the reads closed, so a
    program could make a file in its own folder and not open it again.

    ``runs_from`` are the folders its program is in, a plugin's own for its server. They are
    opened wherever they are: one that was moved into place may still be its owner's alone.
    """

    def nearest(path: Path, covers: Sequence[Path]) -> int:
        return max((len(c.parts) for c in covers if path.is_relative_to(c)), default=0)

    writes = [Path(root).resolve() for root in write_roots]
    own = [folder.resolve() for folder in runs_from]
    listed = [part for root in reads.reopened for part in _parts(Path(root).resolve(), reads)]
    return tuple(
        path
        for path in dict.fromkeys((*listed, *own, *writes))
        if (path in own and path not in writes)
        or (path in writes and nearest(path, reads.denied))
        or nearest(path, writes) < nearest(path, reads.denied)
    )


#: What children like the last ones are opened: they come many times with the same rules, and
#: working it out looks at a hundred paths.
_PLANS: dict[Hashable, tuple[tuple[Path, ...], list[Path]]] = {}


def _plan(
    reads: FenceReadSpec, write_roots: Sequence[Path] | Sequence[str], runs_from: Sequence[Path]
) -> tuple[tuple[Path, ...], list[Path]]:
    """:func:`paths_to_open` and :func:`_on_the_way`, kept while the folders have the same entries."""

    def changed(path: str) -> int:
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return 0

    marks = tuple(changed(path) for path in reads.reopened)
    key = (reads, tuple(map(str, write_roots)), tuple(runs_from), marks)
    if key not in _PLANS:
        if len(_PLANS) >= 64:
            _PLANS.clear()
        wanted = paths_to_open(reads, write_roots, runs_from)
        _PLANS[key] = (wanted, _on_the_way(reads, wanted, write_roots))
    return _PLANS[key]


def _on_the_way(
    reads: FenceReadSpec, paths: Sequence[Path], write_roots: Sequence[Path] | Sequence[str]
) -> list[Path]:
    """The folders inside a closed one that lead to ``paths`` and to what the child writes.

    Not those that are closed themselves (Windows answers for them from the folder they are in),
    and none that the person is asked about.
    """

    from clio_agent.runtime.protected_folders import is_clio_private  # noqa: PLC0415

    found: dict[Path, None] = {}
    for path in (*paths, *(Path(root).resolve() for root in write_roots)):
        for folder in reversed(path.parents):
            around = any(shut in folder.parents for shut in reads.denied)
            if around and folder not in reads.denied and not is_clio_private(folder):
                found[folder] = None
    return list(found)


def _parts(path: Path, reads: FenceReadSpec) -> list[Path]:
    """``path``, or the folders in it when it is one of CLIO's, such as the plugin store.

    An entry on the store would pass on to what plugins keep there, which is closed.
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
    from clio_agent.runtime.sign_ins import sign_in_at  # noqa: PLC0415

    started, entries = time.perf_counter(), 0
    writes = {Path(root).resolve() for root in write_roots}
    execute = run or _run_icacls
    held: list[Path] = []
    failed: list[Path] = []
    shared: list[Path] = []
    with _LOCK:
        wanted, way = _plan(reads, write_roots, runs_from)
        for folder in way:
            stat = folder.stat() if folder.is_dir() else None
            if stat is None or _LISTED.get(folder) == (stat.st_dev, stat.st_ino):
                continue
            if not _is_open(folder, execute, whole=False):
                entries += 1
                if not _open(folder, run, whole=False):
                    failed.append(folder)
            _LISTED[folder] = (stat.st_dev, stat.st_ino)
        for path in wanted:
            try:
                stat = path.stat()
            except OSError:
                continue  # it is gone; there is nothing to read
            identity = (stat.st_dev, stat.st_ino)
            handed = any(path.is_relative_to(folder) for folder in reads.handed)
            written = path in writes
            # A sign-in the person allowed is open only while a child that may read it runs.
            private = handed or written or is_clio_private(path) or sign_in_at(path) is not None
            if _KEPT.get(path) == identity and not private:
                continue
            if _REFUSED.get(path) == identity:
                failed.append(path)
                continue
            if (written or not private) and _open_from_above(path, reads):
                if not private:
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


def _is_open(path: Path, run: Run, *, whole: bool = True) -> bool:
    """Whether ``path`` has an entry of its own for each account, not one it inherits.

    ``whole`` asks that a folder's entry passes on to what is in it.
    """

    if os.name == "nt":
        try:
            return allows_read_execute(str(path), CODEX_SANDBOX_USERS, own=True, whole=whole)
        except FALLBACK_ERRORS as exc:
            logger.info("access list not read path=%s, using icacls: %s", path, exc)
    code, listed = run(["icacls", str(path)])
    inherit = r"\(OI\)\(CI\)" if path.is_dir() else ""
    if not whole:
        inherit = rf"(?:{inherit})?"
    return code == 0 and all(
        re.search(rf"\\{re.escape(user)}:{inherit}\(RX\)", listed, re.IGNORECASE)
        for user in CODEX_SANDBOX_USERS
    )


def _open(path: Path, run: Run | None, *, whole: bool = True) -> bool:
    from clio_agent.runtime.sandbox_cli import grant_fleet_runtime_access  # noqa: PLC0415

    grant = FleetGrant(
        label="read_access",
        path=str(path),
        users=CODEX_SANDBOX_USERS,
        inherit=whole and path.is_dir(),
        exists=True,
    )
    made = grant_fleet_runtime_access(
        runner=run, plan=[grant], platform="win32", combine_users=True
    )
    opened = bool(made) and all(row["status"] == "granted" for row in made)
    if opened:
        windows_entries.keep(path, CODEX_SANDBOX_USERS)
    else:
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


def shared_now() -> bool:
    """Whether a program under the sandbox's accounts holds a stored sign-in."""

    with _LOCK:
        secrets = secret_roots()
        return any(held.is_relative_to(secret) for held in _HELD for secret in secrets)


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
    "same_for_all",
    "shared_now",
    "used_by",
]
