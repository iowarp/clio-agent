"""Disposable hosted Windows real connector and profile proof."""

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
prefixes = {}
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
                if name == "codex.exe" and "-p" in args and "--" in args:
                    layer = args[args.index("-p") + 1]
                    if any(arg in args for arg in ("paraview", "earthdata", "ase")):
                        prefixes[layer + ".config.toml"] = [
                            p.exe(),
                            *args[1 : args.index("--") + 1],
                        ]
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
    $ErrorActionPreference = "Stop"
    $caps = @{}
    foreach ($item in $env:PROOF_PATHS.Split(';')) {
      if (Test-Path -LiteralPath $item) {
        $a = Get-Acl -LiteralPath $item
        $caps[$item] = @($a.Access | Where-Object {
          ($_.FileSystemRights -band 2) -and $_.AccessControlType -eq 'Allow' -and $_.IdentityReference -like 'S-1-*'
        } | ForEach-Object { $_.IdentityReference.ToString() })
        $keys = foreach ($r in $a.Access) {
          if (($r.FileSystemRights -band 2) -and ($r.IdentityReference -like 'S-1-*' -or $r.IdentityReference -like '*Codex*')) {
            "$($r.IdentityReference.ToString().Split('-')[-1]):$($r.IsInherited)"
          }
        }
        $source = $env:PROOF_PATHS.Split(';')[0]
        $common = @($caps[$source])
        foreach ($child in $env:PROOF_PATHS.Split(';')[1..5]) {
            $common = @($common | Where-Object { $_ -in $caps[$child] })
        }
        Write-Host "Common writable capability count (TMPDIR to .lock): $($common.Count)"
        if ($env:PROOF_MODE -eq 'candidate' -and !$common.Count) { throw 'No common writable capability' }
        Write-Host "ACL $item owner=$($a.Owner) protected=$($a.AreAccessRulesProtected) grants=$keys"
      }
    }
    """
    paths = [temp, root, cache, runtime, lock.parent, lock, *grants, outside]
    subprocess.run(
        ["pwsh", "-NoProfile", "-Command", cmd],
        env={**os.environ, "PROOF_PATHS": ";".join(map(str, paths)), "PROOF_MODE": mode},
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


def exercise(layer):
    prefix = prefixes[layer]
    assert (codex / layer).is_file(), layer
    probe = r"""
from pathlib import Path
import errno, subprocess, sys
owner = subprocess.check_output(['whoami'], text=True).strip().split('\\')[-1].lower()
assert owner == 'codexsandboxonline', owner
paths = list(map(Path, sys.argv[1:]))
for path in paths[:-2]:
    marker = path / 'fenced.txt'
    marker.write_text('test')
    assert marker.read_text() == 'test'
    print('ALLOWED', owner, path)
with paths[-2].open('r+b'):
    print('OPEN_EXISTING', owner, paths[-2])
try:
    (paths[-1] / 'fenced.txt').write_text('not allowed')
except PermissionError as exc:
    assert exc.winerror == 5 or (exc.winerror is None and exc.errno == errno.EACCES), exc
    print('DENIED', owner, paths[-1], 'errno', exc.errno, 'winerror', exc.winerror)
else:
    raise AssertionError('outside write')
"""
    allowed = [workspace, *grants, temp, cache, lock.parent]
    run = subprocess.run(
        [*prefix, sys.executable, "-B", "-c", probe, *allowed, lock, outside],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=60,
    )
    print("REPLAY", layer, run.returncode, run.stdout, run.stderr[-1200:])
    assert run.returncode == 0 and "DENIED" in run.stdout
    assert not (outside / "fenced.txt").exists()
    for folder in allowed:
        assert (folder / "fenced.txt").read_text() == "test"
        (folder / "fenced.txt").unlink()


def boundary():
    from clio_agent.runtime.read_rules import FenceReadSpec
    from clio_agent.runtime.sandbox_codex import (
        compose_codex_spawn,
        composed_layer,
        release_codex_layer,
    )

    territory = base / "policy"
    territory.mkdir()
    private = territory / "private"
    private.mkdir(mode=0o700)
    ordinary = territory / "ordinary"
    missing = territory / "missing"
    blocked = territory / "blocked"
    readonly = territory / "readonly"
    writable = readonly / "child"
    for p in [ordinary, blocked, writable]:
        p.mkdir(parents=True)
    _, argv = compose_codex_spawn(
        [ordinary, territory, private, missing, blocked, writable],
        sys.executable,
        [],
        binary="codex.exe",
        windows_sandbox="elevated",
        read_spec=FenceReadSpec(False, (str(readonly).upper(),), (blocked,)),
    )
    layer = composed_layer(argv)
    try:
        data = tomllib.loads((codex / (layer + ".config.toml")).read_text(encoding="utf8"))
        fs = data["permissions"]["clio"]["filesystem"]
        assert fs[str(blocked)] == "deny" and fs[str(readonly).upper()] == "read"
        assert all(fs[str(p)] == "write" for p in (territory, private, missing, writable))
        assert (str(ordinary) in fs) == (mode == "baseline")
        assert argv[argv.index("-C") + 1] == str(ordinary)
        print("BOUNDARY protected, missing, deny, read barrier, explicit write and cwd retained")
    finally:
        release_codex_layer(layer)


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
    assert prefixes, "connector argv not captured"
    for name in prefixes:
        assert name in layers
        exercise(name)
    acl()
    boundary()
    print("PASS", mode)
finally:
    proc = server.process
    server.close()
    model.close()
    if proc:
        print("SHUTDOWN", proc.returncode)
        assert proc.returncode == 0
