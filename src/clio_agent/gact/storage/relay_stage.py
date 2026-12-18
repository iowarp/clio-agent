"""Stage approved remote sources directly onto a relay compute site via ``files(op="fetch")``.

Bytes never transit the desktop running CLIO: this module resolves only the approved
remote source descriptors (Globus collection paths or NDP resource URLs) and delegates
transfer execution to the mounted ``clio-relay`` MCP server's ``files`` verb.
"""

from __future__ import annotations

import logging
import posixpath
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from clio_agent.gact.storage.models import Manifest, SourceRecord, TransferOperation

logger = logging.getLogger(__name__)


def _with_query_params(url: str, params: Mapping[str, str]) -> str:
    if not params:
        return url
    parts = urlsplit(url)
    merged = list(parse_qsl(parts.query, keep_blank_values=True))
    merged.extend((str(k), str(v)) for k, v in params.items())
    return urlunsplit(parts._replace(query=urlencode(merged)))


def _resolve_remote_items(
    service: Any,
    record: SourceRecord,
    paths: list[str] | None,
) -> list[tuple[str, int | None, dict[str, Any]]]:
    """Return ``[(relative_path, expected_size, relay_source_dict), ...]`` with zero data I/O."""
    provider = record.source.provider
    if provider == "ndp":
        from clio_agent.gact.storage.ndp_source import NDPSource, resource_route  # noqa: PLC0415

        with service.adapter(record) as adapter:
            if not isinstance(adapter, NDPSource):
                raise ValueError("NDP source adapter is unavailable")
            dataset = adapter.dataset
            resources = list(dataset.resources)
            if paths is not None:
                by_path = {item.path: item for item in resources}
                missing = [p for p in paths if p not in by_path]
                if missing:
                    raise ValueError(
                        f"Requested NDP path(s) not in source {record.source.id}: "
                        + ", ".join(missing[:5])
                    )
                resources = [by_path[p] for p in paths]
            if not resources:
                raise ValueError(f"NDP source {record.source.id} has no downloadable resources")
            out: list[tuple[str, int | None, dict[str, Any]]] = []
            for item in resources:
                url, params = resource_route(dataset.endpoint, item)
                full_url = _with_query_params(url, params)
                out.append(
                    (
                        item.path,
                        item.size,
                        {
                            "provider": "ndp",
                            "url": full_url,
                            "resource_id": item.id,
                            "catalog_url": dataset.endpoint.url,
                        },
                    )
                )
            return out

    if provider == "globus":
        from clio_agent.gact.storage.globus import GlobusSource  # noqa: PLC0415

        collection = record.configuration.collection_id
        if not collection:
            raise ValueError(f"Globus source {record.source.id} has no collection_id")
        root = record.source.root or "/"
        entries_meta: list[tuple[str, int | None]] = []
        if paths is not None:
            entries_meta = [(rel, None) for rel in paths]
        else:
            manifest_id = record.linked_manifest_id or record.manifest_id
            if manifest_id:
                try:
                    manifest = service.store.get("manifest", manifest_id, Manifest)
                    entries_meta = [
                        (entry.path, entry.size)
                        for entry in manifest.entries
                        if entry.kind == "file"
                    ]
                except KeyError:
                    entries_meta = []
            if not entries_meta:
                with service.adapter(record) as adapter:
                    if not isinstance(adapter, GlobusSource):
                        raise ValueError("Globus source adapter is unavailable")
                    entries_meta = [
                        (entry.path, entry.size)
                        for entry in adapter.entries()
                        if entry.kind == "file"
                    ]
        if not entries_meta:
            raise ValueError(f"Globus source {record.source.id} has no files to stage")
        out = []
        for rel, size in entries_meta:
            joined = posixpath.normpath(posixpath.join(root, rel.lstrip("/")))
            if not joined.startswith("/"):
                joined = "/" + joined
            out.append(
                (
                    rel,
                    size,
                    {
                        "provider": "globus",
                        "collection": collection,
                        "path": joined,
                        "resource_server": collection,
                    },
                )
            )
        return out

    raise ValueError(
        f"Direct relay site staging is supported for Globus and NDP sources, not {provider!r}"
    )


def _destination_for_item(
    base_dest: str,
    rel_path: str,
    *,
    single_file_explicit: bool,
) -> str:
    clean_base = base_dest.strip()
    if single_file_explicit and not clean_base.endswith("/"):
        return clean_base
    return f"{clean_base.rstrip('/')}/{rel_path.lstrip('/')}"


def _extract_structured(result: Any) -> dict[str, Any]:
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, Mapping):
        return dict(structured)
    data = getattr(result, "data", None)
    if isinstance(data, Mapping):
        return dict(data)
    return {}


async def stage_source_to_relay_site(
    app: Any,
    *,
    session_id: str,
    service: Any,
    record: SourceRecord,
    operation: TransferOperation,
    site: str,
    paths: list[str] | None = None,
    destination_path: str | None = None,
    progress: Callable[[int, int], None] | None = None,
    cancellation_requested: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Stage approved files from ``record`` directly onto relay ``site`` without desktop transit."""
    from clio_agent.gact.account_grant_files import sync_account_grants  # noqa: PLC0415
    from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415
    from clio_agent.gact.off_loop import join_off_loop, run_off_loop  # noqa: PLC0415
    from clio_agent.gact.plugin_pages import declared_pages  # noqa: PLC0415
    from clio_agent.gact.plugin_tabs import _prepare_server  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_permission_layers import person_answered  # noqa: PLC0415
    from clio_agent.gact.server_actions import (  # noqa: PLC0415
        _listed_name,
        error_text,
        is_error_result,
        server_tools,
    )

    clean_site = site.strip()
    if not clean_site:
        raise ValueError("site must be a non-empty relay site id")

    await join_off_loop(sync_account_grants, app)
    items = await join_off_loop(_resolve_remote_items, service, record, paths)

    base_dest = (destination_path or "").strip() or f"staged/{record.source.id}"
    single_file_explicit = (
        destination_path is not None
        and len(items) == 1
        and not base_dest.endswith("/")
        and bool(posixpath.splitext(posixpath.basename(base_dest))[1])
    )
    total_expected = sum(size or 0 for _, size, _ in items)
    await join_off_loop(
        service.store.update_operation,
        operation.id,
        state="running",
        bytes_total=total_expected,
    )

    pages = await run_off_loop(declared_pages, app)
    relay_row = next((page for page in pages if page.get("plugin") == "clio-relay"), None)
    preferred_ns = str(relay_row["server"]) if relay_row and relay_row.get("server") else ""

    def _resolve_files_tool(executor: Any) -> str:
        candidates: list[str] = []
        if preferred_ns:
            candidates.append(preferred_ns)
        for attr in ("_external_clients", "external_servers", "_clients"):
            mapping = getattr(executor, attr, None)
            if isinstance(mapping, Mapping):
                for key in mapping:
                    name = str(key)
                    if "relay" in name.lower() and name not in candidates:
                        candidates.append(name)
        for ns in candidates:
            _prepare_server(executor, ns)
            tools_by_name = {_listed_name(tool): tool for tool in server_tools(executor, ns)}
            if "files" in tools_by_name:
                return f"{ns}_files"
        raise ValueError(
            "Relay MCP server with the 'files' verb is unavailable; enable the clio-relay plugin."
        )

    staged_paths: list[str] = []
    transfers: list[dict[str, Any]] = []
    routes: set[str] = set()
    collection_statuses: set[str] = set()
    bytes_done = 0

    try:
        for rel_path, _expected_size, source_spec in items:
            if cancellation_requested is not None and await join_off_loop(cancellation_requested):
                await join_off_loop(
                    service.store.update_operation,
                    operation.id,
                    state="cancelled",
                    cancel_requested=True,
                    bytes_done=bytes_done,
                    provider_cleanup_confirmed=True,
                )
                raise RuntimeError("Relay site staging cancelled")

            dest_path = _destination_for_item(
                base_dest, rel_path, single_file_explicit=single_file_explicit
            )

            def _invoke_fetch(
                executor: Any,
                _dest: str = dest_path,
                _source: dict[str, Any] = source_spec,
            ) -> Any:
                full = _resolve_files_tool(executor)
                args: dict[str, Any] = {
                    "site": clean_site,
                    "op": "fetch",
                    "path": _dest,
                    "source": _source,
                    "overwrite": True,
                }
                with person_answered(full):
                    return executor.call_tool_result(full, args)

            res = await _run_bound(app, session_id, _invoke_fetch)
            if is_error_result(res):
                message = error_text(res) or f"relay files fetch failed for {rel_path}"
                lowered = message.lower()
                await join_off_loop(
                    service.store.update_operation,
                    operation.id,
                    state="failed",
                    error=message,
                    bytes_done=bytes_done,
                    provider_cleanup_confirmed=True,
                )
                if any(
                    marker in lowered
                    for marker in ("revoked", "needs_sign_in", "sign in", "disconnected")
                ):
                    raise PermissionError(message)
                raise ValueError(message)

            payload = _extract_structured(res)
            site_path = str(payload.get("path") or dest_path)
            size = int(payload.get("size") or 0)
            route = str(payload.get("route") or "direct_site_pull")
            col_status = str(payload.get("site_collection_status") or "unknown")
            bytes_done += size
            staged_paths.append(site_path)
            routes.add(route)
            collection_statuses.add(col_status)
            transfers.append(
                {
                    "relative_path": rel_path,
                    "site_path": site_path,
                    "size": size,
                    "sha256": payload.get("sha256"),
                    "route": route,
                    "site_collection": payload.get("site_collection"),
                    "site_collection_status": col_status,
                    **({"task_id": payload["task_id"]} if payload.get("task_id") else {}),
                }
            )
            eff_total = max(total_expected, bytes_done)
            await join_off_loop(
                service.store.update_operation,
                operation.id,
                bytes_done=bytes_done,
                bytes_total=eff_total,
            )
            if progress is not None:
                await join_off_loop(progress, bytes_done, eff_total)

        eff_total = max(total_expected, bytes_done)
        await join_off_loop(
            service.store.update_operation,
            operation.id,
            state="completed",
            bytes_done=bytes_done,
            bytes_total=eff_total,
            provider_cleanup_confirmed=True,
        )
    except BaseException as exc:
        current = await join_off_loop(
            service.store.get, "operation", operation.id, TransferOperation
        )
        if current.state not in {"completed", "failed", "cancelled"}:
            await join_off_loop(
                service.store.update_operation,
                operation.id,
                state="failed",
                error=str(exc) or type(exc).__name__,
                bytes_done=bytes_done,
                provider_cleanup_confirmed=True,
            )
        raise

    return {
        "site": clean_site,
        "destination_root": base_dest,
        "staged_paths": staged_paths,
        "transfers": transfers,
        "route": next(iter(routes)) if len(routes) == 1 else "mixed",
        "site_collection_status": (
            next(iter(collection_statuses)) if len(collection_statuses) == 1 else "mixed"
        ),
        "bytes_done": bytes_done,
        "bytes_total": max(total_expected, bytes_done),
    }


__all__ = ["stage_source_to_relay_site"]
