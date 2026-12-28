"""clio-core client attach: one config for daemon + client, and a typed attach state.

Owner module for the part of the connect-or-spawn lifecycle that runs *after* a
daemon is known to be listening: pointing this process's native client at the
right runtime, checking that the attach actually succeeded, and publishing the
attach progress so ``/v1/health`` can report it while it is still in flight.

SINGLE-SOURCE CONFIG. The native client (``clio_init(kClient, False)``) takes no
config-path argument: it learns the runtime's ports ONLY from ``$CLIO_SERVER_CONF``
(else ``~/.clio/clio.yaml``). The spawned daemon was always handed
``CLIO_SERVER_CONF=<config_path>``, but the attaching process never was, so a
daemon composed from a config whose ``networking.port`` differs from
``~/.clio/clio.yaml`` served one port while the client waited on another. That is
the Linux remote-deploy failure (live on ``ares``, 2026-09-25): the launcher's
per-install port (21045) went into the daemon's config; the client waited 30 s on
9413 (``WaitForLocalServer ... Cannot connect to local server``), twice.
:func:`export_client_config` closes that gap: the daemon, the native client, and
the Python liveness probe all read the same file.

TYPED ATTACH STATE. The attach runs off the server's event loop and can take a
while (a fresh daemon spawn, a native handshake). :class:`ClioCoreAttachState` is
a process-local record of where it is -- ``starting`` / ``attached`` /
``unavailable(reason)`` -- that the doctor turns into the
``clio_core_attach`` row (:func:`clio_agent.runtime.clio_core_health.probe_clio_core_attach`).
It only reports what already happened; it never times anything out.

POST-ATTACH PROBE. A clean ``clio_init`` + ``initialize_cte`` does not prove the
binding works; :func:`verify_post_attach` runs one real RPC, bounded through the
async ``Future`` API (the blocking binding calls hold the GIL), before the store is
handed out, so a half-attached client degrades typed at init instead of hanging.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING

from clio_agent.arc.clio_core_config import CORE_BIND_ADDR_ENV
from clio_agent.arc.init_degradation import (
    CLIO_CORE_CLIENT_ATTACH_FAILED,
    CLIO_CORE_CLIENT_ATTACH_TIMEOUT,
    CLIO_CORE_NATIVE_CLIENT_EXIT,
    CLIO_CORE_POST_ATTACH_PROBE_TIMEOUT,
)

if TYPE_CHECKING:
    from clio_agent.arc.storage import ARCStore, ClioCoreStore

logger = logging.getLogger(__name__)

# How often the post-attach probe checks its Future. ``Future.done()`` returns at once
# whatever the daemon's state, and the sleep between checks releases the GIL.
# ``Future.wait(max_sec)`` is NOT a bound: against a daemon that is gone it blocks
# indefinitely (holding the GIL), which is how a daemon that died at startup hung CI.
_PROBE_POLL_S = 0.02

# The native client's wait for the runtime's handshake answer (seconds; clio-core reads it
# at ``clio_init`` time). Unset, the native default is 30 s whatever CLIO is configured with.
_NATIVE_WAIT_ENV = "CLIO_WAIT_SERVER"

# The address the native client library binds its own listener to (read from the
# environment at ``clio_init``; the library defaults it to 0.0.0.0). CLIO's client
# talks only to the daemon on this host, so it binds loopback unless the person set
# the variable themselves (F001: an ephemeral 0.0.0.0 listener in the server process).
# clio-core reads only the ``CLIO_``-prefixed name; a bare ``BIND_ADDR`` is ignored.
_NATIVE_BIND_ENV = CORE_BIND_ADDR_ENV
_LOOPBACK_BIND = "127.0.0.1"


class ClioCoreAttachPhase(str, Enum):
    """Where this process's clio-core attach is."""

    IDLE = "idle"  # no ARC store has been built in this process yet
    STARTING = "starting"  # connect-or-spawn + native attach in flight
    ATTACHED = "attached"  # the clio-core store is live
    UNAVAILABLE = "unavailable"  # attach failed: a typed ArcStoreUnavailableError (reason)


@dataclass(frozen=True)
class ClioCoreAttachState:
    """A snapshot of this process's clio-core attach progress.

    Attributes:
        phase: The current :class:`ClioCoreAttachPhase`.
        reason: Typed reason code for the phase (e.g. ``clio_core_starting``, or the
            init-degrade reason when ``unavailable``).
        config_path: The clio-core config the daemon and the client both use.
        port: The RPC port that config declares (``None`` before resolution).
        error: The failure message when ``unavailable``, else empty.
        since: ``time.time()`` when the phase was entered.
    """

    phase: ClioCoreAttachPhase
    reason: str
    config_path: str = ""
    port: int | None = None
    error: str = ""
    since: float = 0.0

    def to_details(self) -> dict[str, object]:
        """JSON-safe detail payload for the doctor row."""
        return {
            "phase": self.phase.value,
            "reason": self.reason,
            "config_path": self.config_path,
            "port": self.port,
            "error": self.error,
            "since": self.since,
        }


_IDLE = ClioCoreAttachState(phase=ClioCoreAttachPhase.IDLE, reason="clio_core_not_started")
_lock = threading.Lock()
_state: ClioCoreAttachState = _IDLE


def _set(state: ClioCoreAttachState) -> None:
    global _state
    with _lock:
        _state = replace(state, since=time.time())


def mark_starting(config_path: str, port: int | None) -> None:
    """Record that connect-or-spawn + attach against ``config_path`` has begun."""
    _set(ClioCoreAttachState(ClioCoreAttachPhase.STARTING, "clio_core_starting", config_path, port))


def mark_attached(config_path: str, port: int | None) -> None:
    """Record a live clio-core store."""
    _set(ClioCoreAttachState(ClioCoreAttachPhase.ATTACHED, "clio_core_attached", config_path, port))


def mark_unavailable(reason: str, error: str, config_path: str, port: int | None) -> None:
    """Record a failed attach (ARC degraded to LocalFS) with its typed ``reason``."""
    _set(ClioCoreAttachState(ClioCoreAttachPhase.UNAVAILABLE, reason, config_path, port, error))


def attach_state_snapshot() -> ClioCoreAttachState:
    """Return this process's current attach state."""
    with _lock:
        return _state


def reset_attach_state() -> None:
    """Return to ``idle`` (test seam; production never resets)."""
    global _state
    with _lock:
        _state = _IDLE


class ClioCoreAttachError(RuntimeError):
    """The native clio-core client could not attach to a daemon that IS listening.

    Carries ``degradation_reason`` so the init-degrade classifier records
    ``clio_core_client_attach_failed`` rather than a generic init error, and names
    the port and config the attach used so the operator can see a mismatch at once.
    """

    degradation_reason = CLIO_CORE_CLIENT_ATTACH_FAILED

    def __init__(
        self,
        *,
        port: int,
        config_path: str,
        stage: str = "client_init",
        detail: str = "",
        reason: str = CLIO_CORE_CLIENT_ATTACH_FAILED,
    ) -> None:
        self.degradation_reason = reason
        self.port = port
        self.config_path = config_path
        self.stage = stage
        what = detail or (
            "the native client handshake did not complete"
            if stage == "client_init"
            else "the first RPC after the attach did not answer"
        )
        super().__init__(
            f"clio-core client attach failed at stage={stage}: a daemon is listening on port "
            f"{port}, but {what} (config: {config_path or '<none>'}, "
            f"CLIO_SERVER_CONF={os.environ.get('CLIO_SERVER_CONF', '') or '<unset>'})."
        )


def seed_default_config() -> str:
    """Seed and return the default config; a refused store location is published.

    :func:`~clio_agent.arc.clio_core_config.default_cte_config_path` relocates a moved
    data folder's store or refuses it (:mod:`clio_agent.arc.clio_core_relocate`) before
    any daemon is spawned; the refusal becomes ``unavailable`` with its typed reason
    (``cte_store_location_in_use`` / ``cte_store_location_mismatch``) on the
    ``clio_core_attach`` row and an :class:`ArcStoreUnavailableError`.
    """
    from clio_agent.arc.clio_core_config import default_cte_config_path  # noqa: PLC0415
    from clio_agent.arc.clio_core_relocate import CteStoreLocationError  # noqa: PLC0415
    from clio_agent.arc.init_degradation import ArcStoreUnavailableError  # noqa: PLC0415

    try:
        return default_cte_config_path()
    except CteStoreLocationError as refused:
        config = str(refused.config_path)
        failure = ArcStoreUnavailableError(error=refused, config_path=config)
        mark_unavailable(failure.reason, str(refused), config, None)
        raise failure from refused


def build_tracked_store(
    cfg: str,
    *,
    backend: str | None,
    data_dir: "str | Path",
    namespace: str = "",
    kinds: "Sequence[str] | None" = None,
) -> "ARCStore":
    """Build the clio-core ARC store for ``cfg``, publishing the attach state as it goes.

    ``starting`` before connect-or-spawn, ``attached`` on success, and on ANY init
    failure ``unavailable(reason)`` plus a raised :class:`ArcStoreUnavailableError`
    (clio-core or nothing). The body of ``make_arc_store``.

    Args:
        cfg: The clio-core config path (daemon and client both use it).
        backend: The explicit ``backend`` arg given to ``make_arc_store``, if any.
        data_dir: Unused; kept for the factory's signature.
        namespace: Tag namespace of the store's records.
        kinds: Record kinds the store clears and prewarms (default ``ARC_KINDS``).

    Returns:
        A live ``ClioCoreStore``.

    Raises:
        ArcStoreUnavailableError: clio-core could not be brought up.
    """
    from clio_agent.arc import clio_core_file_capacity, storage  # noqa: PLC0415 - cycle
    from clio_agent.arc.clio_core_durability import require_durable_config  # noqa: PLC0415
    from clio_agent.arc.init_degradation import ArcStoreUnavailableError  # noqa: PLC0415

    port = storage._resolve_runtime_port(cfg)
    mark_starting(cfg, port)
    try:
        require_durable_config(cfg)
    except ArcStoreUnavailableError as refused:
        mark_unavailable(refused.reason, str(refused), cfg, port)
        raise
    try:
        clio_core_file_capacity.preflight_clio_core_config(cfg, env=os.environ)
        store = storage.ClioCoreStore(
            config_path=cfg, namespace=namespace, kinds=kinds or storage.ARC_KINDS
        )
    except Exception as exc:  # noqa: BLE001 - re-raised typed: clio-core or nothing
        failure = ArcStoreUnavailableError(error=exc, config_path=cfg)
        mark_unavailable(failure.reason, str(exc), cfg, port)
        raise failure from exc
    from clio_agent.arc import home_import  # noqa: PLC0415 - cycle

    home_import.import_pending(store)  # before anything reads this home's records
    # The daemon's config, when this process adopted it (first config wins).
    effective = getattr(store, "_config_path", "") or cfg
    # Validating the requested file is insufficient when a shared daemon adopted
    # another file. Never label an existing volatile daemon as durable.
    try:
        require_durable_config(effective)
    except ArcStoreUnavailableError as refused:
        mark_unavailable(
            refused.reason, str(refused), effective, storage._resolve_runtime_port(effective)
        )
        raise
    mark_attached(effective, storage._resolve_runtime_port(effective))
    return store


def export_client_config(config_path: str) -> None:
    """Point this process's native client at ``config_path`` (the daemon's config).

    ``clio_init`` reads its ports only from ``$CLIO_SERVER_CONF``; the daemon is
    spawned with that same variable, so exporting it here makes the daemon, the
    client, and the liveness probe read ONE file. One clio-core client per process,
    so a process-wide export is exact.

    The loopback bind is NOT exported here: it is set only in the clio-core children's
    environments and, for this process's native client, only while it initializes
    (:func:`attach_native_client`), so agent tools and other children never inherit it.
    """
    if config_path:
        os.environ["CLIO_SERVER_CONF"] = config_path
    export_client_memfd_dir()


def export_client_memfd_dir() -> None:
    """Point this process's native client at the daemon's IPC folder (``CLIO_MEMFD_DIR``).

    The client follows the folder the daemon's spawner recorded
    (:func:`clio_core_memfd.pin_core_memfd_dir`), pinned with the ``USER`` the client
    initializes under, and exports it process-wide because clio-core names the folder
    again on every segment and socket it opens.
    """
    from clio_agent.arc import clio_core_memfd  # noqa: PLC0415 - cycle
    from clio_agent.arc.home_runtime import core_user  # noqa: PLC0415 - cycle

    env = dict(os.environ)
    user = core_user()
    if user is not None:
        env["USER"] = user
    clio_core_memfd.pin_core_memfd_dir(env)
    pinned = env.get(clio_core_memfd.CORE_MEMFD_DIR_ENV)
    if pinned:
        os.environ[clio_core_memfd.CORE_MEMFD_DIR_ENV] = pinned


def attach_native_client(
    cte: object,
    *,
    config_path: str,
    port: int,
    on_failure: Callable[[], None],
) -> None:
    """Attach as a pure client (``clio_init(kClient, False)``), bounded, and CHECK the result.

    BOUNDED. ``clio_init`` waits for the runtime to answer its handshake and holds the
    GIL for the whole wait, so the wait freezes the interpreter. Its length is the
    native ``CLIO_WAIT_SERVER`` (30 s when unset), which ignored CLIO's configuration: a
    daemon that died right after binding its port, or one alive but not answering, cost
    30 s every time. The attach now exports CLIO's own no-progress window
    (:func:`attach_window_s`, ``arc.liveness.stall_after_s``) as that wait, so the
    native call itself returns within it, and runs it again while the daemon keeps
    working (a slow machine, a daemon still starting), up to ``arc.liveness.max_wait_s``.

    CHECKED. The binding returns ``False`` after its wait expires; that used to be
    ignored, so the next native call (``initialize_cte``) re-ran the whole client init
    and waited a second time. Now a failed attach runs ``on_failure`` (client
    deregistration, so a process that never attached holds no vote in the shared
    daemon's last-one-out refcount) and raises :class:`ClioCoreAttachError` at once,
    typed ``clio_core_client_attach_timeout`` when a whole window ran out with the daemon
    making no progress (or at the ceiling) and ``clio_core_client_attach_failed`` when
    the native client gave up sooner.

    LOOPBACK. The native client opens a listener of its own during init, bound to
    ``$CLIO_BIND_ADDR`` (library default 0.0.0.0). Unless it is already set, it is
    127.0.0.1 for the init only and removed again afterwards, so it never stays in this
    server's environment for its children to inherit.

    NEVER EXITS THE PROCESS. The native client ends the process (``exit(1)``) on some
    startup failures instead of returning (:mod:`clio_agent.arc.clio_core_native_preflight`).
    So an inherited ``CLIO_WITH_RUNTIME`` is removed first (recorded), and the native
    startup runs once in a child process: a child the native client ended degrades
    typed ``clio_core_native_client_exit`` here instead of taking the server down.

    Raises:
        ClioCoreAttachError: If the native client init reports failure, or would exit.
    """
    from clio_agent.arc import clio_core_native_preflight as preflight  # noqa: PLC0415
    from clio_agent.arc import runtime_stop  # noqa: PLC0415

    if runtime_stop._runtime_shutdown_requested:
        on_failure()
        raise runtime_stop.RuntimeShutdownInProgress("clio-core runtime is shutting down")
    client_init = getattr(cte, "clio_init", None) or cte.chimaera_init  # type: ignore[attr-defined]
    mode = (getattr(cte, "RuntimeMode", None) or cte.ChimaeraMode).kClient  # type: ignore[attr-defined]
    window = attach_window_s()
    preflight.remove_embedded_runtime_env(os.environ)
    try:
        check = preflight.preflight_native_client(
            cte, config_path=config_path, no_progress_s=preflight.preflight_window_s(window)
        )
    except runtime_stop.RuntimeShutdownInProgress:
        on_failure()
        raise
    if runtime_stop._runtime_shutdown_requested:
        on_failure()
        raise runtime_stop.RuntimeShutdownInProgress("clio-core runtime is shutting down")
    if not check.returned:
        on_failure()
        reason = (
            CLIO_CORE_NATIVE_CLIENT_EXIT
            if check.exit_code is not None
            else (CLIO_CORE_CLIENT_ATTACH_TIMEOUT)
        )
        detail = (
            f"the native client ended its process during startup (exit code {check.exit_code})"
            if check.exit_code is not None
            else "the native client startup did not finish in its child process"
        ) + (f": {check.output}" if check.output else "")
        error = ClioCoreAttachError(
            port=port,
            config_path=config_path,
            stage="native_preflight",
            detail=detail,
            reason=reason,
        )
        logger.error("%s reason=%s", error, reason)
        raise error
    os.environ[_NATIVE_WAIT_ENV] = f"{window:g}"  # one native client per process
    pinned = not os.environ.get(_NATIVE_BIND_ENV)
    if pinned:
        os.environ[_NATIVE_BIND_ENV] = _LOOPBACK_BIND
    try:
        failure = _handshake_while_daemon_progresses(client_init, mode, window)
    except runtime_stop.RuntimeShutdownInProgress:
        on_failure()
        raise
    finally:
        if pinned:
            os.environ.pop(_NATIVE_BIND_ENV, None)
    if failure is None:
        return
    on_failure()
    reason, detail = failure
    error = ClioCoreAttachError(port=port, config_path=config_path, detail=detail, reason=reason)
    logger.error("%s reason=%s", error, reason)
    raise error


#: A native wait may return marginally before its window: within this fraction of the
#: window an unanswered handshake is a timeout (retried while the daemon works), below it
#: a failure.
_EARLY_RETURN_TOLERANCE = 0.9


def _handshake_while_daemon_progresses(
    client_init: Callable[[object, bool], bool], mode: object, window: float
) -> tuple[str, str] | None:
    """Run the native handshake in ``window`` slices while the daemon keeps working.

    ``clio_init`` holds the GIL for its whole wait, so nothing can watch it from inside
    this process; it is bounded natively by ``window`` instead, and between slices the
    daemon's own work decides: advancing -> a slow-but-working daemon, run the handshake
    again (up to ``arc.liveness.max_wait_s``); flat, gone or unlocatable -> typed failure.

    Returns:
        ``None`` once attached, else ``(reason, detail)`` of the typed failure.
    """
    from clio_agent.arc import daemon_progress, runtime_stop  # noqa: PLC0415 - cycle

    ceiling = daemon_progress.max_wait_s()
    started = time.perf_counter()

    def _work() -> float | None:
        return daemon_progress.daemon_work()

    last: float | None
    try:
        last = _work()
    except daemon_progress.DaemonPidUnresolved:
        last = None
    while True:
        if runtime_stop._runtime_shutdown_requested:
            raise runtime_stop.RuntimeShutdownInProgress("clio-core runtime is shutting down")
        # perf_counter: monotonic() ticks in ~15.6 ms steps on Windows, so a native wait
        # that ran its whole window could read as shorter -- a hard failure, not a timeout.
        slice_started = time.perf_counter()
        if client_init(mode, False):
            return None
        if runtime_stop._runtime_shutdown_requested:
            raise runtime_stop.RuntimeShutdownInProgress("clio-core runtime is shutting down")
        now = time.perf_counter()
        if now - slice_started < window * _EARLY_RETURN_TOLERANCE:
            return (
                CLIO_CORE_CLIENT_ATTACH_FAILED,
                f"the native client handshake failed after {now - slice_started:.1f}s",
            )
        try:
            work = _work()
        except daemon_progress.DaemonPidUnresolved:
            return (
                CLIO_CORE_CLIENT_ATTACH_TIMEOUT,
                f"the native client handshake got no answer within {window:g}s and the "
                f"daemon process could not be located "
                f"(wait={daemon_progress.DAEMON_PID_UNRESOLVED})",
            )
        if work is None or last is None or work - last < 0.01:
            return (
                CLIO_CORE_CLIENT_ATTACH_TIMEOUT,
                f"the native client handshake got no answer within {window:g}s and the "
                f"daemon made no progress in that time "
                f"(wait={daemon_progress.NO_PROGRESS})",
            )
        if now - started >= ceiling:
            return (
                CLIO_CORE_CLIENT_ATTACH_TIMEOUT,
                f"the native client handshake was still unanswered after {now - started:.0f}s "
                f"although the daemon is working (ceiling arc.liveness.max_wait_s={ceiling:g})",
            )
        logger.info(
            "clio-core handshake slow (%.0fs, daemon working: +%.2f); waiting again",
            now - started,
            work - last,
        )
        last = work


def attach_window_s() -> float:
    """The bound on the native attach handshake: the configured ``arc.liveness.stall_after_s``.

    The same liveness policy every other clio-core call is watched with (default 30 s,
    the native client's own default), so a deployment that tunes stall detection tunes
    the attach with it.
    """
    from clio_agent.arc.rpc_liveness import resolve_liveness_policy  # noqa: PLC0415 - cycle

    return resolve_liveness_policy().stall_after_s


def attach_and_initialize(
    cte: object,
    *,
    config_path: str,
    port: int,
    settle_s: float,
    on_failure: Callable[[], None],
) -> None:
    """Attach the native client, let the handshake settle, then initialize CTE.

    ``on_failure`` runs exactly once if either step fails, so a process that never
    finished attaching releases its registration (and, as the last live client, the
    daemon) instead of leaving it behind (#1401).
    """
    from clio_agent.arc import runtime_stop  # noqa: PLC0415

    attach_native_client(cte, config_path=config_path, port=port, on_failure=on_failure)
    if runtime_stop.wait_runtime_shutdown(settle_s):
        on_failure()
        raise runtime_stop.RuntimeShutdownInProgress("clio-core runtime is shutting down")
    try:
        _initialize_cte_while_daemon_progresses(cte, config_path=config_path, port=port)
    except BaseException:
        on_failure()
        raise


def _initialize_cte_while_daemon_progresses(cte: object, *, config_path: str, port: int) -> None:
    """``initialize_cte`` on a worker thread, waited for while the daemon keeps working.

    Bounded like every other clio-core wait: a whole :func:`attach_window_s` without an
    answer and without daemon progress (or the ``arc.liveness.max_wait_s`` ceiling) is a
    typed ``clio_core_client_attach_timeout`` at ``stage="initialize_cte"``; the worker
    is a daemon thread and is abandoned. (A binding call that holds the GIL for its
    whole wait delays the watch until it returns; the typed outcome is the same.)
    """
    from clio_agent.arc.daemon_progress import (  # noqa: PLC0415 - cycle
        future_done_within,
        wait_while_progressing,
    )
    from clio_agent.arc.rpc_liveness import _submit_stall_watch  # noqa: PLC0415 - cycle

    # The pooled daemon workers of the per-RPC stall watch: an abandoned call never
    # blocks interpreter exit, and the pool bound caps the leak.
    fut: Future = Future()
    window = attach_window_s()
    outcome = wait_while_progressing(
        future_done_within(fut),
        slice_s=window,
        op_name="initialize_cte",
        start=lambda: _submit_stall_watch(
            lambda: cte.initialize_cte(config_path, cte.PoolQuery.Dynamic()),  # type: ignore[attr-defined]
            fut,
        ),
    )
    if outcome.done:
        fut.result()  # re-raises the binding's own error
        return
    error = ClioCoreAttachError(
        port=port,
        config_path=config_path,
        stage="initialize_cte",
        detail=(
            f"initialize_cte got no answer after {outcome.waited_s:.0f}s "
            f"(wait={outcome.reason}, no-progress window {window:g}s)"
        ),
        reason=CLIO_CORE_CLIENT_ATTACH_TIMEOUT,
    )
    logger.error("%s reason=%s", error, CLIO_CORE_CLIENT_ATTACH_TIMEOUT)
    raise error


def _daemon_crash_suffix() -> str:
    """Name a daemon crash recorded since the spawn, with its log path (F019).

    A daemon that died under the attach leaves the probe unanswered; without this
    the error names only the port, hiding the crash and where its log is.
    """
    from clio_agent.arc.clio_core_config import runtime_state_dir  # noqa: PLC0415 - cycle
    from clio_agent.arc.runtime_crash import read_crash_record, summarize_crash  # noqa: PLC0415

    try:
        record = read_crash_record(runtime_state_dir())
    except OSError as exc:
        logger.warning("daemon crash record lookup failed: %r", exc)
        return ""
    return f"; {summarize_crash(record)}" if record else ""


def verify_post_attach(store: "ClioCoreStore", *, on_failure: Callable[[], None]) -> None:
    """Prove a freshly attached store answers ONE real RPC, within a bound, before handing it out.

    A clean ``clio_init`` + ``initialize_cte`` does not prove the binding works; the
    first RPC does. The probe MUST be bounded: the binding's blocking calls
    (``Tag(...)``, ``GetBlobSize``, ``GetBlob``, ...) hold the GIL for the whole RPC, so a
    daemon that never answers freezes the entire interpreter, stall watchers included.
    So the probe uses the ASYNC API -- ``AsyncTagQuery`` on the store's liveness
    sentinel (a pure RPC: no tag is created, no ``Tag`` constructor runs) -- and polls
    its ``Future.done()`` while the daemon makes progress (its CPU time advances; see
    :mod:`clio_agent.arc.daemon_progress`), sleeping (GIL released) in between.
    ``Future.wait(max_sec)`` is only called once the Future is done: against a daemon
    that is GONE it ignores ``max_sec`` and blocks for good. The bound is the configured
    health-probe window (:func:`~clio_agent.arc.rpc_liveness.health_probe_window_s`). An
    expired bound (typed ``clio_core_post_attach_probe_timeout``) or a non-zero return
    code (``clio_core_client_attach_failed``) runs ``on_failure`` (client
    deregistration) and raises typed, so ARC degrades loudly at init instead of hanging.

    Raises:
        ClioCoreAttachError: ``stage="post_attach_probe"`` when the probe fails.
    """
    from clio_agent.arc.rpc_liveness import health_probe_window_s  # noqa: PLC0415 - cycle

    window = health_probe_window_s()
    future = store._client.AsyncTagQuery(
        store._HEALTH_PROBE_NAME, 1, store._cte.PoolQuery.Dynamic()
    )
    from clio_agent.arc.daemon_progress import wait_while_progressing  # noqa: PLC0415

    def done_within(timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while not future.done():
            if time.monotonic() >= deadline:
                return False
            time.sleep(_PROBE_POLL_S)
        return True

    reason = CLIO_CORE_CLIENT_ATTACH_FAILED
    # A slow but working daemon (first run on a laptop, a busy machine) is waited for;
    # only a window with no daemon progress, or the long ceiling, is a failure.
    outcome = wait_while_progressing(done_within, slice_s=window, op_name="post_attach_probe")
    if outcome.done:
        code = future.wait(0)  # finished: returns its code at once
        if code == 0:
            return
        detail = f"the first RPC after the attach answered with return code {code}"
    else:
        what = {
            "no_progress": f"the daemon made no progress for {window:g}s",
            "ceiling": f"the daemon was still working at the {outcome.waited_s:.0f}s ceiling",
        }.get(outcome.reason, "the daemon process could not be located")
        detail = f"the first RPC after the attach got no answer and {what} (wait={outcome.reason})"
        reason = CLIO_CORE_POST_ATTACH_PROBE_TIMEOUT
        detail += _daemon_crash_suffix()
    on_failure()
    error = ClioCoreAttachError(
        port=store._gate.port,
        config_path=store._config_path,
        stage="post_attach_probe",
        detail=detail,
        reason=reason,
    )
    logger.error("%s reason=%s", error, reason)
    raise error
