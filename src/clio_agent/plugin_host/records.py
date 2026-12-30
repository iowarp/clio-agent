"""``host.records``: the plugin's own records (:mod:`._record_store` has where they are)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from clio.host import (
    NewRecord,
    Record,
    RecordGroup,
    RecordLink,
    RecordPage,
    RecordScope,
)
from clio_agent.gact.off_loop import join_off_loop, run_off_loop
from clio_agent.plugin_host._record_store import StoredRecords
from clio_agent.plugin_host._scope import HostScope


class HostRecords:
    """:class:`clio.host.Records` over the event logs."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope
        #: Writes share one book: a record's default key is its place in the call.
        self._writer = StoredRecords(scope)

    def _book(self) -> StoredRecords:
        return StoredRecords(self._scope)

    async def append(
        self,
        kind: str,
        body: Mapping[str, Any],
        *,
        links: Sequence[RecordLink] = (),
        group: str = "",
        key: str = "",
        revision: str = "",
    ) -> Record:
        """:meth:`clio.host.Records.append`."""

        new = NewRecord(kind, body, tuple(links), group, key)
        return (await self.append_all([new], revision=revision))[0]

    async def append_all(
        self, records: Sequence[NewRecord], *, revision: str = ""
    ) -> tuple[Record, ...]:
        """:meth:`clio.host.Records.append_all`."""

        # Joined: a stopped caller learns of its stop once the write has landed or not begun.
        return await join_off_loop(self._writer.append_all, records, revision=revision)

    async def query(
        self,
        kind: str | Sequence[str] = (),
        *,
        scope: RecordScope = RecordScope.conversation,
        group: str = "",
        conversation: str = "",
        where: Mapping[str, Any] | None = None,
        links_to: str = "",
        after: str = "",
        limit: int = 0,
        undone: bool = False,
    ) -> RecordPage:
        """:meth:`clio.host.Records.query`."""

        return await run_off_loop(
            self._book().query,
            kind,
            scope=scope,
            group=group,
            conversation=conversation,
            where=where,
            links_to=links_to,
            after=after,
            limit=limit,
            undone=undone,
        )

    async def tail(
        self,
        kind: str | Sequence[str] = (),
        *,
        scope: RecordScope = RecordScope.conversation,
        group: str = "",
        limit: int = 1,
    ) -> tuple[Record, ...]:
        """:meth:`clio.host.Records.tail`."""

        return await run_off_loop(self._book().tail, kind, scope=scope, group=group, limit=limit)

    async def get(self, id: str) -> Record:  # noqa: A002
        """:meth:`clio.host.Records.get`."""

        return await run_off_loop(self._book().get, id)

    async def groups(
        self,
        kind: str = "",
        *,
        scope: RecordScope = RecordScope.workspace,
        conversation: str = "",
    ) -> tuple[RecordGroup, ...]:
        """:meth:`clio.host.Records.groups`."""

        return await run_off_loop(
            self._book().groups, kind, scope=scope, conversation=conversation
        )


__all__ = ["HostRecords"]
