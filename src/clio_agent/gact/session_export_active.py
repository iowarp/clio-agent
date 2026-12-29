"""Active-branch scoping for session exports, interactions, archives, and /capture.

Clear, undo, rewind, and message deletion mutate the authoritative active message
ledger (``app.state.messages[sid]``) while intentionally preserving durable
append-only audit logs (``{sid}.semantic.jsonl``, ARC history,
``app.state.permissions``, ``TaskHistory``, and the artifact registry).

This module projects an active-branch view from those append-only stores so
discarded turns cannot leak into active shares, native HTML/ZIP exports, or
``/capture`` session records — without deleting audit history, dropping valid
trailing turns after a mid-history rewind, or guessing through genuinely
ambiguous historical records.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qs, unquote, urlsplit

from clio_agent.gact.assignment_report import outcome_turn
from clio_agent.gact.assignment_rewind import (
    ExcludedFollowUps,
    FollowUp,
    excluded_follow_ups,
    follow_ups,
)
from clio_agent.gact.child_wait_notice import (
    historical_question_targets,
    is_legacy_wait_observation_id,
    is_waiting_progress_message,
    waiting_observation_handles,
    waiting_question_handle,
)
from clio_agent.gact.legacy_transcript_bound import legacy_spill_dir
from clio_agent.gact.session_descendants import AGENT_TASK_ATTRIBUTION, SessionDescendant
from clio_agent.gact.session_export_review import SharedVisualReads, retained_science_log_response
from clio_agent.gact.session_export_tool_outputs import (
    ReferencedToolOutputs,
    referenced_tool_outputs,
)
from clio_agent.platform_paths import win_extended_path
from clio_agent.tools.servers.shell_spill_store import SPILL_DIRNAME

logger = logging.getLogger(__name__)

ROLLBACK_EVENT_TYPE = "session.rollback"
_TERMINAL_TURN_EVENTS = frozenset({"turn.completed", "turn.failed", "turn.cancelled"})
_PERMISSION_EVENTS = frozenset({"permission.requested", "permission.resolved"})
_ROLLBACK_ACTION_TOOLS = frozenset(
    {
        "gact.session.rewind",
        "gact.session.undo",
        "gact.session.clear",
        "gact.message.delete",
    }
)
_DIRECT_GUARD_STATUSES = frozenset({"auto_approved", "auto_denied"})
_MAIL_EVENTS = frozenset(
    {"session.mail.accepted", "session.mail.updated", "session.mail.withdrawn"}
)
_INPUT_EVENTS = frozenset({"session.input.prepared", "session.input.committed"})
_MAX_ROLLBACK_HISTORY = 100
_MAX_SPILL_READ_BYTES = 32 * 1024 * 1024
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:/")
_SPILL_PREFIX = f".clio/{SPILL_DIRNAME}/"
_RESOLVING_ROLLBACK_SIDS: ContextVar[frozenset[str]] = ContextVar(
    "_resolving_rollback_sids", default=frozenset()
)
_ROLLBACK_SCOPED_MAIL_KINDS = frozenset(
    {
        "task_result",
        "question_answer",
        "attention",
        "task_progress",
        "task_change",
        "approval",
        "delegation",
    }
)


@dataclass(frozen=True)
class _ActiveResolutionOverlay:
    """In-flight rollback state for the session currently being resolved."""

    session_id: str
    discarded_handles: Collection[str]
    discarded_invocations: Collection[str]
    discarded_call_ids: Collection[str]
    discarded_turn_ids: Collection[str]


_QuestionWindow = tuple[float | None, float | None]
_LegacyWaitIndex = dict[
    str, tuple[dict[str, list[_QuestionWindow]], dict[str, list[_QuestionWindow]]]
]


def _ts_in_question_window(ts: float | None, window: _QuestionWindow) -> bool:
    start, end = window
    if ts is None or start is None:
        return False
    lo = start - 1.0
    hi = (end + 1.0) if end is not None else float("inf")
    return lo <= ts <= hi


def _build_legacy_wait_index(
    history: Any,
    rollback_filter: TaskRollbackFilter,
    target_messages: Mapping[str, Collection[str]],
) -> _LegacyWaitIndex:
    """Map retained target handles to canonical waiting lines from their own Question tasks."""
    if history is None or not target_messages:
        return {}
    from clio_agent.errors import ClioError  # noqa: PLC0415
    from clio_agent.gact.question_surface import QuestionDefinition  # noqa: PLC0415

    desc_fn = getattr(history, "descendant_handles", None)
    sess_fn = getattr(history, "session_handles", None)
    session_cache: dict[str, tuple[str, ...]] = {}
    target_candidates: dict[str, set[str]] = {}
    all_candidate_handles: set[str] = set()

    for target_handle, wanted_msgs in target_messages.items():
        if not target_handle or not wanted_msgs:
            continue
        target = history.task_snapshot(target_handle)
        if target is None:
            continue
        candidate_handles: set[str] = set()
        if callable(desc_fn):
            try:
                found_desc: Any = desc_fn(target_handle)
                if isinstance(found_desc, (set, frozenset, list, tuple)):
                    candidate_handles.update(h for h in found_desc if isinstance(h, str) and h)
            except (ClioError, OSError, ValueError):
                pass
        owner_sid = str(getattr(getattr(target, "owner", None), "session_id", "") or "")
        if owner_sid and callable(sess_fn):
            cached = session_cache.get(owner_sid)
            if cached is None:
                try:
                    found_sess: Any = sess_fn(owner_sid)
                    cached = (
                        tuple(h for h in found_sess if isinstance(h, str) and h)
                        if isinstance(found_sess, (set, frozenset, list, tuple))
                        else ()
                    )
                except (ClioError, OSError, ValueError):
                    cached = ()
                session_cache[owner_sid] = cached
            candidate_handles.update(cached)
        if candidate_handles:
            target_candidates[target_handle] = candidate_handles
            all_candidate_handles.update(candidate_handles)

    if not all_candidate_handles:
        return {}

    # Phase 1 (metadata only, zero read_content): partition unique Question handles once.
    discarded_questions: list[Any] = []
    retained_questions: dict[str, Any] = {}
    for cand_h in all_candidate_handles:
        question = history.task_snapshot(cand_h)
        if question is None or question.kind != "Question" or question.details is None:
            continue
        if rollback_filter.is_discarded(question):
            discarded_questions.append(question)
        else:
            retained_questions[cand_h] = question

    if not discarded_questions:
        return {}

    # Phase 2: read each discarded Question's details at most once across all targets.
    discarded_by_target: dict[str, dict[str, list[_QuestionWindow]]] = {}
    for question in discarded_questions:
        try:
            raw_def = history.read_content(question.details)
            definition = QuestionDefinition.model_validate(raw_def)
        except (ClioError, KeyError, OSError, ValueError):
            continue
        window: _QuestionWindow = (
            _parse_iso_ts(getattr(question, "created_at", None)),
            _parse_iso_ts(getattr(question, "terminal_at", None)),
        )
        for resolved_target, wait_msg in historical_question_targets(history, question, definition):
            wanted = target_messages.get(resolved_target.handle)
            if wanted and wait_msg in wanted:
                discarded_by_target.setdefault(resolved_target.handle, {}).setdefault(
                    wait_msg, []
                ).append(window)

    if not discarded_by_target:
        return {}

    # Phase 3: read each relevant retained Question's details at most once to preserve ambiguity.
    relevant_retained = {
        cand_h
        for target_handle in discarded_by_target
        for cand_h in target_candidates.get(target_handle, ())
        if cand_h in retained_questions
    }
    retained_by_target: dict[str, dict[str, list[_QuestionWindow]]] = {}
    for cand_h in relevant_retained:
        question = retained_questions[cand_h]
        try:
            raw_def = history.read_content(question.details)
            definition = QuestionDefinition.model_validate(raw_def)
        except (ClioError, KeyError, OSError, ValueError):
            continue
        window = (
            _parse_iso_ts(getattr(question, "created_at", None)),
            _parse_iso_ts(getattr(question, "terminal_at", None)),
        )
        for resolved_target, wait_msg in historical_question_targets(history, question, definition):
            disc_msgs = discarded_by_target.get(resolved_target.handle)
            if disc_msgs is not None and wait_msg in disc_msgs:
                retained_by_target.setdefault(resolved_target.handle, {}).setdefault(
                    wait_msg, []
                ).append(window)

    return {
        target_handle: (disc_msgs, retained_by_target.get(target_handle, {}))
        for target_handle, disc_msgs in discarded_by_target.items()
    }


def _is_wait_clear_only_delta(
    prev_record: Mapping[str, Any] | None,
    record: Mapping[str, Any],
) -> bool:
    """Return True when ``record`` only clears ``progress.message`` compared to ``prev_record``."""
    if not isinstance(prev_record, Mapping):
        return False
    for key in (
        "status",
        "raw_status",
        "activity",
        "terminal_at",
        "result",
        "turn",
        "wake_trigger",
    ):
        if prev_record.get(key) != record.get(key):
            return False
    prev_prog = prev_record.get("progress")
    cur_prog = record.get("progress")
    if isinstance(prev_prog, Mapping) and isinstance(cur_prog, Mapping):
        for key in set(prev_prog.keys()) | set(cur_prog.keys()):
            if key == "message":
                continue
            if prev_prog.get(key) != cur_prog.get(key):
                return False
    return True


def _is_legacy_wait_observation_discarded(
    ev: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    target_handle: str,
    waiting_handles: tuple[str, ...],
    progress_msg: str,
    prev_obs_was_dropped_wait: bool,
    prev_record: Mapping[str, Any] | None,
    legacy_index: _LegacyWaitIndex,
) -> bool:
    """Classify untagged or single-tag restored wait observations from Question provenance."""
    entry = legacy_index.get(target_handle)
    if entry is None:
        return False
    discarded_msgs, retained_msgs = entry
    if progress_msg:
        disc_windows = discarded_msgs.get(progress_msg)
        if not disc_windows:
            return False
        ret_windows = retained_msgs.get(progress_msg)
        if not ret_windows:
            return True
        ev_ts = _parse_iso_ts(record.get("updated_at")) or _event_ts(ev)
        in_disc = any(_ts_in_question_window(ev_ts, w) for w in disc_windows)
        in_ret = any(_ts_in_question_window(ev_ts, w) for w in ret_windows)
        return in_disc and not in_ret
    return (
        not waiting_handles
        and prev_obs_was_dropped_wait
        and _is_wait_clear_only_delta(prev_record, record)
    )


@dataclass(frozen=True)
class ActiveBranchScope:
    """Authoritative active vs discarded history classification for one session."""

    session_id: str
    has_discarded_history: bool
    retained_message_ids: frozenset[str]
    retained_turn_ids: frozenset[str]
    retained_call_ids: frozenset[str]
    discarded_message_ids: frozenset[str]
    discarded_turn_ids: frozenset[str]
    discarded_call_ids: frozenset[str]
    active_permission_ids: frozenset[str]
    discarded_permission_ids: frozenset[str]
    active_call_signatures: frozenset[tuple[str, str]]
    discarded_call_signatures: frozenset[tuple[str, str]]
    active_turn_windows: tuple[tuple[float, float], ...]
    discarded_turn_windows: tuple[tuple[float, float], ...]
    active_events: tuple[dict[str, Any], ...]
    discarded_events: tuple[dict[str, Any], ...]
    ambiguous_issues: tuple[dict[str, Any], ...]
    active_question_ids: frozenset[str] = frozenset()
    discarded_question_ids: frozenset[str] = frozenset()
    discarded_task_handles: frozenset[str] = frozenset()
    unobserved_discarded_turn_ids: frozenset[str] = frozenset()
    cleared_artifact_ids: frozenset[str] = frozenset()
    clear_cutoff: float | None = None
    # Set only on a completed export walk, not on independently resolved session rows.
    excluded_descendants: frozenset[str] | None = None
    export_surfaces: Mapping[str, dict[str, Any]] | None = None
    export_visual_issues: tuple[dict[str, str], ...] = ()
    discarded_visual_parts: frozenset[str] = frozenset()

    def discarded_visual_owner(self, owner: Mapping[str, Any]) -> bool:
        """Check explicit surface correlation, including a rollback whose trace expired."""
        mid = str(owner.get("message_id") or "")
        if mid in self.discarded_message_ids:
            return True
        run = str(owner.get("run_id") or owner.get("turn_id") or "")
        return run in self.discarded_turn_ids or run in self.unobserved_discarded_turn_ids


def _parse_iso_ts(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _event_ts(ev: Mapping[str, Any]) -> float | None:
    """Parse the canonical timestamp of a semantic event (``occurred_at`` on real traces)."""
    return (
        _parse_iso_ts(ev.get("occurred_at"))
        or _parse_iso_ts(ev.get("ts"))
        or _parse_iso_ts(ev.get("timestamp"))
    )


def _canonical_input_key(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except TypeError:
        return json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
        )


def _is_link(path: Path) -> bool:
    try:
        return stat.S_ISLNK(Path(win_extended_path(path)).lstat().st_mode)
    except OSError:
        return False


def _owned_legacy_spill_path(sid: str, raw_path: str) -> Path | None:
    """Resolve ``raw_path`` only when it names a regular non-link file inside ``sid``'s legacy spill dir."""
    if not sid or not raw_path:
        return None
    base = legacy_spill_dir(sid)
    if base.parent.name != sid or not base.exists() or _is_link(base):
        return None
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        return None
    try:
        base_real = Path(os.path.realpath(base))
        cand_real = Path(os.path.realpath(candidate))
        rel = cand_real.relative_to(base_real)
    except ValueError:
        return None
    if any(part in ("", ".", "..") for part in rel.parts):
        return None
    target = base / rel
    if _is_link(target):
        return None
    try:
        info = Path(win_extended_path(target)).lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_SPILL_READ_BYTES:
        return None
    return target


def _call_ids_from_spill(sid: str, raw_path: str) -> set[str]:
    target = _owned_legacy_spill_path(sid, raw_path)
    if target is None:
        return set()
    try:
        payload = json.loads(Path(win_extended_path(target)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(payload, list):
        return set()
    return {
        str(row.get("call_id") or "")
        for row in payload
        if isinstance(row, Mapping) and row.get("call_id")
    }


def extract_message_call_ids(sid: str, messages: Sequence[Any]) -> set[str]:
    """Collect every tool ``call_id`` recorded on ``messages`` (parts, metadata, owned spills)."""
    call_ids: set[str] = set()
    for msg in messages:
        if isinstance(msg, Mapping):
            parts = msg.get("parts") or ()
            metadata = msg.get("metadata")
        else:
            parts = getattr(msg, "parts", None) or ()
            metadata = getattr(msg, "metadata", None)
        for part in parts:
            if isinstance(part, Mapping):
                ptype = part.get("type")
                cid = part.get("call_id")
            else:
                ptype = getattr(part, "type", None)
                cid = getattr(part, "call_id", None)
            if ptype in ("tool_call", "tool_result") and cid:
                call_ids.add(str(cid))
        if isinstance(metadata, Mapping):
            tools_called = metadata.get("tools_called")
            if isinstance(tools_called, list):
                for row in tools_called:
                    if isinstance(row, Mapping) and row.get("call_id"):
                        call_ids.add(str(row["call_id"]))
            spill_path = metadata.get("tools_called_spill_path")
            if isinstance(spill_path, str) and spill_path:
                call_ids.update(_call_ids_from_spill(sid, spill_path))
    return call_ids


def _deleted_visual_parts(messages: Sequence[Any]) -> dict[str, list[str]]:
    """Remember deleted visual batches before preservation moves them to a shared carrier."""
    from clio_agent.gact.routes.session_a2ui_preservation import PRESERVATION_MARKER

    visual_parts: dict[str, list[str]] = {}
    for message in messages:
        mid = _msg_field(message, "id")
        meta = _msg_field(message, "metadata")
        if (
            not mid
            or _msg_field(message, "role") != "assistant"
            or (isinstance(meta, Mapping) and meta.get("synthetic") == PRESERVATION_MARKER)
        ):
            continue
        ids = [
            str(pid)
            for part in _msg_field(message, "parts") or []
            if _msg_field(part, "type") in {"a2ui", "a2ui_action"}
            and (pid := _msg_field(part, "id"))
        ]
        if ids:
            visual_parts[str(mid)] = ids
    return visual_parts


def build_rollback_record(
    sid: str,
    *,
    operation: str,
    deleted_messages: Sequence[Any],
    kept_messages: Sequence[Any],
    target_message_id: str = "",
    include_target: bool = False,
    memory_scope: str = "gact_visible_transcript_only",
    occurred_at: str | None = None,
) -> dict[str, Any]:
    """Build an opaque-ID rollback record without copying discarded code or prose."""

    def _msg_field(msg: Any, key: str) -> str:
        if isinstance(msg, Mapping):
            return str(msg.get(key) or "")
        return str(getattr(msg, key, "") or "")

    deleted_ids = [_msg_field(m, "id") for m in deleted_messages if _msg_field(m, "id")]
    kept_turns = {_msg_field(m, "turn_id") for m in kept_messages if _msg_field(m, "turn_id")}
    deleted_turns = {
        _msg_field(m, "turn_id") for m in deleted_messages if _msg_field(m, "turn_id")
    } - kept_turns

    kept_asst_turns = {
        _msg_field(m, "turn_id")
        for m in kept_messages
        if _msg_field(m, "role") == "assistant" and _msg_field(m, "turn_id")
    }
    deleted_asst_turns = {
        _msg_field(m, "turn_id")
        for m in deleted_messages
        if _msg_field(m, "role") == "assistant" and _msg_field(m, "turn_id")
    } - kept_asst_turns

    kept_call_ids = extract_message_call_ids(sid, kept_messages)
    deleted_call_ids = extract_message_call_ids(sid, deleted_messages) - kept_call_ids
    visual_parts = _deleted_visual_parts(deleted_messages)

    return {
        "operation": operation,
        "deleted_message_ids": deleted_ids,
        **({"deleted_visual_parts": visual_parts} if visual_parts else {}),
        "deleted_turn_ids": sorted(deleted_turns),
        "deleted_assistant_turn_ids": sorted(deleted_asst_turns),
        "deleted_call_ids": sorted(deleted_call_ids),
        "target_message_id": target_message_id,
        "include_target": bool(include_target),
        "memory_scope": memory_scope,
        "occurred_at": occurred_at or datetime.now(timezone.utc).isoformat(),
    }


def append_rollback_metadata_patch(
    existing_metadata: Mapping[str, Any] | None,
    record: Mapping[str, Any],
    *,
    mark_deleted: bool = True,
) -> dict[str, Any]:
    """Return a ``session.metadata`` patch recording ``last_rollback`` and ``rollback_history``."""
    prior_history = (
        existing_metadata.get("rollback_history")
        if isinstance(existing_metadata, Mapping)
        else None
    )
    history = (
        [dict(row) for row in prior_history if isinstance(row, Mapping)]
        if isinstance(prior_history, list)
        else []
    )
    history.append(dict(record))
    if len(history) > _MAX_ROLLBACK_HISTORY:
        history = history[-_MAX_ROLLBACK_HISTORY:]
    patch: dict[str, Any] = {
        "last_rollback": dict(record),
        "rollback_history": history,
    }
    if mark_deleted:
        deleted_ids = record.get("deleted_message_ids")
        if isinstance(deleted_ids, list) and deleted_ids:
            patch["message_marks"] = dict.fromkeys((str(mid) for mid in deleted_ids), False)
    return patch


def record_rollback_event(app: Any, sid: str, record: Mapping[str, Any]) -> None:
    """Append a durable ``session.rollback`` audit event to the session's semantic trace."""
    from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

    try:
        _emit_semantic_event(
            app,
            sid,
            ROLLBACK_EVENT_TYPE,
            status="completed",
            summary=f"Session {record.get('operation') or 'rollback'} removed "
            f"{len(record.get('deleted_message_ids') or ())} message(s).",
            actor={"role": "user", "component": "rollback"},
            subject={"session_id": sid, "operation": str(record.get("operation") or "rollback")},
            payload=dict(record),
        )
    except Exception:  # noqa: BLE001 - rollback already committed on ledger; surface failure in logs
        logger.warning(
            "session rollback audit marker unrecorded reason=rollback_event_unrecorded session_id=%s",
            sid,
            exc_info=True,
        )


def _event_message_ids(ev: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    subject = ev.get("subject")
    payload = ev.get("payload")
    if isinstance(subject, Mapping) and subject.get("message_id"):
        ids.add(str(subject["message_id"]))
    if isinstance(payload, Mapping):
        if payload.get("message_id"):
            ids.add(str(payload["message_id"]))
        final_msg = payload.get("final_message")
        if isinstance(final_msg, Mapping) and final_msg.get("id"):
            ids.add(str(final_msg["id"]))
    return ids


def _event_call_ids(ev: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    subject = ev.get("subject")
    payload = ev.get("payload")
    if isinstance(subject, Mapping) and subject.get("call_id"):
        ids.add(str(subject["call_id"]))
    if isinstance(payload, Mapping):
        if payload.get("call_id"):
            ids.add(str(payload["call_id"]))
        tool_calls = payload.get("tool_calls")
        if isinstance(tool_calls, list):
            for call in tool_calls:
                if isinstance(call, Mapping) and call.get("call_id"):
                    ids.add(str(call["call_id"]))
    return ids


def _entry_id(ev: Mapping[str, Any]) -> str:
    payload = ev.get("payload")
    record = payload.get("record") if isinstance(payload, Mapping) else None
    return str(record.get("id") or "") if isinstance(record, Mapping) else ""


def _event_permission_id(ev: Mapping[str, Any]) -> str:
    subject = ev.get("subject")
    payload = ev.get("payload")
    if isinstance(subject, Mapping) and subject.get("permission_id"):
        return str(subject["permission_id"])
    if isinstance(payload, Mapping):
        if payload.get("permission_id"):
            return str(payload["permission_id"])
        if str(ev.get("event_type") or "") == "permission.requested" and payload.get("id"):
            return str(payload["id"])
    return ""


_QUESTION_ID_KEYS = ("question_id", "task_handle", "pending_user_question_id")


def _collect_question_ids_from_mapping(
    mapping: Mapping[str, Any] | None, out: set[str], *, parse_json_fields: bool = False
) -> None:
    if not isinstance(mapping, Mapping):
        return
    for key in _QUESTION_ID_KEYS:
        val = mapping.get(key)
        if isinstance(val, str) and val:
            out.add(val)
    meta = mapping.get("metadata")
    if isinstance(meta, Mapping):
        for key in (*_QUESTION_ID_KEYS, "ask_user_question_id", "answers_question_id"):
            val = meta.get(key)
            if isinstance(val, str) and val:
                out.add(val)
    if parse_json_fields:
        for key in ("result", "output"):
            val = mapping.get(key)
            if isinstance(val, Mapping):
                _collect_question_ids_from_mapping(val, out)
            elif isinstance(val, str):
                stripped = val.lstrip()
                if stripped.startswith("{"):
                    try:
                        parsed = json.loads(stripped)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, Mapping):
                        _collect_question_ids_from_mapping(parsed, out)


def _event_question_ids(ev: Mapping[str, Any]) -> set[str]:
    ids: set[str] = set()
    etype = str(ev.get("event_type") or "")
    subject = ev.get("subject")
    payload = ev.get("payload")
    if isinstance(subject, Mapping):
        _collect_question_ids_from_mapping(subject, ids)
        if etype.startswith(("question.", "ask_user.")):
            for key in ("id", "handle"):
                val = subject.get(key)
                if isinstance(val, str) and val:
                    ids.add(val)
    if isinstance(payload, Mapping):
        _collect_question_ids_from_mapping(payload, ids, parse_json_fields=True)
        if etype.startswith(("question.", "ask_user.")):
            for key in ("id", "handle"):
                val = payload.get(key)
                if isinstance(val, str) and val:
                    ids.add(val)
        if etype == "task.observed":
            record = payload.get("record")
            if isinstance(record, Mapping) and str(record.get("kind") or "") == "Question":
                handle = record.get("handle")
                if isinstance(handle, str) and handle:
                    ids.add(handle)
                details = record.get("details")
                if isinstance(details, Mapping):
                    _collect_question_ids_from_mapping(details, ids)
    return ids


def _extract_message_question_ids(messages: Sequence[Any]) -> set[str]:
    """Extract exact structured question IDs / task handles from retained messages."""
    ids: set[str] = set()
    for msg in messages:
        meta = _msg_field(msg, "metadata")
        if isinstance(meta, Mapping):
            for key in (*_QUESTION_ID_KEYS, "ask_user_question_id", "answers_question_id"):
                val = meta.get(key)
                if isinstance(val, str) and val:
                    ids.add(val)
            tools_called = meta.get("tools_called")
            if isinstance(tools_called, list):
                for item in tools_called:
                    if isinstance(item, Mapping):
                        _collect_question_ids_from_mapping(item, ids, parse_json_fields=True)
        parts = _msg_field(msg, "parts") or ()
        for part in parts:
            part_meta = _msg_field(part, "metadata")
            if isinstance(part_meta, Mapping):
                _collect_question_ids_from_mapping(part_meta, ids)
            part_result = _msg_field(part, "result")
            if isinstance(part_result, Mapping):
                _collect_question_ids_from_mapping(part_result, ids)
            elif isinstance(part_result, str):
                stripped = part_result.lstrip()
                if stripped.startswith("{"):
                    try:
                        parsed = json.loads(stripped)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, Mapping):
                        _collect_question_ids_from_mapping(parsed, ids)
            part_content = _msg_field(part, "content")
            if isinstance(part_content, list):
                for block in part_content:
                    text = _msg_field(block, "text")
                    if isinstance(text, str):
                        stripped = text.lstrip()
                        if stripped.startswith("{"):
                            try:
                                parsed = json.loads(stripped)
                            except ValueError:
                                parsed = None
                            if isinstance(parsed, Mapping):
                                _collect_question_ids_from_mapping(parsed, ids)
    return ids


def _event_tool_signature(ev: Mapping[str, Any]) -> tuple[str, str] | None:
    etype = str(ev.get("event_type") or "")
    if etype != "tool.call.started":
        return None
    payload = ev.get("payload")
    subject = ev.get("subject")
    if not isinstance(payload, Mapping):
        return None
    tool_name = str(
        (subject.get("tool") if isinstance(subject, Mapping) else None) or payload.get("tool") or ""
    )
    if not tool_name or "args" not in payload:
        return None
    return (tool_name, _canonical_input_key(payload.get("args")))


def _collect_rollback_records(
    session: Any,
    raw_events: Sequence[Mapping[str, Any]],
    *,
    retained_mids: set[str],
) -> tuple[bool, set[str], set[str], set[str], set[str], set[str]]:
    metadata = getattr(session, "metadata", None)
    if not isinstance(metadata, Mapping) and isinstance(session, Mapping):
        metadata = session.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}

    records: list[Mapping[str, Any]] = []
    history = metadata.get("rollback_history")
    if isinstance(history, list):
        records.extend(row for row in history if isinstance(row, Mapping))
    last = metadata.get("last_rollback")
    if isinstance(last, Mapping):
        records.append(last)
    for ev in raw_events:
        if str(ev.get("event_type") or "") == ROLLBACK_EVENT_TYPE and isinstance(
            ev.get("payload"), Mapping
        ):
            records.append(ev["payload"])

    deleted_mids: set[str] = set()
    deleted_tids: set[str] = set()
    deleted_asst_tids: set[str] = set()
    deleted_cids: set[str] = set()
    deleted_visual_parts: set[str] = set()
    for rec in records:
        visuals = rec.get("deleted_visual_parts")
        if isinstance(visuals, Mapping):
            for mid, ids in visuals.items():
                if mid not in retained_mids and isinstance(ids, list):
                    deleted_visual_parts.update(str(pid) for pid in ids if pid)
        for key, target in (
            ("deleted_message_ids", deleted_mids),
            ("deleted_turn_ids", deleted_tids),
            ("deleted_assistant_turn_ids", deleted_asst_tids),
            ("deleted_call_ids", deleted_cids),
        ):
            vals = rec.get(key)
            if isinstance(vals, list):
                target.update(str(v) for v in vals if v)
    return (
        bool(records),
        deleted_mids,
        deleted_tids,
        deleted_asst_tids,
        deleted_cids,
        deleted_visual_parts,
    )


def _collect_admitted_segment_turns(
    raw_events: Sequence[Mapping[str, Any]],
    *,
    cleared_indices: set[int],
) -> tuple[dict[str, set[str]], set[str]]:
    """Map authoritative segment ``turn_id`` values to their admitted message IDs.

    Direct external/ACP root turns historically emitted ``session.mail.updated``,
    ``session.input.committed``, ``arc.op``, and ``permission.resolved`` under
    the conversation segment's ``turn_<uuid>`` while recording the user and
    assistant messages under ``msg_user_*``.  Using only the structured
    mail-admission and input-commit records lets active-branch resolution bind
    those two identities without admitting unknown turns or resurrecting
    rewound, undone, or cleared segments.

    Returns ``(admitted_turn_mids, superseded_turns)`` where ``superseded_turns``
    collects segment turns whose admitted message ID was rolled back later in the
    stream so a post-undo retry cannot resurrect an earlier attempt's segment turn.
    """
    admitted: dict[str, set[str]] = {}
    superseded: set[str] = set()
    for i, ev in enumerate(raw_events):
        if i in cleared_indices:
            continue
        etype = str(ev.get("event_type") or "")
        payload = ev.get("payload")
        if not isinstance(payload, Mapping):
            continue
        if etype == ROLLBACK_EVENT_TYPE:
            rb_ids: set[str] = set()
            for key in ("deleted_message_ids", "deleted_turn_ids", "deleted_assistant_turn_ids"):
                vals = payload.get(key)
                if isinstance(vals, list):
                    rb_ids.update(str(v) for v in vals if v)
            if rb_ids:
                for seg_tid, mids in list(admitted.items()):
                    if seg_tid in rb_ids or mids & rb_ids:
                        mids -= rb_ids
                        if not mids or seg_tid in rb_ids:
                            admitted.pop(seg_tid, None)
                            superseded.add(seg_tid)
            continue
        if etype in _MAIL_EVENTS:
            rec = payload.get("record")
            rec_map = rec if isinstance(rec, Mapping) else payload
            rec_id = str(rec_map.get("id") or "")
            admission = rec_map.get("admission")
            adm_tid = str(admission.get("turn_id") or "") if isinstance(admission, Mapping) else ""
            if adm_tid and rec_id and adm_tid not in superseded:
                admitted.setdefault(adm_tid, set()).add(rec_id)
        elif etype in _INPUT_EVENTS:
            rec = payload.get("record")
            rec_map = rec if isinstance(rec, Mapping) else payload
            rec_tid = str(rec_map.get("turn_id") or "")
            raw_notifs = rec_map.get("notification_ids")
            if (
                rec_tid
                and rec_tid not in superseded
                and isinstance(raw_notifs, (list, tuple, set, frozenset))
            ):
                notifs = {str(x) for x in raw_notifs if isinstance(x, str) and x}
                if notifs:
                    admitted.setdefault(rec_tid, set()).update(notifs)
    return admitted, superseded


def _msg_field(msg: Any, key: str) -> Any:
    if isinstance(msg, Mapping):
        return msg.get(key)
    return getattr(msg, key, None)


def _live_turn_ids(app: Any, sid: str, session: Any, messages: Sequence[Any]) -> set[str]:
    """Identify any turn currently executing on ``sid`` before its assistant message persists."""
    status = str(
        session.get("status") if isinstance(session, Mapping) else getattr(session, "status", "")
    )
    if status not in ("running", "waiting_user"):
        return set()
    live: set[str] = set()
    # A running session's newest user message without an assistant reply owns the in-flight turn.
    for msg in reversed(messages):
        role = str(_msg_field(msg, "role") or "")
        tid = str(_msg_field(msg, "turn_id") or _msg_field(msg, "id") or "")
        if role == "assistant":
            break
        if role == "user" and tid:
            live.add(tid)
            break
    attempts = getattr(getattr(app, "state", None), "turn_attempts", None)
    if isinstance(attempts, Mapping):
        for attempt in attempts.values():
            if getattr(attempt, "session_id", "") != sid:
                continue
            if getattr(attempt, "status", "") != "running":
                continue
            meta = getattr(attempt, "metadata", None)
            if isinstance(meta, Mapping) and meta.get("executed_user_message_id"):
                live.add(str(meta["executed_user_message_id"]))
    return live


def _in_windows(ts: float | None, windows: Sequence[tuple[float, float]]) -> bool:
    if ts is None:
        return False
    return any(lo <= ts <= hi for lo, hi in windows)


def _assignment_parent_turn(history: Any, task: Any) -> str | None:
    from clio_agent.arc.task_types import AssignmentDetails  # noqa: PLC0415
    from clio_agent.errors import ClioError  # noqa: PLC0415

    if task.details is None:
        return None
    try:
        return AssignmentDetails.model_validate(history.read_content(task.details)).parent_turn_id
    except (ClioError, KeyError, OSError, ValueError):
        return None


def _child_result_origin(
    history: Any,
    rollback_filter: TaskRollbackFilter,
    sid: str,
    handle: str,
    turn: int,
    retained: Collection[str],
    discarded: Collection[str],
) -> str | None:
    """Attribute an asynchronous result to its parent request, not its arrival time."""
    task = history.task_snapshot(handle)
    if task is None or task.kind != "Subagent" or not task.owner.parent_handle:
        return None
    if turn > 1:
        call = rollback_filter.follow_up_calls(task, sid).get(turn)
        return call.origin if call else None
    parent = history.task_snapshot(task.owner.parent_handle)
    if parent is None or parent.owner.session_id != sid:
        return None
    invocation = str(task.invocation_id or "")
    if invocation in retained or invocation in discarded:
        return invocation
    return _assignment_parent_turn(history, task)


def _export_clear_boundary(
    session: Any, events: Sequence[Mapping[str, Any]]
) -> tuple[float | None, int]:
    """Locate cleared history without depending on an evicted message ledger.

    A delayed trace write can follow the receipt, so compare event creation times.
    Older native sessions only have the ordered command receipt. An external
    launcher could also register a handler named clear, so don't infer one there.
    """
    meta = _msg_field(session, "metadata")
    meta = meta if isinstance(meta, Mapping) else {}
    cutoff = _parse_iso_ts(meta.get("transcript_cleared_at"))
    if not meta.get("external_agent"):
        for i in reversed(range(len(events))):
            ev = events[i]
            payload = ev.get("payload")
            if (
                ev.get("event_type") == "command.invocation.completed"
                and ev.get("status") == "completed"
                and isinstance(payload, Mapping)
                and payload.get("handler") == "clear"
            ):
                return (cutoff if cutoff is not None else _event_ts(ev)), i
    return cutoff, -1


def export_artifact_registry(app: Any) -> Any:
    """Resolve the registry before classifying versions, including on a cold export."""
    registry = getattr(app.state, "artifact_registry", None)
    if registry is not None:
        return registry
    from clio_agent.gact.artifacts.registry import RegistryFoldOnLoopError, get_registry

    try:
        return get_registry(app)
    except RegistryFoldOnLoopError:
        return None


def _cleared_artifacts(
    app: Any, sid: str, session: Any, cutoff: float | None, cleared_turns: set[str]
) -> tuple[set[str], frozenset[str]]:
    """Recover producers even if the trace expired. Pack outputs can lack a call ID."""
    wid = _msg_field(session, "workspace_id")
    calls: set[str] = set()
    versions: set[str] = set()
    if wid and (registry := export_artifact_registry(app)) is not None:
        for artifact in registry.list_for_workspace(wid):
            for version in artifact.versions:
                producer = version.producer or {}
                if producer.get("session_id") != sid:
                    continue
                # Older Stop paths could finish minting after the clear receipt.
                if str(producer.get("turn_id") or "") not in cleared_turns:
                    created = _parse_iso_ts(version.created_at)
                    if cutoff is None or created is None or created >= cutoff:
                        continue
                if producer.get("call_id"):
                    calls.add(str(producer["call_id"]))
                elif producer.get("turn_id"):
                    versions.add(version.artifact_id)
    return calls, frozenset(versions)


def _visual_part_owners(part: Any) -> tuple[Mapping[str, Any], Mapping[str, Any] | None]:
    meta = _msg_field(part, "metadata")
    meta_map: Mapping[str, Any] = meta if isinstance(meta, Mapping) else {}
    corr_map: Mapping[str, Any] | None = None
    if str(_msg_field(part, "type") or "") == "a2ui_action":
        rec = _msg_field(part, "a2ui_action_record")
        if isinstance(rec, Mapping):
            corr = rec.get("correlation")
            if isinstance(corr, Mapping):
                corr_map = corr
    return meta_map, corr_map


def visual_rollback_scope_from_metadata(
    sid: str,
    session: Any,
    messages: Sequence[Any],
    *,
    live_parts: Sequence[Any] = (),
) -> tuple[ActiveBranchScope | None, bool]:
    """Resolve visual rollback scope from durable in-memory metadata without reading traces.

    Returns ``(scope, needs_event_trace)``:
    - ``(None, False)``: no visual parts are discarded on this session (untouched
      session, or a rewound session whose discarded turns carried no visual parts).
    - ``(scope, False)``: durable ``rollback_history`` / ``last_rollback`` metadata
      completely identifies every discarded visual part; no trace flush or JSONL
      read is required.
    - ``(None, True)``: legacy rewind, cleared session, orphaned visual correlation,
      or capped rollback history — caller must fall back to ``resolve_active_branch``
      with the session's semantic event trace.
    """
    from clio_agent.gact.routes.session_a2ui_preservation import (
        PRESERVATION_MARKER,
        ROLLBACK_PRESERVATION_OPERATIONS,
    )

    meta = _msg_field(session, "metadata")
    meta = meta if isinstance(meta, Mapping) else {}
    if meta.get("transcript_cleared_at"):
        return None, True

    rollback_history = meta.get("rollback_history")
    last_rollback = meta.get("last_rollback")
    has_rollback_meta = bool(last_rollback or rollback_history)

    retained_mids: set[str] = set()
    retained_tids: set[str] = set()
    # Tuple fields: (part_id, owner_meta, corr_meta, is_rollback_carrier, has_known_op)
    carried_parts: list[tuple[str, Mapping[str, Any], Mapping[str, Any] | None, bool, bool]] = []
    non_carried_visuals: list[tuple[str, Mapping[str, Any], Mapping[str, Any] | None]] = []
    for msg in messages:
        msg_meta = _msg_field(msg, "metadata")
        is_carried = (
            isinstance(msg_meta, Mapping) and msg_meta.get("synthetic") == PRESERVATION_MARKER
        )
        preserved_by = (
            str(msg_meta.get("preserved_by") or "").strip()
            if is_carried and isinstance(msg_meta, Mapping)
            else ""
        )
        is_rollback_carrier = bool(is_carried and preserved_by in ROLLBACK_PRESERVATION_OPERATIONS)
        has_known_op = bool(preserved_by)
        mid = str(_msg_field(msg, "id") or "")
        tid = str(_msg_field(msg, "turn_id") or "")
        if not is_carried:
            if mid:
                retained_mids.add(mid)
                retained_tids.add(mid)
            if tid:
                retained_tids.add(tid)
        for part in _msg_field(msg, "parts") or ():
            ptype = str(_msg_field(part, "type") or "")
            if ptype not in {"a2ui", "a2ui_action"}:
                continue
            pid = str(_msg_field(part, "id") or "")
            owner_meta, corr_meta = _visual_part_owners(part)
            if is_carried:
                carried_parts.append(
                    (pid, owner_meta, corr_meta, is_rollback_carrier, has_known_op)
                )
            else:
                non_carried_visuals.append((pid, owner_meta, corr_meta))

    for part in live_parts:
        ptype = str(_msg_field(part, "type") or "")
        if ptype not in {"a2ui", "a2ui_action"}:
            continue
        pid = str(_msg_field(part, "id") or "")
        owner_meta, corr_meta = _visual_part_owners(part)
        non_carried_visuals.append((pid, owner_meta, corr_meta))

    def _orphaned_message_id(
        owner_meta: Mapping[str, Any], corr_meta: Mapping[str, Any] | None
    ) -> str:
        for candidate in (owner_meta, corr_meta):
            if not isinstance(candidate, Mapping):
                continue
            ref_mid = str(candidate.get("message_id") or "")
            if ref_mid and ref_mid not in retained_mids:
                return ref_mid
        return ""

    has_orphaned_owner = any(
        bool(_orphaned_message_id(owner_meta, corr_meta))
        for _, owner_meta, corr_meta in non_carried_visuals
    )

    rollback_carried_ids = {pid for pid, _, _, is_rb, _ in carried_parts if is_rb and pid}
    has_unknown_carrier = any(not has_known_op for _, _, _, _, has_known_op in carried_parts)

    if not has_rollback_meta:
        if has_orphaned_owner or has_unknown_carrier:
            return None, True
        if rollback_carried_ids or any(is_rb for _, _, _, is_rb, _ in carried_parts):
            return (
                ActiveBranchScope(
                    session_id=sid,
                    has_discarded_history=True,
                    retained_message_ids=frozenset(retained_mids),
                    retained_turn_ids=frozenset(retained_tids),
                    retained_call_ids=frozenset(),
                    discarded_message_ids=frozenset(),
                    discarded_turn_ids=frozenset(),
                    discarded_call_ids=frozenset(),
                    active_permission_ids=frozenset(),
                    discarded_permission_ids=frozenset(),
                    active_call_signatures=frozenset(),
                    discarded_call_signatures=frozenset(),
                    active_turn_windows=(),
                    discarded_turn_windows=(),
                    active_events=(),
                    discarded_events=(),
                    ambiguous_issues=(),
                    discarded_visual_parts=frozenset(rollback_carried_ids),
                ),
                False,
            )
        return None, False

    if isinstance(rollback_history, list) and len(rollback_history) >= _MAX_ROLLBACK_HISTORY:
        return None, True

    _, deleted_mids, deleted_tids, deleted_asst_tids, deleted_cids, deleted_visual_parts = (
        _collect_rollback_records(session, (), retained_mids=retained_mids)
    )
    discarded_mids = frozenset(deleted_mids - retained_mids)
    discarded_tids = frozenset((deleted_tids | deleted_asst_tids) - retained_tids)
    scope = ActiveBranchScope(
        session_id=sid,
        has_discarded_history=True,
        retained_message_ids=frozenset(retained_mids),
        retained_turn_ids=frozenset(retained_tids),
        retained_call_ids=frozenset(),
        discarded_message_ids=discarded_mids,
        discarded_turn_ids=discarded_tids,
        discarded_call_ids=frozenset(deleted_cids),
        active_permission_ids=frozenset(),
        discarded_permission_ids=frozenset(),
        active_call_signatures=frozenset(),
        discarded_call_signatures=frozenset(),
        active_turn_windows=(),
        discarded_turn_windows=(),
        active_events=(),
        discarded_events=(),
        ambiguous_issues=(),
        discarded_visual_parts=frozenset(deleted_visual_parts | rollback_carried_ids),
    )

    def _owner_discarded(
        owner_meta: Mapping[str, Any], corr_meta: Mapping[str, Any] | None
    ) -> bool:
        if scope.discarded_visual_owner(owner_meta):
            return True
        if corr_meta is not None:
            if scope.discarded_visual_owner(corr_meta):
                return True
            if str(corr_meta.get("part_id") or "") in scope.discarded_visual_parts:
                return True
        return False

    # Any carried preservation part without a known operation not covered by
    # durable rollback metadata signals an older legacy rewind requiring
    # semantic event inspection. Explicit non-rollback carriers (e.g.
    # compaction-only carriers) remain active unless individually discarded.
    has_discarded_carried = bool(rollback_carried_ids)
    for pid, owner_meta, corr_meta, is_rb, has_known_op in carried_parts:
        if is_rb:
            has_discarded_carried = True
            continue
        if pid in scope.discarded_visual_parts or _owner_discarded(owner_meta, corr_meta):
            has_discarded_carried = True
            continue
        if not has_known_op:
            return None, True

    has_discarded_non_carried = False
    for _, owner_meta, corr_meta in non_carried_visuals:
        if _owner_discarded(owner_meta, corr_meta):
            has_discarded_non_carried = True
            continue
        ref_mid = _orphaned_message_id(owner_meta, corr_meta)
        if ref_mid and ref_mid not in discarded_mids:
            return None, True

    if not has_discarded_carried and not has_discarded_non_carried:
        return None, False
    return scope, False


def resolve_active_branch(
    app: Any,
    sid: str,
    *,
    session: Any,
    messages: Sequence[Any],
    raw_events: Sequence[dict[str, Any]],
    excluded: ExcludedFollowUps | None = None,
    for_export: bool = False,
) -> ActiveBranchScope:
    """Classify turns, calls, events, and time windows into active vs discarded history.

    Handles both future rewinds (with ``rollback_history`` / ``session.rollback``)
    and existing historical rewound sessions (with no rollback markers, including
    mid-history rewinds where valid retained turns appear both before and after
    the removed turns).
    """
    retained_mids = {str(mid) for m in messages if (mid := _msg_field(m, "id"))}
    retained_call_ids = extract_message_call_ids(sid, messages)
    retained_user_turns = {
        str(_msg_field(m, "turn_id") or _msg_field(m, "id") or "")
        for m in messages
        if str(_msg_field(m, "role") or "") == "user"
        and (_msg_field(m, "turn_id") or _msg_field(m, "id"))
    }
    retained_asst_turns = {
        str(_msg_field(m, "turn_id") or "")
        for m in messages
        if str(_msg_field(m, "role") or "") == "assistant" and _msg_field(m, "turn_id")
    }
    retained_turns = (
        {str(_msg_field(m, "turn_id") or "") for m in messages if _msg_field(m, "turn_id")}
        | retained_user_turns
        | retained_asst_turns
    )
    has_legacy_unturned = any(not _msg_field(m, "turn_id") for m in messages)

    (
        has_rollback_meta,
        explicit_deleted_mids,
        explicit_deleted_tids,
        explicit_deleted_asst_tids,
        explicit_deleted_cids,
        deleted_visual_parts,
    ) = _collect_rollback_records(session, raw_events, retained_mids=retained_mids)
    # Runtime task queries also call this resolver. Never turn /clear into a
    # task rollback, even when the session had an earlier or later Undo.
    clear_cutoff, clear_receipt_index = _export_clear_boundary(session, raw_events)
    cutoff, receipt_index = (clear_cutoff, clear_receipt_index) if for_export else (None, -1)
    cleared = cutoff is not None or receipt_index >= 0
    cleared_indices: set[int] = set()
    cleared_turns: set[str] = set()
    preserved_cleared_turns: set[str] = set()
    cleared_artifact_ids: frozenset[str] = frozenset()
    if cleared:
        for i, ev in enumerate(raw_events):
            ts = _event_ts(ev)
            before_clear = i < receipt_index or (
                cutoff is not None and ts is not None and ts < cutoff
            )
            if not before_clear:
                continue
            cleared_indices.add(i)
            explicit_deleted_mids.update(_event_message_ids(ev))
            explicit_deleted_cids.update(_event_call_ids(ev))
            if ev.get("turn_id"):
                cleared_turns.add(str(ev["turn_id"]))
            if ev.get("event_type") in _MAIL_EVENTS:
                payload = ev.get("payload")
                record = payload.get("record") if isinstance(payload, Mapping) else None
                if isinstance(record, Mapping):
                    if record.get("id") and record.get("delivery") != "queued":
                        explicit_deleted_mids.add(str(record["id"]))
                    admission = record.get("admission")
                    if isinstance(admission, Mapping) and admission.get("turn_id"):
                        cleared_turns.add(str(admission["turn_id"]))
            elif ev.get("event_type") in _INPUT_EVENTS:
                payload = ev.get("payload")
                record = payload.get("record") if isinstance(payload, Mapping) else None
                if isinstance(record, Mapping) and record.get("turn_id"):
                    cleared_turns.add(str(record["turn_id"]))
        explicit_deleted_tids.update(cleared_turns)
    elif not for_export and (clear_cutoff is not None or clear_receipt_index >= 0):
        for i, ev in enumerate(raw_events):
            ts = _event_ts(ev)
            before_clear = i < clear_receipt_index or (
                clear_cutoff is not None and ts is not None and ts < clear_cutoff
            )
            if before_clear and ev.get("turn_id"):
                preserved_cleared_turns.add(str(ev["turn_id"]))
    explicit_deleted_mids -= retained_mids
    explicit_deleted_cids -= retained_call_ids
    if excluded:
        explicit_deleted_mids.update(excluded.mail_ids)
        explicit_deleted_tids.update(excluded.turn_ids)
    admitted_turn_mids, superseded_admitted_turns = _collect_admitted_segment_turns(
        raw_events, cleared_indices=cleared_indices
    )
    explicit_deleted_tids.update(superseded_admitted_turns)

    # Index every turn seen in raw_events.
    turn_completed_mids: dict[str, set[str]] = {}
    turn_all_mids: dict[str, set[str]] = {}
    turn_call_ids: dict[str, set[str]] = {}
    turn_perm_ids: dict[str, set[str]] = {}
    turn_question_ids: dict[str, set[str]] = {}
    turn_ts_bounds: dict[str, list[float]] = {}
    turn_terminal: set[str] = set()
    all_event_turns: set[str] = set()

    for i, ev in enumerate(raw_events):
        etype = str(ev.get("event_type") or "")
        if etype == ROLLBACK_EVENT_TYPE:
            continue
        tid = str(ev.get("turn_id") or "")
        if not tid:
            continue
        all_event_turns.add(tid)
        mids = _event_message_ids(ev)
        if mids:
            turn_all_mids.setdefault(tid, set()).update(mids)
        if etype in _TERMINAL_TURN_EVENTS:
            turn_terminal.add(tid)
            if mids:
                turn_completed_mids.setdefault(tid, set()).update(mids)
                # Recover turn_id for legacy assistant messages that lacked turn_id on disk.
                if mids & retained_mids:
                    retained_asst_turns.add(tid)
                    retained_turns.add(tid)
        cids = _event_call_ids(ev)
        if cids:
            turn_call_ids.setdefault(tid, set()).update(cids)
        pid = _event_permission_id(ev)
        if pid:
            turn_perm_ids.setdefault(tid, set()).add(pid)
        qids = _event_question_ids(ev)
        if qids:
            turn_question_ids.setdefault(tid, set()).update(qids)
        # Late evidence belongs to the old turn, but must not stretch its time
        # window over unrelated, unturned mail accepted after the clear.
        if tid in cleared_turns and i not in cleared_indices:
            continue
        ts = _event_ts(ev)
        if ts is not None:
            bounds = turn_ts_bounds.get(tid)
            if bounds is None:
                turn_ts_bounds[tid] = [ts, ts]
            else:
                if ts < bounds[0]:
                    bounds[0] = ts
                if ts > bounds[1]:
                    bounds[1] = ts

    live_turns = _live_turn_ids(app, sid, session, messages)

    active_turns: set[str] = set()
    discarded_turns: set[str] = set(excluded.turn_ids) if excluded else set()

    for tid in all_event_turns:
        completed_mids = turn_completed_mids.get(tid, set())
        t_cids = turn_call_ids.get(tid, set())

        if tid in retained_asst_turns or tid in live_turns:
            active_turns.add(tid)
            continue

        if t_cids & retained_call_ids:
            active_turns.add(tid)
            continue

        if tid in explicit_deleted_tids or tid in explicit_deleted_asst_tids:
            discarded_turns.add(tid)
            continue

        # Pre-/clear turns removed from the message ledger are cleared, not rolled back,
        # unless explicitly named in a rollback record.
        if not for_export and tid in preserved_cleared_turns:
            if (turn_all_mids.get(tid, set()) & explicit_deleted_mids) or (
                t_cids & explicit_deleted_cids
            ):
                discarded_turns.add(tid)
            else:
                active_turns.add(tid)
            continue

        # Completed turn whose produced assistant message is no longer in the active ledger
        # (catches both mid-history rewinds with no rollback markers and assistant-only undos).
        if completed_mids and not (completed_mids & retained_mids):
            discarded_turns.add(tid)
            continue

        if tid in retained_user_turns:
            # User prompt kept without assistant reply: active unless rollback removed its calls.
            if has_rollback_meta and t_cids and not (t_cids & retained_call_ids):
                discarded_turns.add(tid)
            else:
                active_turns.add(tid)
            continue

        # Authoritative mail-admission / input-commit linkage for historical external turns
        # where segment events carried segment.turn_id while messages carried msg_user_*.
        linked_mids = admitted_turn_mids.get(tid)
        if linked_mids:
            if (linked_mids & retained_asst_turns) or (linked_mids & live_turns):
                active_turns.add(tid)
                retained_turns.add(tid)
                continue
            if (
                (linked_mids & retained_user_turns)
                and not (linked_mids & explicit_deleted_asst_tids)
                and not (linked_mids & explicit_deleted_tids)
            ):
                if has_rollback_meta and t_cids and not (t_cids & retained_call_ids):
                    discarded_turns.add(tid)
                else:
                    active_turns.add(tid)
                    retained_turns.add(tid)
                continue

        # Turn ID does not belong to any retained message.
        if messages:
            if not has_legacy_unturned or has_rollback_meta or tid in turn_terminal:
                discarded_turns.add(tid)
            else:
                active_turns.add(tid)
        elif has_rollback_meta or tid in turn_terminal:
            discarded_turns.add(tid)
        else:
            active_turns.add(tid)

    # Expand retained/discarded ID sets from classified turns.
    if cleared:
        cleared_calls, cleared_artifact_ids = _cleared_artifacts(
            app, sid, session, cutoff, cleared_turns & discarded_turns
        )
        explicit_deleted_cids.update(cleared_calls - retained_call_ids)
    discarded_mids = set(explicit_deleted_mids)
    discarded_cids = set(explicit_deleted_cids)
    active_cids = set(retained_call_ids)
    active_pids: set[str] = set()
    discarded_pids: set[str] = set()
    active_sigs: set[tuple[str, str]] = set()
    discarded_sigs: set[tuple[str, str]] = set()
    active_qids: set[str] = _extract_message_question_ids(messages)
    discarded_qids: set[str] = set()

    for tid in discarded_turns:
        discarded_mids.update(turn_all_mids.get(tid, set()) - retained_mids)
        discarded_cids.update(turn_call_ids.get(tid, set()) - retained_call_ids)
        discarded_pids.update(turn_perm_ids.get(tid, set()))
        discarded_qids.update(turn_question_ids.get(tid, set()))

    for tid in active_turns:
        completed_mids = turn_completed_mids.get(tid, set())
        active_qids.update(turn_question_ids.get(tid, set()))
        if not for_export and tid in preserved_cleared_turns:
            active_cids.update(turn_call_ids.get(tid, set()) - explicit_deleted_cids)
            active_pids.update(turn_perm_ids.get(tid, set()))
            continue
        discarded_attempt_mids = completed_mids - retained_mids
        discarded_mids.update(discarded_attempt_mids)
        if discarded_attempt_mids and (completed_mids & retained_mids):
            # Retried turn sharing a turn_id: only calls attached to retained messages survive.
            for cid in turn_call_ids.get(tid, set()):
                if cid in retained_call_ids and cid not in explicit_deleted_cids:
                    active_cids.add(cid)
                else:
                    discarded_cids.add(cid)
        else:
            active_cids.update(turn_call_ids.get(tid, set()) - explicit_deleted_cids)
            active_pids.update(turn_perm_ids.get(tid, set()))

    discarded_pids -= active_pids
    discarded_qids -= active_qids

    has_discarded = bool(
        cleared or has_rollback_meta or discarded_turns or discarded_mids or discarded_cids
    )
    history = getattr(getattr(app, "state", None), "task_history", None)
    sessions = _sessions_registry(app)
    resolving_sids = _RESOLVING_ROLLBACK_SIDS.get() | {sid}
    has_external_discarded_mail = False
    if not has_discarded and history is not None and sessions is not None:
        token = _RESOLVING_ROLLBACK_SIDS.set(resolving_sids)
        try:
            fast_filter = TaskRollbackFilter(app, history)
            legacy_wait_candidates: dict[str, set[str]] = {}
            for ev in raw_events:
                etype = str(ev.get("event_type") or "")
                raw_payload = ev.get("payload")
                if not isinstance(raw_payload, Mapping):
                    continue
                if etype in _MAIL_EVENTS:
                    rec = raw_payload.get("record")
                    rec_map: Mapping[str, Any] = rec if isinstance(rec, Mapping) else raw_payload
                    if fast_filter.is_mail_record_discarded(rec_map):
                        has_external_discarded_mail = True
                        break
                elif etype == "task.observed":
                    obs_id = str(raw_payload.get("observation_id") or "")
                    obs_handle = str(raw_payload.get("handle") or "")
                    raw_rec = raw_payload.get("record")
                    obs_rec: Mapping[str, Any] = (
                        raw_rec if isinstance(raw_rec, Mapping) else raw_payload
                    )
                    if not obs_handle:
                        obs_handle = str(obs_rec.get("handle") or "")
                    obs_owner = obs_rec.get("owner")
                    obs_parent = (
                        str(obs_owner.get("parent_handle") or "")
                        if isinstance(obs_owner, Mapping)
                        else ""
                    )
                    if (
                        (obs_handle and fast_filter.is_handle_discarded(obs_handle))
                        or (obs_parent and fast_filter.is_handle_discarded(obs_parent))
                        or any(
                            fast_filter.is_handle_discarded(wh)
                            for wh in waiting_observation_handles(obs_id)
                        )
                    ):
                        has_external_discarded_mail = True
                        break
                    prog = obs_rec.get("progress")
                    prog_msg = str(prog.get("message") or "") if isinstance(prog, Mapping) else ""
                    if (
                        obs_handle
                        and is_waiting_progress_message(prog_msg)
                        and is_legacy_wait_observation_id(obs_id)
                    ):
                        legacy_wait_candidates.setdefault(obs_handle, set()).add(prog_msg)
            if not has_external_discarded_mail and legacy_wait_candidates:
                fast_legacy_index = _build_legacy_wait_index(
                    history,
                    fast_filter,
                    legacy_wait_candidates,
                )
                if fast_legacy_index:
                    has_external_discarded_mail = True
        finally:
            _RESOLVING_ROLLBACK_SIDS.reset(token)

    if not has_discarded and not has_external_discarded_mail:
        return ActiveBranchScope(
            session_id=sid,
            has_discarded_history=False,
            retained_message_ids=frozenset(retained_mids),
            retained_turn_ids=frozenset(retained_turns | active_turns),
            retained_call_ids=frozenset(active_cids),
            discarded_message_ids=frozenset(),
            discarded_turn_ids=frozenset(),
            discarded_call_ids=frozenset(),
            active_permission_ids=frozenset(active_pids),
            discarded_permission_ids=frozenset(),
            active_call_signatures=frozenset(),
            discarded_call_signatures=frozenset(),
            active_turn_windows=(),
            discarded_turn_windows=(),
            active_events=tuple(raw_events),
            discarded_events=(),
            ambiguous_issues=(),
            active_question_ids=frozenset(active_qids),
            discarded_question_ids=frozenset(),
            discarded_task_handles=frozenset(),
        )

    active_windows = tuple(
        (bounds[0], bounds[1]) for tid, bounds in turn_ts_bounds.items() if tid in active_turns
    )
    discarded_windows = tuple(
        (bounds[0], bounds[1]) for tid, bounds in turn_ts_bounds.items() if tid in discarded_turns
    )

    discarded_invocations = discarded_mids | discarded_turns | discarded_cids
    retained_invocations = retained_mids | retained_turns | active_turns | active_cids

    # Identify discarded task handles (e.g. Session tasks with wake_trigger/description or
    # Question/Subagent tasks tied to deleted user messages, turns, or tool calls).
    discarded_task_handles: set[str] = set()
    observed_task_parents: list[tuple[str, str]] = []

    for ev in raw_events:
        if str(ev.get("event_type") or "") != "task.observed":
            continue
        payload = ev.get("payload")
        if not isinstance(payload, Mapping):
            continue
        record = payload.get("record")
        if not isinstance(record, Mapping):
            continue
        handle = str(record.get("handle") or "")
        owner = record.get("owner")
        parent_handle = str(owner.get("parent_handle") or "") if isinstance(owner, Mapping) else ""
        if handle and parent_handle:
            observed_task_parents.append((handle, parent_handle))
        inv = str(record.get("invocation_id") or "")
        ptid = str(record.get("parent_turn_id") or "")
        obs_id = str(payload.get("observation_id") or "")
        is_followup_discarded = (
            obs_id.startswith("followup:") and obs_id.removeprefix("followup:") in discarded_cids
        )
        ev_tid = str(ev.get("turn_id") or "")
        ev_ts = _event_ts(ev)
        in_discarded_only = (
            not ev_tid
            and _in_windows(ev_ts, discarded_windows)
            and not _in_windows(ev_ts, active_windows)
        )
        is_retained_task = bool(inv and inv in retained_invocations) or bool(
            ptid and ptid in (retained_turns | active_turns | retained_mids)
        )
        is_question = str(record.get("kind") or "") == "Question"
        if not is_retained_task and (
            (inv and inv in discarded_invocations)
            or (ptid and ptid in (discarded_turns | discarded_mids))
            or is_followup_discarded
            or (ev_tid and ev_tid in discarded_turns)
            or (is_question and (handle in discarded_qids or (not inv and in_discarded_only)))
        ):
            if handle:
                discarded_task_handles.add(handle)
                if is_question:
                    discarded_qids.add(handle)

    if history is not None:
        from clio_agent.errors import ClioError  # noqa: PLC0415

        session_handles_fn = getattr(history, "session_handles", None)
        found_handles: Any = ()
        if callable(session_handles_fn):
            try:
                found_handles = session_handles_fn(sid)
            except (ClioError, OSError, ValueError):
                found_handles = ()
        if isinstance(found_handles, (set, frozenset, list, tuple)):
            for handle in found_handles:
                if not isinstance(handle, str) or not handle:
                    continue
                task = history.task_snapshot(handle)
                if task is None:
                    continue
                parent_handle = str(getattr(task.owner, "parent_handle", "") or "")
                if parent_handle:
                    observed_task_parents.append((handle, parent_handle))
                inv = str(getattr(task, "invocation_id", "") or "")
                src_mid = ""
                q_detail_id = ""
                if task.kind == "Question" and task.details is not None:
                    try:
                        raw_details = history.read_content(task.details)
                    except (ClioError, KeyError, OSError, ValueError):
                        raw_details = None
                    if isinstance(raw_details, Mapping):
                        meta = raw_details.get("metadata")
                        if isinstance(meta, Mapping):
                            if not inv and isinstance(meta.get("invocation_id"), str):
                                inv = meta["invocation_id"]
                            if isinstance(meta.get("source_user_message_id"), str):
                                src_mid = meta["source_user_message_id"]
                        if isinstance(raw_details.get("question_id"), str):
                            q_detail_id = raw_details["question_id"]
                if (inv and inv in discarded_invocations) or (
                    src_mid and src_mid in discarded_mids
                ):
                    discarded_task_handles.add(handle)
                    if task.kind == "Question":
                        discarded_qids.add(handle)
                        if q_detail_id:
                            discarded_qids.add(q_detail_id)
                elif task.kind == "Question" and (
                    (inv and inv in retained_invocations) or (src_mid and src_mid in retained_mids)
                ):
                    active_qids.add(handle)
                    if q_detail_id:
                        active_qids.add(q_detail_id)

    # Propagate discarded status to child task handles whose parent task handle was discarded.
    propagating = True
    while propagating:
        propagating = False
        for handle, parent_handle in observed_task_parents:
            if parent_handle in discarded_task_handles and handle not in discarded_task_handles:
                discarded_task_handles.add(handle)
                propagating = True

    # Recover discarded message IDs carried by mail events admitted into discarded turns/tasks
    # (including child-owned tasks/questions rewound on this session or on a retained child).
    overlay = _ActiveResolutionOverlay(
        session_id=sid,
        discarded_handles=discarded_task_handles,
        discarded_invocations=discarded_invocations,
        discarded_call_ids=discarded_cids,
        discarded_turn_ids=discarded_turns,
    )
    rollback_filter = TaskRollbackFilter(app, history, active_overlay=overlay)
    retained_result_ids: set[str] = set()
    token = _RESOLVING_ROLLBACK_SIDS.set(resolving_sids)
    try:
        for ev in raw_events:
            etype = str(ev.get("event_type") or "")
            if etype not in _MAIL_EVENTS:
                continue
            raw_payload = ev.get("payload")
            m_payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}
            rec = m_payload.get("record")
            rec_map = rec if isinstance(rec, Mapping) else m_payload
            rec_id = str(rec_map.get("id") or "")
            if not rec_id or rec_id in retained_mids:
                continue
            handle = str(rec_map.get("handle") or "")
            episode = rec_map.get("episode")
            waiting_h = waiting_question_handle(
                str(rec_map.get("kind") or ""),
                episode if isinstance(episode, str) else None,
            )
            if handle and rollback_filter.is_handle_discarded(handle):
                discarded_task_handles.add(handle)
            elif handle and history is not None and rec_map.get("kind") == "task_result":
                turn = outcome_turn(handle, rec_id)
                origin = _child_result_origin(
                    history,
                    rollback_filter,
                    sid,
                    handle,
                    turn,
                    retained_invocations,
                    discarded_invocations,
                )
                if origin in discarded_invocations:
                    if turn == 1:
                        discarded_task_handles.add(handle)
                    else:
                        discarded_mids.add(rec_id)
                elif origin in retained_invocations:
                    retained_result_ids.add(rec_id)
            if waiting_h and rollback_filter.is_handle_discarded(waiting_h):
                discarded_task_handles.add(waiting_h)
            admission = rec_map.get("admission")
            adm_tid = str(admission.get("turn_id") or "") if isinstance(admission, Mapping) else ""
            if (
                (adm_tid and adm_tid in discarded_turns)
                or (handle and handle in discarded_task_handles)
                or (waiting_h and waiting_h in discarded_task_handles)
                or rollback_filter.is_mail_record_discarded(rec_map)
            ):
                discarded_mids.add(rec_id)
    finally:
        _RESOLVING_ROLLBACK_SIDS.reset(token)

    discarded_qids -= active_qids

    # Gather canonical tool signatures from turned events so unturned permissions can be matched.
    for ev in raw_events:
        tid = str(ev.get("turn_id") or "")
        sig = _event_tool_signature(ev)
        if sig is None:
            continue
        if tid in discarded_turns:
            discarded_sigs.add(sig)
        elif tid in active_turns:
            active_sigs.add(sig)

    # Also map live app.state.permissions rows for sid so permission.resolved events with
    # turn_id == "" inherit the permission row's call_id/turn_id attribution.
    raw_perms = getattr(getattr(app, "state", None), "permissions", None)
    if isinstance(raw_perms, Mapping):
        for perm in raw_perms.values():
            if not isinstance(perm, Mapping) or str(perm.get("session_id") or "") != sid:
                continue
            pid = str(perm.get("id") or "")
            if not pid or pid in active_pids or pid in discarded_pids:
                continue
            verdict = _classify_permission_mapping(
                perm,
                active_turns=active_turns | retained_turns,
                discarded_turns=discarded_turns,
                active_call_ids=active_cids,
                discarded_call_ids=discarded_cids,
                active_sigs=active_sigs,
                discarded_sigs=discarded_sigs,
                active_windows=active_windows,
                discarded_windows=discarded_windows,
            )
            if verdict == "active":
                active_pids.add(pid)
            elif verdict == "discarded":
                discarded_pids.add(pid)

    # Pre-link un-turned permission.requested / permission.resolved pairs by permission_id
    # when either event falls unambiguously inside a retained or discarded turn window.
    for ev in raw_events:
        etype = str(ev.get("event_type") or "")
        if etype not in _PERMISSION_EVENTS or ev.get("turn_id"):
            continue
        pid = _event_permission_id(ev)
        if not pid or pid in active_pids or pid in discarded_pids:
            continue
        if _is_rollback_action_permission_event(ev):
            discarded_pids.add(pid)
            continue
        mids = _event_message_ids(ev)
        cids = _event_call_ids(ev)
        if (mids and mids <= discarded_mids) or (cids and cids <= discarded_cids):
            discarded_pids.add(pid)
            continue
        if (mids and mids & retained_mids) or (cids and cids & active_cids):
            active_pids.add(pid)
            continue
        raw_payload = ev.get("payload")
        payload = raw_payload if isinstance(raw_payload, Mapping) else {}
        ev_ts = _event_ts(ev) or _parse_iso_ts(payload.get("resolved_at"))
        in_active = _in_windows(ev_ts, active_windows)
        in_discarded = _in_windows(ev_ts, discarded_windows)
        if in_discarded and not in_active:
            discarded_pids.add(pid)
        elif in_active and not in_discarded:
            active_pids.add(pid)

    from clio_agent.gact.assignment_wakes import without_discarded_wakes  # noqa: PLC0415
    from clio_agent.gact.science_log.active_branch import (  # noqa: PLC0415
        discarded_science_entry_ids,
    )

    raw_events = without_discarded_wakes(raw_events, discarded_mids)
    discarded_entries = discarded_science_entry_ids(
        sid, raw_events, discarded_calls=discarded_cids, retained_calls=active_cids
    )

    # Filter semantic events into active vs discarded; surface genuinely ambiguous un-turned events.
    kept_events: list[dict[str, Any]] = []
    dropped_events: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    observed_target_messages: dict[str, set[str]] = {}
    for ev in raw_events:
        if str(ev.get("event_type") or "") != "task.observed":
            continue
        raw_payload = ev.get("payload")
        if not isinstance(raw_payload, Mapping):
            continue
        rec = raw_payload.get("record")
        rec_map = rec if isinstance(rec, Mapping) else raw_payload
        obs_h = str(raw_payload.get("handle") or rec_map.get("handle") or "")
        if not obs_h or obs_h in discarded_task_handles:
            continue
        obs_id = str(raw_payload.get("observation_id") or "")
        prog = rec_map.get("progress")
        prog_msg = str(prog.get("message") or "") if isinstance(prog, Mapping) else ""
        if is_waiting_progress_message(prog_msg) and is_legacy_wait_observation_id(obs_id):
            observed_target_messages.setdefault(obs_h, set()).add(prog_msg)
    token = _RESOLVING_ROLLBACK_SIDS.set(resolving_sids)
    try:
        legacy_wait_index = _build_legacy_wait_index(
            history, rollback_filter, observed_target_messages
        )
    finally:
        _RESOLVING_ROLLBACK_SIDS.reset(token)
    obs_prev_state: dict[str, tuple[bool, Mapping[str, Any] | None]] = {}
    committed_inputs: dict[str, tuple[str, set[str], str]] = {}
    for ev in raw_events:
        if str(ev.get("event_type") or "") != "session.input.committed":
            continue
        raw_payload = ev.get("payload")
        if not isinstance(raw_payload, Mapping):
            continue
        rec = raw_payload.get("record")
        rec_map = rec if isinstance(rec, Mapping) else raw_payload
        rec_id = str(rec_map.get("id") or "")
        if not rec_id:
            continue
        raw_notifs = rec_map.get("notification_ids")
        c_notifs = (
            {str(x) for x in raw_notifs if isinstance(x, str) and x}
            if isinstance(raw_notifs, (list, tuple, set, frozenset))
            else set()
        )
        committed_inputs[rec_id] = (
            str(rec_map.get("turn_id") or ""),
            c_notifs,
            str(rec_map.get("assignment_id") or ""),
        )

    for index, ev in enumerate(raw_events):
        etype = str(ev.get("event_type") or "")
        if etype == ROLLBACK_EVENT_TYPE:
            continue
        if index in cleared_indices:
            dropped_events.append(ev)
            continue
        tid = str(ev.get("turn_id") or "")
        mids = _event_message_ids(ev)
        cids = _event_call_ids(ev)
        pid = _event_permission_id(ev)

        if discarded_entries and etype == "science.entry" and _entry_id(ev) in discarded_entries:
            dropped_events.append(ev)
            continue

        if etype == "task.observed":
            raw_payload = ev.get("payload")
            t_payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}
            record = t_payload.get("record")
            record_map: Mapping[str, Any] = record if isinstance(record, Mapping) else {}
            handle = str(record_map.get("handle") or "")
            observed_turn = record_map.get("turn")
            if (
                excluded
                and isinstance(observed_turn, int)
                and (handle, observed_turn) in excluded.turns
            ):
                dropped_events.append(ev)
                continue
            owner = record_map.get("owner")
            parent_handle = (
                str(owner.get("parent_handle") or "") if isinstance(owner, Mapping) else ""
            )
            inv = str(record_map.get("invocation_id") or "")
            ptid = str(record_map.get("parent_turn_id") or "")
            obs_id = str(t_payload.get("observation_id") or "")
            waiting_handles = waiting_observation_handles(obs_id)
            token = _RESOLVING_ROLLBACK_SIDS.set(resolving_sids)
            try:
                waiting_obs_discarded = any(
                    wh in discarded_task_handles
                    or wh in discarded_qids
                    or rollback_filter.is_handle_discarded(wh)
                    for wh in waiting_handles
                )
                handle_discarded = bool(
                    handle
                    and (
                        handle in discarded_task_handles
                        or rollback_filter.is_handle_discarded(handle)
                    )
                )
                parent_discarded = bool(
                    parent_handle
                    and (
                        parent_handle in discarded_task_handles
                        or rollback_filter.is_handle_discarded(parent_handle)
                    )
                )
            finally:
                _RESOLVING_ROLLBACK_SIDS.reset(token)
            if handle_discarded and handle:
                discarded_task_handles.add(handle)
            if parent_discarded and parent_handle:
                discarded_task_handles.add(parent_handle)
            prog = record_map.get("progress")
            progress_msg = str(prog.get("message") or "") if isinstance(prog, Mapping) else ""
            prev_was_dropped_wait, prev_record = obs_prev_state.get(handle, (False, None))
            legacy_wait_discarded = False
            if (
                not handle_discarded
                and not parent_discarded
                and not waiting_obs_discarded
                and handle
                and handle in legacy_wait_index
            ):
                legacy_wait_discarded = _is_legacy_wait_observation_discarded(
                    ev,
                    record_map,
                    target_handle=handle,
                    waiting_handles=waiting_handles,
                    progress_msg=progress_msg,
                    prev_obs_was_dropped_wait=prev_was_dropped_wait,
                    prev_record=prev_record,
                    legacy_index=legacy_wait_index,
                )
            if (
                handle_discarded
                or parent_discarded
                or (inv and inv in discarded_invocations)
                or (ptid and ptid in (discarded_turns | discarded_mids))
                or (
                    obs_id.startswith("followup:")
                    and obs_id.removeprefix("followup:") in discarded_cids
                )
                or waiting_obs_discarded
                or legacy_wait_discarded
            ):
                if handle:
                    dropped_wait = bool(
                        (waiting_obs_discarded or legacy_wait_discarded) and progress_msg
                    )
                    obs_prev_state[handle] = (dropped_wait, record_map)
                dropped_events.append(ev)
                continue
            if handle:
                obs_prev_state[handle] = (False, record_map)

        if etype in _MAIL_EVENTS or etype in _INPUT_EVENTS:
            raw_payload = ev.get("payload")
            m_payload = raw_payload if isinstance(raw_payload, Mapping) else {}
            rec = m_payload.get("record")
            rec_map = rec if isinstance(rec, Mapping) else m_payload
            if etype in _MAIL_EVENTS:
                rec_id = str(rec_map.get("id") or "")
                handle = str(rec_map.get("handle") or "")
                admission = rec_map.get("admission")
                adm_tid = (
                    str(admission.get("turn_id") or "") if isinstance(admission, Mapping) else ""
                )
                if (
                    (rec_id and rec_id in discarded_mids)
                    or (adm_tid and adm_tid in discarded_turns)
                    or (handle and handle in discarded_task_handles)
                ):
                    dropped_events.append(ev)
                    continue
                if (
                    (not tid and rec_id in retained_result_ids)
                    or (rec_id and rec_id in retained_mids)
                    or (adm_tid and adm_tid in active_turns)
                ):
                    kept_events.append(ev)
                    continue
            else:
                rec_tid = str(rec_map.get("turn_id") or "")
                rec_id = str(rec_map.get("id") or "")
                raw_notifs = rec_map.get("notification_ids")
                notifs = (
                    {str(x) for x in raw_notifs if isinstance(x, str) and x}
                    if isinstance(raw_notifs, (list, tuple, set, frozenset))
                    else set()
                )
                rec_assignment_id = str(rec_map.get("assignment_id") or "")
                if not rec_tid and rec_id:
                    # A prepared input names a receipt, not the turn that admitted it.
                    receipt = history.recipient_input(sid, rec_id) if history is not None else None
                    if receipt is not None:
                        rec_tid = str(getattr(receipt, "turn_id", "") or "")
                        if not notifs:
                            r_notifs = getattr(receipt, "notification_ids", None)
                            if isinstance(r_notifs, (list, tuple, set, frozenset)):
                                notifs = {str(x) for x in r_notifs if isinstance(x, str) and x}
                        if not rec_assignment_id:
                            rec_assignment_id = str(getattr(receipt, "assignment_id", "") or "")
                    if not rec_tid and rec_id in committed_inputs:
                        rec_tid, c_notifs, c_asgn = committed_inputs[rec_id]
                        if not notifs:
                            notifs = set(c_notifs)
                        if not rec_assignment_id:
                            rec_assignment_id = c_asgn
                    if excluded and not rec_tid:
                        dropped_events.append(ev)
                        issues.append(
                            {
                                "reason": "ambiguous_rolled_back_event",
                                "event_id": str(ev.get("event_id") or ""),
                                "event_type": etype,
                                "detail": "No input receipt identifies the turn after rollback.",
                            }
                        )
                        continue
                if (
                    (rec_tid and rec_tid in discarded_turns)
                    or (notifs and notifs <= discarded_mids)
                    or (rec_assignment_id and rec_assignment_id in discarded_task_handles)
                ):
                    dropped_events.append(ev)
                    continue
                if (rec_tid and rec_tid in active_turns) or (notifs and notifs & retained_mids):
                    kept_events.append(ev)
                    continue

        if tid:
            if tid in discarded_turns:
                dropped_events.append(ev)
                continue
            if (mids and mids <= discarded_mids) or (cids and cids <= discarded_cids):
                dropped_events.append(ev)
                continue
            kept_events.append(ev)
            continue

        # Un-turned semantic event (turn_id == "").
        if (mids and mids <= discarded_mids) or (cids and cids <= discarded_cids):
            dropped_events.append(ev)
            continue
        if (mids and mids & retained_mids) or (cids and cids & active_cids):
            active_qids.update(_event_question_ids(ev) - discarded_qids)
            kept_events.append(ev)
            continue

        if etype in _PERMISSION_EVENTS:
            if _is_rollback_action_permission_event(ev):
                if pid:
                    discarded_pids.add(pid)
                dropped_events.append(ev)
                continue
            if pid and pid in discarded_pids:
                dropped_events.append(ev)
                continue
            if pid and pid in active_pids:
                kept_events.append(ev)
                continue
            raw_payload = ev.get("payload")
            payload = raw_payload if isinstance(raw_payload, Mapping) else {}
            ev_ts = _event_ts(ev) or _parse_iso_ts(payload.get("resolved_at"))
            in_active = _in_windows(ev_ts, active_windows)
            in_discarded = _in_windows(ev_ts, discarded_windows)
            if in_discarded and not in_active:
                if pid:
                    discarded_pids.add(pid)
                dropped_events.append(ev)
                continue
            if in_active and not in_discarded:
                if pid:
                    active_pids.add(pid)
                kept_events.append(ev)
                continue
            dropped_events.append(ev)
            issues.append(
                {
                    "reason": "ambiguous_rolled_back_event",
                    "event_id": str(ev.get("event_id") or ""),
                    "event_type": etype,
                    "permission_id": pid,
                    "detail": (
                        "Excluded historical permission event on a rewound session because it "
                        "lacks turn/call attribution and falls outside an unambiguous turn window."
                    ),
                }
            )
            continue

        ev_ts = _event_ts(ev)
        in_active = _in_windows(ev_ts, active_windows)
        in_discarded = _in_windows(ev_ts, discarded_windows)
        if in_discarded and not in_active:
            dropped_events.append(ev)
            continue
        if in_active and not in_discarded:
            active_qids.update(_event_question_ids(ev) - discarded_qids)
        kept_events.append(ev)

    if cleared and kept_events:
        from clio_agent.gact.session_export_clear_lm import (  # noqa: PLC0415
            project_post_clear_lm_events,
        )

        kept_events, clear_lm_issues = project_post_clear_lm_events(
            raw_events=raw_events,
            kept_events=kept_events,
            cleared_indices=cleared_indices,
            retained_messages=messages,
            discarded_call_ids=discarded_cids,
        )
        issues.extend(clear_lm_issues)

    return ActiveBranchScope(
        session_id=sid,
        has_discarded_history=bool(
            has_discarded or dropped_events or discarded_mids or discarded_task_handles
        ),
        retained_message_ids=frozenset(retained_mids),
        retained_turn_ids=frozenset(retained_turns | active_turns),
        retained_call_ids=frozenset(active_cids),
        discarded_message_ids=frozenset(discarded_mids),
        discarded_turn_ids=frozenset(discarded_turns),
        discarded_call_ids=frozenset(discarded_cids),
        active_permission_ids=frozenset(active_pids),
        discarded_permission_ids=frozenset(discarded_pids),
        active_call_signatures=frozenset(active_sigs),
        discarded_call_signatures=frozenset(discarded_sigs),
        active_turn_windows=active_windows,
        discarded_turn_windows=discarded_windows,
        active_events=tuple(kept_events),
        discarded_events=tuple(dropped_events),
        ambiguous_issues=tuple(issues),
        active_question_ids=frozenset(active_qids),
        discarded_question_ids=frozenset(discarded_qids),
        discarded_task_handles=frozenset(discarded_task_handles),
        cleared_artifact_ids=cleared_artifact_ids,
        clear_cutoff=cutoff,
        discarded_visual_parts=frozenset(deleted_visual_parts),
        # Only supplement input attribution where events have expired. Recovery
        # restores assistant rows without erasing the rollback audit; a retained
        # prompt alone, however, does not undo an assistant-only deletion.
        unobserved_discarded_turn_ids=frozenset(
            (explicit_deleted_tids | explicit_deleted_asst_tids)
            - all_event_turns
            - retained_asst_turns
            - live_turns
        ),
    )


def _is_rollback_action_permission(perm: Mapping[str, Any]) -> bool:
    """Return True for direct GACT rollback/delete guard audit rows outside any turn."""
    if perm.get("turn_id"):
        return False
    tool_call = perm.get("tool_call")
    tool_call = tool_call if isinstance(tool_call, Mapping) else {}
    if tool_call.get("call_id") or perm.get("call_id"):
        return False
    tool_name = str(tool_call.get("tool_name") or perm.get("tool_name") or "")
    if tool_name not in _ROLLBACK_ACTION_TOOLS:
        return False
    status = str(perm.get("decision_status") or perm.get("status") or "")
    return status != "pending"


def _is_rollback_action_permission_event(ev: Mapping[str, Any]) -> bool:
    """Return True for permission.resolved audit events from direct rollback/delete guards."""
    if str(ev.get("event_type") or "") != "permission.resolved" or ev.get("turn_id"):
        return False
    raw_payload = ev.get("payload")
    payload = raw_payload if isinstance(raw_payload, Mapping) else {}
    if payload.get("call_id"):
        return False
    return (
        str(payload.get("tool_name") or "") in _ROLLBACK_ACTION_TOOLS
        and str(payload.get("decision_status") or "") in _DIRECT_GUARD_STATUSES
    )


def _classify_permission_mapping(
    perm: Mapping[str, Any],
    *,
    active_turns: Collection[str],
    discarded_turns: Collection[str],
    active_call_ids: Collection[str],
    discarded_call_ids: Collection[str],
    active_sigs: Collection[tuple[str, str]],
    discarded_sigs: Collection[tuple[str, str]],
    active_windows: Sequence[tuple[float, float]],
    discarded_windows: Sequence[tuple[float, float]],
) -> str:
    """Return ``'active'``, ``'discarded'``, or ``'ambiguous'`` for one permission dict."""
    if _is_rollback_action_permission(perm):
        return "discarded"

    turn_id = str(perm.get("turn_id") or "")
    if turn_id:
        if turn_id in discarded_turns:
            return "discarded"
        if turn_id in active_turns:
            return "active"

    tool_call = perm.get("tool_call")
    tool_call = tool_call if isinstance(tool_call, Mapping) else {}
    call_id = str(tool_call.get("call_id") or perm.get("call_id") or "")
    if call_id:
        if call_id in discarded_call_ids:
            return "discarded"
        if call_id in active_call_ids:
            return "active"

    tool_name = str(tool_call.get("tool_name") or "")
    if tool_name and "input" in tool_call:
        sig = (tool_name, _canonical_input_key(tool_call.get("input")))
        in_discarded_sig = sig in discarded_sigs
        in_active_sig = sig in active_sigs
        if in_discarded_sig and not in_active_sig:
            return "discarded"
        if in_active_sig and not in_discarded_sig:
            return "active"

    ts = _parse_iso_ts(perm.get("created_at")) or _parse_iso_ts(perm.get("resolved_at"))
    in_discarded_win = _in_windows(ts, discarded_windows)
    in_active_win = _in_windows(ts, active_windows)
    if in_discarded_win and not in_active_win:
        return "discarded"
    if in_active_win and not in_discarded_win:
        return "active"

    return "ambiguous"


def _classify_interaction_row(
    scope: ActiveBranchScope,
    row: Mapping[str, Any],
    *,
    preserve_live_pending: bool = False,
) -> str:
    """Classify a serialized or ``PendingInteraction``-shaped dict as active/discarded/ambiguous."""
    kind = str(row.get("kind") or "")
    iid = str(row.get("id") or "")
    status = str(row.get("status") or "")
    payload = row.get("payload")
    payload = payload if isinstance(payload, Mapping) else {}

    if kind == "a2ui":
        if scope.export_surfaces is not None:
            if row.get("owner_session_id") and row["owner_session_id"] != scope.session_id:
                return "active"
            source = row.get("source")
            if isinstance(source, Mapping) and (surface_id := source.get("surface_id")):
                surface = scope.export_surfaces.get(str(surface_id))
                if surface is None or surface.get("state") == "deleted":
                    return "discarded"
                invocation = str(source.get("invocation_id") or "")
                if invocation and invocation != (
                    surface.get("run_id") or surface.get("message_id")
                ):
                    return "discarded"
                revision = payload.get("revision")
                if revision is not None and revision != surface.get("revision"):
                    return "discarded"
                last = payload.get("last_action")
                if isinstance(last, Mapping):
                    from clio_agent.gact.a2ui_actions.record import last_action_wire

                    actions = surface.get("actions") or []
                    if not actions or last_action_wire(actions[-1]) != last:
                        return "discarded"
            if scope.discarded_visual_owner(payload):
                return "discarded"
        mid = str(payload.get("message_id") or "")
        tid = str(payload.get("turn_id") or "")
        if mid and mid in scope.discarded_message_ids:
            return "discarded"
        if tid and tid in scope.discarded_turn_ids:
            return "discarded"
        return "active"

    if kind == "connector_setup":
        source = row.get("source")
        source = source if isinstance(source, Mapping) else {}
        mid = str(payload.get("message_id") or "")
        tid = str(payload.get("turn_id") or "")
        cid = str(
            payload.get("call_id")
            or payload.get("invocation_id")
            or source.get("invocation_id")
            or ""
        )
        if (
            (mid and mid in scope.discarded_message_ids)
            or (tid and tid in scope.discarded_turn_ids)
            or (
                cid
                and cid
                in (
                    scope.discarded_call_ids
                    | scope.discarded_turn_ids
                    | scope.discarded_message_ids
                )
            )
        ):
            return "discarded"
        if not (mid or tid or cid):
            ts = _parse_iso_ts(row.get("created_at") or payload.get("created_at"))
            if _in_windows(ts, scope.discarded_turn_windows) and not _in_windows(
                ts, scope.active_turn_windows
            ):
                return "discarded"
        return "active"

    if kind == "permission":
        perm_ids = {
            v
            for v in (
                iid,
                iid.removeprefix("permission:"),
                payload.get("permission_id"),
                payload.get("id"),
            )
            if isinstance(v, str) and v
        }
        if perm_ids & scope.discarded_permission_ids:
            return "discarded"
        if perm_ids & scope.active_permission_ids:
            return "active"
        perm_map = dict(payload)
        if "created_at" not in perm_map and row.get("created_at"):
            perm_map["created_at"] = row["created_at"]
        if "status" not in perm_map and status:
            perm_map["status"] = status
        source = row.get("source")
        if isinstance(source, Mapping) and source.get("tool_name") and "tool_name" not in perm_map:
            perm_map["tool_name"] = source["tool_name"]
        verdict = _classify_permission_mapping(
            perm_map,
            active_turns=scope.retained_turn_ids,
            discarded_turns=scope.discarded_turn_ids,
            active_call_ids=scope.retained_call_ids,
            discarded_call_ids=scope.discarded_call_ids,
            active_sigs=scope.active_call_signatures,
            discarded_sigs=scope.discarded_call_signatures,
            active_windows=scope.active_turn_windows,
            discarded_windows=scope.discarded_turn_windows,
        )
        if verdict == "ambiguous" and preserve_live_pending and status == "pending":
            return "active"
        return verdict

    if kind == "question":
        source = row.get("source")
        source = source if isinstance(source, Mapping) else {}
        meta = payload.get("metadata")
        meta = meta if isinstance(meta, Mapping) else {}
        elicitation = meta.get("elicitation")
        elicitation = elicitation if isinstance(elicitation, Mapping) else {}

        tid = str(payload.get("turn_id") or meta.get("turn_id") or "")
        if tid:
            if tid in scope.discarded_turn_ids:
                return "discarded"
            if tid in scope.retained_turn_ids:
                return "active"

        inv_ids = {
            v
            for v in (
                payload.get("call_id"),
                source.get("invocation_id"),
                meta.get("invocation_id"),
                elicitation.get("invocation_id"),
            )
            if isinstance(v, str) and v
        }
        discarded_invocations = (
            scope.discarded_call_ids | scope.discarded_message_ids | scope.discarded_turn_ids
        )
        retained_invocations = (
            scope.retained_call_ids | scope.retained_message_ids | scope.retained_turn_ids
        )
        if inv_ids & discarded_invocations:
            return "discarded"
        if inv_ids & retained_invocations:
            return "active"

        src_mids = {
            v
            for v in (payload.get("message_id"), meta.get("source_user_message_id"))
            if isinstance(v, str) and v
        }
        if src_mids & scope.discarded_message_ids:
            return "discarded"
        if src_mids & scope.retained_message_ids:
            return "active"

        q_ids = {
            v
            for v in (
                row.get("task_id"),
                payload.get("task_handle"),
                payload.get("question_id"),
            )
            if isinstance(v, str) and v
        }
        if q_ids & (scope.discarded_question_ids | scope.discarded_task_handles):
            return "discarded"
        if q_ids & scope.active_question_ids:
            return "active"

        ts = _parse_iso_ts(row.get("created_at") or payload.get("created_at"))
        in_discarded_win = _in_windows(ts, scope.discarded_turn_windows)
        in_active_win = _in_windows(ts, scope.active_turn_windows)
        if in_discarded_win and not in_active_win:
            return "discarded"
        if in_active_win and not in_discarded_win:
            return "active"
        if preserve_live_pending and status == "pending":
            return "active"
        return "ambiguous"

    return "active"


def filter_session_interactions(
    scope: ActiveBranchScope,
    interactions: Sequence[dict[str, Any]],
    *,
    preserve_live_pending: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
    """Filter interactions to the active branch; return ``(kept, ambiguous_issues, excluded_ids)``."""
    if not scope.has_discarded_history:
        return list(interactions), [], set()
    kept: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    excluded_ids: set[str] = set()
    for row in interactions:
        verdict = _classify_interaction_row(scope, row, preserve_live_pending=preserve_live_pending)
        iid = str(row.get("id") or "")
        if verdict == "active":
            kept.append(row)
        elif verdict == "discarded":
            if iid:
                excluded_ids.add(iid)
        else:
            if iid:
                excluded_ids.add(iid)
            issues.append(
                {
                    "reason": "ambiguous_rolled_back_interaction",
                    "kind": str(row.get("kind") or ""),
                    "interaction_id": iid,
                    "detail": (
                        "Excluded historical interaction on a rewound session because it lacks "
                        "turn/call attribution and falls outside an unambiguous turn window."
                    ),
                }
            )
    return kept, issues, excluded_ids


def filter_pending_interaction_models(
    scope: ActiveBranchScope,
    rows: Sequence[Any],
    *,
    preserve_live_pending: bool = True,
) -> list[Any]:
    """Filter ``PendingInteraction`` models for live ``GET /v1/sessions/{sid}/interactions``."""
    if not scope.has_discarded_history:
        return list(rows)
    kept: list[Any] = []
    for row in rows:
        wire = row.model_dump() if hasattr(row, "model_dump") else dict(row)
        verdict = _classify_interaction_row(
            scope, wire, preserve_live_pending=preserve_live_pending
        )
        if verdict == "active":
            kept.append(row)
    return kept


_STRUCTURED_CHILD_ID_KEYS = frozenset(
    {"session_id", "child_session_id", "task_id", "handle", "assignment_id"}
)
_STRUCTURED_CHILD_ID_LIST_KEYS = frozenset({"tasks", "task_ids", "handles"})


def _collect_structured_child_ids(
    value: Any,
    out: set[str],
    *,
    parse_result_json: bool = False,
) -> None:
    """Collect exact structured task/session identifiers without scanning prose."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if key in _STRUCTURED_CHILD_ID_KEYS and isinstance(item, str) and item:
                out.add(item)
            elif key in _STRUCTURED_CHILD_ID_LIST_KEYS and isinstance(item, (list, tuple)):
                for entry in item:
                    if isinstance(entry, str) and entry:
                        out.add(entry)
                    elif isinstance(entry, (Mapping, list, tuple)):
                        _collect_structured_child_ids(entry, out)
            elif isinstance(item, (Mapping, list, tuple)):
                _collect_structured_child_ids(item, out, parse_result_json=parse_result_json)
            elif parse_result_json and key == "result" and isinstance(item, str):
                stripped = item.lstrip()
                if stripped.startswith(("{", "[")):
                    try:
                        parsed = json.loads(stripped)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, (Mapping, list)):
                        _collect_structured_child_ids(parsed, out)
    elif isinstance(value, (list, tuple)):
        for entry in value:
            if isinstance(entry, (Mapping, list, tuple)):
                _collect_structured_child_ids(entry, out, parse_result_json=parse_result_json)


def _events_structured_child_ids(events: Sequence[Mapping[str, Any]]) -> set[str]:
    found: set[str] = set()
    for ev in events:
        subject = ev.get("subject")
        if isinstance(subject, Mapping):
            _collect_structured_child_ids(subject, found)
        payload = ev.get("payload")
        if isinstance(payload, Mapping):
            _collect_structured_child_ids(payload, found, parse_result_json=True)
    return found


def _message_tool_structured_child_ids(messages: Sequence[Any]) -> set[str]:
    found: set[str] = set()
    for msg in messages:
        parts = _msg_field(msg, "parts") or ()
        for part in parts:
            ptype = _msg_field(part, "type")
            if ptype == "tool_call":
                _collect_structured_child_ids(_msg_field(part, "input"), found)
            elif ptype == "tool_result":
                result = _msg_field(part, "result")
                if isinstance(result, (Mapping, list, tuple)):
                    _collect_structured_child_ids(result, found)
                elif isinstance(result, str):
                    stripped = result.lstrip()
                    if stripped.startswith(("{", "[")):
                        try:
                            parsed = json.loads(stripped)
                        except ValueError:
                            parsed = None
                        if isinstance(parsed, (Mapping, list)):
                            _collect_structured_child_ids(parsed, found)
    return found


def _authoritative_child_links(
    app: Any,
    item: SessionDescendant,
) -> tuple[set[str], set[str], set[str]]:
    """Return ``(task_handles, parent_turn_ids, invocation_ids)`` for a delegated child."""
    from clio_agent.errors import ClioError  # noqa: PLC0415
    from clio_agent.gact.conversation_origin import saved_delegation_origin  # noqa: PLC0415

    task_handles: set[str] = {item.task_id} if item.task_id else set()
    parent_turn_ids: set[str] = set()
    invocation_ids: set[str] = set()

    history = getattr(getattr(app, "state", None), "task_history", None)
    if history is not None:
        candidate_handles = set(task_handles)
        session_handles = getattr(history, "session_handles", None)
        if callable(session_handles):
            try:
                found_handles = session_handles(item.session_id)
            except (ClioError, OSError, ValueError):
                found_handles = ()
            if isinstance(found_handles, (set, frozenset, list, tuple)):
                candidate_handles.update(h for h in found_handles if isinstance(h, str) and h)
        for handle in candidate_handles:
            task = history.task_snapshot(handle)
            if task is None or task.kind != "Subagent" or task.owner.session_id != item.session_id:
                continue
            if handle != item.task_id:
                parent_snap = (
                    history.task_snapshot(task.owner.parent_handle)
                    if task.owner.parent_handle
                    else None
                )
                if parent_snap is None or parent_snap.owner.session_id != item.parent_session_id:
                    continue
            task_handles.add(task.handle)
            if task.invocation_id:
                invocation_ids.add(task.invocation_id)
            if parent_turn := _assignment_parent_turn(history, task):
                parent_turn_ids.add(parent_turn)
            origin_task = task
            seen_forks = {task.handle}
            while origin_task.fork_of and origin_task.fork_of not in seen_forks:
                seen_forks.add(origin_task.fork_of)
                earlier = history.task_snapshot(origin_task.fork_of)
                if earlier is None or earlier.kind != "Subagent":
                    break
                task_handles.add(earlier.handle)
                if earlier.invocation_id:
                    invocation_ids.add(earlier.invocation_id)
                if parent_turn := _assignment_parent_turn(history, earlier):
                    parent_turn_ids.add(parent_turn)
                origin_task = earlier

    sessions = getattr(getattr(app, "state", None), "sessions", None)
    child_session = sessions.get(item.session_id) if sessions is not None else None
    child_meta = getattr(child_session, "metadata", None)
    if isinstance(child_meta, Mapping):
        origin = saved_delegation_origin(
            child_meta,
            session_id=item.session_id,
            parent_session_id=item.parent_session_id,
        )
        if origin and origin.get("turn_id"):
            parent_turn_ids.add(origin["turn_id"])

    messages_store = getattr(getattr(app, "state", None), "messages", None)
    if messages_store is not None:
        try:
            child_messages = messages_store.get(item.session_id, ())
        except ClioError:
            child_messages = ()
        for msg in child_messages:
            meta = _msg_field(msg, "metadata")
            if isinstance(meta, Mapping):
                ptid = meta.get("parent_turn_id")
                if isinstance(ptid, str) and ptid:
                    parent_turn_ids.add(ptid)

    return task_handles, parent_turn_ids, invocation_ids


def is_descendant_active_for_parent(
    app: Any,
    item: SessionDescendant,
    parent_scope: ActiveBranchScope,
    parent_row: Mapping[str, Any] | None = None,
) -> bool:
    """Return whether a direct child belongs to its immediate parent's active branch.

    Evaluates authoritative Core task relationships (``AssignmentDetails.parent_turn_id``,
    ``TaskSnapshot.invocation_id``, saved delegation origin, and child injection metadata)
    first, falling back to exact structured ID matches on parent tool/task records only.
    Never matches arbitrary substrings or prose mentions, and always preserves user forks.
    """
    if (
        not parent_scope.has_discarded_history
        or item.attribution != AGENT_TASK_ATTRIBUTION
        or item.parent_session_id != parent_scope.session_id
    ):
        return True

    task_handles, parent_turn_ids, invocation_ids = _authoritative_child_links(app, item)
    active_invocations = parent_scope.retained_turn_ids | parent_scope.retained_call_ids
    discarded_turns = parent_scope.discarded_turn_ids | parent_scope.unobserved_discarded_turn_ids
    discarded_invocations = discarded_turns | parent_scope.discarded_call_ids

    if (parent_turn_ids & parent_scope.retained_turn_ids) or (invocation_ids & active_invocations):
        return True
    if (parent_turn_ids & discarded_turns) or (invocation_ids & discarded_invocations):
        return False

    exact_ids = frozenset(v for v in (item.session_id, *task_handles) if v)
    if not exact_ids:
        return True
    if not (exact_ids & _events_structured_child_ids(parent_scope.discarded_events)):
        return True

    active_structured = _events_structured_child_ids(parent_scope.active_events)
    if parent_row is not None:
        raw_messages = parent_row.get("messages")
        if isinstance(raw_messages, Sequence) and not isinstance(raw_messages, (str, bytes)):
            active_structured |= _message_tool_structured_child_ids(raw_messages)
    return bool(exact_ids & active_structured)


def scope_for_session_row(app: Any, row: Mapping[str, Any]) -> ActiveBranchScope:
    """Recompute the active-branch scope for an exported transcript row."""
    from clio_agent.gact.session_export import _events  # noqa: PLC0415
    from clio_agent.gact.session_export_review import active_visuals  # noqa: PLC0415

    raw_session = row.get("session")
    session_wire: Mapping[str, Any] = raw_session if isinstance(raw_session, Mapping) else {}
    sid = str(session_wire.get("id") or "")
    session = getattr(getattr(app, "state", None), "sessions", {}).get(sid) or session_wire
    raw_messages = row.get("messages")
    messages: list[dict[str, Any]] = raw_messages if isinstance(raw_messages, list) else []
    raw_events, _ = _events(app, sid)
    scope = resolve_active_branch(
        app,
        sid,
        session=session,
        messages=messages,
        raw_events=raw_events,
        for_export=True,
    )
    return active_visuals(app, scope, messages)[1]


def resolve_export_scopes(
    app: Any,
    transcript: Mapping[str, Any],
    *,
    active_scopes: Mapping[str, ActiveBranchScope] | None = None,
) -> dict[str, ActiveBranchScope]:
    """Return one consistent ``ActiveBranchScope`` per session row in ``transcript``."""
    scopes: dict[str, ActiveBranchScope] = dict(active_scopes or {})
    children = transcript.get("children")
    rows: list[Mapping[str, Any]] = [transcript]
    if isinstance(children, list):
        rows.extend(row for row in children if isinstance(row, Mapping))
    for row in rows:
        raw_session = row.get("session")
        sid = str(raw_session.get("id") or "") if isinstance(raw_session, Mapping) else ""
        if sid and sid not in scopes:
            scopes[sid] = scope_for_session_row(app, row)
    return scopes


def discarded_tool_outputs(scope: ActiveBranchScope) -> ReferencedToolOutputs:
    """Discover tool-output paths referenced by ``scope.discarded_events``."""
    if not scope.has_discarded_history or not scope.discarded_events:
        return ReferencedToolOutputs()
    synthetic_row = {
        "session": {"id": scope.session_id},
        "messages": [],
        "tool_records": [],
        "semantic_events": list(scope.discarded_events),
    }
    return referenced_tool_outputs([synthetic_row]).get(scope.session_id, ReferencedToolOutputs())


def is_peer_continuation(session: Any) -> bool:
    """Identify checkpoint recovery copies, not user branches or merely archived chats."""
    from clio_agent.gact.session_descendants import (  # noqa: PLC0415
        is_peer_continuation as _is_peer_continuation,
    )

    return _is_peer_continuation(session)


def excluded_descendant_ids(
    app: Any,
    root_sid: str,
    scopes: Mapping[str, ActiveBranchScope],
) -> frozenset[str]:
    """Return descendant session IDs excluded from ``scopes`` by active-branch filtering."""
    from clio_agent.gact.session_descendants import descendant_walk  # noqa: PLC0415

    cached = scopes[root_sid].excluded_descendants
    if cached is not None:
        return cached
    walk, _ = descendant_walk(app, root_sid)
    excluded: set[str] = set()
    for item in walk:
        if item.session_id in scopes:
            continue
        if item.parent_session_id in excluded:
            excluded.add(item.session_id)
            continue
        parent_scope = scopes.get(item.parent_session_id)
        session = app.state.sessions.get(item.session_id)
        if (
            session is None
            or (parent_scope is not None and parent_scope.has_discarded_history)
            or is_peer_continuation(session)
        ):
            excluded.add(item.session_id)
    return frozenset(excluded)


def _snapshot_url_session_id(key: str) -> str:
    # Review keys may append a JSON request body. Only the request path owns the response.
    parts = key.split(" ", 2)
    path = parts[1] if len(parts) > 1 and parts[0].isalpha() else parts[0]
    path = path.partition("?")[0]
    marker = "/v1/sessions/"
    idx = path.find(marker)
    if idx < 0:
        return ""
    return path[idx + len(marker) :].partition("/")[0]


def _snapshot_session_subpath(key: str) -> str:
    """Return the path segment(s) after ``/v1/sessions/{sid}`` (e.g. ``/trace``)."""
    parts = key.split(" ", 2)
    path = parts[1] if len(parts) > 1 and parts[0].isalpha() else parts[0]
    path = path.partition("?")[0]
    marker = "/v1/sessions/"
    idx = path.find(marker)
    if idx < 0:
        return ""
    rest = path[idx + len(marker) :]
    _, sep, sub = rest.partition("/")
    return f"/{sub}" if sep else ""


def _is_audit_trace_snapshot_key(key: str) -> bool:
    """Return True for cached raw audit/trace/attention/export endpoints under a session."""
    sub = _snapshot_session_subpath(key)
    if not sub:
        return False
    if sub == "/provenance/execution" or sub.startswith("/provenance/execution/"):
        parts = key.split(" ", 2)
        target = parts[1] if len(parts) > 1 and parts[0].isalpha() else parts[0]
        _, _, query = target.partition("?")
        return "scope=active" not in query.split("&")
    return (
        sub == "/trace"
        or sub.startswith("/trace/")
        or sub == "/attention"
        or sub.startswith("/attention/")
        or sub.endswith("/attention")
        or sub.endswith("/attention/content")
        or sub == "/export"
        or sub.startswith("/export/")
    )


def _snapshot_task_is_discarded(
    item: Mapping[str, Any],
    *,
    url_sid: str,
    rewound_scopes: Mapping[str, ActiveBranchScope],
    all_discarded_handles: frozenset[str],
    all_discarded_invocations: frozenset[str],
    excluded_sessions: frozenset[str],
) -> bool:
    handle = str(
        item.get("handle") or item.get("handle_id") or item.get("task_id") or item.get("id") or ""
    )
    if handle and handle in all_discarded_handles:
        return True
    owner = item.get("owner")
    owner_map: Mapping[str, Any] = owner if isinstance(owner, Mapping) else {}
    parent_handle = str(owner_map.get("parent_handle") or item.get("parent_handle") or "")
    if parent_handle and parent_handle in all_discarded_handles:
        return True
    owner_sid = str(
        owner_map.get("session_id")
        or item.get("owner_session_id")
        or item.get("session_id")
        or item.get("parent_session_id")
        or url_sid
        or ""
    )
    parent_sid = str(item.get("parent_session_id") or "")
    child_sid = str(item.get("child_session_id") or "")
    if (owner_sid and owner_sid in excluded_sessions) or (
        child_sid and child_sid in excluded_sessions
    ):
        return True
    inv = str(item.get("invocation_id") or "")
    ptid = str(item.get("parent_turn_id") or "")
    matched_scopes = [
        rewound_scopes[sid] for sid in (owner_sid, parent_sid) if sid and sid in rewound_scopes
    ]
    if matched_scopes:
        for scope in matched_scopes:
            scope_disc_inv = (
                scope.discarded_message_ids | scope.discarded_turn_ids | scope.discarded_call_ids
            )
            if (inv and inv in scope_disc_inv) or (ptid and ptid in scope_disc_inv):
                return True
    elif not owner_sid and not parent_sid:
        if (inv and inv in all_discarded_invocations) or (
            ptid and ptid in all_discarded_invocations
        ):
            return True
    return False


ARTIFACT_CREATION_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "artifact.created",
        "artifact.version.added",
        "artifact.versioned",
        "artifact.minted",
    }
)


def scope_discarded_turn_ids(scope: ActiveBranchScope) -> frozenset[str]:
    """Return every turn ID discarded in ``scope`` (observed and unobserved rollback audit)."""
    if not scope.has_discarded_history:
        return frozenset()
    return scope.discarded_turn_ids | scope.unobserved_discarded_turn_ids


def artifact_version_is_discarded(
    version: Any,
    *,
    discarded_artifact_ids: Collection[str] = (),
    discarded_calls_by_sid: Mapping[str, frozenset[str]] | None = None,
    all_discarded_calls: frozenset[str] = frozenset(),
    discarded_turns_by_sid: Mapping[str, frozenset[str]] | None = None,
    all_discarded_turns: frozenset[str] = frozenset(),
    excluded_sessions: frozenset[str] = frozenset(),
    clear_cutoffs: Mapping[str, float | None] | None = None,
) -> bool:
    """Return whether an artifact version (wire dict or ``ArtifactVersion``) was discarded.

    Shared attribution predicate used by active artifact listing, session badge
    index projection, snapshot/export filtering, and archive effects collection.
    """
    if isinstance(version, Mapping):
        artifact_id = str(version.get("artifact_id") or version.get("id") or "")
        producer = version.get("producer")
        created_at = version.get("created_at")
    else:
        artifact_id = str(getattr(version, "artifact_id", "") or "")
        producer = getattr(version, "producer", None)
        created_at = getattr(version, "created_at", None)

    if artifact_id and artifact_id in discarded_artifact_ids:
        return True
    if not isinstance(producer, Mapping):
        return False
    producer_sid = str(producer.get("session_id") or "")
    if producer_sid and producer_sid in excluded_sessions:
        return True

    call_id = str(producer.get("call_id") or "")
    turn_id = str(producer.get("turn_id") or "")
    if producer_sid:
        if (
            call_id
            and discarded_calls_by_sid
            and call_id in discarded_calls_by_sid.get(producer_sid, frozenset())
        ):
            return True
        if (
            turn_id
            and discarded_turns_by_sid
            and turn_id in discarded_turns_by_sid.get(producer_sid, frozenset())
        ):
            return True
        if not call_id and not turn_id and clear_cutoffs:
            cutoff = clear_cutoffs.get(producer_sid)
            if cutoff is not None:
                created = _parse_iso_ts(created_at)
                if created is not None and created < cutoff:
                    return True
        return False

    if call_id and call_id in all_discarded_calls:
        return True
    return bool(turn_id and turn_id in all_discarded_turns)


def _artifact_version_is_discarded(
    version: Mapping[str, Any],
    *,
    discarded_calls_by_sid: Mapping[str, frozenset[str]],
    all_discarded_calls: frozenset[str],
    excluded_sessions: frozenset[str],
    cleared_artifact_ids: Collection[str],
    discarded_turns_by_sid: Mapping[str, frozenset[str]] | None = None,
    all_discarded_turns: frozenset[str] = frozenset(),
) -> bool:
    return artifact_version_is_discarded(
        version,
        discarded_artifact_ids=cleared_artifact_ids,
        discarded_calls_by_sid=discarded_calls_by_sid,
        all_discarded_calls=all_discarded_calls,
        discarded_turns_by_sid=discarded_turns_by_sid,
        all_discarded_turns=all_discarded_turns,
        excluded_sessions=excluded_sessions,
    )


def _snapshot_url_workspace_id(key: str) -> str:
    marker = "/v1/workspaces/"
    idx = key.find(marker)
    if idx < 0:
        return ""
    rest = key[idx + len(marker) :]
    return rest.split("/", 1)[0].split("?", 1)[0]


def _normalize_workspace_relpath(raw_path: str, workspace_root: str = "") -> str:
    """Return a clean workspace-relative POSIX path, or ``''`` if outside/invalid."""
    text = raw_path.strip()
    if not text:
        return ""
    if text.startswith("\\\\?\\UNC\\"):
        text = "//" + text[len("\\\\?\\UNC\\") :]
    elif text.startswith("\\\\?\\"):
        text = text[len("\\\\?\\") :]
    norm = text.replace("\\", "/")
    root_raw = workspace_root.strip()
    if root_raw.startswith("~"):
        root_raw = str(Path(root_raw).expanduser())
    root_norm = root_raw
    if root_norm.startswith("\\\\?\\UNC\\"):
        root_norm = "//" + root_norm[len("\\\\?\\UNC\\") :]
    elif root_norm.startswith("\\\\?\\"):
        root_norm = root_norm[len("\\\\?\\") :]
    root_norm = root_norm.replace("\\", "/").rstrip("/")

    is_abs = norm.startswith("/") or bool(_WINDOWS_DRIVE_RE.match(norm))
    if is_abs:
        if not root_norm:
            return ""
        ci = bool(_WINDOWS_DRIVE_RE.match(root_norm) or _WINDOWS_DRIVE_RE.match(norm))
        lhs = norm.casefold() if ci else norm
        rhs = root_norm.casefold() if ci else root_norm
        if lhs == rhs:
            return ""
        if lhs.startswith(rhs + "/"):
            norm = norm[len(root_norm) + 1 :]
        else:
            try:
                rel = (
                    Path(raw_path)
                    .resolve(strict=False)
                    .relative_to(Path(root_raw).resolve(strict=False))
                )
                norm = rel.as_posix()
            except ValueError:
                return ""

    parts: list[str] = []
    for part in norm.split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            return ""
        parts.append(part)
    return "/".join(parts)


def _path_key(relpath: str, *, case_insensitive: bool) -> str:
    return relpath.casefold() if case_insensitive else relpath


def _workspace_case_insensitive(workspace_root: str) -> bool:
    if workspace_root:
        cleaned = workspace_root.strip().removeprefix("\\\\?\\").replace("\\", "/")
        if _WINDOWS_DRIVE_RE.match(cleaned):
            return True
        if cleaned.startswith("/"):
            return False
    return os.name == "nt"


def spill_filename_matches_discarded_call(
    relpath: str,
    discarded_call_ids: Collection[str],
    *,
    case_insensitive: bool = False,
) -> bool:
    """Return True only when ``relpath`` is an exact canonical shell spill for a discarded call.

    Canonical shell spills live directly under ``tool-output/<session_id>/`` as
    ``<call_id>.stdout.txt`` or ``<call_id>.stderr.txt`` (``shell_server.py``).
    Never match arbitrary filename substrings (e.g. discarded ``call_1`` must not
    match retained ``call_10.stdout.txt``).
    """
    if not discarded_call_ids or not relpath or "/" in relpath or "\\" in relpath:
        return False
    probe = relpath.casefold() if case_insensitive else relpath
    for cid in discarded_call_ids:
        if not cid:
            continue
        stdout_name = f"{cid}.stdout.txt"
        stderr_name = f"{cid}.stderr.txt"
        if case_insensitive:
            if probe == stdout_name.casefold() or probe == stderr_name.casefold():
                return True
        elif probe == stdout_name or probe == stderr_name:
            return True
    return False


def _creation_artifact_ids_from_events(events: Sequence[Mapping[str, Any]]) -> set[str]:
    found: set[str] = set()
    for ev in events:
        etype = str(ev.get("event_type") or "")
        subject = ev.get("subject")
        payload = ev.get("payload")
        if etype in ARTIFACT_CREATION_EVENT_TYPES:
            if isinstance(subject, Mapping) and subject.get("artifact_id"):
                found.add(str(subject["artifact_id"]))
            if isinstance(payload, Mapping):
                for key in ("artifact_id", "id"):
                    if payload.get(key):
                        found.add(str(payload[key]))
        elif etype == "tool.call.completed":
            tool_name = ""
            if isinstance(subject, Mapping):
                tool_name = str(subject.get("tool") or subject.get("tool_name") or "")
            if not tool_name and isinstance(payload, Mapping):
                tool_name = str(payload.get("tool") or payload.get("tool_name") or "")
            if tool_name != "create_artifact" or not isinstance(payload, Mapping):
                continue
            raw_result = payload.get("result")
            if isinstance(raw_result, str) and raw_result.lstrip().startswith("{"):
                try:
                    raw_result = json.loads(raw_result)
                except ValueError:
                    raw_result = None
            if isinstance(raw_result, Mapping):
                if raw_result.get("artifact_id"):
                    found.add(str(raw_result["artifact_id"]))
                items = raw_result.get("artifacts")
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, Mapping) and item.get("artifact_id"):
                            found.add(str(item["artifact_id"]))
    return found


def _discarded_artifact_ids_from_scope(scope: ActiveBranchScope) -> frozenset[str]:
    if not scope.has_discarded_history:
        return frozenset()
    discarded_ids = _creation_artifact_ids_from_events(scope.discarded_events)
    if not discarded_ids:
        return frozenset()
    active_ids = _creation_artifact_ids_from_events(scope.active_events)
    return frozenset(discarded_ids - active_ids)


def scope_discarded_artifact_ids(scope: ActiveBranchScope) -> frozenset[str]:
    """Return every artifact ID discarded by ``scope`` via ``/clear`` or creation events."""
    if not scope.has_discarded_history:
        return frozenset()
    return scope.cleared_artifact_ids | _discarded_artifact_ids_from_scope(scope)


def _observe_key_is_discarded(key: str, all_discarded_handles: Collection[str]) -> bool:
    """Return True when a ``POST .../tasks/observe`` key only targets discarded handles."""
    if not all_discarded_handles or "/tasks/observe" not in key:
        return False
    _, _, rest = key.partition("/tasks/observe")
    raw_body = rest.strip()
    if not raw_body.startswith("{"):
        return False
    try:
        parsed = json.loads(raw_body)
    except ValueError:
        return False
    if not isinstance(parsed, Mapping):
        return False
    raw_tasks = parsed.get("tasks")
    if isinstance(raw_tasks, str):
        handles = [raw_tasks] if raw_tasks else []
    elif isinstance(raw_tasks, list):
        handles = [str(item) for item in raw_tasks if isinstance(item, str) and item]
    else:
        return False
    return bool(handles) and all(handle in all_discarded_handles for handle in handles)


def _diff_row_is_discarded(
    row: Mapping[str, Any],
    *,
    scope: ActiveBranchScope,
    dropped_artifact_ids: Collection[str] = (),
) -> bool:
    """Return True when a file diff/change row belongs to a rolled-back call/turn/message."""
    call_id = str(row.get("call_id") or "")
    if call_id and call_id in scope.discarded_call_ids:
        return True
    turn_id = str(row.get("turn_id") or "")
    if turn_id and turn_id in scope.discarded_turn_ids:
        return True
    message_id = str(row.get("message_id") or "")
    if message_id and message_id in scope.discarded_message_ids:
        return True
    if dropped_artifact_ids:
        after = row.get("after")
        after_aid = str(after.get("artifact_id") or "") if isinstance(after, Mapping) else ""
        row_aid = str(row.get("artifact_id") or "")
        if (after_aid and after_aid in dropped_artifact_ids) or (
            row_aid and row_aid in dropped_artifact_ids
        ):
            return True
    return False


def _session_has_rollback_marker(session: Any) -> bool:
    meta = getattr(session, "metadata", None)
    if not isinstance(meta, Mapping) and isinstance(session, Mapping):
        meta = session.get("metadata")
    if not isinstance(meta, Mapping):
        return False
    return bool(meta.get("last_rollback") or meta.get("rollback_history"))


@dataclass(frozen=True)
class _SessionTaskRollbackSummary:
    """Compact cached active-branch discard summary for one rewound session."""

    stamp: tuple[int, str, str, int]
    has_discarded_history: bool
    discarded_handles: frozenset[str]
    discarded_invocations: frozenset[str]
    discarded_call_ids: frozenset[str]
    discarded_turn_ids: frozenset[str]
    discarded_message_ids: frozenset[str]
    dropped_artifact_ids: frozenset[str]
    excluded_children: frozenset[str]
    discarded_input_ids: frozenset[str] = frozenset()


_MAX_TASK_ROLLBACK_CACHE = 256
_MAX_SESSION_PARENT_HOPS = 16


def _sessions_registry(app: Any) -> Any | None:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None or not callable(getattr(sessions, "get", None)):
        return None
    return sessions


def _session_stamp_from_obj(session: Any) -> tuple[int, str, str, int] | None:
    from clio_agent.gact.sessions import session_rollback_stamp  # noqa: PLC0415

    return session_rollback_stamp(session)


def _peek_session_rollback_stamp(
    sessions: Any, sid: str
) -> tuple[bool, tuple[int, str, str, int] | None]:
    peek = getattr(sessions, "peek_rollback_stamp", None)
    if callable(peek):
        res: Any = peek(sid)
        known, stamp = res
        return bool(known), stamp
    return True, _session_stamp_from_obj(sessions.get(sid))


def _session_rollback_stamp(sessions: Any, sid: str) -> tuple[int, str, str, int] | None:
    lookup = getattr(sessions, "rollback_stamp", None)
    if callable(lookup):
        res: Any = lookup(sid)
        return res
    return _session_stamp_from_obj(sessions.get(sid))


def _session_parent_id(sessions: Any, sid: str) -> str:
    sess = sessions.get(sid)
    if sess is None:
        return ""
    if isinstance(sess, Mapping):
        return str(sess.get("parent_session_id") or "")
    return str(getattr(sess, "parent_session_id", "") or "")


def _session_descendant_ids(sessions: Any, sid: str) -> tuple[str, ...]:
    children_fn = getattr(sessions, "child_ids_by_parent", None)
    by_parent: dict[str, list[str]]
    if callable(children_fn):
        raw = children_fn()
        by_parent = raw if isinstance(raw, dict) else {}
    elif isinstance(sessions, Mapping):
        by_parent = {}
        for child_sid, child_obj in sessions.items():
            parent_sid = (
                str(child_obj.get("parent_session_id") or "")
                if isinstance(child_obj, Mapping)
                else str(getattr(child_obj, "parent_session_id", "") or "")
            )
            if parent_sid:
                by_parent.setdefault(parent_sid, []).append(str(child_sid))
    else:
        return ()
    ordered: list[str] = []
    seen = {sid}
    queue = list(by_parent.get(sid, ()))
    while queue:
        cur = queue.pop(0)
        if not cur or cur in seen:
            continue
        seen.add(cur)
        ordered.append(cur)
        queue.extend(by_parent.get(cur, ()))
    return tuple(ordered)


def _session_ancestor_ids(sessions: Any, sid: str) -> tuple[str, ...]:
    ancestors: list[str] = []
    seen = {sid}
    cur = _session_parent_id(sessions, sid)
    while cur and cur not in seen and len(ancestors) < _MAX_SESSION_PARENT_HOPS:
        seen.add(cur)
        ancestors.append(cur)
        cur = _session_parent_id(sessions, cur)
    return tuple(ancestors)


def _peek_session_messages(state: Any, sid: str) -> list[Any]:
    messages = getattr(state, "messages", None)
    if messages is None:
        return []
    peek = getattr(messages, "peek", None)
    if callable(peek):
        rows = peek(sid)
        return list(rows) if isinstance(rows, Sequence) else []
    get_fn = getattr(messages, "get", None)
    if callable(get_fn):
        rows = get_fn(sid, ())
        return list(rows) if isinstance(rows, Sequence) else []
    return []


def _descendant_walk_for_rollback(app: Any, sessions: Any, sid: str) -> list[Any]:
    if callable(getattr(sessions, "child_ids_by_parent", None)):
        from clio_agent.gact.session_descendants import descendant_walk  # noqa: PLC0415

        walk, _ = descendant_walk(app, sid)
        return list(walk)
    if not isinstance(sessions, Mapping):
        return []
    from clio_agent.gact.session_descendants import (  # noqa: PLC0415
        SESSION_FORK_ATTRIBUTION,
        SessionDescendant,
    )

    walk_rows: list[Any] = []
    for child_sid in _session_descendant_ids(sessions, sid):
        child = sessions.get(child_sid)
        if child is None:
            continue
        parent_sid = (
            str(child.get("parent_session_id") or "")
            if isinstance(child, Mapping)
            else str(getattr(child, "parent_session_id", "") or "")
        )
        walk_rows.append(
            SessionDescendant(
                session_id=child_sid,
                parent_session_id=parent_sid,
                depth=1,
                attribution=SESSION_FORK_ATTRIBUTION,
            )
        )
    return walk_rows


def _cached_session_task_rollback_summary(app: Any, sid: str) -> _SessionTaskRollbackSummary | None:
    """Return a cached rollback summary for ``sid`` without rescanning traces on polls."""
    state = getattr(app, "state", None)
    sessions = _sessions_registry(app)
    if state is None or sessions is None:
        return None
    stamp = _session_rollback_stamp(sessions, sid)
    if stamp is None:
        return None
    cache: dict[str, _SessionTaskRollbackSummary] | None = getattr(
        state, "_task_rollback_summary_cache", None
    )
    if cache is None:
        cache = {}
        state._task_rollback_summary_cache = cache
    cached = cache.get(sid)
    if cached is not None and cached.stamp == stamp:
        return cached

    from clio_agent.gact.session_export import _events  # noqa: PLC0415

    sess = sessions.get(sid)
    if sess is None:
        return None
    msg_rows = _peek_session_messages(state, sid)
    raw_events, _ = _events(app, sid)
    scope = resolve_active_branch(
        app,
        sid,
        session=sess,
        messages=msg_rows,
        raw_events=raw_events,
    )
    if not scope.has_discarded_history:
        summary = _SessionTaskRollbackSummary(
            stamp=stamp,
            has_discarded_history=False,
            discarded_handles=frozenset(),
            discarded_invocations=frozenset(),
            discarded_call_ids=frozenset(),
            discarded_turn_ids=frozenset(),
            discarded_message_ids=frozenset(),
            dropped_artifact_ids=frozenset(),
            excluded_children=frozenset(),
        )
    else:
        excluded_children: set[str] = set()
        for item in _descendant_walk_for_rollback(app, sessions, sid):
            if item.parent_session_id in excluded_children:
                excluded_children.add(item.session_id)
                continue
            if item.parent_session_id == sid and not is_descendant_active_for_parent(
                app, item, scope
            ):
                excluded_children.add(item.session_id)
        discarded = (
            scope.discarded_message_ids | scope.discarded_turn_ids | scope.discarded_call_ids
        )
        summary = _SessionTaskRollbackSummary(
            stamp=stamp,
            has_discarded_history=True,
            discarded_handles=scope.discarded_task_handles,
            discarded_invocations=discarded,
            discarded_input_ids=discarded | scope.unobserved_discarded_turn_ids,
            discarded_call_ids=scope.discarded_call_ids,
            discarded_turn_ids=scope.discarded_turn_ids,
            discarded_message_ids=scope.discarded_message_ids,
            dropped_artifact_ids=_discarded_artifact_ids_from_scope(scope),
            excluded_children=frozenset(excluded_children),
        )

    if len(cache) >= _MAX_TASK_ROLLBACK_CACHE and sid not in cache:
        cache.pop(next(iter(cache)), None)
    cache[sid] = summary
    return summary


def peek_rollback_etag_signature(
    app: Any,
    sid: str,
    *,
    include_descendants: bool = False,
) -> tuple[bool, tuple[tuple[str, tuple[int, str, str, int]], ...]]:
    """Return ``(hit, sig)`` from in-memory rollback stamps for ``sid``'s family only."""
    sessions = _sessions_registry(app)
    if sessions is None or not sid:
        return True, ()
    known, self_stamp = _peek_session_rollback_stamp(sessions, sid)
    if not known:
        return False, ()
    peek_parents = getattr(sessions, "peek_parent_chain", None)
    if callable(peek_parents):
        parents_res: Any = peek_parents(sid, max_hops=_MAX_SESSION_PARENT_HOPS)
        parents_known, parent_chain = parents_res
        if not parents_known:
            return False, ()
        ancestors = list(parent_chain)
    else:
        ancestors = list(_session_ancestor_ids(sessions, sid))
    family: list[str] = [sid, *ancestors]
    if include_descendants:
        family.extend(_session_descendant_ids(sessions, sid))
    stamps: list[tuple[str, tuple[int, str, str, int]]] = []
    if self_stamp is not None:
        stamps.append((sid, self_stamp))
    for member in family[1:]:
        m_known, m_stamp = _peek_session_rollback_stamp(sessions, member)
        if not m_known:
            return False, ()
        if m_stamp is not None:
            stamps.append((member, m_stamp))
    stamps.sort()
    return True, tuple(stamps)


def rollback_etag_signature(
    app: Any,
    sid: str,
    *,
    include_descendants: bool = False,
) -> tuple[tuple[str, tuple[int, str, str, int]], ...]:
    """Scoped ETag fingerprint for ``sid``, its ancestors, and optionally its descendants."""
    sessions = _sessions_registry(app)
    if sessions is None or not sid:
        return ()
    family: list[str] = [sid, *_session_ancestor_ids(sessions, sid)]
    if include_descendants:
        family.extend(_session_descendant_ids(sessions, sid))
    stamps: list[tuple[str, tuple[int, str, str, int]]] = []
    seen: set[str] = set()
    for member in family:
        if not member or member in seen:
            continue
        seen.add(member)
        stamp = _session_rollback_stamp(sessions, member)
        if stamp is not None:
            stamps.append((member, stamp))
    stamps.sort()
    return tuple(stamps)


def discarded_task_call_ids(app: Any, sid: str) -> frozenset[str]:
    """Calls rewound out of a retained assignment's own session."""
    summary = _cached_session_task_rollback_summary(app, sid)
    return summary.discarded_call_ids if summary is not None else frozenset()


@runtime_checkable
class _ClearStampPeeker(Protocol):
    def peek_clear_stamp(self, sid: str, /) -> tuple[bool, str | None]: ...


@runtime_checkable
class _SessionMailReader(Protocol):
    def session_mail(self, session_id: str, /) -> Iterable[object]: ...


def _peek_clear_stamp_fn(sessions: Any) -> Callable[[str], tuple[bool, str | None]] | None:
    if isinstance(sessions, _ClearStampPeeker):
        peek = sessions.peek_clear_stamp
        if callable(peek):
            return peek
    return None


def _session_mail_fn(history: Any) -> Callable[[str], Iterable[object]] | None:
    if isinstance(history, _SessionMailReader):
        fn = history.session_mail
        if callable(fn):
            return fn
    return None


def peek_clear_etag_signature(app: Any, sid: str) -> tuple[bool, str | None]:
    """Return ``(hit, transcript_cleared_at)`` from in-memory session state only."""
    sessions = _sessions_registry(app)
    if sessions is None or not sid:
        return True, None
    peek = _peek_clear_stamp_fn(sessions)
    if peek is not None:
        known, stamp = peek(sid)
        return bool(known), stamp
    from clio_agent.gact.sessions import session_clear_stamp  # noqa: PLC0415

    return True, session_clear_stamp(sessions.get(sid))


def clear_etag_signature(app: Any, sid: str) -> str | None:
    """Return ``sid``'s clear boundary stamp for ETag invalidation on ``/clear``."""
    sessions = _sessions_registry(app)
    if sessions is None or not sid:
        return None
    lookup = getattr(sessions, "clear_stamp", None)
    if callable(lookup):
        res: Any = lookup(sid)
        return res
    from clio_agent.gact.sessions import session_clear_stamp  # noqa: PLC0415

    return session_clear_stamp(sessions.get(sid))


def parse_clear_timestamp(value: Any) -> float | None:
    """Parse an ISO-8601 timestamp for clear-boundary comparisons."""
    return _parse_iso_ts(value)


def _ts_at_or_after(value: Any, cutoff: float | None) -> bool:
    """Return True only when both timestamps parse and ``value >= cutoff``."""
    if cutoff is None:
        return False
    ts = _parse_iso_ts(value)
    return ts is not None and ts >= cutoff


def _task_node_fields(node: Any) -> tuple[str, str, str, str, str]:
    """Return ``(handle, kind, owner_sid, parent_handle, created_at)``."""
    if isinstance(node, Mapping):
        owner = node.get("owner")
        owner_map = owner if isinstance(owner, Mapping) else {}
        return (
            str(node.get("handle") or ""),
            str(node.get("kind") or ""),
            str(owner_map.get("session_id") or ""),
            str(owner_map.get("parent_handle") or ""),
            str(node.get("created_at") or ""),
        )
    owner_obj = getattr(node, "owner", None)
    return (
        str(getattr(node, "handle", "") or ""),
        str(getattr(node, "kind", "") or ""),
        str(getattr(owner_obj, "session_id", "") or ""),
        str(getattr(owner_obj, "parent_handle", "") or ""),
        str(getattr(node, "created_at", "") or ""),
    )


def _in_continuation_windows(
    value: Any, windows: Sequence[tuple[float, float | None, bool]]
) -> bool:
    """Return True when ``value`` parses and falls inside a retained continuation window."""
    ts = _parse_iso_ts(value)
    if ts is None:
        return False
    for start_ts, end_ts, end_inclusive in windows:
        if ts < start_ts:
            continue
        if end_ts is None:
            return True
        if end_inclusive and ts <= end_ts:
            return True
        if not end_inclusive and ts < end_ts:
            return True
    return False


def _post_clear_continuation_windows(
    history: Any,
    rb_filter: "TaskRollbackFilter",
    sid: str,
    task: Any,
    cutoff: float | None,
) -> tuple[tuple[float, float | None, bool], ...]:
    """Return retained post-clear continuation windows ``(start, end, end_inclusive)``.

    Covers both explicit ``ctx.follow_up`` turns (``task.turn > 1``) and same-handle
    ``send_agent_message`` peer continuations admitted onto a yielded ``Subagent``.
    """
    if cutoff is None or getattr(task, "kind", "") != "Subagent":
        return ()
    windows: list[tuple[float, float | None, bool]] = []
    task_turn = int(getattr(task, "turn", 1) or 1)
    if task_turn > 1:
        details_ref = getattr(task, "details", None)
        if details_ref is not None:
            from clio_agent.arc.task_types import AssignmentDetails  # noqa: PLC0415

            details = AssignmentDetails.model_validate(history.read_content(details_ref))
            discarded = rb_filter.discarded_follow_ups(task, sid)
            for row in details.turns:
                if (
                    row.turn > 1
                    and row.turn not in discarded
                    and _ts_at_or_after(row.started_at, cutoff)
                ):
                    start_ts = _parse_iso_ts(row.started_at)
                    if start_ts is not None:
                        end_ts = _parse_iso_ts(row.terminal_at) if row.terminal_at else None
                        windows.append((start_ts, end_ts, True))
            if task_turn not in discarded and _ts_at_or_after(
                details.active_turn_started_at, cutoff
            ):
                start_ts = _parse_iso_ts(details.active_turn_started_at)
                if start_ts is not None:
                    windows.append((start_ts, None, True))

    owner_obj = getattr(task, "owner", None)
    child_sid = str(getattr(owner_obj, "session_id", "") or "")
    task_handle = str(getattr(task, "handle", "") or "")
    session_mail_fn = _session_mail_fn(history)
    if child_sid and task_handle and session_mail_fn is not None:
        summary = rb_filter._summary(sid)
        discarded_invs = (
            summary.discarded_invocations
            if summary is not None and summary.has_discarded_history
            else frozenset()
        )
        discarded_peer_ids = (
            {
                "mail_" + hashlib.sha256((sid + "\0" + inv).encode()).hexdigest()
                for inv in discarded_invs
            }
            | set(discarded_invs)
            if discarded_invs
            else frozenset()
        )
        withdrawn_fn = getattr(history, "mail_withdrawn", None)
        peer_events: list[tuple[float, bool]] = []
        for item in session_mail_fn(child_sid):
            if getattr(item, "kind", "") != "peer" or getattr(item, "sender_session", None) != sid:
                continue
            admission = getattr(item, "admission", None)
            if admission is not None:
                if getattr(admission, "assignment_id", "") != task_handle:
                    continue
            else:
                if (
                    getattr(item, "handle", None) != task_handle
                    or getattr(task, "terminal_at", None) is not None
                ):
                    continue
                if callable(withdrawn_fn) and withdrawn_fn(child_sid, getattr(item, "id", "")):
                    continue
            if not _ts_at_or_after(getattr(item, "created_at", None), cutoff):
                continue
            ts = _parse_iso_ts(getattr(item, "created_at", None))
            if ts is None:
                continue
            peer_events.append((ts, getattr(item, "id", "") in discarded_peer_ids))
        peer_events.sort(key=lambda pair: pair[0])
        for idx, (start_ts, is_discarded) in enumerate(peer_events):
            if is_discarded:
                continue
            next_discarded = next(
                (ts for ts, disc in peer_events[idx + 1 :] if disc and ts > start_ts),
                None,
            )
            windows.append((start_ts, next_discarded, False))
    return tuple(windows)


def active_transcript_membership(
    app: Any,
    sid: str,
    task_rows: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, bool], str | None]:
    """Compute ``in_active_transcript`` per handle on ``task_rows`` for session ``sid``.

    Rewound/deleted tasks are already removed by ``TaskRollbackFilter`` before
    projection. This classifies ``/clear`` membership strictly from the
    persisted ``transcript_cleared_at`` boundary and scoped task records, with
    no semantic trace scan or session-wide walk. Uncertain timestamps or broken
    parent chains fail closed to ``False``.
    """
    clear_stamp = clear_etag_signature(app, sid)
    if clear_stamp is None:
        return (
            {handle: True for row in task_rows if (handle := str(row.get("handle") or ""))},
            None,
        )
    if not task_rows:
        return {}, clear_stamp
    cutoff = _parse_iso_ts(clear_stamp)
    history = getattr(getattr(app, "state", None), "task_history", None)
    rb_filter: TaskRollbackFilter | None = None
    revived_cache: dict[str, tuple[tuple[float, float | None, bool], ...]] = {}
    membership: dict[str, bool] = {}
    for row in task_rows:
        handle = str(row.get("handle") or "")
        if not handle:
            continue
        snap = history.task_snapshot(handle) if history is not None else None
        start_node: Any = snap if snap is not None else row
        _, s_kind, s_owner_sid, s_parent_handle, _ = _task_node_fields(start_node)
        if s_kind == "Session" and s_owner_sid == sid and not s_parent_handle:
            membership[handle] = True
            continue
        chain: list[Any] = [start_node]
        seen = {handle}
        cur_parent_handle = s_parent_handle
        chain_broken = False
        while cur_parent_handle:
            if cur_parent_handle in seen or history is None:
                chain_broken = True
                break
            parent_snap = history.task_snapshot(cur_parent_handle)
            if parent_snap is None:
                chain_broken = True
                break
            p_handle, p_kind, p_owner_sid, next_parent, _ = _task_node_fields(parent_snap)
            if p_kind == "Session" and p_owner_sid == sid and not next_parent:
                break
            seen.add(p_handle)
            chain.append(parent_snap)
            cur_parent_handle = next_parent
        if chain_broken:
            membership[handle] = False
            continue
        top = chain[-1]
        top_handle, _, _, _, top_created_at = _task_node_fields(top)
        if _ts_at_or_after(top_created_at, cutoff):
            membership[handle] = all(
                _ts_at_or_after(_task_node_fields(node)[4], cutoff) for node in chain[:-1]
            )
            continue
        if history is not None and not isinstance(top, Mapping):
            windows = revived_cache.get(top_handle)
            if windows is None:
                if rb_filter is None:
                    rb_filter = TaskRollbackFilter(app, history)
                windows = _post_clear_continuation_windows(history, rb_filter, sid, top, cutoff)
                revived_cache[top_handle] = windows
            if windows:
                membership[handle] = all(
                    _ts_at_or_after(_task_node_fields(node)[4], cutoff)
                    and _in_continuation_windows(_task_node_fields(node)[4], windows)
                    for node in chain[:-1]
                )
                continue
        membership[handle] = False
    return membership, clear_stamp


class TaskRollbackFilter:
    """Scoped active-branch predicate for ``TaskHistory`` queries and live observations."""

    def __init__(
        self,
        app: Any,
        history: Any,
        *,
        active_overlay: _ActiveResolutionOverlay | None = None,
    ) -> None:
        self._app = app
        self._history = history
        self._sessions = _sessions_registry(app)
        self._active_overlay = active_overlay
        self._local: dict[str, _SessionTaskRollbackSummary | None] = {}
        self._excluded_sessions: dict[str, bool] = {}
        self._follow_ups: dict[tuple[str, str, int], dict[int, FollowUp]] = {}

    def _summary(self, sid: str) -> _SessionTaskRollbackSummary | None:
        if not sid or self._sessions is None:
            return None
        if sid in _RESOLVING_ROLLBACK_SIDS.get():
            return None
        if sid in self._local:
            return self._local[sid]
        summary = _cached_session_task_rollback_summary(self._app, sid)
        self._local[sid] = summary
        return summary

    def checked_stamps(self) -> dict[str, tuple[int, str, str, int] | None]:
        """Return the exact session versions consulted, including never-rewound ancestors."""
        return {sid: summary.stamp if summary else None for sid, summary in self._local.items()}

    def _is_direct_child_discarded_by_overlay(self, child_sid: str) -> bool:
        overlay = self._active_overlay
        if overlay is None or self._sessions is None or not child_sid:
            return False
        sess_obj = self._sessions.get(child_sid) if hasattr(self._sessions, "get") else None
        if sess_obj is None:
            return False
        if str(getattr(sess_obj, "parent_session_id", "") or "") != overlay.session_id:
            return False
        meta = getattr(sess_obj, "metadata", None)
        if not isinstance(meta, Mapping):
            return False
        src_cid = str(meta.get("source_call_id") or "")
        src_tid = str(meta.get("parent_turn_id") or "")
        if (src_cid and src_cid in overlay.discarded_call_ids) or (
            src_tid and src_tid in overlay.discarded_turn_ids
        ):
            return True
        saved = meta.get("saved_delegation_origin")
        if isinstance(saved, Mapping):
            saved_tid = str(saved.get("turn_id") or "")
            if saved_tid and saved_tid in overlay.discarded_turn_ids:
                return True
        return False

    def _parent_session_id(self, sid: str) -> str:
        parent_sid = _session_parent_id(self._sessions, sid)
        if parent_sid or self._history is None:
            return parent_sid
        session_handles = getattr(self._history, "session_handles", None)
        if not callable(session_handles):
            return ""
        from clio_agent.errors import ClioError  # noqa: PLC0415

        try:
            handles = session_handles(sid)
        except (ClioError, OSError, ValueError):
            return ""
        if not isinstance(handles, (set, frozenset, list, tuple)):
            return ""
        for handle in handles:
            task = self._history.task_snapshot(handle)
            if (
                task is None
                or task.kind != "Subagent"
                or task.owner.session_id != sid
                or not task.owner.parent_handle
            ):
                continue
            parent_task = self._history.task_snapshot(task.owner.parent_handle)
            if parent_task is not None and parent_task.owner.session_id != sid:
                return str(parent_task.owner.session_id or "")
        return ""

    def is_session_excluded(self, sid: str) -> bool:
        """Return True when ``sid`` was created on a rewound-away branch of an ancestor."""
        if not sid or self._sessions is None:
            return False
        cached = self._excluded_sessions.get(sid)
        if cached is not None:
            return cached
        overlay = self._active_overlay
        child_sid = sid
        seen = {sid}
        parent_sid = self._parent_session_id(sid)
        excluded = False
        while parent_sid and parent_sid not in seen and len(seen) <= _MAX_SESSION_PARENT_HOPS:
            seen.add(parent_sid)
            if overlay is not None and parent_sid == overlay.session_id:
                if self._is_direct_child_discarded_by_overlay(child_sid):
                    excluded = True
                    break
            else:
                parent_summary = self._summary(parent_sid)
                if parent_summary is not None and parent_summary.has_discarded_history:
                    if (
                        child_sid in parent_summary.excluded_children
                        or sid in parent_summary.excluded_children
                    ):
                        excluded = True
                        break
            child_sid = parent_sid
            parent_sid = self._parent_session_id(parent_sid)
        self._excluded_sessions[sid] = excluded
        return excluded

    def rewound_sessions_among(
        self,
        sids: Iterable[str],
        *,
        max_cold_reads: int | None = None,
    ) -> tuple[str, ...] | None:
        """Return the subset of ``sids`` carrying rollback metadata, bounding cold reads."""
        if self._sessions is None:
            return ()
        rewound: list[str] = []
        seen: set[str] = set()
        cold_reads = 0
        for sid in sids:
            if not sid or sid in seen:
                continue
            seen.add(sid)
            known, stamp = _peek_session_rollback_stamp(self._sessions, sid)
            if not known:
                if max_cold_reads is not None and cold_reads >= max_cold_reads:
                    return None
                cold_reads += 1
                stamp = _session_rollback_stamp(self._sessions, sid)
            if stamp is not None:
                rewound.append(sid)
        return tuple(rewound)

    def discarded_handles_for_sessions(self, rewound_sids: Iterable[str]) -> frozenset[str]:
        """Return discarded task handles for ``rewound_sids`` using TaskHistory indexes only."""
        if self._sessions is None:
            return frozenset()
        state = getattr(self._app, "state", None)
        cache: dict[str, tuple[tuple[int, str, str, int], int, frozenset[str]]] | None = (
            getattr(state, "_task_discarded_handles_cache", None) if state is not None else None
        )
        if state is not None and cache is None:
            cache = {}
            state._task_discarded_handles_cache = cache
        revision = int(getattr(self._history, "revision", 0) or 0)
        combined: set[str] = set()
        for rsid in rewound_sids:
            if not rsid:
                continue
            stamp = _session_rollback_stamp(self._sessions, rsid)
            if stamp is None:
                continue
            if cache is not None:
                cached = cache.get(rsid)
                if cached is not None and cached[0] == stamp and cached[1] == revision:
                    combined.update(cached[2])
                    continue
            summary = self._summary(rsid)
            if summary is None or not summary.has_discarded_history:
                session_handles: frozenset[str] = frozenset()
            else:
                handles: set[str] = set(summary.discarded_handles)
                if summary.discarded_invocations:
                    inv_fn = getattr(self._history, "invocation_handles", None)
                    if callable(inv_fn):
                        inv_handles: Any = inv_fn(rsid, set(summary.discarded_invocations))
                        handles.update(inv_handles)
                desc_fn = getattr(self._history, "descendant_handles", None)
                if callable(desc_fn):
                    for handle in tuple(handles):
                        desc_handles: Any = desc_fn(handle)
                        handles.update(desc_handles)
                tree_fn = getattr(self._history, "tree_handles", None)
                if callable(tree_fn):
                    for child_sid in summary.excluded_children:
                        child_handles: Any = tree_fn(child_sid)
                        handles.update(child_handles)
                session_handles = frozenset(handles)
            if cache is not None:
                if len(cache) >= _MAX_TASK_ROLLBACK_CACHE and rsid not in cache:
                    cache.pop(next(iter(cache)), None)
                cache[rsid] = (stamp, revision, session_handles)
            combined.update(session_handles)
        return frozenset(combined)

    def is_handle_discarded(self, handle: str) -> bool:
        """Return True when ``handle`` (or any ancestor task/session) was rewound away."""
        if not handle:
            return False
        overlay = self._active_overlay
        if overlay is not None and handle in overlay.discarded_handles:
            return True
        if self._history is None:
            return False
        task = self._history.task_snapshot(handle)
        return task is not None and self.is_discarded(task)

    def is_discarded(self, task: Any) -> bool:
        """Return True when ``task`` (or any ancestor task/session) was rewound away."""
        if self._sessions is None and self._active_overlay is None:
            return False
        overlay = self._active_overlay
        current = task
        seen: set[str] = set()
        while current is not None:
            handle = str(getattr(current, "handle", "") or "")
            if not handle or handle in seen:
                break
            seen.add(handle)
            owner = getattr(current, "owner", None)
            owner_sid = str(getattr(owner, "session_id", "") or "")
            invocation_id = str(getattr(current, "invocation_id", "") or "")
            if overlay is not None:
                if handle in overlay.discarded_handles:
                    return True
                if (
                    owner_sid == overlay.session_id
                    and invocation_id
                    and invocation_id in overlay.discarded_invocations
                ):
                    return True
            owner_summary = self._summary(owner_sid)
            if owner_summary is not None and owner_summary.has_discarded_history:
                if handle in owner_summary.discarded_handles:
                    return True
                if invocation_id and invocation_id in owner_summary.discarded_invocations:
                    return True
            if owner_sid and self.is_session_excluded(owner_sid):
                return True
            parent_handle = str(getattr(owner, "parent_handle", "") or "")
            parent = (
                self._history.task_snapshot(parent_handle)
                if parent_handle and self._history is not None
                else None
            )
            if parent is not None:
                parent_owner = getattr(parent, "owner", None)
                parent_sid = str(getattr(parent_owner, "session_id", "") or "")
                if parent_sid and parent_sid != owner_sid:
                    if overlay is not None and parent_sid == overlay.session_id:
                        if self._is_direct_child_discarded_by_overlay(owner_sid):
                            return True
                    else:
                        parent_summary = self._summary(parent_sid)
                        if parent_summary is not None and parent_summary.has_discarded_history:
                            if owner_sid in parent_summary.excluded_children:
                                return True
                            if handle in parent_summary.discarded_handles:
                                return True
                            if (
                                invocation_id
                                and invocation_id in parent_summary.discarded_invocations
                            ):
                                return True
                current = parent
                continue
            # Root-level task without parent_handle: check direct handle/invocation attribution
            # on ancestor sessions in addition to excluded_children checked above.
            if self._sessions is not None:
                parent_sid = _session_parent_id(self._sessions, owner_sid)
                visited_sids = {owner_sid}
                while (
                    parent_sid
                    and parent_sid not in visited_sids
                    and len(visited_sids) <= _MAX_SESSION_PARENT_HOPS
                ):
                    visited_sids.add(parent_sid)
                    parent_summary = self._summary(parent_sid)
                    if parent_summary is not None and parent_summary.has_discarded_history:
                        if handle in parent_summary.discarded_handles:
                            return True
                        if invocation_id and invocation_id in parent_summary.discarded_invocations:
                            return True
                    parent_sid = _session_parent_id(self._sessions, parent_sid)
            break
        return False

    def follow_up_calls(self, task: Any, sid: str) -> dict[int, FollowUp]:
        """Resolve the turn archive once per handle for all notices in this read."""
        key = (sid, task.handle, task.turn)
        if key not in self._follow_ups:
            self._follow_ups[key] = follow_ups(self._history, task, sid)
        return self._follow_ups[key]

    def discarded_input_ids(self, sid: str) -> frozenset[str]:
        """Use active-branch exclusions, including deleted turns whose events expired."""
        summary = self._summary(sid)
        return summary.discarded_input_ids if summary else frozenset()

    def discarded_follow_ups(self, task: Any, sid: str) -> set[int]:
        """Return only the child turns discarded by this specific parent."""
        if not sid or getattr(task, "turn", 1) <= 1 or task.kind != "Subagent":
            return set()
        summary = self._summary(sid)
        if summary is None or not summary.has_discarded_history:
            return set()
        return {
            turn
            for turn, call in self.follow_up_calls(task, sid).items()
            if call.origin in summary.discarded_invocations
        }

    def excluded_child_turns(self, sid: str, child: str) -> ExcludedFollowUps | None:
        """Resolve discarded admissions across every handle in a child transcript."""
        if not sid or sid == child:
            return None
        summary = self._summary(sid)
        if summary is None or not summary.has_discarded_history:
            return None
        return excluded_follow_ups(self._history, sid, child, summary.discarded_invocations)

    def is_mail_discarded(self, item: Any) -> bool:
        """Return True when a task-linked mail item belongs to a rewound task or wait."""
        kind = str(getattr(item, "kind", "") or "")
        if kind not in _ROLLBACK_SCOPED_MAIL_KINDS:
            return False
        handle = str(getattr(item, "handle", "") or "")
        if handle and self.is_handle_discarded(handle):
            return True
        if handle and kind == "task_result" and self._history is not None:
            turn = outcome_turn(handle, item.id)
            if turn > 1:
                task = self._history.task_snapshot(handle)
                return turn in self.discarded_follow_ups(task, item.recipient_session)
        episode = getattr(item, "episode", None)
        waiting_handle = waiting_question_handle(
            kind, episode if isinstance(episode, str) else None
        )
        return bool(waiting_handle and self.is_handle_discarded(waiting_handle))

    def is_mail_record_discarded(self, rec_map: Mapping[str, Any]) -> bool:
        """Return True when a serialized mail event record belongs to a rewound task or wait."""
        kind = str(rec_map.get("kind") or "")
        if kind not in _ROLLBACK_SCOPED_MAIL_KINDS:
            return False
        handle = str(rec_map.get("handle") or "")
        if handle and self.is_handle_discarded(handle):
            return True
        episode = rec_map.get("episode")
        waiting_handle = waiting_question_handle(
            kind, episode if isinstance(episode, str) else None
        )
        return bool(waiting_handle and self.is_handle_discarded(waiting_handle))


def _diff_row_is_discarded_by_summary(
    row: Mapping[str, Any],
    *,
    summary: _SessionTaskRollbackSummary,
) -> bool:
    call_id = str(row.get("call_id") or "")
    if call_id and call_id in summary.discarded_call_ids:
        return True
    turn_id = str(row.get("turn_id") or "")
    if turn_id and turn_id in summary.discarded_turn_ids:
        return True
    message_id = str(row.get("message_id") or "")
    if message_id and message_id in summary.discarded_message_ids:
        return True
    if summary.dropped_artifact_ids:
        after = row.get("after")
        after_aid = str(after.get("artifact_id") or "") if isinstance(after, Mapping) else ""
        row_aid = str(row.get("artifact_id") or "")
        if (after_aid and after_aid in summary.dropped_artifact_ids) or (
            row_aid and row_aid in summary.dropped_artifact_ids
        ):
            return True
    return False


def filter_session_diffs(
    app: Any,
    session: Any,
    diffs: Sequence[dict[str, Any]],
    changes: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Filter live ``/diffs`` rows to the active session family."""
    if not diffs and not changes:
        return list(diffs), list(changes)
    from clio_agent.gact.session_diffs_active import (  # noqa: PLC0415
        project_session_diffs_active,
    )

    return project_session_diffs_active(app, session, diffs, changes)


def _filter_context_usage_metadata(
    meta: Mapping[str, Any],
    scope: ActiveBranchScope | None,
) -> tuple[dict[str, Any], bool]:
    if scope is None or not scope.has_discarded_history or not scope.discarded_turn_ids:
        return dict(meta), False
    usage_by_scope = meta.get("context_usage_by_scope")
    if not isinstance(usage_by_scope, Mapping):
        return dict(meta), False
    kept_usage = {
        scope_key: entry
        for scope_key, entry in usage_by_scope.items()
        if not (
            isinstance(entry, Mapping)
            and str(entry.get("turn_id") or "") in scope.discarded_turn_ids
        )
    }
    if len(kept_usage) == len(usage_by_scope):
        return dict(meta), False
    next_meta = dict(meta)
    if kept_usage:
        next_meta["context_usage_by_scope"] = kept_usage
    else:
        next_meta.pop("context_usage_by_scope", None)
    return next_meta, True


def _active_tree_has_discards(active_tree: Any) -> bool:
    if active_tree is None:
        return False
    return bool(
        active_tree.discarded_sessions
        or active_tree.discarded_artifact_ids
        or active_tree.all_discarded_calls
        or active_tree.all_discarded_turns
        or any(cutoff is not None for cutoff in active_tree.clear_cutoffs.values())
    )


def filter_session_artifact_metadata(
    session_wire: Mapping[str, Any],
    *,
    scope: ActiveBranchScope | None,
    registry: Any = None,
    dropped_artifact_ids: Collection[str] = (),
    rolled_back_heads: Mapping[str, Mapping[str, Any]] | None = None,
    active_tree: Any = None,
) -> tuple[dict[str, Any], bool]:
    """Project active-branch ``session.metadata`` (artifacts + context usage) without mutating stored audit."""
    meta = session_wire.get("metadata")
    if not isinstance(meta, Mapping):
        return dict(session_wire), False
    base_meta, usage_changed = _filter_context_usage_metadata(meta, scope)
    raw_art = base_meta.get("artifacts")
    if not isinstance(raw_art, Mapping):
        if usage_changed:
            return {**session_wire, "metadata": base_meta}, True
        return dict(session_wire), False

    excluded_ids = set(dropped_artifact_ids)
    discarded_turns = scope_discarded_turn_ids(scope) if scope is not None else frozenset()
    if scope is not None and scope.has_discarded_history:
        excluded_ids.update(scope_discarded_artifact_ids(scope))
    if active_tree is not None:
        excluded_ids.update(active_tree.discarded_artifact_ids)
    has_scope_rewinds = scope is not None and scope.has_discarded_history
    has_tree_discards = _active_tree_has_discards(active_tree)
    if (
        not has_scope_rewinds
        and not has_tree_discards
        and not excluded_ids
        and not rolled_back_heads
    ):
        if usage_changed:
            return {**session_wire, "metadata": base_meta}, True
        return dict(session_wire), False

    sid = str(session_wire.get("id") or (scope.session_id if scope is not None else ""))
    wid = str(session_wire.get("workspace_id") or "")

    if has_tree_discards and registry is not None and wid and sid:
        from clio_agent.gact.artifacts.active_projection import (  # noqa: PLC0415
            project_session_artifact_index_active,
        )
        from clio_agent.gact.artifacts.registry_index import produced_by  # noqa: PLC0415

        ws_records = registry.list_for_workspace(wid)
        if any(produced_by(record, {sid}) for record in ws_records):
            rebuilt = project_session_artifact_index_active(
                registry,
                wid,
                sid,
                active_tree,
            )
            if rebuilt != dict(raw_art) or usage_changed:
                next_meta = {**base_meta, "artifacts": rebuilt}
                return {**session_wire, "metadata": next_meta}, True
            return dict(session_wire), False

    if (
        has_scope_rewinds
        and scope is not None
        and registry is not None
        and wid
        and sid
        and (scope.discarded_call_ids or discarded_turns or excluded_ids)
    ):
        from clio_agent.gact.artifacts.registry_index import (  # noqa: PLC0415
            build_session_index,
            produced_by,
        )

        ws_records = registry.list_for_workspace(wid)
        if any(produced_by(record, {sid}) for record in ws_records):
            rebuilt = build_session_index(
                registry,
                wid,
                sid,
                exclude_call_ids=scope.discarded_call_ids,
                exclude_turn_ids=discarded_turns,
                exclude_artifact_ids=excluded_ids,
            )
            if rebuilt != dict(raw_art) or usage_changed:
                next_meta = {**base_meta, "artifacts": rebuilt}
                return {**session_wire, "metadata": next_meta}, True
            return dict(session_wire), False

    raw_names = raw_art.get("names")
    if not isinstance(raw_names, Mapping):
        if usage_changed:
            return {**session_wire, "metadata": base_meta}, True
        return dict(session_wire), False

    kept_names: dict[str, Any] = {}
    removed_count = 0
    changed = usage_changed
    rb_heads = rolled_back_heads or {}
    for name, info in raw_names.items():
        if name in rb_heads:
            replacement = dict(rb_heads[name])
            if not isinstance(info, Mapping) or dict(info) != replacement:
                changed = True
            kept_names[name] = replacement
            continue
        if isinstance(info, Mapping) and str(info.get("id") or "") in excluded_ids:
            removed_count += 1
            changed = True
            continue
        kept_names[name] = info

    if not changed:
        return dict(session_wire), False

    next_art = dict(raw_art)
    next_art["names"] = kept_names
    if isinstance(raw_art.get("count"), int):
        next_art["count"] = max(len(kept_names), raw_art["count"] - removed_count)
    next_meta = {**base_meta, "artifacts": next_art}
    return {**session_wire, "metadata": next_meta}, True


def _filter_artifact_list(
    records: Sequence[Any],
    *,
    cleared_artifact_ids: frozenset[str],
    discarded_calls_by_sid: Mapping[str, frozenset[str]],
    all_discarded_calls: frozenset[str],
    excluded_sessions: frozenset[str],
    dropped_artifact_ids: set[str],
    discarded_turns_by_sid: Mapping[str, frozenset[str]] | None = None,
    all_discarded_turns: frozenset[str] = frozenset(),
    default_wid: str = "",
    workspace_roots: Mapping[str, str] | None = None,
    discarded_paths_by_wid: dict[str, set[str]] | None = None,
    retained_paths_by_wid: dict[str, set[str]] | None = None,
    rolled_back_heads_by_wid: dict[str, dict[str, dict[str, Any]]] | None = None,
) -> tuple[list[Any], bool]:
    kept: list[Any] = []
    changed = False
    roots = workspace_roots or {}

    def _record_path(
        wid: str,
        raw_path: Any,
        *,
        discarded: bool,
    ) -> None:
        if not wid or not isinstance(raw_path, str) or not raw_path.strip():
            return
        rel = _normalize_workspace_relpath(raw_path, roots.get(wid, ""))
        if not rel:
            return
        target = discarded_paths_by_wid if discarded else retained_paths_by_wid
        if target is not None:
            target.setdefault(wid, set()).add(rel)

    for record in records:
        if not isinstance(record, Mapping):
            kept.append(record)
            continue
        rec_wid = str(record.get("workspace_id") or default_wid)
        versions = record.get("versions")
        if isinstance(versions, list):
            kept_versions: list[Any] = []
            dropped_in_record: set[str] = set()
            for ver in versions:
                if isinstance(ver, Mapping) and _artifact_version_is_discarded(
                    ver,
                    cleared_artifact_ids=cleared_artifact_ids,
                    discarded_calls_by_sid=discarded_calls_by_sid,
                    all_discarded_calls=all_discarded_calls,
                    discarded_turns_by_sid=discarded_turns_by_sid,
                    all_discarded_turns=all_discarded_turns,
                    excluded_sessions=excluded_sessions,
                ):
                    aid = str(ver.get("artifact_id") or ver.get("id") or "")
                    if aid:
                        dropped_in_record.add(aid)
                        dropped_artifact_ids.add(aid)
                    _record_path(
                        str(ver.get("workspace_id") or rec_wid),
                        ver.get("path"),
                        discarded=True,
                    )
                else:
                    if isinstance(ver, Mapping):
                        _record_path(
                            str(ver.get("workspace_id") or rec_wid),
                            ver.get("path"),
                            discarded=False,
                        )
                    kept_versions.append(ver)
            if not dropped_in_record:
                kept.append(record)
                continue
            changed = True
            if not kept_versions:
                for key in ("head_artifact_id", "artifact_id", "id"):
                    aid = str(record.get(key) or "")
                    if aid:
                        dropped_artifact_ids.add(aid)
                continue
            updated_record = {**record, "versions": kept_versions}
            version_maps = [v for v in kept_versions if isinstance(v, Mapping)]
            head: Mapping[str, Any] | None = None
            if version_maps:
                head = max(
                    version_maps,
                    key=lambda v: (
                        int(v["version"]) if isinstance(v.get("version"), int) else 0,
                        str(v.get("created_at") or ""),
                    ),
                )
                if "latest_version" in updated_record and isinstance(head.get("version"), int):
                    updated_record["latest_version"] = head["version"]
                if "head_artifact_id" in updated_record and head.get("artifact_id"):
                    updated_record["head_artifact_id"] = str(head["artifact_id"])
                rec_name = str(record.get("name") or "")
                if (
                    rolled_back_heads_by_wid is not None
                    and rec_name
                    and head.get("artifact_id")
                    and isinstance(head.get("version"), int)
                ):
                    rolled_back_heads_by_wid.setdefault(rec_wid, {})[rec_name] = {
                        "v": head["version"],
                        "id": str(head["artifact_id"]),
                        "kind": str(head.get("kind") or record.get("kind") or ""),
                    }
            aliases = record.get("aliases")
            if isinstance(aliases, Mapping):
                kept_numbers = {
                    int(v["version"]) for v in version_maps if isinstance(v.get("version"), int)
                }
                next_aliases: dict[str, Any] = {}
                for alias_key, alias_val in aliases.items():
                    if isinstance(alias_val, int) and not isinstance(alias_val, bool):
                        if alias_val in kept_numbers:
                            next_aliases[alias_key] = alias_val
                    elif str(alias_val or "") not in dropped_in_record:
                        next_aliases[alias_key] = alias_val
                if (
                    "latest" in aliases
                    and head is not None
                    and isinstance(head.get("version"), int)
                    and isinstance(aliases.get("latest"), int)
                    and not isinstance(aliases.get("latest"), bool)
                ):
                    next_aliases["latest"] = head["version"]
                updated_record["aliases"] = next_aliases
            if isinstance(record.get("producing_session_ids"), list):
                updated_record["producing_session_ids"] = sorted(
                    {
                        str((v.get("producer") or {}).get("session_id") or "")
                        for v in version_maps
                        if isinstance(v.get("producer"), Mapping)
                    }
                    - {""}
                )
            kept.append(updated_record)
            continue
        if _artifact_version_is_discarded(
            record,
            cleared_artifact_ids=cleared_artifact_ids,
            discarded_calls_by_sid=discarded_calls_by_sid,
            all_discarded_calls=all_discarded_calls,
            discarded_turns_by_sid=discarded_turns_by_sid,
            all_discarded_turns=all_discarded_turns,
            excluded_sessions=excluded_sessions,
        ):
            changed = True
            for key in ("artifact_id", "id", "head_artifact_id"):
                aid = str(record.get(key) or "")
                if aid:
                    dropped_artifact_ids.add(aid)
            _record_path(rec_wid, record.get("path"), discarded=True)
            continue
        _record_path(rec_wid, record.get("path"), discarded=False)
        kept.append(record)
    return kept, changed


_EXPORT_PRIVATE_METADATA_KEYS: frozenset[str] = frozenset(
    {
        "last_rollback",
        "rollback_history",
    }
)
_EXPORT_PRIVATE_EXTERNAL_AGENT_KEYS: frozenset[str] = frozenset(
    {
        "command_profile",
        "rewind_seed",
        "last_rewind",
        "pending_rewind",
    }
)


def strip_export_session_metadata(session_wire: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Keep local peer commands, rewind pointers, and rollback logs out of portable exports."""
    from clio_agent.gact.sessions import strip_private_session_metadata  # noqa: PLC0415

    updated, changed = strip_private_session_metadata(session_wire)
    metadata = updated.get("metadata")
    if not isinstance(metadata, Mapping):
        return updated, changed
    next_meta: dict[str, Any] | None = None
    if not _EXPORT_PRIVATE_METADATA_KEYS.isdisjoint(metadata):
        next_meta = {
            key: value
            for key, value in metadata.items()
            if key not in _EXPORT_PRIVATE_METADATA_KEYS
        }
        changed = True
    current_meta = next_meta if next_meta is not None else metadata
    binding = current_meta.get("external_agent")
    if isinstance(binding, Mapping) and not _EXPORT_PRIVATE_EXTERNAL_AGENT_KEYS.isdisjoint(binding):
        base = dict(current_meta)
        base["external_agent"] = {
            key: value
            for key, value in binding.items()
            if key not in _EXPORT_PRIVATE_EXTERNAL_AGENT_KEYS
        }
        next_meta = base
        changed = True
    if next_meta is not None:
        updated["metadata"] = next_meta
    return updated, changed


def _strip_private_metadata_from_session_list(
    rows: Sequence[Any], excluded: frozenset[str]
) -> tuple[list[Any], bool]:
    cleaned: list[Any] = []
    changed = False
    for item in rows:
        if isinstance(item, Mapping):
            if str(item.get("id") or "") in excluded:
                changed = True
                continue
            next_item, item_changed = strip_export_session_metadata(item)
            cleaned.append(next_item if item_changed else item)
            changed = changed or item_changed
        else:
            cleaned.append(item)
    return cleaned, changed


def _strip_private_metadata_from_snapshot_payload(
    payload: Mapping[str, Any], excluded: frozenset[str]
) -> tuple[dict[str, Any], bool]:
    updated, changed = strip_export_session_metadata(payload)
    nested_session = updated.get("session")
    if isinstance(nested_session, Mapping):
        if str(nested_session.get("id") or "") in excluded:
            del updated["session"]
            changed = True
        else:
            cleaned_session, session_changed = strip_export_session_metadata(nested_session)
            if session_changed:
                updated["session"] = cleaned_session
                changed = True
    nested_sessions = updated.get("sessions")
    if isinstance(nested_sessions, list):
        cleaned_sessions, list_changed = _strip_private_metadata_from_session_list(
            nested_sessions, excluded
        )
        if list_changed:
            updated["sessions"] = cleaned_sessions
            removed = len(nested_sessions) - len(cleaned_sessions)
            if removed and isinstance(updated.get("total"), int):
                updated["total"] = max(len(cleaned_sessions), updated["total"] - removed)
            changed = True
    nested_child_ids = updated.get("child_session_ids")
    if excluded and isinstance(nested_child_ids, list):
        cleaned_child_ids = [
            cid for cid in nested_child_ids if not (isinstance(cid, str) and cid in excluded)
        ]
        if len(cleaned_child_ids) != len(nested_child_ids):
            updated["child_session_ids"] = cleaned_child_ids
            changed = True
    return updated, changed


def _filter_session_wire_metadata(
    session_wire: Mapping[str, Any],
    *,
    scopes: Mapping[str, ActiveBranchScope],
    registry: Any,
    dropped_artifact_ids: Collection[str],
    rolled_back_heads_by_wid: Mapping[str, Mapping[str, Mapping[str, Any]]],
    active_tree: Any = None,
) -> tuple[dict[str, Any], bool]:
    sid = str(session_wire.get("id") or "")
    wid = str(session_wire.get("workspace_id") or "")
    scope = scopes.get(sid)
    rb_heads = rolled_back_heads_by_wid.get(wid) or rolled_back_heads_by_wid.get("")
    return filter_session_artifact_metadata(
        session_wire,
        scope=scope,
        registry=registry,
        dropped_artifact_ids=dropped_artifact_ids,
        rolled_back_heads=rb_heads,
        active_tree=active_tree,
    )


def _filter_session_list_metadata(
    rows: Sequence[Any],
    *,
    scopes: Mapping[str, ActiveBranchScope],
    registry: Any,
    dropped_artifact_ids: Collection[str],
    rolled_back_heads_by_wid: Mapping[str, Mapping[str, Mapping[str, Any]]],
    active_tree: Any = None,
) -> tuple[list[Any], bool]:
    cleaned: list[Any] = []
    changed = False
    for item in rows:
        if isinstance(item, Mapping):
            next_item, item_changed = _filter_session_wire_metadata(
                item,
                scopes=scopes,
                registry=registry,
                dropped_artifact_ids=dropped_artifact_ids,
                rolled_back_heads_by_wid=rolled_back_heads_by_wid,
                active_tree=active_tree,
            )
            cleaned.append(next_item if item_changed else item)
            changed = changed or item_changed
        else:
            cleaned.append(item)
    return cleaned, changed


def _collect_workspace_roots(
    snapshot: Mapping[str, Any],
    raw_responses: Mapping[str, Any],
    app: Any,
) -> dict[str, str]:
    roots: dict[str, str] = {}
    ws_store = getattr(getattr(app, "state", None), "workspaces", None)
    if ws_store is not None:
        list_fn = getattr(ws_store, "list", None) or getattr(ws_store, "list_all", None)
        if callable(list_fn):
            ws_items = list_fn()
            if isinstance(ws_items, Sequence):
                for ws in ws_items:
                    wid = str(getattr(ws, "id", "") or "")
                    root = str(getattr(ws, "root_path", "") or "")
                    if wid and root:
                        roots[wid] = root
    top_ws = snapshot.get("workspace")
    if isinstance(top_ws, Mapping):
        wid = str(top_ws.get("id") or "")
        root = str(top_ws.get("root_path") or "")
        if wid and root and wid not in roots:
            roots[wid] = root
    sess_objs: list[Any] = [snapshot.get("session")]
    top_sessions = snapshot.get("sessions")
    if isinstance(top_sessions, list):
        sess_objs.extend(top_sessions)
    for sess_obj in sess_objs:
        if isinstance(sess_obj, Mapping):
            wid = str(sess_obj.get("workspace_id") or "")
            if wid and wid not in roots:
                roots[wid] = ""
    for key, entry in raw_responses.items():
        if isinstance(key, str):
            url_wid = _snapshot_url_workspace_id(key)
            if url_wid and url_wid not in roots:
                roots[url_wid] = ""
        if not isinstance(entry, Mapping):
            continue
        payload = entry.get("json")
        if isinstance(payload, list):
            for ws in payload:
                if isinstance(ws, Mapping):
                    wid = str(ws.get("id") or "")
                    root = str(ws.get("root_path") or "")
                    if wid and root and not roots.get(wid):
                        roots[wid] = root
            continue
        if not isinstance(payload, Mapping):
            continue
        ws_list = payload.get("workspaces")
        if isinstance(ws_list, list):
            for ws in ws_list:
                if isinstance(ws, Mapping):
                    wid = str(ws.get("id") or "")
                    root = str(ws.get("root_path") or "")
                    if wid and root and not roots.get(wid):
                        roots[wid] = root
        elif isinstance(payload.get("workspace"), Mapping):
            ws = payload["workspace"]
            wid = str(ws.get("id") or "")
            root = str(ws.get("root_path") or "")
            if wid and root and not roots.get(wid):
                roots[wid] = root
        elif payload.get("id") and payload.get("root_path"):
            wid = str(payload.get("id") or "")
            root = str(payload.get("root_path") or "")
            if wid and root and not roots.get(wid):
                roots[wid] = root
    if ws_store is not None:
        get_ws = getattr(ws_store, "get", None)
        if callable(get_ws):
            for wid, root in list(roots.items()):
                if root:
                    continue
                ws = get_ws(wid)
                ws_root = str(getattr(ws, "root_path", "") or "") if ws is not None else ""
                if ws_root:
                    roots[wid] = ws_root
    return roots


def _state_dir_workspace_relpath(raw_path: str, state_root: str) -> str:
    if not state_root:
        return ""
    rel = _normalize_workspace_relpath(raw_path, state_root)
    return f".clio-agent/local/{rel}" if rel else ""


def _collect_registry_artifact_paths(
    *,
    app: Any,
    registry: Any,
    workspace_roots: Mapping[str, str],
    cleared_artifact_ids: frozenset[str],
    discarded_calls_by_sid: Mapping[str, frozenset[str]],
    all_discarded_calls: frozenset[str],
    excluded_sessions: frozenset[str],
    discarded_paths_by_wid: dict[str, set[str]],
    retained_paths_by_wid: dict[str, set[str]],
    dropped_artifact_ids: set[str],
    discarded_turns_by_sid: Mapping[str, frozenset[str]] | None = None,
    all_discarded_turns: frozenset[str] = frozenset(),
) -> None:
    if registry is None or not workspace_roots:
        return
    from clio_agent.gact.artifacts.storage import (  # noqa: PLC0415
        resolve_owned_artifact_path,
        resolve_workspace_state_artifact_path,
    )
    from clio_agent.paths import workspace_state_dir  # noqa: PLC0415

    for wid, ws_root in workspace_roots.items():
        ws_root_path = Path(ws_root).expanduser() if ws_root else None
        state_root = str(workspace_state_dir(ws_root_path)) if ws_root_path is not None else ""
        for record in registry.list_for_workspace(wid):
            for ver in record.versions:
                is_disc = artifact_version_is_discarded(
                    ver,
                    discarded_artifact_ids=cleared_artifact_ids,
                    discarded_calls_by_sid=discarded_calls_by_sid,
                    all_discarded_calls=all_discarded_calls,
                    discarded_turns_by_sid=discarded_turns_by_sid,
                    all_discarded_turns=all_discarded_turns,
                    excluded_sessions=excluded_sessions,
                )
                if is_disc and ver.artifact_id:
                    dropped_artifact_ids.add(ver.artifact_id)
                relpaths: set[str] = set()
                candidate_paths: list[str] = []
                if ver.path:
                    candidate_paths.append(str(ver.path))
                if ws_root_path is not None:
                    if app is not None:
                        owned = resolve_owned_artifact_path(app, ver, workspace_root=ws_root_path)
                        if owned is not None:
                            candidate_paths.append(str(owned))
                    managed = resolve_workspace_state_artifact_path(
                        ver, workspace_root=ws_root_path
                    )
                    if managed is not None:
                        candidate_paths.append(str(managed))
                for raw_candidate in candidate_paths:
                    rel = _normalize_workspace_relpath(raw_candidate, ws_root)
                    if rel:
                        relpaths.add(rel)
                    state_rel = _state_dir_workspace_relpath(raw_candidate, state_root)
                    if state_rel:
                        relpaths.add(state_rel)
                target = discarded_paths_by_wid if is_disc else retained_paths_by_wid
                if relpaths:
                    target.setdefault(wid, set()).update(relpaths)


def _prune_repo_map_tree(
    node: Mapping[str, Any],
    *,
    ws_root: str,
    discarded_only_keys: frozenset[str],
    case_insensitive: bool,
    excluded_sessions: frozenset[str],
    rewound_scopes: Mapping[str, ActiveBranchScope],
    discarded_spills_by_sid: Mapping[str, frozenset[str]],
    retained_tool_outputs: Mapping[str, ReferencedToolOutputs] | None,
) -> tuple[dict[str, Any], bool]:
    raw_children = node.get("children")
    if not isinstance(raw_children, list):
        return dict(node), False
    kept_children: list[Any] = []
    changed = False
    for child in raw_children:
        if not isinstance(child, Mapping):
            kept_children.append(child)
            continue
        norm_p = _normalize_workspace_relpath(str(child.get("path") or ""), ws_root)
        if _should_drop_workspace_entry(
            norm_path=norm_p,
            entry_type=str(child.get("type") or "file"),
            discarded_only_keys=discarded_only_keys,
            case_insensitive=case_insensitive,
            excluded_sessions=excluded_sessions,
            rewound_scopes=rewound_scopes,
            discarded_spills_by_sid=discarded_spills_by_sid,
            retained_tool_outputs=retained_tool_outputs,
        ):
            changed = True
            continue
        if isinstance(child.get("children"), list):
            next_child, child_changed = _prune_repo_map_tree(
                child,
                ws_root=ws_root,
                discarded_only_keys=discarded_only_keys,
                case_insensitive=case_insensitive,
                excluded_sessions=excluded_sessions,
                rewound_scopes=rewound_scopes,
                discarded_spills_by_sid=discarded_spills_by_sid,
                retained_tool_outputs=retained_tool_outputs,
            )
            if child_changed:
                changed = True
                kept_children.append(next_child)
                continue
        kept_children.append(child)
    if not changed:
        return dict(node), False
    return {**node, "children": kept_children}, True


def _should_drop_workspace_entry(
    *,
    norm_path: str,
    entry_type: str,
    discarded_only_keys: frozenset[str],
    case_insensitive: bool,
    excluded_sessions: frozenset[str],
    rewound_scopes: Mapping[str, ActiveBranchScope],
    discarded_spills_by_sid: Mapping[str, frozenset[str]],
    retained_tool_outputs: Mapping[str, ReferencedToolOutputs] | None,
) -> bool:
    if not norm_path:
        return False
    if _path_key(norm_path, case_insensitive=case_insensitive) in discarded_only_keys:
        return True
    if not norm_path.startswith(_SPILL_PREFIX):
        return False
    rest = norm_path[len(_SPILL_PREFIX) :]
    if not rest:
        return False
    parts = rest.split("/", 1)
    entry_sid = parts[0]
    rel_in_sid = parts[1] if len(parts) > 1 else ""
    if entry_sid in excluded_sessions:
        return True
    scope = rewound_scopes.get(entry_sid)
    if scope is None or not rel_in_sid:
        return False
    rel_key = _path_key(rel_in_sid, case_insensitive=case_insensitive)
    refs = retained_tool_outputs.get(entry_sid) if retained_tool_outputs is not None else None
    if refs is not None:
        retained_keys = {
            _path_key(p.replace("\\", "/"), case_insensitive=case_insensitive)
            for p in refs.owned_relative_paths
        }
        if rel_key in retained_keys:
            return False
    discarded_keys = {
        _path_key(p.replace("\\", "/"), case_insensitive=case_insensitive)
        for p in discarded_spills_by_sid.get(entry_sid, frozenset())
    }
    if rel_key in discarded_keys:
        return True
    if spill_filename_matches_discarded_call(
        rel_in_sid, scope.discarded_call_ids, case_insensitive=case_insensitive
    ):
        return True
    if refs is not None and entry_type == "file" and not refs.has_unspecified_store_reference:
        return True
    return False


def _query_flag_true(query: str, name: str) -> bool:
    values = parse_qs(query).get(name)
    if not values:
        return False
    return values[-1].strip().lower() in {"1", "true", "yes", "on"}


def _failure_is_dropped_by_active_scope(
    raw_path: str,
    *,
    rewound_scopes: Mapping[str, ActiveBranchScope],
    excluded_sessions: frozenset[str],
    dropped_artifact_ids: set[str],
    shared_reads: SharedVisualReads,
    workspace_roots: Mapping[str, str],
    discarded_only_keys_by_wid: Mapping[str, frozenset[str]],
    discarded_spills_by_sid: Mapping[str, frozenset[str]],
    retained_tool_outputs: Mapping[str, ReferencedToolOutputs] | None,
) -> bool:
    if not raw_path:
        return False
    url_sid = _snapshot_url_session_id(raw_path)
    if url_sid in excluded_sessions:
        return True
    if url_sid in rewound_scopes and _is_audit_trace_snapshot_key(raw_path):
        return True
    parts = raw_path.split(" ", 2)
    if len(parts) > 1 and parts[0].isalpha():
        method, url = parts[0], parts[1]
    else:
        method, url = "GET", parts[0]
    if dropped_artifact_ids and "/v1/artifacts/" in url:
        rest = url.split("/v1/artifacts/", 1)[1]
        aid = unquote(rest.split("/", 1)[0].split("?", 1)[0])
        sub = "/" + rest.split("/", 1)[1].split("?", 1)[0] if "/" in rest else ""
        is_viewer_read = (method == "GET" and sub == "/bytes") or (
            method == "POST" and sub == "/table-query"
        )
        if aid in dropped_artifact_ids and not (
            aid in shared_reads.artifact_ids and is_viewer_read
        ):
            return True
    url_wid = _snapshot_url_workspace_id(raw_path)
    if url_wid and "/files/read" in url:
        if raw_path.removeprefix("GET ") in shared_reads.paths:
            return False
        read_candidates = list(parse_qs(urlsplit(url).query).get("path") or [])
        ws_root = workspace_roots.get(url_wid, "")
        ci = _workspace_case_insensitive(ws_root)
        if any(
            _should_drop_workspace_entry(
                norm_path=_normalize_workspace_relpath(raw_candidate, ws_root),
                entry_type="file",
                discarded_only_keys=discarded_only_keys_by_wid.get(url_wid, frozenset()),
                case_insensitive=ci,
                excluded_sessions=excluded_sessions,
                rewound_scopes=rewound_scopes,
                discarded_spills_by_sid=discarded_spills_by_sid,
                retained_tool_outputs=retained_tool_outputs,
            )
            for raw_candidate in read_candidates
        ):
            return True
    return False


def filter_snapshot_for_active_branch(
    snapshot: Mapping[str, Any],
    *,
    scopes: Mapping[str, ActiveBranchScope],
    excluded_ids_by_session: Mapping[str, frozenset[str]] | None = None,
    excluded_session_ids: frozenset[str] = frozenset(),
    shared_reads: SharedVisualReads | None = None,
    app: Any = None,
    registry: Any = None,
    retained_tool_outputs: Mapping[str, ReferencedToolOutputs] | None = None,
    retained_context_files: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Strip inactive sessions, rolled-back items and private metadata from export snapshots."""
    shared_reads = shared_reads or SharedVisualReads()
    updated_snapshot, changed = _strip_private_metadata_from_snapshot_payload(
        snapshot, excluded_session_ids
    )
    surfaces = updated_snapshot.get("sessions")
    if excluded_session_ids and isinstance(surfaces, Mapping):
        updated_snapshot["sessions"] = {
            sid: rows for sid, rows in surfaces.items() if sid not in excluded_session_ids
        }
    failures = updated_snapshot.get("failures")
    if excluded_session_ids and isinstance(failures, list):
        updated_snapshot["failures"] = [
            row
            for row in failures
            if not isinstance(row, Mapping)
            or _snapshot_url_session_id(str(row.get("path") or "")) not in excluded_session_ids
        ]

    raw_responses = updated_snapshot.get("responses")
    rewound_scopes = {sid: sc for sid, sc in scopes.items() if sc.has_discarded_history}
    excluded_map: Mapping[str, frozenset[str]] = excluded_ids_by_session or {}
    root_sid = next(iter(scopes), "")
    if not isinstance(raw_responses, Mapping):
        if rewound_scopes or excluded_session_ids:
            from clio_agent.gact.artifacts.active_projection import (  # noqa: PLC0415
                build_active_artifact_tree_from_scopes,
            )

            no_resp_tree = build_active_artifact_tree_from_scopes(
                root_sid,
                scopes,
                discarded_sessions=excluded_session_ids,
            )
            top_session = updated_snapshot.get("session")
            if isinstance(top_session, Mapping):
                next_top, top_changed = _filter_session_wire_metadata(
                    top_session,
                    scopes=scopes,
                    registry=registry,
                    dropped_artifact_ids=(),
                    rolled_back_heads_by_wid={},
                    active_tree=no_resp_tree,
                )
                if top_changed:
                    updated_snapshot["session"] = next_top
            top_sessions = updated_snapshot.get("sessions")
            if isinstance(top_sessions, list):
                next_list, list_changed = _filter_session_list_metadata(
                    top_sessions,
                    scopes=scopes,
                    registry=registry,
                    dropped_artifact_ids=(),
                    rolled_back_heads_by_wid={},
                    active_tree=no_resp_tree,
                )
                if list_changed:
                    updated_snapshot["sessions"] = next_list
        return updated_snapshot

    all_discarded_handles = frozenset().union(
        *(sc.discarded_task_handles for sc in rewound_scopes.values())
    )
    all_discarded_invocations = frozenset().union(
        *(
            sc.discarded_message_ids
            | sc.discarded_turn_ids
            | sc.unobserved_discarded_turn_ids
            | sc.discarded_call_ids
            for sc in rewound_scopes.values()
        )
    )
    discarded_calls_by_sid = {
        sid: sc.discarded_call_ids for sid, sc in rewound_scopes.items() if sc.discarded_call_ids
    }
    all_discarded_calls = frozenset().union(*discarded_calls_by_sid.values())
    discarded_turns_by_sid = {
        sid: turns for sid, sc in rewound_scopes.items() if (turns := scope_discarded_turn_ids(sc))
    }
    all_discarded_turns = frozenset().union(*discarded_turns_by_sid.values())

    workspace_roots = _collect_workspace_roots(updated_snapshot, raw_responses, app)
    discarded_paths_by_wid: dict[str, set[str]] = {}
    retained_paths_by_wid: dict[str, set[str]] = {}
    rolled_back_heads_by_wid: dict[str, dict[str, dict[str, Any]]] = {}
    discarded_artifact_ids = frozenset().union(
        *(scope_discarded_artifact_ids(sc) for sc in rewound_scopes.values())
    )
    dropped_artifact_ids = set(discarded_artifact_ids)

    if rewound_scopes or excluded_session_ids:
        _collect_registry_artifact_paths(
            app=app,
            registry=registry,
            workspace_roots=workspace_roots,
            cleared_artifact_ids=discarded_artifact_ids,
            discarded_calls_by_sid=discarded_calls_by_sid,
            all_discarded_calls=all_discarded_calls,
            discarded_turns_by_sid=discarded_turns_by_sid,
            all_discarded_turns=all_discarded_turns,
            excluded_sessions=excluded_session_ids,
            discarded_paths_by_wid=discarded_paths_by_wid,
            retained_paths_by_wid=retained_paths_by_wid,
            dropped_artifact_ids=dropped_artifact_ids,
        )
        if retained_context_files:
            for wid, ctx_rows in retained_context_files.items():
                ws_root = workspace_roots.get(wid, "")
                for ctx in ctx_rows:
                    if not isinstance(ctx, Mapping):
                        continue
                    for pkey in ("path", "relative_path", "filepath"):
                        raw_p = ctx.get(pkey)
                        if isinstance(raw_p, str) and raw_p.strip():
                            rel = _normalize_workspace_relpath(raw_p, ws_root)
                            if rel:
                                retained_paths_by_wid.setdefault(wid, set()).add(rel)

    updated_responses: dict[str, Any] = {}
    missing_logs: list[dict[str, str]] = []

    for key, entry in raw_responses.items():
        if not isinstance(key, str) or not isinstance(entry, Mapping):
            updated_responses[key] = entry
            continue
        url_sid = _snapshot_url_session_id(key)
        if url_sid in excluded_session_ids:
            changed = True
            continue
        if url_sid in rewound_scopes and _is_audit_trace_snapshot_key(key):
            changed = True
            continue
        alias = entry.get("same_as")
        if (
            isinstance(alias, str)
            and (source_sid := _snapshot_url_session_id(alias)) in excluded_session_ids
        ):
            changed = True
            if url_sid in scopes and key == f"GET /v1/sessions/{url_sid}/science-log":
                source_key = f"GET /v1/sessions/{source_sid}/science-log"
                response = retained_science_log_response(
                    app,
                    url_sid,
                    source_sid,
                    raw_responses.get(alias) if alias == source_key else None,
                    scopes,
                )
                updated_responses[key] = response
                if "error" in response:
                    missing_logs.append(
                        {"path": key.removeprefix("GET "), "message": response["error"]["message"]}
                    )
            continue
        payload = entry.get("json")
        if not isinstance(payload, Mapping):
            updated_responses[key] = entry
            continue
        if (
            url_sid in scopes
            and key == f"GET /v1/sessions/{url_sid}/science-log"
            and (rewound_scopes or excluded_session_ids)
        ):
            from clio_agent.gact.science_log.active_branch import (  # noqa: PLC0415
                active_science_log_view,
            )

            refreshed_log, _ = active_science_log_view(
                app, url_sid, scopes, excluded_sessions=excluded_session_ids
            )
            if refreshed_log != payload:
                changed = True
                updated_responses[key] = {**entry, "json": refreshed_log}
                continue
        updated_payload, entry_changed = _strip_private_metadata_from_snapshot_payload(
            payload, excluded_session_ids
        )

        # 1. Interactions lists (/v1/sessions/{sid}/interactions)
        # Classify supplied snapshot rows directly against each owning session's active scope
        # so replaying an older saved snapshot cannot retain rolled-back permissions/code.
        if isinstance(payload.get("interactions"), list) and (
            excluded_map or rewound_scopes or excluded_session_ids
        ):
            _, _, query = key.partition("?")
            payload_inc = payload.get("include_children")
            query_inc = _query_flag_true(query, "include_children")
            include_children = (
                (payload_inc or query_inc) if isinstance(payload_inc, bool) else query_inc
            )
            url_excluded = excluded_map.get(url_sid, frozenset())
            filtered: list[Any] = []
            omitted_unattributable_rows = False
            for item in payload["interactions"]:
                if not isinstance(item, Mapping):
                    if include_children and (excluded_session_ids or rewound_scopes):
                        omitted_unattributable_rows = True
                        continue
                    filtered.append(item)
                    continue
                iid = str(item.get("id") or "")
                raw_owner = str(item.get("owner_session_id") or "").strip()
                attended_sid = str(item.get("attended_session_id") or "").strip()
                if include_children and not raw_owner and (excluded_session_ids or rewound_scopes):
                    # Never guess url_sid ownership for an unattributed row in a
                    # multi-session capture when children are excluded or rewound.
                    omitted_unattributable_rows = True
                    continue
                owner_sid = raw_owner or url_sid
                if (owner_sid and owner_sid in excluded_session_ids) or (
                    attended_sid and attended_sid in excluded_session_ids
                ):
                    continue
                if include_children and owner_sid and owner_sid not in scopes:
                    continue
                if iid and (iid in url_excluded or iid in excluded_map.get(owner_sid, frozenset())):
                    continue
                item_scope = rewound_scopes.get(owner_sid) or (
                    None if include_children else rewound_scopes.get(url_sid)
                )
                if (
                    item_scope is not None
                    and _classify_interaction_row(item_scope, item, preserve_live_pending=False)
                    != "active"
                ):
                    continue
                filtered.append(item)
            if len(filtered) != len(payload["interactions"]):
                entry_changed = True
                updated_payload["interactions"] = filtered
                if isinstance(payload.get("total"), int):
                    updated_payload["total"] = len(filtered)
            if omitted_unattributable_rows:
                notice = (
                    "Some captured interactions omitted owner_session_id and were "
                    "omitted during export because their active-branch or child "
                    "ownership could not be verified."
                )
                existing_deg = updated_payload.get("degradations")
                deg_list = list(existing_deg) if isinstance(existing_deg, list) else []
                deg_list.append(
                    {
                        "reason": "archive_unattributable_interactions_omitted",
                        "owner_session_id": url_sid,
                        "detail": notice,
                    }
                )
                updated_payload["degradations"] = deg_list
                missing_logs.append({"path": key.removeprefix("GET "), "message": notice})
                entry_changed = True

        # 2. Task & process lists (/tasks/query, /async-processes, /tasks/observe) & single-task rows
        if all_discarded_handles and _observe_key_is_discarded(key, all_discarded_handles):
            changed = True
            continue
        if isinstance(payload.get("tasks"), list) and (
            all_discarded_handles or all_discarded_invocations or excluded_session_ids
        ):
            filtered_tasks = [
                item
                for item in payload["tasks"]
                if not (
                    isinstance(item, Mapping)
                    and _snapshot_task_is_discarded(
                        item,
                        url_sid=url_sid,
                        rewound_scopes=rewound_scopes,
                        all_discarded_handles=all_discarded_handles,
                        all_discarded_invocations=all_discarded_invocations,
                        excluded_sessions=excluded_session_ids,
                    )
                )
            ]
            if len(filtered_tasks) != len(payload["tasks"]):
                removed_tasks = len(payload["tasks"]) - len(filtered_tasks)
                entry_changed = True
                updated_payload["tasks"] = filtered_tasks
                if isinstance(payload.get("total"), int):
                    updated_payload["total"] = max(
                        len(filtered_tasks), payload["total"] - removed_tasks
                    )
            if isinstance(payload.get("views"), Mapping) and all_discarded_handles:
                filtered_views = {
                    handle: evidence
                    for handle, evidence in payload["views"].items()
                    if handle not in all_discarded_handles
                }
                if len(filtered_views) != len(payload["views"]):
                    entry_changed = True
                    if filtered_views:
                        updated_payload["views"] = filtered_views
                    else:
                        updated_payload.pop("views", None)
        elif (
            ("/tasks/" in key or "/agent-tasks/" in key)
            and (all_discarded_handles or all_discarded_invocations or excluded_session_ids)
            and _snapshot_task_is_discarded(
                payload,
                url_sid=url_sid,
                rewound_scopes=rewound_scopes,
                all_discarded_handles=all_discarded_handles,
                all_discarded_invocations=all_discarded_invocations,
                excluded_sessions=excluded_session_ids,
            )
        ):
            changed = True
            continue

        if isinstance(payload.get("processes"), list) and (
            all_discarded_handles or all_discarded_invocations or excluded_session_ids
        ):
            filtered_processes = [
                item
                for item in payload["processes"]
                if not (
                    isinstance(item, Mapping)
                    and _snapshot_task_is_discarded(
                        item,
                        url_sid=url_sid,
                        rewound_scopes=rewound_scopes,
                        all_discarded_handles=all_discarded_handles,
                        all_discarded_invocations=all_discarded_invocations,
                        excluded_sessions=excluded_session_ids,
                    )
                )
            ]
            if len(filtered_processes) != len(payload["processes"]):
                removed_processes = len(payload["processes"]) - len(filtered_processes)
                entry_changed = True
                updated_payload["processes"] = filtered_processes
                if isinstance(payload.get("total"), int):
                    updated_payload["total"] = max(
                        len(filtered_processes), payload["total"] - removed_processes
                    )

        # 3. Artifact lists (/artifacts -> artifacts[], used[])
        if (
            discarded_calls_by_sid
            or discarded_turns_by_sid
            or excluded_session_ids
            or discarded_artifact_ids
        ):
            art_url_wid = _snapshot_url_workspace_id(key)
            for list_key in ("artifacts", "used"):
                raw_list = payload.get(list_key)
                if isinstance(raw_list, list):
                    kept_list, list_changed = _filter_artifact_list(
                        raw_list,
                        cleared_artifact_ids=discarded_artifact_ids,
                        discarded_calls_by_sid=discarded_calls_by_sid,
                        all_discarded_calls=all_discarded_calls,
                        discarded_turns_by_sid=discarded_turns_by_sid,
                        all_discarded_turns=all_discarded_turns,
                        excluded_sessions=excluded_session_ids,
                        dropped_artifact_ids=dropped_artifact_ids,
                        default_wid=art_url_wid,
                        workspace_roots=workspace_roots,
                        discarded_paths_by_wid=discarded_paths_by_wid,
                        retained_paths_by_wid=retained_paths_by_wid,
                        rolled_back_heads_by_wid=rolled_back_heads_by_wid,
                    )
                    if list_changed:
                        entry_changed = True
                        updated_payload[list_key] = kept_list
                        if list_key == "artifacts" and isinstance(payload.get("count"), int):
                            updated_payload["count"] = len(kept_list)
            if (
                "/v1/artifacts/" in key
                and isinstance(payload.get("producer"), Mapping)
                and _artifact_version_is_discarded(
                    payload,
                    cleared_artifact_ids=discarded_artifact_ids,
                    discarded_calls_by_sid=discarded_calls_by_sid,
                    all_discarded_calls=all_discarded_calls,
                    discarded_turns_by_sid=discarded_turns_by_sid,
                    all_discarded_turns=all_discarded_turns,
                    excluded_sessions=excluded_session_ids,
                )
            ):
                changed = True
                for id_key in ("artifact_id", "id"):
                    aid = str(payload.get(id_key) or "")
                    if aid:
                        dropped_artifact_ids.add(aid)
                wid = str(payload.get("workspace_id") or "")
                raw_p = payload.get("path")
                if wid and isinstance(raw_p, str) and raw_p.strip():
                    rel = _normalize_workspace_relpath(raw_p, workspace_roots.get(wid, ""))
                    if rel:
                        discarded_paths_by_wid.setdefault(wid, set()).add(rel)
                continue

        if entry_changed:
            changed = True
            updated_responses[key] = {**entry, "json": updated_payload}
        else:
            updated_responses[key] = entry

    # Compute exact per-workspace discarded-only file paths (discarded minus any retained version
    # or active context file, so legitimate files are never hidden).
    discarded_only_keys_by_wid: dict[str, frozenset[str]] = {}
    for wid, disc_paths in discarded_paths_by_wid.items():
        ci = _workspace_case_insensitive(workspace_roots.get(wid, ""))
        retained_keys = {
            _path_key(p, case_insensitive=ci) for p in retained_paths_by_wid.get(wid, ())
        }
        disc_only = {
            _path_key(p, case_insensitive=ci)
            for p in disc_paths
            if _path_key(p, case_insensitive=ci) not in retained_keys
        }
        if disc_only:
            discarded_only_keys_by_wid[wid] = frozenset(disc_only)

    discarded_spills_by_sid = {
        sid: frozenset(discarded_tool_outputs(sc).owned_relative_paths)
        for sid, sc in rewound_scopes.items()
    }

    # Pass 2: drop discarded-only workspace file listing entries / cached file reads,
    # dropped single-artifact responses, and stale session.metadata.artifacts entries.
    if dropped_artifact_ids or discarded_only_keys_by_wid or rewound_scopes or excluded_session_ids:
        active_tree: Any = None
        if rewound_scopes or excluded_session_ids or dropped_artifact_ids:
            from clio_agent.gact.artifacts.active_projection import (  # noqa: PLC0415
                build_active_artifact_tree_from_scopes,
            )

            active_tree = build_active_artifact_tree_from_scopes(
                root_sid,
                scopes,
                discarded_sessions=excluded_session_ids,
                extra_discarded_artifact_ids=dropped_artifact_ids,
            )
        top_session = updated_snapshot.get("session")
        if isinstance(top_session, Mapping):
            next_top, top_changed = _filter_session_wire_metadata(
                top_session,
                scopes=scopes,
                registry=registry,
                dropped_artifact_ids=dropped_artifact_ids,
                rolled_back_heads_by_wid=rolled_back_heads_by_wid,
                active_tree=active_tree,
            )
            if top_changed:
                updated_snapshot["session"] = next_top
                changed = True
        top_sessions = updated_snapshot.get("sessions")
        if isinstance(top_sessions, list):
            next_list, list_changed = _filter_session_list_metadata(
                top_sessions,
                scopes=scopes,
                registry=registry,
                dropped_artifact_ids=dropped_artifact_ids,
                rolled_back_heads_by_wid=rolled_back_heads_by_wid,
                active_tree=active_tree,
            )
            if list_changed:
                updated_snapshot["sessions"] = next_list
                changed = True

        tables = updated_snapshot.get("tables")
        if dropped_artifact_ids and isinstance(tables, Mapping):
            updated_snapshot["tables"] = {
                aid: table
                for aid, table in tables.items()
                if aid not in dropped_artifact_ids or aid in shared_reads.artifact_ids
            }

        from clio_agent.gact.session_diffs_active import (  # noqa: PLC0415
            collect_snapshot_discarded_paths,
            project_diffs_payload_active,
        )

        snapshot_discarded_diff_paths: set[str] = set(
            collect_snapshot_discarded_paths(
                discarded_paths_by_wid=discarded_paths_by_wid,
                workspace_roots=workspace_roots,
            )
        )
        if rewound_scopes or excluded_session_ids or dropped_artifact_ids:
            for dkey, dentry in raw_responses.items():
                if (
                    not isinstance(dkey, str)
                    or "/diffs" not in dkey
                    or not isinstance(dentry, Mapping)
                ):
                    continue
                dpayload = dentry.get("json")
                if not isinstance(dpayload, Mapping):
                    continue
                dsid = _snapshot_url_session_id(dkey)
                dscope = rewound_scopes.get(dsid)
                ddropped = (
                    dropped_artifact_ids | _discarded_artifact_ids_from_scope(dscope)
                    if dscope is not None
                    else dropped_artifact_ids
                )
                for lkey in ("diffs", "changes"):
                    drows = dpayload.get(lkey)
                    if not isinstance(drows, list):
                        continue
                    for drow in drows:
                        if not isinstance(drow, Mapping):
                            continue
                        if (dsid and dsid in excluded_session_ids) or (
                            dscope is not None
                            and _diff_row_is_discarded(
                                drow,
                                scope=dscope,
                                dropped_artifact_ids=ddropped,
                            )
                        ):
                            raw_dp = str(drow.get("path") or "").strip()
                            if raw_dp:
                                snapshot_discarded_diff_paths.add(raw_dp)

        final_responses: dict[str, Any] = {}
        for key, entry in updated_responses.items():
            if not isinstance(key, str) or not isinstance(entry, Mapping):
                final_responses[key] = entry
                continue
            if dropped_artifact_ids and "/v1/artifacts/" in key:
                rest = key.split("/v1/artifacts/", 1)[1]
                aid = rest.split("/", 1)[0].split("?", 1)[0]
                # A retained view can use an excluded producer's immutable data.
                # Keep only the viewer reads, never the producer or artifact listing.
                shared_read = aid in shared_reads.artifact_ids and (
                    key == f"GET /v1/artifacts/{aid}/bytes"
                    or key.startswith(f"POST /v1/artifacts/{aid}/table-query ")
                )
                if aid in dropped_artifact_ids and not shared_read:
                    changed = True
                    continue

            url_wid = _snapshot_url_workspace_id(key)
            if url_wid and "/files/read" in key:
                shared_bytes = (
                    "bytes" in entry
                    and key.startswith("GET ")
                    and key.removeprefix("GET ") in shared_reads.paths
                )
                parsed_url = urlsplit(key)
                read_candidates = list(parse_qs(parsed_url.query).get("path") or [])
                entry_payload = entry.get("json")
                if isinstance(entry_payload, Mapping):
                    payload_path = entry_payload.get("path")
                    if isinstance(payload_path, str) and payload_path.strip():
                        read_candidates.append(payload_path)
                ws_root = workspace_roots.get(url_wid, "")
                ci = _workspace_case_insensitive(ws_root)
                if any(
                    _should_drop_workspace_entry(
                        norm_path=_normalize_workspace_relpath(raw_candidate, ws_root),
                        entry_type="file",
                        discarded_only_keys=(
                            frozenset()
                            if shared_bytes
                            else discarded_only_keys_by_wid.get(url_wid, frozenset())
                        ),
                        case_insensitive=ci,
                        excluded_sessions=excluded_session_ids,
                        rewound_scopes=rewound_scopes,
                        discarded_spills_by_sid=discarded_spills_by_sid,
                        retained_tool_outputs=retained_tool_outputs,
                    )
                    for raw_candidate in read_candidates
                ):
                    changed = True
                    continue

            payload = entry.get("json")
            if not isinstance(payload, Mapping):
                final_responses[key] = entry
                continue

            next_payload: dict[str, Any] = dict(payload)
            payload_changed = False

            # File diffs/changes (/v1/sessions/{sid}/diffs, /messages/{mid}/diffs)
            if "/diffs" in key and (rewound_scopes or excluded_session_ids or dropped_artifact_ids):
                diff_sid = _snapshot_url_session_id(key)
                if diff_sid and diff_sid in excluded_session_ids:
                    changed = True
                    continue
                if active_tree is not None:
                    diff_scope = rewound_scopes.get(diff_sid)
                    diff_dropped_aids = (
                        dropped_artifact_ids | _discarded_artifact_ids_from_scope(diff_scope)
                        if diff_scope is not None
                        else dropped_artifact_ids
                    )
                    raw_diffs_list = payload.get("diffs")
                    raw_changes_list = payload.get("changes")
                    has_diffs = isinstance(raw_diffs_list, list)
                    has_changes = isinstance(raw_changes_list, list)
                    if has_diffs or has_changes:
                        diff_ws_id = ""
                        if app is not None and diff_sid:
                            diff_sess_obj = getattr(getattr(app, "state", None), "sessions", None)
                            diff_sess = (
                                diff_sess_obj.get(diff_sid) if diff_sess_obj is not None else None
                            )
                            if diff_sess is not None:
                                diff_ws_id = str(getattr(diff_sess, "workspace_id", "") or "")
                        proj_diffs, proj_changes, diffs_changed = project_diffs_payload_active(
                            [r for r in raw_diffs_list if isinstance(r, Mapping)]
                            if isinstance(raw_diffs_list, list)
                            else (),
                            [r for r in raw_changes_list if isinstance(r, Mapping)]
                            if isinstance(raw_changes_list, list)
                            else (),
                            sid=diff_sid,
                            tree=active_tree,
                            registry=registry,
                            app=app,
                            workspace_id=diff_ws_id,
                            extra_discarded_artifact_ids=diff_dropped_aids,
                            extra_discarded_paths=snapshot_discarded_diff_paths,
                        )
                        if diffs_changed:
                            if has_diffs:
                                next_payload["diffs"] = proj_diffs
                            if has_changes:
                                next_payload["changes"] = proj_changes
                            payload_changed = True

            # Workspace file listing (/v1/workspaces/{wid}/files?...)
            if url_wid and isinstance(payload.get("entries"), list):
                ci = _workspace_case_insensitive(workspace_roots.get(url_wid, ""))
                disc_only_keys = discarded_only_keys_by_wid.get(url_wid, frozenset())
                kept_entries: list[Any] = []
                for fentry in payload["entries"]:
                    if not isinstance(fentry, Mapping):
                        kept_entries.append(fentry)
                        continue
                    norm_p = _normalize_workspace_relpath(
                        str(fentry.get("path") or ""), workspace_roots.get(url_wid, "")
                    )
                    if _should_drop_workspace_entry(
                        norm_path=norm_p,
                        entry_type=str(fentry.get("type") or "file"),
                        discarded_only_keys=disc_only_keys,
                        case_insensitive=ci,
                        excluded_sessions=excluded_session_ids,
                        rewound_scopes=rewound_scopes,
                        discarded_spills_by_sid=discarded_spills_by_sid,
                        retained_tool_outputs=retained_tool_outputs,
                    ):
                        continue
                    kept_entries.append(fentry)
                if len(kept_entries) != len(payload["entries"]):
                    next_payload["entries"] = kept_entries
                    payload_changed = True

            # Workspace repo map (/v1/workspaces/{wid}/repo_map)
            if url_wid and "/repo_map" in key and isinstance(payload.get("tree"), Mapping):
                ws_root = workspace_roots.get(url_wid, "")
                next_tree, tree_changed = _prune_repo_map_tree(
                    payload["tree"],
                    ws_root=ws_root,
                    discarded_only_keys=discarded_only_keys_by_wid.get(url_wid, frozenset()),
                    case_insensitive=_workspace_case_insensitive(ws_root),
                    excluded_sessions=excluded_session_ids,
                    rewound_scopes=rewound_scopes,
                    discarded_spills_by_sid=discarded_spills_by_sid,
                    retained_tool_outputs=retained_tool_outputs,
                )
                if tree_changed:
                    next_payload["tree"] = next_tree
                    payload_changed = True

            # Session objects carrying metadata.artifacts (/v1/sessions/{sid}, /v1/sessions)
            next_payload, self_meta_changed = _filter_session_wire_metadata(
                next_payload,
                scopes=scopes,
                registry=registry,
                dropped_artifact_ids=dropped_artifact_ids,
                rolled_back_heads_by_wid=rolled_back_heads_by_wid,
                active_tree=active_tree,
            )
            payload_changed = payload_changed or self_meta_changed
            nested_s = next_payload.get("session")
            if isinstance(nested_s, Mapping):
                cleaned_s, s_changed = _filter_session_wire_metadata(
                    nested_s,
                    scopes=scopes,
                    registry=registry,
                    dropped_artifact_ids=dropped_artifact_ids,
                    rolled_back_heads_by_wid=rolled_back_heads_by_wid,
                    active_tree=active_tree,
                )
                if s_changed:
                    next_payload["session"] = cleaned_s
                    payload_changed = True
            nested_list = next_payload.get("sessions")
            if isinstance(nested_list, list):
                cleaned_list, list_changed = _filter_session_list_metadata(
                    nested_list,
                    scopes=scopes,
                    registry=registry,
                    dropped_artifact_ids=dropped_artifact_ids,
                    rolled_back_heads_by_wid=rolled_back_heads_by_wid,
                    active_tree=active_tree,
                )
                if list_changed:
                    next_payload["sessions"] = cleaned_list
                    payload_changed = True

            if payload_changed:
                changed = True
                final_responses[key] = {**entry, "json": next_payload}
            else:
                final_responses[key] = entry
        updated_responses = final_responses

        raw_failures = updated_snapshot.get("failures")
        if isinstance(raw_failures, list):
            kept_failures = [
                row
                for row in raw_failures
                if not isinstance(row, Mapping)
                or not _failure_is_dropped_by_active_scope(
                    str(row.get("path") or ""),
                    rewound_scopes=rewound_scopes,
                    excluded_sessions=excluded_session_ids,
                    dropped_artifact_ids=dropped_artifact_ids,
                    shared_reads=shared_reads,
                    workspace_roots=workspace_roots,
                    discarded_only_keys_by_wid=discarded_only_keys_by_wid,
                    discarded_spills_by_sid=discarded_spills_by_sid,
                    retained_tool_outputs=retained_tool_outputs,
                )
            ]
            if len(kept_failures) != len(raw_failures):
                updated_snapshot["failures"] = kept_failures
                changed = True

    if missing_logs:
        prior_failures = updated_snapshot.get("failures")
        updated_snapshot["failures"] = (
            prior_failures + missing_logs if isinstance(prior_failures, list) else missing_logs
        )
        changed = True

    if not changed:
        return updated_snapshot
    return {**updated_snapshot, "responses": updated_responses}


def filter_snapshot_interactions(
    snapshot: Mapping[str, Any],
    *,
    excluded_ids_by_session: Mapping[str, frozenset[str]],
) -> dict[str, Any]:
    """Strip rolled-back interaction rows from captured ``/interactions`` snapshot responses."""
    return filter_snapshot_for_active_branch(
        snapshot,
        scopes={},
        excluded_ids_by_session=excluded_ids_by_session,
    )
