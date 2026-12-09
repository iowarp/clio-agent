"""Discover and cache MCP tool lists for Settings > Tools before any conversation starts.

One shared path for every MCP server type:
- in-process built-in servers (``fs``, ``shell``, ``web``, ``literature``, ...) read
  directly from the gateway's ``list_tool_definitions``;
- external user-configured servers (stdio, http, sse) and plugin-provided MCP servers
  reuse already-loaded runtime definitions, else read the persistent disk cache for
  instant opens (with single-flight background refresh) or probe once via
  ``_probe_user_mcp_server(..., details=True)`` (MCP ``tools/list``) and cache both
  tools and real errors.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from clio_agent import paths

logger = logging.getLogger(__name__)

#: Background refresh interval for cached MCP tool lists (seconds).
CACHE_REFRESH_AFTER_S = 30.0
_CACHE_LOCK = threading.Lock()


def _cache_path() -> Path:
    return paths.user_cache_dir() / "tool_settings_mcp_cache.json"


def _read_cache() -> dict[str, dict[str, Any]]:
    path = _cache_path()
    with _CACHE_LOCK:
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(k): dict(v)
            for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, Mapping)
        }


def _write_cache_entry(server: str, entry: dict[str, Any]) -> None:
    path = _cache_path()
    with _CACHE_LOCK:
        current: dict[str, Any] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    current = loaded
            except (OSError, ValueError):
                current = {}
        current[server] = entry
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(current, indent=2, sort_keys=True), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            logger.debug("Could not persist MCP tool-settings cache at %s", path, exc_info=True)


def _fingerprint(spec: Mapping[str, Any]) -> str:
    encoded = json.dumps(spec, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def builtin_gateway_definitions() -> dict[str, Any]:
    """Full tool definitions for in-process built-in gateway servers (``fs``, ``shell``, etc.)."""
    try:
        from clio_agent.tools.gateway import get_gateway, list_tool_definitions  # noqa: PLC0415

        return dict(list_tool_definitions(get_gateway()))
    except Exception:  # noqa: BLE001 - gateway introspection must not break Settings
        logger.debug("Gateway tool definition lookup failed", exc_info=True)
        return {}


def _plugin_server_spec(
    app: Any, record: Any, server: str
) -> tuple[dict[str, Any] | None, str | None, dict[str, str] | None]:
    mcp_servers = getattr(record, "mcp_servers", None)
    if not isinstance(mcp_servers, Mapping):
        return None, None, None
    raw_spec = mcp_servers.get(server)
    if not isinstance(raw_spec, Mapping):
        return None, None, None
    from clio_agent.gact.agents.resolution import supplied_server_values  # noqa: PLC0415
    from clio_agent.gact.mcp_user_configuration import list_user_mcp_servers  # noqa: PLC0415
    from clio_agent.plugins.server_rows import server_row  # noqa: PLC0415
    from clio_agent.plugins.servers import (  # noqa: PLC0415
        ConnectionUnavailable,
        server_declarations,
    )

    row = server_row(record, server, raw_spec)
    rows = {server: row}
    try:
        supplied = supplied_server_values(app, rows, workspace_root=None)
        grouped = server_declarations(rows, supplied, connections=list_user_mcp_servers())
    except ConnectionUnavailable as exc:
        from clio_agent.connectors import entries as connector_entries  # noqa: PLC0415
        from clio_agent.connectors import state as connector_state  # noqa: PLC0415

        connection = exc.name
        entry = connector_entries.load_catalog().entries.get(connection)
        if entry is not None and not connector_state.choice(connection).enabled:
            host = getattr(record, "host", None)
            plugin_title = (
                str(host.get("title") or "").strip() if isinstance(host, Mapping) else ""
            )
            display_name = plugin_title or (entry.name or "").strip() or connection
            msg = f"Enable {display_name} in Extensions to use its tools."
            return (
                None,
                msg,
                {
                    "message": msg,
                    "code": "connector_disabled",
                    "connection": connection,
                    "display_name": display_name,
                    "detail": str(exc),
                },
            )
        msg = f"Add the '{connection}' connection in Extensions to use this plugin's tools."
        return (
            None,
            msg,
            {
                "message": msg,
                "code": "connection_required",
                "connection": connection,
                "detail": str(exc),
            },
        )
    except Exception as exc:  # noqa: BLE001
        msg = str(exc) or "Could not resolve plugin server declaration."
        return (
            None,
            msg,
            {
                "message": msg,
                "code": "declaration_error",
                "detail": f"{type(exc).__name__}: {msg}",
            },
        )
    for servers in grouped.values():
        if server in servers:
            return dict(servers[server]), None, None
    return None, None, None


def _resolve_server_spec(
    app: Any, server: str, record: Any | None = None
) -> tuple[dict[str, Any] | None, str | None, dict[str, str] | None]:
    """Find the executable MCP declaration spec for ``server`` across all sources."""
    if record is not None and server in getattr(record, "mcp_servers", {}):
        spec, err, err_detail = _plugin_server_spec(app, record, server)
        if spec is not None or err is not None:
            return spec, err, err_detail

    from clio_agent.gact.mcp_user_configuration import get_user_mcp_server  # noqa: PLC0415

    saved = get_user_mcp_server(server)
    if isinstance(saved, Mapping):
        return dict(saved), None, None

    external = getattr(app.state, "external_mcp_servers", None)
    if isinstance(external, Mapping):
        info = external.get(server)
        if isinstance(info, Mapping) and isinstance(info.get("spec"), Mapping):
            return dict(info["spec"]), None, None
        fallback_spec: dict[str, Any] | None = None
        for entry in external.values():
            if not isinstance(entry, Mapping):
                continue
            if entry.get("name") == server and isinstance(entry.get("spec"), Mapping):
                if entry.get("status") == "ready":
                    return dict(entry["spec"]), None, None
                if fallback_spec is None:
                    fallback_spec = dict(entry["spec"])
        if fallback_spec is not None:
            return fallback_spec, None, None

    try:
        from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

        service = plugin_service(app)
        service.ready()
        for candidate in service.store.records():
            if server in candidate.mcp_servers:
                spec, err, err_detail = _plugin_server_spec(app, candidate, server)
                if spec is not None or err is not None:
                    return spec, err, err_detail
    except Exception:  # noqa: BLE001
        logger.debug("Plugin store lookup for server %s failed", server, exc_info=True)
    return None, None, None


def _prefix_tools(server: str, raw_tools: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    prefix = f"{server}_"
    out: dict[str, dict[str, Any]] = {}
    for tool in raw_tools:
        if not isinstance(tool, Mapping):
            continue
        bare = str(tool.get("name") or "").strip()
        if not bare:
            continue
        full = bare if bare.startswith(prefix) else f"{prefix}{bare}"
        item = dict(tool)
        item["name"] = full
        out[full] = item
    return out


def _manifest_candidates(record: Any) -> list[Path]:
    root_str = str(getattr(record, "root", "") or "").strip()
    if not root_str:
        return []
    root = Path(root_str)
    candidates = [root / "tools.json"]
    if getattr(record, "format", "") == "claude-code":
        candidates.append(root / ".claude-plugin" / "tools.json")
    return candidates


def load_plugin_tools_manifest(
    record: Any, server: str
) -> tuple[dict[str, dict[str, Any]], str]:
    """Read an installed plugin's ``tools.json`` (beside ``plugin.json``) for ``server``.

    Returns ``(prefixed_definitions, plugin_version)``. Missing or malformed files
    return ``({}, "")`` so callers fall back to live discovery.
    """
    for path in _manifest_candidates(record):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.debug("Could not read plugin tools manifest %s", path, exc_info=True)
            return {}, ""
        if not isinstance(data, Mapping):
            return {}, ""
        plugin_version = str(data.get("plugin_version") or "").strip()
        servers_map = data.get("servers")
        if isinstance(servers_map, Mapping) and isinstance(servers_map.get(server), list):
            raw_tools = [t for t in servers_map[server] if isinstance(t, Mapping)]
            return _prefix_tools(server, raw_tools), plugin_version
        raw_list = data.get("tools")
        if not isinstance(raw_list, list):
            return {}, plugin_version
        mcp_servers = getattr(record, "mcp_servers", None)
        server_count = len(mcp_servers) if isinstance(mcp_servers, Mapping) else len(mcp_servers or ())
        prefix = f"{server}_"
        matched: list[dict[str, Any]] = []
        for entry in raw_list:
            if not isinstance(entry, Mapping):
                continue
            if server_count <= 1:
                matched.append(dict(entry))
                continue
            entry_server = str(entry.get("server") or "").strip()
            entry_name = str(entry.get("name") or "").strip()
            if entry_server == server or entry_name.startswith(prefix):
                matched.append(dict(entry))
        return _prefix_tools(server, matched), plugin_version
    return {}, ""


def describe_manifest_diff(
    server: str,
    manifest_defs: Mapping[str, Any],
    live_defs: Mapping[str, Any],
    *,
    plugin_version: str = "",
) -> str | None:
    """Return a plain-text diff when ``live_defs`` differs from ``tools.json``."""
    if not manifest_defs or not live_defs:
        return None
    from clio_agent.gact.routes.catalog_runtime_tools import runtime_tool_value  # noqa: PLC0415
    from clio_agent.tools.catalog import normalize_mcp_annotations  # noqa: PLC0415

    manifest_names = set(manifest_defs)
    live_names = set(live_defs)
    added = sorted(live_names - manifest_names)
    removed = sorted(manifest_names - live_names)
    changed: list[str] = []
    for name in sorted(manifest_names & live_names):
        m_def = manifest_defs[name]
        l_def = live_defs[name]
        m_ann = normalize_mcp_annotations(m_def) or {}
        l_ann = normalize_mcp_annotations(l_def) or {}
        m_title = str(runtime_tool_value(m_def, "title") or m_ann.get("title") or "")
        l_title = str(runtime_tool_value(l_def, "title") or l_ann.get("title") or "")
        m_ro = m_ann.get("readOnlyHint")
        l_ro = l_ann.get("readOnlyHint")
        m_des = m_ann.get("destructiveHint")
        l_des = l_ann.get("destructiveHint")
        diffs: list[str] = []
        if m_title != l_title:
            diffs.append(f"title: {m_title!r} -> {l_title!r}")
        if m_ro != l_ro:
            diffs.append(f"readOnlyHint: {m_ro} -> {l_ro}")
        if m_des != l_des:
            diffs.append(f"destructiveHint: {m_des} -> {l_des}")
        if diffs:
            changed.append(f"{name} ({', '.join(diffs)})")
    if not added and not removed and not changed:
        return None
    version_note = f" (plugin_version {plugin_version})" if plugin_version else ""
    lines = [f"Live tool list for {server} differs from tools.json{version_note}:"]
    if added:
        lines.append(f"Added: {', '.join(added)}")
    if removed:
        lines.append(f"Removed: {', '.join(removed)}")
    if changed:
        lines.append(f"Changed: {'; '.join(changed)}")
    return "\n".join(lines)


_ProbeOutcome = tuple[dict[str, dict[str, Any]], str | None, dict[str, str] | None]


def _inflight_map(app: Any) -> dict[str, asyncio.Task[_ProbeOutcome]]:
    inflight = getattr(app.state, "_tool_settings_probe_inflight", None)
    if inflight is None:
        inflight = {}
        app.state._tool_settings_probe_inflight = inflight
    return inflight


async def _probe_and_cache(
    server: str, spec: Mapping[str, Any], fingerprint: str
) -> _ProbeOutcome:
    from clio_agent.gact.routes.mcp_configuration import (  # noqa: PLC0415
        _probe_user_mcp_server_result,
    )

    tools, error, error_detail = await _probe_user_mcp_server_result(spec, details=True)
    if error:
        _write_cache_entry(
            server,
            {
                "fingerprint": fingerprint,
                "tools": [],
                "error": error,
                "error_detail": error_detail,
                "updated_at": time.time(),
            },
        )
        return {}, error, error_detail
    raw_list = [dict(t) for t in tools if isinstance(t, Mapping)]
    _write_cache_entry(
        server,
        {
            "fingerprint": fingerprint,
            "tools": raw_list,
            "error": None,
            "error_detail": None,
            "updated_at": time.time(),
        },
    )
    return _prefix_tools(server, raw_list), None, None


def _start_single_flight_probe(
    app: Any, server: str, spec: Mapping[str, Any], fingerprint: str
) -> asyncio.Task[_ProbeOutcome]:
    inflight = _inflight_map(app)
    existing = inflight.get(server)
    if existing is not None and not existing.done():
        return existing

    async def _run() -> _ProbeOutcome:
        try:
            return await _probe_and_cache(server, spec, fingerprint)
        finally:
            if inflight.get(server) is task:
                inflight.pop(server, None)

    task: asyncio.Task[_ProbeOutcome] = asyncio.create_task(_run())
    inflight[server] = task
    return task


async def discover_server_tools_detailed(
    app: Any,
    server: str,
    *,
    record: Any | None = None,
    refresh: bool = False,
    probe_cold: bool = True,
) -> _ProbeOutcome:
    """Return ``(definitions_by_tool_name, error_message, error_detail)`` for one MCP server."""
    spec, spec_error, spec_error_detail = await asyncio.to_thread(
        _resolve_server_spec, app, server, record
    )
    if spec_error:
        return (
            {},
            spec_error,
            spec_error_detail
            or {"message": spec_error, "code": "declaration_error", "detail": spec_error},
        )
    if spec is None:
        return {}, None, None

    fp = _fingerprint(spec)
    if not refresh:
        cached = await asyncio.to_thread(lambda: _read_cache().get(server))
        if cached and cached.get("fingerprint") == fp:
            cached_tools = cached.get("tools")
            cached_error = cached.get("error")
            cached_error_detail = cached.get("error_detail")
            updated_at = float(cached.get("updated_at") or 0.0)
            if isinstance(cached_tools, list) and cached_tools:
                if time.time() - updated_at >= CACHE_REFRESH_AFTER_S:
                    _start_single_flight_probe(app, server, spec, fp)
                return _prefix_tools(server, cached_tools), None, None
            if isinstance(cached_error, str) and cached_error:
                if time.time() - updated_at < CACHE_REFRESH_AFTER_S:
                    detail_obj = (
                        dict(cached_error_detail)
                        if isinstance(cached_error_detail, Mapping)
                        else {"message": cached_error, "code": "", "detail": cached_error}
                    )
                    return {}, cached_error, detail_obj
        if not probe_cold:
            return {}, None, None

    task = _start_single_flight_probe(app, server, spec, fp)
    return await task


async def discover_server_tools(
    app: Any,
    server: str,
    *,
    record: Any | None = None,
    refresh: bool = False,
) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Return ``(definitions_by_tool_name, error_message)`` for one MCP server."""
    defs, err, _detail = await discover_server_tools_detailed(
        app, server, record=record, refresh=refresh
    )
    return defs, err
