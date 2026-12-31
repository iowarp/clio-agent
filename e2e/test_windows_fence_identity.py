"""Whether fenced programs under accounts of CLIO's own can be kept out of each other's memory.

Temporary. The runs before this one showed that Codex starts programs under accounts CLIO makes, that
access entries then tell them apart, and that a firewall rule for one account closes the way around
CLIO's proxy. Each program could still open the others' processes: Windows puts the person's logon
session in all of their tokens, and their processes are open to it. This tries what would close that:
the first program in the fence closes itself and Codex's runner, then starts the real one without the
session. It prints which such tokens Windows makes, what runs with them and what they can open. It
needs an administrator, so it runs in CI alone, and removes what it makes. The proof of the finished
fence replaces this file.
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
    pytest.mark.timeout(900),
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
    until = time.time() + 240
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

# Who processes are open to, and a program without the shared logon session in its token.
k.GetCurrentProcessId.restype = wt.DWORD
a.GetKernelObjectSecurity.argtypes = [v, wt.DWORD, v, wt.DWORD, v]
a.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [v, wt.DWORD, wt.DWORD, v, v]
a.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wt.LPCWSTR, wt.DWORD, v, v]
a.ConvertStringSidToSidW.argtypes = [wt.LPCWSTR, v]
a.CreateRestrictedToken.argtypes = [v, wt.DWORD, wt.DWORD, v, wt.DWORD, v, wt.DWORD, v, v]
a.SetTokenInformation.argtypes = [v, ct.c_int, v, wt.DWORD]
a.GetSecurityDescriptorDacl.argtypes = [v, v, v, v]
a.SetKernelObjectSecurity.argtypes = [v, wt.DWORD, v]
a.CreateProcessAsUserW.argtypes = [v, wt.LPCWSTR, v, v, v, wt.BOOL, wt.DWORD, v, wt.LPCWSTR, v, v]
k.WaitForSingleObject.argtypes = [v, wt.DWORD]
k.GetExitCodeProcess.argtypes = [v, v]
u = ct.WinDLL("user32", use_last_error=True)
u.GetProcessWindowStation.restype = v
u.GetThreadDesktop.restype = v

def described(handle, what=0x5):
    need = wt.DWORD()
    a.GetKernelObjectSecurity(handle, what, None, 0, ct.byref(need))
    buf = ct.create_string_buffer(max(need.value, 8))
    if not a.GetKernelObjectSecurity(handle, what, buf, len(buf), ct.byref(need)):
        return "error %d" % ct.get_last_error()
    text = wt.LPWSTR()
    a.ConvertSecurityDescriptorToStringSecurityDescriptorW(buf, 1, what, ct.byref(text), None)
    return text.value

class Entry(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("u", wt.DWORD), ("pid", wt.DWORD), ("h", ct.c_size_t), ("m", wt.DWORD),
                ("t", wt.DWORD), ("parent", wt.DWORD), ("p", ct.c_long), ("f", wt.DWORD), ("name", ct.c_wchar * 260)]
k.CreateToolhelp32Snapshot.restype = v
k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [v, v]
def family(pid):
    snap, table, e = k.CreateToolhelp32Snapshot(2, 0), {}, Entry()
    e.size = ct.sizeof(e)
    more = k.Process32FirstW(snap, ct.byref(e))
    while more:
        table[e.pid] = (e.parent, e.name)
        more = k.Process32NextW(snap, ct.byref(e))
    rows = []
    while pid in table and len(rows) < 7:
        rows.append([pid, table[pid][1]])
        pid = table[pid][0]
    return rows
out["open to"] = {}
for who, pid in pids.items():
    for member, name in family(pid):
        h = k.OpenProcess(0x20000, False, member)
        out["open to"]["%s %s %d" % (who, name, member)] = described(h) if h else "error %d" % ct.get_last_error()
out["window station"] = described(u.GetProcessWindowStation())
out["desktop"] = described(u.GetThreadDesktop(k.GetCurrentThreadId()))
buf = info(token, 1)
mine = text(v.from_buffer(buf, 0).value)

class SidRow(ct.Structure):
    _fields_ = [("sid", v), ("attributes", wt.DWORD)]

def rows_of(sids):
    made = (SidRow * max(len(sids), 1))()
    for i, sid in enumerate(sids):
        a.ConvertStringSidToSidW(sid, ct.byref(made[i], SidRow.sid.offset))
    return made

session = out["logon"][0][0]
restricting = [sid for sid, _ in out["restricting"]]
narrowed = [sid for sid in restricting if sid != session]
def new_token(flags, drop, restrict):
    made, off, on = v(), rows_of(drop), rows_of(restrict)
    done = a.CreateRestrictedToken(token, flags, len(drop), off if drop else None, 0, None,
                                   len(restrict), on if restrict else None, ct.byref(made))
    return made if done else "error %d" % ct.get_last_error()

# Which tokens Windows makes from this one. A flag of 8 keeps it restricted for writes alone.
KINDS = {}
out["tokens"] = {}
for flags in (0, 1, 8, 9):
    for off, drop in (("nothing", []), ("everyone", ["S-1-1-0"]), ("session", [session])):
        for on, restrict in (("none", []), ("same", restricting), ("narrowed", narrowed)):
            name = "flags %d without %s restricted to %s" % (flags, off, on)
            KINDS[name] = new_token(flags, drop, restrict)
            made = KINDS[name]
            out["tokens"][name] = made if isinstance(made, str) else {
                "session": [row for row in groups(made, 2) if row[0] == session],
                "restricting": len(groups(made, 11))}

def set_entries(handle, sddl):
    sd = v()
    a.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ct.byref(sd), None)
    return "ok" if a.SetKernelObjectSecurity(handle, 4, sd) else "error %d" % ct.get_last_error()

def open_the_desktop():
    for name, handle in (("station", u.GetProcessWindowStation()), ("desk", u.GetThreadDesktop(k.GetCurrentThreadId()))):
        now = described(handle, 4)
        if mine not in now:
            wider = v()
            a.ConvertStringSecurityDescriptorToSecurityDescriptorW(now + "(A;;GA;;;%s)" % mine, 1, ct.byref(wider), None)
            what = wt.DWORD(4)
            u.SetUserObjectSecurity.argtypes = [v, v, v]
            done = u.SetUserObjectSecurity(handle, ct.byref(what), wider)
            out["opened " + name] = "ok" if done else "error %d" % ct.get_last_error()

def alone(new, argv, keep=False):
    # Runs argv with the token, open to this account alone. Gives its exit code, or its pid.
    sd = v()
    a.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:(A;;GA;;;SY)(A;;GA;;;%s)" % mine, 1, ct.byref(sd), None)
    has, dacl, d = wt.BOOL(), v(), wt.BOOL()
    a.GetSecurityDescriptorDacl(sd, ct.byref(has), ct.byref(dacl), ct.byref(d))
    if not a.SetTokenInformation(new, 6, ct.byref(dacl), ct.sizeof(v)):
        out["default entries error"] = ct.get_last_error()
    start = ct.create_string_buffer(104)
    ct.c_uint32.from_buffer(start).value = 104
    made = ct.create_string_buffer(24)
    attrs = (v * 3)()
    ct.c_uint32.from_buffer(attrs, 0).value = 24
    attrs[1] = sd.value
    line = ct.create_unicode_buffer(subprocess.list2cmdline(argv))
    if not a.CreateProcessAsUserW(new, None, line, attrs, attrs, False, 0x08000000, None, None, start, made):
        return "start error %d" % ct.get_last_error()
    if keep:
        return ct.c_uint32.from_buffer(made, 16).value
    handle = v.from_buffer(made, 0).value
    if k.WaitForSingleObject(handle, 8000):
        return "still running"
    code = wt.DWORD()
    k.GetExitCodeProcess(handle, ct.byref(code))
    return hex(code.value)

ATTACK = '''
import ctypes as ct, json, sys
k = ct.WinDLL("kernel32", use_last_error=True)
k.OpenProcess.restype = ct.c_void_p
rows = {}
for name, pid in json.loads(sys.argv[2]).items():
    for right, mask in (("memory", 0x0410), ("write", 0x0028), ("handles", 0x0040), ("dacl", 0x40000)):
        h = k.OpenProcess(mask, False, pid)
        rows[name + " " + right] = "opened" if h else "error %d" % ct.get_last_error()
json.dump(rows, open(sys.argv[1], "w"))
'''
python = [sys.executable, "-I", "-S", "-c"]
shells = {"python": python + ["1"], "pwsh": ["pwsh", "-NoProfile", "-NonInteractive", "-Command", "exit 5"],
          "powershell": ["powershell", "-NoProfile", "-NonInteractive", "-Command", "exit 5"],
          "cmd": ["cmd", "/c", "exit 5"], "git": ["git", "--version"]}
usable = [name for name, made in KINDS.items() if not isinstance(made, str)]
# Without the session first; one restricted to all but the session may still help with writes.
without = [name for name in usable if "without session" in name]
others = [name for name in usable if "without nothing" in name and "narrowed" in name]
tried_ = without[:3] + others[:1]
out["before the desktop is opened"] = {name: alone(KINDS[name], shells["python"]) for name in tried_}
open_the_desktop()
out["runs"] = {name: {shell: alone(KINDS[name], argv) for shell, argv in shells.items()} for name in tried_}
works = [name for name in tried_ if out["runs"][name]["python"] == "0x0"]
targets = {"%s %s" % (who, name): m for who, pid in pids.items() for m, name in family(pid)[:5]}
# This program closes itself, its launchers and Codex's runner, to its own account too.
out["closed"] = {}
for member, name in family(os.getpid()):
    h = k.OpenProcess(0x40000, False, member)
    out["closed"]["%s %d" % (name, member)] = (
        set_entries(h, "D:(A;;GA;;;SY)(A;;RC;;;OW)") if h else "error %d" % ct.get_last_error())
kept = alone(KINDS[works[0]], python + ["import time; time.sleep(120)"], True) if works else None
json.dump(kept, open(os.path.join(place, other + "-closed.part"), "w"))
os.replace(os.path.join(place, other + "-closed.part"), os.path.join(place, other + "-closed.json"))
for who in pids:
    wait(who + "-closed.json")
    found = json.load(open(os.path.join(place, who + "-closed.json")))
    if isinstance(found, int):
        targets[who + " program"] = found
out["attack"] = {}
for number, name in enumerate(["as it is", *works]):
    found = os.path.join(place, "%s-attack-%d.json" % (other, number))
    argv = python + [ATTACK, found, json.dumps(targets)]
    ended = subprocess.call(argv) if name == "as it is" else alone(KINDS[name], argv)
    out["attack"][name] = json.load(open(found)) if os.path.exists(found) else "ended %s" % ended
import socket
address, port = os.environ["PROBE_HOST"].split(",")
try:
    socket.create_connection((address, int(port)), 3).close()
    out["around the proxy"] = "connected"
except OSError as e:
    out["around the proxy"] = repr(e)
# The address above is this computer's, which a firewall may not look at. This one is reserved for
# documentation (RFC 5737) and reaches nobody: a firewall refuses it at once (10013), else it times out.
try:
    socket.create_connection(("192.0.2.1", 443), 5).close()
    out["to another computer"] = "connected"
except OSError as e:
    out["to another computer"] = repr(e)
out["proxies"] = {k: v for k, v in os.environ.items() if "PROXY" in k.upper()}
tell("done")
"""


def _icacls(*argv: str) -> str:
    done = subprocess.run(["icacls", *argv], capture_output=True, text=True, check=False)
    return (done.stdout + done.stderr).strip()


def _until(path: Path) -> Any:
    deadline = time.monotonic() + 300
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

    def start(name: str, home: Path, writes: list[Path]) -> Any:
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
        said["firewall"] = _shell(
            "Get-NetFirewallProfile | Select-Object Name, Enabled | ConvertTo-Json -Compress;"
            f"$s = (Get-LocalUser {ACCOUNTS['one']}).SID.Value;"
            "New-NetFirewallRule -DisplayName ClioFenceProbe -Direction Outbound -Action Block"
            ' -LocalUser "O:LSD:(A;;CC;;;$s)" | Select-Object DisplayName, Enabled, Status'
            " | ConvertTo-Json -Compress"
        )
        ran["one"] = start("one", tmp_path / "codex-one", [folders["closed/of-one"]])
        ran["two"] = start("two", tmp_path / "codex-two", [folders["closed/of-two"]])
        ran["codex"] = start("codex", codex, [])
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
            f"Remove-LocalUser {ACCOUNTS['one']},{ACCOUNTS['two']}; Remove-LocalGroup {GROUP};"
            "Remove-NetFirewallRule -DisplayName ClioFenceProbe"
        )
        listener.close()
        with capsys.disabled():
            print("\n=== WINDOWS FENCE FACTS ===\n" + json.dumps(said, indent=1) + "\n=== END ===")
