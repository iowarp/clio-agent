"""The script's side of its own tools and hooks: :class:`ScriptHost` answers the calls.

A ``@tool`` or ``@hook`` function stays in the script. For as long as the script holds a
session, a host watches it for calls (``POST .../script-calls/watch``, a long poll that also
tells the server that the script is there), runs each function and posts what it returned
(:mod:`clio_agent.gact.script_calls` has the server's side). A session of an agent without
functions has no host.

- Calls run at the same time, each on a thread of its own. An ``async`` function runs on
  the event loop that started the run (``arun``, ``astream``, ``asession``), so that it can
  use connections that belong to it; from other code, on a loop the host keeps.
- An exception is the call's failure, and its text is what the agent reads. A tool's
  ``timeout`` cancels an ``async`` function; a plain one is left to finish unheard.
- When the server no longer waits for a call (its run was stopped), an ``async`` function
  is cancelled.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import CancelledError as CancelledCall
from concurrent.futures import Future
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

import httpx

from clio_agent.client.errors import ClioAPIError, ClioSDKError

if TYPE_CHECKING:
    from clio.hooks import HookSpec
    from clio.tools import ToolSpec
    from clio_agent.client.client import ClioClient

logger = logging.getLogger("clio_agent.client")

#: How long the server holds a watch that has nothing to say.
_WATCH_S = 20.0
#: Pause before another attempt when the server cannot be reached.
_RETRY_S = 0.5
#: How long closing waits for the watch to end.
_CLOSE_S = 5.0

#: The event loop of the async code that starts a run, for its ``async`` functions.
CALLING_LOOP: ContextVar[asyncio.AbstractEventLoop | None] = ContextVar(
    "clio_calling_loop", default=None
)


def from_this_loop[**P, T](function: Callable[P, T]) -> Callable[P, T]:
    """``function``, to be called on another thread for the event loop running here."""

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return function

    def call(*args: P.args, **kwargs: P.kwargs) -> T:
        token = CALLING_LOOP.set(loop)
        try:
            return function(*args, **kwargs)
        finally:
            CALLING_LOOP.reset(token)

    return call


class ScriptHost:
    """Answers the calls to one session's script functions until :meth:`close`.

    The session's functions are answered from the moment this returns.
    """

    def __init__(
        self,
        client: ClioClient,
        session_id: str,
        *,
        tools: Mapping[str, ToolSpec],
        hooks: Mapping[str, HookSpec],
    ) -> None:
        self.id = f"host_{uuid.uuid4().hex[:16]}"
        self._client = client
        self._path = f"/v1/sessions/{session_id}/script-calls"
        self._session_id = session_id
        self._tools = tools
        #: By the id the server gives them, ``<agent>.<hook>``.
        self._hooks = hooks
        self._calling_loop = CALLING_LOOP.get()
        self._own_loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        #: Calls being run, with the ``async`` function each waits for, if any.
        self._running: dict[str, Future[Any] | None] = {}
        self._closed = threading.Event()
        self._watch(attach=True, wait_s=0)
        client._before_close.append(self.close)
        self._thread = threading.Thread(target=self._follow, name="clio-script-host", daemon=True)
        self._thread.start()

    def close(self) -> None:
        """Stop answering. A later call fails with ``script_tools_offline``."""

        if self._closed.is_set():
            return
        self._closed.set()
        if self.close in self._client._before_close:
            self._client._before_close.remove(self.close)
        try:
            self._client._request("DELETE", f"{self._path}/hosts/{self.id}")  # ends the watch
        except (ClioSDKError, httpx.HTTPError, RuntimeError) as exc:
            # The session was deleted, or the server is gone: it knows, or soon does.
            logger.debug("session %s was not told that its script left: %s", self._session_id, exc)
        if self._thread is not threading.current_thread():
            self._thread.join(_CLOSE_S)
        if self._own_loop is not None:
            self._own_loop.call_soon_threadsafe(self._own_loop.stop)

    # -- watching ----------------------------------------------------------- #

    def _watch(self, *, attach: bool = False, wait_s: float = _WATCH_S) -> dict[str, Any]:
        with self._lock:
            holding = list(self._running)
        body = {"host": self.id, "attach": attach, "holding": holding, "wait_s": wait_s}
        return dict(
            self._client._request(
                "POST", f"{self._path}/watch", json=body, timeout=wait_s + 30
            ).json()
        )

    def _follow(self) -> None:
        failing = False
        while not (self._closed.is_set() or self._client.closed):
            try:
                found = self._watch()
                failing = False
            except ClioAPIError as exc:
                if self._closed.is_set():
                    return
                if exc.error in ("script_host_replaced", "not_found"):
                    logger.warning(
                        "this script no longer answers for its tools and hooks in session %s: %s "
                        "reason=%s",
                        self._session_id,
                        exc,
                        exc.error,
                    )
                    return
                failing = self._pause(exc, failing)
                continue
            except (ClioSDKError, httpx.HTTPError, RuntimeError) as exc:
                if self._closed.is_set() or self._client.closed:
                    return
                failing = self._pause(exc, failing)
                continue
            if self._closed.is_set():
                return
            for call in found["calls"]:
                self._start(call)
            for call_id in found["withdrawn"]:
                self._withdraw(call_id)

    def _pause(self, exc: Exception, failing: bool) -> bool:
        if not failing:
            logger.warning(
                "the calls to this script's tools and hooks in session %s could not be read, and "
                "are asked for again: %s reason=script_calls_unread",
                self._session_id,
                exc,
            )
        self._closed.wait(_RETRY_S)
        return True

    # -- answering ----------------------------------------------------------- #

    def _start(self, call: dict[str, Any]) -> None:
        with self._lock:
            if call["id"] in self._running:
                return
            self._running[call["id"]] = None
        threading.Thread(
            target=self._answer, args=(call,), name=f"clio-script-{call['name']}", daemon=True
        ).start()

    def _withdraw(self, call_id: str) -> None:
        """Nobody waits for the call: stop what can be stopped, and forget it."""

        with self._lock:
            future = self._running.pop(call_id, None)
        if future is not None:
            future.cancel()

    def _answer(self, call: dict[str, Any]) -> None:
        body = self._outcome(call)
        try:
            self._client._request("POST", f"{self._path}/{call['id']}/answer", json=body)
        except (ClioSDKError, httpx.HTTPError, RuntimeError) as exc:
            resolved = isinstance(exc, ClioAPIError) and exc.error == "script_call_resolved"
            if not resolved and not self._closed.is_set():
                logger.warning(
                    "what %s returned did not reach the server: %s reason=script_answer_undelivered",
                    call["name"],
                    exc,
                )
        finally:
            with self._lock:
                self._running.pop(call["id"], None)

    def _outcome(self, call: dict[str, Any]) -> dict[str, Any]:
        """The body that answers ``call``: the function's value, or why there is none."""

        from pydantic import ValidationError  # noqa: PLC0415 - loaded with the first call

        from clio.tool_schema import arguments  # noqa: PLC0415
        from clio_agent.tools.declared_timeouts import limited  # noqa: PLC0415
        from clio_agent.tools.result_errors import ToolFailure  # noqa: PLC0415

        name = str(call["name"])
        given: dict[str, Any]
        try:
            if call["kind"] == "hook":
                if name not in self._hooks:
                    return _unknown("hook", name)
                return self._hook_actions(call)
            else:
                tool = self._tools.get(name)
                if tool is None:
                    return _unknown("tool", name)
                try:
                    given = arguments(tool.function, call["arguments"])
                except ValidationError as exc:
                    return _error("invalid", "", _argument_errors(exc))
                function = limited(
                    tool.function, name, tool.timeout, read_only=bool(tool.read_only)
                )
                value = self._run(call["id"], function, (), given)
                if isinstance(value, ToolFailure):  # it passed its time limit
                    return _error("timeout", "", "", stopped=value["still_running"] is False)
        except (CancelledCall, asyncio.CancelledError):  # withdrawn, or its loop stopped
            return _error("raised", "CancelledError", "the call was stopped")
        except PermissionError as exc:
            reason = "denied" if call["kind"] == "hook" else "raised"
            return _error(reason, type(exc).__name__, str(exc))
        except Exception as exc:  # noqa: BLE001 - the agent reads it
            logger.warning("the script's %s %s failed", call["kind"], name, exc_info=exc)
            return _error("raised", type(exc).__name__, str(exc))
        return _value(name, value)

    def _hook_actions(self, call: dict[str, Any]) -> dict[str, Any]:
        """What the hook decided, as the actions a plugin's own process would send."""

        from clio_agent.hooks._actions import (  # noqa: PLC0415 - loaded with the first call
            NotAnAction,
            actions_to_json,
            read_returned,
        )
        from clio_agent.hooks._events import event_from_json  # noqa: PLC0415

        event = event_from_json(call["event"])
        returned = self._run(call["id"], self._hooks[call["name"]].function, (event,), {})
        try:
            return {"result": actions_to_json(event, read_returned(event, returned))}
        except (NotAnAction, ValueError) as exc:
            return _error("not_data", type(exc).__name__, str(exc))

    def _run(
        self, call_id: str, function: Callable[..., Any], args: tuple[Any, ...], kwargs: Any
    ) -> Any:
        if not inspect.iscoroutinefunction(function):
            return function(*args, **kwargs)
        future = asyncio.run_coroutine_threadsafe(function(*args, **kwargs), self._loop())
        with self._lock:
            if call_id in self._running:
                self._running[call_id] = future
            else:  # withdrawn before it started
                future.cancel()
        return future.result()

    def _loop(self) -> asyncio.AbstractEventLoop:
        if self._calling_loop is not None and self._calling_loop.is_running():
            return self._calling_loop
        with self._lock:
            if self._own_loop is None:
                self._own_loop = asyncio.new_event_loop()
                threading.Thread(
                    target=_run_loop, args=(self._own_loop,), name="clio-script-loop", daemon=True
                ).start()
            return self._own_loop


def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
    try:
        loop.run_forever()
    finally:
        loop.close()


def _value(name: str, value: Any) -> dict[str, Any]:
    """``value`` as plain data: text, numbers, lists, dicts, and what pydantic can turn
    into them (models, dataclasses, dates, paths)."""

    from pydantic_core import PydanticSerializationError, to_jsonable_python  # noqa: PLC0415

    try:
        return {"result": to_jsonable_python(value, inf_nan_mode="strings")}
    except (PydanticSerializationError, ValueError) as exc:  # a cycle is a ValueError
        text = f"{name} returned a {type(value).__name__}, which is not plain data: {exc}"
        return _error("raised", "TypeError", text)


def _error(reason: str, kind: str, message: str, **more: Any) -> dict[str, Any]:
    return {"error": {"reason": reason, "type": kind, "message": message, **more}}


def _unknown(kind: str, name: str) -> dict[str, Any]:
    return _error(
        "unknown", "", f"the script that runs this agent now has no {kind} {name!r} any more"
    )


def _argument_errors(exc: Any) -> str:
    """What is wrong with a call's arguments, one line each, for the agent."""

    rows = [
        f"{'.'.join(str(part) for part in row['loc'])}: {row['msg']}"
        for row in exc.errors(include_url=False, include_input=False, include_context=False)
    ]
    return "the arguments do not fit: " + "; ".join(rows)


__all__ = ["ScriptHost", "from_this_loop"]
