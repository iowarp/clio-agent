"""What a parent is handed when a child agent finishes: its report, not its work record.

A Session/Subagent assignment's retained result is the child's whole run: its answer,
response parts and typed state, and also the record of how it got there, every tool
call it made with its arguments and result (``tools_called``) and every expert it
handed work to (``expert_handoffs``). That record stays in the result, where a flow
reads it (a workflow editor's proposals) and ``get_task_result`` returns it.

The parent started the child for its report, so every delivery of the outcome, its
completion notice, a ``wait_tasks`` outcome (and ``spawn_agents_parallel`` with
``wait``) and the ``summary`` view, carries the result without the work record. In its
place stands the ``task_result_work_record`` reminder, saying the record is kept in
full and how to search and read it.

The calls that failed or were refused stay in the report as ``failed_tool_calls``: each
distinct tool and the error its result recorded (``outcome`` ``denied`` for a refused
call). A child that ends on a placeholder or an empty answer after its calls were denied
(#1971) reaches its parent with the denials, read from the calls' results, not its prose.
"""

from __future__ import annotations

from typing import Any

from clio_agent.arc.task_types import TaskSnapshot

__all__ = ["WORK_RECORD", "WORK_RECORD_SOURCE", "assignment_report", "reports_work"]

#: The result fields that record a child's run rather than report on it.
WORK_RECORD = ("tools_called", "expert_handoffs")
#: The reminder that stands in a report for its left-out work record.
WORK_RECORD_SOURCE = "task_result_work_record"
#: Report-size bounds for ``failed_tool_calls``; the work record keeps every call whole.
_FAILED_CALLS_SHOWN = 12
_FAILED_ERROR_CHARS = 600


def failed_tool_calls(calls: Any) -> list[dict[str, Any]]:
    """The distinct failed calls of ``tools_called``, latest last, with how often each failed.

    A call failed when its row says ``ok`` is false (its result or the gate said so).
    """
    if not isinstance(calls, list):
        return []
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    for call in calls:
        if not isinstance(call, dict) or call.get("ok") is not False:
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


def assignment_report(value: Any, handle: str, *, session_id: str = "") -> Any:
    """``value`` (a child's run) without its work record, saying where it is kept.

    A result that recorded no tool calls or handoffs is returned without those empty
    fields and with no note; anything that is not a dictionary is returned as it is.
    """
    if not isinstance(value, dict):
        return value
    kept = [key for key in WORK_RECORD if value.get(key)]
    report = {key: item for key, item in value.items() if key not in WORK_RECORD}
    if failed := failed_tool_calls(value.get("tools_called")):
        report["failed_tool_calls"] = failed[-_FAILED_CALLS_SHOWN:]
        if len(failed) > _FAILED_CALLS_SHOWN:
            report["failed_tool_calls_omitted"] = len(failed) - _FAILED_CALLS_SHOWN
    if kept:
        from clio_agent import injections  # noqa: PLC0415

        note = injections.render(
            WORK_RECORD_SOURCE,
            {
                "task": handle,
                "fields": ", ".join(kept),
                "select": ", ".join(f"'/{key}'" for key in kept),
            },
            session_id=session_id,
        )
        if note:
            report["work_record"] = note
    return report
