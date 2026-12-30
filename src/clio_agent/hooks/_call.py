"""Calling a hook's function in this process, with a time limit and an end on Stop.

A thread cannot be ended from outside. So a function that has a limit, or whose turn can be
stopped, runs on a thread of its own and is no longer waited for once either is reached; an
``async`` one is cancelled as well. A plain function nobody can stop runs where it was called.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import threading
import time
from collections.abc import Callable
from typing import Any

from clio.hooks.events import HookEvent
from clio.host import PluginHost, host_parameter
from clio_agent.hooks._chain import HookFailed, HookStopped
from clio_agent.hooks._outcome import HookFailure

#: How often a waiting call looks whether its turn was stopped.
_POLL_S = 0.05
#: How long a cancelled ``async`` function gets to end.
_END_S = 1.0


def call_function(
    function: Callable[..., Any],
    event: HookEvent,
    *,
    timeout: float | None = None,
    cancel: threading.Event | None = None,
    host: PluginHost | None = None,
) -> Any:
    """What ``function`` returns for ``event``.

    Raises:
        HookFailed: It passed ``timeout``, or asks for a host and there is none.
        HookStopped: ``cancel`` was set first.
        Exception: What the function raised.
    """

    given = with_host(function, host)
    is_async = inspect.iscoroutinefunction(function)
    if timeout is None and cancel is None and not is_async:
        return given(event)
    return _Thread(given, event, is_async=is_async).wait(timeout, cancel)


def with_host(function: Callable[..., Any], host: PluginHost | None) -> Callable[..., Any]:
    """``function`` as a function of the event alone.

    Raises:
        HookFailed: It has a parameter for a host and ``host`` is ``None``.
    """

    name = host_parameter(function)
    if not name:
        return function
    if host is None:
        raise HookFailed(
            HookFailure.hook_host_unavailable,
            "it asks for a PluginHost, and hooks do not get one here",
        )
    return lambda event: function(event, **{name: host})


class _Thread:
    """One call on a thread of its own."""

    def __init__(self, function: Callable[..., Any], event: HookEvent, *, is_async: bool) -> None:
        self._function, self._event, self._is_async = function, event, is_async
        self._value: Any = None
        self._raised: BaseException | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[Any] | None = None
        run = contextvars.copy_context().run
        self._thread = threading.Thread(
            target=run, args=(self._run,), name="clio-hook", daemon=True
        )

    def wait(self, timeout: float | None, cancel: threading.Event | None) -> Any:
        self._thread.start()
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._thread.is_alive():
            if cancel is not None and cancel.is_set():
                raise HookStopped(running=not self._end())
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                self._end()
                raise HookFailed(
                    HookFailure.hook_timed_out, f"it took longer than its {timeout:g} seconds"
                )
            polls = _POLL_S if cancel is not None else None
            self._thread.join(min((x for x in (left, polls) if x is not None), default=None))
        if self._raised is None:
            return self._value
        if isinstance(self._raised, Exception):
            raise self._raised
        # SystemExit and its like would end the server's own thread.
        raise HookFailed(
            HookFailure.hook_raised, f"it raised {type(self._raised).__name__}: {self._raised}"
        )

    def _run(self) -> None:
        try:
            if self._is_async:
                self._value = asyncio.run(self._async())
            else:
                self._value = self._function(self._event)
        except BaseException as exc:  # noqa: BLE001 - raised again where it is waited for
            self._raised = exc

    async def _async(self) -> Any:
        self._loop, self._task = asyncio.get_running_loop(), asyncio.current_task()
        return await self._function(self._event)

    def _end(self) -> bool:
        """End what can be ended; whether the function is over."""

        loop, task = self._loop, self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:  # its loop closed just now
                pass
            self._thread.join(_END_S)
        return not self._thread.is_alive()


__all__ = ["call_function", "with_host"]
