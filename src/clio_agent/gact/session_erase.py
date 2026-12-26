"""Erase every store a deleted conversation owns.

Deleting a conversation removed its record, messages, scratch and tool output, but the
stores keyed by its id stayed: the semantic trace file, the ARC scope records (event
log, task lanes, search companions), its history-search digest, response ratings, task
index rows, artifact lineage steps and its plan file. A later conversation's history
search, file search or agent could still find them. :func:`erase_session_stores` removes
each, in an order that reads what it needs before what it reads is erased.

It runs before the conversation's record is deleted, clio-core stores first. A store
that refuses stops the erase with the typed :class:`SessionEraseError` (served as a 503
with ``recoverable: true``): the conversation is kept, its events are persisted again,
and repeating the delete finishes the erase (every step is idempotent). If the
final record write times out, only the row and index can be restored; earlier
erasures are not undone.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent import paths
from clio_agent.arc.batch_put import PutRecord
from clio_agent.arc.session_erase import erase_arc_session, keep_arc_session
from clio_agent.errors import ClioError
from clio_agent.gact import recall_index as recall
from clio_agent.gact.plan_mode import recorded_plan_file
from clio_agent.gact.session_records import KIND as SESSION_RECORDS
from clio_agent.gact.session_records import WRITE_FAILED_REASON, SessionDeleteWriteError
from clio_agent.gact.task_index_records import (
    LOOKUP_KIND,
    handle_row,
    list_row,
    members_row,
    record_key,
    session_row,
    task_open_row,
)
from clio_agent.gact.transcript_file import TranscriptEraseError
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

__all__ = [
    "SessionEraseError",
    "erase_session_record",
    "erase_session_stores",
    "forget_recall_session",
]

ERASE_FAILED_REASON = "session_erase_failed"


class SessionEraseError(TranscriptEraseError):
    """A store did not confirm erasing a conversation.

    A :class:`TranscriptEraseError` so the delete seam's 503 handler serves it.
    """

    def __init__(self, session_id: str, store: str, cause: BaseException) -> None:
        target = "session record and index" if store == SESSION_RECORDS else f"{store} records"
        ClioError.__init__(
            self,
            f"erasing the {target} of session {session_id!r} failed: {cause}",
            error_type=ERASE_FAILED_REASON,
            details={"session_id": session_id, "store": store, "cause": type(cause).__name__},
        )
        self.session_id = session_id
        self.store = store


def erase_session_record(app: "FastAPI", session_id: str) -> bool:
    """Delete the final record off-loop, reporting only a lost storage receipt."""
    try:
        return app.state.sessions.delete(session_id)
    except SessionDeleteWriteError as exc:
        keep_arc_session(getattr(app.state, "arc", None), session_id)
        error = SessionEraseError(session_id, SESSION_RECORDS, exc.failure)
        error.details.update(
            reason=WRITE_FAILED_REASON, restore_unconfirmed=exc.restore_error is not None
        )
        if exc.restore_error is not None:
            error.details["restore_detail"] = str(exc.restore_error)
        stream_audit(ERASE_FAILED_REASON, **error.details, error=str(exc.failure)[:300])
        logger.warning("%s details=%s", ERASE_FAILED_REASON, error.details, exc_info=True)
        raise error from exc


def erase_session_stores(
    app: "FastAPI", session_id: str, session: Any, workspace_id: str
) -> dict[str, Any]:
    """Remove what ``session_id`` left in every per-conversation store.

    ``session`` is the conversation's record, read before it is deleted (its plan
    file is recorded on it). Returns each store's count.

    Raises:
        SessionEraseError: A store refused; the stores after it were not erased.
    """
    arc = getattr(app.state, "arc", None)
    erasers: list[tuple[str, Callable[[], Any]]] = [
        # clio-core. The task lane is read before the ARC records go.
        ("task_index", lambda: _erase_task_index(app, session_id)),
        ("artifact_index", lambda: _erase_artifact_index(app, session_id)),
        ("recall_index", lambda: _erase_recall(app, session_id)),
        ("response_feedback", lambda: _erase_feedback(arc, session_id)),
        ("arc_records", lambda: erase_arc_session(arc, session_id) if arc else 0),
        # Files.
        ("semantic_trace", lambda: _erase_trace(app, session_id)),
        ("plan_file", lambda: _erase_plan_files(app, session_id, session, workspace_id)),
        ("mcp_app_frames", lambda: _erase_mcp_app_frames(app, session_id)),
        # Its schedules would go on firing into a conversation that is not there.
        ("schedules", lambda: app.state.schedules.delete_for_session(session_id)),
    ]
    report: dict[str, Any] = {}
    for store, erase in erasers:
        try:
            report[store] = erase()
        except Exception as exc:
            keep_arc_session(arc, session_id)
            stream_audit(
                ERASE_FAILED_REASON,
                reason=ERASE_FAILED_REASON,
                store=store,
                session_id=session_id,
                error=repr(exc)[:300],
            )
            logger.warning(
                "%s store=%s session=%s error=%r erased=%s",
                ERASE_FAILED_REASON,
                store,
                session_id,
                exc,
                report,
            )
            raise SessionEraseError(session_id, store, exc) from exc
    logger.info("session_erased session=%s stores=%s", session_id, report)
    return report


# ---- task index ------------------------------------------------------------ #


def _erase_task_index(app: "FastAPI", session_id: str) -> int:
    """Delete the conversation's lookup and open rows and take it out of its tree."""
    history = getattr(app.state, "task_history", None)
    if history is None:
        return 0
    index = history.index
    with history._lock:
        handles = history.session_handles(session_id)
        row = index._session(session_id)
        root = str(row["root"]) if row and row.get("root") else session_id
        human = str(row.get("human_id") or "") if row else ""
        names = {session_row(session_id, "", "")[0]}
        for handle in handles:
            names.add(handle_row(handle, "", "", "", "")[0])
            names.add(list_row("wait.", handle, [])[0])
        if root == session_id:
            names.add(members_row(session_id, [])[0])
        for name in names:
            index.store.delete(LOOKUP_KIND, name)
        if root != session_id:
            members = [m for m in index.members(root) if m not in (session_id, root)]
            index.put_lookup(members_row(root, members))
        elif human:
            roots = [r for r in index.rows("hum.", human) if r != session_id]
            index.put_lookup(list_row("hum.", human, roots))
        key = record_key(session_id)
        owned = {task_open_row(handle, "", "", "", "")[0] for handle in handles}
        prefixes = (f"m~{key}~", f"d~{key}~")
        closed = [
            name
            for name, value in index.open_records()
            if name in owned or name.startswith(prefixes) or value.get("session_id") == session_id
        ]
        for name in closed:
            index.delete_open(name)
        with history.read_view():
            index.clear_caches()
            history.trees.invalidate(root, session_id)
    return len(names) + len(closed)


# ---- artifact lineage ------------------------------------------------------ #


def _erase_artifact_index(app: "FastAPI", session_id: str) -> int:
    from clio_agent.gact.artifacts.change_tracking import forget_session  # noqa: PLC0415

    forget_session(app, session_id)
    registry = getattr(app.state, "artifact_registry", None)
    backend = getattr(registry, "_backend", None)
    if registry is None or backend is None:
        return 0
    with registry._lock:  # the registry's own lock, as its readers take it
        return int(backend.forget_session(session_id))


# ---- history search -------------------------------------------------------- #


def _erase_recall(app: "FastAPI", session_id: str) -> bool:
    index = recall.recall_index_of(app)
    return forget_recall_session(index, session_id) if index is not None else False


def forget_recall_session(index: recall.RecallIndex, session_id: str) -> bool:
    """Drop a deleted conversation's digest and marker; it is never rebuilt again.

    A rebuild running meanwhile drops it under the bucket lock (``_forgotten``).
    Returns whether a stored digest was removed.
    """
    with index._mark_lock(session_id):
        with index._cond:
            index._forgotten.add(session_id)
            index._dirty.discard(session_id)
            index._marked.discard(session_id)
            for pending in (index._due, index._retire, index._epoch, index._inflight):
                pending.pop(session_id, None)
        bucket = recall.bucket_of(session_id)
        with index._bucket_locks[bucket]:
            held = index._read_bucket(bucket, rewriting=True)
            removed = held.pop(session_id, None) is not None
            if removed:
                encoded = recall._BUCKET_ENCODER.encode(held)
                index._store.put_many(recall.KIND, [PutRecord(bucket, encoded)])
        index._store.delete(recall.KIND, recall._DIRTY + session_id)
    return removed


# ---- semantic trace and ratings -------------------------------------------- #


def _erase_trace(app: "FastAPI", session_id: str) -> int:
    backend = getattr(app.state, "semantic_trace_backend", None)
    forget = getattr(backend, "forget_session", None)
    return 1 if callable(forget) and forget(session_id) else 0


def _erase_feedback(arc: Any, session_id: str) -> int:
    ledger = getattr(arc, "response_feedback", None)
    return int(ledger.forget_session(session_id)) if ledger is not None else 0


# ---- plan file -------------------------------------------------------------- #


def _owned_plan_dirs(app: "FastAPI", workspace_id: str) -> list[Path]:
    from clio_agent.gact.runtime.grant_resolver import plans_dir  # noqa: PLC0415

    owned = [plans_dir().resolve(strict=False)]
    workspaces = getattr(app.state, "workspaces", None)
    workspace = workspaces.get(workspace_id) if workspaces is not None and workspace_id else None
    root = str(getattr(workspace, "root_path", "") or "").strip()
    if root:
        owned.append((paths.workspace_state_dir(root) / "plans").resolve(strict=False))
    return owned


def _erase_plan_files(app: "FastAPI", session_id: str, session: Any, workspace_id: str) -> int:
    """Delete the conversation's plans in CLIO's own plan folders, never elsewhere.

    The recorded plan file is deleted when it lies in an owned folder; a plan the
    conversation wrote under an earlier title is found by its session-id tail.
    """
    owned = _owned_plan_dirs(app, workspace_id)
    found: set[Path] = set()
    recorded = recorded_plan_file(session)
    if recorded:
        path = Path(recorded).resolve(strict=False)
        if path.parent in owned:
            found.add(path)
    tail = session_id.rsplit("_", 1)[-1].lower()
    if tail:
        for folder in owned:
            if folder.is_dir():
                found.update(folder.glob(f"*-{tail}.md"))
                found.update(folder.glob(f"{tail}.md"))
    removed = 0
    for path in found:
        try:
            path.unlink()
        except FileNotFoundError:
            continue
        removed += 1
    return removed


def _erase_mcp_app_frames(app: "FastAPI", session_id: str) -> int:
    from clio_agent.gact.mcp_app_closed_views import erase_session_app_frames  # noqa: PLC0415

    return erase_session_app_frames(app, session_id)
