"""What ``test_windows_process_separation.py`` runs in a container, and the entries it needs.

Temporary, and standard library only, because the contained program runs this file by path.
It starts what a plugin's process uses, each with pipes for its three streams, and writes down
what happened; nothing here judges.
"""

from __future__ import annotations

import ctypes as ct
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# ---- what the contained program tries ---------------------------------------------------------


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
_QUIET = r"""
import os, subprocess, sys
child = [sys.executable, "-c", "import sys; sys.stdin.read(); print('lost')"]
done = subprocess.run(child, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
with open(os.devnull, "w") as nothing:
    print("lost", file=nothing)
print("ok", done.returncode)
"""
_POOL = r"""
import multiprocessing
if __name__ == "__main__":
    with multiprocessing.Pool(1) as pool:
        print("ok", pool.map(abs, [-1]))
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
    pool = os.path.join(work, "pool.py")
    with open(pool, "w", encoding="utf-8") as file:
        file.write(_POOL)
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
        "python asyncio child, as it is": [python, "-I", "-c", _ASYNC],
        "python asyncio child": [python, "-c", _ASYNC],
        "python temporary folder, as it is": [python, "-I", "-c", _TEMPORARY],
        "python temporary folder": [python, "-c", _TEMPORARY],
        "python DEVNULL, as it is": [python, "-I", "-c", _QUIET],
        "python DEVNULL": [python, "-c", _QUIET],
        "python multiprocessing": [python, pool],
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
        "node quiet child": ["node", "-e", _NODE_CHILD.replace("])", "],{stdio:'ignore'})")],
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


def grant_here(path: str, sid: str, mask: str) -> str:
    """Give ``sid`` the rights on one object alone, a folder or a device, by its handle.

    ``icacls`` goes through all that is below, which for a drive takes minutes.
    """
    begun = time.perf_counter()
    p, d, w = ct.c_void_p, ct.c_uint32, ct.c_wchar_p
    kernel = ct.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    security = ct.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel.CreateFileW.restype = p
    kernel.CreateFileW.argtypes = [w, d, d, p, d, d, p]
    kernel.CloseHandle.argtypes = [p]
    security.GetSecurityInfo.argtypes = [p, ct.c_int, d, p, p, p, p, p]
    to_text = security.ConvertSecurityDescriptorToStringSecurityDescriptorW
    to_text.argtypes = [p, d, d, p, p]
    from_text = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
    from_text.argtypes = [w, d, p, p]
    security.SetKernelObjectSecurity.argtypes = [p, d, p]
    # READ_CONTROL and WRITE_DAC; for a folder, with its backup semantics
    handle = kernel.CreateFileW(path, 0x60000, 3, None, 3, 0x02000000, None)
    if handle in (None, p(-1).value):
        return f"not opened: error {ct.get_last_error()}"  # type: ignore[attr-defined,unused-ignore]
    try:
        found, text, after = p(), ct.c_wchar_p(), p()
        code = security.GetSecurityInfo(handle, 6, 4, None, None, None, None, ct.byref(found))
        if code or not to_text(found, 1, 4, ct.byref(text), None):
            return f"not read: error {code}"
        before = str(text.value)
        flags, _, rows = before.partition("(")
        done = from_text(f"{flags}(A;;{mask};;;{sid})({rows}", 1, ct.byref(after), None)
        if not done or not security.SetKernelObjectSecurity(handle, 4, after):
            return f"not set: error {ct.get_last_error()}"  # type: ignore[attr-defined,unused-ignore]
    finally:
        kernel.CloseHandle(handle)
    return f"{time.perf_counter() - begun:.3f} s, before {before}"


def tools() -> list[str]:
    """The folders of programs a container reads only when it is given them."""
    found = [shutil.which(name) for name in ("uv", "node", "git", "pwsh")]
    folders = {str(Path(path).resolve().parent) for path in found if path}
    import clio_agent  # noqa: PLC0415 - outside the container only

    own = str(Path(clio_agent.__file__).resolve().parent)
    return sorted({*folders, own, sys.prefix, sys.base_prefix, str(Path(__file__).parent)})


if __name__ == "__main__":
    found = {"files": files(json.loads(sys.argv[2])), "programs": programs(sys.argv[1])}
    print(json.dumps(found))
