"""Bind a selected peer to the current server-owned plugin and workspace."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from clio_agent.plugins.resolve import Resolution


def _scoped_workspace_cwd(workspace_root: str, requested_cwd: str) -> str:
    """Keep a requested directory only when it resolves inside the bound workspace."""
    raw = requested_cwd.strip()
    if not raw:
        return workspace_root
    try:
        root = Path(workspace_root).resolve()
        candidate_input = Path(raw)
        candidate = (
            candidate_input.resolve()
            if candidate_input.is_absolute()
            else (root / candidate_input).resolve()
        )
        if candidate.is_relative_to(root) and candidate.is_dir():
            return str(candidate)
    except (OSError, ValueError):
        pass
    return workspace_root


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
    cwd: str = "",
) -> dict[str, Any]:
    """Refuse changed ownership, missing plugins and unavailable transports before dispatch."""

    selected = [row for row in resolution.plugins if row.get("peer", {}).get("id") == peer_id]
    manager = getattr(app.state, "external_agents", None)
    if manager is None:
        raise ValueError("External agents are unavailable on this server")
    decl = manager.get_declaration(peer_id)
    if len(selected) != 1 or decl is None or not decl.trusted:
        raise ValueError(f"Peer {peer_id!r} needs one trusted plugin in this conversation")
    plugin = selected[0]
    if (
        plugin["id"] != decl.plugin_id
        or plugin["marketplace"] != decl.marketplace
        or plugin["root"] != decl.plugin_root
        or plugin["peer"]["protocol"] != decl.protocol
        or (alias and alias != decl.subagent_id)
    ):
        raise ValueError(f"The plugin that owns peer {peer_id!r} changed")
    available = manager.check_availability_sync(peer_id)
    if not available.available:
        raise PeerUnavailable(peer_id, available.reason, available.message)
    workspace = app.state.workspaces.get(workspace_id) if workspace_id else None
    if workspace and workspace.root_path:
        cwd = _scoped_workspace_cwd(str(workspace.root_path), cwd)
    if not cwd and decl.workspace_mode == "worktree":
        raise ValueError(f"Peer {peer_id!r} needs a workspace directory for worktree isolation")
    return {
        "id": decl.id,
        "plugin_id": decl.plugin_id,
        "protocol": decl.protocol,
        "title": decl.title,
        "workspace_mode": decl.workspace_mode,
        **({"subagent": alias} if alias else {}),
        **({"cwd": cwd} if cwd else {}),
    }
