"""Hosted-only native timing proof, using the original smoke's scripted model and gates."""

import ctypes
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import threading
import time
from _ctypes import COMError
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
import requests
import smoke_desktop_package as smoke
import smoke_first_chat as chat
from live_verification import _desktop_cdp as cdp
from pywinauto import Desktop
from pywinauto.keyboard import send_keys

sys.stdout.reconfigure(encoding="utf-8")
base = Path(os.environ["RUNNER_TEMP"])
app = base / "clock-app"
exe = app / "clio-desktop.exe"
boot = Path(os.environ["LOCALAPPDATA"]) / "ai.iowarp.clio.desktop/logs/backend-boot.log"
original = chat._call
model = chat.ScriptedModel()
desktop = Desktop(backend="uia")


def main_window(pid):
    windows = []

    @ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def inspect(hwnd, _):
        owner = ctypes.wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid or not ctypes.windll.user32.IsWindowVisible(hwnd):
            return True
        rect = ctypes.wintypes.RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
        if rect.right - rect.left >= 450 and rect.bottom - rect.top >= 300:
            windows.append(hwnd)
        return True

    ctypes.windll.user32.EnumWindows(inspect, 0)
    return next(iter(windows), None)


def native_view(hwnd, marks, draft_text):
    window = desktop.window(handle=hwnd).wrapper_object()
    buttons = [e for e in window.descendants(control_type="Button") if e.is_visible()]
    boxes = [e for e in window.descendants(control_type="ComboBox") if e.is_visible()]
    names = [(e.window_text()[:65], e.is_enabled()) for e in boxes]
    edits = [e for e in boxes if e.is_enabled()]
    if len(edits) == 1 and any(b.window_text() == "Send" for b in buttons) and "input" not in marks:
        box = edits[0]
        if not box.has_keyboard_focus():
            box.click_input()
        if box.has_keyboard_focus() and "typed" not in marks:
            send_keys(draft_text, pause=0.003)
            marks["typed"] = True
    draft = any(
        draft_text in str(e.element_info.element.GetCurrentPropertyValue(30045))
        or any(draft_text in text.window_text() for text in e.descendants(control_type="Text"))
        for e in edits
    )
    if not draft and edits and "typed" in marks and "input" not in marks:
        from pywinauto import clipboard

        if edits[0].has_keyboard_focus():
            send_keys("^a^c{END}", pause=0.015)
            time.sleep(0.05)
            if clipboard.GetClipboardFormats() and 13 in clipboard.GetClipboardFormats():
                draft = clipboard.GetData() == draft_text
    return {
        "visible": "visible",
        "buttons": len(buttons),
        "boxes": names,
        "editable": bool(edits),
        "draft": draft,
        "page": [b.window_text()[:30] for b in buttons[:42]],
        "focus": [e.has_keyboard_focus() for e in edits],
    }


def native_quit(hwnd, child):
    assert hwnd
    ctypes.windll.user32.PostMessageW(hwnd, 0x10, 0, 0)
    for attempt in range(60):
        if child.poll() is not None:
            return
        try:
            buttons = (
                desktop.window(handle=hwnd).wrapper_object().descendants(control_type="Button")
            )
        except (KeyError, COMError) as exc:
            print("UIA close tree changed", exc)
            time.sleep(0.15)
            continue
        if attempt in (2, 10):
            print("CLOSE CONTROLS", [b.window_text()[:55] for b in buttons])
        for b in buttons:
            if b.window_text().lower().strip().startswith("quit") and b.is_visible():
                b.invoke()
                return
        time.sleep(0.15)
    raise AssertionError("Quit not found")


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
    draft_text = kind + "clockdraft"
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
        WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=f"--remote-debugging-port={debug} --force-renderer-accessibility",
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
                    if (
                        item.name().lower() == "msedgewebview2.exe"
                        and "webview-process" not in marks
                    ):
                        mark(
                            "webview-process",
                            [a for a in item.cmdline() if a.startswith("--remote-debugging-port")],
                        )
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
    hwnd = None
    last = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(backend)
        try:
            while time.perf_counter() - start < 300:
                assert child.poll() is None, child.returncode
                if not hwnd:
                    hwnd = main_window(child.pid)
                    if hwnd:
                        mark("visible-window", hwnd)
                if not session:
                    try:
                        for host in ["::1", "127.0.0.1"]:
                            try:
                                with socket.create_connection((host, debug), timeout=0.025):
                                    break
                            except OSError:
                                continue
                        else:
                            raise TimeoutError("CDP unavailable")
                        mark("cdp-port")
                        targets = cdp.list_targets(
                            debug, host="[::1]" if host == "::1" else host, timeout=0.5
                        )
                        if targets:
                            mark("target-types", [t.get("type") for t in targets])
                        target = cdp.find_page_target(targets) or next(
                            (t for t in targets if t.get("type") == "webview"), None
                        )
                        if target:
                            session = cdp.CDPSession(
                                target["webSocketDebuggerUrl"].replace("127.0.0.1", "[::1]")
                                if host == "::1"
                                else target["webSocketDebuggerUrl"]
                            )
                            mark("webview")
                    except (OSError, requests.RequestException) as exc:
                        mark("cdp-wait", type(exc).__name__)
                if hwnd and not session:
                    try:
                        view = native_view(hwnd, marks, draft_text)
                    except (COMError, KeyError) as exc:
                        print("UIA tree changed", exc)
                        time.sleep(0.1)
                        continue
                    if view != last:
                        print("UIA", kind, round(time.perf_counter() - start, 3), view)
                        last = view
                    if view["buttons"] >= 4:
                        mark("controls")
                    if view["draft"] and view["buttons"] >= 4:
                        mark("input")
                        mark("interactive")
                        if "ready" in marks:
                            mark("draft-with-ready-backend")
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
                            session.send("Input.insertText", {"text": draft_text})
                            if session.evaluate(STATE)["draft"]:
                                session.evaluate("window.clockTyped=true")
                                mark("input")
                        if view["draft"] and "ready" in marks:
                            mark("draft-with-ready-backend")
                        if "input" in marks and view["buttons"] >= 4 and view["draft"]:
                            mark("interactive")
                if len(model.script.journal) > journal_start:
                    mark("model-journal")
                if worker.done():
                    worker.result()
                    if (
                        "interactive" in marks
                        and time.perf_counter() - start - marks["answer-verified"] > 10
                    ):
                        break
                    if time.perf_counter() - start - marks["answer-verified"] > 20:
                        print("BLOCKED input", kind, last)
                        break
                time.sleep(0.055)
            assert "answer-verified" in marks
        finally:
            running.set()
            owned = [
                *owners.values(),
                *proc.children(recursive=True),
                *smoke.run_cores(state, since=wall),
            ]
            mark("quit")
            if session:
                session.evaluate("void window.__TAURI_INTERNALS__.invoke('quit_clio'); true")
                session.close()
            else:
                native_quit(hwnd, child)
            assert child.wait(timeout=100) == 0
            mark("exit")
            alive = smoke.wait_owned(owned, timeout=45)
            print("SURVIVORS", kind, [(p.pid, p.name()) for p in alive])
            assert not alive
            for line in boot.read_text(encoding="utf8", errors="replace").splitlines():
                if (
                    "Startup checkpoint" in line
                    or "BOOT step=" in line
                    or "BOOT mark=" in line
                    or "Extracted bundled" in line
                ):
                    print("BOOT", kind, line[:180])
    print("RESULT", kind, marks)
    return "interactive" in marks and "draft-with-ready-backend" in marks


def compare_installed():
    runtime = app / "data/bundled-runtime/gact-runtime/python"
    python = runtime / "python.exe"
    installed = runtime / "Lib/site-packages/clio_agent"
    source = Path(__file__).resolve().parents[1] / "src/clio_agent"
    # The SDK bundle is four unrelated plugin files behind the requested product base.
    for path in (
        "gact/agents/resolution.py",
        "gact/plugin_update_follow.py",
        "plugins/marketplace_updates.py",
        "plugins/store.py",
    ):
        (installed / path).write_bytes((source / path).read_bytes())
    paths = ("policy/__init__.py", "policy/loader.py", "conf.py")
    before = {p: (installed / p).read_bytes() for p in paths}
    after = {p: (source / p).read_bytes() for p in paths}
    assert all(before[p] != after[p] for p in paths)
    elapsed = {False: [], True: []}
    first = None
    for number, candidate in enumerate([False, True, True, False, False, True]):
        for path, data in (after if candidate else before).items():
            (installed / path).write_bytes(data)
        scope = base / f"empty-{number}"
        scope.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLIO_", "GACT_"))}
        env.update(
            CLIO_AGENT_HOME=str(scope / "home"),
            CLIO_RUNTIME_STATE_DIR=str(scope / "state"),
            CLIO_ARC_CTE_DIR=str(scope / "cte"),
            CLIO_HOME_VAULT_DIR=str(scope / "vault"),
            CLIO_ENV_FILE_LOADED="1",
        )
        print("PROBE", scope, python, candidate)
        t = time.perf_counter()
        run = subprocess.run(
            [
                str(python),
                "-I",
                "-B",
                "-X",
                "importtime",
                "-m",
                "clio_agent.runtime.document_install",
                "--defer-optional",
                "--workspace",
                str(scope / "workspace"),
            ],
            env=env,
            cwd=scope,
            capture_output=True,
            timeout=45,
        )
        duration = round(time.perf_counter() - t, 3)
        if run.returncode:
            print(run.stderr.decode(errors="replace")[-1000:])
            run.check_returncode()
        loaded = [
            line.strip()
            for line in run.stderr.decode(errors="replace").splitlines()
            if line.rstrip().endswith(" clio_schemas")
        ]
        receipt = json.loads(run.stdout.splitlines()[-1])
        print("SETUP", candidate, duration, loaded, receipt["store_migrations"])
        assert receipt["store_migrations"]["reason"] == "fresh_empty_home"
        del receipt["store_migrations"]["seconds"]
        if first is None:
            first = receipt
        assert first == receipt and receipt["status"] == "ready"
        elapsed[candidate].append(duration)
        if number < 2:
            if candidate:
                env["PROOF_CHECK_IMPORT"] = "1"
            subprocess.run(
                [
                    str(python),
                    "-I",
                    "-B",
                    str(Path(__file__).resolve().with_name("win_policy_control.py")),
                ],
                env=env,
                cwd=scope,
                check=True,
                timeout=30,
            )
        assert bool(loaded) != candidate
    print(
        "PAIRED baseline/candidate", elapsed, [statistics.median(seq) for seq in elapsed.values()]
    )
    assert statistics.median(elapsed[True]) < statistics.median(elapsed[False])


try:
    journal_start = 0
    cold = measure("cold")
    compare_installed()
    journal_start = len(model.script.journal)
    repeat = measure("repeat")
    assert cold and repeat, "missing input proof"
finally:
    model.close()
