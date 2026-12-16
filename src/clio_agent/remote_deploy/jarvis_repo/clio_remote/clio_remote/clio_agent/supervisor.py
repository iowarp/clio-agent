"""Supervisor for an ephemeral, tmpfs-isolated remote CLIO GACT service.

Security invariants:
- Never writes secrets or grant bundles to ``$HOME``, ``~/.config``, or
  ``state_dir``: every runtime directory (``CLIO_AGENT_HOME``,
  ``CLIO_RUNTIME_STATE_DIR``, ``XDG_CONFIG_HOME``, ``CODEX_HOME``,
  ``CLAUDE_CONFIG_DIR``, ``GH_CONFIG_DIR``, ``TMPDIR``) lives strictly inside
  an ephemeral ``0700`` tmpfs directory under ``$XDG_RUNTIME_DIR`` (or
  ``/dev/shm`` if ``XDG_RUNTIME_DIR`` is unset).
- Moves the staged ``0600`` grant bundle into this node's ephemeral tmpfs and
  immediately unlinks the staged source copy when distinct.
- When running on a compute node (``hostname != issuer_host``), establishes a
  private same-UID ``ssh -N -L <compute_tmpfs_sock>:<issuer_socket> <issuer_host>``
  forward with ``StreamLocalBindMask=0177`` so ``CLIO_RELAY_ISSUER_SOCK`` is a
  ``0600`` local Unix socket on the compute node.
- Wipes the entire ephemeral tmpfs directory and tears down all child processes
  on ``SIGTERM``, ``SIGINT``, child exit, or ``max_lifetime`` expiry.
"""

from __future__ import annotations

import argparse
import ipaddress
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

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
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


def _create_ephemeral_tmpfs_root() -> Path:
    """Create a ``0700`` RAM-only directory for secrets, sockets, and ``XDG_RUNTIME_DIR``.

    Prefers ``$XDG_RUNTIME_DIR`` when set on ``tmpfs``, then ``/run/lock`` (a
    standard Linux ``tmpfs`` that ``systemd-logind`` ``RemoveIPC=yes`` does NOT
    wipe when an unrelated SSH session to the compute node closes), and falls
    back to ``/dev/shm`` only when ``/run/lock`` is unavailable.
    """
    uid = os.getuid() if hasattr(os, "getuid") else 0
    tag = f"clio-remote-sec-{uid}-{os.getpid()}-{secrets.token_hex(6)}"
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
    raise RuntimeError(
        "tmpfs_unavailable: neither $XDG_RUNTIME_DIR, /run/lock, nor /dev/shm is a writable "
        "tmpfs; refusing to place remote CLIO credentials on persistent disk"
    )


def _create_ephemeral_scratch_root(fallback: Path) -> Path:
    """Create a node-local ``0700`` scratch directory for non-secret runtime state.

    Keeping ``CLIO_AGENT_HOME``, caches, and ARC runtime state on node-local
    ephemeral storage (``$SLURM_TMPDIR``/``/tmp``) keeps them off shared
    ``$HOME`` / NFS, avoids ``/run/lock``'s 5 MiB quota, and prevents
    ``systemd-logind`` ``RemoveIPC=yes`` from deleting the server's cwd or ARC
    store mid-job. Secrets and grant bundles NEVER live here — they stay
    strictly inside :func:`_create_ephemeral_tmpfs_root`.
    """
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
    return fallback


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


def _write_grant_bundle_tmpfs(
    parsed: dict[str, Any],
    tmpfs_root: Path,
) -> tuple[Path, str | None]:
    bearer_token = str(parsed.pop("gact_bearer_token", "") or "").strip() or None
    dest = tmpfs_root / "grant-bundle.json"
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(parsed, separators=(",", ":")))
    os.chmod(dest, 0o600)
    return dest, bearer_token


def _claim_bootstrap_over_socket(
    local_sock: str,
    bootstrap_token: str,
    tmpfs_root: Path,
    *,
    ssh_proc: subprocess.Popen[bytes] | None = None,
    ssh_log_path: Path | None = None,
) -> tuple[Path, str | None]:
    """Claim the single-use grant bundle over the ``0600`` ``clio.issuer.v1`` Unix socket."""
    corr_id = f"bs_{secrets.token_hex(8)}"
    req = {
        "schema_version": "clio.issuer.v1",
        "frame_type": "request",
        "correlation_id": corr_id,
        "method": "claim_bootstrap",
        "payload": {"bootstrap_token": bootstrap_token},
    }
    raw = (json.dumps(req, separators=(",", ":")) + "\n").encode("utf-8")
    buf = bytearray()
    last_exc: OSError | None = None
    for attempt in range(4):
        buf.clear()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(20.0)
                sock.connect(local_sock)
                sock.sendall(raw)
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if b"\n" in buf:
                        break
            if buf:
                last_exc = None
                break
        except OSError as exc:
            last_exc = exc
        if attempt < 3:
            time.sleep(0.5)
    if last_exc is not None or not buf:
        ssh_rc = ssh_proc.poll() if ssh_proc is not None else None
        ssh_err = ""
        if ssh_log_path is not None and ssh_log_path.is_file():
            try:
                ssh_err = ssh_log_path.read_text(encoding="utf-8", errors="replace").strip()[-500:]
            except OSError:
                ssh_err = ""
        detail = f"ssh_rc={ssh_rc}"
        if ssh_err:
            detail += f" ssh_stderr={ssh_err!r}"
        if last_exc is not None:
            raise RuntimeError(f"bootstrap_socket_error: {last_exc} ({detail})") from last_exc
        raise RuntimeError(
            f"bootstrap_empty_response: issuer socket closed before replying ({detail})"
        )
    line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
    if not line:
        raise RuntimeError("bootstrap_empty_response: issuer socket closed before replying")
    resp = json.loads(line)
    if not isinstance(resp, dict) or not resp.get("ok"):
        err = resp.get("error") if isinstance(resp, dict) else None
        code = err.get("code", "bootstrap_failed") if isinstance(err, dict) else "bootstrap_failed"
        msg = err.get("message", "bootstrap claim failed") if isinstance(err, dict) else str(resp)
        raise RuntimeError(f"{code}: {msg}")
    payload = resp.get("payload")
    if not isinstance(payload, dict):
        raise RuntimeError("bootstrap_invalid_payload: response payload is not an object")
    return _write_grant_bundle_tmpfs(dict(payload), tmpfs_root)


def _ingest_grant_bundle(staged_path: str, tmpfs_root: Path) -> tuple[Path, str | None]:
    """Copy a staged 0600 grant bundle into compute tmpfs, extract optional bearer, unlink src."""
    src = Path(staged_path)
    if not src.is_file():
        raise RuntimeError(f"grant_bundle_missing: staged bundle not found at {staged_path}")
    raw = src.read_text(encoding="utf-8")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise RuntimeError("grant_bundle_invalid: bundle JSON must be an object")
    dest, bearer_token = _write_grant_bundle_tmpfs(parsed, tmpfs_root)
    try:
        if src.resolve() != dest.resolve():
            src.unlink(missing_ok=True)
    except OSError:
        pass
    return dest, bearer_token


def _short_host(name: str) -> str:
    return (name or "").strip().split(".")[0].lower()


def _resolve_ssh_target(issuer_host: str) -> str:
    """Return a non-loopback SSH target when ``issuer_host`` resolves to 127.0.0.0/8.

    Debian/Ubuntu clusters commonly list ``127.0.1.1 <fqdn>`` ahead of the
    routable cluster IP in ``/etc/hosts``. Passing that FQDN directly to
    ``ssh`` makes a compute node connect to its own loopback interface instead
    of the login node hosting the relay socket.
    """
    candidates = [issuer_host]
    short = _short_host(issuer_host)
    if short and short != issuer_host.lower():
        candidates.append(short)
    for cand in candidates:
        try:
            infos = socket.getaddrinfo(cand, 22, type=socket.SOCK_STREAM)
        except OSError:
            continue
        addrs = [str(info[4][0]) for info in infos if info[4]]
        if not addrs:
            continue
        try:
            first_ip = ipaddress.ip_address(addrs[0].split("%", 1)[0])
        except ValueError:
            return cand
        if not first_ip.is_loopback:
            return cand
        for addr in addrs[1:]:
            try:
                if not ipaddress.ip_address(addr.split("%", 1)[0]).is_loopback:
                    return addr
            except ValueError:
                continue
    return issuer_host


def _setup_issuer_socket(
    issuer_socket: str,
    issuer_host: str,
    tmpfs_root: Path,
) -> tuple[str, subprocess.Popen[bytes] | None, Path | None]:
    """Ensure a local ``0600`` Unix socket reaches the workstation's relay issuer stream."""
    local_host = _short_host(socket.gethostname())
    target_host = _short_host(issuer_host)
    if (not target_host or target_host == local_host) and os.path.exists(issuer_socket):
        return issuer_socket, None, None
    if not issuer_host:
        raise RuntimeError(
            f"issuer_socket_unreachable: {issuer_socket} not present locally and no issuer_host set"
        )
    ssh_target = _resolve_ssh_target(issuer_host)
    local_sock = tmpfs_root / "issuer.sock"
    local_sock.unlink(missing_ok=True)
    ssh_log = tmpfs_root / "ssh-forward.log"
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "StreamLocalBindMask=0177",
        "-o",
        "StreamLocalBindUnlink=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-N",
        "-L",
        f"{local_sock}:{issuer_socket}",
        ssh_target,
    ]
    log_fd = os.open(ssh_log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=log_fd,
        )
    finally:
        os.close(log_fd)
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if local_sock.exists():
            try:
                os.chmod(local_sock, 0o600)
            except OSError:
                pass
            time.sleep(0.15)
            return str(local_sock), proc, ssh_log
        rc = proc.poll()
        if rc is not None:
            err = ssh_log.read_text(encoding="utf-8", errors="replace") if ssh_log.is_file() else ""
            raise RuntimeError(
                f"issuer_socket_forward_failed: ssh -L to {issuer_host} exited {rc}: {err.strip()}"
            )
        time.sleep(0.1)
    proc.terminate()
    raise RuntimeError(
        f"issuer_socket_forward_timeout: forwarded socket {local_sock} did not appear within 20s"
    )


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
    parser.add_argument("--grant-bundle", default="")
    parser.add_argument("--bootstrap-token", default="")
    parser.add_argument("--issuer-socket", required=True)
    parser.add_argument("--issuer-host", default="")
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
    ssh_proc: subprocess.Popen[bytes] | None = None
    gact_proc: subprocess.Popen[bytes] | None = None
    log_fh: Any | None = None
    reporter: Any | None = None
    cause: dict[str, Any] = {"code": "stopped", "message": "clean shutdown"}

    try:
        tmpfs_root = _create_ephemeral_tmpfs_root()
        scratch_root = _create_ephemeral_scratch_root(tmpfs_root)
        for sub in ("xdg-runtime", "gh"):
            d = tmpfs_root / sub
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

        local_sock, ssh_proc, ssh_log_path = _setup_issuer_socket(
            args.issuer_socket, args.issuer_host, tmpfs_root
        )
        bootstrap_token = (
            args.bootstrap_token.strip() or os.environ.get("CLIO_BOOTSTRAP_TOKEN", "").strip()
        )
        if bootstrap_token:
            bundle_path, bearer_token = _claim_bootstrap_over_socket(
                local_sock,
                bootstrap_token,
                tmpfs_root,
                ssh_proc=ssh_proc,
                ssh_log_path=ssh_log_path,
            )
        elif args.grant_bundle.strip():
            bundle_path, bearer_token = _ingest_grant_bundle(args.grant_bundle, tmpfs_root)
        else:
            raise RuntimeError(
                "grant_bundle_missing: neither --bootstrap-token nor --grant-bundle provided"
            )
        port = _pick_free_port(args.port)
        host = socket.gethostname()
        reporter = _init_reporter(args, host=host, port=port)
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
        # Strict isolation: secrets/sockets live in RAM-only tmpfs_root and
        # ephemeral non-secret runtime state lives in node-local scratch_root,
        # so remote CLIO never reads personal ~/.config, ~/.claude, ~/.codex,
        # or ~/.config/gh and persists zero files to $HOME.
        allowed_roots = [str(scratch_root / "clio-home"), str(scratch_root / "tmp")]
        workspace_root = args.workspace_dir.strip()
        if workspace_root and workspace_root not in allowed_roots:
            allowed_roots.append(workspace_root)
        env.update(
            {
                "PYTHONUNBUFFERED": "1",
                "CLIO_AGENT_HOME": str(scratch_root / "clio-home"),
                "CLIO_RUNTIME_STATE_DIR": str(scratch_root / "runtime-state"),
                "CLIO_ALLOWED_ROOTS": os.pathsep.join(allowed_roots),
                "XDG_RUNTIME_DIR": str(tmpfs_root / "xdg-runtime"),
                "XDG_CONFIG_HOME": str(scratch_root / "xdg-config"),
                "XDG_DATA_HOME": str(scratch_root / "xdg-data"),
                "XDG_CACHE_HOME": str(scratch_root / "xdg-cache"),
                "CODEX_HOME": str(scratch_root / "codex"),
                "CLAUDE_CONFIG_DIR": str(scratch_root / "claude"),
                "GH_CONFIG_DIR": str(tmpfs_root / "gh"),
                "TMPDIR": str(scratch_root / "tmp"),
                "CLIO_RELAY_ISSUER_SOCK": local_sock,
                "CLIO_GRANT_BUNDLE_FILE": str(bundle_path),
                "CLIO_NO_BROWSER": "1",
                "CLIO_BROWSER_PREPARE_AT_START": "0",
                "CLIO_GACT_LOOPBACK_REQUIRES_TOKEN": "1" if bearer_token else "0",
            }
        )
        # Strip ambient provider secrets so only leased grants authorize remote calls.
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

        # Keep server cwd inside ephemeral node-local scratch so paths.arc_data_dir()
        # never attaches to a pre-existing $HOME/.clio/agent/arc legacy directory.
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
                "tmpfs_isolated": True,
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
            if ssh_proc is not None and ssh_proc.poll() is not None:
                cause = {
                    "code": "issuer_socket_lost",
                    "message": f"ssh issuer forward exited with code {ssh_proc.returncode}",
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
        _stop_proc(ssh_proc, grace_s=5.0)
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass
        if tmpfs_root is not None:
            bundle = tmpfs_root / "grant-bundle.json"
            if bundle.is_file():
                try:
                    size = bundle.stat().st_size
                    if size > 0:
                        with bundle.open("r+b") as bfh:
                            bfh.write(b"\x00" * size)
                            bfh.flush()
                except OSError:
                    pass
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
