"""Authorized bounded task queries over indexed execution lineage."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from datetime import datetime, timezone
from heapq import merge
from itertools import islice
from typing import TYPE_CHECKING, Any, get_args

from clio_agent.arc.task_types import TaskKind, TaskSnapshot
from clio_agent.gact.permission_evidence import pending_approval_assignments, waiting_for_approval
from clio_agent.gact.task_access import TaskAccess, TaskAccessDenied, TaskCaller
from clio_agent.gact.task_cursors import decode_cursor as _decode
from clio_agent.gact.task_cursors import encode_cursor as _cursor
from clio_agent.gact.task_history import TaskHistory
from clio_agent.gact.tool_observation import CollectedTaskResult

if TYPE_CHECKING:
    from clio_agent.gact.task_operations import TaskOperations


def _parse_iso_ts(raw: str) -> datetime | None:
    """Parse an ISO-8601 timestamp, tolerating ``Z`` and space-decoded ``+`` offsets."""
    text = raw.strip()
    if not text:
        return None
    if "T" in text and " " in text.split("T", 1)[1]:
        head, tail = text.split("T", 1)
        text = f"{head}T{tail.replace(' ', '+', 1)}"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_not_newer(updated_at: str, since_raw: str, since_dt: datetime | None) -> bool:
    if since_dt is not None:
        cur_dt = _parse_iso_ts(updated_at)
        if cur_dt is not None:
            return cur_dt <= since_dt
    return updated_at <= since_raw


def _ordered_after(
    ordering: Sequence[tuple[str, str]], after: tuple[str, str] | None
) -> Iterator[tuple[str, str]]:
    """Seek an immutable ordering without copying or walking its preceding history."""
    start = bisect_right(ordering, after) if after is not None else 0
    for index in range(start, len(ordering)):
        yield ordering[index]


def _ordered_before(
    ordering: Sequence[tuple[str, str]], before: tuple[str, str] | None
) -> Iterator[tuple[str, str]]:
    """Walk an immutable ascending ordering newest first, strictly below ``before``."""
    stop = bisect_left(ordering, before) if before is not None else len(ordering)
    for index in range(stop - 1, -1, -1):
        yield ordering[index]


TASK_QUERY_ORDERS = frozenset({"oldest", "newest", "finished"})


#: Activities of open work that is queued, running or waiting for input or approval.
#: An open conversation that is idle, yielded, stopped, interrupted or unreachable is not.
_UNDERWAY_ACTIVITIES = frozenset(
    {
        "busy",
        "executing",
        "submitting",
        "stopping",
        "cancelling",
        "recovering",
        "queued",
        "pending",
        "waiting_for_input",
        "waiting_permission",
        "input_required",
        "paused",
    }
)
#: Statuses that say the same for open work that reports no activity.
_UNDERWAY_STATUSES = frozenset(
    {"accepted", "queued", "running", "working", "active", "input_required", "paused"}
)


def underway(task: TaskSnapshot) -> bool:
    """Whether ``task`` is queued, running or waiting, not merely open."""
    if task.terminal_at is not None:
        return False
    if task.activity:
        return task.activity in _UNDERWAY_ACTIVITIES
    return task.status in _UNDERWAY_STATUSES


def _direct_child(history: TaskHistory, task: TaskSnapshot, session_id: str) -> bool:
    """Match one assignment edge, including children owned by another session."""
    parent = history.task_snapshot(task.owner.parent_handle) if task.owner.parent_handle else None
    return bool(
        parent is not None
        and parent.kind in {"Session", "Subagent"}
        and parent.owner.session_id == session_id
    )


def query_tasks(
    self: TaskOperations,
    caller: TaskCaller,
    kind: str | None = None,
    status: str | None = None,
    handle: str | None = None,
    tool: str | None = None,
    agent: str | None = None,
    active_only: bool = False,
    cursor: str | None = None,
    limit: int = 50,
    scope: str = "tree",
    query: str | None = None,
    message_after: str | None = None,
    message_before: str | None = None,
    relation: str = "tree",
    underway_only: bool = False,
    order: str = "oldest",
    updated_since: str | None = None,
) -> dict[str, Any]:
    """Return authorized filtered snapshots; pages never disclose hidden counts.

    ``active_only`` keeps open work, including idle and stopped conversations;
    ``underway_only`` keeps only work that is queued, running or waiting (:func:`underway`).
    ``order="newest"`` pages by creation newest first, so a client can reach recent
    work on a busy home without walking its whole history; its cursor keeps that order.
    """
    if limit < 1:
        raise ValueError("limit must be positive")
    if order not in TASK_QUERY_ORDERS:
        raise ValueError("Task query order must be oldest, newest or finished")
    newest = order == "newest"
    if relation not in {"tree", "direct"}:
        raise ValueError("Task relation must be tree or direct")
    if relation == "direct" and (scope != "tree" or not caller.session_id):
        raise ValueError("Direct work requires one session's tree scope")
    access = TaskAccess(self.history, caller)
    query = query.strip() or None if query is not None else None
    if query is not None and scope == "authorized" and not caller.human_action:
        self._check_past_session_search(caller)
    start = end = None
    if message_after is not None or message_before is not None:
        from clio_agent.gact.task_transcripts import message_search_window

        start, end = message_search_window(message_after, message_before)
    content_filter = query is not None or start is not None or end is not None
    filters = {
        "kind": kind,
        "status": status,
        "handle": handle,
        "tool": tool,
        "agent": agent,
        "active_only": active_only,
        "scope": scope,
        "query": query,
        "recipient": caller.session_id,
        "human": caller.human_id,
        "human_action": caller.human_action,
    }
    if relation == "direct":
        filters["relation"] = relation
    if underway_only:
        filters["underway_only"] = True
    if order != "oldest":  # oldest-first cursors keep their released signature
        filters["order"] = order
    if updated_since is not None:
        filters["updated_since"] = updated_since
    if start is not None or end is not None:
        filters.update(
            message_after=start.isoformat() if start is not None else None,
            message_before=end.isoformat() if end is not None else None,
        )
    signature = hashlib.sha256(json.dumps(filters, sort_keys=True).encode()).hexdigest()
    position = _decode(cursor)
    if position and position.get("filter") != signature:
        raise ValueError("Task cursor belongs to a different query")
    after = position.get("after", [])
    if (
        not isinstance(after, list)
        or len(after) not in {0, 2}
        or any(not isinstance(value, str) for value in after)
    ):
        raise ValueError("Task query cursor ordering is malformed")
    canonical_kind = next(
        (
            value
            for value in get_args(TaskKind)
            if kind is not None and value.casefold() == kind.casefold()
        ),
        kind or "",
    )
    anchor = (after[0], after[1]) if after else None
    if order == "finished":
        from clio_agent.gact.task_finished import finished_page  # noqa: PLC0415

        if (
            not caller.human_action
            or caller.session_id
            or scope != "authorized"
            or any(value is not None for value in (handle, status, tool, agent, updated_since))
        ):
            raise ValueError("Finished order requires the human's global task query")
        return finished_page(
            self,
            access,
            signature,
            anchor,
            limit,
            canonical_kind,
            active_only or underway_only,
            query,
            start,
            end,
        )
    with self.history.read_view():
        orders = (
            (
                self.history.task_order(
                    "direct",
                    caller.session_id,
                    human_id=caller.human_id,
                    kind=canonical_kind,
                    active_only=active_only or underway_only,
                ),
            )
            if relation == "direct"
            else access.query_orders(
                scope, kind=canonical_kind, active_only=active_only or underway_only
            )
        )
        total: int | None = (
            len(orders[0])
            if len(orders) == 1
            and status is None
            and tool is None
            and agent is None
            and updated_since is None
            and not content_filter
            else None
        )
        if total is not None and underway_only:  # open orderings are small; count what shows
            total = sum(
                1
                for _, key in orders[0]
                if (task := self.history.task_snapshot(key)) is not None and underway(task)
            )
        projected_job_handle: str | None = None
        if handle is not None:
            resolved = self.history.resolve_handle(handle)
            if resolved is None and not self.history.aliases(handle):
                from clio_agent.gact.relay_job_runs import (  # noqa: PLC0415
                    split_relay_job_run_handle,
                )

                split = split_relay_job_run_handle(handle)
                if split is not None:
                    parent_resolved = self.history.resolve_handle(split[0])
                    if parent_resolved == split[0]:
                        resolved = parent_resolved
                        projected_job_handle = handle
            task = self.history.task_snapshot(resolved) if resolved is not None else None
            orders = (((task.created_at, task.handle),),) if task is not None else ((),)
            total = None
        walk = _ordered_before if newest else _ordered_after
        streams = (walk(ordering, anchor) for ordering in orders)
        scan_limit = max(200, limit * 4)
        # Copy only this bounded candidate page while the orderings are
        # protected. Transcript hydration must not hold the writer's lock.
        candidates = list(islice(merge(*streams, reverse=newest), scan_limit + 1))
    page, previous, last = [], None, None
    last_readable, scanned = False, 0
    updated_since_dt = _parse_iso_ts(updated_since) if updated_since is not None else None
    for key in candidates[:scan_limit]:
        scanned += 1
        access = TaskAccess(self.history, caller)
        if key == previous:
            continue
        previous = key
        current = self.history.task_snapshot(key[1])
        if (
            current is None
            or not access.in_scope(current, scope)
            or not {"read", "observe"}.intersection(access.rights(current))
        ):
            if handle is not None:
                continue
            raise ValueError("Task query visibility changed; restart the query")
        last = key
        last_readable = "read" in access.rights(current)
        if projected_job_handle is not None:
            matched = (
                relation != "direct"
                and (kind is None or current.kind.casefold() == kind.casefold())
                and (tool is None or current.tool == tool)
                and (
                    agent is None
                    or current.owner.session_id == agent
                    or current.owner.assignment_id == agent
                )
                and not content_filter
            )
            if matched:
                page.append(current)
        elif (
            (relation == "direct" and not _direct_child(self.history, current, caller.session_id))
            or (kind is not None and current.kind.casefold() != kind.casefold())
            or (status is not None and current.status != status)
            or (tool is not None and current.tool != tool)
            or (
                agent is not None
                and current.owner.session_id != agent
                and current.owner.assignment_id != agent
            )
            or (active_only and current.terminal_at is not None)
            or (underway_only and not underway(current))
            or (
                updated_since is not None
                and _is_not_newer(current.updated_at, updated_since, updated_since_dt)
            )
            or (
                content_filter
                and not self._matches_text(
                    caller, current, query, message_after=start, message_before=end
                )
            )
        ):
            matched = False
        else:
            matched = True
            page.append(current)
        if handle is not None:
            total = int(matched)
        if len(page) >= limit:
            break
    exhausted = scanned == len(candidates)
    next_cursor = (
        _cursor({"filter": signature, "after": list(last)})
        if not exhausted and last is not None
        else None
    )
    if handle is not None and total is None:
        total = 0
    access = TaskAccess(self.history, caller)
    for task in page:
        if not ({"read"} if content_filter else {"read", "observe"}).intersection(
            access.rights(task)
        ):
            raise TaskAccessDenied("Task query visibility changed; restart the query")
    latest_updated_at = max((task.updated_at for task in page), default=updated_since)
    projected: list[dict[str, Any]] = []
    from clio_agent.gact.relay_job_runs import (  # noqa: PLC0415
        expand_relay_job_runs,
        resolve_relay_job_run,
    )

    expand_runs = handle is None and relation != "direct"
    approvals = pending_approval_assignments(self.app)
    for task in page:
        task_view = access.view(task)
        if waiting_for_approval(task, approvals):
            task_view["activity"] = "waiting_permission"
        if projected_job_handle is not None:
            job_row = resolve_relay_job_run(
                task_view,
                projected_job_handle,
                active_only=active_only,
                underway_only=underway_only,
                status_filter=status,
                updated_since_raw=updated_since,
                updated_since_dt=updated_since_dt,
            )
            if job_row is not None:
                projected.append(job_row)
            continue
        projected.append(task_view)
        if expand_runs:
            projected.extend(
                expand_relay_job_runs(
                    task_view,
                    active_only=active_only,
                    underway_only=underway_only,
                    status_filter=status,
                    updated_since_raw=updated_since,
                    updated_since_dt=updated_since_dt,
                )
            )
    if projected_job_handle is not None:
        total = len(projected)
        latest_updated_at = projected[0]["updated_at"] if projected else updated_since
        if not projected:
            last = None
    value = {
        "tasks": projected,
        "total": total,
        "cursor": next_cursor,
        "revision": self.history.revision,
        "latest_updated_at": latest_updated_at,
    }
    return CollectedTaskResult(
        value,
        (),
        (last[1],) if last is not None and last_readable else (),
        observe_handles=(last[1],) if last is not None and not last_readable else (),
        collect=False,
    )
