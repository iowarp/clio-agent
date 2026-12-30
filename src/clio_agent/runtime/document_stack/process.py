"""Portable, cancellable subprocess and native document-tool discovery."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


class DocumentError(RuntimeError):
    """A document operation failed without producing verified output."""


class DocumentTimedOut(DocumentError):
    """A document operation took longer than its caller allows; its process tree was killed."""


class DocumentCancelled(DocumentError):
    """The person or the turn stopped a document operation; its process tree was killed."""


#: A document job runs until it exits or someone stops it. While it runs, the
#: watcher is told how long it has been going: first after this many seconds,
#: then every ``HEARTBEAT_EVERY_S``.
HEARTBEAT_FIRST_S = 10.0
HEARTBEAT_EVERY_S = 15.0
#: A job whose process tree has used no CPU for this long is reported as stalled
#: (still running, never killed for it): the person sees it and can stop it.
STALL_IDLE_S = 30.0
#: CPU seconds of the whole tree below which a sample counts as no work.
_STALL_CPU_EPSILON_S = 0.05
_STALL_SAMPLE_S = 2.0
_POLL_S = 0.25

#: ``heartbeat(elapsed_s, stalled_s)``: ``stalled_s`` is how long the job has done no
#: work, or ``None`` while it is working (or its work cannot be measured).
Heartbeat = Callable[[float, float | None], None]

_WATCH: ContextVar[tuple[Callable[[], bool] | None, Heartbeat | None]] = ContextVar(
    "clio_document_watch", default=(None, None)
)
_TERMINATING = threading.Event()
_CLEANUP_THREAD_ID: int | None = None
_ACTIVE_CHILDREN_LOCK = threading.Lock()
_ACTIVE_CHILDREN: set[subprocess.Popen[Any]] = set()


def is_terminating() -> bool:
    """Whether this process has received a termination signal (SIGTERM/SIGHUP)."""
    return _TERMINATING.is_set()


def _cancelled_by_termination() -> bool:
    return _TERMINATING.is_set() and threading.get_ident() != _CLEANUP_THREAD_ID


def allow_cleanup_commands_on_current_thread() -> None:
    """Permit registered exit cleanup handlers on this thread to run subprocesses."""
    global _CLEANUP_THREAD_ID  # noqa: PLW0603
    _CLEANUP_THREAD_ID = threading.get_ident()


def kill_active_children() -> int:
    """Kill every active child process started by this worker, including recursive descendants."""
    with _ACTIVE_CHILDREN_LOCK:
        active = [child for child in _ACTIVE_CHILDREN if child.poll() is None]
    for child in active:
        kill_tree(child)
    killed = len(active)
    try:
        import psutil  # noqa: PLC0415

        try:
            descendants = psutil.Process(os.getpid()).children(recursive=True)
        except (psutil.Error, OSError):
            descendants = []
        for child in reversed(descendants):
            try:
                child.kill()
                killed += 1
            except (psutil.Error, OSError):
                pass
        if descendants:
            psutil.wait_procs(descendants, timeout=2.0)
    except ImportError:
        pass
    return killed


@contextlib.contextmanager
def cancellable_pool(*, max_workers: int, thread_name_prefix: str) -> Iterator[ThreadPoolExecutor]:
    """ThreadPoolExecutor that skips blocking thread joins when terminating."""
    executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
    try:
        yield executor
    except BaseException:
        executor.shutdown(wait=not _TERMINATING.is_set(), cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=True)


def stall_message(name: str, stalled_s: float) -> str:
    """Say plainly that a job is stuck."""
    return (
        f"{name} has done no work for {stalled_s:.0f} s and may be stuck."
        " Stop the turn to cancel it."
    )


class _WorkMeter:
    """Seconds since ``process``'s tree last used CPU; ``None`` when it cannot be measured.

    A tree containing a process this user may not inspect (a sandbox account's worker)
    is never called stalled on partial evidence. Neither is a tree that may not be
    listed: macOS Seatbelt denies a fenced worker the process listing, so the worker's
    own meter is unknown and the job runs on. The host meters that worker's whole tree
    from outside the fence, so the person still sees a stall.
    """

    def __init__(self, process: subprocess.Popen[Any]) -> None:
        self._pid = process.pid
        self._cpu: float | None = None
        self._busy_at = time.monotonic()
        self._sampled_at = 0.0
        self._unknown = False

    def stalled_s(self, now: float) -> float | None:
        if self._unknown:
            return None
        if now - self._sampled_at >= _STALL_SAMPLE_S:
            self._sampled_at = now
            cpu = self._tree_cpu()
            if cpu is None:
                self._unknown = True
                logger.info("reason=document_process_unmetered pid=%s", self._pid)
                return None
            if self._cpu is None or cpu - self._cpu > _STALL_CPU_EPSILON_S:
                self._busy_at = now
                self._cpu = cpu
        idle = now - self._busy_at
        return idle if idle >= STALL_IDLE_S else None

    def _tree_cpu(self) -> float | None:
        try:
            import psutil
        except ImportError:
            return None
        try:
            root = psutil.Process(self._pid)
            tree = [root, *root.children(recursive=True)]
        except psutil.NoSuchProcess:
            return self._cpu
        except (psutil.Error, OSError):
            # psutil reports a fence's denied sysctl as a plain PermissionError.
            return None
        total = 0.0
        for member in tree:
            try:
                times = member.cpu_times()
            except psutil.NoSuchProcess:
                continue
            except (psutil.Error, OSError):
                return None
            total += times.user + times.system
        return total


@contextlib.contextmanager
def watched(
    cancelled: Callable[[], bool] | None = None,
    heartbeat: Heartbeat | None = None,
) -> Iterator[None]:
    """Scope how document processes started below learn of a stop and report that they run.

    ``cancelled`` is polled while a process runs; when it returns true the whole
    process tree is killed and :class:`DocumentCancelled` is raised. ``heartbeat``
    receives the elapsed seconds while a process is still running, and how long it
    has done no work once it looks stalled (see :data:`Heartbeat`).
    """
    token = _WATCH.set((cancelled, heartbeat))
    try:
        yield
    finally:
        _WATCH.reset(token)


def stopped() -> bool:
    """Whether the :func:`watched` scope says to stop, for work that starts no process."""
    cancelled, _ = _WATCH.get()
    return _cancelled_by_termination() or (cancelled is not None and cancelled())


def _own_group(process: subprocess.Popen[Any]) -> int | None:
    """``process``'s process group when it leads one (see :func:`run`) and is unreaped."""
    if os.name == "nt" or process.returncode is not None:
        return None
    try:
        return process.pid if os.getpgid(process.pid) == process.pid else None
    except OSError:
        return None


def kill_tree(process: subprocess.Popen[Any]) -> None:
    """Kill ``process`` and every descendant, then reap it.

    Descendants are listed where the OS allows it. Where a fence denies the listing
    (macOS Seatbelt), a process that leads its own group is still ended whole by
    signalling the group, and ``process`` itself is always killed.
    """
    group = _own_group(process)
    children: list[Any] = []
    psutil_mod: Any = None
    try:
        import psutil

        psutil_mod = psutil
        try:
            children = psutil_mod.Process(process.pid).children(recursive=True)
        except (psutil_mod.Error, OSError):
            children = []
        for child in reversed(children):
            try:
                child.kill()
            except (psutil_mod.Error, OSError):
                pass
    except ImportError:
        pass
    if os.name != "nt" and group is not None:
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            pass
    try:
        process.kill()
    except OSError:
        pass
    try:
        process.communicate(timeout=30)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        pass
    if children and psutil_mod is not None:
        try:
            psutil_mod.wait_procs(children, timeout=5.0)
        except (psutil_mod.Error, OSError):
            pass


def wait_process(
    process: subprocess.Popen[Any],
    *,
    name: str,
    timeout: float | None = None,
    cancelled: Callable[[], bool] | None = None,
    heartbeat: Heartbeat | None = None,
    text: str | None = None,
) -> tuple[Any, Any]:
    """Wait for ``process`` with no time limit unless ``timeout`` is given.

    ``text`` is written to its standard input, which is then closed.

    A stop from ``cancelled`` (or the :func:`watched` scope) kills the process
    tree and raises :class:`DocumentCancelled`. ``timeout`` is for
    infrastructure steps only; an agent's document job never sets it.

    A job whose tree does no work for :data:`STALL_IDLE_S` (one blocked on something its
    sandbox denies, say) is not killed: it is logged and reported to
    ``heartbeat`` at once as stalled, and a stop then says it was stuck. Whatever
    ends the wait early ends the process tree too, so nothing is left orphaned.
    """
    scoped_cancelled, scoped_heartbeat = _WATCH.get()
    base_cancelled = cancelled or scoped_cancelled
    effective_cancelled = (
        (lambda: base_cancelled() or _cancelled_by_termination())
        if base_cancelled is not None
        else _cancelled_by_termination
    )
    try:
        return _wait(
            process,
            name=name,
            timeout=timeout,
            cancelled=effective_cancelled,
            heartbeat=heartbeat or scoped_heartbeat,
            text=text,
        )
    except BaseException:
        if process.returncode is None:
            kill_tree(process)
        raise


def _wait(
    process: subprocess.Popen[Any],
    *,
    name: str,
    timeout: float | None,
    cancelled: Callable[[], bool] | None,
    heartbeat: Heartbeat | None,
    text: str | None,
) -> tuple[Any, Any]:
    started = time.monotonic()
    next_beat = started + HEARTBEAT_FIRST_S
    meter = _WorkMeter(process) if timeout is None else None
    stalled: float | None = None
    while True:
        if cancelled is not None and cancelled():
            kill_tree(process)
            if stalled is not None:
                raise DocumentCancelled(
                    f"{name} was stopped after doing no work for {stalled:.0f} s (stuck); "
                    "its processes were ended"
                )
            raise DocumentCancelled(f"{name} was stopped; its processes were ended")
        now = time.monotonic()
        if timeout is not None and now - started >= timeout:
            kill_tree(process)
            raise DocumentTimedOut(f"{name} exceeded {timeout:g} seconds")
        wait = _POLL_S if timeout is None else max(0.0, min(_POLL_S, started + timeout - now))
        try:
            # Retrying communicate after TimeoutExpired loses no output.
            return process.communicate(input=text, timeout=wait)
        except subprocess.TimeoutExpired:
            text = None  # The first call goes on writing it; a second one may not name it again.
        now = time.monotonic()
        was_stalled = stalled is not None
        stalled = meter.stalled_s(now) if meter is not None else None
        if stalled is not None and not was_stalled:
            logger.warning(
                "reason=document_process_stalled name=%s pid=%s idle_s=%.0f elapsed_s=%.0f",
                name,
                process.pid,
                stalled,
                now - started,
            )
            next_beat = now
        elif stalled is None and was_stalled:
            logger.info("reason=document_process_resumed name=%s pid=%s", name, process.pid)
            next_beat = now
        if heartbeat is not None and now >= next_beat:
            next_beat = now + HEARTBEAT_EVERY_S
            try:
                heartbeat(now - started, stalled)
            except (RuntimeError, TimeoutError):
                # The watcher's delivery failed (its loop is gone or busy); the job runs on.
                logger.warning(
                    "reason=document_heartbeat_failed name=%s pid=%s",
                    name,
                    process.pid,
                    exc_info=True,
                )


def _windows_dacl_protected(path: Path) -> bool:
    """Inspect one directory's ACL without walking its descendants."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("advapi32", use_last_error=True)
    get_security = api.GetFileSecurityW
    get_security.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_security.restype = wintypes.BOOL
    needed = wintypes.DWORD()
    get_security(str(path), 4, None, 0, ctypes.byref(needed))
    if not needed.value:
        raise DocumentError(f"Cannot inspect document-directory permissions: {ctypes.WinError()}")
    descriptor = ctypes.create_string_buffer(needed.value)
    if not get_security(str(path), 4, descriptor, needed.value, ctypes.byref(needed)):
        raise DocumentError(f"Cannot read document-directory permissions: {ctypes.WinError()}")
    get_control = api.GetSecurityDescriptorControl
    get_control.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_control.restype = wintypes.BOOL
    control, revision = wintypes.WORD(), wintypes.DWORD()
    if not get_control(descriptor, ctypes.byref(control), ctypes.byref(revision)):
        raise DocumentError(f"Cannot inspect document ACL inheritance: {ctypes.WinError()}")
    return bool(control.value & 0x1000)  # SE_DACL_PROTECTED


def inherit_parent_access(path: Path) -> None:
    """Keep published document directories accessible under their parent's existing grants.

    Windows Python 3.13+ creates private temporary directories with a protected
    ACL, which excludes the host or sandbox user from shared output/cache directories.
    Only protected roots need repair; ordinary calls never recursively reapply permissions.
    """
    if _windows_dacl_protected(path):
        run(["icacls", str(path), "/inheritancelevel:e", "/Q"], cwd=path, timeout=30)


#: Written into CLIO-owned workspace machinery directories. ripgrep (the agent's
#: fs_search/fs_glob, and ``rg`` in a shell) honours ``.ignore`` files, so their
#: contents stay out of searches for the user's files.
SEARCH_IGNORE_MARKER = "# Written by CLIO: generated document machinery, not user files.\n# Keeps it out of searches.\n*\n"
#: The same for git: the document toolchain leaves tens of MB of node_modules in
#: the workspace, which ``git add -A`` in the person's project would otherwise stage.
GIT_IGNORE_MARKER = "# Written by CLIO: generated document machinery, not user files.\n# Keeps it out of version control.\n*\n"


def mark_machinery_ignored(directory: Path) -> None:
    """Hide ``directory``'s contents from ripgrep and git, writing each marker if absent."""
    for name, text in ((".ignore", SEARCH_IGNORE_MARKER), (".gitignore", GIT_IGNORE_MARKER)):
        marker = directory / name
        try:
            if not marker.exists():
                marker.write_text(text, encoding="utf-8")
        except OSError:
            pass


def scratch_root(workspace: Path, *, create: bool = True) -> Path:
    """Create workspace-owned scratch storage without following an escaping link."""
    workspace = workspace.resolve()
    root = (workspace / ".tmp" / "clio-documents").resolve()
    if not root.is_relative_to(workspace):
        raise DocumentError("Document scratch storage escapes the active workspace")
    if create:
        root.mkdir(parents=True, exist_ok=True)
        mark_machinery_ignored(root)
    return root


def end_on_termination() -> None:
    """Turn SIGTERM/SIGHUP into an exit that unwinds, so ``finally`` cleanup runs.

    A confined worker starts its converters in process groups of their own (:func:`run`),
    out of reach of a signal sent to this worker's group. Windows has neither signal.
    """
    if os.name == "nt":
        return

    def terminated(number: int, _frame: object) -> None:
        _TERMINATING.set()
        raise SystemExit(128 + number)

    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, terminated)


def complete(
    command: list[str],
    *,
    cwd: Path,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    text: str | None = None,
    cancelled: Callable[[], bool] | None = None,
    heartbeat: Heartbeat | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a program without a shell and return what it wrote, whatever its exit code.

    It runs until it exits or is stopped (see :func:`wait_process`). ``text`` is its standard
    input; without it there is none. Children never write bytecode: a ``.pyc`` in an
    application's folder breaks macOS's code-signature seal.

    Raises:
        DocumentError: It did not start, ran out of time (:class:`DocumentTimedOut`) or was
            stopped (:class:`DocumentCancelled`).
    """
    name = Path(command[0]).name
    if _cancelled_by_termination():
        raise DocumentCancelled(f"{name} was stopped; process is terminating")
    env = {**(os.environ if env is None else env), "PYTHONDONTWRITEBYTECODE": "1"}
    flags: dict[str, Any] = {}
    if os.name == "nt":
        flags["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    elif os.environ.get("CLIO_DOCUMENT_CONFINED") == "1":
        # A fence may deny listing processes; leading its own group, the job is
        # still ended whole by kill_tree. The worker passes on its own termination.
        flags["start_new_session"] = True
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL if text is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **flags,
        )
    except OSError as exc:
        raise DocumentError(f"Could not run {name}: {exc}") from exc
    with _ACTIVE_CHILDREN_LOCK:
        _ACTIVE_CHILDREN.add(process)
    try:
        stdout, stderr = wait_process(
            process,
            name=name,
            timeout=timeout,
            cancelled=cancelled,
            heartbeat=heartbeat,
            text=text,
        )
    finally:
        with _ACTIVE_CHILDREN_LOCK:
            _ACTIVE_CHILDREN.discard(process)
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def run(
    command: list[str],
    *,
    cwd: Path,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    cancelled: Callable[[], bool] | None = None,
    heartbeat: Heartbeat | None = None,
) -> str:
    """:func:`complete` a program that has to succeed, and return its output.

    Raises:
        DocumentError: As :func:`complete`, or its exit code was not 0.
    """
    done = complete(
        command, cwd=cwd, timeout=timeout, env=env, cancelled=cancelled, heartbeat=heartbeat
    )
    if done.returncode:
        detail = (done.stderr or done.stdout).strip()[-4000:]
        raise DocumentError(f"{Path(command[0]).name} exited {done.returncode}: {detail}")
    return done.stdout or done.stderr


def find_native(name: str) -> str | None:
    """Find a native tool: the one ``CLIO_DOCUMENT_<NAME>`` names, else the one on ``PATH``."""
    override = os.environ.get(f"CLIO_DOCUMENT_{name.upper()}", "").strip()
    if override:
        candidate = Path(override).expanduser().resolve()
        if not candidate.is_file():
            raise DocumentError(f"CLIO_DOCUMENT_{name.upper()} is not an executable file")
        return str(candidate)
    return shutil.which(name)
