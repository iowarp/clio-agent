"""Wire-row shaping for MCP route responses (owner module, no-accretion).

``routes/mcp.py`` is at its size-ratchet baseline, so handshake and server-detail
row shapes live here instead of inline in the route. Handshake rows retain
``server/discover`` data and inventory rows shape tools/resources (#1111, #1117), so the
endpoints surface *what* answered — not merely that something did (#1111).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from clio_agent.gact.agents.tool_instrumentation import mcp_tool_title
from clio_agent.gact.permission_gate import _normalize_mcp_tool_annotations

if TYPE_CHECKING:
    from clio_agent.providers.handshake.mcp import MCPServerReport

__all__ = [
    "bundled_server_tool_rows",
    "handshake_server_row",
    "installed_server_row",
    "mcp_inventory_row",
]


def handshake_server_row(report: "MCPServerReport") -> dict[str, Any]:
    """Shape one declared server's handshake report into its wire row.

    Args:
        report: The per-server connectivity + discover report from the probe.

    Returns:
        The JSON-serializable row for the ``/v1/mcp/handshake`` ``servers`` list,
        including the discovered ``protocol_version`` / ``server_version`` /
        ``instructions`` (``None`` when the server did not report them), and
        (#1201) ``execution_era`` / ``execution_downgrade_reason`` -- the latest
        era ANY execution-path connection actually observed for this server,
        which may differ from this probe's own ``protocol_version`` above.
        (#1283, C1-S3) ``extensions`` -- the latest server-declared extension
        identifier SET (:mod:`clio_agent.tools.mcp_extension_registry`'s read
        side). ``None`` means GENUINELY UNOBSERVED (no execution-path connect
        has landed for this server yet) -- distinct from an OBSERVED empty
        list, which a real legacy/v1 server produces every time (the version
        sieve strips ``capabilities.extensions`` there, per
        ``mcp_connection_era.py``'s own contract: "``None`` must never read
        as declares-nothing"). Conflating the two (review round 1, F2) would
        have rendered ``[]`` for EVERY legacy server regardless of whether it
        was ever probed. ``extensions_era`` names the protocol era that
        observation landed on (``None`` alongside an unobserved ``extensions``).
        Previously ``ServerCapabilities.extensions`` was not surfaced on any
        wire row at all (LEG_C2.md avenue 8's finding).
    """

    status = report.to_integration_status()
    era = report.execution_era
    extensions = report.declared_extensions
    from clio_agent.tools.mcp_stderr import stderr_log_for_server  # noqa: PLC0415

    row: dict[str, Any] = {
        "name": report.name,
        "reachable": report.ok,
        "state": status.state.value,
        "transport": report.transport,
        "tools_count": report.tool_count,
        "tools": list(report.tools),
        "error": report.error,
        "latency_ms": report.latency_ms,
        "protocol_version": report.protocol_version,
        "server_version": report.server_version,
        "instructions": report.instructions,
        "execution_era": era.era if era else None,
        "execution_downgrade_reason": era.degrade_reason if era else None,
        "extensions": list(extensions.extensions) if extensions is not None else None,
        "extensions_era": extensions.era if extensions is not None else None,
    }
    stderr_log = stderr_log_for_server(report.name)
    if stderr_log is not None:
        row["stderr_log"] = stderr_log
    return row


def installed_server_row(sid: str, info: dict[str, Any]) -> dict[str, Any]:
    """Shape one runtime-installed third-party MCP server row, including stderr log info."""
    from clio_agent.tools.mcp_redaction import redact_mcp_spec  # noqa: PLC0415
    from clio_agent.tools.mcp_stderr import stderr_log_for_server  # noqa: PLC0415

    name = str(info.get("name", sid))
    row: dict[str, Any] = {
        "id": sid,
        "name": name,
        "status": info.get("status", "unknown"),
        "transport": info.get("transport", "unknown"),
        "tools_count": len(info.get("tools") or []),
        "tools": list(info.get("tools") or []),
        "spec": redact_mcp_spec(info.get("spec", {})),
    }
    stderr_log = stderr_log_for_server(name)
    if stderr_log is not None:
        row["stderr_log"] = stderr_log
    return row


def bundled_server_tool_rows(short_name: str) -> list[dict[str, Any]]:
    """Return catalog-detail tool rows for one bundled in-process MCP server."""
    try:
        from clio_agent.tools.gateway import list_capabilities  # noqa: PLC0415

        capabilities = list_capabilities()
    except Exception:  # noqa: BLE001 - optional gateway introspection degrades to empty
        return []
    return [
        {
            "id": tool.get("name", ""),
            "name": tool.get("name", ""),
            "title": mcp_tool_title(tool),
            "description": tool.get("description") or "",
        }
        for tool in capabilities
        if tool.get("server") == short_name
    ]


def mcp_inventory_row(
    item: Any,
    *,
    kind: Literal["tools", "resources"],
) -> dict[str, Any]:
    """Shape one FastMCP list result for a GACT server-detail inventory."""
    if kind == "tools":
        return {
            "id": item.name,
            "name": item.name,
            "title": mcp_tool_title(item),
            "description": getattr(item, "description", "") or "",
            "annotations": _normalize_mcp_tool_annotations(item),
        }
    if kind == "resources":
        uri = str(getattr(item, "uri", ""))
        return {
            "id": uri or getattr(item, "name", ""),
            "name": getattr(item, "name", "") or uri,
            "description": getattr(item, "description", "") or "",
        }
    raise ValueError(f"unsupported MCP inventory kind: {kind!r}")
