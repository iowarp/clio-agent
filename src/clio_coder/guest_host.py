"""Provision and own the fixed CLIO peer, outside the protected ACP client."""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import tarfile
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress
from importlib import metadata, util
from pathlib import Path
from typing import Any

from clio_coder.types import CoderError
from clio_coder.wsl import (
    _normalize_windows_fs_path,
    _read_wsl_distro_base_path,
    windows_to_wsl_path,
    wsl_executable,
)

_RUNTIME = "/opt/clio-coder/runtime"
_PYTHON = _RUNTIME + "/bin/python3"
_FIX = (
    "From the full CLIO installation, provision a dedicated coding guest with "
    "clio-coder-fx --wsl-import <DIR>. Use --distro <NAME> and set CLIO_CODER_WSL_DISTRO "
    "to that name if the default distribution already exists."
)
_WHEELS = (
    "agent-client-protocol",
    "openai-codex-cli-bin",
    "cryptography",
    "filelock",
    "httpx",
    "msgspec",
    "platformdirs",
    "psutil",
    "pydantic",
    "pyyaml",
)


def _command(distro: str) -> list[str]:
    wsl = wsl_executable()
    if not wsl or not distro:
        raise CoderError("No CLIO coding distribution", reason="wsl_distro_missing", fix=_FIX)
    return [
        wsl,
        "-d",
        distro,
        "--cd",
        "/",
        "--exec",
        "/usr/bin/env",
        "-i",
        "HOME=/root",
        "PATH=/usr/bin:/bin",
        "CLIO_AGENT_HOME=/opt/clio-coder/home",
        "CLIO_RUNTIME_STATE_DIR=/opt/clio-coder/state",
        "CLIO_CODER_CACHE_DIR=/root/.cache/clio-coder",
    ]


def guest_packages() -> dict[str, Path]:
    """Where each package the coding guest runs is installed here.

    The guest runs CLIO's sandbox, so it is made from a CLIO installation. The coder's own
    wheel does not carry CLIO: it refuses here, before anything is downloaded or imported.
    """
    found: dict[str, Path] = {}
    for package in ("clio_agent", "clio_coder", "clio_schemas", "clio_tls"):
        spec = util.find_spec(package)
        if not spec or not spec.origin:
            raise CoderError(
                f"The coding guest needs {package}, which is not installed here.",
                reason="wsl_runtime_missing",
                fix="Install clio-agent and import the guest with its clio-coder-fx.",
            )
        found[package] = Path(spec.origin).resolve().parent
    return found


def provision_peer(distro: str, directory: Path) -> None:
    """Install only inside a newly imported, ownership-checked CLIO distribution."""
    registered, error = _read_wsl_distro_base_path(distro)
    if (
        error
        or not registered
        or _normalize_windows_fs_path(registered) != _normalize_windows_fs_path(str(directory))
    ):
        raise CoderError("Cannot verify the new coding guest", reason="wsl_ownership_unknown")
    command = _command(distro)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz", compresslevel=1) as tar:
        for package, source in guest_packages().items():
            if package == "clio_agent":
                tar.add(source / "config.defaults.yaml", arcname="clio_agent/config.defaults.yaml")
            for path in source.rglob("*.py"):
                if (
                    path.is_file()
                    and not path.is_symlink()
                    and path.resolve().is_relative_to(source)
                ):
                    tar.add(path, arcname=f"{package}/{path.relative_to(source).as_posix()}")
    wheels = [f"{name}=={metadata.version(name)}" for name in _WHEELS]
    for argv, data in (
        (["/usr/bin/python3", "-I", "-m", "venv", _RUNTIME], b""),
        (
            [
                _PYTHON,
                "-I",
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "--no-cache-dir",
                *wheels,
            ],
            b"",
        ),
        (
            [
                _PYTHON,
                "-I",
                "-c",
                "import sys,sysconfig,tarfile; "
                "tarfile.open(fileobj=sys.stdin.buffer,mode='r|gz').extractall(sysconfig.get_path('purelib'),filter='data')",
            ],
            archive.getvalue(),
        ),
    ):
        result = subprocess.run(
            [*command, *argv],
            input=data,
            capture_output=True,
            timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise CoderError(
                "Could not install the coding guest runtime: "
                + result.stderr.decode("utf-8", "replace")[-500:],
                reason="wsl_runtime_install_failed",
            )
    marker = directory / "clio-coder-runtime.json"
    with marker.open("x", encoding="utf-8") as output:
        json.dump({"distro": distro, "runtime": _RUNTIME}, output)


def require_peer(distro: str) -> None:
    """Never start a coding service in a personal WSL distribution."""
    registered, error = _read_wsl_distro_base_path(distro)
    if registered and not error:
        marker = Path(registered) / "clio-coder-runtime.json"
        if marker.is_file() and not marker.is_symlink():
            try:
                identity = json.loads(marker.read_bytes())
            except (OSError, ValueError) as exc:
                raise CoderError(
                    "Cannot verify the CLIO coding guest.", reason="wsl_ownership_unknown", fix=_FIX
                ) from exc
            if identity == {"distro": distro, "runtime": _RUNTIME}:
                return
    raise CoderError(
        "The selected WSL2 guest has no CLIO coding runtime.",
        reason="wsl_runtime_missing",
        fix=_FIX,
    )


def filesystem(distro: str, writes: list[str]) -> dict[str, str]:
    """Project CLIO's final Windows policy, including connected-source protections."""
    from clio_agent.runtime import read_rules, sandbox
    from clio_agent.runtime.sandbox_codex_profile import synthesize_codex_profile

    reads = read_rules.fence_read_spec(sandbox.PROFILE_SHELL, writes)
    if reads.unfenced:
        raise CoderError("Unrepresentable coding guest file rules", reason="wsl_policy_unmapped")
    table = synthesize_codex_profile(writes, read_spec=reads)["filesystem"]
    return {
        path if path in (":minimal", ":root") else windows_to_wsl_path(path, distro): mode
        for path, mode in table.items()
    }


_KILL_REAP_TIMEOUT_S = 2.0
_EXIT_RACE_WAIT_S = 0.1
_CANCEL_GRACE_S = 0.5
_CLOSE_GRACE_S = 12.0


async def _force_kill_and_reap(
    process: asyncio.subprocess.Process, *, reap_timeout_s: float | None = None
) -> int:
    """Kill a still-live guest child and wait boundedly, surfacing live termination failures."""
    timeout_s = _KILL_REAP_TIMEOUT_S if reap_timeout_s is None else reap_timeout_s
    if process.returncode is not None:
        return process.returncode
    try:
        process.kill()
    except (ProcessLookupError, PermissionError, OSError) as exc:
        if process.returncode is not None:
            return process.returncode
        try:
            return await asyncio.wait_for(process.wait(), _EXIT_RACE_WAIT_S)
        except TimeoutError:
            if process.returncode is not None:
                return process.returncode
            raise CoderError(
                f"Could not terminate coding guest (pid={process.pid}): {exc}",
                reason="wsl_peer_kill_failed",
            ) from exc
    try:
        return await asyncio.wait_for(process.wait(), timeout_s)
    except TimeoutError as exc:
        if process.returncode is not None:
            return process.returncode
        raise CoderError(
            f"Coding guest (pid={process.pid}) did not exit after kill.",
            reason="wsl_peer_kill_failed",
        ) from exc


async def _kill_and_reap(process: asyncio.subprocess.Process) -> None:
    await _force_kill_and_reap(process)


async def _close_guest_process(
    process: asyncio.subprocess.Process, *, cancelled: bool
) -> tuple[int, bool]:
    """Close stdin, wait for clean guest teardown, and always kill/reap on timeout or cancel."""
    if process.stdin is not None:
        try:
            process.stdin.close()
        except OSError:
            pass
    waiter_cancelled = asyncio.Event()

    async def _wait_for_grace() -> int:
        if cancelled:
            return await asyncio.wait_for(process.wait(), _CANCEL_GRACE_S)
        wait_task = asyncio.create_task(process.wait())
        cancel_task = asyncio.create_task(waiter_cancelled.wait())
        try:
            done, _ = await asyncio.wait(
                {wait_task, cancel_task},
                timeout=_CLOSE_GRACE_S,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if wait_task in done:
                return wait_task.result()
            if cancel_task in done:
                return await asyncio.wait_for(wait_task, _CANCEL_GRACE_S)
            raise TimeoutError
        finally:
            for pending in (wait_task, cancel_task):
                if not pending.done():
                    pending.cancel()
                    with suppress(BaseException):
                        await pending

    async def _reap() -> tuple[int, bool]:
        if process.returncode is not None:
            return process.returncode, False
        try:
            return await _wait_for_grace(), False
        except TimeoutError:
            return await _force_kill_and_reap(process), True
        except asyncio.CancelledError:
            await _kill_and_reap(process)
            raise

    reap_task = asyncio.create_task(_reap())
    pending_cancel: asyncio.CancelledError | None = None
    while True:
        try:
            result = await asyncio.shield(reap_task)
            break
        except asyncio.CancelledError as exc:
            pending_cancel = exc
            waiter_cancelled.set()
            if reap_task.cancelled():
                await _kill_and_reap(process)
                raise
    if pending_cancel is not None and not cancelled:
        raise pending_cancel
    return result


def _forward_tcp_env() -> list[str]:
    """Pass configured sandbox.forward_tcp endpoints into the Linux coding guest."""
    from clio_agent.runtime.fence_forward import (  # noqa: PLC0415
        FORWARD_ENV,
        authority,
        configured_endpoints,
    )

    endpoints = configured_endpoints()
    if not endpoints:
        return []
    return [f"{FORWARD_ENV}={','.join(authority(host, port) for host, port in endpoints)}"]


@asynccontextmanager
async def connection(distro: str, config: Mapping[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """A private owner pipe controls lifetime. Only the protected client sees the endpoint."""
    require_peer(distro)
    process = await asyncio.create_subprocess_exec(
        *_command(distro),
        *_forward_tcp_env(),
        _PYTHON,
        "-I",
        "-B",
        "-m",
        "clio_coder.guest_peer",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={
            key: os.environ[key]
            for key in ("SYSTEMROOT", "PATH", "USERPROFILE")
            if key in os.environ
        },
    )
    assert process.stdin and process.stdout
    cancelled = False
    try:
        process.stdin.write(json.dumps(dict(config)).encode() + b"\n")
        await process.stdin.drain()
        line = await asyncio.wait_for(process.stdout.readline(), 30)
        if not line:
            raise CoderError(
                "The guest could not verify its sandbox or start the peer.",
                reason="wsl_peer_failed",
                fix=_FIX,
            )
        yield json.loads(line)
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        exit_code, timed_out = await _close_guest_process(process, cancelled=cancelled)
        if not cancelled:
            if timed_out:
                raise CoderError(
                    "Guest shutdown was not confirmed.", reason="wsl_peer_shutdown_timeout"
                )
            if exit_code:
                raise CoderError(
                    f"Coding guest exited {exit_code}", reason="wsl_peer_failed", fix=_FIX
                )
