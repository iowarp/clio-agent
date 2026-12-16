"""Cross-platform per-session file locks for the ACP coding harness."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator
from pathlib import Path

from filelock import FileLock, Timeout

from clio_agent.gact.acp.types import AcpError

_LOCK_KEY_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,79}$")


def valid_lock_key(key: str) -> bool:
    return bool(key) and ".." not in key and bool(_LOCK_KEY_RE.match(key))


@contextlib.contextmanager
def run_lock(lock_dir: Path, key: str) -> Iterator[Path]:
    """Acquire an exclusive non-blocking file lock for ``key`` under ``lock_dir``."""
    if not valid_lock_key(key):
        raise AcpError(f"invalid lock key: {key!r}", reason="invalid_lock_key", key=key)
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{key}.lock"
    lock = FileLock(str(lock_path), timeout=0)
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        msg = f"session {key} already has an active ACP turn"
        raise AcpError(msg, reason="run_locked", key=key, lock_path=str(lock_path)) from exc
    try:
        yield lock_path
    finally:
        lock.release()


def cleanup_lock(lock_dir: Path, key: str) -> None:
    if valid_lock_key(key):
        with contextlib.suppress(OSError):
            (lock_dir / f"{key}.lock").unlink()
