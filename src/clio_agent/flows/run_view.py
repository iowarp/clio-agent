"""What a flow run shows: its checkpoint in task history, projected for the run view.

A flow run is the checkpoint under its owning assignment (D1). The projection
joins the flow's published view (the ``workflow`` flow publishes its steps, and the
proposals awaiting approval) with the run's recorded calls, so each step carries
its task handle and that task's status, and lists the run's events and open
questions. A run that ended on a typed outcome carries it as ``outcome``. A step's
forks (``gact/agent_fork.py``) are read from task history and drawn beside it as
``<step>~<n>`` while they run, before the step's wait reports them to the flow.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING, Any

from clio_agent.flows.execution_view import execution_view
from clio_agent.flows.result_view import normalize_result
from clio_agent.flows.workflow_fold import STALL_STEP_TIMEOUT

if TYPE_CHECKING:
    from clio_agent.flows.turn_runs import TurnRuns
    from clio_agent.gact.session_export_active import TaskRollbackFilter
    from clio_agent.gact.task_access import TaskAccess

#: Call statuses after which the call no longer waits on anything.
_SETTLED = frozenset({"completed", "failed", "cancelled", "task_state_uncertain"})

# FlowContext.call targets that dispatch through Conversations.spawn, all as Subagent tasks.
_SPAWN_KINDS = ("agent", "subagent", "flow")


def flow_run(
    history: Any,
    handle: str,
    *,
    reconcile_children: bool = False,
    access: TaskAccess | None = None,
    rollback: TaskRollbackFilter | None = None,
) -> dict[str, Any] | None:
    """The latest flow run checkpointed under assignment ``handle``, or ``None``."""

    checkpoint = history.workflow_checkpoint(handle)
    if checkpoint is None:
        return None
    content = history.read_content(checkpoint.content)
    if not isinstance(content, dict) or "flow" not in content:
        return None
    calls = dict(content.get("calls") or {})
    if reconcile_children:
        calls = _confirmed_children(history, handle, content, calls)
    runs = None
    for invocation, row in calls.items():
        turns = row.get("turns", [])
        if not isinstance(turns, list):
            continue
        if not turns:
            # Until the first follow-up the spawn receipt itself is turn one.
            # A follow-up can inherit the spawn's kind, but has a different invocation key.
            kind = row.get("kind")
            turn = row.get("turn", 1)
            if (
                access is None
                or rollback is None
                or kind not in _SPAWN_KINDS
                or not row.get("handle")
                or type(turn) is not int
                or turn != 1
                or not invocation.startswith(f"{checkpoint.execution_id}:{kind}:")
            ):
                continue
            row = {**row, "turn": turn}
            turns = [
                {
                    "turn": turn,
                    "invocation": invocation,
                    "status": row.get("status"),
                    "outcome": row.get("outcome"),
                }
            ]
        if runs is None and access is not None and rollback is not None:
            from clio_agent.flows.turn_runs import TurnRuns

            runs = TurnRuns(access, rollback, checkpoint, content)
        calls[invocation] = {
            **row,
            "turns": _project_turns(history, str(row.get("handle") or ""), turns, runs),
        }
    events = list((content.get("events") or {}).values())
    view = content.get("view")
    if isinstance(view, dict) and isinstance(view.get("steps"), list):
        steps = _annotate_workflow_steps(
            [_step(row, calls) for row in view["steps"]],
            calls,
            events,
            view.get("editors"),
        )
        view = {
            **view,
            "steps": [row for step in steps for row in (step, *_forks(history, step))],
        }
    status = str(content.get("status") or "running")
    raw_result = content.get("result")
    verdict = (
        str(raw_result.get("verdict") or "").strip()
        if status == "completed" and isinstance(raw_result, dict)
        else ""
    )
    projected_calls = [
        {
            "invocation": invocation,
            "kind": row.get("kind", ""),
            "target": row.get("target", ""),
            **({"label": row["label"]} if row.get("label") else {}),
            **({"title": row["title"]} if row.get("title") else {}),
            "handle": row.get("handle", ""),
            "status": row.get("status", ""),
            **({"turn": int(row["turn"])} if row.get("turn") else {}),
            **(
                {
                    "turns": [
                        {k: v for k, v in turn.items() if k not in ("reason", "cleanup_outcome")}
                        for turn in row["turns"]
                    ]
                }
                if isinstance(row.get("turns"), list) and row["turns"]
                else {}
            ),
            **({"outcome": row["outcome"]} if row.get("outcome") else {}),
            **({"reason": row["reason"]} if row.get("reason") else {}),
            **({"recovered": True} if row.get("recovered") else {}),
            **({"returned_after_stop": True} if row.get("returned_after_stop") else {}),
            # Calls started together (one ``gather``) share the first one's invocation.
            **({"together": row["together"]} if row.get("together") else {}),
            **({"gather_limit": row["gather_limit"]} if row.get("gather_limit") else {}),
        }
        for invocation, row in calls.items()
    ]
    projected = {
        "run_id": content.get("run_id", ""),
        "flow": content["flow"],
        "status": status,
        "depth": int(content.get("depth") or 0),
        # Calls running at once are bounded by this and by their gather's limit.
        "max_concurrency": int(content.get("max_concurrency") or 0),
        "root_handle": content.get("root_handle", handle),
        "entries": int(content.get("entries") or 0),
        "input": content.get("request"),
        "view": view,
        "calls": projected_calls,
        "steps": [
            {
                "invocation": invocation,
                "name": row.get("name", ""),
                **({"started_at": row["started_at"]} if row.get("started_at") else {}),
                **({"completed_at": row["completed_at"]} if row.get("completed_at") else {}),
                **({"usage": row["usage"]} if row.get("usage") else {}),
            }
            for invocation, row in (content.get("steps") or {}).items()
        ],
        "questions": [
            {"handle": row.get("handle", ""), "question": row.get("target", "")}
            for row in calls.values()
            if row.get("kind") == "ask" and row.get("status") not in _SETTLED
        ],
        "events": events,
        "outcome": raw_result if status not in {"running", "completed"} else None,
        "result": normalize_result(content),
        **({"verdict": verdict} if verdict else {}),
    }
    if content["flow"] not in {"workflow", "council", "arena"}:
        projected["execution"] = execution_view(content, projected_calls)
    return projected


def restarted_as(history: Any, handle: str) -> str | None:
    """The newest restart that continues this run, or ``None``.

    A restart opens a linked assignment in the same session (``restart:`` invocation,
    ``predecessor`` chain) and checkpoints the continued run under it. Reading back from
    the session's latest assignment finds it, so the stopped run's card can follow it.
    """

    from clio_agent.arc.task_types import AssignmentDetails  # noqa: PLC0415

    task = history.task_snapshot(handle)
    if task is None:
        return None
    current = history.latest_assignment(task.owner.session_id)
    newest: str | None = None
    seen: set[str] = set()
    while current is not None and current.handle != handle and current.handle not in seen:
        seen.add(current.handle)
        if (
            newest is None
            and current.invocation_id.startswith("restart:")
            and history.workflow_checkpoint(current.handle) is not None
        ):
            newest = current.handle
        if current.details is None:
            return None
        previous = AssignmentDetails.model_validate(history.read_content(current.details))
        current = history.task_snapshot(previous.predecessor) if previous.predecessor else None
    return newest if current is not None and current.handle == handle else None


def _confirmed_children(
    history: Any, handle: str, content: dict[str, Any], calls: dict[str, Any]
) -> dict[str, Any]:
    """Reconcile only direct children attributed to this exact flow invocation.

    The route authorizes the owning task before this projection. Nothing is
    written back to history, and neither session siblings nor restarts are joined.
    """
    run_id = str(content.get("run_id") or "")
    root = history.task_snapshot(handle)
    if not run_id or root is None:
        return calls
    result = dict(calls)
    children = [
        history.task_snapshot(child_handle) for child_handle in history.descendant_handles(handle)
    ]
    for child in sorted(
        (row for row in children if row is not None), key=lambda row: (row.created_at, row.handle)
    ):
        if (
            child is None
            or child.owner.parent_handle != handle
            or child.owner.human_id != root.owner.human_id
            or not child.invocation_id.startswith(run_id + ":")
            or child.invocation_id in result
        ):
            continue
        kind = child.invocation_id[len(run_id) + 1 :].partition(":")[0]
        result[child.invocation_id] = {
            "kind": kind,
            "target": child.label,
            "handle": child.handle,
            "status": child.status,
            **({"turn": child.turn} if kind in _SPAWN_KINDS else {}),
            "recovered": True,
            "returned_after_stop": (
                child.status == "completed"
                and root.terminal_at is not None
                and child.terminal_at is not None
                and datetime.fromisoformat(child.terminal_at)
                > datetime.fromisoformat(root.terminal_at)
            ),
        }
    return result


#: A fork task's status, as the step status the railroad draws.
_FORK_STATUS = {"completed": "completed", "failed": "failed", "cancelled": "cancelled"}


def _forks(history: Any, step: dict[str, Any]) -> list[dict[str, Any]]:
    """The step's forks, labelled ``<step>~<n>`` in fork order, beside the step."""

    from clio_agent.gact.task_forks import fork_family  # noqa: PLC0415

    handle = str(step.get("handle") or "")
    if not handle or "~" in str(step.get("id") or ""):
        return []
    rows = []
    for number, member in enumerate(fork_family(history, handle)[1:], 1):
        task = history.task_snapshot(member)
        if task is None:
            continue
        rows.append(
            {
                "id": f"{step.get('id')}~{number}",
                "target": step.get("target", ""),
                "after": list(step.get("after") or []),
                "status": _FORK_STATUS.get(task.status, "running"),
                "handle": task.handle,
                "task_status": task.status,
                "fork_of": step.get("id"),
                "note": task.description or "",
            }
        )
    return rows


def _project_turns(
    history: Any, handle: str, raw_turns: list[Any], runs: TurnRuns | None
) -> list[dict[str, Any]]:
    """Project the spawn and follow-up turns of one handle, joining authorized task evidence."""
    from clio_agent.arc.task_types import AssignmentDetails  # noqa: PLC0415

    recorded_by_turn: dict[int, tuple[str, str]] = {}
    run_ids: dict[tuple[int, str], tuple[str, str | None]] = {}
    if handle:
        snapshot = history.task_snapshot(handle)
        if (
            snapshot is not None
            and snapshot.kind in {"Session", "Subagent"}
            and snapshot.details is not None
            and (runs is None or "read" in runs.access.rights(snapshot))
        ):
            try:
                details = AssignmentDetails.model_validate(history.read_content(snapshot.details))
            except Exception:  # noqa: BLE001 - best-effort timestamp enrichment on read-only view
                details = None
            if details is not None:
                if runs is not None:
                    run_ids = runs.for_child(snapshot, details)
                for entry in details.turns:
                    recorded_by_turn[entry.turn] = (entry.started_at, entry.terminal_at or "")
                if snapshot.turn not in recorded_by_turn:
                    recorded_by_turn[snapshot.turn] = (
                        details.active_turn_started_at or snapshot.created_at,
                        snapshot.terminal_at or "",
                    )
    turn_counts = Counter(
        row["turn"] for row in raw_turns if isinstance(row, dict) and type(row.get("turn")) is int
    )
    projected: list[dict[str, Any]] = []
    for entry in raw_turns:
        if not isinstance(entry, dict):
            continue
        turn_no = int(entry.get("turn") or len(projected) + 1)
        started_default, completed_default = recorded_by_turn.get(turn_no, ("", ""))
        started = str(entry.get("started_at") or started_default)
        completed = str(entry.get("completed_at") or completed_default)
        item: dict[str, Any] = {
            "turn": turn_no,
            "invocation": str(entry.get("invocation") or ""),
            "handle": str(entry.get("handle") or handle),
            "status": str(entry.get("status") or ""),
        }
        # A legacy display ordinal is not evidence of the assignment turn.
        if type(entry.get("turn")) is int and entry["turn"] > 0 and item["handle"] == handle:
            link = run_ids.get((turn_no, item["invocation"]))
            if link:
                run_id, output_run_id = link
                item["run_id"] = run_id
                if (
                    output_run_id
                    and turn_counts[turn_no] == 1
                    and item["status"] == "completed"
                    and entry.get("outcome") != "failed"
                ):
                    item["output_run_id"] = output_run_id
        if started:
            item["started_at"] = started
        if completed:
            item["completed_at"] = completed
        if entry.get("outcome"):
            item["outcome"] = entry["outcome"]
        # Existing workflow-only evidence, not part of the execution member wire.
        for key in ("reason", "cleanup_outcome"):
            if key in entry:
                item[key] = entry[key]
        projected.append(item)
    return projected


def _step(row: dict[str, Any], calls: dict[str, dict[str, Any]]) -> dict[str, Any]:
    call = calls.get(str(row.get("invocation") or "")) or {}
    handle = row.get("handle") or call.get("handle", "")
    matched = handle == call.get("handle")
    turns = call.get("turns") if matched else None
    return {
        **{key: value for key, value in row.items() if key != "turns"},
        "handle": handle,
        "task_status": call.get("status", ""),
        **({"turn": int(call["turn"])} if matched and call.get("turn") else {}),
        **({"turns": turns} if isinstance(turns, list) and turns else {}),
    }


def _repair_editor(
    event: dict[str, Any],
    orig_step: str,
    calls: dict[str, dict[str, Any]],
    editors: Any,
) -> str:
    explicit = str(event.get("editor") or "").strip()
    if explicit:
        return explicit
    prefix = f":key=repair:{orig_step}:"
    completed_target = ""
    fallback = ""
    for invocation, row in calls.items():
        if prefix not in invocation or not isinstance(row, dict):
            continue
        target = str(row.get("target") or "").strip()
        if not target:
            continue
        if row.get("status") == "completed":
            completed_target = target
        else:
            fallback = target
    if completed_target:
        return completed_target
    if fallback:
        return fallback
    if isinstance(editors, list) and len(editors) == 1 and str(editors[0]).strip():
        return str(editors[0]).strip()
    return "editor"


def _annotate_workflow_steps(
    steps: list[dict[str, Any]],
    calls: dict[str, dict[str, Any]],
    events: list[Any],
    editors: Any,
) -> list[dict[str, Any]]:
    """Keep replaced and replacement workflow steps as honest separate steps.

    Derived strictly from recorded ``step_failed`` and ``step_added`` events:
    - The failed/timed-out original step keeps its honest failure or timeout status
      with ``replaced_by`` and ``detail: "Replaced by <new>"``.
    - The editor's replacement step carries ``added_by``, ``replaces``, and
      ``detail: "Added by <editor> for <orig>"``.
    """

    failed_by_step: dict[str, dict[str, Any]] = {}
    replaced_by: dict[str, str] = {}
    added_for: dict[str, tuple[str, str]] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("event")
        if kind == "step_failed":
            step_id = str(event.get("step") or "").strip()
            if step_id:
                failed_by_step[step_id] = event
        elif kind == "step_added":
            new_step = str(event.get("step") or "").strip()
            by = str(event.get("by") or "").strip()
            orig_step = str(event.get("repairing") or "").strip()
            if not orig_step and by.startswith("repair:"):
                orig_step = by.removeprefix("repair:").strip()
            if new_step and orig_step and new_step != orig_step:
                editor = _repair_editor(event, orig_step, calls, editors)
                replaced_by[orig_step] = new_step
                added_for[new_step] = (editor, orig_step)

    annotated: list[dict[str, Any]] = []
    for step in steps:
        row = dict(step)
        sid = str(row.get("id") or "")
        failed_event = failed_by_step.get(sid)
        timed_out = bool(
            failed_event and str(failed_event.get("stall") or "") == STALL_STEP_TIMEOUT
        )
        if sid in replaced_by or row.get("status") == "repaired":
            row["status"] = "timed_out" if timed_out else "failed"
        elif timed_out and row.get("status") == "failed":
            row["status"] = "timed_out"
        notes: list[str] = []
        if sid in added_for:
            editor, orig = added_for[sid]
            row["added_by"] = editor
            row["replaces"] = orig
            notes.append(f"Added by {editor} for {orig}")
        if sid in replaced_by:
            replacement = replaced_by[sid]
            row["replaced_by"] = replacement
            notes.append(f"Replaced by {replacement}")
        if notes:
            row["detail"] = ". ".join(notes)
        annotated.append(row)
    return annotated
