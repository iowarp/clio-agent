"""Fast Compute sites and cluster jobs routes.

``GET /v1/compute/sites`` reads ``clio-relay``'s ``sites.yaml`` directly from disk (<5 ms)
so the Compute page renders at once instead of waiting ~10 s for the relay MCP server to
start up.

``GET /v1/compute/jobs`` lists cluster jobs per site from two generic sources (no per-site
code):
1. CLIO's own ``task_history`` (any task carrying ``io.iowarp.clio-relay/job`` metadata) —
   returned immediately when ``live=false``.
2. When ``live=true``, the relay MCP server's own job-listing / describe tool discovered
   from its MCP tool list, merged with recorded snapshots.

``POST /v1/compute/jobs/{operation_id}/cancel`` cancels a job through its task handle
and/or the relay MCP ``cancel`` tool.

``POST /v1/compute/jobs/{operation_id}/results/pull`` reads or lists result files for a
job via the relay MCP server or recorded task output.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from clio_agent.gact.human_controls import intervene
from clio_agent.gact.relay_quit import RELAY_PLUGIN, _relay_record, _structured
from clio_agent.runtime.relay_sites import sites_file

logger = logging.getLogger(__name__)

JOB_META_KEY = "io.iowarp.clio-relay/job"
_DEFAULT_LIVE_TIMEOUT_S = 30.0
_MAX_LIVE_TIMEOUT_S = 60.0
_ACTIVE_STATES = frozenset({"running", "queued", "ending"})
_STATE_WORDS = {
    "queued": "queued",
    "running": "running",
    "ending": "finishing",
    "completed": "finished",
    "failed": "failed",
    "cancelled": "stopped",
    "timed_out": "timed out",
    "unknown": "unknown",
}


def _format_last_seen_time(iso: str | None) -> str | None:
    dt = _parse_iso(iso)
    if dt is None:
        return None
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _format_state_label(state_source: str, observed_state: str, observed_at: str | None) -> str:
    word = _STATE_WORDS.get(observed_state, observed_state)
    if state_source == "live":
        return f"{word.capitalize()} (live)"
    ts = _format_last_seen_time(observed_at)
    return f"Last seen {word} at {ts}" if ts else f"Last seen {word}"


class ComputeJobCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site: str | None = None
    job_id: str | None = None
    handle: str | None = None


class ComputeJobPullRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    site: str | None = None
    path: str | None = None
    job_id: str | None = None
    handle: str | None = None
    timeout_s: float = Field(default=_DEFAULT_LIVE_TIMEOUT_S, ge=1.0, le=_MAX_LIVE_TIMEOUT_S)


def _str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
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


def _sites_paths(record: Any | None) -> list[Path]:
    paths: list[Path] = []
    if record is not None:
        from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415
        from clio_agent.plugins.setup_state import setup_files  # noqa: PLC0415

        root = plugin_data_dir(str(record.id))
        for relative in setup_files(record):
            candidate = Path(root, relative)
            if candidate not in paths:
                paths.append(candidate)
    default_path = sites_file()
    if default_path not in paths:
        paths.append(default_path)
    return paths


def _format_spend_ask(raw: Any) -> str | None:
    if isinstance(raw, str):
        stripped = raw.strip()
        return stripped or None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
        return f"{float(raw):g} node-hours"
    return None


def _normalize_site_entry(entry: Mapping[str, Any], index: int) -> dict[str, Any]:
    site_id = (
        _str(entry.get("id"))
        or _str(entry.get("name"))
        or _str(entry.get("site"))
        or f"site-{index + 1}"
    )
    name = _str(entry.get("label")) or _str(entry.get("name")) or site_id
    raw_config = entry.get("config")
    config: Mapping[str, Any] = raw_config if isinstance(raw_config, Mapping) else {}
    raw_defaults = entry.get("defaults")
    defaults: Mapping[str, Any] = raw_defaults if isinstance(raw_defaults, Mapping) else {}
    raw_spend = entry.get("spend")
    spend: Mapping[str, Any] = raw_spend if isinstance(raw_spend, Mapping) else {}
    adapter = _str(entry.get("adapter")) or _str(config.get("adapter"))
    protocol = (
        _str(entry.get("protocol"))
        or adapter
        or _str(entry.get("kind"))
        or _str(config.get("kind"))
    )
    address = (
        _str(entry.get("address"))
        or _str(entry.get("host"))
        or _str(config.get("host"))
        or _str(config.get("ssh_profile"))
        or _str(config.get("url"))
        or ""
    )
    scheduler = _str(entry.get("scheduler")) or _str(config.get("scheduler"))
    account = (
        _str(entry.get("account")) or _str(defaults.get("account")) or _str(config.get("account"))
    )
    queue = (
        _str(entry.get("partition"))
        or _str(entry.get("queue"))
        or _str(defaults.get("partition"))
        or _str(defaults.get("queue"))
        or _str(config.get("partition"))
        or _str(config.get("queue"))
    )
    security = (
        _str(entry.get("security"))
        or _str(entry.get("policy"))
        or _str(config.get("security"))
        or _str(config.get("policy"))
    )
    spending = (
        _str(entry.get("spending"))
        or _format_spend_ask(spend.get("ask"))
        or _str(config.get("spending"))
    )
    is_local = (
        (protocol or "").lower() in {"local", "localhost"}
        or address.lower() in {"local", "localhost", "127.0.0.1", "::1"}
        or site_id.lower() == "local"
    )
    return {
        "id": site_id,
        "name": name,
        "address": address,
        "protocol": protocol or ("local" if is_local else "ssh"),
        "scheduler": scheduler,
        "account": account,
        "queue": queue,
        "security": security,
        "spending": spending,
        "local": is_local,
    }


def _read_sites(app: FastAPI) -> dict[str, Any]:
    found = _relay_record(app)
    if found is None:
        return {
            "installed": False,
            "trusted": False,
            "plugin": RELAY_PLUGIN,
            "page": "compute",
            "server_ready": False,
            "sites": [],
        }
    store, record = found
    trusted = bool(store.trusted(record))
    sites: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in _sites_paths(record):
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        entries: list[Mapping[str, Any]] = []
        if isinstance(loaded, list):
            entries = [item for item in loaded if isinstance(item, Mapping)]
        elif isinstance(loaded, Mapping):
            raw_sites = loaded.get("sites")
            if isinstance(raw_sites, list):
                entries = [item for item in raw_sites if isinstance(item, Mapping)]
            elif isinstance(raw_sites, Mapping):
                for key, val in raw_sites.items():
                    if isinstance(val, Mapping):
                        entries.append({"id": str(key), **val})
        for idx, entry in enumerate(entries):
            normalized = _normalize_site_entry(entry, idx)
            if normalized["id"] not in seen:
                seen.add(normalized["id"])
                sites.append(normalized)
    return {
        "installed": True,
        "trusted": trusted,
        "plugin": RELAY_PLUGIN,
        "page": "compute",
        "server_ready": False,
        "sites": sites,
        # Where relay's own command finds itself and its sites, for a client on this
        # machine that adds one (``client.compute.add_site``).
        "relay": {
            "project": str(Path(record.root) / "server"),
            "config_dir": str(sites_file().parent),
        },
    }


def _normalize_job_state(phase: str | None, outcome: str | None, raw_state: str | None) -> str:
    state = (raw_state or "").strip().lower()
    if state in {
        "queued",
        "pending",
        "submitted",
        "running",
        "ending",
        "completing",
        "completed",
        "succeeded",
        "failed",
        "cancelled",
        "canceled",
        "timed_out",
        "timeout",
        "time_limit",
    }:
        if state in {"pending", "submitted"}:
            return "queued"
        if state == "completing":
            return "ending"
        if state == "succeeded":
            return "completed"
        if state == "canceled":
            return "cancelled"
        if state in {"timeout", "time_limit"}:
            return "timed_out"
        return state
    p = (phase or "").strip().lower()
    o = (outcome or "").strip().lower()
    if p in {"planned", "submitted", "queued"}:
        return "queued"
    if p == "running":
        return "running"
    if p == "ending":
        return "ending"
    if p == "ended":
        if o == "succeeded":
            return "completed"
        if o in {"cancelled", "declined"}:
            return "cancelled"
        if o in {"timed_out", "time_limit", "past_limit"}:
            return "timed_out"
        if o == "failed":
            return "failed"
        return "completed"
    return "unknown"


def _extract_charged_units(raw: Mapping[str, Any]) -> tuple[float | None, str | None]:
    for key, default_unit in (
        ("charged_units", "units"),
        ("service_units", "SU"),
        ("su", "SU"),
        ("node_hours", "node-hours"),
        ("cpu_hours", "CPU-hours"),
        ("gpu_hours", "GPU-hours"),
        ("allocation_used", "units"),
        ("cost", "credits"),
    ):
        val = raw.get(key)
        if isinstance(val, Mapping):
            amount = _num(val.get("amount") or val.get("value") or val.get("used"))
            unit = _str(val.get("unit") or val.get("label")) or default_unit
            if amount is not None:
                return amount, unit
        else:
            amount = _num(val)
            if amount is not None:
                unit = _str(raw.get("charged_unit_label")) or _str(raw.get("unit")) or default_unit
                return amount, unit
    accounting = raw.get("accounting") or raw.get("billing") or raw.get("usage")
    if isinstance(accounting, Mapping):
        return _extract_charged_units(accounting)
    return None, None


def _extract_results(raw: Mapping[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _add(
        path: str | None,
        label: str | None = None,
        size_bytes: int | None = None,
        artifact_id: str | None = None,
    ) -> None:
        key = artifact_id or path or ""
        if not key or key in seen:
            return
        seen.add(key)
        results.append(
            {
                "path": path,
                "label": label or (Path(path).name if path else artifact_id or "Result"),
                "size_bytes": size_bytes,
                "artifact_id": artifact_id,
                "pullable": bool(path),
            }
        )

    for key in ("results", "outputs", "files", "artifacts"):
        items = raw.get(key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, str) and item.strip():
                    _add(item.strip())
                elif isinstance(item, Mapping):
                    size_raw = item.get("size_bytes") or item.get("size")
                    size_int = int(size_raw) if isinstance(size_raw, (int, float)) else None
                    _add(
                        _str(item.get("path") or item.get("remote_path") or item.get("file")),
                        _str(item.get("label") or item.get("name")),
                        size_int,
                        _str(item.get("artifact_id") or item.get("id")),
                    )
    for key in ("output_dir", "result_dir", "work_dir", "workdir", "stdout_path", "log_path"):
        val = _str(raw.get(key))
        if val:
            _add(val)
    return results


def _compute_time_used_s(
    raw: Mapping[str, Any],
    started_at: str | None,
    ended_at: str | None,
    *,
    allow_now: bool = False,
) -> float | None:
    for key in ("time_used_s", "elapsed_s", "runtime_s", "duration_s"):
        val = _num(raw.get(key))
        if val is not None and val >= 0:
            return val
    start_dt = _parse_iso(started_at)
    if start_dt is None:
        return None
    end_dt = _parse_iso(ended_at)
    if end_dt is None:
        if not allow_now:
            return None
        end_dt = datetime.now(UTC)
    return max(0.0, (end_dt - start_dt).total_seconds())


def _normalize_job_dict(
    raw: Mapping[str, Any],
    *,
    handle: str | None = None,
    session_id: str | None = None,
    session_title: str | None = None,
    workspace_id: str | None = None,
    fallback_label: str | None = None,
    state_source: str = "recorded",
    fallback_observed_at: str | None = None,
    fallback_site_id: str | None = None,
) -> dict[str, Any] | None:
    operation_id = (
        _str(raw.get("operation_id")) or _str(raw.get("id")) or _str(raw.get("job_id")) or handle
    )
    if not operation_id:
        return None
    job_id = _str(raw.get("job_id")) or _str(raw.get("scheduler_job_id"))
    if not job_id and isinstance(raw.get("components"), list):
        for comp in raw["components"]:
            if isinstance(comp, Mapping):
                job_id = _str(comp.get("scheduler_job_id")) or _str(comp.get("job_id"))
                if job_id:
                    break
    site_obj = raw.get("site")
    if isinstance(site_obj, Mapping):
        site_id = _str(site_obj.get("id")) or _str(site_obj.get("name")) or fallback_site_id or ""
        site_label = _str(site_obj.get("label")) or _str(site_obj.get("name")) or site_id
    else:
        site_id = _str(site_obj) or _str(raw.get("site_id")) or fallback_site_id or ""
        site_label = _str(raw.get("site_label")) or site_id
    phase = _str(raw.get("phase"))
    outcome = _str(raw.get("outcome"))
    if outcome is None and isinstance(raw.get("end"), Mapping):
        outcome = _str(raw["end"].get("how"))
    observed_state = _normalize_job_state(
        phase, outcome, _str(raw.get("state") or raw.get("status"))
    )
    submitted_at = _str(raw.get("submitted_at"))
    started_at = _str(raw.get("started_at"))
    ended_at = _str(raw.get("ended_at"))
    updated_at = _str(raw.get("updated_at")) or _str(raw.get("observed_at"))
    observed_at = updated_at or ended_at or started_at or submitted_at or fallback_observed_at
    # A recorded active state is never presented as current: only live cluster
    # confirmation may report running/queued/ending.
    unverified_active = state_source != "live" and observed_state in _ACTIVE_STATES
    state = "unknown" if unverified_active else observed_state
    effective_phase = "unknown" if unverified_active else (phase or observed_state)
    state_label = _format_state_label(state_source, observed_state, observed_at)
    raw_step = _str(raw.get("step"))
    if state_source == "live":
        step = f"Live: {raw_step}" if raw_step else "Live"
    else:
        step = f"{state_label}: {raw_step}" if raw_step else state_label
    charge_raw = raw.get("charge")
    charge_walltime = charge_raw.get("walltime_s") if isinstance(charge_raw, Mapping) else None
    time_limit_s = _num(
        raw.get("time_limit_s") or raw.get("walltime_s") or raw.get("time_limit") or charge_walltime
    )
    time_used_s = _compute_time_used_s(
        raw,
        started_at,
        ended_at,
        allow_now=(state_source == "live" and observed_state in _ACTIVE_STATES),
    )
    charged_units, charged_unit_label = _extract_charged_units(raw)
    progress_raw = raw.get("progress")
    progress: dict[str, Any] | None = None
    if isinstance(progress_raw, Mapping):
        completed = _num(progress_raw.get("completed"))
        total = _num(progress_raw.get("total"))
        if completed is not None and total is not None and total > 0:
            pct = max(0, min(100, round((completed / total) * 100)))
            progress = {"completed": completed, "total": total, "percent": pct}
    label = (
        _str(raw.get("label"))
        or _str(raw.get("name"))
        or fallback_label
        or (f"Job {job_id}" if job_id else operation_id)
    )
    exit_raw = raw.get("exit_code")
    exit_code = (
        int(exit_raw) if isinstance(exit_raw, int) and not isinstance(exit_raw, bool) else None
    )
    clocks = dict(raw["clocks"]) if isinstance(raw.get("clocks"), Mapping) else None
    current = raw.get("current") if isinstance(raw.get("current"), bool) else None
    return {
        "operation_id": operation_id,
        "job_id": job_id,
        "handle": handle,
        "session_id": session_id,
        "session_title": session_title or "",
        "workspace_id": workspace_id or "",
        "site_id": site_id,
        "site_label": site_label,
        "scheduler": _str(raw.get("scheduler")),
        "partition": _str(raw.get("partition")) or _str(raw.get("queue")),
        "account": _str(raw.get("account")),
        "qos": _str(raw.get("qos")),
        "label": label,
        "kind": _str(raw.get("kind")),
        "phase": effective_phase,
        "outcome": None if unverified_active else outcome,
        "exit_code": None if unverified_active else exit_code,
        "jarvis_state": _str(raw.get("jarvis_state")),
        "native_state": _str(raw.get("native_state")),
        "state": state,
        "state_source": state_source,
        "last_seen_state": observed_state,
        "last_seen_at": observed_at,
        "state_label": state_label,
        "step": step,
        "progress": progress,
        "submitted_at": submitted_at,
        "started_at": started_at,
        "ended_at": ended_at,
        "clocks": clocks,
        "log": _str(raw.get("log")),
        "current": current,
        "updated_at": observed_at,
        "time_used_s": time_used_s,
        "time_limit_s": time_limit_s,
        "charged_units": charged_units,
        "charged_unit_label": charged_unit_label,
        "results": _extract_results(raw),
        "snapshot": (
            dict(raw)
            if not unverified_active and "operation_id" in raw and "phase" in raw
            else None
        ),
    }


def _jobs_from_task_history(app: FastAPI) -> list[dict[str, Any]]:
    history = getattr(app.state, "task_history", None)
    sessions = getattr(app.state, "sessions", None)
    if history is None:
        return []
    jobs: list[dict[str, Any]] = []
    with history.read_view():
        # Collect all active MCP tasks plus recent sessions' MCP tasks (including ended).
        handles: set[str] = set(history.task_handles(kind="MCP"))
        if sessions is not None and hasattr(sessions, "ids"):
            for sid in list(sessions.ids())[:50]:
                if len(handles) >= 200:
                    break
                try:
                    handles.update(history.task_handles(kind="MCP", session_id=sid))
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "compute task history session scan failed session=%s error=%r", sid, exc
                    )
        for handle in handles:
            try:
                task = history.task_snapshot(handle)
            except Exception as exc:  # noqa: BLE001
                logger.warning("compute task snapshot read failed handle=%s error=%r", handle, exc)
                continue
            if task is None:
                continue
            meta = getattr(task, "metadata", None)
            if not isinstance(meta, Mapping):
                continue
            job_raw = meta.get(JOB_META_KEY)
            if not isinstance(job_raw, Mapping):
                continue
            sid = str(getattr(getattr(task, "owner", None), "session_id", "") or "")
            session_title = ""
            workspace_id = ""
            if sessions is not None and sid and hasattr(sessions, "get"):
                session = sessions.get(sid)
                if session is not None:
                    session_title = str(getattr(session, "title", "") or "").strip()
                    workspace_id = str(getattr(session, "workspace_id", "") or "")
            fallback_observed_at = (
                _str(getattr(task, "updated_at", None))
                or _str(getattr(task, "terminal_at", None))
                or _str(getattr(task, "created_at", None))
            )
            from clio_agent.gact.relay_job_runs import expand_card_to_raw_jobs  # noqa: PLC0415

            for expanded in expand_card_to_raw_jobs(job_raw):
                normalized = _normalize_job_dict(
                    expanded,
                    handle=str(getattr(task, "handle", "") or "") or None,
                    session_id=sid or None,
                    session_title=session_title,
                    workspace_id=workspace_id,
                    fallback_label=_str(getattr(task, "label", None)),
                    state_source="recorded",
                    fallback_observed_at=fallback_observed_at,
                )
                if normalized is not None:
                    jobs.append(normalized)
    return jobs


def _jobs_from_recorded_sources(app: FastAPI) -> tuple[list[dict[str, Any]], bool]:
    """Merge recorded jobs from ``task_history`` and ``clio-relay``'s operation store."""
    from clio_agent.gact.relay_job_runs import (  # noqa: PLC0415
        compute_job_key,
        drop_superseded_placeholders,
    )
    from clio_agent.gact.routes._compute_operations import read_relay_operations  # noqa: PLC0415

    task_jobs = _jobs_from_task_history(app)
    op_jobs, has_store = read_relay_operations(app, normalize_job_fn=_normalize_job_dict)
    by_op: dict[str, dict[str, Any]] = {}
    for job in task_jobs:
        key = compute_job_key(job)
        if key:
            by_op[key] = dict(job)
    for job in op_jobs:
        key = compute_job_key(job)
        if not key:
            continue
        existing = by_op.get(key)
        if existing is None:
            by_op[key] = dict(job)
            continue
        new_ts = _parse_iso(job.get("last_seen_at") or job.get("updated_at"))
        old_ts = _parse_iso(existing.get("last_seen_at") or existing.get("updated_at"))
        if new_ts is not None and (old_ts is None or new_ts >= old_ts):
            merged = dict(job)
            for field in (
                "handle",
                "session_id",
                "session_title",
                "workspace_id",
                "snapshot",
                "results",
            ):
                if not merged.get(field) and existing.get(field):
                    merged[field] = existing[field]
            by_op[key] = merged
        else:
            for field in ("job_id", "kind", "scheduler", "partition", "account", "started_at"):
                if not existing.get(field) and job.get(field):
                    existing[field] = job[field]
    drop_superseded_placeholders(by_op)
    return list(by_op.values()), has_store


async def _query_relay_jobs_live(
    app: FastAPI,
    *,
    site: str | None,
    timeout_s: float,
    site_ids: list[str] | None = None,
    site_labels: Mapping[str, str] | None = None,
    open_operations: list[tuple[str | None, str]] | None = None,
    has_operation_store: bool = False,
) -> tuple[list[dict[str, Any]], str | None, list[dict[str, str]]]:
    from clio_agent.gact.routes._compute_relay import (  # noqa: PLC0415
        _structured_payload,
        query_relay_jobs_live,
    )

    observed_now = datetime.now(UTC).isoformat()

    def _normalize_live(
        item: Mapping[str, Any],
        fallback_site: str | None = None,
        state_source: str = "live",
    ) -> dict[str, Any] | None:
        return _normalize_job_dict(
            item,
            state_source=state_source,
            fallback_observed_at=observed_now if state_source == "live" else None,
            fallback_site_id=fallback_site,
        )

    return await query_relay_jobs_live(
        app,
        relay_plugin=RELAY_PLUGIN,
        job_meta_key=JOB_META_KEY,
        structured_fn=_structured_payload,
        str_fn=_str,
        normalize_job_fn=_normalize_live,
        site=site,
        timeout_s=timeout_s,
        site_ids=site_ids,
        site_labels=site_labels,
        open_operations=open_operations,
        has_operation_store=has_operation_store,
    )


def _merge_jobs(
    recorded: list[dict[str, Any]], live_jobs: list[dict[str, Any]], site: str | None
) -> list[dict[str, Any]]:
    from clio_agent.gact.relay_job_runs import (  # noqa: PLC0415
        compute_job_key,
        drop_superseded_placeholders,
    )

    by_key: dict[str, dict[str, Any]] = {}
    job_id_index: dict[tuple[str, str], str] = {}
    for job in recorded:
        key = compute_job_key(job)
        if key:
            by_key[key] = dict(job)
            if job.get("job_id"):
                job_id_index[((job.get("site_id") or "").lower(), str(job["job_id"]))] = key
    for job in live_jobs:
        key = compute_job_key(job)
        if not key:
            continue
        existing_key = key if key in by_key else None
        if existing_key is None and job.get("job_id"):
            existing_key = job_id_index.get(
                ((job.get("site_id") or "").lower(), str(job["job_id"]))
            )
        existing = by_key.pop(existing_key, None) if existing_key else None
        if existing is None:
            by_key[key] = dict(job)
        else:
            # Start from live state/provenance so stale recorded state/step never leaks through;
            # backfill only session/handle metadata that live relay does not carry.
            merged = dict(job)
            for meta_field in (
                "handle",
                "session_id",
                "session_title",
                "workspace_id",
                "results",
            ):
                val = merged.get(meta_field)
                if val is None or val == "" or val == []:
                    existing_val = existing.get(meta_field)
                    if existing_val is not None and existing_val != "" and existing_val != []:
                        merged[meta_field] = existing_val
            by_key[key] = merged
    drop_superseded_placeholders(by_key)
    result = list(by_key.values())
    if site:
        needle = site.strip().lower()
        result = [
            job
            for job in result
            if (job.get("site_id") or "").lower() == needle
            or (job.get("site_label") or "").lower() == needle
        ]
    # Confirmed live active jobs first, then newest updated/started.
    result.sort(
        key=lambda j: (
            0 if j.get("state") in _ACTIVE_STATES else 1,
            -(
                _parse_iso(j.get("updated_at") or j.get("started_at"))
                or datetime.min.replace(tzinfo=UTC)
            ).timestamp(),
        )
    )
    return result


async def _cancel_relay_job(
    app: FastAPI, *, operation_id: str, site: str | None, job_id: str | None
) -> dict[str, Any]:
    from clio_agent.gact.routes._compute_relay import cancel_relay_job  # noqa: PLC0415

    return await cancel_relay_job(
        app,
        relay_plugin=RELAY_PLUGIN,
        operation_id=operation_id,
        site=site,
        job_id=job_id,
    )


async def _pull_relay_results(
    app: FastAPI, *, operation_id: str, body: ComputeJobPullRequest
) -> dict[str, Any]:
    from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import declared_pages, plugin_pages  # noqa: PLC0415
    from clio_agent.gact.plugin_tabs import _prepare_server  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_permission_layers import person_answered  # noqa: PLC0415
    from clio_agent.gact.server_actions import (  # noqa: PLC0415
        _listed_name,
        error_text,
        is_error_result,
        server_tools,
    )

    pages = await run_off_loop(declared_pages, app)
    row = next((page for page in pages if page["plugin"] == RELAY_PLUGIN), None)
    if row is None:
        raise HTTPException(status_code=404, detail="Compute plugin not installed")
    namespace = str(row["server"])

    def _call(executor: Any) -> Any:
        _prepare_server(executor, namespace)
        tools_by_name = {_listed_name(tool): tool for tool in server_tools(executor, namespace)}
        for candidate in ("files_read", "read_file", "files", "pull_results", "describe"):
            if candidate in tools_by_name:
                full = f"{namespace}_{candidate}"
                args: dict[str, Any] = {}
                if body.site:
                    args["site"] = body.site
                if candidate in ("files_read", "files"):
                    args["op"] = "read" if body.path else "list"
                if body.path:
                    args["path"] = body.path
                elif candidate == "describe":
                    args["operation_id"] = operation_id
                from clio_agent.tools.tool_observation import quiet_harness_call  # noqa: PLC0415

                with person_answered(full), quiet_harness_call():
                    return executor.call_tool_result(full, args)
        return None

    context = await plugin_pages(app).context(row["plugin"], row["page"], create=True)
    raw = await asyncio.wait_for(_run_bound(app, context, _call), timeout=body.timeout_s)
    if raw is None:
        raise HTTPException(status_code=404, detail="Result reader unavailable")
    if is_error_result(raw):
        raise HTTPException(status_code=502, detail=error_text(raw))
    structured = _structured(raw)
    text_parts: list[str] = []
    content = getattr(raw, "content", None)
    if isinstance(content, list):
        for block in content:
            text = getattr(block, "text", None)
            if isinstance(text, str):
                text_parts.append(text)
    return {
        "operation_id": operation_id,
        "path": body.path,
        "content": "\n".join(text_parts) if text_parts else None,
        "structured": dict(structured) if isinstance(structured, Mapping) else None,
    }


def register_compute_routes(app: FastAPI) -> None:
    """Register fast Compute site summary and cluster job routes."""

    @app.get("/v1/compute/sites")
    async def get_compute_sites() -> dict[str, Any]:
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        return await run_off_loop(_read_sites, app)

    @app.get("/v1/compute/jobs")
    async def get_compute_jobs(
        site: str | None = Query(default=None),
        live: bool = Query(default=False),
        timeout_s: float = Query(default=_DEFAULT_LIVE_TIMEOUT_S, ge=1.0, le=_MAX_LIVE_TIMEOUT_S),
    ) -> dict[str, Any]:
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        recorded, has_op_store = await run_off_loop(_jobs_from_recorded_sources, app)
        live_jobs: list[dict[str, Any]] = []
        live_error: str | None = None
        site_errors: list[dict[str, str]] = []
        if live:
            sites_info = await run_off_loop(_read_sites, app)
            site_entries = [s for s in (sites_info.get("sites") or []) if isinstance(s, Mapping)]
            known_sites = [
                str(s.get("id") or s.get("name") or "")
                for s in site_entries
                if s.get("id") or s.get("name")
            ]
            site_labels = {
                str(s.get("id") or s.get("name") or ""): str(s.get("name") or s.get("id") or "")
                for s in site_entries
                if s.get("id") or s.get("name")
            }
            open_ops = list(
                dict.fromkeys(
                    (str(job.get("site_id") or "") or None, str(job.get("operation_id") or ""))
                    for job in sorted(
                        recorded,
                        key=lambda item: str(
                            item.get("last_seen_at") or item.get("updated_at") or ""
                        ),
                        reverse=True,
                    )
                    if job.get("operation_id")
                    and str(job.get("phase") or "") != "planned"
                    and str(job.get("last_seen_state") or "") in (_ACTIVE_STATES | {"unknown"})
                )
            )
            if known_sites or sites_info.get("server_ready") or recorded:
                live_jobs, live_error, site_errors = await _query_relay_jobs_live(
                    app,
                    site=site,
                    timeout_s=timeout_s,
                    site_ids=known_sites,
                    site_labels=site_labels,
                    open_operations=open_ops,
                    has_operation_store=has_op_store,
                )
        merged = _merge_jobs(recorded, live_jobs, site)
        return {
            "site": site,
            "live": live,
            "live_error": live_error,
            "site_errors": site_errors,
            "jobs": merged,
        }

    @app.post("/v1/compute/jobs/{operation_id}/cancel")
    async def cancel_compute_job(
        operation_id: str, body: ComputeJobCancelRequest | None = None
    ) -> dict[str, Any]:
        req = body or ComputeJobCancelRequest()
        if req.handle:
            try:
                effect = await intervene(app, req.handle, "cancel")
                return {"cancelled": True, "handle": req.handle, "effect": effect}
            except ValueError:
                pass
        return await _cancel_relay_job(
            app, operation_id=operation_id, site=req.site, job_id=req.job_id
        )

    @app.post("/v1/compute/jobs/{operation_id}/results/pull")
    async def pull_compute_job_results(
        operation_id: str, body: ComputeJobPullRequest | None = None
    ) -> dict[str, Any]:
        return await _pull_relay_results(
            app, operation_id=operation_id, body=body or ComputeJobPullRequest()
        )


__all__ = ["register_compute_routes"]
