"""Message ledger routes for the GACT server (#714).

This concern owns the session message surface: the turn-entry POST plus the
read/search/delete views over a session's stored messages.

* Turn entry -- ``POST /v1/sessions/{sid}/messages``: validate the LM-config
  state + any per-message / per-session model override, gate image parts against
  the active provider's multimodal capability, then ack immediately while the
  agent turn runs in the background via ``deps.start_background_user_turn`` (the
  turn engine in :mod:`clio_agent.gact.turn`). Real LM turns run for minutes, so
  the POST returns the stored user message id rather than holding the connection
  open; clients consume progress over the SSE channel.
* Read -- ``GET /v1/sessions/{sid}/messages`` (newest-first ledger) +
  ``GET /v1/sessions/{sid}/messages/{message_id}`` (SPEC §6.3 drill-down).
* Search -- ``GET /v1/sessions/{sid}/messages/search``: case-insensitive
  substring search with a crude recency-biased ranking.
* Delete -- ``DELETE /v1/sessions/{sid}/messages/{message_id}`` (session-scoped)
  and ``DELETE /v1/messages/{message_id}`` (global, optionally session-hinted);
  both are permission-gated and reserve the target through ``message.deleted`` publication.

The module imports only leaf packages (events, providers/config read helpers,
types, stdlib) and never loads :mod:`clio_agent.gact.app`. The cross-concern
helpers the delete + turn-entry paths need (the destructive-action guard, the
ledger replace, the background-turn entrypoint, the active-model ref + its
unsupported-override error, and the agent-not-available error) travel on
:class:`GactDeps`; the model-ref / multimodal read helpers come from
:mod:`clio_agent.gact.providers.config` (their single source).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal, cast

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from clio_agent.gact import run_clock, session_warmup
from clio_agent.gact.conversation_copy import stored_messages
from clio_agent.gact.events import Event
from clio_agent.gact.message_wire import normalize_thought_ownership
from clio_agent.gact.metrics_counters import conversation_count
from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop
from clio_agent.gact.protocol_v3 import project_for_request, transcript_entities
from clio_agent.gact.routes.response_feedback import register_response_feedback_routes
from clio_agent.gact.routes.transcript_change import transcript_change
from clio_agent.gact.transcript_reads import session_messages
from clio_agent.gact.types import (
    ErrorEnvelope,
    ErrorInfo,
    Message,
    PostMessageRequest,
    PostMessageResponse,
)

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps
    from clio_agent.gact.sessions import Session as StoredSession


def register_messages_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the session message ledger routes on ``app``.

    Handlers close over the ``app`` argument (FastAPI's decorators need it) and
    reach the session/message state + the live event bus through ``app.state``.
    The cross-concern ``build_app`` helpers (destructive-action guard, ledger
    replace, background-turn entrypoint, active-model ref + its override error,
    agent-not-available error) travel through ``deps`` rather than importing back
    into ``gact.app``. The message-delete helpers below are concern-private.
    """
    register_response_feedback_routes(app)

    @app.get("/v1/sessions/{sid}/legacy-transcript")
    async def read_legacy_transcript(sid: str) -> dict[str, Any]:
        """Inspect retained legacy variants without restoring them as visible conversation."""
        from clio_agent.gact.transcript_migration import legacy_transcript

        if app.state.sessions.get(sid) is None:
            raise _session_not_found(sid)
        return {"legacy_transcript": await run_off_loop(legacy_transcript, app, sid)}

    def _session_not_found(sid: str) -> HTTPException:
        from clio_agent.gact.message_submission_errors import session_not_found  # noqa: PLC0415

        return session_not_found(sid)

    def _plain_not_found(sid: str) -> HTTPException:
        return HTTPException(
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

    def _before_not_found(sid: str, before: str) -> HTTPException:
        return HTTPException(
            status_code=404,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="not_found",
                    message=f"message not found: {before}",
                    details={"session_id": sid, "message_id": before},
                    recoverable=False,
                )
            ).model_dump(exclude_none=True),
        )

    def _message_not_found(message_id: str, *, session_id: str = "") -> HTTPException:
        details = {"message_id": message_id}
        if session_id:
            details["session_id"] = session_id
        return HTTPException(
            status_code=404,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="not_found",
                    message=f"message not found: {message_id}",
                    details=details,
                    recoverable=False,
                )
            ).model_dump(exclude_none=True),
        )

    def _message_owner(message_id: str) -> str | None:
        """Discover a candidate without reserving or rehydrating unrelated sessions."""
        from clio_agent.gact.transcript_reads import read_transcript

        for sid in list(app.state.messages):
            if any(m.session_id == sid and m.id == message_id for m in read_transcript(app, sid)):
                return sid
        return None

    async def _delete_message_from_session(sid: str, message_id: str) -> Response:
        if app.state.sessions.get(sid) is None:
            raise _session_not_found(sid)
        async with transcript_change(app, sid) as sess:
            # Edit only a private snapshot; replacement owns the live ledger.
            messages = await join_off_loop(stored_messages, app, sid)
            for index, message in enumerate(messages):
                if message.session_id == sid and message.id == message_id:
                    removed = messages.pop(index)
                    break
            else:
                raise _message_not_found(message_id, session_id=sid)
            deps.guard_direct_destructive_action(
                app,
                session_id=sid,
                workspace_id=sess.workspace_id,
                tool_name="gact.message.delete",
                args={"message_id": message_id, "session_id": sid},
                summary=f"delete message {message_id} from session {sid}",
                reason="user_requested_message_delete",
            )
            await join_cleanup(_commit_message_delete(sid, removed, messages))
        return Response(status_code=204)

    async def _commit_message_delete(sid: str, removed: Message, messages: list[Message]) -> None:
        from clio_agent.gact.assignment_wakes import forget_removed_wakes
        from clio_agent.gact.routes.session_a2ui_preservation import preserve_a2ui
        from clio_agent.gact.session_export_active import (
            append_rollback_metadata_patch,
            build_rollback_record,
            record_rollback_event,
        )
        from clio_agent.gact.session_input import withdraw_message_inputs

        retained = preserve_a2ui(sid, messages, [removed], "message_delete")
        await run_off_loop(withdraw_message_inputs, app, sid, [removed.id])
        await run_off_loop(forget_removed_wakes, app, sid, [removed])
        await run_off_loop(deps.replace_session_messages, app, sid, retained)
        record = build_rollback_record(
            sid,
            operation="message_delete",
            deleted_messages=[removed],
            kept_messages=retained,
            target_message_id=removed.id,
            include_target=True,
        )
        count = conversation_count(retained)

        def persist_delete_session() -> StoredSession | None:
            current = app.state.sessions.get(sid)
            if current is None:
                return None
            return app.state.sessions.update(
                sid,
                message_count=count,
                metadata_patch=append_rollback_metadata_patch(current.metadata, record),
            )

        updated = await run_off_loop(persist_delete_session)
        if updated is None:
            raise _session_not_found(sid)
        await run_off_loop(record_rollback_event, app, sid, record)
        app.state.bus.publish(
            Event(
                type="message.deleted",
                session_id=sid,
                payload={"message_id": removed.id, "session_id": sid},
            )
        )

    def _live_assistant_message(sid: str) -> Message | None:
        """Return the in-flight assistant projection for reload parity."""

        live_ids = getattr(app.state, "live_assistant_message_ids", {}) or {}
        msg_id = str(live_ids.get(sid) or "")
        if not msg_id:
            return None
        live_parts = list((getattr(app.state, "live_assistant_parts", {}) or {}).get(sid, []))
        if not live_parts:
            return None
        # #737 S7: overlay the coalesced live-edge text onto the still-open part so a
        # mid-stream reload reflects the growing edge (else its text is empty until the
        # part closes). A no-op unless the live edge is engaged (flag + atoms regime).
        from clio_agent.gact.live_edge import overlay_in_flight_part  # noqa: PLC0415

        live_parts = overlay_in_flight_part(app, sid, live_parts)
        now = datetime.now(timezone.utc).isoformat()
        registry = getattr(app.state, "turn_transcripts", None)
        transcript = registry.get(sid) if registry is not None else None
        live = transcript if transcript is not None and transcript.message_id == msg_id else None
        return Message(
            id=msg_id,
            turn_id=(
                live.turn_id
                if live is not None
                else str(getattr(live_parts[0], "turn_id", "") or "")
            ),
            session_id=sid,
            role="assistant",
            # The reply's start, not this reload's instant (stable across reloads).
            created_at=live.created_at_iso if live is not None else now,
            updated_at=now,
            parts=live_parts,
            metadata={"live": True, "status": "running"},
        )

    # ---- GET /v1/sessions/{sid}/messages/search (BBB27) ---------------

    @app.get("/v1/sessions/{sid}/tools/{call_id}/presentation/{block_id}")
    async def get_tool_presentation_content(
        sid: str,
        call_id: str,
        block_id: str,
        cursor: int = 0,
        result_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Page persisted presentation content within the owning session only."""

        from clio_agent.gact.tool_presentation_content import tool_presentation_content

        if app.state.sessions.get(sid) is None:
            raise _session_not_found(sid)
        return await run_off_loop(
            tool_presentation_content, app, sid, call_id, block_id, cursor, result_sha256
        )

    def _active_message_ids(sid: str, sess: Any) -> frozenset[str]:
        """The message whose tool calls a live owner still runs (none when idle)."""

        live_id = str((getattr(app.state, "live_assistant_message_ids", {}) or {}).get(sid) or "")
        turn_task = app.state.in_flight_turns.get(sid)
        runner = getattr(app.state, "turn_runner", None)
        # The turn runner owns the segment's reservation; ``in_flight_turns`` is a
        # legacy view it no longer fills, so reading only that left every running
        # call projected as ``unknown``.
        owns_turn = (turn_task is not None and not turn_task.done()) or (
            runner is not None and runner.busy(sid)
        )
        paused = sess.status in {"waiting_user", "waiting_permission"}
        return frozenset({live_id}) if live_id and (owns_turn or paused) else frozenset()

    @app.get("/v1/sessions/{sid}/injections")
    async def get_injection_bodies(sid: str, ids: str, message_id: str = "") -> dict[str, Any]:
        """Full injection blocks that the transcript list names by reference."""

        from clio_agent.gact.injection_bodies import MAX_INJECTION_BODIES, injection_bodies

        sess = app.state.sessions.get(sid)
        if sess is None:
            raise _session_not_found(sid)
        part_ids = list(dict.fromkeys(value for value in ids.split(",") if value))
        if not part_ids or len(part_ids) > MAX_INJECTION_BODIES:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message=f"ids must name 1 to {MAX_INJECTION_BODIES} injections",
                        details={"session_id": sid, "count": len(part_ids)},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        live = _live_assistant_message(sid)
        return await run_off_loop(
            lambda: injection_bodies(app, sid, part_ids, message_id=message_id, live=live)
        )

    @app.get("/v1/sessions/{sid}/tools")
    async def get_tool_bodies(sid: str, ids: str, message_id: str = "") -> dict[str, Any]:
        """The whole rows of tool calls the transcript list names by reference.

        ``ids`` is a comma-separated list of call ids (at most
        :data:`~clio_agent.gact.tool_bodies.MAX_TOOL_BODIES`); ``message_id`` names
        the message holding them when known. Returns ``{tools, missing}``.
        """

        from clio_agent.gact.tool_bodies import MAX_TOOL_BODIES, tool_bodies

        sess = app.state.sessions.get(sid)
        if sess is None:
            raise _session_not_found(sid)
        call_ids = list(dict.fromkeys(value for value in ids.split(",") if value))
        if not call_ids or len(call_ids) > MAX_TOOL_BODIES:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message=f"ids must name 1 to {MAX_TOOL_BODIES} tool calls",
                        details={"session_id": sid, "count": len(call_ids)},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        live = _live_assistant_message(sid)
        active_ids = _active_message_ids(sid, sess)
        return await run_off_loop(
            lambda: tool_bodies(
                app,
                sid,
                call_ids,
                message_id=message_id,
                live=live,
                active_message_ids=active_ids,
            )
        )

    @app.get("/v1/sessions/{sid}/tools/{call_id}/media/{block_id}")
    async def get_tool_media(
        sid: str,
        call_id: str,
        block_id: str,
        message_id: str = "",
        result_sha256: str | None = None,
    ) -> Response:
        """One media block's bytes, read from the result content block that holds them."""

        from clio_agent.gact.inline_safety import inline_safe
        from clio_agent.gact.tool_bodies import ToolMediaNotFound, tool_media

        if app.state.sessions.get(sid) is None:
            raise _session_not_found(sid)
        live = _live_assistant_message(sid)
        try:
            data, media_type = await run_off_loop(
                lambda: tool_media(
                    app,
                    sid,
                    call_id,
                    block_id,
                    message_id=message_id,
                    result_sha256=result_sha256,
                    live=live,
                )
            )
        except ToolMediaNotFound:
            raise HTTPException(status_code=404, detail="Tool media not found in session") from None
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return inline_safe(
            Response(
                content=data,
                media_type=media_type,
                headers={"Cache-Control": "private, max-age=3600"},
            ),
            media_type,
        )

    @app.get("/v1/sessions/{sid}/messages/search")
    async def search_messages(sid: str, q: str = "") -> dict[str, Any]:
        """Case-insensitive substring search across stored messages.

        Returns ``{matches: [{message_id, part_id, snippet, score}]}``.
        Score is a crude recency-biased ranking: newer hits score
        higher (+0.01 per message index) so identical snippets
        surface in turn order.
        """

        sess = app.state.sessions.get(sid)
        if sess is None:
            raise _session_not_found(sid)
        needle = q.strip().lower()
        if not needle:
            return {"matches": []}

        matches: list[dict[str, Any]] = []
        rows = await session_messages(app, sid)
        for idx, m in enumerate(rows):
            for part in m.parts:
                text = (part.text or "").lower()
                i = text.find(needle)
                if i < 0:
                    continue
                # 60-char snippet window centered on the hit.
                start = max(0, i - 30)
                end = min(len(part.text), i + len(needle) + 30)
                snippet = part.text[start:end]
                if start > 0:
                    snippet = "…" + snippet
                if end < len(part.text):
                    snippet = snippet + "…"
                matches.append(
                    {
                        "message_id": m.id,
                        "part_id": part.id,
                        "snippet": snippet,
                        "score": 1.0 + (idx * 0.01),
                    }
                )
        matches.sort(key=lambda r: r["score"], reverse=True)
        return {"matches": matches}

    # ---- POST /v1/sessions/{sid}/messages (BBB9) ---------------------
    # Non-streaming turn: 1 request, 1 response body containing both
    # the stored user message + the assistant's reply. Streaming
    # (SSE on /v1/sessions/{sid}/events) lands in BBB10.

    @app.post("/v1/sessions/{sid}/messages", response_model=PostMessageResponse)
    async def post_message(
        sid: str,
        req: PostMessageRequest,
        background_tasks: BackgroundTasks,
        response: Response,
    ) -> PostMessageResponse:
        """Accept a user message and ack immediately. The agent turn
        runs in the background; clients consume progress via the SSE
        channel (message.created, message.part.delta, ..., message.completed).

        Returning early matters: real LM turns can run for minutes
        (DSPy ReAct loops × 5-15s per Claude call). Holding the POST
        connection open for the whole turn means TUI timeouts, broken
        streaming UX, and no way to surface progress to the user.
        """

        # #1057 B2 (BLOCKER): reject — never strip — any client metadata that
        # collides with an internal turn-control key. A smuggled ``hook_defer_resume``
        # bypasses the UserPromptSubmit hook; the rest are equivalent escalation
        # vectors (plan-exit resume, stop-defer redrive, scheduled/synthetic
        # markers, ...). Server-side producers (`_stage_resume_turn`, the scheduler,
        # the steer fold) build their metadata internally and never route through
        # this body, so they are unaffected.
        from clio_agent.gact.messaging import raise_on_reserved_metadata  # noqa: PLC0415

        raise_on_reserved_metadata(sid, req.metadata)
        # The whole acceptance decision — provider readiness, model selection,
        # part/resource validation, idempotent replay, and start-vs-steer delivery —
        # lives in the single owner module ``gact.message_submission``, so every
        # producer (this route, the queued-message promotion, the idle hook) accepts
        # a message through EXACTLY the same path.
        # ``accept_message_async`` resolves this submission's context references in
        # a worker thread BEFORE entering the synchronous acceptance path, so a
        # reference-carrying POST no longer hashes files and folds evidence
        # ledgers on the event loop.
        # #1448: a message naming a pending question IS that question's answer.
        from clio_agent.gact import first_chat_gate  # noqa: PLC0415
        from clio_agent.gact.message_submission import (  # noqa: PLC0415
            accept_message_async,
            sent_text,
        )
        from clio_agent.gact.session_auto_title import (  # noqa: PLC0415
            schedule_fast_title,
            title_from_first_message,
        )

        with first_chat_gate.message_submission(app):
            ack, status_code = await accept_message_async(app, deps, sid, req)
        if ack.state == "started" and not ack.idempotent_replay and ack.task_handle:
            await run_clock.start(app, sid, ack.task_handle, req.timeout_s)
        if status_code == 202:
            # The message as it was sent, which a behavior may have changed.
            text = await run_off_loop(sent_text, app, sid, ack.message_id, req.extract_text())
            immediate = await join_off_loop(title_from_first_message, app, sid, text)
            if immediate:
                schedule_fast_title(app, sid, text, immediate)
        del background_tasks
        response.status_code = status_code
        return ack

    @app.get("/v1/sessions/{sid}/messages", response_model=None)
    async def list_messages(
        sid: str,
        request: Request,
        include_system: bool = True,
        limit: int | None = None,
        before: str | None = None,
        scope: Literal["durable", "active"] = "durable",
    ) -> dict[str, Any] | JSONResponse:
        """List messages in a session, newest-first, with optional paging (#232).

        Today: in-memory log populated by POST /messages; returns
        empty when the session exists but has no turns yet. The v0.1
        wire shape (no pagination header, bare array) is what every
        v0.1 backend does; v0.2 clients accept both.

        Query params (all optional — omitting every one reproduces the
        historical full-ledger, newest-first, ``next_cursor: null`` behaviour):

        * ``include_system`` — when ``False``, drop ``role == "system"``
          messages from the page (SPEC §4.4: system messages default-included,
          suppressible via ``?include_system=false``).
        * ``limit`` — return at most this many NEWEST messages (after ``before``
          is applied). Must be ``> 0``; ``<= 0`` raises a 422 validation error.
          A bounded request reads only its page from the message lane by range
          (:mod:`clio_agent.gact.transcript_pages`); older messages are not read.
        * ``before`` — cursor: return only messages strictly OLDER (earlier in
          chronological order) than the message whose id equals ``before``. An
          unknown id raises a 404 (mirrors ``get_message``). The live in-flight
          assistant projection is the newest message, so it only appears on the
          newest page (``before`` unset).

        ``next_cursor`` is the id of the OLDEST message in the returned page when
        ``limit`` truncated the result (older messages remain beyond this page);
        otherwise it stays ``null``.

        A paged (``limit``) GACT 0.3 read is also bounded by size
        (``limits.transcript_page_chars``):
        whole messages join it newest first until their projected rows exceed the
        budget, at least one always does, and ``next_cursor`` names where the rest
        begin. A tool row inlines a small output and presentation and names a larger
        one by reference (``body``), read whole from ``GET /v1/sessions/{sid}/tools``;
        a media block names its bytes by ``uri``.
        """

        sess = app.state.sessions.get(sid)
        if sess is None:
            raise _session_not_found(sid)
        if before is None:  # the conversation is opened: load its agent's servers (B3)
            session_warmup.start_session_warmup(app, sid, trigger="conversation_opened")
        if limit is not None and limit <= 0:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="validation_error",
                        message="limit must be a positive integer",
                        details={"session_id": sid, "limit": limit},
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )

        projection_cursor = str(app.state.bus.latest_event_id(sid))
        # TUI (and SPEC §6.4) expect newest-first with an optional
        # cursor for older pages. We store chronologically so reverse
        # at read time. Apply filters against the chronological list
        # first, then reverse, then truncate — see the docstring for
        # the exact ordering contract.
        # A newly created session has no ledger blob yet. Native stores may
        # surface that missing blob as a transport failure instead of applying
        # the mapping default. Preserve a first turn already staged in the
        # resident set, but never materialize an absent durable ledger while the
        # authoritative session count is still zero.
        messages = app.state.messages
        index = getattr(app.state, "transcript_index", None)
        has_persisted_ledger = bool(index is not None and index.has_session(sid))
        # A bounded request reads only its page from the message lane by range
        # (gact.transcript_pages): opening a conversation never materializes it.
        page = None
        if limit is not None and (sess.message_count > 0 or has_persisted_ledger):
            from clio_agent.gact.protocol.constants import GACT_V2, GACT_V3  # noqa: PLC0415
            from clio_agent.gact.protocol.v3.tool_reference import (  # noqa: PLC0415
                transcript_page_chars,
            )
            from clio_agent.gact.transcript_pages import (  # noqa: PLC0415
                MessagePage,
                PageCursorNotFound,
                read_message_page,
            )

            is_v3_req = str(getattr(request.state, "protocol_version", GACT_V2)) == GACT_V3
            page_max_bytes = (
                max(4 * transcript_page_chars(), 4 * 1024 * 1024) if is_v3_req else None
            )

            def _read_active_page() -> MessagePage | None:
                from clio_agent.gact.session_export_review import (  # noqa: PLC0415
                    filter_active_visual_page_messages,
                )

                collected: list[Message] = []
                cursor = before
                seen_cursors: set[str] = set()
                fetch_limit = max(limit + 1, 1)
                has_more = False
                source: str | None = None
                while True:
                    raw_page = read_message_page(
                        app,
                        sid,
                        limit=fetch_limit,
                        before=cursor,
                        include_system=include_system,
                        max_bytes=page_max_bytes,
                    )
                    if raw_page is None:
                        return None
                    if source is None:
                        source = raw_page.source
                    raw_rows = list(raw_page.messages)
                    if not raw_rows:
                        has_more = False
                        break
                    chunk_active = [
                        row
                        for row in filter_active_visual_page_messages(sess, raw_rows)
                        if row is not None
                    ]
                    if chunk_active:
                        collected = chunk_active + collected
                    if len(collected) >= limit + 1:
                        has_more = True
                        break
                    if not raw_page.has_more:
                        has_more = False
                        break
                    if (
                        page_max_bytes is not None
                        and len(raw_rows) < fetch_limit
                        and len(collected) > 0
                    ):
                        has_more = True
                        break
                    next_before = raw_rows[0].id
                    if not next_before or next_before in seen_cursors:
                        has_more = False
                        break
                    seen_cursors.add(next_before)
                    cursor = next_before
                if len(collected) > limit:
                    collected = collected[-limit:]
                    has_more = True
                return MessagePage(
                    messages=collected,
                    has_more=has_more,
                    source=source or "lane",
                )

            try:
                if scope == "active":
                    page = await run_off_loop(_read_active_page)
                else:
                    page = await run_off_loop(
                        read_message_page,
                        app,
                        sid,
                        limit=limit,
                        before=before,
                        include_system=include_system,
                        max_bytes=page_max_bytes,
                    )
            except PageCursorNotFound:
                raise _before_not_found(sid, before or "") from None
        if page is not None:
            chronological_rows = list(page.messages)
        elif sess.message_count == 0 and not has_persisted_ledger:
            get_if_resident = getattr(messages, "get_if_resident", None)
            if callable(get_if_resident):
                chronological_rows = list(cast(list[Message] | None, get_if_resident(sid)) or [])
            elif isinstance(messages, dict):
                chronological_rows = list(cast(list[Message], messages.get(sid, [])))
            else:
                chronological_rows = []
        else:
            # A cold atoms-regime ledger materializes from ARC's ``_events/m``
            # lane. Never make that native store read from the async route's
            # event-loop thread: it stalls progressive hydration and is rejected
            # by the ARC loop guard. Copy the materialized ledger in the worker so
            # response projection cannot race a concurrent in-place append.
            chronological_rows = await run_off_loop(
                lambda: list(cast(list[Message], messages.get(sid, [])))
            )

        # (1) Resolve ``before`` against the chronological list. The cursor names
        # a real stored message; return only rows strictly older than it. The
        # live in-flight projection is never a stored message, so it can never be
        # a valid ``before`` target — an unknown id is a 404 like get_message.
        if before is not None and page is None:
            cursor_index = next(
                (i for i, m in enumerate(chronological_rows) if m.id == before),
                -1,
            )
            if cursor_index < 0:
                raise _before_not_found(sid, before)
            chronological_rows = chronological_rows[:cursor_index]
        elif before is None:
            # The live assistant message is the NEWEST message and only belongs
            # on the newest page (``before`` unset). Paginating into the past
            # never appends it.
            live_assistant = _live_assistant_message(sid)
            if live_assistant is not None:
                stored_ids = {m.id for m in chronological_rows}
                if live_assistant.id not in stored_ids:
                    chronological_rows.append(live_assistant)

        # (2) Drop system messages when suppressed.
        if not include_system and page is None:
            chronological_rows = [m for m in chronological_rows if m.role != "system"]

        # (2b) For opt-in active scope on the unpaged/in-memory path, strip
        # rollback preservation carriers and discarded visual parts BEFORE
        # applying ``limit`` and ``next_cursor`` so pages never come back
        # falsely empty or carry phantom ``next_cursor`` values.
        if scope == "active" and page is None:
            from clio_agent.gact.session_export_review import (  # noqa: PLC0415
                filter_active_visual_page_messages,
            )

            chronological_rows = [
                candidate
                for candidate in filter_active_visual_page_messages(sess, chronological_rows)
                if candidate is not None
            ]

        # (3) Reverse to newest-first.
        rows = list(reversed(chronological_rows))

        # (4) Apply ``limit`` to the newest N, and (5) compute next_cursor: the id
        # of the oldest message in this page WHEN the limit truncated older rows.
        next_cursor: str | None = None
        if page is not None:
            assert limit is not None  # Only a bounded request creates a transcript page.
            # The live projection may have joined the newest page: the oldest row
            # it displaced is then the start of the next page.
            more = page.has_more or len(rows) > limit
            rows = rows[:limit]
            next_cursor = rows[-1].id if more and rows else None
        elif limit is not None and len(rows) > limit:
            rows = rows[:limit]
            if rows:
                next_cursor = rows[-1].id

        # #731: serialize via ``to_wire`` (not ``model_dump(exclude_none)``) so the
        # reloaded parts are byte-for-byte the slim, arrival-ordered shape the live
        # SSE stream delivered — a reloaded conversation matches what streamed.
        # #732/S2: normalize single-representation at the read boundary first, so a
        # pre-S2 message carrying BOTH a next_thought text row and a populated
        # tool_call.thought reloads with the redundant copy cleared (op-identity,
        # never a string compare); a no-op for post-S2 rows.
        def project_v3() -> JSONResponse:
            from clio_agent.gact.a2ui_catalogs.activation import (  # noqa: PLC0415
                session_catalog_resolver,
            )
            from clio_agent.gact.permission_delivery import overlay_waiting_calls
            from clio_agent.gact.protocol.v3.tool_reference import (
                approximate_chars,
                stamp_body_revisions,
                transcript_page_chars,
            )
            from clio_agent.gact.task_access import TaskAccess, TaskAccessDenied, TaskCaller
            from clio_agent.gact.tool_execution_projection import join_task_executions

            nonlocal rows, next_cursor
            history = getattr(app.state, "task_history", None)
            catalogs = session_catalog_resolver(app, sid)
            active_ids = _active_message_ids(sid, sess)

            def _subagent_links(page_rows: list[Message]) -> dict[str, dict[str, Any]]:
                links: dict[str, dict[str, Any]] = {}
                visible = {
                    part.handle_id
                    for row in page_rows
                    for part in row.parts
                    if part.type == "expert_handoff" and part.handle_id
                }
                if history is not None and visible:
                    access = TaskAccess(
                        history, TaskCaller(sid, app.state.human_principal, human_action=True)
                    )
                    for handle in visible:
                        try:
                            task = access.require(handle, "read")
                        except TaskAccessDenied:
                            continue  # Retained handoff text grants no child-session disclosure.
                        if task.kind == "Subagent":
                            links[handle] = {"child_session_id": task.owner.session_id}
                return links

            from clio_agent.gact.protocol.v3.artifact_projection import (  # noqa: PLC0415
                artifact_created_at_lookup,
            )

            artifact_created_at = artifact_created_at_lookup(app)

            def project(
                page_rows: list[Message],
                *,
                wires: list[dict[str, Any]] | None = None,
            ) -> dict[str, Any]:
                # ``page_rows`` is newest-first for the 0.2 page; the v3 projection is
                # ledger-ordered and preserves what it is given, so hand it the
                # chronological view rather than making it re-sort by wall clock.
                return transcript_entities(
                    list(reversed(wires if wires is not None else page_rows)),
                    sid,
                    subagent_links=_subagent_links(page_rows),
                    catalogs=catalogs,
                    active_message_ids=active_ids,
                    bodies=False,
                    artifact_created_at=artifact_created_at,
                )

            # A paged read is bounded by size as well as count: one message holds
            # a whole turn. Whole messages join newest first until the budget is
            # spent (at least one always does); the rest page in by ``next_cursor``.
            # A read without ``limit`` keeps its full-ledger meaning.
            if limit is not None:
                budget = transcript_page_chars()
                kept_wires: list[dict[str, Any]] = []
                spent = 0
                for row in rows:
                    wire = row.to_wire()
                    single = transcript_entities(
                        [wire],
                        sid,
                        subagent_links=_subagent_links([row]),
                        catalogs=catalogs,
                        active_message_ids=active_ids,
                        bodies=False,
                        artifact_created_at=artifact_created_at,
                    )
                    tool_rows = {str(tool["id"]): tool for tool in single["tools"]}
                    size = 0
                    for projected_row in single["messages"]:
                        size += approximate_chars(projected_row)
                        for block in projected_row.get("blocks") or []:
                            tool = tool_rows.get(str(block.get("tool_id") or ""))
                            if tool is not None:
                                size += approximate_chars(tool)
                    if kept_wires and spent + size > budget:
                        break
                    spent += size
                    kept_wires.append(wire)
                if len(kept_wires) < len(rows):
                    rows = rows[: len(kept_wires)]
                    next_cursor = rows[-1].id
                snapshot = project(rows, wires=kept_wires)
            else:
                snapshot = project(rows)
            message_ids = {
                part.call_id: row.id for row in rows for part in row.parts if part.call_id
            }
            snapshot["tools"] = join_task_executions(
                app, sid, snapshot["tools"], message_ids=message_ids
            )
            snapshot["tools"] = overlay_waiting_calls(app, sid, snapshot["tools"])
            stamp_body_revisions(snapshot["tools"])
            # Replay from before materialization so a concurrent task change is not lost.
            snapshot["cursor"] = projection_cursor
            # The paging cursor is a MESSAGE id and a different fact from the
            # event cursor above; dropping it left a v3 client with no way to
            # page into the past that a v2 client had.
            snapshot["next_cursor"] = next_cursor
            if scope == "active":
                snapshot["scope"] = "active"
            return JSONResponse(content=snapshot)

        from clio_agent.gact.protocol.v3.injection_reference import bound_v2_message_wire

        def project_v2() -> dict[str, Any]:
            payload: dict[str, Any] = {
                "messages": [
                    bound_v2_message_wire(normalize_thought_ownership(m).to_wire(), sid)
                    for m in rows
                ],
                "next_cursor": next_cursor,
            }
            if scope == "active":
                payload["scope"] = "active"
            return payload

        return await run_off_loop(
            project_for_request,
            request,
            v3=project_v3,
            v2=project_v2,
        )

    @app.get("/v1/sessions/{sid}/messages/{message_id}")
    async def get_message(sid: str, message_id: str) -> dict[str, Any]:
        """SPEC §6.3 drill-down for one stored message."""

        if app.state.sessions.get(sid) is None:
            raise _session_not_found(sid)
        for msg in await session_messages(app, sid):
            if msg.id == message_id:
                # #731: slim, arrival-ordered parts (matches SSE). #732/S2: read-
                # boundary single-representation normalization (see list_messages).
                value = normalize_thought_ownership(msg).to_wire()
                if msg.role == "user":
                    receipt = await app.state.task_history.io.run(
                        app.state.task_history.committed_notification_input, sid, msg.id
                    )
                    value["metadata"] = {
                        **value.get("metadata", {}),
                        "recipient_input": receipt.model_dump(
                            mode="json",
                            include={
                                "id",
                                "session_id",
                                "assignment_id",
                                "iteration_id",
                                "turn_id",
                                "boundary",
                            },
                        )
                        if receipt is not None
                        else None,
                    }
                return value
        raise HTTPException(
            status_code=404,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="not_found",
                    message=f"message not found: {message_id}",
                    details={"session_id": sid, "message_id": message_id},
                    recoverable=False,
                )
            ).model_dump(exclude_none=True),
        )

    # ---- DELETE /v1/sessions/{sid}/messages/{id} + /v1/messages/{id} --

    @app.delete("/v1/sessions/{sid}/messages/{message_id}")
    async def delete_session_message(sid: str, message_id: str) -> Response:
        return await _delete_message_from_session(sid, message_id)

    @app.delete("/v1/messages/{message_id}")
    async def delete_message(message_id: str, session_id: str = "") -> Response:
        # Forks can share message ids. Never retarget a stale lookup to another copy.
        sid: str | None = session_id or await run_off_loop(_message_owner, message_id)
        if sid is None:
            raise _message_not_found(message_id)
        return await _delete_message_from_session(sid, message_id)
