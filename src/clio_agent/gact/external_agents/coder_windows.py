"""Use the same protected client and authenticated guest for readiness and Code."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from dataclasses import replace
from typing import Any

from clio_agent import paths
from clio_agent.gact.external_agents.acp import load
from clio_agent.gact.external_agents.peer_process import PeerProcess
from clio_agent.gact.external_agents.types import (
    ExternalAgentAvailability,
    ExternalAgentError,
    ExternalAgentLauncher,
    as_mapping,
)
from clio_agent.gact.off_loop import join_cleanup
from clio_agent.runtime.sandbox_doctor import probe_sandbox
from clio_agent.runtime.status import IntegrationState

_PROBE_SHUTDOWN_LOCK = threading.Lock()
_PROBE_SHUTDOWN_REQUESTED = False
_ACTIVE_PROBES: set[asyncio.Task[None]] = set()


def reset_probe_shutdown() -> None:
    """Allow protected-guest availability probes for a newly starting server lifecycle."""
    global _PROBE_SHUTDOWN_REQUESTED
    with _PROBE_SHUTDOWN_LOCK:
        _PROBE_SHUTDOWN_REQUESTED = False
    with contextlib.suppress(ImportError):
        from clio_coder.wsl import reset_probe_shutdown as reset_wsl_probe_shutdown  # noqa: PLC0415

        reset_wsl_probe_shutdown()


def request_probe_shutdown() -> int:
    """Cancel in-flight protected-guest probes so managed shutdown does not stall."""
    global _PROBE_SHUTDOWN_REQUESTED
    with _PROBE_SHUTDOWN_LOCK:
        _PROBE_SHUTDOWN_REQUESTED = True
        tasks = list(_ACTIVE_PROBES)
    cancelled = 0
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None
    for task in tasks:
        if task.done():
            continue
        try:
            loop = task.get_loop()
            if running_loop is loop:
                task.cancel()
            else:
                loop.call_soon_threadsafe(task.cancel)
            cancelled += 1
        except RuntimeError:
            pass
    with contextlib.suppress(ImportError):
        from clio_coder.wsl import cancel_active_probes as cancel_wsl_probes  # noqa: PLC0415

        cancelled += cancel_wsl_probes()
    return cancelled


def _is_probe_shutdown_requested() -> bool:
    with _PROBE_SHUTDOWN_LOCK:
        return _PROBE_SHUTDOWN_REQUESTED


def _register_probe(task: asyncio.Task[None]) -> bool:
    with _PROBE_SHUTDOWN_LOCK:
        if _PROBE_SHUTDOWN_REQUESTED:
            return False
        _ACTIVE_PROBES.add(task)
        return True


def _unregister_probe(task: asyncio.Task[None]) -> None:
    with _PROBE_SHUTDOWN_LOCK:
        _ACTIVE_PROBES.discard(task)


def _shutdown_availability(details: dict[str, Any]) -> ExternalAgentAvailability:
    return ExternalAgentAvailability(
        available=False,
        reason="server_shutting_down",
        message="Server is shutting down.",
        route="unavailable",
        details={**details, "protected_guest_available": False},
    )


def _probe_error_availability(details: dict[str, Any], exc: Exception) -> ExternalAgentAvailability:
    reason = getattr(exc, "reason", "wsl_protected_probe_failed")
    if reason == "acp_agent_outdated":
        distro = str(details.get("distro") or "").strip()
        distro_hint = (
            f" Use --distro <NAME> (current guest: {distro}) and set CLIO_CODER_WSL_DISTRO "
            "to keep the old guest until its work is landed."
            if distro
            else ""
        )
        return ExternalAgentAvailability(
            available=False,
            reason=reason,
            message=str(exc),
            fix=f"Provision a new coding guest with clio-coder-fx --wsl-import <DIR>.{distro_hint}",
            route="unavailable",
            details={**details, "protected_guest_available": False},
        )
    fix = (
        str(getattr(exc, "fix", "") or "").strip()
        or "Check the dedicated CLIO coding guest and Windows protected execution."
    )
    return ExternalAgentAvailability(
        available=False,
        reason=reason,
        message=f"The protected client could not connect to the coding guest: {exc}",
        fix=fix,
        route="unavailable",
        details={**details, "protected_guest_available": False},
    )


def _host_protection_details(
    guest: ExternalAgentAvailability, host: Any
) -> tuple[dict[str, Any], ExternalAgentAvailability | None]:
    details = {
        **guest.details,
        "guest_available": True,
        "host_protection_ready": host.state is IntegrationState.READY,
    }
    if host.state is not IntegrationState.READY:
        return details, ExternalAgentAvailability(
            available=False,
            reason=host.details["reason"],
            message="The WSL2 guest is ready, but Windows protected execution is not ready.",
            fix=host.next_action,
            route="unavailable",
            details=details,
        )
    details["host_implementation"] = as_mapping(host.details.get("codex")).get("implementation")
    return details, None


async def connect_guest(
    process: PeerProcess,
    launcher: ExternalAgentLauncher | None,
    distro: str,
    config: dict[str, Any],
) -> None:
    """Pass the endpoint on the protected client's stdin, never in arguments or metadata.

    It is the first line of the pipe. What follows its answer is the guest's ACP stream.
    """
    connection = getattr(launcher, "guest_connection", None)
    if not connection or process.confinement_status != "active":
        raise ExternalAgentError("Missing protected coding client", reason="wsl_client_unavailable")
    try:
        endpoint = await process.resources.enter_async_context(connection(distro, config))
        answer = await process.exchange(json.dumps(endpoint).encode(), timeout=15)
        if answer.strip() != b"OK":
            raise ExternalAgentError(
                "The protected coding client did not connect", reason="wsl_peer_failed"
            )
    except ExternalAgentError:
        raise
    except Exception as exc:
        raise ExternalAgentError(
            str(exc), reason=getattr(exc, "reason", "wsl_peer_failed"), fix=getattr(exc, "fix", "")
        ) from exc


async def _probe(executable: str, distro: str, launcher: ExternalAgentLauncher) -> None:
    """Require an actual ACP answer without signing in or opening a coding session."""
    root = paths.user_cache_dir() / "coder-wsl-probe"
    root.mkdir(parents=True, exist_ok=True)
    env = {
        key: os.environ[key]
        for key in ("PATH", "SYSTEMROOT", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
        if key in os.environ
    }
    import clio_coder  # noqa: PLC0415

    await load()
    from clio_agent.gact.external_agents.acp_connection import check_identity, introduce  # noqa: PLC0415

    process = await PeerProcess.spawn(
        [executable, "guest-connect"],
        cwd=str(root),
        env={**env, "PYTHONSAFEPATH": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        inherit_env=False,
        label="coder-wsl-probe",
    )
    cancelled = False
    try:
        await connect_guest(process, launcher, distro, {})
        check_identity(await introduce(process, timeout=20), "clio-coder", clio_coder.__version__)
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        await process.aclose(fast=cancelled or _is_probe_shutdown_requested())


async def _settle_probe(task: asyncio.Task[None]) -> None:
    if not task.done():
        task.cancel()
    with contextlib.suppress(BaseException):
        await task


async def _run_tracked_probe(
    executable: str,
    distro: str,
    launcher: ExternalAgentLauncher,
    details: dict[str, Any],
) -> ExternalAgentAvailability | None:
    if _is_probe_shutdown_requested():
        return _shutdown_availability(details)
    task = asyncio.create_task(_probe(executable, distro, launcher), name="coder-wsl-probe")
    if not _register_probe(task):
        await join_cleanup(_settle_probe(task))
        return _shutdown_availability(details)
    try:
        await task
        return None
    except asyncio.CancelledError:
        await join_cleanup(_settle_probe(task))
        current = asyncio.current_task()
        if _is_probe_shutdown_requested() and (current is None or not current.cancelling()):
            return _shutdown_availability(details)
        raise
    finally:
        _unregister_probe(task)


async def check_protected_guest_async(
    guest: ExternalAgentAvailability, launcher: ExternalAgentLauncher
) -> ExternalAgentAvailability:
    """Async counterpart to :func:`check_protected_guest` that cancels and reaps promptly."""
    if _is_probe_shutdown_requested():
        return _shutdown_availability(dict(guest.details))
    host = await asyncio.to_thread(probe_sandbox)
    details, refused = _host_protection_details(guest, host)
    if refused is not None:
        return refused
    try:
        aborted = await _run_tracked_probe(details["binary"], details["distro"], launcher, details)
    except (OSError, ExternalAgentError, RuntimeError, ValueError) as exc:
        return _probe_error_availability(details, exc)
    if aborted is not None:
        return aborted
    return replace(guest, details={**details, "protected_guest_available": True})


def check_protected_guest(
    guest: ExternalAgentAvailability, launcher: ExternalAgentLauncher
) -> ExternalAgentAvailability:
    """A registered distribution alone doesn't prove a protected coding connection."""
    if _is_probe_shutdown_requested():
        return _shutdown_availability(dict(guest.details))
    host = probe_sandbox()
    details, refused = _host_protection_details(guest, host)
    if refused is not None:
        return refused
    try:
        aborted = asyncio.run(
            _run_tracked_probe(details["binary"], details["distro"], launcher, details)
        )
    except (OSError, ExternalAgentError, RuntimeError, ValueError) as exc:
        return _probe_error_availability(details, exc)
    if aborted is not None:
        return aborted
    return replace(guest, details={**details, "protected_guest_available": True})
