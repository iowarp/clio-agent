"""``tools/call`` and ``clio/a2ui/action``: a person uses a page, and a tool runs.

The call goes the way an agent's call goes: the plugin's behaviors, the person's rules, the
permission question and the ledger. The question and the record name the page, and the rows are
a message of their own in the conversation, never a part of what the agent is saying. A
left-bar page calls in the context session CLIO keeps for it.

A page calls its plugin's own tools: its Python tools by their names and those of its MCP
servers as ``<server>_<tool>``. Of the other tools of the conversation it calls those it asks
for only when the plugin lists ``Capability.tools``, as its code must for ``host.tools``. The
card has one line for both, since a page can pass anything to its plugin's code.

An A2UI action whose name is such a tool runs it with the action's context as arguments. Any
other is meant for the agent, and comes back as a draft: a page never sends a message.
"""

from __future__ import annotations

import contextvars
import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from functools import cached_property
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio.hooks.words import CallOrigin
from clio_agent.gact.views import tool_progress
from clio_agent.gact.views.protocol import (
    MAX_TRANSFER_BYTES,
    A2UIActionParams,
    ToolCallParams,
    ViewErrorReason,
    ViewProtocolError,
    read_model,
)

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

    from clio_agent.gact.views.openings import OpenView
    from clio_agent.plugins.resolve import Resolution

__all__ = ["call_tool", "deliver_action"]

logger = logging.getLogger(__name__)


class _PageTools(Mapping[str, Any]):
    """The tools of the conversation's agent, each built when it is asked for.

    It is what a turn builds for its agent, for one tool at a time: a page's call comes in no
    turn. It is made and used inside the call (:func:`clio_agent.gact.mcp_apps._run_bound`).
    """

    def __init__(self, app: Any, session_id: str, plugin: str) -> None:
        self._app, self._session_id, self._plugin = app, session_id, plugin
        self._built: dict[str, Any] = {}

    @cached_property
    def _resolution(self) -> Resolution:
        from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415

        return session_resolution(self._app, self._session_id)

    @property
    def has_plugin(self) -> bool:
        """The conversation has the page's plugin; a viewer opens without that."""
        return self._plugin in self._resolution.plugin_ids

    @cached_property
    def rows(self) -> dict[str, dict[str, Any]]:
        """The tools with a row of their own, by name: all but those only a server lists."""
        return {str(row["name"]): row for row in self._resolution.tools}

    @property
    def own_servers(self) -> list[str]:
        """The MCP servers of the page's plugin."""
        servers = self._resolution.mcp_servers
        return [name for name, spec in servers.items() if spec["plugin"] == self._plugin]

    def own(self, name: str) -> str:
        """What the agent knows the plugin's own tool ``name`` by, or nothing: a tool that
        stands in for another has the other's name there."""
        for known, row in self.rows.items():
            if row["plugin"] == self._plugin and name in (known, row.get("own_name")):
                return known
        served = name not in self.rows and self.server_of(name) in self.own_servers
        return name if served else ""

    def server_of(self, name: str) -> str:
        """The MCP server a tool with no row of its own is of; empty for none."""
        servers = sorted(self._resolution.mcp_servers, key=len, reverse=True)
        return next((server for server in servers if name.startswith(f"{server}_")), "")

    def __getitem__(self, name: str) -> Any:
        if name not in self._built:
            self._built[name] = self._build(name)
        if self._built[name] is None:
            raise KeyError(name)
        return self._built[name]

    def __iter__(self) -> Iterator[str]:
        from clio_agent.gact.agents.native_tool_registry import (  # noqa: PLC0415
            AGENT_RUNTIME_TOOLS,
        )

        return (name for name in self.rows if name not in AGENT_RUNTIME_TOOLS)

    def __len__(self) -> int:
        return sum(1 for _name in self)

    def _build(self, name: str) -> Any | None:
        from clio_agent.gact import tool_host  # noqa: PLC0415
        from clio_agent.gact.agents.builders import _agent_tools  # noqa: PLC0415
        from clio_agent.gact.agents.resolution import session_agent_def  # noqa: PLC0415
        from clio_agent.gact.agents.tool_instrumentation import instrument_tools  # noqa: PLC0415

        row = self.rows.get(name)
        server = str(((row or {}).get("original") or {}).get("server") or "")
        server = server or ("" if row else self.server_of(name))
        if row is None and not server:
            return None
        agent = session_agent_def(self._app, self._session_id)
        one = replace(
            self._resolution,
            tools=[row] if row else [],
            mcp_servers={server: self._resolution.mcp_servers[server]} if server else {},
        )
        # Whether the model reads pictures says nothing about a page: such tools are left out.
        built = _agent_tools(
            tool_host.fleet_host(self._app),
            # A tool the conversation may not have is not among the agent's own any more.
            agent.model_copy(update={"tools": [it for it in agent.tools if it == name] or [""]}),
            one,
            {},
            supports_vision=False,
            supports_pdf=False,
        )
        return next((tool for tool in instrument_tools(built) if tool.name == name), None)

    def why_missing(self, name: str) -> str:
        """Why a tool the resolution has was not built."""
        from clio_agent.gact.agents.worker_tools import worker_tool  # noqa: PLC0415
        from clio_agent.hooks._worker import PartFailed, WorkerUnavailable  # noqa: PLC0415
        from clio_agent.plugins.code import CodeHome, home_in  # noqa: PLC0415

        row = self.rows.get(name) or {}
        if row.get("kind") == "python" and (
            home_in(self._resolution, str(row["plugin"])) is CodeHome.worker
        ):
            try:
                worker_tool(row)
            except (PartFailed, WorkerUnavailable) as exc:
                return f"{name} cannot run: {exc}"
        return f"{name} cannot be called from a page: it is for the agent, in a turn."


def _calls_others(view: OpenView) -> bool:
    from clio_agent.gact.views.data import plugin_declaration  # noqa: PLC0415
    from clio_agent.plugins.declaration import Capability  # noqa: PLC0415

    return Capability.tools in plugin_declaration(view.source.root).capabilities


def _allowed(view: OpenView, tools: _PageTools, name: str) -> str:
    """The name the agent knows the tool by.

    Raises:
        ViewProtocolError: ``not_declared``.
    """
    if known := tools.own(name):
        return known
    _, plugin = view.source.plugin
    if name in tools.rows or tools.server_of(name):
        if _calls_others(view):
            return name
        raise ViewProtocolError(
            ViewErrorReason.not_declared,
            f"{name} is no tool of the {plugin} plugin. A page calls tools of others only "
            "when its plugin's class lists Capability.tools.",
        )
    raise ViewProtocolError(
        ViewErrorReason.not_declared,
        f"The {plugin} plugin has no tool named {name}. Its class lists them in tools = [...]; "
        "a tool of its MCP server is <server>_<tool>.",
    )


@contextmanager
def _as_page(view: OpenView, tools: _PageTools) -> Iterator[None]:
    """Make the calls in this block those of the person on this page."""
    from clio_agent.plugin_host._caller import (  # noqa: PLC0415
        CALLING_PAGE,
        PAGE_TOOLS,
        CallingPage,
    )

    opening = view.opening
    page = CallingPage(
        view=opening.view,
        title=opening.title,
        plugin=view.source.plugin[1],
        plugin_title=opening.plugin_title,
    )
    asked, given = CALLING_PAGE.set(page), PAGE_TOOLS.set(tools)
    try:
        yield
    finally:
        PAGE_TOOLS.reset(given)
        CALLING_PAGE.reset(asked)


def _text(value: Any) -> str:
    if value is None or isinstance(value, str):
        return value or ""
    return json.dumps(value, ensure_ascii=False, default=str)


def _failed(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _run_built(name: str, arguments: dict[str, Any], tools: _PageTools) -> dict[str, Any]:
    """Call one of CLIO's own tools, or a plugin's Python tool, as a script's calls run."""
    from clio_agent.gact import view_call_cancel  # noqa: PLC0415
    from clio_agent.gact.code_mode.dispatch import Dispatcher  # noqa: PLC0415
    from clio_agent.tools.result_errors import structured_tool_result_error  # noqa: PLC0415

    if name not in tools:
        raise ViewProtocolError(ViewErrorReason.unavailable, tools.why_missing(name))

    def no_search(query: str, limit: int) -> Any:
        raise ValueError("a page names the tool it calls")

    context = contextvars.copy_context()
    # Nothing the call ends is the agent's to be told of: the page has the result.
    dispatcher = Dispatcher(tools, context, no_search, collected=[], origin=CallOrigin.view)
    if (stopped := view_call_cancel.event()) is not None:
        dispatcher.stopped = stopped
    try:
        ok, value, error = context.run(dispatcher._run, name, arguments)
    finally:
        dispatcher.pool.shutdown(wait=False)
    if not ok:
        kind, _, said = error.partition(": ")
        if kind == PermissionError.__name__:
            raise ViewProtocolError(ViewErrorReason.refused, said)
        return _failed(error)
    if failure := structured_tool_result_error(value):
        told = value if isinstance(value, Mapping) else None
        message = str((told or {}).get("message") or failure)
        return {**_failed(message), **({"structuredContent": dict(told)} if told else {})}
    text = _text(value)
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}] if text else []}
    if value is not None and not isinstance(value, str):
        plain = json.loads(json.dumps(value, default=str))
        # As an MCP tool gives data that is no object.
        out["structuredContent"] = plain if isinstance(plain, dict) else {"result": plain}
    return out


def _run_served(executor: Any, name: str, server: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call a tool of an MCP server, whose result comes back as the server gave it."""
    from clio_agent.gact.mcp_apps import call_tool_result_to_wire  # noqa: PLC0415
    from clio_agent.gact.server_actions import (  # noqa: PLC0415
        ServerActionError,
        resolve_server_tool,
    )
    from clio_agent.tools.mcp_stderr import STDERR_NOTE  # noqa: PLC0415

    try:
        full = resolve_server_tool(executor, server, name.removeprefix(f"{server}_"))
        raw = executor.call_tool_result(full, arguments)
    except ServerActionError as exc:
        raise ViewProtocolError(ViewErrorReason.not_declared, str(exc)) from exc
    except PermissionError as exc:
        raise ViewProtocolError(ViewErrorReason.refused, str(exc)) from exc
    wire = call_tool_result_to_wire(raw)
    # CLIO's note for the agent, with a path on this machine, which no page is told.
    wire["content"] = [
        block
        for block in wire["content"]
        if not str(block.get("text") or "").startswith(STDERR_NOTE)
    ]
    return {key: value for key, value in wire.items() if value is not None}


async def _run(
    app: FastAPI,
    view: OpenView,
    request: Request,
    name: str,
    arguments: dict[str, Any],
    *,
    progress: str,
    action: bool,
) -> dict[str, Any] | None:
    """Run the tool; ``None`` for an action whose name is no tool."""
    from clio_agent.errors import CancellationError  # noqa: PLC0415
    from clio_agent.gact.mcp_apps import _run_bound  # noqa: PLC0415

    opening = view.opening
    session_id = opening.session_id
    off = {row.request: row.reason for row in opening.off}
    method = "clio/a2ui/action" if action else "tools/call"
    if session_id is None or method in off:
        raise ViewProtocolError(
            ViewErrorReason.off, f"{method} is off here: {off.get(method, 'no_conversation')}."
        )

    def call(executor: Any) -> dict[str, Any] | None:
        tools = _PageTools(app, session_id, view.source.plugin[1])
        if not tools.has_plugin:
            raise ViewProtocolError(
                ViewErrorReason.off,
                f"This conversation does not have the {opening.plugin_title} plugin. Add it to "
                "the conversation, then open the view again.",
            )
        named = name
        if action:
            # A component of one of its servers names the server's tool without the server.
            is_row = tools.own(name) in tools.rows
            if not (named := name if is_row else _served_name(executor, tools, name)):
                return None
        known = _allowed(view, tools, named)
        with _as_page(view, tools), tool_progress.asked(opening.id, progress):
            if known in tools.rows:
                return _run_built(known, arguments, tools)
            return _run_served(executor, known, tools.server_of(known), arguments)

    try:
        return await _run_bound(app, session_id, call, request=request, page=True)
    except ViewProtocolError:
        raise
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        raise ViewProtocolError(ViewErrorReason.cancelled, f"{name} was stopped.") from exc
    except CancellationError as exc:
        raise ViewProtocolError(ViewErrorReason.cancelled, f"{name} was stopped.") from exc
    except Exception as exc:
        logger.warning("page tool call failed view=%s tool=%s", opening.view, name, exc_info=exc)
        raise ViewProtocolError(
            ViewErrorReason.unavailable, f"{name} could not be called: {exc}"
        ) from exc


def _served_name(executor: Any, tools: _PageTools, name: str) -> str:
    """The agent's name of the tool ``name`` that a server of the plugin has, or nothing."""
    from clio_agent.gact.server_actions import _listed_name, server_tools  # noqa: PLC0415

    for server in tools.own_servers:
        bare = name.removeprefix(f"{server}_")
        if any(_listed_name(tool) == bare for tool in server_tools(executor, server)):
            return f"{server}_{bare}"
    return ""


def _within_limit(name: str, result: dict[str, Any]) -> dict[str, Any]:
    size = len(json.dumps(result, ensure_ascii=False, default=str).encode())
    if size > MAX_TRANSFER_BYTES:
        raise ViewProtocolError(
            ViewErrorReason.too_large,
            f"{name} answered with {size} bytes, and a page takes {MAX_TRANSFER_BYTES}.",
        )
    return result


async def call_tool(
    app: FastAPI, view: OpenView, request: Request, name: str, body: Any
) -> dict[str, Any]:
    """Answer ``tools/call`` of a page with the MCP tool result.

    Args:
        app: The app.
        view: The opening.
        request: The request; when it goes away, the call is stopped.
        name: The tool.
        body: ``{"arguments": {...}, "progress": "<id>"}``. With ``progress``, what the tool
            says of its progress is ``view.tool.progress`` on ``GET /v1/events`` under that id.

    Raises:
        ViewProtocolError: ``off``, ``not_declared``, ``refused`` (a rule, a behavior or the
            person said no), ``cancelled``, ``too_large`` or ``unavailable``.
    """
    fields = body if isinstance(body, dict) else {}
    token = fields.get("progress")
    asked = read_model(
        ToolCallParams, "tools/call", {"name": name, "arguments": fields.get("arguments") or {}}
    )
    result = await _run(
        app,
        view,
        request,
        asked.name,
        dict(asked.arguments),
        progress=token if isinstance(token, str) else "",
        action=False,
    )
    assert result is not None
    return _within_limit(asked.name, result)


async def deliver_action(
    app: FastAPI, view: OpenView, request: Request, body: Any
) -> dict[str, Any]:
    """Answer ``clio/a2ui/action`` of a page.

    Returns:
        ``{status: "delivered", destination: "server", tool, outcome, result}`` for a tool,
        ``outcome`` being ``completed`` or ``tool_error``. For the agent, ``{status:
        "accepted", destination: "agent", state: "drafted", text}``, ``text`` for the message
        box.

    Raises:
        ViewProtocolError: As :func:`call_tool`, and ``invalid_request`` for no action.
    """
    asked = read_model(A2UIActionParams, "clio/a2ui/action", body)
    action = asked.message.get("action")
    name = action.get("name") if isinstance(action, Mapping) else None
    context = action.get("context") if isinstance(action, Mapping) else None
    if not isinstance(name, str) or not name or not isinstance(context or {}, Mapping):
        raise ViewProtocolError(
            ViewErrorReason.invalid_request, "message.action has a name and its context."
        )
    given = dict(context or {})
    result = await _run(app, view, request, name, given, progress="", action=True)
    if result is None:
        details = ", ".join(f"{key}: {_text(value)}" for key, value in given.items())
        said = f"{name.replace('_', ' ')} ({details})" if details else name.replace("_", " ")
        return {
            "status": "accepted",
            "destination": "agent",
            "state": "drafted",
            "text": f"{said[:1].upper()}{said[1:]}",
        }
    outcome = "tool_error" if result.get("isError") else "completed"
    return _within_limit(
        name,
        {
            "status": "delivered",
            "destination": "server",
            "tool": name,
            "outcome": outcome,
            "result": result,
        },
    )
