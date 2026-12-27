"""Turn start, off the loop (#1334): everything between "the turn task started" and
"forward" that blocks on the ARC store or runs operator hooks.

Formerly the inline prologue of ``turn.py::_run_turn_in_background``, which ran ON the
server loop: the user message's transcript persist (deferred here from the accept path),
the ``turn.started`` semantic event, context enrichment, the long-term memory snapshot
(a store read on a session's first turn), and the ``UserPromptSubmit`` hooks (operator
subprocesses). Each store write is ~90 ms of ``threading.wait`` on the loop; the live
#1334 gate measured ~1.7 s per turn start. The orchestrator now awaits
:func:`prepare_turn_off_loop` through ``turn_forward._run_turn_setup_off_loop`` (turn
executor, contextvars copied), the same rail the forward and finalize use.

Order is preserved exactly: the transcript job first (so the user message's atoms
precede everything the turn appends), then the event, enrichment, the frame, the hooks. The ``run_user_prompt_submit`` outcome is returned; anything but
``"proceed"`` ends the turn in the orchestrator, as before. An attached-context failure
is carried on ``state.context_file_error`` and raised at the commit-to-run seam.

Cancel contract (L1 slice, #1339 follow-on): a turn has ONE cancel token, the
per-turn ``threading.Event`` ``state.turn_cancel_event`` (the same one a hard
``/cancel`` trips via ``cancel_session_state``). :func:`prepare_turn_off_loop`
checks it before EVERY step below and stops immediately -- emitting nothing
further -- the moment it is set, by raising
:class:`~clio_agent.gact.turn_state.TurnCancelledDuringPrologue`. That leaves
:attr:`~clio_agent.gact.turn_state.TurnState.prologue_phase` at ``"running"``
(never flipped to ``"completed"``), which is the ONE signal
``turn_prologue_guard`` needs to settle the turn typed instead of either
crashing on unset fields or mislabeling it ``turn_prologue_never_ran``. The
``UserPromptSubmit`` hook dispatch is handed the SAME token
(``cancel_event=state.turn_cancel_event``): a hook subprocess already spawned
when the cancel fires is killed (its whole process tree) by
:mod:`clio_agent.gact.hooks.adapters`, which raises
:class:`~clio_agent.gact.hooks.wire.HookCancelled` -- treated identically to
the checkpoint signal. Any exception that is NOT one of these two cancel
signals is a REAL prologue crash: :func:`prepare_turn_off_loop` records it on
``state.prologue_error`` and flips the phase to ``"failed"`` so the guard can
settle with the actual cause.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable

from clio_agent.gact import run_trace, run_trust
from clio_agent.gact.agents import typed_output
from clio_agent.gact.agents.prompt_basis import PLUGIN_CHANGE_SOURCE, plugin_change_note
from clio_agent.gact.child_report_fit import CHILD_REPORT_SOURCE, child_report_note
from clio_agent.gact.enrichment import (
    _context_file_turn_provenance,
    _record_context_frame,
    enrich_turn_context,
)
from clio_agent.gact.events import _publish_transcript_event
from clio_agent.gact.finish_reminder import FINISH_WORK_SOURCE, finish_work_reminder
from clio_agent.gact.memory.snapshot import prepare_session_memory
from clio_agent.gact.part_atom_minter import open_turn_minter
from clio_agent.gact.replanning import replan_suggestion
from clio_agent.gact.runtime import bringup_timing
from clio_agent.gact.runtime.globals import (
    _ContextFileAccessError,
    _emit_semantic_event,
    _session_agent_id,
)
from clio_agent.gact.summon import SUMMONS_KEY, open_turn, summon_injections
from clio_agent.gact.turn_state import (
    PROLOGUE_COMPLETED,
    PROLOGUE_FAILED,
    PROLOGUE_RUNNING,
    TurnCancelledDuringPrologue,
)
from clio_agent.gact.turn_watchdog import cancel_requested
from clio_agent.gact.working_state import working_state_injections

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

logger = logging.getLogger(__name__)

#: Typed reason for a deferred user-message persist the turn never got to run.
DEFERRED_JOB_ORPHANED = "deferred_user_message_persist_orphaned"


def _check_not_cancelled(state: "TurnState") -> None:
    """Raise if this turn's cancel token has tripped.

    The ONE cooperative checkpoint every prologue step below is gated on (Cancel
    contract, L1 slice): ``prepare_turn_off_loop`` calls this before EVERY step, so a
    hard ``/cancel`` landing anywhere in the prologue stops it before the NEXT step
    runs -- no further semantic events, no further RPCs, no hook subprocess started.
    """

    if cancel_requested(state):
        raise TurnCancelledDuringPrologue(state.turn_id)


def _prepare_turn_off_loop_steps(
    state: "TurnState", *, update_retry_attempt: Callable[..., Any]
) -> str:
    """The prologue's linear body -- see :func:`prepare_turn_off_loop` for the
    phase/cancel wrapper around this. Raises ``TurnCancelledDuringPrologue`` (via
    :func:`_check_not_cancelled`) the moment the turn's cancel token trips, and
    whatever the deferred transcript job raises (``TranscriptIngestError``: the user
    message could not be persisted).
    """

    _check_not_cancelled(state)
    # #1334 / #1337: the session's minter takes every later deferred persist (a steer,
    # an a2ui part); the user message's own persist runs first, inline, must-succeed.
    open_turn_minter(state.app, state.sid, state.turn_id)

    _check_not_cancelled(state)
    job = state.transcript_job.take() if state.transcript_job is not None else None
    if job is not None:
        job()

    _check_not_cancelled(state)
    state.otel_trace_id = run_trace.open_turn(state)
    run_trust.open_turn(state.app, state.sid)
    is_harness_wake = getattr(state.user_msg, "role", "user") != "user"
    _emit_semantic_event(
        state.app,
        state.sid,
        "turn.started",
        turn_id=state.turn_id,
        trace_id=state.trace_id,
        status="running",
        summary=(
            "Harness wake turn accepted and CLIO runtime started."
            if is_harness_wake
            else "User turn accepted and CLIO runtime started."
        ),
        actor={"role": "system" if is_harness_wake else "user"},
        subject={"message_id": state.user_msg.id},
        payload={"text": state.user_text, "retry_attempt_id": state.retry_attempt_id},
    )
    _publish_transcript_event(
        state.bus,
        state.sid,
        "turn.started",
        {
            "turn_id": state.turn_id,
            "agent_id": state.turn_agent_id or _session_agent_id(state.sess) or "main",
        },
    )
    bringup_timing.timer_for_session(state.app, state.sid).end_phase("turn.accept_gap")

    # iowarp/clio-agent#5: prepend attached context files to the user's text so the
    # agent's forward() sees them as primed input (plain concat, expert-agnostic).
    state.context_file_error = None
    state.context_file_provenance = _context_file_turn_provenance(
        state.app, state.sid, status="prepared"
    )
    _check_not_cancelled(state)  # the enrichment step is checked too
    try:
        # #1215 S5: enrich_turn_context times BOTH mechanisms below as ONE
        # "enrichment" bring-up phase (owner module gact/enrichment.py).
        state.enriched_text = enrich_turn_context(
            state.app, state.sid, state.user_text, state.user_msg
        )
        timer = bringup_timing.timer_for_session(state.app, state.sid)
        # Long-term memory: pin the session's ## Memory block off-loop; builders.py
        # places it in self.system_prompt alongside skills (shared with subagents).
        with timer.phase("prologue.memory"):
            prepare_session_memory(state.app, state.sid, state.sess, state.turn_id)
            state.sess = state.app.state.sessions.get(state.sid) or state.sess
        # Working state: plan mode, the plan (draft/approved) and the todos (empty when absent).
        with timer.phase("prologue.working_state"):
            working = working_state_injections(state.app, state.sid, state.sess)
        # P1.6d #1068: surface a pending stall-triggered replanning suggestion once (no-op otherwise).
        replan = replan_suggestion(state.app, state.sid, state.sess)
        # Plugin changes applied as a note, until a compaction folds them into the prompt.
        plugin_change = plugin_change_note(state.app, state.sid)
        # A session another agent started: its answer goes to that agent, whole.
        child_report = child_report_note(state.app, state.sid, state.sess)
        # Carry the request through (providers the reminder names, root sessions).
        finish = finish_work_reminder(state.app, state.sid)
        # CLIO's own additions: recorded by the agent loop as messages of their own,
        # ahead of the user's message, never glued into the user's text.
        summoned = state.user_msg.metadata.get(SUMMONS_KEY)
        state.injections = [
            (source, block)
            for source, block in (
                *working,
                ("replan", replan),
                (PLUGIN_CHANGE_SOURCE, plugin_change),
                (CHILD_REPORT_SOURCE, child_report),
                (FINISH_WORK_SOURCE, finish),
                (typed_output.NOTE_SOURCE, typed_output.turn_note(state)),
                # What the person summoned; a server's marker is expanded by the agent
                # loop, which holds the deferred catalog (summon.py).
                *summon_injections(state.app, state.sid, summoned),
            )
            if block
        ]
        open_turn(state.app, state.turn_id, state.user_msg.id, summoned)
    except _ContextFileAccessError as exc:
        state.enriched_text = state.user_text
        state.context_file_error = exc.error_info
        state.context_file_provenance = _context_file_turn_provenance(
            state.app, state.sid, status="error"
        )
    _check_not_cancelled(state)
    with bringup_timing.timer_for_session(state.app, state.sid).phase("prologue.context_frame"):
        state.context_frame = _record_context_frame(
            state.app,
            state.sid,
            state.sess,
            state.user_msg,
            user_text=state.user_text,
            enriched_text=state.enriched_text,
            context_error=state.context_file_error,
            injections=state.injections,
        )
    # P2.2 #1070 / P2.6 #1074: UserPromptSubmit hooks (the ported ``pre_message``
    # consumer). A deny VETOES the turn (session -> error); a ``defer`` SUSPENDS it for
    # out-of-band approval (waiting_user, resume as a new turn). The whole finalize-
    # boundary protocol lives in the hooks owner module (no-accretion) — this is only
    # the call site: any non-"proceed" outcome ends the turn in the orchestrator.
    if state.context_file_error is not None:
        return "proceed"
    _check_not_cancelled(state)
    from clio_agent.gact.hooks.user_prompt import run_user_prompt_submit  # noqa: PLC0415

    with bringup_timing.timer_for_session(state.app, state.sid).phase("prologue.prompt_hooks"):
        return run_user_prompt_submit(state, update_retry_attempt=update_retry_attempt)


def prepare_turn_off_loop(state: "TurnState", *, update_retry_attempt: Callable[..., Any]) -> str:
    """Run the turn prologue on the executor. Returns the ``UserPromptSubmit`` outcome.

    Sets :attr:`~clio_agent.gact.turn_state.TurnState.prologue_phase` on entry
    (``"running"``) and exit (``"completed"`` on a clean return). A
    ``TurnCancelledDuringPrologue``/``HookCancelled`` escaping :func:`
    _prepare_turn_off_loop_steps` leaves the phase at ``"running"`` (re-raised
    unchanged, no ``prologue_error``) -- ``turn_prologue_guard`` reads that as
    "cancelled mid-prologue". Any OTHER exception (the deferred transcript job
    raising ``TranscriptIngestError``, or a genuine bug in an enrichment/hook step)
    is captured on ``state.prologue_error`` and flips the phase to ``"failed"`` so
    the guard settles with the REAL cause instead of a fabricated one.
    """

    from clio_agent.gact.hooks.wire import HookCancelled  # noqa: PLC0415

    state.prologue_phase = PROLOGUE_RUNNING
    try:
        outcome = _prepare_turn_off_loop_steps(state, update_retry_attempt=update_retry_attempt)
    except (TurnCancelledDuringPrologue, HookCancelled):
        raise
    except BaseException as exc:  # noqa: BLE001 - carry the REAL cause to the guard
        state.prologue_error = exc
        state.prologue_phase = PROLOGUE_FAILED
        raise
    else:
        state.prologue_phase = PROLOGUE_COMPLETED
        return outcome


__all__ = ["prepare_turn_off_loop"]
