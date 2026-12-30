"""A plugin's Python tool that asks for a ``PluginHost``, as a tool of its other arguments."""

from __future__ import annotations

import asyncio
import functools
import inspect
import typing
from collections.abc import Callable
from typing import Any

from clio._host_rules import HostAccess
from clio.host import host_parameter
from clio_agent.gact import context as _ctx


def with_tool_host(
    function: Callable[..., Any],
    plugin: str,
    name: str,
    *,
    read_only: bool,
    original: Any = None,
    fresh: bool = False,
) -> Callable[..., Any]:
    """``function`` getting its ``PluginHost`` at each call, and otherwise as it is.

    Args:
        function: The tool's function.
        plugin: The plugin it is of.
        name: Its own name.
        read_only: It is marked read-only, so its host changes nothing.
        original: The tool it replaces.
        fresh: Give a function of its own also when it takes no host.
    """

    parameter = host_parameter(function)
    if not parameter and not fresh:
        return function

    def host() -> Any:
        from clio_agent.plugin_host._host import host_for  # noqa: PLC0415

        return host_for(
            plugin,
            None,
            _ctx.active_session_id() or "",
            access=HostAccess.read_only if read_only else HostAccess.full,
            part=name,
            original=original,
        )

    given: Any
    if inspect.iscoroutinefunction(function):

        async def awaited(**arguments: Any) -> Any:
            if parameter:
                arguments[parameter] = await asyncio.to_thread(host)  # it reads the stores
            return await function(**arguments)

        given = awaited
    else:

        def called(**arguments: Any) -> Any:
            return function(**arguments, **({parameter: host()} if parameter else {}))

        given = called
    functools.update_wrapper(given, function)
    # What the agent sees is read from the signature: without the host, with the types the
    # function's own module knows by name.
    del given.__wrapped__
    hints = typing.get_type_hints(function, include_extras=True)
    signature = inspect.signature(function)
    given.__signature__ = signature.replace(
        parameters=[
            one.replace(annotation=hints.get(one.name, one.annotation))
            for one in signature.parameters.values()
            if one.name != parameter
        ]
    )
    given.__annotations__ = {key: value for key, value in hints.items() if key != parameter}
    return typing.cast("Callable[..., Any]", given)


__all__ = ["with_tool_host"]
