"""Propagate a flow's first cancellation immediately, then join the owned call."""

from __future__ import annotations

import asyncio

import anyio


class CallWaiter[T](asyncio.Future[None]):
    """One cancellation signal per execution, even when a FlowCall is reused."""

    def __init__(self, call: asyncio.Future[T]) -> None:
        super().__init__()
        self.call = call
        self.forwarded: bool | None = None
        call.add_done_callback(self._wake)

    def _wake(self, _: asyncio.Future[T]) -> None:
        if not self.done():
            self.set_result(None)

    def cancel(self, msg: object = None) -> bool:
        # Waiting for the owner to resume before forwarding lets a runnable
        # tool execute (and journal an effect) after the caller cancelled it.
        if self.forwarded is None:
            self.forwarded = self.call.cancel(msg)
        return self.forwarded and super().cancel(msg)

    async def wait(self) -> T:
        """Preserve the original task's cleanup failure or suppressed cancellation."""
        if self.call.done():
            return self.call.result()
        try:
            await self
        except asyncio.CancelledError:
            # The scope owns the flow, not the task doing the cleanup. Stop
            # level cancellation from spinning until that task actually retires.
            with anyio.CancelScope(shield=True):
                while not self.call.done():
                    try:
                        await asyncio.wait({self.call})
                    except asyncio.CancelledError:
                        continue
            if self.call.cancelled() or (not self.forwarded and self.call.exception() is None):
                raise
        return self.call.result()
