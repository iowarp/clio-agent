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
(an :class:`~clio.names.Action`: the default permission, below the
person's rules and above the approval mode; ``None`` follows the tool's annotations).
An unknown value is an error when the plugin loads. A plugin written before the names
existed gives both as text, which still loads.

:func:`tool` also takes ``timeout``: the most seconds one call may take. Past it the
agent gets a failed call (``tool_timeout``) and goes on. An ``async`` function is
cancelled; a plain one cannot be stopped, and is left to finish with its result dropped.

``replaces`` puts a plugin's tool in place of another plugin's. The agent sees one tool, by
the original's name, and ``host.tools.original(arguments)`` calls the one it replaced::

    @tool(replaces=workspace.tools.fs_read_file)
    async def read_file(path: str, host: PluginHost): ...

Tool names are global: two resolved plugins exposing the same name is a
resolution error naming both.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from clio._paths import Place, placed
from clio._rules import TOOL_NAME, check_callers, check_permission, check_timeout
from clio.names import Action
from clio.versions import valid_plugin_id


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
    #: True: it changes nothing; False: it changes files; None: the author does not say.
    read_only: bool | None = None
    #: True: it only keeps records, asks the person or waits: a call of it is no work of its own.
    bookkeeping: bool = False
    #: True: offered by name and loaded with ``search_tools``; None: the plugin decides.
    defer: bool | None = None
    #: Who may call it: ``direct``, ``code`` or ``both``; None: the default (``both``).
    callers: str | None = None
    #: Default permission: ``allow``, ``ask`` or ``deny``; None: from ``read_only``.
    permission: str | None = None
    #: The most seconds one call may take; None: no limit.
    timeout: float | None = None
    #: The tool it stands in for, as ``<plugin>.<tool>``; empty for a tool of its own.
    replaces: str = ""
    #: The parameter whose value a call's row shows after the title; empty: CLIO chooses.
    subject: str = ""

    def __post_init__(self) -> None:
        if self.subject and self.subject not in inspect.signature(self.function).parameters:
            raise ValueError(f"tool {self.name!r}: it has no parameter {self.subject!r} (subject)")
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
    _place: Place = placed()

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


def _replaced(tool: Any) -> str:
    """The tool a plugin's own stands in for, as ``<plugin>.<tool>``."""

    if not tool:
        return ""
    of_plugin, name = getattr(tool, "plugin", ""), getattr(tool, "name", "")
    text = f"{of_plugin}.{name}" if of_plugin and name else tool
    plugin, dot, own = text.rpartition(".") if isinstance(text, str) else ("", "", "")
    if not dot or not valid_plugin_id(plugin) or not TOOL_NAME.fullmatch(own):
        raise ValueError(
            "tool: replaces takes a tool of another plugin, such as "
            f'workspace.tools.fs_read_file or "workspace.fs_read_file"; got {tool!r}'
        )
    return text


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
    read_only: bool | None = None,
    bookkeeping: bool = False,
    defer: bool | None = None,
    callers: Callers | None = None,
    permission: Action | None = None,
    timeout: float | None = None,
    replaces: Any = "",
    subject: str = "",
) -> Any:
    """Declare a Python tool. Usable bare (``@tool``) or with options.

    ``title`` is an optional plain human title shown in Settings, approvals and the
    transcript (when empty, the tool's real name is shown). ``read_only=True`` says that it
    changes nothing, and ``read_only=False`` that it changes files: the plugin's card says
    either. ``bookkeeping=True`` says that it only keeps records, asks the person or waits: what
    asks whether the agent did new work passes over its calls. ``defer=True`` offers it
    by name only until ``search_tools`` loads its schema. ``callers`` and
    ``permission`` are the plugin's defaults and ``timeout`` is the most seconds a call
    may take. ``replaces`` names the tool of another plugin that this one stands in for,
    such as ``workspace.tools.fs_read_file``. ``subject`` names the parameter that says what a
    call is about; its value follows the title in the conversation: ``subject="path"``.
    """

    replaced = _replaced(replaces)

    def wrap(fn: Callable[..., Any]) -> ToolSpec:
        return ToolSpec(
            name=name or fn.__name__,
            function=fn,
            description=description or (fn.__doc__ or "").strip(),
            title=title,
            read_only=read_only,
            bookkeeping=bookkeeping,
            defer=defer,
            callers=callers,
            permission=permission,
            timeout=timeout,
            replaces=replaced,
            subject=subject,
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
