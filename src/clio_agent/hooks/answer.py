"""``Answer`` hooks: see the turn's final answer and act on it before the turn is published.

Fires once per turn at finalize, after the answer channel settled and before the
transcript freezes. The answer may already have streamed, so nothing here is a gate
and nothing changes silently:

* a hook's ``note`` lands as a ``notice`` part under the answer, attributed to it;
* a hook's ``check`` (``passed`` + ``text``) lands as a passed or failed ``notice``;
* a replacement answer lands as a NEW answer part marked as a revision by that hook,
  after a ``revised`` notice naming the hook, its reason and the part it revises; the
  original part is annotated ``superseded_by`` (its text is never rewritten: it was
  sealed and persisted when it closed), so a client can fold it behind the notice.

A hook infrastructure failure is recorded by the dispatcher on its record and never
fails the turn; the outcome is emitted as a ``hook.answer`` semantic event.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from clio.hooks import HOOK_EVENTS, On
from clio.hooks.actions import Check, Note, Revise
from clio.hooks.events import AnswerEvent
from clio_agent.gact.parts import Part
from clio_agent.hooks import engine

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

#: ``notice`` source for every part an Answer hook adds.
ANSWER_HOOK_SOURCE = "answer_hook"


def _notice(agent_id: str, hook_id: str, code: str, text: str, **metadata: str) -> Part:
    return Part(
        id=f"part_answer_hook_{uuid.uuid4().hex[:10]}",
        type="notice",
        source=ANSWER_HOOK_SOURCE,
        code=code,
        agent_id=agent_id,
        text=text,
        metadata={"hook": hook_id, **metadata},
    )


def apply_answer_hooks(
    state: TurnState, *, answer_text: str, answer_part_id: str, agent_id: str
) -> None:
    """Fire ``answer`` on the settled answer and land what the hooks return."""

    if not answer_text.strip() or state.error_info is not None:
        return
    agent = state.dynamic_agent_used
    outcome = engine.fire(
        On.answer,
        AnswerEvent(
            session_id=state.sid,
            turn_id=state.turn_id,
            cwd=str(getattr(state.sess, "workspace_root", "") or ""),
            answer=answer_text,
            agent_id=agent_id,
            agent_ref=str(agent.metadata.get("agent_ref") or "") if agent is not None else "",
        ),
        state.turn_cancel_event,
    )
    if not outcome.records or outcome.stopped:
        return
    transcript = state.transcript
    revised = False
    notes = 0
    for taken in outcome.taken:
        match taken.action:
            case Revise(text=text, reason=reason):
                if not text.strip() or text.strip() == answer_text.strip():
                    continue
                revised = True
                transcript.append_part(
                    _notice(agent_id, taken.hook, "revised", reason, revises=answer_part_id),
                    stream_source="batch",
                )
                revision = Part(
                    id=f"part_answer_revision_{uuid.uuid4().hex[:10]}",
                    type="text",
                    agent_id=agent_id,
                    text=text,
                    metadata={
                        "revises": answer_part_id,
                        "revised_by": taken.hook,
                        "reason": reason,
                    },
                )
                landed = transcript.append_part(revision, stream_source="batch")
                if landed is not None and answer_part_id:
                    transcript.annotate(
                        answer_part_id,
                        superseded_by=landed.id,
                        superseded_by_hook=taken.hook,
                    )
                state.answer_text = text
    for taken in outcome.taken:
        match taken.action:
            case Note(text=text):
                notes += 1
                code = "note"
            case Check(passed=passed, text=text):
                code = "check_passed" if passed else "check_failed"
            case _:
                continue
        transcript.append_part(_notice(agent_id, taken.hook, code, text), stream_source="batch")
    _emit(state, [record.hook for record in outcome.records], revised=revised, notes=notes)


def _emit(state: TurnState, hooks: list[str], *, revised: bool, notes: int) -> None:
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    _emit_semantic_event(
        state.app,
        state.sid,
        "hook.answer",
        turn_id=state.turn_id,
        trace_id=state.trace_id,
        status="completed",
        summary=f"{len(hooks)} answer hook(s) ran.",
        actor={"hook": HOOK_EVENTS[On.answer]},
        payload={"hooks": hooks, "revised": revised, "notes": notes},
    )


__all__ = ["ANSWER_HOOK_SOURCE", "apply_answer_hooks"]
