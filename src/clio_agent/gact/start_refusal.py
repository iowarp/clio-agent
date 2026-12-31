"""The server on a computer without clio-core: it starts nothing and says why (owner module).

CLIO has no other place for its conversations (:mod:`clio_agent.core_binding`), so when
the binding is not installed the server refuses to start before any of its services does:
no clio-core attach, agent, plugin, schedule or download. What answers is what the
Desktop and Web start screens and a script read: ``GET /v1/health`` (``readiness: failed``
with the typed ``failure``), ``GET /v1/capabilities`` and the web interface's own files.
Every other call answers with the same reason.

A binding that is installed and fails to load is found when the server attaches
clio-core; it ends in the same ``failure``.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from clio_agent.arc.init_degradation import ArcStoreUnavailableError
from clio_agent.core_binding import missing_binding

if TYPE_CHECKING:
    from fastapi import FastAPI


def refusal(app: "FastAPI") -> ArcStoreUnavailableError | None:
    """Why this server cannot start on this computer, or ``None`` when it can."""
    if not getattr(app.state, "server_boot", False):
        return None
    detail = missing_binding()
    return ArcStoreUnavailableError(error=ImportError(detail), config_path="") if detail else None


def report_failure(app: "FastAPI") -> None:
    """Say why the start failed: printed for the person who ran the command, and answered
    by the conversation list, which must not read as "no conversations"."""
    from clio_agent.gact import boot_timing  # noqa: PLC0415

    if app.state.task_runtime_start.cancelled():
        return  # stopped while it was starting: not a failure
    failure = boot_timing.startup_failure(app)
    if failure is None:
        return
    reason, message = failure["reason"], failure["message"]
    app.state.sessions.index.refuse_store(reason, message)
    print(f"CLIO cannot start ({reason}): {message}", file=sys.stderr, flush=True)


@asynccontextmanager
async def refused(app: "FastAPI", error: ArcStoreUnavailableError) -> AsyncIterator[None]:
    """The whole life of a server that refused to start: it answers why until it is stopped."""
    from clio_agent.gact import capabilities_snapshot  # noqa: PLC0415

    start: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    start.set_exception(error)
    start.exception()  # read by health and by every refused call, never awaited
    app.state.task_runtime_start = start
    report_failure(app)
    try:
        yield
    finally:
        capabilities_snapshot.stop(app)
