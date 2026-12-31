"""Supervisor for an ephemeral, scratch-isolated remote CLIO GACT service.

Security invariants:
- Points ``CLIO_VAULT_DIR`` at the site token vault (default
  ``~/.config/clio/vault``) — no bootstrap token, no issuer stream, and no SSH
  socket forwarding.
- Keeps every ephemeral runtime directory (``CLIO_AGENT_HOME``,
  ``CLIO_RUNTIME_STATE_DIR``, ``XDG_CONFIG_HOME``, ``CODEX_HOME``,
  ``CLAUDE_CONFIG_DIR``, ``TMPDIR``) in a node-local ``0700`` scratch directory
  and ``XDG_RUNTIME_DIR`` / ``GH_CONFIG_DIR`` in ``0700`` tmpfs when available.
- Reads the per-deployment ``CLIO_GACT_BEARER_TOKEN`` exclusively from a
  ``0600`` token file (never ``argv``) and strips ambient provider secrets.
- Wipes ephemeral runtime directories and tears down the child process on
  ``SIGTERM``, ``SIGINT``, child exit, or ``max_lifetime`` expiry.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

READY_FILE = "clio-agent-ready.json"
STOP_FILE = "clio-agent-stop.json"
PID_FILE = "clio-agent-supervisor.pid"
LOG_FILE = "clio-agent.log"


def _harden_process() -> None:
    try:
        import resource  # noqa: PLC0415

        setrlimit = getattr(resource, "setrlimit", None)
        rlimit_core = getattr(resource, "RLIMIT_CORE", None)
        if setrlimit is not None and rlimit_core is not None:
            setrlimit(rlimit_core, (0, 0))
    except (ImportError, OSError, ValueError):
        pass
    try:
        import ctypes  # noqa: PLC0415

        libc = ctypes.CDLL(None, use_errno=True)
        # Linux PR_SET_DUMPABLE = 4 -> 0
        libc.prctl(4, 0, 0, 0, 0)
    except Exception:  # noqa: BLE001
        pass


def _linux_mount_fstype(path: Path) -> str | None:
    """Return the mounted filesystem type covering ``path`` on Linux."""
    try:
        resolved = str(path.resolve())
        best_mount = ""
        best_fs: str | None = None
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount_point = parts[1].replace("\\040", " ")
                fstype = parts[2]
                if resolved == mount_point or (
                    mount_point == "/" or resolved.startswith(mount_point.rstrip("/") + "/")
                ):
                    if len(mount_point) > len(best_mount):
                        best_mount = mount_point
                        best_fs = fstype
        return best_fs
    except OSError:
        return None


def _create_ephemeral_tmpfs_root() -> Path | None:
    """Create a ``0700`` RAM-only directory for ``XDG_RUNTIME_DIR`` when tmpfs is available."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    tag = f"clio-remote-rt-{uid}-{os.getpid()}-{secrets.token_hex(6)}"
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    candidates: list[Path] = []
    if xdg:
        candidates.append(Path(xdg))
    for fixed in (Path("/run/lock"), Path("/dev/shm")):
        if fixed.is_dir() and fixed not in candidates:
            candidates.append(fixed)
    for base in candidates:
        try:
            if not base.is_dir() or base.is_symlink():
                continue
            fstype = _linux_mount_fstype(base)
            if fstype is not None and fstype not in {"tmpfs", "ramfs"}:
                continue
            root = base / tag
            root.mkdir(mode=0o700, parents=False, exist_ok=False)
            os.chmod(root, 0o700)
            return root
        except OSError:
            continue
    return None


def _create_ephemeral_scratch_root(fallback: Path | None) -> Path:
    """Create a node-local ``0700`` scratch directory for non-secret runtime state."""
    uid = os.getuid() if hasattr(os, "getuid") else 0
    tag = f"clio-remote-{uid}-{os.getpid()}-{secrets.token_hex(6)}"
    candidates: list[Path] = []
    for env_key in ("SLURM_TMPDIR", "PBS_TMPDIR", "TMPDIR"):
        raw = os.environ.get(env_key, "").strip()
        if raw and not raw.startswith("/dev/shm"):
            candidates.append(Path(raw))
    candidates.append(Path("/tmp"))
    for base in candidates:
        try:
            if not base.is_dir() or base.is_symlink():
                continue
            root = base / tag
            root.mkdir(mode=0o700, parents=False, exist_ok=False)
            os.chmod(root, 0o700)
            return root
        except OSError:
            continue
    if fallback is not None:
        return fallback
    raise RuntimeError("Unable to create an ephemeral node-local scratch directory")


def _pick_free_port(requested: int) -> int:
    if requested > 0:
        return requested
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _read_bearer_token(bearer_token_file: str, authorization_file: str) -> str | None:
    """Read the per-deployment GACT bearer token from a 0600 file or env (never argv)."""
    staged = bearer_token_file.strip()
    if staged:
        src = Path(staged)
        if src.is_file():
            try:
                os.chmod(src, 0o600)
            except OSError:
                pass
            token = src.read_text(encoding="utf-8").strip()
            auth_path = Path(authorization_file.strip()) if authorization_file.strip() else None
            try:
                if auth_path is None or src.resolve() != auth_path.resolve():
                    src.unlink(missing_ok=True)
            except OSError:
                pass
            if token:
                return token
    auth = authorization_file.strip()
    if auth:
        src = Path(auth)
        if src.is_file():
            token = src.read_text(encoding="utf-8").strip()
            if token:
                return token
    return os.environ.get("CLIO_GACT_BEARER_TOKEN", "").strip() or None


def _init_reporter(args: argparse.Namespace, *, host: str, port: int) -> Any | None:
    if not (args.descriptor and args.service_instance_id and args.authorization_file):
        return None
    if not os.environ.get("JARVIS_SERVICE_RUNTIME_PATH"):
        return None
    from jarvis_cd.service_runtime import (  # type: ignore[import-not-found]  # noqa: PLC0415
        DatasetDescriptor,
        ServiceProtocol,
        ServiceRuntimeAuthority,
        ServiceRuntimeReporter,
    )

    descriptor = DatasetDescriptor.from_json(Path(args.descriptor).read_text(encoding="utf-8"))
    token = Path(args.authorization_file).read_text(encoding="ascii").strip()
    authority = ServiceRuntimeAuthority(scheme="bearer", token=token)
    reporter = ServiceRuntimeReporter.from_environment(
        service_instance_id=args.service_instance_id,
        host=host,
        port=port,
        protocol=ServiceProtocol.HTTP,
        dataset_descriptor=descriptor,
        authority=authority,
    )
    reporter.health_path = "/v1/health"
    return reporter


def _report_lifecycle(reporter: Any | None, name: str, message: str | None = None) -> None:
    if reporter is None:
        return
    try:
        from jarvis_cd.service_runtime import (  # type: ignore[import-not-found]  # noqa: PLC0415
            ServiceLifecycle,
        )

        lifecycle = getattr(ServiceLifecycle, name)
        reporter.report(lifecycle, message=message)
    except Exception:  # noqa: BLE001
        pass


def _probe_health(port: int, bearer_token: str | None) -> bool:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/health", method="GET")
    if bearer_token:
        req.add_header("Authorization", f"Bearer {bearer_token}")
    try:
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return int(resp.status) == 200
    except (OSError, urllib.error.URLError):
        return False


def _stop_proc(proc: subprocess.Popen[Any] | None, grace_s: float) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    deadline = time.monotonic() + max(1.0, grace_s)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    try:
        proc.kill()
        proc.wait(timeout=3.0)
    except (OSError, subprocess.SubprocessError):
        pass


def main() -> int:
    _harden_process()
    parser = argparse.ArgumentParser(description="Ephemeral remote CLIO GACT supervisor")
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--clio-python", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--vault-dir", default="")
    parser.add_argument("--bearer-token-file", default="")
    parser.add_argument("--workspace-dir", default="")
    parser.add_argument("--start-timeout", type=int, default=300)
    parser.add_argument("--grace", type=int, default=15)
    parser.add_argument("--max-lifetime", type=int, default=0)
    parser.add_argument("--descriptor", default="")
    parser.add_argument("--service-instance-id", default="")
    parser.add_argument("--authorization-file", default="")
    args = parser.parse_args()

    state_dir = Path(args.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / PID_FILE).write_text(f"{os.getpid()}\n", encoding="ascii")

    stop_requested = False

    def _on_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    tmpfs_root: Path | None = None
    scratch_root: Path | None = None
    gact_proc: subprocess.Popen[bytes] | None = None
    log_fh: Any | None = None
    reporter: Any | None = None
    cause: dict[str, Any] = {"code": "stopped", "message": "clean shutdown"}

    try:
        tmpfs_root = _create_ephemeral_tmpfs_root()
        scratch_root = _create_ephemeral_scratch_root(tmpfs_root)
        runtime_base = tmpfs_root if tmpfs_root is not None else scratch_root
        for sub in ("xdg-runtime", "gh"):
            d = runtime_base / sub
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(d, 0o700)
        for sub in (
            "clio-home",
            "runtime-state",
            "xdg-config",
            "xdg-data",
            "xdg-cache",
            "codex",
            "claude",
            "tmp",
        ):
            d = scratch_root / sub
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(d, 0o700)

        vault_dir = (
            args.vault_dir.strip()
            or os.environ.get("CLIO_VAULT_DIR", "").strip()
            or str(Path.home() / ".config" / "clio" / "vault")
        )
        bearer_token = _read_bearer_token(args.bearer_token_file, args.authorization_file)
        port = _pick_free_port(args.port)
        host = socket.gethostname()
        reporter = _init_reporter(args, host=host, port=port)
        if args.authorization_file:
            # Read for the last time: the agent this starts must not find its server's token.
            Path(args.authorization_file).unlink(missing_ok=True)
        _report_lifecycle(reporter, "STARTING", message=f"starting clio-agent on {host}:{port}")

        env = dict(os.environ)
        # Ensure user-local CLIs (claude, codex, gh, uv) are discoverable on compute nodes.
        local_bin = os.path.expanduser("~/.local/bin")
        if os.path.isdir(local_bin):
            current_path = env.get("PATH", "")
            path_parts = current_path.split(os.pathsep) if current_path else []
            if local_bin not in path_parts:
                env["PATH"] = (
                    f"{local_bin}{os.pathsep}{current_path}" if current_path else local_bin
                )
        # Keep CLIO runtime state ephemeral on node-local scratch while reading
        # delegated credentials strictly from the site token vault (CLIO_VAULT_DIR).
        allowed_roots = [str(scratch_root / "clio-home"), str(scratch_root / "tmp")]
        workspace_root = args.workspace_dir.strip()
        if workspace_root and workspace_root not in allowed_roots:
            allowed_roots.append(workspace_root)
        env.update(
            {
                "PYTHONUNBUFFERED": "1",
                "CLIO_VAULT_DIR": str(vault_dir),
                "CLIO_AGENT_HOME": str(scratch_root / "clio-home"),
                "CLIO_RUNTIME_STATE_DIR": str(scratch_root / "runtime-state"),
                "CLIO_ALLOWED_ROOTS": os.pathsep.join(allowed_roots),
                "XDG_RUNTIME_DIR": str(runtime_base / "xdg-runtime"),
                "XDG_CONFIG_HOME": str(scratch_root / "xdg-config"),
                "XDG_DATA_HOME": str(scratch_root / "xdg-data"),
                "XDG_CACHE_HOME": str(scratch_root / "xdg-cache"),
                "CODEX_HOME": str(scratch_root / "codex"),
                "CLAUDE_CONFIG_DIR": str(scratch_root / "claude"),
                "GH_CONFIG_DIR": str(runtime_base / "gh"),
                "TMPDIR": str(scratch_root / "tmp"),
                "CLIO_NO_BROWSER": "1",
                "CLIO_BROWSER_PREPARE_AT_START": "0",
                "CLIO_GACT_LOOPBACK_REQUIRES_TOKEN": "1" if bearer_token else "0",
            }
        )
        # Strip ambient provider secrets so only the site token vault authorizes remote calls.
        for key in (
            "GH_TOKEN",
            "GITHUB_TOKEN",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "CLAUDE_CODE_OAUTH_TOKEN",
            "OPENROUTER_API_KEY",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
        ):
            env.pop(key, None)
        if bearer_token:
            env["CLIO_GACT_BEARER_TOKEN"] = bearer_token

        cwd = str(scratch_root / "clio-home")
        log_fh = (state_dir / LOG_FILE).open("wb")
        bind_host = "0.0.0.0" if bearer_token else "127.0.0.1"
        cmd = [
            args.clio_python,
            "-u",
            "-m",
            "clio_agent.ui.cli",
            "serve",
            "--host",
            bind_host,
            "--port",
            str(port),
        ]
        gact_proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
        )

        deadline = time.monotonic() + max(10, args.start_timeout)
        ready = False
        while time.monotonic() < deadline and not stop_requested:
            if gact_proc.poll() is not None:
                raise RuntimeError(
                    f"gact_exited_early: clio-agent serve exited with code {gact_proc.returncode}"
                )
            if _probe_health(port, bearer_token):
                ready = True
                break
            time.sleep(0.3)

        if not ready:
            raise RuntimeError(
                f"gact_start_timeout: /v1/health did not respond on 127.0.0.1:{port}"
            )

        _write_json_atomic(
            state_dir / READY_FILE,
            {
                "host": host,
                "port": port,
                "pid": gact_proc.pid,
                "supervisor_pid": os.getpid(),
                "vault_dir": str(vault_dir),
                "ready_at": time.time(),
            },
        )
        _report_lifecycle(reporter, "READY", message=f"http://{host}:{port}/v1/health")
        print(f"clio-agent ready host={host} port={port}", flush=True)

        lifetime_end = (
            time.monotonic() + float(args.max_lifetime) if args.max_lifetime > 0 else None
        )
        while not stop_requested:
            if gact_proc.poll() is not None:
                cause = {
                    "code": "gact_exited",
                    "message": f"clio-agent serve exited with code {gact_proc.returncode}",
                }
                break
            if lifetime_end is not None and time.monotonic() >= lifetime_end:
                cause = {"code": "max_lifetime", "message": "max_lifetime reached"}
                break
            time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        cause = {"code": "supervisor_error", "message": str(exc)}
        _report_lifecycle(reporter, "FAILED", message=str(exc))
    finally:
        _report_lifecycle(reporter, "STOPPING", message=cause.get("message"))
        _stop_proc(gact_proc, grace_s=float(args.grace))
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass
        if tmpfs_root is not None:
            shutil.rmtree(tmpfs_root, ignore_errors=True)
        if scratch_root is not None and scratch_root != tmpfs_root:
            shutil.rmtree(scratch_root, ignore_errors=True)
        _write_json_atomic(
            state_dir / STOP_FILE,
            {"schema": "clio.service-stop.v1", "cause": cause, "stopped_at": time.time()},
        )
        _report_lifecycle(reporter, "STOPPED", message=cause.get("message"))
        (state_dir / PID_FILE).unlink(missing_ok=True)

    return 0 if cause.get("code") in {"stopped", "max_lifetime"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
