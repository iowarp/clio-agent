"""Model-facing DSPy tools for discovered MCP tool definitions.

Moved whole from :mod:`clio_agent.tools.execution` (#714 size ratchet), which
re-exports these names.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.tools import task_call_context as task_calls
from clio_agent.tools import task_descriptions
from clio_agent.tools.mcp_executor import _tool_input_schema, _tool_visible_to_model

if TYPE_CHECKING:
    import dspy


# Marker on a tool CALLABLE whose execution path already reaches the observer
# (stamped by _make_dspy_tool below and by gact.agents.tool_instrumentation), so
# the default-on instrumentation seam never double-notifies a call.
TOOL_OBSERVED_ATTR = "_clio_tool_observed"
#: The executor that a bridged tool's callable calls.
EXECUTOR_ATTR = "_clio_executor"


def _make_dspy_tools(
    mcp_tools: Mapping[str, Any],
    call_tool: Callable[[str, Mapping[str, Any]], str],
) -> list[dspy.Tool]:
    """Convert discovered MCP tool definitions to DSPy Tool objects."""
    return [
        _make_dspy_tool(name, mcp_tool, call_tool)
        for name, mcp_tool in mcp_tools.items()
        if _tool_visible_to_model(name, mcp_tool)
    ]


def _make_dspy_tool(
    name: str,
    mcp_tool: Any,
    call_tool: Callable[[str, Mapping[str, Any]], str],
) -> dspy.Tool:
    # Keep DSPy off the agent-less desktop startup path until a tool is constructed.
    from clio_agent.tools.dspy_mcp_tool import MCPBoundTool, bind_input_contract

    description = task_descriptions.mcp_task_description(mcp_tool, fallback=name)

    def tool_fn(**kwargs: Any) -> str:
        return call_tool(name, kwargs)

    tool_fn.__name__ = name
    tool_fn.__doc__ = description
    # Bridged calls notify here; prevent instrumentation from adding a duplicate.
    setattr(tool_fn, TOOL_OBSERVED_ATTR, True)
    # A plugin's tool in the place of this one is judged by what its server says of it.
    setattr(tool_fn, EXECUTOR_ATTR, getattr(call_tool, "__self__", None))
    from clio_agent.gact.agents.tool_instrumentation import stamp_mcp_tool_title  # noqa: PLC0415

    stamp_mcp_tool_title(tool_fn, mcp_tool)

    properties = task_calls.task_arguments(_tool_input_schema(mcp_tool).get("properties", {}))

    tool = MCPBoundTool(func=tool_fn, name=name, desc=description, args=properties)
    return bind_input_contract(tool, _tool_input_schema(mcp_tool))
