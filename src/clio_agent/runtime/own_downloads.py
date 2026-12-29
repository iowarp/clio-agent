"""The downloads this server started in the background, ended when it stops.

A fresh home's server fetches Office, the document tools and Chromium in processes of their
own (:mod:`clio_agent.runtime.managed_packages_bg`, :mod:`clio_agent.gact.browser.install`).
Left alone they went on for minutes after the server had stopped, writing its home. An
interrupted preparation reads as such (``package_preparation.current``), and the next start
begins it again. A worker the installer started is the installer's, and is left alone.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

#: Typed reason a download was ended, or not started: the server is stopping.
REASON_SERVER_STOPPING = "server_stopping"
#: Bounded POSIX grace window so owned workers can run their termination cleanup handlers.
_GRACEFUL_SHUTDOWN_S = 5.0

_LOCK = threading.Lock()
_OWN: set[subprocess.Popen[Any]] = set()
_STOP_EVENT = threading.Event()
_stopping = False


def is_stopping() -> bool:
    """Whether this server has begun shutting down its background downloads."""

    return _STOP_EVENT.is_set()


def wait_stopping(timeout: float) -> bool:
    """Wait up to ``timeout`` seconds for shutdown; returns ``True`` when stopping."""

    return _STOP_EVENT.wait(timeout)


def _yield_to_chat(process: subprocess.Popen[Any]) -> None:
    """Lower the priority of a background preparation, so a reply being written goes first."""

    import psutil  # noqa: PLC0415

    try:
        lower = getattr(psutil, "BELOW_NORMAL_PRIORITY_CLASS", 10)  # Windows' class, else nice
        psutil.Process(process.pid).nice(lower)
    except (psutil.Error, OSError) as exc:
        logger.debug("reason=background_priority_unchanged pid=%d error=%s", process.pid, exc)


def start(
    command: list[str], *, low_priority: bool = False, **options: Any
) -> subprocess.Popen[Any]:
    """Start ``command`` as a download of this server; ``options`` are ``Popen``'s.

    ``low_priority`` lets the server's own work go first (what it starts inherits that).

    Raises:
        OSError: It could not be started, or the server is stopping.
    """

    with _LOCK:
        if _stopping:
            raise OSError(f"not started: CLIO is stopping reason={REASON_SERVER_STOPPING}")
        for finished in [process for process in _OWN if process.poll() is not None]:
            _OWN.discard(finished)
        process = subprocess.Popen(command, **options)  # noqa: S603 - the caller's fixed argv
        _OWN.add(process)
    if low_priority:
        _yield_to_chat(process)
    return process


def is_running(pid: int) -> bool:
    """Whether the download this server started as process ``pid`` still runs."""

    with _LOCK:
        return any(process.pid == pid and process.poll() is None for process in _OWN)


def allow() -> None:
    """A server is starting in this process: downloads may start (again)."""

    global _stopping  # noqa: PLW0603
    with _LOCK:
        _stopping = False
        _STOP_EVENT.clear()


def run(
    command: list[str],
    *,
    timeout: float | None = None,
    **options: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run ``command`` under this server's download ownership and return its output.

    Registers the child in ``_OWN`` so :func:`end_all` kills its tree on shutdown
    instead of leaving installer/updater subprocesses alive past Quit. Preserves
    ``subprocess.run(..., capture_output=True, check=False)`` semantics when the
    server is not stopping; raises ``OSError`` with :data:`REASON_SERVER_STOPPING`
    if refused or interrupted by shutdown.
    """

    from clio_agent.runtime.document_stack.process import kill_tree  # noqa: PLC0415

    process = start(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(process)
        raise
    except BaseException:
        if process.poll() is None:
            kill_tree(process)
        raise
    finally:
        with _LOCK:
            _OWN.discard(process)
    returncode = process.returncode if process.returncode is not None else 1
    if returncode != 0 and is_stopping():
        raise OSError(f"stopped: CLIO is stopping reason={REASON_SERVER_STOPPING}")
    return subprocess.CompletedProcess(command, returncode, stdout, stderr)


def _snapshot_children(pid: int) -> list[Any]:
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return []
    try:
        return psutil.Process(pid).children(recursive=True)
    except (psutil.Error, OSError):
        return []


def _kill_surviving_children(children: list[Any]) -> None:
    if not children:
        return
    try:
        import psutil  # noqa: PLC0415
    except ImportError:
        return
    for child in reversed(children):
        try:
            if child.is_running():
                child.kill()
        except (psutil.Error, OSError):
            pass


def end_all(*, grace_s: float = _GRACEFUL_SHUTDOWN_S) -> int:
    """End every download still running, with what it started, and refuse new ones.

    On POSIX, sends ``SIGTERM`` first and waits up to ``grace_s`` seconds across all
    owned processes so workers can run their registered termination/exit cleanup handlers
    before any survivor is force-killed with :func:`kill_tree`. On Windows (or when
    ``grace_s <= 0``), ends each process tree immediately.

    Returns:
        How many were ended.
    """

    global _stopping  # noqa: PLW0603
    from clio_agent.runtime.document_stack.process import (  # noqa: PLC0415
        _own_group,
        kill_tree,
    )

    with _LOCK:
        _stopping = True
        _STOP_EVENT.set()
        running = [process for process in _OWN if process.poll() is None]
        _OWN.clear()
    if not running:
        return 0
    if os.name == "nt" or grace_s <= 0:
        for process in running:
            logger.info(
                "background download ended pid=%d reason=%s; the next start begins it again",
                process.pid,
                REASON_SERVER_STOPPING,
            )
            kill_tree(process)
        return len(running)

    tracked: list[tuple[subprocess.Popen[Any], int | None, list[Any]]] = []
    for process in running:
        group = _own_group(process)
        children = [] if group is not None else _snapshot_children(process.pid)
        tracked.append((process, group, children))
        logger.info(
            "background download stopping pid=%d reason=%s grace_s=%.1f; "
            "the next start begins it again",
            process.pid,
            REASON_SERVER_STOPPING,
            grace_s,
        )
        try:
            process.terminate()
        except OSError:
            pass

    deadline = time.monotonic() + grace_s
    for process, _group, _children in tracked:
        if process.poll() is not None:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            pass

    for process, group, children in tracked:
        if process.poll() is None:
            logger.warning(
                "background download grace timeout pid=%d grace_s=%.1f "
                "reason=background_download_grace_timeout; escalating to kill_tree",
                process.pid,
                grace_s,
            )
            kill_tree(process)
        elif group is not None:
            # Ensure no escaped grandchild remains in the worker's own dedicated process group.
            try:
                os.killpg(group, signal.SIGKILL)
            except OSError:
                pass
        else:
            _kill_surviving_children(children)
    return len(running)


__all__ = [
    "REASON_SERVER_STOPPING",
    "allow",
    "end_all",
    "is_running",
    "is_stopping",
    "run",
    "start",
    "wait_stopping",
]
