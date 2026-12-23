"""Read-only reader for clio-relay's durable ``state/operations/op_*.json`` store.

``relay_serve`` MCP tasks complete as soon as a service is ready (so they leave
``task_history``'s active MCP task set), while ``clio-relay`` durably persists every
``run`` and ``serve`` operation to ``<plugin_data_dir>/state/operations/op_*.json`` and
keeps it updated while the job runs. Reading that store directly keeps Compute fast
(<5 ms) and ensures every relay-started job and service appears regardless of liveness
or task completion, with honest ``recorded`` provenance until live-confirmed.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from clio_agent.gact.relay_quit import _relay_record
from clio_agent.runtime.relay_sites import sites_file

logger = logging.getLogger(__name__)

_JOB_KINDS = frozenset({"run", "serve", "install"})
_MAX_OPERATION_FILES = 200


def operation_store_dirs(app: FastAPI | None) -> list[Path]:
    """Return existing ``state/operations`` directories for the relay plugin."""
    candidates: list[Path] = []
    if app is not None:
        found = _relay_record(app)
        if found is not None:
            _, record = found
            from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415

            candidates.append(Path(plugin_data_dir(str(record.id)), "state", "operations"))
    default_sites = sites_file()
    candidates.append(default_sites.parent.parent / "state" / "operations")

    existing: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved in seen:
            continue
        seen.add(resolved)
        if path.is_dir():
            existing.append(path)
    return existing


def _read_json_retry(path: Path) -> Mapping[str, Any] | None:
    """Read one operation JSON file, retrying briefly on Windows atomic-rename contention."""
    for attempt in range(3):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, Mapping) else None
        except PermissionError:
            if attempt < 2:
                time.sleep(0.02 * (attempt + 1))
                continue
            logger.debug("compute relay op read skipped (locked): %s", path)
            return None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return None
    return None


def _extract_native_id(handle: Any) -> str | None:
    if not isinstance(handle, Mapping):
        return None
    direct = handle.get("native_id")
    if isinstance(direct, (str, int)) and str(direct).strip():
        return str(direct).strip()
    data = handle.get("data")
    if isinstance(data, Mapping):
        remote = data.get("remote")
        if isinstance(remote, Mapping):
            nested = remote.get("native_id")
            if isinstance(nested, (str, int)) and str(nested).strip():
                return str(nested).strip()
    return None


def _extract_scheduler(handle: Any, plan: Mapping[str, Any]) -> str | None:
    sched = plan.get("scheduler")
    if isinstance(sched, str) and sched.strip():
        return sched.strip()
    if isinstance(handle, Mapping):
        data = handle.get("data")
        if isinstance(data, Mapping):
            for container in (data, data.get("remote")):
                if isinstance(container, Mapping):
                    inner = container.get("data")
                    if isinstance(inner, Mapping):
                        val = inner.get("scheduler")
                        if isinstance(val, str) and val.strip():
                            return val.strip()
                    val = container.get("scheduler")
                    if isinstance(val, str) and val.strip():
                        return val.strip()
    return None


def _phase_and_outcome(raw_state: str, exit_code: Any) -> tuple[str, str | None, str]:
    state = raw_state.strip().lower()
    if state == "awaiting_input":
        return "planned", None, "queued"
    if state in {"submitting", "queued", "pending"}:
        return "queued", None, "queued"
    if state == "running":
        return "running", None, "running"
    if state == "completed":
        if isinstance(exit_code, int) and exit_code != 0:
            return "ended", "failed", "failed"
        return "ended", "succeeded", "completed"
    if state == "failed":
        return "ended", "failed", "failed"
    if state in {"cancelled", "canceled"}:
        return "ended", "cancelled", "cancelled"
    return "unknown", None, state or "unknown"


def _operation_to_raw_job(
    doc: Mapping[str, Any],
) -> tuple[dict[str, Any], str | None, str | None] | None:
    kind = str(doc.get("kind") or "").strip().lower()
    if kind not in _JOB_KINDS:
        return None
    operation_id = str(doc.get("operation_id") or "").strip()
    if not operation_id:
        return None

    spec = doc.get("spec")
    spec_map: Mapping[str, Any] = spec if isinstance(spec, Mapping) else {}
    job_spec = spec_map.get("job")
    job_spec_map: Mapping[str, Any] = job_spec if isinstance(job_spec, Mapping) else spec_map
    pkg = job_spec_map.get("package")
    pkg_name = (
        str(pkg.get("name") or "").strip()
        if isinstance(pkg, Mapping)
        else (str(pkg).strip() if isinstance(pkg, str) else "")
    )
    label = str(job_spec_map.get("name") or "").strip() or pkg_name or operation_id

    result = doc.get("result")
    result_map: Mapping[str, Any] = result if isinstance(result, Mapping) else {}
    plan = result_map.get("plan")
    plan_map: Mapping[str, Any] = plan if isinstance(plan, Mapping) else {}
    attrs = job_spec_map.get("attributes")
    attrs_map: Mapping[str, Any] = attrs if isinstance(attrs, Mapping) else {}

    handle = doc.get("handle")
    native_id = _extract_native_id(handle)
    scheduler = _extract_scheduler(handle, plan_map)
    phase, outcome, normalized_state = _phase_and_outcome(
        str(doc.get("state") or ""), doc.get("exit_code")
    )

    observed_at = None
    for candidate in (
        result_map.get("observed_at"),
        doc.get("changed_at"),
        doc.get("updated_at"),
        doc.get("created_at"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            observed_at = candidate.strip()
            break

    caller = str(doc.get("caller") or "").strip()
    session_id = caller.removeprefix("client:") if caller.startswith("client:") else None

    raw_job: dict[str, Any] = {
        "operation_id": operation_id,
        "job_id": native_id,
        "site": doc.get("site"),
        "kind": kind,
        "label": label,
        "scheduler": scheduler,
        "partition": plan_map.get("partition") or attrs_map.get("queue_name"),
        "account": plan_map.get("account") or attrs_map.get("account"),
        "qos": plan_map.get("qos"),
        "phase": phase,
        "outcome": outcome,
        "exit_code": doc.get("exit_code") if isinstance(doc.get("exit_code"), int) else None,
        "jarvis_state": result_map.get("jarvis_state"),
        "native_state": result_map.get("native_state"),
        "state": normalized_state,
        "started_at": result_map.get("started_at"),
        "ended_at": result_map.get("ended_at")
        or (doc.get("updated_at") if phase == "ended" else None),
        "updated_at": observed_at,
        "observed_at": observed_at,
        "time_limit_s": plan_map.get("time_limit_s") or attrs_map.get("duration_seconds"),
        "progress": result_map.get("progress"),
        "outputs": doc.get("outputs"),
        "charge": result_map.get("charge"),
    }
    return raw_job, session_id, observed_at


def _operation_to_raw_jobs(
    doc: Mapping[str, Any],
) -> list[tuple[dict[str, Any], str | None, str | None]]:
    from clio_agent.gact.relay_job_runs import (  # noqa: PLC0415
        doc_jobs_to_card_entries,
        doc_never_submitted,
        expand_card_to_raw_jobs,
    )

    if doc_never_submitted(doc):
        return []
    parsed = _operation_to_raw_job(doc)
    if parsed is None:
        return []
    raw_job, session_id, observed_at = parsed
    entries = doc_jobs_to_card_entries(doc, own_card=raw_job)
    if not entries:
        return [parsed]
    expanded = expand_card_to_raw_jobs({**raw_job, "jobs": entries})
    return [
        (
            item,
            session_id,
            item.get("ended_at")
            or item.get("started_at")
            or item.get("submitted_at")
            or observed_at,
        )
        for item in expanded
    ]


def read_relay_operations(
    app: FastAPI,
    *,
    normalize_job_fn: Callable[..., dict[str, Any] | None],
) -> tuple[list[dict[str, Any]], bool]:
    """Read durable ``run``, ``serve`` and ``install`` operations from ``clio-relay``'s store.

    Returns ``(jobs, has_store)`` where ``has_store`` is True when a relay operations
    directory exists on disk.
    """
    from clio_agent.gact.relay_job_runs import compute_job_key  # noqa: PLC0415

    dirs = operation_store_dirs(app)
    if not dirs:
        has_relay = _relay_record(app) is not None or sites_file().is_file()
        return [], has_relay

    sessions = getattr(app.state, "sessions", None)
    files: list[tuple[float, Path]] = []
    for directory in dirs:
        try:
            for entry in directory.glob("op_*.json"):
                try:
                    files.append((entry.stat().st_mtime, entry))
                except OSError:
                    continue
        except OSError:
            continue
    files.sort(key=lambda pair: pair[0], reverse=True)

    jobs: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for _, path in files[:_MAX_OPERATION_FILES]:
        doc = _read_json_retry(path)
        if doc is None:
            continue
        for raw_job, session_id, observed_at in _operation_to_raw_jobs(doc):
            key = compute_job_key(raw_job)
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)

            session_title = ""
            workspace_id = ""
            if sessions is not None and session_id and hasattr(sessions, "get"):
                try:
                    session = sessions.get(session_id)
                    if session is not None:
                        session_title = str(getattr(session, "title", "") or "").strip()
                        workspace_id = str(getattr(session, "workspace_id", "") or "")
                except Exception:  # noqa: BLE001
                    pass

            normalized = normalize_job_fn(
                raw_job,
                session_id=session_id,
                session_title=session_title,
                workspace_id=workspace_id,
                fallback_label=raw_job.get("label"),
                state_source="recorded",
                fallback_observed_at=observed_at,
            )
            if normalized is not None:
                jobs.append(normalized)
    return jobs, True


_TERMINAL_OP_STATES = frozenset(
    {
        "completed",
        "complete",
        "succeeded",
        "failed",
        "cancelled",
        "canceled",
        "stopped",
        "ended",
        "timed_out",
    }
)
_ACTIVE_CARD_PHASES = frozenset(
    {"running", "ready", "starting", "serving", "queued", "submitted", "pending"}
)


def read_operation_doc(app: FastAPI | None, operation_id: str) -> Mapping[str, Any] | None:
    """Read a single ``clio-relay`` operation document by ``operation_id`` (O(1) lookup)."""
    op_id = str(operation_id or "").strip()
    if not op_id or "/" in op_id or "\\" in op_id or ".." in op_id:
        return None
    for directory in operation_store_dirs(app):
        path = directory / f"{op_id}.json"
        if path.is_file():
            return _read_json_retry(path)
    return None


def operation_job_id(doc: Mapping[str, Any]) -> str:
    """The scheduler or backend job id a relay operation document records, or ``""``."""
    return str(_extract_native_id(doc.get("handle")) or "").strip()


def is_operation_terminal(app: FastAPI | None, operation_id: str) -> bool:
    """Return True when ``operation_id`` has reached a terminal state in relay's store."""
    doc = read_operation_doc(app, operation_id)
    if not isinstance(doc, Mapping):
        return False
    state = str(doc.get("state") or "").strip().lower()
    return state in _TERMINAL_OP_STATES


def reconcile_relay_job_card(
    app: FastAPI | None, metadata: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """Refresh a stale ``io.iowarp.clio-relay/job`` task-snapshot card from relay's operation store.

    ``relay_serve`` completes its MCP task at readiness, freezing its task snapshot at
    ``phase: running`` / ``service: ready`` even after Slurm or relay later ends the
    service. Reconciling against ``state/operations/<operation_id>.json`` keeps task
    snapshots truthful without adding a network round-trip.
    """
    if not isinstance(metadata, Mapping):
        return None
    from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META  # noqa: PLC0415

    raw_card = metadata.get(RELAY_JOB_META)
    if not isinstance(raw_card, Mapping):
        return None
    op_id = str(raw_card.get("operation_id") or "").strip()
    if not op_id:
        return None
    card_phase = str(raw_card.get("phase") or raw_card.get("state") or "").strip().lower()
    card_service = raw_card.get("service")
    service_still_active = (
        isinstance(card_service, str) and card_service.strip().lower() in _ACTIVE_CARD_PHASES
    )
    if not service_still_active and isinstance(card_service, Mapping):
        svc_state = (
            str(card_service.get("state") or card_service.get("status") or "").strip().lower()
        )
        service_still_active = svc_state in _ACTIVE_CARD_PHASES
    doc = read_operation_doc(app, op_id)
    if not isinstance(doc, Mapping):
        return None
    op_state = str(doc.get("state") or "").strip().lower()
    needs_terminal_reconcile = (
        card_phase in _ACTIVE_CARD_PHASES or service_still_active
    ) and op_state in _TERMINAL_OP_STATES
    from clio_agent.gact.relay_job_runs import (  # noqa: PLC0415
        doc_jobs_to_card_entries,
        merge_card_jobs,
    )

    site_val = raw_card.get("site")
    site_label = (
        str(site_val.get("label") or site_val.get("name") or "")
        if isinstance(site_val, Mapping)
        else str(raw_card.get("site_label") or site_val or "")
    )
    merged_jobs = merge_card_jobs(
        raw_card.get("jobs"),
        doc_jobs_to_card_entries(doc, site_label=site_label or None, own_card=raw_card),
    )
    if not needs_terminal_reconcile and merged_jobs is None:
        return None

    updated_card = dict(raw_card)
    if merged_jobs is not None:
        updated_card["jobs"] = merged_jobs
    if needs_terminal_reconcile:
        updated_card["phase"] = op_state
        if "state" in updated_card:
            updated_card["state"] = op_state
        res = doc.get("result")
        res_map = res if isinstance(res, Mapping) else {}
        observed_at = str(
            doc.get("updated_at") or res_map.get("observed_at") or doc.get("completed_at") or ""
        ).strip()
        if observed_at:
            updated_card["updated_at"] = observed_at
        native_state = str(res_map.get("native_state") or "").strip()
        if native_state:
            updated_card["native_state"] = native_state
        jarvis_state = str(res_map.get("jarvis_state") or "").strip()
        if jarvis_state:
            updated_card["jarvis_state"] = jarvis_state
        if isinstance(card_service, str):
            updated_card["service"] = op_state
        elif isinstance(card_service, Mapping):
            svc_copy = dict(card_service)
            svc_copy["state"] = op_state
            if "status" in svc_copy:
                svc_copy["status"] = op_state
            updated_card["service"] = svc_copy
    updated_meta = dict(metadata)
    updated_meta[RELAY_JOB_META] = updated_card
    return updated_meta
