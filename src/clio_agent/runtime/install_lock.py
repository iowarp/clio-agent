"""Cross-process file lock for on-demand managed tool installations."""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from filelock import FileLock

_DEFAULT_TIMEOUT = 600.0


@contextmanager
def tool_install_lock(
    target_dir: Path,
    *,
    thread_lock: threading.RLock | threading.Lock,
    name: str = ".install.lock",
    timeout: float = _DEFAULT_TIMEOUT,
) -> Iterator[None]:
    """Serialize one tool's download/install across both threads and processes.

    Acquires ``thread_lock`` first (keeping same-process calls reentrant/ordered)
    and then an OS-level ``FileLock`` in ``target_dir``. Whoever enters first
    downloads and installs the verified binary; concurrent processes wait on the
    file lock and then reuse the installed binary without downloading a second copy.
    """
    with thread_lock:
        target_dir.mkdir(
            parents=True,
            exist_ok=True,
            mode=0o777 if sys.platform == "win32" else 0o700,
        )
        with FileLock(str(target_dir / name), timeout=timeout):
            yield
