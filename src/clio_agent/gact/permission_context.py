"""External MCP permission context and compatibility hook invocation."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.runtime.grant_resolver import EXTERNAL_MCP_CONTEXT_KIND

_EXTERNAL_MCP_PERMISSION_CONTEXT_KIND = EXTERNAL_MCP_CONTEXT_KIND
EXTERNAL_AGENT_PERMISSION_CONTEXT_KIND = "external_agent"

_EXTERNAL_AGENT_REPORTED_SUBJECTS: dict[str, str] = {
    "read": "external agent read request (peer-reported)",
    "search": "external agent search request (peer-reported)",
    "fetch": "external agent fetch request (peer-reported)",
    "edit": "external agent edit request (peer-reported)",
    "delete": "external agent delete request (peer-reported)",
    "move": "external agent move request (peer-reported)",
    "execute": "external agent command execution request (peer-reported)",
    "think": "external agent think request (peer-reported)",
    "switch_mode": "external agent mode-switch request (peer-reported)",
}
_EXTERNAL_AGENT_FALLBACK_SUBJECT = "external agent tool request (unclassified)"


def _normalize_mcp_tool_annotations(tool: Any) -> dict[str, Any] | None:
    """Return a JSON-compatible MCP annotation mapping from a listed tool.

    FastMCP currently exposes ``annotations`` as an MCP Pydantic model, while
    tests and persisted descriptor rows commonly use plain mappings. Unknown
    shapes normalize to ``None``; external-MCP classification treats that as
    missing evidence and therefore requires permission.
    """

    from clio_agent.tools.catalog import normalize_mcp_annotations  # noqa: PLC0415

    return normalize_mcp_annotations(tool)


def _external_mcp_permission_context(annotations: Any) -> dict[str, Any]:
    """Build the explicit gate context for one external MCP tool call."""

    return {
        "kind": _EXTERNAL_MCP_PERMISSION_CONTEXT_KIND,
        "annotations": annotations,
    }


def _invoke_permission_gate(
    gate: Any,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any],
    *,
    changeable: bool = True,
) -> GateDecision:
    """Invoke a gate with context while retaining legacy two-argument hooks.

    Signature binding preserves the documented two-argument custom-hook seam
    without catch-and-retry accidentally invoking a failing gate twice.

    Args:
        gate: The gate.
        name: The tool.
        args: The call's arguments.
        context: What the gate is told about the call.
        changeable: The caller runs the arguments the decision returns, or takes the answer
            it carries. ``False`` for a caller that only wants a verdict: the gate then
            refuses a call a hook changed or answered (``hook_change_unsupported``).
    """

    keywords = {} if changeable else {"changeable": False}
    offered: list[tuple[tuple[Any, ...], dict[str, Any]]] = [
        ((name, args, context), keywords),
        ((name, args, context), {}),
        ((name, args), {}),
    ]
    try:
        gate_signature = inspect.signature(gate)
    except (TypeError, ValueError):
        return GateDecision.of(gate(name, args, context, **keywords))
    for positional, named in offered[:-1]:
        try:
            gate_signature.bind(*positional, **named)
        except TypeError:
            continue
        return GateDecision.of(gate(*positional, **named))
    positional, named = offered[-1]
    return GateDecision.of(gate(*positional, **named))


def _is_external_mcp_permission_context(context: Mapping[str, Any] | None) -> bool:
    return bool(
        isinstance(context, Mapping)
        and context.get("kind") == _EXTERNAL_MCP_PERMISSION_CONTEXT_KIND
    )


def is_external_agent_permission_context(context: Mapping[str, Any] | None) -> bool:
    return bool(
        isinstance(context, Mapping)
        and context.get("kind") == EXTERNAL_AGENT_PERMISSION_CONTEXT_KIND
    )


def external_agent_action_subject(context: Mapping[str, Any] | None) -> str:
    """Describe an external-agent permission request from its peer-reported kind.

    Uses a closed allowlist and explicitly labels the kind as peer-reported
    rather than host-verified, so read/edit/other requests are not mislabelled
    as destructive built-in tools and untrusted peer text cannot inject
    arbitrary wording or weaken enforcement.
    """

    reported = ""
    if isinstance(context, Mapping):
        raw_kind = context.get("reported_kind")
        if isinstance(raw_kind, str):
            reported = raw_kind.strip().lower()
    return _EXTERNAL_AGENT_REPORTED_SUBJECTS.get(reported, _EXTERNAL_AGENT_FALLBACK_SUBJECT)
