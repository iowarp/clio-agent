"""Running a command or a data function of a plugin, in the server or in its own process.

The caller has the ``PluginHost`` of the run, which says which plugin and conversation it is
for, and need not know where the code runs::

    host = host_for("lab-safety", None, session, part="read-log")
    said = await run_part(host, PartKind.command, "read-log", {"args": "today"})

A tool of a plugin with a process of its own is made by
:mod:`clio_agent.gact.agents.worker_tools`, and its hooks run through
:class:`~clio_agent.hooks._transports.WorkerTransport`.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio.commands import CommandDraft, CommandNote, CommandPrompt
from clio.host import host_parameter
from clio.views import ViewBytes
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.hooks import _worker_messages as wire
from clio_agent.hooks._worker import PartFailed, WorkerUnavailable
from clio_agent.hooks._workers import run_in_worker, worker_for
from clio_agent.plugins.code import CodeHome, WorkerPart, home_of, load_code
from clio_agent.plugins.declaration import PartKind
from clio_agent.plugins.source import PluginSource

if TYPE_CHECKING:
    from clio_agent.plugin_host import ServerHost

#: What a command may answer, by the word it crosses under.
_ANSWERS = {"note": CommandNote, "draft": CommandDraft, "prompt": CommandPrompt}
#: The name of a part's one argument.
_GIVEN = {PartKind.command: "args", PartKind.data: "request"}


async def run_part(
    host: ServerHost, kind: PartKind, name: str, arguments: Mapping[str, Any]
) -> Any:
    """What the command or data function ``name`` of ``host``'s plugin returned.

    A data function's host is made with ``HostAccess.data``. Cancelling this stops the code.

    Args:
        host: The host of this run, made in the context it runs for.
        kind: ``PartKind.command``, with ``{"args": "<what was typed>"}``, or ``PartKind.data``,
            with ``{"request": {...}}``.
        name: The part, as the plugin's declaration names it.
        arguments: As above.

    Returns:
        A command's ``clio.commands.CommandAnswer``; a data function's plain data, bytes or
        ``clio.ViewBytes``.

    Raises:
        LookupError: The plugin has no such part.
        PluginCodeError: Its file cannot be imported into the server.
        PartFailed: Its code failed in the plugin's own process. In the server what it raised
            is raised.
        WorkerUnavailable: The plugin's process is not there, or ended while the code ran.
    """

    scope = host.scope
    if kind not in _GIVEN:
        raise ValueError(f"run_part runs a command or a data function, not a {kind}")
    if scope.declaration is None or scope.root is None:
        raise LookupError(f"the plugin {scope.plugin} is not installed")
    code = await run_off_loop(
        load_code, PluginSource.at(scope.root), scope.declaration, marketplace=scope.marketplace
    )
    found = code.get((kind, name))
    if found is None:
        raise LookupError(f"{scope.plugin} has no {kind} {name!r}")
    if isinstance(found, WorkerPart):
        value = await run_in_worker(
            host,
            wire.PartKind(str(kind)),
            name,
            arguments,
            module=found.module,
            attr=found.attr,
        )
        return _answer(value) if kind is PartKind.command else _read(value)
    function = found.function
    named: dict[str, Any] = {parameter: host} if (parameter := host_parameter(function)) else {}
    given = arguments[_GIVEN[kind]]
    if inspect.iscoroutinefunction(function):
        return await function(given, **named)
    return await run_off_loop(lambda: function(given, **named))


async def ready_to_run(host: ServerHost) -> None:
    """Have what runs ``host``'s plugin be there, for a caller that limits the code's time: the
    first use of a plugin installs its packages and starts its process.

    Raises:
        WorkerUnavailable: The plugin's process is not there, and why.
    """

    scope = host.scope
    needs = scope.declaration.requirements if scope.declaration is not None else ()
    if home_of(scope.marketplace, needs) is CodeHome.worker:
        await run_off_loop(worker_for, host)


def _read(value: Mapping[str, Any]) -> Any:
    """What a data function returned, from what its process sent."""
    return ViewBytes(**value["part"]) if "part" in value else value["value"]


def _answer(value: Any) -> Any:
    if value is None:
        return None
    ((word, text),) = value.items()
    return _ANSWERS[word](text)


__all__ = ["PartFailed", "WorkerUnavailable", "ready_to_run", "run_part"]
