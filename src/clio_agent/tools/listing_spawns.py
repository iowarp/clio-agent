"""Serialize the boot listing to one live spawned chain at a time (#942).

Moved whole from :mod:`clio_agent.tools.gateway` (#714 size ratchet), which
imports both names.
"""

from __future__ import annotations

import logging
import time

logger = logging.getLogger(__name__)


def _descendant_pids() -> frozenset[int]:
    """Snapshot of this process's recursive descendant pids."""

    import psutil  # noqa: PLC0415

    try:
        return frozenset(p.pid for p in psutil.Process().children(recursive=True))
    except (psutil.Error, OSError) as exc:  # a failed snapshot weakens the
        # one-chain-at-a-time bound (pre-existing children look "spawned", or a
        # mid-wait failure ends the wait early) — say so instead of silence.
        logger.warning("descendant snapshot failed (%s); listing serialization weakened", exc)
        return frozenset()


def _await_spawned_exit(before: frozenset[int], timeout: float = 10.0) -> None:
    """Block until descendants spawned since ``before`` have exited (#942).

    Bounds the boot listing to one live chain at a time. On timeout the pass
    continues with a typed warning — a wedged chain must not hang boot.
    A provider rebind reconstructs the agent while sessions may run: a
    concurrent shell command or lazy fleet spawn can land in the diff and
    cause a bounded bogus wait (≤10s, nothing is killed) — accepted.
    """

    import psutil  # noqa: PLC0415

    deadline = time.monotonic() + timeout
    lingering: frozenset[int] = frozenset()
    while time.monotonic() < deadline:
        now = _descendant_pids()
        lingering = now - before
        if not lingering:
            return
        real = []
        for pid in lingering:
            try:
                if psutil.Process(pid).name().lower() != "conhost.exe":
                    real.append(pid)
            except psutil.Error:
                continue
        if not real:
            return
        time.sleep(0.05)
    logger.warning(
        "boot listing chain did not exit within %.0fs; continuing (pids=%s)",
        timeout,
        sorted(lingering),
    )
