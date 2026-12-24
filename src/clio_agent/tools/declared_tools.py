"""Resolve known MCP tool definitions without starting or provisioning a server.

Sources are checked in order of freshness and specificity:

1. ``listing_cache``: the persisted ``mcp_listing_cache.json`` entry for the exact
   launcher, arguments, and environment.
2. ``connector_cache``: the connector's ``cache/connectors/<id>.tools.json`` file,
   which retains the last live listing even when environment values change.
3. ``clio_kit_contract``: a verified tool contract shipped by ``clio-kit``
   (``clio-kit mcp-contracts`` / ``clio-kit mcp-contract <id>``).
4. ``plugin_declared``: a ``tools.json`` file shipped beside a plugin manifest.

Every adopted source is named so callers emit a structured trace event rather than
silently substituting definitions.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from clio_agent.runtime import trace

logger = logging.getLogger(__name__)

_CONTRACT_CACHE_LOCK = threading.Lock()
_CONTRACT_INDEX_CACHE: dict[str, dict[str, str]] = {}
_CONTRACT_TOOLS_CACHE: dict[tuple[str, str], tuple[Any, ...]] = {}
_CLI_TIMEOUT_S = 10.0


def _validate_tools(rows: Any) -> list[Any]:
    """Validate raw tool dicts into MCP ``Tool`` instances, skipping malformed rows."""

    if not isinstance(rows, list):
        return []
    from mcp.types import Tool  # noqa: PLC0415

    validated: list[Any] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("name"):
            continue
        candidate = dict(row)
        if "inputSchema" not in candidate:
            candidate["inputSchema"] = {"type": "object", "properties": {}}
        try:
            validated.append(Tool.model_validate(candidate))
        except Exception:  # noqa: BLE001 - malformed declared entry is skipped, traced below
            logger.debug("declared_tool_skipped name=%s", candidate.get("name"))
    return validated


def _clio_kit_argv(command: str, args: tuple[str, ...]) -> tuple[list[str], dict[str, str] | None]:
    """Build argv/env for a ``clio-kit`` CLI subcommand (bundled desktop or PATH)."""

    from clio_agent.tools.desktop_mcp_runtime import bundled_module_launcher  # noqa: PLC0415

    bundled = bundled_module_launcher(command, args)
    if bundled is not None:
        return [bundled[0], *bundled[1]], {**os.environ, **bundled[2]}
    return [_resolve_command(command), *args], None


def _clio_kit_contract_index(command: str) -> dict[str, str]:
    """Map ``clio-kit`` server name -> latest shipped user contract ID."""

    with _CONTRACT_CACHE_LOCK:
        cached = _CONTRACT_INDEX_CACHE.get(command)
        if cached is not None:
            return cached
    index: dict[str, str] = {}
    argv, run_env = _clio_kit_argv(command, ("mcp-contracts",))
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=_CLI_TIMEOUT_S,
            env=run_env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        trace.event(
            "TOOLS",
            "clio_kit_contracts_unavailable command=%s reason=%s",
            command,
            type(exc).__name__,
        )
        with _CONTRACT_CACHE_LOCK:
            _CONTRACT_INDEX_CACHE[command] = index
        return index
    if completed.returncode == 0:
        for line in completed.stdout.splitlines():
            parts = line.strip().split()
            if not parts:
                continue
            contract_id = parts[0]
            # Format: clio-kit-<server>-user-v<ver> (first listed is latest per server).
            prefix = "clio-kit-"
            marker = "-user-"
            if contract_id.startswith(prefix) and marker in contract_id:
                server_name = contract_id[len(prefix) : contract_id.index(marker)]
                index.setdefault(server_name, contract_id)
    with _CONTRACT_CACHE_LOCK:
        _CONTRACT_INDEX_CACHE[command] = index
    return index


def _clio_kit_server_name(command: str, args: tuple[str, ...]) -> str:
    """Return the ``clio-kit`` MCP server name if ``(command, args)`` launches one."""

    base = Path(command).stem.lower()
    if base != "clio-kit":
        return ""
    for idx, arg in enumerate(args):
        if arg == "mcp-server" and idx + 1 < len(args):
            candidate = str(args[idx + 1]).strip()
            if candidate and not candidate.startswith("-"):
                return candidate
    return ""


def _resolve_command(command: str) -> str:
    """Resolve a bare executable name via PATH or alongside ``sys.executable``."""

    if Path(command).is_file():
        return command
    found = shutil.which(command)
    if found:
        return found
    bin_dir = Path(sys.executable).resolve().parent
    for directory in (bin_dir, bin_dir / "Scripts"):
        for suffix in (".exe", ".cmd", ""):
            candidate = directory / f"{command}{suffix}"
            if candidate.is_file():
                return str(candidate)
    return command


def _clio_kit_declared_tools(spec: Any) -> list[Any]:
    """Return validated MCP ``Tool`` definitions from a shipped ``clio-kit`` contract."""

    if getattr(spec, "transport", "") != "stdio" or not getattr(spec, "command", ""):
        return []
    raw_command = str(spec.command)
    server_name = _clio_kit_server_name(raw_command, tuple(getattr(spec, "args", ()) or ()))
    if not server_name:
        return []
    cache_key = (raw_command, server_name)
    with _CONTRACT_CACHE_LOCK:
        cached = _CONTRACT_TOOLS_CACHE.get(cache_key)
        if cached is not None:
            return list(cached)
    contract_id = _clio_kit_contract_index(raw_command).get(server_name)
    if not contract_id:
        with _CONTRACT_CACHE_LOCK:
            _CONTRACT_TOOLS_CACHE[cache_key] = ()
        return []
    tools: list[Any] = []
    argv, run_env = _clio_kit_argv(raw_command, ("mcp-contract", contract_id))
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=_CLI_TIMEOUT_S,
            env=run_env,
            check=False,
        )
        if completed.returncode == 0 and completed.stdout.strip():
            payload = json.loads(completed.stdout)
            tools = _validate_tools(payload.get("tools"))
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        trace.event(
            "TOOLS",
            "clio_kit_contract_load_failed server=%s contract=%s reason=%s",
            server_name,
            contract_id,
            type(exc).__name__,
        )
    with _CONTRACT_CACHE_LOCK:
        _CONTRACT_TOOLS_CACHE[cache_key] = tuple(tools)
    return tools


def _plugin_root(spec: Any) -> Path | None:
    """The installed plugin directory a server was declared in, when the spec carries one."""

    declared_path = getattr(spec, "declared_tools_path", None)
    if declared_path:
        return Path(str(declared_path)).parent
    env = getattr(spec, "env", None) or {}
    root = str(env.get("PLUGIN_ROOT") or env.get("CLAUDE_PLUGIN_ROOT") or "").strip()
    return Path(root) if root else None


def _plugin_declared_tools(namespace: str, spec: Any) -> list[Any]:
    """Return validated MCP ``Tool`` definitions from the ``tools.json`` a plugin ships.

    The file is beside the plugin's ``plugin.json`` and names the plugin version it was
    listed from. A list made for another version is not used (typed trace
    ``plugin_declared_tools_stale``): a server whose tools changed since would be searched
    by names it no longer has, which is worse than waiting for its live list.
    """

    root = _plugin_root(spec)
    if root is None:
        return []
    path = root / "tools.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows: Any = payload
    if isinstance(payload, dict):
        listed_for = str(payload.get("plugin_version") or "").strip()
        try:
            manifest = json.loads((root / "plugin.json").read_text(encoding="utf-8"))
            current = str(manifest.get("version") or "").strip()
        except (OSError, ValueError, AttributeError):
            current = ""
        if listed_for and current and listed_for != current:
            trace.event(
                "TOOLS",
                "plugin_declared_tools_stale namespace=%s path=%s listed_for=%s plugin=%s",
                namespace,
                path,
                listed_for,
                current,
            )
            return []
        servers = payload.get("servers")
        if isinstance(servers, dict) and isinstance(servers.get(namespace), list):
            rows = servers[namespace]
        else:
            rows = payload.get("tools")
    tools = _validate_tools(rows)
    if tools:
        trace.event(
            "TOOLS",
            "plugin_declared_tools_loaded namespace=%s path=%s count=%d",
            namespace,
            path,
            len(tools),
        )
    return tools


def load_known_tools(namespace: str, spec: Any) -> tuple[list[Any], str]:
    """Return ``(bare_tools, source)`` for ``namespace`` without starting its server.

    ``source`` is one of ``"listing_cache"``, ``"connector_cache"``,
    ``"clio_kit_contract"``, ``"plugin_declared"``, or ``""`` when no definitions are
    known ahead of a live ``tools/list``.
    """

    from clio_agent.connectors import listing as connector_listing  # noqa: PLC0415

    connector = str(getattr(spec, "connector", "") or "")
    if getattr(spec, "transport", "") == "stdio" and getattr(spec, "command", ""):
        cached = connector_listing.cached_offered(namespace, spec)
        if cached:
            return list(cached), "listing_cache"

    if connector:
        kept = connector_listing.last_listed(connector)
        if kept:
            offered = connector_listing.offered(connector, kept)
            if offered:
                return offered, "connector_cache"

    declared = _clio_kit_declared_tools(spec)
    if declared:
        if connector:
            declared = connector_listing.offered(connector, declared)
        if declared:
            return declared, "clio_kit_contract"

    plugin_tools = _plugin_declared_tools(namespace, spec)
    if plugin_tools:
        if connector:
            plugin_tools = connector_listing.offered(connector, plugin_tools)
        if plugin_tools:
            return plugin_tools, "plugin_declared"

    return [], ""


__all__ = ["load_known_tools"]
