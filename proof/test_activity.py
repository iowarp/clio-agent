"""Disposable integration driver. No browser responses are mocked."""
import json
import os
import re
import sys
from pathlib import Path

import clio
import clio_agent
import httpx
import pytest
from conftest import MODEL_ID, tool_turn, wait_for
from playwright.sync_api import expect, sync_playwright
from test_external_agent import weather, weather_server

OUT=Path("activity-evidence")
OUT.mkdir(exist_ok=True)
expect.set_options(timeout=30000)

def record(name,**data):
    print("ACTIVITY",name,json.dumps(data),flush=True)
    with (OUT/"receipt.jsonl").open("a") as f:
        print(json.dumps({"phase":name,**data}),file=f)

def capture(page,name):
    page.screenshot(path=OUT/f"{name}.png",animations="disabled")

@pytest.fixture
def page(request):
    for package in (clio,clio_agent):
        assert Path(package.__file__).resolve().is_relative_to(Path(sys.prefix))
    record("installed",agent=clio_agent.__file__,sdk=clio.__file__)
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome",chromium_sandbox=True)
        context=browser.new_context(viewport={"width":1440,"height":900},locale="en-US")
        p=context.new_page()
        p.set_default_timeout(30000)
        p.add_init_script("if (location.protocol === 'http:') localStorage.setItem('clio.recent-connections',JSON.stringify([{endpoint:location.origin,label:'CLIO'}]));")
        p.on("pageerror",lambda err: print("PAGE ERROR",str(err)[:220]))
        try:
            yield p
        finally:
            print("VISIBLE",p.locator("body").inner_text()[:1900])
            capture(p,request.node.name)
            browser.close()

def send(page,server,sid,text):
    composer=page.locator('[data-slot="clio-composer"] textarea:visible, [data-slot="clio-composer"] [contenteditable="true"]:visible').first
    composer.click()
    page.keyboard.type(text)
    with page.expect_request(lambda r: r.method=="POST" and r.url.endswith(f"/sessions/{sid}/messages")):
        page.keyboard.press("Enter")

@pytest.mark.timeout(480)
def test_activity(weather_server,weather,page):
    server=weather_server
    server.model.play(tool_turn("rain forecast","spawn_agent_task",
        {"agent":"weather","task":"Get the rain forecast."},say="Checking the weather.",then="Request sent."))
    with server.client() as client:
        parent=client.sessions.create(model=f"lm_studio/{MODEL_ID}",approval_mode="bypass").id
        httpx.patch(server.url+f"/v1/sessions/{parent}/agent",headers=server._headers(),
            json={"add":["delegation","station-forecast"]},timeout=30).raise_for_status()
        client.messages.post(parent,"Get a rain forecast.")
        task,=wait_for(lambda:server.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"],60,"spawn")
        child,handle=task["child_session_id"],task["task_id"]
        wait_for(lambda: any("Which city?" in m.text() for m in client.messages.list(child))
            and client.sessions.get(child).status=="idle" and client.sessions.get(parent).status=="idle",60,"idle parent, pending child")
        (remote,context),=weather.tasks.items()
        record("waiting before restart",parent=parent,child=child,handle=handle,remote=remote,context=context)
    server.stop()
    server.start()
    route=f"/workspaces/ws_default/sessions/{child}"
    activity=server.url+"/activity"
    with server.client() as client:
        current,=client.tasks.query(parent,kind="Subagent",active=True)
        assert current.handle==handle and current.activity=="waiting_for_input"
        assert client.tasks.result(parent,handle)["pending"]
        assert client.sessions.get(parent).status=="idle"
        binding=client.sessions.get(child).metadata["external_agent"]
        assert binding["a2a_active_task_id"]==remote and binding["a2a_context_id"]==context
        record("restored",activity=current.activity,status=current.status,label=current.label)
        answer=page.get_by_role("region",name="Needs you").get_by_role("link",name="Answer",exact=True)
        messages=page.get_by_text("Which city?",exact=False).first
        for width,height in ((390,844),(1440,900)):
            page.set_viewport_size({"width":width,"height":height})
            page.goto(activity,wait_until="domcontentloaded")
            for n in range(2):
                if n:
                    page.reload(wait_until="domcontentloaded")
                expect(answer).to_have_count(1)
                expect(answer).to_be_visible()
                expect(answer).to_have_attribute("href",route)
                row=answer.locator('xpath=ancestor::div[@role="button"][1]')
                expect(row).to_contain_text("Waiting for you")
                label=row.locator('span.truncate').first.inner_text()
                record("Needs you",width=width,reloaded=bool(n),row=row.inner_text(),href=answer.get_attribute("href"))
                capture(page,f"waiting-{width}-{n}")
            answer.click()
            page.wait_for_url(server.url+route)
            expect(messages).to_be_visible()
            capture(page,f"answer-{width}")
            assert client.tasks.result(parent,handle)["pending"]
        send(page,server,child,"Oslo")
        expect(page.get_by_text(weather.forecast,exact=False).first).to_be_visible()
        wait_for(lambda:server.get(f"/v1/agent-tasks/{handle}")["status"]=="completed",60,"same task complete")
        capture(page,"resolved")
        page.reload(wait_until="domcontentloaded")
        expect(page.get_by_text(weather.forecast,exact=False).first).to_be_visible()
        capture(page,"resolved-reload")
        recent=page.get_by_role("region",name="Recent finished and failed")
        page.goto(activity,wait_until="domcontentloaded")
        for width,height in ((1440,900),(390,844)):
            page.set_viewport_size({"width":width,"height":height})
            page.reload(wait_until="domcontentloaded")
            recent.get_by_role("button",name="Recent finished and failed",exact=False).first.click()
            settled=recent.locator('div[role="button"]').filter(has=page.get_by_text(label,exact=True))
            expect(settled).to_have_count(1)
            expect(settled).to_contain_text("Completed")
            expect(answer).to_have_count(0)
            record("settled through reload",width=width,row=settled.inner_text())
            capture(page,f"activity-finished-{width}")
        result=client.tasks.result(parent,handle)
        assert result["status"]=="completed" and not result["pending"] and weather.forecast in json.dumps(result)
        assert not client.tasks.query(parent,kind="Subagent",active=True)
        assert len(weather.messages)==2 and not weather.tasks
        assert weather.messages[-1]["taskId"]==remote and weather.messages[-1]["contextId"]==context
        assert sum(weather.forecast in m.text() for m in client.messages.list(child) if m.role=="assistant")==1
        record("A2A single settlement",handle=handle,status=result["status"],remote=remote,context=context,submissions=len(weather.messages))

@pytest.mark.timeout(300)
def test_edit_heading(clio,page,tmp_path):
    root=tmp_path/"notes"
    ns=root/"ai.iowarp.clio"
    (ns/"peers").mkdir(parents=True)
    (ns/"plugin.py").write_text("from clio import Plugin\nplugin = Plugin('notes')\n")
    (ns/"peers"/"notes.py").write_text("from clio import AcpExternalAgent\nclass Notes(AcpExternalAgent):\n    id = 'notes'\n"
        f"    command = {sys.executable!r}\n    args = ('-I', '-B', {str(Path(__file__).with_name('edit.py'))!r})\n")
    (root/"plugin.json").write_text(json.dumps({"$schema":"https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name":"notes","version":"1.0.0","description":"Notes peer"}))
    key=clio.post("/v1/plugins/marketplaces",{"source":str(root)})["marketplace"]
    assert "notes" in clio.post(f"/v1/plugins/marketplaces/{key}/trust")["plugins"]
    sid=clio.post("/v1/external-agents/notes/sessions",{"workspace_id":"ws_default"})["session"]["id"]
    route=f"/workspaces/ws_default/sessions/{sid}"
    title=page.locator('[data-interaction-kind="permission"] [data-slot="pending-interaction-title"]')
    with clio.client() as client:
        for action,expected,width in [("Decline","Kept the original notes.",1440),("Approve once","Approved the edit.",390)]:
            label=f"Edit notes {width}"
            page.set_viewport_size({"width":width,"height":900 if width==1440 else 844})
            client.messages.post(sid,label)
            wait_for(lambda:client.permissions.list(session_id=sid,status="pending").permissions,60,"one pending")
            def states():
                return [s["state"] for s in clio.get("/v1/activity")["active_sessions"] if s["session_id"]==sid]
            task,=[t for t in client.tasks.query(active=True) if t.session_id==sid and t.kind=="Session"]
            pending,=clio.get(f"/v1/permissions?session_id={sid}&status=pending")["permissions"]
            record("approval projection",action=action,sid=sid,status=task.status,activity=task.activity,
                   handle=task.handle,assignment=pending.get("assignment_id"),states=states())
            assert task.handle==pending.get("assignment_id") and task.activity=="waiting_permission"
            assert states()==["waiting_permission"]
            assert clio.get(f"/v1/agent-tasks/{task.handle}")["live_state"]=="waiting_permission"
            assert [t.handle for t in client.tasks.query(sid) if t.activity=="waiting_permission"]==[task.handle]
            page.goto(clio.url+"/activity",wait_until="domcontentloaded")
            review=page.get_by_role("region",name="Needs you").get_by_role("link",name="Review",exact=True)
            running=page.get_by_role("region",name="Running now")
            for n in range(2):
                if n:
                    page.reload(wait_until="domcontentloaded")
                expect(review).to_have_count(1)
                expect(review).to_be_visible()
                expect(review).to_have_attribute("href",route)
                expect(page.get_by_role("link",name="Answer",exact=True)).to_have_count(0)
                expect(running.get_by_role("button",name="Stop",exact=True)).to_have_count(0)
                expect(running).not_to_contain_text(label)
                record("needs review",width=width,reload=bool(n),body=page.get_by_role("region",name="Needs you").inner_text(),href=review.get_attribute("href"))
            capture(page,f"review-{width}")
            review.click()
            page.wait_for_url(clio.url+route)
            expect(title).to_have_text("Edit file")
            page.reload(wait_until="domcontentloaded")
            expect(title).to_have_text("Edit file")
            card,=clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
            call=card["payload"]["tool_call"]
            assert call["tool_name"]=="external_edit" and call["input"]["path"].endswith("notes.txt")
            capture(page,f"permission-{width}")
            button=page.get_by_role("button",name=re.compile("^Decline$" if width==1440 else "^(Approve|Allow)( once)?$",re.I))
            record("permission decision",choice=button.inner_text())
            button.click()
            expect(page.get_by_text(expected,exact=False).first).to_be_visible()
            wait_for(lambda:client.sessions.get(sid).status=="idle",60,"idle")
            page.reload(wait_until="domcontentloaded")
            expect(page.get_by_text(expected,exact=False).first).to_be_visible()
            expect(title).to_have_count(0)
            capture(page,f"decision-{width}")
            assert not client.permissions.list(session_id=sid,status="pending").permissions
            assert not (clio.workspace/"notes.txt").exists()
            assert not states() and not client.tasks.query(sid,kind="Session",active=True)
            settled,=[t for t in client.tasks.query(sid) if t.handle==task.handle]
            assert settled.activity!="waiting_permission" and settled.ended
            page.goto(clio.url+"/activity",wait_until="domcontentloaded")
            recent=page.get_by_role("region",name="Recent finished and failed")
            for n in range(2):
                if n:
                    page.reload(wait_until="domcontentloaded")
                expect(recent).to_be_visible()
                expect(review).to_have_count(0)
            recent.get_by_role("button",name="Recent finished and failed",exact=False).first.click()
            expect(recent).to_contain_text("Completed")
            capture(page,f"cleared-{width}")
            record("cleared",action=action,width=width,handle=settled.handle,status=settled.status,
                   activity=settled.activity,reply=expected,history=recent.inner_text())



