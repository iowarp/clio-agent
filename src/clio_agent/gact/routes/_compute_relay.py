"""Live relay MCP query helpers for the Compute routes."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import FastAPI

from clio_agent.tools.tool_observation import quiet_harness_call

logger = logging.getLogger(__name__)


def _structured_payload(raw: Any) -> Mapping[str, Any] | None:
    """Return the structured MCP payload without unwrapping a relay operation view's ``result``."""

    structured = getattr(raw, "structured_content", None)
    if structured is None and isinstance(raw, Mapping):
        structured = raw.get("structuredContent") or raw.get("structured_content")
    if isinstance(structured, Mapping):
        # FastMCP wraps bare-model returns in {"result": <payload>}, whereas relay
        # operation views carry both top-level operation_id/job and a nested "result"
        # dict (charge/plan/endpoint). Only unwrap when the outer dict is a pure wrapper.
        if (
            isinstance(structured.get("result"), Mapping)
            and "operation_id" not in structured
            and "job" not in structured
            and "jobs" not in structured
            and "sites" not in structured
            and "refusal" not in structured
            and "last_known" not in structured
        ):
            structured = structured["result"]
        return structured
    return None


def _payload_refusal(payload: Any) -> str | None:
    """Return a plain refusal reason when relay could not reach a site or observe a job."""

    if not isinstance(payload, Mapping):
        return None
    last_known = payload.get("last_known")
    if not isinstance(last_known, Mapping):
        job_val = payload.get("job")
        if isinstance(job_val, Mapping):
            last_known = job_val.get("last_known")
    if isinstance(last_known, Mapping) and (
        last_known.get("current") is False or last_known.get("why") or last_known.get("reason")
    ):
        why = last_known.get("why") or last_known.get("message") or last_known.get("reason")
        if isinstance(why, str) and why.strip():
            return why.strip()
        return "Site unreachable"
    refusal = payload.get("refusal")
    if isinstance(refusal, Mapping):
        msg = refusal.get("message") or refusal.get("detail") or refusal.get("code")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
        return "Site unreachable"
    if isinstance(refusal, str) and refusal.strip():
        return refusal.strip()
    if "info" in payload and payload.get("info") is None:
        return "Site unreachable"
    return None


def extract_jobs_from_mcp_result(
    raw: Any,
    *,
    job_meta_key: str,
    structured_fn: Callable[[Any], Any],
    normalize_job_fn: Callable[[Mapping[str, Any], str | None, str], dict[str, Any] | None],
    fallback_site: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Extract normalized job dicts and any site-unreachable refusal from a relay MCP result."""

    from clio_agent.gact.server_actions import is_error_result  # noqa: PLC0415

    payload: Any = structured_fn(raw)
    if payload is None:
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
    # Relay marks failed-job describe(job=...) results with isError=True even when the
    # structured job snapshot was fetched cleanly; only bail when no job payload is present.
    has_job_payload = isinstance(payload, Mapping) and (
        isinstance(payload.get("job"), Mapping)
        or isinstance(payload.get(job_meta_key), Mapping)
        or "operation_id" in payload
        or "job_id" in payload
    )
    if is_error_result(raw) and not has_job_payload:
        return [], None
    refusal = _payload_refusal(payload)
    state_source = "recorded" if refusal is not None else "live"
    items: list[Mapping[str, Any]] = []
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, Mapping)]
    elif isinstance(payload, Mapping):
        if isinstance(payload.get(job_meta_key), Mapping):
            items.append(payload[job_meta_key])
        if isinstance(payload.get("job"), Mapping):
            items.append(payload["job"])
        if not items and "operation_id" in payload:
            # A single op card carries its own nested per-job ``jobs[]`` list; keep it
            # intact so ``expand_card_to_raw_jobs`` inherits operation_id and site.
            items.append(payload)
        else:
            for key in ("jobs", "operations", "items", "active_jobs", "recent_jobs"):
                seq = payload.get(key)
                if isinstance(seq, list):
                    items.extend(item for item in seq if isinstance(item, Mapping))
            if not items and "job_id" in payload:
                items.append(payload)
    from clio_agent.gact.relay_job_runs import expand_card_to_raw_jobs  # noqa: PLC0415

    out: list[dict[str, Any]] = []
    for item in items:
        for expanded in expand_card_to_raw_jobs(item):
            normalized = normalize_job_fn(expanded, fallback_site, state_source)
            if normalized is not None:
                out.append(normalized)
    return out, refusal


def extract_site_ids_from_mcp_result(
    raw: Any,
    *,
    structured_fn: Callable[[Any], Any],
    str_fn: Callable[[Any], str | None],
) -> list[str]:
    """Extract configured site ids from a relay ``describe()`` result."""

    payload = structured_fn(raw)
    if not isinstance(payload, Mapping):
        return []
    sites = payload.get("sites")
    if not isinstance(sites, list):
        return []
    out: list[str] = []
    for item in sites:
        if isinstance(item, Mapping):
            sid = str_fn(item.get("id")) or str_fn(item.get("name"))
            if sid and sid not in out:
                out.append(sid)
    return out


async def query_relay_jobs_live(
    app: FastAPI,
    *,
    relay_plugin: str,
    job_meta_key: str,
    structured_fn: Callable[[Any], Any],
    str_fn: Callable[[Any], str | None],
    normalize_job_fn: Callable[[Mapping[str, Any], str | None, str], dict[str, Any] | None],
    site: str | None,
    timeout_s: float,
    site_ids: list[str] | None = None,
    site_labels: Mapping[str, str] | None = None,
    open_operations: list[tuple[str | None, str]] | None = None,
    has_operation_store: bool = False,
) -> tuple[list[dict[str, Any]], str | None, list[dict[str, str]]]:
    """Query the live relay MCP server for active/recent jobs."""

    from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import declared_pages, plugin_pages  # noqa: PLC0415
    from clio_agent.gact.plugin_tabs import PluginTabError, _prepare_server  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_permission_layers import person_answered  # noqa: PLC0415
    from clio_agent.gact.server_actions import (  # noqa: PLC0415
        _listed_name,
        error_text,
        is_error_result,
        server_tools,
    )

    # When relay's durable operation store is present and there are no open operations
    # to refresh, every known job is already terminal or planned; skip spawning relay
    # and avoid heavy describe(site=...) hardware/package discovery.
    ops_to_refresh = [
        (op_site, op_id)
        for op_site, op_id in (open_operations or [])
        if op_id and (not site or (op_site or "").lower() == site.lower())
    ]
    if has_operation_store and not ops_to_refresh:
        return [], None, []

    label_map = {k.lower(): v for k, v in (site_labels or {}).items() if k and v}

    def _label_for(sid: str | None) -> str:
        if not sid:
            return ""
        return label_map.get(sid.lower(), sid)

    def _site_error_entry(sid: str | None, message: str) -> dict[str, str]:
        clean_id = (sid or "").strip()
        return {
            "site_id": clean_id,
            "site_label": _label_for(clean_id),
            "error": message.strip(),
        }

    pages = await run_off_loop(declared_pages, app)
    row = next((page for page in pages if page["plugin"] == relay_plugin), None)
    if row is None:
        return [], None, []
    namespace = str(row["server"])

    def _call(executor: Any) -> tuple[list[tuple[str | None, Any]], list[tuple[str | None, str]]]:
        target_ns = namespace
        if not target_ns:
            candidates: list[str] = []
            for attr in ("_external_clients", "external_servers", "_clients"):
                mapping = getattr(executor, attr, None)
                if isinstance(mapping, Mapping):
                    candidates.extend(str(k) for k in mapping)
            for srv in candidates:
                if "relay" in srv.lower():
                    target_ns = srv
                    break
        if not target_ns:
            return [], []
        _prepare_server(executor, target_ns)
        tools_by_name = {_listed_name(tool): tool for tool in server_tools(executor, target_ns)}
        for candidate in ("jobs", "list_jobs", "job_list"):
            if candidate in tools_by_name:
                full = f"{target_ns}_{candidate}"
                args: dict[str, Any] = {"site": site} if site else {}
                with person_answered(full), quiet_harness_call():
                    res = executor.call_tool_result(full, args)
                if is_error_result(res):
                    return [], [(site, error_text(res))]
                return [(site, res)], []
        for candidate in ("describe", "status"):
            if candidate not in tools_by_name:
                continue
            full = f"{target_ns}_{candidate}"
            # Prefer lightweight per-job describe(job=...) over heavy describe(site=...),
            # which also runs remote package listing and full site resource-graph discovery.
            if candidate == "describe" and ops_to_refresh:
                raws: list[tuple[str | None, Any]] = []
                errors: list[tuple[str | None, str]] = []
                failed_sites: set[str] = set()
                for op_site, op_id in ops_to_refresh[:20]:
                    site_key = (op_site or "").lower()
                    if site_key and site_key in failed_sites:
                        continue
                    try:
                        with person_answered(full), quiet_harness_call():
                            res = executor.call_tool_result(full, {"job": op_id})
                        structured = structured_fn(res)
                        has_payload = isinstance(structured, Mapping) and (
                            isinstance(structured.get("job"), Mapping)
                            or "operation_id" in structured
                        )
                        if is_error_result(res) and not has_payload:
                            errors.append((op_site, error_text(res)))
                            if site_key:
                                failed_sites.add(site_key)
                        else:
                            raws.append((op_site, res))
                            if _payload_refusal(structured) is not None and site_key:
                                failed_sites.add(site_key)
                    except Exception as exc:  # noqa: BLE001
                        errors.append((op_site, str(exc)))
                        if site_key:
                            failed_sites.add(site_key)
                return raws, errors
            if site:
                with person_answered(full), quiet_harness_call():
                    res = executor.call_tool_result(full, {"site": site})
                if is_error_result(res):
                    return [], [(site, error_text(res))]
                return [(site, res)], []
            targets = [s for s in (site_ids or []) if s]
            raws = []
            errors = []
            if not targets:
                with person_answered(full), quiet_harness_call():
                    overview = executor.call_tool_result(full, {})
                if is_error_result(overview):
                    return [], [(None, error_text(overview))]
                raws.append((None, overview))
                targets = extract_site_ids_from_mcp_result(
                    overview, structured_fn=structured_fn, str_fn=str_fn
                )
            for target_site in targets:
                try:
                    with person_answered(full), quiet_harness_call():
                        res = executor.call_tool_result(full, {"site": target_site})
                    if is_error_result(res):
                        errors.append((target_site, error_text(res)))
                    else:
                        raws.append((target_site, res))
                except Exception as exc:  # noqa: BLE001
                    errors.append((target_site, str(exc)))
            return raws, errors
        return [], []

    def _fallback_site_errors(message: str) -> list[dict[str, str]]:
        targets = [site] if site else [s for s in (site_ids or []) if s]
        if targets:
            return [_site_error_entry(t, message) for t in targets]
        return [_site_error_entry(None, message)]

    try:
        context = await plugin_pages(app).context(row["plugin"], row["page"], create=True)
        raws, raw_errors = await asyncio.wait_for(
            _run_bound(app, context, _call), timeout=timeout_s
        )
    except TimeoutError:
        msg = "Timed out waiting for cluster job status"
        return [], msg, _fallback_site_errors(msg)
    except PluginTabError as exc:
        msg = str(exc)
        return [], msg, _fallback_site_errors(msg)
    except Exception as exc:  # noqa: BLE001
        logger.info("compute live jobs query failed: %r", exc)
        msg = str(exc)
        return [], msg, _fallback_site_errors(msg)

    extracted: list[dict[str, Any]] = []
    site_errors: list[dict[str, str]] = [_site_error_entry(sid, err) for sid, err in raw_errors]
    for target_site, raw in raws:
        jobs_found, refusal = extract_jobs_from_mcp_result(
            raw,
            job_meta_key=job_meta_key,
            structured_fn=structured_fn,
            normalize_job_fn=normalize_job_fn,
            fallback_site=target_site,
        )
        extracted.extend(jobs_found)
        if refusal:
            site_errors.append(_site_error_entry(target_site, refusal))
    error_parts = [
        f"{entry['site_label']}: {entry['error']}" if entry["site_label"] else entry["error"]
        for entry in site_errors
        if entry["error"]
    ]
    error_msg = "; ".join(error_parts) if error_parts else None
    return extracted, error_msg, site_errors


async def cancel_relay_job(
    app: FastAPI,
    *,
    relay_plugin: str,
    operation_id: str,
    site: str | None,
    job_id: str | None,
) -> dict[str, Any]:
    """Cancel a job via the live relay MCP server."""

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
    row = next((page for page in pages if page["plugin"] == relay_plugin), None)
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
                with person_answered(full), quiet_harness_call():
                    return executor.call_tool_result(full, args)
        return None

    context = await plugin_pages(app).context(row["plugin"], row["page"], create=True)
    raw = await asyncio.wait_for(_run_bound(app, context, _call), timeout=15.0)
    if raw is None:
        return {"cancelled": False, "detail": "Cancel tool unavailable"}
    return {"cancelled": not is_error_result(raw)}
