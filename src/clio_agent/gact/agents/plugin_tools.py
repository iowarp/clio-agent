"""The Python tools of an agent's plugins, as the agent gets them.

A tool with a parameter annotated ``PluginHost`` gets one for each call: what its plugin may use
of CLIO (:mod:`clio_agent.plugin_host`). The parameter is not part of what the agent sees.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import typing
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from clio.host import host_parameter
from clio_agent.gact import context as _ctx
from clio_agent.gact.agents import toolset_inventory

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Resolution


def python_tools(resolution: Resolution, sources: dict[str, str]) -> list[Any]:
    """The plugins' own tools; one that replaces another is not among them
    (:func:`clio_agent.gact.agents.replaced_tools.with_replacements`)."""

    tools = []
    for row in resolution.tools:
        if row["kind"] not in ("python", "script") or row.get("original"):
            continue
        tools.append(built(row))
        toolset_inventory.register_tool_source(sources, row["name"], f"plugin:{row['plugin']}")
    return tools


def built(row: Mapping[str, Any], *, original: Any = None) -> Any:
    """The tool of one resolution row of kind ``python`` or ``script``.

    Args:
        row: The row.
        original: What ``host.tools.original`` calls, for a tool that replaces another.
    """

    from clio_agent.gact.agents.script_tools import script_tool  # noqa: PLC0415
    from clio_agent.gact.agents.tool_instrumentation import plugin_tool  # noqa: PLC0415
    from clio_agent.plugins.code import load_attribute  # noqa: PLC0415
    from clio_agent.tools.declared_timeouts import limited  # noqa: PLC0415

    if row["kind"] == "script":  # its function is in the script that runs the agent
        return script_tool(row)
    spec = load_attribute(row["root"], row["module"], row["attr"])
    read_only = bool(row.get("read_only"))
    function = with_host(
        spec.function,
        plugin=str(row["plugin"]),
        tool=str(row.get("own_name") or row["name"]),
        read_only=read_only,
        original=original,
        # What the gate is told of a replacement is kept on its function: one for each agent.
        fresh=bool(row.get("original")),
    )
    return plugin_tool(
        limited(function, row["name"], getattr(spec, "timeout", None), read_only=read_only),
        name=row["name"],
        desc=row["description"] or None,
        read_only=read_only,
        title=str(row.get("title") or getattr(spec, "title", "") or ""),
    )


def with_host(
    function: Callable[..., Any],
    *,
    plugin: str,
    tool: str,
    read_only: bool,
    original: Any = None,
    fresh: bool = False,
) -> Callable[..., Any]:
    """``function`` getting its ``PluginHost`` at each call, and otherwise as it is.

    Args:
        function: The tool's function.
        plugin: The plugin it is of.
        tool: Its own name.
        read_only: It is marked read-only, so its host changes nothing.
        original: The tool it replaces.
        fresh: Give a function of its own also when it takes no host.
    """

    name = host_parameter(function)
    if not name and not fresh:
        return function

    def host() -> Any:
        from clio_agent.plugin_host import HostAccess, host_for  # noqa: PLC0415

        return host_for(
            plugin,
            None,
            _ctx.active_session_id() or "",
            access=HostAccess.read_only if read_only else HostAccess.full,
            part=tool,
            original=original,
        )

    given: Any
    if inspect.iscoroutinefunction(function):

        async def awaited(**arguments: Any) -> Any:
            if name:
                arguments[name] = await asyncio.to_thread(host)  # it reads the stores
            return await function(**arguments)

        given = awaited
    else:

        def called(**arguments: Any) -> Any:
            return function(**arguments, **({name: host()} if name else {}))

        given = called
    functools.update_wrapper(given, function)
    # What the agent sees is read from the signature: without the host, with the types the
    # function's own module knows by name.
    del given.__wrapped__
    hints = typing.get_type_hints(function, include_extras=True)
    signature = inspect.signature(function)
    given.__signature__ = signature.replace(
        parameters=[
            parameter.replace(annotation=hints.get(parameter.name, parameter.annotation))
            for parameter in signature.parameters.values()
            if parameter.name != name
        ]
    )
    given.__annotations__ = {key: value for key, value in hints.items() if key != name}
    return typing.cast("Callable[..., Any]", given)


__all__ = ["built", "python_tools", "with_host"]
