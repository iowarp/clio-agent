"""A plugin's Python tool that asks for a ``PluginHost``, as a tool of its other arguments."""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from clio._host_rules import HostAccess
from clio.host import host_parameter
from clio_agent.gact import context as _ctx
from clio_agent.gact.off_loop import run_off_loop


def with_tool_host(
    function: Callable[..., Any], plugin: str, name: str, *, read_only: bool
) -> Callable[..., Any]:
    """``function`` with its host made anew for each call.

    Args:
        function: The tool's function. Without a parameter for a host it is given back.
        plugin: The plugin it is of.
        name: The tool.
        read_only: The tool is marked read-only: its host changes nothing.
    """

    parameter = host_parameter(function)
    if not parameter:
        return function

    def host() -> Any:
        from clio_agent.plugin_host._host import host_for  # noqa: PLC0415

        access = HostAccess.read_only if read_only else HostAccess.full
        return host_for(plugin, None, _ctx.active_session_id() or "", part=name, access=access)

    if inspect.iscoroutinefunction(function):

        @functools.wraps(function)
        async def called(*args: Any, **kwargs: Any) -> Any:
            return await function(*args, **{**kwargs, parameter: await run_off_loop(host)})
    else:

        @functools.wraps(function)
        def called(*args: Any, **kwargs: Any) -> Any:
            return function(*args, **{**kwargs, parameter: host()})

    whole = inspect.signature(function)
    rest = [given for given in whole.parameters.values() if given.name != parameter]
    called.__signature__ = whole.replace(parameters=rest)  # type: ignore[attr-defined]
    called.__annotations__ = {
        key: kind for key, kind in function.__annotations__.items() if key != parameter
    }
    return called


__all__ = ["with_tool_host"]
