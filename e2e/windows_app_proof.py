"""Isolated, hosted-only mechanism probe; scripted calls are not model-choice evidence."""

import ctypes
import hashlib
import json
import os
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
    model.play(tool_turn(prompt, tool, args, say="Checking.", then="Received."))
    before = {m.id for m in client.messages.list(sid)}
    start = len(model.requests())
    client.messages.post(sid, prompt)
    submitted = False
    with ThreadPoolExecutor(max_workers=1) as pool:
        started = time.monotonic()
        deadline = started + (220 if tool != "offer_plugin" else 450)
        report = started + 25
        while time.monotonic() < deadline:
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
                outside = (
                    consent.get("scope") == "connector_outside_sandbox"
                    and consent.get("connector") == app == "kicad"
                )
                ordinary = not consent and name.endswith(tool) and q.get("kind") == "external_mcp"
                if not (outside or ordinary):
                    raise RuntimeError("Unrequested permission")
                clio.post(f"/v1/permissions/{q['id']}", {"action": "allow"})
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
                print("Terminal", done.stop_reason, done.error_info)
                if submitted:
                    submitted.result()
                break
            time.sleep(0.7)
        else:
            diagnostics(client, sid)
            clio.post(f"/v1/sessions/{sid}/cancel")
            raise TimeoutError(tool)
    messages = [m for m in client.messages.list(sid) if m.id not in before]
    for r in model.requests()[start:]:
        if r["after_tool"]:
            print("Delivered", r["after_tool"], str(r["tool_result"])[:1800])
    results = []
    for p in walk_parts(messages):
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
            if p.tool_name.endswith(tool) and not p.is_error:
                results.append(text)
    if not results:
        print(model.journal())
        raise RuntimeError(f"No successful {tool} result")
    return "\n".join(results)


try:
    print("Owned scratch", root, "ports", clio.port, clio.core_port)
    clio.start()
    assert clio.get("/v1/system/sandbox")["active"]
    with clio.client() as client:
        sid = client.sessions.create(title=app, approval_mode="ask").id
        if app == "cache":
            rows = [enable(connector) for connector in ("ase", "avogadro", "paraview")]
            assert all(r["state"]["status"] == "ready" and r["tool_count"] for r in rows)
            raise SystemExit(0)
        if app == "kicad":
            attend(
                client,
                sid,
                "offer_plugin",
                {"plugin": app, "required": True, "reason": "Inspect the synthetic LED board."},
            )
            row = clio.get("/v1/connectors/kicad")
            show(row)
            assert row["outside_sandbox"]["decision"] == "allow"
        else:
            if app == "avogadro":
                ase = enable("ase")
                if os.getenv("AVOGADRO_EXE"):
                    request(
                        "PUT",
                        "/v1/connectors/avogadro/values",
                        {"values": {"avogadro": os.environ["AVOGADRO_EXE"]}},
                    )
            row = enable(app)
            request("PATCH", f"/v1/sessions/{sid}/agent", {"add": [row["plugin_ref"]]})
        assert row["state"]["status"] == "ready" and row["tool_count"]
        if app == "kicad":
            attend(client, sid, "kicad_set_project", {"project_dir": str(clio.workspace)})
            attend(client, sid, "run_drc", {})
            # Follow upstream's Windows GUI qualification: Cairo in the private project only.
            project = os.path.normcase(str(clio.workspace.resolve()))
            tag = hashlib.sha256(project.encode()).hexdigest()[:12]
            for settings in root.parent.rglob("kicad_common.json"):
                if (
                    settings.resolve().is_relative_to(root.parent.resolve())
                    and settings.parents[2].name == tag
                    and settings.parents[3].name == "projects"
                    and settings.parents[4].name == "instance"
                ):
                    private = json.loads(settings.read_text(encoding="utf-8"))
                    private.setdefault("graphics", {})["canvas_type"] = 2
                    settings.write_text(json.dumps(private), encoding="utf-8")
                    print("Selected Cairo for disposable project", settings)
            status = attend(client, sid, "kicad_session_status", {"start": True})
            print(
                "Editors",
                [
                    p.info
                    for p in psutil.process_iter(["name", "pid", "create_time"])
                    if p.info["name"].lower() == "pcbnew.exe"
                ],
            )
            summary = attend(client, sid, "pcb_get_board_summary", {})
            attend(client, sid, "pcb_get_selection", {})
            assert "10.0.8" in status and "clean-led" in status and summary
            assert "launcher_cache_lock_runaway" not in clio.log_path().read_text(errors="replace")
            assert "connector_join_listing_failed" not in clio.log_path().read_text(
                errors="replace"
            )
        elif app == "paraview":
            data = clio.workspace / "sample.vtk"
            data.write_text(
                "# vtk DataFile Version 3.0\nSynthetic\nASCII\nDATASET POLYDATA\n"
                "POINTS 3 float\n0 0 0 1 0 0 0 1 0\nPOLYGONS 1 4\n3 0 1 2\n"
            )
            from PIL import Image

            opened = attend(client, sid, "open_view", {"path": str(data), "scene": "triangle"})
            state = attend(client, sid, "scene_state", {"scene": "triangle"})
            assert "triangle" in opened and "sample.vtk" in state and "6.2" in state
            png = clio.workspace / "triangle.png"
            attend(client, sid, "export_artifact", {"path": str(png), "width": 640, "height": 480})
            with Image.open(png) as image:
                assert image.format == "PNG" and image.size == (640, 480)
                pixels = image.convert("RGB")
                print("Rendered PNG", png.stat().st_size, image.size, pixels.getextrema())
                print(
                    "Triangle and background",
                    pixels.getpixel((230, 320)),
                    pixels.getpixel((15, 15)),
                )
                assert pixels.getpixel((230, 320)) != pixels.getpixel((15, 15))
        else:
            status = attend(client, sid, "avogadro_status", {})
            assert "linux" in status.lower()
            assert ase["state"]["status"] == "ready" and ase["tool_count"]
finally:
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
    clio.stop()
    model.close()
    print("Server retired", clio.process is None)
