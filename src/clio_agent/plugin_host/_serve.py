"""The server's half of a plugin's host: one ``host_call`` message in, its answer out.

The other half is :class:`~clio_agent.plugin_host.remote.RemoteHost`. A program the plugin
started and work it runs beside the turn are objects in one process; between two they are ids,
which the :class:`~clio_agent.plugin_host.ServerHost` of the call keeps.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Future, InvalidStateError
from typing import Any
from uuid import uuid4

from clio._host_rules import allowed
from clio.host import Capability, HostError, HostReason
from clio_agent.hooks._worker_messages import Error, ErrorReason, HostCall, Result
from clio_agent.plugin_host import _wire
from clio_agent.plugin_host._host import ServerHost


async def serve_host_call(host: ServerHost, message: HostCall) -> Result | Error:
    """Answer one use of ``host`` by the plugin's process.

    ``host`` is the one made for the call the message names in ``during``, and is kept as long
    as that call runs or work it began does (:attr:`ServerHost.work` is then not empty). When
    the server cancels the call, cancel what this awaits too.
    """

    try:
        value = await _answer(host, message.capability, message.method, message.arguments)
        return Result(message.id, _wire.to_data(value))
    except HostError as exc:
        return Error(message.id, ErrorReason.host, str(exc), str(exc.reason))
    except Exception as exc:  # noqa: BLE001 - told to the plugin's code, which raises it
        return Error(message.id, ErrorReason.raised, str(exc), type(exc).__name__)


async def _answer(
    host: ServerHost, capability: Capability, name: str, given: Mapping[str, Any]
) -> Any:
    capability = Capability(capability)
    part = host.use(capability)
    if capability is Capability.session and name == _wire.VALUES:
        return host.session_values()
    if capability is Capability.session and name == _wire.USED:
        for value in given["names"]:  # the data function's reads are kept as they are made
            getattr(part, value)
        return None
    if capability is Capability.processes and "process" in given:
        return await _program(host, name, dict(given))
    if capability is Capability.tasks and name in _WORK:
        allowed(host.access, capability, "background")
        return await _WORK[name](host, **given)
    method = _wire.method(capability, name)
    value = await getattr(part, name)(**_wire.arguments_of(method, given))
    if capability is Capability.processes and name == "start":
        process = uuid4().hex
        host.programs[process] = value
        return {"process": process, "pid": value.pid}
    return value


async def _program(host: ServerHost, name: str, given: dict[str, Any]) -> Any:
    program = host.programs.get(str(given.pop("process")))
    if program is None or name not in _wire.PROCESS:
        raise HostError(HostReason.invalid, "there is no such program")
    return await getattr(program, name)(**given)


# ---- work the plugin's process runs ---------------------------------------------------


async def _begin(host: ServerHost, *, name: str) -> dict[str, Any]:
    """Record work the process is about to run. ``new`` is false when it runs already."""

    begun: list[str] = []

    def start(handle: str) -> Future[Any]:
        begun.append(handle)
        host.work[handle] = Future()
        return host.work[handle]

    handle = await host.use(Capability.tasks).background_with(name, start)
    return {"handle": _wire.to_data(handle), "new": handle.id in begun}


async def _stopped(host: ServerHost, *, task: str) -> bool:
    """Wait until the work ends. ``True``: it was cancelled, and the process must stop it."""

    work = host.work.get(task)
    if work is None:
        return True
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await asyncio.wait([asyncio.wrap_future(work)])
    return work.cancelled()


async def _settle(host: ServerHost, *, task: str, value: Any = None, error: str = "") -> None:
    """Take what the work gave back, or why it failed."""

    work = host.work.pop(task, None)
    if work is None:
        return
    with contextlib.suppress(InvalidStateError):  # it was cancelled meanwhile
        if error:
            work.set_exception(RuntimeError(error))
        else:
            work.set_result(value)


async def _progress(host: ServerHost, *, task: str, text: str) -> None:
    await host.use(Capability.tasks).progress_of(task, text)


_WORK: Mapping[str, Callable[..., Awaitable[Any]]] = {
    _wire.BEGIN: _begin,
    _wire.STOPPED: _stopped,
    _wire.SETTLE: _settle,
    _wire.PROGRESS: _progress,
}

__all__ = ["serve_host_call"]
