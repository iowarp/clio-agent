"""Plugin platform and external-agent availability evaluation.

Returns the same ``{"reason", "message", "fix"?}`` shape used by
:mod:`clio_agent.connectors.desktop_availability` so the Plugins UI and Code
mode display a uniform disabled state with a hover reason.
"""

from __future__ import annotations

import asyncio
import logging
import platform as std_platform
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from clio.external import PeerProtocol, PeerWorkspace
from clio_agent.gact.external_agents import address
from clio_agent.gact.external_agents.acp_launch import (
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
from clio_agent.plugins import peer_owners, person_peers
from clio_agent.plugins.findings import FindingCode
from clio_agent.plugins.records import Diagnostic, PluginRecord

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


def declarations_from_plugin(
    record: PluginRecord, *, trusted: bool, project: str = ""
) -> list[ExternalAgentDeclaration]:
    """An :class:`ExternalAgentDeclaration` for each peer the plugin brings; none of one that
    is not trusted or not valid. ``project`` is the folder of the project it is a plugin of."""

    if not trusted or not record.valid:
        return []
    return [_declaration(record, peer, project) for peer in record.peers]


def _declaration(
    record: PluginRecord, peer: Mapping[str, Any], project: str
) -> ExternalAgentDeclaration:
    launcher: Mapping[str, Any] = peer.get("launcher") or {}
    subagent = dict(peer["subagent"]) if peer.get("subagent") else None
    agent_id, protocol = str(peer["id"]), PeerProtocol(peer["protocol"])
    at = _address(peer, project) if protocol is PeerProtocol.a2a else address.Address()
    return ExternalAgentDeclaration(
        id=agent_id,
        plugin_id=record.id,
        plugin_root=record.root,
        marketplace=record.marketplace,
        protocol=protocol.value,
        title=str(peer.get("title") or agent_id).strip(),
        description=str(peer.get("description") or record.description or "").strip(),
        platforms=tuple(record.platforms),
        command=str(peer.get("command") or "").strip(),
        args=tuple(str(a) for a in peer.get("args") or ()),
        env=tuple(str(name) for name in peer.get("env") or ()),
        url=at.url,
        headers=dict(at.headers),
        skills=tuple(peer.get("skills") or ()),
        binding_error=at.problem,
        profile=str(peer.get("profile") or "generic").strip(),
        model_proxy=bool(peer.get("model_proxy", False)),
        mcp_bridge=bool(peer.get("mcp_bridge", False)),
        workspace_mode=str(peer.get("workspace_mode") or PeerWorkspace.cwd).strip(),
        surfaces=tuple(
            str(item).strip().lower() for item in (peer.get("surfaces") or ()) if str(item).strip()
        ),
        launcher_module=str(launcher.get("module") or "").strip(),
        launcher_attr=str(launcher.get("attr") or "launcher").strip(),
        client_capabilities=dict(peer.get("client_capabilities") or {}),
        subagent=subagent,
        subagent_id=str(subagent.get("id") or "").strip() if subagent else "",
        subagent_description=str(subagent.get("description") or "").strip() if subagent else "",
        trusted=True,
        project=project,
    )


def _address(peer: Mapping[str, Any], project: str) -> address.Address:
    """Where an A2A peer is: what the person set for it, else what its plugin says.

    A token the person set goes only to the address they set with it: a workspace's own
    configuration is not read, so it cannot redirect a peer or receive its token. A peer of
    the person's own is another one than a project's of the same id, and so is its address.
    """

    peer_id = str(peer["id"])
    theirs = project and person_peers.is_persons(person_peers.entries().get(peer_id))
    at = address.Address() if theirs else address.configured(peer_id)
    if at.url or at.headers or at.problem or not peer.get("card"):
        return at
    problem = "It takes a token, and none is set. Give it in Settings" if peer.get("auth") else ""
    return address.Address(str(peer["card"]), problem=problem)


@dataclass(frozen=True)
class PluginPeers:
    """Which of a plugin's peers can be used, each by itself."""

    #: Why none can, whatever each says: the platform, or trust. ``None``: ask each.
    refused: ExternalAgentAvailability | None = None
    #: Each peer, and whether it can be used; ``None``: its program has to be asked.
    peers: tuple[tuple[ExternalAgentDeclaration, ExternalAgentAvailability | None], ...] = ()
    #: What the plugin's card says of them.
    diagnostics: tuple[Diagnostic, ...] = ()

    def of(self, peer_id: str) -> dict[str, Any] | None:
        """``None`` when the peer can be used, else ``{"reason", "message", "fix"?}``."""

        if self.refused is not None:
            return self.refused.to_unavailable_dict()
        return next(
            (
                found.to_unavailable_dict()
                for decl, found in self.peers
                if found and decl.id == peer_id
            ),
            None,
        )

    @property
    def unavailable(self) -> dict[str, Any] | None:
        """Why the plugin as a whole is of no use: every peer it brings is unavailable. One
        that can be used keeps it, and the others say for themselves why not."""

        if self.refused is not None:
            return self.refused.to_unavailable_dict()
        rows = [(decl, self.of(decl.id)) for decl, _found in self.peers]
        lacking = [(decl, row) for decl, row in rows if row is not None]
        if not lacking or len(lacking) < len(rows):
            return None
        first = lacking[0][1]
        if len(lacking) == 1:
            return first
        said = "; ".join(f"{decl.title}: {row['message']}" for decl, row in lacking)
        return {**first, "message": said}


def evaluate_static_availability(
    record: PluginRecord, *, trusted: bool, taken: Mapping[str, str]
) -> PluginPeers:
    """Apply the platform, trust, service-refusal and A2A rules, without starting anything.

    Args:
        record: The plugin.
        trusted: Whether it is trusted.
        taken: Its peers whose id another plugin has, and that plugin
            (:meth:`~clio_agent.plugins.store.PluginStore.peers_of_others`).
    """

    found = _evaluate(record, trusted=trusted, taken=taken)
    return replace(found, diagnostics=peer_owners.diagnostics(record, taken))


def _evaluate(record: PluginRecord, *, trusted: bool, taken: Mapping[str, str]) -> PluginPeers:
    host_os = current_platform()
    if record.platforms and host_os not in record.platforms:
        supported = ", ".join(_PLATFORM_LABELS.get(p, p) for p in record.platforms)
        return PluginPeers(_refusal("platform_unsupported", f"Only available on {supported}"))
    if record.peers and not trusted:
        return PluginPeers(_refusal("plugin_not_trusted", "Trust this plugin to enable it"))
    declared = declarations_from_plugin(record, trusted=trusted)
    return PluginPeers(
        peers=tuple(
            (decl, id_taken(decl.id, taken[decl.id]) if decl.id in taken else _static(decl))
            for decl in declared
        )
    )


def id_taken(peer_id: str, owner: str) -> ExternalAgentAvailability:
    """A peer whose id the plugin ``owner`` has."""

    return _refusal(FindingCode.peer_id_taken.value, peer_owners.refusal(peer_id, owner))


def _refusal(reason: str, message: str) -> ExternalAgentAvailability:
    return ExternalAgentAvailability(
        available=False, reason=reason, message=message, route="unavailable"
    )


def _static(decl: ExternalAgentDeclaration) -> ExternalAgentAvailability | None:
    """Whether the peer can be used, or ``None`` when its launcher or command must say."""

    if decl.protocol == PeerProtocol.acp:
        return service_refusal(decl)
    if decl.binding_error:
        return _refusal("a2a_auth_unavailable", decl.binding_error)
    if not decl.url:
        return _refusal("a2a_url_missing", address.unset(decl.id))
    return ExternalAgentAvailability(available=True, route="remote", details={"url": decl.url})


def _launcher_probe_error(
    decl: ExternalAgentDeclaration, exc: Exception
) -> ExternalAgentAvailability:
    logger.warning(
        "external_agent_availability_probe_failed plugin=%s agent=%s error=%s",
        decl.plugin_id,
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


def check_peer_availability_sync(decl: ExternalAgentDeclaration) -> ExternalAgentAvailability:
    """Whether one peer can be used, asking its launcher or command when it has one."""

    if (known := _static(decl)) is not None:
        return known
    if decl.launcher_module:
        try:
            launcher = load_launcher(decl)
        except ExternalAgentError as exc:
            return _refusal(exc.reason, str(exc))
        if launcher is not None:
            try:
                return check_launcher_availability(decl, launcher)
            except Exception as exc:  # noqa: BLE001
                return _launcher_probe_error(decl, exc)
    return check_command_availability(decl.command)


async def _probe(decl: ExternalAgentDeclaration) -> ExternalAgentAvailability:
    """Ask an ACP peer's launcher or command without blocking the loop."""

    if decl.launcher_module:
        try:
            launcher = await asyncio.to_thread(load_launcher, decl)
        except ExternalAgentError as exc:
            return _refusal(exc.reason, str(exc))
        if launcher is not None:
            try:
                return await check_launcher_availability_async(decl, launcher)
            except Exception as exc:  # noqa: BLE001
                return _launcher_probe_error(decl, exc)
    return await asyncio.to_thread(check_command_availability, decl.command)


async def settled(found: PluginPeers) -> PluginPeers:
    """``found`` with the answer of each peer whose program had to be asked."""

    return replace(
        found,
        peers=tuple([(decl, known or await _probe(decl)) for decl, known in found.peers]),
    )


def check_plugin_peers_sync(
    record: PluginRecord, *, trusted: bool, taken: Mapping[str, str]
) -> PluginPeers:
    """Which peers of a plugin can be used, for a caller that runs no event loop."""

    found = evaluate_static_availability(record, trusted=trusted, taken=taken)
    return replace(
        found,
        peers=tuple(
            (decl, known or check_peer_availability_sync(decl)) for decl, known in found.peers
        ),
    )
