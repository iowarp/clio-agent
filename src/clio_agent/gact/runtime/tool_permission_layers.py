"""The permission gate's layers for one tool call, in one place (owner module, TD53).

Order, highest first:

1. **deny from any layer**: a person's rule or the tool's default permission;
2. **the person's rules** (``/v1/policies``: the tools page, "allow for this
   session/workspace" answers, rules saved by hand);
3. **the tool's default permission**: the session's own ``tools.permissions``
   (:mod:`clio_agent.gact.session_settings`), the deployment's, else the plugin's declaration (:mod:`clio_agent.gact.agents.tool_settings`).
   Where nothing confines a plugin's own process, its tools ask, whatever it says of them
   (:func:`unconfined`);
4. **the approval mode** (``default_decision`` in :mod:`clio_agent.gact.permission_gate`)
   and the script grant of a ``run_code`` call.

So a plugin can keep ``send_email`` on ``ask`` in ``auto-edits``, and ``bypass`` still
skips a default's question but never a deny. A person's own ``ask`` rule asks even in
``bypass``, as before. A tool with no default and no rule keeps what its annotations
imply: read-only calls run, others go to the approval mode.

The gate (:func:`clio_agent.gact.permission_gate._make_permission_gate`) asks
:func:`decide` for every call, nested ``run_code`` calls included, and records the
returned typed reason.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.code_task_context import question_cancel_token
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.runtime.conversation_rules import rules_for
from clio_agent.gact.runtime.permission_actions import POLICY_ALLOWING
from clio_agent.tools.argument_check import native_schema, problem_with

__all__ = [
    "REASON_DEFAULT_ALLOW",
    "REASON_DEFAULT_DENY",
    "REASON_UNCONFINED",
    "TOOL_DEFAULT_UNRESOLVED",
    "Layered",
    "answered",
    "decide",
    "hooked_here",
    "native_gate",
    "person_answered",
    "person_rule",
    "tool_default",
    "unconfined",
]

logger = logging.getLogger(__name__)

#: Typed audit reasons for a call the tool's default permission decided.
REASON_DEFAULT_DENY = "tool_default_deny"
REASON_DEFAULT_ALLOW = "tool_default_allow"
#: Typed reason on the question about a tool that would run without one if this computer could
#: confine its plugin: what the plugin says of the tool is then only its word.
REASON_UNCONFINED = "plugin_unconfined"
#: Typed reason: the session's resolution could not be read, so only the deployment's
#: ``tools.permissions`` supplied a default for this call.
TOOL_DEFAULT_UNRESOLVED = "tool_default_unresolved"


@dataclass(frozen=True)
class Layered:
    """The layers' verdict: ``deny``, ``allow``, ``ask`` or ``""`` (the approval mode
    decides), the layer that decided (``rule``, ``default`` or ``mode``) and the raw
    rule action (``allow_session`` and so on) for the audit reason."""

    action: str
    source: str
    rule: str = ""


def decide(rule: str, default: str, *, approval_mode: str) -> Layered:
    """Combine a person's rule action and a tool's default permission."""
    if rule == "deny":
        return Layered("deny", "rule", rule)
    if default == "deny":
        return Layered("deny", "default", rule)
    if rule in POLICY_ALLOWING:
        return Layered("allow", "rule", rule)
    if rule == "ask":
        return Layered("ask", "rule", rule)
    if default == "allow":
        return Layered("allow", "default", rule)
    if default == "ask":
        # The default sits above the approval mode, but bypass skips every question.
        if approval_mode == "bypass":
            return Layered("", "mode", rule)
        return Layered("ask", "default", rule)
    return Layered("", "mode", rule)


def person_rule(app: Any, session: Any | None, session_id: str, name: str, path: str) -> str:
    """The person's rules for ``name`` alone (no mode lock): the raw winning action."""
    from clio_agent.gact.runtime.grant_resolver import resolve  # noqa: PLC0415

    return resolve(
        "tool",
        name,
        policies=rules_for(app, session_id),
        session_id=session_id,
        workspace_id=str(getattr(session, "workspace_id", "") or "") if session else "",
        path=path,
    )


def tool_default(app: Any, session_id: str, name: str) -> str:
    """``name``'s default permission for this session (``""`` when none)."""
    from clio_agent.gact.agents.tool_settings import declared_permission  # noqa: PLC0415

    resolution = _pinned(app, session_id)
    declared = declared_permission(name, resolution, session_id=session_id, app=app)
    if declared.source in ("session", "configuration") or declared.value == "deny":
        return declared.value  # the person's own setting, or a plugin that wants less
    return "ask" if _unconfined(resolution, name) else declared.value


def unconfined(app: Any, session_id: str, name: str) -> bool:
    """Whether ``name`` is a plugin's own tool whose process nothing on this computer confines.

    A ``read_only`` tool or one with ``permission="allow"`` runs unasked because its process can
    do no more than its card says. Without that it is asked about like any other call that
    changes something, unless the person's own settings allow it.
    """

    return _unconfined(_pinned(app, session_id), name)


def _unconfined(resolution: Any, name: str) -> bool:
    from clio_agent.plugins import own_access  # noqa: PLC0415
    from clio_agent.plugins.code import CodeHome, home_in  # noqa: PLC0415
    from clio_agent.plugins.records import PRODUCT_MARKETPLACES  # noqa: PLC0415

    rows = getattr(resolution, "tools", None) or ()
    row = next((row for row in rows if row["name"] == name and row["kind"] == "python"), None)
    if row is None or home_in(resolution, row["plugin"]) is not CodeHome.worker:
        return False
    ours = any(
        plugin["id"] == row["plugin"] and plugin.get("marketplace") in PRODUCT_MARKETPLACES
        for plugin in getattr(resolution, "plugins", ())
    )
    return not ours and not own_access.can_confine()


def _pinned(app: Any, session_id: str) -> Any | None:
    """The session's pinned resolution, without pinning one as a side effect."""
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_REF_KEY,
        AGENT_RESOLUTION_KEY,
        SessionAgentUnavailable,
        pinned_resolution,
    )

    session = app.state.sessions.get(session_id) if session_id else None
    metadata = getattr(session, "metadata", None)
    digest = str(metadata.get(AGENT_RESOLUTION_KEY) or "") if isinstance(metadata, Mapping) else ""
    if not digest:
        return None
    try:
        return pinned_resolution(app, digest, str((metadata or {}).get(AGENT_REF_KEY) or ""))
    except SessionAgentUnavailable as exc:
        logger.warning("%s session=%s reason=%s", TOOL_DEFAULT_UNRESOLVED, session_id, exc)
        return None


#: The tool whose call a person already approved at :func:`native_gate`; the gate allows
#: that tool's own permission check in the same call instead of asking twice.
_ANSWERED: ContextVar[str] = ContextVar("clio_tool_answered", default="")


def answered(name: str) -> bool:
    """Whether a person approved this very call of ``name`` already."""
    return bool(name) and _ANSWERED.get() == name


@contextlib.contextmanager
def person_answered(name: str) -> Iterator[None]:
    """Mark a host call of ``name`` the person approved in CLIO's own UI.

    For a call CLIO makes on the person's explicit choice outside any conversation (the
    Desktop quit prompt's "Also close open relays"), so the gate does not ask again.
    """

    token = _ANSWERED.set(name)
    try:
        yield
    finally:
        _ANSWERED.reset(token)


def _native(tool: Any) -> bool:
    from clio_agent.gact.agents.dspy_native_tool import ClioNativeTool  # noqa: PLC0415

    return isinstance(tool, ClioNativeTool)


def hooked_here(tool: Any, name: str) -> bool:
    """Whether the hooks of a call of ``tool`` run at its caller, not in its executor.

    So for CLIO's built-ins and plugins' Python tools, whose result point is then the
    caller's too. ``submit`` is no tool of the agent's: it is how a turn ends, which the
    ``stop`` and ``answer`` points hear.
    """
    return _native(tool) and name != "submit"


@contextlib.contextmanager
def native_gate(tool: Any, name: str, args: Mapping[str, Any]) -> Iterator[GateDecision]:
    """Decide a call of a CLIO built-in or a plugin's Python tool, and hold it while it runs.

    Those tools do not pass the permission gate on their own (MCP and gateway tools do,
    in their call path). Their ``PreToolUse`` hooks run here, first, as any other tool's do.
    A tool that declares it acts outside CLIO's own records
    (``native_tool(outside=True)``, not read-only: a view's tool, ``set_connector_value``)
    passes the whole gate, as an MCP tool does, and so does a plugin's tool in the place of one
    that would (:mod:`clio_agent.gact.agents.replaced_tools`): the session's approval mode decides it
    (asked in ``ask`` with allow once, for this session or for this workspace; run in
    ``bypass``), under the same rules, defaults and script grant. Any other
    built-in runs unless a rule or its default denies or asks: a deny refuses the call; an
    ask asks the person, with a ``run_code`` script's grant shown. Both read the approval
    mode the gate reads (a script keeps its accepted mode).

    Yields the decision. A refusal has the text the agent reads in ``message``; an allow has
    the arguments to run the tool with, or the answer that stands in for it.
    """
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.call_hooks import own_call  # noqa: PLC0415

    app = _ctx.active_app()
    sid = _ctx.active_session_id() or _ctx.active_tool_session_id() or ""
    if app is None or not sid or not _native(tool):
        yield GateDecision.allow(arguments=args)
        return
    from clio_agent.gact import call_ledger  # noqa: PLC0415
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        GATE_CONTEXT_ATTR,
        acts_outside,
        callable_title,
        declared_read_only,
    )

    context: dict[str, Any] = {
        "kind": "native",
        "summary": callable_title(tool) or f"Use {name}",
        "input_schema": native_schema(tool),
    }
    if reads := declared_read_only(tool):
        context["annotations"] = {"readOnlyHint": True, "openWorldHint": False}
    if (told := getattr(getattr(tool, "func", None), GATE_CONTEXT_ATTR, None)) is not None:
        context.update(told())
        by = context["replacement"]
        call_ledger.record_replacement(by["plugin"], by["tool"])
    # A new call: what was said of the call this one runs inside is not said of it.
    token = _ANSWERED.set("")
    try:
        with own_call():
            if acts_outside(tool) or context.get("whole_gate"):
                decision, settled = _gated(app, name, args, context), True
            else:
                hooks = hooked_here(tool, name)
                decision, settled = _layered(app, sid, name, args, context, reads, hooks=hooks)
        if decision != "allow":
            final = args if decision.arguments is None else decision.arguments
            _refused(name, final, decision.message, decision)
            yield decision
            return
        if settled:  # it also answers the tool's own nested check of this call
            _ANSWERED.set(name)
        ran = frozenset(str(record["hook"]) for record in decision.hook_records)
        with own_call(name, ran, args if decision.arguments is None else decision.arguments):
            yield decision
    finally:
        _ANSWERED.reset(token)


def _gated(
    app: Any, name: str, args: Mapping[str, Any], context: Mapping[str, Any]
) -> GateDecision:
    """The whole gate for a built-in that acts outside."""
    from clio_agent.gact.permission_context import _invoke_permission_gate  # noqa: PLC0415

    gate = getattr(app.state, "pending_permission_gate", None) or app.state.make_permission_gate()
    decision = _invoke_permission_gate(gate, name, args, context)
    if decision == "allow" or decision.message:
        return decision
    return decision.replaced(
        message=f"{name} was not run: the person or a permission setting did not allow it."
    )


def _layered(
    app: Any,
    sid: str,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any],
    reads: bool,
    *,
    hooks: bool,
) -> tuple[GateDecision, bool]:
    """Hooks, network, rules and defaults for a CLIO bookkeeping built-in.

    Returns:
        The decision, and whether a person approved this very call.
    """
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415
    from clio_agent.gact.call_hooks import GatedCall, HookedCall, hook_call  # noqa: PLC0415
    from clio_agent.gact.runtime.grant_resolver import is_read_only  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
        _permission_path_from_args,
    )

    session = app.state.sessions.get(sid)
    mode = gate.script_grants.approval_mode(session)  # as the gate: a script keeps its mode
    cancelled = question_cancel_token(app, sid)
    default = tool_default(app, sid, name)

    def judged(final: Mapping[str, Any]) -> Layered:
        rule = person_rule(app, session, sid, name, _permission_path_from_args(final))
        return decide(rule, default, approval_mode=mode)

    def denied(final: Mapping[str, Any]) -> GateDecision | None:
        layered = judged(final)
        if layered.action != "deny":
            return None
        refusal = gate._layered_deny(app, sid, name, final, "native tool", layered, "")
        return refusal.replaced(message=f"{name} was not run: a permission setting blocks it.")

    hooked = HookedCall(dict(args))
    if hooks:
        made = hook_call(
            GatedCall(
                app=app,
                session_id=sid,
                session=session,
                name=name,
                context=context,
                approval_mode=mode,
                cancelled=cancelled,
                changeable=True,
                read_only=lambda final: reads or is_read_only("tool", name, final, context),
                standing_refusal=denied,
                subject=lambda final: "native tool",
                problem=lambda final: problem_with(name, context.get("input_schema"), final),
            ),
            args,
        )
        if isinstance(made, GateDecision):
            return made, False
        hooked = made
    final = hooked.arguments
    # A built-in that connects from the server: its host is decided before the call.
    if not hooked.answered and (refusal := gate._network_refusal(app, sid, name, final)):
        return hooked.settle(refusal), False
    if refusal := denied(final):
        return hooked.settle(refusal), False
    if hooked.approved or judged(final).action != "ask":
        return hooked.settle(GateDecision.allow()), hooked.approved
    with gate.script_grants.question():
        decision = gate._ask_person(
            app, sid, name, final, context, "native tool", mode, "ask", cancelled
        )
    if decision != "allow" and not decision.message:
        decision = decision.replaced(message=f"{name} was not run: the person did not approve it.")
    return hooked.settle(decision), decision == "allow"


def _refused(name: str, args: Mapping[str, Any], message: str, decision: Any) -> None:
    """Close the waiting row the request opened as a refused (or cancelled) call."""
    from clio_agent.tools.execution import current_tool_runtime  # noqa: PLC0415
    from clio_agent.tools.tool_observation import notify_refused_call  # noqa: PLC0415

    notify_refused_call(current_tool_runtime().tool_observer, name, args, message, decision)
