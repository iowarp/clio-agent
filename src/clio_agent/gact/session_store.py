"""Session message-ledger + context-file helpers (#714).

Behavior-preserving extraction from :mod:`clio_agent.gact.app`. This module owns
the cohesive cluster that persists a session's *conversation state* across the
two places it lives:

* **In-memory + durable message store** -- ``app.state.messages`` (hot copy) plus
  the write-through :class:`~clio_agent.gact.messages.MessageStore` on disk (absent
  with ``transcript.file`` off, :mod:`clio_agent.gact.transcript_file`) and the
  ``message_part`` atoms. The ``_append/_extend/_replace/_delete_session_messages``
  helpers keep them in lock step.
* **Context-file attachments** -- the ``app.state.context_files`` ledger keyed by
  session id, loaded from / flushed to ``app.state.context_files_path``.

It also exposes ``_release_session_arc`` (drop a closed session's hot ARC
footprint). Earlier turns reach the model through the agent's clio-core projection
(:mod:`clio_agent.gact.agents.clio_react_record`), never through the prompt.

The reader-less per-workspace session/message mirror was DELETED in #771 (zero
readers in ``src/`` or gact-tui; #737 direction is fewer materializations, not
more). ``resolve_workspace_storage_root`` still resolves the ``storage_root``
wire field in :mod:`clio_agent.gact.workspaces`; nothing is written under it.

The module imports only leaves (stdlib + :mod:`clio_agent.gact.messages` for the
durable store); it never imports :mod:`clio_agent.gact.app` at module top. ``app``
is always passed explicitly so handlers never close over ``build_app`` locals.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.platform_paths import atomic_write_text
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.arc.task_types import MailItem
    from clio_agent.gact.task_history import TaskHistory
    from clio_agent.gact.types import ErrorInfo, Message

logger = logging.getLogger(__name__)
# ------------------------------------------------------------------------- #
# Session message ledger (in-memory + durable) #
# ------------------------------------------------------------------------- #


def project_committed_feedback(
    history: "TaskHistory", session_id: str, messages: list["Message"]
) -> None:
    """Derive delivery display from Core's pending inputs, without rewriting accepted bodies.

    ``pending_steer`` stays true only while the message is still a pending input in the
    recipient index -- the truth ``GET .../pending-steers`` reads. A promoted queued
    message keeps its queue item's identity in the mailbox while the message carries
    ``client_message_id``, so the message id is matched against the input's message,
    never assumed to be the mail item id.
    """
    pending = [message for message in messages if message.metadata.get("pending_steer") is True]
    if not pending:
        return
    still = pending_input_message_ids(history, session_id)
    for message in pending:
        if message.id not in still:
            message.metadata = {**message.metadata, "pending_steer": False}


def pending_input_message_ids(history: "TaskHistory", session_id: str) -> set[str]:
    """Message ids of accepted person inputs not yet given to the model (nor withdrawn)."""
    return set(pending_input_messages(history, session_id).values())


def pending_input_messages(history: "TaskHistory", session_id: str) -> dict[str, str]:
    """Map pending mail keys to transcript ids, excluding unpromoted drafts."""
    ids: dict[str, str] = {}
    for item in history.pending_mail(session_id):
        if item.kind not in {"human", "composer"} or item.delivery == "queued":
            continue
        if item.kind == "human":
            ids[item.id] = item.id
            continue
        content = history.read_content(item.content)
        if isinstance(content, dict) and content.get("message_id"):
            ids[item.id] = str(content["message_id"])
    return ids


def restore_pending_mail_messages(app: "FastAPI", history: "TaskHistory") -> None:
    """Repair accepted pending feedback at startup without acknowledging or executing it.

    Admission remains closed while this runs. Unpromoted drafts have no accepted
    message body; withdrawals are absent from the Core pending-recipient index.
    Reuse the transcript writer so repair survives resident-ledger eviction.
    """
    for sid in history.pending_sessions():
        project_accepted_mail_messages(app, history, sid, history.pending_mail(sid))


def project_accepted_mail_messages(
    app: "FastAPI", history: "TaskHistory", sid: str, items: tuple["MailItem", ...]
) -> None:
    """Repair selected accepted input through the transcript owner, without acknowledgement."""
    from clio_agent.gact.storage.drafts import retain_message_sources
    from clio_agent.gact.transcript_projection import ensure_accepted_message
    from clio_agent.gact.types import Message

    # Online repair and human acceptance must not replace each other's transcript rows.
    with history.serialized():
        if app.state.sessions.get(sid) is None:
            return
        accepted: dict[str, Message] = {}
        for item in items:
            if item.kind not in {"human", "composer"}:
                continue
            if item.recipient_session != sid:
                raise ValueError("Accepted feedback belongs to another recipient")
            if history.mail_withdrawn(sid, item.id):
                continue
            content = history.read_content(item.content)
            if not isinstance(content, dict):
                continue
            legacy = content.get("legacy")
            if (
                item.kind == "human"
                and isinstance(legacy, dict)
                and content.get("message") is None
                and isinstance(content.get("text"), str)
            ):
                # Older mail retained text rather than a typed transcript envelope.
                # Project that confirmed body; this does not acknowledge its input.
                message = Message.model_validate(
                    {
                        "id": content.get("message_id") or item.id,
                        "session_id": sid,
                        "role": "user",
                        "created_at": item.created_at,
                        "updated_at": item.created_at,
                        "metadata": legacy.get("metadata") or {},
                        "parts": [
                            {"id": item.id + ":text", "type": "text", "text": content["text"]}
                        ],
                    }
                )
            elif "message" in content:
                message = Message.model_validate(content["message"])
            else:
                continue
            if (
                not message.id
                or message.session_id != sid
                or message.role != "user"
                or content.get("message_id") != message.id
                or not item.sender_human
            ):
                raise ValueError("Pending feedback transcript identity differs from its Core owner")
            previous = accepted.get(message.id)
            if previous is not None and previous != message:
                raise ValueError(
                    "Pending feedback reused a transcript identity with changed content"
                )
            accepted[message.id] = message
        if not accepted:
            return
        for message in sorted(accepted.values(), key=lambda row: row.created_at):
            ensure_accepted_message(app, sid, message)
            retain_message_sources(app, message)


def _append_session_message(
    app: "FastAPI", session_id: str, message: "Message", *, atoms_minted: bool = False
) -> None:
    """Append one chronological message to memory and disk.

    ``atoms_minted=True`` (#1334): the caller persists the message's ARC atoms itself,
    off the loop thread (the turn's minter / off-loop setup); only the in-memory ledger
    and the local message store are written here. Explicit, never inferred.
    """
    append_confirmed_message(app, session_id, message, atoms_minted=atoms_minted)


def append_confirmed_message(
    app: "FastAPI", session_id: str, message: "Message", *, atoms_minted: bool = False
) -> bool:
    """Append through the ledger owner and distinguish a withdrawn transcript write."""

    from clio_agent.gact.a2ui_surface_index import tracking_write
    from clio_agent.gact.restart_interruptions import settle_restart_interruption
    from clio_agent.gact.transcript_projection import canonical_log_arc
    from clio_agent.gact.transcript_recording import project_message, record_message

    arc = canonical_log_arc(app)
    if arc is None:
        raise RuntimeError("Transcript recording requires the canonical Core store")
    settle_restart_interruption(app, session_id)  # never append after a dangling turn
    with tracking_write(app, session_id, message):
        recording = "recorded" if atoms_minted else record_message(arc, session_id, message)
        if recording == "withdrawn":
            return False
        project_message(app, session_id, message, newly_recorded=recording == "recorded")
    from clio_agent.gact.storage.drafts import retain_message_sources

    retain_message_sources(app, message)
    return True


def restart_error_info(session_id: str, turn_id: str, *, resuming: bool = False) -> "ErrorInfo":
    """The typed reason a turn the restart interrupted carries (``server_restart_interrupted``).

    ``resuming``: the restart's recovery continues this turn by itself
    (:mod:`clio_agent.gact.conversation_recovery`), so the row says so and is not
    offered for retry, which would ask for the same work again (CC-O1).
    """

    from clio_agent.gact.types import ErrorInfo  # noqa: PLC0415

    details: dict[str, object] = {
        "reason": "server_restart_interrupted",
        "session_id": session_id,
        "turn_id": turn_id,
    }
    if resuming:
        details["resuming"] = True
    return ErrorInfo(
        error="server_restart_interrupted",
        message=(
            "The agent service restarted before this response completed. "
            + (
                "It is continuing from where it stopped."
                if resuming
                else "Your request was preserved and can be retried."
            )
        ),
        details=details,
        recoverable=not resuming,
    )


def _interrupted_assistant_row(
    app: "FastAPI", session_id: str, last_user_message: "Message", *, resuming: bool = False
) -> "Message":
    """Build the typed interrupted-turn row a crashed-mid-turn session gets.

    #1334 review round (Fable, F2): a synthetic empty row here would DESTROY a
    partial answer the crashed turn already streamed and sealed onto the atom
    lane (owner rule: deleting a vehicle keeps the feature — reload already
    surfaces that partial as a typed ``stop_reason="incomplete"`` message,
    ``metadata.transcript_incomplete`` named, via
    :func:`~clio_agent.gact.part_atoms.reproduce_message_wire`). When the lane
    holds that trailing incomplete assistant message, this reuses it VERBATIM
    (id/turn_id/created_at/parts/metadata — ``transcript_incomplete`` stays) and
    only overlays the restart's ``stop_reason``/``error_info``, so the streamed
    text survives. Only a session whose lane has no such message (the crash hit
    before the first part ever sealed) falls back to the empty synthetic row.

    Either row also gets a ``tool_call`` part for each call of the turn that started
    and whose outcome was never recorded (typed ``tool_outcome_unrecorded``), so the
    transcript reports it as unknown rather than leaving it out
    (:mod:`clio_agent.gact.interrupted_tool_calls`).
    """

    from clio_agent.gact.interrupted_tool_calls import (  # noqa: PLC0415 - lazy: keep leaf
        with_unrecorded_calls,
    )
    from clio_agent.gact.runtime.globals import _iso_from_epoch, _new_message_id  # noqa: PLC0415
    from clio_agent.gact.transcript_projection import (  # noqa: PLC0415 - lazy: keep leaf
        assemble_session_messages,
        has_atoms,
    )

    now = time.time()
    turn_id = last_user_message.turn_id or last_user_message.id
    error_info = restart_error_info(session_id, turn_id, resuming=resuming)

    arc = getattr(app.state, "arc", None)
    recorded = arc is not None and getattr(arc, "_segments", None) is not None
    if recorded:
        try:
            lane_has_atoms = has_atoms(arc, session_id)
        except OSError:
            lane_has_atoms = False
        if lane_has_atoms:
            assembled = assemble_session_messages(arc, session_id)
            trailing = assembled[-1] if assembled else None
            if (
                trailing is not None
                and trailing.role == "assistant"
                and trailing.stop_reason == "incomplete"
            ):
                return with_unrecorded_calls(arc, session_id, turn_id, trailing).model_copy(
                    update={"stop_reason": "error", "error_info": error_info}
                )

    from clio_agent.gact.types import Message  # noqa: PLC0415

    row = Message(
        id=_new_message_id("asst"),
        turn_id=turn_id,
        session_id=session_id,
        role="assistant",
        created_at=_iso_from_epoch(now),
        updated_at=_iso_from_epoch(now),
        stop_reason="error",
        error_info=error_info,
        parts=[],
    )
    return with_unrecorded_calls(arc, session_id, turn_id, row) if recorded else row


def _extend_session_messages(
    app: "FastAPI",
    session_id: str,
    messages: list["Message"],
) -> None:
    """Append several chronological messages to memory and disk."""

    for message in messages:
        _append_session_message(app, session_id, message)


def _replace_session_messages(
    app: "FastAPI",
    session_id: str,
    messages: list["Message"],
    *,
    atoms_minted: bool = False,
) -> None:
    """Replace one session's message ledger in memory and disk.

    ``atoms_minted=True`` (#1334): the caller re-materializes the atom lane itself, off
    the loop thread; see :func:`_append_session_message`.
    """

    from clio_agent.gact.a2ui_surface_index import surface_index, tracking_write
    from clio_agent.gact.part_atoms import MESSAGE_PART_SCOPE
    from clio_agent.gact.restart_interruptions import settle_restart_interruption
    from clio_agent.gact.transcript_projection import canonical_log_arc, on_ledger_replaced

    arc = canonical_log_arc(app)
    if arc is None:
        raise RuntimeError("Transcript mutation requires the canonical Core store")
    settle_restart_interruption(app, session_id)  # no-op inside the settle's own replace
    with (
        tracking_write(app, session_id),
        arc._segments._lock_for(session_id, MESSAGE_PART_SCOPE),
    ):
        if not atoms_minted:
            on_ledger_replaced(app, session_id, list(messages))
        index = surface_index(app)
        if index is not None:
            index.note_replaced(session_id, list(messages))
        app.state.messages[session_id] = list(messages)
        store = getattr(app.state, "message_store", None)
        if store is not None:
            try:
                store.replace_session(session_id, list(messages))
            except (OSError, RuntimeError, ValueError):
                logger.exception(
                    "Transcript cache lag after Core replacement session=%s", session_id
                )


def _delete_session_messages(app: "FastAPI", session_id: str) -> None:
    """Remove one session's message ledger from clio-core, memory and disk.

    clio-core goes FIRST (#737 S5: the canonical atom lane and its op lane; ARC memory
    is untouched here, ``gact_visible_transcript_only``, as ``/clear`` keeps the
    session; deleting the session then erases its ARC records too,
    :mod:`clio_agent.gact.session_erase`). When it cannot finish, the typed
    :class:`~clio_agent.gact.transcript_file.TranscriptEraseError` propagates before
    anything else is removed: the caller keeps the session and a retry finishes the
    erase -- the transcript is never left behind in clio-core silently.

    Then the resident set's non-materializing :meth:`~clio_agent.gact.resident_ledgers.ResidentLedgerSet.discard`
    when available, so deleting an EVICTED session does not rehydrate its (possibly
    huge) ledger from disk just to drop it — which would also emit a misleading
    ``rehydrate`` audit row and transiently count the doomed ledger against the byte
    cap, evicting warm sessions to make room for one deleted immediately after. Falls
    back to ``pop`` for a plain-dict ``app.state.messages`` (older/test wiring).

    Raises:
        TranscriptEraseError: clio-core did not finish erasing the transcript.
    """

    from clio_agent.gact.a2ui_surface_index import (  # noqa: PLC0415 - lazy: keep leaf
        surface_index,
        tracking_write,
    )
    from clio_agent.gact.transcript_projection import (  # noqa: PLC0415 - lazy: keep leaf
        on_ledger_deleted,
    )

    with tracking_write(app, session_id):
        on_ledger_deleted(app, session_id)
        index = surface_index(app)
        if index is not None:
            index.note_cleared(session_id)
    messages = app.state.messages
    discard = getattr(messages, "discard", None)
    if callable(discard):
        discard(session_id)
    else:
        messages.pop(session_id, None)
    store = getattr(app.state, "message_store", None)
    if store is not None:
        try:
            store.delete_session(session_id)
        except (OSError, RuntimeError):
            logger.exception("Transcript cache lag after Core erase session=%s", session_id)


def _release_session_arc(app: "FastAPI", session_id: str) -> None:
    """Release a closed session's hot footprint from ARC (best-effort).

    Persistence is write-through, so this only drops the in-memory cache/index
    copies; it never deletes durable records (a deleted session's are erased before
    its record goes, :mod:`clio_agent.gact.session_erase`). Keeps an idle server from
    pinning every closed session's objects in the never-evicted hot path.
    """

    arc = getattr(app.state, "arc", None)
    if arc is None:
        return
    release = getattr(arc, "release_session", None)
    if release is None:
        return
    try:
        released = release(session_id)
    except Exception as exc:  # noqa: BLE001 - lifecycle cleanup must never fail a request
        trace.event(
            "SESSION-ARC",
            "release_session(%s) failed (best-effort): %s",
            session_id,
            exc,
        )
        return
    if isinstance(released, dict):
        pending = int(released.get("inflight_pending", 0) or 0)
        trace.event(
            "SESSION-ARC",
            "arc_released session=%s cache=%s index=%s segments=%s inflight_pending=%s",
            session_id,
            released.get("cache", 0),
            released.get("index", 0),
            released.get("segments", 0),
            pending,
        )
        if pending > 0:
            logger.warning(
                "session_delete: release_session left inflight_pending=%d session=%s "
                "reason=inflight_drain_timeout (#867)",
                pending,
                session_id,
            )


# ------------------------------------------------------------------------- #
# Context-file attachments ledger #
# ------------------------------------------------------------------------- #


def _load_context_files(path: Path | None) -> dict[str, dict[str, dict[str, Any]]]:
    """Load persisted context-file attachments keyed by session id."""

    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unreadable session store yields empty state
        return {}
    sessions = data.get("sessions", {}) if isinstance(data, Mapping) else {}
    if not isinstance(sessions, Mapping):
        return {}
    loaded: dict[str, dict[str, dict[str, Any]]] = {}
    for sid, rows in sessions.items():
        if not isinstance(rows, Mapping):
            continue
        bucket: dict[str, dict[str, Any]] = {}
        for path_key, row in rows.items():
            if not isinstance(row, Mapping):
                continue
            path_value = str(row.get("path") or path_key or "").strip()
            if not path_value:
                continue
            bucket[path_value] = dict(row) | {"path": path_value}
        if bucket:
            loaded[str(sid)] = bucket
    return loaded


def _flush_context_files(app: "FastAPI") -> None:
    """Persist the current context-file ledger, if persistence is configured."""

    path = getattr(app.state, "context_files_path", None)
    if path is None:
        return
    # Staged, fsynced, then replaced: a crash can't leave a partial ledger.
    atomic_write_text(
        Path(path), json.dumps({"sessions": app.state.context_files}, indent=2, sort_keys=True)
    )


def _inherit_session_context_files(
    app: "FastAPI", parent_session_id: str, child_session_id: str
) -> None:
    """Copy a parent's immutable attachment ledger into a new child session."""

    parent_files = app.state.context_files.get(parent_session_id, {}) or {}
    if not parent_files:
        return
    app.state.context_files[child_session_id] = {
        str(path): dict(row) for path, row in parent_files.items()
    }
    _flush_context_files(app)


def _delete_session_context_files(app: "FastAPI", session_id: str) -> None:
    """Remove one session's context-file ledger from memory and disk."""

    if session_id in app.state.context_files:
        app.state.context_files.pop(session_id, None)
        _flush_context_files(app)
