"""``RemoteHost``: the ``PluginHost`` inside a plugin's own process.

Every use of it is a ``host_call`` message to the server, which has the real one
(:mod:`._serve`). It needs the standard library, pydantic and ``clio`` only::

    host = await RemoteHost.connect(plugin, during, ask)

where ``ask`` sends one :class:`~clio_agent.hooks._worker_messages.HostCall` and gives the
answer that came back under its id. It may be used from one event loop.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from uuid import uuid4

from pydantic_core import PydanticSerializationError

from clio._host_records import plain
from clio._host_rules import GuardedHost, HostAccess
from clio.host import (
    Capability,
    CapabilityNotGranted,
    HostError,
    HostReason,
    ProcessResult,
    TaskHandle,
)
from clio_agent.hooks._worker_messages import Error, ErrorReason, HostCall, Result
from clio_agent.plugin_host import _wire

type Ask = Callable[[HostCall], Awaitable[Result | Error]]

#: The work of ``tasks.background`` that runs in this context.
_WORK: contextvars.ContextVar[str] = contextvars.ContextVar("clio_remote_work", default="")


class RemoteHost(GuardedHost):
    """A ``PluginHost`` that asks the server. Make one with :meth:`connect`."""

    def __init__(self, plugin: str, during: str, ask: Ask) -> None:
        # What is granted is the server's to say: it answers each use, so nothing is guarded
        # here.
        super().__init__(plugin, tuple(Capability), HostAccess.full)
        self._during, self._send = during, ask
        self._values: Mapping[str, Any] | HostError = {}
        #: The values of ``host.session`` the code used.
        self.used: set[str] = set()

    @classmethod
    async def connect(cls, plugin: str, during: str, ask: Ask) -> RemoteHost:
        """The host for the code of one call, whose message had the id ``during``."""

        host = cls(plugin, during, ask)
        try:
            told = await host.ask(Capability.session, _wire.VALUES)
            kinds = _wire.session_values()
            host._values = {name: _wire.read(kinds[name], value) for name, value in told.items()}
        except HostError as exc:  # not listed: said when the code uses it
            host._values = exc
        return host

    async def tell_used(self) -> None:
        """Say which values of ``host.session`` a data function used: a page may follow it."""

        if self.used:
            await self.ask(Capability.session, _wire.USED, names=sorted(self.used))

    async def ask(self, capability: Capability, method: str, /, **given: Any) -> Any:
        """One message, and its answer as data.

        Raises:
            HostError: What the server says it failed for.
        """

        try:
            data = _wire.to_data(given)
        except PydanticSerializationError as exc:
            raise HostError(HostReason.invalid, f"{method} takes plain data: {exc}") from exc
        call = HostCall(uuid4().hex, self._during, capability, method, data)
        answer = await self._send(call)
        if isinstance(answer, Result):
            return answer.value
        if answer.reason is not ErrorReason.host:
            raise RuntimeError(f"host.{capability}.{method}: {answer.code}: {answer.message}")
        if answer.code == HostReason.capability_not_granted:
            raise CapabilityNotGranted(capability, self.plugin)
        raise HostError(HostReason(answer.code), answer.message)

    def part(self, capability: Capability) -> Any:
        """What asks for one capability."""

        made = _PARTS.get(capability, _Asks)
        return made(self, capability)


class _Asks:
    """The methods of one capability, each a message."""

    def __init__(self, host: RemoteHost, capability: Capability) -> None:
        self._host, self._capability = host, capability

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        method = _wire.method(self._capability, name)
        signature = inspect.signature(method)

        async def ask(*args: Any, **kwargs: Any) -> Any:
            given = dict(signature.bind(self, *args, **kwargs).arguments)
            given.pop("self")
            return _wire.returned(method, await self._host.ask(self._capability, name, **given))

        return ask


class _Session(_Asks):
    def __getattr__(self, name: str) -> Any:
        if name in _wire.session_values():
            if isinstance(self._host._values, HostError):
                raise self._host._values
            self._host.used.add(name)
            return self._host._values[name]
        return super().__getattr__(name)


class _Processes(_Asks):
    async def start(
        self,
        argv: Any,
        *,
        cwd: str = "",
        env: Mapping[str, str] | None = None,
        stdin: str = "",
    ) -> _Program:
        told = await self._host.ask(
            self._capability, "start", argv=list(argv), cwd=cwd, env=env, stdin=stdin
        )
        return _Program(self._host, told["process"], told["pid"])


class _Program:
    """A program that runs beside the server."""

    def __init__(self, host: RemoteHost, process: str, pid: int) -> None:
        self._host, self._process, self._pid = host, process, pid

    @property
    def pid(self) -> int:
        return self._pid

    async def _ask(self, name: str, **given: Any) -> Any:
        return await self._host.ask(Capability.processes, name, process=self._process, **given)

    async def write(self, text: str) -> None:
        await self._ask("write", text=text)

    async def read_line(self) -> str:
        return str(await self._ask("read_line"))

    async def wait(self, timeout: float | None = None) -> ProcessResult:
        ended: ProcessResult = _wire.read(ProcessResult, await self._ask("wait", timeout=timeout))
        return ended

    async def stop(self) -> None:
        await self._ask("stop")


class _Tasks(_Asks):
    #: Work goes on when the call that began it returned: something must hold it.
    _running: set[asyncio.Task[None]] = set()

    async def background(self, name: str, work: Callable[[], Awaitable[Any]]) -> TaskHandle:
        host = self._host
        told = await host.ask(self._capability, _wire.BEGIN, name=name)
        handle: TaskHandle = _wire.read(TaskHandle, told["handle"])
        if told["new"]:
            running = asyncio.get_running_loop().create_task(self._run(handle.id, work))
            self._running.add(running)
            running.add_done_callback(self._running.discard)
        return handle

    async def _run(self, task: str, work: Callable[[], Awaitable[Any]]) -> None:
        async def done() -> dict[str, Any]:
            _WORK.set(task)
            try:
                return {"value": plain(await work(), "what the work gave back")}
            except Exception as exc:  # noqa: BLE001 - it is what the task says
                return {"error": str(exc) or type(exc).__name__}

        loop = asyncio.get_running_loop()
        doing = loop.create_task(done())
        stopped = loop.create_task(self._host.ask(self._capability, _wire.STOPPED, task=task))
        await asyncio.wait([doing, stopped], return_when=asyncio.FIRST_COMPLETED)
        if not doing.done():  # cancelled from the server
            doing.cancel()
            await asyncio.wait([doing])
            return
        await self._host.ask(self._capability, _wire.SETTLE, task=task, **doing.result())
        await asyncio.wait([stopped])

    async def progress(self, text: str) -> None:
        if not _WORK.get():
            raise HostError(HostReason.task_unknown, "no work of host.tasks.background runs here")
        await self._host.ask(self._capability, _wire.PROGRESS, task=_WORK.get(), text=text)


_PARTS: Mapping[Capability, type[_Asks]] = {
    Capability.session: _Session,
    Capability.processes: _Processes,
    Capability.tasks: _Tasks,
}

__all__ = ["RemoteHost"]
