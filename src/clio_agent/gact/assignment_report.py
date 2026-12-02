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
"""

from __future__ import annotations

from typing import Any

from clio_agent.arc.task_types import TaskSnapshot

__all__ = ["WORK_RECORD", "WORK_RECORD_SOURCE", "assignment_report", "reports_work"]

#: The result fields that record a child's run rather than report on it.
WORK_RECORD = ("tools_called", "expert_handoffs")
#: The reminder that stands in a report for its left-out work record.
WORK_RECORD_SOURCE = "task_result_work_record"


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
