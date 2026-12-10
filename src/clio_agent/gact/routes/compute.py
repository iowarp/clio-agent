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
import json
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
_DEFAULT_LIVE_TIMEOUT_S = 12.0
_MAX_LIVE_TIMEOUT_S = 30.0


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
    protocol = _str(entry.get("protocol")) or _str(entry.get("kind")) or _str(config.get("kind"))
    address = (
        _str(entry.get("address"))
        or _str(entry.get("host"))
        or _str(config.get("host"))
        or _str(config.get("ssh_profile"))
        or _str(config.get("url"))
        or ""
    )
    scheduler = _str(entry.get("scheduler")) or _str(config.get("scheduler"))
    account = _str(entry.get("account")) or _str(config.get("account"))
    queue = (
        _str(entry.get("partition"))
        or _str(entry.get("queue"))
        or _str(config.get("partition"))
        or _str(config.get("queue"))
    )
    security = _str(entry.get("security")) or _str(config.get("security"))
    spending = _str(entry.get("spending")) or _str(config.get("spending"))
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
    }:
        if state in {"pending", "submitted"}:
            return "queued"
        if state == "completing":
            return "ending"
        if state == "succeeded":
            return "completed"
        if state == "canceled":
            return "cancelled"
        if state == "timeout":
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
        if o in {"timed_out", "past_limit"}:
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
    raw: Mapping[str, Any], started_at: str | None, ended_at: str | None
) -> float | None:
    for key in ("time_used_s", "elapsed_s", "runtime_s", "duration_s"):
        val = _num(raw.get(key))
        if val is not None and val >= 0:
            return val
    start_dt = _parse_iso(started_at)
    if start_dt is None:
        return None
    end_dt = _parse_iso(ended_at) or datetime.now(UTC)
    return max(0.0, (end_dt - start_dt).total_seconds())


def _normalize_job_dict(
    raw: Mapping[str, Any],
    *,
    handle: str | None = None,
    session_id: str | None = None,
    session_title: str | None = None,
    workspace_id: str | None = None,
    fallback_label: str | None = None,
) -> dict[str, Any] | None:
    operation_id = (
        _str(raw.get("operation_id")) or _str(raw.get("id")) or _str(raw.get("job_id")) or handle
    )
    if not operation_id:
        return None
    job_id = _str(raw.get("job_id")) or _str(raw.get("scheduler_job_id"))
    site_obj = raw.get("site")
    if isinstance(site_obj, Mapping):
        site_id = _str(site_obj.get("id")) or _str(site_obj.get("name")) or ""
        site_label = _str(site_obj.get("label")) or _str(site_obj.get("name")) or site_id
    else:
        site_id = _str(site_obj) or _str(raw.get("site_id")) or ""
        site_label = _str(raw.get("site_label")) or site_id
    phase = _str(raw.get("phase"))
    outcome = _str(raw.get("outcome"))
    state = _normalize_job_state(phase, outcome, _str(raw.get("state") or raw.get("status")))
    started_at = _str(raw.get("started_at"))
    ended_at = _str(raw.get("ended_at"))
    updated_at = _str(raw.get("updated_at"))
    time_limit_s = _num(raw.get("time_limit_s") or raw.get("walltime_s"))
    time_used_s = _compute_time_used_s(raw, started_at, ended_at)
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
        "phase": phase or state,
        "outcome": outcome,
        "state": state,
        "step": _str(raw.get("step")),
        "progress": progress,
        "started_at": started_at,
        "ended_at": ended_at,
        "updated_at": updated_at,
        "time_used_s": time_used_s,
        "time_limit_s": time_limit_s,
        "charged_units": charged_units,
        "charged_unit_label": charged_unit_label,
        "results": _extract_results(raw),
        "snapshot": dict(raw) if "operation_id" in raw and "phase" in raw else None,
    }


def _jobs_from_task_history(app: FastAPI) -> list[dict[str, Any]]:
    history = getattr(app.state, "task_history", None)
    store = getattr(app.state, "store", None)
    if history is None:
        return []
    jobs: list[dict[str, Any]] = []
    with history.read_view():
        # Page recent tasks (active + recent completed) across all sessions.
        try:
            page = history.query_tasks(limit=200, order="newest")
            tasks = list(getattr(page, "tasks", page) or ())
        except Exception:  # noqa: BLE001
            tasks = []
        for task in tasks:
            meta = getattr(task, "metadata", None)
            if not isinstance(meta, Mapping):
                continue
            job_raw = meta.get(JOB_META_KEY)
            if not isinstance(job_raw, Mapping):
                continue
            sid = str(getattr(getattr(task, "owner", None), "session_id", "") or "")
            session_title = ""
            workspace_id = ""
            if store is not None and sid and hasattr(store, "get_session"):
                session = store.get_session(sid)
                if session is not None:
                    session_title = str(getattr(session, "title", "") or "").strip()
                    workspace_id = str(getattr(session, "workspace_id", "") or "")
            normalized = _normalize_job_dict(
                job_raw,
                handle=str(getattr(task, "handle", "") or "") or None,
                session_id=sid or None,
                session_title=session_title,
                workspace_id=workspace_id,
                fallback_label=_str(getattr(task, "label", None)),
            )
            if normalized is not None:
                jobs.append(normalized)
    return jobs


def _extract_jobs_from_mcp_result(raw: Any) -> list[dict[str, Any]]:
    """Extract normalized job dicts from a relay MCP tool result (generic, no per-site code)."""

    from clio_agent.gact.server_actions import is_error_result  # noqa: PLC0415

    if is_error_result(raw):
        return []
    payload: Any = _structured(raw)
    if payload is None:
        # Try parsing JSON from text content blocks.
        content = getattr(raw, "content", None)
        if content is None and isinstance(raw, Mapping):
            content = raw.get("content")
        if isinstance(content, list):
            for block in content:
                text = (
                    getattr(block, "text", None)
                    if not isinstance(block, Mapping)
                    else block.get("text")
                )
                if isinstance(text, str) and text.strip().startswith(("{", "[")):
                    try:
                        payload = json.loads(text)
                        break
                    except json.JSONDecodeError:
                        continue
    items: list[Mapping[str, Any]] = []
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, Mapping)]
    elif isinstance(payload, Mapping):
        if isinstance(payload.get(JOB_META_KEY), Mapping):
            items.append(payload[JOB_META_KEY])
        for key in ("jobs", "operations", "items", "active_jobs", "recent_jobs"):
            seq = payload.get(key)
            if isinstance(seq, list):
                items.extend(item for item in seq if isinstance(item, Mapping))
        if not items and ("operation_id" in payload or "job_id" in payload):
            items.append(payload)
    out: list[dict[str, Any]] = []
    for item in items:
        normalized = _normalize_job_dict(item)
        if normalized is not None:
            out.append(normalized)
    return out


async def _query_relay_jobs_live(
    app: FastAPI, *, site: str | None, timeout_s: float
) -> tuple[list[dict[str, Any]], str | None]:
    from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import declared_pages, plugin_pages  # noqa: PLC0415
    from clio_agent.gact.plugin_tabs import PluginTabError, _prepare_server  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_permission_layers import person_answered  # noqa: PLC0415
    from clio_agent.gact.server_actions import _listed_name, server_tools  # noqa: PLC0415

    pages = await run_off_loop(declared_pages, app)
    row = next((page for page in pages if page["plugin"] == RELAY_PLUGIN), None)
    if row is None:
        return [], None

    namespace = str(row["server"])

    def _call(executor: Any) -> Any:
        _prepare_server(executor, namespace)
        tools_by_name = {_listed_name(tool): tool for tool in server_tools(executor, namespace)}
        # Prefer dedicated job-list tools if relay declares one, else generic describe/status.
        for candidate in ("jobs", "list_jobs", "job_list", "describe", "status"):
            if candidate in tools_by_name:
                full = f"{namespace}_{candidate}"
                args: dict[str, Any] = {}
                if site:
                    args["site"] = site
                with person_answered(full):
                    return executor.call_tool_result(full, args)
        return None

    try:
        context = await plugin_pages(app).context(row["plugin"], row["page"], create=True)
        raw = await asyncio.wait_for(_run_bound(app, context, _call), timeout=timeout_s)
    except TimeoutError:
        return [], "Timed out waiting for cluster job status"
    except PluginTabError as exc:
        return [], str(exc)
    except Exception as exc:  # noqa: BLE001
        logger.info("compute live jobs query failed: %r", exc)
        return [], str(exc)

    if raw is None:
        return [], None
    return _extract_jobs_from_mcp_result(raw), None


def _merge_jobs(
    recorded: list[dict[str, Any]], live_jobs: list[dict[str, Any]], site: str | None
) -> list[dict[str, Any]]:
    by_key: dict[str, dict[str, Any]] = {}
    for job in recorded:
        key = job["operation_id"] or job.get("job_id") or ""
        if key:
            by_key[key] = dict(job)
    for job in live_jobs:
        key = job["operation_id"] or job.get("job_id") or ""
        if not key:
            continue
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = dict(job)
        else:
            merged = dict(existing)
            for field, val in job.items():
                if val is not None and val != "" and val != []:
                    merged[field] = val
            by_key[key] = merged
    result = list(by_key.values())
    if site:
        needle = site.strip().lower()
        result = [
            job
            for job in result
            if (job.get("site_id") or "").lower() == needle
            or (job.get("site_label") or "").lower() == needle
        ]
    # Active jobs first, then newest updated/started.
    active_states = {"running", "queued", "ending"}
    result.sort(
        key=lambda j: (
            0 if j.get("state") in active_states else 1,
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
    from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import declared_pages, plugin_pages  # noqa: PLC0415
    from clio_agent.gact.plugin_tabs import _prepare_server  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_permission_layers import person_answered  # noqa: PLC0415
    from clio_agent.gact.server_actions import (  # noqa: PLC0415
        _listed_name,
        is_error_result,
        server_tools,
    )

    pages = await run_off_loop(declared_pages, app)
    row = next((page for page in pages if page["plugin"] == RELAY_PLUGIN), None)
    if row is None:
        return {"cancelled": False, "detail": "Compute plugin not installed"}
    namespace = str(row["server"])

    def _call(executor: Any) -> Any:
        _prepare_server(executor, namespace)
        tools_by_name = {_listed_name(tool): tool for tool in server_tools(executor, namespace)}
        for candidate in ("cancel", "cancel_job"):
            if candidate in tools_by_name:
                full = f"{namespace}_{candidate}"
                args: dict[str, Any] = {"operation_id": operation_id}
                if job_id:
                    args["job_id"] = job_id
                if site:
                    args["site"] = site
                with person_answered(full):
                    return executor.call_tool_result(full, args)
        return None

    context = await plugin_pages(app).context(row["plugin"], row["page"], create=True)
    raw = await asyncio.wait_for(_run_bound(app, context, _call), timeout=15.0)
    if raw is None:
        return {"cancelled": False, "detail": "Cancel tool unavailable"}
    return {"cancelled": not is_error_result(raw)}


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
                if body.path:
                    args["path"] = body.path
                elif candidate == "describe":
                    args["operation_id"] = operation_id
                with person_answered(full):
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

        recorded = await run_off_loop(_jobs_from_task_history, app)
        live_jobs: list[dict[str, Any]] = []
        live_error: str | None = None
        if live:
            sites_info = await run_off_loop(_read_sites, app)
            if sites_info.get("sites") or sites_info.get("server_ready") or recorded:
                live_jobs, live_error = await _query_relay_jobs_live(
                    app, site=site, timeout_s=timeout_s
                )
        merged = _merge_jobs(recorded, live_jobs, site)
        return {
            "site": site,
            "live": live,
            "live_error": live_error,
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
