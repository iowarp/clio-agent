import asyncio
import contextlib
import json
import socket
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import pytest
from clio_agent.gact import desktop_lifecycle
from clio_agent.gact.infrastructure.operation_events import OperationEventLog

OUT = Path("evidence")
OUT.mkdir(exist_ok=True)


def record(**row):
    print("QUIT", json.dumps(row), flush=True)
    with (OUT / "shutdown.jsonl").open("a") as f:
        print(json.dumps(row), file=f)


async def operation_feed():
    log = OperationEventLog()
    runtime = SimpleNamespace(events=log)
    state = SimpleNamespace(infrastructure_runtime=runtime, uvicorn_server=SimpleNamespace())
    log.publish("fixture", "operation.progress", {"step": 1})
    feed = log.follow("fixture", 0)
    assert (await anext(feed)).id == 1
    waiting = asyncio.create_task(anext(feed, None))
    await asyncio.sleep(0)
    assert not waiting.done()
    try:
        desktop_lifecycle.request_managed_shutdown(SimpleNamespace(state=state), "desktop")
        assert await asyncio.wait_for(waiting, 1) is None
        assert await asyncio.wait_for(anext(log.follow("fixture", 0), None), 1) is None
        record(operation_iterator="pending and late readers closed")
    finally:
        desktop_lifecycle.reset_for_boot()


def live(s):
    result = []
    for pid, born in s._known.items():
        with contextlib.suppress(psutil.NoSuchProcess):
            p = psutil.Process(pid)
            if abs(p.create_time() - born) < 0.01 and p.is_running():
                result.append((pid, p.name()))
    return result


@pytest.mark.timeout(420)
@pytest.mark.parametrize("sample", ["cold", "second", "plain"])
def test_quit(own_clio, sample):
    strict = []
    asyncio.run(operation_feed())
    s = own_clio(extra_env={"CLIO_DESKTOP_MANAGED": "1", "CLIO_SERVE_MANAGED": "0"})
    if sample != "plain":
        s.extra_env["PYTHONPATH"] = str(Path("../driver/proof").resolve())
    sid = None
    for cycle in (1, 2):
        s.start()
        creds = s.runtime / "gact-servers" / f"{s.port}.json"
        assert creds.exists(), creds
        with s.client() as client:
            if sid is None:
                sid = client.sessions.create().id
            else:
                assert client.sessions.get(sid).id == sid
        with httpx.Client(base_url=s.url, headers=s._headers(), timeout=12) as http:
            assert httpx.post(s.url + "/v1/desktop/shutdown").status_code == 401
            with contextlib.ExitStack() as stack:
                readers = []
                for path in ("/v1/events", f"/v1/sessions/{sid}/events"):
                    r = stack.enter_context(http.stream("GET", path, headers={
                        "Accept": "text/event-stream", "Last-Event-ID": "0"}))
                    r.raise_for_status()
                    assert "text/event-stream" in r.headers["content-type"]
                    lines = r.iter_lines()
                    first = []
                    for line in lines:
                        if not line:
                            break
                        first.append(line)
                    assert "server.connected" in " ".join(first), first
                    readers.append(lines)
                time.sleep(0.2)
                s._remember_tree()
                record(cycle=cycle, sid=sid, port=s.port, processes=live(s), streams=len(readers))
                start = time.monotonic()
                reply = http.post("/v1/desktop/shutdown")
                assert reply.status_code == 202 and reply.json()["exit_path"] == "should_exit"
                for lines in readers:
                    for _ in lines:
                        pass
                eof = time.monotonic() - start
                code = s.process.wait(timeout=15)
                elapsed = time.monotonic() - start
                s.process = None
                text = s.log_path().read_text(encoding="utf-8", errors="replace")
                rows = [line for line in text.splitlines() if any(t in line for t in (
                    "managed.shutdown", "runtime.release_after_drain", "shutdown complete",
                    "Cancel ", "timeout graceful", "Traceback", "ERROR:"))]
                with socket.socket() as sock:
                    sock.settimeout(1)
                    listening = sock.connect_ex(("127.0.0.1", s.port)) == 0
                record(cycle=cycle, exit_code=code, eof_s=eof, exit_s=elapsed, listening=listening,
                       credentials=creds.exists(), survivors=live(s), log=rows)
                phase = [(round((float(line.split()[1])-start)*1000), *line.split()[2:]) for line in text.splitlines() if line.startswith("TIMING ")]
                record(sample=sample, cycle=cycle, phases_ms=phase, runtime=[line for line in text.splitlines() if "released last clio-core" in line])
                assert code == 0 and eof < 1
                assert "managed.shutdown_complete" in text and "runtime.release_after_drain outcome=released" in text
                assert "stopped shared runtime daemon (path=clean_stop)" in text
                if sample != "plain":
                    assert phase and phase[-1][1] == "complete" and any(p[1] == "handle_exit" and p[2] == "0" for p in phase)
                assert not any(p[1] == "agent_helper_terminate" for p in phase)
                strict.append(elapsed)
                assert not listening and not creds.exists() and not live(s)
                assert "timeout graceful" not in text and "Traceback" not in text
    assert len(strict) == 2 and all(elapsed < 3 for elapsed in strict), strict


@pytest.mark.timeout(420)
def test_shared(own_clio):
    desktop = {"CLIO_DESKTOP_MANAGED": "1", "CLIO_SERVE_MANAGED": "0",
               "PYTHONPATH": str(Path("../driver/proof").resolve())}
    a = own_clio("first", extra_env=desktop)
    b = own_clio("other", extra_env=desktop)
    # A shared daemon uses the launching home's durable store, not the pidfile directory.
    b.home = a.home
    b.workspace = a.workspace
    b.runtime = a.runtime
    b.core_port = a.core_port
    pidfile = a.runtime / "clio-runtime.pid"
    clients = a.runtime / "clio-runtime.clients"
    a.start()
    identity = pidfile.read_text()
    daemon = psutil.Process(int(identity.split()[0]))
    b.start()
    assert pidfile.read_text() == identity and daemon.is_running()
    with b.client() as client:
        sid = client.sessions.create().id
    registered = {f.name for f in clients.iterdir() if f.name.isdigit()}
    assert len(registered) == 2, registered
    store, = a.home.rglob("cte.yaml")
    assert any(store.parent.glob("storage.bin*")), store
    record(shared=identity, registered=sorted(registered), store=str(store),
           ports=[a.port, b.port], original=sid)
    results = []
    for index, s in enumerate((a, b)):
        s._remember_tree()
        record(owner=index, tree=live(s), core=identity)
        with httpx.Client(base_url=s.url, headers=s._headers(), timeout=45) as http:
            start = time.monotonic()
            response = http.post("/v1/desktop/shutdown")
            record(owner=index, response_s=time.monotonic() - start)
            assert response.status_code == 202 and response.json()["exit_path"] == "should_exit"
            code = s.process.wait(timeout=45)
            end = time.monotonic()
        text = s.log_path().read_text(encoding="utf-8", errors="replace")
        marks = [(round((float(l.split()[1])-start)*1000), *l.split()[2:]) for l in text.splitlines() if l.startswith("TIMING ")]
        record(owner=index, phases=marks, exit_code=code, total_s=end-start)
        lines = text.splitlines()
        relevant = [line for line in lines if "shutdown" in line or "runtime.release" in line or "budget" in line]
        record(events=relevant[-20:])
        for line in lines:
            if line.startswith("ASYNC") or "mcp_prepare" in line and "namespace=relay" in line or "external_mcp_open" in line:
                print(line, flush=True)
        if "Traceback" in text:
            print("TRACE", text[text.index("Traceback"):][:3200], flush=True)
        assert not any(p[1] == "agent_helper_terminate" for p in marks)
        assert code == 0
        results.append(end - start)
        s.process = None
        text = s.log_path().read_text(encoding="utf-8", errors="replace")
        remaining = {f.name for f in clients.iterdir() if f.name.isdigit()}
        record(owner=index, exit_s=results[-1], clients=sorted(remaining), core_alive=daemon.is_running(),
               survivors=live(a)+live(b), release=[r for r in text.splitlines() if "released last clio-core" in r])
        assert "managed.shutdown_complete" in text and "runtime.release_after_drain outcome=released" in text
        assert "timeout graceful" not in text and "Traceback" not in text
        assert not (s.runtime / "gact-servers" / f"{s.port}.json").exists()
        with socket.socket() as sock:
            sock.settimeout(1)
            assert sock.connect_ex(("127.0.0.1", s.port)) != 0
        if index == 0:
            assert len(remaining) == 1 and remaining < registered
            assert "released last clio-core" not in text
            assert pidfile.read_text() == identity and daemon.is_running()
            with b.client() as client:
                assert client.sessions.get(sid).id == sid
                new = client.sessions.create().id
                assert client.sessions.get(new).id == new
            assert pidfile.read_text() == identity and daemon.is_running()
            record(other_owner_read_write=True, identity=identity)
        else:
            assert "stopped shared runtime daemon (path=clean_stop)" in text
            assert not pidfile.exists() and not remaining and not daemon.is_running()
            assert not live(a) and not live(b)
    b.start()
    b._remember_tree()
    assert list(b.home.rglob("cte.yaml")) == [store]
    assert any(store.parent.glob("storage.bin*")), store
    with b.client() as client:
        assert client.sessions.get(sid).id == sid
        assert client.sessions.get(new).id == new
    record(after_last_owner=True, original=sid, after_first_quit=new, reopened_core=b.core_pid(),
           store=str(store))
    with httpx.Client(base_url=b.url, headers=b._headers(), timeout=45) as http:
        start = time.monotonic()
        response = http.post("/v1/desktop/shutdown")
        assert response.status_code == 202 and response.json()["exit_path"] == "should_exit"
        code = b.process.wait(timeout=45)
        results.append(time.monotonic() - start)
    b.process = None
    text = b.log_path().read_text(encoding="utf-8", errors="replace")
    record(reopened_exit_code=code, survivors=live(b), pidfile=pidfile.exists(), exit_s=results[-1])
    assert code == 0 and not pidfile.exists() and not live(b)
    assert not (b.runtime / "gact-servers" / f"{b.port}.json").exists()
    assert not any("agent_helper_terminate" in line for line in text.splitlines() if line.startswith("TIMING "))
    assert not any(f.name.isdigit() for f in clients.iterdir())
    assert "stopped shared runtime daemon (path=clean_stop)" in text
    assert "managed.shutdown_complete" in text and "runtime.release_after_drain outcome=released" in text
    assert "timeout graceful" not in text and "Traceback" not in text
    assert all(t < 3 for t in results), results
