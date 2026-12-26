"""What a parent is handed when a child agent finishes: its report, not its work record.

A Session/Subagent assignment's retained result is the child's whole run: its answer,
response parts and typed state, and also the record of how it got there, every tool
call it made with its arguments and result (``tools_called``) and every expert it
handed work to (``expert_handoffs``). That record stays in the result, where a flow
reads it (a workflow editor's proposals) and ``get_task_result`` returns it.
Active reads omit rewound calls; the original result remains intact for audit.

The parent started the child for its report, so every delivery of the outcome, its
completion notice, a ``wait_tasks`` outcome (and ``spawn_agents_parallel`` with
``wait``) and the ``summary`` view, carries the result without the work record. In its
place stands the ``task_result_work_record`` reminder, saying the record is kept in
full and how to search and read it.

The calls that failed or were refused stay in the report as ``failed_tool_calls``: each
distinct tool and the error its result recorded (``outcome`` ``denied`` for a refused
call). A child that ends on a placeholder or an empty answer after its calls were denied
(#1971) reaches its parent with the denials, read from the calls' results, not its prose.
Rewind applies to the owning session's call IDs before grouping or limiting failures.
Pending notices are projected again at delivery; the retained run stays unchanged.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from clio_agent.arc.task_types import AssignmentDetails, MailItem, TaskSnapshot

if TYPE_CHECKING:
    from clio_agent.gact.task_history import TaskHistory

__all__ = [
    "WORK_RECORD",
    "WORK_RECORD_SOURCE",
    "active_assignment_result",
    "assignment_report",
    "notice_report",
    "reports_work",
]

#: The result fields that record a child's run rather than report on it.
WORK_RECORD = ("tools_called", "expert_handoffs")
#: The reminder that stands in a report for its left-out work record.
WORK_RECORD_SOURCE = "task_result_work_record"
#: Report-size bounds for ``failed_tool_calls``; the work record keeps every call whole.
_FAILED_CALLS_SHOWN = 12
_FAILED_ERROR_CHARS = 600


def _discarded_call(call: Any, discarded: frozenset[str]) -> bool:
    return isinstance(call, dict) and str(call.get("call_id") or "").strip() in discarded


def active_assignment_result(value: Any, task: TaskSnapshot, *, app: Any) -> Any:
    """Remove rewound calls from a live work record without editing its stored source."""
    if not isinstance(value, dict):
        return value
    calls = value.get("tools_called")
    if not isinstance(calls, list) or not calls:
        return value
    from clio_agent.gact.session_export_active import discarded_task_call_ids

    discarded = discarded_task_call_ids(app, task.owner.session_id)
    if not discarded:
        return value
    return {**value, "tools_called": [row for row in calls if not _discarded_call(row, discarded)]}


def failed_tool_calls(calls: Any, discarded: frozenset[str]) -> list[dict[str, Any]]:
    """The distinct failed calls of ``tools_called``, latest last, with how often each failed.

    A call failed when its row says ``ok`` is false (its result or the gate said so).
    """
    if not isinstance(calls, list):
        return []
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    for call in calls:
        if not isinstance(call, dict) or call.get("ok") is not False:
            continue
        if _discarded_call(call, discarded):
            continue
        name = str(call.get("name") or call.get("tool") or "")
        error = str(call.get("error") or "")[:_FAILED_ERROR_CHARS]
        outcome = str(call.get("outcome") or "")
        key = (name, error, outcome)
        row = seen.pop(key, None) or {
            "tool": name,
            **({"outcome": outcome} if outcome else {}),
            "error": error,
            "count": 0,
        }
        row["count"] += 1
        seen[key] = row  # re-inserted: ordered by each call's latest failure
    return list(seen.values())


def reports_work(task: TaskSnapshot) -> bool:
    """Whether ``task``'s result is a child agent's run, delivered as its report."""
    return task.kind in {"Session", "Subagent"}


def _failure_fields(calls: Any, discarded: frozenset[str]) -> dict[str, Any]:
    failed = failed_tool_calls(calls, discarded)
    if not failed:
        return {}
    fields: dict[str, Any] = {"failed_tool_calls": failed[-_FAILED_CALLS_SHOWN:]}
    if len(failed) > _FAILED_CALLS_SHOWN:
        fields["failed_tool_calls_omitted"] = len(failed) - _FAILED_CALLS_SHOWN
    return fields


def outcome_turn(handle: str, notice_id: str) -> int:
    """Read the immutable turn address assigned by task publication."""
    prefix = f"outcome:{handle}:turn:"
    return int(notice_id[len(prefix) :].split(":", 1)[0]) if notice_id.startswith(prefix) else 1


def notice_report(
    app: Any, history: TaskHistory, task: TaskSnapshot, item: MailItem, value: Any
) -> Any:
    """Refresh a pending report's failure counts from its original turn after a rewind."""
    if not isinstance(value, dict) or not value.get("failed_tool_calls"):
        return value
    from clio_agent.gact.session_export_active import discarded_task_call_ids

    discarded = discarded_task_call_ids(app, task.owner.session_id)
    if not discarded:
        return value

    # A follow-up reuses the handle, but its result must never replace this notice's.
    turn = outcome_turn(task.handle, item.id)
    reference = task.result
    if turn != task.turn:
        details = (
            AssignmentDetails.model_validate(history.read_content(task.details))
            if task.details is not None
            else AssignmentDetails()
        )
        reference = next((row.result for row in details.turns if row.turn == turn), None)
    report = dict(value)
    report.pop("failed_tool_calls")
    report.pop("failed_tool_calls_omitted", None)
    run = history.read_content(reference) if reference is not None else None
    if not isinstance(run, dict):
        logging.getLogger(__name__).warning(
            "Task notice reason=rewound_report_source_unavailable handle=%s turn=%d",
            task.handle,
            turn,
        )
        return report
    report.update(_failure_fields(run.get("tools_called"), discarded))
    return report


def assignment_report(value: Any, task: TaskSnapshot, *, session_id: str, app: Any) -> Any:
    """``value`` (a child's run) without its work record, saying where it is kept.

    A result that recorded no tool calls or handoffs is returned without those empty
    fields and with no note; anything that is not a dictionary is returned as it is.
    """
    if not isinstance(value, dict):
        return value
    from clio_agent.gact.session_export_active import discarded_task_call_ids

    kept = [key for key in WORK_RECORD if value.get(key)]
    report = {
        key: item
        for key, item in value.items()
        if key not in (*WORK_RECORD, "failed_tool_calls", "failed_tool_calls_omitted")
    }
    discarded = discarded_task_call_ids(app, task.owner.session_id)
    report.update(_failure_fields(value.get("tools_called"), discarded))
    if kept:
        from clio_agent import injections  # noqa: PLC0415

        note = injections.render(
            WORK_RECORD_SOURCE,
            {
                "task": task.handle,
                "fields": ", ".join(kept),
                "select": ", ".join(f"'/{key}'" for key in kept),
            },
            session_id=session_id,
        )
        if note:
            report["work_record"] = note
    return report
