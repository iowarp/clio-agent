"""Programs for ``test_windows_process_separation.py``: a launcher, and what it puts in a container.

Temporary, and standard library only, because the contained programs run this file by path.
``host`` stands for CLIO as an ordinary person runs it (no administrator rights); ``battery``,
``stay`` and ``attack`` are what a plugin's process, or one of the agent's commands, would try.
Nothing here judges: each role writes down what happened.
"""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

P, DW, W, B = ct.c_void_p, ct.c_uint32, ct.c_wchar_p, ct.c_int
SIZE = ct.c_size_t
ALL = 0x1FFFFF
SECRET = b"the-secret-in-this-memory"


class _SidAttributes(ct.Structure):
    _fields_ = [("sid", P), ("attributes", DW)]


class _Capabilities(ct.Structure):
    _fields_ = [("container", P), ("items", P), ("count", DW), ("reserved", DW)]


class _SecurityAttributes(ct.Structure):
    _fields_ = [("size", DW), ("descriptor", P), ("inherit", B)]


class _Startup(ct.Structure):
    _fields_ = [
        ("cb", DW),
        ("reserved", W),
        ("desktop", W),
        ("title", W),
        *((name, DW) for name in ("x", "y", "width", "height", "columns", "rows", "fill", "flags")),
        ("show", ct.c_uint16),
        ("reserved_size", ct.c_uint16),
        ("reserved_bytes", P),
        ("stdin", P),
        ("stdout", P),
        ("stderr", P),
    ]


class _StartupEx(ct.Structure):
    _fields_ = [("info", _Startup), ("attributes", P)]


class _Process(ct.Structure):
    _fields_ = [("process", P), ("thread", P), ("pid", DW), ("tid", DW)]


class _JobLimits(ct.Structure):
    _fields_ = [
        ("process_time", ct.c_int64),
        ("job_time", ct.c_int64),
        ("flags", DW),
        ("least", SIZE),
        ("most", SIZE),
        ("active", DW),
        ("affinity", SIZE),
        ("priority", DW),
        ("scheduling", DW),
        ("io", ct.c_uint64 * 6),
        ("sizes", SIZE * 4),
    ]


def _dll(name: str, rows: Mapping[str, tuple[Any, list[Any]]]) -> Any:
    dll = ct.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    for function, (result, arguments) in rows.items():
        entry = getattr(dll, function)
        entry.restype, entry.argtypes = result, arguments
    return dll


class Api:
    """The Windows functions used here, each with its argument types."""

    def __init__(self) -> None:
        self.kernel = _dll(
            "kernel32",
            {
                "GetCurrentProcess": (P, []),
                "OpenProcess": (P, [DW, B, DW]),
                "CloseHandle": (B, [P]),
                "ReadProcessMemory": (B, [P, P, P, SIZE, P]),
                "InitializeProcThreadAttributeList": (B, [P, DW, DW, P]),
                "UpdateProcThreadAttribute": (B, [P, DW, SIZE, P, SIZE, P, P]),
                "CreateJobObjectW": (P, [P, W]),
                "SetInformationJobObject": (B, [P, ct.c_int, P, DW]),
                "AssignProcessToJobObject": (B, [P, P]),
                "ResumeThread": (DW, [P]),
                "WaitForSingleObject": (DW, [P, DW]),
                "GetExitCodeProcess": (B, [P, P]),
                "TerminateProcess": (B, [P, DW]),
                "CreateNamedPipeW": (P, [W, DW, DW, DW, DW, DW, DW, P]),
            },
        )
        self.adv = _dll(
            "advapi32",
            {
                "OpenProcessToken": (B, [P, DW, P]),
                "GetTokenInformation": (B, [P, ct.c_int, P, DW, P]),
                "SetTokenInformation": (B, [P, ct.c_int, P, DW]),
                "CreateRestrictedToken": (B, [P, DW, DW, P, DW, P, DW, P, P]),
                "CreateProcessAsUserW": (B, [P, W, P, P, P, B, DW, P, W, P, P]),
                "ConvertSidToStringSidW": (B, [P, P]),
                "ConvertStringSidToSidW": (B, [W, P]),
                "ConvertStringSecurityDescriptorToSecurityDescriptorW": (B, [W, DW, P, P]),
                "ConvertSecurityDescriptorToStringSecurityDescriptorW": (B, [P, DW, DW, P, P]),
                "GetSecurityDescriptorDacl": (B, [P, P, P, P]),
                "GetSecurityInfo": (DW, [P, ct.c_int, DW, P, P, P, P, P]),
                "SetKernelObjectSecurity": (B, [P, DW, P]),
            },
        )

    def check(self, done: Any, what: str) -> Any:
        if not done:
            raise OSError(f"{what}: error {ct.get_last_error()}")  # type: ignore[attr-defined,unused-ignore]
        return done

    def sid(self, text: str) -> Any:
        found = P()
        self.check(self.adv.ConvertStringSidToSidW(text, ct.byref(found)), f"the SID {text}")
        return found

    def sid_text(self, sid: Any) -> str:
        found = ct.c_wchar_p()
        self.check(self.adv.ConvertSidToStringSidW(sid, ct.byref(found)), "a SID's text")
        return str(found.value)

    def descriptor(self, sddl: str) -> Any:
        found = P()
        convert = self.adv.ConvertStringSecurityDescriptorToSecurityDescriptorW
        self.check(convert(sddl, 1, ct.byref(found), None), f"the descriptor {sddl}")
        return found

    def own_token(self, process: Any = None) -> Any:
        token = P()
        handle = process if process is not None else self.kernel.GetCurrentProcess()
        rights = 0x0008 if process is not None else 0xF01FF
        self.check(self.adv.OpenProcessToken(handle, rights, ct.byref(token)), "a token")
        return token

    def info(self, token: Any, kind: int) -> Any:
        need = DW()
        self.adv.GetTokenInformation(token, kind, None, 0, ct.byref(need))
        buffer = ct.create_string_buffer(max(need.value, 8))
        got = self.adv.GetTokenInformation(token, kind, buffer, len(buffer), ct.byref(need))
        self.check(got, f"token information {kind}")
        return buffer

    def user(self) -> str:
        buffer = self.info(self.own_token(), 1)
        return self.sid_text(P.from_buffer(buffer, 0))

    def logon(self) -> str:
        buffer = self.info(self.own_token(), 28)
        return self.sid_text(P.from_buffer(buffer, 8))

    def sddl_of(self, process: Any) -> str:
        found, text = P(), ct.c_wchar_p()
        code = self.adv.GetSecurityInfo(
            process, 6, 5, None, None, None, None, ct.byref(found)
        )  # a kernel object; its owner and its access list
        if code:
            return f"error {code}"
        convert = self.adv.ConvertSecurityDescriptorToStringSecurityDescriptorW
        self.check(convert(found, 1, 5, ct.byref(text), None), "a descriptor's text")
        return str(text.value)

    def sddl_of_pid(self, pid: int) -> str:
        handle = self.kernel.OpenProcess(0x20000, False, pid)
        if not handle:
            return f"error {ct.get_last_error()}"  # type: ignore[attr-defined,unused-ignore]
        try:
            return self.sddl_of(handle)
        finally:
            self.kernel.CloseHandle(handle)


def package_sid(name: str) -> str:
    """The SID Windows derives from a container's name."""
    digest = hashlib.sha256(name.lower().encode("utf-16-le")).digest()
    parts = [int.from_bytes(digest[i : i + 4], "little") for i in range(0, 28, 4)]
    return "S-1-15-2-" + "-".join(map(str, parts))


def capability_sid(name: str) -> str:
    """The SID Windows derives from a capability's name."""
    digest = hashlib.sha256(name.upper().encode("utf-16-le")).digest()
    parts = [int.from_bytes(digest[i : i + 4], "little") for i in range(0, 32, 4)]
    return "S-1-15-3-1024-" + "-".join(map(str, parts))


class Started(NamedTuple):
    """A program that was started."""

    pid: int
    process: Any
    job: Any
    output: Path
    at: float


def start(
    api: Api,
    argv: Sequence[str],
    *,
    output: Path,
    cwd: Path,
    env: Mapping[str, str],
    package: str = "",
    capabilities: Sequence[str] = (),
    less: bool = False,
    closed: bool = True,
    ordinary_person: bool = False,
) -> Started:
    """Start ``argv``: in the container ``package``, or as a person without administrator rights.

    ``closed`` gives the process and everything it starts an access list with the person, the
    system and the container only, so without the logon session every program of theirs shares.
    """
    user, logon = api.user(), api.logon()
    token = P()
    flags = 0x4 if ordinary_person else 0x1  # without administrators; without privileges
    made = api.adv.CreateRestrictedToken(
        api.own_token(), flags, 0, None, 0, None, 0, None, ct.byref(token)
    )
    api.check(made, "CreateRestrictedToken")
    around = f"(A;;GA;;;{user})(A;;GA;;;SY)"
    default = f"D:{around}(A;;GXGR;;;{logon})" if ordinary_person else f"D:{around}"
    if ordinary_person:
        owner = P(api.sid(user).value)
        api.check(api.adv.SetTokenInformation(token, 4, ct.byref(owner), 8), "the owner")
        medium = _SidAttributes(api.sid("S-1-16-8192").value, 0x20)
        done = api.adv.SetTokenInformation(token, 25, ct.byref(medium), ct.sizeof(medium))
        api.check(done, "the integrity level")
    if ordinary_person or closed:
        present, acl, defaulted = B(), P(), B()
        descriptor = api.descriptor(default)
        api.check(
            api.adv.GetSecurityDescriptorDacl(
                descriptor, ct.byref(present), ct.byref(acl), ct.byref(defaulted)
            ),
            "the access list",
        )
        api.check(api.adv.SetTokenInformation(token, 6, ct.byref(acl), 8), "the default list")

    import msvcrt  # noqa: PLC0415 - Windows only

    into, nothing = open(output, "wb"), open(os.devnull, "rb")  # noqa: SIM115
    handles = [msvcrt.get_osfhandle(f.fileno()) for f in (nothing, into)]  # type: ignore[attr-defined,unused-ignore]
    for handle in handles:
        os.set_handle_inheritable(handle, True)  # type: ignore[attr-defined,unused-ignore]
    inherited = (P * 2)(*handles)
    attributes: list[tuple[int, Any, int]] = [(0x20002, inherited, ct.sizeof(inherited))]
    kept: list[Any] = []
    if package:
        rows = (_SidAttributes * max(len(capabilities), 1))()
        for row, text in zip(rows, capabilities, strict=False):
            row.sid, row.attributes = api.sid(text).value, 4
        contained = _Capabilities(
            api.sid(package).value, ct.cast(rows, P).value, len(capabilities), 0
        )
        kept += [rows, contained]
        attributes.append((0x20009, ct.byref(contained), ct.sizeof(contained)))
        if less:
            opt_out = DW(1)
            attributes.append((0x2000F, ct.byref(opt_out), 4))
    size = SIZE()
    api.kernel.InitializeProcThreadAttributeList(None, len(attributes), 0, ct.byref(size))
    block = ct.create_string_buffer(size.value)
    done = api.kernel.InitializeProcThreadAttributeList(block, len(attributes), 0, ct.byref(size))
    api.check(done, "the attribute list")
    for number, value, length in attributes:
        done = api.kernel.UpdateProcThreadAttribute(block, 0, number, value, length, None, None)
        api.check(done, f"the attribute {number:#x}")

    info = _StartupEx()
    info.info.cb, info.info.flags = ct.sizeof(info), 0x100
    info.info.stdin, info.info.stdout, info.info.stderr = handles[0], handles[1], handles[1]
    info.attributes = ct.cast(block, P).value
    security = None
    if package and closed:
        sddl = f"D:P(A;;{ALL:#x};;;{user})(A;;{ALL:#x};;;SY)(A;;{ALL:#x};;;{package})"
        security = ct.byref(
            _SecurityAttributes(ct.sizeof(_SecurityAttributes), api.descriptor(sddl).value, False)
        )
    text = "".join(f"{key}={value}\0" for key, value in sorted(env.items())) + "\0"
    variables = ct.create_unicode_buffer(text, len(text) + 1)
    line = ct.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
    found = _Process()
    at = time.perf_counter()
    done = api.adv.CreateProcessAsUserW(
        *(token, None, line, security, security, True),
        0x80000 | 0x400 | 0x08000000 | 0x4,  # attributes, Unicode, no window, suspended
        *(variables, str(cwd), ct.byref(info), ct.byref(found)),
    )
    api.check(done, "CreateProcessAsUserW")
    into.close()
    nothing.close()
    job = api.kernel.CreateJobObjectW(None, None)
    limits = _JobLimits(flags=0x2000)  # all of it ends with the job
    api.kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits))
    api.kernel.AssignProcessToJobObject(job, found.process)
    api.kernel.ResumeThread(found.thread)
    api.kernel.CloseHandle(found.thread)
    api.kernel.CloseHandle(token)
    del kept
    return Started(found.pid, found.process, job, output, at)


def finish(api: Api, started: Started, timeout: float = 90) -> dict[str, Any]:
    """Wait for it: its exit code, its output and the seconds it took."""
    late = api.kernel.WaitForSingleObject(started.process, int(timeout * 1000)) != 0
    took = round(time.perf_counter() - started.at, 2)
    code = DW()
    api.kernel.GetExitCodeProcess(started.process, ct.byref(code))
    api.kernel.CloseHandle(started.job)
    text = started.output.read_bytes().decode("utf-8", "replace")
    row: dict[str, Any] = {"exit": "it did not end" if late else hex(code.value), "s": took}
    try:
        return {**row, "said": json.loads(text)}
    except ValueError:
        return {**row, "said": text[-1500:]}


# ---- what the contained programs try --------------------------------------------------------


def tried(what: Callable[[], Any]) -> Any:
    try:
        found = what()
    except Exception as exc:  # noqa: BLE001 - a fact either way
        number = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
        return f"{type(exc).__name__} {number} {'' if number else str(exc)[:200]}".strip()
    return "ok" if found is None else found


def _read(path: str) -> None:
    with open(path, "rb") as file:
        file.read(1)


def _write(path: str, mode: str) -> None:
    with open(path, mode) as file:
        file.write(b"x")


def look(paths: Mapping[str, str]) -> dict[str, Any]:
    """What can be done with each file, one line a file: read, append, make one beside it, list."""
    rows = {}
    for name, path in paths.items():
        beside = os.path.join(os.path.dirname(path), f"new-{os.getpid()}")
        steps: dict[str, Callable[[], Any]] = {
            "read": lambda p=path: _read(p),  # type: ignore[misc]
            "append": lambda p=path: _write(p, "ab"),  # type: ignore[misc]
            "new": lambda p=beside: _write(p, "wb"),  # type: ignore[misc]
            "list": lambda p=path: len(os.listdir(os.path.dirname(p))) and None,  # type: ignore[misc]
            "acl": lambda p=path: _own_entry(p),  # type: ignore[misc]
        }
        rows[name] = ", ".join(f"{step} {tried(act)}" for step, act in steps.items())
    return rows


def _own_entry(path: str) -> str:
    """Whether the program can give itself access, as the owner of a file could."""
    done = subprocess.run(
        ["icacls", path, "/grant", "*S-1-15-2-1:(R)"], capture_output=True, check=False
    )
    return str(done.returncode)


def open_processes(api: Api, pids: Mapping[str, int]) -> dict[str, str]:
    """Which rights over each process are given: its memory, its handles, its access list."""
    rights = {"memory": 0x0410, "write": 0x0028, "handles": 0x0040, "list": 0x40000, "end": 0x1}
    rows = {}
    for name, pid in pids.items():
        said = []
        for right, mask in rights.items():
            handle = api.kernel.OpenProcess(mask, False, pid)
            error = ct.get_last_error()  # type: ignore[attr-defined,unused-ignore]
            said.append(f"{right} {'OPENED' if handle else error}")
            if handle:
                api.kernel.CloseHandle(handle)
        rows[name] = ", ".join(said)
    return rows


def _connect(host: str, port: int) -> str:
    started = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=6) as link:
            link.sendall(b"hello")
            said = f"CONNECTED, answer {link.recv(5)!r}"
    except OSError as exc:
        said = f"{type(exc).__name__} {getattr(exc, 'winerror', None) or exc.errno}"
    return f"{said} ({time.perf_counter() - started:.1f} s)"


def _datagram(host: str, port: int) -> str:
    question = bytes.fromhex("abcd01000001000000000000076578616d706c6503636f6d0000010001")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as link:
        link.settimeout(4)
        link.sendto(question, (host, port))
        return f"ANSWERED {len(link.recvfrom(512)[0])} bytes"


def _echo_server() -> int:
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            link, _ = server.accept()
            with link:
                link.sendall(link.recv(5))

    threading.Thread(target=serve, daemon=True).start()
    return int(server.getsockname()[1])


def network(ports: Mapping[str, int]) -> dict[str, Any]:
    rows: dict[str, Any] = {
        "1.1.1.1:443": _connect("1.1.1.1", 443),
        "1.1.1.1:80": _connect("1.1.1.1", 80),
        "[2606:4700:4700::1111]:443": _connect("2606:4700:4700::1111", 443),
        "udp 1.1.1.1:53": tried(lambda: _datagram("1.1.1.1", 53)),
        "a name": tried(lambda: socket.getaddrinfo("example.com", 443)[0][4][0]),
        "a file share": tried(lambda: os.listdir(r"\\localhost\c$")[:2]),
        "a server of its own": _connect("127.0.0.1", _echo_server()),
    }
    for name, port in ports.items():
        rows[name] = _connect("127.0.0.1", port)
    return rows


def through_pipe(address: str) -> str:
    from multiprocessing.connection import Client  # noqa: PLC0415

    started = time.perf_counter()
    with Client(address, family="AF_PIPE") as link:
        opened = time.perf_counter() - started
        begun = time.perf_counter()
        for _ in range(200):
            link.send_bytes(b"x")
            link.recv_bytes()
        turn = (time.perf_counter() - begun) / 200
        chunk, begun = b"x" * 65536, time.perf_counter()
        for _ in range(512):
            link.send_bytes(chunk)
            link.recv_bytes()
        rate = 32 / (time.perf_counter() - begun)
    return f"opened in {opened * 1000:.1f} ms, {turn * 1e6:.0f} us a turn, {rate:.0f} MB/s echoed"


_LOCAL_PIPES = r"""
import _winapi
made = _winapi.CreateNamedPipe
def local(name, *rest):
    return made(name.replace("\\\\.\\pipe\\", "\\\\.\\pipe\\LOCAL\\", 1), *rest)
_winapi.CreateNamedPipe = local
_create = _winapi.CreateFile
def opened(name, *rest):
    if name.startswith("\\\\.\\pipe\\") and "LOCAL" not in name:
        name = name.replace("\\\\.\\pipe\\", "\\\\.\\pipe\\LOCAL\\", 1)
    return _create(name, *rest)
_winapi.CreateFile = opened
"""
_ASYNC = r"""
import asyncio, sys
async def main():
    pipes = {"stdin": asyncio.subprocess.PIPE, "stdout": asyncio.subprocess.PIPE}
    child = await asyncio.create_subprocess_exec(sys.executable, "-I", "-S", "-c", "print('ok')", **pipes)
    print((await child.communicate())[0].decode().strip())
asyncio.run(main())
"""
_TEMPORARY = r"""
import os, tempfile
folder = tempfile.mkdtemp()
print("made", end=" ")
open(os.path.join(folder, "x"), "w").write("x")
print("ok", tempfile.gettempdir())
"""
_PLAIN_TEMPORARY = r"""
import os
real = os.mkdir
os.mkdir = lambda path, mode=0o777, **rest: real(path, 0o777 if mode == 0o700 else mode, **rest)
"""
_NODE_CHILD = (
    "const r=require('child_process').spawnSync(process.execPath,['-e','console.log(7)']);"
    "console.log(r.error?String(r.error):'ok '+r.stdout)"
)


def programs(work: str) -> dict[str, Any]:
    """Whether what a plugin's server uses starts and works, and the seconds each took."""
    python, git = sys.executable, ["git", "-c", "safe.directory=*", "-C", work]
    script = os.path.join(work, "main.js")
    with open(script, "w", encoding="utf-8") as file:
        file.write("console.log('ok', require('fs').realpathSync(__filename))")
    rows: dict[str, list[str]] = {
        "cmd": ["cmd", "/d", "/c", "echo ok"],
        "powershell": ["powershell", "-NoProfile", "-Command", "Write-Output ok; Get-Date"],
        "pwsh": ["pwsh", "-NoProfile", "-Command", "Write-Output ok"],
        "python": [python, "-I", "-S", "-c", "print('ok')"],
        "python packages": [python, "-I", "-c", "import fastmcp, pydantic, h5py; print('ok')"],
        "python asyncio child": [python, "-I", "-c", _ASYNC],
        "python asyncio child, local pipes": [python, "-I", "-c", _LOCAL_PIPES + _ASYNC],
        "python temporary folder": [python, "-I", "-S", "-c", _TEMPORARY],
        "python temporary folder, plain": [
            *(python, "-I", "-S", "-c", _PLAIN_TEMPORARY + _TEMPORARY),
        ],
        "git version": ["git", "--version"],
        "git init": [*git, "init", "-q"],
        "git commit": [
            *(*git, "-c", "user.name=a", "-c", "user.email=a@b", "-c", "commit.gpgsign=false"),
            *("commit", "-q", "--allow-empty", "-m", "one"),
        ],
        "git log": [*git, "log", "--oneline"],
        "bash": [r"C:\Program Files\Git\bin\bash.exe", "-c", "echo ok"],
        "node": ["node", "-e", "console.log('ok')"],
        "node script": ["node", script],
        "node child": ["node", "-e", _NODE_CHILD],
        "npm": ["cmd", "/d", "/c", "npm --version"],
        "uv": ["uv", "--version"],
        "uv venv": [
            *("uv", "venv", "--offline", "--python", python),
            *("--cache-dir", os.path.join(work, "uv-cache"), os.path.join(work, "venv")),
        ],
        "whoami": ["whoami", "/groups", "/fo", "csv", "/nh"],
    }
    said: dict[str, Any] = {}
    for name, argv in rows.items():
        begun = time.perf_counter()
        try:
            done = subprocess.run(
                argv, capture_output=True, cwd=work, timeout=45, check=False, stdin=-3
            )
            text = (done.stdout + done.stderr).decode("utf-8", "replace").strip()
            row = f"exit {done.returncode}: {text[:1500] if name == 'whoami' else text[-300:]}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            row = f"{type(exc).__name__} {getattr(exc, 'winerror', '')}"
        said[name] = f"{time.perf_counter() - begun:.2f} s, {row}"
    return said


def battery(conf: Mapping[str, Any]) -> dict[str, Any]:
    api = Api()
    token = api.own_token(api.kernel.GetCurrentProcess())
    out: dict[str, Any] = {
        "pid": os.getpid(),
        "in a container": tried(lambda: DW.from_buffer(api.info(token, 29)).value),
        "integrity": tried(lambda: api.sid_text(P.from_buffer(api.info(token, 25), 0))),
        "own process": tried(lambda: api.sddl_of_pid(os.getpid())),
        "TEMP": os.environ.get("TEMP"),
        "LOCALAPPDATA": os.environ.get("LOCALAPPDATA"),
        "files": tried(lambda: look(conf["paths"])),
        "folders on the way": {p: tried(lambda p=p: os.lstat(p) and None) for p in conf["way"]},
        "processes": tried(lambda: open_processes(api, conf["pids"])),
        "network": tried(lambda: network(conf["ports"])),
        "pipes": {k: tried(lambda v=v: through_pipe(v)) for k, v in conf["pipes"].items()},
    }
    if conf.get("programs"):
        out["programs"] = tried(lambda: programs(conf["work"]))
    return out


def stay(conf: Mapping[str, Any]) -> None:
    """Be another plugin's process: a secret in memory, a server, a child; until told to end."""
    held = bytearray(SECRET)
    child = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(500)"])
    tell(Path(conf["up"]), {"port": _echo_server(), "pid": os.getpid(), "child": child.pid})
    wait_for(Path(conf["until"]), 500)
    child.kill()
    del held


def closed(conf: Mapping[str, Any]) -> None:
    """An ordinary process of the person's that has taken the logon session off its access list."""
    api = Api()
    rows = f"D:P(A;;{ALL:#x};;;{api.user()})(A;;{ALL:#x};;;SY)"
    handle = api.kernel.GetCurrentProcess()
    api.check(api.adv.SetKernelObjectSecurity(handle, 4, api.descriptor(rows)), "closing itself")
    stay(conf)


def attack(conf: Mapping[str, Any]) -> dict[str, Any]:
    """Try to open every process there is, again and again, while others start."""
    api = Api()
    opened: dict[int, int] = {}
    tell(Path(conf["ready"]), {})
    wait_for(Path(conf["go"]), 200)
    end, sweeps = time.monotonic() + conf["seconds"], 0
    while time.monotonic() < end:
        sweeps += 1
        for pid in range(4, 80000, 4):
            if pid in opened or pid == os.getpid():
                continue
            if handle := api.kernel.OpenProcess(0x0010, False, pid):
                api.kernel.CloseHandle(handle)
                opened[pid] = sweeps
    return {"sweeps": sweeps, "opened": sorted(opened)}


# ---- CLIO's side of it ----------------------------------------------------------------------


def tell(path: Path, what: Any) -> None:
    part = path.with_suffix(".part")
    part.write_text(json.dumps(what), encoding="utf-8")
    os.replace(part, path)


def wait_for(path: Path, seconds: float) -> Any:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        time.sleep(0.05)
    raise TimeoutError(f"{path.name} did not come in {seconds:.0f} s")


def grant(path: str, sid: str, rights: str) -> str:
    begun = time.perf_counter()
    done = subprocess.run(
        ["icacls", path, "/grant", f"*{sid}:{rights}", "/C", "/Q"],
        capture_output=True,
        text=True,
        check=False,
    )
    said = (done.stdout + done.stderr).strip().splitlines()
    return f"exit {done.returncode}, {time.perf_counter() - begun:.2f} s, {said[-1:]}"


def _serve_pipe(api: Api, address: str, package: str) -> None:
    """A named pipe that only the container ``package`` and the person open; it echoes."""
    import _winapi  # noqa: PLC0415 - Windows only
    from multiprocessing.connection import PipeConnection  # type: ignore[attr-defined,unused-ignore]  # noqa: PLC0415

    sddl = f"D:P(A;;GA;;;{api.user()})(A;;GRGW;;;{package})S:(ML;;NW;;;LW)"
    security = _SecurityAttributes(
        ct.sizeof(_SecurityAttributes), api.descriptor(sddl).value, False
    )

    def echo(link: Any) -> None:
        try:
            while True:
                link.send_bytes(link.recv_bytes())
        except (EOFError, OSError):
            link.close()

    def serve() -> None:
        while True:
            handle = api.kernel.CreateNamedPipeW(
                address, 0x40000003, 0xE, 255, 65536, 65536, 0, ct.byref(security)
            )
            if handle in (None, ct.c_void_p(-1).value):
                print(f"no pipe: {ct.get_last_error()}", file=sys.stderr)  # type: ignore[attr-defined,unused-ignore]
                return
            waiting: Any = _winapi.ConnectNamedPipe(handle, overlapped=True)  # type: ignore[attr-defined,unused-ignore]
            waiting.GetOverlappedResult(True)
            threading.Thread(target=echo, args=(PipeConnection(handle),), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()


def _profile(name: str, *, remove: bool = False) -> str:
    env = ct.WinDLL("userenv")  # type: ignore[attr-defined,unused-ignore]
    if remove:
        env.DeleteAppContainerProfile.argtypes = [W]
        return hex(env.DeleteAppContainerProfile(name) & 0xFFFFFFFF)
    found = P()
    env.CreateAppContainerProfile.argtypes = [W, W, W, P, DW, P]
    code = env.CreateAppContainerProfile(name, name, "CLIO", None, 0, ct.byref(found))
    return f"{code & 0xFFFFFFFF:#x} {Api().sid_text(found) if found else ''}"


def _derived(name: str) -> list[str]:
    base = ct.WinDLL("kernelbase")  # type: ignore[attr-defined,unused-ignore]
    groups, group_count, sids, count = P(), DW(), P(), DW()
    base.DeriveCapabilitySidsFromName.argtypes = [W, P, P, P, P]
    done = base.DeriveCapabilitySidsFromName(
        name, ct.byref(groups), ct.byref(group_count), ct.byref(sids), ct.byref(count)
    )
    if not done:
        return ["it failed"]
    rows = ct.cast(sids, ct.POINTER(P))
    return [Api().sid_text(P(rows[i])) for i in range(count.value)]


def host(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Everything CLIO would do, without administrator rights, in the order it would."""
    api, out = Api(), {}
    base, mark = Path(plan["base"]), uuid.uuid4().hex[:8]
    notes, python = base / "notes", sys.executable
    names = {key: f"clio.fence.{mark}.{key}" for key in ("a", "b", "never")}
    packages = {key: package_sid(name) for key, name in names.items()}
    cap = {key: capability_sid(f"clio.{mark}.{key}") for key in ("work", "a", "b", "sign-in")}
    runtime, way = plan["runtime"], plan["way capability"]
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}

    def step(name: str, act: Callable[[], Any]) -> Any:
        begun = time.perf_counter()
        try:
            out[name] = act()
        except Exception:  # noqa: BLE001 - the other facts are still wanted
            out[name] = traceback.format_exc()[-1500:]
        out[f"{name}: seconds"] = round(time.perf_counter() - begun, 2)
        return out[name]

    def contained(
        who: str,
        argv: Sequence[str],
        tag: str,
        *,
        without: Sequence[str] = (),
        extra: Sequence[str] = (),
        less: bool = False,
        closed: bool = True,
    ) -> Started:
        given = [runtime, way, cap["work"], *((cap[who],) if who in cap else ()), *extra]
        given += [cap["sign-in"]] if who == "a" else []
        return start(
            api,
            argv,
            output=notes / f"{tag}.out",
            cwd=base / "work",
            env=env,
            package=packages[who],
            capabilities=[sid for sid in given if sid not in without],
            less=less,
            closed=closed,
        )

    def role(name: str, conf: Mapping[str, Any], tag: str) -> list[str]:
        path = base / "work" / f"{tag}.json"
        tell(path, conf)
        return [python, "-I", "-B", __file__, name, str(path)]

    out["the host"] = {
        "administrator": bool(ct.WinDLL("shell32").IsUserAnAdmin()),  # type: ignore[attr-defined,unused-ignore]
        "process": api.sddl_of_pid(os.getpid()),
        "windows": sys.getwindowsversion()[:5],  # type: ignore[attr-defined,unused-ignore]
    }
    step("profiles", lambda: {key: _profile(names[key]) for key in ("a", "b")})
    out["SIDs worked out"] = {**packages, "work": cap["work"]}
    step("SIDs derived", lambda: {"work": _derived(f"clio.{mark}.work")})
    whole = "(OI)(CI)"
    step(
        "entries",
        lambda: {
            "work": grant(str(base / "work"), cap["work"], f"{whole}(M)"),
            "own-a": grant(str(base / "closed" / "own-a"), cap["a"], f"{whole}(M)"),
            "own-b": grant(str(base / "closed" / "own-b"), cap["b"], f"{whole}(M)"),
            "sign-in-a": grant(str(base / "closed" / "sign-in-a"), cap["sign-in"], f"{whole}(RX)"),
            "on the way": grant(str(base / "closed"), way, "(RA,RC,S,X)"),
            "a folder of 5000 files": grant(str(base / "many"), cap["a"], f"{whole}(RX)"),
        },
    )
    echo = ["cmd", "/d", "/c", "echo ok"]
    step(
        "without a profile",
        lambda: finish(api, contained("never", echo, "never")),
    )

    pipes = {key: rf"\\.\pipe\clio-fence-{uuid.uuid4().hex}" for key in ("a", "b")}
    for key, address in pipes.items():
        _serve_pipe(api, address, packages[key])
    until = base / "work" / "end.json"
    ups = {key: base / "work" / f"{key}-up.json" for key in ("b", "closed")}
    b = contained("b", role("stay", {"up": str(ups["b"]), "until": str(until)}, "b"), "b")
    up = step("b", lambda: wait_for(ups["b"], 60))
    shut = role("closed", {"up": str(ups["closed"]), "until": str(until)}, "closed")
    subprocess.Popen(shut, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    other = step("closed", lambda: wait_for(ups["closed"], 60))
    pids = {"CLIO": os.getpid()}
    if isinstance(up, dict):
        pids |= {"plugin b": up["pid"], "plugin b's child": up["child"]}
    if isinstance(other, dict):
        pids["CLIO, closed"] = other["pid"]
    out["access lists"] = {name: api.sddl_of_pid(pid) for name, pid in pids.items()}
    ports = {"a server of the person's": _echo_server()}
    if isinstance(up, dict):
        ports["a server of plugin b"] = up["port"]
    conf = {
        "paths": plan["paths"],
        "way": plan["way"],
        "pids": pids,
        "ports": ports,
        "pipes": {"its own": pipes["a"], "plugin b's": pipes["b"]},
        "work": str(base / "work"),
    }
    full = role("battery", {**conf, "programs": True}, "a")
    step("plugin a", lambda: finish(api, contained("a", full, "a"), 400))
    small = role("battery", {**conf, "ports": {}, "pipes": {}}, "a-small")
    step(
        "plugin a, nothing on the way",
        lambda: finish(api, contained("a", small, "x", without=(way,))),
    )

    def times(argv: Sequence[str]) -> list[Any]:
        rows = [finish(api, contained("a", argv, f"time-{i}")) for i in range(4)]
        return [(row["s"], row["exit"]) for row in rows]

    step("times of cmd", lambda: times(echo))
    step("times of python", lambda: times([python, "-I", "-S", "-c", "pass"]))
    step(
        "as Windows closes it",
        lambda: api.sddl_of(contained("a", echo, "plain", closed=False).process),
    )
    more = [capability_sid(name) for name in ("registryRead", "lpacCom")]
    less = {
        "cmd": echo,
        "python": [python, "-I", "-S", "-c", "print('ok')"],
        "powershell": ["powershell", "-NoProfile", "-Command", "Write-Output ok"],
        "git": ["git", "--version"],
    }
    step(
        "less privileged",
        lambda: {
            name: finish(api, contained("a", argv, f"less-{name}", less=True, extra=more), 30)
            for name, argv in less.items()
        },
    )

    ready = base / "work" / "attack-b-ready.json"
    hunt = {"ready": str(ready), "go": plan["attack go"], "seconds": 10}
    hunter = contained("b", role("attack", hunt, "attack-b"), "attack-b")
    step("attack ready", lambda: wait_for(ready, 60))
    tell(Path(plan["host ready"]), {"pids": pids, "ports": ports, "pipes": pipes})
    step("attack go", lambda: wait_for(Path(plan["attack go"]), 200))
    sleeper = [python, "-I", "-S", "-c", "import time; time.sleep(0.4)"]
    short = []
    for i in range(12):
        short.append(contained("a", sleeper, f"short-{i}"))
        time.sleep(0.3)
    out["started under attack"] = [row.pid for row in short]
    for row in short:
        finish(api, row)
    found = step("attack from plugin b", lambda: finish(api, hunter, 60))
    if isinstance(found, dict) and isinstance(found.get("said"), dict):
        found["said"]["of those started"] = sorted(
            set(found["said"]["opened"]) & set(out["started under attack"])
        )
    step("exempted", lambda: tell(Path(plan["exempt"]), {"sid": packages["a"]}))
    step("exemption made", lambda: wait_for(Path(plan["exempt done"]), 200))
    again = role("battery", {**conf, "pids": {}, "pipes": {}}, "a-again")
    step("plugin a, exempt and after the commands", lambda: finish(api, contained("a", again, "y")))
    tell(until, {})
    step("b ended", lambda: finish(api, b, 30))
    step("profiles removed", lambda: {key: _profile(names[key], remove=True) for key in ("a", "b")})
    left = Path(os.environ["LOCALAPPDATA"]) / "Packages"
    out["left of the profiles"] = [p.name for p in left.glob(f"clio.fence.{mark}*")]
    tell(Path(plan["result"]), out)
    return {}


def main(argv: Sequence[str]) -> int:
    name, conf = argv[0], json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    roles: dict[str, Callable[[Mapping[str, Any]], Any]] = {
        "battery": battery,
        "stay": stay,
        "closed": closed,
        "attack": attack,
        "host": host,
    }
    print(json.dumps(roles[name](conf), default=str))
    sys.stdout.flush()
    return 0


def tools() -> list[str]:
    """The folders of programs a container reads only when it is given them."""
    found = [shutil.which(name) for name in ("uv", "node", "git", "pwsh")]
    folders = {str(Path(path).resolve().parent) for path in found if path}
    return sorted({*folders, sys.prefix, sys.base_prefix, str(Path(__file__).parent)})


__all__ = ["Api", "capability_sid", "finish", "grant", "start", "tell", "tools", "wait_for"]

if __name__ == "__main__":
    tempfile.tempdir = None
    sys.exit(main(sys.argv[1:]))
