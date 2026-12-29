"""ARC record storage through its sole durable backend, clio-core.

:class:`ARCStore` maps opaque bytes to ``(kind, name)`` and provides metadata-only
address discovery. It sits beneath ARC's in-memory cache and B-tree index.
:class:`ClioCoreStore` connects to the per-user CTE daemon, starting it when needed
and stopping owned state through ``atexit``. :func:`make_arc_store` raises typed
:class:`~clio_agent.arc.init_degradation.ArcStoreUnavailableError` on failure;
there is no alternate durable store.
"""

import atexit
import contextlib
import logging
import os
import re
import subprocess
import sys
import threading
import weakref
from collections.abc import Iterator, Sequence
from itertools import batched
from pathlib import Path
from typing import Optional

from clio_agent import paths

# Clean-stop + the shutdown latch live in owner module arc/runtime_stop.py (file-size ratchet,
# #775/#774), re-exported below. Also imported as a MODULE (not just names) so
# ``_ensure_runtime_daemon`` reads the latch flag live, not a stale copy frozen at import time.
from clio_agent.arc import (
    clio_core_attach,
    clio_core_wal_repair,
    crashed_clients,
    home_runtime,
    runtime_log,
    runtime_log_flood,
    runtime_ownership,
    runtime_stop,
)
from clio_agent.arc import clio_core_daemon_version as daemon_version

# Daemon port-resolution + socket-liveness helpers live in the liveness owner
# module (#892); blob writes ride the bounded rc=13-class retry module (#893).
from clio_agent.arc.batch_put import BatchPutError, PutRecord  # noqa: F401 - re-exported
from clio_agent.arc.blob_frame import BlobNameDecodeError, BlobReadError, read_framed_blob
from clio_agent.arc.clio_core_async_ops import (
    TagIds,
    store_blob_size,
    store_blob_sizes,
    store_delete_many,
    store_delete_together,
    store_read,
)

# CTE config generation + capacity policy (the bounded ram hot-tier cap) live in their own
# owner module (iowarp/clio-agent#774/#890); re-exported here so callers/tests reaching
# ``storage._default_cte_dir`` / ``default_cte_config_path`` keep working.
from clio_agent.arc.clio_core_config import (  # noqa: F401 - re-exported for callers/tests
    _DEFAULT_CTE_CONFIG_TEMPLATE,
    _cte_yaml_path,
    _default_cte_dir,
    _default_cte_file_capacity,
    _default_cte_ram_capacity,
    default_cte_config_path,
    pin_core_child_env,
    runtime_state_dir,
)
from clio_agent.arc.clio_core_indexer import (
    CLIO_CORE_SEARCH_UNAVAILABLE,
    bind_client_to_indexer,
    indexer_pool,
)
from clio_agent.arc.clio_core_liveness import (  # noqa: F401 - re-exported for callers/tests
    _DEFAULT_RUNTIME_PORT,
    ClioCoreRuntimeLostError,
    LivenessGate,
    _read_yaml_port,
    _resolve_runtime_port,
    _runtime_alive,
)
from clio_agent.arc.clio_core_memfd import ensure_core_memfd_dir
from clio_agent.arc.clio_core_spawn_preflight import require_spawnable
from clio_agent.arc.clio_core_writes import SEARCH_SUFFIX, ClioCoreWrites
from clio_agent.arc.companion_write import companion_sizes
from clio_agent.arc.loop_guard import audit_store_read_on_loop
from clio_agent.arc.native_threads import run_on_native_thread
from clio_agent.arc.pid_identity import pid_alive as _pid_alive  # noqa: F401 - census seam
from clio_agent.arc.pid_identity import pidfile_live_pid
from clio_agent.arc.pid_identity import proc_create_time as _proc_create_time

# Per-RPC stall guard (#948 S4): every native op below runs through this so a ZOMBIE
# daemon (socket alive, RPC hung) degrades typed instead of freezing the caller.
from clio_agent.arc.rpc_liveness import (
    call_with_liveness,
    guard_store_op,
    guarded_store_rpc,
    store_rpc_health_probe,
)
from clio_agent.arc.runtime_crash import (
    clear_crash_record,
    daemon_start_work,
    wait_for_spawned_daemon,
    watch_daemon_process,
)

# Per-OS spawn primitives live in owner module (#1148); re-exported for callers/tests.
from clio_agent.arc.runtime_spawn import (  # noqa: F401 - re-exported for callers/tests
    _detached_popen_kwargs,
    _dynamic_library_env_var,
    _runtime_launcher_path,
)
from clio_agent.arc.runtime_stop import (  # noqa: F401 - re-exported for callers/tests
    RuntimeShutdownInProgress,
    prepare_runtime_shutdown,
    reset_runtime_shutdown,
)
from clio_agent.arc.runtime_stop import stop_runtime_daemon as _stop_runtime_daemon
from clio_agent.arc.store_protocol import ARCStore  # noqa: F401 - the seam callers import

logger = logging.getLogger(__name__)

# The logical record families ARC persists (a namespace/key prefix in clio-core).
# Single source of truth.
ARC_KINDS: tuple[str, ...] = (
    "conversations",
    "invocations",
    "variants",
    "response_feedback",  # immutable user ratings; never added to model context
    "segments",  # live context plane: one record per (session_id, scope)
    "task_index",  # historical duplicate pointers, retained only for ordinary history cleanup
    "task_lookup",  # derived handle/session/tree lookups, read by exact name only
    "task_open",  # derived open-work obligations, the one small listing done at boot
    "artifact_index",  # artifact registry records, read by exact name only (point gets)
    "session_records",  # one record per session + recent-first index buckets (gact)
    "recall_index",  # per-session search digests + dirty markers (gact recall_index)
)

# Suffix for the optional plain-text companion blob (BM25 discovery, Thread D) a
# backend may store next to a record. NOT a record: scan()/get() skip it.
_SEARCH_SUFFIX = SEARCH_SUFFIX


@contextlib.contextmanager
def _runtime_spawn_lock() -> "Iterator[None]":
    """Host-global advisory lock serialising the spawn + refcount decisions.

    Without this, two clio-agent processes that both observe "no runtime" would both run ``clio_run
    start`` and the loser would FATAL on the already-bound port; it also serialises a client's
    release (last-one-out stop) against another client attaching. The lock lives at a fixed host
    path (:func:`runtime_state_dir`, NOT per-workspace) so it coordinates every clio-agent on the
    machine sharing that state dir. ``filelock`` is cross-platform (fcntl on POSIX, msvcrt on
    Windows) so the coordination holds on Linux, macOS, and Windows.
    """
    from filelock import FileLock  # noqa: PLC0415

    lock = FileLock(str(runtime_state_dir() / "clio-runtime.lock"))
    with lock:
        yield


def _spawn_runtime_daemon(iowarp_core: object, config_path: str, log_level: str) -> None:
    """Launch the standalone clio-core runtime daemon (``clio_run start``), detached.

    Detached so it outlives the spawning process and becomes the shared instance every client
    attaches to. The OS dynamic-library path env var is set to the iowarp_core lib dir (the
    in-process path relies on an RTLD_GLOBAL preload the standalone binary does not get);
    ``CLIO_SERVER_CONF`` points the daemon at the same config the clients use so it composes the
    matching storage tiers. Cross-platform: launcher name, lib env var, and detach flags are
    resolved per-OS (clio-core deploys identically on all three).
    """
    exe = _runtime_launcher_path(iowarp_core)
    if exe is None:
        raise RuntimeError(
            f"clio-core runtime launcher (clio-run) not found in "
            f"{iowarp_core.get_bin_dir()!r}; cannot spawn the shared clio-core daemon "  # type: ignore[attr-defined]
            "(reinstall the iowarp-core package; run clio doctor)."
        )
    lib_dir = iowarp_core.get_lib_dir()  # type: ignore[attr-defined]
    env = os.environ.copy()
    lib_var = _dynamic_library_env_var()
    env[lib_var] = lib_dir + os.pathsep + env.get(lib_var, "")
    env.setdefault("CTP_LOG_LEVEL", log_level)
    if config_path:
        env["CLIO_SERVER_CONF"] = config_path
    pin_core_child_env(env, spawning=True)
    memfd_dir = ensure_core_memfd_dir(env)
    require_spawnable(env, config_path, _resolve_runtime_port(config_path))
    state_dir = runtime_state_dir()
    log_path = state_dir / "clio-runtime.log"
    clear_crash_record(state_dir)  # fresh spawn, fresh slate (#1148)
    # No daemon uses the store now: cut a torn metadata record out first (FN-14).
    clio_core_wal_repair.repair_metadata_logs(config_path, daemon_log=log_path)
    # Never an unbounded file: a pump caps, rotates and collapses the daemon's output.
    log_sink = runtime_log.open_daemon_log_sink(log_path, state_dir, _daemon_pidfile())
    log_offset = log_path.stat().st_size if log_path.exists() else 0

    def _spawn(*, breakaway: bool) -> "subprocess.Popen[bytes]":
        return subprocess.Popen(  # type: ignore[call-overload]  # noqa: S603 - fixed launcher path
            [exe, "start"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_sink.target,
            stderr=log_sink.target,
            **_detached_popen_kwargs(breakaway=breakaway),
        )

    try:
        try:
            proc = _spawn(breakaway=True)
        except PermissionError:
            # ERROR_ACCESS_DENIED from CreateProcess: this process sits inside a Job Object that
            # forbids breakaway (a CI runner, a sandbox, a managed desktop). Retrying without the
            # flag is the only way to get a daemon at all, and it costs the #900 property -- the
            # daemon now dies with the enclosing job instead of surviving a hard-kill -- so it is
            # reported, never taken silently.
            if not sys.platform.startswith("win"):
                raise
            logger.warning(
                "clio-core daemon spawn could not break away from the enclosing "
                "Job Object (reason=job_object_breakaway_denied); retrying attached. "
                "The shared daemon will now exit when that job closes."
            )
            proc = _spawn(breakaway=False)
    finally:
        log_sink.close()
    # The daemon must die loudly in OUR channels (#1148): on abnormal exit the
    # watcher writes a typed crash record that the liveness gate folds into its
    # ClioCoreRuntimeLostError, so a crash is never misread as an env flake.
    watch_daemon_process(
        proc,
        log_path=log_path,
        state_dir=state_dir,
        log_offset=log_offset,
        log_drained=log_sink.pump_exited,
    )
    proc_pid = proc.pid
    ctime = _proc_create_time(proc_pid)
    _daemon_pidfile().write_text(f"{proc_pid} {'' if ctime is None else ctime}", encoding="utf-8")
    daemon_version.record_daemon_version(
        state_dir, daemon_binary=exe, config_path=config_path, memfd_dir=str(memfd_dir)
    )
    logger.info(
        "spawned shared clio-core runtime daemon: %s start (pid %s, log: %s)",
        exe,
        proc_pid,
        log_path,
    )


# ---- client refcount: "last one out turns off the lights" -------------------
#
# The shared daemon is released when the LAST client detaches ("I leave the TUI,
# everything gets released" — permanence rides the on-disk storage tier, not a warm
# process). Each process registers its PID under ``~/.clio/hosts/<host>/clio-runtime.clients/`` and,
# on graceful shutdown, deregisters + stops the daemon iff no LIVE client remains. A
# SIGKILLed client's stale PID file is pruned by the liveness check (start-time guards
# against PID reuse) on the next register/release — at most one warm instance, no leak.

_client_registered = False  # process-level: are WE in the registry?
# The shutdown latch (desktop Quit forbids late reacquisition) lives in runtime_stop.
_active_config_path = ""  # stashed so atexit/shutdown can stop the right daemon
_active_log_level = "error"
#: The pool this process's native client bound to at attach ("" = the core directly).
#: Read from here, not the environment: the binding is fixed when the client attaches.
_client_pool = ""


def _client_registry_dir() -> Path:
    return runtime_state_dir() / "clio-runtime.clients"


def _daemon_pidfile() -> Path:
    return runtime_state_dir() / "clio-runtime.pid"


def _register_client() -> None:
    """Mark this process as an attached client (idempotent within the process)."""
    global _client_registered
    reg = _client_registry_dir()
    reg.mkdir(parents=True, exist_ok=True)
    ctime = _proc_create_time(os.getpid())
    (reg / str(os.getpid())).write_text("" if ctime is None else repr(ctime), encoding="utf-8")
    _client_registered = True


def _deregister_client() -> None:
    global _client_registered
    with contextlib.suppress(OSError):
        (_client_registry_dir() / str(os.getpid())).unlink()
    _client_registered = False


def _live_client_pids() -> "list[int]":
    """Return live client PIDs, pruning stale (dead / PID-reused / garbled) entries."""
    return crashed_clients.client_census()[0]


def _kill_daemon_pidfile(
    *, target: runtime_stop.PidfileRecord | None = None
) -> runtime_stop.PidfileKillOutcome:
    """Compatibility wrapper for the runtime-stop owner's PID-file cleanup."""

    return runtime_stop.kill_daemon_pidfile(target=target)


def release_runtime_client(
    config_path: str = "", log_level: str = "error", *, ceiling_s: float | None = None
) -> runtime_stop.ReleaseRuntimeOutcome:
    """Deregister this process; stop the shared daemon iff it was the last live client.

    Idempotent and safe to call from multiple shutdown paths (gact lifespan + atexit).
    Serialised by the host-global lock so a concurrent client that is just attaching
    (which registers under the same lock) is never stopped out from under.
    ``ceiling_s`` bounds the wait for a clean daemon stop (the server's shutdown budget).
    """
    global _client_registered
    if not _client_registered:
        return runtime_stop.ReleaseRuntimeOutcome(status="not_registered", confirmed=True)
    with _runtime_spawn_lock():
        if not _client_registered:
            return runtime_stop.ReleaseRuntimeOutcome(status="not_registered", confirmed=True)
        _deregister_client()
        live_clients = _live_client_pids()
        if live_clients:
            return runtime_stop.ReleaseRuntimeOutcome(
                status="clients_remaining",
                confirmed=True,
                remaining_client_pids=tuple(live_clients),
            )
        if home_runtime.attach_only():
            return runtime_stop.ReleaseRuntimeOutcome(status="attach_only", confirmed=True)
        config = config_path or _active_config_path
        stop_outcome = (
            _stop_runtime_daemon(config, log_level)
            if ceiling_s is None
            else _stop_runtime_daemon(config, log_level, ceiling_s=ceiling_s)
        )
        return runtime_stop.classify_release_outcome(stop_outcome)


def cleanup_runtime_after_client_crash(
    config_path: str = "",
    log_level: str = "error",
    *,
    wait_timeout_seconds: float = 0.0,
) -> bool:
    """Prune crashed clients and stop clio-core only when none remain live."""

    return runtime_stop.cleanup_runtime_after_client_crash(
        config_path, log_level, wait_timeout_seconds=wait_timeout_seconds
    )


def _ensure_runtime_daemon(iowarp_core: object, config_path: str, log_level: str) -> str:
    """Connect-or-spawn + register: ensure this home's daemon is up and count this client.

    All under the host-global lock so the spawn decision AND the client registration are atomic
    w.r.t. a concurrent client's release (last-one-out stop). Registers THIS process as an attached
    client before returning, so no concurrent release can stop the daemon we are about to connect
    to. FAIL LOUD if a spawned daemon never binds the RPC port. A daemon this process did not spawn
    is version-gated and its config adopted (first config wins; ``clio_core_daemon_version``).
    A listener this state directory's pidfile does not own (another user's or home's daemon) is
    never adopted: this home's generated config moves to a free port (``runtime_ownership``).
    The latch check is the first statement UNDER the lock: a caller blocked on the lock (behind a
    concurrent ``release_runtime_client``) must re-check once it holds it.

    Returns:
        The EFFECTIVE config: ``config_path`` when this call spawns, else the daemon's.
    """
    port = _resolve_runtime_port(config_path)
    with _runtime_spawn_lock():
        if runtime_stop._runtime_shutdown_requested:
            raise RuntimeShutdownInProgress("clio-core runtime is shutting down")
        if home_runtime.attach_only():  # the import exporter never spawns or replaces
            return home_runtime.attach_only_daemon(config_path)
        # A daemon every client crashed on may be wedged: replaced, never adopted.
        crashed_clients.replace_daemon_left_by_crashed_clients(config_path, log_level)
        # A daemon spinning in a log flood is surfaced, and replaced when nobody uses it.
        runtime_log_flood.replace_flooding_daemon(config_path, log_level)
        runtime_log_flood.ensure_flood_monitor()
        _register_client()  # We are now live.
        state = runtime_state_dir()
        running = daemon_version.running_daemon_config(state, config_path)
        try:
            alive = _runtime_alive(_resolve_runtime_port(running))
            if (
                alive
                and runtime_ownership.daemon_ownership(
                    _resolve_runtime_port(running), listening=True
                )
                == "foreign"
            ):
                # Another user's or home's daemon is never adopted. This home's own
                # daemon, if any, is retired and a fresh one starts on a private port.
                runtime_stop.kill_daemon_pidfile()
                if pidfile_live_pid(_daemon_pidfile()) is not None:
                    raise runtime_ownership.ClioCoreForeignDaemonError(
                        "This home's clio-core daemon could not be stopped to move it off a "
                        "port another home's daemon holds; stop it and start CLIO again."
                    )
                running, alive = config_path, False
                if _runtime_alive(port):
                    port = runtime_ownership.move_off_foreign_daemon(config_path, port, state)
        except (ClioCoreRuntimeLostError, runtime_ownership.ClioCoreForeignDaemonError):
            _deregister_client()
            raise
        if alive:
            return daemon_version.resolve_effective_config(
                state, config_path, on_failure=_deregister_client
            )
        starting = pidfile_live_pid(_daemon_pidfile())

        def spawn(at: int) -> None:
            _spawn_runtime_daemon(iowarp_core, config_path, log_level)

        with runtime_stop.kill_spawned_daemon_on_failure():
            if starting is None:
                spawn(port)
            # A daemon still starting (left running at a ceiling) is adopted, not doubled;
            # either way it is attached to only once it holds its port (FN-14).
            moved = runtime_ownership.confirm_own_daemon_on_port(
                port if starting is None else _resolve_runtime_port(running),
                config_path,
                state,
                alive=_runtime_alive,
                wait=lambda at: _wait_for_daemon_start(at, state),
                respawn=spawn,
            )
            if starting is None or moved:
                return config_path
        return daemon_version.resolve_effective_config(
            state, config_path, on_failure=_deregister_client
        )


def _wait_for_daemon_start(port: int, state: Path) -> None:
    """Wait (progress-based, typed) for the pidfile daemon to bind ``port``."""
    from clio_agent.arc.daemon_progress import no_progress_window_s  # noqa: PLC0415 - cycle

    wait_for_spawned_daemon(
        port,
        alive=_runtime_alive,
        state_dir=state,
        work=daemon_start_work(pidfile_live_pid(_daemon_pidfile()), state / "clio-runtime.log"),
        no_progress_s=no_progress_window_s(),
    )


class ClioCoreStore(ClioCoreWrites):
    """ARCStore backed by a **shared** clio-core runtime (connect-or-spawn).

    Maps ``(kind, name)`` -> ``(CTE tag, CTE blob)``. A whole record (``put``/``get``) is
    framed and base64-wrapped (:mod:`clio_agent.arc.blob_frame`); a segment-list chunk
    (``put_at``/``get_raw``) is raw append-only records (:mod:`clio_agent.arc.chunk_records`).

    A standalone host-global daemon serves process clients on the configured RPC
    port. By default data lives on one durable file tier, with a bounded RAM working
    arena; see :func:`default_cte_config_path` and :meth:`_ensure_runtime`.
    """

    _namespace = ""  # the default (bare-tag) namespace; set per instance in __init__
    _kinds: tuple[str, ...] = ARC_KINDS  # the kinds clear() and prewarm cover
    _attach_verified = False  # the post-attach probe ran (once per process attach)
    _attach_published = False  # at least one verified store was handed out live
    _pending_inits = 0  # constructors between _ensure_runtime and publication/abort
    _instances: "weakref.WeakSet[ClioCoreStore]" = weakref.WeakSet()

    _initialized = False  # process-global init guard (the runtime inits exactly once)
    _attached_runtime_identity: tuple[int, float] | None = None
    _init_lock = threading.Lock()

    def __init__(
        self,
        *,
        config_path: str = "",
        log_level: str = "error",
        init_settle_s: float = 0.5,
        namespace: str = "",
        kinds: Sequence[str] = ARC_KINDS,
    ) -> None:
        config_path, _newly_attached = self._ensure_runtime(
            config_path, log_level, init_settle_s
        )  # effective
        published = False
        try:
            import clio_cte_core_ext as cte  # noqa: PLC0415

            self._cte = cte
            # Built on a process-lived thread: the runtime keeps per-thread resources.
            self._client = run_on_native_thread(cte.get_cte_client)
            type(self)._instances.add(self)
            # Records of one namespace live under ``<namespace>/<kind>`` tags; the default
            # (empty) namespace keeps the bare ``<kind>`` tags every deployment already has.
            self._namespace = namespace
            self._kinds = tuple(kinds)  # what clear() and the tag prewarm cover
            self._tag_ids = TagIds(cte, self.tag)  # Tag(name) blocks with the GIL: once per kind
            self._config_path = config_path
            self._log_level = log_level
            # 905: search needs the indexer composed AND this client bound to a pool above it.
            self._indexer_present = bool(indexer_pool(config_path) and _client_pool)
            # Liveness gate (#892): every op below routes through this before the native
            # binding, so a dead daemon raises ClioCoreRuntimeLostError instead of AV-ing the
            # host process (clio-core#722). See clio_agent.arc.clio_core_liveness.
            # Native CTE tag/read calls hold the GIL. After this client sees daemon
            # loss, rebuilding its binding in-process can freeze unrelated HTTP work.
            # Daemon loss/replacement still requires process restart. A stalled but
            # verified identical daemon may recover through a GIL-free RPC on this
            # existing client; that path must not rebuild its native binding.
            # The socket probe is trusted for ``arc.clio_core.liveness_ttl_s``: probing on
            # every op opened a TCP connection per store call under the gate lock (P7:
            # about a fifth of the server's active time, 2026-11-02).
            self._gate = LivenessGate(
                config_path=config_path,
                log_level=log_level,
                auto_recover=False,
                attached_identity=type(self)._attached_runtime_identity,
            )
            # Verify each fresh process attach once. Publication flips atomically under
            # _init_lock so an earlier constructor waking after shutdown cannot drop a
            # shared client another constructor already verified and handed out live.
            with type(self)._init_lock:
                if runtime_stop._runtime_shutdown_requested:
                    raise RuntimeShutdownInProgress("clio-core runtime is shutting down")
                if not type(self)._attach_verified:
                    # The first RPC opens the daemon's shared memory, named by this home's USER.
                    with home_runtime.core_user_pinned():
                        clio_core_attach.verify_post_attach(
                            self,
                            on_failure=lambda: runtime_stop.release_failed_attach(
                                config_path, log_level
                            ),
                        )
                    type(self)._attach_verified = True
                if runtime_stop._runtime_shutdown_requested:
                    raise RuntimeShutdownInProgress("clio-core runtime is shutting down")
                type(self)._attach_published = True
                type(self)._pending_inits = max(0, type(self)._pending_inits - 1)
                published = True
        except BaseException:
            if not published:
                type(self)._instances.discard(self)
                with type(self)._init_lock:
                    type(self)._pending_inits = max(0, type(self)._pending_inits - 1)
                    if (
                        type(self)._initialized
                        and not type(self)._attach_published
                        and type(self)._pending_inits == 0
                    ):
                        release_runtime_client(config_path, log_level)
                        type(self)._initialized = False
                        type(self)._attach_verified = False
                        type(self)._attach_published = False
            raise
        if not runtime_stop._runtime_shutdown_requested:
            self._tag_ids.prewarm(self._kinds)
        logger.info(
            "ClioCoreStore active: clio-core is the ARC backend (shared daemon runtime). "
            "The DEFAULT config is one file data tier with a bounded RAM working arena; durable + "
            "fault-tolerant tiers (replication, erasure coding) are configured in the "
            "CTE config via CLIO_ARC_STORE_CONFIG."
        )

    # Process-owned, idempotent release_runtime_client runs after application
    # drain, with atexit as its backstop. Namespace instances never release it.

    @classmethod
    def drop_native_handles(cls) -> None:
        """Let go of every store's native client and tag ids (a one-shot command's exit).

        The binding reports each native object still alive at interpreter exit as a
        leak (``nanobind: leaked ...``); a process that has released the runtime has no
        further use for them. Any later call on a store fails instead of reaching clio-core.
        """
        for store in list(cls._instances):
            store._tag_ids.clear()
            store._client = None

    @classmethod
    def _ensure_runtime(cls, config_path: str, log_level: str, settle_s: float) -> tuple[str, bool]:
        """Attach this process to the shared clio-core runtime (connect-or-spawn).

        Connect-or-spawn: if no clio-core daemon is listening on the configured RPC port,
        spawn one (``clio_run start``, serialized across processes by a file lock); then
        attach as a pure client (``chimaera_init(kClient, default_with_runtime=False)``).
        Runs exactly once per process (``_initialized`` guard). Spawning a standalone
        daemon — rather than ``default_with_runtime=True`` — is what lets multiple
        clio-agent processes share ONE clio-core instance. Returns ``(effective_config,
        newly_attached)`` where ``newly_attached`` is True only on the call that first
        initialized this process's client.
        """
        global _active_config_path, _active_log_level, _client_pool
        with cls._init_lock:
            if cls._initialized:
                if runtime_stop._runtime_shutdown_requested:
                    raise RuntimeShutdownInProgress("clio-core runtime is shutting down")
                if cls._attach_verified and cls._pending_inits == 0:
                    cls._attach_published = True
                cls._pending_inits += 1
                return _active_config_path, False
            os.environ.setdefault("CTP_LOG_LEVEL", log_level)
            # Import order is load-bearing: iowarp_core does the RTLD_GLOBAL .so
            # preload + seeds ~/.clio/clio.yaml; it MUST precede clio_cte_core_ext.
            # isort:skip keeps ruff from reordering these alphabetically.
            import iowarp_core  # noqa: PLC0415  # isort:skip
            import clio_cte_core_ext as cte  # noqa: PLC0415  # isort:skip

            # Ensure the machine's daemon is up BEFORE connecting (a pure client cannot init
            # otherwise), then attach with ITS config (first config wins), exported so daemon,
            # native client and liveness probe read ONE file (clio_core_attach).
            home_runtime.prepare_attach(config_path)
            config_path = _ensure_runtime_daemon(iowarp_core, config_path, log_level)
            if runtime_stop._runtime_shutdown_requested:
                runtime_stop.release_failed_attach(config_path, log_level)
                raise RuntimeShutdownInProgress("clio-core runtime is shutting down")
            clio_core_attach.export_client_config(config_path)

            # 905: bind the client to the indexer before it attaches (a config without
            # one is reported typed: search is then unavailable).
            _client_pool = bind_client_to_indexer(config_path, os.environ)
            # Do NOT redirect fd 2 (no os.dup2 on stderr): under pytest's fd capture that can SILENTLY
            # ABORT the interpreter; CTP_LOG_LEVEL quiets the C++ logging instead. CLIENT ONLY attach,
            # CHECKED: a failed attach/CTE init raises typed and releases this client (#1401).
            from clio_agent.arc.clio_core_liveness import _daemon_identity  # noqa: PLC0415

            original_identity = _daemon_identity(config_path)
            with home_runtime.core_user_pinned():  # this home's shared-memory names
                clio_core_attach.attach_and_initialize(
                    cte,
                    config_path=config_path,
                    port=_resolve_runtime_port(config_path),
                    settle_s=settle_s,
                    on_failure=lambda: runtime_stop.release_failed_attach(config_path, log_level),
                )
            cls._attached_runtime_identity = (
                original_identity if original_identity == _daemon_identity(config_path) else None
            )
            cls._initialized = True
            cls._attach_verified = False
            cls._attach_published = False
            cls._pending_inits = 1

            # Application drain and atexit share the same idempotent release.
            _active_config_path = config_path
            _active_log_level = log_level
            atexit.register(release_runtime_client, config_path, log_level)
            logger.info("clio-core client attached to shared clio-core runtime")
            return config_path, True

    # ---- liveness gate (#892) ----

    # GIL-free AsyncTagQuery on a sentinel proves an RPC reply without a data write.
    _HEALTH_PROBE_KIND = ARC_KINDS[0]
    _HEALTH_PROBE_NAME = "__clio_liveness_probe__"

    def _live(self) -> None:
        """Reject lost runtimes; probe the verified original client after RPC stalls."""
        self._gate.ensure_live(
            self._reconnect,
            rpc_probe=lambda: store_rpc_health_probe(
                self,
                kind=self._HEALTH_PROBE_KIND,
                name=self._HEALTH_PROBE_NAME,
                reconnect_client=False,
            ),
        )

    def _reconnect(self) -> None:
        """Retry only through the verified original client; never spawn a replacement."""
        from clio_agent.arc.clio_core_liveness import _daemon_identity  # noqa: PLC0415

        identity = type(self)._attached_runtime_identity
        if (
            identity is None
            or _daemon_identity(self._config_path) != identity
            or not _runtime_alive(self._gate.port)
        ):
            reason = "clio_core_client_restart_required"
            self._gate.note_rpc_stalled(reason)
            raise ClioCoreRuntimeLostError(
                "The attached Core runtime changed or disappeared; restart the agent client.",
                reason=reason,
                port=self._gate.port,
            )

    # ---- ARCStore Protocol ----

    def tag(self, kind: str) -> str:
        """The CTE tag holding ``kind`` records in this store's namespace (pure; no RPC)."""
        return f"{self._namespace}/{kind}" if self._namespace else kind

    @guard_store_op("get", inline_on_kind=True)
    def get(self, kind: str, name: str) -> Optional[bytes]:
        """Read a validated record, allowing one stale native size-metadata observation.

        Both RPCs are GIL-free async ones, so a read runs on the caller thread once the
        kind's tag id is cached."""
        size = store_blob_size(self, kind, name)  # 0 for a missing blob
        if size == 0:
            return None
        return read_framed_blob(name, size, lambda length: store_read(self, kind, name, length))

    @guard_store_op("get", inline_on_kind=True)
    def get_raw(self, kind: str, name: str, *, length: int = 0) -> Optional[bytes]:
        """The stored bytes as they are (no unframing): a chunk-record blob. ``length``
        reads at least that many when the size metadata lags (``chunk_records``)."""
        size = store_blob_size(self, kind, name)  # 0 for a missing blob
        if size == 0:
            return None
        try:
            return store_read(self, kind, name, max(size, length))
        except RuntimeError as exc:  # the runtime refused the read
            raise BlobReadError(name, exc) from exc

    @guard_store_op("exists", inline_on_kind=True)
    def exists(self, kind: str, name: str) -> bool:
        return store_blob_size(self, kind, name) > 0

    @guard_store_op("exists", inline_on_kind=True)
    def sizes(self, kind: str, names: Sequence[str]) -> dict[str, int]:
        """Stored sizes of several records (0 when absent), asked together."""
        return store_blob_sizes(self, kind, names)

    def scan(self, kind: str, prefix: str = "") -> Iterator[tuple[str, bytes]]:
        for blob_name in self.scan_names(kind, prefix):
            value = self.get(kind, blob_name)
            if value is not None:
                yield blob_name, value

    def scan_names(self, kind: str, prefix: str = "") -> Iterator[str]:
        """Record names under ``prefix``: clio-core matches the names (a prefix asks for
        that prefix only, never the whole kind); no blob body is read."""
        yield from self.query_names(kind, (re.escape(prefix) + ".*") if prefix else "")

    def query_names(self, kind: str, name_re: str = "", *, limit: int = 0) -> list[str]:
        """Record names of ``kind`` fully matching ``name_re`` (``""``: all), asked of
        clio-core by pattern (``BlobQuery``); search companions are skipped. ``limit``
        bounds how many names clio-core returns (``0``: all)."""
        audit_store_read_on_loop("scan", name=name_re or kind)
        self._live()
        tag = self.tag(kind)

        def _list() -> list[str]:
            try:  # the binding decodes every name; one corrupt name fails the listing
                if not name_re and not limit:
                    return list(self._cte.Tag(tag).GetContainedBlobs())
                pool = self._cte.PoolQuery.Dynamic()
                rows = self._client.BlobQuery(f"^{re.escape(tag)}$", name_re or ".*", limit, pool)
                return [blob for _tag, blob in rows]
            except UnicodeDecodeError as exc:
                raise BlobNameDecodeError(tag, exc) from exc

        blobs = call_with_liveness(
            _list,
            op_name="scan",
            port=self._gate.port,
            reconnect=self._reconnect,
            on_exhausted=self._gate.note_rpc_stalled,
        )
        return [name for name in blobs if not name.endswith(_SEARCH_SUFFIX)]

    @guard_store_op("delete")
    def delete(self, kind: str, name: str) -> None:
        # Tag has no per-blob delete; go through the Client + TagId (async: GIL-free). A
        # missing blob answers a non-zero code (no raise), satisfying the no-op contract.
        # The record and its search companion (no-op if absent) go in one round trip.
        store_delete_together(self, kind, (name, name + _SEARCH_SUFFIX))
        companion_sizes(self).forget(kind, name + _SEARCH_SUFFIX)

    def clear(self) -> None:
        # Guard each listing/delete RPC; a progressing multi-blob clear is not a stall.
        companion_sizes(self).clear()
        for kind in self._kinds:
            blob_names = guarded_store_rpc(
                self, "clear", lambda k: list(self._cte.Tag(self.tag(k)).GetContainedBlobs()), kind
            )
            for batch in batched(blob_names, 64):
                guarded_store_rpc(self, "clear", store_delete_many, self, kind, batch)

    # ---- semantic discovery (Thread D) ----

    def supports_search(self) -> bool:
        """Real BM25 needs the indexer chimod composed and this client bound above it
        (:mod:`clio_agent.arc.clio_core_indexer`, #905)."""
        return self._indexer_present

    def search_degradation_reason(self) -> str:
        """Typed reason real search is unavailable, or ``""`` when available."""
        return "" if self._indexer_present else CLIO_CORE_SEARCH_UNAVAILABLE

    @guard_store_op("search")
    def search(
        self,
        kind: str,
        query_text: str,
        *,
        name_prefix: str = "",
        name_re: str = "",
        k: int = 10,
    ) -> list[tuple[str, float]]:
        """BM25 search over the plain-text companions; returns ``[(record_name, score)]``
        best-first with the ``.text`` suffix stripped. The indexer also returns
        in-scope blobs that match no query term at score 0; those are not hits."""
        if name_prefix and name_re:
            raise ValueError("search takes name_prefix or name_re, not both")
        stem = f"(?:{name_re})" if name_re else f"{re.escape(name_prefix)}.*"
        tag = re.escape(self.tag(kind))
        results = self._client.SemanticSearch(
            tag, stem + re.escape(_SEARCH_SUFFIX), query_text, k, self._cte.PoolQuery.Dynamic()
        )
        out = [(r.blob_name.removesuffix(_SEARCH_SUFFIX), float(r.score)) for r in results]
        return [(name, score) for name, score in out if score > 0]


def make_arc_store(
    *,
    backend: Optional[str] = None,
    data_dir: "str | Path | None" = None,
    config_path: str = "",
    namespace: str | None = None,
    kinds: Sequence[str] = ARC_KINDS,
) -> "ARCStore":
    """Build the ARC persistence backend.

    clio-core is clio-agent's data operator; its CTE (Convergent Tiered Environment)
    is the tiering component that backs the canonical ARC store. Selection (first
    match wins): explicit ``backend`` arg, env ``CLIO_ARC_STORE``, default ``"cte"``.

    clio-core is THE context store: an init failure raises
    :class:`~clio_agent.arc.init_degradation.ArcStoreUnavailableError` (typed reason),
    never another store (supersedes the #897 LocalFS degrade).
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    data_dir = data_dir if data_dir is not None else paths.arc_data_dir()
    resolved = backend or conf.resolve(
        "arc.store", env="CLIO_ARC_STORE", default="cte", cast=conf.as_str
    )
    choice = resolved.strip().lower()
    if choice == "cte":
        cfg = config_path or conf.resolve(
            "arc.store_config", env="CLIO_ARC_STORE_CONFIG", default="", cast=conf.as_str
        )
        if not cfg:
            # Per-workspace ``.clio/core`` config if present, else the seeded default.
            ws_cfg = paths.workspace_core_dir() / "cte.yaml"
            cfg = str(ws_cfg) if ws_cfg.is_file() else clio_core_attach.seed_default_config()
        ns = (
            namespace
            if namespace is not None
            else conf.resolve(
                "arc.namespace", env="CLIO_ARC_NAMESPACE", default="", cast=conf.as_str
            )
        )
        return clio_core_attach.build_tracked_store(
            cfg, backend=backend, data_dir=data_dir, namespace=ns, kinds=kinds
        )
    raise ValueError(f"unknown CLIO_ARC_STORE {choice!r}; the only store is clio-core ('cte')")
