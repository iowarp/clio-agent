"""A call's ``PreToolUse`` hooks, run before CLIO judges the call.

:func:`hook_call` is the first step of the permission gate, for a tool an MCP server
serves and for CLIO's own (:mod:`clio_agent.gact.permission_gate`,
:mod:`clio_agent.gact.runtime.tool_permission_layers`). It fires the hooks once, takes
their refusal, their change or their answer, and puts what they ask to the person as one
question about the call as the hooks left it. The gate's own checks come after, on those
arguments: nothing a hook returns stands in for them.

A person's yes to that question also settles the ordinary approval of this exact call. It
settles nothing else: a folder outside the workspace, a command outside the sandbox and
trusting code are still asked.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio.hooks.actions import Ask, Defer
from clio.hooks.events import ToolCallEvent
from clio.hooks.words import Unattended
from clio_agent.gact import unattended
from clio_agent.gact.gate_decision import HOOK_CHANGE_UNSUPPORTED, GateDecision

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.hooks import HookOutcome

__all__ = [
    "REASON_HOOK_ASK_BYPASS",
    "REASON_HOOK_DENY",
    "GatedCall",
    "HookedCall",
    "hook_call",
    "own_call",
]

#: Typed audit reason of a call a hook refused.
REASON_HOOK_DENY = "hook_deny"
#: Typed audit reason of a hook's question the ``bypass`` approval mode answered yes.
REASON_HOOK_ASK_BYPASS = "hook_ask_approval_mode_bypass"

#: The call a tool's own body is running for, and the hooks that saw it: a tool that asks
#: the gate itself (``run_python``, ``connected_data_connect``) asks about the same call.
_RAN: ContextVar[tuple[str, frozenset[str]]] = ContextVar(
    "clio_call_hooks_ran", default=("", frozenset())
)


@contextlib.contextmanager
def own_call(name: str = "", ran: frozenset[str] = frozenset()) -> Iterator[None]:
    """Run a tool's body as the call of ``name`` the hooks ``ran`` saw (none: a new call)."""
    token = _RAN.set((name, ran))
    try:
        yield
    finally:
        _RAN.reset(token)


@dataclass(frozen=True)
class GatedCall:
    """The call the gate is asked about, and what its hooks step needs of the gate."""

    app: FastAPI
    session_id: str
    session: Any | None
    name: str
    context: Mapping[str, Any] | None
    approval_mode: str
    cancelled: Any
    #: The caller runs the arguments, or takes the answer, the gate returns.
    changeable: bool
    #: Whether the call only reads, with the given arguments.
    read_only: Callable[[Mapping[str, Any]], bool]
    #: The refusal of a rule, the mode or the tool's default, which no person is asked about.
    standing_refusal: Callable[[Mapping[str, Any]], GateDecision | None]
    #: The noun a person's card and the audit row use for the call.
    subject: Callable[[Mapping[str, Any]], str]


@dataclass
class HookedCall:
    """The call as its hooks, and the person they asked, left it."""

    arguments: dict[str, Any]
    changed: bool = False
    answered: bool = False
    result: Any = None
    #: A person said yes to a hook's question about this exact call.
    approved: bool = False
    #: What that person wrote.
    note: str = ""
    records: list[Mapping[str, Any]] = field(default_factory=list)

    @property
    def ran(self) -> frozenset[str]:
        """The hooks that saw the call."""
        return frozenset(str(record.get("hook_id") or "") for record in self.records)

    def change(self, arguments: Mapping[str, Any]) -> None:
        """Take ``arguments`` as the call's; the same ones are no change."""
        if dict(arguments) != self.arguments:
            self.arguments, self.changed = dict(arguments), True

    def answer(self, result: Any) -> None:
        """Take ``result`` as the call's result: the tool does not run."""
        self.answered, self.result = True, result

    def settle(self, decision: GateDecision) -> GateDecision:
        """The gate's ``decision`` on this call, carrying the call to run."""
        return decision.replaced(
            arguments=self.arguments,
            changed=self.changed,
            answered=self.answered,
            result=self.result,
            note="\n\n".join(filter(None, (self.note, decision.note))),
            hook_records=tuple(self.records),
        )


def hook_call(call: GatedCall, arguments: Mapping[str, Any]) -> HookedCall | GateDecision:
    """Run the hooks of ``call`` and ask the person what they ask.

    Returns:
        The call to judge, or the refusal that ends it here.
    """
    hooked = HookedCall(dict(arguments))
    own, ran = _RAN.get()
    seen = ran if own == call.name else frozenset[str]()
    reads = call.read_only(hooked.arguments)
    outcomes = [_dispatch(call, hooked, reads, seen)]
    if reads and hooked.changed and not call.read_only(hooked.arguments):
        # The hook made a read something else: the hooks that see no reads see it now.
        outcomes.append(_dispatch(call, hooked, False, seen | hooked.ran))
    for outcome in outcomes:
        if outcome.stopped:
            return hooked.settle(
                GateDecision.deny(
                    f"The invocation of {call.name!r} was cancelled while a hook looked at it.",
                    outcome="cancelled",
                )
            )
        if outcome.denied is not None:
            return hooked.settle(
                _refuse(
                    call,
                    hooked,
                    outcome.denied.reason or f"tool call {call.name!r} denied by a hook",
                    REASON_HOOK_DENY,
                    "blocked by a hook",
                )
            )
    if refusal := _unsupported(call, hooked):
        return refusal
    taken = [item.action for outcome in outcomes for item in outcome.taken]
    asks = [action for action in taken if isinstance(action, Ask)]
    held = [action for action in taken if isinstance(action, Defer)]
    if not asks and not held:
        return hooked
    # A call a rule already refuses is refused; no person is asked about it.
    if refusal := call.standing_refusal(hooked.arguments):
        return hooked.settle(refusal)
    texts = [ask.question for ask in asks] + [defer.reason for defer in held]
    question = "\n".join(filter(None, texts))
    nobody = unattended.is_unattended(call.app, call.session_id)
    if held:
        from clio_agent.hooks.defer import park_pretool_defer  # noqa: PLC0415

        answer = park_pretool_defer(
            call.app,
            sid=call.session_id,
            name=call.name,
            args=hooked.arguments,
            subject=call.subject(hooked.arguments),
            reason=question,
        )
        if answer == "allow":  # the approver may change the call too: it is judged as theirs
            if answer.arguments is not None:
                hooked.change(answer.arguments)
                hooked.answered = False  # they want it run, with these
            if answer.answered:
                hooked.answer(answer.result)
            if refusal := _unsupported(call, hooked):
                return refusal
    elif nobody and any(ask.unattended is Unattended.deny for ask in asks):
        return hooked.settle(
            _refuse(
                call,
                hooked,
                f"A hook asks a person before {call.name} runs, and nobody is there: {question}",
                REASON_HOOK_DENY,
                "needs an answer to a hook's question and nobody is there",
            )
        )
    elif nobody or (call.approval_mode == "bypass" and not any(ask.always for ask in asks)):
        _record(
            call,
            hooked,
            action="allow",
            reason=REASON_HOOK_ASK_BYPASS,
            summary=f"a hook asked: {question or call.name}. The bypass approval mode said yes",
        )
        return hooked  # no person said it, so it settles no question of the person's own
    else:
        answer = _ask(call, hooked, question)
    if answer != "allow":
        return hooked.settle(answer)
    hooked.approved, hooked.note = True, answer.note
    return hooked


def _dispatch(
    call: GatedCall, hooked: HookedCall, reads: bool, seen: frozenset[str]
) -> HookOutcome:
    """Fire the hooks once on the call as it stands and take their change or answer."""
    from clio_agent.hooks.tool_points import (  # noqa: PLC0415
        current_call_reference,
        fire_tool_call,
        says_of_itself,
    )

    outcome = fire_tool_call(
        ToolCallEvent(
            session_id=call.session_id,
            turn_id=str(getattr(call.session, "current_turn_id", "") or ""),
            cwd=str(getattr(call.session, "workspace_root", "") or ""),
            tool_name=call.name,
            tool_input=dict(hooked.arguments),
            call=current_call_reference(call.session_id),
            changeable=call.changeable,
            **says_of_itself(call.name, call.context),
        ),
        reads=reads,
        ran=seen,
        # The mark of a turn that was stopped before this call was made stops nothing here.
        cancel=None if call.cancelled is None or call.cancelled.is_set() else call.cancelled,
    )
    hooked.records.extend(
        {
            "hook_id": record.hook,
            "plugin": record.plugin,
            "title": record.title,
            "returned": list(record.returned),
            "applied": list(record.applied),
        }
        for record in outcome.records
    )
    hooked.change(outcome.event.arguments)
    if outcome.answered is not None:
        hooked.answer(outcome.answered.value)
    return outcome


def _ask(call: GatedCall, hooked: HookedCall, question: str) -> GateDecision:
    """Put the hooks' question to the person, about the call as it would run."""
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle

    subject = call.subject(hooked.arguments)
    if not call.session_id:
        return _refuse(
            call,
            hooked,
            f"A hook asks before {call.name} runs, and there is no conversation to ask in.",
            REASON_HOOK_DENY,
            "needs an answer to a hook's question and no conversation can show it",
        )
    card = {
        **(call.context or {}),
        "kind": "native",
        "summary": question or gate.permission_summary(call.name, call.context, subject),
        # The hook asks at every call, so an answer never outlasts this one.
        "answers": ["allow", "deny"],
        "hook": {
            "ids": [r["hook_id"] for r in hooked.records if "ask" in r["applied"]],
            **({"changed": True} if hooked.changed else {}),
            **({"answered": True} if hooked.answered else {}),
        },
        "server_confirm": False,  # this is the hook's question, not the server's
    }
    with gate.script_grants.question():
        return gate._ask_person(
            call.app,
            call.session_id,
            call.name,
            hooked.arguments,
            card,
            subject,
            call.approval_mode,
            "ask",
            call.cancelled,
        )


def _unsupported(call: GatedCall, hooked: HookedCall) -> GateDecision | None:
    """The refusal of a change or an answer this call's caller cannot follow."""
    if call.changeable or not (hooked.changed or hooked.answered):
        return None
    from clio_agent.hooks._reasons import record_hook_reason  # noqa: PLC0415

    did = "answered in its place" if hooked.answered else "changed its arguments"
    record_hook_reason(
        HOOK_CHANGE_UNSUPPORTED,
        hook_id=", ".join(sorted(hooked.ran)),
        event="PreToolUse",
        tool_name=call.name,
        change="answer" if hooked.answered else "arguments",
    )
    return hooked.settle(
        _refuse(
            call,
            hooked,
            f"{HOOK_CHANGE_UNSUPPORTED}: {call.name} did not run. A hook {did}, and this call "
            "can only run as it was asked for or not at all.",
            HOOK_CHANGE_UNSUPPORTED,
            f"did not run: a hook {did} and this call cannot be changed",
        )
    )


def _refuse(
    call: GatedCall, hooked: HookedCall, message: str, reason: str, what: str
) -> GateDecision:
    """Record a call the hooks step refuses, and refuse it."""
    subject = call.subject(hooked.arguments)
    _record(call, hooked, action="deny", reason=reason, summary=f"{subject} {call.name!r} {what}")
    return GateDecision.deny(message, "a hook blocked it", reason=reason)


def _record(call: GatedCall, hooked: HookedCall, *, action: str, reason: str, summary: str) -> None:
    from clio_agent.gact.permission_delivery import record_resolved_permission  # noqa: PLC0415

    record_resolved_permission(
        call.app,
        session_id=call.session_id,
        tool_name=call.name,
        args=hooked.arguments,
        status="auto_approved" if action == "allow" else "auto_denied",
        action=action,
        summary=summary,
        reason=reason,
    )
