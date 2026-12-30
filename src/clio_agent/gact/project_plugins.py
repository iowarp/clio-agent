"""Which project's plugin files a workspace or a conversation has.

A project's plugins (``.clio-agent/shared/plugins/``) are read by the server its agent runs on.
A workspace of another computer has the same path there and nothing to do with that path here,
so it has none of them on this server.
"""

from __future__ import annotations

from typing import Any

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.plugins.personal import PersonalPlugins


def workspace_project(app: Any, workspace_id: str) -> str | None:
    """The folder of a workspace on this computer; ``None`` when it has none here."""

    workspace = app.state.workspaces.get(workspace_id) if workspace_id else None
    if workspace is None or workspace.connection_id != "local":
        return None
    return workspace.root_path or None


def session_project(app: Any, session_id: str) -> str | None:
    """The folder of the project a conversation works in, as :func:`workspace_project`."""

    session = app.state.sessions.get(session_id) if session_id else None
    return workspace_project(app, session.workspace_id) if session is not None else None


def session_plugins(app: Any, session_id: str) -> PersonalPlugins:
    """The plugin files of a conversation: the person's own, and its project's."""

    return PersonalPlugins(plugin_service(app).store, session_project(app, session_id))


__all__ = ["session_plugins", "session_project", "workspace_project"]
