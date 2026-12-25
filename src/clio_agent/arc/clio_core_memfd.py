"""The folder clio-core keeps a daemon's shared memory and IPC sockets in.

clio-core names it ``SystemInfo::GetMemfdDir``; CLIO pins it in every clio-core child's
environment (:func:`clio_agent.arc.clio_core_config.pin_core_child_env`) so a daemon and
its clients agree, and records the spawned daemon's folder next to its pidfile.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping, MutableMapping
from pathlib import Path

from clio_agent.arc.clio_core_config import runtime_state_dir

logger = logging.getLogger(__name__)


# clio-core keeps its per-user bookkeeping, its IPC sockets ``clio_<port>.ipc`` and
# ``clio_zmq_<port + 3>.ipc`` among it, in the folder ``SystemInfo::GetMemfdDir`` names:
# ``$CLIO_MEMFD_DIR``, else ``/tmp/clio_$USER`` on POSIX and
# ``<temp_directory_path()>\clio_%USERNAME%`` on Windows. A deep Windows temp or a long user
# name puts the socket past ``sun_path`` (108 bytes, 104 on macOS) and the daemon exits 1.
# An explicit value is respected.
CORE_MEMFD_DIR_ENV = "CLIO_MEMFD_DIR"


def _windows_temp_dir(env: Mapping[str, str]) -> str:
    # GetTempPathW's order, which std::filesystem::temp_directory_path uses on Windows.
    for key in ("TMP", "TEMP", "USERPROFILE"):
        value = (env.get(key) or "").strip()
        if value:
            return os.path.abspath(value)
    return env.get("SystemRoot") or env.get("SYSTEMROOT") or r"C:\Windows"


def core_default_memfd_dir(env: Mapping[str, str]) -> Path:
    """The per-user folder clio-core picks itself under ``env`` (no ``CLIO_MEMFD_DIR``)."""
    if os.name == "nt":
        return Path(_windows_temp_dir(env)) / f"clio_{env.get('USERNAME') or 'unknown'}"
    return Path("/tmp") / f"clio_{env.get('USER') or 'unknown'}"


#: On Windows clio-core backs its shared memory with files in that folder (about 3 GB per
#: runtime), and the system temp folder sits on the system drive whatever drive CLIO's data
#: is on. A daemon CLIO starts there keeps them with its runtime state instead
#: (``<runtime_state_dir>\core-shm``), or in a same-drive short stand-in
#: (:func:`clio_agent.runtime.session_scratch.short_core_ipc_dir`, ``<drive>:\.clio-s``)
#: when that path exceeds the IPC socket limit. On POSIX the folder holds only the sockets
#: and links to memory-backed segments, so clio-core's own ``/tmp`` folder stays.
CORE_SHM_FOLDER = "core-shm"

#: The runtime state folder is too deep for clio-core's IPC socket below ``core-shm`` and no
#: same-drive short stand-in could be created, so a new daemon keeps clio-core's own folder
#: (shared memory in the system temp folder).
CORE_SHM_DIR_TOO_DEEP_REASON = "clio_core_shm_dir_too_deep"


def clio_memfd_dir() -> Path | None:
    """The folder a daemon CLIO starts uses, ``None`` for clio-core's own default.

    The folder also holds the daemon's IPC sockets. When ``<runtime_state_dir>\\core-shm``
    exceeds the socket path budget, use a same-drive short stand-in
    (:func:`clio_agent.runtime.session_scratch.short_core_ipc_dir`) so Windows file-backed
    shared memory stays on CLIO's drive instead of spilling onto the system drive. Fall back
    to clio-core's own folder (with a logged reason) only when no short stand-in can be made.
    """
    if os.name != "nt":
        return None
    from clio_agent.runtime import session_scratch  # noqa: PLC0415 - keep arc a leaf

    folder = runtime_state_dir() / CORE_SHM_FOLDER
    budget = session_scratch.short_root_budget(session_scratch.CORE_IPC_ROLE)
    if len(str(folder).encode("utf-8")) > budget:
        short = session_scratch.short_core_ipc_dir(folder)
        if short is not None:
            logger.info("clio-core IPC folder %s stands in for %s", short, folder)
            return short
        logger.warning(
            "clio-core shared memory stays in its own folder reason=%s path=%s budget=%d",
            CORE_SHM_DIR_TOO_DEEP_REASON,
            folder,
            budget,
        )
        return None
    return folder


def pin_core_memfd_dir(env: MutableMapping[str, str], *, spawning: bool = False) -> None:
    """Pin the folder clio-core keeps its shared memory and IPC sockets in.

    A child of a running daemon (its stop, the preflight, this process's native client)
    follows the folder the spawner recorded next to the pidfile; a daemon an older CLIO
    started records none and keeps clio-core's own folder. A new daemon (``spawning``,
    or no daemon record) gets :func:`clio_memfd_dir`. A folder too deep for the socket
    limit gets a short stand-in on every OS
    (:data:`clio_agent.runtime.session_scratch.CORE_IPC_ROLE`). An explicit value wins.
    """
    if env.get(CORE_MEMFD_DIR_ENV):
        return
    from clio_agent.runtime import session_scratch  # noqa: PLC0415 - keep arc a leaf

    folder: Path | None = None
    if spawning:
        folder = clio_memfd_dir()
    else:
        from clio_agent.arc.clio_core_daemon_version import read_daemon_version  # noqa: PLC0415

        record = read_daemon_version(runtime_state_dir())
        if record is not None and record.memfd_dir:
            env[CORE_MEMFD_DIR_ENV] = record.memfd_dir  # the running daemon's own folder
            return
        if record is None:
            folder = clio_memfd_dir()
    wanted = folder or core_default_memfd_dir(env)
    short = session_scratch.short_core_ipc_dir(wanted)
    if short is not None:
        env[CORE_MEMFD_DIR_ENV] = str(short)
        logger.info("clio-core IPC folder %s stands in for %s", short, wanted)
    elif folder is not None:
        env[CORE_MEMFD_DIR_ENV] = str(folder)


#: A clio-core child's IPC folder could not be created (ARC init degrade reason).
CLIO_CORE_IPC_DIR_UNAVAILABLE = "clio_core_ipc_dir_unavailable"


class ClioCoreIpcDirUnavailableError(RuntimeError):
    """clio-core's IPC folder cannot be created, so the daemon could not start."""

    degradation_reason = CLIO_CORE_IPC_DIR_UNAVAILABLE

    def __init__(self, folder: Path, error: OSError, env: Mapping[str, str]) -> None:
        self.folder = folder
        temp = ", ".join(f"{key}={env[key]}" for key in ("TMP", "TEMP", "TMPDIR") if env.get(key))
        super().__init__(
            f"clio-core cannot create its IPC folder {folder}: "
            f"{error.strerror or error}. It keeps its sockets and shared memory there: "
            f"{CORE_MEMFD_DIR_ENV}, CLIO's runtime state folder, or the temporary folder "
            f"({temp or 'no TMP/TEMP set'}). Point them at a folder this user can write."
        )


def ensure_core_memfd_dir(env: Mapping[str, str]) -> Path:
    """Create the IPC folder a clio-core child started with ``env`` uses, parents included.

    clio-core creates only the last level of ``<temp>\\clio_<user>`` itself, so a missing
    temporary folder crashed the daemon with a ZeroMQ "Bad file descriptor" instead of
    a named cause. Call after :func:`pin_core_child_env`.

    Raises:
        ClioCoreIpcDirUnavailableError: The folder cannot be created.
    """
    pinned = (env.get(CORE_MEMFD_DIR_ENV) or "").strip()
    folder = Path(pinned) if pinned else core_default_memfd_dir(env)
    try:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as exc:
        raise ClioCoreIpcDirUnavailableError(folder, exc, env) from exc
    return folder
