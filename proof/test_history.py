"""Installed Windows Chrome with real open and already-finished work."""
import os
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import MODEL_ID, tool_turn, wait_for
from playwright.sync_api import expect
from test_activity import capture, page, record, send
from test_external_agent import weather, weather_server

CASE = os.environ["CASE"]
MODEL = f"lm_studio/{MODEL_ID}"


def complete_newer(client):
    sessions = set()
    for batch in range(9):
        for i in range(4):
            name = f"Station log {4 * batch + i:02}"
            sid = client.sessions.create(title=name, model=MODEL, approval_mode="bypass").id
            sessions.add(sid)
            client.messages.post(sid, name)
        def settled():
            tasks = [t for t in client.tasks.query(kind="Session") if t.session_id in sessions]
            return len(tasks) == len(sessions) and all(t.ended for t in tasks)
        wait_for(settled, 90, "four real newer sessions to finish")
        record("batch", count=len(sessions))
    return sessions


@pytest.mark.timeout(960)
def test_history(weather_server, weather, page):
    server = weather_server
    server.model.play(tool_turn("rain forecast", "spawn_agent_task",
        {"agent":"weather","task":"Get the rain forecast."},say="Checking the weather.",then="Request sent."),
        default={"text":"Recorded."})
    with server.client() as client:
        parent = client.sessions.create(model=MODEL, approval_mode="bypass").id
        httpx.patch(server.url+f"/v1/sessions/{parent}/agent",headers=server._headers(),
            json={"add":["delegation","station-forecast"]},timeout=30).raise_for_status()
        client.messages.post(parent,"Get a rain forecast.")
        task, = wait_for(lambda:server.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"],60,"spawn")
        child, handle = task["child_session_id"], task["task_id"]
        wait_for(lambda: any("Which city?" in m.text() for m in client.messages.list(child))
            and client.sessions.get(child).status=="idle" and client.sessions.get(parent).status=="idle",60,"idle")
        (remote, context), = weather.tasks.items()
    server.stop()
    server.start()
    route = f"/workspaces/ws_default/sessions/{child}"
    activity = server.url + "/activity"
    with server.client() as client:
        other = client.sessions.create(model=MODEL, approval_mode="bypass").id
        with httpx.Client(base_url=server.url,headers=server._headers(),timeout=30) as api:
            for i in range(201):
                api.post(f"/v1/sessions/{other}/questions",json={"prompt":f"Select station {i}"}).raise_for_status()
        newer = complete_newer(client) if CASE=="finished" else set()
        ordered = client.tasks.query(active=True,newest_first=True)
        position = [t.handle for t in ordered].index(handle)+1
        record("backlog",case=CASE,position=position,total=len(ordered),handle=handle,child=child,newer=len(newer))
        assert position==203 and ordered[position-1].activity=="waiting_for_input"
        assert client.tasks.result(parent,handle)["pending"]
        pages = []
        def watch(response):
            url = urlsplit(response.url)
            if url.path=="/v1/tasks/query" and response.status==200:
                q = parse_qs(url.query)
                pages.append((q.get("order")==["finished"],bool(q.get("cursor")),response))
        page.on("response",watch)
        def history_pages():
            data=[]
            for finished,cursor,response in list(pages):
                if not finished:
                    continue
                body = response.json()
                assert all(t["terminal_at"] for t in body["tasks"])
                hits = [t["status"] for t in body["tasks"] if t["handle"]==handle]
                data.append([cursor,len(body["tasks"]),hits,bool(body.get("cursor"))])
            return data
        needs = page.get_by_role("region",name="Needs you")
        answer = needs.locator(f'a[href="{route}"]').filter(has_text="Answer")
        recent = page.get_by_role("region",name="Recent finished and failed")
        disclosure = recent.get_by_role("button",name="Recent finished and failed",exact=False).first
        more = recent.get_by_role("button",name="Load more tasks",exact=True)
        sizes = ((390,844),(1440,900))
        for width,height in sizes:
            page.set_viewport_size({"width":width,"height":height})
            page.goto(activity,wait_until="domcontentloaded")
            for n in range(2):
                if n:
                    page.reload(wait_until="domcontentloaded")
                expect(answer).to_have_count(1)
                expect(answer).to_be_visible()
                answer.scroll_into_view_if_needed()
                row = answer.locator('xpath=ancestor::div[@role="button"][1]')
                expect(row).to_contain_text("Waiting for you")
                label = row.locator("span.truncate").first.inner_text()
                record("waiting",width=width,reload=n,row=row.inner_text(),href=answer.get_attribute("href"))
                capture(page,f"waiting-{width}-{n}")
        rows = recent.locator('div[role="button"]')
        settled = rows.filter(has=page.get_by_text(label,exact=True))
        def expand():
            expect(disclosure).to_be_visible()
            if disclosure.get_attribute("aria-expanded")=="false":
                disclosure.click()
        def inspect(name,live=False):
            expect(needs.get_by_role("link",name="Answer",exact=True)).to_have_count(201)
            expect(answer).to_have_count(0)
            expand()
            expect(settled).to_have_count(1)
            record("initial Recent",view=name,rows=rows.count(),found=settled.count(),more=more.count(),
                   first=rows.first.inner_text(),pages=history_pages())
            expect(settled).to_contain_text("Completed")
            settled.scroll_into_view_if_needed()
            capture(page,f"{name}-completed")
            index=settled.evaluate("(node)=>Array.from(node.closest('section').querySelectorAll('div[role=button]')).indexOf(node)+1")
            record("completed Recent",view=name,load_more=False,position=index,rows=rows.count(),
                   row=settled.inner_text(),pages=history_pages())
            assert any(not p[0] and "completed" in p[2] for p in history_pages())
            if not live:
                assert index==2
        # Keep Activity open and submit in a second real tab to observe live transition.
        pages.clear()
        tab = page.context.new_page()
        try:
            tab.goto(server.url+route,wait_until="domcontentloaded")
            expect(tab.get_by_text("Which city?",exact=False).first).to_be_visible()
            send(tab,server,child,"Oslo")
            expect(tab.get_by_text(weather.forecast,exact=False).first).to_be_visible()
            capture(tab,"forecast")
        finally:
            tab.close()
        page.bring_to_front()
        wait_for(lambda:not client.tasks.query(parent,active=True) and client.sessions.get(parent).status=="idle"
                 and client.sessions.get(child).status=="idle",90,"quiescence")
        full = client.tasks.query(newest_first=True)
        terminal, = [t for t in full if t.handle==handle]
        earlier=[t for t in full if t.session_id in newer and t.kind=="Session" and t.status=="completed"
                 and datetime.fromisoformat(terminal.created_at)<datetime.fromisoformat(t.created_at)
                 and datetime.fromisoformat(t.terminal_at)<datetime.fromisoformat(terminal.terminal_at)]
        by_end=sorted([t for t in full if t.ended],key=lambda t:(datetime.fromisoformat(t.terminal_at),t.handle),reverse=True)
        first = client.tasks.query(order="finished",limit=2)
        assert [t.handle for t in first]==[t.handle for t in by_end[:2]]
        assert first[1].handle==handle
        paged=[]
        cursor=None
        with httpx.Client(base_url=server.url,headers=server._headers(),timeout=30) as api:
            while True:
                params={"order":"finished","limit":7}
                if cursor:
                    params["cursor"]=cursor
                body=api.get("/v1/tasks/query",params=params).raise_for_status().json()
                assert body["total"]==len(by_end) and len(body["tasks"])<=7
                paged.extend(t["handle"] for t in body["tasks"])
                cursor=body.get("cursor")
                assert len(paged)<=len(by_end)
                if not cursor:
                    break
        assert paged==[t.handle for t in by_end]
        record("finished cursor",verified=len(paged),position=paged.index(handle)+1)
        record("SDK history",created_position=full.index(terminal)+1,terminal_position=by_end.index(terminal)+1,
               created=terminal.created_at,ended=terminal.terminal_at,status=terminal.status,
               earlier=len(earlier),last_earlier=max((t.terminal_at for t in earlier),default=None))
        assert len(earlier)==len(newer) and terminal.status=="completed"
        assert CASE!="finished" or len(earlier)>30
        assert len(weather.messages)==2 and not weather.tasks
        assert weather.messages[-1]["taskId"]==remote and weather.messages[-1]["contextId"]==context
        assert sum(weather.forecast in m.text() for m in client.messages.list(child) if m.role=="assistant")==1
        assert weather.forecast in str(client.tasks.result(parent,handle)["result"])
        inspect("live-1440",True)
        for width,height in sizes:
            page.set_viewport_size({"width":width,"height":height})
            for n in range(2):
                if not n:
                    page.goto("about:blank")
                pages.clear()
                if n:
                    page.reload(wait_until="domcontentloaded")
                else:
                    page.goto(activity,wait_until="domcontentloaded")
                inspect(f"{'reload' if n else 'cold'}-{width}")

