"""Windows process plumbing for the ``ssh``/``scp``/``sftp`` launcher in :mod:`net_connect`.

Windows has no ``execv``, so the launcher runs the real program as a child. This module binds
that child to the launcher's lifetime (a kill-on-close Job) and gives Win32-OpenSSH ``ssh`` an
overlapped stdin it can cancel cleanly.

Like :mod:`net_connect`, it imports only the standard library and runs isolated (``-I``):
:mod:`net_connect` loads it from beside itself, and only on Windows.
"""

from __future__ import annotations

import base64
import ctypes
import os
import subprocess
import sys
import threading
from ctypes import wintypes

_CHUNK = 64 * 1024

# Win32-OpenSSH reads this variable at start-up to learn how its stdio handles were opened.
_WIN32_FD_STATE = "c28fc6f98a2c44abbbd89d6a3037d0d9_POSIX_FD_STATE"
# struct std_fd_state {int num_inherited; char in_type, out_type, err_type, padding;}:
# stdin is NONSOCK_FD (2, overlapped I/O), stdout and stderr stay NONSOCK_SYNC_FD (3).
_ASYNC_STDIN_STATE = base64.b64encode((0).to_bytes(4, "little") + bytes((2, 3, 3, 0))).decode(
    "ascii"
)


class _Basic(ctypes.Structure):
    """``JOBOBJECT_BASIC_LIMIT_INFORMATION``."""

    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _Extended(ctypes.Structure):
    """``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""

    _fields_ = [
        ("BasicLimitInformation", _Basic),
        ("IoInfo", ctypes.c_uint64 * 6),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def bind_to_launcher() -> object | None:
    """Windows: put this launcher in a kill-on-close Job its descendants inherit.

    The real ssh is a child here (Windows has no ``execv``), so stopping the shim would leave
    ssh and its ``ProxyCommand`` running with the remote session open. Only this process holds
    the Job's handle, so when it exits or is killed, Windows ends the whole chain with it.
    Best effort: on any failure the launcher runs unbound, as before.
    """
    if sys.platform != "win32":
        return None
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel.SetInformationJobObject.restype = wintypes.BOOL
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        job = kernel.CreateJobObjectW(None, None)
        if not job:
            return None
        limits = _Extended()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(
            job, 9, ctypes.byref(limits), ctypes.sizeof(limits)
        ) or not kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess()):
            kernel.CloseHandle(job)
            return None
        return job
    except (OSError, AttributeError, ValueError):
        return None


def speaks_fd_state(program: str) -> bool:
    """Whether ``program`` is a Win32-OpenSSH build that honours ``_WIN32_FD_STATE``."""
    try:
        with open(program, "rb") as handle:
            return _WIN32_FD_STATE.encode("ascii") in handle.read()
    except OSError:
        return False


def _feed(source: int, sink: int) -> None:
    try:
        while chunk := os.read(source, _CHUNK):
            view = memoryview(chunk)
            while view:
                view = view[os.write(sink, view) :]
    except OSError:
        pass
    finally:
        os.close(sink)


def call_with_async_stdin(argv: list[str]) -> int | None:
    """Run Win32-OpenSSH ``ssh`` with its stdin on an overlapped pipe this launcher feeds.

    Win32-OpenSSH reads a piped stdin with a blocking ``ReadFile`` on a helper thread. When
    the session ends it cancels that read and then waits, without a timeout, for the thread.
    If the read has not reached the kernel when the cancel runs, the cancel misses it and
    ``ssh`` hangs forever with the command's output still buffered: a held-open stdin, as a
    caller that keeps stdin open for the remote command's lifetime does, triggers it. An
    overlapped stdin is cancelled and closed without that wait. The caller's stdin is copied
    across unchanged, and its EOF closes ``ssh``'s stdin. Returns None when stdin is not a
    pipe or the pipe cannot be made (or off Windows), so the caller runs ``ssh`` with plain
    inherited stdio.
    """
    if sys.platform != "win32":
        return None
    import _winapi
    import msvcrt

    try:
        if _winapi.GetFileType(msvcrt.get_osfhandle(0)) != _winapi.FILE_TYPE_PIPE:
            return None
        name = rf"\\.\pipe\clio-ssh-stdin-{os.getpid()}-{os.urandom(8).hex()}"
        reader = _winapi.CreateNamedPipe(
            name,
            _winapi.PIPE_ACCESS_INBOUND
            | _winapi.FILE_FLAG_OVERLAPPED
            | _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE,
            0x8,  # PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS
            1,
            _CHUNK,
            _CHUNK,
            _winapi.NMPWAIT_WAIT_FOREVER,
            _winapi.NULL,
        )
    except OSError:
        return None
    try:
        writer = _winapi.CreateFile(
            name, _winapi.GENERIC_WRITE, 0, _winapi.NULL, _winapi.OPEN_EXISTING, 0, _winapi.NULL
        )
    except OSError:
        _winapi.CloseHandle(reader)
        return None
    try:
        _winapi.ConnectNamedPipe(reader, overlapped=True).GetOverlappedResult(True)
    except OSError:
        _winapi.CloseHandle(writer)
        _winapi.CloseHandle(reader)
        return None
    read_fd = msvcrt.open_osfhandle(reader, os.O_RDONLY)
    write_fd = msvcrt.open_osfhandle(writer, 0)
    env = {**os.environ, _WIN32_FD_STATE: _ASYNC_STDIN_STATE}
    try:
        proc = subprocess.Popen(argv, stdin=read_fd, env=env)
    except OSError:
        os.close(write_fd)
        raise
    finally:
        os.close(read_fd)
    threading.Thread(target=_feed, args=(0, write_fd), daemon=True).start()
    return proc.wait()
