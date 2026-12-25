"""Place a child release between the waiter's first member read and its interrupt."""

import asyncio
import os
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient

from clio_agent.arc.task_types import AssignmentDetails, BackendReference, TaskOwner, TaskSnapshot
from clio_agent.gact.app import build_app
from clio_agent.gact.child_yield_notice import tell_owner
from clio_agent.gact.native_work import now
from clio_agent.gact.task_access import TaskCaller


@pytest.mark.parametrize("trigger", ["mail_received", "stopped"])
def test_release(tmp_path, monkeypatch, trigger):
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "state"))
    app = build_app(sessions_path=tmp_path / "sessions.json")
    with TestClient(app, base_url="http://127.0.0.1"), ExitStack() as slot:
        sessions, history = app.state.sessions, app.state.task_history
        human = app.state.human_principal
        owner = app.state.conversations
        parent = sessions.create(workspace_id="ws_default", title="Parent")
        child = sessions.create(
            workspace_id="ws_default", title="Child", parent_session_id=parent.id
        )
        for sid in (parent.id, child.id):
            owner.runner.retire_admission(sid)
        slot.enter_context(owner.runner.session_change(child.id))
        calls = [
            {
                "call_id": "kept",
                "name": "read_file",
                "outcome": "denied",
                "ok": False,
                "error": "visible",
            },
            {
                "call_id": "hidden",
                "name": "read_file",
                "outcome": "denied",
                "ok": False,
                "error": "discarded",
            },
        ]
        original = {"answer": "placeholder", "tools_called": calls}
        ref = history.write_content(child.id, original)
        details = AssignmentDetails(last_output=ref, yield_turn_id="segment")
        stamp = now()
        for key, sid, root in (("parent", parent.id, None), ("child", child.id, "parent")):
            task = TaskSnapshot(
                handle=key,
                kind="Subagent" if root else "Session",
                owner=TaskOwner(
                    human_id=human, session_id=sid, assignment_id=key, parent_handle=root
                ),
                label=key,
                invocation_id="spawn" if root else "",
                tool="spawn_agent_task" if root else "",
                created_at=stamp,
                updated_at=stamp,
                backend=BackendReference(
                    owner="conversation", server="clio", session=sid, task_id=key
                ),
                raw_status="active",
                status="active",
                activity="yielded" if root else ("stopping" if trigger == "stopped" else "busy"),
                details=history.write_content(sid, details.model_dump(mode="json"))
                if root
                else None,
            )
            history.record_snapshot(task, observation_id="obs_" + key)
        sessions.update(
            child.id,
            metadata_patch={
                "rollback_history": [
                    {
                        "occurred_at": stamp,
                        "deleted_call_ids": ["hidden"],
                        "deleted_turn_ids": ["removed"],
                    }
                ]
            },
        )
        caller = TaskCaller(parent.id, human)
        fired = []
        inspect_mail = owner.mail.interrupting_input
        cancelling = owner.cancelling

        def publish(recipient):
            assert owner.runner.busy(child.id)
            slot.close()
            assert tell_owner(app, task, "segment") == "published"
            fired.append("mail_received")
            messages = inspect_mail(recipient)
            assert messages, history.pending_mail(parent.id)
            return messages

        def finish(member):
            if member.handle == "parent" and not fired:
                assert owner.runner.busy(child.id)
                slot.close()
                fired.append("stopped")
                end = now()
                cancelled = task.model_copy(
                    update={
                        "status": "cancelled",
                        "activity": "stopped",
                        "updated_at": end,
                        "terminal_at": end,
                        "settlement": "confirmed",
                        "result": history.write_content(child.id, {"status": "cancelled"}),
                    }
                )
                history.record_snapshot(cancelled, observation_id="obs_cancelled")
            return cancelling(member)

        if trigger == "mail_received":
            monkeypatch.setattr(owner.mail, "interrupting_input", publish)
        else:
            monkeypatch.setattr(owner, "cancelling", finish)
        row = asyncio.run(
            app.state.task_operations.wait(
                caller,
                ["child"],
                timeout_s=10,
                interrupt_on_mail=True,
                settle_stopped=True,
                report=True,
            )
        )
        assert fired == [trigger] and row["interrupted"] == trigger and not row["timed_out"]
        assert history.read_content(ref) == original
        print("INTERRUPT", trigger, row, "original calls", len(calls))
        if os.environ["CONTROL"] == "1":
            assert row["unfinished"] == [
                {"handle": "child", "status": "active", "activity": "yielded"}
            ]
            assert not row["outcomes"]
        elif trigger == "stopped":
            assert not row["unfinished"] and row["outcomes"][0]["status"] == "cancelled"
        else:
            (waiting,) = row["unfinished"]
            assert waiting["waiting"] == "awaiting_input"
            report = waiting["last_report"]
            assert report["answer"] == "placeholder"
            assert [call["error"] for call in report["failed_tool_calls"]] == ["visible"]
            assert "discarded" not in str(row)
