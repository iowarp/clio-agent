"""What hooks and CLIO add to a call's result before the model reads it.

The ``PostToolUse`` applier of the ``ToolRuntimeHooks`` bundle lives here, with the two
places a call of CLIO's own meets it: :func:`native_observation` for a built-in's or a
plugin's Python tool's result, and :func:`hook_answer` for a call a ``PreToolUse`` hook
answered in the tool's place (the permission gate's decision says so).

:func:`assemble_model_observation` is the ONE place the boundary builds what the
MODEL reads back from a completed call. It runs three steps in order, all strictly
after the observer recorded the real effect (the durable trace always keeps the
verbatim result):

1. the artifact identity this call's designated outputs were minted under — the
   registry truth the WIRE lane already carries as ``artifact.created`` + a
   ``resource_link`` part, which the model lane was missing entirely (a staged CSV
   the agent could not cite as ``artifact://<artifact-id>``);
2. the sandbox-boundary message published for a confined server's failed call (#1905);
3. the ``PostToolUse`` hook rewrite / deny feedback (:func:`apply_post_tool_hook`).

No step can un-run the effect; each only changes what enters model context.

A result that is not text for the model (a page's call, an agent outside CLIO) keeps its form:
:func:`raw_result` puts what the hooks made of it back into the server's result. A call that
raised meets its hooks in :func:`raised_result`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Optional, Protocol

from clio.hooks.words import CallOrigin, Power
from clio_agent.tools.tool_observation import (
    LegacyToolObserver,
    ToolObserver,
    notify_tool_observer,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HookedResult:
    """What the hooks on a call's result made of it.

    Attributes:
        value: The result, or what a hook put in its place.
        failed: Whether the call counts as failed: its own outcome, or a hook's word for it.
        altered: A hook replaced the result, marked it or added to it.
        replaced: ``value`` is a hook's.
        before: Notes for the agent about what a hook did to the result.
        after: What hooks objected to it or added.
    """

    value: Any
    failed: bool
    altered: bool = False
    replaced: bool = False
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()

    def read(self) -> Any:
        """The result as the agent reads it; its own type is kept when there are no notes."""

        if not self.before and not self.after:
            return self.value
        shown = as_text(self.value)
        return "\n\n".join([*self.before, *([shown] if shown else []), *self.after])


#: What the ``PostToolUse`` hooks of a call made of its result, when they changed it. A
#: script's dispatcher sets a list for each call it makes: the script reads a tool's own
#: value, so it has to be told that a hook put another in its place.
HOOKED_RESULTS: ContextVar[list[HookedResult] | None] = ContextVar(
    "clio_hooked_results", default=None
)
#: Where the calls of this context come from, when it is not the agent's own (``ev.origin``).
CALL_ORIGIN: ContextVar[CallOrigin] = ContextVar("clio_call_origin", default=CallOrigin.agent)
#: The call runs as a part of another call, whose result the hooks see: the original of a tool
#: that a plugin's replaces.
PART_OF_A_CALL: ContextVar[bool] = ContextVar("clio_part_of_a_call", default=False)


class PostToolHook(Protocol):
    """Runs the ``PostToolUse`` hooks at the tool boundary.

    It can never un-run the completed effect: it says what the reader of the result gets.
    ``lacks`` names what this reader cannot take, so that a hook is told so.
    """

    def __call__(
        self,
        name: str,
        args: Mapping[str, Any],
        observation: Any,
        is_error: bool,
        synthetic: bool,
        *,
        lacks: frozenset[Power] = frozenset(),
    ) -> HookedResult: ...


def as_text(observation: Any) -> str:
    """``observation`` as the text a note is added to: a tool of CLIO's own may return data."""

    if isinstance(observation, str):
        return str(observation)
    return json.dumps(observation, ensure_ascii=False, default=str)


def apply_post_tool_hook(
    post_tool: Optional[PostToolHook],
    name: str,
    args: Mapping[str, Any],
    observation: Any,
    *,
    is_error: bool,
    synthetic: bool,
    lacks: frozenset[Power] = frozenset(),
) -> HookedResult:
    """Apply the ``PostToolUse`` hook to the model-visible observation.

    Returns the (possibly rewritten / feedback-appended) result. Runs AFTER the
    real effect completed and can only change what the model sees — never re-invokes
    the tool. A hook failure never breaks the boundary: the ORIGINAL observation
    stands and a structured reason is logged (no silent fallback).
    """

    if post_tool is None or PART_OF_A_CALL.get():
        return HookedResult(observation, is_error)
    try:
        made = post_tool(name, dict(args), observation, is_error, synthetic, lacks=lacks)
        if made.altered and (told := HOOKED_RESULTS.get()) is not None:
            told.append(made)
        return made
    except Exception as exc:  # noqa: BLE001 - a PostToolUse hook must never break the tool boundary
        logger.warning(
            "PostToolUse hook raised; the original observation stands "
            "reason=post_tool_hook_failed tool=%s error=%r",
            name,
            exc,
        )
        return HookedResult(observation, is_error)


def raised_result(
    post_tool: Optional[PostToolHook],
    name: str,
    args: Mapping[str, Any],
    error: Exception,
    *,
    lacks: frozenset[Power] = frozenset(),
) -> HookedResult | None:
    """The hooks' word on a call that raised ``error``; ``None``: the error goes on as it is.

    They get what the agent would read of it: its message and its notes. A stopped call is no
    result. An error of the protocol itself ends the turn, so a hook can look at it only.
    """

    from clio_agent.errors import CancellationError  # noqa: PLC0415
    from clio_agent.tools.mcp_errors import (  # noqa: PLC0415
        MCPProtocolError,
        typed_mcp_protocol_error,
    )

    if isinstance(error, CancellationError):
        return None
    ends = isinstance(error, MCPProtocolError) or typed_mcp_protocol_error(error) is not None
    text = "\n".join([str(error) or type(error).__name__, *getattr(error, "__notes__", ())])
    made = apply_post_tool_hook(
        post_tool,
        name,
        args,
        text,
        is_error=True,
        synthetic=False,
        lacks=frozenset({Power.change, Power.add}) if ends else lacks,
    )
    return made if made.altered and not ends else None


def raw_result(raw: Any, made: HookedResult) -> Any:
    """``raw``, a server's own result, with what the hooks ``made`` of it.

    A replaced result keeps nothing of the first one. Without a ``raw`` one (a hook answered, or
    the call raised) the hooks' value is the result.
    """

    if raw is not None and not made.altered:
        return raw
    import mcp_types  # noqa: PLC0415 - the MCP SDK loads on first use (#702)

    if raw is None and isinstance(made.value, mcp_types.CallToolResult):
        return made.value
    whole = raw is None or made.replaced
    content = (
        [mcp_types.TextContent(type="text", text=as_text(made.value))]
        if whole
        else list(getattr(raw, "content", None) or [])
    )
    content += [mcp_types.TextContent(type="text", text=text) for text in made.after]
    data = made.value if whole else getattr(raw, "structured_content", None)
    return mcp_types.CallToolResult(
        content=content,
        structured_content=dict(data) if isinstance(data, Mapping) else None,
        is_error=made.failed,
        _meta=None if whole else getattr(raw, "meta", None),
    )


def merge_artifact_identity(name: str, observation: Any) -> Any:
    """Merge THIS call's minted artifact identity into the model-visible result.

    The model lane's half of designation-by-result: the mint seam published the
    registry-resolved ids for this call on the observer thread, and this consumes
    them into the structured result the model reads back — so an agent can cite
    ``artifact://<artifact-id>`` for a file a tool just wrote instead of having only
    a path. Non-string observations (a raw MCP-Apps result, a synthesized object)
    pass through untouched.

    The merge lives in the artifacts owner module and is imported LAZILY for the
    same reason ``execution.py``'s grounding hook is: this module is imported during
    ``clio_agent.gact`` package init, so a top-level ``clio_agent.gact.artifacts``
    import would re-enter the half-initialized package. A failure never breaks the
    boundary — the ORIGINAL observation stands, with a typed reason logged.
    """

    if not isinstance(observation, str):
        return observation
    try:
        from clio_agent.gact.artifacts.model_identity import (  # noqa: PLC0415
            merge_call_artifact_identity,
        )

        return merge_call_artifact_identity(observation)
    except Exception as exc:  # noqa: BLE001 - identity enrichment must never break the boundary
        logger.warning(
            "artifact identity merge skipped; the original observation stands "
            "reason=artifact_identity_merge_failed tool=%s error=%r",
            name,
            exc,
        )
        return observation


def merge_result_views(name: str, observation: Any) -> Any:
    """Append the note on the views THIS call's result declared and CLIO showed (RV-D1).

    Imported lazily for the reason :func:`merge_artifact_identity` is.
    """

    from clio_agent.gact.result_views import merge_note  # noqa: PLC0415

    return merge_note(name, observation)


def merge_boundary_message(observation: Any) -> Any:
    """Append THIS call's sandbox-boundary message to the model-visible result (#1905).

    A confined seam that owns its result (the shell, ``run_code``) carries the diagnosis in
    the result itself. A confined stdio MCP server cannot: the tool observer diagnoses its
    failed call and publishes the diagnosis for the call
    (:func:`clio_agent.runtime.sandbox_diagnosis.publish_call_boundary`), and it is
    consumed here, keyed by the observer's call id as the artifact identity is, so the
    model reads why the sandbox refused and how to ask for the folder on every engine.
    The slot is consumed for every call, so a publication never leaks onto the next one.
    """

    from clio_agent.gact.artifacts.observer_bridge import observer_call_id  # noqa: PLC0415
    from clio_agent.runtime.sandbox_diagnosis import take_call_boundary  # noqa: PLC0415

    diagnosis = take_call_boundary(observer_call_id())
    if diagnosis is None or not diagnosis.message or not isinstance(observation, str):
        return observation
    return f"{observation}\n\n{diagnosis.message}"


def merge_egress_refusals(observation: Any) -> Any:
    """Append the egress CLIO's chokepoint refused on this call's channels to its result.

    A refused client sees a bare 403 or a reset; the refusal's host, reason and rule are
    the chokepoint's (:mod:`clio_agent.runtime.net_refusals`). Read once per call.
    """

    from clio_agent.runtime.net_refusals import with_call_notice  # noqa: PLC0415

    if not isinstance(observation, (str, dict)):
        return observation  # a shaped result keeps its shape
    return with_call_notice(observation)


def boundary_error_note(tool_name: str, args: Mapping[str, Any], error: str = "") -> str:
    """The sandbox-boundary message for a call that RAISED, as a note on its error (#1905).

    FastMCP raises a server's error result, so a confined stdio MCP server's refusal never
    reaches :func:`assemble_model_observation`: the boundary adds this message to the
    exception, which every engine renders with its notes. Empty unless a confined child
    served the call and the call was asked to write a local path outside the fence's
    territory (:func:`clio_agent.gact.artifacts.violations.raised_call_boundary`), or its
    ``error`` names one of the person's own sign-in files that is closed to it. Nothing else is
    read from the text: a server's "Permission denied" may come from anywhere, such as a
    remote host it reached.
    """

    from clio_agent.gact.artifacts.violations import raised_call_boundary  # noqa: PLC0415
    from clio_agent.runtime.net_refusals import call_notice  # noqa: PLC0415

    diagnosis = raised_call_boundary(tool_name, args, error)
    notes = (diagnosis.message if diagnosis is not None else "", call_notice())
    return "\n\n".join(note for note in notes if note)


def assemble_model_observation(
    post_tool: Optional[PostToolHook],
    name: str,
    args: Mapping[str, Any],
    observation: Any,
    *,
    is_error: bool,
    synthetic: bool,
) -> HookedResult:
    """Build the model-visible observation for one completed call (the ONE seam).

    Artifact identity first (registry truth about what this call produced), then the
    sandbox-boundary message a confined server's failed call earned
    (:func:`merge_boundary_message`), then clio's own author-independent narrowing disclosure (so the agent is told when a
    result was shaped by an agent-answered elicitation), then the ``PostToolUse``
    hook (a user rewrite must be able to see — and override — the enriched result,
    exactly as it can override the raw one). Returns the observation unchanged when
    no step contributes anything.
    """

    observation = merge_artifact_identity(name, observation)
    observation = merge_boundary_message(observation)
    observation = merge_egress_refusals(observation)
    observation = merge_result_views(name, observation)
    return apply_post_tool_hook(
        post_tool, name, args, observation, is_error=is_error, synthetic=synthetic
    )


def native_observation(
    name: str,
    args: Mapping[str, Any],
    observation: Any,
    *,
    is_error: bool,
    synthetic: bool = False,
    lacks: frozenset[Power] = frozenset(),
) -> HookedResult:
    """A built-in's or plugin Python tool's result after the ``PostToolUse`` hooks.

    Unchanged, its own type kept, when no hook alters it. ``lacks`` is what its reader cannot
    take: a page is told nothing an agent should read.
    """

    from clio_agent.tools.execution import current_tool_runtime  # noqa: PLC0415

    return apply_post_tool_hook(
        current_tool_runtime().post_tool,
        name,
        args,
        observation,
        is_error=is_error,
        synthetic=synthetic,
        lacks=lacks,
    )


def _by(note: str, did: str) -> str:
    """``note`` marked with the hooks that ``did`` this to the call."""

    from clio_agent.injections.marks import said_by  # noqa: PLC0415
    from clio_agent.tools.tool_observation import call_facts  # noqa: PLC0415

    rows = [row for row in (call_facts() or {}).get("hooks") or () if did in row["applied"]]
    return said_by(note, [{**row, "id": row["hook"]} for row in rows])


def arguments_note(args: Mapping[str, Any]) -> str:
    """The note that the call ran with ``args``, which are not the ones the agent wrote."""

    from clio_agent import injections  # noqa: PLC0415
    from clio_agent.tools import harness_notes  # noqa: PLC0415

    changed = harness_notes.hook_note("arguments_changed", arguments=json.dumps(args, default=str))
    injections.note("hook", _by(changed, "change"))
    return changed


def answered_note() -> str:
    """The note that a hook answered and the tool did not run."""

    from clio_agent import injections  # noqa: PLC0415
    from clio_agent.tools import harness_notes  # noqa: PLC0415

    answered = harness_notes.hook_note("tool_answered")
    injections.note("hook", _by(answered, "answer"))
    return answered


def with_notes(notes: Iterable[str], observation: Any) -> Any:
    """``observation`` after ``notes``; unchanged, its type kept, when there are none."""

    said = [note for note in notes if note]
    return "\n\n".join([*said, as_text(observation)]) if said else observation


def hook_answer(
    observer: Optional[ToolObserver | LegacyToolObserver],
    name: str,
    args: Mapping[str, Any],
    result: Any,
) -> None:
    """Record a call a hook answered: it started and completed with ``result``."""

    notify_tool_observer(observer, name, args, "started", None)
    notify_tool_observer(observer, name, args, "completed", None, result)
