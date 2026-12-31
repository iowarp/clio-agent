"""What tells two fenced programs apart on Windows without MXC: facts, printed for a decision.

Temporary: it proves nothing about CLIO. Every program Codex starts there runs under one of two
accounts. The plan is to give each its own access entries by its logon session, which Windows puts
in the access token of what it logs on. This prints whether that holds, and what Codex's own entries
are and how long they stay. The proof of the finished fence replaces this file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from clio_agent.runtime import sandbox
from clio_agent.runtime.read_rules import ReadProfile

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.timeout(600),
    pytest.mark.skipif(os.name != "nt", reason="the accounts of Codex's fence are Windows only"),
]

CHILD = r"""
import ctypes as ct, json, os, subprocess, sys, time
from ctypes import wintypes as wt
place, other = sys.argv[1], sys.argv[2]
a, k = ct.WinDLL("advapi32", use_last_error=True), ct.WinDLL("kernel32", use_last_error=True)
v = ct.c_void_p
k.GetCurrentProcess.restype = v
k.OpenProcess.restype, k.OpenProcess.argtypes = v, [wt.DWORD, wt.BOOL, wt.DWORD]
k.CreateFileW.restype = v
k.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, v, wt.DWORD, wt.DWORD, v]
a.OpenProcessToken.argtypes = [v, wt.DWORD, v]
a.GetTokenInformation.argtypes = [v, ct.c_int, v, wt.DWORD, v]
a.ConvertSidToStringSidW.argtypes = [v, v]
a.LookupPrivilegeValueW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, v]
a.AdjustTokenPrivileges.argtypes = [v, wt.BOOL, v, wt.DWORD, v, v]
out = {"pid": os.getpid()}

def text(sid):
    found = wt.LPWSTR()
    a.ConvertSidToStringSidW(sid, ct.byref(found))
    return found.value

def info(token, kind):
    need = wt.DWORD()
    a.GetTokenInformation(token, kind, None, 0, ct.byref(need))
    buf = ct.create_string_buffer(max(need.value, 8))
    if not a.GetTokenInformation(token, kind, buf, len(buf), ct.byref(need)):
        return None
    return buf

def groups(token, kind):
    buf = info(token, kind)
    if buf is None:
        return "error %d" % ct.get_last_error()
    n = ct.c_uint32.from_buffer(buf).value
    return [
        [text(v.from_buffer(buf, 8 + 16 * i).value), hex(ct.c_uint32.from_buffer(buf, 16 + 16 * i).value)]
        for i in range(n)
    ]

token = v()
a.OpenProcessToken(k.GetCurrentProcess(), 0x000F01FF, ct.byref(token)) or a.OpenProcessToken(
    k.GetCurrentProcess(), 0x0008 | 0x0020, ct.byref(token)
)
out["groups"] = groups(token, 2)
out["restricting"] = groups(token, 11)
out["logon"] = groups(token, 28)
out["who"] = subprocess.run(["whoami"], capture_output=True, text=True).stdout.strip()
out["privileges"] = subprocess.run(["whoami", "/priv"], capture_output=True, text=True).stdout

def tried(path, mode="rb"):
    try:
        with open(path, mode) as f:
            f.read(1) if "r" in mode else f.write(b"x")
        return "ok"
    except OSError as e:
        return "%s %s" % (type(e).__name__, getattr(e, "winerror", None))

def attributes(path):
    n = k.GetFileAttributesW(path)
    return "ok" if n != -1 else "error %d" % k.GetLastError()

def look():
    rows = {}
    for name, path in json.load(open(os.path.join(place, "paths.json"))).items():
        rows[name] = {"read": tried(path), "attributes": attributes(path), "folder": attributes(os.path.dirname(path))}
        rows[name]["append"] = tried(path, "ab")
        rows[name]["new"] = tried(os.path.join(os.path.dirname(path), "new-%d" % os.getpid()), "wb")
    return rows

def tell(stage):
    with open(os.path.join(place, "%s-%s.part" % (other, stage)), "w") as f:
        json.dump(out, f)
    os.replace(f.name, f.name[:-5] + ".json")

def wait(name):
    until = time.time() + 120
    while not os.path.exists(os.path.join(place, name)) and time.time() < until:
        time.sleep(0.2)

out["before"] = look()
tell("up")
wait("entries-made")
out["after"] = look()
pids = json.load(open(os.path.join(place, "pids.json")))
out["other process"] = {}
for who, pid in pids.items():
    if pid != os.getpid():
        for right, mask in (("memory", 0x0410), ("write", 0x0028), ("handles", 0x0040), ("dacl", 0x40000)):
            h = k.OpenProcess(mask, False, pid)
            out["other process"][who + " " + right] = "opened" if h else "error %d" % ct.get_last_error()
luid = (ct.c_byte * 8)()
out["found privilege"] = bool(a.LookupPrivilegeValueW(None, "SeChangeNotifyPrivilege", ct.byref(luid)))
new = (ct.c_byte * 16)()
new[0] = 1
new[4:12] = luid[:]
new[12] = 4  # SE_PRIVILEGE_REMOVED
ct.set_last_error(0)
done = a.AdjustTokenPrivileges(token, False, ct.byref(new), 0, None, None)
out["dropped the bypass of folder checks"] = [bool(done), ct.get_last_error()]
out["without it"] = look()
again = subprocess.run(
    [sys.executable, "-I", "-S", "-c", "print('a child runs')"], capture_output=True, text=True
)
out["a child without it"] = [again.returncode, again.stdout, again.stderr[-300:]]
tell("done")
"""


def _icacls(*argv: str) -> str:
    done = subprocess.run(["icacls", *argv], capture_output=True, text=True, check=False)
    return (done.stdout + done.stderr).strip()


def _until(path: Path) -> Any:
    deadline = time.monotonic() + 120
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.2)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else "it said nothing"


def test_what_tells_two_fenced_programs_apart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = sandbox.install_sandbox()
    assert state.active and state.details["codex"]["implementation"] == "elevated", state
    home = tmp_path / "home"
    folders = {
        name: home / name
        for name in ("work", "closed/of-one", "closed/of-two", "keys", "plain", "by-one", "not-two")
    }
    for name, folder in folders.items():
        folder.mkdir(parents=True)
        (folder / "file").write_text(name, encoding="utf-8")
    work = folders["work"]
    paths = {name: str(folder / "file") for name, folder in folders.items() if name != "work"}
    (work / "paths.json").write_text(json.dumps(paths), encoding="utf-8")

    def listed() -> dict[str, str]:
        rows = {name: _icacls(str(folder)) for name, folder in folders.items()}
        return {**rows, "closed": _icacls(str(home / "closed"))}

    def start(name: str, writes: list[Path], denied: tuple[Path, ...]) -> Any:
        spawn = sandbox.wrap_confined(
            sys.executable,
            ["-I", "-S", "-c", CHILD, str(work), name],
            write_roots=[work, *writes],
            profile=sandbox.PROFILE_SHELL,
            state=state,
            cwd=work,
            read_profile=ReadProfile(denied=denied, roots=tuple(writes)),
        )
        process = subprocess.Popen(
            [spawn.command, *spawn.args],
            cwd=work,
            env=spawn.launch_env(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            **spawn.popen_kwargs,
        )
        return spawn, process

    said: dict[str, Any] = {"at first": listed()}
    closed = home / "closed"
    one = start("one", [folders["closed/of-one"]], (closed,))
    said["one is up"] = _until(work / "one-up.json")
    said["with one"] = listed()
    # The second closes the keys too, which the first may read.
    two = start("two", [folders["closed/of-two"]], (closed, folders["keys"]))
    said["two is up"] = _until(work / "two-up.json")
    said["with two"] = listed()
    # Entries by logon session: one folder for the first alone, one for all but the second.
    ups = {name: said[f"{name} is up"] for name in ("one", "two")}
    logons = {name: up["logon"][0][0] for name, up in ups.items() if isinstance(up, dict)}
    said["logons"] = logons
    if len(logons) == 2:
        by_one, not_two = str(folders["by-one"]), str(folders["not-two"])
        said["made"] = [
            _icacls(by_one, "/inheritance:r", "/grant", f"{os.environ['USERNAME']}:(OI)(CI)(F)"),
            _icacls(by_one, "/grant", f"*{logons['one']}:(OI)(CI)(M)"),
            _icacls(not_two, "/deny", f"*{logons['two']}:(OI)(CI)(RX)"),
        ]
        pids = {name: up["pid"] for name, up in ups.items()}
        (work / "pids.json").write_text(json.dumps(pids), encoding="utf-8")
        said["with entries"] = {name: _icacls(str(folders[name])) for name in ("by-one", "not-two")}
        (work / "entries-made").write_text("", encoding="utf-8")
        for name in logons:
            said[f"{name} is done"] = _until(work / f"{name}-done.json")
    for name, (spawn, process) in {"one": one, "two": two}.items():
        try:
            said[f"{name} printed"] = process.communicate(timeout=60)[0][-2000:]
        except subprocess.TimeoutExpired:
            process.kill()
        spawn.release()
    said["when both ended"] = listed()
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    said["codex home"] = sorted(str(p.relative_to(codex)) for p in codex.rglob("*"))[:200]
    said["accounts"] = subprocess.run(
        ["net", "localgroup", "CodexSandboxUsers"], capture_output=True, text=True, check=False
    ).stdout
    said["profile"] = _icacls(str(Path.home()))
    with capsys.disabled():
        print("\n=== WINDOWS FENCE FACTS ===\n" + json.dumps(said, indent=1) + "\n=== END ===")
    assert len(logons) == 2, said
