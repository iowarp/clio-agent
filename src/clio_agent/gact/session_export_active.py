"""Active-branch scoping for session exports, interactions, archives, and /capture.

Undo, rewind, and message deletion mutate the authoritative active message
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

import json
import logging
import os
import stat
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from clio_agent.gact.legacy_transcript_bound import legacy_spill_dir
from clio_agent.gact.session_descendants import AGENT_TASK_ATTRIBUTION, SessionDescendant
from clio_agent.gact.session_export_tool_outputs import (
    ReferencedToolOutputs,
    referenced_tool_outputs,
)
from clio_agent.platform_paths import win_extended_path

logger = logging.getLogger(__name__)

ROLLBACK_EVENT_TYPE = "session.rollback"
_TERMINAL_TURN_EVENTS = frozenset({"turn.completed", "turn.failed", "turn.cancelled"})
_PERMISSION_EVENTS = frozenset({"permission.requested", "permission.resolved"})
_MAX_ROLLBACK_HISTORY = 100
_MAX_SPILL_READ_BYTES = 32 * 1024 * 1024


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


def build_rollback_record(
    sid: str,
    *,
    operation: str,
    deleted_messages: Sequence[Any],
    kept_messages: Sequence[Any],
    target_message_id: str = "",
    include_target: bool = False,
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

    return {
        "operation": operation,
        "deleted_message_ids": deleted_ids,
        "deleted_turn_ids": sorted(deleted_turns),
        "deleted_assistant_turn_ids": sorted(deleted_asst_turns),
        "deleted_call_ids": sorted(deleted_call_ids),
        "target_message_id": target_message_id,
        "include_target": bool(include_target),
        "memory_scope": "gact_visible_transcript_only",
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
) -> tuple[bool, set[str], set[str], set[str], set[str]]:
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
    for rec in records:
        for key, target in (
            ("deleted_message_ids", deleted_mids),
            ("deleted_turn_ids", deleted_tids),
            ("deleted_assistant_turn_ids", deleted_asst_tids),
            ("deleted_call_ids", deleted_cids),
        ):
            vals = rec.get(key)
            if isinstance(vals, list):
                target.update(str(v) for v in vals if v)
    return bool(records), deleted_mids, deleted_tids, deleted_asst_tids, deleted_cids


def _live_turn_ids(
    app: Any, sid: str, session: Any, messages: Sequence[Mapping[str, Any]]
) -> set[str]:
    """Identify any turn currently executing on ``sid`` before its assistant message persists."""
    status = str(
        session.get("status") if isinstance(session, Mapping) else getattr(session, "status", "")
    )
    if status not in ("running", "waiting_user"):
        return set()
    live: set[str] = set()
    # A running session's newest user message without an assistant reply owns the in-flight turn.
    for msg in reversed(messages):
        role = str(msg.get("role") or "")
        tid = str(msg.get("turn_id") or msg.get("id") or "")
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


def resolve_active_branch(
    app: Any,
    sid: str,
    *,
    session: Any,
    messages: Sequence[Mapping[str, Any]],
    raw_events: Sequence[dict[str, Any]],
) -> ActiveBranchScope:
    """Classify turns, calls, events, and time windows into active vs discarded history.

    Handles both future rewinds (with ``rollback_history`` / ``session.rollback``)
    and existing historical rewound sessions (with no rollback markers, including
    mid-history rewinds where valid retained turns appear both before and after
    the removed turns).
    """
    retained_mids = {str(m.get("id") or "") for m in messages if m.get("id")}
    retained_call_ids = extract_message_call_ids(sid, messages)
    retained_user_turns = {
        str(m.get("turn_id") or m.get("id") or "")
        for m in messages
        if str(m.get("role") or "") == "user" and (m.get("turn_id") or m.get("id"))
    }
    retained_asst_turns = {
        str(m.get("turn_id") or "")
        for m in messages
        if str(m.get("role") or "") == "assistant" and m.get("turn_id")
    }
    retained_turns = (
        {str(m.get("turn_id") or "") for m in messages if m.get("turn_id")}
        | retained_user_turns
        | retained_asst_turns
    )
    has_legacy_unturned = any(not m.get("turn_id") for m in messages)

    (
        has_rollback_meta,
        explicit_deleted_mids,
        explicit_deleted_tids,
        explicit_deleted_asst_tids,
        explicit_deleted_cids,
    ) = _collect_rollback_records(session, raw_events)
    explicit_deleted_mids -= retained_mids
    explicit_deleted_cids -= retained_call_ids

    # Index every turn seen in raw_events.
    turn_completed_mids: dict[str, set[str]] = {}
    turn_call_ids: dict[str, set[str]] = {}
    turn_perm_ids: dict[str, set[str]] = {}
    turn_ts_bounds: dict[str, list[float]] = {}
    turn_terminal: set[str] = set()
    all_event_turns: set[str] = set()

    for ev in raw_events:
        etype = str(ev.get("event_type") or "")
        if etype == ROLLBACK_EVENT_TYPE:
            continue
        tid = str(ev.get("turn_id") or "")
        if not tid:
            continue
        all_event_turns.add(tid)
        mids = _event_message_ids(ev)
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
        ts = _parse_iso_ts(ev.get("ts"))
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
    discarded_turns: set[str] = set()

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
    discarded_mids = set(explicit_deleted_mids)
    discarded_cids = set(explicit_deleted_cids)
    active_cids = set(retained_call_ids)
    active_pids: set[str] = set()
    discarded_pids: set[str] = set()
    active_sigs: set[tuple[str, str]] = set()
    discarded_sigs: set[tuple[str, str]] = set()

    for tid in discarded_turns:
        discarded_mids.update(turn_completed_mids.get(tid, set()) - retained_mids)
        discarded_cids.update(turn_call_ids.get(tid, set()) - retained_call_ids)
        discarded_pids.update(turn_perm_ids.get(tid, set()))

    for tid in active_turns:
        completed_mids = turn_completed_mids.get(tid, set())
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

    has_discarded = bool(has_rollback_meta or discarded_turns or discarded_mids or discarded_cids)

    if not has_discarded:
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
        )

    active_windows = tuple(
        (bounds[0], bounds[1]) for tid, bounds in turn_ts_bounds.items() if tid in active_turns
    )
    discarded_windows = tuple(
        (bounds[0], bounds[1]) for tid, bounds in turn_ts_bounds.items() if tid in discarded_turns
    )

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

    # Filter semantic events into active vs discarded; surface genuinely ambiguous un-turned events.
    kept_events: list[dict[str, Any]] = []
    dropped_events: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    for ev in raw_events:
        etype = str(ev.get("event_type") or "")
        if etype == ROLLBACK_EVENT_TYPE:
            continue
        tid = str(ev.get("turn_id") or "")
        mids = _event_message_ids(ev)
        cids = _event_call_ids(ev)
        pid = _event_permission_id(ev)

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
            kept_events.append(ev)
            continue

        if etype in _PERMISSION_EVENTS:
            if pid and pid in discarded_pids:
                dropped_events.append(ev)
                continue
            if pid and pid in active_pids:
                kept_events.append(ev)
                continue
            raw_payload = ev.get("payload")
            payload: Mapping[str, Any] = raw_payload if isinstance(raw_payload, Mapping) else {}
            ev_ts = _parse_iso_ts(ev.get("ts")) or _parse_iso_ts(payload.get("resolved_at"))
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

        ev_ts = _parse_iso_ts(ev.get("ts"))
        in_active = _in_windows(ev_ts, active_windows)
        in_discarded = _in_windows(ev_ts, discarded_windows)
        if in_discarded and not in_active:
            dropped_events.append(ev)
            continue
        kept_events.append(ev)

    return ActiveBranchScope(
        session_id=sid,
        has_discarded_history=True,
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
    )


def _classify_permission_mapping(
    perm: Mapping[str, Any],
    *,
    active_turns: Iterable[str],
    discarded_turns: Iterable[str],
    active_call_ids: Iterable[str],
    discarded_call_ids: Iterable[str],
    active_sigs: Iterable[tuple[str, str]],
    discarded_sigs: Iterable[tuple[str, str]],
    active_windows: Sequence[tuple[float, float]],
    discarded_windows: Sequence[tuple[float, float]],
) -> str:
    """Return ``'active'``, ``'discarded'``, or ``'ambiguous'`` for one permission dict."""
    active_turn_set = set(active_turns)
    discarded_turn_set = set(discarded_turns)
    active_call_set = set(active_call_ids)
    discarded_call_set = set(discarded_call_ids)
    active_sig_set = set(active_sigs)
    discarded_sig_set = set(discarded_sigs)

    turn_id = str(perm.get("turn_id") or "")
    if turn_id:
        if turn_id in discarded_turn_set:
            return "discarded"
        if turn_id in active_turn_set:
            return "active"

    tool_call = perm.get("tool_call")
    tool_call = tool_call if isinstance(tool_call, Mapping) else {}
    call_id = str(tool_call.get("call_id") or perm.get("call_id") or "")
    if call_id:
        if call_id in discarded_call_set:
            return "discarded"
        if call_id in active_call_set:
            return "active"

    tool_name = str(tool_call.get("tool_name") or "")
    if tool_name and "input" in tool_call:
        sig = (tool_name, _canonical_input_key(tool_call.get("input")))
        in_discarded_sig = sig in discarded_sig_set
        in_active_sig = sig in active_sig_set
        if in_discarded_sig and not in_active_sig:
            return "discarded"
        if in_active_sig and not in_discarded_sig:
            return "active"

    ts = _parse_iso_ts(perm.get("created_at"))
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

    # A2UI surfaces are already derived from app.state.messages[sid].
    if kind == "a2ui":
        mid = str(payload.get("message_id") or "")
        tid = str(payload.get("turn_id") or "")
        if mid and mid in scope.discarded_message_ids:
            return "discarded"
        if tid and tid in scope.discarded_turn_ids:
            return "discarded"
        return "active"

    if kind == "connector_setup":
        mid = str(payload.get("message_id") or "")
        tid = str(payload.get("turn_id") or "")
        cid = str(payload.get("call_id") or "")
        if (
            (mid and mid in scope.discarded_message_ids)
            or (tid and tid in scope.discarded_turn_ids)
            or (cid and cid in scope.discarded_call_ids)
        ):
            return "discarded"
        return "active"

    if kind == "permission":
        if iid in scope.discarded_permission_ids:
            return "discarded"
        if iid in scope.active_permission_ids:
            return "active"
        perm_map = dict(payload)
        if "created_at" not in perm_map and row.get("created_at"):
            perm_map["created_at"] = row["created_at"]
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
        tid = str(payload.get("turn_id") or "")
        cid = str(payload.get("call_id") or "")
        if (tid and tid in scope.discarded_turn_ids) or (cid and cid in scope.discarded_call_ids):
            return "discarded"
        if (tid and tid in scope.retained_turn_ids) or (cid and cid in scope.retained_call_ids):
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


def _references_needle(value: Any, needles: frozenset[str]) -> bool:
    if not needles:
        return False
    if isinstance(value, str):
        return any(needle in value for needle in needles)
    if isinstance(value, Mapping):
        return any(_references_needle(item, needles) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_references_needle(item, needles) for item in value)
    return False


def filter_active_descendants(
    root_scope: ActiveBranchScope,
    active_messages: Sequence[Mapping[str, Any]],
    active_events: Sequence[Mapping[str, Any]],
    active_tools: Sequence[Mapping[str, Any]],
    walk: Sequence[SessionDescendant],
) -> list[SessionDescendant]:
    """Exclude delegated children spawned solely by discarded parent turns.

    Preserves all valid retained delegated children and all independent user forks.
    """
    if not root_scope.has_discarded_history or not walk:
        return list(walk)

    excluded_sessions: set[str] = set()
    kept: list[SessionDescendant] = []

    for item in walk:
        if item.parent_session_id in excluded_sessions:
            excluded_sessions.add(item.session_id)
            continue
        if (
            item.attribution == AGENT_TASK_ATTRIBUTION
            and item.parent_session_id == root_scope.session_id
        ):
            needles = frozenset(v for v in (item.session_id, item.task_id) if v)
            in_discarded = _references_needle(root_scope.discarded_events, needles)
            if in_discarded:
                in_active = (
                    _references_needle(active_messages, needles)
                    or _references_needle(active_tools, needles)
                    or _references_needle(active_events, needles)
                )
                if not in_active:
                    excluded_sessions.add(item.session_id)
                    continue
        kept.append(item)
    return kept


def scope_for_session_row(app: Any, row: Mapping[str, Any]) -> ActiveBranchScope:
    """Recompute the active-branch scope for an exported transcript row."""
    from clio_agent.gact.session_export import _events  # noqa: PLC0415

    raw_session = row.get("session")
    session_wire: Mapping[str, Any] = raw_session if isinstance(raw_session, Mapping) else {}
    sid = str(session_wire.get("id") or "")
    session = getattr(getattr(app, "state", None), "sessions", {}).get(sid) or session_wire
    raw_messages = row.get("messages")
    messages: Sequence[Mapping[str, Any]] = raw_messages if isinstance(raw_messages, list) else []
    raw_events, _ = _events(app, sid)
    return resolve_active_branch(
        app,
        sid,
        session=session,
        messages=messages,
        raw_events=raw_events,
    )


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


def filter_snapshot_interactions(
    snapshot: Mapping[str, Any],
    *,
    excluded_ids_by_session: Mapping[str, frozenset[str]],
) -> dict[str, Any]:
    """Strip rolled-back interaction rows from captured ``/interactions`` snapshot responses."""
    raw_responses = snapshot.get("responses")
    if not isinstance(raw_responses, Mapping) or not any(excluded_ids_by_session.values()):
        return dict(snapshot)

    updated_responses: dict[str, Any] = {}
    changed = False
    for key, entry in raw_responses.items():
        if not isinstance(key, str) or not isinstance(entry, Mapping):
            updated_responses[key] = entry
            continue
        matched_excluded: frozenset[str] = frozenset()
        for sid, excluded in excluded_ids_by_session.items():
            if excluded and f"/v1/sessions/{sid}/interactions" in key:
                matched_excluded = excluded
                break
        if not matched_excluded:
            updated_responses[key] = entry
            continue
        payload = entry.get("json")
        if not isinstance(payload, Mapping) or not isinstance(payload.get("interactions"), list):
            updated_responses[key] = entry
            continue
        filtered = [
            item
            for item in payload["interactions"]
            if not (isinstance(item, Mapping) and str(item.get("id") or "") in matched_excluded)
        ]
        if len(filtered) != len(payload["interactions"]):
            changed = True
            updated_payload = {**payload, "interactions": filtered}
            if isinstance(payload.get("total"), int):
                updated_payload["total"] = len(filtered)
            updated_responses[key] = {**entry, "json": updated_payload}
        else:
            updated_responses[key] = entry

    if not changed:
        return dict(snapshot)
    return {**snapshot, "responses": updated_responses}
