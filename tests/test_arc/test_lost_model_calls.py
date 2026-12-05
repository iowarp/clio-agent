"""A model call a restart cut off before its step was recorded is restored to the context.

A step records its calls with their results when the step ends, so a process killed
while a call runs leaves the call out of the agent's context entirely. In the
2026-11-29 restart runs the step's write had completed at the gateway, the task record
said ``completed``, and the model, seeing no call, wrote the file again. Recovery now
writes each such call back into the assignment's scope with an unknown outcome that
names the task it started, before the recovery turn folds the scope.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.arc.memory import ARCMemory
from clio_agent.arc.task_types import AssignmentDetails, ContextBoundary, RecipientInput
from clio_agent.gact import context as gact_context
from clio_agent.gact import lost_model_calls
from clio_agent.gact.agents.clio_react_record import fold_steps
from clio_agent.gact.agents.context_repair import OUTCOME_UNCERTAIN
from clio_agent.gact.artifacts.observer_bridge import MODEL_CALL_SLOT
from clio_agent.gact.native_work import now
from clio_agent.gact.question_events import QuestionEvents
from clio_agent.gact.semantic_events import SemanticEvent
from clio_agent.gact.tool_call_nesting import PARENT_CALL_ID, started_call_fields
from tests.test_arc.test_conversation_owner_contracts import create_environment

_TURN = "msg_user_cut"


def _started(arc: ARCMemory, sid: str, call_id: str, **links: str) -> None:
    payload: dict[str, Any] = {
        "call_id": call_id,
        "tool": "fs_write_file",
        "args": {"path": f"/work/{call_id}.txt", "content": "once\n"},
        "started_at": "2026-11-29T16:48:59+00:00",
        **links,
    }
    arc.record_semantic_event(
        SemanticEvent(
            event_type="tool.call.started",
            session_id=sid,
            turn_id=_TURN,
            trace_id="trace",
            span_id=f"{call_id}-started",
            status="running",
            subject={"call_id": call_id},
            actor={"tool": "fs_write_file"},
            payload=payload,
        )
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["Session", "Subagent"])
async def test_recovery_writes_the_cut_off_call_back_with_an_unknown_outcome(
    arc: ARCMemory, tmp_path: Path, kind: str
) -> None:
    """Only the model's own call, in this scope, missing from it, is restored.

    A subagent is stopped, not continued, and still gets its calls back for the message
    that next wakes it.

    SABOTAGE: drop the ``_restore_cut_off_turn`` call in ``conversation_recovery.recover``
    or in ``_stop_interrupted_subagent`` and ``model_lost`` is not in the scope; drop the ``context_scope`` check and
    ``model_other`` is written into the wrong agent's context; drop the ``present``
    check and ``model_kept`` is written a second time; read only the live segments and
    ``model_compacted``, which compaction summarized, is written back as unknown.
    """
    app, owner, root = await create_environment(arc, tmp_path)
    history, sid = owner.history, root.owner.session_id
    assignment = root
    if kind == "Subagent":
        handle = "task_child"
        assignment = root.model_copy(
            update={
                "handle": handle,
                "kind": kind,
                "invocation_id": "spawn-child",
                "owner": root.owner.model_copy(update={"assignment_id": handle}),
            }
        )

    def interrupted() -> None:
        arc.append_segment(sid, "main", "user", {"text": "Write the marker once"}, turn_id=_TURN)
        arc.append_segment(
            sid, "main", "thought", {"text": "", "thinking": []}, step=0, turn_id=_TURN
        )
        arc.append_segment(
            sid,
            "main",
            "tool_call",
            {"id": "model_kept", "name": "fs_list_directory", "args": {"path": "/work"}},
            step=0,
            turn_id=_TURN,
        )
        arc.append_segment(
            sid,
            "main",
            "observation",
            {"call_id": "model_kept", "text": "[]", "is_error": False},
            step=0,
            turn_id=_TURN,
        )
        compacted = [
            arc.append_segment(sid, "main", kind, content, step=1, turn_id=_TURN).id
            for kind, content in (
                ("thought", {"text": "", "thinking": []}),
                ("tool_call", {"id": "model_compacted", "name": "fs_read_file", "args": {}}),
                ("observation", {"call_id": "model_compacted", "text": "x", "is_error": False}),
            )
        ]
        arc.summarize_segments(sid, "main", compacted, {"text": "Read the file: x."})
        _started(arc, sid, "obs_kept", model_call_id="model_kept", context_scope="main")
        _started(arc, sid, "obs_compacted", model_call_id="model_compacted", context_scope="main")
        _started(arc, sid, "obs_lost", model_call_id="model_lost", context_scope="main")
        _started(arc, sid, "obs_other", model_call_id="model_other", context_scope="helper")
        _started(arc, sid, "obs_unlinked")  # recorded before calls named their model call
        _started(arc, sid, "obs_child", parent_call_id="obs_lost")
        boundary = ContextBoundary(session_id=sid, scope="main", logical_time=0)
        details = history.write_content(
            sid, AssignmentDetails(context=boundary).model_dump(mode="json")
        )
        history.record_input(
            RecipientInput(
                id="input-cut",
                session_id=sid,
                assignment_id=assignment.handle,
                iteration_id=f"{_TURN}:span:0",
                turn_id=_TURN,
                boundary=boundary,
                notification_ids=(_TURN,),
                content=(history.write_content(sid, {"text": "Write the marker once"}),),
                committed_at=now(),
            )
        )
        history.record_snapshot(
            assignment.model_copy(update={"activity": "busy", "details": details}),
            observation_id="interrupted-model-segment",
        )

    await history.io.run(interrupted)
    app.state.question_events = QuestionEvents(app)
    owner.runner.close_admission()
    owner.start()
    owner._restoring = True
    try:
        await owner.restore()
        restored_task = await history.io.run(history.task_snapshot, assignment.handle)
        assert restored_task is not None
        assert restored_task.activity == ("stopped" if kind == "Subagent" else "recovering")
        live = arc.context_view(sid, "main").segments
        calls = [s.content["id"] for s in live if s.kind == "tool_call"]
        assert calls == ["model_kept", "model_lost"]
        restored = next(
            s for s in live if s.kind == "observation" and s.content["call_id"] == "model_lost"
        )
        assert restored.turn_id == _TURN, "recorded in the cut-off turn (a rewind takes it)"
        body = json.loads(restored.content["text"])
        assert body["error"] == OUTCOME_UNCERTAIN and body["resubmitted"] is False
        call = next(s for s in live if s.kind == "tool_call" and s.content["id"] == "model_lost")
        assert call.content["name"] == "fs_write_file"
        assert call.content["args"]["path"] == "/work/obs_lost.txt"
        assert not [s for s in arc.context_view(sid, "helper").segments if s.kind == "tool_call"]
        fold_steps(live)  # the recovery turn folds this scope
        again = await history.io.run(
            lost_model_calls.restore_lost_calls, app, history, sid, "main", _TURN
        )
        assert again == [], "a restored call is present: a second recovery adds nothing"
    finally:
        await owner.shutdown()
        await owner.recovery.drain()


def test_the_restored_outcome_names_the_task_the_call_started() -> None:
    """A gateway task keeps the observer's call id; a spawned one names the model call.

    SABOTAGE: match only ``started_by`` in ``_started`` and the write's task is not named.
    """
    rows = {
        "task_write": SimpleNamespace(
            handle="task_write",
            kind="MCP",
            label="write_file",
            status="completed",
            invocation_id="obs_lost",
            created_at="2026-11-29T16:48:59.445",
            owner=SimpleNamespace(session_id="s1", parent_handle="task_root"),
        ),
        "task_spawned": SimpleNamespace(
            handle="task_spawned",
            kind="Subagent",
            label="helper",
            status="running",
            invocation_id="obs_x~model_lost:0",
            created_at="2026-11-29T16:49:00",
            owner=SimpleNamespace(session_id="s1", parent_handle="task_root"),
        ),
        "task_other": SimpleNamespace(
            handle="task_other",
            kind="MCP",
            label="read_file",
            status="completed",
            invocation_id="obs_other",
            created_at="2026-11-29T16:48:00",
            owner=SimpleNamespace(session_id="s1", parent_handle="task_root"),
        ),
    }
    history = SimpleNamespace(
        session_handles=lambda sid: {"task_root"},
        tree_handles=lambda sid: set(rows),
        task_snapshot=rows.get,
    )
    found = lost_model_calls._started(history, "s1", "obs_lost", "model_lost")
    assert [row.handle for row in found] == ["task_write", "task_spawned"]
    call, observation = lost_model_calls._rows(
        history, "s1", "obs_lost", "model_lost", {"tool": "fs_write_file", "args": {"path": "/a"}}
    )
    assert call[1] == {"id": "model_lost", "name": "fs_write_file", "args": {"path": "/a"}}
    body = json.loads(observation[1]["text"])
    assert body["started_tasks"][0] == {
        "handle": "task_write",
        "kind": "MCP",
        "label": "write_file",
        "status": "completed",
    }


def test_only_the_model_call_names_itself_and_its_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """A script's inner calls name their parent; a tool's inner calls are not the model's."""
    monkeypatch.setattr(gact_context, "active_react_scope", lambda: "clio-data")
    slot = MODEL_CALL_SLOT.set({"model_call_id": "model_1", "call_id": "obs_1"})
    try:
        assert started_call_fields("obs_1") == {
            "model_call_id": "model_1",
            "context_scope": "clio-data",
        }
        assert started_call_fields("obs_2") == {}
        parent = PARENT_CALL_ID.set("obs_1")
        try:
            assert started_call_fields("obs_1") == {"parent_call_id": "obs_1"}
        finally:
            PARENT_CALL_ID.reset(parent)
    finally:
        MODEL_CALL_SLOT.reset(slot)
    assert started_call_fields("obs_1") == {}
