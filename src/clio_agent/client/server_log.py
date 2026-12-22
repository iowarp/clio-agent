"""The log of a server inside this process (:mod:`clio_agent.client.inprocess`).

A server in a process of its own has a log file, because everything that process writes
goes there. Inside the script the server shares Python's logging with it, so each record
is told apart where every logger hands it out (:meth:`logging.Logger.callHandlers`): the
server's go to its log file, and the script's to the script's own handlers. No logger is
reconfigured for that, so one the server's libraries create later is covered too, and one
the script configures meanwhile keeps what the script gave it.

A record is the server's when it is logged

- by work the server runs (:func:`serving`: its event loop, its requests, their threads);
- by CLIO's server code (``clio_agent``, without the client library);
- by a library the server brings, on a thread the script did not have at the start.
"""

from __future__ import annotations

import contextvars
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: The log's name in the server's state folder, beside ``gact-server-<port>.log``.
LOG_NAME = "gact-server-in-process.log"
_CLIENT = "clio_agent.client"
#: Libraries the server uses on threads of their own.
_LIBRARIES = frozenset({"dspy", "fastmcp", "litellm", "LiteLLM", "mcp", "uvicorn"})
#: Loggers whose level the server or a library it loads sets.
_LEVELS_SET = ("clio_agent", "httpx")

_serving: contextvars.ContextVar[bool] = contextvars.ContextVar("clio_serving", default=False)


def serving[**P, R](call: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """``call(...)`` as the server's work: what it logs, and what the work it schedules
    logs, is the server's."""

    context = contextvars.copy_context()
    context.run(_serving.set, True)
    return context.run(call, *args, **kwargs)


def mark_server_thread() -> None:
    """Mark the current thread as one of the server's."""

    _serving.set(True)


class ServerLog:
    """The server's log file, for as long as the server runs."""

    def __init__(self) -> None:
        self.path: Path | None = None
        self._undo: Callable[[], None] = lambda: None
        self._file: logging.Handler | None = None

    def open(self) -> None:
        """Send the server's records to its file from here on. Its environment is set."""

        from clio_agent import paths  # noqa: PLC0415 - server code loads on start
        from clio_agent.runtime.log_sources import ensure_server_file_log  # noqa: PLC0415

        # What the server's own file log, and its problem report, read.
        os.environ.setdefault("CLIO_LOG", str(paths.user_state_dir() / LOG_NAME))
        package, client = logging.getLogger("clio_agent"), logging.getLogger(_CLIENT)
        levels = {name: logging.getLogger(name).level for name in (*_LEVELS_SET, _CLIENT)}
        handlers = list(package.handlers)
        client.setLevel(client.getEffectiveLevel())  # the server lowers its parent's
        self.path = ensure_server_file_log()
        added = [handler for handler in package.handlers if handler not in handlers]
        self._file = added[0] if added else None
        stop_routing = _route(self._file) if self._file is not None else lambda: None

        def undo() -> None:
            stop_routing()
            for name, level in levels.items():
                logging.getLogger(name).setLevel(level)
            for handler in added:
                package.removeHandler(handler)
                handler.close()

        self._undo = undo
        if not added:
            client.warning(
                "the server in this process has no log file, and logs into the script's "
                "reason=server_log_unavailable path=%s",
                os.environ["CLIO_LOG"],
            )

    def built(self) -> None:
        """The server is built, and will not look for its file handler again: take it off
        its logger, where it would keep the client library's warnings from the script."""

        if self._file is not None:
            logging.getLogger("clio_agent").removeHandler(self._file)

    def close(self) -> None:
        """Close the file, and leave the script's logging as it was."""

        undo, self._undo = self._undo, lambda: None
        undo()


def _route(file: logging.Handler) -> Callable[[], None]:
    """Give the server's records to ``file`` and no other handler; returns the undo."""

    hand_out = logging.Logger.callHandlers
    script_threads = {thread.ident for thread in threading.enumerate()}
    routing = True

    def is_servers(record: logging.LogRecord) -> bool:
        if record.name == _CLIENT or record.name.startswith(f"{_CLIENT}."):
            return False
        package = record.name.partition(".")[0]
        if _serving.get() or package == "clio_agent":
            return True
        return package in _LIBRARIES and threading.get_ident() not in script_threads

    def routed(self: logging.Logger, record: logging.LogRecord) -> Any:
        if not (routing and is_servers(record)):
            return hand_out(self, record)
        if record.levelno >= file.level:
            file.handle(record)
        return None

    def undo() -> None:
        nonlocal routing
        routing = False  # another library may have wrapped it since, and keep calling it
        if logging.Logger.callHandlers is routed:
            logging.Logger.callHandlers = hand_out  # type: ignore[method-assign]

    logging.Logger.callHandlers = routed  # type: ignore[method-assign]
    return undo


__all__ = ["LOG_NAME", "ServerLog", "mark_server_thread", "serving"]
