"""Compaction: ONE operation, two triggers, visible and lossless.

clio-core holds everything. A compaction changes only the MODEL's context view of one
agent scope: the live segments :func:`~clio_agent.gact.compaction_policy.
post_compaction_context` picks are replaced (``summarize_segments``, a recorded op) by
one summary that renders first, ahead of what the policy keeps verbatim (by default
every message the person typed within ``compaction.keep.user_chars``, the newest step
and the latest working state). Every replaced step stays in clio-core, searchable, and
``recall_context`` returns the text it recorded.

Both triggers run :func:`compact_session_context`: ``POST /v1/sessions/{sid}/compact``
(``trigger="manual"``; the context panel passes ``?scope=``) and the threshold check
the loop runs between ReAct steps (:func:`maybe_autocompact`, ``trigger="auto"``).
An auto compaction that leaves the context over the threshold is not repeated in the
same forward: the next ones are a typed skip with one ``notice``
(:class:`AutoCompactionGuard`).

Per compacted scope:

1. ``compaction.started`` (highway semantic event, served to the UI);
2. the summary (the agent's next request, or the replaced segments between turns,
   with the compaction prompt appended; folded in parts if the model refuses it),
   each request, its streamed reply and each wait traced as ``compaction.progress``
   (:mod:`clio_agent.gact.compaction_progress`);
3. the record, written durably where it happened (:mod:`clio_agent.gact.
   compaction_record`): mid-turn a summarization injection in the open turn's
   assistant message at this step boundary, between turns its own row;
4. the fold. A record that cannot be written folds nothing; a fold that fails
   retracts the record;
5. ``compaction.completed`` -- or ``compaction.failed`` for any failure after
   ``started`` (always paired), then the typed :class:`CompactionError`.

A manual compaction holds the session's slot (409 ``session_busy`` while a turn runs),
and a fold marks the scope's stored usage estimated (:mod:`~clio_agent.gact.
compaction_session`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from clio.hooks.words import CompactReason
from clio_agent import injections
from clio_agent.arc import history_mode
from clio_agent.gact import context as _ctx
from clio_agent.gact.compaction_audit import stream_audit
from clio_agent.gact.compaction_policy import (
    context_keeping,
    keep_policy,
    post_compaction_context,
    transcript_rows,
)
from clio_agent.gact.compaction_progress import traced_compaction
from clio_agent.gact.compaction_session import compaction_slot, usage_after_fold
from clio_agent.gact.compaction_summarizer import Summarize, raise_if_stopped, summarizing
from clio_agent.gact.conversation_projection import model_context_messages
from clio_agent.gact.delegation import _compact_exact_evidence_index
from clio_agent.gact.recorded_time import sent_record
from clio_agent.gact.runtime.context_tokens import _estimate_text_tokens
from clio_agent.gact.runtime.globals import _active_semantic_turn_id, _emit_semantic_event
from clio_agent.gact.summarization_record import (
    COMPACTION_FAILED_SOURCE,
    COMPACTION_SKIPPED_SOURCE,
    failure_notice_part,
    skipped_notice_part,
    summarization_part,
    summary_text,
)
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.hooks import compaction as points
from clio_agent.hooks._conversation import HOOK_DENIED, in_conversation
from clio_agent.platform_paths import atomic_write_text

logger = logging.getLogger(__name__)

__all__ = [
    "AUDIT_AUTO_FAILED",
    "AUDIT_AUTO_SKIPPED",
    "SKIP_ABOVE_THRESHOLD_AFTER_COMPACTION",
    "SKIP_NO_LIVE_CONTEXT",
    "SKIP_NOTHING_NEW",
    "AutoCompactionGuard",
    "CompactionError",
    "compact_session_context",
    "compaction_limit",
    "configure_system_prompt_store",
    "forget_system_prompts",
    "maybe_autocompact",
    "note_system_prompt",
]

#: Skip reasons: ``compact_session_context`` returns ``{"compacted": False, "reason": ...}``.
SKIP_NO_LIVE_CONTEXT = "no_live_context"
SKIP_NOTHING_NEW = "nothing_new_since_last_compaction"
SKIP_NO_TOKEN_COUNT = "no_token_count"
#: Auto only: the last auto compaction of this forward left the context over the
#: threshold, so another one would summarize little more than the summary again.
SKIP_ABOVE_THRESHOLD_AFTER_COMPACTION = "above_threshold_after_compaction"


def __getattr__(name: str) -> str:
    """``ABOVE_THRESHOLD_NOTICE``: the wording of that skip's ``notice`` (written once per
    forward), now the reminder ``clio.reminder.compaction_skipped``."""
    if name == "ABOVE_THRESHOLD_NOTICE":
        found = injections.injection(COMPACTION_SKIPPED_SOURCE)
        return found.text if found is not None else ""
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: Audit reasons (``stream_audit`` stage names double as the reason).
AUDIT_AUTO_FAILED = "compaction.auto_failed"
AUDIT_AUTO_SKIPPED = "compaction.auto_skipped"


class CompactionError(Exception):
    """One typed error surface for both triggers.

    The manual route turns it into an HTTP response (``HTTPException(exc.status,
    exc.envelope())``); the auto trigger carries the turn on whole
    (:func:`~clio_agent.gact.compaction_fallback.carry_on`).
    """

    def __init__(
        self,
        status: int,
        error: str,
        message: str,
        details: dict[str, Any] | None = None,
        *,
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error = error
        self.message = message
        self.details = details or {}
        self.recoverable = recoverable

    def envelope(self) -> dict[str, Any]:
        """The HTTP body: an :class:`ErrorEnvelope`, same shape every route uses."""
        return ErrorEnvelope(
            error=ErrorInfo(
                error=self.error,
                message=self.message,
                details=self.details,
                recoverable=self.recoverable,
            )
        ).model_dump(exclude_none=True)


def _skip(sid: str, reason: str) -> dict[str, Any]:
    return {"session_id": sid, "compacted": False, "reason": reason, "compactions": []}


# ---------------------------------------------------------------------------
# The summarizer prompt's inputs (the template: ``clio_agent.compaction_prompt``).
# ---------------------------------------------------------------------------


def _context_file_inventory(app: Any, sid: str) -> str:
    """Render stable facts for files attached outside the message ledger."""
    registry = getattr(app.state, "context_files", {}) or {}
    bucket = registry.get(sid, {}) or {}
    rows: list[str] = []
    for raw in bucket.values():
        row = raw if isinstance(raw, Mapping) else {}
        path = str(row.get("display_path") or row.get("path") or "").strip()
        if not path:
            continue
        facts = [f"path={path}"]
        for key in ("mode", "size", "language"):
            value = row.get(key)
            if value not in (None, ""):
                facts.append(f"{key}={value}")
        rows.append("- " + "; ".join(facts))
    return "\n".join(sorted(rows))


def _message_lines(message: Any) -> list[str]:
    role = str(message.role).upper()
    lines: list[str] = []
    for part in message.parts:
        kind = type(part).__name__
        if kind in ("TextPart", "ThinkingPart") and part.text.strip():
            lines.append(f"{role}: {part.text.strip()}")
        elif kind == "ToolCallPart":
            # Whole: what is summarized was the model's context, so it fits a window, and
            # a summary built from cut evidence loses what the agent found.
            lines.append(f"{role}: tool call: {part.name}({dict(part.input)})")
        elif kind == "ToolResultPart":
            status = "error" if part.is_error else "ok"
            text = "".join(getattr(p, "text", "") for p in part.content)
            lines.append(f"TOOL: tool result: {part.name} {status}: {text}")
        elif kind in ("ImagePart", "DocumentPart"):
            lines.append(f"{role}: [attached {kind.removesuffix('Part').lower()}]")
    return lines


# ---------------------------------------------------------------------------
# What is compacted.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ScopePlan:
    """One scope's compaction, decided before anything is written."""

    scope: str
    summarize: tuple[str, ...]
    folded_rows: frozenset[tuple[str, str]]  # (turn, role) rows with folded segments
    kept_rows: frozenset[tuple[str, str]]  # rows with segments kept verbatim
    transcript: str
    keep: tuple[str, ...] = ()
    live: tuple[Any, ...] = ()
    rendered: tuple[Any, ...] = ()  # the summarized segments, as the model reads them
    #: What the hooks of the conversation made of it.
    shaped: points.Shaped = points.Shaped()


def _open_turn_id(app: Any, sid: str) -> str:
    from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

    transcript = _session_turn_transcript(app, sid)
    if transcript is not None and not transcript.frozen:
        return str(transcript.turn_id or "")
    return _active_semantic_turn_id()


def _scopes(app: Any, sid: str, scope: str) -> list[str]:
    """The scope asked for; inside a turn the running one; else every agent scope."""
    from clio_agent.gact.agents.clio_react_record import arc_scope  # noqa: PLC0415

    if scope:
        return [scope]
    active, session, running = arc_scope()
    if active is not None and session == sid:
        return [running]
    return sorted(s for s in app.state.arc.list_segment_scopes(sid) if not s.startswith("_"))


def _plan(
    app: Any, sid: str, scope: str, open_turn: str, keep: tuple[str, ...] | None = None
) -> _ScopePlan | None:
    """What the policy summarizes in ``scope`` (``None``: nothing to compact), or with
    ``keep`` everything but those records."""
    from clio_agent.gact.agents.clio_react_record import fold_steps  # noqa: PLC0415
    from clio_agent.gact.agents.context_errors import (  # noqa: PLC0415
        ContextFoldError,
        ContextReadError,
    )
    from clio_agent.gact.agents.context_reader import model_context_segments  # noqa: PLC0415
    from clio_agent.gact.working_state import active_working_state_sources  # noqa: PLC0415

    live = list(app.state.arc.render_working_set(sid, scope))
    history = getattr(app.state, "task_history", None)
    read = history.read_content if history is not None else None
    session = app.state.sessions.get(sid)
    active_ws = active_working_state_sources(app, sid, session) if session is not None else None
    try:  # the budget measures a confirmed input's content, not its reference
        decision = (
            context_keeping(live, keep)
            if keep is not None
            else post_compaction_context(
                live,
                open_turn_id=open_turn,
                policy=keep_policy(),
                read_content=read,
                active_working_state=active_ws,
            )
        )
        replaced = [s for s in live if s.id in set(decision.summarize)]
        if not replaced or all(s.kind == "summary" for s in replaced):
            return None
        rendered = model_context_segments(replaced, history, sid, scope)
        lines = [line for m in fold_steps(rendered) for line in _message_lines(m)]
    except (ContextFoldError, ContextReadError) as exc:
        raise CompactionError(409, exc.reason, str(exc), dict(exc.details or {})) from exc
    if not lines:
        return None
    folded = transcript_rows(live, decision.summarize)
    kept = transcript_rows(live, decision.keep)
    # The summarizer reads the agent's own context; these lines feed code-built indexes.
    return _ScopePlan(
        scope,
        decision.summarize,
        folded,
        kept,
        "\n".join(lines),
        keep=decision.keep,
        live=tuple(live),
        rendered=tuple(rendered),
    )


def _shaped(
    app: Any, sid: str, plan: _ScopePlan, open_turn: str, focus: str, reason: CompactReason
) -> _ScopePlan | None:
    """The plan as the ``pre_compact`` hooks leave it (``None``: nothing is left to compact)."""
    session = app.state.sessions.get(sid)
    shaped = points.before(
        session_id=sid,
        turn_id=open_turn,
        cwd=str(getattr(session, "workspace_root", "") or ""),
        segments=plan.rendered,
        transcript=plan.transcript,
        keep=plan.keep,
        focus=focus,
        reason=reason,
        keeps=lambda names: context_keeping(plan.live, names),
    )
    if shaped.refusal is None and shaped.keep is not None:
        kept = _plan(app, sid, plan.scope, open_turn, shaped.keep)
        if kept is None:
            return None
        plan = kept
    return replace(plan, shaped=shaped)


def _covered_rows(app: Any, sid: str, open_turn: str, plan: _ScopePlan) -> list[str]:
    """The transcript rows the summary stands in for in a summarizer prompt: each row
    some of whose segments it folded and none of which stay verbatim."""
    rows = model_context_messages(list(app.state.messages.get(sid, [])))
    keys = (((getattr(m, "turn_id", "") or m.id), _role(m), m.id) for m in rows)
    covered = plan.folded_rows - plan.kept_rows
    return [i for t, r, i in keys if (t, r) in covered and t != open_turn]


def _role(row: Any) -> str:
    return "user" if getattr(row, "role", "") == "user" else "assistant"


def _kept_rows(app: Any, sid: str, plan: _ScopePlan) -> list[str]:
    """The transcript rows the agent still sees verbatim beside the summary: each row
    some of whose segments the policy keeps."""
    rows = model_context_messages(list(app.state.messages.get(sid, [])))
    keys = (((getattr(m, "turn_id", "") or m.id), _role(m), m.id) for m in rows)
    return [i for t, r, i in keys if (t, r) in plan.kept_rows]


# ---------------------------------------------------------------------------
# The system prompt in force, per agent scope (the record names it).
# ---------------------------------------------------------------------------

_SYSTEM_PROMPTS: OrderedDict[tuple[str, str], str] = OrderedDict()
_SYSTEM_PROMPTS_LOCK = threading.Lock()
_SYSTEM_PROMPTS_MAX = 256
#: One JSON file per session, ``{"prompts": {scope: text}}``; ``None``: memory only.
_SYSTEM_PROMPTS_DIR: Path | None = None
_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")


def configure_system_prompt_store(directory: Path | None) -> None:
    """Keep each session's noted system prompts under ``directory``, so a compaction
    after a restart still names the prompt in force before the scope's agent runs again."""
    global _SYSTEM_PROMPTS_DIR
    with _SYSTEM_PROMPTS_LOCK:
        _SYSTEM_PROMPTS_DIR = directory
        _SYSTEM_PROMPTS.clear()


def _prompt_file(session_id: str) -> Path | None:
    if _SYSTEM_PROMPTS_DIR is None:
        return None
    name = session_id
    if not _SAFE_SESSION_ID.fullmatch(name) or name.startswith("."):
        name = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
    return _SYSTEM_PROMPTS_DIR / f"{name}.json"


def _read_prompts(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("system prompt store unreadable path=%s: %s", path, exc)
        return {}
    prompts = data.get("prompts") if isinstance(data, Mapping) else None
    if not isinstance(prompts, Mapping):
        return {}
    return {str(k): v for k, v in prompts.items() if isinstance(v, str) and v}


def _remember_prompt(key: tuple[str, str], text: str) -> None:
    _SYSTEM_PROMPTS[key] = text
    _SYSTEM_PROMPTS.move_to_end(key)
    while len(_SYSTEM_PROMPTS) > _SYSTEM_PROMPTS_MAX:
        _SYSTEM_PROMPTS.popitem(last=False)


def note_system_prompt(session_id: str, scope: str, text: str) -> None:
    """Remember the system prompt an agent loop of ``scope`` in ``session_id`` sends.

    A compaction record names it, so a reader sees what the agent was told when its
    history was summarized. Held in a bounded memory cache and, once
    :func:`configure_system_prompt_store` names a directory, in the session's file
    (rewritten only when the scope's prompt changes), so it outlives a restart. A
    failed write is logged, never raised: the turn goes on.
    """
    if not session_id or not text:
        return
    key = (session_id, scope)
    with _SYSTEM_PROMPTS_LOCK:
        if _SYSTEM_PROMPTS.get(key) == text:
            _SYSTEM_PROMPTS.move_to_end(key)
            return
        _remember_prompt(key, text)
        path = _prompt_file(session_id)
        if path is None:
            return
        prompts = _read_prompts(path)
        if prompts.get(scope) == text:
            return
        prompts[scope] = text
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, json.dumps({"prompts": prompts}, sort_keys=True))
        except OSError as exc:
            logger.warning("system prompt not persisted session=%s: %s", session_id, exc)


def _system_prompt_in_force(session_id: str, scope: str) -> str:
    """The prompt last noted for ``scope``: from memory, else the session's file."""
    key = (session_id, scope)
    with _SYSTEM_PROMPTS_LOCK:
        if key in _SYSTEM_PROMPTS:
            return _SYSTEM_PROMPTS[key]
        path = _prompt_file(session_id)
        text = _read_prompts(path).get(scope, "") if path is not None else ""
        if text:
            _remember_prompt(key, text)
        return text


def forget_system_prompts(session_id: str) -> None:
    """Drop a deleted session's noted prompts from memory and disk."""
    with _SYSTEM_PROMPTS_LOCK:
        for key in [k for k in _SYSTEM_PROMPTS if k[0] == session_id]:
            del _SYSTEM_PROMPTS[key]
        path = _prompt_file(session_id)
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("system prompt file not removed session=%s: %s", session_id, exc)


# ---------------------------------------------------------------------------
# The one operation.
# ---------------------------------------------------------------------------


def compact_session_context(
    app: Any,
    sid: str,
    *,
    trigger: Literal["manual", "auto"],
    focus: str = "",
    scope: str = "",
    summarize: Summarize | None = None,
    reason: CompactReason | None = None,
) -> dict[str, Any]:
    """Compact ``sid``'s agent context. Blocking, off-loop only (store RPCs, LM calls).

    Args:
        app: The FastAPI app.
        sid: The session being compacted.
        trigger: ``"manual"`` (``POST /compact``) or ``"auto"`` (the threshold).
        focus: Optional user-supplied focus instructions (manual only).
        scope: The agent scope to compact; ``""`` means the running scope inside a
            turn, else every agent scope of the session (one compaction each).
        summarize: The running loop's summarizer (the auto trigger), which continues
            the loop's own request; ``None`` reads the segments each scope's compaction
            replaces and asks the session's model (:mod:`clio_agent.gact.compaction_summarizer`).
        reason: Why, for the hooks of the conversation: asked for when manual, else the
            threshold. A hook may shape it, and refuse one that is not for an overflow.

    Returns:
        ``{session_id, compacted, compactions: [...]}``, one entry per compacted scope
        (``compaction_id``, ``scope``, ``trigger``, ``turn_id``, ``message_id``,
        ``part_id``, ``replaced_count`` (context segments), ``summarized_message_count``,
        ``compacted_message_ids``, ``kept_message_ids``, ``summary``); ``reason`` on a
        typed skip. ``compaction.completed`` carries the same entry without ``summary``;
        the record's metadata also names the system prompt in force.

    Raises:
        CompactionError: session not found (404), History mode (409), a manual
            compaction while a turn runs (409 ``session_busy``), no clio-core
            context (503), a fold-unreadable context (409), a hook that refuses a manual
            compaction (403 ``hook_denied``; any other is a typed skip), no LM agent (503), the LM
            call failed (502) or the record / fold could not be written (500).
    """
    if app.state.sessions.get(sid) is None:
        raise CompactionError(404, "not_found", f"session not found: {sid}", {"session_id": sid})
    if history_mode.active():
        raise CompactionError(
            409,
            history_mode.HistoryModeUnsupportedError.reason,
            "compaction needs clio-core; this CLIO runs in History mode",
            {"session_id": sid, "context_mode": "history"},
        )
    if getattr(app.state, "arc", None) is None:
        raise CompactionError(
            503, "context_store_unavailable", "no clio-core context to compact", {"session_id": sid}
        )
    from clio_agent.gact.agents.prompt_basis import settle_basis  # noqa: PLC0415

    with (
        in_conversation(app, sid),
        compaction_slot(app, sid, trigger),  # manual: 409 session_busy while a turn runs
    ):
        open_turn = _open_turn_id(app, sid)
        scopes = _scopes(app, sid, scope)
        skipped = ""
        if not any(app.state.arc.render_working_set(sid, s) for s in scopes):
            skipped = SKIP_NO_LIVE_CONTEXT
        plans = [] if skipped else [p for p in (_plan(app, sid, s, open_turn) for s in scopes) if p]
        if not skipped and not plans:
            skipped = SKIP_NOTHING_NEW
        if skipped:
            # Asked to compact with nothing to fold: no cached history is worth keeping,
            # so plugin changes held as a note join the prompt now.
            if trigger == "manual":
                settle_basis(app, sid)
            return _skip(sid, skipped)
        why = reason or (CompactReason.asked if trigger == "manual" else CompactReason.threshold)
        plans = [p for p in (_shaped(app, sid, p, open_turn, focus, why) for p in plans) if p]
        refused = next((p.shaped.refusal for p in plans if p.shaped.refusal is not None), None)
        if refused is not None:
            if trigger == "manual":
                raise CompactionError(403, HOOK_DENIED, refused, {"session_id": sid})
            return {**_skip(sid, HOOK_DENIED), "message": refused}
        if not plans:
            return _skip(sid, SKIP_NOTHING_NEW)
        done = [_compact_scope(app, sid, p, trigger, why, open_turn, summarize) for p in plans]
        usage_after_fold(app, sid, [p.scope for p in plans])  # its stored usage is stale
        # The history's cache restarts here: plugin changes held as a note join the prompt.
        # Loaded tools stay off the list, which keeps the cached system prompt and tools.
        settle_basis(app, sid, promote_loaded=False)
        return {"session_id": sid, "compacted": True, "compactions": done}


def _event(app: Any, sid: str, kind: str, turn_id: str, payload: dict[str, Any]) -> None:
    status = {"started": "running", "completed": "completed", "failed": "failed"}[kind]
    _emit_semantic_event(
        app,
        sid,
        f"compaction.{kind}",
        turn_id=turn_id,
        status=status,
        summary=f"Context compaction {kind}.",
        actor={"role": "runtime", "component": "compaction"},
        subject={"compaction_id": payload["compaction_id"], "scope": payload["scope"]},
        payload=payload,
    )


def _compact_scope(
    app: Any,
    sid: str,
    plan: _ScopePlan,
    trigger: str,
    why: CompactReason,
    open_turn: str,
    summarize: Summarize | None,
) -> dict[str, Any]:
    """Compact one scope: started, summary, record, fold, completed (or failed), and the
    ``post_compact`` hooks either way."""
    base = {
        "session_id": sid,
        "compaction_id": f"cmp_{uuid.uuid4().hex[:16]}",
        "scope": plan.scope,
        "trigger": trigger,
        "turn_id": open_turn,
    }
    before = points.size_of(app, sid, plan.scope)
    session = app.state.sessions.get(sid)

    def ended(**how: str) -> None:
        points.after(
            app,
            session_id=sid,
            turn_id=open_turn,
            cwd=str(getattr(session, "workspace_root", "") or ""),
            reason=why,
            sizes=(before, points.size_of(app, sid, plan.scope)),
            **how,
        )

    _event(app, sid, "started", open_turn, base)
    try:
        with traced_compaction(app, sid, base):  # its progress on the semantic trace
            result = _summarize_record_fold(app, sid, plan, trigger, base, summarize)
    except CompactionError as exc:
        _failed(app, sid, base, exc)
        ended(error=exc.message)
        raise
    except Exception as exc:  # noqa: BLE001 - reported failed and re-raised typed
        typed = CompactionError(500, "compaction_failed", f"compaction failed: {exc!r}")
        _failed(app, sid, base, typed)
        raise_if_stopped(exc)  # recorded, but the turn stops as the person asked
        ended(error=typed.message)
        raise typed from exc
    _event(app, sid, "completed", open_turn, {k: v for k, v in result.items() if k != "summary"})
    ended(summary=result["summary"])
    return result


def _failed(app: Any, sid: str, base: dict[str, Any], exc: CompactionError) -> None:
    """Record the failure where it happened (a ``notice`` the model is never told),
    then ``compaction.failed`` naming it. A notice that cannot be written is reported
    in the same event and raised typed with both causes."""
    from clio_agent.gact.compaction_record import write_notice  # noqa: PLC0415

    error = {"code": exc.error, "message": exc.message}
    text = injections.render(
        COMPACTION_FAILED_SOURCE, {"error": exc.message}, app=app, session_id=sid
    )
    if text is None:  # switched off (traced): the event alone records the failure
        _event(app, sid, "failed", base["turn_id"], {**base, "error": error, "part_id": ""})
        return
    notice = failure_notice_part(
        text,
        code=exc.error,
        compaction_id=base["compaction_id"],
        trigger=base["trigger"],
        agent_id=base["scope"],
    )
    try:
        message_id, part_id = write_notice(app, sid, notice)
    except Exception as notice_exc:  # noqa: BLE001 - reported failed, raised typed below
        _event(app, sid, "failed", base["turn_id"], {**base, "error": error, "part_id": ""})
        raise CompactionError(
            500,
            "compaction_failure_unrecorded",
            f"{exc.message}; its failure notice could not be written: {notice_exc!r}",
            {"compaction_error": exc.error},
            recoverable=False,
        ) from notice_exc
    payload = {**base, "error": error, "message_id": message_id, "part_id": part_id}
    _event(app, sid, "failed", base["turn_id"], payload)


def _summarize_record_fold(
    app: Any,
    sid: str,
    plan: _ScopePlan,
    trigger: str,
    base: dict[str, Any],
    summarize: Summarize | None,
) -> dict[str, Any]:
    from clio_agent.gact.compaction_record import RecordWriteError, write_record  # noqa: PLC0415
    from clio_agent.gact.recall_context_tool import context_search_available  # noqa: PLC0415

    summary = _summary(app, sid, plan, summarize)
    search_enabled = context_search_available(app.state.arc)
    text = summary_text(summary, base["compaction_id"], search_enabled=search_enabled)
    text = "\n\n".join(filter(None, (text, plan.shaped.added)))
    compacted = _covered_rows(app, sid, base["turn_id"], plan)
    kept = _kept_rows(app, sid, plan)
    part = summarization_part(
        text,
        trigger=trigger,
        compaction_id=base["compaction_id"],
        derived_from=plan.summarize,
        compacted_message_ids=compacted,
        kept_message_ids=kept,
        system_prompt=_system_prompt_in_force(sid, plan.scope),
        agent_id=plan.scope,
    )
    try:
        record = write_record(app, sid, part)
    except RecordWriteError as exc:
        raise CompactionError(500, exc.reason, str(exc), dict(exc.details or {})) from exc
    _fold(app, sid, plan, text, base, record)
    message_id, part_id = record.publish()
    _remember(app, sid, base, message_id, len(plan.summarize))
    return {
        **base,
        "message_id": message_id,
        "part_id": part_id,
        # Context segments replaced; the transcript messages they stand for follow.
        "replaced_count": len(plan.summarize),
        "summarized_message_count": len(compacted),
        "compacted_message_ids": compacted,
        "kept_message_ids": kept,
        "summary": text,
    }


def _summary(app: Any, sid: str, plan: _ScopePlan, summarize: Summarize | None) -> str:
    """The summary of what the plan replaces: a hook's, or the model's."""
    summary = plan.shaped.summary or _asked_summary(app, sid, plan, summarize)
    parts = (summary, _compact_exact_evidence_index(plan.transcript))
    return "\n\n".join(p for p in (*parts, sent_record(app, sid, plan.scope, plan.summarize)) if p)


def _asked_summary(app: Any, sid: str, plan: _ScopePlan, summarize: Summarize | None) -> str:
    agent = getattr(app.state, "agent", None)
    if agent is None:
        raise CompactionError(
            503, "agent_unavailable", "no LM agent wired; configure one via PUT /v1/providers/lm"
        )
    from clio_agent.compaction_prompt import (  # noqa: PLC0415
        CompactionPromptError,
        render_compaction_prompt,
    )

    try:  # the core template, read at every compaction
        prompt = render_compaction_prompt(
            focus=plan.shaped.focus,
            files=_context_file_inventory(app, sid),
            app=app,
            session_id=sid,
        )
    except CompactionPromptError as exc:
        raise CompactionError(500, exc.reason, str(exc), dict(exc.details or {})) from exc
    ask = summarize or _scope_summarize(app, sid, plan.scope, agent)
    try:  # a transient provider failure is sent again per request (compaction_retry)
        with summarizing(plan.summarize):  # a scope summarizer reads only these
            summary = ask(prompt)
    except Exception as exc:  # noqa: BLE001 - re-raised typed, never silently dropped
        raise_if_stopped(exc)
        failed = f"compact summarisation failed: {exc!r}"
        raise CompactionError(502, "upstream_error", failed) from exc
    if not summary.strip():
        raise CompactionError(
            502, "empty_summary", "the summary LM returned no text; nothing was compacted"
        )
    return summary.strip()


def _scope_summarize(app: Any, sid: str, scope: str, agent: Any) -> Summarize:
    """The summarizer outside a loop, on the session's pinned model or the host's."""
    from clio_agent.gact.compaction_lm import pinned_summary_lm  # noqa: PLC0415
    from clio_agent.gact.compaction_summarizer import scope_summarizer  # noqa: PLC0415
    from clio_agent.gact.fleet.fast_model import caller_account  # noqa: PLC0415
    from clio_agent.policy.model_providers import (  # noqa: PLC0415
        ProviderNotAllowed,
        require_provider,
    )
    from clio_agent.providers.stateful_common import outside_stateful_scope  # noqa: PLC0415

    try:  # a pinned session is summarised by its own model (F011c)
        summary_lm = pinned_summary_lm(app, sid)
        if summary_lm is None:
            summary_lm = agent._main_lm
            require_provider(caller_account(summary_lm), at="compaction")
    except ProviderNotAllowed as exc:
        raise CompactionError(403, exc.code, str(exc), exc.details()) from exc
    except Exception as exc:  # noqa: BLE001 - re-raised typed, never another model
        raise CompactionError(
            502, "pinned_model_unresolved", f"session model could not be resolved: {exc!r}"
        ) from exc
    ask = scope_summarizer(app, sid, scope, summary_lm)

    def summarize(prompt: str) -> str:
        # Not a step of any agent's conversation: never continue or replace one.
        with outside_stateful_scope():
            return ask(prompt)

    return summarize


def _fold(
    app: Any, sid: str, plan: _ScopePlan, text: str, base: dict[str, Any], record: Any
) -> None:
    """Replace the planned ids with the summary, ahead of what is kept. A failed fold
    retracts the (already durable) record before it raises typed."""
    try:
        app.state.arc.summarize_segments(
            sid,
            plan.scope,
            list(plan.summarize),
            {"text": text, "compaction_id": base["compaction_id"]},
            token_count=_estimate_text_tokens(text),
            turn_id=base["turn_id"] or record.message_id,
            position=0,
        )
    except Exception as exc:  # noqa: BLE001 - the record is retracted, then raised typed
        _retract(record, exc)
        raise CompactionError(
            500, "fold_failed", f"the context fold failed: {exc!r}", {"scope": plan.scope}
        ) from exc
    from clio_agent.providers.stateful_common import (  # noqa: PLC0415
        note_prefix_reset_for_active_scope,
    )

    note_prefix_reset_for_active_scope("ops_reset")


def _retract(record: Any, cause: BaseException) -> None:
    try:
        record.retract()
    except Exception as exc:  # noqa: BLE001 - both failures raised typed together
        raise CompactionError(
            500,
            "record_retract_failed",
            f"the fold failed ({cause!r}) and its record could not be retracted: {exc!r}",
            {"part_id": record.part_id},
            recoverable=False,
        ) from exc


def _remember(app: Any, sid: str, base: dict[str, Any], message_id: str, replaced: int) -> None:
    """The session's memory-event row (``GET /v1/sessions/{sid}/memory_events``)."""
    now = datetime.now(timezone.utc).isoformat()
    app.state.memory_events.setdefault(sid, []).append(
        {
            "id": base["compaction_id"],
            "version": 1,
            "type": "compact_summary",
            "session_id": sid,
            "created_at": now,
            "updated_at": now,
            "summary_message_id": message_id,
            "archived_count": replaced,
            "trigger": base["trigger"],
            "scope": base["scope"],
        }
    )


# ---------------------------------------------------------------------------
# Auto trigger.
# ---------------------------------------------------------------------------


@dataclass
class AutoCompactionGuard:
    """One ReAct forward's auto-compaction state (the loop owns one per forward).

    After an auto compaction the next step's model call measures what is left (system
    prompt, tools, summary, the recent steps kept verbatim). When that is still over the
    threshold, compacting at the threshold again cannot get under it: every later step
    would summarize the summary and restart a stateful provider's session. So that
    measurement becomes the forward's floor, and the next auto compaction waits until
    the context fills the threshold's share of the room left above the floor
    (:func:`compaction_limit`). Stopping auto compaction instead let a long turn grow
    past one compaction until the window ran out (H5, 2026-11-03: 58k after the
    compaction, then 159k with no second one). Manual compaction is unaffected.

    Attributes:
        compaction_id: The last auto compaction of this forward (``""``: none yet).
        awaiting_measurement: That compaction's result is not measured yet (the next
            step boundary reads the first model call made after it).
        floor: Prompt tokens measured right after that compaction when they were still
            over the threshold (``0``: it got under, the plain threshold applies).
        noticed: The person was told once that the context stayed over the threshold.
        summarize: Writes the checkpoint as a continuation of the loop's own request
            (:func:`~clio_agent.gact.compaction_summarizer.loop_summarizer`).
        loop: The running loop: a compaction that holds the newest step whole summarizes
            only what it replaces on ``loop.lm``, and ``loop.recorder`` tells the agent a
            compaction failed (``None``: :attr:`summarize`, and no agent notice).
    """

    summarize: Summarize
    compaction_id: str = ""
    awaiting_measurement: bool = False
    floor: int = 0
    noticed: bool = False
    loop: Any = None


def compaction_limit(window: int, threshold: float, floor: int) -> float:
    """Prompt tokens at which auto compaction runs: the threshold, or above ``floor``.

    With no floor it is ``threshold * window``. With one (what compaction left was
    already over that), it is ``floor + threshold * (window - floor)``: the threshold
    applied to the room still free above what compaction cannot remove.
    """
    if floor <= 0:
        return threshold * window
    return floor + threshold * max(window - floor, 0)


def maybe_autocompact(guard: AutoCompactionGuard) -> None:
    """Compact the running scope between ReAct steps when its context is too full.

    The loop calls this at every step boundary with its forward's ``guard``. When the
    last measured prompt size, or that size plus the step recorded since
    (:func:`~clio_agent.gact.compaction_trigger.crosses`, which then holds that step
    whole), crosses the session's threshold of the context window, the running scope
    is compacted with ``trigger="auto"`` (the same operation as a manual compact). A
    failed compaction is audited and traced (:mod:`.compaction_audit`), retried in
    smaller parts when its summary failed, and otherwise carried on whole: the turn
    continues and the agent is told (:mod:`.compaction_fallback`). With no measured
    count yet in this binding, the previous turn's durable
    per-scope usage stands in (subscription providers bind a fresh LM per turn).
    History mode has no compaction; no active app is an audited skip. A compaction a plugin
    asked for during the turn runs here too, whatever the threshold. When the first
    measurement after an auto compaction is still over the threshold, it becomes the
    forward's floor (:class:`AutoCompactionGuard`): the next auto compaction runs at
    :func:`compaction_limit`, each crossing below that is an audited skip
    (:data:`SKIP_ABOVE_THRESHOLD_AFTER_COMPACTION`), and a ``notice`` says so once.
    """
    from clio_agent.gact.agents.clio_react_record import arc_scope  # noqa: PLC0415
    from clio_agent.gact.compaction_fallback import carry_on  # noqa: PLC0415
    from clio_agent.gact.compaction_trigger import (  # noqa: PLC0415
        compact_as_asked,
        compact_auto,
        crosses,
    )
    from clio_agent.gact.runtime.context_tokens import (  # noqa: PLC0415
        _last_prompt_tokens,
        _session_autocompact_preferences,
    )

    arc, session, scope = arc_scope()
    if arc is None or history_mode.active():
        return  # History mode has no compaction (declared on the health row and the UI)
    app = _ctx.active_app()
    if app is None:
        stream_audit(AUDIT_AUTO_SKIPPED, reason="no_active_app", session_id=session)
        return
    if compact_as_asked(guard, app, session, scope):
        return
    sessions = getattr(app.state, "sessions", None)  # a bare loop app has no session store
    metadata = getattr(sessions.get(session) if sessions is not None else None, "metadata", None)
    enabled, threshold = _session_autocompact_preferences(metadata)
    if not enabled:
        return
    window = _ctx.active_react_context_window()
    last = _last_prompt_tokens() or _durable_prompt_tokens(metadata, scope)
    if not window or not last:
        stream_audit(AUDIT_AUTO_SKIPPED, reason=SKIP_NO_TOKEN_COUNT, session_id=session)
        return
    if guard.awaiting_measurement:
        guard.awaiting_measurement = False
        guard.floor = last if last >= threshold * window else 0
        if guard.floor and not guard.noticed:
            guard.noticed = True
            _notice_above_threshold(app, session, scope, guard.compaction_id)
    limit = compaction_limit(window, threshold, guard.floor)
    held = last < limit and crosses(guard, app, session, scope, last, limit)
    if last < limit and not held:
        if guard.floor and last >= threshold * window:
            stream_audit(
                AUDIT_AUTO_SKIPPED,
                reason=SKIP_ABOVE_THRESHOLD_AFTER_COMPACTION,
                session_id=session,
                scope=scope,
                prompt_tokens=last,
                context_window=window,
                threshold=threshold,
                floor=guard.floor,
                next_at=int(limit),
                compaction_id=guard.compaction_id,
            )
        return
    try:
        result = compact_auto(guard, app, session, scope, held=held)
    except CompactionError as exc:
        stream_audit(AUDIT_AUTO_FAILED, session_id=session, error=exc.error, message=exc.message)
        return carry_on(
            guard, exc, app, session, scope, last=last, window=window, threshold=threshold
        )
    if not result["compacted"]:  # over the threshold yet nothing folded: say why
        if result["reason"] == HOOK_DENIED:  # asked again when the rest of the room fills up
            guard.floor = last
        return stream_audit(AUDIT_AUTO_SKIPPED, reason=result["reason"], session_id=session)
    guard.compaction_id = str(result["compactions"][-1]["compaction_id"])
    guard.awaiting_measurement = True


def _notice_above_threshold(app: Any, sid: str, scope: str, compaction_id: str) -> None:
    """Record, once per forward, that the next auto compaction waits above the floor (a
    ``notice`` the model is never told). A notice that cannot be written is audited and
    traced typed; the audit records each skip, so the turn goes on."""
    from clio_agent.gact.compaction_record import write_notice  # noqa: PLC0415

    text = injections.render(COMPACTION_SKIPPED_SOURCE, {}, app=app, session_id=sid)
    if text is None:  # switched off (traced): the audit still records each skip
        return
    notice = skipped_notice_part(
        text,
        code=SKIP_ABOVE_THRESHOLD_AFTER_COMPACTION,
        compaction_id=compaction_id,
        agent_id=scope,
    )
    try:
        write_notice(app, sid, notice)
    except Exception as exc:  # noqa: BLE001 - forwards: into the visible stream audit
        message = f"auto compaction waits above its floor but its notice was not written: {exc!r}"
        stream_audit(
            AUDIT_AUTO_FAILED,
            session_id=sid,
            error="compaction_skip_unrecorded",
            message=message,
            compaction_id=compaction_id,
            scope=scope,
        )


def _durable_prompt_tokens(metadata: Any, scope: str) -> int:
    """The previous turn's measured prompt tokens for ``scope`` (0 when not measured)."""
    by_scope = metadata.get("context_usage_by_scope", {}) if isinstance(metadata, Mapping) else {}
    usage = by_scope.get(scope.partition("#run")[0], {}) if isinstance(by_scope, Mapping) else {}
    if not isinstance(usage, Mapping) or usage.get("source") == "estimated":
        return 0  # an ``estimated`` usage is the user prompt alone, not a measurement
    value = usage.get("used_tokens", 0)
    return int(value) if isinstance(value, int | float) else 0
