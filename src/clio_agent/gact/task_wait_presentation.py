"""Human-readable wait receipts, separate from async task execution."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

_UNSUCCESSFUL = {"failed", "error", "cancelled", "interrupted", "denied"}
# An unfinished task's recorded status, in words, and the shared status chip it shows.
_UNFINISHED_WORDS = {
    "accepted": ("waiting to start", "queued"),
    "queued": ("queued", "queued"),
    "running": ("running", "running"),
    "working": ("running", "running"),
    "active": ("running", "running"),
    "input_required": ("waiting for input", "waiting_user"),
    "paused": ("paused", "pending"),
}


def _unfinished(result: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    """Each unfinished member's recorded state, by handle.

    Receipts recorded before ``unfinished`` carry a bare ``pending`` handle list.
    """
    rows = result.get("unfinished")
    if isinstance(rows, list):
        return {
            str(row["handle"]): row
            for row in rows
            if isinstance(row, Mapping) and isinstance(row.get("handle"), str)
        }
    legacy = result.get("pending", [])
    return {handle: {"handle": handle} for handle in legacy if isinstance(handle, str)}


def _unfinished_words(state: Mapping[str, Any]) -> tuple[str, str]:
    """``("running", "running")``: the recorded status as words and as a status chip."""
    if state.get("waiting") == "awaiting_input":
        return "waiting for a message", "pending"
    status = str(state.get("status") or "")
    if not status:
        return "unfinished", "unknown"
    return _UNFINISHED_WORDS.get(status, (status.replace("_", " "), "unknown"))


def _child(handle: str) -> dict[str, str]:
    """The waited task's name and, for a child agent, the model its session ran on."""
    from clio_agent.gact.context import active_app  # noqa: PLC0415

    app = active_app()
    history = getattr(getattr(app, "state", None), "task_history", None)
    task = history.task_snapshot(handle) if history is not None else None
    if task is None:
        return {"title": handle}
    fields = {"title": str(task.label or handle)}
    session_id = str(getattr(task.backend, "session", "") or "") if task.backend else ""
    session = app.state.sessions.get(session_id) if session_id and app is not None else None
    model = (getattr(session, "model", None) or {}) if session is not None else {}
    if isinstance(model, dict) and model.get("model_id"):
        fields["model"] = str(model["model_id"])
    return fields


def is_wait_task_tool(name: str) -> bool:
    """Whether ``name`` is the native wait whose result is a task snapshot."""
    return name == "wait_tasks"


def mark_wait_interrupted(presentation: dict[str, Any], source: str = "") -> None:
    """Mark a returned wait snapshot interrupted without turning it into an error."""
    reason = {
        "mail_received": "Interrupted by mail; unfinished tasks continue.",
        "stopped": "Interrupted by a stop request; unfinished tasks continue.",
        "awaiting_input": (
            "Returned early: the unfinished agents ended their turn waiting for a message, "
            "and nothing else will wake them."
        ),
        "session_cancelled": "Interrupted by session cancellation; unfinished tasks may continue.",
    }.get(source, "Interrupted; unfinished tasks may continue.")
    presentation["diagnostic"] = reason
    # Row-level child failures remain in their own error blocks and counts; the
    # wait call itself returned an interrupted snapshot, not a failed invocation.
    presentation["status"] = "interrupted"


def completed_after_cancel_error(name: str, completion_error: str | None) -> str | None:
    """A tool that finished after Stop failed, except a wait: its snapshot is still true."""
    if completion_error is None and not is_wait_task_tool(name):
        return "tool call completed after session cancellation"
    return completion_error


def completion_status(
    name: str, ok: bool, completed_after_cancel: bool, result: Any, presentation: Any
) -> str:
    """``interrupted``, ``completed`` or ``failed``; marks a wait that unwound after Stop.

    The read-only wait reports what it saw. Its interruption is not an execution failure.
    """
    if completed_after_cancel and ok and is_wait_task_tool(name):
        interruption = (
            result.get("interrupted", "session_cancelled")
            if isinstance(result, Mapping)
            else "session_cancelled"
        )
        mark_wait_interrupted(presentation, interruption if isinstance(interruption, str) else "")
    if ok and is_wait_task_tool(name) and presentation.get("status") == "interrupted":
        return "interrupted"
    return "completed" if ok else "failed"


def wait_start_presentation(args: Mapping[str, Any]) -> dict[str, Any]:
    """Describe an active wait using authorized task kinds, before a result exists."""
    from clio_agent.gact.context import active_app, active_session_id
    from clio_agent.gact.task_access import TaskAccess

    if args.get("timeout_s") == 0:
        return {"summary": "Checking task status", "blocks": []}
    handles = args.get("tasks", [])
    if isinstance(handles, str):
        handles = [handles]
    app, sid = active_app(), active_session_id()
    if app is None or not sid or not isinstance(handles, list):
        return {"summary": "Waiting for tasks", "blocks": []}
    kinds = []
    blocks: list[dict[str, Any]] = []
    for index, handle in enumerate(handles):
        try:
            row = TaskAccess(app.state.task_history, app.state.conversations.caller(sid)).require(
                handle, "observe"
            )
        except ValueError:
            return {"summary": "Waiting for tasks", "blocks": []}
        kinds.append(row.kind)
        label = str(row.label or "").strip()
        if label:
            blocks.append(
                {
                    "id": f"wait-task-{index}",
                    "type": "text",
                    "title": label,
                    "text": label,
                }
            )
    return {
        "summary": "Waiting for your answer"
        if kinds and set(kinds) == {"Question"}
        else "Waiting for tasks",
        "blocks": blocks,
    }


def _result_text(value: Any) -> str:
    """Use returned text when available; retain structured results otherwise.

    A child agent's report (``answer``, ``selected_expert``, ...) is shown by its
    ``answer``; the rest stays in the technical details, and its work record (the tool
    calls it made) stays in the retained result (:mod:`clio_agent.gact.assignment_report`).
    """
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping) and isinstance(value.get("answer"), str):
        return value["answer"]
    if isinstance(value, Mapping) and isinstance(value.get("output"), str):
        return "\n".join(filter(None, (value["output"], str(value.get("error_reason") or ""))))
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def wait_presentation(args: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
    """Show the wait policy, selected handles and each recorded task outcome."""
    mode = "any" if args.get("return_when") == "any" else "all"
    timeout = args.get("timeout_s")
    poll = timeout == 0
    requested = args.get("tasks", [])
    if isinstance(requested, str):
        requested = [requested]
    unfinished = _unfinished(result)
    pending = list(unfinished)
    awaiting = {
        handle for handle in result.get("awaiting_input", []) if isinstance(handle, str)
    } & set(pending)
    outcomes = result.get("outcomes", result.get("results", []))
    # Decode released receipt fields without consulting a second task authority.
    outcomes = [
        {**row, "handle": row.get("handle") or row.get("task_id")}
        for row in outcomes
        if isinstance(row, Mapping)
    ]
    rows = [row for row in outcomes if not row.get("error")]
    errors = [row for row in outcomes if row.get("error")]
    errors.extend(row for row in result.get("errors", []) if isinstance(row, Mapping))
    # A batch that spawned and waited (spawn_agents_parallel wait=true) lists the
    # children that never started by their position in the batch.
    errors.extend(row for row in result.get("not_started", []) if isinstance(row, Mapping))

    def uncollected(row: Mapping[str, Any]) -> bool:
        return (
            row.get("status") == "task_state_uncertain"
            or bool(row.get("pending"))
            or row.get("handle") in pending
        )

    handles = list(
        dict.fromkeys(
            [handle for handle in requested if isinstance(handle, str)]
            + pending
            + [str(row["handle"]) for row in [*rows, *errors] if row.get("handle")]
        )
    )
    action = f"{'Check' if poll else 'Wait for'} {mode} {'task' if mode == 'any' else 'tasks'}"
    policy = (
        "Return when any requested task settles."
        if mode == "any"
        else "Return when all requested tasks settle."
    )
    if poll:
        policy = "Immediate status check; this call did not wait."
    if result.get("timed_out") and not poll:
        policy += " The deadline expired; unfinished tasks continue."
    elif result.get("interrupted") == "mail_received":
        policy += " New input is available to this agent; unfinished tasks continue."
    elif result.get("interrupted") == "stopped":
        policy += " This wait stopped; unfinished tasks continue."
    elif result.get("interrupted") == "awaiting_input":
        policy += (
            " It returned early: the unfinished agents are waiting for a message"
            " and nothing else will wake them."
        )
    elif pending:
        policy += " Unfinished tasks continue."
    blocks: list[dict[str, Any]] = [
        {"id": "wait-targets", "type": "text", "text": ", ".join(handles)},
        {"id": "wait-policy", "type": "text", "text": policy},
    ]
    for index, handle in enumerate(handles):
        error = next((row for row in errors if row.get("handle") == handle), None)
        row = next((row for row in rows if row.get("handle") == handle), None)
        block: dict[str, Any] = {"id": f"wait-task-{index}", "type": "text", **_child(handle)}
        if error is not None:
            block.update(
                label=f"{handle}: Could not collect",
                text=str(error.get("error") or error.get("message") or "Unknown error"),
                severity="error",
            )
        elif row is not None:
            status = str(row.get("status") or "")
            label = (
                "Assignment complete"
                if row.get("kind") in {"Session", "Subagent"} and status == "completed"
                else status.capitalize() or "Result collected"
            )
            value = row.get("result", row.get("output"))
            block.update(
                label=f"{handle}: {label}",
                text="No result body was recorded." if value is None else _result_text(value),
                status=status,
                result_kind="snapshot" if uncollected(row) else "completion",
            )
            state = row.get("workflow_state")
            if isinstance(state, Mapping):
                detail: list[str] = []
                for group, fields in state.items():
                    if isinstance(fields, Mapping):
                        detail.extend(
                            f"{str(group).replace('_', ' ').capitalize()} {key}: {_result_text(value)}"
                            for key, value in fields.items()
                        )
                    else:
                        detail.append(f"{group}: {_result_text(fields)}")
                block["detail"] = "\n".join(detail)
            if status == "task_state_uncertain":
                block.update(
                    label=f"{handle}: Needs attention",
                    text=str(
                        row.get("reason")
                        or "Execution state could not be confirmed. Inspect this task and its effects before retrying."
                    ),
                    result_kind="snapshot",
                    severity="warning",
                )
            if status in _UNSUCCESSFUL:
                block["severity"] = "error"
        elif handle in awaiting:
            block.update(
                label=f"{handle}: Waiting for input",
                text=(
                    "This task asked a question and is waiting for its answer. "
                    "It resumes once the question is answered; it was not cancelled."
                ),
                result_kind="snapshot",
                status=_UNFINISHED_WORDS["input_required"][1],
            )
        elif handle in pending and unfinished[handle].get("waiting") == "awaiting_input":
            report = unfinished[handle].get("last_report")
            block.update(
                label=f"{handle}: Waiting for a message",
                text=(
                    "This agent ended its turn waiting for a message; it is still open and "
                    "a message resumes it."
                    + ("" if report is None else f"\n\nIts last report:\n{_result_text(report)}")
                ),
                result_kind="snapshot",
                status="pending",
            )
            failed_calls = report.get("failed_tool_calls") if isinstance(report, Mapping) else None
            if failed_calls:
                block["severity"] = "warning"
        elif handle in pending:
            words, chip = _unfinished_words(unfinished[handle])
            activity = str(unfinished[handle].get("activity") or "").replace("_", " ")
            block.update(
                label=f"{handle}: {words.capitalize()}",
                text=f"Still {words} when this call returned"
                + (f" (activity: {activity})" if activity and activity != words else ""),
                result_kind="snapshot",
                status=chip,
            )
        else:
            block.update(label=handle, text="No outcome was recorded for this task.")
        blocks.append(block)
    # A malformed/unscoped error still belongs in the visible receipt.
    for index, error in enumerate(errors):
        if not error.get("handle"):
            blocks.append(
                {
                    "id": f"wait-error-{index}",
                    "type": "text",
                    "severity": "error",
                    "text": (
                        f"Child {int(error['index']) + 1} did not start: {error.get('error')}"
                        if isinstance(error.get("index"), int)
                        else str(error.get("error") or error.get("message") or error)
                    ),
                }
            )
    failed = sum(row.get("status") in _UNSUCCESSFUL for row in rows)
    collected = sum(not uncollected(row) for row in rows)
    attention = sum(row.get("status") == "task_state_uncertain" for row in rows)
    counts = [f"{collected} {'result' if collected == 1 else 'results'} collected"]
    if result.get("interrupted") == "mail_received":
        counts.insert(0, "New input received")
    if pending:
        uncertain = {
            row.get("handle") for row in rows if row.get("status") == "task_state_uncertain"
        }
        failed_handles = {row.get("handle") for row in errors}
        shown = [
            _unfinished_words(
                {"status": "input_required"}
                if handle in awaiting
                else unfinished[handle]
                if unfinished[handle].get("status")
                else next((row for row in rows if row.get("handle") == handle), {})
            )[0]
            for handle in pending
            if handle not in uncertain and handle not in failed_handles
        ]
        counts[:0] = [f"{shown.count(words)} {words}" for words in dict.fromkeys(shown)]
    if failed:
        counts.append(f"{failed} unsuccessful")
    if attention:
        counts.append(f"{attention} {'task needs' if attention == 1 else 'tasks need'} attention")
    if errors:
        counts.append(f"{len(errors)} {'error' if len(errors) == 1 else 'errors'}")
    presentation: dict[str, Any] = {
        "action": action,
        "subject": "wait-targets",
        "summary": ", ".join(counts),
        "blocks": blocks,
    }
    if failed or errors or attention:
        presentation["status"] = "degraded"
    interruption = result.get("interrupted")
    if isinstance(interruption, str) and interruption:
        mark_wait_interrupted(presentation, interruption)
    return presentation
