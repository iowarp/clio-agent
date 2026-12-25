import json
import os
import secrets
from pathlib import Path

import pytest
from clio_agent.arc import ARCMemory
from clio_agent.arc.task_types import BackendReference, TaskOwner, TaskSnapshot, TaskSubscription
from clio_agent.client import ClioClient, ClioOptions
from clio_agent.client.inprocess import StreamingASGITransport
from clio_agent.gact.app import build_app
from clio_agent.gact.session_mail import SessionMail
from clio_agent.gact.task_access import TaskCaller
from clio_agent.gact.task_publication import publish_task_notice
from clio_agent.gact.types import Message, Part


@pytest.mark.timeout(240)
def test_retained_sdk(tmp_path):
    arc = ARCMemory(data_dir=str(tmp_path / "arc"))
    app = build_app(sessions_path=tmp_path / "sessions.json", arc=arc)
    with ClioClient(ClioOptions(url="http://127.0.0.1"), transport=StreamingASGITransport(app, lifespan_timeout_s=120)) as client:
        sessions = app.state.sessions
        history = app.state.task_history
        human = app.state.human_principal
        root = sessions.create(workspace_id="ws_real_store", title="Parent")
        child = sessions.create(workspace_id="ws_real_store", title="Kept", parent_session_id=root.id)
        retained = "kept-" + secrets.token_hex(12)
        discarded = "removed-" + secrets.token_hex(12)
        calls = [
            dict(call_id=i, name="read_file", ok=False, outcome="denied", error=error)
            for i, error in [("call_ret_1",retained),("call_disc_1",discarded),("call_disc_2",retained)]
        ]
        when = "2026-07-15T10:43:01+00:00"
        for handle, sid, parent in [("root_parent",root.id,None),("retained_child",child.id,"root_parent")]:
            history.record_snapshot(TaskSnapshot(
                handle=handle, kind="Subagent" if parent else "Session",
                owner=TaskOwner(human_id=human,session_id=sid,assignment_id=handle,parent_handle=parent),
                label=handle, invocation_id="spawn_kept" if parent else "", tool="spawn_agent_task" if parent else "",
                created_at=when,updated_at=when,terminal_at=when,
                backend=BackendReference(owner="conversation",server="clio",session=sid,task_id=handle),
                raw_status="completed",status="completed",activity="stopped",
                result=history.write_content(sid,{"answer":"kept answer","tools_called":calls}) if parent else None,
            ), observation_id="obs_"+handle)
        task=history.task_snapshot("retained_child")
        caller=TaskCaller(root.id,human)
        history.record_subscription(TaskSubscription(handle=task.handle,recipient_session=root.id,recipient_human=human,enabled=True,updated_at=when))
        publish_task_notice(history,task)
        mailbox=SessionMail(history,lambda sid,item:item.handle==task.handle,app=app)

        def sample():
            waited=client.tasks.wait(root.id,[task.handle],timeout=5)
            assert not waited.timed_out and len(waited.outcomes)==1
            return {
                "sdk_result":client.tasks.result(root.id,task.handle),
                "session_result":client.sessions.task_result(root.id,task.handle),
                "sdk_wait":waited.model_dump(mode="json"),
                "sdk_summary":client.tasks.observe(root.id,task.handle,view="summary"),
                "notice":"\n".join(str(body) for src,body in mailbox.stage(caller).injections if src=="task_result"),
                "selection":app.state.task_operations.result(caller,task.handle,select=["/tools_called"]),
            }
        before=sample()
        missing=[name for name,row in before.items() if discarded not in json.dumps(row) or retained not in json.dumps(row)]
        assert not missing, missing
        print("Positive control: both denial markers visible",list(before))
        app.state.messages[child.id]=[
            Message(id="msg_u1",session_id=child.id,turn_id="msg_u1",role="user",created_at=when,updated_at=when,parts=[Part(type="text",text="retained")])
        ]
        record={"occurred_at":when,"target_message_id":"msg_u1","restored_message_count":1,
                "deleted_message_ids":["msg_removed"],"deleted_turn_ids":["msg_removed"],
                "deleted_call_ids":["call_disc_1","call_disc_2"],"deleted_task_handles":[]}
        sessions.update(child.id,metadata_patch={"last_rollback":record,"rollback_history":[record]})
        after=sample()
        assert history.read_content(task.result)["tools_called"]==calls
        assert all(retained in json.dumps(row) for row in after.values())
        leaked=[key for key,value in after.items() if any(x in json.dumps(value) for x in [discarded,"call_disc_1","call_disc_2"])]
        evidence={"both_before":list(before),"retained_after":list(after),"audit_original_count":len(calls),"discarded_after":leaked}
        print("SDK RECEIPT",evidence)
        (Path(os.environ["CLIO_E2E_PROOF_OUT"])/"sdk.json").write_text(json.dumps(evidence))
        if os.environ.get("EXPECTED_BASELINE")=="1":
            assert leaked==["sdk_result","session_result","sdk_wait","selection"]
            return
        assert not leaked
        for row in [after["sdk_result"],after["session_result"],after["sdk_wait"]["outcomes"][0]]:
            assert row["result"]["tools_called"]==calls[:1]
            assert row["result"]["answer"]=="kept answer"
        assert '"count": 1' in after["notice"]
