"""A plugin's Python tools whose code runs in a process of the plugin's own.

What a tool takes is asked of that process, which imports the accepted plugin and reads the
function's signature. It is asked once for each version of a plugin, and kept while the server
runs. It does not wait for the plugin's packages: the first call does, and its row says so. A
call goes to the process with the ``PluginHost`` of that call
(:mod:`clio_agent.hooks._workers`). One that gets no value is a failed call the agent reads,
with one of these reasons:

- ``plugin_tool_failed``: the function raised, with the exception's text and the plugin's line;
- a :class:`~clio_agent.hooks._worker.WorkerProblem`: the process could not be started, or
  ended while the call ran;
- ``tool_timeout``: it passed its ``timeout``.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio._host_rules import HostAccess
from clio_agent.gact import context as _ctx
from clio_agent.gact.agents import toolset_inventory
from clio_agent.gact.agents.declared_arguments import declared, given
from clio_agent.gact.agents.script_tool_reading import returned
from clio_agent.hooks._worker import PartFailed, WorkerUnavailable
from clio_agent.hooks._worker_messages import ErrorReason, PartKind, WireError
from clio_agent.hooks._workers import run_in_worker, takes_now
from clio_agent.tools.result_errors import ToolFailure

if TYPE_CHECKING:
    from clio_agent.plugin_host import ServerHost

PLUGIN_TOOL_FAILED = "plugin_tool_failed"
#: What a tool takes and its time limit, by its file and its name there. A plugin's folder
#: changes with its version.
_TAKES: dict[tuple[str, str, str], dict[str, Any]] = {}
_LOCK = threading.Lock()


def worker_tool(row: Mapping[str, Any], *, original: Any = None) -> Any:
    """The tool of a resolution's ``row`` of kind ``python``, run in the plugin's process.

    Args:
        row: The row.
        original: What ``host.tools.original`` calls, for a tool that replaces another.

    Raises:
        PartFailed: The plugin's code cannot be imported, or takes what no tool can.
        WorkerUnavailable: Its process is not there.
    """

    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        PRESENTER_ATTR,
        plugin_tool,
    )
    from clio_agent.tools.declared_timeouts import limited  # noqa: PLC0415

    name, read_only = str(row["name"]), bool(row.get("read_only"))
    where = {"module": str(row["module"]), "attr": str(row["attr"])}
    takes = _takes(row)
    properties = dict(takes["schema"].get("properties") or {})

    async def call(**arguments: Any) -> Any:
        try:
            host = await asyncio.to_thread(_host, row, original)
            return await run_in_worker(
                host, PartKind.tool, name, given(arguments, takes["schema"]), **where
            )
        except PartFailed as failed:
            if failed.reason is ErrorReason.denied:
                raise PermissionError(str(failed)) from failed
            return _failure(name, failed)
        except (WorkerUnavailable, WireError) as gone:
            return _failure(name, gone)

    declared(call, name, str(row.get("description") or ""), takes["schema"])
    setattr(call, PRESENTER_ATTR, returned)
    return plugin_tool(
        limited(call, name, takes["timeout"], read_only=read_only),
        name=name,
        desc=call.__doc__ or None,
        read_only=read_only,
        bookkeeping=bool(row.get("bookkeeping")),
        subject=str(row.get("subject") or ""),
        title=str(row.get("title") or ""),
        args=properties,
    )


def built_worker_tool(row: Mapping[str, Any], agent_id: str, *, original: Any = None) -> Any:
    """:func:`worker_tool`, or ``None`` with the reason recorded: the agent then goes on without
    this tool, and the next turn tries again."""

    try:
        return worker_tool(row, original=original)
    except (PartFailed, WorkerUnavailable) as exc:
        said = _failure(str(row["name"]), exc)
        why = f"{said['error']}: {said['message']}" + (f" ({said['at']})" if "at" in said else "")
        toolset_inventory.record_plugin_tool_unavailable(
            _ctx.active_app(),
            _ctx.active_session_id() or "",
            agent_id,
            str(row["name"]),
            why,
        )
        return None


def _host(row: Mapping[str, Any], original: Any = None) -> ServerHost:
    from clio_agent.plugin_host import host_for  # noqa: PLC0415

    return host_for(
        str(row["plugin"]),
        None,
        _ctx.active_session_id() or "",
        access=HostAccess.read_only if row.get("read_only") else HostAccess.full,
        part=str(row.get("own_name") or row["name"]),
        original=original,
    )


def _takes(row: Mapping[str, Any]) -> dict[str, Any]:
    key = (str(row["root"]), str(row["module"]), str(row["attr"]))
    with _LOCK:
        known = _TAKES.get(key)
    if known is None:
        known = takes_now(_host(row), str(row["name"]), module=key[1], attr=key[2])
        with _LOCK:
            _TAKES[key] = known
    return known


def _failure(name: str, problem: PartFailed | WorkerUnavailable | WireError) -> ToolFailure:
    body = {"error": PLUGIN_TOOL_FAILED, "tool": name, "message": str(problem)}
    if isinstance(problem, WorkerUnavailable):
        body["error"] = str(problem.problem)
    elif isinstance(problem, PartFailed):
        body["reason"] = str(problem.reason)
        if problem.reason is ErrorReason.raised and problem.code:
            body["message"] = f"{problem.code}: {problem}"
    if where := getattr(problem, "where", ""):
        body["at"] = where
    return ToolFailure(body)


__all__ = ["PLUGIN_TOOL_FAILED", "built_worker_tool", "worker_tool"]
