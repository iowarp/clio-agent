"""Per-port credential record a local GACT server publishes for the Desktop (#1478).

The Desktop first tries to attach to a CLIO that is already running on the
conventional local port (``supervisor_attach.rs``). It did not spawn that
server, so it never saw the bearer token the server enforces, and handed the UI
an empty one. HTTP from loopback does not need the token, but the Desktop SSH
transport WebSocket does, so every remote deploy through such a server failed
with a bare "rejected".

A foreground server therefore publishes ``<folder>/gact-servers/<port>.json``
for as long as it serves, readable only by its user (mode 0600 on
POSIX; on Windows the file lives under the user's profile, whose ACL already
excludes other users). On Linux the folder is :func:`protected_folder`, outside the home folder:
a fence there cannot close a folder inside one that programs write, and a person may have
their home folder as the workspace. Elsewhere, and where that folder cannot be had, it is the
runtime state dir, the per-machine directory both the Python runtime and the Desktop resolve
identically (:func:`clio_agent.arc.clio_core_config.runtime_state_dir`,
``clio_core_registry.rs::runtime_state_dir``). Servers of earlier releases are found there
too (:func:`credential_record_paths`). The record names the port, the
serving process id, and the bearer token (``null`` when the server enforces
none), so the Desktop can present exactly what the server checks.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import psutil

from clio_agent.arc.clio_core_config import runtime_state_dir
from clio_agent.arc.home_runtime import host_runtime_dir, pinned_state_dir
from clio_agent.platform_paths import atomic_replace
from clio_agent.runtime.clear_secrets import plugin_folders_root, protected_folder

logger = logging.getLogger(__name__)

RECORD_DIR_NAME = "gact-servers"
RECORD_SCHEMA = 1
_TOUCH_EVERY_S = 86_400.0


def _records_root() -> Path:
    if (own := protected_folder()) is not None:
        return own
    return _older_root()


def _older_root() -> Path:
    # Desktop finds servers in the machine's host dir, whichever daemon a home uses. Looking
    # makes no folder; publishing does.
    if pinned_state_dir() is not None:
        return runtime_state_dir(create=False)
    return host_runtime_dir(create=False)


def credential_record_path(port: int, *, state_dir: Path | None = None) -> Path:
    """Return where the server on ``port`` publishes its credential record.

    Args:
        port: The TCP port the server listens on.
        state_dir: Override for the runtime state dir (tests).

    Returns:
        ``<runtime state dir>/gact-servers/<port>.json``.
    """

    root = state_dir if state_dir is not None else _records_root()
    return root / RECORD_DIR_NAME / f"{int(port)}.json"


def credential_record_paths(port: int) -> tuple[Path, ...]:
    """Where the record of the server on ``port`` may be: a server of an earlier release, which
    a newer launcher still meets, has it in the runtime state dir."""

    roots = dict.fromkeys((_records_root(), _older_root()))
    return tuple(credential_record_path(port, state_dir=root) for root in roots)


def keep_record(port: int, over: threading.Event) -> None:
    """Keep the record of a server that runs for long, and what it hands to plugins, from the
    daily cleaning of ``/var/tmp``, which removes what nobody touched for a month, until ``over``
    is set."""

    while not over.wait(_TOUCH_EVERY_S):
        path, plugins = credential_record_path(port), plugin_folders_root()
        for kept in (path, path.parent, path.parent.parent, plugins, *plugins.rglob("*")):
            with contextlib.suppress(OSError):  # gone: its server ends, or it is renewed
                os.utime(kept)


def publish_server_credentials(
    port: int,
    bearer_token: str | None,
    *,
    pid: int | None = None,
    state_dir: Path | None = None,
) -> Path:
    """Write the credential record for the server on ``port``, owner-only.

    Args:
        port: The TCP port the server listens on.
        bearer_token: The bearer token the server enforces, or ``None``.
        pid: The serving process id (defaults to this process).
        state_dir: Override for the runtime state dir (tests).

    Returns:
        The path written.

    Raises:
        OSError: The record could not be written. The caller decides; a server
            that cannot publish still serves, and the Desktop reports that it
            cannot authenticate instead of guessing.
    """

    path = credential_record_path(port, state_dir=state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path.parent, 0o700)
    else:
        from clio_agent.vault.store.windows_acl import restrict_to_current_user  # noqa: PLC0415

        restrict_to_current_user(path.parent)
    payload = {
        "schema": RECORD_SCHEMA,
        "port": int(port),
        "pid": int(pid if pid is not None else os.getpid()),
        "bearer_token": bearer_token,
    }
    staging = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    os.chmod(staging, 0o600)
    atomic_replace(staging, path)
    if os.name == "nt":
        from clio_agent.vault.store.windows_acl import restrict_to_current_user  # noqa: PLC0415

        restrict_to_current_user(path)
    return path


PruneReason = Literal["dead_pid", "unreadable"]


@dataclass(frozen=True)
class PrunedRecord:
    """One stale credential record a starting server removed, and why."""

    path: Path
    port: int | None
    pid: int | None
    reason: PruneReason


def _port_listening(port: int) -> bool:
    """Whether something accepts TCP connections on loopback ``port``."""

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def _pid_running(pid: int) -> bool:
    return psutil.pid_exists(pid)


def prune_stale_server_credentials(
    *,
    state_dir: Path | None = None,
    port_listening: Callable[[int], bool] = _port_listening,
) -> list[PrunedRecord]:
    """Remove records left by servers that died without cleaning up.

    A hard-killed server (a scratch stack, a crashed process) never runs the
    ``finally`` that removes its record, so records accumulate. A record is
    stale only when BOTH its pid is gone and nothing listens on its port -- a
    live pid or an answering port may still be the server the record
    describes, and a wrong delete breaks the Desktop's attach. Each removal
    is logged with its typed reason.

    Args:
        state_dir: Override for the runtime state dir (tests).
        port_listening: Loopback port probe (tests inject a fake).

    Returns:
        The records removed.
    """

    roots = [state_dir] if state_dir is not None else [_records_root(), _older_root()]
    candidates: list[Path] = []
    for folder in dict.fromkeys(roots):
        root = folder / RECORD_DIR_NAME
        try:
            candidates += sorted(root.glob("*.json"))
        except OSError as exc:
            logger.warning("gact_credential_records_unlistable dir=%s error=%r", root, exc)
    pruned: list[PrunedRecord] = []
    for path in candidates:
        port = int(path.stem) if path.stem.isdigit() else None
        try:
            recorded = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            recorded = None
        pid = recorded.get("pid") if isinstance(recorded, dict) else None
        if not isinstance(pid, int) or port is None:
            reason: PruneReason = "unreadable"
        elif _pid_running(pid) or port_listening(port):
            continue
        else:
            reason = "dead_pid"
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("gact_credential_record_unprunable path=%s error=%r", path, exc)
            continue
        logger.info(
            "gact_credential_record_pruned reason=%s port=%s pid=%s path=%s",
            reason,
            port,
            pid,
            path,
        )
        pruned.append(PrunedRecord(path=path, port=port, pid=pid, reason=reason))
    return pruned


def remove_server_credentials(
    port: int, *, pid: int | None = None, state_dir: Path | None = None
) -> bool:
    """Remove the record for ``port`` if it still belongs to ``pid``.

    A later server on the same port may already have replaced the record; that
    record is left alone.

    Args:
        port: The TCP port the server listened on.
        pid: The process that published it (defaults to this process).
        state_dir: Override for the runtime state dir (tests).

    Returns:
        ``True`` when this process's record was removed.
    """

    path = credential_record_path(port, state_dir=state_dir)
    owner = int(pid if pid is not None else os.getpid())
    try:
        recorded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError) as exc:
        logger.warning("gact_credential_record_unreadable path=%s error=%r", path, exc)
        return False
    if not isinstance(recorded, dict) or recorded.get("pid") != owner:
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True
