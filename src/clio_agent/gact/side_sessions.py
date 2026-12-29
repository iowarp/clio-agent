"""Read-only side sessions: a /btw-style aside with the parent's context.

"More details" on a selected passage opens a side conversation. It carries a
copy of the parent's history so it can answer questions about it, and it can
never change it:

* **Separate session.** The aside is its own session (``parent_session_id``
  names the parent). Its turns, messages and tool calls land in the aside only;
  nothing is appended to, steered into, or projected onto the parent's
  transcript. The parent's history is deep-copied, never aliased.
* **Read-only tool posture.** The aside carries the server-owned
  ``approval_profile`` :data:`READ_ONLY_SIDE_PROFILE` (never settable through a
  public route). The permission gate resolves such a session's calls under the
  built-in :data:`~clio_agent.gact.runtime.plan_acl.READ_ONLY_POLICY_MODE` ACL:
  a tool that DECLARES no side effects (MCP ``readOnlyHint`` without
  ``destructiveHint``, or a native catalog ``read`` tag projected from the same
  annotations) is fast-allowed by :func:`~clio_agent.gact.runtime.grant_resolver.is_read_only`
  as for every session; every other tool, including one with no annotations,
  is denied, above any user policy and regardless of approval mode, with the
  typed reason :data:`REASON_READ_ONLY_SIDE_SESSION`. Native agent tools that do
  not pass through the gate (spawn and workflow control, parent messaging) are
  not offered to the aside at all (:func:`is_read_only_side_session` is the
  predicate the tool assembly consults).
* **Ephemeral.** One aside per parent: the server orders opens and closes for
  that parent across clients, including deletion of its family or workspace.
  Opening a new one retires the previous one
  through the ordinary session-delete path. The server retires an aside
  that fails to open; the client deletes it when its panel closes.
  Its ``metadata.side_session.ephemeral`` marker distinguishes it from a
  conversation the person started.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from clio_agent.runtime import trace

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.sessions import Session, SessionStore

logger = logging.getLogger(__name__)

#: Server-owned approval profile of a read-only side session.
READ_ONLY_SIDE_PROFILE = "read-only-side"

#: Server-owned approval profile of an ephemeral study-report side session (SL10).
REPORT_WRITER_SIDE_PROFILE = "study-report-side"

#: Typed audit reason on a tool call the read-only posture denied.
REASON_READ_ONLY_SIDE_SESSION = "read_only_side_session_denied"

#: Typed audit reason on a tool call the study-report side posture denied.
REASON_REPORT_WRITER_SIDE_SESSION = "study_report_side_session_denied"

#: The metadata key describing an aside.
SIDE_SESSION_METADATA_KEY = "side_session"

#: Longest selection kept on the aside's metadata (it seeds the panel header).
_SELECTION_MAX_CHARS = 4000


def is_read_only_side_session(session: Any) -> bool:
    """True when ``session`` is a read-only side session."""

    return str(getattr(session, "approval_profile", "") or "") == READ_ONLY_SIDE_PROFILE


def is_report_writer_side_session(session: Any) -> bool:
    """True when ``session`` is an ephemeral study-report side session."""

    return str(getattr(session, "approval_profile", "") or "") == REPORT_WRITER_SIDE_PROFILE


def same_report_writer(current: "Session", expected: "Session") -> bool:
    """Match a persisted writer after a wait or a failed write evicted the original."""
    return (
        current.id == expected.id
        and current.created_at == expected.created_at
        and current.parent_session_id == expected.parent_session_id
        and is_report_writer_side_session(current)
    )


def policy_mode(session: Any) -> str:
    """The mode the permission resolver evaluates ``session``'s tool calls under.

    A read-only side session resolves under the read-only ACL, and a study-report
    side session resolves under the study-report ACL, whatever their stored mode;
    every other session resolves under its own ``mode``.
    """

    from clio_agent.gact.runtime.plan_acl import (  # noqa: PLC0415
        READ_ONLY_POLICY_MODE,
        REPORT_WRITER_POLICY_MODE,
    )

    if session is None:
        return ""
    if is_report_writer_side_session(session):
        return REPORT_WRITER_POLICY_MODE
    if is_read_only_side_session(session):
        return READ_ONLY_POLICY_MODE
    return str(getattr(session, "mode", "") or "")


def policy_deny_reason(mode: str) -> str:
    """The typed audit reason for a policy deny resolved under ``mode``."""

    from clio_agent.gact.runtime.plan_acl import (  # noqa: PLC0415
        READ_ONLY_POLICY_MODE,
        REPORT_WRITER_POLICY_MODE,
    )

    if mode == REPORT_WRITER_POLICY_MODE:
        return REASON_REPORT_WRITER_SIDE_SESSION
    return REASON_READ_ONLY_SIDE_SESSION if mode == READ_ONLY_POLICY_MODE else "policy_deny"


def policy_deny_source(mode: str, mode_lock_message: str, by_rule: bool) -> str:
    """What blocked a call, as the person reads it after "Denied"; never the person.

    A non-empty ``mode_lock_message`` means the mode's built-in lock decided it under
    ``mode``; otherwise a permission rule (``by_rule``) or the tool's default did.
    """

    reason = policy_deny_reason(mode)
    if mode_lock_message and reason == REASON_REPORT_WRITER_SIDE_SESSION:
        return "the study-report writer can only read and write the report"
    if mode_lock_message and reason == REASON_READ_ONLY_SIDE_SESSION:
        return "this conversation is read-only"
    if mode_lock_message:
        # ``architect`` is how the person's "Deep research" choice runs.
        return "plan mode blocked it" if mode == "plan" else "Deep research blocked it"
    return "a permission rule blocked it" if by_rule else "its default permission blocked it"


#: Typed refusal of a write route on a read-only side session.
REFUSAL_SIDE_SESSION_READ_ONLY = "side_session_read_only"


def refuse_side_session_write(session: Any, action: str) -> None:
    """Raise a typed 422 when ``session`` is a read-only side session.

    For the user-driven write routes a session exposes (undoing a file change its
    agent made): an aside is read-only, so a write route on it is refused. Files
    are changed, and undone, in the parent conversation.
    """

    if not is_read_only_side_session(session):
        return
    from fastapi import HTTPException  # noqa: PLC0415

    from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415

    trace.event(
        "SIDE-SESSION",
        "side_session_write_refused session=%s action=%s",
        getattr(session, "id", ""),
        action,
    )
    raise HTTPException(
        status_code=422,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=REFUSAL_SIDE_SESSION_READ_ONLY,
                message=f"A read-only side conversation cannot {action}.",
                details={"session_id": str(getattr(session, "id", ""))},
                recoverable=False,
            )
        ).model_dump(exclude_none=True),
    )


def _selection(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    text = str(raw.get("text") or "").strip()[:_SELECTION_MAX_CHARS]
    message_id = str(raw.get("message_id") or "").strip()
    out: dict[str, str] = {}
    if text:
        out["text"] = text
    if message_id:
        out["message_id"] = message_id
    return out


def side_sessions_of(app: "FastAPI", parent_session_id: str) -> list["Session"]:
    """Every live aside of ``parent_session_id``."""

    from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

    # The parent's lookup children, from the index: only those rows are read.
    query = PageQuery(
        archived=None, parent_session_id=parent_session_id, kinds=frozenset({"lookup"})
    )
    return [
        session
        for session in app.state.sessions.select(query)
        if session.parent_session_id == parent_session_id and is_read_only_side_session(session)
    ]


@asynccontextmanager
async def side_session_guard(app: "FastAPI", *parent_ids: str) -> AsyncIterator[None]:
    """Reserve all affected parents together on the app loop.

    An open can retire its previous aside while holding the parent. A workspace
    delete must not hold the aside while waiting for that parent, or vice versa.
    """
    guards: dict[str, asyncio.Event] | None = getattr(app.state, "side_session_guards", None)
    if guards is None:
        guards = app.state.side_session_guards = {}
    parents = set(parent_ids)
    while (busy := next((guards[sid] for sid in parents if sid in guards), None)) is not None:
        await busy.wait()
    # No await between checking the whole set and claiming it.
    released = asyncio.Event()
    guards.update(dict.fromkeys(parents, released))
    try:
        yield
    finally:
        for sid in parents:
            del guards[sid]
        released.set()


async def _retire_aside(
    app: "FastAPI", side: "Session", retire: Callable[[str], Awaitable[Any]], *, reason: str
) -> None:
    """Retire this creation only, tolerating a confirmed prior deletion."""
    from fastapi import HTTPException  # noqa: PLC0415

    from clio_agent.gact.message_submission_errors import session_not_found  # noqa: PLC0415
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

    async def still_present() -> Session | None:
        current = await run_off_loop(app.state.sessions.get, side.id)
        if current is None:
            missing = session_not_found(side.id)
            if missing.status_code != 404:
                raise missing
        return current

    current = await still_present()
    if current is None:
        return
    # A failed update can evict the resident object; compare the persisted identity.
    if (
        current.id != side.id
        or current.created_at != side.created_at
        or current.parent_session_id != side.parent_session_id
        or not is_read_only_side_session(current)
    ):
        raise RuntimeError("Side session identity changed before cleanup")
    try:
        await retire(side.id)
    except HTTPException as error:
        if error.status_code != 404 or await still_present() is not None:
            raise
    trace.event(
        "SIDE-SESSION",
        "side_session_retired parent=%s side=%s reason=%s",
        side.parent_session_id,
        side.id,
        reason,
    )


async def open_side_session(
    app: "FastAPI",
    parent: "Session",
    *,
    selection: Any,
    copy_context: Callable[[str, str], Awaitable[int]],
    retire: Callable[[str], Awaitable[Any]],
    rollback_retire: Callable[[str], Awaitable[Any]] | None = None,
) -> "Session":
    """Retire the parent's previous aside and open a new one with its context.

    Args:
        app: The GACT app.
        parent: The session the aside is about. Must not itself be an aside.
        selection: ``{"text", "message_id"}`` the aside was opened on.
        copy_context: Copies the parent's messages and context files into the
            new session (the same copy a fork makes); returns the message count.
        retire: Deletes a superseded aside through the ordinary delete path.
        rollback_retire: Deletes an unreturned aside whose initialization failed
            or was abandoned. Defaults to ``retire`` when omitted.

    Returns:
        The new aside session.
    """

    from clio_agent.gact.message_submission_errors import session_not_found  # noqa: PLC0415
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

    async def current_parent() -> Session:
        current = await run_off_loop(app.state.sessions.get, parent.id)
        if current is None or current.id != parent.id or current.created_at != parent.created_at:
            raise session_not_found(parent.id)
        refuse_side_session_write(current, "open another side conversation")
        return current

    async with side_session_guard(app, parent.id):
        await current_parent()
        for previous in await run_off_loop(side_sessions_of, app, parent.id):
            # Leave settle preconditions cancellable; delete_conversation shields erase.
            await _retire_aside(app, previous, retire, reason="superseded")
        return await _create_aside(
            app,
            await current_parent(),
            selection=selection,
            copy_context=copy_context,
            retire=rollback_retire or retire,
        )


def _persist_copied_count(
    app: "FastAPI", sessions: "SessionStore", side_id: str, copied: int
) -> tuple["Session | None", int]:
    """Persist ``side_id``'s user-visible conversation count after ``copy_context`` runs."""
    from clio_agent.gact.metrics_counters import conversation_count  # noqa: PLC0415

    messages = getattr(app.state, "messages", None)
    count = (
        conversation_count(messages.get(side_id, []))
        if messages is not None and side_id in messages
        else copied
    )
    return sessions.update(side_id, message_count=count), count


async def _create_aside(
    app: "FastAPI",
    parent: "Session",
    *,
    selection: Any,
    copy_context: Callable[[str, str], Awaitable[int]],
    retire: Callable[[str], Awaitable[Any]],
) -> "Session":
    """Keep creation, context copying and any rollback inside the parent's guard."""
    from clio_agent.gact.message_submission_errors import session_not_found  # noqa: PLC0415
    from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop  # noqa: PLC0415

    chosen = _selection(selection)
    created: Session | None = None

    async def create() -> Session:
        # Keep the receipt even if join_cleanup raises the caller's cancellation.
        nonlocal created
        new_side: Session = await run_off_loop(
            app.state.sessions.create,
            workspace_id=parent.workspace_id,
            title=f"More details: {chosen.get('text', parent.title)[:60]}",
            parent_session_id=parent.id,
            model=dict(parent.model or {}),
            agent=dict(parent.agent or {}) or None,
            metadata={
                SIDE_SESSION_METADATA_KEY: {
                    "parent_session_id": parent.id,
                    "read_only": True,
                    "ephemeral": True,
                    "selection": chosen,
                }
            },
            approval_profile=READ_ONLY_SIDE_PROFILE,
        )
        created = new_side
        return new_side

    try:
        side = await join_cleanup(create())
        copied = await copy_context(parent.id, side.id)
        updated, count = await join_off_loop(
            _persist_copied_count, app, app.state.sessions, side.id, copied
        )
        if updated is None:
            raise session_not_found(side.id)
        initialized: Session = updated
    except (Exception, asyncio.CancelledError) as error:
        if created is not None:

            async def rollback(original: BaseException, target: Session) -> None:
                try:
                    await _retire_aside(app, target, retire, reason="initialization_failed")
                except (Exception, asyncio.CancelledError) as cleanup_error:
                    reason = "side_session_cleanup_failed"
                    original.add_note(
                        f"{reason} side={target.id} error={type(cleanup_error).__name__}"
                    )
                    logger.exception("%s parent=%s side=%s", reason, parent.id, target.id)

            await join_cleanup(rollback(error, created))
        raise
    trace.event(
        "SIDE-SESSION",
        "side_session_opened parent=%s side=%s messages=%d",
        parent.id,
        side.id,
        count,
    )
    return initialized


def report_side_sessions_of(
    app: "FastAPI", parent_session_id: str, *, study: str = ""
) -> list["Session"]:
    """Every live study-report side session of ``parent_session_id``."""

    from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

    query = PageQuery(archived=None, parent_session_id=parent_session_id)
    out: list["Session"] = []
    for session in app.state.sessions.select(query):
        if session.parent_session_id != parent_session_id:
            continue
        if not is_report_writer_side_session(session):
            continue
        meta = (getattr(session, "metadata", None) or {}).get(SIDE_SESSION_METADATA_KEY) or {}
        if study and str(meta.get("study") or "") != study:
            continue
        out.append(session)
    return out


@asynccontextmanager
async def open_report_side_session(
    app: "FastAPI",
    parent: "Session",
    *,
    study: str,
    copy_context: Callable[[str, str], Awaitable[int]],
    retire: Callable[["Session"], Coroutine[Any, Any, None]],
) -> AsyncIterator["Session"]:
    """Reserve the parent through writer input staging, not the model turn."""

    from clio_agent.gact.message_submission_errors import session_not_found  # noqa: PLC0415
    from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop  # noqa: PLC0415

    sessions: SessionStore = app.state.sessions
    created: Session | None = None

    async def create(owner: Session) -> Session:
        # Keep the receipt even if join_cleanup raises the caller's cancellation.
        nonlocal created
        created = await run_off_loop(
            sessions.create,
            workspace_id=owner.workspace_id,
            title=f"Study report: {owner.title[:60]}",
            parent_session_id=owner.id,
            model=dict(owner.model or {}),
            agent=dict(owner.agent or {}) or None,
            metadata={
                SIDE_SESSION_METADATA_KEY: {
                    "parent_session_id": owner.id,
                    "read_only": False,
                    "posture": "study_report",
                    "study": study,
                    "ephemeral": True,
                }
            },
            approval_profile=REPORT_WRITER_SIDE_PROFILE,
        )
        return created

    async def rollback(original: BaseException) -> None:
        if created is not None:
            try:
                await retire(created)
            except (Exception, asyncio.CancelledError) as cleanup_error:
                original.add_note(f"report_side_retire_failed: {type(cleanup_error).__name__}")
                logger.exception("report_side_retire_failed side=%s", created.id)

    async with side_session_guard(app, parent.id):
        owner = await join_off_loop(sessions.get, parent.id)
        if owner is None or owner.id != parent.id or owner.created_at != parent.created_at:
            raise session_not_found(parent.id)
        for previous in await join_off_loop(report_side_sessions_of, app, parent.id, study=study):
            # Leave preconditions cancellable; delete_conversation shields its own erase phase.
            await retire(previous)
            trace.event(
                "SIDE-SESSION",
                "report_side_session_retired parent=%s side=%s study=%s reason=superseded",
                parent.id,
                previous.id,
                study,
            )
        try:
            side = await join_cleanup(create(owner))
            copied = await copy_context(parent.id, side.id)
            updated, count = await join_off_loop(
                _persist_copied_count, app, sessions, side.id, copied
            )
            if updated is None:
                raise session_not_found(side.id)
            initialized = await join_off_loop(sessions.get, side.id)
            if initialized is None or not same_report_writer(initialized, side):
                raise session_not_found(side.id)
            trace.event(
                "SIDE-SESSION",
                "report_side_session_opened parent=%s side=%s study=%s messages=%d",
                parent.id,
                side.id,
                study,
                count,
            )
            yield initialized
        except (Exception, asyncio.CancelledError) as error:
            # Internal retirement reserves only the writer, not this parent.
            await join_cleanup(rollback(error))
            raise


__all__ = [
    "READ_ONLY_SIDE_PROFILE",
    "REASON_READ_ONLY_SIDE_SESSION",
    "REASON_REPORT_WRITER_SIDE_SESSION",
    "REFUSAL_SIDE_SESSION_READ_ONLY",
    "REPORT_WRITER_SIDE_PROFILE",
    "SIDE_SESSION_METADATA_KEY",
    "is_read_only_side_session",
    "is_report_writer_side_session",
    "open_report_side_session",
    "open_side_session",
    "policy_deny_reason",
    "policy_deny_source",
    "policy_mode",
    "refuse_side_session_write",
    "report_side_sessions_of",
    "same_report_writer",
    "side_session_guard",
    "side_sessions_of",
]
