"""After a backend restart, queued mail waits for the person with a visible marker.

A backend restart must never spend on the person's behalf by starting an agent turn
automatically from queued mail (task results, subagent notices, schedules, hooks,
pending messages, or interrupted assignments). Instead:

* Every session with pending mail or an interrupted assignment at startup is marked
  with :data:`RESTART_HOLD_KEY` in ``session.metadata`` and receives one visible
  ``role="system"`` transcript marker explaining that the service restarted and
  summarizing what is pending.
* While the mark stands (and during startup recovery), no queued mail starts a turn
  until a post-boot person action arrives (a new human message, question answer,
  manual composer send, or explicit resume/restart control).
* When that post-boot person action arrives, the hold clears and the waiting mail is
  delivered alongside the person's action so nothing is lost.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from clio_agent.arc.task_types import MailItem
from clio_agent.gact.native_work import now

logger = logging.getLogger(__name__)

#: Session metadata key holding the active restart-hold record ("" when cleared).
RESTART_HOLD_KEY = "restart_hold"
#: Transcript message metadata key identifying a restart-hold marker row.
RESTART_MARKER_KEY = "restart_marker"

_KIND_LABELS: dict[str, tuple[str, str]] = {
    "attention": ("subagent or task notice", "subagent or task notices"),
    "task_result": ("completed task result", "completed task results"),
    "task_progress": ("task progress update", "task progress updates"),
    "task_change": ("task status update", "task status updates"),
    "human": ("queued message", "queued messages"),
    "composer": ("queued draft message", "queued draft messages"),
    "schedule": ("scheduled run", "scheduled runs"),
    "loop": ("loop run", "loop runs"),
    "goal": ("goal check", "goal checks"),
    "hook": ("hook event", "hook events"),
    "control": ("control notice", "control notices"),
    "peer": ("message from another session", "messages from other sessions"),
    "delegation": ("delegated task", "delegated tasks"),
    "question_answer": ("question answer", "question answers"),
    "approval": ("approval update", "approval updates"),
    "a2ui": ("interface action", "interface actions"),
    "spotter": ("spotter note", "spotter notes"),
}


def is_post_boot_person_action(item: MailItem, boot_started_at: str) -> bool:
    """Whether ``item`` is a deliberate action by the person after this backend started."""
    if not item.created_at or item.created_at < boot_started_at:
        return False
    if item.kind in {"human", "question_answer"}:
        return True
    if item.kind == "composer":
        return not item.automatic_promotion
    if item.kind == "control" and item.sender_human is not None:
        return item.id.startswith(("resume:", "restart:"))
    return False


def is_held(sessions: Any, sid: str) -> bool:
    """Whether ``sid`` is currently held waiting for the person after a restart."""
    session = sessions.get(sid)
    return bool(session is not None and session.metadata.get(RESTART_HOLD_KEY))


def release(sessions: Any, sid: str) -> None:
    """Clear the restart hold for ``sid`` once the person explicitly resumes or writes."""
    session = sessions.get(sid)
    if session is not None and session.metadata.get(RESTART_HOLD_KEY):
        sessions.update(sid, metadata_patch={RESTART_HOLD_KEY: ""})


def _describe_item(history: Any, item: MailItem) -> str:
    """One short, human-readable line describing a pending mail item."""
    singular, _plural = _KIND_LABELS.get(item.kind, (item.kind.replace("_", " "), ""))
    detail = ""
    try:
        payload = history.read_content(item.content)
        if isinstance(payload, dict):
            raw = payload.get("message") or payload.get("text") or payload.get("summary") or ""
            if isinstance(raw, str):
                detail = " ".join(raw.split())
        elif isinstance(payload, str):
            detail = " ".join(payload.split())
    except Exception:  # noqa: BLE001 - best-effort summary only
        detail = ""
    if len(detail) > 120:
        detail = detail[:117].rstrip() + "..."
    if detail:
        return f"- {singular}: {detail}"
    return f"- {singular}"


def _build_pending_summary(history: Any, pending: Sequence[MailItem]) -> list[str]:
    """Concise bullet lines summarizing what is waiting in ``pending``."""
    if not pending:
        return []
    lines = [_describe_item(history, item) for item in pending[:5]]
    remaining = len(pending) - len(lines)
    if remaining > 0:
        noun = "item" if remaining == 1 else "items"
        lines.append(f"- ...and {remaining} more pending {noun}")
    return lines


def _format_marker_text(summary_lines: Sequence[str], *, interrupted: bool) -> str:
    """Plain-language transcript notice shown to the person after a backend restart."""
    header = (
        "The CLIO service restarted while this conversation had pending work. "
        "No new turn was started automatically."
    )
    if summary_lines:
        items_block = "\n".join(summary_lines)
        return (
            f"{header}\n\n"
            f"Pending items waiting for you:\n{items_block}\n\n"
            "Send a message when you are ready to continue with these pending items."
        )
    if interrupted:
        return (
            f"{header}\n\n"
            "Your previous reply was interrupted before it finished. "
            "Send a message or retry when you are ready to continue."
        )
    return header


def _append_marker_message(
    app: Any,
    sid: str,
    text: str,
    *,
    boot_id: str,
    restarted_at: str,
    pending_count: int,
) -> str:
    """Append a visible ``role='system'`` restart marker to ``sid``'s transcript."""
    from clio_agent.gact.events import _publish_transcript_event
    from clio_agent.gact.parts import Part
    from clio_agent.gact.runtime.globals import _new_message_id
    from clio_agent.gact.session_store import _append_session_message
    from clio_agent.gact.types import Message

    message = Message(
        id=_new_message_id("sys"),
        session_id=sid,
        role="system",
        created_at=restarted_at,
        updated_at=restarted_at,
        parts=[Part(type="text", text=text)],
        metadata={
            RESTART_MARKER_KEY: True,
            "boot_id": boot_id,
            "restarted_at": restarted_at,
            "pending_count": pending_count,
        },
    )
    _append_session_message(app, sid, message)
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        _publish_transcript_event(
            bus,
            sid,
            "message.created",
            {"message": message.model_dump(mode="json")},
        )
    return message.id


def hold(
    app: Any,
    sid: str,
    *,
    boot_id: str,
    restarted_at: str,
    interrupted: bool = False,
    emit_marker: bool = True,
) -> bool:
    """Hold ``sid`` after a restart and record a visible marker if work is pending.

    Idempotent per ``boot_id``: repeated calls during the same startup pass do not
    duplicate the marker message. Returns ``True`` when the session is held.
    """
    sessions = getattr(app.state, "sessions", None)
    history = getattr(app.state, "task_history", None)
    if sessions is None or history is None:
        return False
    session = sessions.get(sid)
    if session is None:
        return False
    pending = tuple(history.pending_mail(sid))
    if not pending and not interrupted:
        return False
    if any(is_post_boot_person_action(item, restarted_at) for item in pending):
        release(sessions, sid)
        return False

    existing = session.metadata.get(RESTART_HOLD_KEY)
    already_for_boot = isinstance(existing, dict) and existing.get("boot_id") == boot_id
    existing_count = int(existing.get("pending_count", 0)) if isinstance(existing, dict) else 0
    if already_for_boot and len(pending) <= existing_count:
        return True

    summary_lines = _build_pending_summary(history, pending)
    marker_id = str(existing.get("marker_message_id", "")) if already_for_boot else ""
    if emit_marker and not marker_id:
        try:
            marker_id = _append_marker_message(
                app,
                sid,
                _format_marker_text(summary_lines, interrupted=interrupted),
                boot_id=boot_id,
                restarted_at=restarted_at,
                pending_count=len(pending),
            )
        except Exception:  # noqa: BLE001 - hold must still engage even if transcript write fails
            logger.exception(
                "Restart marker write failed reason=restart_marker_write_failed session=%s",
                sid,
            )

    sessions.update(
        sid,
        metadata_patch={
            RESTART_HOLD_KEY: {
                "boot_id": boot_id,
                "restarted_at": restarted_at,
                "pending_count": len(pending),
                "pending_summary": summary_lines,
                "marker_message_id": marker_id,
                "recorded_at": now(),
            }
        },
    )
    return True


def holds(
    app: Any,
    sessions: Any,
    history: Any,
    sid: str,
    item: MailItem,
    *,
    boot_id: str,
    boot_started_at: str,
    recovering: bool = False,
) -> bool:
    """Whether ``item`` must wait for a post-boot person action after a restart.

    During startup recovery, every non-person-post-boot mail item waits so recovery
    notices cannot sneak in before ``obligations`` finishes marking affected sessions.
    After recovery, any session carrying :data:`RESTART_HOLD_KEY` (or any mail created
    before ``boot_started_at``) waits until a post-boot person action arrives.
    """
    if is_post_boot_person_action(item, boot_started_at):
        release(sessions, sid)
        return False
    if recovering:
        return True
    session = sessions.get(sid)
    if session is None:
        return False
    held = bool(session.metadata.get(RESTART_HOLD_KEY))
    pre_boot_mail = bool(item.created_at and item.created_at < boot_started_at)
    if not held and not pre_boot_mail:
        return False
    pending = history.pending_mail(sid)
    if any(is_post_boot_person_action(p, boot_started_at) for p in pending):
        release(sessions, sid)
        return False
    if not held and pre_boot_mail:
        # Safety net: pre-restart mail reached eligible() without startup marking it.
        hold(
            app,
            sid,
            boot_id=boot_id,
            restarted_at=boot_started_at,
            emit_marker=False,
        )
    return True
