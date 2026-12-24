"""The downloads this server started in the background, ended when it stops.

A fresh home's server fetches Office, the document tools and Chromium in processes of their
own (:mod:`clio_agent.runtime.managed_packages_bg`, :mod:`clio_agent.gact.browser.install`).
Left alone they went on for minutes after the server had stopped, writing its home. An
interrupted preparation reads as such (``package_preparation.current``), and the next start
begins it again. A worker the installer started is the installer's, and is left alone.
"""

from __future__ import annotations

import logging
import subprocess
import threading
from typing import Any

logger = logging.getLogger(__name__)

#: Typed reason a download was ended, or not started: the server is stopping.
REASON_SERVER_STOPPING = "server_stopping"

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


def start(command: list[str], **options: Any) -> subprocess.Popen[Any]:
    """Start ``command`` as a download of this server; ``options`` are ``Popen``'s.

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
    return process


def allow() -> None:
    """A server is starting in this process: downloads may start (again)."""

    global _stopping  # noqa: PLW0603
    with _LOCK:
        _stopping = False
        _STOP_EVENT.clear()


def end_all() -> int:
    """End every download still running, with what it started, and refuse new ones.

    Returns:
        How many were ended.
    """

    global _stopping  # noqa: PLW0603
    from clio_agent.runtime.document_stack.process import kill_tree  # noqa: PLC0415

    with _LOCK:
        _stopping = True
        _STOP_EVENT.set()
        running = [process for process in _OWN if process.poll() is None]
        _OWN.clear()
    for process in running:
        logger.info(
            "background download ended pid=%d reason=%s; the next start begins it again",
            process.pid,
            REASON_SERVER_STOPPING,
        )
        kill_tree(process)
    return len(running)


__all__ = ["REASON_SERVER_STOPPING", "allow", "end_all", "is_stopping", "start", "wait_stopping"]
