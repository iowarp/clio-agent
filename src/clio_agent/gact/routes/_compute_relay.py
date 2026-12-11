"""Live relay MCP query helpers for the Compute routes."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

from fastapi import FastAPI

logger = logging.getLogger(__name__)


def extract_jobs_from_mcp_result(
    raw: Any,
    *,
    job_meta_key: str,
    structured_fn: Callable[[Any], Any],
    normalize_job_fn: Callable[[Mapping[str, Any]], dict[str, Any] | None],
) -> list[dict[str, Any]]:
    """Extract normalized job dicts from a relay MCP tool result (generic, no per-site code)."""

    from clio_agent.gact.server_actions import is_error_result  # noqa: PLC0415

    if is_error_result(raw):
        return []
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
    items: list[Mapping[str, Any]] = []
    if isinstance(payload, list):
        items = [item for item in payload if isinstance(item, Mapping)]
    elif isinstance(payload, Mapping):
        if isinstance(payload.get(job_meta_key), Mapping):
            items.append(payload[job_meta_key])
        for key in ("jobs", "operations", "items", "active_jobs", "recent_jobs"):
            seq = payload.get(key)
            if isinstance(seq, list):
                items.extend(item for item in seq if isinstance(item, Mapping))
        if not items and ("operation_id" in payload or "job_id" in payload):
            items.append(payload)
    out: list[dict[str, Any]] = []
    for item in items:
        normalized = normalize_job_fn(item)
        if normalized is not None:
            out.append(normalized)
    return out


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
    normalize_job_fn: Callable[[Mapping[str, Any]], dict[str, Any] | None],
    site: str | None,
    timeout_s: float,
    site_ids: list[str] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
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

    pages = await run_off_loop(declared_pages, app)
    row = next((page for page in pages if page["plugin"] == relay_plugin), None)
    if row is None:
        return [], None
    namespace = str(row["server"])

    def _call(executor: Any) -> tuple[list[Any], list[str]]:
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
                with person_answered(full):
                    return [executor.call_tool_result(full, args)], []
        for candidate in ("describe", "status"):
            if candidate not in tools_by_name:
                continue
            full = f"{target_ns}_{candidate}"
            if site:
                with person_answered(full):
                    return [executor.call_tool_result(full, {"site": site})], []
            targets = [s for s in (site_ids or []) if s]
            raws: list[Any] = []
            errors: list[str] = []
            if not targets:
                with person_answered(full):
                    overview = executor.call_tool_result(full, {})
                raws.append(overview)
                targets = extract_site_ids_from_mcp_result(
                    overview, structured_fn=structured_fn, str_fn=str_fn
                )
            for target_site in targets:
                try:
                    with person_answered(full):
                        res = executor.call_tool_result(full, {"site": target_site})
                    if is_error_result(res):
                        errors.append(f"{target_site}: {error_text(res)}")
                    else:
                        raws.append(res)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{target_site}: {exc}")
            return raws, errors
        return [], []

    try:
        context = await plugin_pages(app).context(row["plugin"], row["page"], create=True)
        raws, errors = await asyncio.wait_for(_run_bound(app, context, _call), timeout=timeout_s)
    except TimeoutError:
        return [], "Timed out waiting for cluster job status"
    except PluginTabError as exc:
        return [], str(exc)
    except Exception as exc:  # noqa: BLE001
        logger.info("compute live jobs query failed: %r", exc)
        return [], str(exc)

    extracted: list[dict[str, Any]] = []
    for raw in raws:
        extracted.extend(
            extract_jobs_from_mcp_result(
                raw,
                job_meta_key=job_meta_key,
                structured_fn=structured_fn,
                normalize_job_fn=normalize_job_fn,
            )
        )
    error_msg = "; ".join(errors) if errors else None
    return extracted, error_msg
