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
        for package in ("clio_agent", "clio_coder", "clio_schemas"):
            spec = util.find_spec(package)
            if not spec or not spec.origin:
                raise CoderError(f"Missing {package}", reason="wsl_runtime_missing")
            source = Path(spec.origin).resolve().parent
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
            creationflags=subprocess.CREATE_NO_WINDOW,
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


async def _kill_and_reap(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        process.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass
    with suppress(BaseException):
        await process.wait()


async def _close_guest_process(
    process: asyncio.subprocess.Process, *, cancelled: bool
) -> tuple[int, bool]:
    """Close stdin, wait for clean guest teardown, and always kill/reap on timeout or cancel."""
    if process.stdin is not None:
        try:
            process.stdin.close()
        except OSError:
            pass
    grace_s = 0.5 if cancelled else 12.0

    async def _reap() -> tuple[int, bool]:
        if process.returncode is not None:
            return process.returncode, False
        try:
            return await asyncio.wait_for(process.wait(), grace_s), False
        except TimeoutError:
            try:
                process.kill()
            except (ProcessLookupError, PermissionError, OSError):
                pass
            return await process.wait(), True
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
            if reap_task.cancelled():
                await _kill_and_reap(process)
                raise
    if pending_cancel is not None and not cancelled:
        raise pending_cancel
    return result


@asynccontextmanager
async def connection(distro: str, config: Mapping[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """A private owner pipe controls lifetime. Only the protected client sees the endpoint."""
    require_peer(distro)
    process = await asyncio.create_subprocess_exec(
        *_command(distro),
        _PYTHON,
        "-I",
        "-B",
        "-m",
        "clio_coder.guest_peer",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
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
