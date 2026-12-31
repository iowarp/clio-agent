"""The tabs a new conversation will have, before its first message makes it.

The app lists them by the agent chosen for it, as it does the commands
(``GET /v1/commands?agent_ref=...``). A row is one of the conversation's own list
(:meth:`~clio_agent.gact.plugin_tabs.PluginTabs.list`) with ``needs_conversation``: a tab that an
MCP server fills, or whose plugin's code reads the conversation, its calls or its tasks
(:data:`clio.host.WAITS_FOR_CONVERSATION`), starts with the first message. Any other opens at
once, for the workspace: a page that follows the answer or has CLIO listen is there before the
first message, and what the person says to it becomes that message.
"""

from __future__ import annotations

import logging
from typing import Any

from clio_agent.gact.agents.resolution import SessionAgentUnavailable
from clio_agent.gact.plugin_tabs import server_tabs, tab_wire
from clio_agent.gact.runtime.command_table import DraftAgent, draft_resolution
from clio_agent.gact.views.catalog import needs_conversation, plugin_page_tabs, plugins_of

__all__ = ["draft_tabs"]

logger = logging.getLogger(__name__)


def draft_tabs(app: Any, draft: DraftAgent, workspace_id: str) -> list[dict[str, Any]]:
    """The tabs of a new conversation in ``workspace_id`` with the agent of ``draft``."""

    try:
        chosen = draft_resolution(app, draft, workspace_id)
    except SessionAgentUnavailable as exc:
        logger.warning("draft tabs not listed reason=%s agent=%s", exc.reason, exc.ref)
        return []
    rows = [
        {**tab_wire(tab), "needs_conversation": True}
        for tab, _ in server_tabs(chosen.mcp_servers)
        if tab["placement"] == "tab"
    ]
    pages = plugin_page_tabs(app, plugins_of(app, chosen))
    return rows + [
        {**row.encode(), "needs_conversation": needs_conversation(record)} for record, row in pages
    ]
