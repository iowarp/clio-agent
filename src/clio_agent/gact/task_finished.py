"""Completion keys for the authenticated human's cross-session Recent page."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime
from itertools import islice
from typing import TYPE_CHECKING, Any

from sortedcontainers import SortedSet

from clio_agent.arc.task_types import TaskSnapshot
from clio_agent.gact.relay_job_runs import expand_relay_job_runs, resolve_relay_job_run
from clio_agent.gact.task_access import TaskAccess
from clio_agent.gact.task_cursors import encode_cursor
from clio_agent.gact.task_history_queries import human_trees
from clio_agent.gact.task_queries import _parse_iso_ts
from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

if TYPE_CHECKING:
    from clio_agent.gact.task_operations import TaskOperations

# A projected job is authorized through its operation, even while that operation is open.
Key = tuple[str, str, str]  # UTC finish, displayed handle, owning task handle
logger = logging.getLogger(__name__)


def _stamp(value: str) -> str:
    """Compare instants across offsets and fractional precision, not ISO spellings."""
    stamp = _parse_iso_ts(value)
    if stamp is None:
        logger.warning("reason=invalid_task_terminal_at order=last")
        return ""
    return stamp.isoformat(timespec="microseconds")


def _keys(task: TaskSnapshot) -> Iterator[Key]:
    if task.terminal_at is not None:
        yield _stamp(task.terminal_at), task.handle, task.handle
    if task.kind == "MCP" and task.metadata and RELAY_JOB_META in task.metadata:
        for job in expand_relay_job_runs(task.model_dump(mode="json")):
            if job["terminal_at"] is not None:
                yield _stamp(job["terminal_at"]), job["handle"], task.handle


class FinishedIndex:
    """Only sort keys, never retained trees or task content. Guarded by the history view."""

    def __init__(self) -> None:
        self._orders: dict[str, SortedSet] = {}

    def update(self, task: TaskSnapshot, previous: TaskSnapshot | None = None) -> None:
        """Replace confirmed keys, including subagent reopens and changing job lists."""
        if previous is not None:
            for key in _keys(previous):
                for kind in ("", task.kind):
                    if kind in self._orders:
                        self._orders[kind].discard(key)
        for key in _keys(task):
            for kind in ("", task.kind):
                if kind not in self._orders:
                    self._orders[kind] = SortedSet()
                self._orders[kind].add(key)

    def page(self, kind: str, before: tuple[str, str] | None, count: int) -> tuple[list[Key], int]:
        """Copy just the next candidate window while writers are excluded."""
        order = self._orders.get(kind)
        if not order:
            return [], 0
        maximum = (*before, "") if before is not None else None
        rows = order.irange(maximum=maximum, inclusive=(True, False), reverse=True)
        return list(islice(rows, count)), len(order)


def finished_page(
    operations: TaskOperations,
    access: TaskAccess,
    signature: str,
    before: tuple[str, str] | None,
    limit: int,
    kind: str,
    active_only: bool,
    query: str | None,
    start: datetime | None,
    end: datetime | None,
) -> dict[str, Any]:
    """Seek terminal keys before applying the page limit; hydrate outside the view."""
    history = access.history
    human = access.caller.human_id
    search = query is not None or start is not None or end is not None
    scan_limit = max(200, limit * 4) if search else limit
    candidates: list[Key] = []
    total = 0
    with history.read_view():
        if not active_only:
            index = history.index.finished.get(human)
            if index is None:
                index = FinishedIndex()
                trees = (
                    (history._global,)
                    if history._global is not None
                    else human_trees(history, human)
                )
                for tree in trees:
                    for handle in tree._human_tasks.get(human, ()):
                        index.update(tree._tasks[handle])
                history.index.finished[human] = index
            candidates, total = index.page(kind, before, scan_limit + 1)
        revision = history.revision

    rows: list[dict[str, Any]] = []
    cursor = None
    for scanned, (stamp, handle, owner) in enumerate(candidates):
        if scanned == scan_limit or len(rows) == limit:
            cursor = encode_cursor(
                {"filter": signature, "after": list(candidates[scanned - 1][:2])}
            )
            break
        task = history.task_snapshot(owner)
        if (
            task is None
            or not access.in_scope(task, "authorized")
            or "read" not in access.rights(task)
        ):
            raise ValueError("Task query visibility changed; restart the query")
        if search and not operations._matches_text(
            access.caller, task, query, message_after=start, message_before=end
        ):
            continue
        view = access.view(task)
        row = view if owner == handle else resolve_relay_job_run(view, handle)
        if (
            row is not None
            and row["terminal_at"] is not None
            and _stamp(str(row["terminal_at"])) == stamp
        ):
            rows.append(row)
    return {
        "tasks": rows,
        "total": None if search else total,
        "cursor": cursor,
        "revision": revision,
        "latest_updated_at": max((row["updated_at"] for row in rows), default=None),
    }
