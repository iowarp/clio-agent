"""Connect-or-spawn primitive for the GACT server (the *one front door*, #799 phase 2a).

The shell launchers (``install/clio`` / ``install/clio.ps1``) today own the only
implementation of "talk to the running server, or start one if none is up". This module
ports those semantics into Python so the CLI (Part 3) can call a single function instead
of shelling out to a platform-specific launcher.

Two entry points:

* :func:`ensure_server` — probe ``GET /v1/health``; **attach** (return the base URL) if a
  server already answers, otherwise **spawn** ``clio-agent serve --port <port>`` detached,
  wait for health, and return the base URL. Only servers *we* spawn are recorded as
  managed-by-us in the pidfile.
* :func:`stop_server` — stop a server *we* spawned (never an attached external one) and
  clean up the pidfile. Idempotent. The stop is graceful: ``ensure_server`` hands the
  server a one-use bearer token (``CLIO_AUTH_TOKEN``, the same contract the desktop
  launcher uses) and marks it ``CLIO_SERVE_MANAGED=1``; ``stop_server`` presents the
  token the server publishes in its owner-only credential record
  (:mod:`clio_agent.gact.server_credentials`) to ``POST /v1/server/shutdown``, which runs
  the app's normal lifespan shutdown (turn drain, clio-core client release, flushes).
  It waits while the server's process tree makes progress shutting down; only a server
  that stops progressing (or never accepts the request) is killed -- typed and logged.

Every outcome (attach / spawn / already-running / timeout / stop) is reported through a
closed, typed reason catalog (:data:`_SERVE_REASON_DEFINITIONS`) — mirroring the
``stream_fallback`` reason-catalog house style in :mod:`clio_agent.gact.streaming`. There
is no silent fallback: a spawn that never turns healthy raises :class:`ServerStartTimeout`
with its structured reason attached, and the partially-started process is torn down first.

The pidfile lives under the canonical per-user data dir
(``clio_agent.paths.user_state_dir()`` — e.g. ``%LOCALAPPDATA%\\clio-agent`` on Windows,
``~/.local/share/clio-agent`` on Linux), named ``gact-server-<port>.pid``, so distinct
ports never clobber each other's record. It is a small JSON blob guarded by a sibling
``filelock`` lock, carrying the PID, the process creation-time (a PID-reuse guard), the
host/port, a ``spawned_by_us`` marker, and for a script's server what it was started with
(:mod:`clio_agent.serve_lookup`).
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import json
import logging
import os
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import httpx
from filelock import FileLock

from clio_agent import launch_settings as launch_settings_file
from clio_agent.launch_settings import LAUNCH_SETTINGS_ENV, STARTED_BY_SCRIPT_ENV
from clio_agent.paths import user_state_dir
from clio_agent.server_port import configured_port

logger = logging.getLogger(__name__)

_HEALTH_PATH = "/v1/health"
_SHUTDOWN_PATH = "/v1/server/shutdown"
#: The env marker that exposes ``POST /v1/server/shutdown`` in a server we spawn
#: (``gact/routes/lifecycle.py::SERVE_MANAGED_ENV``).
_SERVE_MANAGED_ENV = "CLIO_SERVE_MANAGED"
#: The one-use bearer a spawned server enforces (``gact/auth.py``).
_AUTH_TOKEN_ENV = "CLIO_AUTH_TOKEN"
_SERVER_BIN = "clio-agent"
#: Set on a server a script starts: it stops when its last attached client leaves
#: (``gact/attached_clients.py``).
_STOP_WITH_LAST_CLIENT_ENV = "CLIO_STOP_WITH_LAST_CLIENT"
#: Seconds such a server stays up after its last client left.
_LINGER_ENV = "CLIO_LINGER_S"
#: What one server is told about itself: never inherited by a server it starts.
_OWN_ENV = frozenset(
    {_STOP_WITH_LAST_CLIENT_ENV, STARTED_BY_SCRIPT_ENV, _LINGER_ENV, LAUNCH_SETTINGS_ENV}
)
#: HTTP status codes that mean "the server process is answering" (up), even when it
#: reports a degraded/unavailable subsystem. ``/v1/health`` returns 200 (ready/degraded)
#: or 503 (unavailable) — both prove the process is alive and serving.
_HEALTHY_STATUS = frozenset({200, 503})
#: Seconds between health probes of a server that is starting.
_HEALTH_POLL_S = 0.1
#: Seconds between looks at a server of ours that neither answers nor has exited.
_SETTLE_POLL_S = 0.25


# --- structured reason catalog (mirrors gact.streaming stream_fallback) -------
#
# A closed set of outcomes. Every public call resolves to exactly one of these; the
# payload is logged and (for the terminal case) carried on the raised error. Adding a new
# outcome means adding an entry here — an unknown reason is a programming error, not a
# silent default.
_SERVE_REASON_DEFINITIONS: dict[str, dict[str, Any]] = {
    "spawned": {
        "managed": True,
        "detail": "no server was running; launched a new gact server that became healthy",
    },
    "already_running": {
        "managed": True,
        "detail": "the gact server we previously spawned is already healthy; re-attached",
    },
    "attached_external": {
        "managed": False,
        "detail": "an external gact server was already healthy; attached without spawning",
    },
    "spawn_timeout": {
        "managed": False,
        "detail": "spawned server did not become healthy before the timeout; torn down",
    },
    "spawn_exited": {
        "managed": False,
        "detail": "the CLIO server stopped before it was ready",
    },
    "binary_not_found": {
        "managed": False,
        "detail": "the clio-agent console script could not be located on this system",
    },
    "stopped": {
        "managed": True,
        "detail": (
            "the gact server we spawned shut down gracefully (lifespan teardown ran); "
            "removed the pidfile"
        ),
    },
    "killed": {
        "managed": True,
        "detail": (
            "the gact server we spawned did not shut down gracefully (see kill_reason); "
            "killed its process tree and removed the pidfile"
        ),
    },
    "no_server": {
        "managed": False,
        "detail": "no pidfile recorded; nothing to stop",
    },
    "dead_pid": {
        "managed": False,
        "detail": "pidfile referenced a process that is no longer alive; cleaned it up",
    },
    "not_ours": {
        "managed": False,
        "detail": "recorded server was not spawned by us; left it running",
    },
    "unverifiable": {
        "managed": False,
        "detail": (
            "pidfile recorded no creation-time fingerprint; refused to kill an "
            "unverifiable PID (reuse-unsafe) and pruned the record"
        ),
    },
    "corrupt_pidfile": {
        "managed": False,
        "detail": (
            "pidfile was present but unparseable; pruned it — a managed process may "
            "have leaked and can no longer be identified from the record"
        ),
    },
}


def _serve_reason(reason: str, **extra: Any) -> dict[str, Any]:
    """Build a structured, catalog-validated reason payload.

    Args:
        reason: A key of :data:`_SERVE_REASON_DEFINITIONS`.
        **extra: Additional context fields (e.g. ``pid``, ``base_url``) merged in.

    Returns:
        The payload dict: ``{"reason", "managed", "detail", **extra}``.

    Raises:
        ValueError: If ``reason`` is not in the closed catalog.
    """
    definition = _SERVE_REASON_DEFINITIONS.get(reason)
    if definition is None:
        raise ValueError(f"Unknown serve reason: {reason}")
    return {"reason": reason, **definition, **extra}


class ServeError(RuntimeError):
    """Base class for connect-or-spawn failures, carrying a structured reason payload."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.reason = str(payload.get("reason", ""))
        said = f". Its last lines:\n{payload['output']}" if payload.get("output") else ""
        super().__init__(f"{payload.get('detail', self.reason)}{said}")


class ServerBinaryNotFound(ServeError):
    """The ``clio-agent`` console script could not be located."""


class ServerStartTimeout(ServeError):
    """A spawned server did not become healthy before the timeout (and was torn down), or
    stopped before it was ready."""


# --- last-action record (readable by Part 3 / tests) --------------------------
#
# ensure_server must return the base URL (a str) per its contract, so the structured
# outcome is stashed here in addition to being logged. Callers that want to know whether
# they attached vs spawned can read last_action() immediately after the call.
_LAST_ACTION: dict[str, Any] | None = None


def last_action() -> dict[str, Any] | None:
    """Return the structured reason payload from the most recent :func:`ensure_server`/
    :func:`stop_server` call in this process, or ``None`` if neither has run yet."""
    return _LAST_ACTION


def _record_action(payload: dict[str, Any]) -> dict[str, Any]:
    global _LAST_ACTION
    _LAST_ACTION = payload
    logger.info("serve action: %s", payload)
    return payload


# --- process helpers (portable; mirror arc.storage house style) ---------------


def server_base_url(host: str, port: int) -> str:
    """Return the canonical base URL for a gact server on ``host``/``port``."""
    return f"http://{host}:{port}"


def _detached_popen_kwargs() -> dict[str, Any]:
    """Popen kwargs that detach the server so it outlives the spawning process.

    POSIX: a new session (``setsid`` equivalent) so it is its own session/group leader and
    :func:`stop_server` can group-kill it plus every MCP child. Windows: a detached process
    in a new process group so a Ctrl-C / parent exit does not propagate to it.
    """
    if sys.platform.startswith("win"):
        flags = 0
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        return {"creationflags": flags, "close_fds": True}
    return {"start_new_session": True, "close_fds": True}


def _proc_create_time(pid: int) -> float | None:
    """Process creation time (epoch seconds) via psutil, or ``None`` if no such process.

    Used to defeat PID reuse: a recycled PID gets a different creation time, so a stale
    pidfile entry is not mistaken for our live server. psutil keeps this portable across
    Linux/macOS/Windows.
    """
    try:
        import psutil  # noqa: PLC0415

        return float(psutil.Process(pid).create_time())
    except Exception:  # noqa: BLE001 - NoSuchProcess/AccessDenied/import => "unknown"
        return None


def _pid_alive(pid: int, recorded_create_time: float | None) -> bool:
    """True if ``pid`` is alive AND (when known) its creation time matches the record."""
    try:
        import psutil  # noqa: PLC0415

        if not psutil.pid_exists(pid):
            return False
    except Exception:  # noqa: BLE001 - psutil missing => treat as conservatively alive
        return _proc_create_time(pid) is not None
    if recorded_create_time is None:
        return True
    current = _proc_create_time(pid)
    return current is not None and abs(current - recorded_create_time) < 1.0


def _server_bin() -> str:
    """Locate the ``clio-agent`` console-script binary (its ``serve`` verb runs the server).

    Prefers the binary colocated with the running interpreter (the active venv's
    ``Scripts``/``bin`` dir), then falls back to ``PATH``.

    Raises:
        ServerBinaryNotFound: If the binary is nowhere to be found.
    """
    import shutil  # noqa: PLC0415

    exe = _SERVER_BIN + (".exe" if os.name == "nt" else "")
    colocated = Path(sys.executable).parent / exe
    if colocated.exists():
        return str(colocated)
    found = shutil.which(_SERVER_BIN)
    if found:
        return found
    raise ServerBinaryNotFound(_serve_reason("binary_not_found", searched=[str(colocated), "PATH"]))


# --- pidfile (JSON, filelock-guarded, under the canonical user data dir) -------


def _pidfile_path(port: int) -> Path:
    """Return the per-port pidfile path under the canonical user data dir."""
    root = user_state_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root / f"gact-server-{port}.pid"


def _pidfile_lock(pidfile: Path) -> FileLock:
    return FileLock(str(pidfile) + ".lock")


def _write_pidfile(
    pidfile: Path,
    *,
    pid: int,
    create_time: float | None,
    host: str,
    port: int,
    spawned_by_us: bool,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Atomically record a managed server in the pidfile (filelock-guarded).

    ``extra`` is what :mod:`clio_agent.serve_lookup` finds a script's server by.
    """
    record = {
        "pid": pid,
        "create_time": create_time,
        "host": host,
        "port": port,
        "spawned_by_us": spawned_by_us,
        **(extra or {}),
    }
    with _pidfile_lock(pidfile):
        pidfile.write_text(json.dumps(record), encoding="utf-8")


def _read_pidfile(pidfile: Path) -> dict[str, Any] | None:
    """Read + parse the pidfile, or ``None`` if it is absent/garbled."""
    with _pidfile_lock(pidfile):
        try:
            raw = pidfile.read_text(encoding="utf-8")
        except OSError:
            return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def server_home(port: int) -> str | None:
    """The ``CLIO_AGENT_HOME`` of the server on ``port``: ``""`` for the default home,
    ``None`` when its process cannot be found or read.
    """
    import psutil  # noqa: PLC0415

    from clio_agent.gact.server_credentials import credential_record_path  # noqa: PLC0415

    for record_path in (credential_record_path(port), _pidfile_path(port)):
        try:
            pid = json.loads(record_path.read_text(encoding="utf-8")).get("pid")
            return psutil.Process(pid).environ().get("CLIO_AGENT_HOME", "")
        except (OSError, ValueError, AttributeError, TypeError, psutil.Error):
            continue
    return None


def launch_settings_path(port: int) -> Path:
    """The file that holds the launch settings of the server started on ``port``."""
    return user_state_dir() / f"gact-server-{port}.launch.json"


def forget_server(port: int) -> None:
    """Remove the log, lock and launch-settings files of a server that has stopped and will not come back
    on ``port`` (one started on a free port for a home of its own)."""
    pidfile = _pidfile_path(port)
    if pidfile.exists():
        return  # still recorded: its files are in use
    log = user_state_dir() / f"gact-server-{port}.log"
    for leftover in (log, launch_settings_path(port), Path(f"{pidfile}.lock")):
        with contextlib.suppress(OSError):
            leftover.unlink()


def _remove_pidfile(pidfile: Path) -> None:
    with _pidfile_lock(pidfile):
        with contextlib.suppress(OSError):
            pidfile.unlink()


# --- health probe -------------------------------------------------------------


def _probe_health(base_url: str, *, timeout_s: float = 1.0) -> bool:
    """Return True if the server answers ``/v1/health`` (any 200/503 == up).

    A refused connection / timeout / transport error means "not up" (returns False) — it
    never raises, so callers can treat the probe as a plain boolean gate.
    """
    try:
        resp = httpx.get(base_url + _HEALTH_PATH, timeout=timeout_s)
    except httpx.HTTPError:
        return False
    return resp.status_code in _HEALTHY_STATUS


# --- public API ---------------------------------------------------------------


def ensure_server(
    port: int | None = None,
    host: str = "127.0.0.1",
    *,
    timeout_s: float = 90.0,
    stop_with_last_client: bool = False,
    env: Mapping[str, str] | None = None,
    unset: Iterable[str] = (),
    launch_settings: Mapping[str, Any] | None = None,
    linger_s: float = 0.0,
    record: Mapping[str, Any] | None = None,
) -> str:
    """Connect to a running gact server on ``host``/``port``, or spawn one if none is up.

    Probes ``GET /v1/health``. If a server answers (200 or 503), **attaches** and returns
    its base URL without spawning — an external server is left entirely alone (never
    recorded as ours, so :func:`stop_server` will not touch it). Otherwise spawns
    ``clio-agent serve --port <port>`` **detached** (POSIX: new session; Windows: detached
    new process group), records it in the pidfile, and polls ``/v1/health`` until healthy
    or ``timeout_s`` elapses.

    Args:
        port: TCP port to probe/serve on; ``None`` uses the configured ``gact.port``.
        host: Bind/probe host. Defaults to ``127.0.0.1``.
        timeout_s: Max seconds to wait for a freshly spawned server to become healthy.
        stop_with_last_client: A server this call spawns stops itself when its last
            attached client leaves (a script's server); otherwise it runs until stopped.
        env: Extra environment for a server this call spawns (a script's model
            provider); never applied to a server that is already running.
        unset: Variables of this process a server this call spawns must not inherit (a
            server with a home of its own ignores the paths this process was given).
        launch_settings: Config values a server this call spawns reads above every
            ``config.yaml`` (:mod:`clio_agent.launch_settings`).
        linger_s: With ``stop_with_last_client``: seconds it stays up after that client.
        record: More fields for a spawned server's pidfile.

    Returns:
        The server base URL (``http://<host>:<port>``). Inspect :func:`last_action` for the
        structured outcome (attached vs spawned vs already-running).

    Raises:
        ServerBinaryNotFound: If ``clio-agent`` cannot be located.
        ServerStartTimeout: If a spawned server does not become healthy in time (the
            partially-started process is torn down before this is raised).
    """
    port = configured_port() if port is None else port
    base_url = server_base_url(host, port)
    pidfile = _pidfile_path(port)

    # Already up? Attach without spawning. Distinguish our prior spawn from a stranger.
    if _probe_health(base_url):
        record = _read_pidfile(pidfile)
        if (
            record is not None
            and record.get("spawned_by_us")
            and isinstance(record.get("pid"), int)
            and _pid_alive(int(record["pid"]), record.get("create_time"))
        ):
            _record_action(_serve_reason("already_running", base_url=base_url, pid=record["pid"]))
        else:
            _record_action(_serve_reason("attached_external", base_url=base_url))
        return base_url

    # A failed probe is not proof the server is down: a server WE manage can stall briefly,
    # still be starting (another script's) or be writing out what it holds before it exits
    # (its last client left). Before discarding a managed record and spawning a duplicate
    # (which would fail to bind the still-held port and orphan the original), re-probe for
    # as long as a start may take, while the pidfile points at a live process we spawned.
    stale = _read_pidfile(pidfile)
    if (
        stale is not None
        and stale.get("spawned_by_us")
        and isinstance(stale.get("pid"), int)
        and _pid_alive(int(stale["pid"]), stale.get("create_time"))
    ):
        settle_by = time.monotonic() + timeout_s
        while time.monotonic() < settle_by and _pid_alive(
            int(stale["pid"]), stale.get("create_time")
        ):
            time.sleep(_SETTLE_POLL_S)
            if _probe_health(base_url, timeout_s=2.0):
                _record_action(
                    _serve_reason("already_running", base_url=base_url, pid=stale["pid"])
                )
                return base_url
        # Gone by now, or wedged rather than slow: tear a live one down (identity verified via
        # create_time) before spawning a replacement so the new server can bind the port.
        _terminate_tree(int(stale["pid"]), record_create_time=stale.get("create_time"))

    # No healthy server and no live managed process — drop any stale pidfile before spawning.
    _remove_pidfile(pidfile)

    server_bin = _server_bin()  # raises ServerBinaryNotFound (structured) if missing
    log_path = user_state_dir() / f"gact-server-{port}.log"
    # The owner contract the desktop launcher also uses: a one-use bearer the server
    # enforces (and publishes in its owner-only credential record), plus the marker
    # that exposes the graceful shutdown route stop_server calls.
    dropped = _OWN_ENV.union(unset)
    settings_path = launch_settings_path(port)
    settings_path.unlink(missing_ok=True)  # an earlier server's on this port
    if launch_settings:
        launch_settings_file.write(settings_path, launch_settings)
    child_env = {
        **{name: value for name, value in os.environ.items() if name not in dropped},
        _AUTH_TOKEN_ENV: secrets.token_urlsafe(32),
        _SERVE_MANAGED_ENV: "1",
        **({_STOP_WITH_LAST_CLIENT_ENV: "1"} if stop_with_last_client else {}),
        **({_LINGER_ENV: f"{linger_s:g}"} if stop_with_last_client and linger_s > 0 else {}),
        **(env or {}),
        **({LAUNCH_SETTINGS_ENV: str(settings_path)} if launch_settings else {}),
    }
    log_fh = open(log_path, "ab")  # noqa: SIM115 - closed in finally after Popen
    said_before = log_path.stat().st_size  # the file keeps earlier starts
    try:
        proc = subprocess.Popen(
            [server_bin, "serve", "--host", host, "--port", str(port)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            env=child_env,
            **_detached_popen_kwargs(),
        )
    finally:
        log_fh.close()

    _write_pidfile(
        pidfile,
        pid=proc.pid,
        create_time=_proc_create_time(proc.pid),
        host=host,
        port=port,
        spawned_by_us=True,
        extra=record,
    )
    logger.info(
        "spawned gact server: %s --port %s (pid %s, log: %s)",
        server_bin,
        port,
        proc.pid,
        log_path,
    )

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _probe_health(base_url):
            _record_action(_serve_reason("spawned", base_url=base_url, pid=proc.pid))
            return base_url
        # Bail early if the process died outright (spawn crash) rather than waiting out
        # the full window on a corpse.
        if proc.poll() is not None:
            break
        time.sleep(_HEALTH_POLL_S)

    # Timed out (or crashed): tear down what we spawned; no silent fallback.
    payload = _serve_reason(
        "spawn_timeout" if proc.poll() is None else "spawn_exited",
        base_url=base_url,
        pid=proc.pid,
        timeout_s=timeout_s,
        log=str(log_path),
        output="\n".join(
            log_path.read_bytes()[said_before:].decode("utf-8", "replace").splitlines()[-15:]
        ),
    )
    _terminate_tree(proc.pid, record_create_time=None, trusted=True)
    _remove_pidfile(pidfile)
    _record_action(payload)
    raise ServerStartTimeout(payload)


def _terminate_tree(pid: int, *, record_create_time: float | None, trusted: bool = False) -> bool:
    """Terminate ``pid`` and its whole descendant tree (SIGTERM then SIGKILL).

    ``trusted=False`` (the :func:`stop_server` path, reading a persisted pidfile): the kill is
    PID-reuse-guarded by ``record_create_time`` — a recycled PID whose creation time no longer
    matches the record is left alone. ``trusted=True`` (the :func:`ensure_server` teardown path,
    where we still hold the live ``Popen`` and identity is certain): the liveness/identity gate
    is skipped, because a just-crashed leader is already dead yet its MCP children must still be
    reaped.

    On POSIX the spawned child is a session/group leader (``start_new_session``), so the whole
    process group is torn down by group id — this reaches every descendant and works **even
    after the leader itself has died**, the case a parent-tree walk (``proc.children()``) cannot
    handle. psutil is used as a belt-and-suspenders sweep, and as the primary path on Windows.

    Returns:
        True if a kill was attempted, False if the untrusted identity guard declined it.
    """
    if not trusted and not _pid_alive(pid, record_create_time):
        return False

    # POSIX: group-kill by pgid (== the spawned leader's pid). Survives leader death and reaches
    # every MCP child, so a crashed-parent teardown no longer orphans the tree.
    if not sys.platform.startswith("win"):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pid, sig)
            except (ProcessLookupError, OSError):
                break  # group already gone / not a group leader — fall through to psutil sweep
            if sig is signal.SIGTERM:
                time.sleep(1.0)

    # psutil sweep: catch any straggler not in the group (and the primary path on Windows). Safe
    # if the parent already vanished — enumeration simply yields nothing.
    try:
        import psutil  # noqa: PLC0415

        proc = psutil.Process(pid)
    except Exception:  # noqa: BLE001 - already gone (group-kill above handled it)
        return True
    try:
        children = proc.children(recursive=True)
    except Exception:  # noqa: BLE001 - process gone; nothing to enumerate
        children = []
    from clio_agent.runtime.preparation_workers import without_workers  # noqa: PLC0415

    victims = [*without_workers(children), proc]
    for victim in victims:
        with contextlib.suppress(Exception):
            victim.terminate()
    _, alive = _psutil_wait(victims, timeout=5.0)
    for victim in alive:
        with contextlib.suppress(Exception):
            victim.kill()
    return True


def _psutil_wait(procs: list[Any], *, timeout: float) -> tuple[list[Any], list[Any]]:
    """Thin wrapper over ``psutil.wait_procs`` returning ``(gone, alive)``."""
    try:
        import psutil  # noqa: PLC0415

        return psutil.wait_procs(procs, timeout=timeout)  # type: ignore[return-value]
    except Exception:  # noqa: BLE001 - psutil unavailable; treat all as still-alive
        return [], list(procs)


def _loopback_host(host: str) -> str:
    """The address to reach a server bound to ``host`` from this machine."""
    return "127.0.0.1" if host in ("", "0.0.0.0") else ("::1" if host == "::" else host)


def _tree_pids(pid: int) -> set[int]:
    """``pid`` and its live descendants (empty once it is gone)."""
    import psutil  # noqa: PLC0415

    try:
        root = psutil.Process(pid)
        return {pid, *(child.pid for child in root.children(recursive=True))}
    except psutil.Error:
        return set()


def _shutdown_token(port: int, pid: int) -> str | None:
    """The bearer the server on ``port`` (spawned as ``pid``) enforces, from its record.

    The record names the serving interpreter, which is ``pid`` itself or -- on Windows,
    where the console-script launcher execs a child interpreter -- a descendant of it.
    ``None`` when the record is absent, belongs to another process tree, or the server
    enforces no token: the graceful route cannot be used then.
    """
    from clio_agent.gact.server_credentials import credential_record_path  # noqa: PLC0415

    try:
        record = json.loads(credential_record_path(port).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("pid") not in _tree_pids(pid):
        return None
    token = record.get("bearer_token")
    return token if isinstance(token, str) and token else None


def _post_shutdown(base_url: str, token: str) -> int:
    """POST the shutdown route; returns the HTTP status (raises on transport error)."""
    # No client-side timeout: the caller waits on this request only while the server's
    # process tree makes progress, and kills a server that stops progressing.
    response = httpx.post(
        base_url + _SHUTDOWN_PATH,
        headers={"Authorization": f"Bearer {token}"},
        timeout=None,
    )
    return response.status_code


def _graceful_stop(
    pid: int,
    port: int,
    host: str,
    *,
    no_progress_s: float,
    ceiling_s: float,
) -> str | None:
    """Ask the server to shut down and wait while it progresses; ``None`` once it exited.

    Returns:
        ``None`` when the server exited on its own, else the typed reason the graceful
        stop did not complete (the caller kills the tree): ``no_credential_record``,
        ``shutdown_unreachable``, ``shutdown_refused_<status>``, ``shutdown_unanswered``,
        ``no_progress`` or ``ceiling``.
    """
    import psutil  # noqa: PLC0415

    from clio_agent.arc import daemon_progress  # noqa: PLC0415
    from clio_agent.runtime.progress import ProcessTreeWork  # noqa: PLC0415

    token = _shutdown_token(port, pid)
    if token is None:
        return "no_credential_record"
    tree = ProcessTreeWork(pid)
    base_url = server_base_url(_loopback_host(host), port)
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="clio-stop")
    request = pool.submit(_post_shutdown, base_url, token)
    pool.shutdown(wait=False)
    answered = daemon_progress.wait_while_progressing(
        daemon_progress.future_done_within(request),
        slice_s=no_progress_s,
        op_name=f"gact server shutdown request (pid {pid})",
        work=tree.sample,
        ceiling_s=ceiling_s,
    )
    if not answered.done:
        return "shutdown_unanswered"
    try:
        status = request.result()
    except httpx.HTTPError as exc:
        logger.warning("gact server shutdown request failed pid=%s error=%r", pid, exc)
        return "shutdown_unreachable"
    if status != 202:
        return f"shutdown_refused_{status}"

    try:
        server = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return None

    def exited_within(timeout: float) -> bool:
        try:
            server.wait(timeout=timeout)
        except psutil.TimeoutExpired:
            return False
        except psutil.NoSuchProcess:
            return True
        return True

    exited = daemon_progress.wait_while_progressing(
        exited_within,
        slice_s=no_progress_s,
        op_name=f"gact server shutdown (pid {pid})",
        work=tree.sample,
        ceiling_s=ceiling_s,
    )
    if exited.done:
        return None
    return exited.reason


def stop_server(
    port: int | None = None,
    host: str = "127.0.0.1",
    *,
    no_progress_s: float | None = None,
) -> dict[str, Any]:
    """Stop the gact server *we* spawned on ``port`` and clean up its pidfile. Idempotent.

    Reads the pidfile: if it is absent, references a dead process, or marks a server we did
    not spawn, this is a clean no-op that returns the corresponding structured note (and
    prunes a stale pidfile). An **attached external** server is never recorded as ours, so
    this can never stop it.

    Otherwise the stop is graceful: the server's own bearer (from its credential record)
    authenticates ``POST /v1/server/shutdown``, which runs the app's normal lifespan
    teardown -- turn drain, clio-core client release, flushes. The request and the exit
    are waited for while the server's process tree progresses (CPU or I/O), up to
    ``arc.liveness.max_wait_s`` (180 s). Only a server that stops progressing for a
    whole ``no_progress_s`` window, reaches the ceiling, or cannot be asked (no
    credential record, refused, unreachable) is killed -- reported as ``killed`` with
    its ``kill_reason`` and logged as a warning, never silently.

    Args:
        port: Port whose recorded server should be stopped; ``None`` uses ``gact.port``.
        host: Host the server was bound to (the shutdown request goes to its loopback).
        no_progress_s: The no-progress window; defaults to
            ``arc.liveness.stop_no_progress_s`` (15 s).

    Returns:
        A structured note payload (see :data:`_SERVE_REASON_DEFINITIONS`): ``stopped``,
        ``killed``, ``no_server``, ``corrupt_pidfile``, ``dead_pid``, ``unverifiable``, or
        ``not_ours``.
    """
    port = configured_port() if port is None else port
    pidfile = _pidfile_path(port)
    record = _read_pidfile(pidfile)

    if record is None:
        # Distinguish a genuinely absent pidfile from a present-but-corrupt one: a torn
        # record for a server we spawned may mean we leaked a managed process we can no
        # longer identify, so it must NOT be reported as a clean no-op.
        if pidfile.exists():
            _remove_pidfile(pidfile)
            return _record_action(_serve_reason("corrupt_pidfile"))
        return _record_action(_serve_reason("no_server"))

    if not record.get("spawned_by_us"):
        return _record_action(_serve_reason("not_ours", pid=record.get("pid")))

    pid = record.get("pid")
    if not isinstance(pid, int):
        _remove_pidfile(pidfile)
        return _record_action(_serve_reason("no_server"))

    create_time = record.get("create_time")
    if create_time is None:
        # No creation-time fingerprint was recorded, so we cannot prove this PID is still our
        # server rather than an unrelated process that reused it. A wrong kill is worse than a
        # leaked server: refuse, and prune the unusable record.
        _remove_pidfile(pidfile)
        return _record_action(_serve_reason("unverifiable", pid=pid))
    if not _pid_alive(pid, create_time):
        _remove_pidfile(pidfile)
        return _record_action(_serve_reason("dead_pid", pid=pid))

    from clio_agent.arc import daemon_progress, runtime_stop  # noqa: PLC0415

    window = no_progress_s if no_progress_s is not None else runtime_stop.stop_no_progress_s()
    kill_reason = _graceful_stop(
        pid,
        port,
        str(record.get("host") or host),
        no_progress_s=window,
        ceiling_s=daemon_progress.max_wait_s(),
    )
    if kill_reason is None:
        _remove_pidfile(pidfile)
        return _record_action(_serve_reason("stopped", pid=pid))

    logger.warning(
        "gact server pid=%s port=%s did not shut down gracefully (kill_reason=%s); "
        "killing its process tree",
        pid,
        port,
        kill_reason,
    )
    _terminate_tree(pid, record_create_time=create_time)
    _remove_pidfile(pidfile)
    return _record_action(_serve_reason("killed", pid=pid, kill_reason=kill_reason))
