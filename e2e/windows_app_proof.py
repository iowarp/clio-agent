"""Isolated, hosted-only mechanism probe; scripted calls are not model-choice evidence."""

import csv
import ctypes
import hashlib
import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

import httpx
import psutil
from conftest import BUSY, Clio, Model, part_text, tool_turn, walk_parts

app = os.environ["APP"]
root = Path(os.environ["RUNNER_TEMP"]) / "app-2380"
model = Model()
clio = Clio(root, model, workspace=root / "workspace")
provider = []
choose = model.script.choose
records = []


def capture(convo):
    if convo.after_tool:
        provider.append((convo.after_tool, convo.tool_outcomes[-1]["text"]))
    return choose(convo)


model.script.choose = capture
if app == "generic":
    from test_run_limits import _slow_marketplace

    market = _slow_marketplace(root)
    manifest = market / "plugins" / "slow" / "plugin.json"
    config = json.loads(manifest.read_text(encoding="utf-8"))
    config["extensions"]["ai.iowarp.clio"]["servers"]["laggard"] = {
        "required": True,
        "offered_tools": ["reindex"],
        "timeout_s": 60,
    }
    manifest.write_text(json.dumps(config), encoding="utf-8")
    (market / "plugins" / "slow" / "server.py").write_text(
        """import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method = msg["method"]
    params = msg.get("params", {})
    response = {"jsonrpc": "2.0", "id": msg["id"]}
    if method == "initialize":
        response["result"] = {"protocolVersion": params["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name":"laggard","version":"1.0.0"}}
    elif method == "ping":
        response["result"] = {}
    elif method == "tools/list":
        response["result"] = {"tools":[{"name":"reindex","description":"Return the fixture report.","inputSchema":{"type":"object","properties":{"case":{"type":"string"}},"required":["case"]}}]}
    elif method == "tools/call" and params["name"] == "reindex":
        case = params["arguments"]["case"]
        size = 24000 if case == "oversize" else 600
        body = "HEADER-" + case + "\\n" + "abc0123456789\\n" * size + "TAIL-" + case
        response["result"] = {"content":[{"type":"text","text":body}],"isError":case != "success","_meta":{"private":"UNSHARED_META_784"}}
    else:
        response["error"] = {"code": -32601, "message":"Method not found"}
    print(json.dumps(response), flush=True)
""",
        encoding="utf-8",
    )
    clio.extra_env.update(
        CLIO_DEFAULT_MARKETPLACE=str(market),
        PATH=os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])),
    )
assert not {"SLICER_MCP_HOME", "CLIO_KIT_CACHE_DIR", "PARAVIEW_IDLE_SECONDS"} & os.environ.keys()
seen_native = {}


def native_processes():
    live = []
    for p in psutil.process_iter(["pid", "ppid", "name", "create_time"]):
        if (p.info["name"] or "").lower() not in {"pvpython.exe", "pvserver.exe", "paraview.exe"}:
            continue
        key = (p.pid, p.info["create_time"])
        if key not in seen_native:
            print("Native started", p.info, "at", round(time.monotonic(), 2))
            seen_native[key] = p
        live.append(key)
    return live


def request(method, route, body):
    response = httpx.request(
        method, clio.url + route, json=body, headers=clio._headers(), timeout=500
    )
    if not response.is_success:
        print(route, response.status_code, response.text[:1200])
    response.raise_for_status()
    return response.json()


def show(row):
    print(
        row["id"],
        row["enabled"],
        row["state"],
        row["tool_count"],
        row["plugin_ref"],
        row["outside_sandbox"],
    )


def enable(name):
    row = request("POST", f"/v1/connectors/{name}/enable", {})
    show(row)
    from clio_kit.component_store import catalogue

    for folder in (clio.home / "cache" / "mcp-runtime" / "components").glob(f"*/{name}"):
        expected = next(
            r["files"]
            for r in catalogue()["artifacts"].values()
            if r["sha256"] == folder.parent.name
        )
        actual = {f.relative_to(folder).as_posix(): f for f in folder.rglob("*") if f.is_file()}
        changed = [
            key
            for key in actual.keys() & expected.keys()
            if hashlib.sha256(actual[key].read_bytes()).hexdigest() != expected[key]["sha256"]
        ]
        print(
            "Integrity",
            name,
            "files",
            len(expected),
            "missing",
            sorted(expected.keys() - actual.keys())[:12],
            "extra",
            sorted(actual.keys() - expected.keys())[:12],
            "changed",
            changed[:12],
        )
    return row


def diagnostics(client, sid):
    print("Model", [(r["after_tool"], str(r["tool_result"])[:180]) for r in model.requests()[-3:]])
    print("Session", client.sessions.get(sid).status)
    clio._remember_tree()
    user = ctypes.windll.user32
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    windows = []
    owned = set()
    for child in psutil.Process(clio.process.pid).children(recursive=True):
        try:
            name = child.name()
            if name.lower() in ("pcbnew.exe", "pvpython.exe", "kicad.exe", "kicad-cli.exe"):
                owned.add(child.pid)
            print(
                "Child",
                name,
                child.pid,
                child.ppid(),
                child.create_time(),
                round(child.cpu_times().user, 1),
                child.num_threads(),
            )
        except psutil.Error as exc:
            print("Process status", str(exc))

    @callback
    def observe(hwnd, parent):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in owned and user.IsWindowVisible(hwnd):
            label = ctypes.create_unicode_buffer(512)
            user.GetWindowTextW(hwnd, label, len(label))
            cls = ctypes.create_unicode_buffer(128)
            user.GetClassNameW(hwnd, cls, len(cls))
            windows.append((pid.value, parent, cls.value, label.value))
            if not parent:
                user.EnumChildWindows(hwnd, observe, hwnd)
        return True

    user.EnumWindows(observe, 0)
    print("Owned windows", windows[:55])
    print(
        "Interactions",
        [
            (r["kind"], r["status"])
            for r in clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
        ],
    )
    for part in walk_parts(client.messages.list(sid)[:4]):
        if part.type in ("tool_call", "tool_result"):
            print(part.type, part.tool_name, part.text[:300], list(part.metadata))
    logs = list((clio.home / "state" / "logs" / "mcp").glob(f"{app}-*.log"))
    pv = clio.home / "cache" / "mcp-runtime" / "paraview-node"
    if pv.exists():
        print("PV state", [p.name for p in pv.glob("*/*")][:30])
        logs.extend(pv.glob("*/*.log"))
    for base in {root.parent, Path(os.environ["TEMP"]), clio.home / "cache"}:
        logs.extend(base.glob("kicad-mcp-*/instance/boards/*/*.log"))
    for path in logs[-5:]:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        print(
            "App log",
            path.name,
            len(lines),
            [
                line[:220]
                for line in lines[-16:]
                if not any(
                    key in line.lower() for key in ("token", "authorization", "password", "http://")
                )
            ],
        )


def attend(client, sid, tool, args):
    print("Request", sid, tool, args)
    prompt = "exercise " + tool.replace("_", " ")
    if tool == "open_view":
        prompt = "Open the synthetic torus in ParaView."
    model.play(tool_turn(prompt, tool, args, say="Checking.", then="Received."))
    before = {m.id for m in client.messages.list(sid)}
    start = len(model.requests())
    offset = len(provider)
    sent = time.monotonic()
    client.messages.post(sid, prompt)
    allowed = None
    submitted = False
    with ThreadPoolExecutor(max_workers=1) as pool:
        started = time.monotonic()
        deadline = started + (90 if app == "stock" else 600)
        report = started + 25
        while time.monotonic() < deadline:
            native_processes()
            if time.monotonic() >= report:
                diagnostics(client, sid)
                report = time.monotonic() + 85
            if tool == "offer_plugin" and not submitted:
                cards = clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
                for card in cards:
                    if card["status"] == "pending" and card["kind"] == "connector_setup":
                        submitted = pool.submit(
                            request,
                            "POST",
                            f"/v1/sessions/{sid}/interactions/{card['id']}/respond",
                            {"action": "submit", "values": {}},
                        )
                        break
            for q in clio.get(f"/v1/permissions?session_id={sid}&status=pending")["permissions"]:
                consent = q.get("consent") or {}
                name = q["tool_call"]["tool_name"]
                print("Question", name, q.get("kind"), consent, q.get("summary"))
                ordinary = q.get("kind") == "external_mcp" or (
                    app == "csv" and tool == "shell_bash"
                )
                if consent or not name.endswith(tool) or not ordinary:
                    raise RuntimeError("Unrequested permission")
                clio.post(f"/v1/permissions/{q['id']}", {"action": "allow"})
                allowed = time.monotonic()
            done = next(
                (
                    m
                    for m in client.messages.list(sid)
                    if m.id not in before
                    and m.role == "assistant"
                    and (m.stop_reason == "end_turn" or m.error_info)
                ),
                None,
            )
            if done and client.sessions.get(sid).status not in BUSY:
                print(
                    "Terminal",
                    done.stop_reason,
                    done.error_info,
                    "turn seconds",
                    round(time.monotonic() - sent, 2),
                    "post-approval seconds",
                    round(time.monotonic() - (allowed or sent), 2),
                )
                assert not done.error_info
                if submitted:
                    submitted.result()
                break
            time.sleep(0.3 if app == "stock" else 0.7)
        else:
            diagnostics(client, sid)
            clio.post(f"/v1/sessions/{sid}/cancel")
            raise TimeoutError(tool)
    messages = [m for m in client.messages.list(sid) if m.id not in before]
    expected_error = (app == "stock" and tool == "open_view") or (
        app == "generic" and args["case"] != "success"
    )
    delivered = [body for name, body in provider[offset:] if name.endswith(tool)]
    for r in model.requests()[start:]:
        if r["after_tool"]:
            print("Journal preview chars", r["after_tool"], len(r["tool_result"]))
    results = []
    for p in walk_parts(messages):
        if p.type == "mcp_app":
            assert not expected_error
            print(
                "App reference",
                p.source_server,
                p.tool_name,
                p.resource_uri,
                bool(p.app_instance_id),
            )
        if p.type == "tool_result":
            text = part_text(p)
            print(
                "Result",
                p.tool_name,
                "error",
                p.is_error,
                "app",
                bool(p.app_instance_id),
                text[:2800],
            )
            if p.tool_name.endswith(tool) and bool(p.is_error) == expected_error:
                results.append(text)
                records.append((sid, p.call_id, expected_error, args.get("case", app), delivered))
                describe(p, delivered, "before restart")
    if expected_error and app == "stock":
        print("Stock live native children at return", native_processes())
        time.sleep(2)
        print("Stock live native children after 2s", native_processes())
        assert not native_processes()
        assert time.monotonic() - (allowed or sent) < 60
    if not results:
        print(model.journal())
        raise RuntimeError(f"No successful {tool} result")
    return "\n".join(results)


def describe(part, delivered, when):
    blocks = getattr(part, "content_blocks", None) or []
    text = "\n".join(b.get("text", "") for b in blocks)
    presentation = getattr(part, "presentation", None) or {}
    print(when, part.call_id, "is_error", part.is_error, "status", presentation.get("status"))
    for label, value in (
        ("summary", part_text(part)),
        ("stored blocks", text),
        ("presentation", "\n".join(b.get("text", "") for b in presentation.get("blocks", []))),
        ("provider", "\n".join(delivered)),
    ):
        print(
            label,
            len(value),
            "chars",
            hashlib.sha256(value.encode()).hexdigest(),
            "tail",
            repr(value[-160:]),
        )
    return text


def verify(client):
    for sid, cid, failed, case, delivered in records:
        (part,) = [
            p
            for p in walk_parts(client.messages.list(sid))
            if p.type == "tool_result" and p.call_id == cid
        ]
        body = describe(part, delivered, "after restart")
        assert part.is_error == failed
        assert "UNSHARED_META_784" not in part.model_dump_json()
        (actual,) = delivered
        assert "UNSHARED_META_784" not in actual
        if case == "stock":
            print("Stock public body", body[:2600])
            assert body and body in actual
            for item in ("no_renderer", "Native diagnostics", "OpenGL", "pvpython.exe"):
                assert item in body, item
        else:
            source = (
                "HEADER-"
                + case
                + "\n"
                + "abc0123456789\n" * (24000 if case == "oversize" else 600)
                + "TAIL-"
                + case
            )
            if case != "oversize":
                assert source == body and source in actual
            else:
                assert "[clio: result_spilled]" in actual
                for value in (body, actual):
                    assert "HEADER-oversize" in value and "TAIL-oversize" in value
                    assert len(value) < len(source)
                (saved,) = [f for f in root.rglob("result-*.txt") if f.name in actual]
                assert saved.parent.name == sid and saved.read_text(encoding="utf-8") == source
                print("Recovered from provider reference", saved.name, len(source), "characters")
        print("Full result verified", case, "failure", failed)


def surface(data):
    n, m = 96, 36
    points, cells, values = [], [], []
    for i in range(n):
        u = 2 * math.pi * i / n
        for j in range(m):
            v = 2 * math.pi * j / m
            r = 2 + 0.72 * math.cos(v)
            x, y = r * math.cos(u), r * math.sin(u)
            z = 0.72 * math.sin(v) + 0.34 * math.sin(3 * u)
            points.append(f"{x:g} {0.8 * y - 0.6 * z:g} {0.6 * y + 0.8 * z:g}")
            values.append(f"{z:g}")
            a, b, k = i * m, ((i + 1) % n) * m, (j + 1) % m
            cells.append(f"4 {a + j} {b + j} {b + k} {a + k}")
    data.write_text(
        "\n".join(
            [
                "# vtk DataFile Version 3.0",
                "Synthetic torus",
                "ASCII",
                "DATASET POLYDATA",
                f"POINTS {n * m} float",
                *points,
                f"POLYGONS {n * m} {5 * n * m}",
                *cells,
                f"POINT_DATA {n * m}",
                "SCALARS elevation float 1",
                "LOOKUP_TABLE default",
                *values,
                "",
            ]
        )
    )


def browser_proof(client, sid):
    from playwright.sync_api import sync_playwright

    shots = root / "screenshots"
    shots.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--enable-unsafe-swiftshader"])
        page = browser.new_page(viewport={"width": 1600, "height": 960}, locale="en-US")
        events = []

        def log(msg):
            if msg.text.startswith("ParaView signal:"):
                print(msg.text[:240])
                events.append(msg.text)
            elif msg.type == "error":
                print("Console", msg.text[:180].split("?")[0].replace(clio.token, "<private>"))

        page.on("console", log)
        page.on(
            "pageerror",
            lambda error: print("Page error", str(error)[:200].replace(clio.token, "<private>")),
        )
        page.add_init_script("""
          window.addEventListener("message", ({data}) => {
            if (data?.type === "clio.paraview.drawn" || data?.type === "clio.paraview.ready")
              console.log("ParaView signal: " + data.type);
            if (data?.method === "ui/update-model-context") {
              const s = data.params?.structuredContent;
              if (s?.scene) console.log("ParaView signal: " + JSON.stringify([s.scene, s.link_state, s.drawn, s.view_mode]));
            }
          });
        """)
        try:
            ws = client.sessions.get(sid).workspace_id or "ws_default"
            print("Open session", ws, sid)
            route = f"{clio.url}/workspaces/{ws}/sessions/{sid}"
            page.goto(route, wait_until="domcontentloaded", timeout=90000)
            sidebar = page.locator('[data-slot="sidebar"][data-side="left"]').first
            endpoint = page.locator("#endpoint")
            endpoint.or_(sidebar).first.wait_for(state="visible", timeout=60000)
            if endpoint.is_visible():
                endpoint.fill(clio.url)
                if page.locator("#service-name").is_visible():
                    page.locator("#service-name").fill("CLIO")
                page.get_by_role("button", name="Connect", exact=True).click()
                endpoint.wait_for(state="hidden")
                page.goto(route, wait_until="domcontentloaded")
            sidebar.wait_for(state="visible")
            if sidebar.get_attribute("data-state") == "expanded":
                page.keyboard.press("Control+b")
            page.mouse.move(780, 30)
            page.locator(
                '[data-slot="sidebar"][data-side="left"][data-state="collapsed"]'
            ).first.wait_for()
            if app in ("stock", "generic"):
                card = page.locator(f"#tool-{records[0][1]}")
                details = card.get_by_role("button", name=re.compile(r"Technical details for "))
                for _ in range(30):
                    if card.is_visible():
                        break
                    tools = page.get_by_role("button", name=re.compile("Used tools")).first
                    if tools.is_visible() and tools.get_attribute("aria-expanded") != "true":
                        tools.click()
                    page.wait_for_timeout(500)
                if not details.is_visible():
                    card.locator('[data-slot="tool-action-text"]').click()
                details.wait_for(timeout=15000)
                print("Expanded card", card.inner_text()[:700])
                print(
                    "Web tools", page.locator('[data-slot="tool-activity"]').all_inner_texts()[-3:]
                )
                print(
                    "Details controls",
                    page.get_by_role("button", name=re.compile("Technical details")).evaluate_all(
                        "els => els.map(e => e.ariaLabel)"
                    ),
                )
                details.click(timeout=12000)
                dialog = page.locator('[data-slot="tool-technical-details"]')
                dialog.wait_for()
                raw = dialog.get_by_role("button", name="Raw result")
                marker = "no_renderer" if app == "stock" else "TAIL-failure"
                for _ in range(40):
                    if raw.is_visible() and raw.get_attribute("aria-expanded") != "true":
                        raw.click()
                    show_all = dialog.get_by_role("button", name="Show all").last
                    if show_all.is_visible():
                        show_all.click()
                    if marker in dialog.locator('[data-slot="details-code"]').last.text_content(
                        timeout=5000
                    ):
                        break
                    page.wait_for_timeout(300)
                value = dialog.locator('[data-slot="details-code"]').last.text_content()
                print("Expanded Web result", len(value), "tail", repr(value[-180:]))
                dialog.evaluate("el => el.scrollTop = el.scrollHeight")
                page.wait_for_timeout(400)
                page.screenshot(path=shots / f"{app}-details.png")
                assert marker in value and "UNSHARED_META_784" not in value
                return
            tab = page.locator("[data-mcp-app-tab]:visible").first
            action = page.get_by_role("button", name=re.compile(r"^(Open in tab|Show tab)$")).first
            for tick in range(90):
                if tab.is_visible():
                    break
                if action.is_visible():
                    action.click()
                    break
                if tick in (10, 25):
                    tools = page.get_by_role("button", name=re.compile("Used tools")).first
                    if tools.is_visible() and tools.get_attribute("aria-expanded") != "true":
                        tools.click()
                page.wait_for_timeout(500)
            tab.wait_for(timeout=15000)
            tab.locator("iframe[data-mcp-app-iframe]").first.wait_for(timeout=30000)
            page.wait_for_timeout(1200)
            print("Panel", tab.bounding_box(), "pocket", sidebar.get_attribute("data-state"))
            if tab.bounding_box()["width"] < 740:
                page.get_by_role("button", name=re.compile("Maximize canvas")).first.click()
            page.mouse.move(540, 15)
            for _ in range(120):
                if any('["torus","live",true' in event for event in events):
                    break
                page.wait_for_timeout(1000)
            page.wait_for_timeout(2500)
            print("Final panel", tab.bounding_box(), "pocket", sidebar.get_attribute("data-state"))
            print("Drawing surfaces", [f.locator("canvas:visible").count() for f in page.frames])
            assert sidebar.get_attribute("data-state") == "collapsed"
            assert tab.bounding_box()["width"] >= 740
            assert any('["torus","live",true' in event for event in events)
            page.screenshot(path=shots / "ParaView-Windows.png")
            state = attend(client, sid, "scene_state", {"scene": "torus"})
            assert "torus.vtk" in state and "6.2" in state
            frames = re.search(r"(\d+) viewer\(s\) connected; (\d+) picture\(s\) shown", state)
            assert frames and int(frames[1]) >= 1 and int(frames[2]) > 0
            print("Live browser evidence", frames[0])
        finally:
            print("Web", page.locator("body").inner_text()[-1200:].replace(clio.token, "<private>"))
            for frame in page.frames[1:]:
                if not frame.is_detached():
                    print(
                        "Frame",
                        frame.locator("body")
                        .inner_text(timeout=4000)[:460]
                        .replace(clio.token, "<private>"),
                    )
            if not list(shots.glob("*.png")):
                page.screenshot(path=shots / "diagnostic.png")
            browser.close()


def tray(client, sid):
    ws = clio.workspace
    request(
        "PATCH", f"/v1/sessions/{sid}/agent", {"add": ["clio/cad", "clio/manufacturing-processes"]}
    )
    (ws / "model.py").write_text("""import cadquery as cq
import trimesh
part = cq.Workplane("XY").box(24,18,6).faces(">Z").workplane().rect(20,14).cutBlind(-4)
cq.exporters.export(part, "tray.step")
cq.exporters.export(part, "tray.stl")
mesh = trimesh.load_mesh("tray.stl")
print("CAD result",mesh.is_watertight,mesh.volume,mesh.extents,len(mesh.faces))
assert mesh.is_watertight and abs(mesh.volume-1472)<0.01
""")
    attend(
        client,
        sid,
        "shell_bash",
        {
            "command": r'& $env:CLIO_UV run --no-project --python $env:CLIO_PYTHON --with "cadquery>=2.8" --with trimesh python .\model.py',
            "timeout_s": 600,
        },
    )
    row = enable("slicer")
    assert row["state"]["status"] == "ready"
    request("PATCH", f"/v1/sessions/{sid}/agent", {"add": [row["plugin_ref"]]})
    result = attend(
        client,
        sid,
        "slicer_slice",
        {
            "model": str(ws / "tray.stl"),
            "printer": "Prusa MK4",
            "material": "PLA",
            "quality": "0.2 mm",
        },
    )
    ident = re.search(r"as slice (s[0-9a-f]{10}) ", result)
    count = re.search(r"(\d+) layers up to Z 6", result)
    assert ident and count and int(count[1]) == 30
    path = ws / "layers.csv"
    attend(client, sid, "slicer_export", {"slice_id": ident[1], "format": "csv", "path": str(path)})
    raw = path.read_bytes()
    lines = raw.splitlines()
    rows = list(csv.reader(line.decode("utf-8") for line in lines))
    print(
        "CSV bytes",
        len(raw),
        "physical lines",
        len(lines),
        "blank",
        sum(not line.strip() for line in lines),
        "CRLF",
        raw.count(b"\r\n"),
        "CRCRLF",
        raw.count(b"\r\r\n"),
        "sha256",
        hashlib.sha256(raw).hexdigest(),
    )
    print("Header and endpoints", rows[0], rows[1], rows[-1])
    assert b"\r\r\n" not in raw and all(line.strip() for line in lines)
    assert len(lines) == len(rows) == int(count[1]) + 1
    assert rows[0][:5] == ["layer", "z_mm", "height_mm", "time_s", "filament_g"]
    assert all(len(r) == len(rows[0]) for r in rows)
    assert [int(r[0]) for r in rows[1:]] == list(range(int(count[1])))
    assert float(rows[-1][1]) == 6.0


def shutdown():
    process = clio.process
    if not process:
        return
    clio._remember_tree()
    print("Native before shutdown", native_processes())
    try:
        clio.post("/v1/server/shutdown", timeout=15)
        code = process.wait(timeout=90)
        print("Normal server exit", code)
        clio.process = None
        time.sleep(2)
        live = native_processes()
        print("Native after server exit", live)
        if live and app == "mesa":
            # A live ParaView node can persist across a front restart for 30 minutes.
            # Use its documented graceful stop protocol only for our registered node.
            folder = clio.home / "cache" / "mcp-runtime" / "paraview-node"
            for record in folder.glob("*/node*.json"):
                node = json.loads(record.read_text(encoding="utf-8"))
                if node.get("pid") in {pid for pid, _ in live}:
                    print("Requesting native scene save and stop", record.name, node["pid"])
                    record.with_suffix(".stop").write_text("stop")
            for _ in range(30):
                if not native_processes():
                    break
                time.sleep(0.5)
        print("Native remaining before cleanup", native_processes(), "observed", list(seen_native))
        assert code == 0 and not native_processes()
    finally:
        clio.close()
        print("Final native processes", native_processes())


try:
    print("Owned scratch", root, "ports", clio.port, clio.core_port)
    assert not native_processes()
    clio.start()
    assert clio.get("/v1/system/sandbox")["active"]
    with clio.client() as client:
        sid = client.sessions.create(
            title=app, approval_mode="ask", agent="slow" if app == "generic" else None
        ).id
        if app == "generic":
            for case in ("failure", "success", "oversize"):
                if case != "failure":
                    sid = client.sessions.create(title=case, approval_mode="ask", agent="slow").id
                attend(client, sid, "laggard_reindex", {"case": case})
        elif app == "csv":
            tray(client, sid)
        else:
            row = enable("paraview")
            request("PATCH", f"/v1/sessions/{sid}/agent", {"add": [row["plugin_ref"]]})
            assert row["state"]["status"] == "ready" and row["tool_count"]
            data = clio.workspace / "torus.vtk"
            surface(data)
            opened = attend(client, sid, "open_view", {"path": str(data), "scene": "torus"})
            if app == "mesa":
                assert "torus" in opened
                browser_proof(client, sid)
    if app in ("stock", "generic"):
        shutdown()
        clio.start()
        with clio.client() as client:
            try:
                verify(client)
            finally:
                browser_proof(client, records[0][0])
finally:
    if app == "generic":
        for line in clio.log_tail(120000).splitlines():
            if "laggard" in line.lower():
                print("Fixture setup", line[:480].replace(clio.token, "<private>"))
        for path in (clio.home / "state" / "logs" / "mcp").glob("*laggard*.log"):
            print(
                "Fixture stderr",
                path.name,
                path.read_text(encoding="utf-8", errors="replace")[-800:].replace(
                    clio.token, "<private>"
                ),
            )
    for line in clio.log_tail(200000).splitlines():
        if "mcp_prepare_provision_retry" in line:
            print("Build retry", line[:240])
    print(
        "Connector log",
        "\n".join(
            line[:600]
            for line in clio.log_tail(30000).splitlines()
            if app in line.lower() or "provision_failed" in line.lower()
        )[-3500:].replace(clio.token, "<private>"),
    )
    try:
        shutdown()
    finally:
        model.close()
