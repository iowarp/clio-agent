"""Scoped MCP bridge exposing authorized CLIO tools to external agents.

The coding engine uses ACP with in-process dispatch. The HTTP transport for
other peers binds to ``127.0.0.1:0``, issues a per-session revocable Bearer token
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
from clio_agent.gact.off_loop import join_cleanup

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
_PATH_VALUE_KEYS = frozenset(
    {
        "path",
        "file_path",
        "filepath",
        "target",
        "destination",
        "cwd",
        "workdir",
        "directory",
        "dir",
        "root",
        "root_path",
        "repo_root",
        "worktree_path",
        "old_path",
        "new_path",
        "from_path",
        "to_path",
    }
)
_URI_VALUE_KEYS = frozenset({"uri", "file_uri"})
_PATH_LIST_KEYS = frozenset({"paths", "files", "file_paths", "targets"})


def _is_engine_owned(tool_name: str) -> bool:
    head = tool_name.partition("_")[0]
    return tool_name in _ENGINE_OWNED_PREFIXES or head in _ENGINE_OWNED_PREFIXES


def _is_mcp_call_tool_result(value: Any) -> bool:
    """Return True only for MCP CallToolResult objects, not synthetic hook values."""
    if value is None or isinstance(value, (str, bytes, int, float, bool, list, tuple, Mapping)):
        return False
    return hasattr(value, "content") and (
        hasattr(value, "isError")
        or hasattr(value, "is_error")
        or hasattr(value, "structuredContent")
        or hasattr(value, "structured_content")
    )


def _session_effective_cwd(app: Any, session_id: str) -> str:
    """Return the session's bound worktree/cwd if present."""
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    session = sessions.get(session_id) if sessions is not None else None
    meta = getattr(session, "metadata", None)
    if isinstance(meta, Mapping):
        ea = meta.get("external_agent")
        if isinstance(ea, Mapping):
            for key in ("worktree_path", "cwd"):
                val = str(ea.get(key) or "").strip()
                if val:
                    return val
    return ""


def _is_root_session(app: Any, session_id: str) -> bool:
    """Return True only for root user sessions (never delegated/child sessions)."""
    from clio_agent.gact.runtime.tool_session import _tree_root  # noqa: PLC0415

    sessions = getattr(getattr(app, "state", None), "sessions", None)
    session = sessions.get(session_id) if sessions is not None else None
    if getattr(session, "parent_session_id", None):
        return False
    return _tree_root(app, session_id) == session_id


@contextmanager
def _bound_session_executor(app: Any, session_id: str) -> Iterator[Any]:
    from clio_agent.gact import context as gact_context  # noqa: PLC0415
    from clio_agent.gact.mcp_apps import _bound_executor  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _gact_app_context,
        _tool_session_context,
    )
    from clio_agent.tools.write_scope import tool_write_root_context  # noqa: PLC0415

    # _tool_workspace_root(session_id) already resolves external_agent.worktree_path/cwd
    # so _tool_session_context leases and binds the exact worktree fleet.
    effective_cwd = _session_effective_cwd(app, session_id)
    tok = gact_context.set_session_id(session_id)
    try:
        with _gact_app_context(app), _tool_session_context(session_id, residency=True):
            if effective_cwd:
                with tool_write_root_context(effective_cwd):
                    yield _bound_executor(app, session_id)
            else:
                yield _bound_executor(app, session_id)
    finally:
        gact_context.reset(tok)


def _allowed_session_tools(app: Any, session_id: str) -> dict[str, Any]:
    """Return the non-engine-owned CLIO tools authorized for ``session_id``."""
    from clio_agent.gact.agents.builders import _gateway_and_namespace_tools  # noqa: PLC0415
    from clio_agent.gact.agents.native_tool_registry import GATEWAY_TOOLS  # noqa: PLC0415
    from clio_agent.gact.agents.person_servers import attach_person_servers  # noqa: PLC0415
    from clio_agent.gact.agents.replaced_tools import replacing_rows  # noqa: PLC0415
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
        # Personal MCP servers are root-session-only; delegated coder sessions never inherit them.
        if _is_root_session(app, session_id):
            attach_person_servers(executor, picked, failures, [])
        definitions = executor.get_all_tool_definitions()
    # A plugin's tool stands in for these, and it runs in CLIO's own agent only.
    replaced = replacing_rows(resolution)
    return {
        name: definitions[name]
        for name in picked
        if name in definitions and name not in replaced and not _is_engine_owned(name)
    }


def _map_uri(raw_uri: str, mapper: Any) -> str:
    if not raw_uri or not raw_uri.startswith("file://"):
        return raw_uri
    # URI-aware mappers (such as clio-coder's WSL mapper) handle file:// directly,
    # including percent-decoding, leading /D:/ drive normalization, and re-encoding.
    direct = str(mapper(raw_uri))
    if direct != raw_uri:
        return direct
    from urllib.parse import quote, unquote, urlparse  # noqa: PLC0415

    parsed = urlparse(raw_uri)
    decoded = unquote(parsed.path or "")
    if not decoded:
        return raw_uri
    # Strip the leading slash before a Windows drive letter (/D:/foo -> D:/foo).
    if len(decoded) >= 3 and decoded[0] == "/" and decoded[1].isalpha() and decoded[2] == ":":
        decoded = decoded[1:]
    mapped = str(mapper(decoded))
    if mapped == decoded:
        return raw_uri
    norm = mapped.replace("\\", "/")
    encoded = quote(norm, safe="/:")
    return f"file:///{encoded}" if not encoded.startswith("/") else f"file://{encoded}"


def _map_payload_paths(value: Any, mapper: Any) -> Any:
    """Recursively translate path and ``file://`` URI fields in tool arguments/results."""
    if isinstance(value, list):
        return [_map_payload_paths(item, mapper) for item in value]
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_l = str(key).lower()
            if key_l in _PATH_VALUE_KEYS and isinstance(item, str) and item.strip():
                out[key] = mapper(item)
            elif key_l in _URI_VALUE_KEYS and isinstance(item, str) and item.strip():
                out[key] = _map_uri(item, mapper)
            elif key_l in _PATH_LIST_KEYS and isinstance(item, list):
                out[key] = [
                    mapper(entry)
                    if isinstance(entry, str) and entry.strip()
                    else _map_payload_paths(entry, mapper)
                    for entry in item
                ]
            elif isinstance(item, (Mapping, list)):
                out[key] = _map_payload_paths(item, mapper)
            else:
                out[key] = item
        return out
    return value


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

    async def acp_message(self, session_id: str, params: Mapping[str, Any]) -> dict[str, Any]:
        """Dispatch one MCP-over-ACP request through the same FastMCP server, without a port."""
        import httpx  # noqa: PLC0415

        if params.get("serverId") != SERVER_NAME or "requestId" not in params:
            raise ExternalAgentError("Unbound MCP request", reason="mcp_binding_invalid")
        request = {
            "jsonrpc": "2.0",
            "id": params["requestId"],
            "method": params["method"],
            "params": params.get("params") or {},
        }
        app = self._ensure_mcp().http_app(path="/mcp", stateless_http=True, json_response=True)
        token = secrets.token_urlsafe(32)
        self._tokens[token] = session_id
        try:
            async with (
                app.lifespan(app),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client,
            ):
                response = await client.post(
                    "http://127.0.0.1/mcp",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Accept": "application/json, text/event-stream",
                    },
                    json=request,
                )
                response.raise_for_status()
                body = response.json()
                if body.get("id") != request["id"] or ("error" in body) == ("result" in body):
                    raise ExternalAgentError("Invalid MCP reply", reason="mcp_reply_invalid")
                return {"error": body["error"]} if "error" in body else {"result": body["result"]}
        finally:
            self._tokens.pop(token, None)

    def _session_path_mappers(self, session: Any) -> tuple[Any, Any]:
        """Return ``(to_agent, from_agent)`` path mappers for ``session``."""
        identity = lambda p: p  # noqa: E731
        meta = getattr(session, "metadata", None)
        raw_binding = meta.get("external_agent") if isinstance(meta, Mapping) else None
        if not isinstance(raw_binding, Mapping):
            return identity, identity
        route = str(raw_binding.get("route") or "local").strip()
        if route == "local":
            return identity, identity
        agent_id = str(raw_binding.get("id") or "").strip()
        distro = str(raw_binding.get("wsl_distro") or raw_binding.get("distro") or "").strip()
        mgr = getattr(getattr(self._app, "state", None), "external_agents", None)
        if mgr is None or not agent_id:
            return identity, identity
        try:
            agent = mgr.get_agent(agent_id)
        except Exception:  # noqa: BLE001
            return identity, identity
        to_fn = getattr(agent, "map_path_to_agent", None)
        from_fn = getattr(agent, "map_path_from_agent", None)
        if not callable(to_fn) or not callable(from_fn):
            return identity, identity
        return (
            lambda p: to_fn(p, route=route, distro=distro),
            lambda p: from_fn(p, route=route, distro=distro),
        )

    async def clio_workspace_context(self) -> dict[str, Any]:
        """Return this session's CLIO workspace, repository, worktree, and branch context."""
        session = self._caller_session()
        if session is None:
            return {"available": False, "reason": "bridge_token_unknown"}
        to_agent, _from_agent = self._session_path_mappers(session)
        meta = dict(getattr(session, "metadata", None) or {})
        raw_binding = meta.get("external_agent")
        binding: Mapping[str, Any] = raw_binding if isinstance(raw_binding, Mapping) else {}
        wid = str(getattr(session, "workspace_id", "") or "")
        workspaces = getattr(self._app.state, "workspaces", None)
        ws = workspaces.get(wid) if workspaces is not None and wid else None
        root_path = str(getattr(ws, "root_path", "") or "")
        repo_payload = {
            k: str(binding.get(k) or "")
            for k in (
                "repo_root",
                "worktree_path",
                "branch",
                "base_commit",
                "base_branch",
                "cwd",
            )
        }
        for path_key in ("repo_root", "worktree_path", "cwd"):
            if repo_payload[path_key]:
                repo_payload[path_key] = str(to_agent(repo_payload[path_key]))
        return {
            "available": True,
            "session_id": session.id,
            "title": str(getattr(session, "title", "") or ""),
            "workspace": {
                "id": wid,
                "name": str(getattr(ws, "name", "") or ""),
                "root_path": str(to_agent(root_path)) if root_path else "",
            },
            "repository": repo_payload,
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
                defn.get("input_schema") or defn.get("inputSchema") or defn.get("parameters")
                if isinstance(defn, Mapping)
                else (
                    getattr(defn, "input_schema", None)
                    or getattr(defn, "inputSchema", None)
                    or getattr(defn, "parameters", None)
                )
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

        to_agent, from_agent = self._session_path_mappers(session)
        host_args = _map_payload_paths(dict(arguments or {}), from_agent)

        def _invoke() -> Any:
            with _bound_session_executor(self._app, session.id) as executor:
                return executor.call_tool_result(name, host_args, for_agent=True)

        try:
            result = await asyncio.to_thread(_invoke)
        except Exception as exc:  # noqa: BLE001
            return {
                "available": False,
                "reason": "tool_execution_failed",
                "tool_name": name,
                "error": str(exc),
            }
        from clio_agent.gact.mcp_apps import call_tool_result_to_wire  # noqa: PLC0415

        wire_result = (
            call_tool_result_to_wire(result) if _is_mcp_call_tool_result(result) else result
        )
        mapped_result = _map_payload_paths(wire_result, to_agent)
        return {"available": True, "tool_name": name, "result": mapped_result}

    @property
    def endpoint_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def mcp_entry(self, token: str) -> dict[str, Any]:
        """Return the canonical ACP HTTP MCP server entry for ``token``."""
        return {
            "type": "http",
            "name": SERVER_NAME,
            "url": self.endpoint_url,
            "headers": [{"name": "Authorization", "value": f"Bearer {token}"}],
        }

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
                    await join_cleanup(
                        self.start_service(
                            self._http_app(), name_prefix="clio-ext-mcp", lifespan="on"
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    raise ExternalAgentError(
                        f"Failed to start scoped CLIO MCP bridge: {exc}",
                        reason="mcp_bridge_start_failed",
                    ) from exc
        self.release(session_id)
        token = secrets.token_urlsafe(32)
        self._tokens[token] = session_id
        return [self.mcp_entry(token)], token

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
