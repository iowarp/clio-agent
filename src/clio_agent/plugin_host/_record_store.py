"""Where the records of plugins are: events in the log of the conversation that wrote them.

A record is a ``plugin.record`` semantic event, written through :class:`TaskHistory`, the one
writer of the task layer, so it is confirmed like a task observation and goes where the
conversation goes (its export, its deletion). Two derived ``task_lookup`` rows say where to
look, written before the event they describe, so a crash leaves at most a hint that the next
read finds empty:

* ``rec.s.<plugin, conversation>``: the groups a conversation holds records of (``""`` for
  records in none),
* ``rec.g.<plugin, group>``: the conversations that hold records of a group.

What the Science log wrote before it was a plugin on this API is read as its records
(:mod:`._science_records`). Nothing on disk is rewritten.
"""

from __future__ import annotations

import threading
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from functools import cached_property
from typing import Any

from clio._host_records import ARTIFACT_PREFIX, CALL_PREFIX, KeptRecord, RecordBook
from clio.host import HostError, HostReason, Record, RecordLink
from clio_agent.plugin_host import _science_records
from clio_agent.plugin_host._scope import HostScope

EVENT_TYPE = "plugin.record"
_SESSION_ROW = "rec.s."
_GROUP_ROW = "rec.g."


def _identity(plugin: str, name: str) -> str:
    return f"{plugin}\0{name}"


def _to_event(plugin: str, row: KeptRecord) -> dict[str, Any]:
    record = asdict(row.record)
    del record["undone"]
    return {
        "plugin": plugin,
        **record,
        "key": row.key,
        "turn": row.turn,
        "step": row.step,
        "place": row.place,
        "needs": sorted(row.needs),
        "at": dict(row.at),
    }


def _of_event(event: dict[str, Any]) -> KeptRecord:
    return KeptRecord(
        record=Record(
            id=event["id"],
            kind=event["kind"],
            body=event["body"],
            links=tuple(RecordLink(**link) for link in event["links"]),
            group=event["group"],
            conversation=event["conversation"],
            call=event["call"],
            created_at=event["created_at"],
        ),
        key=event["key"],
        needs=frozenset(event["needs"]),
        at=event["at"],
        turn=event["turn"],
        step=event.get("step", ""),
        place=event.get("place", 0),
    )


def record_of_event(event: Mapping[str, Any]) -> KeptRecord | None:
    """The record a conversation's event holds, ``None`` for any other event."""

    found = _of_plugin(event)
    return found[1] if found is not None else None


def _of_plugin(content: Mapping[str, Any]) -> tuple[str, KeptRecord] | None:
    """``(plugin, record)`` of an event that holds a record."""

    event = (content.get("payload") or {}).get("record")
    if not isinstance(event, dict):
        return None
    if content.get("event_type") == EVENT_TYPE:
        return str(event["plugin"]), _of_event(event)
    if content.get("event_type") == _science_records.EVENT_TYPE:
        return _science_records.PLUGIN, _science_records.read(event)
    return None


class _Loaded:
    """The records of each conversation this process has read, for one app.

    A conversation's log is read once: what is written afterwards goes through :meth:`add`.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.rows: dict[str, dict[str, list[KeptRecord]]] = {}

    def of(self, app: Any, conversation: str) -> dict[str, list[KeptRecord]]:
        """The records of ``conversation`` by plugin."""

        with self.lock:
            known = self.rows.get(conversation)
        if known is not None:
            return known
        found: dict[str, dict[str, KeptRecord]] = {}
        live = getattr(app.state.task_history.arc, "_live", None)
        for segment in live.iter_session_event_segments(conversation) if live is not None else ():
            if (held := _of_plugin(segment.content)) is not None:
                plugin, row = held
                found.setdefault(plugin, {}).setdefault(row.record.id, row)
        with self.lock:
            return self.rows.setdefault(
                conversation, {plugin: list(rows.values()) for plugin, rows in found.items()}
            )

    def add(self, plugin: str, conversation: str, row: KeptRecord) -> None:
        with self.lock:
            self.rows.setdefault(conversation, {}).setdefault(plugin, []).append(row)


def _loaded(app: Any) -> _Loaded:
    found = getattr(app.state, "plugin_records", None)
    if found is None:
        found = _Loaded()
        app.state.plugin_records = found
    return found  # type: ignore[no-any-return]


def _groups(app: Any, plugin: str, conversation: str) -> list[str]:
    index = app.state.task_history.index
    rows = [str(row) for row in index.rows(_SESSION_ROW, _identity(plugin, conversation))]
    if plugin == _science_records.PLUGIN:
        rows += _science_records.groups_of(index, conversation)
    return list(dict.fromkeys(rows))


def holds_records(app: Any, plugin: str, conversation: str) -> bool:
    """Whether ``plugin`` wrote a record in ``conversation``."""

    return bool(_groups(app, plugin, conversation)) and bool(
        _loaded(app).of(app, conversation).get(plugin)
    )


def standing_records(app: Any, conversations: Iterable[str]) -> dict[str, list[Record]]:
    """The records each plugin wrote in ``conversations``, by plugin, without what was undone."""

    found: dict[str, list[Record]] = {}
    for name in conversations:
        session = app.state.sessions.get(name)
        workspace = str(getattr(session, "workspace_id", "") or "")
        for plugin in _loaded(app).of(app, name):
            scope = HostScope(app=app, plugin=plugin, session_id=name, workspace_id=workspace)
            if rows := StoredRecords(scope).query().records:
                found.setdefault(plugin, []).extend(rows)
    return found


class StoredRecords(RecordBook):
    """The records of one plugin on the server, seen from one run of its code."""

    def __init__(self, scope: HostScope) -> None:
        super().__init__(
            scope.plugin,
            scope.session_id,
            call=scope.call,
            turn=scope.turn,
            part=scope.part,
            step=scope.step,
        )
        self.scope = scope
        self._index = scope.history.index

    # ---- where they are -------------------------------------------------------------

    def load(self, conversation: str) -> Sequence[KeptRecord]:
        if not _groups(self.scope.app, self.plugin, conversation):
            return ()  # the log of a conversation without any is not read
        loaded = _loaded(self.scope.app)
        rows = loaded.of(self.scope.app, conversation).get(self.plugin, ())
        with loaded.lock:
            return list(rows)

    def tree(self) -> Collection[str]:
        return self._here(self._index.members(self._index.session_root(self.conversation)))

    def workspace(self) -> Collection[str]:
        from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

        if not self.scope.workspace_id:
            return (self.conversation,) if self.conversation else ()
        query = PageQuery(workspace_id=self.scope.workspace_id, archived=None)
        members = self.scope.state.sessions.ids(query)
        return [name for name in members if _groups(self.scope.app, self.plugin, name)]

    def in_workspace(self, conversation: str) -> bool:
        return conversation == self.conversation or self.scope.in_workspace(conversation)

    def groups_of(self, conversation: str) -> Collection[str]:
        return _groups(self.scope.app, self.plugin, conversation)

    def holders(self, group: str) -> Collection[str]:
        rows = [str(row) for row in self._index.rows(_GROUP_ROW, _identity(self.plugin, group))]
        if self.plugin == _science_records.PLUGIN:
            rows += _science_records.holders(self._index, group)
        return self._here(dict.fromkeys(rows))

    def _here(self, conversations: Iterable[str]) -> list[str]:
        return [name for name in conversations if self.in_workspace(name)]

    # ---- what was undone ------------------------------------------------------------

    @cached_property
    def _rewinds(self) -> _Rewinds:
        return _Rewinds(self.scope.app)

    def rewound(self, row: KeptRecord) -> bool:
        return self._rewinds.took(row)

    def call_rewound(self, ref: str) -> bool:
        conversation, _, call = ref.removeprefix(CALL_PREFIX).rpartition("/")
        return bool(conversation) and self._rewinds.took_call(conversation, call)

    # ---- writing --------------------------------------------------------------------

    def check_reference(self, ref: str) -> None:
        if ref.startswith(ARTIFACT_PREFIX):
            from clio_agent.plugin_host.artifacts import found_artifact  # noqa: PLC0415

            found_artifact(self.scope, ref)
        else:
            from clio_agent.plugin_host._call_results import locate  # noqa: PLC0415

            locate(self.scope, ref)

    @contextmanager
    def writing(self) -> Iterator[None]:
        # What a rewind took is asked again for each decision.
        self.__dict__.pop("_rewinds", None)
        with self.scope.history.serialized(writing=True):
            yield

    def store(self, rows: Sequence[KeptRecord]) -> None:
        from clio_agent.gact.task_index_records import list_row  # noqa: PLC0415

        index, app = self._index, self.scope.app
        self.scope.session()  # a conversation that is gone keeps nothing
        _loaded(app).of(app, self.conversation)  # read before the first new row is in the log
        groups = dict.fromkeys(row.record.group for row in rows)
        own = _identity(self.plugin, self.conversation)
        known = [str(row) for row in index.rows(_SESSION_ROW, own)]
        if new := [group for group in groups if group not in known]:
            index.put_lookup(list_row(_SESSION_ROW, own, [*known, *new]))
        for group in filter(None, groups):
            name = _identity(self.plugin, group)
            members = [str(row) for row in index.rows(_GROUP_ROW, name)]
            if self.conversation not in members:
                index.put_lookup(list_row(_GROUP_ROW, name, [*members, self.conversation]))
        for row in rows:
            event = _to_event(self.plugin, row)
            self.scope.history._record(EVENT_TYPE, self.conversation, row.record.id, event)
            _loaded(app).add(self.plugin, self.conversation, row)
        self._tell(rows)

    def _tell(self, rows: Sequence[KeptRecord]) -> None:
        """Say on each stream where the plugin's records are read that there are new ones."""

        from clio_agent.gact.events import Event  # noqa: PLC0415

        bus = getattr(self.scope.state, "bus", None)
        if bus is None:
            return
        for row in rows:
            record = row.record
            payload = {
                "plugin": self.plugin,
                "id": record.id,
                "kind": record.kind,
                "group": record.group,
                "conversation": record.conversation,
                "created_at": record.created_at,
            }
            readers = [self.conversation, self._index.session_root(self.conversation)]
            readers += self.holders(record.group) if record.group else []
            for reader in dict.fromkeys(readers):
                bus.publish(Event(type=EVENT_TYPE, session_id=reader, payload=payload))


class _Rewinds:
    """What the person rewound or cleared, asked once for each conversation."""

    def __init__(self, app: Any) -> None:
        from clio_agent.gact.session_export_active import TaskRollbackFilter  # noqa: PLC0415

        self._app = app
        self._branches = TaskRollbackFilter(app, app.state.task_history)
        self._known: dict[str, tuple[set[str], set[str], set[str], str]] = {}

    def _of(self, conversation: str) -> tuple[set[str], set[str], set[str], str]:
        """``(calls that stay, calls undone, turns undone, cleared at)``."""

        known = self._known.get(conversation)
        if known is None:
            known = self._known[conversation] = self._read(conversation)
        return known

    def _read(self, conversation: str) -> tuple[set[str], set[str], set[str], str]:
        session = self._app.state.sessions.get(conversation)
        metadata = getattr(session, "metadata", None) or {}
        rewinds = [row for row in metadata.get("rollback_history") or () if isinstance(row, dict)]
        cleared = str(metadata.get("transcript_cleared_at") or "")
        if not rewinds and not cleared:
            return set(), set(), set(), ""
        from clio_agent.gact.session_export_active import (  # noqa: PLC0415
            extract_message_call_ids,
        )
        from clio_agent.plugin_host._call_results import open_parts  # noqa: PLC0415

        messages = self._app.state.messages.get(conversation, [])
        stays = set(extract_message_call_ids(conversation, messages))
        stays |= {str(part.call_id) for part in open_parts(self._app, conversation) if part.call_id}
        calls = {str(name) for row in rewinds for name in row.get("deleted_call_ids") or ()}
        turns = {str(name) for row in rewinds for name in row.get("deleted_turn_ids") or ()}
        turns -= {str(message.turn_id) for message in messages}
        return stays, calls - stays, turns, cleared

    def took_call(self, conversation: str, call: str) -> bool:
        """Whether a call was rewound past, or its whole conversation was."""

        return call in self._of(conversation)[1] or bool(
            self._branches.is_session_excluded(conversation)
        )

    def took(self, row: KeptRecord) -> bool:
        """Whether what wrote a record is gone."""

        record = row.record
        if self._branches.is_session_excluded(record.conversation):
            return True
        stays, calls, turns, cleared = self._of(record.conversation)
        call = record.call.rpartition("/")[2]
        if call in calls or (row.turn and row.turn in turns):
            return True
        return bool(cleared) and call not in stays and _before(record.created_at, cleared)


def _before(at: str, moment: str) -> bool:
    try:
        return datetime.fromisoformat(at) < datetime.fromisoformat(moment)
    except (ValueError, TypeError) as exc:
        raise HostError(HostReason.invalid, f"a record or a clear has no time: {exc}") from exc


__all__ = ["EVENT_TYPE", "StoredRecords", "holds_records", "record_of_event", "standing_records"]
