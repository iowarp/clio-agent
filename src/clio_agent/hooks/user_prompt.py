"""The hooks on a message, before its turn works on it.

A refusal ends the turn and keeps the message. A question waits as a durable Question of the
conversation (:mod:`clio_agent.hooks.turn_approval`) and the message runs after a yes. A change
is what the agent works on, and context is an addition of its own beside the message.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from clio.hooks import HOOK_EVENTS, On
from clio.hooks.actions import Ask, Defer
from clio.hooks.events import PromptSubmitEvent
from clio.hooks.words import Power
from clio.settings import UnattendedTrust
from clio_agent.gact import unattended_trust
from clio_agent.gact.events import Event
from clio_agent.gact.runtime.globals import _emit_semantic_event
from clio_agent.gact.turn_settle_status import publish_turn_settled_status
from clio_agent.gact.turn_state import TurnCancelledDuringPrologue
from clio_agent.hooks import _waiting, engine
from clio_agent.hooks._outcome import HookOutcome
from clio_agent.hooks.defer import suspend_turn_defer
from clio_agent.hooks.lifecycle import waiting_context

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

_EVENT = HOOK_EVENTS[On.prompt_submit]
#: The turn is under way already, so nothing can answer in its place yet.
_LACKS = frozenset({Power.answer})


def run_user_prompt_submit(
    state: TurnState,
    *,
    update_retry_attempt: Callable[..., Any],
) -> str:
    """Fire ``prompt_submit`` and apply what came of it. Returns the turn's action.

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
    held = _waiting.take_held(sessions, state.sid, input_id)
    # Only a person's own yes, bound to this very message, leaves the hooks out.
    if approved_input(state.app, state.sid, input_id):
        _apply(state, held)
        return "proceed"

    _span(state, "started", "running", "dispatch started", {"input": state.enriched_text})
    outcome = engine.fire(
        On.prompt_submit,
        PromptSubmitEvent(
            session_id=state.sid,
            turn_id=state.turn_id,
            cwd=str(getattr(state.sess, "workspace_root", "") or ""),
            prompt=state.enriched_text,
        ),
        state.turn_cancel_event,
        lacks=_LACKS,
    )
    if outcome.stopped:
        raise TurnCancelledDuringPrologue(state.turn_id)
    refusal = outcome.denied.reason if outcome.denied is not None else None
    question = "" if refusal is not None else _question(state, outcome)
    if question is None:
        refusal = unattended_trust.refused_message("what a hook asks about this message")
    if refusal is not None:
        blocked = PermissionError(refusal or f"blocked by a {_EVENT} hook")
        _settle_blocked(state, blocked, update_retry_attempt=update_retry_attempt)
        return "blocked"
    text = outcome.event.prompt
    shaped = _waiting.Shaped(
        outcome.added(), text if text is not None and text != state.enriched_text else None
    )
    if question and _suspend(state, question):
        _waiting.hold(sessions, state.sid, input_id, shaped)
        return "deferred"
    _apply(state, shaped)
    _span(state, "completed", "completed", "dispatch completed", {})
    return "proceed"


def _apply(state: TurnState, shaped: _waiting.Shaped) -> None:
    """Give the turn what hooks made of its message."""

    if shaped.text is not None:
        state.enriched_text = shaped.text
    state.injections += _waiting.as_injection(shaped.context)


def _question(state: TurnState, outcome: HookOutcome) -> str | None:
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
        answer = unattended_trust.answer_alone(state.app, state.sid, about)
        refused = refused or answer is UnattendedTrust.refuse
        if answer is UnattendedTrust.ask:
            asks.append(ask)
    if refused:
        return None
    if not asks and not held:
        return ""
    texts = [ask.question for ask in asks] + [defer.reason for defer in held]
    return "\n".join(filter(None, texts)) or "A hook asks whether this message may go on."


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
