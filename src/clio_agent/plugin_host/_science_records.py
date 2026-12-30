"""What the Science log wrote as ``science.entry`` events, read as records of its plugin.

An entry is a record: ``type`` is its ``kind``, ``fields`` its ``body``, ``study`` its
``group``, ``branch`` its ``conversation``, ``invocation`` its ``call``; ``id``, ``links`` and
``created_at`` are the same. A conversation people already have keeps its studies this way,
and nothing is rewritten.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from clio._host_records import CALL_PREFIX, KeptRecord
from clio.host import Record, RecordLink

PLUGIN = "science-log"
EVENT_TYPE = "science.entry"
_SESSION_ROW = "sci.s."
_STUDY_ROW = "sci.study."
#: An entry written along with another was keyed by it, not by a call of its own.
_DERIVED = "derived:"
_STOP = ":stop"
#: The one link of an entry that leaves its study: undoing what it names undoes nothing.
_ELSEWHERE = "builds_on"


def groups_of(index: Any, conversation: str) -> list[str]:
    """The studies a conversation may hold entries of."""

    return [str(row) for row in index.rows(_SESSION_ROW, conversation)]


def holders(index: Any, study: str) -> list[str]:
    """The conversations that hold entries of a study."""

    return [str(row) for row in index.rows(_STUDY_ROW, study)]


def read(entry: Mapping[str, Any]) -> KeptRecord:
    """One entry as a record. ``status`` is what every entry of its type began with, so it is
    not kept: a change of status has always been an entry of its own."""

    conversation = str(entry.get("branch") or entry.get("session") or "")
    written_by = str(entry.get("invocation") or "")
    call = "" if written_by.startswith(_DERIVED) else written_by.removesuffix(_STOP)
    study = str(entry.get("study") or "")
    links = tuple(
        RecordLink(str(link["relation"]), str(link["to"])) for link in entry.get("links") or ()
    )
    record = Record(
        id=str(entry["id"]),
        kind=str(entry["type"]),
        body=dict(entry.get("fields") or {}),
        links=links,
        group=study,
        conversation=conversation,
        call=f"{CALL_PREFIX}{conversation}/{call}" if call else "",
        created_at=str(entry.get("created_at") or ""),
    )
    needs = {link.to for link in links if link.relation != _ELSEWHERE} | set(_named(record))
    return KeptRecord(
        record=record,
        key=written_by,
        needs=frozenset(name for name in needs | {study} if name and name != record.id),
    )


def _named(record: Record) -> Iterator[str]:
    """What an entry needs that its fields name, not its links."""

    body = record.body
    if record.kind == "status":
        yield str(body.get("entry") or "")
        if body.get("status") == "superseded":
            yield str(body.get("reason") or "")  # the check that took its place, by its id
    elif record.kind == "link":
        yield str(body.get("from") or "")
        yield str(body.get("to") or "")
    elif record.kind == "stop":
        yield str(body.get("question_entry") or "")
        yield from map(str, body.get("checks") or ())
    elif record.kind == "conclusion":
        for claim in body.get("claims") or ():
            yield from map(str, claim.get("cites") or ())
    elif record.kind == "observation":
        for call in body.get("lineage") or ():
            yield str(call.get("reference") or "")


__all__ = ["EVENT_TYPE", "PLUGIN", "groups_of", "holders", "read"]
