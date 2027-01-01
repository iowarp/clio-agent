"""Bind a selected peer to the current server-owned plugin and workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from clio_agent.gact.external_agents import script_peers
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.plugins import peer_names
from clio_agent.plugins.records import SCRIPT_MARKETPLACE
from clio_agent.plugins.resolve import Resolution


def resolve_bound_cwd(
    *,
    peer_id: str,
    workspace_id: str,
    workspace_root: str,
    requested_cwd: object,
) -> str:
    """Resolve an optional ``cwd`` strictly inside the bound workspace root."""
    if requested_cwd is None or requested_cwd == "":
        return workspace_root
    if not isinstance(requested_cwd, str):
        raise ValueError(f"Requested directory for peer {peer_id!r} must be a string")
    raw = requested_cwd.strip()
    if not raw:
        raise ValueError(f"Requested directory for peer {peer_id!r} must not be blank")
    if "\x00" in raw:
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} is invalid")
    if not workspace_root:
        raise ValueError(
            f"Requested directory {raw!r} for peer {peer_id!r} requires a bound workspace directory"
        )
    try:
        root = Path(workspace_root).resolve()
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"Workspace directory {workspace_root!r} for peer {peer_id!r} is invalid"
        ) from exc
    if not root.is_dir():
        raise ValueError(
            f"Workspace directory {workspace_root!r} for peer {peer_id!r} does not exist"
        )
    try:
        candidate_input = Path(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} is invalid") from exc
    if (candidate_input.drive or candidate_input.root) and not candidate_input.is_absolute():
        raise ValueError(
            f"Requested directory {raw!r} for peer {peer_id!r} must be absolute or "
            "workspace-relative"
        )
    try:
        candidate = (
            candidate_input.resolve()
            if candidate_input.is_absolute()
            else (root / candidate_input).resolve()
        )
    except (OSError, ValueError) as exc:
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} is invalid") from exc
    if not candidate.is_relative_to(root):
        raise ValueError(
            f"Requested directory {raw!r} for peer {peer_id!r} is outside workspace "
            f"{workspace_id!r}"
        )
    if not candidate.exists():
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} does not exist")
    if not candidate.is_dir():
        raise ValueError(f"Requested path {raw!r} for peer {peer_id!r} is not a directory")
    return str(candidate)


def resolve_standalone_cwd(*, peer_id: str, requested_cwd: object) -> str:
    """Resolve an explicit path-only ``cwd``/``repo_path`` with no bound workspace."""
    if requested_cwd is None or requested_cwd == "":
        return ""
    if not isinstance(requested_cwd, str):
        raise ValueError(f"Requested directory for peer {peer_id!r} must be a string")
    raw = requested_cwd.strip()
    if not raw:
        raise ValueError(f"Requested directory for peer {peer_id!r} must not be blank")
    if "\x00" in raw:
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} is invalid")
    try:
        candidate_input = Path(raw)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} is invalid") from exc
    if not candidate_input.is_absolute():
        raise ValueError(
            f"Requested directory {raw!r} for peer {peer_id!r} must be an absolute path "
            "when workspace_id is omitted"
        )
    try:
        candidate = candidate_input.resolve()
    except (OSError, ValueError) as exc:
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} is invalid") from exc
    if not candidate.exists():
        raise ValueError(f"Requested directory {raw!r} for peer {peer_id!r} does not exist")
    if not candidate.is_dir():
        raise ValueError(f"Requested path {raw!r} for peer {peer_id!r} is not a directory")
    return str(candidate)


_resolve_bound_cwd = resolve_bound_cwd


class PeerUnavailable(ValueError):
    """A transport refusal shared by session creation and child admission."""

    def __init__(self, peer_id: str, code: str, message: str) -> None:
        self.code = code or "peer_unavailable"
        super().__init__(f"Peer {peer_id!r} unavailable ({self.code}): {message}")


def peer_binding(
    app: Any,
    resolution: Resolution,
    peer_id: str,
    workspace_id: str,
    *,
    alias: str = "",
    cwd: object = None,
) -> dict[str, Any]:
    """Refuse changed ownership, missing plugins and unavailable transports before dispatch.

    Args:
        app: The server.
        resolution: The agent of the conversation, whose plugins bring the peer.
        peer_id: The peer, by one of its :func:`clio_agent.plugins.peer_names.names`.
        workspace_id: The workspace the conversation is in.
        alias: The name it was started by (:func:`clio_agent.plugins.resolve.peer_targets`).
        cwd: The folder it works in; the workspace's when it is not given.
    """

    selected = [
        (plugin, peer)
        for plugin in resolution.plugins
        if plugin.get("marketplace") != SCRIPT_MARKETPLACE
        for peer in plugin.get("peers", ())
        if peer_id in peer_names.names(peer["id"], plugin["id"], plugin["marketplace"])
    ]
    if own := script_peers.find(resolution, peer_id):
        if selected or not _is_alias(alias, own[1]["subagent"]["id"], own[0]["id"]):
            raise ValueError(f"This conversation has two peers with the id {peer_id!r}")
        try:
            bound = script_peers.binding(app, own)
        except ExternalAgentError as exc:
            raise PeerUnavailable(peer_id, exc.reason, str(exc)) from exc
        return _in_folder(app, bound, workspace_id, alias=alias, cwd=cwd)
    manager = getattr(app.state, "external_agents", None)
    if manager is None:
        raise ValueError("External agents are unavailable on this server")
    if len(selected) > 1:
        keys = [peer_names.key(peer["id"], row["id"], row["marketplace"]) for row, peer in selected]
        raise ValueError(peer_names.ambiguous(peer_id, keys))
    if not selected:
        raise ValueError(f"Peer {peer_id!r} needs one trusted plugin in this conversation")
    ((plugin, peer),) = selected
    # A project's plugin is in the resolutions of that project's conversations alone.
    key = peer_names.key(peer["id"], plugin["id"], plugin["marketplace"])
    decl = manager.get_declaration(key)
    if decl is None or not decl.trusted:
        raise ValueError(f"Peer {peer_id!r} needs one trusted plugin in this conversation")
    if (
        plugin["root"] != decl.plugin_root
        or peer["protocol"] != decl.protocol
        or not _is_alias(alias, decl.subagent_id, decl.plugin_id)
    ):
        raise ValueError(f"The plugin that owns peer {peer_id!r} changed")
    available = manager.check_availability_sync(key)
    if not available.available:
        raise PeerUnavailable(peer_id, available.reason, available.message)
    bound = {
        "id": decl.id,
        "plugin_id": decl.plugin_id,
        "marketplace": decl.marketplace,
        "protocol": decl.protocol,
        "title": decl.title,
        "workspace_mode": decl.workspace_mode,
    }
    return _in_folder(app, bound, workspace_id, alias=alias, cwd=cwd)


def _is_alias(alias: str, subagent_id: str, plugin_id: str) -> bool:
    """Whether ``alias`` starts the peer with this subagent name; one without is the peer itself."""

    return alias in ("", subagent_id, peer_names.key(subagent_id, plugin_id, ""))


def _in_folder(
    app: Any, bound: dict[str, Any], workspace_id: str, *, alias: str, cwd: object
) -> dict[str, Any]:
    """``bound`` with the name it was started by and the folder it works in."""

    peer_id = bound["id"]
    workspace = app.state.workspaces.get(workspace_id) if workspace_id else None
    workspace_root = str(workspace.root_path).strip() if workspace and workspace.root_path else ""
    resolved_cwd = _resolve_bound_cwd(
        peer_id=peer_id,
        workspace_id=workspace_id,
        workspace_root=workspace_root,
        requested_cwd=cwd,
    )
    if not resolved_cwd and bound["workspace_mode"] == "worktree":
        raise ValueError(f"Peer {peer_id!r} needs a workspace directory for worktree isolation")
    return {
        **bound,
        **({"subagent": alias} if alias else {}),
        **({"cwd": resolved_cwd} if resolved_cwd else {}),
    }
