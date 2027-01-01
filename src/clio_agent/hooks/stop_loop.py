"""Bounded ``Stop``-hook self-loops (P2.5, hooks-research invariant 6).

The ``Stop`` event fires at the turn-finalize boundary (the ported ``post_message``
consumer). P2.5 promotes it from a pure observation to a BOUNDED completion gate: a
Stop hook that returns ``deny`` (``block``) means *"the turn is not actually done —
re-drive one more turn"* (the canonical use: a test-gate hook that blocks while the
suite is red, or a todo-gate that blocks while items are open). The re-drive rides
the EXISTING #1031 idle-hook re-drive seam — the finalize path enqueues a re-drive
into the Core-backed session mailbox and the turn-runner
idle hook (``drain_inbox_to_new_turn``) starts exactly ONE new turn when the slot
clears. No new store: the loop counters live on ``session.metadata`` (the #948
``AgentTask`` no-fifth-store projection pattern, RULE 4).

The re-entry is bounded three ways so it can NEVER run away (the release-gating
invariant):

* **per-hook ``loopLimit``** — how many times ONE hook's block may re-drive within a
  stop-sequence (R5);
* **a global cap** — a hard ceiling on total re-drives per stop-sequence
  (:data:`STOP_LOOP_GLOBAL_CAP_DEFAULT`, the ``CLAUDE_CODE_STOP_HOOK_BLOCK_CAP``
  analog), overridable via ``hooks.stop_loop_cap`` / ``CLIO_HOOKS_STOP_LOOP_CAP``;
* **``stop_hook_active``** — a flag placed in the Stop envelope payload from the 2nd
  firing onward so a hook can self-limit.

When either bound trips, the turn settles DONE (no further re-drive) and a typed
``stop_loop_cap`` reason is recorded (no-silent-fallback) — never an infinite loop,
never a silent stop. :func:`evaluate_stop_loop` is a PURE decision function
(unit-testable in isolation); :func:`run_stop_hooks` is the finalize-boundary
orchestrator that fires the hooks, persists the counters, and enqueues the re-drive.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from clio.hooks import HOOK_EVENTS, On
from clio.hooks.actions import Defer
from clio.hooks.events import StopEvent
from clio_agent.gact.session_input import accept_session_input
from clio_agent.hooks import engine
from clio_agent.hooks._outcome import HookOutcome, HookRecord, Taken
from clio_agent.hooks._reasons import record_hook_reason

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.conversation_assignments import ConversationOutcome
    from clio_agent.gact.types import Session

logger = logging.getLogger(__name__)

STOP = HOOK_EVENTS[On.stop]

#: The hard global ceiling on Stop-driven re-drives within one stop-sequence — the
#: ``CLAUDE_CODE_STOP_HOOK_BLOCK_CAP`` analog. A stop-sequence is the run of
#: consecutive Stop-blocked re-drives; it resets the moment a Stop dispatch settles
#: WITHOUT a block (the agent is genuinely done) or the cap trips.
STOP_LOOP_GLOBAL_CAP_DEFAULT = 8

#: ``session.metadata`` key holding the per-session stop-loop counters (no fifth
#: store): ``{"count": int, "per_hook": {hook_id: int}}``.
STOP_LOOP_METADATA_KEY = "stop_loop"


def global_cap() -> int:
    """Return the effective global Stop-loop cap (config-overridable, default 8).

    Read live from :mod:`clio_agent.conf` so a deployment (or a test) can lower the
    ceiling without a code change. A non-positive configured value is clamped to
    ``1`` so the bound is always meaningful (at least one re-drive, then settle).
    """

    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    value = conf.resolve(
        "hooks.stop_loop_cap",
        env="CLIO_HOOKS_STOP_LOOP_CAP",
        default=STOP_LOOP_GLOBAL_CAP_DEFAULT,
        cast=conf.as_int,
    )
    return max(int(value), 1)


def read_stop_loop_state(session: "Session | None") -> dict[str, Any]:
    """Return the stop-loop counters recorded on ``session.metadata`` (or empties)."""

    if session is None:
        return {"count": 0, "per_hook": {}}
    raw = getattr(session, "metadata", None)
    state = raw.get(STOP_LOOP_METADATA_KEY) if isinstance(raw, Mapping) else None
    if not isinstance(state, Mapping):
        return {"count": 0, "per_hook": {}}
    per_hook = state.get("per_hook")
    return {
        "count": int(state.get("count", 0) or 0),
        "per_hook": dict(per_hook) if isinstance(per_hook, Mapping) else {},
    }


@dataclass(frozen=True)
class StopLoopResult:
    """The bounded-self-loop decision for one Stop dispatch.

    ``redrive`` is the only action-bearing field: when true the finalize orchestrator
    enqueues ONE re-drive turn carrying ``reason`` as the
    "why you are not done yet" feedback. ``capped`` marks a bounded TERMINATION (the
    global ceiling or every blocker's per-hook ``loopLimit`` was reached), which the
    orchestrator records as a typed ``stop_loop_cap`` reason. ``new_state`` is the
    counter snapshot to persist back onto ``session.metadata``.
    """

    redrive: bool = False
    reason: str = ""
    capped: bool = False
    cap_scope: str = ""  # "" | "global" | "per_hook"
    blocking_hook_ids: tuple[str, ...] = ()
    new_state: dict[str, Any] = field(default_factory=lambda: {"count": 0, "per_hook": {}})
    #: P2.6: a Stop hook returned ``defer`` — the turn SUSPENDED (waiting_user) for an
    #: out-of-band approval instead of re-driving or settling. Distinct from ``redrive``
    #: (which continues immediately) and ``capped`` (bounded stop). The pending approval
    #: id is recorded on ``deferred_permission_id`` when a session was available to park.
    deferred: bool = False
    deferred_permission_id: str = ""


def _blocking_hook_ids(outcome: HookOutcome) -> tuple[str, ...]:
    """Return the ids of the hooks that returned a ``deny`` (block) this dispatch."""

    return tuple(record.hook for record in outcome.records if "deny" in record.applied)


def evaluate_stop_loop(
    outcome: HookOutcome,
    prior_state: Mapping[str, Any],
    *,
    loop_limits: Mapping[str, int],
    cap: int,
) -> StopLoopResult:
    """Decide re-drive vs. settle for one Stop dispatch — PURE (no I/O).

    ``prior_state`` is the persisted ``{"count", "per_hook"}`` snapshot; ``count`` is
    the number of re-drives already performed in this stop-sequence and ``per_hook``
    the per-hook honored-block tally. ``loop_limits`` maps each Stop hook's id to its
    ``loopLimit`` (``0`` ⇒ bounded only by the global ``cap``). Rules:

    * No hook blocked ⇒ the agent is DONE; reset the sequence, no re-drive.
    * A hook blocked but the global ``count`` already reached ``cap`` ⇒ bounded stop
      (``cap_scope="global"``), settle done.
    * A hook blocked but EVERY blocker already hit its per-hook ``loopLimit`` ⇒
      bounded stop (``cap_scope="per_hook"``), settle done.
    * Otherwise ⇒ re-drive: bump the global count and each still-eligible blocker's
      tally.
    """

    count = int(prior_state.get("count", 0) or 0)
    per_hook_raw = prior_state.get("per_hook", {})
    per_hook: dict[str, int] = {str(k): int(v or 0) for k, v in (per_hook_raw or {}).items()}
    blocking = _blocking_hook_ids(outcome)

    if outcome.denied is None or not blocking:
        # The agent settled without a Stop block: the stop-sequence is complete.
        return StopLoopResult(new_state={"count": 0, "per_hook": {}})
    reason = outcome.denied.reason

    def _limit_for(hook_id: str) -> int:
        limit = int(loop_limits.get(hook_id, 0) or 0)
        # A 0/negative per-hook limit means "bounded only by the global cap".
        return limit if limit > 0 else cap

    eligible = tuple(h for h in blocking if per_hook.get(h, 0) < _limit_for(h))

    if count >= cap:
        return StopLoopResult(
            reason=reason,
            capped=True,
            cap_scope="global",
            blocking_hook_ids=blocking,
            new_state={"count": 0, "per_hook": {}},
        )
    if not eligible:
        # Every hook that wants to block has exhausted its own loopLimit — a bounded
        # per-hook stop (distinct from the global ceiling; both settle done).
        return StopLoopResult(
            reason=reason,
            capped=True,
            cap_scope="per_hook",
            blocking_hook_ids=blocking,
            new_state={"count": 0, "per_hook": {}},
        )

    new_per_hook = dict(per_hook)
    for hook_id in eligible:
        new_per_hook[hook_id] = new_per_hook.get(hook_id, 0) + 1
    return StopLoopResult(
        redrive=True,
        reason=reason,
        blocking_hook_ids=blocking,
        new_state={"count": count + 1, "per_hook": new_per_hook},
    )


def _loop_limits() -> dict[str, int]:
    """Build the ``{hook_id: loopLimit}`` map from the installed dispatcher."""

    dispatcher = engine.installed()
    if dispatcher is None:
        return {}
    return {hook.id: hook.loop_limit for hook in dispatcher.configured}


def _fire(event: StopEvent, spent: Mapping[str, int], limits: Mapping[str, int]) -> HookOutcome:
    """Fire ``stop``, past a hook that sent this turn back as often as it may.

    The first refusal ends a firing. When it is one that no longer counts, the hooks after it
    are asked too: one of them may still send the turn back.
    """

    asked: set[str] = set()
    records: list[HookRecord] = []
    taken: list[Taken] = []
    first: Taken | None = None
    while True:
        outcome = engine.fire(On.stop, event, admit=lambda hook, _event: hook.id not in asked)
        records += outcome.records
        taken += outcome.taken
        ended = outcome.ended
        used_up = ended is not None and 0 < limits.get(ended.hook, 0) <= spent.get(ended.hook, 0)
        if outcome.stopped or not used_up:
            return replace(
                outcome, ended=ended or first, records=tuple(records), taken=tuple(taken)
            )
        first = first or ended
        asked.update(record.hook for record in outcome.records)


def _enqueue_redrive(app: FastAPI, session_id: str, result: StopLoopResult) -> None:
    """Confirm an attributed hook continuation before hinting shared admission."""

    text = result.reason.strip()
    if not text:
        text = "A Stop hook reported the task is not complete; continue working."
    accept_session_input(
        app,
        session_id,
        text,
        metadata={
            "stop_loop_redrive": True,
            "stop_loop_count": int(result.new_state.get("count", 0) or 0),
            "stop_loop_blocking_hooks": list(result.blocking_hook_ids),
        },
    )


def run_stop_hooks(
    app: FastAPI,
    event: StopEvent,
    *,
    completion: ConversationOutcome | None = None,
) -> StopLoopResult:
    """Fire ``stop`` for a turn that is about to end and apply the bounded self-loop.

    ``event`` says how often the turn was sent back already (``stop_hook_active`` in the
    payload of released hooks). The counters are kept on the conversation, a refusal queues one
    more turn, and a bound that is reached is recorded as ``stop_loop_cap``.
    """

    session_id, turn_id = event.session_id, event.turn_id
    session = app.state.sessions.get(session_id) if session_id else None
    prior = read_stop_loop_state(session)
    prior_count = int(prior.get("count", 0) or 0)
    limits = _loop_limits()
    outcome = _fire(replace(event, sent_back=prior_count), prior["per_hook"], limits)
    if outcome.stopped:
        return StopLoopResult(new_state=prior)
    # A hold (``defer``) has the turn wait for the person instead of ending or going on. A
    # refusal goes before it. On a yes the conversation is released; on a no one more turn runs.
    held = [item.action for item in outcome.taken if isinstance(item.action, Defer)]
    if held and outcome.denied is None:
        from clio_agent import injections  # noqa: PLC0415
        from clio_agent.hooks.defer import suspend_turn_defer  # noqa: PLC0415

        reason = "\n".join(filter(None, (action.reason for action in held)))
        pid = suspend_turn_defer(
            app,
            sid=session_id,
            hook_event=STOP,
            reason=reason or "A Stop hook deferred completion for approval.",
            # The hook's own words, else the reminder ``hook_defer`` (required).
            resume_text=reason.strip() or injections.render("hook_defer", {}) or "",
            prev_status="running",
            completion=completion,
        )
        # It neither went on nor ended, so the counters stay for a turn after a no.
        return StopLoopResult(
            deferred=True, deferred_permission_id=pid or "", reason=reason, new_state=prior
        )
    result = evaluate_stop_loop(
        outcome,
        prior,
        loop_limits=limits,
        cap=global_cap(),
    )

    if result.redrive and completion is not None and completion.error:
        # The turn itself failed (the provider refused, a usage limit): another turn would
        # fail the same way, and the gate's question is one only a working turn can answer.
        record_hook_reason(
            "stop_redrive_skipped_turn_failed",
            event=STOP,
            session_id=session_id,
            turn_id=turn_id,
            error=str(completion.error.get("error") or completion.error.get("reason") or ""),
            hook_ids=list(result.blocking_hook_ids),
        )
        return StopLoopResult(
            reason=result.reason,
            new_state=prior,
            blocking_hook_ids=result.blocking_hook_ids,
        )
    # Persist the new counters (no fifth store: session.metadata, #948 pattern). Only
    # when we actually have a session record to update.
    if session is not None:
        app.state.sessions.update(
            session_id, metadata_patch={STOP_LOOP_METADATA_KEY: result.new_state}
        )

    if result.capped:
        record_hook_reason(
            "stop_loop_cap",
            event=STOP,
            session_id=session_id,
            turn_id=turn_id,
            scope=result.cap_scope,
            prior_count=prior_count,
            hook_ids=list(result.blocking_hook_ids),
        )
    elif result.redrive and session is not None:
        _enqueue_redrive(app, session_id, result)

    return result


def dispatch_stop_for_turn(state: Any, assistant_msg: Any, outputs: Any) -> StopLoopResult | None:
    """:func:`dispatch_stop_at_finalize` for a finalizing turn's state.

    ``turn_finalize`` publishes ``message.completed`` after this decision, marked
    ``stop_hook_redrive`` when the gate queued one more turn, so a client waiting
    for the run's end (``clio-agent -q``) follows that turn instead of returning. A turn
    sent back for its typed output is queued the same way, before any Stop hook is asked.
    """
    from clio_agent.gact.agents import typed_output  # noqa: PLC0415
    from clio_agent.gact.conversation_assignments import ConversationOutcome  # noqa: PLC0415

    if (sent_back := typed_output.send_back(state)) is not None:
        return sent_back
    if state.cancelled_turn:  # the person ended it: no hook sends it back to work
        return None
    error = state.error_info
    agent = state.dynamic_agent_used
    return dispatch_stop_at_finalize(
        state.app,
        StopEvent(
            session_id=state.sid,
            turn_id=state.turn_id,
            cwd=str(getattr(state.sess, "workspace_root", "") or ""),
            answer=state.answer_text,
            agent_ref=str(agent.metadata.get("agent_ref") or "") if agent is not None else "",
            message=assistant_msg.model_dump(exclude_none=True),
        ),
        trace_id=state.trace_id,
        completion=ConversationOutcome(
            outputs=outputs,
            context=getattr(state.pred, "clio_context_boundary", None),
            error=error.model_dump(mode="json") if error is not None else None,
        ),
    )


def dispatch_stop_at_finalize(
    app: FastAPI,
    event: StopEvent,
    *,
    trace_id: str,
    completion: ConversationOutcome | None = None,
) -> StopLoopResult | None:
    """Fire the bounded Stop gate at the turn-finalize boundary + emit observability.

    The whole Stop-hook finalize protocol lives HERE (the hooks owner module), not
    inlined into ``turn_finalize`` (no-accretion): emit the ``hook.invocation.started``
    span, run the bounded self-loop (:func:`run_stop_hooks`), emit a
    ``hook.stop_loop.redrive`` or ``.capped`` span for the decision, then the
    ``completed`` span. A dispatch error is swallowed (the post-turn contract) and
    surfaced as a typed ``hook.invocation.failed`` span — never fatal to the settled
    turn. Returns the :class:`StopLoopResult`, or ``None`` if the dispatch failed.
    """

    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    session_id, turn_id = event.session_id, event.turn_id
    assistant_msg_id = str(event.message.get("id") or "")
    try:
        _emit_semantic_event(
            app,
            session_id,
            "hook.invocation.started",
            turn_id=turn_id,
            trace_id=trace_id,
            status="running",
            summary="Stop hook dispatch started.",
            actor={"hook": "Stop"},
            subject={"message_id": assistant_msg_id},
            # The message is recorded in the transcript; the span names it. Embedding it
            # copied a whole turn into the event (13.2 MB in one P7 journal, 2026-11-03).
            payload={"assistant_parts": len(event.message.get("parts") or [])},
        )
        result = run_stop_hooks(app, event, completion=completion)
        if result.redrive:
            _emit_semantic_event(
                app,
                session_id,
                "hook.stop_loop.redrive",
                turn_id=turn_id,
                trace_id=trace_id,
                summary="Stop hook blocked — re-driving one more turn (bounded).",
                actor={"hook": "Stop"},
                subject={"message_id": assistant_msg_id},
                payload={
                    "count": int(result.new_state.get("count", 0) or 0),
                    "blocking_hooks": list(result.blocking_hook_ids),
                },
            )
        elif result.deferred:
            _emit_semantic_event(
                app,
                session_id,
                "hook.stop_loop.deferred",
                turn_id=turn_id,
                trace_id=trace_id,
                status="waiting_user",
                summary="Stop hook deferred completion — turn suspended for out-of-band approval.",
                actor={"hook": "Stop"},
                subject={"message_id": assistant_msg_id},
                payload={"permission_id": result.deferred_permission_id},
            )
        elif result.capped:
            _emit_semantic_event(
                app,
                session_id,
                "hook.stop_loop.capped",
                turn_id=turn_id,
                trace_id=trace_id,
                summary="Stop-loop cap tripped — turn settled done (stop_loop_cap).",
                actor={"hook": "Stop"},
                subject={"message_id": assistant_msg_id},
                payload={
                    "scope": result.cap_scope,
                    "blocking_hooks": list(result.blocking_hook_ids),
                },
            )
        _emit_semantic_event(
            app,
            session_id,
            "hook.invocation.completed",
            turn_id=turn_id,
            trace_id=trace_id,
            summary="Stop hook dispatch completed.",
            actor={"hook": "Stop"},
            subject={"message_id": assistant_msg_id},
            payload={},
        )
        return result
    except Exception:  # noqa: BLE001 - post-turn contract: a Stop dispatch never breaks a settled turn
        _emit_semantic_event(
            app,
            session_id,
            "hook.invocation.failed",
            turn_id=turn_id,
            trace_id=trace_id,
            status="failed",
            summary="Stop hook dispatch failed and was swallowed by policy.",
            actor={"hook": "Stop"},
            subject={"message_id": assistant_msg_id},
            payload={},
        )
        return None
