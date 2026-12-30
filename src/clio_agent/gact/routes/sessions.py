"""Session lifecycle routes for the GACT server (#714); turn retry lives in turn_retry.

* CRUD creates, lists, patches, and permission-gates session deletion.
* Undo/rewind reserve the session through transcript replacement and publication.
  Peer checkpoint rewinds also hold it through preparation and recovery.
* Fork/import/export provide branching and portable JSON transfer.
* Compaction retains the transcript; ``gact.compaction`` shrinks model-facing context.
* Cancel cooperatively stops an in-flight turn and publishes its status.
Shared route dependencies travel on :class:`GactDeps`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Optional

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from clio.hooks.words import ForkKind
from clio_agent.gact.compaction import (
    CompactionError,
    compact_session_context,
)
from clio_agent.gact.context_rollback import follow_rollback
from clio_agent.gact.conversation_restart_hold import undo_start
from clio_agent.gact.events import Event
from clio_agent.gact.message_marks import validated_session_metadata
from clio_agent.gact.message_submission_errors import session_not_found
from clio_agent.gact.metrics_counters import conversation_count
from clio_agent.gact.model_policy import require_model_ref
from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop
from clio_agent.gact.protocol_v3 import project_for_request, session_to_v3
from clio_agent.gact.routes._body import NonObjectBodyError, json_body
from clio_agent.gact.routes.session_a2ui_preservation import preserve_a2ui, split_preserved_a2ui
from clio_agent.gact.routes.session_creation import register_session_creation_route
from clio_agent.gact.routes.session_fork import require_fork
from clio_agent.gact.routes.session_import import register_session_import_route
from clio_agent.gact.routes.session_list import register_session_list_route
from clio_agent.gact.routes.side_sessions import register_side_session_routes
from clio_agent.gact.routes.transcript_change import transcript_change, transcript_slot
from clio_agent.gact.session_kind import session_kind
from clio_agent.gact.side_sessions import (
    is_read_only_side_session,
    is_report_writer_side_session,
    same_report_writer,
    side_session_guard,
)
from clio_agent.gact.transcript_reads import session_messages
from clio_agent.gact.turn_runner import TurnAdmissionError
from clio_agent.gact.types import (
    ErrorEnvelope,
    ErrorInfo,
    Message,
    Session,
    UpdateSessionRequest,
)

if TYPE_CHECKING:
    from clio_agent.gact.external_agents.manager import ExternalAgentManager
    from clio_agent.gact.routes.deps import GactDeps
    from clio_agent.gact.sessions import Session as StoredSession

logger = logging.getLogger(__name__)


def register_sessions_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the ``/v1/sessions`` lifecycle routes (and turn retry) on ``app``.

    Handlers close over the ``app`` argument (FastAPI's decorators need it) and
    reach sessions/messages/questions/attempts state + the live event bus through
    ``app.state``. Cross-concern ``build_app`` helpers (ledger replace,
    context-file/ARC release, model-ref errors, the evidence index, the
    ask-user resume text, the destructive-action guard, and the background-turn
    entrypoint) travel through ``deps`` rather than importing back into
    ``gact.app``. The rollback + ask-user/retry helper closures are concern-private.
    """

    from clio_agent.gact.fleet.spotter_model import (  # noqa: PLC0415
        SPOTTER_MODEL_KEY,
        rearm_on_model_change,
    )
    from clio_agent.gact.spotter_watcher import sync_watcher_for_mode  # noqa: PLC0415

    register_session_creation_route(app)

    @app.patch("/v1/sessions/{sid}", response_model=Session)
    async def patch_session(
        sid: str, req: UpdateSessionRequest, request: Request
    ) -> Session | JSONResponse:
        """Update session settings and durable user navigation metadata."""

        prior = app.state.sessions.get(sid)
        prior_mode = str(getattr(prior, "approval_mode", "") or "")
        prior_spotter_model = (getattr(prior, "metadata", None) or {}).get(SPOTTER_MODEL_KEY)
        from clio_agent.plugins.modes import normalize_conversation_mode  # noqa: PLC0415

        prior_conversation_mode = normalize_conversation_mode(
            getattr(prior, "conversation_mode", None)
        )
        require_model_ref(req.model, at="session_model")
        sess = app.state.sessions.update(
            sid,
            title=req.title,
            mode=req.mode,
            edit_mode=req.edit_mode,
            routing_mode=req.routing_mode,
            approval_mode=req.approval_mode,
            model=req.model.model_dump(exclude_none=True) if req.model else None,
            agent=req.agent.model_dump(exclude_none=True) if req.agent else None,
            # iowarp/gact-tui §audit/E-14: persist pin + archive state.
            metadata_patch=validated_session_metadata(app, sid, req.metadata),
            archived=req.archived,
        )
        if sess is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"session not found: {sid}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        if req.conversation_mode is not None and req.conversation_mode != prior_conversation_mode:
            from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
                SessionAgentUnavailable,
                apply_session_conversation_mode,
            )
            from clio_agent.gact.routes.session_creation import (  # noqa: PLC0415
                agent_unavailable_envelope,
            )

            try:
                await join_off_loop(
                    apply_session_conversation_mode, app, sid, req.conversation_mode
                )
            except SessionAgentUnavailable as exc:
                raise HTTPException(
                    status_code=422, detail=agent_unavailable_envelope(exc)
                ) from exc
            sess = app.state.sessions.get(sid) or sess
        await join_off_loop(sync_watcher_for_mode, app, sess, prior_approval_mode=prior_mode)
        await join_off_loop(
            rearm_on_model_change,
            app,
            sess,
            prior_approval_mode=prior_mode,
            prior_spotter_model=prior_spotter_model,
        )
        # Publish so live SSE subscribers see mode flips immediately.
        app.state.bus.publish(
            Event(
                type="session.updated",
                session_id=sid,
                payload=Session(**sess.to_wire()).model_dump(exclude_none=True),
            )
        )
        return project_for_request(
            request,
            v3=lambda: JSONResponse(content=session_to_v3(sess)),
            v2=lambda: Session(**sess.to_wire()),
        )

    register_session_list_route(app)

    @app.get("/v1/sessions/{sid}", response_model=Session)
    async def get_session(
        request: Request, sid: str, workspace_id: Optional[str] = None
    ) -> Session | JSONResponse:
        sess = app.state.sessions.get(sid)
        if sess is None:
            raise session_not_found(sid)
        if workspace_id and sess.workspace_id != workspace_id:
            raise HTTPException(
                status_code=403,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="permission_error",
                        message="session is outside the requested workspace scope",
                        details={
                            "session_id": sid,
                            "session_workspace_id": sess.workspace_id,
                            "requested_workspace_id": workspace_id,
                            "scope": "other_workspace",
                        },
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        return project_for_request(
            request,
            v3=lambda: JSONResponse(content=session_to_v3(sess)),
            v2=lambda: Session(**sess.to_wire()),
        )

    @app.delete("/v1/sessions/{sid}")
    async def delete_session(sid: str) -> Response:
        sess = await run_off_loop(app.state.sessions.get, sid)
        if sess is None:
            raise session_not_found(sid)
        if (
            is_report_writer_side_session(sess)
            and sess.parent_session_id
            and session_kind(sess) == "lookup"
        ):
            # The store publishes this row before the creation worker returns its ID.
            async with side_session_guard(app, sess.parent_session_id):
                current = await run_off_loop(app.state.sessions.get, sid)
                if current is None or not same_report_writer(current, sess):
                    raise session_not_found(sid)
                return await delete_record(sid, current)
        if (
            is_read_only_side_session(sess)
            and sess.parent_session_id
            and session_kind(sess) == "lookup"
        ):
            async with side_session_guard(app, sess.parent_session_id):
                return await delete_aside(sid, expected=sess)
        return await delete_record(sid, sess)

    async def delete_aside(
        sid: str, *, expected: StoredSession | None = None, enforce_policy: bool = True
    ) -> Response:
        """Already under the parent guard. Never redirect a stale close to its successor."""
        sess = await run_off_loop(app.state.sessions.get, sid)
        if (
            sess is None
            or sess.id != sid
            or not is_read_only_side_session(sess)
            or session_kind(sess) != "lookup"
            or (expected is not None and sess.created_at != expected.created_at)
        ):
            raise session_not_found(sid)
        if enforce_policy:
            return await delete_record(sid, sess)
        return await _erase_session_record(sid, sess)

    async def rollback_aside(sid: str) -> Response:
        """Erase an unreturned failed or abandoned aside without user-delete policy gating."""
        return await delete_aside(sid, enforce_policy=False)

    async def delete_record(sid: str, sess: StoredSession) -> Response:
        deps.guard_direct_destructive_action(
            app,
            session_id=sid,
            workspace_id=sess.workspace_id,
            tool_name="gact.session.delete",
            args={"session_id": sid},
            summary=f"delete session {sid}",
            reason="user_requested_session_delete",
        )
        return await _erase_session_record(sid, sess)

    async def _erase_session_record(sid: str, sess: StoredSession) -> Response:
        from clio_agent.gact.routes.session_delete import (  # noqa: PLC0415
            REASON_FLEET_SESSION_DELETED,
            close_workspace_fleet,
        )
        from clio_agent.gact.routes.session_delete import (  # noqa: PLC0415
            delete_conversation as delete_session_record,
        )

        existed = await delete_session_record(app, deps, sid, sess.workspace_id)
        if not existed:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"session not found: {sid}",
                        details={"session_id": sid},
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        await close_workspace_fleet(app, sess.workspace_id, REASON_FLEET_SESSION_DELETED)
        return Response(status_code=204)

    async def copy_session_context(src: str, dst: str, at: str = "") -> int:
        """Deep-copy ``src``'s messages (to + including ``at``) and context files into ``dst``."""
        from clio_agent.gact.conversation_copy import copy_conversation  # noqa: PLC0415

        # A cancelled open must not erase the aside while the copy can still write to it.
        return await join_off_loop(copy_conversation, app, src, dst, at)

    register_side_session_routes(
        app,
        copy_context=copy_session_context,
        delete_session=delete_aside,
        rollback_session=rollback_aside,
    )

    # ---- Rollback (undo / rewind) -----------------------------------

    def _reject_rollback_while_active(sid: str, sess: Any) -> None:
        if getattr(sess, "status", "") in {"running", "waiting_permission"}:
            raise HTTPException(
                status_code=409,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="conflict",
                        message=f"session {sid} cannot be rolled back while {sess.status}",
                        details={"session_id": sid, "status": sess.status},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )

    def _publish_rollback_events(
        sid: str,
        *,
        operation: str,
        deleted_ids: list[str],
        session_payload: dict[str, Any],
        target_message_id: str = "",
        include_target: bool = False,
    ) -> None:
        for message_id in deleted_ids:
            app.state.bus.publish(
                Event(
                    type="message.deleted",
                    session_id=sid,
                    payload={
                        "message_id": message_id,
                        "session_id": sid,
                        "operation": operation,
                    },
                )
            )
        app.state.bus.publish(
            Event(
                type=f"session.{operation}",
                session_id=sid,
                payload={
                    "session_id": sid,
                    "deleted_message_ids": deleted_ids,
                    "target_message_id": target_message_id,
                    "include_target": include_target,
                },
            )
        )
        app.state.bus.publish(
            Event(
                type="session.updated",
                session_id=sid,
                payload=session_payload,
            )
        )

    def _publish_peer_rewind(
        sid: str, mode: str, prior_metadata: dict[str, Any], prior_count: int
    ) -> None:
        """Notify other views of the settled checkpoint, even on interruption."""
        current = app.state.sessions.get(sid)
        if current is None:
            return
        was_pending = bool(prior_metadata["external_agent"].get("pending_rewind"))
        pending = bool(current.metadata["external_agent"].get("pending_rewind"))
        record = current.metadata.get("last_rollback")
        transcript_changed = record != prior_metadata.get("last_rollback")
        if mode == "recover":
            # The transcript can already be restored when file recovery fails.
            # Never replay deletions from the previous rollback we just restored.
            transcript_changed = (
                transcript_changed
                or prior_count != current.message_count
                or (was_pending and not pending)
            )
            record = {}
        if not transcript_changed and was_pending == pending:
            return

        # The legacy event and replay log must not carry the peer's continuation or seed.
        metadata = session_to_v3(current).get("metadata", {})
        payload = Session(**replace(current, metadata=metadata).to_wire()).model_dump(
            exclude_none=True
        )
        if transcript_changed:
            _publish_rollback_events(
                sid,
                operation="rewind",
                deleted_ids=record.get("deleted_message_ids", []),
                target_message_id=record.get("target_message_id", ""),
                include_target=record.get("include_target", False),
                session_payload=payload,
            )
        else:
            app.state.bus.publish(Event(type="session.updated", session_id=sid, payload=payload))

    async def _commit_rollback(  # #1334: awaited; the ledger replace is store RPCs
        sid: str,
        *,
        operation: str,
        kept_messages: list[Message],
        deleted_messages: list[Message],
        target_message_id: str = "",
        include_target: bool = False,
        memory_scope: str = "gact_visible_transcript_only",
        publish: bool = True,
    ) -> dict[str, Any]:
        from clio_agent.gact.assignment_wakes import forget_removed_wakes
        from clio_agent.gact.session_input import withdraw_message_inputs

        await run_off_loop(withdraw_message_inputs, app, sid, [m.id for m in deleted_messages])
        await run_off_loop(forget_removed_wakes, app, sid, deleted_messages)
        replacement_messages = preserve_a2ui(sid, kept_messages, deleted_messages, operation)
        await run_off_loop(deps.replace_session_messages, app, sid, replacement_messages)
        # The agents' context follows the ledger: rolled-back turns leave it too.
        await run_off_loop(follow_rollback, app, sid, deleted_messages, replacement_messages)
        deleted_ids = [m.id for m in deleted_messages]
        from clio_agent.gact.session_export_active import (  # noqa: PLC0415
            append_rollback_metadata_patch,
            build_rollback_record,
            record_rollback_event,
        )

        rollback_record = build_rollback_record(
            sid,
            operation=operation,
            deleted_messages=deleted_messages,
            kept_messages=replacement_messages,
            target_message_id=target_message_id,
            include_target=include_target,
            memory_scope=memory_scope,
        )
        count = conversation_count(replacement_messages)

        def persist_rollback_session() -> StoredSession | None:
            current_sess = app.state.sessions.get(sid)
            metadata_patch = append_rollback_metadata_patch(
                getattr(current_sess, "metadata", None),
                rollback_record,
            )
            return app.state.sessions.update(
                sid,
                message_count=count,
                status="idle",
                metadata_patch=metadata_patch,
            )

        updated = await run_off_loop(persist_rollback_session)
        if updated is None:
            raise session_not_found(sid)
        await run_off_loop(record_rollback_event, app, sid, rollback_record)
        session_payload = Session(**updated.to_wire()).model_dump(exclude_none=True)
        if publish:
            _publish_rollback_events(
                sid,
                operation=operation,
                deleted_ids=deleted_ids,
                session_payload=session_payload,
                target_message_id=target_message_id,
                include_target=include_target,
            )
        return {
            "session_id": sid,
            "operation": operation,
            "deleted_message_ids": deleted_ids,
            "deleted_messages": deleted_ids,
            "reverted_message_ids": deleted_ids,
            "message_count": count,
            "memory_scope": memory_scope,
            "session": session_payload,
        }

    def _require_undoable(sess: StoredSession) -> None:
        if (sess.metadata.get("external_agent") or {}).get("checkpoints"):
            raise HTTPException(
                status_code=409, detail="Use a peer checkpoint to rewind this session"
            )

    @app.post("/v1/sessions/{sid}/undo")
    async def undo_session(sid: str, request: Request) -> dict[str, Any]:
        sess = app.state.sessions.get(sid)
        if sess is None:
            raise session_not_found(sid)
        _reject_rollback_while_active(sid, sess)
        _require_undoable(sess)
        # Malformed/``null`` body is ``{}`` (traced); a non-object JSON payload is a
        # 422 -- undo is destructive and must not proceed on a coerced body.
        try:
            body = await json_body(
                request, route="POST /v1/sessions/{sid}/undo", non_object="raise"
            )
        except NonObjectBodyError:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message="undo request body must be an object",
                        details={"session_id": sid},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            ) from None
        raw_count = body.get("count", body.get("message_count", 1))
        try:
            count = int(raw_count) if isinstance(raw_count, str | int | float) else 1
        except (TypeError, ValueError):
            count = 1
        if count < 1:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message="undo count must be at least 1",
                        details={"session_id": sid, "count": raw_count},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )

        def first_undone(rows: Sequence[Any]) -> str:
            shown, _ = split_preserved_a2ui(list(rows))
            return next((row.id for row in shown[undo_start(shown, count) :]), "")

        await require_fork(app, sess, first_undone, ForkKind.rewind)
        async with transcript_change(app, sid) as current:
            _require_undoable(current)
            messages, carried = split_preserved_a2ui(await session_messages(app, sid))
            start = undo_start(messages, count)
            deleted = messages[start:]
            kept = [*messages[:start], *carried]
            deps.guard_direct_destructive_action(
                app,
                session_id=sid,
                workspace_id=current.workspace_id,
                tool_name="gact.session.undo",
                args={"session_id": sid, "count": count},
                summary=f"undo last {count} message(s) in session {sid}",
                reason="user_requested_session_undo",
            )
            return await join_cleanup(
                _commit_rollback(
                    sid,
                    operation="undo",
                    kept_messages=kept,
                    deleted_messages=deleted,
                )
            )

    @app.post("/v1/sessions/{sid}/rewind")
    async def rewind_session(sid: str, request: Request) -> dict[str, Any]:
        sess = app.state.sessions.get(sid)
        if sess is None:
            raise session_not_found(sid)
        _reject_rollback_while_active(sid, sess)
        # A malformed body is ``{}`` (traced); a non-object JSON payload, ``null``
        # included, is a 422 -- rewind is destructive and must not proceed on a
        # wrong-shaped body coerced to defaults.
        try:
            body = await json_body(
                request,
                route="POST /v1/sessions/{sid}/rewind",
                non_object="raise",
                null_is_empty=False,
            )
        except NonObjectBodyError:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message="rewind request body must be an object",
                        details={"session_id": sid},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            ) from None
        target_message_id = str(
            body.get("message_id")
            or body.get("target_message_id")
            or body.get("to_message_id")
            or ""
        ).strip()
        if not target_message_id:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message="rewind requires message_id",
                        details={"session_id": sid},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        include_target = bool(body.get("include_target", False))
        await require_fork(app, sess, target_message_id, ForkKind.rewind)
        manager = getattr(app.state, "external_agents", None)
        binding = manager.session_binding(sid) if manager else None
        mode = str(body.get("mode") or "")
        if manager is None or not binding or not mode:
            async with transcript_change(app, sid) as current:
                if manager is not None and manager.session_binding(sid) != binding:
                    raise TurnAdmissionError(sid)
                return await _rewind_to_message(
                    sid,
                    current,
                    target_message_id,
                    include_target,
                    mode,
                    manager if binding else None,
                )

        from clio_agent.gact.external_agents.types import ExternalAgentError
        from clio_agent.gact.routes.external_agents import _http_error

        try:
            async with transcript_slot(app, sid):
                sess = app.state.sessions.get(sid)
                if sess is None:
                    raise session_not_found(sid)
                if (
                    sess.status in {"running", "stopping", "waiting_permission", "waiting_user"}
                    or manager.session_binding(sid) != binding
                ):
                    raise TurnAdmissionError(sid)
                # The peer's intent is temporary until the final binding write. Keep
                # the session slot through publication, including joined cancellation.
                prior_metadata, prior_count = sess.metadata, sess.message_count
                try:
                    return await _rewind_to_message(
                        sid, sess, target_message_id, include_target, mode, manager
                    )
                finally:
                    await join_off_loop(
                        _publish_peer_rewind, sid, mode, prior_metadata, prior_count
                    )
        except TurnAdmissionError as exc:
            raise _http_error(
                ExternalAgentError("Rewind requires an idle session", reason="session_busy")
            ) from exc
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc

    async def _rewind_to_message(
        sid: str,
        sess: StoredSession,
        target_message_id: str,
        include_target: bool,
        mode: str,
        manager: ExternalAgentManager | None,
    ) -> dict[str, Any]:
        messages = await session_messages(app, sid)
        target_index = next(
            (index for index, message in enumerate(messages) if message.id == target_message_id),
            -1,
        )
        if target_index < 0:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"message not found: {target_message_id}",
                        details={"session_id": sid, "message_id": target_message_id},
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        keep_end = target_index if include_target else target_index + 1
        kept = messages[:keep_end]
        deleted = messages[keep_end:]
        if (
            manager is not None
            and not mode
            and (manager.session_binding(sid) or {}).get("checkpoints")
        ):
            raise HTTPException(status_code=422, detail="Choose paired, files or summary rewind")
        deps.guard_direct_destructive_action(
            app,
            session_id=sid,
            workspace_id=sess.workspace_id,
            tool_name="gact.session.rewind",
            args={
                "session_id": sid,
                "message_id": target_message_id,
                "include_target": include_target,
                **({"mode": mode} if mode else {}),
            },
            summary=f"rewind session {sid} to message {target_message_id}"
            + (f" ({mode})" if mode else ""),
            reason="user_requested_session_rewind",
        )
        if manager is not None and mode:
            async with manager.rewind(sid, kept, mode) as rewind:
                if mode == "recover":
                    return {
                        "session_id": sid,
                        "memory_scope": "restored_continuation",
                        **rewind,
                    }
                if mode == "files":
                    return {"session_id": sid, "memory_scope": "files_only", **rewind}
                result = await join_cleanup(
                    _commit_rollback(
                        sid,
                        operation="rewind",
                        kept_messages=kept,
                        deleted_messages=deleted,
                        target_message_id=target_message_id,
                        include_target=include_target,
                        memory_scope="peer_and_transcript",
                        publish=False,
                    )
                )
            result["session"] = app.state.sessions.get(sid).to_wire()
            return {**result, **rewind}
        return await join_cleanup(
            _commit_rollback(
                sid,
                operation="rewind",
                kept_messages=kept,
                deleted_messages=deleted,
                target_message_id=target_message_id,
                include_target=include_target,
            )
        )

    # ---- /v1/sessions/{sid}/compact ----------------------------------

    @app.post("/v1/sessions/{sid}/compact")
    async def compact_session(sid: str, request: Request, scope: str = "") -> dict[str, Any]:
        """Compact the session's context NOW: the manual trigger (the panel too, with
        ``?scope=``) of the ONE operation, :func:`~clio_agent.gact.compaction.
        compact_session_context`; no ``scope`` compacts every agent scope."""
        body = await json_body(request, route="POST /v1/sessions/{sid}/compact")
        focus = (body.get("focus") or "").strip()
        compact = compact_session_context
        # The check for pending input that a turn's release starts is not a running turn.
        await app.state.turn_runner.settle_admission(sid)
        try:
            return await run_off_loop(
                lambda: compact(app, sid, trigger="manual", focus=focus, scope=scope)
            )
        except CompactionError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.envelope()) from exc

    # ---- /v1/sessions/{sid}/export + /v1/sessions/import (#16) -------

    # Session export, dashboard reports, fork, move, and turn-retry routes are
    # mounted lazily by ``lazy_routes.DeferredRoutes.mount_all()``.

    register_session_import_route(app, deps)

    # Turn-retry routes are mounted lazily by ``lazy_routes.DeferredRoutes``.

    # ---- POST /v1/sessions/{sid}/cancel (BBB20) -----------------------

    @app.post("/v1/sessions/{sid}/cancel")
    async def cancel_session(sid: str, body: dict[str, Any] | None = None) -> Response:
        """Request Stop; keep the session reserved until its worker actually retires.

        ``children`` (default ``keep``) says what happens to the work the conversation
        started: ``keep`` leaves it running, ``stop`` cancels it too
        (``docs/design/stop-and-restart.md``). Return 204 even when already idle.
        """
        from clio_agent.gact.routes.session_cancellation import (  # noqa: PLC0415
            StopRequest,
            cancel_session_state_async,
        )

        parsed = StopRequest.model_validate(body or {})
        await cancel_session_state_async(app, deps, sid, parsed.children)
        return Response(status_code=204)

    @app.get("/v1/sessions/{sid}/stop-scope")
    async def session_stop_scope(sid: str) -> dict[str, Any]:
        """The open work a Stop with ``children: stop`` would reach."""
        from clio_agent.gact.routes.session_cancellation import stop_scope  # noqa: PLC0415

        if await run_off_loop(app.state.sessions.get, sid) is None:
            raise HTTPException(status_code=404, detail="Session unavailable")
        rows = await app.state.task_history.io.run(stop_scope, app, sid)
        return {"session_id": sid, "open_children": rows}
