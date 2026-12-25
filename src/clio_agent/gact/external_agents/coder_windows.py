"""Use the same protected client and authenticated guest for readiness and Code."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from typing import Any

from clio_agent import paths
from clio_agent.gact.external_agents.jsonrpc import JsonRpcClient
from clio_agent.gact.external_agents.types import (
    ExternalAgentAvailability,
    ExternalAgentError,
    ExternalAgentLauncher,
    as_mapping,
)
from clio_agent.runtime.sandbox_doctor import probe_sandbox
from clio_agent.runtime.status import IntegrationState


async def connect_guest(
    client: JsonRpcClient,
    launcher: ExternalAgentLauncher | None,
    distro: str,
    config: dict[str, Any],
) -> None:
    """Pass the endpoint on the protected client's stdin, never in arguments or metadata."""
    connection = getattr(launcher, "guest_connection", None)
    if not connection or client.confinement_status != "active":
        raise ExternalAgentError("Missing protected coding client", reason="wsl_client_unavailable")
    try:
        endpoint = await client.resources.enter_async_context(connection(distro, config))
        await client.request("_clio/connect", endpoint, timeout=15)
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
    client = await JsonRpcClient.spawn(
        [executable, "guest-connect"],
        cwd=str(root),
        env={**env, "PYTHONSAFEPATH": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        inherit_env=False,
        label="coder-wsl-probe",
    )
    try:
        await connect_guest(client, launcher, distro, {})
        reply = await client.request(
            "initialize", {"protocolVersion": 1, "clientCapabilities": {}}, timeout=20
        )
        if as_mapping(reply.get("agentInfo")).get("name") != "clio-coder":
            raise ExternalAgentError("Unexpected guest identity", reason="acp_identity_mismatch")
    finally:
        await client.aclose()


def check_protected_guest(
    guest: ExternalAgentAvailability, launcher: ExternalAgentLauncher
) -> ExternalAgentAvailability:
    """A registered distribution alone doesn't prove a protected coding connection."""
    host = probe_sandbox()
    details = {
        **guest.details,
        "guest_available": True,
        "host_protection_ready": host.state is IntegrationState.READY,
    }
    if host.state is not IntegrationState.READY:
        return ExternalAgentAvailability(
            available=False,
            reason=host.details["reason"],
            message="The WSL2 guest is ready, but Windows protected execution is not ready.",
            fix=host.next_action,
            route="unavailable",
            details=details,
        )
    details["host_implementation"] = as_mapping(host.details.get("codex")).get("implementation")
    try:
        asyncio.run(_probe(details["binary"], details["distro"], launcher))
    except (OSError, ExternalAgentError, RuntimeError, ValueError) as exc:
        return ExternalAgentAvailability(
            available=False,
            reason=getattr(exc, "reason", "wsl_protected_probe_failed"),
            message=f"The protected client could not connect to the coding guest: {exc}",
            fix="Check the dedicated CLIO coding guest and Windows protected execution.",
            route="unavailable",
            details={**details, "protected_guest_available": False},
        )
    return replace(guest, details={**details, "protected_guest_available": True})
