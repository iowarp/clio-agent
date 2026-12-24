"""Hosted disposable workspace: REST/V3 + actual live grant locators + disk across restarts."""

import ctypes
import hashlib
import json
import os
import tempfile
from pathlib import Path

import httpx
from conftest import Clio, Model, wait_for

base = Path(os.environ["RUNNER_TEMP"]).resolve() / "folder-proof"
base.mkdir()
first = base / "LabOne"
two = base / "LabTwo"
third = base / "LabThree"
# Match the Web proof's native runner temp for this synthetic folder only.
# The Actions work volume does not generate 8.3 names.
alias_parent = tempfile.TemporaryDirectory(dir=os.environ["TEMP"] if os.name == "nt" else base)
long = Path(alias_parent.name).resolve() / "Distinct Folder With Long Name"
other = base / ("LabTwoOther" if os.name == "nt" else "labtwo")
outside = base / "Outside"
for path in (first, two, third, long, other, outside):
    path.mkdir()
    (path / "marker.txt").write_text(path.name)
assert not os.path.samefile(two, other)
alias = str(two) + os.sep
if os.name == "nt":
    alias = alias[0].lower() + alias[1:]
    buf = ctypes.create_unicode_buffer(4096)
    assert ctypes.windll.kernel32.GetShortPathNameW(str(long), buf, len(buf))
    short = buf.value
    print("8.3", short, long)
    assert "~" in Path(short).name and os.path.samefile(short, long)
else:
    short = str(long) + "/."
    print("case-sensitive", two, other)
model = Model()
server = Clio(
    base,
    model,
    workspace=base / "harness",
    extra_env={
        "CLIO_HOME_VAULT_DIR": str(base / "home-vault"),
        "CLIO_KIT_CACHE_DIR": str(base / "kit"),
    },
)
print("OWNED", base, server.port, server.core_port, model.base_url)
root = "/v1/workspaces"
key = "granted_write_roots"


def start():
    server.start()
    wait_for(lambda: "agent_ready" in server.get("/v1/health")["boot"]["marks"], 90, "ready")
    print("READY", server.starts, server.process.pid, server.get("/v1/system/sandbox")["active"])
    if os.name == "nt":
        assert server.get("/v1/system/sandbox")["active"]


def stop():
    process = server.process
    server.stop()
    print("SHUTDOWN", server.starts, process.returncode)
    assert process.returncode == 0


def api(method, route, body=None, *, params=None, status=200):
    r = httpx.request(
        method,
        server.url + route,
        headers={**server._headers(), "X-GACT-Version": "0.3"},
        json=body,
        params=params,
        timeout=45,
    )
    assert r.status_code == status, (route, r.status_code, r.text[:500])
    return r.json()


def check_folders(row, primary, paths):
    folders = row["source_folders"]
    assert [item["primary"] for item in folders] == [True] + [False] * len(paths), folders
    assert os.path.samefile(row["path"], primary)
    for entry, path in zip(folders, [primary, *paths], strict=True):
        assert os.path.samefile(entry["path"], path), (entry, path)


def grant(folder):
    result = api("POST", url + "/grants", {"kind": "fs_root", "pattern": str(folder)})["grant"]
    assert result["granted"], result
    print("GRANTED", folder, result)


def locator(folder):
    digest = hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:20]
    return ".clio-agent/folders/" + digest


def live(route, folder, allowed):
    listing = api(
        "GET",
        route + "/files",
        params={"directory": locator(folder)},
        status=200 if allowed else 403,
    )
    if allowed:
        assert any(e["path"].endswith("/marker.txt") for e in listing["entries"]), listing


def check(label, primary, paths):
    row = api("GET", url)
    print("WIRE", label, row["source_folders"])
    check_folders(row, primary, paths)
    listed = next(r for r in api("GET", root)["workspaces"] if r["id"] == wid)
    check_folders(listed, primary, paths)
    stored = next(r for r in json.loads(store.read_text())["workspaces"] if r["id"] == wid)
    expected = [str(p.resolve()) for p in paths]
    assert stored["config"].get(key, []) == expected, stored
    assert server.get(url)["config"].get(key, []) == expected
    assert os.path.samefile(stored["root_path"], primary)
    for folder in (first, two, third, long, other, outside):
        live(url, folder, folder in paths)
    print(
        "VERIFIED",
        label,
        "disk, v2, v3, permitted locators",
        [p.name for p in paths],
        "all others 403",
    )


try:
    start()
    wid = server.post(root, {"name": "Lab", "root_path": str(first)})["id"]
    url = root + "/" + wid
    (store,) = [
        p for p in server.home.rglob("workspaces.json") if wid in p.read_text(encoding="utf-8")
    ]
    print("STORE", store)
    grant(two)
    grant(long)
    grant(short)
    grant(other)
    check("added", first, [two, long, other])
    print("PROMOTE", repr(alias))
    check_folders(api("PATCH", url, {"root_path": alias}), two, [long, other])
    check("promoted", two, [long, other])
    grant(two)
    check_folders(api("PATCH", url, {"root_path": str(two)}), two, [long, other])
    check("primary re-grant and alias-only patch", two, [long, other])
    old = server.post(root, {"name": "reuse", "root_path": str(first)})["id"]
    for folder in (two, long, other):
        live(root + "/" + old, folder, False)
    print("OLD ROOT reuse denied prior grants")
    api("PATCH", url, {"root_path": str(first)}, status=409)
    stop()
    start()
    check("restart", two, [long, other])
    check_folders(api("PATCH", url, {"root_path": str(third)}), third, [long, other])
    check("third", third, [long, other])
    check_folders(api("PATCH", url, {"root_path": short}), long, [other])
    check("short promotion", long, [other])
    stop()
    payload = json.loads(store.read_text())
    row = next(r for r in payload["workspaces"] if r["id"] == wid)
    row["config"][key] = [str(long), short, str(other), str(other) + os.sep]
    row["config"]["fixture_setting"] = "unchanged"
    store.write_text(json.dumps(payload))
    start()
    check("legacy dedup before replay", long, [other])
    assert server.get(url)["config"]["fixture_setting"] == "unchanged"
    check_folders(api("PATCH", url, {"root_path": str(third)}), third, [other])
    check("after legacy root change", third, [other])
    result = api(
        "DELETE", url + "/grants", params={"kind": "fs_root", "pattern": str(other) + os.sep}
    )["grant"]
    assert result["revoked"], result
    check("revoked", third, [])
    stop()
    print("PASS workspace identity")
finally:
    server.close()
    model.close()
    alias_parent.cleanup()
