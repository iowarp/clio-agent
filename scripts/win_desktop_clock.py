"""Hosted-only native timing proof, using the original smoke's scripted model and gates."""

import os
import re
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
import requests
import smoke_desktop_package as smoke
import smoke_first_chat as chat
from live_verification import _desktop_cdp as cdp

base = Path(os.environ["RUNNER_TEMP"])
app = base / "clock-app"
exe = app / "clio-desktop.exe"
boot = Path(os.environ["LOCALAPPDATA"]) / "ai.iowarp.clio.desktop/logs/backend-boot.log"
original = chat._call
model = chat.ScriptedModel()

STATE = """(() => {
    const visible = el => el && el.getClientRects().length && el.checkVisibility() &&
        !el.closest('[inert],[aria-hidden=true]');
    const boxes = [...document.querySelectorAll('[data-slot="clio-composer"] textarea,[data-slot="clio-composer"] [contenteditable=true]')];
    const el = boxes.find(e => visible(e) && !e.disabled && !e.readOnly);
    let editable = false;
    if (el) {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(r.x+r.width/2, r.y+r.height/2);
        editable = !!hit && el.contains(hit);
        if (editable && !window.clockTyped) el.focus();
    }
    const text = document.body?.innerText || '';
    return {visible:document.visibilityState, boxes:boxes.length, editable, buttons:[...document.querySelectorAll('button')].filter(visible).length,
        nav:!!document.querySelector('nav,aside,[data-slot=sidebar]'), draft:!!el && (el.value || el.innerText || '').includes('clockdraft'),
        page:text.replace(/\\s+/g,' ').slice(0,95)};
})()"""


def measure(kind):
    work = base / ("launch-" + kind)
    work.mkdir()
    state = work / "core"
    debug = smoke.private_core_port()
    core_port = smoke.private_core_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLIO_", "GACT_"))}
    env.update(
        CLIO_INSTALL_DOWNLOADS=os.environ["CLIO_INSTALL_DOWNLOADS"],
        CLIO_AGENT_HOME=str(app / "data/clio-agent"),
        CLIO_DESKTOP_HOME=str(work / "desktop-state"),
        CLIO_RUNTIME_STATE_DIR=str(state),
        CLIO_ARC_CTE_DIR=str(work / "cte"),
        CLIO_CORE_PORT=str(core_port),
        CLIO_ARC_CTE_FILE_CAPACITY="64MB",
        CLIO_ARC_CTE_RAM_CAPACITY="64MB",
        CLIO_ENV_FILE_LOADED="1",
        CLIO_GACT_URL="http://127.0.0.1:9",
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={debug}",
    )
    marks = {}
    running = threading.Event()
    owners = {}
    print("SCOPE", kind, app, work, debug, core_port)
    start = time.perf_counter()
    wall = time.time()

    def mark(label, detail=""):
        if label not in marks:
            marks[label] = round(time.perf_counter() - start, 3)
            print("CLOCK", kind, label, marks[label], detail)

    def call(url, token, method="GET", body=None):
        label = method + " " + re.sub(r"sess_[^/]+", "id", url.split("/v1/")[-1])
        mark("start " + label)
        answer = original(url, token, method, body)
        mark("end " + label)
        return answer

    def backend():
        client = requests.Session()
        client.trust_env = False
        connection = None
        while not running.wait(0.09) and time.perf_counter() - start < 150:
            for item in proc.children(recursive=True):
                try:
                    owners[item.pid, item.create_time()] = item
                    if connection is None and (conn := smoke.backend_connection(item)):
                        connection = conn
                        mark("backend-created", round(item.create_time() - wall, 3))
                        print("BUNDLED", smoke.require_bundled_python(item))
                except psutil.NoSuchProcess:
                    continue
            if not connection:
                continue
            url, token = connection
            headers = {"Authorization": f"Bearer {token}"}
            try:
                if "capabilities" not in marks:
                    response = client.get(
                        url + "/v1/capabilities", headers=headers, timeout=(0.12, 3)
                    )
                    if not response.ok:
                        continue
                    assert response.json()["contract_version"]
                    mark("capabilities")
                t = time.perf_counter()
                response = client.get(url + "/v1/health", headers=headers, timeout=(0.25, 10))
                elapsed = time.perf_counter() - t
                if elapsed > 0.4:
                    print("HEALTH_LATENCY", kind, round(t - start, 3), round(elapsed, 3))
                health = response.json()
                mark("health")
                for name, at in health.get("boot", {}).get("marks", {}).items():
                    mark("server " + name, at)
                if health.get("readiness") == "ready":
                    mark("ready")
                for row in health.get("integrations", []):
                    if row["name"] in ("arc", "clio_core_attach", "doctor"):
                        mark(row["name"] + "=" + row["status"])
                if not smoke.healthy_arc(health):
                    continue
                mark("smoke-ready")
                break
            except (requests.ConnectionError, requests.Timeout):
                continue
        else:
            raise TimeoutError("backend readiness")
        chat._call = call
        mark("first-chat-start")
        result = chat.first_chat(url, token, model, timeout=150)
        mark("answer-verified", result)
        return result

    child = subprocess.Popen(
        [str(exe)],
        cwd=work,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    proc = psutil.Process(child.pid)
    mark("launched", (child.pid, proc.create_time()))
    session = None
    last = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(backend)
        try:
            while time.perf_counter() - start < 300:
                assert child.poll() is None, child.returncode
                if "visible-window" not in marks and cdp.any_window_visible_for_pid(child.pid):
                    mark("visible-window")
                if not session:
                    try:
                        with socket.create_connection(("127.0.0.1", debug), timeout=0.04):
                            pass
                        target = cdp.find_page_target(cdp.list_targets(debug, timeout=0.5))
                        if target:
                            session = cdp.CDPSession(target["webSocketDebuggerUrl"])
                            mark("webview")
                    except (OSError, requests.RequestException):
                        pass
                if session:
                    try:
                        view = session.evaluate(STATE)
                    except cdp.CDPError as exc:
                        if "context" not in str(exc).lower():
                            raise
                        time.sleep(0.05)
                        continue
                    if view != last and view:
                        print("UI", kind, round(time.perf_counter() - start, 3), view)
                        last = view
                    if view and view["visible"] == "visible" and "visible-window" in marks:
                        if view["buttons"] >= 4:
                            mark("controls")
                        if view["editable"] and "input" not in marks:
                            mark("hit-test")
                            session.send("Input.insertText", {"text": "clockdraft"})
                            if session.evaluate(STATE)["draft"]:
                                session.evaluate("window.clockTyped=true")
                                mark("input")
                        if view["draft"] and "ready" in marks:
                            mark("draft-with-ready-backend")
                        if "input" in marks and view["buttons"] >= 4 and view["draft"]:
                            mark("interactive")
                if len(model.script.journal):
                    mark("model-journal")
                if worker.done():
                    worker.result()
                    if (
                        "interactive" in marks
                        and time.perf_counter() - start - marks["answer-verified"] > 10
                    ):
                        break
                    if time.perf_counter() - start - marks["answer-verified"] > 20:
                        raise AssertionError(last)
                time.sleep(0.055)
            assert (
                "interactive" in marks
                and "answer-verified" in marks
                and "draft-with-ready-backend" in marks
            )
        finally:
            running.set()
            owned = [
                *owners.values(),
                *proc.children(recursive=True),
                *smoke.run_cores(state, since=wall),
            ]
            if session:
                mark("quit")
                session.evaluate("void window.__TAURI_INTERNALS__.invoke('quit_clio'); true")
                session.close()
                assert child.wait(timeout=100) == 0
                mark("exit")
                alive = smoke.wait_owned(owned, timeout=45)
                print("SURVIVORS", kind, [(p.pid, p.name()) for p in alive])
                assert not alive
            else:
                raise AssertionError("no WebView2 target for native Quit")
            for line in boot.read_text(encoding="utf8", errors="replace").splitlines():
                if "Startup checkpoint" in line or "BOOT step=" in line or "BOOT mark=" in line:
                    print("BOOT", kind, line[:180])
    print("RESULT", kind, marks)


try:
    measure("cold")
    measure("repeat")
finally:
    model.close()
