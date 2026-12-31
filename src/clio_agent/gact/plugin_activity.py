"""What the behaviors of a conversation's plugins did in it: Plugin activity.

Every run of a hook is a ``hook.invoked`` event of the conversation's trace
(:mod:`clio_agent.hooks._records`), and the person's answer to a question of one is on
``permission.resolved``. :func:`build_activity` reads both for a conversation and its subagents
and keeps the runs that did something, would have done something, or failed. It stores nothing.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any

from clio_agent.hooks._records import INVOKED

__all__ = ["READ_EVENTS", "build_activity"]

_RESOLVED = "permission.resolved"
#: The events :func:`build_activity` reads.
READ_EVENTS = frozenset({INVOKED, _RESOLVED})
#: To let something go on is not an act.
_NOTHING = frozenset({"allow"})
_SHOWN = (
    "hook_id",
    "plugin",
    "title",
    "point",
    "mode",
    "status",
    "failure",
    "message",
    "before",
    "after",
    "replaced_by",
    "tool_name",
    "session_id",
    "turn_id",
    "started_at",
    "duration_ms",
)


def _acts(words: Iterable[str]) -> list[str]:
    return [word for word in words if word not in _NOTHING]


def _answers(events: Iterable[Mapping[str, Any]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """The answers to questions of hooks, by conversation and hook, in their order."""

    found: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for event in events:
        payload = event.get("payload") or {}
        for row in payload.get("choices") or ():
            key = (str(event.get("session_id") or ""), str(row["hook"]).partition("#")[0])
            answer = {
                "by": str(payload.get("grantor") or ""),
                "action": str(payload.get("action") or ""),
                "choice": str(row["choice"]),
                "at": str(payload.get("resolved_at") or event.get("occurred_at") or ""),
            }
            found.setdefault(key, []).append(answer)
    return found


def build_activity(events: Iterable[Mapping[str, Any]], *, limit: int) -> dict[str, Any]:
    """What behaviors did, the newest first.

    Args:
        events: The :data:`READ_EVENTS` of a conversation and its subagents, each with its
            ``session_id``, those of one conversation in their order.
        limit: The most rows.

    Returns:
        ``{rows, total, runs}``. A row has the fields of the hook's record, ``did`` (what it
        did, in the words of the actions), ``would`` (what it would have done, on Watch or where
        its action did not count) and ``answer``: ``{by, action, choice, at}`` for a question
        that was answered. ``runs`` counts every run of each behavior by its id, also those that
        did nothing.
    """

    events = list(events)
    answers = _answers(row for row in events if row.get("event_type") == _RESOLVED)
    runs: Counter[str] = Counter()
    rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("event_type") != INVOKED:
            continue
        payload = event.get("payload") or {}
        hook = str(payload.get("hook_id") or "")
        runs[hook] += 1
        did = _acts(payload.get("applied") or ())
        would = [word for word in _acts(payload.get("returned") or ()) if word not in did]
        if not did and not would and not payload.get("failure"):
            continue
        row = {key: payload.get(key) for key in _SHOWN}
        row |= {"id": str(event.get("event_id") or ""), "did": did, "would": would, "answer": None}
        if "ask" in did:
            waiting = answers.get((str(payload.get("session_id") or ""), hook), [])
            row["answer"] = next(
                (waiting.pop(n) for n, it in enumerate(waiting) if it["at"] >= row["started_at"]),
                None,
            )
        rows.append(row)
    rows.sort(key=lambda row: str(row["started_at"]), reverse=True)
    return {"rows": rows[:limit], "total": len(rows), "runs": dict(runs)}
