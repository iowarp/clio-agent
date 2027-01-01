"""Programs for ``test_windows_process_separation.py``: a launcher, and what it puts in a container.

Temporary, and standard library only, because the contained program runs this file by path.
It starts what a plugin's process uses and writes down what happened; nothing here judges.
"""

from __future__ import annotations

import ctypes as ct
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

P, DW, W, B = ct.c_void_p, ct.c_uint32, ct.c_wchar_p, ct.c_int
SIZE = ct.c_size_t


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
                "InitializeProcThreadAttributeList": (B, [P, DW, DW, P]),
                "UpdateProcThreadAttribute": (B, [P, DW, SIZE, P, SIZE, P, P]),
                "CreateJobObjectW": (P, [P, W]),
                "SetInformationJobObject": (B, [P, ct.c_int, P, DW]),
                "AssignProcessToJobObject": (B, [P, P]),
                "ResumeThread": (DW, [P]),
                "WaitForSingleObject": (DW, [P, DW]),
                "GetExitCodeProcess": (B, [P, P]),
                "CreateFileW": (P, [W, DW, DW, P, DW, DW, P]),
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

    def own_token(self) -> Any:
        token, own = P(), self.kernel.GetCurrentProcess()
        self.check(self.adv.OpenProcessToken(own, 0xF01FF, ct.byref(token)), "a token")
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
) -> Started:
    """Start ``argv`` in the container ``package``, closed to all but the person and itself."""
    user, token = api.user(), P()
    made = api.adv.CreateRestrictedToken(
        api.own_token(), 0x1, 0, None, 0, None, 0, None, ct.byref(token)
    )
    api.check(made, "CreateRestrictedToken")
    acl, present, defaulted = P(), B(), B()
    descriptor = api.descriptor(f"D:(A;;GA;;;{user})(A;;GA;;;SY)")
    get = api.adv.GetSecurityDescriptorDacl
    api.check(get(descriptor, ct.byref(present), ct.byref(acl), ct.byref(defaulted)), "the list")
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
    if package:
        sddl = f"D:P(A;;0x1fffff;;;{user})(A;;0x1fffff;;;SY)(A;;0x1fffff;;;{package})"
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
    try:  # a launcher may have said something before
        return {**row, "said": json.loads(text.strip().splitlines()[-1])}
    except (ValueError, IndexError):
        return {**row, "said": text[-1500:]}


# ---- what the contained program tries ---------------------------------------------------------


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
_REAL_PATH = "import os, sys; print('ok', os.path.realpath(sys.argv[1], strict=True))"
_NODE_CHILD = (
    "const r=require('child_process').spawnSync(process.execPath,['-e','console.log(7)']);"
    "console.log(r.error?String(r.error):'ok '+r.stdout)"
)


def programs(work: str) -> dict[str, Any]:
    """Whether what a plugin's server uses starts and works, and the seconds each took."""
    base = str(getattr(sys, "_base_executable", sys.executable))
    python, git = sys.executable, ["git", "-c", "safe.directory=*", "-C", work]
    script = os.path.join(work, "main.js")
    with open(script, "w", encoding="utf-8") as file:
        file.write("console.log('ok', require('fs').realpathSync(__filename))")
    rows: dict[str, list[str]] = {
        "NUL": [python, "-I", "-S", "-c", "import os; os.open(os.devnull, os.O_RDWR); print('ok')"],
        "cmd": ["cmd", "/d", "/c", "echo ok"],
        "cmd to NUL": ["cmd", "/d", "/c", "echo x > nul && echo ok"],
        "powershell": ["powershell", "-NoProfile", "-Command", "Write-Output ok; Get-Date"],
        "pwsh": ["pwsh", "-NoProfile", "-Command", "Write-Output ok"],
        "python": [python, "-I", "-S", "-c", "print('ok')"],
        "python, no launcher": [base, "-I", "-S", "-c", "print('ok')"],
        "python real path": [python, "-I", "-S", "-c", _REAL_PATH, script],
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
    }
    said: dict[str, Any] = {}
    for name, argv in rows.items():
        begun = time.perf_counter()
        try:
            done = subprocess.run(
                argv, capture_output=True, cwd=work, timeout=45, check=False, input=b""
            )
            text = (done.stdout + done.stderr).decode("utf-8", "replace").strip()
            row = f"exit {done.returncode}: {text[-400:]}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            row = f"{type(exc).__name__} {getattr(exc, 'winerror', '')}"
        said[name] = f"{time.perf_counter() - begun:.2f} s, {row}"
    return said


def files(paths: Mapping[str, str]) -> dict[str, str]:
    """Whether each file can be read and added to."""
    rows = {}
    for name, path in paths.items():
        said = []
        for mode in ("rb", "ab"):
            try:
                with open(path, mode) as file:
                    file.read(1) if mode == "rb" else file.write(b"x")
                said.append("ok")
            except OSError as exc:
                said.append(type(exc).__name__)
        rows[name] = f"read {said[0]}, write {said[1]}"
    return rows


# ---- CLIO's side of it ----------------------------------------------------------------------


def grant(path: str, sid: str, rights: str) -> str:
    """Give ``sid`` the rights on a folder and all in it; what it said and the seconds it took."""
    begun = time.perf_counter()
    done = subprocess.run(
        ["icacls", path, "/grant", f"*{sid}:{rights}", "/C", "/Q"],
        capture_output=True,
        text=True,
        check=False,
    )
    said = (done.stdout + done.stderr).strip().splitlines()
    return f"exit {done.returncode}, {time.perf_counter() - begun:.2f} s, {said[-1:]}"


def grant_here(api: Api, path: str, sid: str, mask: str) -> str:
    """Give ``sid`` the rights on one object alone, a folder or a device, by its handle.

    ``icacls`` goes through all that is below, which for a drive takes minutes.
    """
    begun = time.perf_counter()
    # READ_CONTROL and WRITE_DAC; for a folder, with its backup semantics
    handle = api.kernel.CreateFileW(path, 0x60000, 3, None, 3, 0x02000000, None)
    if handle in (None, P(-1).value):
        return f"not opened: error {ct.get_last_error()}"  # type: ignore[attr-defined,unused-ignore]
    try:
        before = api.sddl_of(handle)
        rows = before.partition("(")[2]
        flags = before.partition("D:")[2].partition("(")[0]
        after = api.descriptor(f"D:{flags}(A;;{mask};;;{sid})({rows}")
        api.check(api.adv.SetKernelObjectSecurity(handle, 4, after), path)
    except OSError as exc:
        return str(exc)
    finally:
        api.kernel.CloseHandle(handle)
    return f"{time.perf_counter() - begun:.3f} s, before {before}"


def profile(name: str, *, remove: bool = False) -> str:
    env = ct.WinDLL("userenv")  # type: ignore[attr-defined,unused-ignore]
    env.CreateAppContainerProfile.argtypes = [W, W, W, P, DW, P]
    env.DeleteAppContainerProfile.argtypes = [W]
    if remove:
        return hex(env.DeleteAppContainerProfile(name) & 0xFFFFFFFF)
    found = P()
    return hex(env.CreateAppContainerProfile(name, name, "CLIO", None, 0, ct.byref(found)))


def tools() -> list[str]:
    """The folders of programs a container reads only when it is given them."""
    found = [shutil.which(name) for name in ("uv", "node", "git", "pwsh")]
    folders = {str(Path(path).resolve().parent) for path in found if path}
    return sorted({*folders, sys.prefix, sys.base_prefix, str(Path(__file__).parent)})


if __name__ == "__main__":
    found = {"files": files(json.loads(sys.argv[2])), "programs": programs(sys.argv[1])}
    print(json.dumps(found))
