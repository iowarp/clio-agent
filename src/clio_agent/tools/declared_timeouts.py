"""The time limit declared for a tool, and what the model sees when it passes.

Three declarations, all optional:

- a Python tool: ``@tool(timeout=15)`` (:func:`limited` wraps the function);
- an MCP server's tools, in ``plugin.json``: ``servers.<name>.timeout_s`` for each of
  them, or ``servers.<name>.tools.<tool>.timeout_s`` for one
  (:meth:`~clio_agent.tools.mcp_executor.AsyncMCPToolExecutor.call_tool_result`);
- the tools of a server a person declares, in ``mcp.yaml``: its ``timeout``, in
  milliseconds (``MCPServerSpec.timeout_ms``).

A call that takes its own ``timeout_seconds`` argument gets that on top, and a call that
asked to wait for the end of its work (``wait_for_terminal``) has no limit. Without a
declaration nothing changes: an agent's MCP call waits until it is answered or stopped.

The model gets a failed call whose result is :func:`timed_out`: the reason
``tool_timeout``, the limit, whether the work may still be going, and whether trying
again is safe. CLIO does not try again for it.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import logging
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar, copy_context
from typing import Any

from clio_agent.tools.result_errors import ToolFailure

logger = logging.getLogger(__name__)

TOOL_TIMEOUT = "tool_timeout"
_UNSET = object()
_LOCK = threading.Lock()
#: ``(plugin id, server name) -> its row``'s limits, of every registered server set: an
#: executor knows a server by its spec, which names the plugin that declares it.
_SERVERS: dict[tuple[str, str], dict[str, Any]] = {}
#: The limit of the MCP call running in this context.
_CALL: ContextVar[tuple[str, float, asyncio.Timeout] | None] = ContextVar(
    "clio_tool_call_limit", default=None
)


def check_timeout(value: Any, where: str) -> float | None:
    """``value`` if it is a time limit in seconds (or ``None``); else ``ValueError``."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < 1e9:
        raise ValueError(f"{where} must be a number of seconds above 0, not {value!r}")
    return float(value)


def remember(mcp_servers: Mapping[str, Mapping[str, Any]]) -> None:
    """Keep the limits a server set's rows declare."""

    with _LOCK:
        for name, row in mcp_servers.items():
            tools = {
                str(tool): entry["timeout_s"]
                for tool, entry in (row.get("tools") or {}).items()
                if entry.get("timeout_s") is not None
            }
            _SERVERS[(str(row.get("plugin") or ""), str(name))] = {
                "all": row.get("timeout_s"),
                "tools": tools,
            }


def server_tool_timeout(spec: Any, server: str, tool: str) -> float | None:
    """The limit declared for ``tool`` of the server ``spec`` describes.

    A plugin's own limit comes before the ``timeout`` of the server's declaration.
    """

    from clio_agent.plugins.host_semantics import spec_plugin  # noqa: PLC0415

    plugin = spec_plugin(str(getattr(spec, "source", "") or ""))
    with _LOCK:
        declared = _SERVERS.get((plugin, server)) if plugin else None
    limit = declared["tools"].get(tool, declared["all"]) if declared else None
    if limit is None and (timeout_ms := getattr(spec, "timeout_ms", None)):
        return float(timeout_ms) / 1000
    return limit


def timed_out(tool: str, seconds: float, *, stopped: bool, retry_safe: bool) -> dict[str, Any]:
    """The result of a call that passed its limit, as the model reads it."""

    message = f"{tool} did not finish within its limit of {seconds:g} s."
    message += (
        " The call was cancelled."
        if stopped
        else " CLIO stopped waiting for it; the work itself may still be going."
    )
    message += (
        " It only reads, so calling it again is safe."
        if retry_safe
        else " It may have taken effect: check before you call it again."
    )
    logger.warning("%s tool=%s limit_s=%g stopped=%s", TOOL_TIMEOUT, tool, seconds, stopped)
    return {
        "error": TOOL_TIMEOUT,
        "tool": tool,
        "timeout_s": seconds,
        "still_running": False if stopped else "unknown",
        "retry_safe": retry_safe,
        "message": message,
    }


# --------------------------------------------------------------------------- #
# a Python tool
# --------------------------------------------------------------------------- #


def limited(
    function: Callable[..., Any], name: str, seconds: float | None, *, read_only: bool
) -> Callable[..., Any]:
    """``function``, answering with a :class:`ToolFailure` once ``seconds`` have passed.

    An ``async`` function is cancelled. Python cannot stop a plain one: it runs on a thread
    of its own, and past the limit that thread is left to finish with its result dropped.
    """

    if seconds is None:
        return function

    if inspect.iscoroutinefunction(function):

        @functools.wraps(function)
        async def awaited(*args: Any, **kwargs: Any) -> Any:
            try:
                async with asyncio.timeout(seconds) as limit:
                    return await function(*args, **kwargs)
            except TimeoutError:
                if not limit.expired():
                    raise  # the tool's own
                return ToolFailure(timed_out(name, seconds, stopped=True, retry_safe=read_only))

        return awaited

    @functools.wraps(function)
    def waited(*args: Any, **kwargs: Any) -> Any:
        outcome: dict[str, Any] = {}

        def work() -> None:
            try:
                outcome["value"] = function(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - raised again in the caller
                outcome["error"] = exc

        context = copy_context()
        thread = threading.Thread(
            target=context.run, args=(work,), name=f"clio-tool-{name}", daemon=True
        )
        thread.start()
        thread.join(seconds)
        if thread.is_alive():
            return ToolFailure(timed_out(name, seconds, stopped=False, retry_safe=read_only))
        here = copy_context()
        for variable, value in context.items():  # what the function told this call's reader
            if here.get(variable, _UNSET) is not value:
                variable.set(value)
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]

    return waited


# --------------------------------------------------------------------------- #
# an MCP server's tool
# --------------------------------------------------------------------------- #


class CallTimedOut(Exception):
    """An MCP call passed the limit declared for it."""


@asynccontextmanager
async def call_limit(tool: str, seconds: float | None) -> AsyncIterator[None]:
    """Cancel the MCP call made inside once ``seconds`` have passed.

    Raises:
        CallTimedOut: They passed.
    """

    if seconds is None:
        yield
        return
    try:
        async with asyncio.timeout(seconds) as limit:
            token = _CALL.set((tool, seconds, limit))
            try:
                yield
            finally:
                _CALL.reset(token)
    except TimeoutError as exc:
        if not limit.expired():
            raise
        raise CallTimedOut from exc


def expired_text() -> str:
    """Why the MCP call in this context is being cancelled, when its limit is why ("" else)."""

    held = _CALL.get()
    if held is None or not held[2].expired():
        return ""
    return f"{TOOL_TIMEOUT}: {held[0]} did not finish within its limit of {held[1]:g} s"


def call_result(tool: str, seconds: float, *, retry_safe: bool) -> Any:
    """:func:`timed_out` as the MCP result of the cancelled call."""

    import mcp_types  # noqa: PLC0415

    body = timed_out(tool, seconds, stopped=False, retry_safe=retry_safe)
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=json.dumps(body))], is_error=True
    )


__all__ = [
    "TOOL_TIMEOUT",
    "CallTimedOut",
    "call_limit",
    "call_result",
    "check_timeout",
    "expired_text",
    "limited",
    "remember",
    "server_tool_timeout",
    "timed_out",
]
