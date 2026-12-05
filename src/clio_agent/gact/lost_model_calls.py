"""Model tool calls a restart cut off before their step was recorded (assignment recovery).

A step records its calls together with their results, as one write, when the step ends
(:meth:`~clio_agent.gact.agents.clio_react_record.StepRecorder.step_done`). A process
that stops while a call runs therefore leaves no trace of that call in the agent's
context: no unanswered call for :mod:`~clio_agent.gact.agents.context_repair` to
answer, and the next turn reads as if the call was never made. Its work may still have
happened, and may be recorded: a write the gateway completed, a task that is still
running or whose acceptance is unknown.

The call's start is on the session's ``_events`` log (``tool.call.started``), and a
model's own call names its model call id and context scope there
(:func:`~clio_agent.gact.tool_call_nesting.started_call_fields`). When recovery
continues an interrupted turn, :func:`restore_lost_calls` writes each call of that turn
that started in the assignment's scope and is missing from it back into the scope:
the call as the model made it, and the result context repair gives a call whose result
was lost (``operation_outcome_uncertain``), naming each task the call started and its
recorded status. Nothing is run again. Each restore is reported
(``context_restored_lost_calls``) on the log and the semantic trace.

A start recorded before its call named the model call has no link to the context and
is left out; the turn's transcript still lists it
(:mod:`~clio_agent.gact.interrupted_tool_calls`).
"""

from __future__ import annotations

import logging
from typing import Any

__all__ = ["CONTEXT_RESTORED", "restore_lost_calls"]

logger = logging.getLogger(__name__)

#: Typed reason recorded when calls missing from an agent's context were written back.
CONTEXT_RESTORED = "context_restored_lost_calls"


def restore_lost_calls(
    app: Any, history: Any, session_id: str, scope: str, turn_id: str
) -> list[str]:
    """Write the interrupted turn's lost model calls into ``scope`` with an unknown outcome.

    Args:
        app: The application (its canonical log and context plane).
        history: The task history (the tasks each call started; confirmed writes).
        session_id: The assignment's conversation.
        scope: The assignment's context scope (its recovery boundary).
        turn_id: The interrupted turn.

    Returns:
        The model call ids written back, in start order (empty when none was lost).

    Raises:
        ContextReadError: The scope could not be read.
        ContextWriteError: A restored call could not be recorded.
    """
    from clio_agent.arc.history_plane import plane_for
    from clio_agent.gact.agents.context_errors import ContextReadError, ContextWriteError
    from clio_agent.gact.interrupted_tool_calls import _turn_calls
    from clio_agent.gact.transcript_projection import canonical_log_arc

    log, plane = canonical_log_arc(app), plane_for(app)
    if not turn_id or not scope or log is None or plane is None:
        return []
    try:
        # Every status: a call compaction summarized or a rewind removed was recorded.
        segments = list(plane.list_segments(session_id, scope, include_tombstoned=True))
    except Exception as exc:  # noqa: BLE001 - re-raised typed, never swallowed
        raise ContextReadError(scope, exc) from exc
    present = {
        str(seg.content.get("id"))
        for seg in segments
        if seg.kind == "tool_call" and isinstance(seg.content, dict)
    }
    started, _ended = _turn_calls(log, session_id, turn_id)
    lost = [
        (call_id, content.get("payload") or {})
        for call_id, content in started.items()
        if (content.get("payload") or {}).get("context_scope") == scope
        and (content.get("payload") or {}).get("model_call_id")
        and str((content.get("payload") or {})["model_call_id"]) not in present
    ]
    if not lost:
        return []
    step = 1 + max((seg.step for seg in segments if seg.turn_id == turn_id), default=-1)
    restored: list[str] = []
    for call_id, payload in lost:
        model_call = str(payload["model_call_id"])
        rows = _rows(history, session_id, call_id, model_call, payload)
        try:
            history.confirm_write(
                lambda rows=rows, step=step: plane.append_segments(
                    session_id, scope, rows, step=step, turn_id=turn_id
                )
            )
        except Exception as exc:  # noqa: BLE001 - re-raised typed, never swallowed
            raise ContextWriteError(scope, "tool_call", exc) from exc
        restored.append(model_call)
        step += 1
    _report(app, session_id, scope, turn_id, restored)
    return restored


def _rows(
    history: Any, session_id: str, call_id: str, model_call: str, payload: dict[str, Any]
) -> list[tuple[str, dict[str, Any], int]]:
    """The call as the model made it, then its unknown outcome naming what it started."""
    from clio_agent.gact.agents.clio_react_record import _token_estimate
    from clio_agent.gact.agents.context_repair import interrupted_observation

    args = payload.get("args")
    call = {
        "id": model_call,
        "name": str(payload.get("tool") or ""),
        "args": dict(args) if isinstance(args, dict) else {},
    }
    observation = interrupted_observation(
        model_call, _started(history, session_id, call_id, model_call)
    )
    return [
        ("tool_call", call, _token_estimate(call)),
        ("observation", observation, _token_estimate(observation)),
    ]


def _started(history: Any, session_id: str, call_id: str, model_call: str) -> list[Any]:
    """The conversation's tasks the call started: by its observer id, or as a model call."""
    from clio_agent.gact.spawn_invocation import started_by

    own = history.session_handles(session_id)
    rows = (history.task_snapshot(handle) for handle in history.tree_handles(session_id))
    found = [
        row
        for row in rows
        if row is not None
        and (row.owner.session_id == session_id or row.owner.parent_handle in own)
        and (row.invocation_id == call_id or started_by(row.invocation_id, model_call))
    ]
    return sorted(found, key=lambda row: row.created_at)


def _report(app: Any, session_id: str, scope: str, turn_id: str, call_ids: list[str]) -> None:
    """Put the restore on the log and the semantic trace."""
    from clio_agent.gact.runtime.globals import _emit_semantic_event

    logger.warning(
        "agent context restored reason=%s session=%s scope=%s turn=%s calls=%s",
        CONTEXT_RESTORED,
        session_id,
        scope,
        turn_id,
        ",".join(call_ids),
    )
    _emit_semantic_event(
        app,
        session_id,
        "context.repaired",
        turn_id=turn_id,
        status="repaired",
        summary=f"{len(call_ids)} tool call(s) cut off before their step was recorded restored as outcome unknown",
        payload={"reason": CONTEXT_RESTORED, "scope": scope, "call_ids": call_ids},
    )
