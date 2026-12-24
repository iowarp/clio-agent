import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from importlib import metadata
from pathlib import Path
from urllib.request import urlopen

import clio_kit
from clio_kit.component_source import installed_source
from clio_kit.component_store import INDEX_FILE, artifact_path, catalogue, fetch

rev = "278990fcd0f0ba4e2467f60b90e8939da5f2fa59"
schema = "fcef21795c7b9839039ced4403f5087016945452"
phase = sys.argv[1]
temp = Path(os.environ["RUNNER_TEMP"])
os.environ["CLIO_KIT_CACHE_DIR"] = str(temp / ("kit-" + phase))
os.environ["CLIO_AGENT_HOME"] = str(temp / ("agent-" + phase))
os.environ["CLIO_RUNTIME_STATE_DIR"] = str(temp / ("state-" + phase))
assert not Path(os.environ["CLIO_KIT_CACHE_DIR"]).exists()
source = installed_source()
dist = metadata.distribution("clio-kit")
index = catalogue()
digest = hashlib.sha256(INDEX_FILE.read_bytes()).hexdigest()
print("PHASE", phase, sys.executable, clio_kit.__file__, dist.version, "origin", source, "catalogue", digest, flush=True)
assert dist.version == index["version"] == "2.15.0"
assert Path(clio_kit.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
assert metadata.version("clio-schemas") == "0.9.15"
origin_ok = source is not None and source.commit == rev and source.kind == "git"
baseline = temp / "expected-kit.txt"
if phase == "reference":
    assert origin_ok
    assert json.loads(metadata.distribution("clio-schemas").read_text("direct_url.json"))["vcs_info"]["commit_id"] == schema
    baseline.write_text(digest)
    with urlopen("https://files.pythonhosted.org/packages/b6/9b/cc10f21efa21a7d353ed4335850e6e2b206ce89b1f4fc046dbf8a57f4ca4/clio_kit-2.15.0-py3-none-any.whl", timeout=40) as response:
        wheel = response.read()
    assert hashlib.sha256(wheel).hexdigest() == "9bff9b24ea489f6d29037bffac70eeae91cde9b3c283249a2ac0ea6dda15274a"
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        data = archive.read("clio_kit/_components.json")
        public = json.loads(data)
    print("PUBLIC PyPI catalogue", hashlib.sha256(data).hexdigest(), flush=True)
    for name in ("geo", "slicer"):
        key = index["servers"][name]["artifact"]
        print("DIFFERENCE", name, public["artifacts"][key]["file"], "=>", index["artifacts"][key]["file"])
        assert index["artifacts"][key]["files"] != public["artifacts"][key]["files"]
else:
    assert digest == baseline.read_text(), "launcher catalogue differs from exact git install"
    assert json.loads(dist.read_text("direct_url.json")) == {
        "url": "https://github.com/iowarp/clio-kit.git",
        "vcs_info": {"vcs": "git", "commit_id": rev},
    }
failures = []
if not origin_ok:
    failures.append("missing or mismatched PEP 610 Kit source")
if phase in {"installed", "packed"}:
    from clio_agent.tools.desktop_mcp_runtime import prepare_desktop_stdio
    root = Path(sys.prefix).parent
    assert (root / "runtime.json").is_file()
    def launch(*args):
        exe, argv, env = prepare_desktop_stdio("clio-kit", args, None)
        assert Path(exe).samefile(sys.executable)
        assert env["CLIO_KIT_CACHE_DIR"] == os.environ["CLIO_KIT_CACHE_DIR"]
        assert not env.get("CLIO_KIT_COMPONENT_BASE_URL")
        print("LAUNCH", exe, argv, flush=True)
        p = subprocess.run([exe, *argv], env=env, cwd=temp, capture_output=True, text=True, timeout=480)
        print("OUTCOME", args, p.returncode, p.stderr[-850:], p.stdout[-1050:] if len(args)>1 else len(p.stdout.splitlines()), flush=True)
        if p.returncode:
            failures.append(" ".join(args))
        elif "--prepare" in args:
            result = json.loads(p.stdout)
            assert result["server"] == args[-1] and result["status"] == "prepared"
            assert "is not published" in p.stderr and rev in p.stderr
        return p.stdout
    servers = launch("mcp-server")
    assert all("  - "+name in servers.splitlines() for name in ("geo", "slicer"))
for name in ("geo", "slicer"):
    key = index["servers"][name]["artifact"]
    assert not artifact_path(key).exists()
    if phase in {"installed", "packed"}:
        launch("mcp-server", "--prepare", name)
    else:
        try:
            path = fetch(key)
        except (ValueError, OSError) as error:
            print("FETCH ERROR", key, str(error), flush=True)
            failures.append(key)
        else:
            print("FETCHED", key, path, len(index["artifacts"][key]["files"]), "files", flush=True)
    if artifact_path(key).is_dir():
        files = index["artifacts"][key]["files"]
        for relative, spec in files.items():
            raw = (artifact_path(key) / relative).read_bytes()
            assert len(raw) == spec["size"] and hashlib.sha256(raw).hexdigest() == spec["sha256"]
        print("VERIFIED", phase, key, len(files), "files against pinned catalogue", flush=True)
    else:
        failures.append("not materialized: " + key)
if phase == "installed":
    mirror = temp / "operator-mirror"
    mirror.mkdir()
    os.environ["CLIO_KIT_COMPONENT_BASE_URL"] = mirror.as_uri()
    os.environ["CLIO_KIT_CACHE_DIR"] = str(temp / "mirror-empty")
    key = index["servers"]["geo"]["artifact"]
    for damaged in (False, True):
        if damaged:
            (mirror / index["artifacts"][key]["file"]).write_bytes(b"invalid")
        try:
            fetch(key)
        except ValueError as exc:
            assert ("checksum/size mismatch" if damaged else "Cannot download") in str(exc), exc
            assert not artifact_path(key).exists() and not (temp / "mirror-empty" / "sources").exists()
            print("MIRROR REFUSED", damaged, str(exc)[:225])
        else:
            raise RuntimeError("missing or corrupt mirror silently fell back")
print("SUMMARY", phase, "origin", origin_ok, "failures", failures, flush=True)
if failures:
    raise SystemExit(1)
