"""Whether a conversation's study is in a state its agent may end a turn on.

Two states are read from what the log and the transcript hold, never from the agent's
prose:

* **Concluded, with entries undecided.** The branch has a standing Conclusion while a
  question, a hypothesis or an experiment written before it still carries its first
  status. A reader of
  the Science log sees a finished study whose question is open. One ``set_status`` per
  entry settles it, so the turn is held until none is left.
* **Work since the last entry.** After the branch's latest entry the conversation made
  calls that run or change something, and none of them is in the log. Whether they
  belong in the study is the agent's judgement, so the turn is held once: the agent
  records them, or ends the turn again and the turn ends.

:func:`stop_decision` is what the science-log plugin's ``stop`` hook returns. The hold
itself is the bounded Stop re-drive (:mod:`clio_agent.gact.hooks.stop_loop`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from clio_agent.gact.science_log.unsettled import said, unsettled

LOG_TOOLS = frozenset(
    {"log_entry", "link", "set_status", "query_log", "list_studies", "export_measurements"}
)
STANDING = frozenset({"recorded"})
NAMED_TOOLS = 8


def undecided_after_conclusion(entries: list[dict[str, Any]], branch: str) -> list[dict[str, str]]:
    """The branch's entries that a standing Conclusion left undecided.

    Only entries written before the branch's latest standing Conclusion count: an
    experiment started after it is new work, and one that waits on the person's review
    is rightly still ``running`` when the turn ends.
    """
    concluded = [
        str(entry.get("created_at") or "")
        for entry in entries
        if entry.get("type") == "conclusion"
        and entry.get("branch") == branch
        and entry.get("status") in STANDING
    ]
    if not concluded:
        return []
    latest = max(concluded)
    earlier = [entry for entry in entries if str(entry.get("created_at") or "") <= latest]
    return unsettled(earlier, branch=branch)


def _part(part: Any, key: str) -> Any:
    return part.get(key) if isinstance(part, Mapping) else getattr(part, key, None)


def calls_since(
    messages: Iterable[Any], since: str, counts: Callable[[str, Any], bool]
) -> Counter[str]:
    """Tool calls started after ``since`` (an ISO time) for which ``counts`` is true."""
    found: Counter[str] = Counter()
    for message in messages:
        fallback = str(_part(message, "created_at") or "")
        for part in _part(message, "parts") or ():
            if _part(part, "type") != "tool_call":
                continue
            started = str((_part(part, "metadata") or {}).get("started_at") or fallback)
            name = str(_part(part, "tool_name") or "")
            if name and started > since and counts(name, _part(part, "input")):
                found[name] += 1
    return found


def work_message(calls: Counter[str], since: str) -> str:
    """What the agent reads when work ran after the study's last entry."""
    named = ", ".join(
        f"{name} ×{count}" if count > 1 else name for name, count in calls.most_common(NAMED_TOOLS)
    )
    more = len(calls) - NAMED_TOOLS
    if more > 0:
        named += f" and {more} more"
    return (
        f"This conversation's study has no entry after {since[11:19]} UTC, and "
        f"{sum(calls.values())} calls that run or change something were made since: {named}. "
        "The Science log is what the person checks your answer against. Record what those "
        "calls ran and found (an experiment, its observations, the evidence), and supersede "
        "a conclusion they overturn; an assumption you worked from that the person could "
        "contest is a hypothesis. If none of them belongs to the study, end the turn."
    )


def _counts(name: str, arguments: Any) -> bool:
    from clio_agent.gact.runtime.grant_resolver import is_read_only  # noqa: PLC0415

    if name in LOG_TOOLS:
        return False
    return not is_read_only(
        "tool", name, arguments if isinstance(arguments, Mapping) else None, None
    )


def stop_decision(session_id: str, *, held_before: bool = False) -> dict[str, str] | None:
    """A ``deny`` with its reason while the study is not in a state to end on; else None.

    ``held_before`` is the Stop envelope's ``stop_hook_active``: this stop follows a hold.
    """
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    app = context.active_app()
    if app is None or not session_id:
        return None
    log = science_log(app)
    study = log.study_of(session_id)
    if study is None:
        return None
    rows = undecided_after_conclusion(log.effective(study), session_id)
    if rows:
        return {"decision": "deny", "reason": said(rows), "state": "undecided_after_conclusion"}
    if held_before:
        return None
    own = [entry for entry in log.session_entries(session_id) if entry.get("type") != "stop"]
    if not own:
        return None
    since = max(str(entry.get("created_at") or "") for entry in own)
    messages = getattr(app.state, "messages", {})
    calls = calls_since(
        messages.get(session_id, []) if hasattr(messages, "get") else [], since, _counts
    )
    if not calls:
        return None
    return {
        "decision": "deny",
        "reason": work_message(calls, since),
        "state": "work_after_last_entry",
    }


__all__ = [
    "calls_since",
    "stop_decision",
    "undecided_after_conclusion",
    "work_message",
]
