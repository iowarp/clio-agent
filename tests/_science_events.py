"""A study as CLIO wrote it before the Science log was a plugin: ``science.entry`` events."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4


def science_entry(
    app: Any,
    sid: str,
    kind: str,
    fields: dict[str, Any],
    call: str,
    *,
    links: dict[str, str] | None = None,
    study: str = "",
) -> dict[str, Any]:
    """Record one entry of ``sid`` as those versions did; without ``study`` it opens one."""

    from clio_agent.gact.task_index_records import list_row

    name = f"e_{uuid4().hex[:12]}"
    entry = {
        "id": name,
        "type": kind,
        "fields": fields,
        "links": [{"relation": relation, "to": to} for relation, to in (links or {}).items()],
        "status": "open" if kind in ("question", "hypothesis") else "recorded",
        "study": study or name,
        "branch": sid,
        "session": sid,
        "invocation": call,
        "created_at": datetime.now(UTC).isoformat(),
    }
    history = app.state.task_history
    with history.serialized(writing=True):
        for row, holder, member in (
            ("sci.s.", sid, entry["study"]),
            ("sci.study.", entry["study"], sid),
        ):
            known = [str(value) for value in history.index.rows(row, holder)]
            if member not in known:
                history.index.put_lookup(list_row(row, holder, [*known, member]))
        history._record("science.entry", sid, name, entry)
    return entry


__all__ = ["science_entry"]
