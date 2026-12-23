"""Tools a plugin contributes from ``ai.iowarp.clio/tools/*.py``.

Two forms are collected from each module:

* :func:`tool` turns a Python function into a tool the agent can call::

      @tool(read_only=True)
      def plato_optimize(mesh: str, target: float) -> dict: ...

* :func:`native_tool` claims a tool CLIO already provides by name, so the
  plugin that owns the capability is the one that brings it::

      shell_bash = native_tool("shell_bash")

Both forms take ``callers`` (a :class:`Callers`: who may call the tool; ``None`` keeps
the tool's own default, ``Callers.both`` unless it says otherwise) and ``permission``
(an :class:`~clio_agent.client.names.Action`: the default permission, below the
person's rules and above the approval mode; ``None`` follows the tool's annotations).
An unknown value is an error when the plugin loads. A plugin written before the names
existed gives both as text, which still loads.

:func:`tool` also takes ``timeout``: the most seconds one call may take. Past it the
agent gets a failed call (``tool_timeout``) and goes on. An ``async`` function is
cancelled; a plain one cannot be stopped, and is left to finish with its result dropped.

Tool names are global: two resolved plugins exposing the same name is a
resolution error naming both.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from clio_agent.client.names import Action
from clio_agent.tools.declared_timeouts import check_timeout
from clio_agent.tools.tool_settings import check_callers, check_permission


class Callers(StrEnum):
    """Who may call a tool."""

    #: The agent, as a tool call.
    direct = "direct"
    #: Code the agent writes.
    code = "code"
    both = "both"


@dataclass(frozen=True)
class ToolSpec:
    """A Python function exposed as a tool."""

    name: str
    function: Callable[..., Any]
    description: str = ""
    title: str = ""
    read_only: bool = False
    #: True: offered by name and loaded with ``search_tools``; None: the plugin decides.
    defer: bool | None = None
    #: Who may call it: ``direct``, ``code`` or ``both``; None: the default (``both``).
    callers: str | None = None
    #: Default permission: ``allow``, ``ask`` or ``deny``; None: from ``read_only``.
    permission: str | None = None
    #: The most seconds one call may take; None: no limit.
    timeout: float | None = None

    def __post_init__(self) -> None:
        check_callers(self.callers, f"tool {self.name!r}")
        check_permission(self.permission, f"tool {self.name!r}")
        check_timeout(self.timeout, f"tool {self.name!r}: timeout")

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.function(*args, **kwargs)


@dataclass(frozen=True)
class NativeToolRef:
    """A CLIO built-in tool claimed by the plugin that owns the capability."""

    name: str
    title: str = ""
    #: True: offered by name and loaded with ``search_tools``; None: the plugin decides.
    defer: bool | None = None
    #: Who may call it; None keeps the built-in's own declaration.
    callers: str | None = None
    #: Default permission; None follows the built-in's annotations.
    permission: str | None = None

    def __post_init__(self) -> None:
        check_callers(self.callers, f"native_tool {self.name!r}")
        check_permission(self.permission, f"native_tool {self.name!r}")


@dataclass(frozen=True)
class HostCallSpec:
    """A function that answers a kernel binding's reserved call in the server.

    A binding's script-side code calls ``tools.call("__<binding>_<name>__", **args)``; the
    call reaches ``function(args)`` in the server, in the context of the ``run_code`` call
    that runs the script, without a tool call of its own (no permission question, no
    transcript row). So a host call should only do what a gated call already allowed,
    such as writing to a stream the script opened through a tool.
    """

    name: str
    function: Callable[..., Any]
    title: str = ""

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.function(*args, **kwargs)


def host_call(name: str) -> Callable[[Callable[..., Any]], HostCallSpec]:
    """Declare ``function`` as the server side of a binding's reserved call ``name``."""

    def wrap(fn: Callable[..., Any]) -> HostCallSpec:
        return HostCallSpec(name=name, function=fn)

    return wrap


def tool(
    function: Callable[..., Any] | None = None,
    *,
    name: str = "",
    description: str = "",
    title: str = "",
    read_only: bool = False,
    defer: bool | None = None,
    callers: Callers | None = None,
    permission: Action | None = None,
    timeout: float | None = None,
) -> Any:
    """Declare a Python tool. Usable bare (``@tool``) or with options.

    ``title`` is an optional plain human title shown in Settings, approvals and the
    transcript (when empty, the tool's real name is shown). ``defer=True`` offers it
    by name only until ``search_tools`` loads its schema. ``callers`` and
    ``permission`` are the plugin's defaults and ``timeout`` is the most seconds a call
    may take (see the module docstring).
    """

    def wrap(fn: Callable[..., Any]) -> ToolSpec:
        return ToolSpec(
            name=name or fn.__name__,
            function=fn,
            description=description or (fn.__doc__ or "").strip(),
            title=title,
            read_only=read_only,
            defer=defer,
            callers=callers,
            permission=permission,
            timeout=timeout,
        )

    if function is not None:
        return wrap(function)
    return wrap


def native_tool(
    name: str,
    *,
    title: str = "",
    defer: bool | None = None,
    callers: Callers | None = None,
    permission: Action | None = None,
) -> NativeToolRef:
    """Claim the CLIO built-in tool ``name`` for this plugin.

    ``defer=True`` offers it by name only until ``search_tools`` loads its schema.
    ``callers`` and ``permission`` are the plugin's defaults (see the module docstring).
    """

    return NativeToolRef(
        name=name, title=title, defer=defer, callers=callers, permission=permission
    )
