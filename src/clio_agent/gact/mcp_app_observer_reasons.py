"""Typed, non-silent skip-reason ledger for the MCP Apps observer (#1308).

``gact/mcp_apps.py``'s auto-firing observer (``_make_mcp_app_observer``) has
three early-return gates -- no declared ``resourceUri``, an ``isError``
result, no resolvable session -- that used to drop a ui-bearing tool result
with ZERO trace. The live #1308 symptom (a real session turn's ui-bearing
tool call succeeded, the turn went idle, and no ``mcp_app`` Part landed) was
undiagnosable for exactly that reason.

This is a NEW owner module (no-accretion: ``mcp_apps.py`` is already large)
mirroring ``tools.execution``'s
``_TOOL_RUNTIME_REASON_DEFINITIONS`` / ``_emit_tool_runtime_reason``
reason-catalog style: a typed definition and a ``stream_audit`` JSONL row -- the same
reason-reaches-the-trace contract the ``stream_fallback`` catalog
(``gact/streaming.py``) established for degraded live-delivery paths.

Severity (Opus review, #1308 F1): the observer runs after
EVERY successful MCP tool call, not just App ones, so
``mcp_app_skipped_no_resource_uri`` is the OVERWHELMING majority reason (an
ordinary, non-App tool call -- not a real degradation) while
``mcp_app_skipped_no_session`` is the rare diagnostic signal #1308 actually
needed. Logging every reason at ``WARNING`` flooded logs with a misleading
"dropped" line for the common case, so logging is routed by the reason's OWN declared ``severity``
(``info`` -> ``logger.info``, never ``logger.warning``, and its message never
claims something was "dropped" -- nothing was, this is the normal path).
"""

from __future__ import annotations

import logging
from typing import Any

from clio_agent.runtime.stream_audit import stream_audit

logger = logging.getLogger(__name__)


_MCP_APP_OBSERVER_SKIP_REASON_DEFINITIONS: dict[str, dict[str, Any]] = {
    "mcp_app_skipped_no_resource_uri": {
        "severity": "info",
        "detail": (
            "the mounted tool definition carries no ui://-scheme resourceUri in "
            "its _meta.ui -- either the tool was never declared as an MCP App, "
            "or the discovered definition reaching this call is stale/incomplete"
        ),
    },
    "mcp_app_skipped_view_only_call": {
        "severity": "info",
        "detail": (
            "a view called a tool only views see (visibility without model); the call "
            "feeds the view that made it and opens no new view"
        ),
    },
    "mcp_app_skipped_error_result": {
        "severity": "info",
        "detail": (
            "the tool call's result carried isError=true; no App is registered for a failed call"
        ),
    },
    "mcp_app_skipped_no_session": {
        "severity": "warning",
        "detail": (
            "no active or recent session resolved for this tool call; the App "
            "result cannot be attributed to a session and is dropped"
        ),
    },
}

#: A bespoke log-message TEMPLATE for a reason whose generic "dropped" wording
#: would mislead (Opus review, #1308 F1) -- ``no_resource_uri`` is the NORMAL
#: shape of an ordinary, non-App tool call, not a degradation. Any reason
#: without an entry here falls back to ``_DEFAULT_SKIP_LOG_TEMPLATE``.
_MCP_APP_OBSERVER_SKIP_LOG_TEMPLATES: dict[str, str] = {
    "mcp_app_skipped_no_resource_uri": (
        "MCP App observer: tool=%s call declares no App resourceUri (the "
        "ordinary, non-App shape) reason=%s detail=%s"
    ),
}
_DEFAULT_SKIP_LOG_TEMPLATE = "MCP App result dropped tool=%s reason=%s detail=%s"


def record_observer_skip(reason: str, **fields: Any) -> dict[str, Any]:
    """Record a typed reason for a dropped ui-bearing tool result (#1308).

    Every early return in ``mcp_apps._make_mcp_app_observer``'s ``observe``
    calls this instead of a bare ``return`` -- the degradation reaches a
    severity-routed logger call (see module docstring) and the ``stream_audit``
    JSONL sink, never silently.
    """

    definition = _MCP_APP_OBSERVER_SKIP_REASON_DEFINITIONS.get(reason)
    if definition is None:
        raise ValueError(f"Unknown MCP App observer skip reason: {reason}")
    payload: dict[str, Any] = {"reason": reason, **definition, **fields}
    stream_audit("mcp_app_observer_skip", **payload)
    log = logger.warning if definition["severity"] == "warning" else logger.info
    template = _MCP_APP_OBSERVER_SKIP_LOG_TEMPLATES.get(reason, _DEFAULT_SKIP_LOG_TEMPLATE)
    log(template, fields.get("tool", ""), reason, definition["detail"])
    return payload


__all__ = [
    "record_observer_skip",
]
