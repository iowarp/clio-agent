"""Scoped loopback HTTP MCP bridge exposing authorized CLIO tools to external agents.

Binds strictly to ``127.0.0.1:0`` (reachable both natively and over WSL2
mirrored loopback), issues a separate per-session revocable Bearer token
(never reusing the model-proxy token), and enforces the calling session's
resolved tool set and CLIO permission gate on every tool call.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import secrets
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from starlette.applications import Starlette
from starlette.routing import Mount

from clio_agent.gact.external_agents.embedded_server import LoopbackService
from clio_agent.gact.external_agents.types import ExternalAgentError

logger = logging.getLogger(__name__)

SERVER_NAME = "clio-bridge"
_ENGINE_OWNED_PREFIXES = frozenset({"fs", "shell", "web_fetch"})
_DEFAULT_MEMORY_HITS = 8
_MAX_MEMORY_HITS = 20
_READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}


def _is_engine_owned(tool_name: str) -> bool:
    head = tool_name.partition("_")[0]
    return tool_name in _ENGINE_OWNED_PREFIXES or head in _ENGINE_OWNED_PREFIXES


@contextmanager
def _bound_session_executor(app: Any, session_id: str) -> Iterator[Any]:
    from clio_agent.gact import context as gact_context  # noqa: PLC0415
    from clio_agent.gact.mcp_apps import _bound_executor  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _gact_app_context,
        _tool_session_context,
    )

    tok = gact_context.set_session_id(session_id)
    try:
        with _gact_app_context(app), _tool_session_context(session_id):
            yield _bound_executor(app, session_id)
    finally:
        gact_context.reset(tok)


def _allowed_session_tools(app: Any, session_id: str) -> dict[str, Any]:
    """Return the non-engine-owned CLIO tools authorized for ``session_id``."""
    from clio_agent.gact.agents.builders import _gateway_and_namespace_tools  # noqa: PLC0415
    from clio_agent.gact.agents.native_tool_registry import GATEWAY_TOOLS  # noqa: PLC0415
    from clio_agent.gact.agents.person_servers import attach_person_servers  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        resolution_agent_def,
        session_resolution,
    )

    with _bound_session_executor(app, session_id) as executor:
        resolution = session_resolution(app, session_id)
        claimed = [row["name"] for row in resolution.tools if row.get("kind") == "native"]
        allowed_native = set(resolution_agent_def(resolution).tools)
        gateway_names = sorted(
            n
            for n in claimed
            if n in allowed_native and n in GATEWAY_TOOLS and not _is_engine_owned(n)
        )
        namespaces = sorted(n for n in resolution.mcp_servers if not _is_engine_owned(n))
        picked, failures = _gateway_and_namespace_tools(executor, gateway_names, namespaces)
        attach_person_servers(executor, picked, failures, [])
        definitions = executor.get_all_tool_definitions()
    return {
        name: definitions[name]
        for name in picked
        if name in definitions and not _is_engine_owned(name)
    }


def _memory_search(app: Any, session: Any, query: str, category: str, limit: int) -> dict[str, Any]:
    from clio_agent.arc import memory_document as md  # noqa: PLC0415
    from clio_agent.gact.memory.policy import session_policy  # noqa: PLC0415
    from clio_agent.gact.memory.runtime import MemoryUnavailable, memory_service  # noqa: PLC0415

    policy = session_policy(app, session)
    if not policy.enabled:
        return {"available": False, "reason": policy.reason}
    if category and category not in md.CATEGORIES:
        return {
            "available": False,
            "reason": "memory_category_unknown",
            "categories": sorted(md.CATEGORIES),
        }
    try:
        hits = memory_service(app).search(
            policy.scopes,
            query,
            category=category or None,
            limit=max(1, min(limit, _MAX_MEMORY_HITS)),
        )
    except MemoryUnavailable as exc:
        return {"available": False, "reason": exc.reason}
    return {
        "available": True,
        "query": query,
        "hits": [
            {
                "name": h.name,
                "category": h.category,
                "description": h.description,
                "facts": [{"text": f.text, "source": f.source, "at": f.at} for f in h.facts],
            }
            for h in hits
        ],
    }


class ExternalMcpBridge(LoopbackService):
    """Per-app loopback HTTP MCP gateway with per-session revocable Bearer tokens."""

    def __init__(self, app: Any) -> None:
        super().__init__()
        self._app = app
        self._lock = asyncio.Lock()
        self._tokens: dict[str, str] = {}
        self._mcp: Any = None

    def _ensure_mcp(self) -> Any:
        if self._mcp is not None:
            return self._mcp
        from fastmcp import FastMCP  # noqa: PLC0415

        mcp = FastMCP(SERVER_NAME)
        mcp.tool(self.clio_workspace_context, annotations=_READ_ONLY_ANNOTATIONS)
        mcp.tool(self.clio_memory_search, annotations=_READ_ONLY_ANNOTATIONS)
        mcp.tool(self.clio_list_tools, annotations=_READ_ONLY_ANNOTATIONS)
        mcp.tool(
            self.clio_call_tool,
            annotations={**_READ_ONLY_ANNOTATIONS, "readOnlyHint": False, "idempotentHint": False},
        )
        self._mcp = mcp
        return mcp

    def _caller_session(self) -> Any | None:
        from fastmcp.server.dependencies import get_http_headers  # noqa: PLC0415

        auth = get_http_headers(include={"authorization"}).get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token:
            return None
        for known, sid in list(self._tokens.items()):
            if hmac.compare_digest(known, token):
                return self._app.state.sessions.get(sid)
        return None

    async def clio_workspace_context(self) -> dict[str, Any]:
        """Return this session's CLIO workspace, repository, worktree, and branch context."""
        session = self._caller_session()
        if session is None:
            return {"available": False, "reason": "bridge_token_unknown"}
        meta = dict(getattr(session, "metadata", None) or {})
        raw_binding = meta.get("external_agent")
        binding: Mapping[str, Any] = raw_binding if isinstance(raw_binding, Mapping) else {}
        wid = str(getattr(session, "workspace_id", "") or "")
        workspaces = getattr(self._app.state, "workspaces", None)
        ws = workspaces.get(wid) if workspaces is not None and wid else None
        return {
            "available": True,
            "session_id": session.id,
            "title": str(getattr(session, "title", "") or ""),
            "workspace": {
                "id": wid,
                "name": str(getattr(ws, "name", "") or ""),
                "root_path": str(getattr(ws, "root_path", "") or ""),
            },
            "repository": {
                k: str(binding.get(k) or "")
                for k in (
                    "repo_root",
                    "worktree_path",
                    "branch",
                    "base_commit",
                    "base_branch",
                    "cwd",
                )
            },
        }

    async def clio_memory_search(
        self,
        query: str,
        category: str = "",
        limit: int = _DEFAULT_MEMORY_HITS,
    ) -> dict[str, Any]:
        """Search CLIO's long-term memory scoped to this session's memory policy."""
        session = self._caller_session()
        if session is None:
            return {"available": False, "reason": "bridge_token_unknown"}
        return await asyncio.to_thread(_memory_search, self._app, session, query, category, limit)

    async def clio_list_tools(self) -> dict[str, Any]:
        """List the CLIO MCP tools authorized for this session."""
        session = self._caller_session()
        if session is None:
            return {"available": False, "reason": "bridge_token_unknown"}
        try:
            defs = await asyncio.to_thread(_allowed_session_tools, self._app, session.id)
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": "tool_list_failed", "error": str(exc)}
        rows: list[dict[str, Any]] = []
        for name, defn in sorted(defs.items()):
            desc = (
                defn.get("description")
                if isinstance(defn, Mapping)
                else getattr(defn, "description", "")
            )
            schema = (
                defn.get("inputSchema") or defn.get("parameters")
                if isinstance(defn, Mapping)
                else getattr(defn, "inputSchema", None) or getattr(defn, "parameters", None)
            )
            rows.append(
                {
                    "name": name,
                    "description": str(desc or ""),
                    "input_schema": dict(schema) if isinstance(schema, Mapping) else {},
                }
            )
        return {"available": True, "tools": rows}

    async def clio_call_tool(
        self, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Invoke an authorized CLIO MCP tool for this session through CLIO's permission gate."""
        session = self._caller_session()
        if session is None:
            return {"available": False, "reason": "bridge_token_unknown"}
        name = str(tool_name or "").strip()
        if not name or _is_engine_owned(name):
            return {"available": False, "reason": "tool_not_permitted", "tool_name": name}
        try:
            allowed = await asyncio.to_thread(_allowed_session_tools, self._app, session.id)
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "reason": "tool_resolution_failed", "error": str(exc)}
        if name not in allowed:
            return {"available": False, "reason": "tool_not_authorized", "tool_name": name}

        def _invoke() -> Any:
            with _bound_session_executor(self._app, session.id) as executor:
                return executor.call_tool_result(name, dict(arguments or {}))

        try:
            result = await asyncio.to_thread(_invoke)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "reason": "tool_execution_failed",
                "tool_name": name,
                "error": str(exc),
            }
        return {"available": True, "tool_name": name, "result": result}

    @property
    def endpoint_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def _http_app(self) -> Starlette:
        mcp = self._ensure_mcp()
        http_mcp = mcp.http_app(path="/mcp", transport="http")

        @contextlib.asynccontextmanager
        async def lifespan(_app: Starlette) -> AsyncIterator[None]:
            async with http_mcp.lifespan(http_mcp):
                yield

        return Starlette(routes=[Mount("/", http_mcp)], lifespan=lifespan)

    async def attach(self, session_id: str) -> tuple[list[dict[str, Any]], str]:
        """Ensure the loopback HTTP MCP server is running and issue a session token."""
        async with self._lock:
            if not self.running:
                try:
                    await self.start_service(
                        self._http_app(), name_prefix="clio-ext-mcp", lifespan="on"
                    )
                except Exception as exc:  # noqa: BLE001
                    raise ExternalAgentError(
                        f"Failed to start scoped CLIO MCP bridge: {exc}",
                        reason="mcp_bridge_start_failed",
                    ) from exc
        self.release(session_id)
        token = secrets.token_urlsafe(32)
        self._tokens[token] = session_id
        entry = {
            "type": "http",
            "name": SERVER_NAME,
            "url": f"http://127.0.0.1:{self.port}/mcp",
            "headers": [{"name": "Authorization", "value": f"Bearer {token}"}],
        }
        return [entry], token

    def has_valid_token(self, session_id: str, token: str) -> bool:
        if not self.running or not token:
            return False
        for known, sid in list(self._tokens.items()):
            if sid == session_id and hmac.compare_digest(known, token):
                return True
        return False

    def release(self, session_id: str) -> None:
        for token in [t for t, sid in list(self._tokens.items()) if sid == session_id]:
            self._tokens.pop(token, None)

    async def aclose(self) -> None:
        self._tokens.clear()
        await self.stop_service()


async def ensure_mcp_bridge(app: Any) -> ExternalMcpBridge:
    """Return the app's shared :class:`ExternalMcpBridge`."""
    bridge: ExternalMcpBridge | None = getattr(app.state, "external_mcp_bridge", None)
    if bridge is None:
        bridge = ExternalMcpBridge(app)
        app.state.external_mcp_bridge = bridge
    return bridge


def release_mcp_bridge(app: Any, session_id: str) -> None:
    bridge: ExternalMcpBridge | None = getattr(app.state, "external_mcp_bridge", None)
    if bridge is not None:
        bridge.release(session_id)


async def close_mcp_bridge(app: Any) -> None:
    bridge: ExternalMcpBridge | None = getattr(app.state, "external_mcp_bridge", None)
    if bridge is not None:
        await bridge.aclose()


def format_mcp_entries_for_acp(
    entries: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    return [dict(item) for item in entries if isinstance(item, Mapping)]
