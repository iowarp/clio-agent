"""Standalone Git inspection, worktree isolation, unified diff, revert, and conflict-aware landing.

Uses only stdlib ``subprocess`` and ``git`` on ``PATH`` — zero imports from ``clio_agent``.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import Any

from clio_coder.types import (
    ChangedFile,
    CoderError,
    CommitSummary,
    LandOutcome,
    LandResult,
    LandStrategy,
    RepoInspection,
    WorktreeDiff,
    WorktreeInfo,
    WorktreeRecord,
    WorktreeStatus,
)

_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_GIT_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_MIN_RELATIVE_WORKTREE_GIT = (2, 48)
MIN_RELATIVE_WORKTREE_GIT = _MIN_RELATIVE_WORKTREE_GIT


def min_relative_worktree_git_label() -> str:
    """Return the human-readable minimum Git version required for relative WSL2 worktrees."""
    return f"{MIN_RELATIVE_WORKTREE_GIT[0]}.{MIN_RELATIVE_WORKTREE_GIT[1]}"


def parse_git_version(raw: str) -> tuple[int, int, int] | None:
    """Parse ``git version X.Y.Z...`` into ``(major, minor, patch)`` or ``None``."""
    match = _GIT_VERSION_RE.search(raw or "")
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def git_version_meets_minimum(
    raw: str, minimum: tuple[int, int] = MIN_RELATIVE_WORKTREE_GIT
) -> bool:
    """Return True iff ``raw`` parses as a Git version >= ``minimum``."""
    parsed = parse_git_version(raw)
    return parsed is not None and parsed[:2] >= minimum


def format_git_version_found(raw: str) -> str:
    """Return a concise ``X.Y.Z`` label (or ``none``) for hover and error messages."""
    parsed = parse_git_version(raw)
    if parsed is None:
        return "none"
    return f"{parsed[0]}.{parsed[1]}.{parsed[2]}"


def host_git_version(cwd: Path | str | None = None) -> str:
    """Return host ``git --version`` output (empty on non-zero exit); raises ``CoderError`` if git cannot run."""
    target = Path(cwd) if cwd else Path.cwd()
    rc, out, _err = _run_git(target, ["--version"])
    if rc != 0:
        return ""
    text = _decode(out)
    return text.splitlines()[0] if text else ""


_BINARY_PROBE_BYTES = 8192
_DEFAULT_TIMEOUT_S = 30.0
_COMMIT_LIST_LIMIT = 200
_GIT_REAP_TIMEOUT_S = 1.0
_GIT_EXIT_RACE_WAIT_S = 0.1
_GIT_PIPE_DRAIN_TIMEOUT_S = 0.05
_GIT_CANCEL_POLL_S = 0.05
_GIT_IO_WAKE_POLL_S = 0.25
_GIT_JOB_WAIT_POLL_S = 0.01
_WIN_CREATE_SUSPENDED = 0x00000004
_GIT_PIPE_STREAM_ATTRS: tuple[str, ...] = ("stdin", "stdout", "stderr")

logger = logging.getLogger(__name__)

_WIN32_API_LOCK = threading.Lock()
_WIN32_KERNEL32: Any = None
_WIN32_NTDLL: Any = None


def _win32_apis() -> tuple[Any, Any]:
    """Lazily configure kernel32/ntdll prototypes for Windows Job Object ownership."""
    global _WIN32_KERNEL32, _WIN32_NTDLL
    if sys.platform != "win32":
        # Unreachable (only a Windows child has the handle its callers need); narrows
        # sys.platform so the type-checker admits the Windows-only ctypes API elsewhere.
        raise OSError("Windows Job Objects exist only on Windows")
    with _WIN32_API_LOCK:
        if _WIN32_KERNEL32 is None:
            from ctypes import wintypes  # noqa: PLC0415

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
            k32.TerminateJobObject.restype = wintypes.BOOL
            k32.QueryInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.LPVOID,
            ]
            k32.QueryInformationJobObject.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL

            nt = ctypes.WinDLL("ntdll", use_last_error=True)
            nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
            nt.NtResumeProcess.restype = ctypes.c_long

            _WIN32_KERNEL32 = k32
            _WIN32_NTDLL = nt
        return _WIN32_KERNEL32, _WIN32_NTDLL


class _WindowsProcessJob:
    """Per-command Windows Job Object owning a cancellable read-only Git process tree.

    Intentionally does not set ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` so normal
    completion simply closes the Job handle without killing legitimately detached
    helpers; cancellation and timeout explicitly call :meth:`terminate`.
    """

    def __init__(self, handle: int) -> None:
        self._lock = threading.Lock()
        self._handle: int | None = handle

    def terminate(self) -> None:
        if sys.platform != "win32":  # Unreachable, as in _win32_apis.
            raise OSError("Windows Job Objects exist only on Windows")
        with self._lock:
            handle = self._handle
            if handle is None:
                return
            k32, _ = _win32_apis()
            if not k32.TerminateJobObject(handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())

    def has_active_processes(self) -> bool:
        with self._lock:
            handle = self._handle
            if handle is None:
                return False
            k32, _ = _win32_apis()
            accounting = (ctypes.c_uint32 * 12)()
            if not k32.QueryInformationJobObject(
                handle, 1, ctypes.byref(accounting), ctypes.sizeof(accounting), None
            ):
                return True
            return bool(accounting[10])

    def wait_empty(self, timeout_s: float) -> bool:
        """Wait boundedly until no active processes remain in the Job."""
        deadline = time.monotonic() + max(0.0, timeout_s)
        while self.has_active_processes():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(_GIT_JOB_WAIT_POLL_S, remaining))
        return True

    def close(self) -> None:
        with self._lock:
            handle = self._handle
            self._handle = None
            if handle is None:
                return
            k32, _ = _win32_apis()
            k32.CloseHandle(handle)


def _attach_windows_job(proc: subprocess.Popen[bytes]) -> _WindowsProcessJob | None:
    """Assign a newly created (suspended) Windows child process to an unnamed Job Object."""
    if sys.platform != "win32":
        return None
    raw_handle = getattr(proc, "_handle", None)
    if raw_handle is None:
        return None
    k32, _ = _win32_apis()
    job = k32.CreateJobObjectW(None, None)
    if not job:
        err = ctypes.get_last_error()
        logger.warning(
            "Could not create Windows Job Object for read-only git (pid=%s): winerror=%s",
            getattr(proc, "pid", None),
            err,
        )
        return None
    try:
        if not k32.AssignProcessToJobObject(job, int(raw_handle)):
            err = ctypes.get_last_error()
            k32.CloseHandle(job)
            logger.warning(
                "Could not assign read-only git (pid=%s) to Windows Job Object: winerror=%s",
                getattr(proc, "pid", None),
                err,
            )
            return None
    except BaseException:
        k32.CloseHandle(job)
        raise
    return _WindowsProcessJob(int(job))


def _resume_windows_process(proc: subprocess.Popen[bytes]) -> int:
    """Resume a process spawned with ``CREATE_SUSPENDED``; returns NTSTATUS (0 on success)."""
    raw_handle = getattr(proc, "_handle", None)
    if raw_handle is None:
        return -1
    _, nt = _win32_apis()
    return int(nt.NtResumeProcess(int(raw_handle)))


@dataclass(eq=False)
class _ActiveGitProc:
    proc: subprocess.Popen[bytes]
    wake: threading.Event = dataclass_field(default_factory=threading.Event)
    job: _WindowsProcessJob | None = None
    threads: dict[str, threading.Thread] = dataclass_field(default_factory=dict)


_READ_ONLY_CANCEL = threading.local()
_READ_ONLY_LOCK = threading.Lock()
_ACTIVE_READ_ONLY_GIT_PROCS: dict[threading.Event, set[_ActiveGitProc]] = {}


def _current_read_only_cancel_event() -> threading.Event | None:
    event = getattr(_READ_ONLY_CANCEL, "event", None)
    return event if isinstance(event, threading.Event) else None


def is_read_only_git_cancelled() -> bool:
    """Return True when the current thread's read-only Git scope has been cancelled."""
    event = _current_read_only_cancel_event()
    return event is not None and event.is_set()


@contextlib.contextmanager
def read_only_git_cancel_scope(cancel_event: threading.Event | None) -> Iterator[None]:
    """Bind a per-thread cancellation event for read-only Git subprocesses.

    Passing ``None`` temporarily suspends cancellation inside a nested write
    section so in-flight repository writes are never terminated mid-operation.
    """
    previous = _current_read_only_cancel_event()
    _READ_ONLY_CANCEL.event = cancel_event
    try:
        yield
    finally:
        _READ_ONLY_CANCEL.event = previous


def _close_git_pipes(entry: _ActiveGitProc, *, drain_timeout_s: float | None = None) -> None:
    """Close Git pipes without stalling on live Windows reader/writer threads."""
    proc = entry.proc
    budget_s = _GIT_PIPE_DRAIN_TIMEOUT_S if drain_timeout_s is None else drain_timeout_s
    deadline = time.monotonic() + max(0.0, budget_s)
    still_open: list[str] = []
    for stream_attr in _GIT_PIPE_STREAM_ATTRS:
        stream = getattr(proc, stream_attr, None)
        if stream is None or getattr(stream, "closed", False):
            continue
        thread = entry.threads.get(stream_attr)
        if isinstance(thread, threading.Thread) and thread.is_alive():
            remaining = deadline - time.monotonic()
            if remaining > 0:
                thread.join(timeout=remaining)
            if thread.is_alive():
                still_open.append(stream_attr)
                continue
        with contextlib.suppress(OSError, ValueError):
            stream.close()
    if still_open and proc.poll() is not None:
        logger.warning(
            "Read-only git process (pid=%s) exited but %s pipe thread(s) remain active; "
            "leaving daemon thread(s) to close on EOF.",
            getattr(proc, "pid", None),
            ", ".join(still_open),
        )


def _terminate_descendants(entry: _ActiveGitProc) -> OSError | None:
    """Terminate any descendants in the owned Windows Job Object."""
    if entry.job is not None:
        try:
            entry.job.terminate()
        except OSError as exc:
            return exc
    return None


def _reap_git_process(entry: _ActiveGitProc, *, reap_timeout_s: float | None = None) -> None:
    """Terminate and boundedly reap a cancellable read-only Git process tree."""
    proc = entry.proc
    pid = getattr(proc, "pid", None)
    timeout_s = _GIT_REAP_TIMEOUT_S if reap_timeout_s is None else reap_timeout_s
    deadline = time.monotonic() + max(0.0, timeout_s)

    def _finish_descendants(desc_exc: OSError | None) -> None:
        job_empty = True
        if entry.job is not None:
            job_empty = entry.job.wait_empty(max(0.0, deadline - time.monotonic()))
        _close_git_pipes(entry, drain_timeout_s=None if job_empty else 0.0)
        if not job_empty:
            detail = f": {desc_exc}" if desc_exc is not None else " within timeout."
            raise CoderError(
                f"Could not terminate read-only git descendants (pid={pid}){detail}",
                reason="git_kill_failed",
            ) from desc_exc

    try:
        if proc.poll() is not None:
            desc_exc = _terminate_descendants(entry)
            _finish_descendants(desc_exc)
            return

        kill_exc: OSError | None = None
        try:
            proc.kill()
        except OSError as exc:
            kill_exc = exc

        desc_exc = _terminate_descendants(entry)

        if kill_exc is not None and (entry.job is None or desc_exc is not None):
            if proc.poll() is None:
                with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                    proc.wait(
                        timeout=min(_GIT_EXIT_RACE_WAIT_S, max(0.0, deadline - time.monotonic()))
                    )
            if proc.poll() is not None:
                _finish_descendants(desc_exc)
                return
            _close_git_pipes(entry, drain_timeout_s=0.0)
            job_detail = f" (job terminate: {desc_exc})" if desc_exc is not None else ""
            raise CoderError(
                f"Could not terminate read-only git process (pid={pid}): {kill_exc}{job_detail}",
                reason="git_kill_failed",
            ) from kill_exc

        if kill_exc is not None:
            logger.warning(
                "Direct kill failed for read-only git process (pid=%s); "
                "reaping via owned job object: %s",
                pid,
                kill_exc,
            )

        try:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            if proc.poll() is None:
                _close_git_pipes(entry, drain_timeout_s=0.0)
                cause: BaseException = kill_exc if kill_exc is not None else exc
                detail = f" ({kill_exc})" if kill_exc is not None else ""
                raise CoderError(
                    f"Read-only git process (pid={pid}) did not exit after kill{detail}.",
                    reason="git_kill_failed",
                ) from cause
        except OSError as exc:
            if proc.poll() is None:
                _close_git_pipes(entry, drain_timeout_s=0.0)
                raise CoderError(
                    f"Read-only git process (pid={pid}) could not be reaped after kill: {exc}",
                    reason="git_kill_failed",
                ) from exc
        _finish_descendants(desc_exc)
    finally:
        if entry.job is not None:
            entry.job.close()


def cancel_read_only_git_ops(cancel_event: threading.Event) -> int:
    """Signal ``cancel_event``, terminate active read-only Git process trees, and wake waiters."""
    with _READ_ONLY_LOCK:
        cancel_event.set()
        entries = list(_ACTIVE_READ_ONLY_GIT_PROCS.get(cancel_event, ()))
    cancelled = 0
    for entry in entries:
        proc = entry.proc
        try:
            proc_kill_exc: OSError | None = None
            was_running = proc.poll() is None
            if was_running:
                try:
                    proc.kill()
                except OSError as exc:
                    if proc.poll() is None:
                        proc_kill_exc = exc
            desc_exc = _terminate_descendants(entry)
            if proc_kill_exc is not None:
                if entry.job is not None and desc_exc is None:
                    cancelled += 1
                    logger.warning(
                        "Direct kill failed for read-only git process (pid=%s); "
                        "terminated owned job object instead: %s",
                        getattr(proc, "pid", None),
                        proc_kill_exc,
                    )
                else:
                    logger.warning(
                        "Failed to terminate read-only git process (pid=%s): %s",
                        getattr(proc, "pid", None),
                        proc_kill_exc,
                    )
            elif was_running:
                cancelled += 1
            if desc_exc is not None:
                logger.warning(
                    "Failed to terminate read-only git process tree (pid=%s): %s",
                    getattr(proc, "pid", None),
                    desc_exc,
                )
        finally:
            entry.wake.set()
    return cancelled


def _communicate_cancellable(
    entry: _ActiveGitProc,
    *,
    input_data: bytes | None,
    timeout_s: float,
    cancel_event: threading.Event,
) -> tuple[bytes, bytes]:
    """Exchange stdin/stdout/stderr with a read-only Git child while waking immediately on cancel."""
    proc = entry.proc
    deadline = time.monotonic() + max(0.0, timeout_s)
    stdout_buf: list[bytes] = []
    stderr_buf: list[bytes] = []
    io_lock = threading.Lock()
    io_errors: list[BaseException] = []
    pending_io = 0

    def _on_io_done() -> None:
        nonlocal pending_io
        with io_lock:
            pending_io -= 1
            done = pending_io == 0
        if done:
            entry.wake.set()

    def _record_io_error(exc: BaseException) -> None:
        with io_lock:
            io_errors.append(exc)
        entry.wake.set()

    def _read_pipe(stream: Any, buf: list[bytes]) -> None:
        try:
            buf.append(stream.read())
        except (OSError, ValueError) as exc:
            if not cancel_event.is_set():
                _record_io_error(exc)
        finally:
            _on_io_done()

    def _is_expected_stdin_close(exc: OSError) -> bool:
        return isinstance(exc, BrokenPipeError) or exc.errno in {errno.EINVAL, errno.EPIPE}

    def _write_stdin(stream: Any, data: bytes) -> None:
        try:
            if data:
                stream.write(data)
        except OSError as exc:
            if not _is_expected_stdin_close(exc) and not cancel_event.is_set():
                _record_io_error(exc)
        except ValueError as exc:
            if not cancel_event.is_set():
                _record_io_error(exc)
        finally:
            try:
                stream.close()
            except OSError as exc:
                if not _is_expected_stdin_close(exc) and not cancel_event.is_set():
                    _record_io_error(exc)
            except ValueError as exc:
                if not cancel_event.is_set():
                    _record_io_error(exc)
            _on_io_done()

    workers: list[tuple[str, threading.Thread]] = []
    if proc.stdout is not None:
        workers.append(
            (
                "stdout",
                threading.Thread(
                    target=_read_pipe,
                    args=(proc.stdout, stdout_buf),
                    daemon=True,
                ),
            )
        )
    if proc.stderr is not None:
        workers.append(
            (
                "stderr",
                threading.Thread(
                    target=_read_pipe,
                    args=(proc.stderr, stderr_buf),
                    daemon=True,
                ),
            )
        )
    if proc.stdin is not None:
        workers.append(
            (
                "stdin",
                threading.Thread(
                    target=_write_stdin,
                    args=(proc.stdin, input_data or b""),
                    daemon=True,
                ),
            )
        )

    pending_io = len(workers)
    for stream_attr, thread in workers:
        entry.threads[stream_attr] = thread
        thread.start()

    while True:
        entry.wake.clear()
        if cancel_event.is_set():
            raise CoderError("Server is shutting down.", reason="server_shutting_down")
        with io_lock:
            if io_errors:
                raise io_errors[0]
            if pending_io == 0:
                break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout_s)
        entry.wake.wait(timeout=min(remaining, _GIT_IO_WAKE_POLL_S))

    while proc.poll() is None:
        if cancel_event.is_set():
            raise CoderError("Server is shutting down.", reason="server_shutting_down")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout_s)
        try:
            proc.wait(timeout=min(remaining, _GIT_CANCEL_POLL_S))
        except subprocess.TimeoutExpired:
            continue

    _close_git_pipes(entry)
    with io_lock:
        if io_errors and not cancel_event.is_set():
            raise io_errors[0]
    return (stdout_buf[0] if stdout_buf else b""), (stderr_buf[0] if stderr_buf else b"")


def _git_binary() -> str:
    git = shutil.which("git")
    if not git:
        raise CoderError("git executable not found on PATH", reason="git_not_found")
    return git


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = ""
    env["GCM_INTERACTIVE"] = "never"
    return env


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace").strip()


def _run_git(
    cwd: Path,
    args: Sequence[str],
    *,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    env: dict[str, str] | None = None,
    input_data: bytes | None = None,
) -> tuple[int, bytes, bytes]:
    git = _git_binary()
    run_env = _git_env() if env is None else env
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    cancel_event = _current_read_only_cancel_event()
    if cancel_event is None:
        try:
            proc = subprocess.run(
                [git, *args],
                cwd=cwd,
                env=run_env,
                input=input_data,
                stdin=subprocess.DEVNULL if input_data is None else None,
                capture_output=True,
                timeout=timeout_s,
                creationflags=creationflags,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CoderError(
                f"git {args[0] if args else ''} timed out after {timeout_s}s",
                reason="git_timeout",
                cwd=str(cwd),
            ) from exc
        except FileNotFoundError as exc:
            if not cwd.is_dir():
                raise CoderError(
                    f"Worktree directory does not exist: {cwd}",
                    reason="code_worktree_missing",
                    path=str(cwd),
                ) from exc
            raise CoderError("git executable not found on PATH", reason="git_not_found") from exc
        except OSError as exc:
            raise CoderError(
                f"git {args[0] if args else ''} failed to execute: {exc}",
                reason="git_exec_failed",
                cwd=str(cwd),
            ) from exc
        return proc.returncode, proc.stdout, proc.stderr

    with _READ_ONLY_LOCK:
        if cancel_event.is_set():
            raise CoderError("Server is shutting down.", reason="server_shutting_down")
    win_suspended = sys.platform == "win32"
    popen_kwargs: dict[str, object] = {
        "cwd": cwd,
        "env": run_env,
        "stdin": subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "creationflags": creationflags | (_WIN_CREATE_SUSPENDED if win_suspended else 0),
    }
    try:
        child = subprocess.Popen([git, *args], **popen_kwargs)  # type: ignore[call-overload]
    except FileNotFoundError as exc:
        if not cwd.is_dir():
            raise CoderError(
                f"Worktree directory does not exist: {cwd}",
                reason="code_worktree_missing",
                path=str(cwd),
            ) from exc
        raise CoderError("git executable not found on PATH", reason="git_not_found") from exc
    except OSError as exc:
        raise CoderError(
            f"git {args[0] if args else ''} failed to execute: {exc}",
            reason="git_exec_failed",
            cwd=str(cwd),
        ) from exc

    entry = _ActiveGitProc(proc=child)
    registered = False
    try:
        if win_suspended:
            entry.job = _attach_windows_job(child)
        with _READ_ONLY_LOCK:
            if cancel_event.is_set():
                raise CoderError("Server is shutting down.", reason="server_shutting_down")
            _ACTIVE_READ_ONLY_GIT_PROCS.setdefault(cancel_event, set()).add(entry)
            registered = True
        if win_suspended:
            status = _resume_windows_process(child)
            if status != 0:
                if cancel_event.is_set():
                    raise CoderError("Server is shutting down.", reason="server_shutting_down")
                raise CoderError(
                    f"git {args[0] if args else ''} failed to resume suspended child (ntstatus={status:#x})",
                    reason="git_exec_failed",
                    cwd=str(cwd),
                )
        try:
            stdout, stderr = _communicate_cancellable(
                entry,
                input_data=input_data,
                timeout_s=timeout_s,
                cancel_event=cancel_event,
            )
        except subprocess.TimeoutExpired as exc:
            if cancel_event.is_set():
                raise CoderError("Server is shutting down.", reason="server_shutting_down") from exc
            raise CoderError(
                f"git {args[0] if args else ''} timed out after {timeout_s}s",
                reason="git_timeout",
                cwd=str(cwd),
            ) from exc
        except (OSError, ValueError) as exc:
            if cancel_event.is_set():
                raise CoderError("Server is shutting down.", reason="server_shutting_down") from exc
            raise CoderError(
                f"git {args[0] if args else ''} pipe I/O failed: {exc}",
                reason="git_exec_failed",
                cwd=str(cwd),
            ) from exc
    except BaseException:
        _reap_git_process(entry)
        raise
    finally:
        if registered:
            with _READ_ONLY_LOCK:
                bucket = _ACTIVE_READ_ONLY_GIT_PROCS.get(cancel_event)
                if bucket is not None:
                    bucket.discard(entry)
                    if not bucket:
                        _ACTIVE_READ_ONLY_GIT_PROCS.pop(cancel_event, None)
        if entry.job is not None:
            entry.job.close()

    if cancel_event.is_set():
        raise CoderError("Server is shutting down.", reason="server_shutting_down")
    return child.returncode, stdout, stderr


def _git_checked(cwd: Path, args: Sequence[str], reason: str, message: str) -> bytes:
    rc, out, err = _run_git(cwd, args)
    if rc != 0:
        raise CoderError(message, reason=reason, cwd=str(cwd), stderr=_decode(err))
    return out


def resolve_repo_root(path: Path | str) -> Path:
    p = Path(str(path).strip()).expanduser()
    target = p.parent if p.is_file() else p
    if not target.is_dir():
        raise CoderError(
            f"Path does not exist or is not a directory: {p}",
            reason="path_not_found",
            path=str(p),
        )
    rc, out, err = _run_git(target, ["rev-parse", "--show-toplevel"])
    if rc != 0 or not _decode(out):
        raise CoderError(
            f"Not inside a git repository: {p}",
            reason="not_a_git_repo",
            path=str(p),
            stderr=_decode(err),
        )
    return Path(_decode(out)).resolve()


def new_thread_branch() -> str:
    return f"clio/code-{uuid.uuid4().hex[:8]}/work"


def _parse_worktree_porcelain(raw: str) -> list[WorktreeRecord]:
    records: list[WorktreeRecord] = []
    cur: Path | None = None
    head = branch = ""
    bare = detached = False

    def flush() -> None:
        nonlocal cur, head, branch, bare, detached
        if cur is not None:
            records.append(WorktreeRecord(cur, head, branch, bare, detached))
        cur = None
        head = branch = ""
        bare = detached = False

    for line in raw.splitlines():
        if not line.strip():
            flush()
        elif line.startswith("worktree "):
            flush()
            cur = Path(line[len("worktree ") :].strip()).resolve()
        elif line.startswith("HEAD "):
            head = line[len("HEAD ") :].strip()
        elif line.startswith("branch "):
            branch = line[len("branch ") :].strip().removeprefix("refs/heads/")
        elif line == "bare":
            bare = True
        elif line == "detached":
            detached = True
    flush()
    return records


def _list_worktrees(repo_root: Path) -> list[WorktreeRecord]:
    out = _git_checked(
        repo_root,
        ["worktree", "list", "--porcelain"],
        "worktree_list_failed",
        "git worktree list failed",
    )
    return _parse_worktree_porcelain(out.decode("utf-8", errors="replace"))


def inspect_repo(path: Path | str, *, allow_non_git: bool = False) -> RepoInspection:
    from clio_coder.git_publish import list_remotes  # noqa: PLC0415

    raw = Path(str(path).strip()).expanduser()
    target = raw.parent if raw.is_file() else raw
    if not target.is_dir():
        raise CoderError(
            f"Path does not exist or is not a directory: {raw}",
            reason="path_not_found",
            path=str(raw),
        )
    resolved_target = target.resolve()
    try:
        repo_root = resolve_repo_root(resolved_target)
    except CoderError as exc:
        if allow_non_git and exc.reason == "not_a_git_repo":
            return RepoInspection(
                repo_root=resolved_target,
                head_commit="",
                branch="",
                dirty=False,
                branches=[],
                worktrees=[],
                is_git_repo=False,
                path=resolved_target,
                detached=False,
                remotes=[],
                reason="not_a_git_repo",
            )
        raise
    rc_h, out_h, _ = _run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    head_commit = _decode(out_h) if rc_h == 0 else ""
    rc_b, out_b, _ = _run_git(repo_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    branch = _decode(out_b) if rc_b == 0 else ""
    out_s = _git_checked(
        repo_root, ["status", "--porcelain=v1", "-z"], "git_status_failed", "git status failed"
    )
    out_br = _git_checked(
        repo_root,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
        "git_branches_failed",
        "git for-each-ref failed",
    )
    branches = [
        line.strip()
        for line in out_br.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    ]
    return RepoInspection(
        repo_root=repo_root,
        head_commit=head_commit,
        branch=branch,
        dirty=bool(out_s),
        branches=branches,
        worktrees=_list_worktrees(repo_root),
        is_git_repo=True,
        path=resolved_target,
        detached=bool(head_commit and not branch),
        remotes=list_remotes(repo_root),
        reason="",
    )


def create_worktree(
    repo_path: Path | str,
    worktree_root: Path | str,
    *,
    branch_name: str | None = None,
    base_ref: str | None = None,
    slug: str | None = None,
    relativize_for_wsl: bool = False,
    wsl_git_version: str = "",
) -> WorktreeInfo:
    repo_root = resolve_repo_root(repo_path)
    branch = branch_name or new_thread_branch()
    rc_chk, _, err_chk = _run_git(repo_root, ["check-ref-format", "--branch", branch])
    if rc_chk != 0:
        raise CoderError(
            f"Invalid branch name: {branch!r}",
            reason="invalid_branch_name",
            stderr=_decode(err_chk),
        )
    namespace = _isolated_branch_namespace(branch)
    if not namespace:
        raise CoderError(
            (
                f"Worktree branch {branch!r} must use an isolated per-worktree namespace "
                "'clio/<slug>/<leaf>' so write confinement never exposes shared branch refs."
            ),
            reason="invalid_worktree_branch_namespace",
            branch=branch,
        )
    _assert_exclusive_branch_namespace(repo_root, namespace, branch)
    ref = base_ref or "HEAD"
    rc_base, out_base, err_base = _run_git(
        repo_root, ["rev-parse", "--verify", f"{ref}^{{commit}}"]
    )
    if rc_base != 0:
        raise CoderError(
            f"Cannot resolve base ref {ref!r}",
            reason="invalid_base_ref",
            stderr=_decode(err_base),
        )
    base_commit = _decode(out_base)
    root_path = Path(worktree_root).expanduser().resolve()
    root_path.mkdir(parents=True, exist_ok=True)
    safe = _SAFE_SLUG_RE.sub("-", (slug or branch).replace("/", "-").replace("\\", "-")).strip(".-")
    wt_path = (root_path / safe).resolve()
    if wt_path == root_path or not wt_path.is_relative_to(root_path):
        raise CoderError("Worktree path escapes worktree root", reason="invalid_worktree_path")
    if wt_path.exists():
        raise CoderError(f"Worktree path already exists: {wt_path}", reason="worktree_path_exists")
    if relativize_for_wsl:
        host_ver_str = host_git_version(repo_root)
        host_ver = parse_git_version(host_ver_str)
        guest_ver = parse_git_version(wsl_git_version)
        min_label = f"{_MIN_RELATIVE_WORKTREE_GIT[0]}.{_MIN_RELATIVE_WORKTREE_GIT[1]}"
        if host_ver is None or host_ver[:2] < _MIN_RELATIVE_WORKTREE_GIT:
            raise CoderError(
                (
                    f"WSL2 linked worktrees require host Git >= {min_label} for relative worktree "
                    f"links without upgrading repository format (found: {host_ver_str or 'none'})."
                ),
                reason="wsl_git_version_unsupported",
                side="host",
                host_git=host_ver_str,
                min_version=min_label,
            )
        if guest_ver is None or guest_ver[:2] < _MIN_RELATIVE_WORKTREE_GIT:
            raise CoderError(
                (
                    f"WSL2 linked worktrees require WSL Git >= {min_label} for relative worktree "
                    f"links without upgrading repository format (found: {wsl_git_version or 'none'})."
                ),
                reason="wsl_git_version_unsupported",
                side="wsl",
                wsl_git=wsl_git_version,
                min_version=min_label,
            )
        try:
            os.path.relpath(repo_root, wt_path)
        except ValueError as exc:
            raise CoderError(
                (
                    f"WSL2 worktree root ({wt_path}) and repository ({repo_root}) must be on the "
                    "same drive so both Windows and Linux Git can resolve the linked worktree."
                ),
                reason="wsl_cross_drive_worktree",
                repo_root=str(repo_root),
                worktree_path=str(wt_path),
            ) from exc
    _git_checked(
        repo_root,
        ["worktree", "add", "-b", branch, str(wt_path), base_commit],
        "worktree_create_failed",
        f"Failed to create git worktree at {wt_path}",
    )
    if relativize_for_wsl:
        try:
            _relativize_worktree_gitdir(wt_path)
        except Exception as exc:  # noqa: BLE001
            rollback_error = ""
            try:
                remove_worktree(
                    repo_root, wt_path, force=True, delete_branch=True, branch_name=branch
                )
            except Exception as rb_exc:  # noqa: BLE001
                rollback_error = str(rb_exc)
            if isinstance(exc, CoderError):
                details = dict(exc.details)
                if rollback_error:
                    details["rollback_error"] = rollback_error
                    details["leftover_worktree"] = str(wt_path)
                    details["leftover_branch"] = branch
                raise CoderError(
                    str(exc),
                    reason=exc.reason,
                    fix=exc.fix,
                    details=details,
                ) from exc
            extra: dict[str, str] = {"worktree_path": str(wt_path)}
            if rollback_error:
                extra["rollback_error"] = rollback_error
                extra["leftover_worktree"] = str(wt_path)
                extra["leftover_branch"] = branch
            raise CoderError(
                f"Failed to prepare WSL-compatible worktree links at {wt_path}: {exc}",
                reason="worktree_relativize_failed",
                details=extra,
            ) from exc
    return WorktreeInfo(repo_root, wt_path, branch, base_commit)


def _relativize_worktree_gitdir(wt_path: Path) -> None:
    """Rewrite linked-worktree ``.git`` / ``gitdir`` pointers with relative POSIX paths (WSL only).

    Windows ``git worktree add`` writes an absolute ``D:/...`` path into ``.git``,
    which Linux Git inside WSL2 cannot open. Relative forward-slash paths resolve
    identically from both Windows Git and WSL2 Linux Git on the same drive without
    mutating the repository's ``extensions.relativeWorktrees`` format.
    """
    dot_git = wt_path / ".git"
    if not dot_git.is_file():
        raise CoderError(
            f"Linked worktree {wt_path} is missing its .git pointer file",
            reason="worktree_relativize_failed",
        )
    raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    if not raw.startswith("gitdir:"):
        raise CoderError(
            f"Unexpected .git pointer format in {wt_path}",
            reason="worktree_relativize_failed",
        )
    target_raw = raw[len("gitdir:") :].strip()
    if not target_raw:
        raise CoderError(
            f"Empty gitdir pointer in {wt_path}",
            reason="worktree_relativize_failed",
        )
    gitdir = Path(target_raw)
    if not gitdir.is_absolute():
        gitdir = (wt_path / gitdir).resolve()
    else:
        gitdir = gitdir.resolve()
    back_pointer = gitdir / "gitdir"
    if not gitdir.is_dir() or not back_pointer.is_file():
        raise CoderError(
            f"Worktree gitdir metadata missing at {gitdir}",
            reason="worktree_relativize_failed",
        )
    try:
        rel_to_gitdir = os.path.relpath(gitdir, wt_path).replace("\\", "/")
        rel_to_dot_git = os.path.relpath(dot_git, gitdir).replace("\\", "/")
    except ValueError as exc:
        raise CoderError(
            f"Worktree {wt_path} and gitdir {gitdir} are on different drives",
            reason="wsl_cross_drive_worktree",
        ) from exc
    _write_text_preserving_attrs(dot_git, f"gitdir: {rel_to_gitdir}\n")
    _write_text_preserving_attrs(back_pointer, f"{rel_to_dot_git}\n")


def _write_text_preserving_attrs(path: Path, text: str) -> None:
    """Overwrite ``path`` even when Windows sets ``FILE_ATTRIBUTE_HIDDEN`` (e.g. linked ``.git``)."""
    data = text.encode("utf-8")
    if path.exists():
        with path.open("r+b") as fh:
            fh.seek(0)
            fh.write(data)
            fh.truncate()
        return
    path.write_bytes(data)


def _isolated_branch_namespace(branch: str) -> str:
    """Return the per-worktree ref parent directory for ``clio/<slug>/work`` branches, else ``""``."""
    parts = [p for p in branch.strip().split("/") if p]
    if len(parts) >= 3 and parts[0] == "clio":
        return "/".join(parts[:-1])
    return ""


def _branch_in_namespace(branch: str, namespace: str) -> bool:
    cleaned = branch.strip()
    return cleaned == namespace or cleaned.startswith(f"{namespace}/")


def _resolve_repo_commondir(repo_root: Path) -> Path | None:
    rc, out, _err = _run_git(repo_root, ["rev-parse", "--git-common-dir"])
    if rc != 0:
        return None
    raw = _decode(out)
    if not raw:
        return None
    common = Path(raw)
    return (repo_root / common).resolve() if not common.is_absolute() else common.resolve()


def _packed_refs_in_namespace(
    commondir: Path, namespace: str, *, exclude_branch: str = ""
) -> list[str]:
    packed = commondir / "packed-refs"
    if not packed.is_file():
        return []
    target_prefix = f"refs/heads/{namespace}/"
    exact_ns = f"refs/heads/{namespace}"
    own_ref = f"refs/heads/{exclude_branch}" if exclude_branch else ""
    matches: list[str] = []
    try:
        for raw_line in packed.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "^")):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            refname = parts[1]
            if own_ref and refname == own_ref:
                continue
            if refname == exact_ns or refname.startswith(target_prefix):
                matches.append(refname)
    except OSError:
        return []
    return matches


def _dir_has_non_owned_entries(parent_dir: Path, *, allowed_leaf: str = "") -> list[str]:
    """Return any entries in ``parent_dir`` other than ``allowed_leaf`` (and its ``.lock``)."""
    if not parent_dir.exists():
        return []
    if not parent_dir.is_dir():
        return [parent_dir.name]
    allowed = {allowed_leaf, f"{allowed_leaf}.lock"} if allowed_leaf else set()
    extras: list[str] = []
    for child in parent_dir.iterdir():
        if child.name in allowed and not child.is_dir():
            continue
        extras.append(child.name)
    return sorted(extras)


def _assert_exclusive_branch_namespace(repo_root: Path, namespace: str, branch: str) -> None:
    """Refuse worktree creation if any ref, log, or worktree already occupies ``namespace``."""
    rc, out, _err = _run_git(
        repo_root,
        ["for-each-ref", "--format=%(refname)", f"refs/heads/{namespace}"],
    )
    existing_refs = (
        [line.strip() for line in _decode(out).splitlines() if line.strip()] if rc == 0 else []
    )
    if existing_refs:
        raise CoderError(
            (
                f"Worktree branch namespace {namespace!r} already contains refs "
                f"({', '.join(existing_refs[:3])}); each worktree must exclusively own its "
                "branch ref and log parent."
            ),
            reason="worktree_branch_namespace_in_use",
            namespace=namespace,
            branch=branch,
            existing_refs=existing_refs,
        )
    for wt in _list_worktrees(repo_root):
        if wt.branch and _branch_in_namespace(wt.branch, namespace):
            raise CoderError(
                (
                    f"Worktree branch namespace {namespace!r} is already checked out by "
                    f"worktree {wt.path} on branch {wt.branch!r}."
                ),
                reason="worktree_branch_namespace_in_use",
                namespace=namespace,
                branch=branch,
                existing_worktree=str(wt.path),
                existing_branch=wt.branch,
            )
    commondir = _resolve_repo_commondir(repo_root)
    if commondir is not None:
        packed_conflicts = _packed_refs_in_namespace(commondir, namespace)
        if packed_conflicts:
            raise CoderError(
                (
                    f"Worktree branch namespace {namespace!r} already contains packed refs "
                    f"({', '.join(packed_conflicts[:3])})."
                ),
                reason="worktree_branch_namespace_in_use",
                namespace=namespace,
                branch=branch,
                existing_refs=packed_conflicts,
            )
        ref_ns = commondir / "refs" / "heads" / Path(*namespace.split("/"))
        ref_extras = _dir_has_non_owned_entries(ref_ns)
        if ref_extras:
            raise CoderError(
                (
                    f"Worktree ref parent {ref_ns} already contains entries "
                    f"({', '.join(ref_extras[:3])})."
                ),
                reason="worktree_branch_namespace_in_use",
                namespace=namespace,
                branch=branch,
                existing_entries=ref_extras,
            )
        log_ns = commondir / "logs" / "refs" / "heads" / Path(*namespace.split("/"))
        log_extras = _dir_has_non_owned_entries(log_ns)
        if log_extras:
            raise CoderError(
                (
                    f"Worktree reflog parent {log_ns} already contains entries "
                    f"({', '.join(log_extras[:3])})."
                ),
                reason="worktree_branch_namespace_in_use",
                namespace=namespace,
                branch=branch,
                existing_entries=log_extras,
            )


def _sibling_worktree_branches_in_namespace(
    commondir: Path, own_gitdir: Path, namespace: str
) -> list[str]:
    """Check main checkout HEAD and all other linked worktree HEADs for shared ``namespace``."""
    shared: list[str] = []
    main_branch = _worktree_branch_from_gitdir(commondir)
    if main_branch and _branch_in_namespace(main_branch, namespace):
        shared.append(main_branch)
    worktrees_dir = commondir / "worktrees"
    if worktrees_dir.is_dir():
        own_resolved = own_gitdir.resolve()
        for entry in worktrees_dir.iterdir():
            if not entry.is_dir():
                continue
            try:
                if entry.resolve() == own_resolved:
                    continue
            except OSError:
                continue
            other_branch = _worktree_branch_from_gitdir(entry)
            if other_branch and _branch_in_namespace(other_branch, namespace):
                shared.append(other_branch)
    return shared


def _worktree_branch_from_gitdir(gitdir: Path) -> str:
    head_file = gitdir / "HEAD"
    if not head_file.is_file():
        return ""
    try:
        raw = head_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    prefix = "ref: refs/heads/"
    return raw[len(prefix) :].strip() if raw.startswith(prefix) else ""


def worktree_git_write_roots(worktree_path: Path | str) -> list[Path]:
    """Return the minimal Git metadata dirs needed to commit ONLY on this worktree's branch.

    Grants write access ONLY to:
    - the linked worktree's own admin dir (``.git/worktrees/<name>``)
    - a private object store inside that admin dir, never the shared ``objects``
    - this worktree's own exclusively owned branch ref/log namespace
      (``refs/heads/clio/<slug>`` and ``logs/refs/heads/clio/<slug>``)

    Refuses (fail closed via ``CoderError``) if any sibling ref, packed-ref, reflog,
    or other worktree shares that parent namespace, so the worker can never write
    to ``main``, ``develop``, or another session's branch before explicit landing.
    """
    wt = Path(worktree_path).expanduser()
    dot_git = wt / ".git"
    if not dot_git.is_file():
        return []
    try:
        raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return []
    if not raw.startswith("gitdir:"):
        return []
    target_raw = raw[len("gitdir:") :].strip()
    if not target_raw:
        return []
    gitdir = Path(target_raw)
    if not gitdir.is_absolute():
        gitdir = (wt / gitdir).resolve()
    else:
        gitdir = gitdir.resolve()
    if not gitdir.is_dir():
        return []
    roots: list[Path] = [gitdir]
    commondir_file = gitdir / "commondir"
    if commondir_file.is_file():
        try:
            common_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            common_raw = ""
        if common_raw:
            commondir = (gitdir / common_raw).resolve()
            if commondir.is_dir():
                branch = _worktree_branch_from_gitdir(gitdir)
                namespace = _isolated_branch_namespace(branch)
                if namespace:
                    leaf = branch.rsplit("/", 1)[-1]
                    ref_ns = commondir / "refs" / "heads" / Path(*namespace.split("/"))
                    log_ns = commondir / "logs" / "refs" / "heads" / Path(*namespace.split("/"))
                    if ref_ns.resolve() != ref_ns or log_ns.resolve() != log_ns:
                        raise CoderError("Redirected worktree refs", reason="worktree_not_owned")
                    sibling_branches = _sibling_worktree_branches_in_namespace(
                        commondir, gitdir, namespace
                    )
                    packed_siblings = _packed_refs_in_namespace(
                        commondir, namespace, exclude_branch=branch
                    )
                    ref_extras = _dir_has_non_owned_entries(ref_ns, allowed_leaf=leaf)
                    log_extras = _dir_has_non_owned_entries(log_ns, allowed_leaf=leaf)
                    if sibling_branches or packed_siblings or ref_extras or log_extras:
                        raise CoderError(
                            (
                                f"Refusing Git ref/log write grant for worktree branch {branch!r}: "
                                f"namespace {namespace!r} is not exclusively owned by this session."
                            ),
                            reason="worktree_branch_namespace_shared",
                            namespace=namespace,
                            branch=branch,
                            sibling_branches=sibling_branches,
                            packed_siblings=packed_siblings,
                            ref_extras=ref_extras,
                            log_extras=log_extras,
                        )
                    ref_ns.mkdir(parents=True, exist_ok=True)
                    roots.append(ref_ns)
                    logs_root = commondir / "logs" / "refs" / "heads"
                    if logs_root.is_dir():
                        log_ns.mkdir(parents=True, exist_ok=True)
                        roots.append(log_ns)
    return roots


def remove_worktree(
    repo_path: Path | str,
    worktree_path: Path | str,
    *,
    force: bool = False,
    delete_branch: bool = False,
    branch_name: str | None = None,
) -> None:
    repo_root = resolve_repo_root(repo_path)
    target = Path(worktree_path).resolve()
    worktrees = _list_worktrees(repo_root)
    if not worktrees or target in (worktrees[0].path.resolve(), repo_root):
        raise CoderError(
            f"Refusing to remove main checkout: {target}", reason="cannot_remove_main_worktree"
        )
    matched = next((r for r in worktrees[1:] if r.path.resolve() == target), None)
    if target.exists():
        _git_checked(
            repo_root,
            ["worktree", "remove", *(["--force"] if force else []), str(target)],
            "worktree_remove_failed",
            f"Failed to remove worktree {target}",
        )
    _git_checked(
        repo_root,
        ["worktree", "prune"],
        "worktree_prune_failed",
        f"Failed to prune worktree metadata for {target}",
    )
    if delete_branch:
        br = branch_name or (matched.branch if matched is not None else "")
        if br:
            _git_checked(
                repo_root, ["branch", "-D", br], "branch_delete_failed", f"Failed to delete {br}"
            )
            namespace = _isolated_branch_namespace(br)
            if namespace:
                rc_cd, out_cd, _ = _run_git(repo_root, ["rev-parse", "--git-common-dir"])
                if rc_cd == 0 and _decode(out_cd):
                    commondir = (repo_root / _decode(out_cd)).resolve()
                    parts = Path(*namespace.split("/"))
                    for base in (
                        commondir / "refs" / "heads",
                        commondir / "logs" / "refs" / "heads",
                    ):
                        ns_dir = base / parts
                        if ns_dir.is_dir():
                            try:
                                ns_dir.rmdir()
                            except OSError:
                                pass


def _parse_porcelain_z(raw: bytes) -> list[tuple[str, str]]:
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    entries: list[tuple[str, str]] = []
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        idx += 1
        if not tok:
            continue
        text = tok.decode("utf-8", errors="replace")
        if len(text) < 4:
            continue
        xy, path = text[:2], text[3:]
        if xy[0] in {"R", "C"} or xy[1] in {"R", "C"}:
            idx += 1
        entries.append((xy, path))
    return entries


def _is_binary(file_path: Path) -> bool:
    try:
        with file_path.open("rb") as handle:
            return b"\x00" in handle.read(_BINARY_PROBE_BYTES)
    except OSError:
        return True


def _untracked_lines(wt_root: Path, rel_path: str) -> tuple[int, int]:
    fp = wt_root / rel_path
    if not fp.is_file() or _is_binary(fp):
        return (0, 0)
    lines = 0
    last = b"\n"
    try:
        with fp.open("rb") as handle:
            while chunk := handle.read(65536):
                lines += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return (0, 0)
    return (lines + (last != b"\n"), 0)


def _diff_stats(raw: bytes) -> dict[str, tuple[str, int, int]]:
    """Join Git's --raw and --numstat -z sections by destination path."""
    statuses: dict[str, str] = {}
    stats: dict[str, tuple[str, int, int]] = {}
    fields = iter(raw.decode("utf-8", errors="replace").split("\0"))
    for field in fields:
        if not field:
            continue
        if field.startswith(":"):
            status = field.rsplit(" ", 1)[1][0]
            if status in {"R", "C"}:
                next(fields)  # source path
            statuses[next(fields)] = status
            continue
        ins, dels, path = field.split("\t", 2)
        if not path:
            next(fields)  # rename/copy source
            path = next(fields)
        stats[path] = (
            statuses[path],
            int(ins) if ins != "-" else 0,
            int(dels) if dels != "-" else 0,
        )
    return stats


def worktree_status(
    worktree_path: Path | str,
    *,
    base_commit: str | None = None,
    resolved_root: Path | None = None,
    head_commit: str | None = None,
) -> WorktreeStatus:
    wt_root = resolved_root if resolved_root is not None else resolve_repo_root(worktree_path)
    if head_commit is not None:
        has_head, head = (bool(head_commit), head_commit)
    else:
        rc_h, out_h, _ = _run_git(wt_root, ["rev-parse", "--verify", "HEAD"])
        has_head, head = (rc_h == 0, _decode(out_h) if rc_h == 0 else "")
    rc_b, out_b, _ = _run_git(wt_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    branch = _decode(out_b) if rc_b == 0 else ""

    out_st = _git_checked(
        wt_root,
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        "git_status_failed",
        "git status failed",
    )
    porcelain = _parse_porcelain_z(out_st)
    num_args = [
        "diff",
        "--raw",
        "--numstat",
        "-z",
        *([base_commit] if base_commit else ["HEAD"] if has_head else []),
    ]
    stats = _diff_stats(_git_checked(wt_root, num_args, "git_diff_failed", "git diff failed"))

    files: list[ChangedFile] = []
    seen: set[str] = set()
    for xy, rel in porcelain:
        seen.add(rel)
        untracked = xy == "??"
        if rel in stats:
            _, ins, dels = stats[rel]
        else:
            ins, dels = _untracked_lines(wt_root, rel) if untracked else (0, 0)
        files.append(
            ChangedFile(
                path=rel,
                status=xy.strip() or "M",
                staged=not untracked and xy[0] not in {" ", "?"},
                unstaged=not untracked and xy[1] not in {" ", "?"},
                untracked=untracked,
                insertions=ins,
                deletions=dels,
            )
        )
    if base_commit is not None:
        for rel, (status, ins, dels) in stats.items():
            if rel not in seen:
                files.append(ChangedFile(rel, status, False, False, False, ins, dels))
    return WorktreeStatus(wt_root, head, branch, base_commit, bool(porcelain), files)


def worktree_diff(
    worktree_path: Path | str,
    *,
    base_commit: str | None = None,
    path: str | None = None,
    against_base: bool = True,
    include_untracked: bool = True,
    max_bytes: int = 512_000,
) -> WorktreeDiff:
    from clio_coder.git_publish import validate_worktree_relpath  # noqa: PLC0415

    wt_root = resolve_repo_root(worktree_path)
    rel_filter = validate_worktree_relpath(wt_root, path) if path else None
    rc_h, _, _ = _run_git(wt_root, ["rev-parse", "--verify", "HEAD"])
    effective_base = base_commit if against_base else None
    base_ref = effective_base if effective_base is not None else ("HEAD" if rc_h == 0 else "")
    args = ["diff", *([base_ref] if base_ref else [])]
    if rel_filter:
        args.extend(["--", rel_filter])
    out_diff = _git_checked(wt_root, args, "git_diff_failed", "git diff failed")
    all_files = worktree_status(wt_root, base_commit=effective_base).files
    files = [f for f in all_files if f.path == rel_filter] if rel_filter else all_files
    chunks = [out_diff] if out_diff else []
    total = len(out_diff)
    if include_untracked:
        for item in files:
            if not item.untracked:
                continue
            abs_file = (wt_root / item.path).resolve()
            if not abs_file.is_file() or _is_binary(abs_file):
                continue
            if total > max_bytes:
                total += abs_file.stat().st_size
                continue
            rc_u, out_u, _ = _run_git(wt_root, ["diff", "--no-index", "--", os.devnull, item.path])
            if rc_u in {0, 1} and out_u:
                chunks.append(out_u)
                total += len(out_u)
    combined = b"".join(chunks)
    truncated = total > max_bytes
    bounded = combined[:max_bytes] if truncated else combined
    return WorktreeDiff(
        wt_root, base_ref, bounded.decode("utf-8", errors="replace"), truncated, total, files
    )


def _rev(cwd: Path, ref: str) -> str:
    rc, out, _ = _run_git(cwd, ["rev-parse", "-q", "--verify", f"{ref}^{{commit}}"])
    return _decode(out) if rc == 0 else ""


def _commit_list(cwd: Path, rev_range: str) -> list[CommitSummary]:
    out = _git_checked(
        cwd,
        ["log", f"--max-count={_COMMIT_LIST_LIMIT}", "--format=%H%x00%s", rev_range],
        "git_log_failed",
        "git log failed",
    )
    res: list[CommitSummary] = []
    for line in out.decode("utf-8", errors="replace").splitlines():
        sha, _, subj = line.partition("\x00")
        if sha:
            res.append(CommitSummary(sha, subj))
    return res


def commits_since(worktree: Path, base_commit: str) -> list[CommitSummary]:
    """List commits a session made beyond its recorded starting revision."""
    return _commit_list(worktree, f"{base_commit}..HEAD")


def land_branch(
    worktree_path: Path | str,
    *,
    base_branch: str,
    strategy: LandStrategy = "squash",
    message: str | None = None,
    title: str = "",
) -> LandResult:
    """Land committed work from ``worktree_path``'s branch onto ``base_branch`` safely."""
    if strategy not in ("auto", "ff_only", "squash"):
        raise CoderError("Unknown landing strategy", reason="invalid_land_strategy")
    wt_root = resolve_repo_root(worktree_path)
    rc_b, out_b, _ = _run_git(wt_root, ["symbolic-ref", "--short", "-q", "HEAD"])
    branch = _decode(out_b) if rc_b == 0 else ""
    if not branch:
        raise CoderError("Worktree is not on a branch", reason="detached_head")
    if branch == base_branch:
        raise CoderError("Base branch is the thread's own branch", reason="invalid_base_branch")
    st = worktree_status(wt_root)
    if st.dirty:
        raise CoderError(
            "Commit or revert uncommitted changes before landing",
            reason="uncommitted_changes",
            files=[f.path for f in st.files],
        )
    base_before = _rev(wt_root, f"refs/heads/{base_branch}")
    if not base_before:
        raise CoderError(
            f"Base branch {base_branch!r} does not exist", reason="unknown_base_branch"
        )
    head = _rev(wt_root, "HEAD")
    commits = _commit_list(wt_root, f"{base_before}..{head}")
    refused = LandResult(
        wt_root, branch, base_branch, "up_to_date", False, base_before, base_before, commits
    )
    if not commits:
        return refused

    rc_ff, _, _ = _run_git(wt_root, ["merge-base", "--is-ancestor", base_before, head])
    fast_forward = rc_ff == 0
    if not fast_forward and strategy == "ff_only":
        return replace(refused, outcome="not_fast_forward")

    rc_mt, out_mt, err_mt = _run_git(
        wt_root, ["merge-tree", "--write-tree", "--name-only", base_before, head]
    )
    if rc_mt not in (0, 1):
        raise CoderError(
            "git merge-tree failed", reason="merge_check_failed", stderr=_decode(err_mt)
        )
    head_part, _, msg_part = out_mt.decode("utf-8", errors="replace").partition("\n\n")
    lines = head_part.splitlines()
    tree = lines[0].strip() if lines else ""
    conflicts = sorted({line for line in lines[1:] if line}) if rc_mt == 1 else []
    notes = [line for line in msg_part.splitlines() if line.strip()]
    if rc_mt == 1:
        return replace(refused, outcome="conflicts", conflicts=conflicts, messages=notes)

    text = (message or "").strip()
    outcome: LandOutcome = "squashed"
    if strategy == "squash":
        text = text or (title.strip() or commits[0].subject or f"Land {branch}")
        parents = ["-p", base_before]
    elif fast_forward:
        outcome, parents = "fast_forward", []
    else:
        text = text or f"Merge branch '{branch}' into {base_branch}"
        outcome, parents = "merged", ["-p", base_before, "-p", head]

    new_tip = head
    if parents:
        out_c = _git_checked(
            wt_root,
            ["commit-tree", tree, *parents, "-m", text],
            "land_commit_failed",
            "commit-tree failed",
        )
        new_tip = _decode(out_c)

    checkout = next(
        (r.path for r in _list_worktrees(wt_root) if r.branch == base_branch and not r.bare), None
    )
    if checkout is not None:
        if worktree_status(checkout).dirty or _rev(checkout, "HEAD") != base_before:
            raise CoderError("Base checkout is dirty or has moved", reason="base_checkout_dirty")
        rc_adv, _, err_adv = _run_git(checkout, ["merge", "--ff-only", new_tip])
        if rc_adv != 0:
            raise CoderError(
                f"Base checkout at {checkout} refused fast-forward",
                reason="base_checkout_dirty",
                stderr=_decode(err_adv),
            )
    else:
        _git_checked(
            wt_root,
            [
                "update-ref",
                "-m",
                f"clio-coder: land {branch}",
                f"refs/heads/{base_branch}",
                new_tip,
                base_before,
            ],
            "land_ref_update_failed",
            f"Failed to advance {base_branch!r}",
        )
    if _rev(wt_root, f"refs/heads/{base_branch}") != new_tip:
        raise CoderError("Base moved during landing", reason="land_base_changed")
    if outcome == "squashed":
        _git_checked(
            wt_root,
            ["reset", "--keep", new_tip],
            "land_thread_sync_failed",
            f"Base advanced to {new_tip}, but the thread could not be synchronized",
        )

    return replace(
        refused,
        outcome=outcome,
        landed=True,
        base_after=_rev(wt_root, f"refs/heads/{base_branch}"),
        updated_checkout=str(checkout) if checkout else "",
        thread_head=_rev(wt_root, "HEAD"),
    )
