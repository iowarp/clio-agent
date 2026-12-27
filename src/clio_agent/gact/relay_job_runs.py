"""Per-job run projections for ``clio-relay`` operations (relay 9313b6c6 / D23).

One relay operation can submit several scheduler jobs in sequence (for example a
JARVIS ``check`` job, an ``install`` build job, and then its own ``run`` or
``service`` job). Relay records each submitted job oldest-first in ``jobs`` on
the operation document, on every op card (``io.iowarp.clio-relay/job``), and in
``describe(site)``.

This module owns the shared projection of those ``jobs`` entries into:
1. Reconciled ``card["jobs"]`` from relay's durable ``state/operations/op_*.json``.
2. Child run rows under the parent op handle for ``/v1/tasks/query`` and the
   agent ``query_tasks`` tool.
3. Per-job raw dicts and composite merge keys for ``GET /v1/compute/jobs``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

_FINAL_STATES = frozenset({"completed", "complete", "succeeded", "failed", "cancelled", "canceled"})
NOT_A_JOB_OUTCOMES = frozenset({"not_submitted", "declined"})
"""Card outcomes of an operation that ended before the scheduler got any job of it.

Relay refused it, the person declined it, or its submit failed; the call's result says
which. It is no job, so Compute lists no row for it."""


def _str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _duration_s(started_at: str | None, ended_at: str | None) -> float | None:
    start = _parse_iso(started_at)
    end = _parse_iso(ended_at)
    if start is None or end is None:
        return None
    return max(0.0, (end - start).total_seconds())


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    total = int(round(seconds))
    if total < 60:
        return f"{total}s"
    mins, secs = divmod(total, 60)
    if mins < 60:
        return f"{mins}m {secs}s" if secs else f"{mins}m"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins}m" if mins else f"{hours}h"


def _clock_entry(clock: str, site_label: str | None) -> dict[str, str]:
    if clock == "here":
        return {"clock": "here", "label": "this computer's clock"}
    if clock == "scheduler":
        label = f"{site_label}'s scheduler clock" if site_label else "scheduler"
        return {"clock": "scheduler", "label": label}
    return {"clock": clock, "label": clock}


def _doc_clocks(entry: Mapping[str, Any], site_label: str | None) -> dict[str, dict[str, Any]]:
    existing = entry.get("clocks")
    if isinstance(existing, Mapping) and existing:
        return {str(k): dict(v) for k, v in existing.items() if isinstance(v, Mapping)}
    out: dict[str, dict[str, Any]] = {}
    if _str(entry.get("submitted_at")):
        out["submitted_at"] = {"clock": "here", "label": "this computer's clock"}
    clock = _str(entry.get("clock"))
    if clock:
        named = _clock_entry(clock, site_label)
        if _str(entry.get("started_at")):
            out["started_at"] = dict(named)
        if _str(entry.get("ended_at")):
            out["ended_at"] = dict(named)
    return out


def _extract_doc_native_id(handle: Any) -> str | None:
    if not isinstance(handle, Mapping):
        return None
    direct = _str(handle.get("native_id"))
    if direct:
        return direct
    data = handle.get("data")
    if isinstance(data, Mapping):
        remote = data.get("remote")
        if isinstance(remote, Mapping):
            return _str(remote.get("native_id"))
    return None


def doc_never_submitted(doc: Mapping[str, Any]) -> bool:
    """Whether an ``op_*.json`` document ended before the scheduler got any job of it.

    Relay's own card says ``not_submitted`` for such an operation; this reads the same
    from the durable document: final, no ``jobs`` and no scheduler id on its handle,
    install handle or queue entry.
    """
    if str(doc.get("state") or "").strip().lower() not in _FINAL_STATES:
        return False
    if isinstance(doc.get("jobs"), list) and doc["jobs"]:
        return False
    if _extract_doc_native_id(doc.get("handle")):
        return False
    result = doc.get("result")
    result_map: Mapping[str, Any] = result if isinstance(result, Mapping) else {}
    install = result_map.get("install")
    if isinstance(install, Mapping) and _extract_doc_native_id(install.get("handle")):
        return False
    queue = result_map.get("queue")
    return not (isinstance(queue, Mapping) and _str(queue.get("native_id")))


def doc_jobs_to_card_entries(
    doc: Mapping[str, Any],
    *,
    site_label: str | None = None,
    own_card: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Build card-shaped ``jobs[]`` entries from an ``op_*.json`` document."""
    raw_jobs = doc.get("jobs")
    op_state = str(doc.get("state") or "").strip().lower()
    op_final = op_state in _FINAL_STATES
    own_job_id = (
        _str(own_card.get("job_id"))
        if isinstance(own_card, Mapping)
        else _extract_doc_native_id(doc.get("handle"))
    )
    entries: list[dict[str, Any]] = []
    known_ids: set[str] = set()
    if isinstance(raw_jobs, list):
        for item in raw_jobs:
            if not isinstance(item, Mapping):
                continue
            jid = _str(item.get("job_id"))
            if jid:
                known_ids.add(jid)
            raw_state = str(item.get("state") or "").strip().lower()
            phase = _str(item.get("phase")) or (
                "ended" if raw_state in _FINAL_STATES or op_final else (raw_state or "queued")
            )
            entries.append(
                {
                    "job_id": jid,
                    "kind": _str(item.get("kind")) or "check",
                    "label": _str(item.get("label")),
                    "phase": phase,
                    "outcome": _str(item.get("outcome")),
                    "exit_code": item.get("exit_code")
                    if isinstance(item.get("exit_code"), int)
                    else None,
                    "jarvis_state": _str(item.get("jarvis_state")),
                    "native_state": _str(item.get("native_state")),
                    "submitted_at": _str(item.get("submitted_at")),
                    "started_at": _str(item.get("started_at")),
                    "ended_at": _str(item.get("ended_at")),
                    "clocks": _doc_clocks(item, site_label),
                    "log": _str(item.get("log")),
                    "current": bool(jid and own_job_id and jid == own_job_id),
                }
            )
    handle_id = _extract_doc_native_id(doc.get("handle"))
    if handle_id and handle_id not in known_ids:
        raw_result = doc.get("result")
        result_map: Mapping[str, Any] = raw_result if isinstance(raw_result, Mapping) else {}
        op_kind = str(doc.get("kind") or "").strip().lower()
        own_phase = (
            _str(own_card.get("phase"))
            if isinstance(own_card, Mapping) and not op_final
            else ("ended" if op_final else (op_state or "queued"))
        )
        own_outcome = _str(own_card.get("outcome")) if isinstance(own_card, Mapping) else None
        if op_final and not own_outcome:
            if op_state in {"cancelled", "canceled"}:
                own_outcome = "cancelled"
            elif op_state == "failed" or (
                isinstance(doc.get("exit_code"), int) and doc["exit_code"] != 0
            ):
                own_outcome = "failed"
            else:
                own_outcome = "succeeded"
        started_at = (
            _str(own_card.get("started_at")) if isinstance(own_card, Mapping) else None
        ) or _str(result_map.get("started_at"))
        ended_at = (
            (_str(own_card.get("ended_at")) if isinstance(own_card, Mapping) else None)
            or _str(result_map.get("ended_at"))
            or (_str(doc.get("updated_at")) if op_final else None)
        )
        own_clocks = (
            dict(own_card["clocks"])
            if isinstance(own_card, Mapping) and isinstance(own_card.get("clocks"), Mapping)
            else _doc_clocks({"started_at": started_at, "ended_at": ended_at}, site_label)
        )
        entries.append(
            {
                "job_id": handle_id,
                "kind": "service" if op_kind == "serve" else (op_kind or "run"),
                "label": _str(own_card.get("label")) if isinstance(own_card, Mapping) else None,
                "phase": own_phase,
                "outcome": own_outcome,
                "exit_code": doc.get("exit_code")
                if isinstance(doc.get("exit_code"), int)
                else None,
                "jarvis_state": _str(result_map.get("jarvis_state")),
                "native_state": _str(result_map.get("native_state")),
                "submitted_at": _str(doc.get("created_at")),
                "started_at": started_at,
                "ended_at": ended_at,
                "clocks": {
                    k: v
                    for k, v in own_clocks.items()
                    if k in ("submitted_at", "started_at", "ended_at")
                },
                "log": None,
                "current": bool(own_job_id and handle_id == own_job_id),
            }
        )
    return entries


def merge_card_jobs(
    card_jobs: Any,
    doc_jobs: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Merge ``op_*.json`` job entries into a card's ``jobs`` list if anything changed."""
    if not doc_jobs:
        return None
    existing: list[dict[str, Any]] = (
        [dict(item) for item in card_jobs if isinstance(item, Mapping)]
        if isinstance(card_jobs, list)
        else []
    )
    if not existing:
        return doc_jobs
    by_id: dict[str, int] = {}
    for idx, item in enumerate(existing):
        jid = _str(item.get("job_id"))
        if jid:
            by_id[jid] = idx
    changed = False
    for doc_item in doc_jobs:
        jid = _str(doc_item.get("job_id"))
        if jid and jid in by_id:
            cur = existing[by_id[jid]]
            merged = dict(cur)
            became_ended = doc_item.get("phase") == "ended" and cur.get("phase") != "ended"
            for key in (
                "phase",
                "outcome",
                "exit_code",
                "jarvis_state",
                "native_state",
                "started_at",
                "ended_at",
                "log",
                "label",
            ):
                new_val = doc_item.get(key)
                cur_val = merged.get(key)
                if new_val is not None and (cur_val is None or became_ended):
                    merged[key] = new_val
            if became_ended and doc_item.get("native_state") is None:
                merged["native_state"] = None
            if not merged.get("clocks") and doc_item.get("clocks"):
                merged["clocks"] = doc_item["clocks"]
            if merged != cur:
                existing[by_id[jid]] = merged
                changed = True
        else:
            existing.append(doc_item)
            if jid:
                by_id[jid] = len(existing) - 1
            changed = True
    return existing if changed else None


def _entry_task_state(
    entry: Mapping[str, Any], parent_view: Mapping[str, Any]
) -> tuple[str, str, str | None]:
    phase = (_str(entry.get("phase")) or "").lower()
    raw_state = (_str(entry.get("state")) or "").lower()
    outcome = (_str(entry.get("outcome")) or "").lower()
    ended_at = _str(entry.get("ended_at"))
    is_ended = (
        phase == "ended"
        or raw_state in _FINAL_STATES
        or (ended_at is not None and phase not in {"running", "queued", "planned", "submitted"})
    )
    if is_ended:
        if outcome == "cancelled" or raw_state in {"cancelled", "canceled"}:
            status = "cancelled"
        elif outcome == "failed" or raw_state == "failed":
            status = "failed"
        else:
            status = "completed"
        terminal_at = (
            ended_at or _str(parent_view.get("terminal_at")) or _str(parent_view.get("updated_at"))
        )
        return status, "", terminal_at
    if phase == "running" or raw_state == "running":
        return "running", "executing", None
    return "queued", "queued", None


def _entry_progress_message(
    entry: Mapping[str, Any],
    status: str,
    duration_s: float | None,
) -> str:
    outcome = _str(entry.get("outcome"))
    exit_code = entry.get("exit_code") if isinstance(entry.get("exit_code"), int) else None
    native_state = _str(entry.get("native_state"))
    head = outcome or status
    details: list[str] = []
    if exit_code is not None and exit_code != 0:
        details.append(f"exit {exit_code}")
    if native_state and native_state.lower() != head.lower():
        details.append(native_state)
    dur = _format_duration(duration_s)
    if dur:
        details.append(dur)
    return f"{head} ({', '.join(details)})" if details else head


RELAY_JOB_HANDLE_MARKER = ":job:"


class ProjectedRelayJob(dict[str, Any]):
    """A server-generated view whose disclosure is authorized by its parent task."""


def split_relay_job_run_handle(handle: str) -> tuple[str, str] | None:
    """Split a projected relay job-run handle ``<parent_handle>:job:<suffix>``.

    Returns ``None`` when ``handle`` does not carry the projected-job marker.
    Callers must still authorize ``parent_handle`` and verify an exact row match
    via :func:`resolve_relay_job_run` rather than treating the parent as the job.
    """
    parent_handle, sep, suffix = handle.rpartition(RELAY_JOB_HANDLE_MARKER)
    if not sep or not parent_handle or not suffix:
        return None
    return parent_handle, suffix


def resolve_relay_job_run(
    task_view: Mapping[str, Any],
    handle: str,
    *,
    active_only: bool = False,
    underway_only: bool = False,
    status_filter: str | None = None,
    updated_since_raw: str | None = None,
    updated_since_dt: datetime | None = None,
) -> dict[str, Any] | None:
    """Resolve an exact projected relay job-run row from its parent ``task_view``.

    Reuses :func:`expand_relay_job_runs` so the projected row's handle, job ID,
    status, metadata, and progress match ``/tasks/query`` identically. Returns
    ``None`` unless ``handle`` exactly matches one of the parent task's real
    projected job rows.
    """
    for row in expand_relay_job_runs(
        task_view,
        active_only=active_only,
        underway_only=underway_only,
        status_filter=status_filter,
        updated_since_raw=updated_since_raw,
        updated_since_dt=updated_since_dt,
    ):
        if row.get("handle") == handle:
            return row
    return None


def expand_relay_job_runs(
    task_view: Mapping[str, Any],
    *,
    active_only: bool = False,
    underway_only: bool = False,
    status_filter: str | None = None,
    updated_since_raw: str | None = None,
    updated_since_dt: datetime | None = None,
) -> list[dict[str, Any]]:
    """Project each ``jobs`` entry on a relay MCP task as its own child run under its op."""
    if task_view.get("kind") != "MCP":
        return []
    meta = task_view.get("metadata")
    if not isinstance(meta, Mapping):
        return []
    card = meta.get(RELAY_JOB_META)
    if not isinstance(card, Mapping) or _str(card.get("outcome")) in NOT_A_JOB_OUTCOMES:
        return []
    raw_jobs = card.get("jobs")
    if not isinstance(raw_jobs, list) or not raw_jobs:
        return []
    parent_handle = _str(task_view.get("handle"))
    parent_owner = task_view.get("owner")
    if not parent_handle or not isinstance(parent_owner, Mapping):
        return []

    op_id = _str(card.get("operation_id")) or ""
    rows: list[dict[str, Any]] = []
    seen_handles: set[str] = set()
    for idx, entry in enumerate(raw_jobs):
        if not isinstance(entry, Mapping):
            continue
        job_id = _str(entry.get("job_id"))
        # Assign identities before filtering, even when a scheduler reuses an ID.
        child_handle = f"{parent_handle}{RELAY_JOB_HANDLE_MARKER}{job_id or idx + 1}"
        while child_handle in seen_handles:
            child_handle = f"{child_handle}:{idx + 1}"
        seen_handles.add(child_handle)
        entry_kind = _str(entry.get("kind")) or _str(card.get("kind")) or "run"
        status, activity, terminal_at = _entry_task_state(entry, task_view)
        if active_only and terminal_at is not None:
            continue
        if underway_only and (terminal_at is not None or status not in {"queued", "running"}):
            continue
        if status_filter is not None and status != status_filter:
            continue

        submitted_at = _str(entry.get("submitted_at"))
        started_at = _str(entry.get("started_at"))
        ended_at = _str(entry.get("ended_at"))
        created_at = submitted_at or started_at or _str(task_view.get("created_at")) or ""
        updated_at = (
            ended_at
            or started_at
            or submitted_at
            or _str(task_view.get("updated_at"))
            or created_at
        )
        if updated_since_raw is not None:
            cur_dt = _parse_iso(updated_at)
            if updated_since_dt is not None and cur_dt is not None:
                if cur_dt <= updated_since_dt:
                    continue
            elif updated_at <= updated_since_raw:
                continue

        duration_s = _duration_s(started_at, ended_at)
        label = _str(entry.get("label")) or (
            f"{entry_kind.capitalize()} {job_id}"
            if job_id
            else f"{entry_kind.capitalize()} #{idx + 1}"
        )
        phase = _str(entry.get("phase")) or ("ended" if terminal_at else status)
        child_card: dict[str, Any] = {
            "operation_id": op_id,
            "parent_operation_id": op_id,
            "resource": card.get("resource"),
            "site": card.get("site"),
            "site_id": card.get("site_id"),
            "site_label": card.get("site_label"),
            "scheduler": card.get("scheduler"),
            "partition": card.get("partition"),
            "account": card.get("account"),
            "qos": card.get("qos"),
            "job_id": job_id,
            "kind": entry_kind,
            "label": label,
            "phase": phase,
            "state": status,
            "outcome": _str(entry.get("outcome")),
            "exit_code": entry.get("exit_code")
            if isinstance(entry.get("exit_code"), int)
            else None,
            "jarvis_state": _str(entry.get("jarvis_state")),
            "native_state": _str(entry.get("native_state")),
            "submitted_at": submitted_at,
            "started_at": started_at,
            "ended_at": ended_at,
            "duration_s": duration_s,
            "clocks": dict(entry["clocks"]) if isinstance(entry.get("clocks"), Mapping) else {},
            "log": _str(entry.get("log")),
            "current": bool(entry.get("current")),
            "job_index": idx,
        }
        progress_msg = _entry_progress_message(entry, status, duration_s)
        child_owner = {**parent_owner, "parent_handle": parent_handle}
        child_backend = (
            {**task_view["backend"], "job_id": job_id}
            if isinstance(task_view.get("backend"), Mapping)
            else None
        )
        rows.append(
            ProjectedRelayJob(
                {
                    "handle": child_handle,
                    "kind": "MCP",
                    "owner": child_owner,
                    "invocation_id": task_view.get("invocation_id", ""),
                    "tool": task_view.get("tool", ""),
                    "label": label,
                    "description": label,
                    "description_missing": False,
                    "status": status,
                    "raw_status": _str(entry.get("native_state")) or phase,
                    "activity": activity,
                    "progress": {
                        "completed": None,
                        "total": None,
                        "unit": "",
                        "message": progress_msg,
                    },
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "terminal_at": terminal_at,
                    "settlement": "external_acknowledged" if terminal_at else "open",
                    "connection_freshness": task_view.get("connection_freshness", "fresh"),
                    "backend": child_backend,
                    "metadata": {RELAY_JOB_META: child_card},
                    "supported_actions": [],
                    "cancellation_requested_at": None,
                    "result": None,
                    "details": None,
                }
            )
        )
    return rows


def expand_card_to_raw_jobs(card: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Expand a relay op card carrying ``jobs[]`` into one raw job dict per entry.

    A card whose outcome is in :data:`NOT_A_JOB_OUTCOMES` is no job and expands to none.
    """
    if _str(card.get("outcome")) in NOT_A_JOB_OUTCOMES:
        return []
    raw_jobs = card.get("jobs")
    if not isinstance(raw_jobs, list) or not raw_jobs:
        return [dict(card)]

    base: dict[str, Any] = {
        k: v
        for k, v in card.items()
        if k
        not in {
            "jobs",
            "job_id",
            "kind",
            "label",
            "phase",
            "state",
            "status",
            "outcome",
            "exit_code",
            "jarvis_state",
            "native_state",
            "submitted_at",
            "started_at",
            "ended_at",
            "clocks",
            "log",
            "current",
            "results",
            "outputs",
            "files",
            "artifacts",
            "progress",
            "charge",
            "end",
            "step",
        }
    }
    out: list[dict[str, Any]] = []
    for entry in raw_jobs:
        if not isinstance(entry, Mapping):
            continue
        is_current = bool(entry.get("current"))
        item: dict[str, Any] = {
            **base,
            "job_id": _str(entry.get("job_id")),
            "kind": _str(entry.get("kind")) or _str(card.get("kind")),
            "label": _str(entry.get("label")) or _str(card.get("label")),
            "phase": _str(entry.get("phase")),
            "state": _str(entry.get("state")),
            "outcome": _str(entry.get("outcome")),
            "exit_code": entry.get("exit_code")
            if isinstance(entry.get("exit_code"), int)
            else None,
            "jarvis_state": _str(entry.get("jarvis_state")),
            "native_state": _str(entry.get("native_state")),
            "submitted_at": _str(entry.get("submitted_at")),
            "started_at": _str(entry.get("started_at")),
            "ended_at": _str(entry.get("ended_at")),
            "clocks": dict(entry["clocks"]) if isinstance(entry.get("clocks"), Mapping) else None,
            "log": _str(entry.get("log")),
            "current": is_current,
        }
        if is_current:
            for carried in (
                "results",
                "outputs",
                "files",
                "artifacts",
                "progress",
                "charge",
                "end",
                "step",
            ):
                if carried in card:
                    item[carried] = card[carried]
        out.append(item)
    return out or [dict(card)]


def compute_job_key(job: Mapping[str, Any]) -> str:
    """Composite key ``operation_id:job_id`` so multiple jobs under one op never collide."""
    op_id = _str(job.get("operation_id")) or ""
    jid = _str(job.get("job_id")) or ""
    if op_id and jid:
        return f"{op_id}:{jid}"
    return op_id or jid


def drop_superseded_placeholders(by_key: dict[str, dict[str, Any]]) -> None:
    """Remove pre-submit ``job_id=None`` op rows once real per-job rows exist for that op."""
    ops_with_jobs = {
        str(job.get("operation_id") or "")
        for job in by_key.values()
        if job.get("operation_id") and job.get("job_id")
    }
    for op_id in ops_with_jobs:
        placeholder = by_key.get(op_id)
        if placeholder is not None and not placeholder.get("job_id"):
            by_key.pop(op_id, None)
