"""``host.tools``: the tools of the conversation, called the way the agent's calls are.

A call goes through the path of a script's tool calls (:mod:`clio_agent.gact.code_mode.dispatch`):
the same behaviors, rules, permission questions and record. Only the calling plugin's own
behaviors are left out, so it cannot wait on itself.
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
from collections.abc import Callable, Mapping
from typing import Any

from clio.hooks.words import CallOrigin
from clio.host import CallRecord, CallStatus, HostError, HostReason, ToolInfo
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._call_results import RecordedCalls, read_only_calls
from clio_agent.plugin_host._caller import CALLING_PLUGIN, called_by
from clio_agent.plugin_host._scope import HostScope, on_app_loop
from clio_agent.plugin_host.tasks import forget_when_done


class HostTools:
    """:class:`clio.host.Tools` over the tools of the agent that runs."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> CallRecord:
        """:meth:`clio.host.Tools.call`."""

        self._scope.require_conversation()
        tools = self._tools()
        if name not in tools:
            raise HostError(HostReason.tool_unknown, f"the conversation has no tool {name!r}")
        given = dict(arguments or {})
        ok, value, error, call = await self._run(name, given, tools)
        if not ok:
            kind, _, said = error.partition(": ")
            if kind == PermissionError.__name__:
                raise HostError(HostReason.tool_refused, said)
            raise HostError(HostReason.tool_failed, f"{name}: {error}")
        found = await run_off_loop(self._recorded, name, given, value, call)
        if found.task and found.status is CallStatus.running:
            waiter = await self._scope.history.io.run(self._scope.waiter)

            async def follow() -> None:
                forget_when_done(self._scope.app, self._scope.session_id, waiter, found.task)

            await on_app_loop(self._scope.app, follow)
        return found

    async def listed(self) -> tuple[ToolInfo, ...]:
        """:meth:`clio.host.Tools.listed`."""

        self._scope.require_conversation()
        tools = self._tools()

        def read() -> tuple[ToolInfo, ...]:
            from clio_agent.gact.agents.deferred_tools import _schema  # noqa: PLC0415
            from clio_agent.gact.runtime.tool_permission_layers import _pinned  # noqa: PLC0415
            from clio_agent.gact.tool_settings_page import _native_tool_facts  # noqa: PLC0415

            reads_only = read_only_calls(self._scope.app)
            resolution = _pinned(self._scope.app, self._scope.session_id)
            owners = {
                str(row.get("name")): str(row.get("plugin") or "")
                for row in getattr(resolution, "tools", None) or ()
            }
            facts = _native_tool_facts()
            found = []
            for name, tool in tools.items():
                description, parameters = _schema(tool)
                found.append(
                    ToolInfo(
                        name=name,
                        title=str((facts.get(name) or {}).get("title") or ""),
                        description=str(description or ""),
                        parameters=dict(parameters or {}),
                        read_only=reads_only(name, None),
                        plugin=owners.get(name, ""),
                    )
                )
            return tuple(found)

        return await run_off_loop(read)

    async def original(self, arguments: Mapping[str, Any]) -> Any:
        """:meth:`clio.host.Tools.original`."""

        original = self._scope.original
        if original is None:
            raise HostError(HostReason.tool_unknown, "this tool replaces none")
        # The call of the tool that stands in for it was judged already: it is one call.
        try:
            with called_by(self._scope.plugin):
                if inspect.iscoroutinefunction(getattr(original, "func", None)):
                    return await original.acall(**dict(arguments))
                return await run_off_loop(lambda: original(**dict(arguments)))
        except PermissionError as exc:
            raise HostError(HostReason.tool_refused, str(exc)) from exc
        except Exception as exc:
            raise HostError(HostReason.tool_failed, f"{type(exc).__name__}: {exc}") from exc

    def _tools(self) -> Mapping[str, Any]:
        if self._scope.tools is None:
            raise HostError(
                HostReason.tool_unknown,
                "no turn runs here: the conversation's tools are there while the agent works",
            )
        return self._scope.tools

    async def _run(
        self, name: str, arguments: dict[str, Any], tools: Mapping[str, Any]
    ) -> tuple[bool, Any, str, str]:
        """``(ok, value, error, id of the call)``."""

        from clio_agent.gact.artifacts.observer_bridge import MODEL_CALL_SLOT  # noqa: PLC0415
        from clio_agent.gact.code_mode.dispatch import Dispatcher  # noqa: PLC0415
        from clio_agent.gact.tool_call_nesting import PARENT_CALL_ID  # noqa: PLC0415

        context = contextvars.copy_context()
        context.run(CALLING_PLUGIN.set, self._scope.plugin)
        if self._scope.call:
            context.run(PARENT_CALL_ID.set, self._scope.call.rpartition("/")[2])
        carried: list[Any] = []
        dispatcher = Dispatcher(tools, context, _no_search, collected=carried)
        try:
            ok, value, error = await _joined(
                lambda: context.run(dispatcher._run, name, arguments), dispatcher.stopped.set
            )
        finally:
            dispatcher.close()
        if notices := {notice for reply in carried for notice in reply.notification_ids}:
            await self._scope.history.io.run(self._withdraw, notices)
        slot = context.run(MODEL_CALL_SLOT.get) or {}
        return ok, value, error, str(slot.get("call_id") or "")

    def _withdraw(self, notices: set[str]) -> None:
        """Take back the notices of what the plugin's call ended: it has the result, and the
        agent did not make the call."""

        history, sid = self._scope.history, self._scope.session_id
        with history.serialized():
            for item in history.pending_mail(sid):
                if item.id in notices:
                    history.withdraw_mail(sid, item.id)

    def _recorded(
        self, name: str, arguments: Mapping[str, Any], value: Any, call: str
    ) -> CallRecord:
        calls = RecordedCalls(self._scope.app, self._scope.session_id)
        if call in calls.calls:
            return calls.record(call, reads_only=read_only_calls(self._scope.app))
        # No transcript is open for it, as for a tool CLIO runs without a turn's record.
        return CallRecord(
            ref=self._scope.call_reference(call) if call else "",
            tool=name,
            arguments=dict(arguments),
            original=dict(arguments),
            result=value,
            status=CallStatus.completed,
            conversation=self._scope.session_id,
            origin=CallOrigin.plugin,
        )


def _no_search(query: str, limit: int) -> Any:
    raise ValueError("a plugin names the tool it calls")


async def _joined[T](work: Callable[[], T], stop: Callable[[], None]) -> T:
    """Run ``work`` on a thread. A stopped caller stops it and waits for it to end."""

    running = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        stop()
        await asyncio.wait([running])
        raise


__all__ = ["HostTools"]
