"""The events of a tool call, and what the hooks on its result do to what the agent reads.

The gate fires ``tool_call`` before it judges a call (:mod:`clio_agent.gact.call_hooks`).
``tool_result`` fires here once the call has a result, an MCP server's and one of CLIO's own
alike. The effect stands: a hook replaces what the agent reads, objects to it or adds to it.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio._host_records import CALL_PREFIX
from clio.hooks import On
from clio.hooks.events import ToolCallEvent, ToolResultEvent
from clio.hooks.words import ChangeField
from clio_agent.hooks import engine
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookOutcome
from clio_agent.tools.tool_hooks import PostToolHook

if TYPE_CHECKING:
    from fastapi import FastAPI

#: What the boundary that asks for the result cannot do yet: mark a call as failed.
_RESULT_LACKS = frozenset({ChangeField.failed})


def says_of_itself(name: str, context: Mapping[str, Any] | None) -> dict[str, Any]:
    """What the tool ``name`` says of itself, for the event of its call.

    An MCP server's tool brings its annotations in the gate's ``context``; those of CLIO's own
    are in the catalog. A tool that says nothing counts as the riskier of the two.
    """

    from clio_agent.tools.catalog import (  # noqa: PLC0415 - app layer
        _BUILTIN_ANNOTATIONS,
        annotations_are_read_only,
    )

    said = context.get("annotations") if isinstance(context, Mapping) else None
    if said is None:
        said = _BUILTIN_ANNOTATIONS.get(name)
    told = said if isinstance(said, Mapping) else {}
    return {
        "read_only": annotations_are_read_only(said),
        "destructive": told.get("destructiveHint") is not False,
        "open_world": told.get("openWorldHint") is not False,
    }


def current_call_reference(session_id: str) -> str:
    """``call:<conversation>/<id>`` of the call that is judged or has ended here.

    Its id is the one the call's row in the conversation has, or will have when it starts.
    Empty for a call with no row, as one an agent outside CLIO asks about.
    """

    from clio_agent.gact.artifacts.observer_bridge import current_call_id  # noqa: PLC0415
    from clio_agent.tools.tool_observation import peek_call_identity  # noqa: PLC0415

    name = peek_call_identity() or current_call_id()
    return f"{CALL_PREFIX}{session_id}/{name}" if session_id and name else ""


def fire_tool_call(
    event: ToolCallEvent, *, reads: bool, ran: frozenset[str], cancel: threading.Event | None
) -> HookOutcome:
    """Fire ``tool_call``.

    Args:
        event: The call.
        reads: With these arguments the call only reads. It then reaches the hooks that say
            what they ``may`` do, and of the others those whose pattern names this very tool.
        ran: The ids of the hooks that saw this call already.
        cancel: Set when the turn is stopped.
    """

    def admit(hook: Hook) -> bool:
        if hook.id in ran:
            return False
        return not reads or hook.may is not None or hook.match.names(event.tool)

    return engine.fire(On.tool_call, event, cancel, admit=admit)


def after_tool(event: ToolResultEvent) -> Any:
    """Fire ``tool_result`` and give the result as the agent reads it.

    A replacement comes first, then what a hook objects, then the context hooks added. The
    result keeps its own type when no hook touched it.
    """

    from clio_agent import injections  # noqa: PLC0415 - app layer
    from clio_agent.tools.harness_notes import HOOK_MARKER, hook_note  # noqa: PLC0415

    outcome = engine.fire(On.tool_result, event, lacks=_RESULT_LACKS)
    if outcome.stopped:
        return event.output
    assert isinstance(outcome.event, ToolResultEvent)
    result = outcome.event.output
    if any("change" in record.applied for record in outcome.records):
        note = hook_note("result_replaced")
        injections.note("hook", note)
        result = f"{note}\n\n{_text(result)}"
    objections, added = outcome.added(objections=True), outcome.added()
    said = [hook_note("objected", reason=objections)] if objections else []
    said += [f"{HOOK_MARKER}{added}"] if added else []
    for text in said:
        injections.note("hook", text)
        shown = _text(result)
        result = f"{shown}\n\n{text}" if shown else text
    return result


def _text(observation: Any) -> str:
    """``observation`` as the text a note is added to: a tool of CLIO's own may return data."""

    if isinstance(observation, str):
        return observation
    return json.dumps(observation, ensure_ascii=False, default=str)


def make_post_tool_hook(app: FastAPI) -> PostToolHook:
    """:func:`after_tool` for the tool runtime of ``app``."""

    def post_tool(
        name: str, args: Mapping[str, Any], observation: Any, is_error: bool, synthetic: bool
    ) -> Any:
        from clio_agent.gact.runtime.globals import _resolve_tool_session  # noqa: PLC0415

        sid, current = _resolve_tool_session(app)
        return after_tool(
            ToolResultEvent(
                session_id=sid,
                turn_id=str(getattr(current, "current_turn_id", "") or ""),
                cwd=str(getattr(current, "workspace_root", "") or ""),
                tool_name=name,
                tool_input=dict(args),
                call=current_call_reference(sid),
                output=observation,
                is_error=bool(is_error),
                synthetic=bool(synthetic),
                **says_of_itself(name, None),
            )
        )

    return post_tool


__all__ = [
    "after_tool",
    "current_call_reference",
    "fire_tool_call",
    "make_post_tool_hook",
    "says_of_itself",
]
