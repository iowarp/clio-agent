"""The hooks on a message, when it is admitted.

A message the person or a script sends is judged before it is accepted (:func:`admitted`), also
while a turn runs: a refusal accepts nothing and gives the reason, and a change is what the
conversation has and shows as sent. What hooks said of it is kept on the message
(:data:`PROMPT_KEY`), and its turn applies the rest.

Any other text that starts a turn (a schedule's, another agent's, a queued message that is sent
by itself, one that is tried again) is judged as its turn begins (:func:`run_user_prompt_submit`).
There a refusal ends the turn and keeps the message.

A question waits as a durable Question of the conversation
(:mod:`clio_agent.hooks.turn_approval`), and the message runs after a yes. A message that waits
for an answer, or that a hook answers itself, has a turn of its own: sent while the agent works,
it waits for that turn to end.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from clio.hooks import HOOK_EVENTS, On
from clio.hooks.actions import Ask, Defer
from clio.hooks.events import HookEvent, PromptSubmitEvent
from clio.hooks.words import Power, PromptSource
from clio.settings import UnattendedTrust
from clio_agent.gact import unattended_trust
from clio_agent.gact.events import Event
from clio_agent.gact.runtime.globals import _emit_semantic_event
from clio_agent.gact.turn_settle_status import publish_turn_settled_status
from clio_agent.gact.turn_state import TurnCancelledDuringPrologue
from clio_agent.hooks import _waiting, engine
from clio_agent.hooks._conversation import HookRefused, in_conversation, name_of
from clio_agent.hooks._outcome import HookOutcome
from clio_agent.hooks.defer import suspend_turn_defer
from clio_agent.hooks.lifecycle import waiting_context
from clio_agent.hooks.prompt_source import FOLLOW_UP_KEY, source_of, typed_text
from clio_agent.injections.marks import said_by
from clio_agent.lm.model_said import notice

if TYPE_CHECKING:
    from clio_agent.gact.message_contract import PostMessageRequest
    from clio_agent.gact.turn_state import TurnState

_EVENT = HOOK_EVENTS[On.prompt_submit]
#: The metadata of a message that says what hooks made of it. Only the server writes it.
PROMPT_KEY = "hook_prompt"
#: The reply a hook gave for the turn that runs: its loop records it and asks no model.
HOOK_ANSWER: ContextVar[str | None] = ContextVar("clio_hook_answer", default=None)


@dataclass(frozen=True)
class Judged:
    """What the hooks made of a message.

    Attributes:
        typed: The message as it was written.
        text: The message as it goes on.
        context: What the agent reads beside it.
        question: What the person has to answer before it goes on.
        answer: The reply a hook gave in the agent's place; ``None``: there is none.
        by: The behaviors that changed it, answered it or ask about it, by name.
        context_by: Those that gave the context, as the transcript names them.
    """

    typed: str
    text: str
    context: str = ""
    question: str = ""
    answer: str | None = None
    by: tuple[str, ...] = ()
    context_by: tuple[Mapping[str, str], ...] = ()

    def to_json(self) -> dict[str, Any]:
        """For the message's metadata: what there is of it."""

        said = {
            "context": self.context,
            "context_by": [dict(row) for row in self.context_by],
            "question": self.question,
            "by": list(self.by),
        }
        found: dict[str, Any] = {key: value for key, value in said.items() if value}
        if self.text != self.typed:
            found["typed"] = self.typed
        if self.answer is not None:
            found["answer"] = self.answer
        return found

    @classmethod
    def of(cls, metadata: Mapping[str, Any] | None, text: str = "") -> Judged | None:
        """What a message's ``metadata`` says of it; ``None``: no hook has seen the message."""

        found = (metadata or {}).get(PROMPT_KEY)
        if not isinstance(found, Mapping):
            return None
        return cls(
            typed=str(found.get("typed") or text),
            text=text,
            context=str(found.get("context") or ""),
            question=str(found.get("question") or ""),
            answer=str(found["answer"]) if "answer" in found else None,
            by=tuple(map(str, found.get("by") or ())),
            context_by=tuple(found.get("context_by") or ()),
        )

    def request(self, request: PostMessageRequest) -> PostMessageRequest:
        """``request`` with the message as it goes on in place of the one typed."""

        if self.text == self.typed:
            return request
        parts, put = [], False
        for part in request.parts:
            if part.type != "text" or not part.text:
                parts.append(part)
            elif not put:
                parts.append(part.model_copy(update={"text": self.text}))
                put = True
        return request.model_copy(update={"parts": parts, "text": None if put else self.text})


def needs_own_turn(metadata: Mapping[str, Any]) -> bool:
    """Whether a message cannot join a turn that runs: it waits for an answer, or has one."""

    judged = Judged.of(metadata)
    return judged is not None and (bool(judged.question) or judged.answer is not None)


def joined(first: Mapping[str, Any], then: Mapping[str, Any]) -> dict[str, Any]:
    """What two points said of one message: ``prompt_expansion``, then ``prompt_submit``."""

    both = {**first, **then}
    for key in ("context", "question"):
        if first.get(key) and then.get(key):
            both[key] = f"{first[key]}\n{then[key]}"
    if named := dict.fromkeys([*first.get("by", ()), *then.get("by", ())]):
        both["by"] = list(named)
    return both


def typed_of(metadata: Mapping[str, Any] | None, text: str) -> str:
    """What was typed for a message that has ``text`` now."""

    judged = Judged.of(metadata, text)
    return judged.typed if judged is not None else text


def admitted(
    app: Any,
    session_id: str,
    text: str,
    *,
    source: PromptSource | None = None,
    changeable: bool = True,
) -> Judged | None:
    """Fire ``prompt_submit`` for a message before it is accepted; ``None``: no hook saw it.

    For a thread of its own, never the event loop's. ``changeable``: its text is what the agent
    reads. It is not for a command, whose prompt ``prompt_expansion`` changes.

    Raises:
        HookRefused: A hook refused it.
    """

    dispatcher = engine.installed()
    if dispatcher is None:
        return None
    with in_conversation(app, session_id):
        if not dispatcher.runs_on(On.prompt_submit, session_id):
            return None
        session = app.state.sessions.get(session_id)
        lacks: set[Any] = set() if changeable else {Power.change}
        outcome = engine.fire(
            On.prompt_submit,
            PromptSubmitEvent(
                session_id=session_id,
                cwd=str(getattr(session, "workspace_root", "") or ""),
                prompt=text,
                source=source or source_of(app, session_id),
                during_turn=bool(app.state.turn_runner.busy(session_id)),
            ),
            # The message is not the running turn's: Stop there does not end its hooks.
            threading.Event(),
            lacks=frozenset(lacks | _of_the_agent(app, session_id)),
            check=_has_text,
        )
        if not outcome.records:
            return None
        if outcome.denied is not None:
            raise HookRefused(outcome.denied.reason, name_of(outcome.ended))
        question = _question(app, session_id, outcome)
        if question is None:
            raise HookRefused(_nobody(), name_of(outcome.questions[0]))
        return _judged(text, outcome, question)


def expanded(app: Any, session_id: str, outcome: HookOutcome) -> str:
    """The question the ``prompt_expansion`` hooks of a command have for the person.

    Raises:
        HookRefused: One asks, and nobody is there.
    """

    with in_conversation(app, session_id):
        question = _question(app, session_id, outcome)
    if question is None:
        raise HookRefused(_nobody(), name_of(outcome.questions[0]))
    return question


def _nobody() -> str:
    return unattended_trust.refused_message("what a hook asks about this message")


def _has_text(event: HookEvent) -> None:
    if not (event.prompt or "").strip():
        raise ValueError("a message cannot become empty: refuse it instead")


def _of_the_agent(app: Any, session_id: str) -> set[Power]:
    """What cannot be done to a message of this conversation, because of the agent it is with.

    An agent outside CLIO runs its own turn, and one with a flow of its own does too: neither can
    be answered for. The first has no turn of CLIO's that could wait for the person.
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415 - app layer
        SessionAgentUnavailable,
        session_resolution,
    )

    peers = getattr(app.state, "external_agents", None)
    if peers is not None and peers.is_external_session(session_id):
        return {Power.ask, Power.answer}
    try:
        flow = session_resolution(app, session_id).agent.get("flow") or {}
    except SessionAgentUnavailable:  # its turn says so
        return set()
    return set() if str(flow.get("id") or "react") == "react" else {Power.answer}


def _judged(typed: str, outcome: HookOutcome, question: str) -> Judged:
    acted = [
        record.title or record.plugin or record.hook
        for record in outcome.records
        if {"change", "answer", "ask", "defer"} & set(record.applied)
    ]
    answer = outcome.answered.value if outcome.answered is not None else None
    added = outcome.added()
    return Judged(
        typed=typed,
        text=outcome.event.prompt or typed,
        context=str(added),
        question=question,
        answer=None if answer is None else str(answer),
        by=tuple(dict.fromkeys(acted)),
        context_by=added.behaviors,
    )


def run_user_prompt_submit(
    state: TurnState,
    *,
    update_retry_attempt: Callable[..., Any],
) -> str:
    """Apply what the hooks made of the turn's message, firing them if none has seen it.

    ``"proceed"``: run the turn. ``"blocked"``: a hook refused, and the conversation settled to
    ``error``. ``"deferred"``: the message waits for the person's answer. The caller ends the
    turn on anything but ``"proceed"``.

    Raises:
        TurnCancelledDuringPrologue: The person stopped the turn while a hook ran.
    """

    from clio_agent.gact import context  # noqa: PLC0415 - app layer
    from clio_agent.hooks.turn_approval import approved_input  # noqa: PLC0415

    input_id = context.current_turn().input_notification_id
    sessions = state.app.state.sessions
    state.injections += waiting_context(state.app, state.sid)
    if name := (state.user_msg.metadata or {}).get(FOLLOW_UP_KEY):
        notice("hook_follow_up", f"{name} started this turn.", by=[str(name)])
    held = _waiting.take_held(sessions, state.sid, input_id)
    typed = typed_text(state)
    judged = Judged.of(state.user_msg.metadata, typed)
    # Only a person's own yes, bound to this very message, leaves the hooks and the question out.
    approved = approved_input(state.app, state.sid, input_id)
    if judged is not None:  # the message has the text that goes on already
        if judged.question and not approved and _suspend(state, judged.question):
            return "deferred"
        _apply(state, judged)
        return "proceed"
    if approved:
        kept = Judged.of({PROMPT_KEY: held}, typed)
        judged = replace(kept, typed=typed, text=str(held.get("text") or typed)) if kept else None
    elif typed:
        outcome = _fired(state, typed)
        if outcome.stopped:
            raise TurnCancelledDuringPrologue(state.turn_id)
        refusal = outcome.denied.reason if outcome.denied is not None else None
        question = "" if refusal is not None else _question(state.app, state.sid, outcome)
        if question is None:
            refusal = _nobody()
        if refusal is not None:
            blocked = PermissionError(refusal or f"blocked by a {_EVENT} hook")
            _settle_blocked(state, blocked, update_retry_attempt=update_retry_attempt)
            return "blocked"
        judged = _judged(typed, outcome, question or "")
        if judged.question and _suspend(state, judged.question):
            waits = {**judged.to_json(), "text": judged.text}
            _waiting.hold(sessions, state.sid, input_id, waits)
            return "deferred"
        _span(state, "completed", "completed", "dispatch completed", {})
    if judged is not None:
        state.enriched_text = state.enriched_text.replace(judged.typed, judged.text, 1)
        _apply(state, judged)
    return "proceed"


def _fired(state: TurnState, typed: str) -> HookOutcome:
    """Fire the hooks for text that was admitted with no one looking at it."""

    _span(state, "started", "running", "dispatch started", {"input": typed})
    lacks: set[Any] = _of_the_agent(state.app, state.sid)
    if typed not in state.enriched_text:  # another agent's words come with its message
        lacks |= {Power.change, Power.answer}
    return engine.fire(
        On.prompt_submit,
        PromptSubmitEvent(
            session_id=state.sid,
            turn_id=state.turn_id,
            cwd=str(getattr(state.sess, "workspace_root", "") or ""),
            prompt=typed,
            source=source_of(state.app, state.sid, state.user_msg),
        ),
        state.turn_cancel_event,
        lacks=frozenset(lacks),
        check=_has_text,
    )


def _apply(state: TurnState, judged: Judged) -> None:
    """Give the turn what hooks made of its message, and tell the person what they did."""

    names = ", ".join(judged.by) or "A behavior"
    if judged.text != judged.typed:
        notice(
            "hook_prompt_changed",
            f"{names} changed this message before it was sent. It was: {judged.typed}\n"
            f"It is now: {judged.text}",
            by=list(judged.by),
        )
    if judged.answer is not None:
        state.hook_answer = judged.answer
        said = f"{names} answered this message. No model was asked."
        notice("hook_prompt_answered", said, by=list(judged.by))
    state.injections += _waiting.as_injection(said_by(judged.context, judged.context_by))


def _question(app: Any, session_id: str, outcome: HookOutcome) -> str | None:
    """What to ask the person: ``""`` for nothing, ``None`` when the run refuses with nobody there."""

    held = [item.action for item in outcome.taken if isinstance(item.action, Defer)]
    asks: list[Ask] = []
    refused = False
    for item in outcome.questions:
        if not isinstance(ask := item.action, Ask):
            continue
        about = unattended_trust.TrustQuestion(
            unattended_trust.TrustAbout.hook,
            subject=_EVENT,
            question=ask.question,
            plugin=item.plugin,
            hook=item.hook,
            always=ask.always,
            unattended=ask.unattended,
        )
        answer = unattended_trust.answer_alone(app, session_id, about)
        refused = refused or answer is UnattendedTrust.refuse
        if answer is UnattendedTrust.ask:
            asks.append(ask)
    if refused:
        return None
    if not asks and not held:
        return ""
    texts = [ask.question for ask in asks] + [defer.reason for defer in held]
    return "\n".join(filter(None, texts)) or "A behavior asks whether this message may go on."


def _suspend(state: TurnState, question: str) -> bool:
    """Have the message wait for the person; ``False`` when no conversation can show it."""

    pid = suspend_turn_defer(
        state.app,
        sid=state.sid,
        hook_event=_EVENT,
        reason=question,
        resume_text=state.enriched_text,
        prev_status="running",
    )
    if pid is None:
        return False
    _span(
        state,
        "deferred",
        "waiting_user",
        "deferred the turn for out-of-band approval",
        {"permission_id": pid, "reason": question},
        permission_id=pid,
    )
    frame = getattr(state, "context_frame", None)
    if isinstance(frame, dict) and frame.get("id"):
        from clio_agent.gact.enrichment import _finalize_context_frame  # noqa: PLC0415

        _finalize_context_frame(state.app, state.sid, frame["id"], "", "completed", error_info=None)
    return True


def _span(
    state: TurnState, phase: str, status: str, what: str, payload: dict[str, Any], **subject: str
) -> None:
    _emit_semantic_event(
        state.app,
        state.sid,
        f"hook.invocation.{phase}",
        turn_id=state.turn_id,
        trace_id=state.trace_id,
        status=status,
        summary=f"{_EVENT} hook {what}.",
        actor={"hook": _EVENT},
        subject={"message_id": state.user_msg.id, **subject},
        payload=payload,
    )


def _settle_blocked(
    state: TurnState, exc: Exception, *, update_retry_attempt: Callable[..., Any]
) -> None:
    """End the turn of a message a hook refused: the conversation goes to ``error``."""

    _span(state, "blocked", "blocked", "blocked the turn", {"error": str(exc)})
    _emit_semantic_event(
        state.app,
        state.sid,
        "turn.failed",
        turn_id=state.turn_id,
        trace_id=state.trace_id,
        status="blocked",
        summary="CLIO turn was blocked by a UserPromptSubmit hook.",
        actor={"hook": "UserPromptSubmit"},
        subject={"message_id": state.user_msg.id},
        payload={"error": str(exc)},
    )
    state.bus.publish(
        Event(
            type="message.completed",
            session_id=state.sid,
            payload={
                "turn_id": state.turn_id,
                "message_id": state.user_msg.id,
                "stop_reason": "blocked",
                "error_info": {
                    "error": "permission_error",
                    "message": str(exc),
                    "recoverable": True,
                },
            },
        )
    )
    update_retry_attempt(
        "failed",
        metadata_patch={
            "execution_error": "permission_error",
            "executed_user_message_id": state.user_msg.id,
        },
    )
    publish_turn_settled_status(
        state.app, state.sid, "error", payload_extra={"reason": "pre_message hook blocked turn"}
    )


__all__ = [
    "HOOK_ANSWER",
    "PROMPT_KEY",
    "Judged",
    "admitted",
    "expanded",
    "joined",
    "needs_own_turn",
    "run_user_prompt_submit",
    "typed_of",
]
