"""After a backend restart, pre-boot queued mail waits without auto-starting a turn.

A backend restart must never spend on the person's behalf by starting an agent turn
automatically from work that was already queued before boot (or by auto-resuming a
turn that was mid-flight when the service stopped). At the same time, long-running
studies must not stall after a restart once new post-boot events arrive:

* Every session with pending mail or an interrupted assignment at startup is marked
  with :data:`RESTART_HOLD_KEY` in ``session.metadata`` (recording the snapshot of
  ``held_mail_ids`` present at boot) and receives one visible ``role="system"``
  transcript marker explaining that the service restarted and what is waiting.
* While the mark stands, pre-boot queued items do not start a turn on their own.
* As soon as a person acts or any new post-boot event arrives that would normally
  wake the conversation (such as a background job finishing after boot, a schedule,
  or a message), the hold clears and the turn wakes once carrying both the held
  pre-boot items and the new event together.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Any

from clio_agent.arc.task_types import MailItem
from clio_agent.gact.native_work import now
from clio_agent.gact.task_interruption_messages import (
    describe_task_subject,
    humanize_task_message,
    is_legacy_jargon_notice,
    read_submission_arguments,
)

if TYPE_CHECKING:
    from clio_agent.gact.types import Message

logger = logging.getLogger(__name__)

#: Session metadata key holding the active restart-hold record ("" when cleared).
RESTART_HOLD_KEY = "restart_hold"
#: Session metadata key recording the boot_id whose restart hold was released.
RESTART_HOLD_RELEASED_KEY = "restart_hold_released_boot"
#: Transcript message metadata key identifying a restart-hold marker row.
RESTART_MARKER_KEY = "restart_marker"

_FALLBACK_DESCRIPTIONS: dict[str, str] = {
    "attention": "A background task sent a notice.",
    "task_result": "A background task finished.",
    "task_progress": "A background task reported progress.",
    "task_change": "A background task changed status.",
    "human": "A queued message is waiting.",
    "composer": "A queued draft message is waiting.",
    "schedule": "A scheduled run is waiting.",
    "loop": "A recurring loop run is waiting.",
    "goal": "A goal check is waiting.",
    "hook": "A hook event is waiting.",
    "control": "A task control update is waiting.",
    "peer": "A message from another conversation is waiting.",
    "delegation": "A delegated task is waiting.",
    "question_answer": "An answer to a question is waiting.",
    "approval": "An approval update is waiting.",
    "a2ui": "An interface action is waiting.",
    "spotter": "A note is waiting.",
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


def predates_boot(item: MailItem, boot_started_at: str) -> bool:
    """Whether ``item`` was accepted before this backend started: a restart left it."""
    return not item.created_at or item.created_at < boot_started_at


def is_post_boot_wake(
    item: MailItem,
    *,
    boot_started_at: str,
    held_mail_ids: Collection[str],
) -> bool:
    """Whether ``item`` arrived after boot and is not one of the held pre-boot items."""
    if item.id in held_mail_ids:
        return False
    return bool(item.created_at and item.created_at >= boot_started_at)


def undo_start(messages: Sequence[Message], count: int) -> int:
    """Where undoing the last ``count`` messages begins in ``messages``.

    A restart notice is not one of them: recovery may add it while an undo waits, and
    the undo would then remove the notice instead of the reply the person meant. A
    notice after that point goes with it.
    """
    for index in range(len(messages) - 1, -1, -1):
        count -= not (messages[index].metadata or {}).get(RESTART_MARKER_KEY)
        if count <= 0:
            return index
    return 0


def is_held(sessions: Any, sid: str) -> bool:
    """Whether ``sid`` is currently held waiting after a restart."""
    session = sessions.get(sid)
    return bool(session is not None and session.metadata.get(RESTART_HOLD_KEY))


def release(sessions: Any, sid: str, *, boot_id: str = "") -> None:
    """Clear the restart hold for ``sid`` once a person acts or post-boot work wakes it."""
    session = sessions.get(sid)
    if session is None:
        return
    patch: dict[str, Any] = {}
    if session.metadata.get(RESTART_HOLD_KEY):
        patch[RESTART_HOLD_KEY] = ""
    if boot_id and session.metadata.get(RESTART_HOLD_RELEASED_KEY) != boot_id:
        patch[RESTART_HOLD_RELEASED_KEY] = boot_id
    if patch:
        sessions.update(sid, metadata_patch=patch)


def _describe_item(history: Any, item: MailItem) -> str:
    """One short, plain-language line describing what happened for a pending item."""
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
    if item.handle:
        try:
            task = history.task_snapshot(item.handle)
        except Exception:  # noqa: BLE001 - best-effort summary only
            task = None
        if task is not None:
            if not detail or is_legacy_jargon_notice(detail):
                upgraded = humanize_task_message(history, task, detail)
                if upgraded:
                    detail = upgraded
                elif item.kind == "task_result":
                    args = read_submission_arguments(history, task)
                    subject = describe_task_subject(task, args)
                    status_words = task.status.replace("_", " ")
                    detail = f"{subject} {status_words} before the restart."
    if len(detail) > 240:
        detail = detail[:237].rstrip() + "..."
    if detail:
        return f"- {detail}"
    fallback = _FALLBACK_DESCRIPTIONS.get(item.kind, "A pending update is waiting.")
    return f"- {fallback}"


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
        "CLIO restarted while work in this conversation was still in progress, "
        "so it paused here instead of continuing on its own."
    )
    if summary_lines:
        items_block = "\n".join(summary_lines)
        return (
            f"{header}\n\n"
            f"From before the restart:\n{items_block}\n\n"
            "Send a message whenever you want CLIO to continue."
        )
    if interrupted:
        return (
            "CLIO restarted while replying, so it paused here instead of continuing on its own.\n\n"
            "Send a message whenever you want CLIO to continue."
        )
    return header


def _upsert_marker_message(
    app: Any,
    sid: str,
    text: str,
    *,
    boot_id: str,
    restarted_at: str,
    pending_count: int,
    existing_marker_id: str = "",
) -> str:
    """Create or update the visible ``role='system'`` restart marker in ``sid``'s transcript.

    When an active hold already posted a restart marker (for example across consecutive
    restarts with the same held items, or when additional pre-boot items are discovered
    during the same startup), updates that marker in place instead of stacking a copy.
    """
    from clio_agent.gact.events import _publish_transcript_event
    from clio_agent.gact.parts import Part
    from clio_agent.gact.restart_interruptions import _read_transcript
    from clio_agent.gact.runtime.globals import _new_message_id
    from clio_agent.gact.session_store import _append_session_message, _replace_session_messages
    from clio_agent.gact.types import Message

    metadata = {
        RESTART_MARKER_KEY: True,
        "boot_id": boot_id,
        "restarted_at": restarted_at,
        "pending_count": pending_count,
    }
    parts = [Part(type="text", text=text)]
    bus = getattr(app.state, "bus", None)

    durable = list(_read_transcript(app, sid))
    match_idx: int | None = None
    if existing_marker_id:
        for idx in range(len(durable) - 1, -1, -1):
            if durable[idx].id == existing_marker_id:
                match_idx = idx
                break
    if (
        match_idx is None
        and durable
        and durable[-1].role == "system"
        and bool((durable[-1].metadata or {}).get(RESTART_MARKER_KEY))
    ):
        match_idx = len(durable) - 1

    if match_idx is not None:
        updated = durable[match_idx].model_copy(
            update={
                "created_at": restarted_at,
                "updated_at": restarted_at,
                "parts": parts,
                "metadata": metadata,
            }
        )
        durable[match_idx] = updated
        _replace_session_messages(app, sid, durable)
        if bus is not None:
            _publish_transcript_event(
                bus,
                sid,
                "message.updated",
                {"message": updated.model_dump(mode="json")},
            )
        return updated.id

    message = Message(
        id=_new_message_id("sys"),
        session_id=sid,
        role="system",
        created_at=restarted_at,
        updated_at=restarted_at,
        parts=parts,
        metadata=metadata,
    )
    _append_session_message(app, sid, message)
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

    Idempotent per ``boot_id`` and across consecutive restarts: repeated calls during
    the same startup pass or across back-to-back restarts while held update the
    existing marker in place rather than stacking duplicate notices. Returns ``True``
    when the session is held.
    """
    sessions = getattr(app.state, "sessions", None)
    history = getattr(app.state, "task_history", None)
    if sessions is None or history is None:
        return False
    session = sessions.get(sid)
    if session is None:
        return False
    from clio_agent.gact.session_export_active import TaskRollbackFilter

    rollback_filter = TaskRollbackFilter(app, history)
    pending = tuple(
        item for item in history.pending_mail(sid) if not rollback_filter.is_mail_discarded(item)
    )
    if not pending and not interrupted:
        return False
    if any(is_post_boot_person_action(item, restarted_at) for item in pending):
        release(sessions, sid, boot_id=boot_id)
        return False

    existing = session.metadata.get(RESTART_HOLD_KEY)
    already_for_boot = isinstance(existing, dict) and existing.get("boot_id") == boot_id
    existing_count = int(existing.get("pending_count", 0)) if isinstance(existing, dict) else 0
    if already_for_boot and len(pending) <= existing_count:
        return True

    summary_lines = _build_pending_summary(history, pending)
    existing_marker_id = (
        str(existing.get("marker_message_id", "")) if isinstance(existing, dict) else ""
    )
    marker_id = existing_marker_id
    if emit_marker:
        try:
            # Updating the marker rewrites the transcript from what was just read: a
            # message accepted in between would be lost, so acceptance waits.
            with history.serialized():
                marker_id = _upsert_marker_message(
                    app,
                    sid,
                    _format_marker_text(summary_lines, interrupted=interrupted),
                    boot_id=boot_id,
                    restarted_at=restarted_at,
                    pending_count=len(pending),
                    existing_marker_id=existing_marker_id,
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
                "held_mail_ids": [item.id for item in pending],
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
    """Whether ``item`` is held back from starting a turn by a restart hold.

    During startup recovery, only a person's post-boot action or a live delegation
    to an unheld conversation can wake it. Recovery notices must wait until startup
    finishes recording ``held_mail_ids``.
    After recovery, ONLY items that were pending at boot (in ``held_mail_ids`` or
    created before ``boot_started_at``) are held; any new post-boot event passes
    through normal eligibility and, when admitted, releases the hold and carries
    the held pre-boot items along in the same turn.
    """
    if is_post_boot_person_action(item, boot_started_at):
        return False
    if recovering:
        # Recovery runs behind the first reply, which may itself need this child.
        # Only spawn and follow-up produce delegation mail, never restart repair.
        return not (
            item.kind == "delegation"
            and item.handle
            and not predates_boot(item, boot_started_at)
            and not is_held(sessions, sid)
        )
    session = sessions.get(sid)
    if session is None:
        return False
    if session.metadata.get(RESTART_HOLD_RELEASED_KEY) == boot_id:
        return False
    existing = session.metadata.get(RESTART_HOLD_KEY)
    held = isinstance(existing, dict) and bool(existing)
    held_mail_ids = (
        frozenset(str(mid) for mid in existing.get("held_mail_ids") or ())
        if isinstance(existing, dict)
        else frozenset()
    )
    pre_boot_mail = bool(item.created_at and item.created_at < boot_started_at)
    if not held and not pre_boot_mail:
        return False
    if is_post_boot_wake(item, boot_started_at=boot_started_at, held_mail_ids=held_mail_ids):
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
