"""Distinguish conversation branches from sessions owned by an agent, lookup or page."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

SessionKind = Literal["conversation", "branch", "agent", "lookup", "page", "code"]


def session_kind(session: Any) -> SessionKind:
    """Classify persisted records, including forks created before kind was recorded."""
    metadata = getattr(session, "metadata", {})
    metadata = metadata if isinstance(metadata, Mapping) else {}
    agent = getattr(session, "agent", {})
    agent = agent if isinstance(agent, Mapping) else {}
    if metadata.get("side_session"):
        return "lookup"
    if metadata.get("plugin_page"):
        # The host-owned context of a plugin's navigation page (gact.plugin_pages).
        return "page"
    if metadata.get("session_type") == "agent_task" or agent.get("mode") == "subagent":
        return "agent"
    if metadata.get("session_kind") == "code":
        return "code"
    if metadata.get("session_kind") == "branch":
        return "branch"
    if getattr(session, "parent_session_id", ""):
        # Historical forks used the default main agent; other child records
        # remain managed sessions until their ownership is known.
        return "branch" if agent.get("id") == "main" else "agent"
    return "conversation"


def code_identity(session: Any) -> dict[str, str] | None:
    """The engine, repository, worktree and branch a Code session works in, else None."""
    if session_kind(session) != "code":
        return None
    code = (getattr(session, "metadata", None) or {}).get("code")
    if not isinstance(code, Mapping):
        return None
    return {
        key: str(code.get(key) or "")
        for key in ("engine_id", "repo_root", "worktree_path", "branch")
    }
