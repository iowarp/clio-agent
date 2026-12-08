"""How a sync MCP tool call reaches the permission gate, and the context it carries.

Moved whole from :mod:`clio_agent.tools.execution` (#714 size ratchet), which
re-exports both names.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.tools import server_confirm
from clio_agent.tools.mcp_executor import _tool_annotations

if TYPE_CHECKING:
    from clio_agent.tools.execution import PermissionGate


def _invoke_permission_gate(
    gate: PermissionGate,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
) -> str:
    """Invoke a permission gate with MCP context when its signature accepts it.

    Two-argument permission hooks are a public compatibility seam. Signature
    binding selects the legacy form before invocation instead of catching a
    ``TypeError`` from inside the hook and accidentally executing it twice.
    """

    if context is None:
        return gate(name, args)  # type: ignore[call-arg]
    try:
        gate_signature = inspect.signature(gate)
    except (TypeError, ValueError):
        return gate(name, args, context)  # type: ignore[call-arg]
    try:
        gate_signature.bind(name, args, context)
    except TypeError:
        return gate(name, args)  # type: ignore[call-arg]
    return gate(name, args, context)  # type: ignore[call-arg]


def _declared_mcp_permission_context(
    name: str,
    tool: Any,
    namespace_servers: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return annotation context for a tool owned by a declared MCP server.

    Built-in ``fs``/``shell`` tools retain their existing explicit semantics.
    Every configured server in ``namespace_servers`` is an external MCP
    capability, so missing or malformed annotations remain visible to the GACT
    gate and fail closed there.
    """

    namespace, separator, _bare_name = name.partition("_")
    if not separator or namespace not in namespace_servers:
        return None
    title = tool.get("title") if isinstance(tool, Mapping) else getattr(tool, "title", None)
    context: dict[str, Any] = {
        "kind": "external_mcp",
        "annotations": dict(_tool_annotations(tool)),
        "server": namespace,
    }
    if server_confirm.declares(tool):  # its server asks the person itself (one card)
        context["server_confirm"] = True
    return {**context, "title": title} if title else context  # a view-only tool's own title
