"""Which records of plugins an export leaves out: those a rewound call wrote, and what needs them.

A record's event names the call and the turn that wrote it. The time it was written cannot stand in
for that: it may fall outside every recorded turn, or inside a kept one.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any


def rewound_records(
    events: Sequence[Mapping[str, Any]],
    *,
    calls: Collection[str],
    turns: Collection[str],
) -> set[str]:
    """The ids of the records in ``events`` that a call of ``calls`` or a turn of ``turns`` wrote,
    or that need one of those."""

    from clio_agent.plugin_host._record_store import record_of_event  # noqa: PLC0415

    rows = [row for event in events if (row := record_of_event(event)) is not None]
    gone = {
        row.record.id
        for row in rows
        if row.record.call.rpartition("/")[2] in calls or (row.turn and row.turn in turns)
    }
    while more := {
        row.record.id
        for row in rows
        if row.record.id not in gone
        and any(name in gone or name.rpartition("/")[2] in calls for name in row.needs)
    }:
        gone |= more
    return gone


__all__ = ["rewound_records"]
