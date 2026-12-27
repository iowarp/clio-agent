"""``AsyncClioClient``: the same client for ``async with``, coroutines and async iterators.

It holds a :class:`~clio_agent.client.ClioClient` with the same options and runs each
call on a worker thread, so a coroutine never blocks the event loop. Streams
(``stream_flow``, ``RunSession.stream``, ``sessions.events``) are async iterators fed
from a worker thread; leaving one early stops the thread at its next event. A task that
is cancelled while it waits for ``run`` or a session's stream (Ctrl-C under
``asyncio.run`` does that) cancels the run on the server.

Example:
    >>> async with AsyncClioClient(options=ClioOptions(agent="deep-researcher")) as c:
    ...     async for event in c.stream_flow("deep-research", "What limits ...?"):
    ...         print(type(event).__name__)
"""

from __future__ import annotations

import asyncio
import functools
import threading
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from functools import partial
from typing import Any

from clio_agent.client.api import NAMESPACES
from clio_agent.client.api.schedules import Schedule
from clio_agent.client.client import ClioClient
from clio_agent.client.control import RunHandle, RunStream
from clio_agent.client.options import ClioOptions
from clio_agent.client.results import RunResult, RunTask
from clio_agent.client.run_api import RunSession
from clio_agent.client.session_api import ExportMode, StopChildren
from clio_agent.client.types import PostMessageAck

_DONE = object()


async def aiterate(
    make: Callable[[], Iterator[Any]], on_cancel: Callable[[], None] | None = None
) -> AsyncGenerator[Any]:
    """Iterate the sync iterator ``make()`` on a worker thread, as an async iterator.

    ``on_cancel`` runs (on a thread) when the task that iterates is cancelled.
    """

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Any] = asyncio.Queue()
    stop = threading.Event()

    def pump() -> None:
        iterator = make()
        try:
            for item in iterator:
                loop.call_soon_threadsafe(queue.put_nowait, (False, item))
                if stop.is_set():
                    break
        except BaseException as exc:  # noqa: BLE001 - forwards: re-raised in the consumer
            loop.call_soon_threadsafe(queue.put_nowait, (True, exc))
        finally:
            close = getattr(iterator, "close", None)
            if close is not None:
                close()
            loop.call_soon_threadsafe(queue.put_nowait, (False, _DONE))

    worker = loop.run_in_executor(None, pump)
    try:
        while True:
            failed, item = await queue.get()
            if failed:
                raise item
            if item is _DONE:
                break
            yield item
    except asyncio.CancelledError:
        if on_cancel is not None:
            await asyncio.shield(asyncio.to_thread(on_cancel))
        raise
    finally:
        stop.set()
        await worker


class _AsyncNamespace:
    """An API namespace (``sessions``, ``messages``, ...) with coroutine methods."""

    def __init__(self, namespace: Any) -> None:
        self._namespace = namespace

    async def __call__(self) -> Any:
        """The short form some namespaces have, such as ``await client.health()``."""

        return await asyncio.to_thread(self._namespace)

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._namespace, name)
        if not callable(attribute):
            return attribute
        if name == "events":

            def events(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
                def make() -> Iterator[Any]:
                    with attribute(*args, **kwargs) as stream:
                        yield from stream

                return aiterate(make)

            return events

        @functools.wraps(attribute)
        async def call(*args: Any, **kwargs: Any) -> Any:
            return await asyncio.to_thread(attribute, *args, **kwargs)

        return call


class AsyncRunStream:
    """:class:`RunStream` for async code: ``async for``, ending with the result.

    Given a function instead of a stream, it calls it (on a thread) when first iterated.
    """

    def __init__(self, stream: RunStream | Callable[[], RunStream]) -> None:
        self._sync = stream if isinstance(stream, RunStream) else None
        self._make = stream
        self._making = threading.Lock()
        self._items = aiterate(self._open, on_cancel=self._stop)

    def _open(self) -> RunStream:
        with self._making:
            if self._sync is None:
                assert not isinstance(self._make, RunStream)
                self._sync = self._make()
            return self._sync

    def _stop(self, children: StopChildren = "stop") -> None:
        self._open().cancel(keep_children=children == "keep")

    @property
    def sync(self) -> RunStream:
        """The stream it follows, which can be blocking to ask for before it began."""

        return self._open()

    @property
    def result(self) -> RunResult | None:
        """The result, once the stream has reached it."""

        return self._sync.result if self._sync is not None else None

    def __aiter__(self) -> AsyncRunStream:
        return self

    async def __anext__(self) -> Any:
        return await anext(self._items)

    async def cancel(self, *, keep_children: bool = False) -> None:
        """See :meth:`RunStream.cancel`."""

        await asyncio.to_thread(self._stop, "keep" if keep_children else "stop")

    async def aclose(self) -> None:
        """Stop following the run. The run goes on."""

        await self._items.aclose()


class AsyncRunHandle:
    """:class:`RunHandle` for async code."""

    def __init__(self, handle: RunHandle) -> None:
        self.sync = handle

    def done(self) -> bool:
        """See :meth:`RunHandle.done`."""

        return self.sync.done()

    async def cancel(self, *, keep_children: bool = False) -> None:
        """See :meth:`RunHandle.cancel`."""

        await asyncio.to_thread(partial(self.sync.cancel, keep_children=keep_children))

    async def result(self, timeout: float | None = None) -> RunResult:
        """See :meth:`RunHandle.result`. Cancelling this coroutine leaves the run going."""

        return await asyncio.to_thread(self.sync.result, timeout)


class AsyncRunSession:
    """:class:`RunSession` for async code: the same methods, as coroutines."""

    def __init__(self, session: RunSession) -> None:
        self.sync = session
        self.id = session.id

    async def __aenter__(self) -> AsyncRunSession:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def run(self, prompt: str, **kwargs: Any) -> RunResult:
        """See :meth:`RunSession.run`. Cancelling this coroutine cancels the run."""

        return await _finish(self.sync.stream(prompt, **kwargs))

    def stream(self, prompt: str, **kwargs: Any) -> AsyncRunStream:
        """See :meth:`RunSession.stream`."""

        return AsyncRunStream(self.sync.stream(prompt, **kwargs))

    async def start(self, prompt: str, **kwargs: Any) -> AsyncRunHandle:
        """See :meth:`RunSession.start`."""

        return AsyncRunHandle(self.sync.start(prompt, **kwargs))

    async def cancel(self, *, keep_children: bool = False) -> None:
        """See :meth:`RunSession.cancel`."""

        await asyncio.to_thread(partial(self.sync.cancel, keep_children=keep_children))

    async def steer(self, text: str) -> PostMessageAck:
        """See :meth:`RunSession.steer`."""

        return await asyncio.to_thread(self.sync.steer, text)

    async def rewind(self, to: str) -> None:
        """See :meth:`RunSession.rewind`."""

        await asyncio.to_thread(self.sync.rewind, to)

    async def retry(self, *, timeout: float | None = None) -> RunResult:
        """See :meth:`RunSession.retry`. Cancelling this coroutine cancels the run."""

        return await _finish(self.sync.retrying(timeout=timeout))

    async def fork(self, title: str | None = None) -> AsyncRunSession:
        """See :meth:`RunSession.fork`."""

        return type(self)(await asyncio.to_thread(self.sync.fork, title))

    async def export(self, mode: ExportMode = "full") -> bytes:
        """See :meth:`RunSession.export`."""

        return await asyncio.to_thread(self.sync.export, mode)

    async def compact(self) -> dict[str, Any]:
        """See :meth:`RunSession.compact`."""

        return await asyncio.to_thread(self.sync.compact)

    async def tasks(self) -> list[RunTask]:
        """See :attr:`RunSession.tasks`."""

        return await asyncio.to_thread(lambda: self.sync.tasks)

    async def schedule(self, prompt: str, **kwargs: Any) -> Schedule:
        """See :meth:`RunSession.schedule`."""

        return await asyncio.to_thread(functools.partial(self.sync.schedule, prompt, **kwargs))

    async def close(self) -> None:
        """See :meth:`RunSession.close`."""

        await asyncio.to_thread(self.sync.close)


async def _finish(stream: RunStream) -> RunResult:
    """Wait for ``stream``'s result; cancelling the wait cancels the run on the server."""

    try:
        return await asyncio.to_thread(stream.finish)
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(stream.cancel))
        raise


class AsyncClioClient:
    """The async twin of :class:`ClioClient`: same options, same methods."""

    def __init__(self, options: ClioOptions | None = None, **kwargs: Any) -> None:
        self.sync = ClioClient(options, **kwargs)
        self.options = self.sync.options
        for name in (*NAMESPACES, "permissions", "documents"):
            setattr(self, name, _AsyncNamespace(getattr(self.sync, name)))

    async def __aenter__(self) -> AsyncClioClient:
        await self.open()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def open(self) -> AsyncClioClient:
        await asyncio.to_thread(self.sync.open)
        return self

    async def close(self) -> None:
        await asyncio.to_thread(self.sync.close)

    async def run(self, prompt: str, **kwargs: Any) -> RunResult:
        """See :meth:`ClioClient.run`."""
        kwargs.setdefault("title", prompt)
        own = {key: kwargs.pop(key) for key in ("files", "images", "timeout") if key in kwargs}
        return await (await self.session(**kwargs)).run(prompt, **own)

    async def run_flow(self, flow_id: str, input: str, **kwargs: Any) -> RunResult:  # noqa: A002
        """See :meth:`ClioClient.run_flow`."""
        return await asyncio.to_thread(
            functools.partial(self.sync.run_flow, flow_id, input, **kwargs)
        )

    def stream_flow(self, flow_id: str, input: str, **kwargs: Any) -> AsyncIterator[Any]:  # noqa: A002
        """See :meth:`ClioClient.stream_flow`."""
        return aiterate(lambda: self.sync.stream_flow(flow_id, input, **kwargs))

    async def run_workflow(self, workflow: Any, task: str, **kwargs: Any) -> RunResult:
        """See :meth:`ClioClient.run_workflow`."""
        return await asyncio.to_thread(
            functools.partial(self.sync.run_workflow, workflow, task, **kwargs)
        )

    def stream_workflow(self, workflow: Any, task: str, **kwargs: Any) -> AsyncIterator[Any]:
        """See :meth:`ClioClient.stream_workflow`."""
        return aiterate(lambda: self.sync.stream_workflow(workflow, task, **kwargs))

    async def session(self, **kwargs: Any) -> AsyncRunSession:
        """See :meth:`ClioClient.session`."""
        return AsyncRunSession(
            await asyncio.to_thread(functools.partial(self.sync.session, **kwargs))
        )

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self.sync, name)
        if not callable(attribute):
            return attribute

        @functools.wraps(attribute)
        async def call(*args: Any, **kwargs: Any) -> Any:
            return await asyncio.to_thread(attribute, *args, **kwargs)

        return call


__all__ = ["AsyncClioClient", "AsyncRunHandle", "AsyncRunSession", "AsyncRunStream", "aiterate"]
