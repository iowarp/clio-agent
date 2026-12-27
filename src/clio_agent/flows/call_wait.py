"""Propagate a flow's first cancellation immediately, then join the owned call."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import anyio


def cancel_pending(tasks: Sequence[asyncio.Task[Any]], msg: object = None) -> None:
    """Do not interrupt cleanup already started by the owner or a failed gather."""
    for task in tasks:
        if not task.done() and not task.cancelling():
            task.cancel(msg)


async def join_retirement(*tasks: asyncio.Future[Any]) -> None:
    """Join cleanup without sending it the owner's direct or repeated scope cancellation."""
    pending = {task for task in tasks if not task.done()}
    with anyio.CancelScope(shield=True):
        while pending:
            try:
                _, pending = await asyncio.wait(pending)
            except asyncio.CancelledError:
                continue


class CallWaiter[T](asyncio.Future[None]):
    """One cancellation signal per execution, even when a FlowCall is reused."""

    def __init__(
        self,
        call: asyncio.Future[T],
        *,
        members: Sequence[asyncio.Task[Any]] = (),
        tools: Sequence[asyncio.Task[Any]] = (),
    ) -> None:
        super().__init__()
        self.call = call
        self.members = members
        self.tools = tools
        self.retiring: tuple[asyncio.Task[Any], ...] = ()
        self.forwarded: bool | None = None
        if call.done():
            self._wake(call)
        else:
            call.add_done_callback(self._wake)

    def _wake(self, call: asyncio.Future[T]) -> None:
        if self.done():
            return
        if self.members and not call.cancelled():
            # AnyIO skips an already-woken owner. A pause retires local waiters
            # without cancelling durable peers. On infrastructure failure only
            # tools stop here; peer dispatches go through the invocation fence.
            error = call.exception()
            if isinstance(error, asyncio.CancelledError):
                self._request_stop(None)
            elif isinstance(error, Exception):
                cancel_pending(self.tools)
        self.set_result(None)

    def cancel(self, msg: object = None) -> bool:
        # Waiting for the owner to resume before forwarding lets a runnable
        # tool execute (and journal an effect) after the caller cancelled it.
        return self._request_stop(msg) and super().cancel(msg)

    def _request_stop(self, msg: object) -> bool:
        if self.forwarded is None:
            self.retiring = tuple(member for member in self.members if not member.done())
            self.forwarded = self.call.cancel(msg)
            if not self.forwarded:
                # gather can have failed and even woken this waiter before the
                # owner resumes. Neither future's done state retires its siblings.
                cancel_pending(self.retiring, msg)
        return self.forwarded

    async def wait(self) -> T:
        """Preserve the original task's cleanup failure or suppressed cancellation."""
        try:
            if not self.call.done():
                await self
            return self.call.result()
        except asyncio.CancelledError:
            await join_retirement(self.call, *self.retiring)
            if self.call.cancelled():
                raise
            error = self.call.exception()
            if isinstance(error, asyncio.CancelledError) or (not self.forwarded and error is None):
                raise
        return self.call.result()
