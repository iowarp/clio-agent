"""Observer lifecycle integration for declared tool results and stream state."""

from __future__ import annotations

import ast
import json
import logging
import re
from collections.abc import Mapping
from typing import Any

from clio_agent.gact.events import Event
from clio_agent.gact.tool_result_presentation import ToolPresentation
from clio_agent.tools.tool_observation import REFUSED_BY

logger = logging.getLogger(__name__)


def _combine_message_detail(mapping: Mapping[str, Any]) -> str:
    """Keep ``detail`` alongside a generic ``message`` without duplicating it."""

    raw_message = mapping.get("message")
    raw_detail = mapping.get("detail")
    message = raw_message.strip() if isinstance(raw_message, str) else ""
    detail = raw_detail.strip() if isinstance(raw_detail, str) else ""
    if message and detail and detail not in message:
        return f"{message} ({detail})"
    return message or detail


def _human_execution_error(error: str) -> str:
    """Project a structured execution failure to a useful primary message.

    The unmodified error remains on the tool invocation for technical details.
    """

    payload_text = re.sub(r"^\s*\d{3}:\s*", "", error.strip())
    payload: Any = None
    for loader in (json.loads, ast.literal_eval):
        try:
            payload = loader(payload_text)
        except (ValueError, SyntaxError):
            continue
        break
    if not isinstance(payload, Mapping):
        return error.strip()
    envelope = payload.get("error", payload)
    if not isinstance(envelope, Mapping):
        return error.strip()
    code = str(envelope.get("error") or "")
    details = envelope.get("details", {})
    detail_map = details if isinstance(details, Mapping) else {}
    if code == "session_recall_policy_denied":
        if detail_map.get("policy_decision") == "deny_other_workspace":
            return (
                "This session belongs to another workspace and is not accessible "
                "from the current workspace."
            )
        return "This memory request is outside the permitted session and workspace scope."
    message = _combine_message_detail(envelope)
    return message or error.strip()


def _result_error_message(result: Any) -> str:
    """Return a tool-declared human message without exposing its envelope."""

    if not isinstance(result, Mapping):
        return ""
    message = _combine_message_detail(result)
    if message:
        return message
    envelope = result.get("error")
    if isinstance(envelope, Mapping):
        nested = _combine_message_detail(envelope)
        if nested:
            return nested
    return ""


def _presenter_explained_task_failure(result: Any, presentation: Mapping[str, Any]) -> bool:
    """A settled task failed on its own reply's facts, and the presenter shows them.

    A native task envelope says only ``status=failed`` (a shell exited non-zero).
    When the reply inside carries no error of its own and the tool's presenter
    already declared the failure from that reply (a terminal with its exit code
    and output), a generic "Request failed: status=failed" block adds nothing.
    """
    from clio_agent.tools.result_errors import structured_tool_result_error
    from clio_agent.tools.task_envelope import settled_tool_result

    reply = settled_tool_result(result)
    return (
        reply is not None
        and presentation.get("status") == "failed"
        and structured_tool_result_error(reply) is None
    )


def starting_presentation(name: str, args: Mapping[str, Any]) -> dict[str, Any] | None:
    """Resolve native or MCP running presentation at the observer-only boundary."""
    from clio_agent.gact.agents.tool_instrumentation import present_native_start
    from clio_agent.tools.tool_presentation import starting_presentation as mcp_start

    native = present_native_start(name, args)
    return native if native is not None else mcp_start(name, args)


def publish_presentation_delta(app: Any, sid: str, payload: dict[str, Any]) -> None:
    """Retain an append in the live snapshot and publish its ordered delta."""
    delta = payload.get("presentation_delta")
    if delta is None:
        return
    for part in getattr(app.state, "live_assistant_parts", {}).get(sid, []):
        if part.call_id == payload["call_id"] and part.type == "tool_call":
            for block in (part.presentation or {}).get("blocks", []):
                if block["id"] == delta["block_id"]:
                    block["text"] = payload["output_stream"]
    app.state.bus.publish(Event(type="tool.presentation.delta", session_id=sid, payload=delta))


def completed_presentation(
    name: str,
    args: Mapping[str, Any],
    result: Any,
    structured: Any,
    terminal_output: str,
    *,
    error: str | None = None,
    outcome: str | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Prepare the observer view; failures cannot alter the tool's result or status.

    ``outcome`` (``denied`` or ``cancelled``) is an unsuccessful call that is not the
    tool's failure: the view says it was not run, or was stopped, rather than failed. A
    denied call also says what blocked it when no person did (``REFUSED_BY``).
    """
    from clio_agent.gact.agents.tool_instrumentation import present_native_result
    from clio_agent.tools.tool_presentation import present_mcp_result

    try:
        inline_presentation = result.get("presentation") if isinstance(result, Mapping) else None
        presentation = inline_presentation if isinstance(inline_presentation, Mapping) else None
        if presentation is not None:
            result = {key: value for key, value in result.items() if key != "presentation"}
        if presentation is None:
            presentation = present_native_result(name, args, result, structured)
        if presentation is None:
            presentation = present_mcp_result(name, args, result)
        presentation = ToolPresentation.model_validate(presentation).model_dump(exclude_none=True)
        if error:  # why there is no result is said below
            presentation["blocks"] = [
                block for block in presentation["blocks"] if block["id"] != "missing"
            ]
        if error and outcome in {"cancelled", "denied"}:
            presentation["status"] = outcome
            presentation["summary"] = ""
            if outcome == "denied" and (decided_by := REFUSED_BY.get()):
                # What blocked it when no person did, read after "Denied" (the mode, a rule).
                presentation["blocks"].append(
                    {
                        "id": "permission-decision",
                        "type": "text",
                        "label": "Decision",
                        "text": decided_by,
                    }
                )
            presentation["blocks"].append(
                {
                    "id": "execution-outcome",
                    "type": "text",
                    "label": "Not run" if outcome == "denied" else "Stopped",
                    "severity": "warning",
                    "text": _human_execution_error(error)
                    if outcome == "denied"
                    else "Stopped before it finished; no result was returned.",
                }
            )
        elif error:
            explained = _presenter_explained_task_failure(result, presentation)
            presentation["status"] = "failed"
            if not explained:
                # A presenter that declared the failure from the reply wrote its summary
                # knowing it failed (a timed-out shell names its limit); keep that one.
                presentation["summary"] = ""
            if not explained and not any(
                block.get("severity") == "error" for block in presentation["blocks"]
            ):
                presentation["blocks"].append(
                    {
                        "id": "execution-error",
                        "type": "text",
                        "label": "Request failed",
                        "severity": "error",
                        "text": _result_error_message(result)
                        # A failed MCP result's text twin is dropped; its structured value
                        # carries the tool's own reason.
                        or _result_error_message(structured)
                        or _human_execution_error(error),
                    }
                )
        if terminal_output:
            for block in presentation["blocks"]:
                if block["type"] == "terminal":
                    block["text"] = terminal_output
        _bound_presentation_blocks(presentation)
    except Exception:
        logger.exception("Tool presentation failed: %s", name)
        presentation = {"summary": "", "blocks": [], "diagnostic": "presentation_failed"}
    return result, presentation


def _bound_presentation_blocks(presentation: dict[str, Any]) -> None:
    """Bound oversized text/detail fields on presentation blocks (head+tail, schema-safe)."""
    from clio_agent.tools.mcp_result_projection import (  # noqa: PLC0415
        head_tail_preview,
        transcript_tool_result_chars,
    )

    blocks = presentation.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        return
    limit = transcript_tool_result_chars()
    for block in blocks:
        if not isinstance(block, dict):
            continue
        for field in ("text", "detail"):
            value = block.get(field)
            if isinstance(value, str) and len(value) > limit:
                block[field] = head_tail_preview(value, limit)
