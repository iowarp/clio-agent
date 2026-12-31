"""Shared clio-core runtime *daemon* memory surfacing + bounded recycle (owner module, #891).

The shared clio-core runtime (``clio_run``, RPC port 9413) is a host-global singleton
that outlives any single client. It can grow *daemon-internally* — heap/arena/thread
growth the ARC data-tier ram cap (#890) does not bound — and today NOTHING in clio
surfaces that growth: it was found only when the user opened Task Manager (12.3 GiB
resident / 20.2 GiB committed after hours of session churn). Per the no-silent-
degradation ground rule, this module makes daemon memory **visible** (a doctor row via
:func:`clio_agent.runtime.clio_core_health.probe_clio_core_daemon_memory`) and
**bounded-by-policy** (an opt-in recycle seam).

Two capabilities, both owned here so ``arc.storage`` stays a thin call site under its
size ratchet:

* **Snapshot** (:func:`collect_daemon_memory_snapshot`): find the daemon PID via the
  pidfile seam (``storage._daemon_pidfile``), falling back to the process listening on
  the resolved runtime port, and read WorkingSet (RSS) + committed (VMS) + thread count
  + registered-client counts (live vs stale, via ``storage._live_client_pids``).
  :func:`classify_daemon_rss` maps RSS to a typed ``ok`` | ``elevated`` (>1 GiB) |
  ``critical`` (>4 GiB) status; the thresholds are config-resolvable.

* **Recycle** (:func:`maybe_recycle_idle_daemon`): opt-in (default OFF). When the probe
  is ``critical`` AND there are **zero LIVE registered clients**, it stops the daemon
  via the existing clean-stop-with-pidfile-fallback teardown
  (``storage._stop_runtime_daemon``) and prunes stale registrations; the next
  ``make_arc_store`` spawns a fresh, capped daemon. It **NEVER** recycles while a live
  client is attached, and every recycle emits a typed reason
  (:data:`CLIO_CORE_DAEMON_RECYCLED` with the before-RSS), mirroring the #897 init-
  degradation record — a loud, queryable action, not a silent restart.

This is process-external state (a shared daemon), but the recorded recycle reason is
process-local (like #897): the process that performed the recycle surfaces it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)


@runtime_checkable
class _DaemonProcess(Protocol):
    """The psutil.Process surface this module reads (also satisfied by test fakes)."""

    pid: int

    def memory_info(self) -> Any: ...

    def num_threads(self) -> int: ...


# Default RSS thresholds (bytes). A daemon above the warn line is ``elevated``; above
# the critical line it is ``critical`` (recycle-eligible when idle). Config-resolvable
# via ``arc.clio_core.daemon_rss_warn_bytes`` / env ``CLIO_ARC_CLIO_CORE_DAEMON_RSS_WARN``
# and the ``_critical_bytes`` / ``_CRITICAL`` pair.
_DEFAULT_DAEMON_RSS_WARN_BYTES = 1 * 1024**3  # 1 GiB
_DEFAULT_DAEMON_RSS_CRITICAL_BYTES = 4 * 1024**3  # 4 GiB


@dataclass(frozen=True)
class DaemonMemorySnapshot:
    """A point-in-time reading of the shared clio-core daemon's memory + clients."""

    pid: int
    pid_source: str  # "pidfile" | "port_scan" | "injected"
    rss_bytes: int  # WorkingSet (resident)
    committed_bytes: int  # VMS / pagefile (committed)
    thread_count: int
    live_client_count: int
    stale_client_count: int
    registered_client_count: int
    port: int
    requested_port: Optional[int] = None  # None: an explicit config was given, no request

    @property
    def port_note(self) -> str:
        """A sentence saying the daemon uses another port than requested, else empty."""
        if self.requested_port is None:
            return ""
        from clio_agent.arc.clio_core_effective_runtime import port_report  # noqa: PLC0415

        return port_report(self.requested_port, self.port)[1]

    def to_details(self) -> dict[str, object]:
        """JSON-safe detail payload for the doctor row."""
        details: dict[str, object] = {
            "pid": self.pid,
            "pid_source": self.pid_source,
            "rss_bytes": self.rss_bytes,
            "committed_bytes": self.committed_bytes,
            "thread_count": self.thread_count,
            "live_client_count": self.live_client_count,
            "stale_client_count": self.stale_client_count,
            "registered_client_count": self.registered_client_count,
            "port": self.port,
        }
        if self.requested_port is not None:
            from clio_agent.arc.clio_core_effective_runtime import port_report  # noqa: PLC0415

            details.update(port_report(self.requested_port, self.port)[0])
        return details


# --------------------------------------------------------------------------- #
# Config resolution
# --------------------------------------------------------------------------- #


def _resolve_daemon_rss_thresholds() -> tuple[int, int]:
    """Resolve (warn, critical) RSS byte thresholds; fail-safe to the defaults.

    Reads ``arc.clio_core.daemon_rss_warn_bytes`` / ``CLIO_ARC_CLIO_CORE_DAEMON_RSS_WARN``
    and the ``_critical_bytes`` / ``_CRITICAL`` pair. Non-positive, unparseable, or
    inverted (warn >= critical) values are refused with a WARNING (no silent accept of a
    threshold that would disable the surfacing) and the defaults are used.
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    try:
        warn = conf.resolve(
            "arc.clio_core.daemon_rss_warn_bytes",
            env="CLIO_ARC_CLIO_CORE_DAEMON_RSS_WARN",
            default=_DEFAULT_DAEMON_RSS_WARN_BYTES,
            cast=conf.as_int,
        )
        critical = conf.resolve(
            "arc.clio_core.daemon_rss_critical_bytes",
            env="CLIO_ARC_CLIO_CORE_DAEMON_RSS_CRITICAL",
            default=_DEFAULT_DAEMON_RSS_CRITICAL_BYTES,
            cast=conf.as_int,
        )
    except (ValueError, TypeError) as exc:
        logger.warning(
            "ignoring unparseable clio-core daemon RSS threshold(s) (reason=%s: %s); "
            "using defaults warn=%d critical=%d",
            type(exc).__name__,
            exc,
            _DEFAULT_DAEMON_RSS_WARN_BYTES,
            _DEFAULT_DAEMON_RSS_CRITICAL_BYTES,
        )
        return _DEFAULT_DAEMON_RSS_WARN_BYTES, _DEFAULT_DAEMON_RSS_CRITICAL_BYTES
    if warn <= 0 or critical <= 0 or warn >= critical:
        logger.warning(
            "refusing invalid clio-core daemon RSS thresholds (warn=%d critical=%d); "
            "using defaults warn=%d critical=%d",
            warn,
            critical,
            _DEFAULT_DAEMON_RSS_WARN_BYTES,
            _DEFAULT_DAEMON_RSS_CRITICAL_BYTES,
        )
        return _DEFAULT_DAEMON_RSS_WARN_BYTES, _DEFAULT_DAEMON_RSS_CRITICAL_BYTES
    return warn, critical


def classify_daemon_rss(
    rss_bytes: int,
    *,
    warn: Optional[int] = None,
    critical: Optional[int] = None,
) -> str:
    """Classify a daemon RSS into ``ok`` | ``elevated`` | ``critical``.

    Args:
        rss_bytes: The resident set size to classify.
        warn: The elevated threshold; resolved from config when ``None``.
        critical: The critical threshold; resolved from config when ``None``.

    Returns:
        ``"critical"`` (>= critical), ``"elevated"`` (>= warn), else ``"ok"``.
    """
    if warn is None or critical is None:
        resolved_warn, resolved_critical = _resolve_daemon_rss_thresholds()
        warn = resolved_warn if warn is None else warn
        critical = resolved_critical if critical is None else critical
    if rss_bytes >= critical:
        return "critical"
    if rss_bytes >= warn:
        return "elevated"
    return "ok"


# --------------------------------------------------------------------------- #
# PID resolution + snapshot
# --------------------------------------------------------------------------- #


#: The daemon a port scan found, by port: ``(pid, create time)``. The scan reads every
#: socket and every process's open files on the machine, and each guarded RPC samples the
#: daemon at least once, so without a pidfile the scan cost more than the calls it watched.
_LISTENERS: dict[int, tuple[int, float]] = {}


def _resolve_daemon_pid(
    config_path: str, env: Mapping[str, str] | None
) -> tuple[Optional[int], str]:
    """Find the shared daemon PID: pidfile first, then the port-listener fallback.

    Returns ``(pid, source)`` where source is ``"pidfile"`` or ``"port_scan"``, or
    ``(None, "")`` when no live daemon can be located.
    """
    from clio_agent.arc import storage  # noqa: PLC0415 - lazy: storage is heavy, avoid cycle
    from clio_agent.arc.clio_core_liveness import _resolve_runtime_port  # noqa: PLC0415

    pidfile = storage._daemon_pidfile()
    try:
        parts = pidfile.read_text(encoding="utf-8").split()
        pid = int(parts[0])
        recorded: Optional[float] = None
        if len(parts) > 1 and parts[1]:
            recorded = float(parts[1])
        if storage._pid_alive(pid, recorded):
            return pid, "pidfile"
    except (OSError, ValueError, IndexError):
        pass

    port = _resolve_runtime_port(config_path)
    known = _LISTENERS.get(port)
    if known is not None and storage._pid_alive(*known):
        return known[0], "port_scan"
    _LISTENERS.pop(port, None)
    listener_pid = _pid_listening_on_port(port)
    if listener_pid is None:
        return None, ""
    if (created := storage._proc_create_time(listener_pid)) is not None:
        _LISTENERS[port] = (listener_pid, created)
    return listener_pid, "port_scan"


def _pid_listening_on_port(port: int) -> Optional[int]:
    """Return the PID of the process LISTENing on ``127.0.0.1:port``, or None.

    Best-effort psutil scan (may be denied for foreign-owned sockets); the pidfile is
    the primary source and this is only the fallback.
    """
    try:
        import psutil  # noqa: PLC0415

        for conn in psutil.net_connections(kind="inet"):
            if (
                conn.laddr
                and getattr(conn.laddr, "port", None) == port
                and conn.status == psutil.CONN_LISTEN
                and conn.pid is not None
            ):
                return int(conn.pid)
    except Exception:  # noqa: BLE001 - AccessDenied / import miss => "unknown"
        return None
    return None


def _registered_client_pids() -> list[int]:
    """List every registered client PID on disk WITHOUT pruning (total, incl. stale)."""
    from clio_agent.arc import storage  # noqa: PLC0415 - lazy: avoid heavy import at load

    reg = storage._client_registry_dir()
    if not reg.is_dir():
        return []
    return [int(entry.name) for entry in reg.iterdir() if entry.name.isdigit()]


def collect_daemon_memory_snapshot(
    *,
    env: Mapping[str, str] | None = None,
    config_path: str = "",
    process: _DaemonProcess | None = None,
    pid: Optional[int] = None,
    pid_source: Optional[str] = None,
    live_pids: Optional[list[int]] = None,
    registered_pids: Optional[list[int]] = None,
) -> Optional[DaemonMemorySnapshot]:
    """Read the shared daemon's memory + client counts, or None when no daemon is found.

    Args:
        env: Environment mapping (for port resolution); defaults to the process env.
        config_path: Optional clio-core config path for port resolution; when empty, the
            effective runtime's config (so the port is the one in use, not the request).
        process: An injected psutil-``Process``-like object (test seam); when given, its
            ``memory_info()`` / ``num_threads()`` are read directly.
        pid: An injected PID (test seam); resolved from the pidfile/port when ``None``.
        pid_source: Label for an injected PID; defaults to ``"injected"``.
        live_pids: Injected live-client PID list (test seam); read from the registry
            (``storage._live_client_pids``, which prunes stale) when ``None``.
        registered_pids: Injected total registered PID list (test seam); read from the
            registry dir when ``None``.

    Returns:
        A :class:`DaemonMemorySnapshot`, or ``None`` when the daemon is absent / the
        process vanished / psutil cannot read it.
    """
    resolved_source = pid_source
    config_path, port, requested = _effective_ports(config_path, env)
    if process is None:
        if pid is None:
            pid, resolved_source = _resolve_daemon_pid(config_path, env)
            if pid is None:
                return None
        try:
            import psutil  # noqa: PLC0415

            process = psutil.Process(pid)
        except Exception:  # noqa: BLE001 - NoSuchProcess / import miss => nothing to measure
            return None
    if pid is None:
        pid = int(getattr(process, "pid", -1))
    if resolved_source is None:
        resolved_source = "injected"

    try:
        mem = process.memory_info()
        rss_bytes = int(mem.rss)
        committed_bytes = int(mem.vms)
        thread_count = int(process.num_threads())
    except Exception:  # noqa: BLE001 - process vanished mid-read => nothing to measure
        return None

    live = live_pids if live_pids is not None else _live_client_pids_safe()
    registered = registered_pids if registered_pids is not None else _registered_client_pids()
    stale = max(0, len(registered) - len(live))
    return DaemonMemorySnapshot(
        pid=pid,
        pid_source=resolved_source,
        rss_bytes=rss_bytes,
        committed_bytes=committed_bytes,
        thread_count=thread_count,
        live_client_count=len(live),
        stale_client_count=stale,
        registered_client_count=len(registered),
        port=port,
        requested_port=requested,
    )


def _effective_ports(
    config_path: str, env: Mapping[str, str] | None
) -> tuple[str, int, int | None]:
    """Return ``(config_path, port in use, requested port)`` for the daemon snapshot.

    An explicit ``config_path`` is used as given (no request to compare against). Otherwise
    the effective runtime decides: the daemon's recorded config, else the one this process
    would request -- the same truth as the arc/clio_core doctor rows. ``$CLIO_CORE_PORT``
    is only the request: a generated config moved off a taken port binds another one.
    """
    from clio_agent.arc.clio_core_liveness import _resolve_runtime_port  # noqa: PLC0415

    if config_path:
        return config_path, _resolve_runtime_port(config_path), None
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle
    from clio_agent.arc import clio_core_effective_runtime as effective  # noqa: PLC0415

    store = conf.store()
    where = effective.resolve_effective_runtime(store, env=env)
    return where.config_path, where.port, effective.requested_port(store, where)


def _live_client_pids_safe() -> list[int]:
    """``storage._live_client_pids`` with a lazy import (avoids a load-time cycle)."""
    from clio_agent.arc import storage  # noqa: PLC0415

    return storage._live_client_pids()


# --------------------------------------------------------------------------- #
# Recycle (opt-in, default OFF) + typed reason record
# --------------------------------------------------------------------------- #
