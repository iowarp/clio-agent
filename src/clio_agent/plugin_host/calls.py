"""``host.calls``: the tool calls of the conversation and of those below it, read-only."""

from __future__ import annotations

from typing import Any

from clio.host import CallRecord, ViewRows
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._call_results import (
    RecordedCalls,
    field_of,
    locate,
    open_parts,
    read_only_calls,
)
from clio_agent.plugin_host._scope import HostScope


class HostCallsRead:
    """:class:`clio.host.Calls` over the transcripts."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def resolve(self, ref: str) -> CallRecord:
        """:meth:`clio.host.Calls.resolve`."""

        def read() -> CallRecord:
            calls, name = locate(self._scope, ref)
            return calls.record(name, reads_only=read_only_calls(self._scope.app))

        return await run_off_loop(read)

    async def field(self, ref: str, path: str) -> Any:
        """:meth:`clio.host.Calls.field`."""

        return await run_off_loop(lambda: field_of(*locate(self._scope, ref), path))

    async def turn_calls(self) -> tuple[CallRecord, ...]:
        """:meth:`clio.host.Calls.turn_calls`."""

        def read() -> tuple[CallRecord, ...]:
            own = self._scope.require_conversation()
            names = {str(p.call_id) for p in open_parts(self._scope.app, own) if p.call_id}
            if not names:  # no turn runs: the calls of the last one
                rows = self._scope.state.messages.get(own, [])
                turn = next((row.turn_id for row in reversed(rows) if row.turn_id), "")
                names = {
                    str(part.call_id)
                    for row in rows
                    if row.turn_id == turn
                    for part in row.parts
                    if part.call_id
                }
            return self._records(own, names=names)

        return await run_off_loop(read)

    async def query(
        self, *, since: str = "", tool: str = "", conversation: str = ""
    ) -> tuple[CallRecord, ...]:
        """:meth:`clio.host.Calls.query`."""

        return await run_off_loop(
            lambda: self._records(self._scope.reach(conversation), since=since, tool=tool)
        )

    async def view_rows(self, view: str, *, conversation: str = "") -> tuple[ViewRows, ...]:
        """:meth:`clio.host.Calls.view_rows`."""

        return await run_off_loop(
            lambda: RecordedCalls(self._scope.app, self._scope.reach(conversation)).view_rows(view)
        )

    def _records(
        self, conversation: str, *, since: str = "", tool: str = "", names: set[str] | None = None
    ) -> tuple[CallRecord, ...]:
        calls = RecordedCalls(self._scope.app, conversation)
        reads_only = read_only_calls(self._scope.app)
        return tuple(
            calls.record(name, reads_only=reads_only)
            for name, part in calls.calls.items()
            if (names is None or name in names)
            and (not tool or part.tool_name == tool)
            and (not since or str((part.metadata or {}).get("started_at") or "") >= since)
        )


__all__ = ["HostCallsRead"]
