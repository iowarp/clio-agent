"""What woke an assignment, after the person removed the message that did it.

A conversation that waits on background work keeps one assignment open, and a message sent
meanwhile is admitted to it: ``TaskSnapshot.wake_trigger`` then holds the first line of that
message while the assignment still belongs to an earlier, retained message. Removing the
message must take that line with it, both from the live task (:func:`forget_removed_wakes`)
and from the recorded observations an export reads (:func:`without_discarded_wakes`).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any
from uuid import uuid4

from clio_agent.arc.clock import utcnow_iso


def forget_removed_wakes(app: Any, session_id: str, deleted_messages: Sequence[Any]) -> None:
    """Clear the wake summary of an assignment whose latest admitted input was removed.

    Args:
        app: The GACT app that owns the task history.
        session_id: The session whose messages a rewind, an undo or a delete removed.
        deleted_messages: The removed messages.
    """
    removed = {str(m.id) for m in deleted_messages if m.id}
    removed_turns = {str(m.turn_id) for m in deleted_messages if m.turn_id and m.role != "user"}
    if not removed:
        return
    history = app.state.task_history
    with history.serialized():
        woken_by_removed: dict[str, bool] = {}
        for item in history.session_mail(session_id):
            if item.admission is not None:
                woken_by_removed[item.admission.assignment_id] = (
                    item.id in removed or item.admission.turn_id in removed_turns
                )
        for handle, gone in woken_by_removed.items():
            task = history.task_snapshot(handle) if gone else None
            if task is not None and task.wake_trigger:
                history.record_snapshot(
                    task.model_copy(update={"wake_trigger": None, "updated_at": utcnow_iso()}),
                    observation_id=uuid4().hex,
                )


def without_discarded_wakes(
    events: Sequence[dict[str, Any]], discarded_messages: Collection[str]
) -> list[dict[str, Any]]:
    """Return ``events`` without the wake summaries that quote a discarded message.

    The observation that records a wake precedes the mail event that admits its message,
    so a summary belongs to the assignment's next admission. The first one belongs to the
    message that opened the assignment. A summary no admission explains is removed too.

    Args:
        events: One session's recorded events, in order. They are not changed.
        discarded_messages: Ids of the messages (mail items) that left the active branch.

    Returns:
        The events in the same order; an affected one is a copy without its summary.
    """
    result = list(events)
    current: dict[str, str] = {}  # handle -> the summary its observations carry now
    owners: dict[tuple[str, str], set[str]] = {}  # (handle, summary) -> messages that woke it
    seen: list[tuple[int, tuple[str, str]]] = []
    admitted: set[tuple[str, str]] = set()  # a later edit of the same mail wakes nothing
    for index, event in enumerate(events):
        payload = event.get("payload")
        record = payload.get("record") if isinstance(payload, Mapping) else None
        if not isinstance(record, Mapping):
            continue
        kind = event.get("event_type")
        if kind == "task.observed" and record.get("wake_trigger"):
            handle, wake = str(record.get("handle") or ""), str(record["wake_trigger"])
            key = (handle, wake)
            if handle not in current:
                owners.setdefault(key, set()).add(str(record.get("invocation_id") or ""))
            current[handle] = wake
            seen.append((index, key))
        elif kind == "session.mail.updated":
            admission = record.get("admission")
            if not isinstance(admission, Mapping):
                continue
            handle, mail = str(admission.get("assignment_id") or ""), str(record.get("id") or "")
            once = (mail, str(admission.get("turn_id") or ""))
            if handle in current and once not in admitted:
                owners.setdefault((handle, current[handle]), set()).add(mail)
            admitted.add(once)
    for index, key in seen:
        if owners.get(key, set()) - set(discarded_messages):
            continue
        event = events[index]
        payload = event["payload"]
        result[index] = {
            **event,
            "payload": {**payload, "record": {**payload["record"], "wake_trigger": None}},
        }
    return result


__all__ = ["forget_removed_wakes", "without_discarded_wakes"]
