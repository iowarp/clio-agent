"""The events of a tool call, and what the hooks on its result do to what the agent reads.

The gate fires ``tool_call`` before it judges a call (:mod:`clio_agent.gact.call_hooks`).
``tool_result`` fires here once the call has a result, an MCP server's and one of CLIO's own
alike. The effect stands: a hook replaces what the agent reads, objects to it or adds to it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from clio._host_records import CALL_PREFIX
from clio.hooks import On
from clio.hooks.events import HookEvent, ToolCallEvent, ToolResultEvent
from clio.hooks.words import CallOrigin, ChangeField, Power
from clio_agent.hooks import engine
from clio_agent.hooks._actions import Pass
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookOutcome, HookRecord
from clio_agent.hooks._points import point_of
from clio_agent.tools.tool_hooks import CALL_ORIGIN, HookedResult, PostToolHook

if TYPE_CHECKING:
    from fastapi import FastAPI


def origin_of(context: Mapping[str, Any] | None = None) -> CallOrigin:
    """Where the call of this context comes from.

    ``context`` is the gate's, which knows a call that an agent outside CLIO asks about.
    """

    from clio_agent.gact.permission_context import (  # noqa: PLC0415 - app layer
        is_external_agent_permission_context,
    )
    from clio_agent.plugin_host._caller import CALLING_PLUGIN  # noqa: PLC0415

    if is_external_agent_permission_context(context):
        return CallOrigin.peer
    return CallOrigin.plugin if CALLING_PLUGIN.get() else CALL_ORIGIN.get()


def says_of_itself(name: str, context: Mapping[str, Any] | None) -> dict[str, Any]:
    """What the tool ``name`` says of itself and where its call comes from, for the event of it.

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
        "origin": origin_of(context),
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
    event: ToolCallEvent,
    *,
    reads: bool,
    ran: frozenset[str],
    judges: bool = False,
    cancel: threading.Event | None,
    check: Callable[[HookEvent], None],
) -> HookOutcome:
    """Fire ``tool_call``.

    Args:
        event: The call.
        reads: With these arguments the call only reads. It then reaches the hooks that say
            what they ``may`` do, and of the others those whose pattern names this very tool.
        ran: The ids of the hooks that saw this call already.
        judges: Only the hooks that judge a call, and programs, which say what they do when
            they run.
        cancel: Set when the turn is stopped.
        check: Raises ``ValueError`` for a call whose arguments the tool cannot take.
    """

    def admit(hook: Hook) -> bool:
        if hook.id in ran:
            return False
        if judges and not hook.configured and hook.pass_at(point_of(event.event)) is Pass.shape:
            return False
        return not reads or hook.may is not None or hook.match.names(event.tool)

    return engine.fire(On.tool_call, event, cancel, admit=admit, check=check)


def after_tool(event: ToolResultEvent, *, lacks: frozenset[Power] = frozenset()) -> HookedResult:
    """Fire ``tool_result`` and give the result as its reader gets it.

    ``lacks`` is what the reader cannot take: a page is told nothing an agent should read, so it
    has no ``add`` and no notes.
    """

    from clio_agent import injections  # noqa: PLC0415 - app layer
    from clio_agent.injections.marks import said_by  # noqa: PLC0415
    from clio_agent.tools.harness_notes import HOOK_MARKER, hook_note  # noqa: PLC0415

    outcome = engine.fire(On.tool_result, event, lacks=lacks)
    if outcome.stopped:
        return HookedResult(event.output, event.is_error)
    assert isinstance(outcome.event, ToolResultEvent)
    result, failed = outcome.event.output, outcome.event.is_error
    fields = {name for record in outcome.records if _acted(record) for name in record.after}
    withheld = any(_acted(record) and record.failure for record in outcome.records)
    replaced = withheld or ChangeField.result in fields
    marked = failed != event.is_error
    who = [record.name for record in outcome.records if _acted(record)]
    before = [said_by(hook_note("result_replaced"), who)] if replaced else []
    before += [said_by(hook_note("result_failed"), who)] if marked and failed else []
    objections, added = outcome.added(objections=True), outcome.added()
    after = (
        [said_by(hook_note("objected", reason=objections), objections.behaviors)]
        if objections
        else []
    )
    after += [said_by(f"{HOOK_MARKER}{added}", added.behaviors)] if added else []
    if Power.add in lacks:
        before = []
    for text in (*before, *after):
        injections.note("hook", text)
    return HookedResult(
        value=result,
        failed=failed,
        altered=replaced or marked or bool(after),
        replaced=replaced,
        before=tuple(before),
        after=tuple(after),
    )


def _acted(record: HookRecord) -> bool:
    return "change" in record.applied


def make_post_tool_hook(app: FastAPI) -> PostToolHook:
    """:func:`after_tool` for the tool runtime of ``app``."""

    def post_tool(
        name: str,
        args: Mapping[str, Any],
        observation: Any,
        is_error: bool,
        synthetic: bool,
        *,
        lacks: frozenset[Power] = frozenset(),
    ) -> HookedResult:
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
            ),
            lacks=lacks,
        )

    return post_tool


__all__ = [
    "after_tool",
    "current_call_reference",
    "fire_tool_call",
    "make_post_tool_hook",
    "origin_of",
    "says_of_itself",
]
