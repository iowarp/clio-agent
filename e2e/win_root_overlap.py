"""Disposable hosted Windows real connector and profile proof."""

import json
import os
import subprocess
import sys
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
from conftest import Clio, Model, wait_for

mode = sys.argv[1]
temp = Path(os.environ["TMPDIR"]).resolve()
base = temp.parent
root = temp / "app"
workspace = root / "workspace"
cache = root / "home" / "cache"
runtime = cache / "mcp-runtime"
lock = runtime / "uv-cache" / ".lock"
grants = [base / "Lab", base / "LabTwo"]
outside = base / "LabThree"
for directory in [*grants, outside]:
    directory.mkdir()
    (directory / "synthetic.txt").write_text("synthetic")
codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
model = Model()
server = Clio(root, model, workspace=workspace)
layers = {}
seen = set()
stop = threading.Event()
print("OWNED", mode, base, server.port, server.core_port, model.base_url)


def observe():
    while not stop.wait(0.08):
        writers = {p.pid for p in psutil.Process(server.process.pid).children(recursive=True)}
        writers.add(server.process.pid)
        for layer in codex.glob("clio-sb-*-*.config.toml"):
            if int(layer.name.split(".")[0].split("-")[-1]) not in writers:
                continue
            if layer.name in layers:
                continue
            try:
                data = tomllib.loads(layer.read_text(encoding="utf8"))
            except FileNotFoundError:
                continue
            if "clio" not in data["permissions"]:
                continue
            fs = data["permissions"]["clio"]["filesystem"]
            writes = [Path(p) for p, access in fs.items() if access == "write"]
            layers[layer.name] = fs
            print(
                "LAYER",
                layer.name,
                data["windows"],
                "write",
                [str(p) for p in writes],
                "deny",
                sum(x == "deny" for x in fs.values()),
            )
        for p in psutil.Process(server.process.pid).children(recursive=True):
            try:
                key = (p.pid, p.create_time())
                if key in seen:
                    continue
                name = p.name().lower()
                if name not in {"uv.exe", "clio-kit.exe", "codex.exe", "python.exe", "python3.exe"}:
                    continue
                args = p.cmdline()
                role = [
                    a
                    for a in args
                    if a.startswith("clio-sb-")
                    or a in {"--prepare", "paraview", "ase", "earthdata", "sync", "--no-sync"}
                ]
                seen.add(key)
                print("PROC", name, key, p.ppid(), p.username().split("\\")[-1], role)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue


def acl():
    cmd = r"""
    foreach ($item in $env:PROOF_PATHS.Split(';')) {
      if (Test-Path -LiteralPath $item) {
        $a = Get-Acl -LiteralPath $item
        $keys = foreach ($r in $a.Access) {
          if (($r.FileSystemRights -band 2) -and ($r.IdentityReference -like 'S-1-*' -or $r.IdentityReference -like '*Codex*')) {
            "$($r.IdentityReference.ToString().Split('-')[-1]):$($r.IsInherited)"
          }
        }
        Write-Host "ACL $item owner=$($a.Owner) protected=$($a.AreAccessRulesProtected) grants=$keys"
      }
    }
    """
    paths = [temp, root, cache, runtime, lock.parent, lock, *grants, outside]
    subprocess.run(
        ["pwsh", "-NoProfile", "-Command", cmd],
        env={**os.environ, "PROOF_PATHS": ";".join(map(str, paths))},
        check=True,
        timeout=15,
    )


def enable(name):
    print("START", name, time.monotonic())
    row = server.post(f"/v1/connectors/{name}/enable", {}, timeout=300)
    print(
        "ENABLE",
        name,
        time.monotonic(),
        row["state"]["status"],
        row["tool_count"],
        str(row["state"].get("reason"))[:650],
    )
    return row["state"]["status"] == "ready" and row["tool_count"] > 0


try:
    server.start()
    wait_for(lambda: "agent_ready" in server.get("/v1/health")["boot"]["marks"], 90, "ready")
    state = server.get("/v1/system/sandbox")
    print("READY", server.process.pid, state["active"], state["mechanism"])
    assert state["active"] and state["mechanism"] == "codex"
    with ThreadPoolExecutor(max_workers=4) as pool:
        observer = pool.submit(observe)
        try:
            for path in grants:
                response = server.post("/v1/workspaces/ws_default/grants", {"root": str(path)})
                assert response["root"]["granted"], response
            server.post(
                "/v1/sessions",
                {"workspace_id": "ws_default", "title": "synthetic", "approval_mode": "ask"},
            )
            results = list(pool.map(enable, ["paraview", "earthdata", "ase"]))
            acl()
            assert all(results), results
        finally:
            stop.set()
            observer.result()
    assert lock.is_file()
    fleet = []
    for name, fs in layers.items():
        writes = {Path(p) for p, access in fs.items() if access == "write"}
        if not set(grants) <= writes or temp not in writes:
            continue
        assert not any(outside.is_relative_to(p) for p in writes)
        nested = [(a, b) for a in writes for b in writes if a in b.parents]
        print("OVERLAPS", name, len(nested), "temp-cache", (temp, cache) in nested)
        fleet.append((temp, cache) in nested)
    assert fleet and (any(fleet) if mode == "baseline" else not any(fleet)), fleet
    print("PASS", mode)
finally:
    proc = server.process
    server.close()
    model.close()
    if proc:
        print("SHUTDOWN", proc.returncode)
        assert proc.returncode == 0
