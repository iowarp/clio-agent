"""Reap the clio-core IPC folder entries whose owner process is gone.

clio-core keeps each process's shared memory as entries in its IPC folder
(:func:`clio_agent.arc.clio_core_config.ensure_core_memfd_dir`). On Windows and macOS they are
files that hold the segment itself (hundreds of MB per runtime); on Linux they are
``/proc/<pid>/fd`` symlinks. A killed runtime or client never removes its own. clio-core
sweeps the folder only when a daemon starts in it, skips that sweep while its port's pid
record names any live process (Windows reuses PIDs), and a CLIO start that adopts a
running daemon starts none. So every CLIO start reaps the folder it is about to use.

Entry names carry their owner: ``clio_<pid>_<n>``, ``clio-<pid>-shm-in-<k>``,
``clio-<pid>-shm-out`` and ``clio_rambdev_<pid>_...`` name the process that made them;
``chi_*_<user>_<port>`` and the port's sockets belong to the daemon its record
``chi_runtime_pid_<user>_<port>`` names. An owner is alive when a process with its pid
exists and was created no later than the entry was last written; a later process merely
reuses the pid. An entry whose owner is unknown is left to clio-core.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

import psutil

from clio_agent.arc.clio_core_config import ensure_core_memfd_dir, pin_core_child_env

logger = logging.getLogger(__name__)

#: Log reason for entries removed because their owner process is gone.
CLIO_CORE_DEAD_OWNER_REAPED = "clio_core_dead_owner_reaped"
#: Log reason for a dead owner's entry that could not be removed.
CLIO_CORE_DEAD_OWNER_REAP_FAILED = "clio_core_dead_owner_reap_failed"

_PID_OWNED = re.compile(r"^clio(?:_rambdev)?[-_](\d+)[-_]")
_RECORD = re.compile(r"^chi_runtime_pid_(.+)_(\d+)$")
# File times and process start times come from different clocks and resolutions.
_CLOCK_SLACK_S = 2.0


def _owner_alive(pid: int, written: float) -> bool:
    try:
        created = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True  # another user's process: it exists, and it is not ours to judge
    return created <= written + _CLOCK_SLACK_S


def _record_pid(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None


def reap_dead_owner_entries(folder: Path) -> int:
    """Remove ``folder``'s entries whose owner process is gone; return how many went.

    Every removal is logged with :data:`CLIO_CORE_DEAD_OWNER_REAPED`, and every entry
    that stays despite a dead owner with :data:`CLIO_CORE_DEAD_OWNER_REAP_FAILED`.
    """
    try:
        entries = {entry.name: entry for entry in os.scandir(folder)}
    except FileNotFoundError:
        return 0
    except OSError as exc:
        logger.warning(
            "clio-core IPC folder %s not swept for dead owners (reason=%s): %s",
            folder,
            CLIO_CORE_DEAD_OWNER_REAP_FAILED,
            exc,
        )
        return 0

    def written(name: str) -> float:
        try:
            return entries[name].stat(follow_symlinks=False).st_mtime
        except OSError:
            return float("inf")  # unreadable or gone: its owner is never judged dead

    dead: dict[str, int] = {}
    live_ports: set[str] = set()
    dead_records: dict[str, tuple[str, int]] = {}
    for name in entries:
        if match := _PID_OWNED.match(name):
            pid = int(match.group(1))
            if not _owner_alive(pid, written(name)):
                dead[name] = pid
        elif match := _RECORD.match(name):
            pid = _record_pid(folder / name)
            if pid is None:
                continue
            if _owner_alive(pid, written(name)):
                live_ports.add(match.group(2))
            else:
                dead_records[name] = (f"_{match.group(1)}_{match.group(2)}", pid)
    for record, (suffix, pid) in dead_records.items():
        dead[record] = pid
        for name in entries:
            if name.startswith("chi_") and name.endswith(suffix):
                dead[name] = pid
        port = suffix.rsplit("_", 1)[1]
        if port not in live_ports:
            for name in (f"clio_{port}.ipc", f"clio_zmq_{int(port) + 3}.ipc"):
                if name in entries:
                    dead[name] = pid

    reaped: list[str] = []
    size = 0
    for name, pid in sorted(dead.items()):
        try:
            entry_size = entries[name].stat(follow_symlinks=False).st_size
            os.unlink(folder / name)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning(
                "clio-core entry %s of dead process %d stays (reason=%s): %s",
                folder / name,
                pid,
                CLIO_CORE_DEAD_OWNER_REAP_FAILED,
                exc,
            )
            continue
        reaped.append(name)
        size += entry_size
    if reaped:
        logger.warning(
            "clio-core IPC folder %s: removed %d entries (%.0f MB) of dead processes %s "
            "(reason=%s)",
            folder,
            len(reaped),
            size / 2**20,
            sorted({dead[name] for name in reaped}),
            CLIO_CORE_DEAD_OWNER_REAPED,
        )
    return len(reaped)


def reap_dead_owners() -> int:
    """Reap the IPC folder this process's clio-core children and client use."""
    env = dict(os.environ)
    pin_core_child_env(env)
    return reap_dead_owner_entries(ensure_core_memfd_dir(env))
