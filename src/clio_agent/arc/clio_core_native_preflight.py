"""Keep the native clio-core client from exiting the CLIO server process.

The clio-core native client ends the whole process on some failures instead of
returning an error: its fatal log level calls ``exit(1)`` (``HLOG(kFatal, ...)`` in
``clio_ctp/util/logging.h``). Two of those are reachable from ``clio_init(kClient)``
before the client ever talks to the daemon, and both were reproduced against
iowarp-core 2.2.1:

- **An embedded runtime.** ``CLIO_WITH_RUNTIME=1`` in the environment makes the client
  start its OWN runtime (``ClioInitImpl``). With the machine's daemon already on the
  port (a host daemon owned by another process), the in-process runtime's port check
  fails and logs ``FATAL ... kill -9 <PID>``: exit(1), 0.6 s after the attach began.
  CLIO always attaches as a pure client to the one shared daemon, so this module
  removes the variable before the attach and records that it did.
- **A config the native parser rejects.** ``clio_init`` loads ``$CLIO_SERVER_CONF``
  with yaml-cpp; a parse error is ``HLOG(kFatal, e.what())``: exit(1). The config the
  client attaches with can be the running daemon's own (first config wins), which CLIO
  checks for existence but does not parse the way the native loader does.

:func:`preflight_native_client` runs the native client's startup in a short-lived
child process first, with ``CLIO_WAIT_SERVER=0`` so the child stops right before it
would contact the daemon (it never registers with it). If the child dies, the server
does not attach: it degrades ARC loudly with ``clio_core_native_client_exit`` and the
child's output, instead of exiting.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from clio_agent.arc.clio_core_config import pin_core_child_env
from clio_agent.arc.clio_core_memfd import ensure_core_memfd_dir

logger = logging.getLogger(__name__)

#: Environment variables that make the native client start an in-process runtime.
EMBEDDED_RUNTIME_ENV = ("CLIO_WITH_RUNTIME",)
#: Typed reason recorded when such a variable is removed before the attach.
CLIO_CORE_EMBEDDED_RUNTIME_ENV_REMOVED = "clio_core_embedded_runtime_env_removed"

_DONE_MARKER = "CLIO_NATIVE_PREFLIGHT_RETURNED"
_removed_lock = threading.Lock()
_removed: dict[str, str] = {}
_OUTPUT_TAIL_CHARS = 2000

#: Suffixes of a native extension module (the code that can call ``exit``).
_NATIVE_SUFFIXES = (".pyd", ".so", ".dylib")

# The child: initialise Winsock before the binding loads (#914), then run the native
# client's startup with no wait for the daemon. Reaching the marker means clio_init
# returned (False is expected: it was told not to wait) instead of exiting. The module
# is the one the attach itself calls, imported by name (``{{module}}``).
_CHILD_SOURCE = f"""
import importlib, socket
socket.socket().close()
import iowarp_core  # noqa: F401 - library preload; must precede the extension
cte = importlib.import_module({{module!r}})
init = getattr(cte, "clio_init", None) or cte.chimaera_init
mode = (getattr(cte, "RuntimeMode", None) or cte.ChimaeraMode).kClient
init(mode, False)
print("{_DONE_MARKER}", flush=True)
import os
os._exit(0)
"""


@dataclass(frozen=True)
class NativePreflightResult:
    """What the preflight child did.

    Attributes:
        returned: ``clio_init`` returned in the child (it did not end the process).
        exit_code: The child's exit code (``None`` when it stopped progressing).
        output: The tail of the child's combined stdout and stderr.
    """

    returned: bool
    exit_code: int | None
    output: str
    skipped_reason: str = ""


Runner = Callable[[list[str], Mapping[str, str], float], tuple[int | None, str]]


#: Typed reason recorded when a stalled preflight child cannot be terminated.
CLIO_CORE_NATIVE_PREFLIGHT_KILL_FAILED = "clio_core_native_preflight_kill_failed"
#: Typed reason recorded when an exited preflight child leaves its output pipe open.
CLIO_CORE_NATIVE_PREFLIGHT_OUTPUT_DRAIN_TIMEOUT = "clio_core_native_preflight_output_drain_timeout"
#: Brief grace for an already-started preflight child once runtime shutdown latches.
_SHUTDOWN_DRAIN_GRACE_S = 0.25
#: Upper bound on waiting for a killed preflight child to exit and be reaped.
_POST_KILL_REAP_TIMEOUT_S = 2.0
#: Upper bound on waiting for the stdout reader thread after the child process has exited.
_PIPE_JOIN_TIMEOUT_S = 0.25


class PreflightTerminationError(RuntimeError):
    """A stalled native-preflight child could not be terminated during cleanup."""

    degradation_reason = CLIO_CORE_NATIVE_PREFLIGHT_KILL_FAILED


_draining_lock = threading.Lock()
_draining_preflights: set[threading.Event] = set()
_draining_errors: list[BaseException] = []


def _join_reaped_child(
    proc: subprocess.Popen[str],
    waiter: threading.Thread,
    reader: threading.Thread,
) -> None:
    """Join helper threads for an already-exited preflight child without hanging on open pipes."""

    waiter.join(timeout=_POST_KILL_REAP_TIMEOUT_S)
    reader.join(timeout=_PIPE_JOIN_TIMEOUT_S)
    if reader.is_alive():
        logger.warning(
            "clio-core native preflight child pid=%d exited but output pipe remained open "
            "after %.2fs (reason=%s); skipping pipe close while reader is active",
            proc.pid,
            _PIPE_JOIN_TIMEOUT_S,
            CLIO_CORE_NATIVE_PREFLIGHT_OUTPUT_DRAIN_TIMEOUT,
        )
        return
    if proc.stdout is not None:
        with contextlib.suppress(OSError):
            proc.stdout.close()


def _terminate_unfinished_child(
    proc: subprocess.Popen[str],
    waiter: threading.Thread,
    reader: threading.Thread,
    *,
    waited_s: float,
    reason: str,
) -> None:
    """Terminate and reap an unfinished preflight child, surfacing real kill failures."""

    if proc.poll() is not None:
        _join_reaped_child(proc, waiter, reader)
        return
    if reason == "shutdown_drain_timeout":
        logger.warning(
            "clio-core native preflight child pid=%d still running %.2fs after shutdown "
            "(wait=%s); killing it",
            proc.pid,
            waited_s,
            reason,
        )
    else:
        logger.error(
            "clio-core native preflight child pid=%d unfinished after %.0fs (wait=%s); killing it",
            proc.pid,
            waited_s,
            reason,
        )
    try:
        proc.kill()
    except OSError as exc:
        if proc.poll() is not None:
            _join_reaped_child(proc, waiter, reader)
            return
        logger.error(
            "clio-core native preflight child pid=%d termination failed (reason=%s, wait=%s): %s",
            proc.pid,
            CLIO_CORE_NATIVE_PREFLIGHT_KILL_FAILED,
            reason,
            exc,
        )
        raise PreflightTerminationError(
            f"failed to terminate stalled clio-core native preflight child pid={proc.pid}: {exc}"
        ) from exc
    try:
        proc.wait(timeout=_POST_KILL_REAP_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        if proc.poll() is None:
            logger.error(
                "clio-core native preflight child pid=%d did not exit within %.1fs after kill "
                "(reason=%s, wait=%s)",
                proc.pid,
                _POST_KILL_REAP_TIMEOUT_S,
                CLIO_CORE_NATIVE_PREFLIGHT_KILL_FAILED,
                reason,
            )
            raise PreflightTerminationError(
                f"clio-core native preflight child pid={proc.pid} did not exit within "
                f"{_POST_KILL_REAP_TIMEOUT_S:.1f}s after kill"
            ) from exc
    _join_reaped_child(proc, waiter, reader)


def _detach_draining_child(
    proc: subprocess.Popen[str],
    waiter: threading.Thread,
    reader: threading.Thread,
    finished: threading.Event,
    *,
    shutdown_grace_s: float = _SHUTDOWN_DRAIN_GRACE_S,
) -> None:
    """Drain an already-started preflight child within a bounded shutdown grace.

    The preflight child is a read-only ``CLIO_WAIT_SERVER=0`` probe whose result has
    already been discarded by :exc:`RuntimeShutdownInProgress`. Once shutdown latches,
    give it a brief clean-exit grace rather than the normal startup progress budget,
    then terminate and reap it so shutdown cannot stall on a slow probe.
    """

    done = threading.Event()

    def _drain() -> None:
        try:
            grace_s = max(0.0, shutdown_grace_s)
            started = time.monotonic()
            exited = finished.wait(timeout=grace_s)
            if not exited and proc.poll() is None:
                _terminate_unfinished_child(
                    proc,
                    waiter,
                    reader,
                    waited_s=time.monotonic() - started,
                    reason="shutdown_drain_timeout",
                )
            else:
                _join_reaped_child(proc, waiter, reader)
        except BaseException as exc:
            with _draining_lock:
                _draining_errors.append(exc)
        finally:
            with _draining_lock:
                _draining_preflights.discard(done)
            done.set()

    drainer = threading.Thread(
        target=_drain,
        name=f"clio-native-preflight-drain-{proc.pid}",
        daemon=True,
    )
    with _draining_lock:
        _draining_preflights.add(done)
    try:
        drainer.start()
    except BaseException as exc:
        logger.warning(
            "clio-core native preflight drain thread start failed for pid=%d; draining inline: %r",
            proc.pid,
            exc,
        )
        _drain()
        if not isinstance(exc, Exception):
            raise


def join_draining_preflights() -> None:
    """Wait cleanly for any detached native-preflight children before process exit.

    Raises:
        PreflightTerminationError: If a stalled preflight child could not be terminated.
        BaseExceptionGroup: If multiple detached preflight children failed cleanup.
    """

    while True:
        with _draining_lock:
            pending = list(_draining_preflights)
        if not pending:
            break
        for done in pending:
            done.wait()
    with _draining_lock:
        errors = list(_draining_errors)
        _draining_errors.clear()
    if len(errors) == 1:
        raise errors[0]
    if errors:
        if all(isinstance(err, Exception) for err in errors):
            raise ExceptionGroup(
                "clio-core native preflight shutdown cleanup failed",
                [err for err in errors if isinstance(err, Exception)],
            )
        raise BaseExceptionGroup("clio-core native preflight shutdown cleanup failed", errors)


def _run_child(
    argv: list[str], env: Mapping[str, str], no_progress_s: float
) -> tuple[int | None, str]:
    """Run the child while its process tree keeps working; ``(None, output)`` if it did not.

    No fixed deadline: a slow interpreter start or library load on a slow machine is
    waited for while the child's own CPU/I/O advances; a whole ``no_progress_s`` window
    without progress, or the ``arc.liveness.max_wait_s`` ceiling, ends it (killed, and
    reported by the caller as a typed attach failure -- never silently). If runtime
    shutdown latches while the child is already running, detach it for bounded
    shutdown drain (joined before process exit) and raise ``RuntimeShutdownInProgress``
    instead of serializing daemon stop or keeping the full startup progress budget.
    """
    from clio_agent.arc import runtime_stop  # noqa: PLC0415 - cycle
    from clio_agent.arc.daemon_progress import wait_while_progressing  # noqa: PLC0415 - cycle
    from clio_agent.runtime.progress import ProcessTreeWork  # noqa: PLC0415

    if runtime_stop._runtime_shutdown_requested:
        raise runtime_stop.RuntimeShutdownInProgress("clio-core runtime is shutting down")
    proc = subprocess.Popen(  # noqa: S603 - fixed interpreter + in-module source
        argv,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    chunks: list[str] = []
    reader = threading.Thread(
        target=lambda: chunks.append(proc.stdout.read() if proc.stdout else ""),
        name="clio-native-preflight-output",
        daemon=True,
    )
    reader.start()

    finished = threading.Event()
    wake = threading.Event()

    def _await_proc() -> None:
        try:
            proc.wait()
        finally:
            finished.set()
            wake.set()

    waiter = threading.Thread(
        target=_await_proc,
        name="clio-native-preflight-wait",
        daemon=True,
    )
    runtime_stop.register_shutdown_waiter(wake)
    waiter.start()
    work_sampler = ProcessTreeWork(proc.pid).sample

    def done_within(timeout: float) -> bool:
        if finished.is_set() or runtime_stop._runtime_shutdown_requested:
            return True
        wake.wait(timeout)
        return finished.is_set() or runtime_stop._runtime_shutdown_requested

    try:
        outcome = wait_while_progressing(
            done_within,
            slice_s=no_progress_s,
            op_name="native_preflight",
            work=work_sampler,
        )
    finally:
        runtime_stop.unregister_shutdown_waiter(wake)

    if runtime_stop._runtime_shutdown_requested and not finished.is_set():
        _detach_draining_child(
            proc,
            waiter,
            reader,
            finished,
            shutdown_grace_s=_SHUTDOWN_DRAIN_GRACE_S,
        )
        raise runtime_stop.RuntimeShutdownInProgress("clio-core runtime is shutting down")
    if not outcome.done:
        _terminate_unfinished_child(
            proc,
            waiter,
            reader,
            waited_s=outcome.waited_s,
            reason=outcome.reason,
        )
    else:
        _join_reaped_child(proc, waiter, reader)
    return (proc.returncode if outcome.done else None), "".join(chunks)


def remove_embedded_runtime_env(environ: "os._Environ[str] | dict[str, str]") -> dict[str, str]:
    """Remove the variables that would make the native client embed a runtime.

    Returns what was removed (name -> value), logged with the typed reason
    ``clio_core_embedded_runtime_env_removed``: never a silent change.
    """
    removed = {name: environ.pop(name) for name in EMBEDDED_RUNTIME_ENV if name in environ}
    if removed:
        with _removed_lock:
            _removed.update(removed)
        logger.warning(
            "clio-core: removed %s before the native attach (reason=%s): CLIO attaches as "
            "a pure client to the machine's shared daemon; an embedded runtime would "
            "collide with it on the port and the native client would exit the process",
            ", ".join(f"{name}={value!r}" for name, value in removed.items()),
            CLIO_CORE_EMBEDDED_RUNTIME_ENV_REMOVED,
        )
    return removed


def removed_embedded_runtime_env() -> dict[str, str]:
    """What :func:`remove_embedded_runtime_env` removed in this process (for the doctor)."""
    with _removed_lock:
        return dict(_removed)


def reset_removed_embedded_runtime_env() -> None:
    """Forget the removal record (test seam; production never resets)."""
    with _removed_lock:
        _removed.clear()


def preflight_window_s(attach_window_s: float) -> float:
    """The preflight child's no-progress window: the attach window, never below the default.

    The child never waits on the daemon (``CLIO_WAIT_SERVER=0``), so the window only
    guards against a wedged interpreter or library load; a short attach window (a test,
    a tuned deployment) must not turn a slow interpreter start into a failed attach.
    """
    from clio_agent.arc.rpc_liveness import _DEFAULT_STALL_AFTER_S  # noqa: PLC0415

    return max(attach_window_s, _DEFAULT_STALL_AFTER_S)


def native_origin(cte: object) -> str:
    """The file of the native extension ``cte`` is, or ``""`` when it has no native code."""
    spec = getattr(cte, "__spec__", None)
    origin = str(getattr(spec, "origin", "") or getattr(cte, "__file__", "") or "")
    return origin if origin.lower().endswith(_NATIVE_SUFFIXES) else ""


def preflight_native_client(
    cte: object,
    *,
    config_path: str,
    no_progress_s: float,
    runner: Runner | None = None,
) -> NativePreflightResult:
    """Run ``cte``'s native client startup in a child process; report whether it returned.

    ``cte`` is the module the attach will call -- the same object, so the preflight
    checks exactly what the attach runs. A module with no native extension behind it
    has no code that can exit the process, so there is nothing to run in a child: the
    result says ``returned`` with ``skipped_reason="no_native_library"``.

    Args:
        cte: The native client module the attach is about to call.
        config_path: The config the real attach will use (``$CLIO_SERVER_CONF``).
        no_progress_s: The child's no-progress window (it does not wait for the daemon,
            so this covers interpreter start, the library load and the config parse);
            a child still working is waited for up to ``arc.liveness.max_wait_s``.
        runner: Test seam for the child process.

    Returns:
        The child's outcome; ``returned`` is ``False`` when the native client ended it.
    """
    if not native_origin(cte):
        return NativePreflightResult(
            returned=True, exit_code=None, output="", skipped_reason="no_native_library"
        )
    module = str(getattr(cte, "__name__", "") or "clio_cte_core_ext")
    env = dict(os.environ)
    env["CLIO_SERVER_CONF"] = config_path
    env["CLIO_WAIT_SERVER"] = "0"  # stop before contacting the daemon
    pin_core_child_env(env)
    ensure_core_memfd_dir(env)
    env.setdefault("CTP_LOG_LEVEL", "error")
    source = _CHILD_SOURCE.format(module=module)
    code, output = (runner or _run_child)([sys.executable, "-c", source], env, no_progress_s)
    returned = code == 0 and _DONE_MARKER in output
    tail = output.replace(_DONE_MARKER, "").strip()[-_OUTPUT_TAIL_CHARS:]
    return NativePreflightResult(returned=returned, exit_code=code, output=tail)
