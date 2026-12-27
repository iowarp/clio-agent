"""Find the server an earlier script started with the same launch settings.

A server a script starts beside the person's (its own launch settings, or a home of its
own) gets a free port, so the next script cannot guess where it is. The pidfile
``clio_agent.serve`` writes for it also names its *launch key*: a digest of what it was
started with. A script that lets its server linger looks for a live one of the same key
before it starts another.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from clio_agent.paths import user_state_dir
from clio_agent.serve import (
    _pid_alive,
    _pidfile_path,
    _read_pidfile,
    _remove_pidfile,
    forget_server,
)

logger = logging.getLogger("clio_agent.serve")

#: Pidfile fields: what the server was started with, and that its port was picked for it.
LAUNCH_KEY = "launch_key"
OWN_PORT = "own_port"


def _alive(record: dict[str, Any]) -> bool:
    pid = record.get("pid")
    return isinstance(pid, int) and _pid_alive(pid, record.get("create_time"))


def launch_key(port: int) -> str:
    """The launch key of the live server a script started on ``port`` ("" for any other)."""

    record = _read_pidfile(_pidfile_path(port)) or {}
    return str(record.get(LAUNCH_KEY) or "") if _alive(record) else ""


def server_with(key: str) -> int | None:
    """The port of a live server started with ``key``, if there is one.

    Servers that ended by themselves on a port picked for them are forgotten on the way:
    nobody was left to remove their records.
    """

    for path in sorted(user_state_dir().glob("gact-server-*.pid")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            port = int(record["port"])
        except (OSError, ValueError, KeyError, TypeError):
            continue  # being written, or not one of these
        if not _alive(record):
            if record.get(OWN_PORT):
                _remove_pidfile(path)
                forget_server(port)
            continue
        if record.get(LAUNCH_KEY) == key:
            logger.info("found a server started with the same settings on port %d", port)
            return port
    return None


__all__ = ["LAUNCH_KEY", "OWN_PORT", "launch_key", "server_with"]
