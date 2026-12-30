"""The rules of a plugin's records, in one place for ``FakeHost`` and the server.

:class:`RecordBook` decides what a query finds, what a rewound part takes with it, when an
append is refused and which id a record gets. Where the records are, and which conversations
there are, is asked of the methods a subclass provides. Everything here is synchronous and needs
the standard library only.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from clio.host import (
    OWN_GROUP,
    HostError,
    HostReason,
    NewRecord,
    Record,
    RecordGroup,
    RecordLink,
    RecordPage,
    RecordScope,
)

CALL_PREFIX = "call:"
ARTIFACT_PREFIX = "artifact:"


@dataclass(frozen=True)
class KeptRecord:
    """A record as a store holds it, with what the rules need to know of it.

    Attributes:
        record: What the plugin gets.
        key: The key it was written under.
        needs: The ids and references that must still be there for it to be there.
        at: The conversation of each record in ``needs`` that another conversation wrote.
        turn: The turn that wrote it, for one written outside a call.
        step: The step of the agent whose calls ran beside the one that wrote it.
        place: The place of that call in the step.
    """

    record: Record
    key: str = ""
    needs: frozenset[str] = frozenset()
    at: Mapping[str, str] = field(default_factory=dict)
    turn: str = ""
    step: str = ""
    place: int = 0


def plain(value: Any, where: str) -> Any:
    """A copy of ``value`` as JSON data.

    Raises:
        HostError: ``invalid`` when it is not data.
    """

    try:
        return json.loads(json.dumps(value, allow_nan=False, default=_mapping))
    except (TypeError, ValueError) as exc:
        raise HostError(HostReason.invalid, f"{where} is not plain data: {exc}") from exc


def _mapping(value: Any) -> Any:
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError(f"{type(value).__name__} is not text, a number, a list or a mapping")


def at_path(body: Any, path: str) -> tuple[bool, Any]:
    """``(found, value)`` of a dotted path in data: ``outcome.value``, ``readings.0``."""

    current = body
    for name in path.split("."):
        if isinstance(current, Mapping):
            if name not in current:
                return False, None
            current = current[name]
        elif isinstance(current, list | tuple):
            if not name.isdecimal() or int(name) >= len(current):
                return False, None
            current = current[int(name)]
        else:
            return False, None
    return True, current


def _kinds(kind: str | Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted({kind} if isinstance(kind, str) and kind else set(kind)))


def _in_order(rows: Iterable[KeptRecord]) -> list[KeptRecord]:
    """``rows`` in the order they were written, with one exception: the calls of one step run at
    the same time, so what they wrote is put in the order of the calls, in the places it has."""

    found = sorted(rows, key=lambda row: row.record.created_at)
    steps: dict[str, list[int]] = {}
    for number, row in enumerate(found):
        if row.step:
            steps.setdefault(row.step, []).append(number)
    for numbers in steps.values():
        called = sorted((found[number] for number in numbers), key=lambda row: row.place)
        for number, row in zip(numbers, called, strict=True):
            found[number] = row
    return found


def _digest(ids: Iterable[str]) -> str:
    return hashlib.sha256("\0".join(ids).encode()).hexdigest()[:20]


class RecordBook(ABC):
    """The records of one plugin, seen from one conversation.

    ``conversation`` is empty for a view opened outside one: it then reads the workspace, and
    writes nothing. ``part`` names what runs in the call: a tool and a hook on its call count
    their records apart. ``step`` is the step of the agent that made the call, and its place there.
    """

    def __init__(
        self,
        plugin: str,
        conversation: str,
        *,
        call: str = "",
        turn: str = "",
        part: str = "",
        step: tuple[str, int] = ("", 0),
    ) -> None:
        self.plugin = plugin
        self.conversation = conversation
        self.call = call
        self.turn = turn
        self._part = part
        self._step = step
        self._place = 0

    # ---- what a store provides ------------------------------------------------------

    @abstractmethod
    def load(self, conversation: str) -> Sequence[KeptRecord]:
        """Everything the plugin wrote in ``conversation``, in order, rewound parts too."""

    @abstractmethod
    def store(self, rows: Sequence[KeptRecord]) -> None:
        """Keep new rows of this conversation. Called inside :meth:`writing`."""

    @abstractmethod
    def tree(self) -> Collection[str]:
        """The conversations of this one's tree, itself included."""

    @abstractmethod
    def workspace(self) -> Collection[str]:
        """The conversations of the workspace that hold records of the plugin."""

    @abstractmethod
    def in_workspace(self, conversation: str) -> bool:
        """Whether ``conversation`` is one of this workspace."""

    @abstractmethod
    def groups_of(self, conversation: str) -> Collection[str]:
        """The groups ``conversation`` may hold records of."""

    @abstractmethod
    def holders(self, group: str) -> Collection[str]:
        """The conversations of this workspace that may hold records of ``group``."""

    @abstractmethod
    def rewound(self, row: KeptRecord) -> bool:
        """Whether the part of its conversation that wrote ``row`` was rewound or cleared."""

    @abstractmethod
    def call_rewound(self, ref: str) -> bool:
        """Whether the call ``ref`` was rewound past."""

    @abstractmethod
    def check_reference(self, ref: str) -> None:
        """Raise ``HostError`` unless ``ref`` is a call or an artifact this plugin can read."""

    @abstractmethod
    def writing(self) -> AbstractContextManager[Any]:
        """Hold every other writer off while a decision is made and written."""

    # ---- reading --------------------------------------------------------------------

    def query(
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

        if limit < 0:
            raise HostError(HostReason.invalid, "limit is 0 or more")
        kinds = _kinds(kind)
        asked = self._asked(RecordScope(scope), group, conversation)
        found = [row for row in self._rows(asked) if not kinds or row.kind in kinds]
        revision = self._revision(asked, kinds, found)
        wanted = plain(where or {}, "where")
        kept = [
            row
            for row in found
            if (undone or not row.undone)
            and all(at_path(row.body, path) == (True, value) for path, value in wanted.items())
            and (not links_to or any(link.to == links_to for link in row.links))
        ]
        if after:
            place = next((n for n, row in enumerate(kept) if row.id == after), None)
            if place is None:
                raise HostError(
                    HostReason.record_unknown, f"after={after!r} is no record this query finds"
                )
            kept = kept[place + 1 :]
        page = kept[:limit] if limit else kept
        return RecordPage(
            records=tuple(copy.deepcopy(page)),
            revision=revision,
            next=page[-1].id if page and len(page) < len(kept) else "",
        )

    def tail(
        self,
        kind: str | Sequence[str] = (),
        *,
        scope: RecordScope = RecordScope.conversation,
        group: str = "",
        limit: int = 1,
    ) -> tuple[Record, ...]:
        """:meth:`clio.host.Records.tail`."""

        if limit < 1:
            raise HostError(HostReason.invalid, "limit is 1 or more")
        return self.query(kind, scope=scope, group=group).records[-limit:]

    def get(self, record: str) -> Record:
        """:meth:`clio.host.Records.get`."""

        found = self._find(record)
        if found is None:
            raise HostError(
                HostReason.record_unknown, f"{record!r} is no record of {self.plugin} here"
            )
        return copy.deepcopy(found)

    def groups(
        self,
        kind: str = "",
        *,
        scope: RecordScope = RecordScope.workspace,
        conversation: str = "",
    ) -> tuple[RecordGroup, ...]:
        """:meth:`clio.host.Records.groups`."""

        members = self._members(self._asked(RecordScope(scope), "", conversation))
        found = []
        for group in dict.fromkeys(name for member in members for name in self.groups_of(member)):
            if not group:
                continue
            rows = [row for row in self._rows(("group", group)) if not row.undone]
            first = next((row for row in rows if row.id == group), None)
            if (
                first is None
                or (kind and first.kind != kind)
                or not any(row.conversation in members for row in rows)
            ):
                continue
            found.append(
                RecordGroup(
                    id=group,
                    first=copy.deepcopy(first),
                    conversations=tuple(
                        dict.fromkeys([first.conversation, *(row.conversation for row in rows)])
                    ),
                    size=len(rows),
                    last_at=max(row.created_at for row in rows),
                )
            )
        return tuple(sorted(found, key=lambda group: group.first.created_at))

    # ---- writing --------------------------------------------------------------------

    def append_all(self, records: Sequence[NewRecord], *, revision: str = "") -> tuple[Record, ...]:
        """:meth:`clio.host.Records.append_all`."""

        if not self.conversation:
            raise HostError(
                HostReason.no_conversation,
                "a record is kept with the conversation that writes it, and there is none here",
            )
        bodies = [plain(new.body, f"the body of a {new.kind or '?'} record") for new in records]
        for new, body in zip(records, bodies, strict=True):
            if not new.kind.strip():
                raise HostError(HostReason.invalid, "a record has a kind, such as 'reading'")
            if not isinstance(body, dict):
                raise HostError(HostReason.invalid, "the body of a record is a mapping")
        keys = [new.key or self._next_key() for new in records]
        if len(set(keys)) != len(keys):
            raise HostError(HostReason.invalid, "two records of one append have the same key")
        with self.writing():
            return self._append_locked(records, bodies, keys, revision)

    def _append_locked(
        self,
        records: Sequence[NewRecord],
        bodies: Sequence[dict[str, Any]],
        keys: Sequence[str],
        revision: str,
    ) -> tuple[Record, ...]:
        own = self.load(self.conversation)
        undone = {row.id for row in self._rows(("conversation", self.conversation)) if row.undone}
        written: dict[str, Record] = {}
        times: dict[str, int] = {}
        for row in own:
            times[row.key] = times.get(row.key, 0) + 1
            if row.record.id not in undone:
                written[row.key] = row.record
        if revision and any(key not in written for key in keys):
            self._check_revision(revision)
        rows: list[KeptRecord] = []
        by_key: dict[str, Record] = {}
        moment = datetime.now(UTC)
        if own and (last := datetime.fromisoformat(own[-1].record.created_at)) >= moment:
            moment = last + timedelta(microseconds=1)
        for place, (new, body, key) in enumerate(zip(records, bodies, keys, strict=True)):
            if (known := written.get(key)) is not None:
                by_key[key] = known
                continue
            row = self._made(
                new, body, key, times.get(key, 0), moment + timedelta(microseconds=place), by_key
            )
            rows.append(row)
            by_key[key] = row.record
        if rows:
            self.store(rows)
        return tuple(copy.deepcopy(by_key[key]) for key in keys)

    def _made(
        self,
        new: NewRecord,
        body: dict[str, Any],
        key: str,
        times: int,
        moment: datetime,
        by_key: Mapping[str, Record],
    ) -> KeptRecord:
        salt = [self.plugin, self.conversation, key, *([str(times)] if times else [])]
        identity = "r_" + _digest(salt)
        at: dict[str, str] = {}
        links = []
        for link in new.links:
            if not link.relation.strip() or not link.to:
                raise HostError(HostReason.invalid, "a link has a relation and what it is to")
            to = self._target(link.to, by_key, at)
            links.append(RecordLink(link.relation, to))
        group = identity if new.group == OWN_GROUP else new.group
        if group and group != identity:
            group = self._target(group, by_key, at)
            root = by_key.get(new.group) or self._find(group)
            if root is None or root.group != group:
                raise HostError(HostReason.record_unknown, f"{new.group!r} starts no group")
        record = Record(
            id=identity,
            kind=new.kind,
            body=body,
            links=tuple(links),
            group=group,
            conversation=self.conversation,
            call=self.call,
            created_at=moment.isoformat(),
        )
        needs = {link.to for link in links} | ({group} if group and group != identity else set())
        return KeptRecord(
            record=record,
            key=key,
            needs=frozenset(needs),
            at=at,
            turn="" if self.call else self.turn,
            step=self._step[0],
            place=self._step[1],
        )

    def _target(self, to: str, by_key: Mapping[str, Record], at: dict[str, str]) -> str:
        """What a link names, checked; a record elsewhere is noted in ``at``."""

        if (near := by_key.get(to)) is not None:
            return near.id
        if to.startswith((CALL_PREFIX, ARTIFACT_PREFIX)):
            self.check_reference(to)
            return to
        found = next((row for row in by_key.values() if row.id == to), None) or self._find(to)
        if found is None:
            raise HostError(HostReason.record_unknown, f"{to!r} is no record of {self.plugin} here")
        if found.conversation != self.conversation:
            at[found.id] = found.conversation
        return found.id

    def _next_key(self) -> str:
        if not self.call:
            return "u:" + uuid4().hex
        self._place += 1
        return f"{self.call}#{self._part}#{self._place}"

    # ---- what a question is about ---------------------------------------------------

    def _asked(self, scope: RecordScope, group: str, conversation: str) -> tuple[str, str]:
        """The set of records a question is about, by name: what a revision stands for."""

        if group:
            return "group", group
        if conversation:
            if not self.in_workspace(conversation):
                raise HostError(
                    HostReason.scope_unavailable, f"{conversation!r} is not in this workspace"
                )
            return "conversation", conversation
        if scope is RecordScope.workspace or not self.conversation:
            return "workspace", ""
        return str(scope), self.conversation

    def _members(self, asked: tuple[str, str]) -> tuple[str, ...]:
        what, name = asked
        if what == "group":
            return tuple(self.holders(name))
        if what == "workspace":
            return tuple(self.workspace())
        return tuple(self.tree()) if what == "tree" else (name,)

    def _rows(self, asked: tuple[str, str]) -> list[Record]:
        """The records of a set, in order (:func:`_in_order`), each with ``undone`` settled."""

        members = self._members(asked)
        what, name = asked
        rows = [row for member in members for row in self.load(member)]
        if what == "group":
            rows = [row for row in rows if row.record.group == name]
        gone = self._gone(rows)
        return [
            replace(row.record, undone=True) if row.record.id in gone else row.record
            for row in _in_order(rows)
        ]

    def _gone(self, rows: Sequence[KeptRecord]) -> set[str]:
        """The ids of the rows that are undone, themselves or by what they need."""

        universe = {row.record.id: row for row in rows}
        loaded: set[str] = set()
        waiting = list(universe.values())
        while waiting:
            row = waiting.pop()
            elsewhere = [row.at[name] for name in row.needs if name in row.at]
            if row.record.group and row.record.group not in universe:
                elsewhere.extend(self.holders(row.record.group))
            for member in elsewhere:
                if member in loaded:
                    continue
                loaded.add(member)
                for other in self.load(member):
                    if other.record.id not in universe:
                        universe[other.record.id] = other
                        waiting.append(other)
        gone = {name for name, row in universe.items() if self.rewound(row)}
        calls = {
            name for row in universe.values() for name in row.needs if name.startswith("call:")
        }
        gone |= {ref for ref in calls if self.call_rewound(ref)}
        while True:
            more = {
                name
                for name, row in universe.items()
                if name not in gone and (row.needs & gone or row.record.group in gone)
            }
            if not more:
                return gone
            gone |= more

    def _find(self, record: str) -> Record | None:
        """One standing record by id: near first, then anywhere in the workspace."""

        seen: set[str] = set()
        for members in self._by_distance():
            for member in members:
                if member in seen:
                    continue
                seen.add(member)
                rows = self.load(member)
                row = next((row for row in rows if row.record.id == record), None)
                if row is not None:
                    return None if record in self._gone([row]) else row.record
        return None

    def _by_distance(self) -> Iterator[Collection[str]]:
        if self.conversation:
            yield (self.conversation,)
            for group in self.groups_of(self.conversation):
                if group:
                    yield self.holders(group)
        yield self.workspace()

    # ---- revisions ------------------------------------------------------------------

    @staticmethod
    def _revision(asked: tuple[str, str], kinds: tuple[str, ...], rows: Iterable[Record]) -> str:
        state = [*asked, *kinds, _digest(row.id for row in rows if not row.undone)]
        return base64.urlsafe_b64encode(json.dumps(state).encode()).decode().rstrip("=")

    def _check_revision(self, revision: str) -> None:
        try:
            padded = revision + "=" * (-len(revision) % 4)
            what, name, *kinds, _ = json.loads(base64.urlsafe_b64decode(padded.encode()))
        except (ValueError, TypeError, binascii.Error) as exc:
            raise HostError(
                HostReason.invalid, "revision is not one a page of host.records had"
            ) from exc
        if what in ("conversation", "tree") and not self.in_workspace(name):
            raise HostError(HostReason.scope_unavailable, "that page is of another workspace")
        asked = (str(what), str(name))
        found = [row for row in self._rows(asked) if not kinds or row.kind in kinds]
        if self._revision(asked, tuple(kinds), found) != revision:
            raise HostError(
                HostReason.records_changed,
                "a record was added since that page was read: read it again and decide again",
            )


__all__ = ["ARTIFACT_PREFIX", "CALL_PREFIX", "KeptRecord", "RecordBook", "at_path", "plain"]
