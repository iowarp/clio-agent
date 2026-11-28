"""How many tool calls run at once, for a step's calls and a script's calls alike.

A step may hold any number of calls, and a ``run_code`` script may gather any number.
Running them all at once gave each its own thread; with a thousand ``get_record``
calls in one step, the threads' cancellation polls and the MCP replies they waited on
contended for the same locks and event loop until the server stopped answering
(base P7, 2026-11-01). A step's calls, like a script's, therefore run on a pool of
``tools.call_workers`` threads (:func:`call_workers`); outcomes are returned in call
order. CLIO does not bound or order the calls to one server: one server serves every
session of its conversation tree and orders its own work, and
:mod:`clio_agent.tools.server_changes` tells a session what other callers changed there.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

from clio_agent import conf

__all__ = ["call_workers", "run_bounded"]

_C = TypeVar("_C")
_R = TypeVar("_R")


def call_workers() -> int:
    """Threads one step or one script runs its calls on (``tools.call_workers``).

    Raises:
        ValueError: The configured count is below 1.
    """
    value = conf.resolve(
        "tools.call_workers", env="CLIO_TOOLS_CALL_WORKERS", default=32, cast=conf.as_int
    )
    if value < 1:
        raise ValueError(f"tools.call_workers must be at least 1, not {value}")
    return value


def run_bounded(
    calls: Sequence[_C], run: Callable[[_C], _R], *, thread_name_prefix: str
) -> list[_R]:
    """Run ``calls`` concurrently on the bounded pool; outcomes in call order.

    Each call runs in a copy of the caller's context, as a direct call would.
    """
    workers = min(len(calls), call_workers())
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=thread_name_prefix) as pool:
        futures = [pool.submit(contextvars.copy_context().run, run, call) for call in calls]
        return [future.result() for future in futures]
