"""Plugin platform and external-agent availability evaluation.

Returns the same ``{"reason", "message", "fix"?}`` shape used by
:mod:`clio_agent.connectors.desktop_availability` so the Plugins UI and Code
mode display a uniform disabled state with a hover reason.
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform as std_platform
import sys
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from clio_agent import conf
from clio_agent.gact.external_agents.acp import (
    check_command_availability,
    check_launcher_availability,
    check_launcher_availability_async,
    load_launcher,
    service_refusal,
)
from clio_agent.gact.external_agents.types import (
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
)
from clio_agent.plugins.records import PluginRecord

logger = logging.getLogger(__name__)

_PLATFORM_LABELS = {
    "linux": "Linux",
    "darwin": "macOS",
    "windows": "Windows",
}


def current_platform() -> str:
    """Return canonical host platform: ``linux``, ``darwin``, or ``windows``."""
    sys_name = std_platform.system().strip().lower()
    if sys_name == "darwin":
        return "darwin"
    if sys_name == "windows" or sys.platform == "win32":
        return "windows"
    return "linux"


def declaration_from_plugin(
    record: PluginRecord, *, trusted: bool
) -> ExternalAgentDeclaration | None:
    """Build an :class:`ExternalAgentDeclaration` from a plugin record, if declared."""
    raw = record.external_agent
    if not trusted or not record.valid or not raw or not isinstance(raw, Mapping):
        return None
    protocol = str(raw.get("protocol") or "").strip().lower()
    if protocol not in ("acp", "a2a"):
        return None
    launcher_raw = raw.get("launcher")
    launcher: Mapping[str, Any] = launcher_raw if isinstance(launcher_raw, Mapping) else {}
    subagent_raw = raw.get("subagent")
    subagent = dict(subagent_raw) if isinstance(subagent_raw, Mapping) else None
    client_caps_raw = raw.get("client_capabilities")
    client_capabilities = dict(client_caps_raw) if isinstance(client_caps_raw, Mapping) else {}
    agent_id = str(raw.get("id") or record.id).strip()
    url = binding_error = ""
    headers: dict[str, str] = {}
    if protocol == "a2a":
        # A workspace must not redirect a peer or receive its configured headers.
        peers: dict[str, Any] = conf.resolve(
            "peers",
            env="CLIO_PEERS",
            default={},
            cast=conf.as_mapping,
            user_only=True,
        )
        binding = peers.get(agent_id)
        card = binding.get("card") if isinstance(binding, Mapping) else None
        url = card.strip() if isinstance(card, str) else ""
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.query
                or parsed.fragment
                or parsed.port == 0
            ):
                url = ""
            if isinstance(binding, Mapping) and "auth" in binding:
                auth = binding["auth"]
                key = auth.get("bearer_env") if isinstance(auth, Mapping) else None
                if (
                    not isinstance(key, str)
                    or not key.startswith("CLIO_PEER_")
                    or not key.isidentifier()
                ):
                    binding_error = "Unsupported peer auth: configure auth.bearer_env with a CLIO_PEER_ variable"
                elif parsed.scheme != "https" and parsed.hostname not in {
                    "127.0.0.1",
                    "::1",
                    "localhost",
                }:
                    binding_error = "Peer authentication requires HTTPS outside loopback"
                elif (
                    not (token := os.environ.get(key, "").strip())
                    or not token.isprintable()
                    or not token.isascii()
                ):
                    binding_error = "The configured peer credential is unavailable"
                else:
                    headers["Authorization"] = f"Bearer {token}"
        except ValueError:
            url = ""
    return ExternalAgentDeclaration(
        id=agent_id,
        plugin_id=record.id,
        plugin_root=record.root,
        marketplace=record.marketplace,
        protocol=protocol,  # type: ignore[arg-type]
        title=str(raw.get("title") or record.host.get("title") or record.id).strip(),
        description=str(raw.get("description") or record.description or "").strip(),
        platforms=tuple(record.platforms),
        command=str(raw.get("command") or "").strip(),
        args=tuple(str(a) for a in raw.get("args") or ()),
        env={str(k): str(v) for k, v in (raw.get("env") or {}).items()},
        url=url,
        headers=headers,
        skills=tuple(raw.get("skills") or ()),
        binding_error=binding_error,
        profile=str(raw.get("profile") or "generic").strip(),
        model_proxy=bool(raw.get("model_proxy", False)),
        mcp_bridge=bool(raw.get("mcp_bridge", False)),
        workspace_mode=str(raw.get("workspace_mode") or "cwd").strip(),
        surfaces=tuple(
            str(item).strip().lower() for item in (raw.get("surfaces") or ()) if str(item).strip()
        ),
        launcher_module=str(launcher.get("module") or "").strip(),
        launcher_attr=str(launcher.get("attr") or "launcher").strip(),
        client_capabilities=client_capabilities,
        subagent=subagent,
        subagent_id=str(subagent.get("id") or "").strip() if subagent else "",
        subagent_description=str(subagent.get("description") or "").strip() if subagent else "",
        trusted=trusted,
    )


def check_plugin_availability_sync(
    record: PluginRecord, *, trusted: bool
) -> ExternalAgentAvailability:
    """Synchronously evaluate platform and external-agent launcher availability."""
    host_os = current_platform()
    if record.platforms and host_os not in record.platforms:
        supported = ", ".join(_PLATFORM_LABELS.get(p, p) for p in record.platforms)
        return ExternalAgentAvailability(
            available=False,
            reason="platform_unsupported",
            message=f"Only available on {supported}",
            route="unavailable",
        )
    if record.external_agent and not trusted:
        return ExternalAgentAvailability(
            available=False,
            reason="plugin_not_trusted",
            message="Trust this plugin to enable it",
            route="unavailable",
        )
    decl = declaration_from_plugin(record, trusted=trusted)
    if decl is None:
        return ExternalAgentAvailability(available=True, route="local")
    if decl.protocol == "acp":
        if refusal := service_refusal(decl):
            return refusal
        if decl.launcher_module:
            try:
                launcher = load_launcher(decl)
            except ExternalAgentError as exc:
                return ExternalAgentAvailability(
                    available=False,
                    reason=exc.reason,
                    message=str(exc),
                    route="unavailable",
                )
            if launcher is not None:
                try:
                    return check_launcher_availability(decl, launcher)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "external_agent_availability_probe_failed plugin=%s agent=%s error=%s",
                        record.id,
                        decl.id,
                        exc,
                    )
                    return ExternalAgentAvailability(
                        available=False,
                        reason=str(getattr(exc, "reason", "") or "availability_probe_failed"),
                        message=str(exc) or "External agent availability probe failed",
                        fix=str(getattr(exc, "fix", "") or ""),
                        route="unavailable",
                        details={"error_type": type(exc).__name__},
                    )
        return check_command_availability(decl.command)
    if decl.binding_error:
        return ExternalAgentAvailability(
            available=False,
            reason="a2a_auth_unavailable",
            message=decl.binding_error,
            route="unavailable",
        )
    if not decl.url:
        return ExternalAgentAvailability(
            available=False,
            reason="a2a_url_missing",
            message=f"Configure peers.{decl.id}.card in the user config",
            route="unavailable",
        )
    return ExternalAgentAvailability(available=True, route="remote", details={"url": decl.url})


async def check_plugin_availability(
    record: PluginRecord, *, trusted: bool
) -> ExternalAgentAvailability:
    """Asynchronously evaluate platform and external-agent launcher availability."""
    host_os = current_platform()
    if record.platforms and host_os not in record.platforms:
        supported = ", ".join(_PLATFORM_LABELS.get(p, p) for p in record.platforms)
        return ExternalAgentAvailability(
            available=False,
            reason="platform_unsupported",
            message=f"Only available on {supported}",
            route="unavailable",
        )
    if record.external_agent and not trusted:
        return ExternalAgentAvailability(
            available=False,
            reason="plugin_not_trusted",
            message="Trust this plugin to enable it",
            route="unavailable",
        )
    decl = declaration_from_plugin(record, trusted=trusted)
    if decl is None:
        return ExternalAgentAvailability(available=True, route="local")
    if decl.protocol == "acp":
        if refusal := service_refusal(decl):
            return refusal
        if decl.launcher_module:
            try:
                launcher = await asyncio.to_thread(load_launcher, decl)
            except ExternalAgentError as exc:
                return ExternalAgentAvailability(
                    available=False,
                    reason=exc.reason,
                    message=str(exc),
                    route="unavailable",
                )
            if launcher is not None:
                try:
                    return await check_launcher_availability_async(decl, launcher)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "external_agent_availability_probe_failed plugin=%s agent=%s error=%s",
                        record.id,
                        decl.id,
                        exc,
                    )
                    return ExternalAgentAvailability(
                        available=False,
                        reason=str(getattr(exc, "reason", "") or "availability_probe_failed"),
                        message=str(exc) or "External agent availability probe failed",
                        fix=str(getattr(exc, "fix", "") or ""),
                        route="unavailable",
                        details={"error_type": type(exc).__name__},
                    )
        return await asyncio.to_thread(check_command_availability, decl.command)
    if decl.binding_error:
        return ExternalAgentAvailability(
            available=False,
            reason="a2a_auth_unavailable",
            message=decl.binding_error,
            route="unavailable",
        )
    if not decl.url:
        return ExternalAgentAvailability(
            available=False,
            reason="a2a_url_missing",
            message=f"Configure peers.{decl.id}.card in the user config",
            route="unavailable",
        )
    return ExternalAgentAvailability(available=True, route="remote", details={"url": decl.url})


async def plugin_unavailable_dict_async(
    record: PluginRecord, *, trusted: bool
) -> dict[str, Any] | None:
    """Async counterpart to :func:`plugin_unavailable_dict`."""
    return (await check_plugin_availability(record, trusted=trusted)).to_unavailable_dict()


def plugin_unavailable_dict(record: PluginRecord, *, trusted: bool) -> dict[str, Any] | None:
    """Return ``None`` if available, else ``{"reason", "message", "fix"?}``."""
    return check_plugin_availability_sync(record, trusted=trusted).to_unavailable_dict()
