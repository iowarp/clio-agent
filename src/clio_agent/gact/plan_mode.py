"""Plan-mode reminder attachment + plan-file lifecycle — the per-turn plan-mode contract.

Owner module for the plan-mode PROMPT surface (P1.2 #1064) and the plan-file lifecycle
(P1.3 #1065). ``session.mode`` used to be plumbed to every agent ``forward()`` and then
discarded (``builders.py``), so the model got ZERO signal it was in plan mode — and any signal
placed in the system prompt is lost once the KV-cache prefix is compacted. This module
re-injects the plan-mode contract into the model's *turn input* each turn (exactly like
``enrichment.pending_task_notifications`` re-injects observe-later results), so it
survives compaction without invalidating the prefix.

**Plan-file lifecycle (P1.3 #1065).** clio owns the plan file's PATH, EXISTENCE, and GUIDANCE —
the MODEL authors its content. On the first plan-mode turn a deterministic path
(:func:`_compute_plan_file_path`) is computed under ``grant_resolver.plans_dir()`` (a slug of the
session's first user prompt/title, session-id-suffixed for per-session uniqueness) and RECORDED on
``session.metadata`` (:data:`_PLAN_FILE_METADATA_KEY`) via ``sessions.update(metadata_patch=…)`` —
the #948 ``AgentTask`` no-fifth-store projection pattern, NOT ``workflow_state``, NOT a new store.
The recorded path always falls within the P1.1 plan-ACL carve-out glob (``<plans>/*.md``) so the
model can actually write it via ``fs_write_file`` / ``fs_edit_file`` (asserted at computation). Because the path
is recorded once and re-read thereafter, it is STABLE across turns regardless of derivation source.
clio never pre-writes the file's content; the reminder only points the model at the path.

Kept LEAN so plan mode never bloats context: a FULL reminder (create-vs-edit branch, adaptive
structure hint, epistemic-ledger headers, staleness + show-the-plan rules) is injected only on the
first plan turn, immediately after a compaction (which drops the earlier one from the model's
view), and once per the active variant's ``full_interval`` turns (the default cadence lives at
:data:`clio_agent.gact.planning._DEFAULT_FULL_INTERVAL`); every turn in between carries a
single-line marker. The tiny suppression counter lives on ``session.metadata`` alongside the plan
path.

The block is SERVER grounding prepended to the turn input — never user text, never model output
— so it carries a stable, greppable marker (:data:`PLAN_MODE_REMINDER_MARKER`, the #881 marker
discipline). ``turn.py`` calls :func:`plan_mode_reminder` from its enrichment step. Its wording is
the reminder ``clio.reminder.plan_mode`` and its ``plan_mode_*`` pieces
(``plugins/builtin/core/ai.iowarp.clio/injections/``); this module decides when the full contract is due.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent import paths
from clio_agent.gact import context
from clio_agent.gact.artifacts.observer_bridge import observer_call_id
from clio_agent.gact.plan_review import ensure_owned_plan_directory, plan_review_content
from clio_agent.gact.planning import (
    PLAN_MODE_REMINDER_MARKER,
    plan_mode_reminder_block,
    plan_variant_guidance,
    recorded_plan_variant,
    recorded_playbook,
)
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.routes.deps import GactDeps
    from clio_agent.gact.turn_state import TurnState

#: Re-export: the plan-mode reminder marker + block composer now live in the owner module
#: gact/planning.py (P1.6a #1068). Importers of these names from plan_mode keep working.
__all__ = ["PLAN_MODE_REMINDER_MARKER", "plan_mode_reminder_block"]

#: The block composer under its historical private name (kept for existing importers/tests).
_plan_mode_reminder_block = plan_mode_reminder_block

#: ``session.metadata`` key holding the tiny per-session suppression counter (no fifth store).
_PLAN_REMINDER_STATE_KEY = "plan_mode_reminder"

#: ``session.metadata`` key holding the deterministic plan-file path (P1.3 #1065; no fifth store).
_PLAN_FILE_METADATA_KEY = "plan_file"

#: Cap the prompt/title-derived slug component so a long first prompt cannot bloat the filename.
_PLAN_SLUG_MAX_LEN = 60


def _session_compaction_count(app: "FastAPI", sid: str) -> int:
    """Return how many compaction records are in this session's live transcript.

    Every compaction records a summarization injection (``gact.summarization_record``).
    Counting them gives a monotonic "a compaction happened since the last full plan
    reminder" signal -- the trigger to re-inject the full contract (it would otherwise
    have been compacted out of the model's view).
    """
    from clio_agent.gact.summarization_record import as_summarization  # noqa: PLC0415

    return sum(
        1
        for msg in app.state.messages.get(sid, []) or []
        for part in getattr(msg, "parts", []) or []
        if as_summarization(part) is not None
    )


def _slugify(text: str) -> str:
    """Return a filesystem-safe slug (lowercase alnum + hyphens) of ``text`` (empty if none).

    Collapses every non-alphanumeric run to a single hyphen and trims edge hyphens, so the result
    can carry NO path separator, ``..``, or extension dot — the property that keeps a derived plan
    filename provably inside the plans dir (it cannot traverse out of the carve-out).
    """

    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:_PLAN_SLUG_MAX_LEN].strip("-")


def _first_user_text(app: "FastAPI", sid: str) -> str:
    """Return the first user message's text for ``sid`` (empty when none is recorded yet)."""

    for msg in app.state.messages.get(sid, []) or []:
        if str(getattr(msg, "role", "") or "") != "user":
            continue
        text = " ".join(
            part.text.strip()
            for part in getattr(msg, "parts", []) or []
            if getattr(part, "type", "") == "text" and str(getattr(part, "text", "") or "").strip()
        ).strip()
        if text:
            return text
    return ""


def _compute_plan_file_path(app: "FastAPI", sid: str, session: Any) -> Path:
    """Compute the deterministic plan-file path for a session (P1.3 #1065).

    ``<plans>/<slug>.md`` where ``slug`` derives from the session's first user prompt (falling back
    to the session title, then the session id) and is suffixed with the session-id tail so two
    sessions sharing a first prompt never collide on one file. The path is asserted to fall within
    the P1.1 plan-ACL carve-out glob (``<plans>/*.md``) so the model can write it in plan mode.
    """

    from clio_agent.gact.runtime.grant_resolver import plans_dir  # noqa: PLC0415

    raw_sid = str(getattr(session, "id", "") or sid)
    sid_tail = _slugify(raw_sid.rsplit("_", 1)[-1]) or "session"
    base_slug = _slugify(_first_user_text(app, sid) or str(getattr(session, "title", "") or ""))
    slug = f"{base_slug}-{sid_tail}" if base_slug else sid_tail

    plans = _session_plans_dir(app, session, fallback=plans_dir())
    path = (plans / f"{slug}.md").resolve(strict=False)
    plan_glob = f"{plans}{os.sep}*.md"
    assert fnmatch.fnmatchcase(str(path), plan_glob), (  # noqa: S101 - carve-out invariant guard
        f"computed plan-file path {path!r} escapes the plan-ACL carve-out {plan_glob!r}"
    )
    return path


def _session_plans_dir(app: "FastAPI", session: Any, *, fallback: Path) -> Path:
    """Resolve the workspace-owned plans directory before the live tool context is bound."""

    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415

    active_root = str(get_active_tool_workspace_root() or "").strip()
    if active_root:
        return (paths.workspace_state_dir(active_root) / "plans").resolve(strict=False)

    workspace_id = str(getattr(session, "workspace_id", "") or "").strip()
    workspaces = getattr(app.state, "workspaces", None)
    workspace = workspaces.get(workspace_id) if workspaces is not None and workspace_id else None
    root_path = str(getattr(workspace, "root_path", "") or "").strip()
    if root_path:
        return (paths.workspace_state_dir(root_path) / "plans").resolve(strict=False)
    return fallback.resolve(strict=False)


def recorded_plan_file(session: Any) -> str | None:
    """Return the plan-file path recorded on ``session.metadata`` (``None`` when unset)."""

    metadata = getattr(session, "metadata", None)
    if isinstance(metadata, Mapping):
        value = metadata.get(_PLAN_FILE_METADATA_KEY)
        if isinstance(value, str) and value:
            return value
    return None


def plan_file_exists(session: Any) -> bool:
    """Return whether the plan file recorded for ``session`` exists on disk (P1.3 #1065)."""

    path = recorded_plan_file(session)
    return path is not None and Path(path).exists()


def plan_mode_reminder(app: "FastAPI", sid: str, session: Any, *, force_full: bool = False) -> str:
    """The plan-mode reminder as this turn's CLIO addition when the session is in plan mode.

    Empty for every non-plan mode (edit/architect) — the addition is scoped to ``plan`` for
    now (P1.2). In plan mode it returns a reminder block (recorded by the agent loop as its
    own message) and advances a tiny suppression counter on ``session.metadata`` so the FULL contract is
    injected on the first plan turn, immediately after any compaction, and once per the active
    variant's ``full_interval`` turns (default :data:`clio_agent.gact.planning._DEFAULT_FULL_INTERVAL`);
    a one-line marker is injected on every turn in between. Because it rides the per-turn input
    (not the system prompt), it survives compaction
    without invalidating the KV-cache prefix — the fix for "plan mode lost after compaction".
    ``force_full`` supplies the same contract when a skill enters or changes the
    planning posture during an already-running turn.
    """

    mode = str(getattr(session, "mode", "") or "")
    if mode != "plan":
        return ""

    metadata = getattr(session, "metadata", None)
    state = metadata.get(_PLAN_REMINDER_STATE_KEY) if isinstance(metadata, Mapping) else None
    first_time = not isinstance(state, Mapping)

    # P1.3 #1065: compute the deterministic plan-file path ONCE and record it on session.metadata
    # (no fifth store). Thereafter the recorded path is re-read, so it is stable across turns.
    metadata_patch: dict[str, Any] = {}
    plan_file = recorded_plan_file(session)
    if plan_file is None:
        plan_file = str(_compute_plan_file_path(app, sid, session))
        metadata_patch[_PLAN_FILE_METADATA_KEY] = plan_file
    # CLIO owns the plan path and its parent directory; the model owns only the
    # Markdown content. Without this, a clean checkout cannot make its first
    # permitted plan write because the edit tool intentionally does not create
    # missing parent directories.
    owned_plans = _session_plans_dir(
        app,
        session,
        fallback=Path(plan_file).resolve(strict=False).parent,
    )
    ensure_owned_plan_directory(plan_file, owned_directory=owned_plans)
    exists = Path(plan_file).exists()

    # P1.6a #1068: a recorded plan VARIANT (plan_workflow / plan_small) shapes the reminder — a
    # different structure hint, extra plan sections, and a different full-reminder cadence. No tag
    # resolves to the default guidance, whose pieces reproduce the pre-P1.6 block byte-for-byte.
    variant = recorded_plan_variant(session)
    guidance = plan_variant_guidance(variant)

    # P1.6b #1068: an ACTIVE operator playbook presents its ordered steps as the required plan
    # skeleton, replacing the (variant or default) structure hint. No playbook resolves to None,
    # leaving the block byte-for-byte unchanged.
    playbook = recorded_playbook(session)

    compactions = _session_compaction_count(app, sid)
    prev_turn = int(state.get("turn_index", 0)) if isinstance(state, Mapping) else 0
    last_full = int(state.get("last_full_turn", 0)) if isinstance(state, Mapping) else 0
    last_full_compactions = (
        int(state.get("compactions_at_last_full", 0)) if isinstance(state, Mapping) else 0
    )
    turn_index = prev_turn + 1

    compacted_since_full = compactions > last_full_compactions
    window_elapsed = (turn_index - last_full) >= guidance.full_interval
    full = force_full or first_time or compacted_since_full or window_elapsed

    metadata_patch[_PLAN_REMINDER_STATE_KEY] = {
        "turn_index": turn_index,
        "last_full_turn": turn_index if full else last_full,
        "compactions_at_last_full": compactions if full else last_full_compactions,
    }
    app.state.sessions.update(sid, metadata_patch=metadata_patch)
    if variant and full:
        # Typed, greppable trace when a variant actually shapes the (full) reminder — the plan
        # variants change behaviour, so the change is never silent (no-silent-fallback ground rule).
        trace.event(
            "PLAN",
            "plan variant %s shaping full reminder for %s (full_interval=%d)",
            variant,
            sid,
            guidance.full_interval,
        )
    return _plan_mode_reminder_block(
        full=full,
        plan_file=plan_file,
        exists=exists,
        guidance=guidance,
        playbook=playbook,
        app=app,
        session_id=sid,
    )


# P1.4 #1066 — plan_exit tool + N-way approval + constraint-lift + durable defer.
# ``plan_exit`` is a TURN-ENDING YIELD, structurally identical to the ask-user pause
# (``turn_finalize.maybe_pause_for_user``): the model records the request via the tool, the
# post-forward seam (:func:`maybe_pause_for_plan_exit`) mints an approval ``UserQuestion`` and
# flips the session to ``waiting_user``, and the answer route (:func:`resolve_plan_exit_answer`)
# applies the approved mode transition + constraint-lifting message and resumes the run. Because
# the resume rides the SAME ``UserQuestion`` store + ``start_background_user_turn`` /
# ``enqueue_user_steer`` fold ask-user uses (#1031 deferred resume), an approval that arrives after
# the turn ends resumes as a new turn with no new store and no held thread (RULE 4 / ⚑).


class PlanExitError(RuntimeError):
    """A ``plan_exit`` precondition failed before any session mutation."""


#: Pending model-requested plan exit, stored on the existing session record.
_PLAN_EXIT_PENDING_KEY = "pending_plan_exit"

#: Marks a ``UserQuestion`` as a Plan-exit N-way approval.
PLAN_EXIT_APPROVAL_META = "plan_exit_approval"

#: The approval modes a plan can be approved into, in the order and with the labels and
#: descriptions of the session's approval control (gact-tui ``SESSION_APPROVAL_OPTIONS``).
#: Each option's value IS the ``approval_mode`` the session executes the plan under.
PLAN_EXIT_APPROVAL_MODES: tuple[tuple[str, str, str], ...] = (
    ("ask", "Ask first", "Ask before edits or commands."),
    ("auto-edits", "Workspace edits", "Edit files without asking."),
    ("ai-review", "AI review", "Let AI review each action."),
    ("spotter-ai", "SPOTTER review", "An AI agent watches the session."),
    ("bypass", "Bypass checks", "Run without asking."),
)
_PLAN_EXIT_MODE_VALUES = frozenset(
    value for value, _label, _description in PLAN_EXIT_APPROVAL_MODES
)

#: The card options ``plan_exit``'s ``recommendedMode`` may name, in card order.
_PLAN_EXIT_RECOMMENDED_MODES: tuple[str, ...] = (
    *(value for value, _label, _description in PLAN_EXIT_APPROVAL_MODES),
    "exit_only",
)

#: Decision values cards minted before per-mode approval still carry, and the mode each meant.
_LEGACY_PLAN_EXIT_MODES = {"auto": "auto-edits", "interactive": "ask"}

#: The approval decisions the approver selects. ``clear_context`` is a co-selectable MODIFIER, not a
#: decision — it may accompany any approve/reject.
_PLAN_EXIT_DECISIONS: tuple[str, ...] = (
    *(value for value, _label, _description in PLAN_EXIT_APPROVAL_MODES),
    *_LEGACY_PLAN_EXIT_MODES,
    "exit_only",
    "reject",
)
_PLAN_EXIT_CLEAR_CONTEXT = "clear_context"


def plan_exit_approval_mode(decision: str) -> str | None:
    """The ``approval_mode`` an approving plan-exit decision executes under, else ``None``."""

    if decision in _PLAN_EXIT_MODE_VALUES:
        return decision
    return _LEGACY_PLAN_EXIT_MODES.get(decision)


def plan_exit_default_option(session: Any) -> str:
    """The approve option a plan card preselects: the session's approval mode before planning.

    Plan mode never changes ``approval_mode``, so the session's current value is the mode it
    had before planning.
    """

    mode = str(getattr(session, "approval_mode", "") or "")
    return mode if mode in _PLAN_EXIT_MODE_VALUES else "ask"


def _unanswered_asks(app: "FastAPI", sid: str) -> list[str]:
    """Handles of this session's ``ask_user`` questions still waiting for the person.

    ``ask_user`` returns at once with a handle, so a plan handed back before the answer
    arrives would be written without it.
    """
    history = app.state.task_history
    tasks = (
        history.task_snapshot(handle)
        for handle in history.task_handles(kind="Question", session_id=sid, active_only=True)
    )
    return sorted(
        task.handle
        for task in tasks
        if task is not None
        and task.tool == "ask_user"
        and task.raw_status == "pending"
        and task.owner.session_id == sid
    )


def _record_plan_exit_request(
    app: "FastAPI",
    sid: str,
    session: Any,
    *,
    summary: str,
    recommended_mode: str,
    risk_notes: str,
) -> str:
    """Validate a ``plan_exit`` call and stash the pending request on ``session.metadata``.

    Hard-errors (raising :class:`PlanExitError`, mutating nothing) when the session is not in plan
    mode or no plan file exists at the recorded/expected path — the two required guardrails. On
    success the request rides ``session.metadata[_PLAN_EXIT_PENDING_KEY]`` (no fifth store) and the
    post-forward :func:`maybe_pause_for_plan_exit` seam surfaces it as an approval question.
    """

    mode = str(getattr(session, "mode", "") or "")
    if mode != "plan":
        raise PlanExitError(
            f"plan_exit is only available in plan mode (this session is in '{mode or 'edit'}' mode)."
        )
    plan_file = recorded_plan_file(session) or str(_compute_plan_file_path(app, sid, session))
    if not (plan_file and Path(plan_file).exists()):
        raise PlanExitError(
            f"cannot exit plan mode: no plan file exists at {plan_file}. Write the plan with "
            "plan_update before calling plan_exit."
        )
    if waiting := _unanswered_asks(app, sid):
        raise PlanExitError(
            f"cannot exit plan mode yet: the person has not answered your question "
            f"{', '.join(waiting)}. Wait for the answer with wait_tasks, use it in the plan, "
            "then call plan_exit."
        )
    clean_summary = str(summary or "").strip()
    if not clean_summary:
        raise PlanExitError(
            "plan_exit requires a 1-2 sentence 'summary' of the plan you are handing back for approval."
        )
    rec = str(recommended_mode or "").strip().lower()
    if rec and rec not in _PLAN_EXIT_RECOMMENDED_MODES:
        raise PlanExitError(
            f"recommendedMode must be one of {', '.join(_PLAN_EXIT_RECOMMENDED_MODES)} "
            f"(got {recommended_mode!r})."
        )
    app.state.sessions.update(
        sid,
        metadata_patch={
            _PLAN_EXIT_PENDING_KEY: {
                "summary": clean_summary,
                "recommended_mode": rec,
                "risk_notes": str(risk_notes or "").strip(),
                "plan_file": plan_file,
                "invocation_id": observer_call_id(),
                "assignment_handle": context.current_turn().assignment_handle,
                "context_epoch": context.current_turn().context_epoch,
                "surfaced": False,
            }
        },
    )
    from clio_agent.gact import unattended, unattended_plan  # noqa: PLC0415

    if unattended.is_unattended(app, sid):
        return unattended_plan.HANDED_BACK.format(plan_file=plan_file)
    return (
        f"Plan handed back for approval. The person reviews {plan_file} and approves or rejects it, "
        "so your turn ends here. If they approve, you are resumed with the plan as your task, to "
        "carry out through to completion and its checks."
    )


def build_plan_exit_tool(agent_def: Any) -> Any:
    """Build the ``plan_exit`` dspy.Tool — the model's turn-ending yield to request plan approval.

    Auto-attached to every react expert (like ``create_artifact``), it self-guards on plan mode so a
    call outside plan mode hard-errors ("not in plan mode") and a call with no plan file hard-errors
    naming the expected path. It reads the plan from ``session.metadata['plan_file']`` — there is NO
    plan-content parameter. On success it records the request and ends the turn for approval.
    """

    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415

    def plan_exit(summary: str, recommendedMode: str = "", riskNotes: str = "") -> str:  # noqa: N803
        """Finish planning and hand the plan back to the user for approval to leave plan mode.

        Call it once, at the end of planning, when the plan is complete. It reads the plan
        you wrote with plan_update from the session's plan file, so it takes no plan text. Provide a 1-2
        sentence ``summary``, optionally a ``recommendedMode`` and optional ``riskNotes``.
        ``recommendedMode`` names the approval option you recommend, and the card marks it:
        ``ask`` asks before each edit or command, ``auto-edits`` edits workspace files without
        asking, ``ai-review`` has AI review each action, ``spotter-ai`` has an AI agent watch
        the session, ``bypass`` runs without asking, and ``exit_only`` leaves plan mode without
        starting. Recommend from how the person wants to oversee the work. The card still
        starts on the mode the session had before planning; the person chooses. A question for the
        person goes to ask_user before this call, not into riskNotes; riskNotes are execution
        risks the approver should weigh (cost, queue time, convergence, rollback). Your turn
        ends here: the user approves or rejects out-of-band. On approval you are resumed to
        carry the plan out through to completion and validation."""

        app = _ctx.active_app()
        sid = _ctx.active_session_id()
        if app is None or not sid:
            raise PlanExitError("plan_exit requires an active CLIO app/session context.")
        session = app.state.sessions.get(sid)
        if session is None:
            raise PlanExitError("plan_exit could not resolve the active session.")
        return _record_plan_exit_request(
            app,
            sid,
            session,
            summary=summary,
            recommended_mode=recommendedMode,
            risk_notes=riskNotes,
        )

    return native_tool(
        plan_exit,
        name="plan_exit",
        bookkeeping=True,
        callers="direct",
        presentation="specialized",
        domain="planning",
        desc=plan_exit.__doc__,
        title="Exit Plan",
        args={
            "summary": {
                "type": "string",
                "description": "1-2 sentence summary of the plan handed back for approval.",
            },
            "recommendedMode": {
                "type": "string",
                "enum": list(_PLAN_EXIT_RECOMMENDED_MODES),
                "description": (
                    "The approval option you recommend; the card marks it. 'ask' asks before "
                    "each edit or command, 'auto-edits' edits workspace files without asking, "
                    "'ai-review' has AI review each action, 'spotter-ai' has an AI agent watch "
                    "the session, 'bypass' runs without asking, 'exit_only' leaves plan mode "
                    "without starting."
                ),
            },
            "riskNotes": {
                "type": "string",
                "description": (
                    "Optional execution risks the approver should weigh (cost, queue time, "
                    "convergence, rollback). Questions for the person go to ask_user first."
                ),
            },
        },
    )


def _plan_exit_options(recommended: str = "") -> list[Any]:
    """Build the N-way approval options for a plan-exit question (P1.4 #1066).

    One approve option per approval mode (:data:`PLAN_EXIT_APPROVAL_MODES`), then exit-only,
    request-changes and the clear-context modifier. The option ``recommended`` names is marked.
    """

    from clio_agent.gact.types import UserQuestionOption  # noqa: PLC0415

    # A request recorded before per-mode approval still names auto / interactive.
    recommended = _LEGACY_PLAN_EXIT_MODES.get(recommended, recommended)
    return [
        *(
            UserQuestionOption(
                label=f"Approve — {label}",
                value=value,
                description=f"Leave plan mode and execute the plan. {description}",
                recommended=value == recommended,
            )
            for value, label, description in PLAN_EXIT_APPROVAL_MODES
        ),
        UserQuestionOption(
            label="Approve — exit only",
            value="exit_only",
            description="Leave plan mode but do NOT execute; await further direction.",
            recommended=recommended == "exit_only",
        ),
        UserQuestionOption(
            label="Request changes — keep planning",
            value="reject",
            description="Stay in plan mode; return feedback so the plan can be revised.",
        ),
        UserQuestionOption(
            label="Also clear context (modifier)",
            value="clear_context",
            description="Modifier: start execution with fresh model context; retain session history.",
        ),
    ]


def _plan_exit_prompt(summary: str, plan_file: str, recommended: str, risk_notes: str) -> str:
    """Compose the approval-question prompt shown to the user (P1.4 #1066)."""

    lines = [
        "The agent has finished planning and requests approval to leave plan mode.",
        f"Plan file: {plan_file}",
    ]
    if summary:
        lines.append(f"Summary: {summary}")
    if recommended:
        lines.append(f"Recommended: {recommended}")
    if risk_notes:
        lines.append(f"Risk notes: {risk_notes}")
    lines.append(
        "\nApprove into an approval mode ("
        + " / ".join(value for value, _label, _description in PLAN_EXIT_APPROVAL_MODES)
        + "), or exit_only, optionally with 'clear_context', or reject with feedback."
    )
    return "\n".join(lines)


def maybe_pause_for_plan_exit(
    state: "TurnState", *, update_retry_attempt: Callable[..., None] | None = None
) -> bool:
    """Surface a pending ``plan_exit`` as an approval question + yield the turn (P1.4 #1066).

    The post-forward seam, called from ``turn.py`` right after ``maybe_pause_for_user`` (the same
    architectural point, so the finalize region never clobbers the ``waiting_user`` status). When
    ``session.metadata[_PLAN_EXIT_PENDING_KEY]`` holds an un-surfaced request and the turn has not
    errored, it mints the N-way approval :class:`~clio_agent.gact.types.UserQuestion`, flips the
    session to ``waiting_user``, finalizes the context frame, settles the transcript ledger, and
    returns ``True`` — the orchestrator then returns before the finalize region (exactly like the
    ask-user pause). Returns ``False`` (turn proceeds normally) when there is nothing to surface,
    and in an unattended run, whose turn ends with its plan (:mod:`~clio_agent.gact.unattended_plan`).
    """

    if getattr(state, "error_info", None) is not None:
        return False
    app = state.app

    admitted = context.current_turn()
    assignment_handle, context_epoch = admitted.assignment_handle, admitted.context_epoch
    session = app.state.sessions.get(state.sid)
    if session is None:
        return False
    metadata = getattr(session, "metadata", None)
    pending = metadata.get(_PLAN_EXIT_PENDING_KEY) if isinstance(metadata, Mapping) else None
    # An empty dict is the resolved tombstone `resolve_plan_exit_answer` writes (a shallow
    # `sessions.update` merge cannot delete the key). Treat `{}` as ABSENT — matching how
    # `_get_loop`/`_get_goal` read `{}` — so a resumed turn never re-surfaces a phantom second
    # approval. `_record_plan_exit_request` always writes a non-empty dict, so this is unambiguous.
    if not isinstance(pending, Mapping) or not pending or pending.get("surfaced"):
        return False
    assignment_handle = str(pending.get("assignment_handle") or assignment_handle)
    context_epoch = str(pending.get("context_epoch") or context_epoch)

    from clio_agent.gact.paused_transcript import persist_paused_transcript
    from clio_agent.gact.plan_reuse import save_approved_plan  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _new_question_id,
    )
    from clio_agent.gact.types import UserQuestion  # noqa: PLC0415

    plan_file = str(pending.get("plan_file") or recorded_plan_file(session) or "")
    summary = str(pending.get("summary") or "")
    recommended = str(pending.get("recommended_mode") or "")
    risk_notes = str(pending.get("risk_notes") or "")
    from clio_agent.gact import unattended, unattended_plan  # noqa: PLC0415

    if unattended.is_unattended(app, state.sid):
        app.state.sessions.update(state.sid, metadata_patch={_PLAN_EXIT_PENDING_KEY: {}})
        unattended_plan.settle(state, pending, plan_file)
        return False  # nobody reviews it: the turn ends with its plan
    # The document presented for human review is the durable plan record. Register it at the
    # plan-exit boundary, before approval, so the review and the eventual execution reference the
    # same immutable artifact version. Approval reuses this ref; it must not mint a second version.
    plan_artifact_ref = save_approved_plan(
        app,
        state.sid,
        plan_file=plan_file,
        turn_id=state.turn_id,
        trace_id=state.trace_id,
    )
    now_iso = datetime.now(timezone.utc).isoformat()
    from clio_agent.gact.permission_delivery import attended_session_id  # noqa: PLC0415

    question = UserQuestion(
        id=_new_question_id(),
        session_id=state.sid,
        owner_session_id=state.sid,
        attended_session_id=attended_session_id(app, state.sid),
        prompt=_plan_exit_prompt(summary, plan_file, recommended, risk_notes),
        status="pending",
        kind="choice",
        options=_plan_exit_options(recommended),
        created_at=now_iso,
        updated_at=now_iso,
        source="plan_exit",
        turn_id=state.user_msg.id,
        attempt_id=getattr(state, "retry_attempt_id", "") or "",
        metadata={
            PLAN_EXIT_APPROVAL_META: True,
            "resume_on_answer": True,
            "recommended_mode": recommended,
            "default_option": plan_exit_default_option(session),
            "summary": summary,
            "risk_notes": risk_notes,
            "plan_file": plan_file,
            "artifact_ref": plan_artifact_ref,
            "invocation_id": str(pending.get("invocation_id") or ""),
            **plan_review_content(plan_file),
            "source_user_message_id": state.user_msg.id,
        },
    )
    from clio_agent.gact.transcript_recording import TranscriptRecordingPending, publication_step

    def withdrawn() -> None:
        from clio_agent.gact.turn_finalize import settle_withdrawn_turn

        history = app.state.task_history
        with history.serialized():
            current = app.state.sessions.get(state.sid)
            if current is not None and current.metadata.get(_PLAN_EXIT_PENDING_KEY) == pending:
                app.state.sessions.update(state.sid, metadata_patch={_PLAN_EXIT_PENDING_KEY: {}})
        settle_withdrawn_turn(
            app, state.sid, state.turn_cancel_event, update_retry_attempt=update_retry_attempt
        )

    try:
        assistant_message_id = persist_paused_transcript(state, after_withdrawn=withdrawn)
    except TranscriptRecordingPending as recording:
        first_publication = recording.after_confirmed
        retained_message_id = recording.message.id

        def publish() -> None:
            if first_publication is not None:
                publication_step(state.publication_steps, "paused_output", first_publication)
            complete_plan_exit_pause(
                state,
                pending,
                question,
                retained_message_id,
                assignment_handle=assignment_handle,
                context_epoch=context_epoch,
            )

        recording.after_confirmed = publish
        raise
    if assistant_message_id is None:
        from clio_agent.gact.turn_stream import settle_turn_transcript

        settle_turn_transcript(state)
        return True  # Withdrawn output cannot publish an approval.
    complete_plan_exit_pause(
        state,
        pending,
        question,
        assistant_message_id,
        assignment_handle=assignment_handle,
        context_epoch=context_epoch,
    )
    return True


def complete_plan_exit_pause(
    state: "TurnState",
    pending: Mapping[str, Any],
    question: Any,
    assistant_message_id: str,
    *,
    assignment_handle: str,
    context_epoch: str,
) -> None:
    """Post the prepared approval after the original output confirms; never replay its setup."""
    from clio_agent.arc.task_types import (
        AssignmentDetails,
        QuestionDefinition,
        QuestionOption,
        TaskOwner,
    )
    from clio_agent.gact.enrichment import _finalize_context_frame
    from clio_agent.gact.events import Event
    from clio_agent.gact.plan_exit_resolution import PlanApproval
    from clio_agent.gact.question_surface import question_row
    from clio_agent.gact.runtime.globals import _emit_semantic_event
    from clio_agent.gact.turn_stream import settle_turn_transcript

    app = state.app
    # Retire the paused turn's ledger BEFORE the question becomes answerable: an
    # answer arriving right after the status event starts the resume turn, whose
    # transcript a late settle here would close.
    settle_turn_transcript(state)
    history = app.state.task_history
    with history.serialized():

        def obsolete() -> None:
            session = app.state.sessions.get(state.sid)
            if session is not None and session.metadata.get(_PLAN_EXIT_PENDING_KEY) == pending:
                app.state.sessions.update(state.sid, metadata_patch={_PLAN_EXIT_PENDING_KEY: {}})

        assignment = history.task_snapshot(assignment_handle)
        if assignment is None:
            raise ValueError("Plan approval requires its owning assignment")
        latest = history.latest_assignment(state.sid)
        if (
            latest is None
            or latest.handle != assignment.handle
            or assignment.terminal_at is not None
            or assignment.cancellation_requested_at is not None
        ):
            obsolete()
            return  # Obsolete approval: keep the recorded output, never attach to a successor.
        details = (
            AssignmentDetails.model_validate(history.read_content(assignment.details))
            if assignment.details is not None
            else AssignmentDetails()
        )
        if details.context_epoch != context_epoch:
            obsolete()
            return  # A clear/restart superseded the original plan context.
        try:
            app.state.conversations.require_admission(assignment)
        except ValueError:
            obsolete()
            return  # Ancestor cancellation closed this approval's admission.
        question.metadata["plan_approval"] = PlanApproval(
            assignment=assignment.handle,
            context_epoch=details.context_epoch,
            request=dict(pending),
        ).model_dump(mode="json")
        app.state.questions.create(
            TaskOwner(
                human_id=assignment.owner.human_id,
                session_id=state.sid,
                assignment_id=assignment.handle,
                parent_handle=assignment.handle,
            ),
            QuestionDefinition(
                prompt=question.prompt,
                kind=question.kind,
                options=tuple(
                    QuestionOption.model_validate(option.model_dump())
                    for option in question.options
                ),
                allow_freeform=True,
                source="plan_exit",
                metadata=question.metadata,
            ),
            invocation_id=state.turn_id + ":plan_exit",
            handle=question.id,
        )
    question = question_row(app, question.id)
    # Question posting installs the recoverable gate before exposing an answerable
    # question. Never reinstall it here after an early answer released it.
    updated = app.state.sessions.get(state.sid)
    _finalize_context_frame(
        app,
        state.sid,
        state.context_frame["id"],
        assistant_message_id,
        "completed",
        error_info=None,
    )
    _emit_semantic_event(
        app,
        state.sid,
        "user_question.created",
        turn_id=state.turn_id,
        trace_id=state.trace_id,
        status="waiting_user",
        summary="Agent requested approval to exit plan mode.",
        actor={"agent_id": state.selected_agent or state.invocation_agent_id},
        subject={"question_id": question.id},
        payload=question.model_dump(exclude_none=True),
    )
    state.bus.publish(
        Event(
            type="user_question.created",
            session_id=state.sid,
            payload=question.model_dump(exclude_none=True),
        )
    )
    state.bus.publish(
        Event(
            type="session.status_changed",
            session_id=state.sid,
            payload={
                "session_id": state.sid,
                "status": "waiting_user",
                "prev_status": "running",
                "updated_at": updated.updated_at if updated is not None else "",
                "pending_user_question_id": question.id,
            },
        )
    )


def resolve_plan_exit_answer(app: "FastAPI", deps: "GactDeps", sid: str, question: Any) -> None:
    """Apply a plan-exit answer through the dedicated lifecycle owner."""

    from clio_agent.gact.plan_exit_resolution import resolve_plan_exit_answer as resolve

    resolve(app, deps, sid, question)
