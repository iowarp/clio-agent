"""A call's ``PreToolUse`` hooks, run before CLIO judges the call.

:func:`hook_call` is the first step of the permission gate, for a tool an MCP server
serves and for CLIO's own (:mod:`clio_agent.gact.permission_gate`,
:mod:`clio_agent.gact.runtime.tool_permission_layers`). It fires the hooks, takes
their refusal, their change or their answer, and puts what they ask to the person as one
question about the call as the hooks left it. The gate's own checks come after, on those
arguments: nothing a hook returns stands in for them. When the person who approves a deferred
call changes its arguments, the hooks that may refuse judge those too.

A change the tool cannot take is refused before anything runs (``hook_change_invalid``): it is
in the hook's record, and the agent is told. A hook that fails closed then refuses the call.

A person's yes to that question also settles the ordinary approval of this exact call. It
settles nothing else: a folder outside the workspace, a command outside the sandbox and
trusting code are still asked.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio.hooks.actions import Ask, Defer
from clio.hooks.events import HookEvent, ToolCallEvent
from clio.hooks.words import HookMode
from clio.settings import UnattendedTrust
from clio_agent.gact import call_ledger, unattended, unattended_trust
from clio_agent.gact.gate_decision import HOOK_CHANGE_UNSUPPORTED, GateDecision

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.hooks import HookOutcome
    from clio_agent.hooks._outcome import HookRecord, Taken

__all__ = [
    "REASON_HOOK_ASK_BYPASS",
    "REASON_HOOK_ASK_UNATTENDED",
    "REASON_HOOK_DENY",
    "GatedCall",
    "HookedCall",
    "hook_call",
    "judged_arguments",
    "own_call",
]

#: Typed audit reason of a call a hook refused.
REASON_HOOK_DENY = "hook_deny"
#: Typed audit reason of a hook's question the ``bypass`` approval mode answered yes.
REASON_HOOK_ASK_BYPASS = "hook_ask_approval_mode_bypass"
#: Typed audit reason of a hook's question in a script's run, where nobody was there for it.
REASON_HOOK_ASK_UNATTENDED = "hook_ask_unattended"

#: The call a tool's own body is running for, and the hooks that saw it: a tool that asks
#: the gate itself (``run_python``, ``connected_data_connect``) asks about the same call.
_RAN: ContextVar[tuple[str, frozenset[str], Mapping[str, Any] | None]] = ContextVar(
    "clio_call_hooks_ran", default=("", frozenset(), None)
)


@contextlib.contextmanager
def own_call(
    name: str = "",
    ran: frozenset[str] = frozenset(),
    arguments: Mapping[str, Any] | None = None,
) -> Iterator[None]:
    """Run a tool's body as the call of ``name`` with ``arguments`` that the hooks ``ran`` saw
    (none: a new call)."""
    token = _RAN.set((name, ran, arguments))
    try:
        yield
    finally:
        _RAN.reset(token)


def judged_arguments(name: str) -> Mapping[str, Any] | None:
    """The arguments the gate allowed the running call of ``name`` with; ``None`` outside one."""
    own, _, arguments = _RAN.get()
    return arguments if own == name else None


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
    #: Why the tool cannot take the given arguments; empty when it can.
    problem: Callable[[Mapping[str, Any]], str] = lambda _arguments: ""


@dataclass
class HookedCall:
    """The call as its hooks, and the person they asked, left it."""

    arguments: dict[str, Any]
    #: The arguments it was asked with.
    original: dict[str, Any] = field(init=False)
    changed: bool = False
    answered: bool = False
    result: Any = None
    #: A person said yes to a hook's question about this exact call.
    approved: bool = False
    #: What that person wrote.
    note: str = ""
    #: The person who approved it changed or answered it.
    by_person: bool = False
    #: What was answered to the hooks' questions (:mod:`clio_agent.gact.call_ledger`).
    answers: list[Mapping[str, Any]] = field(default_factory=list)
    records: list[Mapping[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.original = dict(self.arguments)

    @property
    def ran(self) -> frozenset[str]:
        """The hooks that saw the call."""
        return frozenset(str(record["hook"]) for record in self.records)

    def change(self, arguments: Mapping[str, Any]) -> None:
        """Take ``arguments`` as the call's; the same ones are no change."""
        if dict(arguments) != self.arguments:
            self.arguments, self.changed = dict(arguments), True

    def tell(self, note: str) -> None:
        """Add to what the agent reads with the call."""
        self.note = "\n\n".join(filter(None, (self.note, note)))

    def answer(self, result: Any) -> None:
        """Take ``result`` as the call's result: the tool does not run."""
        self.answered, self.result = True, result

    def settle(self, decision: GateDecision) -> GateDecision:
        """The gate's ``decision`` on this call, carrying the call to run; kept for its record."""
        answers = (*self.answers, *decision.answers)
        call_ledger.record(
            original=self.original,
            changed=self.changed,
            hooks=self.records,
            answers=answers,
            by_person=self.by_person,
        )
        return decision.replaced(
            answers=answers,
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
    own, ran, _ = _RAN.get()
    outcome = _dispatch(call, hooked, ran if own == call.name else frozenset())
    #: The hooks the person has answered by writing the arguments themselves.
    settled: frozenset[str] = frozenset()
    while True:
        if refusal := _refusal(call, hooked, outcome) or _unsupported(call, hooked):
            return refusal
        hooked.tell(_told_of_invalid_changes(outcome))
        said = [item for item in outcome.taken if item.hook not in settled]
        asked = [item for item in said if isinstance(item.action, Ask)]
        held = [item for item in said if isinstance(item.action, Defer)]
        before = hooked.arguments
        if (refusal := _answered(call, hooked, asked, held)) is not None:
            return refusal
        if hooked.answered or hooked.arguments == before:
            return hooked
        written = hooked.arguments
        outcome = _dispatch(call, hooked, frozenset(), shaped=True)
        # A person's yes is to what they wrote, and not to what a hook then makes of it.
        hooked.approved = hooked.arguments == written
        settled = settled | {item.hook for item in said} if hooked.approved else frozenset()


def _refusal(call: GatedCall, hooked: HookedCall, outcome: HookOutcome) -> GateDecision | None:
    """The refusal of a call that was stopped, or that a hook refused."""
    from clio_agent.hooks import HookFailure  # noqa: PLC0415 - app layer

    if outcome.stopped:
        return hooked.settle(
            GateDecision.deny(
                f"The invocation of {call.name!r} was cancelled while a hook looked at it.",
                outcome="cancelled",
            )
        )
    if outcome.denied is None or outcome.ended is None:
        return None
    unsettled = HookFailure.hook_changes_unsettled
    fought = any(record.failure is unsettled for record in outcome.records)
    return hooked.settle(
        _refuse(
            call,
            hooked,
            outcome.denied.reason or f"tool call {call.name!r} denied by a hook",
            str(unsettled) if fought else REASON_HOOK_DENY,
            f"blocked by {outcome.ended.title or outcome.ended.hook}",
            behaviors=[outcome.ended.hook],
        )
    )


def _answered(
    call: GatedCall, hooked: HookedCall, asked: list[Taken], held: list[Taken]
) -> GateDecision | None:
    """Get the answers to what the hooks ask about the call, and take what the person said.

    Returns:
        The refusal that ends the call here; ``None`` when it goes on.
    """
    if not asked and not held:
        return None
    # A call a rule already refuses is refused; no person is asked about it.
    if refusal := call.standing_refusal(hooked.arguments):
        return hooked.settle(refusal)
    if not held:  # a deferred call always waits for its person
        left = _answered_alone(call, hooked, asked)
        if left is None:
            return _refused_unattended(hooked)
        if not left:
            return None  # no person said it, so it settles no question of the person's own
        asked = left
    answer = _ask(call, hooked, [*asked, *held], held=bool(held))
    if answer != "allow":
        return hooked.settle(answer)
    if held and (refusal := _approver_changed(call, hooked, answer)):
        return refusal
    hooked.approved = True
    hooked.answers.extend(answer.answers)
    hooked.tell(answer.note)
    return None


def _approver_changed(
    call: GatedCall, hooked: HookedCall, answer: GateDecision
) -> GateDecision | None:
    """Take the arguments or the result the approver of a deferred call gave with their yes.

    It is then judged as theirs, like any other. The refusal is of a change this call or its
    tool cannot take.
    """

    if answer.arguments is not None:
        if problem := call.problem(answer.arguments):
            reason = _INVALID
            return hooked.settle(
                _refuse(
                    call,
                    hooked,
                    f"{reason}: {call.name} did not run. The person who approved it changed its "
                    f"arguments, and the tool cannot take them: {problem}",
                    reason,
                    "did not run: the approver's arguments do not fit the tool",
                ).replaced(answers=answer.answers)
            )
        before = hooked.arguments
        hooked.change(answer.arguments)
        hooked.by_person = hooked.arguments != before
        hooked.answered = False  # they want it run, with these
    if answer.answered:
        hooked.answer(answer.result)
        hooked.by_person = True
    return _unsupported(call, hooked)


def _answered_alone(call: GatedCall, hooked: HookedCall, asked: list[Taken]) -> list[Taken] | None:
    """Answer the hooks' questions where nobody is there (:mod:`.unattended_trust`), on the
    record.

    Returns:
        Those a person has to answer; ``None`` when one was refused.
    """
    from clio_agent.gact.hook_question import question_rows  # noqa: PLC0415 - import cycle

    got: dict[UnattendedTrust, list[Taken]] = {word: [] for word in UnattendedTrust}
    for item in asked:
        assert isinstance(item.action, Ask)
        question = unattended_trust.TrustQuestion(
            unattended_trust.TrustAbout.hook,
            subject=call.name,
            question=item.action.question,
            plugin=item.plugin,
            hook=item.hook,
            always=item.action.always,
            unattended=item.action.unattended,
        )
        answer = unattended_trust.answer_alone(
            call.app, call.session_id, question, approval_mode=call.approval_mode
        )
        got[answer].append(item)
    refused = got[UnattendedTrust.refuse]
    settled = refused or got[UnattendedTrust.accept]
    if settled:
        rows, action = question_rows(settled), "deny" if refused else "allow"
        bypass = call.approval_mode == "bypass" and not unattended.is_unattended(
            call.app, call.session_id
        )
        reason = REASON_HOOK_ASK_BYPASS if bypass else REASON_HOOK_ASK_UNATTENDED
        who = "The bypass approval mode" if bypass else "Nobody was there, and it"
        texts = "; ".join(row["question"] for row in rows)
        _record(
            call,
            hooked,
            action=action,
            reason=unattended_trust.REASON_REFUSED if refused else reason,
            summary=f"a hook asked: {texts}. {who} said {'no' if refused else 'yes'}",
            behaviors=[item.hook for item in settled],
        )
        hooked.answers.append(call_ledger.automatic_answer(rows, action, reason))
    return None if refused else got[UnattendedTrust.ask]


def _refused_unattended(hooked: HookedCall) -> GateDecision:
    """The refusal of a call a hook asks about, in a run that refuses with nobody there."""
    asked = "; ".join(row["question"] for row in hooked.answers[-1]["choices"])
    return hooked.settle(
        GateDecision.deny(
            unattended_trust.refused_message(f"what a hook asked ({asked})"),
            "a hook asked, and nobody was there",
            reason=unattended_trust.REASON_REFUSED,
        )
    )


#: ``HookFailure.hook_change_invalid``, as the agent reads it.
_INVALID = "hook_change_invalid"


def _told_of_invalid_changes(outcome: HookOutcome) -> str:
    """What the agent reads of changes hooks tried to make and the tool cannot take."""
    from clio_agent import injections  # noqa: PLC0415 - app layer
    from clio_agent.hooks import HookFailure  # noqa: PLC0415
    from clio_agent.tools.harness_notes import hook_note  # noqa: PLC0415

    said = []
    for record in outcome.records:
        if record.failure is not HookFailure.hook_change_invalid or record.mode is not HookMode.on:
            continue
        said.append(
            hook_note(
                "change_refused",
                name=record.title or record.hook,
                reason=f"{_INVALID}: {record.message}",
            )
        )
        injections.note("hook", said[-1])
    return "\n\n".join(filter(None, said))


def _dispatch(
    call: GatedCall, hooked: HookedCall, seen: frozenset[str], *, shaped: bool = False
) -> HookOutcome:
    """Fire the hooks on the call as it stands and take their change or answer."""
    from clio_agent.hooks.tool_points import (  # noqa: PLC0415
        current_call_reference,
        fire_tool_call,
        says_of_itself,
    )

    def check(event: HookEvent) -> None:
        if problem := call.problem(event.tool_input or {}):
            raise ValueError(f"{call.name} cannot take the arguments it gave: {problem}")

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
        reads=call.read_only,
        ran=seen,
        shaped=shaped,
        check=check,
        # The mark of a turn that was stopped before this call was made stops nothing here.
        cancel=None if call.cancelled is None or call.cancelled.is_set() else call.cancelled,
    )
    hooked.records.extend(_kept(record) for record in outcome.records)
    hooked.change(outcome.event.arguments)
    if outcome.answered is not None:
        hooked.answer(outcome.answered.value)
    return outcome


def _kept(record: HookRecord) -> dict[str, Any]:
    """One hook's run, for the call's record."""
    from clio_agent.hooks._records import data_of  # noqa: PLC0415 - app layer

    said = {
        "failure": str(record.failure or ""),
        "message": record.message,
        "mode": "" if record.mode is HookMode.on else str(record.mode),
        "before": data_of(record.before),
        "after": data_of(record.after),
    }
    return {
        "hook": record.hook,
        "plugin": record.plugin,
        "title": record.title,
        "returned": list(record.returned),
        "applied": list(record.applied),
        **{key: value for key, value in said.items() if value},
    }


def _ask(call: GatedCall, hooked: HookedCall, asked: list[Taken], *, held: bool) -> GateDecision:
    """Put the hooks' questions to the person on one card, about the call as it would run."""
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle
    from clio_agent.gact.hook_question import question_rows  # noqa: PLC0415
    from clio_agent.hooks.defer import park_pretool_defer  # noqa: PLC0415

    subject = call.subject(hooked.arguments)
    questions = question_rows(asked)
    text = "\n".join(filter(None, (row["question"] for row in questions)))
    shown = _card(hooked, questions)
    if held:
        return park_pretool_defer(
            call.app,
            sid=call.session_id,
            name=call.name,
            args=hooked.arguments,
            subject=subject,
            reason=text,
            hook=shown,
        )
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
        "summary": text,
        # The hook asks at every call, so an answer never outlasts this one.
        "answers": ["allow", "deny"],
        "hook": shown,
        "server_confirm": False,  # this is the hook's question, not the server's
        "trust_question": True,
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


def _card(hooked: HookedCall, questions: list[dict[str, Any]]) -> dict[str, Any]:
    """The ``hook`` object of the card (its shape is in ``contracts.md``, "The question card").

    The call as it would run is the card's ``tool_call``; this says what it was before, who
    changed it, and what stands in for its result.
    """
    from clio_agent.hooks._records import data_of  # noqa: PLC0415 - app layer

    # A hook that was asked again may have acted twice; it is one line on the card.
    acted = {
        (record["hook"], word): {
            "hook": record["hook"],
            "plugin": record["plugin"],
            "title": record["title"],
            "did": word,
        }
        for record in hooked.records
        for word in ("change", "answer")
        if word in record["applied"]
    }
    did = list(acted.values())
    return {
        "ids": [row["hook"] for row in questions],
        "questions": questions,
        **({"changed": True, "original_input": hooked.original} if hooked.changed else {}),
        **(
            {"answered": True, "result": data_of({"result": hooked.result})["result"]}
            if hooked.answered
            else {}
        ),
        **({"changed_by": did} if did else {}),
    }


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
    call: GatedCall,
    hooked: HookedCall,
    message: str,
    reason: str,
    what: str,
    *,
    behaviors: Sequence[str] = (),
) -> GateDecision:
    """Record a call the hooks step refuses, and refuse it."""
    subject = call.subject(hooked.arguments)
    summary = f"{subject} {call.name!r} {what}"
    _record(call, hooked, action="deny", reason=reason, summary=summary, behaviors=behaviors)
    return GateDecision.deny(message, "a hook blocked it", reason=reason)


def _record(
    call: GatedCall,
    hooked: HookedCall,
    *,
    action: str,
    reason: str,
    summary: str,
    behaviors: Sequence[str] = (),
) -> None:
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
        behaviors=behaviors,
    )
