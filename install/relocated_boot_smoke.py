#!/usr/bin/env python3
"""Boot-test a relocated bundled GACT runtime in isolation and shut it down cleanly.

``install/build-gact-runtime.ps1`` previously launched ``clio_agent.gact`` in the
builder's default home/port and ended it with ``Stop-Process -Force``. That hard kill
bypassed GACT's lifespan teardown, leaving owned ``clio-core`` daemons,
``runtime_log_pump`` helpers, credential records, locks, and locked files in the
relocated tree behind.

This driver runs the relocated server in a private home and runtime state directory
with reserved loopback ports, stops it through CLIO's existing managed shutdown
route (``CLIO_SERVE_MANAGED=1`` + ``POST /v1/server/shutdown``), and on failed,
early-exit, or timed-out boots cleans up only this run's owned server tree,
``clio-core`` daemon, and credential record without masking the original error or
touching unrelated daemons, clients, or data.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import secrets
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

_CORE_PORT_FLOOR = 20_000
_CORE_PORT_CEILING = 32_000
_CORE_PORT_SPAN = 6
_HTTP_PORT_FLOOR = 24_000
_HTTP_PORT_CEILING = 44_000
_CREATE_TIME_TOLERANCE_S = 1.0
_POST_EXIT_SETTLE_S = 10.0

_ISOLATED_UNSET_KEYS = (
    "CLIO_USER_DIR",
    "CLIO_HOST_STATE_DIR",
    "CLIO_SERVER_CONF",
    "CLIO_ARC_STORE_CONFIG",
    "CLIO_DESKTOP_MANAGED",
    "CLIO_AGENT_CONFIG_DIR",
    "CLIO_AGENT_DATA_DIR",
    "CLIO_AGENT_STATE_DIR",
    "CLIO_AGENT_CACHE_DIR",
    "CLIO_KIT_DATA_DIR",
    "CLIO_KIT_CACHE_DIR",
    "CLIO_LM_PROVIDER",
    "CLIO_GACT_URL",
)


def _free_core_port_block() -> int:
    """Reserve five adjacent free ports below ephemeral ranges for isolated clio-core."""
    choices = _CORE_PORT_CEILING - _CORE_PORT_FLOOR - _CORE_PORT_SPAN + 1
    for _ in range(400):
        base = _CORE_PORT_FLOOR + secrets.randbelow(choices)
        with ExitStack() as probes:
            try:
                for offset in range(_CORE_PORT_SPAN):
                    probe = probes.enter_context(socket.socket())
                    if sys.platform == "win32":
                        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                    probe.bind(("0.0.0.0", base + offset))  # noqa: S104 - temporary bind probe
            except OSError:
                continue
            return base
    raise RuntimeError("no free five-port block below ephemeral range for isolated boot smoke")


def _free_loopback_port(*, exclude_start: int, exclude_end: int) -> int:
    """Reserve a free loopback TCP port outside ``[exclude_start, exclude_end)``."""
    choices = _HTTP_PORT_CEILING - _HTTP_PORT_FLOOR
    for _ in range(400):
        port = _HTTP_PORT_FLOOR + secrets.randbelow(choices)
        if exclude_start <= port < exclude_end:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            if sys.platform == "win32":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError("no free loopback port for isolated relocated boot smoke")


def _port_accepts_loopback(port: int) -> bool:
    """Return True if a loopback listener currently accepts TCP connections on ``port``."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def _relocated_python(runtime_dir: Path) -> Path:
    """Locate the Python interpreter inside a relocated bundled runtime."""
    candidates = (
        runtime_dir / "python" / "python.exe",
        runtime_dir / "python" / "bin" / "python3",
        runtime_dir / "python" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"relocated python interpreter not found under {runtime_dir}")


def _apply_isolated_env(
    *,
    boot_home: Path,
    runtime_state_dir: Path,
    core_port: int,
    token: str,
) -> dict[str, str]:
    """Configure this driver and child server to run in strict home/state/port isolation."""
    for key in _ISOLATED_UNSET_KEYS:
        os.environ.pop(key, None)
    os.environ["CLIO_AGENT_HOME"] = str(boot_home)
    os.environ["CLIO_RUNTIME_STATE_DIR"] = str(runtime_state_dir)
    os.environ["CLIO_CORE_PORT"] = str(core_port)
    os.environ["CLIO_ARC_CTE_FILE_CAPACITY"] = "64MB"
    os.environ["CLIO_ARC_CTE_RAM_CAPACITY"] = "64MB"
    os.environ["CLIO_SERVE_MANAGED"] = "1"
    os.environ["CLIO_AUTH_TOKEN"] = token
    return os.environ.copy()


def _proc_create_time(pid: int) -> float | None:
    """Capture process creation time to defeat PID reuse, or ``None`` if gone."""
    import psutil

    try:
        return float(psutil.Process(pid).create_time())
    except psutil.Error:
        return None


def _pid_matches_and_alive(pid: int, recorded_create_time: float | None) -> bool:
    """True only when ``recorded_create_time`` is known and ``pid`` matches it."""
    if recorded_create_time is None:
        return False
    import psutil

    try:
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        return abs(float(proc.create_time()) - recorded_create_time) <= _CREATE_TIME_TOLERANCE_S
    except psutil.Error:
        return False


def _stop_owned_popen_handle(proc: subprocess.Popen[bytes], *, reason: str) -> list[str]:
    """Terminate only the still-owned Popen OS handle without any numeric-PID lookup."""
    if proc.poll() is not None:
        return []
    forced = False
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        forced = True
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5.0)
    return [f"fallback_root_handle_only(pid={proc.pid},forced_kill={forced},reason={reason})"]


def _terminate_verified_tree(
    proc: subprocess.Popen[bytes],
    recorded_create_time: float | None,
) -> list[str]:
    """Terminate the spawned server and verified descendants; fail closed without create_time."""
    if proc.poll() is not None:
        return []
    if recorded_create_time is None:
        return _stop_owned_popen_handle(proc, reason="missing_create_time")

    import psutil

    try:
        root = psutil.Process(proc.pid)
        if abs(float(root.create_time()) - recorded_create_time) > _CREATE_TIME_TOLERANCE_S:
            return _stop_owned_popen_handle(proc, reason="create_time_mismatch")
        verified_children = []
        for child in root.children(recursive=True):
            try:
                if float(child.create_time()) >= recorded_create_time - _CREATE_TIME_TOLERANCE_S:
                    verified_children.append(child)
            except psutil.Error:
                continue
    except psutil.Error:
        return _stop_owned_popen_handle(proc, reason="psutil_lookup_failed")

    victims = [*verified_children, root]
    for victim in victims:
        with contextlib.suppress(psutil.Error):
            victim.terminate()
    _, alive = psutil.wait_procs(victims, timeout=5.0)
    forced_pids: list[int] = []
    for victim in alive:
        forced_pids.append(victim.pid)
        with contextlib.suppress(psutil.Error):
            victim.kill()
    if alive:
        psutil.wait_procs(alive, timeout=5.0)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5.0)
    return [
        f"fallback_tree_terminated(pid={proc.pid},"
        f"children={len(verified_children)},forced_kill_pids={forced_pids})"
    ]


def _request_managed_shutdown(port: int, token: str) -> tuple[int | None, str | None]:
    """Call GACT's authenticated ``/v1/server/shutdown`` route; return ``(status, error)``."""
    import httpx

    url = f"http://127.0.0.1:{port}/v1/server/shutdown"
    try:
        with httpx.Client(timeout=15.0, trust_env=False) as client:
            resp = client.post(url, headers={"Authorization": f"Bearer {token}"})
        return resp.status_code, None
    except httpx.HTTPError as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _cleanup_owned_runtime_state(
    *,
    boot_home: Path,
    runtime_state_dir: Path,
    http_port: int,
    server_pid: int,
) -> list[str]:
    """Use CLIO's existing ownership-guarded cleanup for any state left by a failed boot."""
    from clio_agent.arc import clio_core_config, runtime_ownership, runtime_stop
    from clio_agent.gact.server_credentials import remove_server_credentials

    notes: list[str] = []
    owned_pid = runtime_ownership.owned_daemon_pid()
    if owned_pid is not None:
        cte_cfg = clio_core_config._resolve_config_path(os.environ)
        cfg_in_boot_home = False
        with contextlib.suppress(OSError, ValueError):
            cfg_in_boot_home = cte_cfg.resolve().is_relative_to(boot_home.resolve())
        if cte_cfg.is_file() and cfg_in_boot_home:
            stopped = runtime_stop.cleanup_runtime_after_client_crash(
                config_path=str(cte_cfg),
                wait_timeout_seconds=5.0,
            )
            notes.append(f"fallback_core_cleanup=crash_stop(stopped={stopped},pid={owned_pid})")
        else:
            # Never invoke clio_run stop without an explicit private CLIO_SERVER_CONF:
            # kill_daemon_pidfile targets only our isolated pidfile PID (create_time-guarded).
            runtime_stop.kill_daemon_pidfile()
            notes.append(f"fallback_core_cleanup=pidfile_kill(pid={owned_pid})")

    removed_cred = remove_server_credentials(
        http_port,
        pid=server_pid,
        state_dir=runtime_state_dir,
    )
    if removed_cred:
        notes.append(f"fallback_credentials_removed=port:{http_port}")
    return notes


def _norm_path(value: str) -> str:
    return os.path.normcase(os.path.realpath(value))


def _find_owned_stragglers(*, runtime_dir: Path, state_dir: Path) -> list[str]:
    """Find live processes (other than this driver) still anchored in ``runtime_dir`` or ``state_dir``."""
    import psutil

    self_pid = os.getpid()
    prefixes = (
        _norm_path(str(runtime_dir)) + os.sep,
        _norm_path(str(state_dir)) + os.sep,
    )
    raw_markers = (
        os.path.normcase(str(runtime_dir)),
        os.path.normcase(str(state_dir)),
        _norm_path(str(runtime_dir)),
        _norm_path(str(state_dir)),
    )
    stragglers: list[str] = []
    for proc in psutil.process_iter(["pid", "name"]):
        if proc.pid == self_pid:
            continue
        try:
            exe = proc.exe() or ""
            cmdline = proc.cmdline() or []
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
        exe_norm = _norm_path(exe) if exe else ""
        matched = any(exe_norm.startswith(prefix) for prefix in prefixes)
        if not matched:
            joined = os.path.normcase(" ".join(cmdline))
            matched = any(marker and marker in joined for marker in raw_markers)
        if matched:
            stragglers.append(f"pid={proc.pid} name={proc.info.get('name')} cmd={cmdline!r}")
    return stragglers


def _verify_owned_resources_retired(
    *,
    runtime_dir: Path,
    state_dir: Path,
    runtime_state_dir: Path,
    http_port: int,
    core_port: int,
    proc: subprocess.Popen[bytes],
    server_pid: int,
    server_create_time: float | None,
) -> list[str]:
    """Wait briefly for EOF-driven helpers (e.g. runtime_log_pump) and assert zero leftovers."""
    from clio_agent.arc import runtime_ownership
    from clio_agent.gact.server_credentials import credential_record_path

    deadline = time.monotonic() + _POST_EXIT_SETTLE_S
    errors: list[str] = []
    while True:
        errors = []
        if proc.poll() is None or _pid_matches_and_alive(server_pid, server_create_time):
            errors.append(f"boot server pid={server_pid} still alive")
        owned_core = runtime_ownership.owned_daemon_pid()
        if owned_core is not None:
            errors.append(f"owned clio-core daemon pid={owned_core} still alive")
        stragglers = _find_owned_stragglers(runtime_dir=runtime_dir, state_dir=state_dir)
        if stragglers:
            errors.append("stranded owned processes: " + "; ".join(stragglers))
        cred_path = credential_record_path(http_port, state_dir=runtime_state_dir)
        if cred_path.exists():
            errors.append(f"credential record still present: {cred_path}")
        if _port_accepts_loopback(http_port):
            errors.append(f"reserved HTTP port {http_port} still accepting connections")
        if _port_accepts_loopback(core_port):
            errors.append(f"reserved clio-core port {core_port} still accepting connections")
        if not errors or time.monotonic() >= deadline:
            return errors
        time.sleep(0.25)


def _dump_log_tail(log_path: Path, *, max_lines: int = 80) -> None:
    """Print the tail of the boot server log to stderr for diagnostics."""
    if not log_path.is_file():
        print(f"[build-gact-runtime] no boot server log at {log_path}", file=sys.stderr)
        return
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"[build-gact-runtime] --- {log_path} (tail) ---", file=sys.stderr)
    for line in lines[-max_lines:]:
        print(line, file=sys.stderr)


def run_boot_smoke(
    *,
    runtime_dir: Path,
    state_dir: Path,
    budget_s: int,
    shutdown_timeout_s: float,
) -> int:
    """Run the isolated relocated boot gate and verify complete teardown."""
    runtime_dir = runtime_dir.resolve()
    state_dir = state_dir.resolve()
    if state_dir.exists() and any(state_dir.iterdir()):
        raise RuntimeError(
            f"build-gact-runtime: --state-dir must be fresh and empty, refusing populated {state_dir}"
        )
    state_dir.mkdir(parents=True, exist_ok=True)
    boot_home = state_dir / "home"
    runtime_state_dir = state_dir / "runtime-state"
    boot_home.mkdir(exist_ok=False)
    runtime_state_dir.mkdir(exist_ok=False)

    reloc_py = _relocated_python(runtime_dir)
    core_port = _free_core_port_block()
    http_port = _free_loopback_port(
        exclude_start=core_port,
        exclude_end=core_port + _CORE_PORT_SPAN,
    )
    token = secrets.token_hex(32)
    child_env = _apply_isolated_env(
        boot_home=boot_home,
        runtime_state_dir=runtime_state_dir,
        core_port=core_port,
        token=token,
    )

    import httpx

    log_path = state_dir / "boot-server.log"
    print(
        f"[build-gact-runtime] sanity (relocated boot): /v1/capabilities on :{http_port} "
        f"(isolated core :{core_port}, state {runtime_state_dir})",
        flush=True,
    )
    cmd = [
        str(reloc_py),
        "-I",
        "-B",
        "-m",
        "clio_agent.gact",
        "--no-agent",
        "--host",
        "127.0.0.1",
        "--port",
        str(http_port),
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    boot_ok = False
    boot_elapsed = 0.0
    primary_error: str | None = None
    cleanup_errors: list[str] = []
    cleanup_notes: list[str] = []
    server_pid: int | None = None
    server_create_time: float | None = None

    with log_path.open("wb") as log_fh:
        proc = subprocess.Popen(  # noqa: S603 - relocated runtime interpreter
            cmd,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
        )
        server_pid = proc.pid
        server_create_time = _proc_create_time(server_pid)
        started = time.monotonic()
        try:
            with httpx.Client(timeout=2.0, trust_env=False) as client:
                while (time.monotonic() - started) < budget_s and proc.poll() is None:
                    try:
                        resp = client.get(f"http://127.0.0.1:{http_port}/v1/capabilities")
                        if resp.status_code == 200:
                            boot_ok = True
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.5)
            boot_elapsed = time.monotonic() - started
            if not boot_ok:
                rc = proc.poll()
                if rc is not None:
                    primary_error = (
                        f"build-gact-runtime: relocated runtime exited with code {rc} "
                        "before serving /v1/capabilities"
                    )
                else:
                    primary_error = (
                        "build-gact-runtime: relocated runtime failed to serve "
                        f"/v1/capabilities within {budget_s} seconds"
                    )
        finally:
            if proc.poll() is None:
                status_code, req_err = _request_managed_shutdown(http_port, token)
                if status_code == 202:
                    try:
                        rc = proc.wait(timeout=shutdown_timeout_s)
                        if boot_ok and rc != 0:
                            cleanup_errors.append(
                                f"managed shutdown returned non-zero exit code {rc}"
                            )
                    except subprocess.TimeoutExpired:
                        cleanup_errors.append(
                            f"managed shutdown timed out after {shutdown_timeout_s:.1f}s "
                            f"(pid={server_pid})"
                        )
                elif boot_ok:
                    cleanup_errors.append(
                        f"managed shutdown route failed (status={status_code}, error={req_err})"
                    )
                else:
                    cleanup_notes.append(
                        f"shutdown_route_unavailable(status={status_code},error={req_err})"
                    )

            if proc.poll() is None:
                cleanup_notes.extend(_terminate_verified_tree(proc, server_create_time))

            try:
                cleanup_notes.extend(
                    _cleanup_owned_runtime_state(
                        boot_home=boot_home,
                        runtime_state_dir=runtime_state_dir,
                        http_port=http_port,
                        server_pid=server_pid,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - report cleanup failure without masking primary
                cleanup_errors.append(f"owned runtime cleanup failed: {type(exc).__name__}: {exc}")

            if boot_ok and cleanup_notes:
                cleanup_errors.append(
                    "normal managed shutdown required fallback cleanup: " + ", ".join(cleanup_notes)
                )

            leftover_errors = _verify_owned_resources_retired(
                runtime_dir=runtime_dir,
                state_dir=state_dir,
                runtime_state_dir=runtime_state_dir,
                http_port=http_port,
                core_port=core_port,
                proc=proc,
                server_pid=server_pid,
                server_create_time=server_create_time,
            )
            cleanup_errors.extend(leftover_errors)

    if primary_error is not None:
        _dump_log_tail(log_path)
        if cleanup_notes:
            print(
                "[build-gact-runtime] failed-boot cleanup notes: " + ", ".join(cleanup_notes),
                file=sys.stderr,
            )
        if cleanup_errors:
            print(
                "[build-gact-runtime] failed-boot cleanup errors: " + "; ".join(cleanup_errors),
                file=sys.stderr,
            )
        print(primary_error, file=sys.stderr)
        return 1

    if cleanup_notes:
        print(
            "[build-gact-runtime] cleanup fallback notes: " + ", ".join(cleanup_notes),
            file=sys.stderr,
        )

    if cleanup_errors:
        _dump_log_tail(log_path)
        print(
            "build-gact-runtime: relocated boot cleanup failed: " + "; ".join(cleanup_errors),
            file=sys.stderr,
        )
        return 1

    print(
        f"[build-gact-runtime] relocated cold boot ready in {boot_elapsed:.2f}s "
        "(managed shutdown exit=0, owned runtime clean)",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the relocated boot smoke."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True, help="Relocated runtime directory")
    parser.add_argument(
        "--state-dir",
        type=Path,
        required=True,
        help="Private state directory for this boot smoke run",
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=300,
        help="Boot readiness budget in seconds (default: 300)",
    )
    parser.add_argument(
        "--shutdown-timeout",
        type=float,
        default=60.0,
        help="Graceful managed shutdown wait timeout in seconds (default: 60)",
    )
    args = parser.parse_args(argv)
    return run_boot_smoke(
        runtime_dir=args.runtime,
        state_dir=args.state_dir,
        budget_s=args.budget,
        shutdown_timeout_s=args.shutdown_timeout,
    )


if __name__ == "__main__":
    raise SystemExit(main())
