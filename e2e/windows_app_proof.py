"""Hosted-only, synthetic, scripted GACT tool calls. Not a model choice test."""

import hashlib
import json
import math
import os
import re
import time
import uuid
from pathlib import Path

import httpx
import psutil
from conftest import BUSY, Clio, Model, part_text, tool_turn, walk_parts

app = os.environ["APP"]
root = Path(os.environ["RUNNER_TEMP"]) / "app-2380"
model = Model()
clio = Clio(root, model, workspace=root / "workspace")
ws = clio.workspace
assert not {"ASE_MCP_ENV_DIR", "SLICER_MCP_HOME"} & os.environ.keys()


def request(method, route, body):
    response = httpx.request(
        method, clio.url + route, json=body, headers=clio._headers(), timeout=600
    )
    if not response.is_success:
        print(route, response.status_code, response.text[:1200])
    response.raise_for_status()
    return response.json()


def add(*plugins):
    print("Attach", plugins)
    request("PATCH", f"/v1/sessions/{sid}/agent", {"add": list(plugins)})


def enable(name):
    row = request("POST", f"/v1/connectors/{name}/enable", {})
    print(
        "Connector",
        name,
        row["state"],
        row["tool_count"],
        row["plugin_ref"],
        row["outside_sandbox"],
    )
    assert row["state"]["status"] == "ready" and row["tool_count"]
    add(row["plugin_ref"])


def call(tool, **args):
    print("Request", sid, tool, args)
    prompt = "exercise " + tool.replace("_", " ")
    model.play(tool_turn(prompt, tool, args, say="Checking.", then="Received."))
    before = {m.id for m in client.messages.list(sid)}
    start = len(model.requests())
    client.messages.post(sid, prompt)
    deadline = time.monotonic() + 740
    while time.monotonic() < deadline:
        for q in clio.get(f"/v1/permissions?session_id={sid}&status=pending")["permissions"]:
            name = q["tool_call"]["tool_name"]
            print("Question", name, q.get("kind"), q.get("summary"))
            ordinary = q.get("kind") == "external_mcp" or (tool == "shell_bash" and app == "cad")
            if q.get("consent") or not name.endswith(tool) or not ordinary:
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
            break
        time.sleep(0.8)
    else:
        clio.post(f"/v1/sessions/{sid}/cancel")
        raise TimeoutError(tool)
    messages = [m for m in client.messages.list(sid) if m.id not in before]
    for r in model.requests()[start:]:
        if r["after_tool"]:
            print("Delivered", r["after_tool"], str(r["tool_result"])[:1500])
    results = []
    for p in walk_parts(messages):
        if p.type == "tool_result":
            text = part_text(p)
            print("Result", p.tool_name, "error", p.is_error, text[:2400])
            if p.tool_name.endswith(tool) and not p.is_error:
                results.append(text)
    if not results:
        raise RuntimeError(f"No successful {tool} result")
    return "\n".join(results)


def desktop_readback(pipe, path):
    def rpc(method, **params):
        body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode()
        with open(pipe, "r+b", buffering=0) as stream:
            stream.write(len(body).to_bytes(4, "big") + body)
            size = int.from_bytes(stream.read(4), "big")
            assert 0 < size <= 65536
            reply = json.loads(stream.read(size))
            print("Desktop", method, reply)
            return reply["result"]

    info = rpc("moleculeInfo")
    if not info["atomCount"]:
        print("No document from startup; explicitly opening the file in the desktop")
        rpc("openFile", fileName=str(path))
        time.sleep(2)
        info = rpc("moleculeInfo")
    assert info["atomCount"] == 3 and info["bondCount"] == 2
    assert Path(info["fileName"]).samefile(path)
    rpc("saveGraphic", fileName=str(root / "Avogadro-render.png"))


def avogadro(path):
    import ctypes
    from ctypes import wintypes

    from PIL import ImageGrab

    exe = Path(os.environ["AVOGADRO_EXE"])
    print("Desktop handoff", exe, path, hashlib.sha256(path.read_bytes()).hexdigest())
    name = f"avogadro-2380-{uuid.uuid4().hex}"
    pipe = rf"\\.\pipe\{name}"
    print("Owned application pipe", name)
    p = psutil.Popen(
        [str(exe), "--rpc-name", name, "--disable-settings", "--skip-autosave", str(path)],
        cwd=exe.parent,
    )
    print("Launched", p.pid, p.create_time())
    user = ctypes.windll.user32
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    windows = []
    owned = set()
    descendants = set()

    @callback
    def observe(hwnd, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in owned and user.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(512)
            user.GetWindowTextW(hwnd, title, len(title))
            rect = wintypes.RECT()
            user.GetWindowRect(hwnd, ctypes.byref(rect))
            windows.append((hwnd, title.value, (rect.left, rect.top, rect.right, rect.bottom)))
        return True

    try:
        for tick in range(30):
            time.sleep(1)
            assert p.poll() is None, p.returncode
            descendants.update(p.children(recursive=True))
            owned = {p.pid, *(child.pid for child in descendants if child.is_running())}
            windows.clear()
            user.EnumWindows(observe, 0)
            if tick == 12 and windows and os.path.exists(pipe):
                break
            if any(path.name in title for _, title, _ in windows):
                break
        print("Desktop windows", windows)
        time.sleep(3)
        if os.path.exists(pipe):
            from concurrent.futures import ThreadPoolExecutor

            pool = ThreadPoolExecutor(max_workers=1)
            try:
                pool.submit(desktop_readback, pipe, path).result(timeout=25)
            finally:
                pool.shutdown(wait=False)
        else:
            print("No local RPC available on this distribution; checking native title.")
        windows.clear()
        user.EnumWindows(observe, 0)
        print("Final windows", windows)
        for i, (hwnd, _title, rect) in enumerate(windows):
            if rect[2] - rect[0] > 200 and rect[3] - rect[1] > 150:
                user.SetForegroundWindow(hwnd)
                time.sleep(1)
                ImageGrab.grab(bbox=rect, all_screens=True).save(root / f"Avogadro{i}.png")
        assert any(
            path.name in title and not user.IsHungAppWindow(hwnd) for hwnd, title, _ in windows
        )
    finally:
        for hwnd, _, _ in windows:
            if p.is_running():
                user.PostMessageW(hwnd, 0x10, 0, 0)
        _, alive = psutil.wait_procs([p, *descendants], timeout=8)
        for proc in alive:
            if proc.is_running():
                print("Forced shutdown", proc.pid, proc.create_time())
                proc.kill()
        _, alive = psutil.wait_procs(alive, timeout=10)
        assert not alive
        print("Avogadro retired")


def chemistry():
    enable("ase")
    data = ws / "water.xyz"
    data.write_text("3\nSynthetic water\nO 0 0 0\nH 0.96 0 0\nH -0.24 0.93 0\n")
    call("inspect_structure", structure=str(data), measure=[[0, 1], [1, 0, 2]])
    try:
        call(
            "run_ase",
            structure=str(data),
            calculator={"type": "mace", "model": "mace-mp-small"},
            driver="opt",
            run_name="water-mace",
            output_dir=str(ws),
        )
        folder = ws / "chemistry" / "ase" / "water-mace"
        result = json.loads((folder / "result.json").read_text())
        print("Computed", result["calculator"], result["energy"], result.get("optimization"))
        assert result["status"] == "completed" and math.isfinite(result["energy"]["eV"])
        assert result["optimization"]["converged"] and result["calculator"]["type"] == "mace"
        data = folder / "final.xyz"
        assert data.read_text().splitlines()[0].strip() == "3"
        call("inspect_structure", structure=str(data), measure=[[0, 1], [1, 0, 2]])
    finally:
        request(
            "PUT",
            "/v1/connectors/avogadro/values",
            {"values": {"avogadro": os.environ["AVOGADRO_EXE"]}},
        )
        enable("avogadro")
        assert "linux" in call("avogadro_status").lower()
        avogadro(data)


def hydro():
    import pyarrow.parquet as pq

    enable("ocean")
    cast = ws / "synthetic.csv"
    cast.write_text(
        "profile,time,latitude,longitude,pressure,temperature,salinity\n"
        + "".join(
            f"S01,2020-06-01T00:00:00,30,-40,{p},{22 - p / 10},{35 + p / 500}\n"
            for p in (1, 10, 25, 50, 100)
        )
    )
    call("ctd_read", paths=[str(cast)], name="casts", output_dir=str(ws))
    table = next(ws.rglob("casts.parquet"))
    call("teos10", profiles=str(table), output_dir=str(ws))
    out = next(ws.rglob("casts-teos10.parquet"))
    values = pq.read_table(out, columns=["pressure", "SA", "CT", "sigma0"]).to_pylist()
    print("Hydrography", values)
    assert len(values) == 5 and all(math.isfinite(v["sigma0"]) for v in values)
    assert Path(str(out) + ".provenance.json").is_file()


def earth():
    enable("earthdata")
    found = call("search_earth_datasets", search_keywords="MODIS", count=1)
    assert "modis" in found.lower()
    matches = call(
        "search_earth_datagranules",
        short_name="MOD09GA",
        count=1,
        temporal=["2024-01-01", "2024-01-02"],
    )
    assert "mod09ga" in matches.lower()


def manufacturing():
    add("clio/cad", "clio/manufacturing-processes")
    (ws / "model.py").write_text("""import cadquery as cq
import trimesh
part = cq.Workplane("XY").box(24,18,6).faces(">Z").workplane().rect(20,14).cutBlind(-4)
cq.exporters.export(part, "tray.step")
cq.exporters.export(part, "tray.stl")
mesh = trimesh.load_mesh("tray.stl")
print("CAD result",mesh.is_watertight,mesh.volume,mesh.extents,len(mesh.faces))
assert mesh.is_watertight and abs(mesh.volume-1472)<0.01
""")
    call(
        "shell_bash",
        command=r'& $env:CLIO_UV run --no-project --python $env:CLIO_PYTHON --with "cadquery>=2.8" --with trimesh python .\model.py',
        timeout_s=600,
    )
    tray = ws / "tray.stl"
    print("CAD files", tray.stat().st_size, (ws / "tray.step").stat().st_size)
    enable("slicer")
    call("list_printers", vendor="Prusa Research")
    result = call(
        "slicer_slice", model=str(tray), printer="Prusa MK4", material="PLA", quality="0.2 mm"
    )
    assert "layers up to Z 6" in result
    ident = re.search(r"as slice (s[0-9a-f]{10}) ", result)
    assert ident
    call("slicer_layer_stats", slice_id=ident[1], first_layer=0, last_layer=2)


try:
    print("Owned scratch", root, "ports", clio.port, clio.core_port)
    clio.start()
    assert clio.get("/v1/system/sandbox")["active"]
    with clio.client() as client:
        sid = client.sessions.create(title=app, approval_mode="ask").id
        {"ase": chemistry, "ocean": hydro, "earthdata": earth, "cad": manufacturing}[app]()
finally:
    for log in ws.rglob("worker.log"):
        print("Worker log", log.read_text(encoding="utf-8", errors="replace")[-2200:])
    print(
        "Workspace",
        [(str(p.relative_to(ws)), p.stat().st_size) for p in ws.rglob("*") if p.is_file()][:28],
    )
    for log in (clio.home / "state" / "logs" / "mcp").glob("*.log"):
        if log.name.split("-")[0] in (app, "slicer", "avogadro"):
            print(
                "Connector log",
                log.name,
                log.read_text(encoding="utf-8", errors="replace")[-1000:].replace(
                    clio.token, "<private>"
                ),
            )
    process = clio.process
    clio.stop()
    model.close()
    print("Server retired", clio.process is None, "exit", process and process.returncode)
