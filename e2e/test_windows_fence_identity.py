"""Whether fenced programs can run under accounts of CLIO's own on Windows: facts for a decision.

Temporary. The first run showed that all programs of Codex's elevated fence have one account, one
logon session and each other's memory open, so no access entry can tell two of them apart. This
gives Codex a home of its own for each of two new accounts and prints what then holds. It needs an
administrator, so it runs in CI alone, and removes the accounts. The proof of the finished fence
replaces this file.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import socket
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
    pytest.mark.skipif(
        os.name != "nt" or not os.environ.get("CI"),
        reason="makes accounts, so only on a Windows computer that is thrown away",
    ),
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
import socket
address, port = os.environ["PROBE_HOST"].split(",")
try:
    socket.create_connection((address, int(port)), 3).close()
    out["around the proxy"] = "connected"
except OSError as e:
    out["around the proxy"] = repr(e)
out["proxies"] = {k: v for k, v in os.environ.items() if "PROXY" in k.upper()}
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


ACCOUNTS = {"one": "ClioFenceA", "two": "ClioFenceB"}
GROUP = "ClioFenceWorkers"


def _shell(script: str, **variables: str) -> str:
    done = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **variables},
    )
    return (done.stdout + done.stderr).strip()


def _make(account: str, home: Path, codex: Path) -> Any:
    """An account in Codex's group, and a home in which Codex has it for its own two."""
    password = secrets.token_urlsafe(24) + "aA1!"
    made = _shell(
        "$p = ConvertTo-SecureString $env:P -AsPlainText -Force;"
        "New-LocalUser -Name $env:A -Password $p -PasswordNeverExpires | Out-Null;"
        "Add-LocalGroupMember -Group 'CodexSandboxUsers' -Member $env:A;"
        "Add-LocalGroupMember -SID S-1-5-32-545 -Member $env:A;"
        "Add-Type -AssemblyName System.Security;"
        "$b = [Text.Encoding]::UTF8.GetBytes($env:P);"
        "$x = [Security.Cryptography.ProtectedData]::Protect($b, $null, 'LocalMachine');"
        "'BLOB ' + [Convert]::ToBase64String($x)",
        A=account,
        P=password,
    )
    blob = made.rpartition("BLOB ")[2].strip()
    home.mkdir(parents=True)
    for name in (".sandbox", ".sandbox-bin", ".sandbox-secrets"):
        shutil.copytree(codex / name, home / name)
    file = home / ".sandbox-secrets" / "sandbox_users.json"
    users = json.loads(file.read_text(encoding="utf-8"))
    for kind in ("offline", "online"):
        users[kind].update(username=account, password=blob)
    file.write_text(json.dumps(users), encoding="utf-8")
    return made.replace(blob, f"<{len(blob)} characters>")


def _shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: "<hidden>" if "pass" in k.lower() else _shape(v) for k, v in value.items()}
    return value


def test_programs_run_under_accounts_of_clio(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state = sandbox.install_sandbox()
    assert state.active and state.details["codex"]["implementation"] == "elevated", state
    codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    said: dict[str, Any] = {"files": {}}
    for name in (
        ".sandbox-secrets/sandbox_users.json",
        ".sandbox/setup_marker.json",
        ".sandbox/deny_read_acl_state.json",
        "cap_sid",
    ):
        with contextlib.suppress(OSError, ValueError):
            said["files"][name] = _shape(json.loads((codex / name).read_text(encoding="utf-8")))
    said["codex log"] = [
        line[:300]
        for log in (codex / ".sandbox").glob("*.log")
        for line in log.read_text(encoding="utf-8", errors="replace").splitlines()[-60:]
    ]
    names = ("work", "closed/of-one", "closed/of-two", "by-one", "not-two", "not-workers", "keys")
    folders = {name: tmp_path / "home" / name for name in names}
    for name, folder in folders.items():
        folder.mkdir(parents=True)
        (folder / "file").write_text(name, encoding="utf-8")
    work, closed = folders["work"], tmp_path / "home" / "closed"
    paths = {name: str(folder / "file") for name, folder in folders.items() if name != "work"}
    (work / "paths.json").write_text(json.dumps(paths), encoding="utf-8")
    listener = socket.create_server(("0.0.0.0", 0))
    host = socket.gethostbyname(socket.gethostname())
    monkeypatch.setenv("PROBE_HOST", f"{host},{listener.getsockname()[1]}")

    def start(name: str, home: Path, writes: list[Path], managed: bool = False) -> Any:
        monkeypatch.setenv("CODEX_HOME", str(home))
        began = time.monotonic()
        spawn = sandbox.wrap_confined(
            sys.executable,
            ["-I", "-S", "-c", CHILD, str(work), name],
            write_roots=[work, *writes],
            profile=sandbox.PROFILE_SHELL,
            state=state,
            cwd=work,
            read_profile=ReadProfile(denied=(closed,), roots=tuple(writes)),
        )
        if managed:  # Codex's own proxy, which CLIO has it use with MXC and on Linux
            (layer,) = [arg for arg in spawn.args if arg.startswith("clio-sb-")]
            file = home / f"{layer}.config.toml"
            text = file.read_text(encoding="utf-8")
            file.write_text("[features]\nnetwork_proxy = true\n\n" + text, encoding="utf-8")
        process = subprocess.Popen(
            [spawn.command, *spawn.args],
            cwd=work,
            env={**spawn.launch_env(os.environ), "PROBE_HOST": os.environ["PROBE_HOST"]},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            **spawn.popen_kwargs,
        )
        said[f"{name} is up"] = _until(work / f"{name}-up.json")
        said[f"{name} took"] = round(time.monotonic() - began, 1)
        return spawn, process

    ran = {}
    try:
        said["made"] = {
            name: _make(account, tmp_path / f"codex-{name}", codex)
            for name, account in ACCOUNTS.items()
        }
        said["group"] = _shell(
            f"New-LocalGroup {GROUP} | Out-Null; Add-LocalGroupMember {GROUP} {ACCOUNTS['two']}"
        )
        said["entries"] = [
            _icacls(
                *(str(folders["by-one"]), "/inheritance:r", "/grant"),
                *(f"{os.environ['USERNAME']}:(OI)(CI)(F)", f"{ACCOUNTS['one']}:(OI)(CI)(RX)"),
            ),
            _icacls(str(folders["not-two"]), "/deny", f"{ACCOUNTS['two']}:(OI)(CI)(RX)"),
            _icacls(str(folders["not-workers"]), "/deny", f"{GROUP}:(OI)(CI)(RX)"),
        ]
        ran["one"] = start("one", tmp_path / "codex-one", [folders["closed/of-one"]])
        ran["two"] = start("two", tmp_path / "codex-two", [folders["closed/of-two"]])
        ran["codex"] = start("codex", codex, [])
        ran["managed"] = start("managed", codex, [], managed=True)
        ups = {name: said[f"{name} is up"] for name in ran}
        pids = {name: up["pid"] for name, up in ups.items() if isinstance(up, dict)}
        (work / "pids.json").write_text(json.dumps(pids), encoding="utf-8")
        (work / "entries-made").write_text("", encoding="utf-8")
        for name in pids:
            said[f"{name} is done"] = _until(work / f"{name}-done.json")
        said["listed"] = {name: _icacls(str(folder)) for name, folder in folders.items()}
    finally:
        for name, (spawn, process) in ran.items():
            try:
                said[f"{name} printed"] = process.communicate(timeout=30)[0][-2000:]
            except subprocess.TimeoutExpired:
                process.kill()
            spawn.release()
        said["removed"] = _shell(
            f"Remove-LocalUser {ACCOUNTS['one']},{ACCOUNTS['two']}; Remove-LocalGroup {GROUP}"
        )
        listener.close()
        with capsys.disabled():
            print("\n=== WINDOWS FENCE FACTS ===\n" + json.dumps(said, indent=1) + "\n=== END ===")
