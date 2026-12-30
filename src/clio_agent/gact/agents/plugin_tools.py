"""The Python tools of an agent's plugins, as the agent gets them.

A tool with a parameter annotated ``PluginHost`` gets one for each call
(:func:`clio_agent.plugin_host._tool.with_tool_host`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.agents import toolset_inventory

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Resolution


def python_tools(resolution: Resolution, sources: dict[str, str]) -> list[Any]:
    """The plugins' own tools; one that replaces another is not among them
    (:func:`clio_agent.gact.agents.replaced_tools.with_replacements`)."""

    tools = []
    for row in resolution.tools:
        if row["kind"] not in ("python", "script") or row.get("original"):
            continue
        tools.append(built(row))
        toolset_inventory.register_tool_source(sources, row["name"], f"plugin:{row['plugin']}")
    return tools


def built(row: Mapping[str, Any], *, original: Any = None) -> Any:
    """The tool of one resolution row of kind ``python`` or ``script``.

    Args:
        row: The row.
        original: What ``host.tools.original`` calls, for a tool that replaces another.
    """

    from clio_agent.gact.agents.script_tools import script_tool  # noqa: PLC0415
    from clio_agent.gact.agents.tool_instrumentation import plugin_tool  # noqa: PLC0415
    from clio_agent.plugin_host._tool import with_tool_host  # noqa: PLC0415
    from clio_agent.plugins.code import load_attribute  # noqa: PLC0415
    from clio_agent.tools.declared_timeouts import limited  # noqa: PLC0415

    if row["kind"] == "script":  # its function is in the script that runs the agent
        return script_tool(row)
    spec = load_attribute(row["root"], row["module"], row["attr"])
    read_only = bool(row.get("read_only"))
    function = with_tool_host(
        spec.function,
        str(row["plugin"]),
        str(row.get("own_name") or row["name"]),
        read_only=read_only,
        original=original,
        # What the gate is told of a replacement is kept on its function: one for each agent.
        fresh=bool(row.get("original")),
    )
    return plugin_tool(
        limited(function, row["name"], getattr(spec, "timeout", None), read_only=read_only),
        name=row["name"],
        desc=row["description"] or None,
        read_only=read_only,
        title=str(row.get("title") or getattr(spec, "title", "") or ""),
    )


__all__ = ["built", "python_tools"]
