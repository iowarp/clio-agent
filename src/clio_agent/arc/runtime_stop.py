"""Clean-stop path for the shared clio-core runtime daemon (issue #765 (c)).

Split out of ``arc/storage.py`` (file-size ratchet, #775/#774) -- this module
owns the "last client releases the daemon" clean-stop sequence: build a
``clio_run stop`` command with the SAME cross-platform helpers as the spawn
path (``_runtime_launcher_path`` for the ``.exe``-aware launcher name and
``_dynamic_library_env_var`` for the OS shared-library path variable), poll
until the runtime actually frees its port, and fall back to a hard pidfile
kill if the clean stop stalls or the launcher cannot be found.

The pidfile registry itself (``_daemon_pidfile`` / ``_kill_daemon_pidfile``)
stays owned by :mod:`clio_agent.arc.storage` -- a handful of other modules
(``clio_core_daemon.py``, ``runtime/disk_gc.py``, ``runtime/process_census.py``,
``runtime/status.py``, tests) already reach it as ``storage._daemon_pidfile()``.
This module therefore imports ``storage`` LAZILY, inside
:func:`stop_runtime_daemon`, rather than at module scope: ``storage.py``
imports this module (to implement ``release_runtime_client``), so a
module-level import here back into ``storage`` would be circular.

This module also owns the shutdown latch (:func:`prepare_runtime_shutdown` /
:func:`reset_runtime_shutdown` / :class:`RuntimeShutdownInProgress`) that
forbids reacquiring the shared runtime once a desktop-managed process has
started tearing down. It moved here from ``storage.py`` (rather than growing
that module past its file-size ratchet baseline, #775/#774) alongside the
clean-stop sequence it gates; ``storage.py`` re-exports all three names for
its existing callers.
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import psutil

from clio_agent.arc import home_runtime, runtime_ownership
from clio_agent.arc.clio_core_config import pin_core_child_env
from clio_agent.arc.clio_core_liveness import (
    _resolve_runtime_port,
    _runtime_alive,
    runtime_socket_status,
)
from clio_agent.arc.daemon_progress import max_wait_s
from clio_agent.arc.runtime_crash import DaemonStillStarting, expect_daemon_exit
from clio_agent.arc.runtime_spawn import _dynamic_library_env_var, _runtime_launcher_path
from clio_agent.runtime.progress import process_work

logger = logging.getLogger(__name__)

# The stop waits as long as the daemon keeps working (CPU or I/O advancing); a slice
# this long with NO progress is a stall (see ``stop_runtime_daemon``). A long stretch --
# a daemon flushing to a slow disk pauses between writes -- yet half of ``clio stop``'s
# 30 s graceful-shutdown window (note: native Desktop escalates at 3 s
# ``GRACEFUL_SHUTDOWN_STALL`` unless the backend exits first, so normal last-owner stops
# must not stall on unrelated teardown before invoking ``clio_run stop``).
# Configurable (``arc.liveness.stop_no_progress_s``), see :func:`stop_no_progress_s`.
_DEFAULT_STOP_NO_PROGRESS_S = 15.0
_RUNTIME_STOP_POLL_SECONDS = 0.025
# After the daemon has already exited and freed its port, a healthy Windows
# ``clio-run.exe stop`` helper finishes within a few milliseconds; waiting a full
# second here stalls Desktop Quit on a wedged helper after stop is already complete.
_WINDOWS_STOP_HELPER_EXIT_GRACE_S = 0.25
# A daemon that received ``clio_run stop`` frees its port within about 2 s; one still
# serving after this window never got the request, and the helper waits for it forever
# (clio-core loses the request when another home's daemon started later). See
# :func:`stop_ack_s`.
_DEFAULT_STOP_ACK_S = 3.0
# Bounds for the pidfile hard-kill fallback: wait after terminate(), then confirm
# kernel exit after kill() before considering the daemon gone or unlinking. Kept
# within ``shutdown_budget.DAEMON_KILL_RESERVE_S`` alongside the 2 s helper stop.
_TERMINATE_WAIT_S = 5.0
_POST_KILL_WAIT_S = 1.0


def stop_no_progress_s() -> float:
    """``arc.liveness.stop_no_progress_s`` / ``CLIO_ARC_LIVENESS_STOP_NO_PROGRESS_S`` (15 s).

    How long a stopping daemon may make no progress (CPU or I/O flat) before it is
    killed. A non-positive value keeps the default.
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    value = conf.resolve(
        "arc.liveness.stop_no_progress_s",
        env="CLIO_ARC_LIVENESS_STOP_NO_PROGRESS_S",
        default=_DEFAULT_STOP_NO_PROGRESS_S,
        cast=conf.as_float,
    )
    return value if value > 0 else _DEFAULT_STOP_NO_PROGRESS_S


def stop_ack_s() -> float:
    """``arc.liveness.stop_ack_s`` / ``CLIO_ARC_LIVENESS_STOP_ACK_S`` (3 s).

    How long a daemon may keep serving its port after ``clio_run stop`` before the
    request counts as undelivered and the daemon is sent SIGTERM, which runs the same
    graceful teardown. A non-positive value keeps the default.
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    value = conf.resolve(
        "arc.liveness.stop_ack_s",
        env="CLIO_ARC_LIVENESS_STOP_ACK_S",
        default=_DEFAULT_STOP_ACK_S,
        cast=conf.as_float,
    )
    return value if value > 0 else _DEFAULT_STOP_ACK_S


def _probe_pid_identity(
    pid: int, recorded_create_time: float | None
) -> tuple[Literal["alive", "gone", "ambiguous"], str | None]:
    """Classify ``pid`` without collapsing access or OS errors into ``gone``."""
    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return "gone", None
    except (psutil.Error, OSError) as exc:
        return "ambiguous", f"{type(exc).__name__}: {exc}"

    if recorded_create_time is not None:
        try:
            current_ctime = float(proc.create_time())
        except psutil.NoSuchProcess:
            return "gone", None
        except (psutil.Error, OSError) as exc:
            return "ambiguous", f"{type(exc).__name__}: {exc}"
        if abs(current_ctime - recorded_create_time) >= 1.0:
            return "gone", None

    try:
        if proc.status() == psutil.STATUS_ZOMBIE:
            return "gone", None
    except psutil.NoSuchProcess:
        return "gone", None
    except (psutil.Error, OSError) as exc:
        return "ambiguous", f"{type(exc).__name__}: {exc}"

    return "alive", None


def _signal_graceful_stop(pid: int, recorded_create_time: float | None) -> bool:
    """Send SIGTERM to the verified daemon; whether it was sent.

    clio-core handles SIGTERM as a graceful stop (the same teardown ``clio_run stop``
    requests), and a second request while it already tears down is harmless. Windows has
    no graceful signal (``terminate`` is a hard kill), so nothing is sent there.
    """
    if os.name == "nt" or _probe_pid_identity(pid, recorded_create_time)[0] != "alive":
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        logger.warning(
            "clio-core daemon SIGTERM failed (pid=%d error=%s: %s)", pid, type(exc).__name__, exc
        )
        return False
    return True


def _daemon_process_alive(pid: int | None, recorded_create_time: float | None) -> bool:
    """Whether the pidfile daemon's process still runs (or cannot be confirmed gone).

    An exited child not yet reaped (a zombie) has stopped: it holds no port and does
    no work. Ambiguous access errors stay conservatively ``True`` so a clean stop
    never claims exit without proof.
    """
    if pid is None:
        return False
    state, _error = _probe_pid_identity(pid, recorded_create_time)
    return state != "gone"


StopPath = Literal[
    "clean_stop",
    "term_stop",
    "stall_kill",
    "helper_failed_kill",
    "launcher_missing_kill",
    "error_kill",
    "not_owned",
    "foreign_listener_kill",
]
KillStatus = Literal[
    "missing",
    "malformed",
    "already_exited",
    "killed",
    "kill_failed",
]
ReleaseStatus = Literal[
    "not_registered",
    "clients_remaining",
    "attach_only",
    "not_owned",
    "stopped_clean",
    "stopped_forced",
    "stop_failed",
]


@dataclass(frozen=True)
class PidfileRecord:
    """Snapshot of one ``clio-runtime.pid`` record for bound kill and conditional unlink."""

    raw: str
    pid: int | None
    recorded_create_time: float | None


@dataclass(frozen=True)
class PidfileKillOutcome:
    """Result of one :func:`kill_daemon_pidfile` attempt."""

    confirmed_gone: bool
    status: KillStatus
    pid: int | None = None
    recorded_create_time: float | None = None
    pidfile_preserved: bool = False
    error: str | None = None


@dataclass(frozen=True)
class StopOutcome:
    """Result of one :func:`stop_runtime_daemon` attempt.

    Attributes:
        stopped: Whether the runtime port freed and the daemon exited on its own
            graceful teardown (no hard pidfile kill was needed).
        path: Which of the stop paths this attempt took -- a structured
            reason for the trace/log, never a control-flow signal (every
            degraded path here already carries its own typed reason, #775
            no-silent-fallback). ``term_stop`` is a clean stop that needed
            SIGTERM because the ``clio_run stop`` request never reached the daemon.
        confirmed_gone: ``True`` only when the owned daemon was verified exited
            (gracefully or via confirmed pidfile kill) or no owned daemon existed.
            ``False`` when exit could not be confirmed (kill failed/timed out,
            ambiguous access error, or missing/malformed/replaced identity for a
            previously owned live process).
        daemon_pid: PID of the owned daemon targeted by the stop, when known.
        reason: Structured failure reason (``DAEMON_KILL_FAILED``) when
            ``confirmed_gone`` is ``False``.
        error: Concise error summary when ``confirmed_gone`` is ``False``.
    """

    stopped: bool
    path: StopPath
    confirmed_gone: bool = True
    daemon_pid: int | None = None
    reason: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class ReleaseRuntimeOutcome:
    """Result of one :func:`clio_agent.arc.storage.release_runtime_client` call."""

    status: ReleaseStatus
    confirmed: bool = True
    stop_outcome: StopOutcome | None = None
    remaining_client_pids: tuple[int, ...] = ()


#: Typed reason for a pidfile kill that did not take (inaccessible or still alive).
DAEMON_KILL_FAILED = "clio_core_daemon_kill_failed"


class DaemonStopError(RuntimeError):
    """Managed teardown could not confirm that the owned clio-core daemon exited."""

    degradation_reason = DAEMON_KILL_FAILED

    def __init__(self, message: str, *, stop_outcome: StopOutcome | None = None) -> None:
        super().__init__(message)
        self.stop_outcome = stop_outcome
        self.pid = stop_outcome.daemon_pid if stop_outcome is not None else None


def classify_release_outcome(stop_outcome: object) -> ReleaseRuntimeOutcome:
    """Classify a :func:`stop_runtime_daemon` result for ``release_runtime_client``."""
    if not isinstance(stop_outcome, StopOutcome):
        return ReleaseRuntimeOutcome(
            status="stop_failed",
            confirmed=False,
            stop_outcome=StopOutcome(
                stopped=False,
                path="error_kill",
                confirmed_gone=False,
                reason=DAEMON_KILL_FAILED,
                error=f"unexpected stop_runtime_daemon return: {type(stop_outcome).__name__}",
            ),
        )
    if not stop_outcome.confirmed_gone:
        return ReleaseRuntimeOutcome(
            status="stop_failed",
            confirmed=False,
            stop_outcome=stop_outcome,
        )
    if stop_outcome.path == "not_owned":
        return ReleaseRuntimeOutcome(
            status="not_owned",
            confirmed=True,
            stop_outcome=stop_outcome,
        )
    if stop_outcome.stopped:
        return ReleaseRuntimeOutcome(
            status="stopped_clean",
            confirmed=True,
            stop_outcome=stop_outcome,
        )
    return ReleaseRuntimeOutcome(
        status="stopped_forced",
        confirmed=True,
        stop_outcome=stop_outcome,
    )


_runtime_shutdown_requested = False  # desktop Quit forbids late runtime reacquisition
_runtime_shutdown_event = threading.Event()
_shutdown_waiters_lock = threading.Lock()
_shutdown_waiters: set[threading.Event] = set()
_shutdown_daemon_ceiling_provider: Callable[[], float | None] | None = None


class RuntimeShutdownInProgress(RuntimeError):
    """Raised when a caller tries to (re)acquire the shared runtime mid-shutdown."""


def is_runtime_shutdown_requested() -> bool:
    """Return whether process runtime shutdown has been latched."""
    return _runtime_shutdown_requested


def set_shutdown_daemon_ceiling(provider: Callable[[], float | None] | None) -> None:
    """Register the active shutdown budget's daemon-stop ceiling callback."""
    global _shutdown_daemon_ceiling_provider
    with _shutdown_waiters_lock:
        _shutdown_daemon_ceiling_provider = provider


def register_shutdown_waiter(event: threading.Event) -> None:
    """Register ``event`` to be set immediately when runtime shutdown is requested."""

    with _shutdown_waiters_lock:
        if _runtime_shutdown_requested:
            event.set()
            return
        _shutdown_waiters.add(event)


def unregister_shutdown_waiter(event: threading.Event) -> None:
    """Remove a previously registered shutdown waiter event."""

    with _shutdown_waiters_lock:
        _shutdown_waiters.discard(event)


def wait_runtime_shutdown(timeout: float) -> bool:
    """Wait up to ``timeout`` seconds for runtime shutdown; return True if latched."""

    if _runtime_shutdown_requested:
        return True
    if timeout <= 0:
        return False
    return _runtime_shutdown_event.wait(timeout) or _runtime_shutdown_requested


def prepare_runtime_shutdown() -> None:
    """Prevent work still unwinding during process shutdown from reacquiring ARC.

    Desktop Quit releases the shared daemon before the rest of the application
    teardown because provider and tool workers may take longer to join.  Marking
    the process first closes the race where such a worker could register this
    dying process again after its runtime client has been released.
    """

    global _runtime_shutdown_requested
    with _shutdown_waiters_lock:
        _runtime_shutdown_requested = True
        _runtime_shutdown_event.set()
        waiters = list(_shutdown_waiters)
    for waiter in waiters:
        waiter.set()


def reset_runtime_shutdown() -> None:
    """Clear the shutdown latch so a later app lifecycle can reacquire the runtime.

    The latch is process-global, not lifespan-scoped: without a reset, a second
    ``build_app``/lifespan boot inside the SAME interpreter (a desktop relaunch
    that reuses the process, or a test harness building a second app) could never
    reacquire the shared clio-core runtime again after the first Quit latched it.
    Called at lifespan boot (``desktop_lifecycle.reset_for_boot``).
    """

    global _runtime_shutdown_requested, _shutdown_daemon_ceiling_provider
    with _shutdown_waiters_lock:
        _runtime_shutdown_requested = False
        _runtime_shutdown_event.clear()
        _shutdown_daemon_ceiling_provider = None


def _parse_pidfile_record(raw: str) -> PidfileRecord:
    """Parse ``<pid> [<create_time>]`` strictly without discarding the original text."""
    parts = raw.split()
    if not parts or len(parts) > 2:
        return PidfileRecord(raw=raw, pid=None, recorded_create_time=None)
    try:
        pid = int(parts[0])
    except ValueError:
        return PidfileRecord(raw=raw, pid=None, recorded_create_time=None)
    if pid <= 0:
        return PidfileRecord(raw=raw, pid=None, recorded_create_time=None)
    recorded: float | None = None
    if len(parts) == 2:
        try:
            parsed = float(parts[1])
        except ValueError:
            return PidfileRecord(raw=raw, pid=None, recorded_create_time=None)
        if not math.isfinite(parsed):
            return PidfileRecord(raw=raw, pid=None, recorded_create_time=None)
        recorded = parsed
    return PidfileRecord(raw=raw, pid=pid, recorded_create_time=recorded)


def _read_pidfile(
    pidfile: Path,
) -> tuple[
    PidfileRecord | None, Literal["valid", "missing", "malformed", "unreadable"], str | None
]:
    """Read and classify ``pidfile`` without collapsing read/format errors into missing."""
    try:
        raw = pidfile.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "missing", None
    except OSError as exc:
        return None, "unreadable", f"{type(exc).__name__}: {exc}"
    record = _parse_pidfile_record(raw)
    if record.pid is None:
        return record, "malformed", "daemon pidfile malformed"
    return record, "valid", None


def _unlink_pidfile_if_unchanged(pidfile: Path, expected: PidfileRecord | None) -> bool:
    """Unlink ``pidfile`` iff it still holds ``expected``; never erase a replacement."""
    if expected is None:
        return False
    try:
        current_raw = pidfile.read_text(encoding="utf-8")
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.warning(
            "clio-core daemon pidfile verify-before-unlink failed (error=%s: %s); "
            "preserving pidfile",
            type(exc).__name__,
            exc,
        )
        return False
    if current_raw != expected.raw:
        logger.info(
            "clio-core daemon pidfile changed before unlink (expected_pid=%s); "
            "preserving replacement record",
            expected.pid,
        )
        return False
    try:
        pidfile.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.warning(
            "clio-core daemon pidfile unlink failed (pid=%s error=%s: %s)",
            expected.pid,
            type(exc).__name__,
            exc,
        )
        return False
    return True


def _validate_kill_outcome(
    result: object, *, fallback_pid: int | None = None
) -> PidfileKillOutcome:
    """Accept only an explicit :class:`PidfileKillOutcome`; fail closed on stubs/``None``."""
    if isinstance(result, PidfileKillOutcome):
        return result
    return PidfileKillOutcome(
        confirmed_gone=False,
        status="kill_failed",
        pid=fallback_pid,
        pidfile_preserved=True,
        error=f"unexpected kill_daemon_pidfile return: {type(result).__name__}",
    )


def kill_daemon_pidfile(*, target: PidfileRecord | None = None) -> PidfileKillOutcome:
    """Terminate the bound or PID-file daemon with PID-reuse protection and exit confirmation."""

    from clio_agent.arc import storage  # noqa: PLC0415 - avoid storage import cycle

    pidfile = storage._daemon_pidfile()
    if target is None:
        record, read_status, read_error = _read_pidfile(pidfile)
        if read_status != "valid" or record is None or record.pid is None:
            status: KillStatus = (
                "missing"
                if read_status == "missing"
                else "malformed"
                if read_status == "malformed"
                else "kill_failed"
            )
            if status == "kill_failed":
                logger.error(
                    "clio-core daemon pidfile read failed (reason=%s error=%s); "
                    "cannot confirm daemon stop",
                    DAEMON_KILL_FAILED,
                    read_error,
                )
            return PidfileKillOutcome(
                confirmed_gone=False,
                status=status,
                pidfile_preserved=read_status != "missing",
                error=read_error or f"daemon pidfile {read_status}",
            )
    else:
        record = target
        if record.pid is None:
            return PidfileKillOutcome(
                confirmed_gone=False,
                status="malformed",
                pidfile_preserved=True,
                error="bound daemon pidfile record has no valid pid",
            )

    pid = record.pid
    recorded = record.recorded_create_time
    state, probe_error = _probe_pid_identity(pid, recorded)
    if state == "gone":
        unlinked = _unlink_pidfile_if_unchanged(pidfile, record)
        return PidfileKillOutcome(
            confirmed_gone=True,
            status="already_exited",
            pid=pid,
            recorded_create_time=recorded,
            pidfile_preserved=not unlinked,
        )
    if state == "ambiguous":
        logger.error(
            "clio-core daemon pidfile kill failed (reason=%s pid=%d error=%s); "
            "cannot verify process identity and the daemon may still be running",
            DAEMON_KILL_FAILED,
            pid,
            probe_error,
        )
        return PidfileKillOutcome(
            confirmed_gone=False,
            status="kill_failed",
            pid=pid,
            recorded_create_time=recorded,
            pidfile_preserved=True,
            error=probe_error,
        )

    kill_status: KillStatus = "killed"
    try:
        proc = psutil.Process(pid)
        if recorded is not None:
            current_ctime = float(proc.create_time())
            if abs(current_ctime - recorded) >= 1.0:
                logger.info(
                    "clio-core daemon pid=%d was reused before pidfile kill "
                    "(recorded=%s current=%s); skipping kill",
                    pid,
                    recorded,
                    current_ctime,
                )
                unlinked = _unlink_pidfile_if_unchanged(pidfile, record)
                return PidfileKillOutcome(
                    confirmed_gone=True,
                    status="already_exited",
                    pid=pid,
                    recorded_create_time=recorded,
                    pidfile_preserved=not unlinked,
                )
        # POSIX: a suspended (SIGSTOP) daemon only acts on the SIGTERM once continued;
        # left stopped it would cost the whole grace below before the SIGKILL. (Windows
        # terminates a suspended process outright.)
        suspended = os.name != "nt" and proc.status() == psutil.STATUS_STOPPED
        proc.terminate()
        if suspended:
            proc.resume()
        try:
            proc.wait(timeout=_TERMINATE_WAIT_S)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=_POST_KILL_WAIT_S)
    except psutil.NoSuchProcess:
        kill_status = "already_exited"
        logger.info("clio-core daemon pid=%d already exited before the pidfile kill", pid)
    except (psutil.Error, OSError) as exc:
        # Inaccessible (AccessDenied) or a kill that did not exit-confirm in time: the
        # daemon may still be running. Loud and typed; the pidfile is kept so the next
        # stop can find it.
        logger.error(
            "clio-core daemon pidfile kill failed (reason=%s pid=%d error=%s: %s); the "
            "daemon may still be running",
            DAEMON_KILL_FAILED,
            pid,
            type(exc).__name__,
            exc,
        )
        return PidfileKillOutcome(
            confirmed_gone=False,
            status="kill_failed",
            pid=pid,
            recorded_create_time=recorded,
            pidfile_preserved=True,
            error=f"{type(exc).__name__}: {exc}",
        )
    unlinked = _unlink_pidfile_if_unchanged(pidfile, record)
    return PidfileKillOutcome(
        confirmed_gone=True,
        status=kill_status,
        pid=pid,
        recorded_create_time=recorded,
        pidfile_preserved=not unlinked,
    )


#: Typed reasons for the two failed-startup cleanups (#1401, no silent fallback).
FAILED_SPAWN_KILLED = "clio_core_failed_spawn_killed"
FAILED_ATTACH_RELEASED = "clio_core_failed_attach_released"


@contextlib.contextmanager
def kill_spawned_daemon_on_failure() -> Iterator[None]:
    """Kill the daemon this process just spawned if it never became usable (#1401).

    Wraps spawn-and-wait under the host-global spawn lock. A daemon that fails to
    bind its port serves no client, and the port-based clean stop cannot see it (its
    port is already free), so a failed start used to leave a live ``clio_run`` with
    its pidfile later unlinked. This kills it by its pidfile (PID-reuse guarded)
    and drops this process's registration so it holds no last-one-out vote.
    """
    try:
        yield
    except DaemonStillStarting:
        from clio_agent.arc import storage  # noqa: PLC0415 - avoid storage import cycle

        # Still progressing at the ceiling: never killed. Its pidfile stays, so the next
        # attach adopts it once it binds; this process gives up only its own vote.
        logger.warning(
            "clio-core daemon still starting at the ceiling; left running for the next "
            "attach (reason=%s)",
            DaemonStillStarting.degradation_reason,
        )
        storage._deregister_client()
        raise
    except BaseException:
        from clio_agent.arc import storage  # noqa: PLC0415 - avoid storage import cycle

        logger.warning(
            "clio-core daemon start failed; killing the spawned daemon (reason=%s)",
            FAILED_SPAWN_KILLED,
        )
        storage._deregister_client()
        with contextlib.suppress(OSError, ValueError, IndexError):
            expect_daemon_exit(int(storage._daemon_pidfile().read_text("utf-8").split()[0]))
        kill_daemon_pidfile()
        raise


def release_failed_attach(
    config_path: str, log_level: str, *, ceiling_s: float | None = None
) -> None:
    """Give up a failed attach's vote; stop the daemon iff no live client remains (#1401).

    Runs when the native attach, the CTE init, or the post-attach probe fails after
    the daemon is up. Deregistering alone left a daemon this process may have just
    spawned running with no client at all; this applies the same last-one-out rule
    as a graceful release, under the same host-global lock.
    """
    from clio_agent.arc import storage  # noqa: PLC0415 - avoid import cycle

    with storage._runtime_spawn_lock():
        storage._deregister_client()
        if storage._live_client_pids() or home_runtime.attach_only():
            return
        logger.warning(
            "clio-core attach failed with no other live client; stopping the daemon (reason=%s)",
            FAILED_ATTACH_RELEASED,
        )
        effective_ceiling = ceiling_s
        if effective_ceiling is None and _shutdown_daemon_ceiling_provider is not None:
            effective_ceiling = _shutdown_daemon_ceiling_provider()
        if effective_ceiling is None:
            storage._stop_runtime_daemon(config_path, log_level)
        else:
            storage._stop_runtime_daemon(config_path, log_level, ceiling_s=effective_ceiling)


def cleanup_runtime_after_client_crash(
    config_path: str = "",
    log_level: str = "error",
    *,
    wait_timeout_seconds: float = 0.0,
) -> bool:
    """Prune crashed clients and stop clio-core only when none remain live."""

    from clio_agent.arc import storage  # noqa: PLC0415 - avoid storage import cycle

    deadline = time.monotonic() + max(wait_timeout_seconds, 0.0)
    while True:
        with storage._runtime_spawn_lock():
            if not storage._live_client_pids():
                outcome = storage._stop_runtime_daemon(
                    config_path or os.environ.get("CLIO_SERVER_CONF", ""), log_level
                )
                return isinstance(outcome, StopOutcome) and outcome.confirmed_gone
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(0.1, max(deadline - time.monotonic(), 0.0)))


def stop_runtime_daemon(
    config_path: str, log_level: str, *, ceiling_s: float | None = None
) -> StopOutcome:
    """Stop the shared daemon cleanly (``clio_run stop``), with a kill fallback.

    ``ceiling_s`` bounds the wait for the clean stop whatever the daemon's CPU does
    (default ``arc.liveness.max_wait_s``): a wedged daemon spins, which reads as work.

    Mirrors the spawn path: the launcher name (``.exe`` on Windows) comes from
    ``_runtime_launcher_path`` and the shared-library env var (``PATH`` /
    ``DYLD_LIBRARY_PATH`` / ``LD_LIBRARY_PATH``) from ``_dynamic_library_env_var``,
    so the clean stop works on every platform the spawn does (issue #765).

    Only a daemon this state directory started is stopped (:mod:`runtime_ownership`):
    ``clio_run stop`` reaches whatever daemon serves the port, so it is skipped when no
    daemon of ours runs (``not_owned``) or another user's or home's daemon holds the
    port (``foreign_listener_kill``: our own pidfile daemon alone is killed).
    """
    from clio_agent.arc import storage  # noqa: PLC0415 - import cycle

    pidfile = storage._daemon_pidfile()
    runtime_port = _resolve_runtime_port(config_path)
    initial_record, initial_status, initial_error = _read_pidfile(pidfile)
    initial_probe: Literal["alive", "gone", "ambiguous"] | None = None
    initial_probe_error: str | None = None
    if initial_status == "valid" and initial_record is not None and initial_record.pid is not None:
        initial_probe, initial_probe_error = _probe_pid_identity(
            initial_record.pid, initial_record.recorded_create_time
        )

    guard = runtime_ownership.stop_guard(runtime_port)
    if guard == "not_owned":
        logger.warning(
            "clio-core daemon stop skipped (reason=%s guard=%s): "
            "no daemon this home started is running",
            runtime_ownership.DAEMON_NOT_OWNED,
            guard,
        )
        if initial_status == "missing":
            return StopOutcome(stopped=False, path="not_owned", confirmed_gone=True)
        if initial_status == "valid" and initial_record is not None and initial_probe == "gone":
            _unlink_pidfile_if_unchanged(pidfile, initial_record)
            return StopOutcome(stopped=False, path="not_owned", confirmed_gone=True)
        detail = (
            initial_probe_error
            or initial_error
            or (
                "pidfile daemon still alive under not_owned guard"
                if initial_probe == "alive"
                else f"daemon pidfile {initial_status}"
            )
        )
        logger.error(
            "clio-core daemon stop unconfirmed under not_owned guard (reason=%s pid=%s error=%s); "
            "pidfile preserved",
            DAEMON_KILL_FAILED,
            initial_record.pid if initial_record is not None else None,
            detail,
        )
        return StopOutcome(
            stopped=False,
            path="not_owned",
            confirmed_gone=False,
            daemon_pid=initial_record.pid if initial_record is not None else None,
            reason=DAEMON_KILL_FAILED,
            error=detail,
        )

    if (
        initial_status != "valid"
        or initial_record is None
        or initial_record.pid is None
        or initial_probe == "gone"
    ):
        fail_path: StopPath = (
            "foreign_listener_kill" if guard == "foreign_listener" else "error_kill"
        )
        detail = (
            "daemon pidfile replaced before stop ownership check"
            if initial_probe == "gone"
            else initial_error or f"daemon pidfile {initial_status} under {guard} guard"
        )
        logger.error(
            "clio-core daemon stop aborted without targeting replacement "
            "(path=%s reason=%s pid=%s error=%s); pidfile preserved",
            fail_path,
            DAEMON_KILL_FAILED,
            initial_record.pid if initial_record is not None else None,
            detail,
        )
        return StopOutcome(
            stopped=False,
            path=fail_path,
            confirmed_gone=False,
            daemon_pid=initial_record.pid if initial_record is not None else None,
            reason=DAEMON_KILL_FAILED,
            error=detail,
        )

    if guard == "foreign_listener":
        logger.warning(
            "clio-core daemon stop skipped (reason=%s guard=%s): "
            "another home's daemon holds the port; killing only this home's daemon",
            runtime_ownership.DAEMON_NOT_OWNED,
            guard,
        )
        kill_outcome = _validate_kill_outcome(
            storage._kill_daemon_pidfile(target=initial_record),
            fallback_pid=initial_record.pid,
        )
        if not kill_outcome.confirmed_gone:
            logger.error(
                "released last clio-core client -> foreign-listener pidfile kill FAILED "
                "(path=foreign_listener_kill reason=%s pid=%s error=%s); pidfile preserved "
                "and survivor may still be running",
                DAEMON_KILL_FAILED,
                kill_outcome.pid,
                kill_outcome.error,
            )
            return StopOutcome(
                stopped=False,
                path="foreign_listener_kill",
                confirmed_gone=False,
                daemon_pid=kill_outcome.pid,
                reason=DAEMON_KILL_FAILED,
                error=kill_outcome.error,
            )
        return StopOutcome(
            stopped=False,
            path="foreign_listener_kill",
            confirmed_gone=True,
            daemon_pid=kill_outcome.pid,
        )

    stopped = False
    path: StopPath = "error_kill"
    daemon_pid = initial_record.pid
    recorded_create_time = initial_record.recorded_create_time
    expect_daemon_exit(daemon_pid)
    try:
        import iowarp_core  # noqa: PLC0415

        exe = _runtime_launcher_path(iowarp_core)
        if exe is None:
            logger.warning(
                "clean clio-core daemon stop unavailable "
                "(reason=launcher_not_found bin_dir=%r); falling back to pidfile kill",
                iowarp_core.get_bin_dir(),  # type: ignore[attr-defined]
            )
            path = "launcher_missing_kill"
        else:
            env = os.environ.copy()
            lib_var = _dynamic_library_env_var()
            env[lib_var] = (
                iowarp_core.get_lib_dir() + os.pathsep + env.get(lib_var, "")  # type: ignore[attr-defined]
            )
            env.setdefault("CTP_LOG_LEVEL", log_level)
            if config_path:
                env["CLIO_SERVER_CONF"] = config_path
            pin_core_child_env(env)
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
            )
            stop_process = subprocess.Popen(  # noqa: S603 - fixed launcher path
                [exe, "stop"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            # Wait on the DAEMON, not a fixed deadline: a durable daemon flushes its data
            # while stopping, which takes as long as the disk takes. The port freeing AND
            # the daemon process exiting is a clean stop; the daemon still working (CPU or
            # I/O advancing) keeps the wait going; a whole slice with no progress -- or
            # the long ceiling -- is a stall, killed loudly (data not yet flushed may be
            # lost), never silently.
            #
            # The port alone is not proof: a daemon that stopped running (suspended, or
            # hung without accepting) leaves its listener's accept backlog to fill with
            # the probes below, after which a probe times out exactly like a freed port.
            # Taking that for a clean stop left the daemon running with its pidfile gone.
            ceiling = max_wait_s() if ceiling_s is None else ceiling_s
            no_progress_s = stop_no_progress_s()
            ack_s = stop_ack_s()
            signalled = False
            started = window = time.monotonic()
            last_work = process_work(daemon_pid) if daemon_pid is not None else None
            while True:
                alive, probe_reason = runtime_socket_status(runtime_port, probe=_runtime_alive)
                if (
                    not alive
                    and probe_reason is None
                    and not _daemon_process_alive(daemon_pid, recorded_create_time)
                ):
                    stopped = True
                    path = "term_stop" if signalled else "clean_stop"
                    break
                # The helper FAILING (non-zero exit: it could not load the config or
                # reach the daemon) means the stop request was never delivered: the
                # daemon is not stopping, so there is nothing to wait for. A helper
                # exiting 0 delivered it, and the daemon may still be flushing.
                helper_code = stop_process.poll()
                if helper_code not in (None, 0):
                    logger.warning(
                        "clio-core daemon stop request failed (reason=helper_failed "
                        "clio_run stop exited with code %d while the daemon still holds "
                        "port %d); killing it -- data not yet flushed may be lost",
                        helper_code,
                        runtime_port,
                    )
                    path = "helper_failed_kill"
                    break
                now = time.monotonic()
                # Still serving its port after the ack window: the request was lost (the
                # helper then waits on the daemon for good, and the idle daemon's CPU
                # reads as progress until the ceiling). Deliver the stop as SIGTERM.
                if (
                    not signalled
                    and daemon_pid is not None
                    and alive
                    and now - started >= ack_s
                    and _signal_graceful_stop(daemon_pid, recorded_create_time)
                ):
                    signalled = True
                    logger.warning(
                        "clio-core daemon still serving port %d %.1fs after clio_run stop "
                        "(reason=stop_undelivered); sent SIGTERM for a graceful stop",
                        runtime_port,
                        now - started,
                    )
                if now - window >= no_progress_s:
                    work = process_work(daemon_pid) if daemon_pid is not None else None
                    if work is None or last_work is None or work - last_work < 0.01:
                        logger.warning(
                            "clio-core daemon stop made no progress for %.0fs (wait=%s); "
                            "killing it -- data not yet flushed may be lost",
                            now - window,
                            "daemon_pid_unresolved" if daemon_pid is None else "no_progress",
                        )
                        path = "stall_kill"
                        break
                    last_work, window = work, now
                if now - started >= ceiling:
                    logger.warning(
                        "clio-core daemon still stopping after %.0fs (ceiling %.0fs); "
                        "killing it -- data not yet flushed may be lost",
                        now - started,
                        ceiling,
                    )
                    path = "stall_kill"
                    break
                if os.name == "nt" and helper_code is None:
                    # Windows signals the helper handle just after the daemon exits.
                    # Wake on that edge, then still verify both the process and port.
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        stop_process.wait(timeout=_RUNTIME_STOP_POLL_SECONDS)
                else:
                    time.sleep(_RUNTIME_STOP_POLL_SECONDS)
            if os.name == "nt" and stopped and stop_process.poll() is None:
                # The daemon can exit just before a poll expires. Let a healthy
                # helper finish its own teardown rather than racing it with
                # TerminateProcess, without spending a full second on a wedged one.
                with contextlib.suppress(subprocess.TimeoutExpired):
                    stop_process.wait(timeout=_WINDOWS_STOP_HELPER_EXIT_GRACE_S)
            if stop_process.poll() is None:
                logger.warning(
                    "clio-core stop helper still running; ending it (reason=helper_late)"
                )
                stop_process.terminate()
                try:
                    stop_process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    stop_process.kill()
                    stop_process.wait(timeout=1.0)
    except (subprocess.TimeoutExpired, OSError, ImportError) as exc:
        logger.warning(
            "clean clio-core daemon stop failed (reason=%s: %s); falling back to pidfile kill",
            type(exc).__name__,
            exc,
        )
        stopped = False
        path = "error_kill"
    confirmed_gone = True
    failure_reason: str | None = None
    failure_error: str | None = None
    outcome_pid: int | None = daemon_pid
    if stopped:
        _unlink_pidfile_if_unchanged(pidfile, initial_record)
    else:
        kill_outcome = _validate_kill_outcome(
            storage._kill_daemon_pidfile(target=initial_record),
            fallback_pid=daemon_pid,
        )
        confirmed_gone = kill_outcome.confirmed_gone
        if kill_outcome.pid is not None:
            outcome_pid = kill_outcome.pid
        if not confirmed_gone:
            failure_reason = DAEMON_KILL_FAILED
            failure_error = kill_outcome.error
        elif not kill_outcome.pidfile_preserved:
            alive, probe_reason = runtime_socket_status(runtime_port, probe=_runtime_alive)
            if (alive or probe_reason is not None) and (
                runtime_ownership.listener_belongs_to(daemon_pid, runtime_port) is not False
            ):
                confirmed_gone = False
                failure_reason = DAEMON_KILL_FAILED
                failure_error = (
                    probe_reason
                    or f"runtime port {runtime_port} still listening after pidfile kill"
                )
    outcome = StopOutcome(
        stopped=stopped,
        path=path,
        confirmed_gone=confirmed_gone,
        daemon_pid=outcome_pid,
        reason=failure_reason,
        error=failure_error,
    )
    if outcome.stopped:
        logger.info(
            "released last clio-core client -> stopped shared runtime daemon (path=%s)",
            outcome.path,
        )
    elif outcome.confirmed_gone:
        logger.warning(
            "released last clio-core client -> shared runtime daemon required a hard kill "
            "(path=%s pid=%s)",
            outcome.path,
            outcome.daemon_pid,
        )
    else:
        logger.error(
            "released last clio-core client -> shared runtime daemon kill FAILED "
            "(path=%s reason=%s pid=%s error=%s); pidfile preserved and survivor may still "
            "be running",
            outcome.path,
            outcome.reason,
            outcome.daemon_pid,
            outcome.error,
        )
    return outcome
