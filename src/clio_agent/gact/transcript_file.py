"""Optional JSON projection; canonical transcript reads and boot use Core.

Legacy source is retained once before normal admission. JSON failures never
replace Core content or become execution failures. A cold read during attach
or a busy canonical lane returns the existing retryable readiness error.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from clio_agent import conf
from clio_agent.errors import ClioError, ConfigError
from clio_agent.runtime.stream_audit import stream_audit

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.sessions import SessionStore
    from clio_agent.gact.types import Message

logger = logging.getLogger(__name__)

TRANSCRIPT_FILE_KEY = "transcript.file"
TRANSCRIPT_FILE_ENV = "CLIO_TRANSCRIPT_FILE"

#: Typed reasons carried by :class:`TranscriptNotReadyError`.
LANE_BUSY_REASON = "transcript_lane_busy"
STORE_NOT_ATTACHED_REASON = "transcript_store_not_attached"
STORE_UNAVAILABLE_REASON = "transcript_store_unavailable"
BOOT_FAILED_REASON = "transcript_boot_failed"
RECOVERY_UNAVAILABLE_REASON = "transcript_recovery_unavailable"


class TranscriptFileRequiredError(ConfigError):
    """``transcript.file: false`` was asked for in History mode (no clio-core)."""

    reason = "transcript_file_required"

    def __init__(self) -> None:
        super().__init__(
            "History mode keeps the transcript only in a file, so it cannot run with "
            "transcript.file: false. Set transcript.file: true (or unset "
            "CLIO_TRANSCRIPT_FILE), or install clio-core for this platform.",
            details={
                "reason": self.reason,
                "key": TRANSCRIPT_FILE_KEY,
                "env": TRANSCRIPT_FILE_ENV,
                "context_mode": "history",
            },
        )


class TranscriptNotReadyError(ClioError):
    """A transcript read cannot be served right now; retrying it will succeed.

    Raised on a loop thread while another writer holds the session's lane (a coroutine
    reads through :func:`~clio_agent.gact.transcript_reads.session_messages`, which
    waits instead), while the process ARC is not attached yet, or when a change must
    wait for a restart recovery that cannot finish. Served as a 503 with ``recoverable: true``.
    """

    def __init__(self, session_id: str, reason: str, message: str) -> None:
        super().__init__(
            message,
            error_type="transcript_not_ready",
            details={"session_id": session_id, "reason": reason},
        )
        self.session_id = session_id
        self.reason = reason


class TranscriptEraseError(ClioError):
    """A transcript erase failed before removing this session's record.

    Other sessions in the request may already be gone. Repeating the request
    finishes the erase (every step is idempotent). Served as a recoverable 503.
    """

    def __init__(self, session_id: str, cause: BaseException) -> None:
        details: dict[str, Any] = {"session_id": session_id, "cause": type(cause).__name__}
        if isinstance(cause, ClioError):
            details["stage"] = cause.details.get("stage")
        super().__init__(
            f"erasing the transcript of session {session_id!r} in clio-core failed: {cause}",
            error_type="transcript_erase_failed",
            details=details,
        )
        self.session_id = session_id


def erase_failure_message(message: str, details: dict[str, Any]) -> str:
    """Distinguish records already deleted in this request from the failed session."""
    if not (deleted := details.get("deleted_session_ids")):
        return message
    count = len(deleted)
    removed = "1 session was" if count == 1 else f"{count} sessions were"
    return f"{removed} already deleted by this request. {message}"


def resolve_transcript_file() -> bool:
    """Resolve ``transcript.file`` (config file -> ``CLIO_TRANSCRIPT_FILE`` -> ``true``).

    The ONE read of the switch; :func:`boot_transcript_store` calls it once per app
    and stores the answer on ``app.state.transcript_file``.

    Raises:
        ConfigError: The value is not a boolean.
    """

    try:
        return conf.resolve(
            "transcript.file", env="CLIO_TRANSCRIPT_FILE", default=True, cast=conf.as_bool
        )
    except ValueError as exc:
        raise ConfigError(
            f"transcript.file must be true or false: {exc}",
            details={"key": TRANSCRIPT_FILE_KEY, "env": TRANSCRIPT_FILE_ENV},
        ) from exc


def file_transcript_enabled(app: Any) -> bool:
    """Whether this app keeps the ``messages/`` file copy.

    Reads the value :func:`boot_transcript_store` resolved. An app that was not
    built by ``build_app`` (minimal test wiring) has no such value and keeps the
    file regime it was written for.
    """

    return bool(getattr(getattr(app, "state", None), "transcript_file", True))


class RegistryTranscriptIndex:
    """The transcript index with the file copy off: the session registry.

    Answers the two index questions :class:`~clio_agent.gact.resident_ledgers.
    ResidentLedgerSet` asks of its store -- which sessions have a transcript, and
    does this one -- without reading a message body. Every registered session has
    a transcript (possibly empty); its body lives on clio-core.
    """

    def __init__(self, sessions: "SessionStore") -> None:
        self._sessions = sessions

    def session_ids(self) -> list[str]:
        """Every registered session id."""

        return self._sessions.ids()

    def has_session(self, session_id: str) -> bool:
        """Whether ``session_id`` is a registered session."""

        return self._sessions.get(session_id) is not None


def _loop_running_here() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _canonical_log_arc(app: "FastAPI", session_id: str) -> Any:
    """The ARC holding the atoms, attaching the process ARC off the loop if needed."""

    from clio_agent.gact.transcript_projection import canonical_log_arc  # noqa: PLC0415

    ready = getattr(app.state, "transcript_boot_ready", None)
    if (
        ready is not None
        and not ready.is_set()
        and getattr(app.state, "transcript_boot_thread_id", None) != threading.get_ident()
    ):
        raise TranscriptNotReadyError(
            session_id,
            STORE_NOT_ATTACHED_REASON,
            "Canonical conversation history is still attaching. Retry shortly.",
        )
    arc = canonical_log_arc(app)
    if arc is not None:
        return arc
    if _loop_running_here():
        raise TranscriptNotReadyError(
            session_id,
            STORE_NOT_ATTACHED_REASON,
            "The conversation is stored in clio-core, which is still attaching. Retry shortly.",
        )
    from clio_agent.gact.server_boot import process_arc  # noqa: PLC0415 - import cycle

    process_arc(app)  # the one construction door; joins an in-flight attach
    arc = canonical_log_arc(app)
    if arc is None:
        raise TranscriptNotReadyError(
            session_id,
            STORE_UNAVAILABLE_REASON,
            "The conversation is stored in clio-core, and no clio-core store is bound.",
        )
    return arc


def materialize_from_atoms(app: "FastAPI", session_id: str) -> Optional[list["Message"]]:
    """Read one session's transcript from its atoms only (file copy off).

    ``None`` when the session is neither registered nor has atoms (the resident
    set's cache-miss ``KeyError``); ``[]`` for a registered session with no
    messages yet. A lane held by a writer is waited for off the loop (the lock is
    released when the in-flight append lands); on a loop thread it is a typed
    :class:`TranscriptNotReadyError` instead -- the read is never served empty.
    """

    from clio_agent.gact.part_atoms import MESSAGE_PART_SCOPE  # noqa: PLC0415
    from clio_agent.gact.transcript_projection import (  # noqa: PLC0415 - import cycle
        assemble_session_messages,
        has_atoms,
    )

    arc = _canonical_log_arc(app, session_id)
    lane_lock = arc._segments._lock_for(session_id, MESSAGE_PART_SCOPE)
    if not lane_lock.acquire(blocking=False):
        if _loop_running_here():
            stream_audit(
                "transcript.lane_busy_retryable",
                session_id=session_id,
                reason=LANE_BUSY_REASON,
                source="materialize_from_atoms",
            )
            raise TranscriptNotReadyError(
                session_id,
                LANE_BUSY_REASON,
                "The conversation is being written right now. Retry shortly.",
            )
        lane_lock.acquire()  # off the loop: wait for the in-flight append to land
    messages = None
    try:
        if has_atoms(arc, session_id):
            messages = assemble_session_messages(arc, session_id)
    finally:
        lane_lock.release()
    if messages is not None:
        history = getattr(app.state, "task_history", None)
        if history is not None:
            from clio_agent.gact.session_store import project_committed_feedback

            project_committed_feedback(history, session_id, messages)
        return messages
    return [] if app.state.transcript_index.has_session(session_id) else None


def load_durable_transcript(app: "FastAPI", session_id: str) -> Optional[list["Message"]]:
    """Read canonical Core history regardless of the optional file-cache setting."""

    return materialize_from_atoms(app, session_id)


def has_durable_transcript_store(app: "FastAPI") -> bool:
    """Canonical history requires the process Core attachment."""
    return getattr(app.state, "arc", None) is not None


@contextmanager
def reload_resident_on_failure(app: "FastAPI", session_id: str) -> Iterator[None]:
    """Discard a projection after a failed canonical mutation, then re-seed metrics.

    The original write error propagates. A future read materializes the confirmed
    Core generation, never an unconfirmed cache replacement.
    """

    try:
        yield
    except BaseException as failure:
        _reload_resident(app, session_id, failure)
        raise


def _reload_resident(app: "FastAPI", session_id: str, failure: BaseException) -> None:
    messages = app.state.messages
    discard = getattr(messages, "discard", None)
    if callable(discard):
        discard(session_id)  # non-materializing: the next read assembles the atoms
    else:
        messages.pop(session_id, None)


def _last_interaction(rows: list["Message"], created_at: str) -> str:
    """When a legacy row was last used: its last message's time, else its creation."""

    if not rows:
        return created_at
    last = rows[-1]
    return str(last.updated_at or last.created_at or created_at)


def _seed_from_atoms(app: "FastAPI") -> None:
    """Backfill ``last_interaction_at`` once for rows that predate it.

    Only those rows are read from clio-core, and the answer is persisted, so the next
    start reads none. Nothing else is replayed: the all-time message total is each
    session's persisted ``message_count``, and the rest of the metrics count this
    server's own messages (:mod:`clio_agent.gact.metrics_counters`).
    """

    sessions = app.state.sessions
    unknown = {row.id: row.created_at for row in sessions.sessions_without_interaction_time()}
    times: dict[str, str] = {}
    for session_id, created_at in unknown.items():
        rows = materialize_from_atoms(app, session_id) or []
        times[session_id] = _last_interaction(rows, created_at)
    sessions.settle_interaction_times(times)


def _atom_boot(app: "FastAPI") -> None:
    """Retain legacy evidence, mark interrupted turns and seed canonical metrics."""

    from clio_agent.gact import boot_timing  # noqa: PLC0415
    from clio_agent.gact.restart_interruptions import mark_restart_interrupted  # noqa: PLC0415
    from clio_agent.gact.store_migrations import ensure_at_boot  # noqa: PLC0415
    from clio_agent.gact.task_history import TaskHistory

    if getattr(app.state, "task_history", None) is None:
        with boot_timing.step(app, "task_history_restore"):
            history = TaskHistory(app.state.arc)
            history.restore()
        app.state.task_history = history
        # Before any tree loads; normally `clio-agent migrate` copied it (one marker read).
        ensure_at_boot(app, "task_event_lane")
        ensure_at_boot(app, "task_lane_reads")  # after the lane copy
    # The session records every later step reads (normally one marker read).
    ensure_at_boot(app, "session_records_import")
    ensure_at_boot(app, "session_record_columns")  # the index the restart marking selects by
    # Legacy content is captured before any reconciliation/cache update; normally
    # `clio-agent migrate` already did, and this is one marker read.
    ensure_at_boot(app, "transcript_legacy_import")
    with boot_timing.step(app, "interrupted_sessions"):
        mark_restart_interrupted(app)  # records only; transcripts close after ready
    with boot_timing.step(app, "interaction_times"):
        _seed_from_atoms(app)
    app.state.transcript_boot_ready.set()


def on_process_arc_bound(app: "FastAPI") -> None:
    """Run the deferred atom boot once the process ARC is published (file off).

    Called by ``server_boot`` on the worker thread that constructed the ARC, inside
    the single-flight construction, so a caller awaiting the ARC also awaits this. A
    failure is recorded on ``app.state.transcript_boot_error`` (``GET /v1/metrics``
    names it) and re-raised to the construction's own typed error handling.
    """

    ready = getattr(app.state, "transcript_boot_ready", None)
    if ready is None or ready.is_set():
        return
    app.state.transcript_boot_thread_id = threading.get_ident()
    try:
        _atom_boot(app)
        app.state.transcript_boot_error = ""
    except Exception as exc:
        app.state.transcript_boot_error = repr(exc)
        raise
    finally:
        app.state.transcript_boot_thread_id = None


def _refuse_history_mode(app: "FastAPI") -> None:
    if getattr(app.state, "arc", None) is not None:
        return
    from clio_agent.arc import history_mode  # noqa: PLC0415

    if history_mode.resolve().is_history:
        raise TranscriptFileRequiredError()


def install_transcript_error_handler(app: "FastAPI") -> None:
    """Serve the transcript store's typed errors as GACT envelopes.

    :class:`TranscriptNotReadyError` is a retryable 503. A failed whole-transcript
    replace (:class:`~clio_agent.arc.lane_generations.LaneReplaceError`) is a
    retryable 503 when the conversation is unchanged, and a non-retryable 500 when
    the change landed but the old copy is still there (repeating it would apply it
    twice); the message says which, in plain words. A failed erase
    (:class:`TranscriptEraseError`) is a 503. A record restore does not undo
    earlier erasures, including the message ledger.
    """

    from fastapi.responses import JSONResponse  # noqa: PLC0415

    from clio_agent.arc.lane_generations import LaneReplaceError  # noqa: PLC0415
    from clio_agent.gact.transcript_unreadable import (  # noqa: PLC0415
        install_unreadable_transcript_handler,
    )
    from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415

    install_unreadable_transcript_handler(app)  # LedgerReadError -> 503 (#1172)

    @app.exception_handler(TranscriptNotReadyError)
    async def _transcript_not_ready(_request: object, exc: TranscriptNotReadyError) -> JSONResponse:
        info = ErrorInfo(
            error=exc.error_type, message=exc.message, details=exc.details, recoverable=True
        )
        return JSONResponse(
            status_code=503,
            content=ErrorEnvelope(error=info).model_dump(exclude_none=True),
            headers={"Retry-After": "1"},
        )

    @app.exception_handler(TranscriptEraseError)
    async def _transcript_erase_failed(_request: object, exc: TranscriptEraseError) -> JSONResponse:
        if exc.error_type == "session_erase_failed" and "restore_unconfirmed" in exc.details:
            from clio_agent.gact import core_write_refusal  # noqa: PLC0415

            if exc.__cause__ is not None and (
                refused := core_write_refusal.unhandled_refusal(
                    exc.__cause__, getattr(_request, "scope", {}), erase_details=exc.details
                )
            ):
                return refused
            record = (
                "CLIO could not confirm deletion or restoration of the session record."
                if exc.details["restore_unconfirmed"]
                else "CLIO could not confirm deletion and restored the session record."
            )
            message = (
                f"{record} Messages and other data may already have been removed. "
                "Retry deletion when storage is available."
            )
        elif exc.error_type == "session_erase_failed":
            message = (
                "CLIO kept the session record, but messages and other data may already "
                "have been removed. Retry deletion when storage is available."
            )
        else:
            message = (
                "CLIO could not finish erasing the transcript. The session record was kept. "
                "Retry to finish."
            )
        info = ErrorInfo(
            error=exc.error_type,
            message=erase_failure_message(message, exc.details),
            details={**exc.details, "detail": exc.message},
            recoverable=True,
        )
        return JSONResponse(
            status_code=503,
            content=ErrorEnvelope(error=info).model_dump(exclude_none=True),
            headers={"Retry-After": "1"},
        )

    @app.exception_handler(LaneReplaceError)
    async def _transcript_replace_failed(_request: object, exc: LaneReplaceError) -> JSONResponse:
        from clio_agent.gact import core_write_refusal  # noqa: PLC0415

        if not exc.committed and (refused := core_write_refusal.write_refusal(exc, _request)):
            return refused  # nothing can be stored: say so, typed (MC-F3)
        if exc.committed:
            message = (
                "The conversation was changed, but clio-core could not remove its "
                "previous version yet; the next change removes it. Do not repeat the action."
            )
        else:
            message = (
                "The conversation could not be changed: clio-core did not store the new "
                "version, so it is exactly as it was. Retry shortly."
            )
        info = ErrorInfo(
            error=exc.error_type,
            message=message,
            details={**exc.details, "detail": exc.message},
            recoverable=not exc.committed,
        )
        return JSONResponse(
            status_code=500 if exc.committed else 503,
            content=ErrorEnvelope(error=info).model_dump(exclude_none=True),
            headers={} if exc.committed else {"Retry-After": "1"},
        )


def boot_transcript_store(app: "FastAPI", root: Path) -> None:
    """Install a registry index, optional JSON cache and empty resident projection.

    Canonical migration/reconciliation/metrics run in the process ARC attachment
    before normal admission. File contents never drive normal materialization.
    """

    from clio_agent.gact.messages import MessageStore  # noqa: PLC0415
    from clio_agent.gact.metrics_counters import MetricsCounters  # noqa: PLC0415
    from clio_agent.gact.resident_ledgers import attach_arc_residency, build_resident_ledger_set
    from clio_agent.gact.runtime.retention import init_retention_state
    from clio_agent.gact.transcript_projection import canonical_log_arc

    file_on = resolve_transcript_file()
    if not file_on:
        _refuse_history_mode(app)
    app.state.transcript_file = file_on
    app.state.transcript_boot_ready = threading.Event()
    install_transcript_error_handler(app)
    app.state.messages = {}
    app.state.message_store = MessageStore(path=root / "messages") if file_on else None
    app.state.transcript_index = RegistryTranscriptIndex(app.state.sessions)
    init_retention_state(app)
    app.state.metrics_counters = MetricsCounters()
    app.state.messages = build_resident_ledger_set(app)
    attach_arc_residency(app, getattr(app.state, "arc", None))
    if canonical_log_arc(app) is not None:
        on_process_arc_bound(app)


__all__ = [
    "BOOT_FAILED_REASON",
    "LANE_BUSY_REASON",
    "RECOVERY_UNAVAILABLE_REASON",
    "STORE_NOT_ATTACHED_REASON",
    "STORE_UNAVAILABLE_REASON",
    "TRANSCRIPT_FILE_ENV",
    "TRANSCRIPT_FILE_KEY",
    "RegistryTranscriptIndex",
    "TranscriptEraseError",
    "TranscriptFileRequiredError",
    "TranscriptNotReadyError",
    "boot_transcript_store",
    "file_transcript_enabled",
    "has_durable_transcript_store",
    "install_transcript_error_handler",
    "load_durable_transcript",
    "materialize_from_atoms",
    "on_process_arc_bound",
    "reload_resident_on_failure",
    "resolve_transcript_file",
]
