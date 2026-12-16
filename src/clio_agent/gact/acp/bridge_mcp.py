"""The CLIO bridge an fx coding session calls during a turn."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import secrets
import time
from collections import deque
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import Field
from starlette.applications import Starlette
from starlette.routing import Mount

from clio_agent.gact.acp import fx_adapter
from clio_agent.gact.acp.embedded_server import LoopbackService
from clio_agent.gact.acp.task_report import last_reply, session_link
from clio_agent.gact.acp.turn_ledger import code_meta, publish_code_event

if TYPE_CHECKING:
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError
    from fastmcp.server.dependencies import get_http_headers
    from fastmcp.tools import ToolResult

    from clio_agent.gact.acp import bridge_questions, fleet_tools

_BRIDGE_DEPS_LOADED = False


def _ensure_bridge_deps() -> None:
    """Import FastMCP and bridge tool modules on first bridge creation, not at server boot."""
    global _BRIDGE_DEPS_LOADED  # noqa: PLW0603
    if _BRIDGE_DEPS_LOADED:
        return
    from fastmcp import FastMCP as _FastMCP  # noqa: PLC0415
    from fastmcp.exceptions import ToolError as _ToolError  # noqa: PLC0415
    from fastmcp.server.dependencies import get_http_headers as _get_http_headers  # noqa: PLC0415
    from fastmcp.tools import ToolResult as _ToolResult  # noqa: PLC0415

    from clio_agent.gact.acp import (  # noqa: PLC0415
        bridge_questions as _bridge_questions,
    )
    from clio_agent.gact.acp import (  # noqa: PLC0415
        fleet_tools as _fleet_tools,
    )

    globals().update(
        FastMCP=_FastMCP,
        ToolError=_ToolError,
        get_http_headers=_get_http_headers,
        ToolResult=_ToolResult,
        bridge_questions=_bridge_questions,
        fleet_tools=_fleet_tools,
    )
    _BRIDGE_DEPS_LOADED = True


logger = logging.getLogger(__name__)

SERVER_NAME = "clio-bridge"
READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
BRIDGE_TOOLS: tuple[str, ...] = (
    "clio_workspace_context",
    "clio_memory_search",
    "ask_user_question",
    "clio_ask_agent",
)
_ASK_ANNOTATIONS = {**READ_ONLY_ANNOTATIONS, "readOnlyHint": False, "idempotentHint": False}
_ASK_BRANCH_KEY = "agent_branch"
_ASK_START_S = 20.0
_ASK_POLL_S = 0.5
_DEFAULT_MEMORY_HITS = 8
_MAX_MEMORY_HITS = 20
_SERVED_KEPT = 16


def is_bridge_tool_call(engine_tool_name: str) -> bool:
    """Whether ``engine_tool_name`` is one of this bridge's MCP tools."""
    return engine_tool_name in {fx_adapter.mcp_tool_name(SERVER_NAME, t) for t in BRIDGE_TOOLS}


def _unavailable(reason: str, **details: Any) -> dict[str, Any]:
    return {"available": False, "reason": reason, **details}


def memory_search(app: Any, session: Any, query: str, category: str, limit: int) -> dict[str, Any]:
    """BM25 over the delegating conversation's long-term memory (blocking)."""
    from clio_agent.arc import memory_document as md  # noqa: PLC0415
    from clio_agent.gact.memory.policy import session_policy  # noqa: PLC0415
    from clio_agent.gact.memory.runtime import MemoryUnavailable, memory_service  # noqa: PLC0415

    handoff = (getattr(session, "metadata", None) or {}).get("handoff")
    src_sid = str(handoff.get("source_session_id") or "") if isinstance(handoff, Mapping) else ""
    policy = session_policy(app, (app.state.sessions.get(src_sid) if src_sid else None) or session)
    if not policy.enabled:
        return _unavailable(policy.reason)
    if category and category not in md.CATEGORIES:
        return _unavailable("memory_category_unknown", categories=sorted(md.CATEGORIES))
    try:
        hits = memory_service(app).search(
            policy.scopes,
            query,
            category=category or None,
            limit=max(1, min(limit, _MAX_MEMORY_HITS)),
        )
    except MemoryUnavailable as exc:
        return _unavailable(exc.reason)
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


class CodeBridge(LoopbackService):
    """The process's bridge server and the token of every Code session it answers."""

    def __init__(self, app: Any) -> None:
        super().__init__()
        _ensure_bridge_deps()
        self.app = app
        self._tokens: dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._served: dict[str, deque[tuple[str, dict[str, Any], dict[str, Any]]]] = {}
        self.mcp = FastMCP(SERVER_NAME)
        anns = {
            "clio_ask_agent": _ASK_ANNOTATIONS,
            "ask_user_question": {**READ_ONLY_ANNOTATIONS, "idempotentHint": False},
        }
        for tool in BRIDGE_TOOLS:
            self.mcp.tool(getattr(self, tool), annotations=anns.get(tool, READ_ONLY_ANNOTATIONS))
        self.tools_mcp = FastMCP(
            "clio-tools", providers=[fleet_tools.FleetProvider(app, self._caller, self._keep)]
        )

    def _caller(self) -> Any:
        token = (
            get_http_headers(include={"authorization"})
            .get("authorization", "")
            .removeprefix("Bearer ")
            .strip()
        )
        for known, sid in self._tokens.items():
            if token and hmac.compare_digest(known, token):
                return self.app.state.sessions.get(sid)
        return None

    def _keep(
        self,
        session: Any,
        tool: str,
        args: dict[str, Any],
        result: dict[str, Any],
        server: str = SERVER_NAME,
    ) -> dict[str, Any]:
        self._served.setdefault(str(session.id), deque(maxlen=_SERVED_KEPT)).append(
            (fx_adapter.mcp_tool_name(server, tool), args, result)
        )
        return result

    def take_served(
        self, session_id: str, engine_tool_name: str, raw_input: Any
    ) -> dict[str, Any] | None:
        if not (kept := self._served.get(session_id)):
            return None
        given = raw_input if isinstance(raw_input, Mapping) else {}
        for entry in kept:
            if entry[0] == engine_tool_name and all(entry[1].get(k) == v for k, v in given.items()):
                kept.remove(entry)
                return entry[2]
        return None

    async def ask_user_question(self, questions: bridge_questions.Questions) -> ToolResult:
        """Ask the person through CLIO's question dock and wait for their choice or written answer."""
        if (session := self._caller()) is None:
            raise ToolError("bridge_token_unknown")
        answers = await bridge_questions.ask(self.app, session, questions)
        self._keep(session, "ask_user_question", {"questions": questions}, {"answers": answers})
        return ToolResult(content=json.dumps(answers, ensure_ascii=False))

    async def _run_bridge_tool(self, tool: str, args: dict[str, Any], fn: Any) -> dict[str, Any]:
        if (session := self._caller()) is None:
            return _unavailable("bridge_token_unknown")
        res = fn(session)
        return self._keep(session, tool, args, await res if asyncio.iscoroutine(res) else res)

    async def clio_workspace_context(self) -> dict[str, Any]:
        """This Code session's workspace, repository, branch and the brief it was handed."""

        def build(s: Any) -> dict[str, Any]:
            meta, wid = code_meta(s), str(getattr(s, "workspace_id", "") or "")
            ws = getattr(self.app.state, "workspaces", None)
            w = ws.get(wid) if ws is not None and wid else None
            handoff = (getattr(s, "metadata", None) or {}).get("handoff")
            return {
                "available": True,
                "session_id": s.id,
                "title": str(getattr(s, "title", "") or ""),
                "workspace": {
                    "id": wid,
                    "name": str(getattr(w, "name", "") or ""),
                    "root_path": str(getattr(w, "root_path", "") or ""),
                },
                "repository": {
                    k: str(meta.get(k) or "")
                    for k in ("repo_root", "worktree_path", "branch", "base_commit", "mode")
                },
                "handoff": dict(handoff) if isinstance(handoff, Mapping) and handoff else None,
            }

        return await self._run_bridge_tool("clio_workspace_context", {}, build)

    async def clio_memory_search(
        self,
        query: str,
        category: str = "",
        limit: int = Field(default_factory=lambda: _DEFAULT_MEMORY_HITS),
    ) -> dict[str, Any]:
        """Search the person's long-term CLIO memory for what bears on this work."""
        return await self._run_bridge_tool(
            "clio_memory_search",
            {"query": query, "category": category, "limit": limit},
            lambda s: asyncio.to_thread(memory_search, self.app, s, query, category, limit),
        )

    async def clio_ask_agent(self, question: str) -> dict[str, Any]:
        """Ask CLIO's main agent in the conversation that handed this work over."""
        from clio_agent.gact.conversation_copy import create_branch  # noqa: PLC0415
        from clio_agent.gact.message_contract import PostMessageRequest  # noqa: PLC0415
        from clio_agent.gact.message_submission import accept_message_async  # noqa: PLC0415
        from clio_agent.gact.parts import Part  # noqa: PLC0415

        async def ask(s: Any) -> dict[str, Any]:
            if not question.strip():
                return _unavailable("question_empty")
            ref = (getattr(s, "metadata", None) or {}).get(_ASK_BRANCH_KEY) or {}
            bsid = str(ref.get("session_id") or "") if isinstance(ref, Mapping) else ""
            branch = await asyncio.to_thread(self.app.state.sessions.get, bsid) if bsid else None
            if branch is None:
                if (origin := self.app.state.acp_tasks.origin_conversation(s)) is None:
                    return _unavailable("no_agent_conversation")
                branch = await asyncio.to_thread(
                    create_branch,
                    self.app,
                    origin,
                    title=f"Asked by {s.title or 'Code'}",
                    origin={
                        "author": {"kind": "agent", "agent_id": "code"},
                        "code_session_id": s.id,
                    },
                )
                if branch is None:
                    return _unavailable("agent_branch_unavailable")
                self.app.state.sessions.update(
                    s.id, metadata_patch={_ASK_BRANCH_KEY: {"session_id": branch.id}}
                )
            ack, _ = await accept_message_async(
                self.app,
                self.app.state.gact_deps,
                branch.id,
                PostMessageRequest(parts=[Part(type="text", text=question.strip())]),
                server_metadata={"author": "agent", "asked_by_code": s.id},
            )
            found = {"session_id": branch.id, "link": session_link(branch, "Agent")}
            runner, stop = (
                self.app.state.turn_runner,
                (getattr(self.app.state, "cancel_events", None) or {}),
            )
            started, ran, reason = time.monotonic(), False, "agent_reply_outlived_engine_wait"
            deadline = started + fx_adapter.mcp_wait_budget_s()
            while (remaining := deadline - time.monotonic()) > 0:
                await asyncio.sleep(min(_ASK_POLL_S, remaining))
                if (event := stop.get(s.id)) is not None and event.is_set():
                    logger.info("acp_ask_agent reason=ask_stopped_with_turn branch=%s", branch.id)
                    await runner.stop(branch.id)
                    raise asyncio.CancelledError
                if runner.busy(branch.id):
                    ran = True
                    continue
                if answer := await asyncio.to_thread(
                    last_reply, self.app, branch.id, after=ack.message_id
                ):
                    return {"available": True, "answer": answer, **found}
                if ran or time.monotonic() - started > _ASK_START_S:
                    reason = "agent_turn_ended_without_reply" if ran else "agent_turn_did_not_start"
                    break
            logger.warning("acp_ask_agent reason=%s branch=%s", reason, branch.id)
            return _unavailable(reason, **found)

        return await self._run_bridge_tool("clio_ask_agent", {"question": question}, ask)

    def _http_app(self) -> Starlette:
        bridge, tools = (
            self.mcp.http_app(path="/mcp", transport="http"),
            self.tools_mcp.http_app(path="/mcp", transport="http"),
        )

        @contextlib.asynccontextmanager
        async def lifespan(_app: Starlette) -> Any:
            async with bridge.lifespan(bridge), tools.lifespan(tools):
                yield

        return Starlette(routes=[Mount("/tools", tools), Mount("/", bridge)], lifespan=lifespan)

    async def attach(self, session_id: str, groups: Sequence[str] = ()) -> list[dict[str, Any]]:
        """Issue a fresh token for ``session_id`` and return ACP ``mcpServers`` entries."""
        async with self._lock:
            await self.start_service(self._http_app(), name_prefix="clio-bridge", lifespan="on")
        self.release(session_id)
        token = secrets.token_urlsafe(32)
        self._tokens[token] = session_id
        auth, base = (
            [{"name": "Authorization", "value": f"Bearer {token}"}],
            f"http://127.0.0.1:{self.port}",
        )
        main = {
            "type": "http",
            "name": SERVER_NAME,
            "url": f"{base}/mcp",
            "headers": auth,
            "_meta": fx_adapter.mcp_server_meta(always_loaded=True),
        }
        fleet = [
            {
                "type": "http",
                "name": fleet_tools.server_name(g),
                "url": f"{base}/tools/mcp",
                "headers": [*auth, {"name": fleet_tools.GROUP_HEADER, "value": g}],
                "_meta": fx_adapter.mcp_server_meta(always_loaded=False),
            }
            for g in groups
        ]
        return [main, *fleet]

    def release(self, session_id: str) -> None:
        for token in [t for t, sid in self._tokens.items() if sid == session_id]:
            del self._tokens[token]
        self._served.pop(session_id, None)

    async def aclose(self) -> None:
        self._tokens.clear()
        self._served.clear()
        await self.stop_service()


async def attach_bridge(
    app: Any, session_id: str, auth_mode: str, transport: str = "local"
) -> list[dict[str, Any]]:
    """Return bridge MCP server entries for a starting fx worker, or publish why unavailable."""
    reason = (
        "bridge_requires_proxy_auth"
        if auth_mode != "proxy"
        else ("bridge_requires_local_engine" if transport != "local" else "")
    )
    if reason:
        logger.info("acp_bridge_unavailable session=%s reason=%s", session_id, reason)
        publish_code_event(app, session_id, "code.bridge.unavailable", {"reason": reason})
        return []
    _ensure_bridge_deps()
    if (bridge := getattr(app.state, "acp_bridge", None)) is None:
        bridge = app.state.acp_bridge = CodeBridge(app)
    try:
        groups = await asyncio.to_thread(fleet_tools.fleet_groups, app, session_id)
    except Exception as exc:  # noqa: BLE001 - the engine starts with the bridge alone
        logger.warning("acp_fleet_unresolved session=%s error=%s", session_id, exc)
        err = str(exc) or type(exc).__name__
        publish_code_event(
            app, session_id, "code.tools.unavailable", {"reason": "fleet_unresolved", "error": err}
        )
        groups = []
    return await bridge.attach(session_id, groups)


def bridge_port(app: Any) -> int:
    bridge = getattr(app.state, "acp_bridge", None)
    return bridge.port if bridge is not None else 0


def release_bridge(app: Any, session_id: str) -> None:
    if (bridge := getattr(app.state, "acp_bridge", None)) is not None:
        bridge.release(session_id)


async def close_bridge(app: Any) -> None:
    if (bridge := getattr(app.state, "acp_bridge", None)) is not None:
        await bridge.aclose()
