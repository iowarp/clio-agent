"""Hosted-only wheel and runtime-layout discovery. No provider calls."""
import hashlib
import importlib.metadata as md
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import zipfile

import httpx

pin = "3d007198cc09da5e611cb55ecd16c1785e949d20"
source = Path(os.environ["GITHUB_WORKSPACE"])
market = source / "external" / "clio-agent-marketplace"
mode = sys.argv[1]
bundled = mode == "bundled"
base = Path.cwd()
root = base / mode
root.mkdir()
port = 18768 + int(bundled)
url = f"http://127.0.0.1:{port}"
os.environ.update(
    CLIO_AGENT_HOME=str(root / "home"),
    CLIO_RUNTIME_STATE_DIR=str(root / "coordination"),
    CLIO_DEFAULT_WORKSPACE=str(root),
    CLIO_CORE_PORT=str(port + 1000),
    CLIO_ARC_CTE_FILE_CAPACITY="256MB",
    CLIO_AUTH_TOKEN=secrets.token_hex(32),
    CLIO_SERVE_MANAGED="1",
)
print("Owned home", root, "service", port, "core", port+1000)
assert not {"CLIO_DEFAULT_MARKETPLACE", "CLIO_PLUGIN_STORE", "CLIO_USER_DIR"} & os.environ.keys()
if bundled:
    (base / "runtime.json").write_text("{}", encoding="utf-8")
    with zipfile.ZipFile(base / "marketplace" / "bundle.zip") as z:
        state = json.loads(z.read("state.json"))
        head = state["marketplaces"]["clio"]
        print("Archive", head["commit"], len(state["plugins"]), len(state["agents"]), "entries", len(z.namelist()))
        assert head["commit"] == pin and "clio/deep-research" in state["plugins"] and "clio/deep-researcher" in state["agents"]

from clio.marketplace import default
from clio_agent.plugins import prebuilt, service
from clio_agent.connectors.entries import shipped_dir
from clio_kit.component_store import catalogue

for package, expected in (
    ("clio-kit", "278990fcd0f0ba4e2467f60b90e8939da5f2fa59"),
    ("clio-schemas", "fcef21795c7b9839039ced4403f5087016945452"),
):
    dist = md.distribution(package)
    commit = json.loads(dist.read_text("direct_url.json"))["vcs_info"]["commit_id"]
    print("Installed", package, dist.version, commit)
    assert commit == expected
print("Package", service.__file__, default.__file__)
assert all(Path(m.__file__).resolve().is_relative_to(base / "venv") for m in (default,service))
assert pin in default.__doc__ and service.DEFAULT_MARKETPLACE_COMMIT == pin
assert default.DeepResearcher.__shipped__ == "clio/deep-researcher" and default.deep_research.id == "deep-research"
print("Shipped SDK", len(default.__all__), default.DeepResearcher.__shipped__, default.deep_research.subagent_names)
assert shipped_dir().is_relative_to(base / "venv")
def digest(data):
    return hashlib.sha256(data.replace(b"\r\n",b"\n")).hexdigest()
def tree(folder):
    return {f.relative_to(folder).as_posix():digest(f.read_bytes()) for f in folder.rglob("*") if f.is_file() and "__pycache__" not in f.parts}
shipped = tree(shipped_dir())
expected = tree(source / "catalogs" / "connectors")
print("Bundled connector files", len(shipped), len(expected), list(shipped.keys() ^ expected.keys())[:8])
assert shipped == expected and "kicad.yaml" in shipped
kit = catalogue()["artifacts"]
print("Kit components", len(kit), sorted(k for k in kit if k.startswith("server/"))[:7])
assert all(k in kit for k in ("server/ase","server/paraview","server/slicer"))
print("Default source", service.default_marketplace_source(), "prebuilt", prebuilt.runtime_prebuilt_dir())
assert service.default_marketplace_source() == service.DEFAULT_MARKETPLACE_URL
assert prebuilt.has_matching_prebuilt(market="clio", url=service.DEFAULT_MARKETPLACE_URL, commit=pin) == bundled
store = service.PluginService().store
assert not store.marketplaces()
print("Empty store", store.root)
if bundled:
    result = service.PluginService().ensure_default_marketplace()
    print("Adoption", result["prebuilt"], len(result["plugins"]), len(result["agents"]))
    assert result["prebuilt"] is True and not result["pending_trust"]

with (root/"service.log").open("wb") as log:
    process = subprocess.Popen([sys.executable,"-I","-B","-m","clio_agent.ui.cli","serve","--host","127.0.0.1","--port",str(port)],cwd=root,stdout=log,stderr=subprocess.STDOUT)
print("Process", process.pid)
token = os.environ["CLIO_AUTH_TOKEN"]
with httpx.Client(base_url=url, headers={"Authorization":"Bearer "+token}, timeout=90) as http:
    try:
        deadline = time.monotonic()+240
        selected = None
        while time.monotonic()<deadline:
            if process.poll() is not None:
                raise RuntimeError(f"server exited {process.returncode}")
            try:
                response = http.get("/v1/plugins/marketplaces")
            except httpx.ConnectError:
                time.sleep(1)
                continue
            if response.status_code != 503:
                response.raise_for_status()
                selected = next((m for m in response.json()["marketplaces"] if m["name"]=="clio"),None)
                if selected:
                    break
            time.sleep(1)
        print("Live default", selected)
        assert selected and selected["default"] and selected["trusted"] and not selected["pinned"]
        assert selected["commit"] == selected["floor_commit"] == pin and selected["ref"] == "main"
        assert selected["source"] == service.DEFAULT_MARKETPLACE_URL
        plugin_data = http.get("/v1/plugins").raise_for_status().json()
        assert not plugin_data["default_marketplace_error"]
        plugins = plugin_data["plugins"]
        plugin = next(p for p in plugins if p["ref"]=="clio/deep-research")
        print("Live plugins",len(plugins), {k:plugin[k] for k in ("ref","version","flows","trusted","pending_trust","subagents","diagnostics")})
        assert plugin["trusted"] and not plugin["pending_trust"] and "deep-research" in plugin["flows"]
        assert {"critic","researcher"} <= set(plugin["subagents"])
        agents = http.get("/v1/agents").raise_for_status().json()["agents"]
        agent = next(a for a in agents if a["ref"]=="clio/deep-researcher")
        print("Live agents",len(agents),agent["ref"],agent["version"],agent["plugins"])
        resolved = http.get("/v1/agents/resolve",params={"ref":agent["ref"]}).raise_for_status().json()
        print("Resolved",[(f["id"],f["plugin"],f["module"],f["attr"]) for f in resolved["flows"]],resolved["diagnostics"])
        assert not [d for d in resolved["diagnostics"] if d.get("severity")=="error"]
        flow = next(f for f in resolved["flows"] if f["id"]==f["plugin"]=="deep-research")
        plugin_root = Path(flow["root"]).resolve()
        print("Active root",plugin_root)
        assert plugin_root.is_relative_to(store.root.resolve()/"snapshots")
        saved = json.loads((store.root/"state.json").read_text(encoding="utf-8"))
        assert saved["marketplaces"]["clio"]["commit"] == pin
        assert Path(saved["plugins"]["clio/deep-research"]["root"]).resolve()==plugin_root
        for file in ("audit.py","coordinate.py","evidence.py","flows/deep_research.py","prompt/subagents/critic.md","prompt/subagents/researcher.md","report.py"):
            rel = "ai.iowarp.clio/"+file
            raw = subprocess.check_output(["git","-C",str(market),"show",f"{pin}:plugins/deep-research/{rel}"])
            actual = digest((plugin_root/rel).read_bytes())
            print(mode,"active normalized SHA256",file,actual)
            assert actual == digest(raw)
        print("VERIFIED",mode,pin)
    finally:
        if process.poll() is None:
            try:
                http.post("/v1/server/shutdown").raise_for_status()
                process.wait(timeout=90)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                    print("Forced stop",process.pid)
        print("Exited",process.pid,process.returncode)
        for line in (root/"service.log").read_text(errors="replace").splitlines():
            if "marketplace" in line.lower() or "error" in line.lower():
                print(line.replace(token,"<redacted>")[:430])
        assert process.returncode == 0
