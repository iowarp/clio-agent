"""Installed parent tools, with real authenticated A2A, browser navigation and restart."""
import json
import httpx
import pytest
from conftest import MODEL_ID, scripted, tool_parts, tool_turn, wait_for
from playwright.sync_api import expect
from test_activity import capture, page, record, send
from test_external_agent import weather, weather_server


@pytest.mark.timeout(540)
def test_controls(weather_server, weather, page, monkeypatch):
    server = weather_server
    wire={}
    original=scripted.Handler._complete
    def capture_request(self,body):
        for row in scripted.Conversation(body).tool_outcomes:
            key=row["tool_call_id"]
            if key not in wire:
                wire[key]=row
                print("WIRE",row["name"],key,row["call_ref"],row["text"][:180],
                      "forecast",weather.forecast in row["text"],"question","Which city?" in row["text"],
                      "waiting","waiting_for_input" in row["text"],flush=True)
        return original(self,body)
    monkeypatch.setattr(scripted.Handler,"_complete",capture_request)

    def begin(client, tool, args):
        prompt = "Run the station step " + tool
        server.model.play(tool_turn(prompt, tool, args, say="Checking.", then="Received "+tool+": {{tool_result}}"),
                          default={"text":"Notification acknowledged."})
        before = len(server.model.requests())
        client.messages.post(parent, prompt)
        wait_for(lambda: any(c["name"].endswith(tool)
                            for r in server.model.requests()[before:] for c in r["calls"]),
                 35, "actual model call " + tool)

    def finish(client, tool):
        def received():
            return [p for p in tool_parts(client.messages.list(parent), tool) if p.type=="tool_result"]
        part, = wait_for(received, 45, "tool result " + tool)
        wait_for(lambda: client.sessions.get(parent).status=="idle", 30, "idle after " + tool)
        response=server.get(f"/v1/sessions/{parent}/tools?ids={part.call_id}")
        assert not response["missing"]
        body,=response["tools"]
        assert body["id"]==part.call_id
        assert body["session_id"]==parent and body["name"]==tool and body["state"]=="succeeded"
        text=json.dumps(body["output"])
        ref=f"call:{parent}/{part.call_id}"
        row,=[r for r in wire.values() if r["call_ref"]==ref and r["name"]==tool]
        message=row["text"]
        marker={"spawn_agent_task":child, "query_tasks":"waiting_for_input",
                "observe_tasks":"Which city?", "wait_tasks":weather.forecast,
                "get_task_result":weather.forecast}[tool]
        answers=[m.text() for m in client.messages.list(parent) if m.role=="assistant" and "Received "+tool+":" in m.text()]
        record("parent tool",tool=tool,call=part.call_id,error=part.is_error,ref=ref,
               provider_call=row["tool_call_id"],marker=marker,stored=marker in text,
               received=marker in message,stored_handle=handle in text,received_handle=handle in message,
               echoed=any(marker in s for s in answers))
        assert not part.is_error and handle in text and handle in message
        assert marker in text and marker in message
        return text

    with server.client() as client:
        parent=client.sessions.create(model=f"lm_studio/{MODEL_ID}",approval_mode="bypass").id
        httpx.patch(server.url+f"/v1/sessions/{parent}/agent",headers=server._headers(),
                    json={"add":["delegation","station-forecast"]},timeout=30).raise_for_status()
        begin(client,"spawn_agent_task",{"agent":"weather","task":"Get the rain forecast."})
        task,=wait_for(lambda:server.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"],60,"spawn")
        child,handle=task["child_session_id"],task["task_id"]
        finish(client,"spawn_agent_task")
        wait_for(lambda: any("Which city?" in m.text() for m in client.messages.list(child))
                 and client.sessions.get(child).status=="idle",60,"input required")
        (remote,context),=weather.tasks.items()
    server.stop()
    server.start()
    with server.client() as client:
        begin(client,"query_tasks",{"handle":handle})
        assert "waiting_for_input" in finish(client,"query_tasks")
        begin(client,"observe_tasks",{"tasks":[handle],"view":"transcript"})
        assert "Which city?" in finish(client,"observe_tasks")
        begin(client,"wait_tasks",{"tasks":[handle],"interrupt_on_mail":False})
        def waiting():
            parts=tool_parts(client.messages.list(parent),"wait_tasks")
            assert not any(p.type=="tool_result" for p in parts)
            return any(p.type=="tool_call" for p in parts)
        wait_for(waiting,25,"active wait tool")
        page.goto(server.url+"/workspaces/ws_default/sessions/"+child,wait_until="domcontentloaded")
        expect(page.get_by_text("Which city?",exact=False).first).to_be_visible()
        capture(page,"child-question")
        assert client.tasks.result(parent,handle)["pending"] and waiting()
        record("waiting in Chrome",parent=parent,child=child,handle=handle)
        send(page,server,child,"Oslo")
        expect(page.get_by_text(weather.forecast,exact=False).first).to_be_visible()
        waited=finish(client,"wait_tasks")
        begin(client,"get_task_result",{"handle":handle})
        collected=finish(client,"get_task_result")
        assert weather.forecast in waited and weather.forecast in collected
        report=client.tasks.result(parent,handle)
        assert not report["pending"] and weather.forecast in json.dumps(report["result"])
        assert weather.messages[-1]["taskId"]==remote and weather.messages[-1]["contextId"]==context
        assert len(weather.messages)==2 and not weather.tasks
        page.goto(server.url+"/workspaces/ws_default/sessions/"+parent,wait_until="domcontentloaded")
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_text(weather.forecast,exact=False).first).to_be_visible()
        expect(page.get_by_text("Received get_task_result:",exact=False).first).to_be_visible()
        capture(page,"parent-report")
        assert not client.tasks.query(parent,active=True)
        record("parent settled",handle=handle,status=report["status"],forecast=weather.forecast)
