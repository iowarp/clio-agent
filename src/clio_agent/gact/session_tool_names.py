"""The tools a new session's settings may name: those its agent has.

``tools.permissions`` and ``tools.callers`` (:mod:`clio_agent.gact.session_settings`) name
tools. A misspelled name there changes nothing, and a ``deny`` that protects nothing looks
like one that does, so a session whose settings name a tool its agent does not have is
refused before it exists, with the nearest names.

What counts as the agent's: the tools of its plugins and of its subagents' plugins (the
settings apply to the whole session tree), the tools of their MCP servers, and CLIO's own
built-in tools. A server's tools are known from its running definition, or from the listing
its plugin ships; a name of a server with neither is accepted as it is, and the trace says
``tool_setting_unmatched`` if it matches nothing.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.session_settings import EVERY_OTHER_TOOL, SESSION_SETTINGS_KEY, SettingRefused
from clio_agent.tools.tool_settings import RUN_CODE_TOOL

#: Typed reason: the settings name a tool the agent does not have.
SETTING_TOOL_UNKNOWN = "session_setting_tool_unknown"
_KEYS = ("tools.permissions", "tools.callers")
#: Tools the agent's loop adds itself; no registry lists them.
_LOOP_TOOLS = frozenset({"submit", "search_tools", "load_skill", "spawn_skill_task", RUN_CODE_TOOL})


def _listed(root: str, server: str) -> set[str]:
    """The tools a plugin's ``tools.json`` gives its MCP server ``server``."""

    try:
        data = json.loads((Path(root) / "tools.json").read_text(encoding="utf-8"))
        by_server = data.get("servers")
        rows = by_server.get(server) if isinstance(by_server, dict) else data.get("tools")
        return {f"{server}_{row['name']}" for row in rows or []}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return set()  # no listing: the server's tools are not known before it runs


def _subagent_plugins(app: Any, resolution: Any) -> list[Any]:
    """The records of the plugins the agent's subagents carry, requirements included."""

    from clio.versions import PluginRef  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    waiting = [ref for row in resolution.subagents for ref in row.get("plugins") or []]
    if not waiting:
        return []
    records = plugin_service(app).store.records()
    found: dict[str, list[Any]] = {}
    while waiting:
        plugin_id = PluginRef.parse(waiting.pop()).id
        if plugin_id in found:
            continue
        found[plugin_id] = [row for row in records if row.id == plugin_id]
        for record in found[plugin_id]:
            waiting += [*record.requires, *record.members]
    return [record for rows in found.values() for record in rows]


def _agents_tools(app: Any, resolution: Any) -> tuple[set[str], set[str]]:
    """The agent's tools by name, and its servers whose tools are not known."""

    from clio_agent.gact.agents.native_tool_registry import NATIVE_TOOL_NAMES  # noqa: PLC0415
    from clio_agent.gact.tool_settings_discovery import (  # noqa: PLC0415
        builtin_gateway_definitions,
    )
    from clio_agent.gact.tool_settings_page import _mcp_definitions  # noqa: PLC0415

    names = {*resolution.tool_names, *NATIVE_TOOL_NAMES, *_LOOP_TOOLS}
    servers = {name: str(row.get("root") or "") for name, row in resolution.mcp_servers.items()}
    for record in _subagent_plugins(app, resolution):
        names |= {tool.name for tool in record.tools}
        servers |= dict.fromkeys(record.mcp_servers, record.root)
    defined = {*_mcp_definitions(app), *builtin_gateway_definitions()}
    unknown: set[str] = set()
    for server, root in servers.items():
        tools = {name for name in defined if name.startswith(f"{server}_")} | _listed(root, server)
        names |= tools
        if not tools:
            unknown.add(server)
    return names, unknown


def refuse_unknown_tools(app: Any, metadata: Mapping[str, Any], resolution: Any) -> None:
    """Refuse the settings in a new session's ``metadata`` that name a tool its agent lacks.

    Raises:
        SettingRefused: ``session_setting_tool_unknown``, with the nearest names.
    """

    from clio_agent.gact.code_mode.stubs import owning_server  # noqa: PLC0415

    settings = metadata.get(SESSION_SETTINGS_KEY) or {}
    named = {name for key in _KEYS for name in settings.get(key) or {}} - {EVERY_OTHER_TOOL}
    if not named:
        return
    known, unlisted = _agents_tools(app, resolution)
    unknown = [n for n in sorted(named - known) if not owning_server(n, unlisted)]
    if not unknown:
        return
    nearest = {name: _nearest(name, known) for name in unknown}
    shown = "; ".join(
        f"{name!r}" + (f" (did you mean {' or '.join(near)}?)" if near else "")
        for name, near in nearest.items()
    )
    raise SettingRefused(
        SETTING_TOOL_UNKNOWN,
        f"the tool settings name {shown}, which this agent does not have. Correct the name, "
        "or add the plugin that brings the tool",
        tools=unknown,
        nearest=nearest,
    )


def _nearest(name: str, known: Iterable[str]) -> list[str]:
    return difflib.get_close_matches(name, sorted(known), n=3, cutoff=0.6)


__all__ = ["SETTING_TOOL_UNKNOWN", "refuse_unknown_tools"]
