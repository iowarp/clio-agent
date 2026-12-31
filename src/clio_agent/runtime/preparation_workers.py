"""The processes that download what an agent's plugins need, and what ties them to a server.

Such a download takes from seconds to minutes, and a script may be over in two. So it runs
in a process of its own that no server owns: a server that stops leaves it running, and the
next run finds what it fetched. It is started detached (its own session on Linux and macOS;
outside the server's Job Object on Windows), at a low priority, with its output in a log.

One runs per home and runtime. A server that needs a runtime somebody already prepares
follows that process through its record (:mod:`clio_agent.runtime.package_preparation`),
which names its process, so ``/v1/health``, ``doctor`` and another server all see it. When
the computer stops, or the process is killed, the record reads as interrupted, its file lock
is released by the system, and the next agent that needs the runtime prepares it again. A
worker whose home or bundled runtime is removed ends itself (:func:`end_with_home`).

Two servers do end the workers they started, without waiting for them: CLIO Desktop's, whose
quit must leave nothing running from the app's own files (an update or uninstall replaces
them), and that of a temporary home, which the script removes
(``client/connection.py::_end_processes_of``).
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from clio_agent import paths
from clio_agent.launch_settings import SERVER_OWN_ENV

logger = logging.getLogger(__name__)

__all__ = [
    "PREPARE_MODULE",
    "end_with_home",
    "is_worker",
    "run_module",
    "server_stopping",
    "start",
    "watched_exit",
    "without_workers",
]

PREPARE_MODULE = "clio_agent.runtime.prepare_worker"
_DOCUMENTS = ("clio_agent.runtime.document_install", "--background-worker")
_DESKTOP_MANAGED_ENV = "CLIO_DESKTOP_MANAGED"
_LOCK = threading.Lock()
#: The workers this server started.
_STARTED: list[subprocess.Popen[Any]] = []


def is_worker(cmdline: Iterable[str]) -> bool:
    """Whether a command line is that of a preparation worker."""

    line = " ".join(cmdline)
    return PREPARE_MODULE in line or all(part in line for part in _DOCUMENTS)


def _detached(*, breakaway: bool) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"start_new_session": True, "close_fds": True}
    flags = (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
    )
    if breakaway:
        flags |= getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    return {"creationflags": flags, "close_fds": True}


def _yield_to_chat(process: subprocess.Popen[Any]) -> None:
    """Lower the worker's priority, so a server starting and a reply being written go first."""

    if sys.platform == "win32":
        return  # its creation flags did
    import psutil  # noqa: PLC0415

    try:
        psutil.Process(process.pid).nice(10)
    except (psutil.Error, OSError) as exc:
        logger.debug("reason=background_priority_unchanged pid=%d error=%s", process.pid, exc)


def run_module(module: str, *arguments: str) -> list[str]:
    """The interpreter's arguments that run ``module``'s ``main`` with ``arguments``.

    ``-I`` ignores ``PYTHONPATH``, so the worker is told where this CLIO is imported from: it
    runs the server's own code.
    """

    root = str(Path(__file__).resolve().parents[2])
    bootstrap = f"import sys; sys.path.insert(0, {root!r}); from {module} import main; main()"
    return ["-c", bootstrap, *arguments]


def start(arguments: list[str], log_name: str, **env: str) -> subprocess.Popen[Any]:
    """Start a worker: this Python with ``arguments``, its output added to ``log_name``.

    It gets this server's environment without what whoever started the server told that one
    server about itself.

    Raises:
        OSError: It could not be started.
    """

    logs, cache = paths.user_state_dir(), paths.user_cache_dir()
    for folder in (logs, cache):
        folder.mkdir(parents=True, exist_ok=True)
    given = {name: value for name, value in os.environ.items() if name not in SERVER_OWN_ENV}

    def run(*, breakaway: bool) -> subprocess.Popen[Any]:
        with (logs / log_name).open("ab") as log:
            return subprocess.Popen(  # noqa: S603 - this interpreter and a clio_agent module
                [sys.executable, "-I", "-B", *arguments],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                env={**given, "PYTHONDONTWRITEBYTECODE": "1", **env},
                cwd=cache,
                **_detached(breakaway=breakaway),
            )

    try:
        process = run(breakaway=True)
    except PermissionError:
        if sys.platform != "win32":
            raise
        logger.warning(
            "the preparation ends with this server reason=job_breakaway_refused: the Windows "
            "job CLIO runs in lets no process leave it"
        )
        process = run(breakaway=False)
    _yield_to_chat(process)
    with _LOCK:
        _STARTED[:] = [known for known in _STARTED if known.poll() is None]
        _STARTED.append(process)
    logger.info("preparation started pid=%d log=%s", process.pid, logs / log_name)
    return process


def server_stopping() -> None:
    """The server is stopping: leave its workers running, or tell them to end; never wait."""

    with _LOCK:
        running = [process for process in _STARTED if process.poll() is None]
        _STARTED.clear()
    if os.environ.get(_DESKTOP_MANAGED_ENV, "").strip() != "1":
        for process in running:
            logger.info("preparation carries on without this server pid=%d", process.pid)
        return
    from clio_agent.runtime.document_stack.process import kill_tree  # noqa: PLC0415

    for process in running:
        logger.info("preparation ended pid=%d reason=desktop_quit", process.pid)
        if sys.platform == "win32":
            kill_tree(process)
        else:
            process.terminate()  # it ends what it started and removes its partial files


def watched_exit(code: int) -> None:
    """End this worker process and everything it started, now."""

    from clio_agent.runtime.document_install import (  # noqa: PLC0415
        _cleanup_and_exit_on_termination,
    )

    _cleanup_and_exit_on_termination(code)


def end_with_home(folder: Path, *, leave: Callable[[int], None] = watched_exit) -> None:
    """End this worker when ``folder`` of its home is removed, so it does not write it again.

    The same goes for the bundled runtime it runs from, where it unpacks what the bundle packs:
    CLIO was uninstalled or updated meanwhile. A folder made again under the same name is
    another one: this worker's is gone.
    """

    from clio_agent.runtime.execution_environment import bundled_root  # noqa: PLC0415

    runtime = bundled_root()
    # The runtime's manifest goes with it, before a removal of the many files beside it ends.
    watched = {folder: "home_removed"}
    if runtime is not None:
        watched[runtime / "runtime.json"] = "runtime_removed"
    if sys.platform != "win32":
        for path in watched:  # while it is open, no new one gets its number
            os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    mine = {path: path.stat() for path in watched}

    def is_there(path: Path) -> bool:
        try:
            return os.path.samestat(mine[path], path.stat())
        except (FileNotFoundError, NotADirectoryError):
            return False

    def watch() -> None:
        while (gone := next((path for path in watched if not is_there(path)), None)) is None:
            time.sleep(0.25)
        print(f"ended: {gone} was removed reason={watched[gone]}", file=sys.stderr, flush=True)
        leave(0)

    threading.Thread(target=watch, name="clio-home-watch", daemon=True).start()


def without_workers(processes: Iterable[Any]) -> list[Any]:
    """``processes`` (psutil's) without the workers among them and what those started."""

    import psutil  # noqa: PLC0415

    listed = list(processes)
    kept: set[int] = set()
    for process in listed:
        try:
            if is_worker(process.cmdline()):
                kept |= {process.pid, *(child.pid for child in process.children(recursive=True))}
        except (psutil.Error, OSError):  # gone, or another user's
            continue
    return [process for process in listed if process.pid not in kept]
