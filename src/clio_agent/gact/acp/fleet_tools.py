"""CLIO's science and data tools, offered to an fx Code session as MCP servers of its own."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from fastmcp.server.providers import Provider
from fastmcp.tools import Tool, ToolResult
from pydantic import PrivateAttr

from clio_agent.gact.acp import fleet_call, fx_adapter
from clio_agent.gact.acp.turn_ledger import code_meta, publish_code_event, resolve_cwd

logger = logging.getLogger(__name__)

LEFT_OUT: dict[str, str] = {
    "fs": "engine_owned: the engine reads and edits files with its own tools, inside the worktree fence CLIO sets",
    "shell": "engine_owned: the engine runs commands in its own terminal, inside that fence",
    "web_fetch": "engine_native: the engine fetches a URL with its own web_fetch",
}
SERVER_PREFIX = "clio-"
GROUP_HEADER = "x-clio-tool-group"
_ENGINE_ROW = SimpleNamespace(observe=lambda *_args: None)


def server_name(group: str) -> str:
    return f"{SERVER_PREFIX}{group}"


def short_name(group: str, name: str) -> str:
    return name.removeprefix(f"{group}_") or name


is_fleet_tool_call = fx_adapter.is_fleet_tool_call


def _left_out(name: str) -> bool:
    return name in LEFT_OUT or name.partition("_")[0] in LEFT_OUT


def _group_of(name: str, groups: Sequence[str]) -> str:
    owners = [g for g in groups if name.startswith(f"{g}_")]
    return max(owners, key=len) if owners else name.partition("_")[0]


@contextmanager
def _bound(app: Any, session_id: str) -> Iterator[Any]:
    from clio_agent.gact import context as gact_context  # noqa: PLC0415
    from clio_agent.gact.mcp_apps import _bound_executor  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _gact_app_context, _tool_session_context  # noqa: PLC0415
    from clio_agent.tools.tool_observation import OBSERVATION_GROUP  # noqa: PLC0415

    session = gact_context.set_session_id(session_id)
    group = OBSERVATION_GROUP.set(_ENGINE_ROW)
    try:
        with _gact_app_context(app), _tool_session_context(session_id):
            yield _bound_executor(app, session_id)
    finally:
        OBSERVATION_GROUP.reset(group)
        gact_context.reset(session)


def _gateway_names(resolution: Any) -> list[str]:
    from clio_agent.gact.agents.native_tool_registry import GATEWAY_TOOLS  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import resolution_agent_def  # noqa: PLC0415

    claimed = [row["name"] for row in resolution.tools if row.get("kind") == "native"]
    if not claimed:
        return []
    allowed = set(resolution_agent_def(resolution).tools)
    return sorted(n for n in claimed if n in allowed and n in GATEWAY_TOOLS and not _left_out(n))


def fleet_groups(app: Any, session_id: str) -> list[str]:
    """The tool groups of the session agent a Code engine is offered, one server each."""
    from clio_agent.gact.agents.person_servers import executor_person_servers  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415

    with _bound(app, session_id) as executor:
        resolution = session_resolution(app, session_id)
        person = set(executor_person_servers(executor))
    plugin = set(resolution.mcp_servers) | person
    groups = plugin | {_group_of(n, sorted(plugin)) for n in _gateway_names(resolution)}
    return sorted(g for g in groups if not _left_out(g))


def _listed(app: Any, session_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    from clio_agent.gact.agents.builders import _gateway_and_namespace_tools  # noqa: PLC0415
    from clio_agent.gact.agents.person_servers import attach_person_servers  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415

    with _bound(app, session_id) as executor:
        resolution = session_resolution(app, session_id)
        namespaces = sorted(n for n in resolution.mcp_servers if not _left_out(n))
        picked, failures = _gateway_and_namespace_tools(
            executor, _gateway_names(resolution), namespaces
        )
        whole = attach_person_servers(executor, picked, failures, [])
        definitions = executor.get_all_tool_definitions()
    groups = sorted({*namespaces, *whole})
    by_group: dict[str, dict[str, Any]] = {}
    for name in picked:
        if name in definitions and not _left_out(name):
            by_group.setdefault(_group_of(name, groups), {})[name] = definitions[name]
    return by_group, failures


def _call(app: Any, session_id: str, name: str, arguments: dict[str, Any]) -> Any:
    worktree = resolve_cwd(code_meta(app.state.sessions.get(session_id)))
    with _bound(app, session_id) as executor:
        server_cwd = getattr(executor, "_server_cwd", lambda _name: "")(name)
        tool = executor.get_all_tool_definitions().get(name)
        return executor.call_tool_result(
            name, fleet_call.in_worktree(name, arguments, tool, worktree, server_cwd)
        )


def _field(definition: Any, *names: str) -> Any:
    return next(
        (
            v
            for n in names
            if (
                v := definition.get(n)
                if isinstance(definition, Mapping)
                else getattr(definition, n, None)
            )
            is not None
        ),
        None,
    )


def _plain(value: Any) -> dict[str, Any] | None:
    return (
        dict(value.model_dump(exclude_none=True, by_alias=True))
        if hasattr(value, "model_dump")
        else (dict(value) if isinstance(value, Mapping) else None)
    )


class FleetTool(Tool):
    _run_call: Callable[[dict[str, Any]], Awaitable[ToolResult]] = PrivateAttr()

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        return await self._run_call(arguments)


class FleetProvider(Provider):
    """The tools of whichever Code session's token made the request."""

    def __init__(
        self,
        app: Any,
        caller: Callable[[], Any],
        keep: Callable[[Any, str, dict[str, Any], dict[str, Any], str], Any],
    ) -> None:
        super().__init__()
        self.app, self._caller, self._keep = app, caller, keep
        self._reported: dict[str, frozenset[tuple[str, str]]] = {}

    async def _list_tools(self) -> Sequence[Tool]:
        session = self._caller()
        group = get_http_headers(include={GROUP_HEADER}).get(GROUP_HEADER, "")
        if session is None or not group:
            return []
        sid = str(session.id)
        by_group, failures = await asyncio.to_thread(_listed, self.app, sid)
        if (current := frozenset(failures.items())) != self._reported.get(sid, frozenset()):
            self._reported[sid] = current
            if failures:
                logger.warning("acp_fleet_unavailable session=%s servers=%s", sid, failures)
                payload = {"reason": "mcp_server_unavailable", "servers": dict(failures)}
                publish_code_event(self.app, sid, "code.tools.unavailable", payload)
        tools = []
        for name, d in sorted(by_group.get(group, {}).items()):
            params = _plain(_field(d, "input_schema", "inputSchema")) or {
                "type": "object",
                "properties": {},
            }
            tool = FleetTool(
                name=short_name(group, name),
                title=_field(d, "title"),
                description=_field(d, "description") or "",
                parameters=params,
                annotations=_field(d, "annotations"),
            )
            tool._run_call = functools.partial(self._run, session, group, name)
            tools.append(tool)
        return tools

    async def _run(
        self, session: Any, group: str, name: str, arguments: dict[str, Any]
    ) -> ToolResult:
        from clio_agent.gact.assignment_anchor import anchor_assignment  # noqa: PLC0415
        from clio_agent.gact.session_host_agent import ensure_session_host  # noqa: PLC0415
        from clio_agent.tools.tool_presentation import observe_mcp_result  # noqa: PLC0415

        sid, short, srv = str(session.id), short_name(group, name), server_name(group)
        await ensure_session_host(self.app, sid)
        await self.app.state.task_history.io.run(
            anchor_assignment, self.app, sid, session.title or "Code"
        )
        try:
            raw = await asyncio.to_thread(_call, self.app, sid, name, arguments)
            if handle := fleet_call.task_handle(raw):
                raw = await fleet_call.settled(self.app, sid, handle)
        except Exception as exc:  # noqa: BLE001 - the engine reports the call's failure
            logger.info("acp_fleet_call_failed session=%s tool=%s error=%s", sid, name, exc)
            self._keep(session, short, arguments, {"available": False, "error": str(exc)}, srv)
            raise ToolError(str(exc) or type(exc).__name__) from exc
        observed = observe_mcp_result(name, raw, arguments, None)
        self._keep(session, short, arguments, observed, srv)
        if observed.get("isError"):
            text = " ".join(
                str(b.get("text") or "")
                for b in observed.get("content") or ()
                if isinstance(b, Mapping)
            )
            raise ToolError(text.strip() or f"{name} failed")
        content = list(getattr(raw, "content", None) or [])
        return ToolResult(
            content=content, structured_content=_plain(getattr(raw, "structured_content", None))
        )
