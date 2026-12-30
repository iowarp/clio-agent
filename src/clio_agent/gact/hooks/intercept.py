"""What the result-point hooks do to a completed call.

``run_post_tool`` dispatches ``PostToolUse`` after a tool result, an MCP server's and a
CLIO built-in's alike, and applies the merged outcome to the model-visible observation
only (rewrite, deny feedback, added context); it can never un-run the effect. What a
``PreToolUse`` hook decides about a call travels on the permission gate's
:class:`~clio_agent.gact.gate_decision.GateDecision` (:mod:`clio_agent.gact.call_hooks`).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from clio_agent.gact.hooks.dispatcher import dispatch_post_tool, dispatch_post_tool_batch
from clio_agent.tools.tool_hooks import PostToolHook

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)


def _text(observation: Any) -> str:
    """``observation`` as the text a note is added to (a built-in may return data)."""
    if isinstance(observation, str):
        return observation
    return json.dumps(observation, ensure_ascii=False, default=str)


def run_post_tool(
    name: str,
    args: Mapping[str, Any],
    observation: Any,
    is_error: bool,
    synthetic: bool,
    *,
    session_id: str = "",
    turn_id: str = "",
    cwd: str = "",
    context: Mapping[str, Any] | None = None,
) -> Any:
    """Dispatch ``PostToolUse`` and apply its outcome to the model-visible observation.

    Applies, in order: a hook ``updatedToolOutput`` rewrite (replaces what the model
    sees), then a hook ``deny`` reason appended as FEEDBACK (the effect already ran;
    the deny only informs the model, it never un-runs anything), then any
    ``additionalContext`` the hooks added. Returns the original
    observation unchanged when no PostToolUse hook alters it.
    """

    outcome = dispatch_post_tool(
        name,
        args,
        observation=observation,
        is_error=is_error,
        synthetic=synthetic,
        session_id=session_id,
        turn_id=turn_id,
        cwd=cwd,
        context=context,
    )
    from clio_agent import injections  # noqa: PLC0415
    from clio_agent.tools.harness_notes import HOOK_MARKER, hook_note  # noqa: PLC0415

    result = observation
    if outcome.updated_output:
        note = hook_note("result_replaced")
        injections.note("hook", note)
        result = f"{note}\n\n{outcome.updated_output}"
    if outcome.denied and outcome.reason:
        feedback = hook_note("objected", reason=outcome.reason)
        injections.note("hook", feedback)
        result = f"{shown}\n\n{feedback}" if (shown := _text(result)) else feedback
    if outcome.additional_context:
        # Context a hook adds about this call reaches the model with its result.
        context_note = f"{HOOK_MARKER}{outcome.additional_context}"
        injections.note("hook", context_note)
        result = f"{shown}\n\n{context_note}" if (shown := _text(result)) else context_note
    return result


def make_post_tool_hook(app: "FastAPI") -> PostToolHook:
    """Build the ``PostToolUse`` producer for ``ToolRuntimeHooks.post_tool``.

    A thin session-resolving adapter over :func:`run_post_tool` (logic stays here,
    not in the ``tool_observer`` god-file).
    """

    def post_tool(
        name: str, args: Mapping[str, Any], observation: Any, is_error: bool, synthetic: bool
    ) -> Any:
        from clio_agent.gact.runtime.globals import _resolve_tool_session  # noqa: PLC0415

        sid, current = _resolve_tool_session(app)
        return run_post_tool(
            name,
            args,
            observation,
            is_error,
            synthetic,
            session_id=sid,
            turn_id=str(getattr(current, "current_turn_id", "") or ""),
            cwd=str(getattr(current, "workspace_root", "") or ""),
        )

    return post_tool


def fire_post_tool_batch(
    tools_called: Sequence[Any], *, session_id: str, turn_id: str, cwd: str
) -> None:
    """Fire ``PostToolBatch`` once for a turn's resolved tool round (observation).

    Never raises into turn finalize: an observation hook must never break the turn.
    """

    try:
        dispatch_post_tool_batch(
            {
                "tool_count": len(tools_called),
                "tools": [
                    str((row or {}).get("name") or (row or {}).get("tool") or "")
                    for row in tools_called
                    if isinstance(row, dict)
                ],
            },
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
        )
    except Exception:  # noqa: BLE001 - an observation hook must never break turn finalize
        logger.warning(
            "PostToolBatch dispatch failed reason=post_tool_batch_dispatch_failed session=%s",
            session_id,
        )
