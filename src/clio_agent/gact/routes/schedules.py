"""Scheduled-turn routes for the GACT server (#714, iowarp/clio-agent#21).

The "schedules" concern is CLIO's cron-driven turn surface: a session can
register cron expressions that the boot-time scheduler tick
(``_scheduler_tick`` in :mod:`clio_agent.gact.app`) fires as background turns.
These routes are the CRUD over the :class:`~clio_agent.gact.scheduler.ScheduleStore`
that the tick loop reads:

* ``GET /v1/sessions/{sid}/schedules`` -- list a session's scheduled turns.
* ``POST /v1/sessions/{sid}/schedules`` -- add a ``cron``/``run_at`` + ``question`` schedule.
* ``DELETE /v1/schedules/{schedule_id}`` -- delete a schedule (policy-gated, cancel-both).

Cron expressions are evaluated in each schedule's own ``timezone`` (P4.3 #1081 — local
wall clock, DST-correct); every row carries its ``timezone`` and the list envelope's
``cron_timezone`` reports the server's default local zone so clients need not guess.

The store lives on ``app.state.schedules`` and the scheduler tick task owns the
actual firing, so these handlers only mutate the store; they never duplicate the
background-turn launch path. The delete route is a direct destructive action, so
it routes through the shared permission/audit guard carried on
:class:`~clio_agent.gact.routes.deps.GactDeps`. The module imports only leaf
packages (types, stdlib, FastAPI) and never loads :mod:`clio_agent.gact.app`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Optional
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import Response

from clio_agent.gact import conversation_restart_hold, conversation_stop_hold
from clio_agent.gact.cron_tools import cancel_schedule
from clio_agent.gact.off_loop import join_off_loop, run_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.scheduler import CronError, default_timezone_name
from clio_agent.gact.session_input import accept_session_input
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.work_state import retained_work_history, work_snapshot

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def _work_rows(app: FastAPI, sid: str) -> tuple[list[Any], list[Mapping[str, Any]]]:
    """The session's messages and its current schedules, read with blocking store I/O."""
    messages = getattr(app.state, "messages", {})
    rows = list(messages.get(sid, [])) if hasattr(messages, "get") else []
    schedule_store = getattr(app.state, "schedules", None)
    schedules = (
        [row.to_wire() for row in schedule_store.list(session_id=sid)]
        if schedule_store is not None
        else []
    )
    return rows, schedules


def _all_schedules_with_sessions(
    app: FastAPI, session_id: Optional[str] = None
) -> list[dict[str, Any]]:
    """Read schedules across sessions and attach lightweight session metadata off-loop."""
    schedule_store = getattr(app.state, "schedules", None)
    if schedule_store is None:
        return []
    rows = schedule_store.list(session_id=session_id)
    session_cache: dict[str, Any] = {}
    enriched: list[dict[str, Any]] = []
    for sch in rows:
        if sch.session_id not in session_cache:
            session_cache[sch.session_id] = app.state.sessions.get(sch.session_id)
        sess = session_cache[sch.session_id]
        wire = sch.to_wire()
        wire["session_title"] = str(getattr(sess, "title", "") or "") if sess is not None else ""
        wire["workspace_id"] = (
            str(getattr(sess, "workspace_id", "") or "") if sess is not None else ""
        )
        wire["session_archived"] = (
            bool(getattr(sess, "archived", False)) if sess is not None else False
        )
        enriched.append(wire)
    return enriched


def _message_text_summary(message: Any, limit: int = 200) -> str:
    parts = getattr(message, "parts", None) or []
    chunks: list[str] = []
    for part in parts:
        part_type = getattr(part, "type", None) or (
            part.get("type") if isinstance(part, Mapping) else None
        )
        if part_type != "text":
            continue
        text = getattr(part, "text", None) or (
            part.get("text") if isinstance(part, Mapping) else None
        )
        if isinstance(text, str) and text.strip():
            chunks.append(text.strip())
    if not chunks:
        return ""
    combined = " ".join(" ".join(chunks).split())
    if len(combined) <= limit:
        return combined
    return combined[: limit - 1].rstrip() + "…"


def _schedule_runs(app: FastAPI, schedule_id: str, session_id: str) -> list[dict[str, Any]]:
    """Project past and in-flight fires of one schedule from the session ledger."""
    messages_store = getattr(app.state, "messages", {})
    rows = list(messages_store.get(session_id, [])) if hasattr(messages_store, "get") else []
    ordered = sorted(rows, key=lambda row: str(getattr(row, "created_at", "") or ""))
    turn_runner = getattr(app.state, "turn_runner", None)
    session_busy = bool(turn_runner.busy(session_id)) if turn_runner is not None else False

    assistant_by_turn: dict[str, list[Any]] = {}
    for msg in ordered:
        if getattr(msg, "role", "") == "assistant":
            tid = str(getattr(msg, "turn_id", "") or "")
            if tid:
                assistant_by_turn.setdefault(tid, []).append(msg)

    runs: list[dict[str, Any]] = []
    seen_turn_ids: set[str] = set()
    for idx, msg in enumerate(ordered):
        if getattr(msg, "role", "") != "user":
            continue
        meta = getattr(msg, "metadata", None)
        if not isinstance(meta, Mapping) or meta.get("schedule_id") != schedule_id:
            continue
        msg_id = str(getattr(msg, "id", "") or "")
        turn_id = str(getattr(msg, "turn_id", "") or msg_id)
        if turn_id:
            seen_turn_ids.add(turn_id)
        replies = list(assistant_by_turn.get(turn_id, []))
        if not replies:
            for follow in ordered[idx + 1 :]:
                role = getattr(follow, "role", "")
                if role == "user":
                    break
                if role == "assistant":
                    replies.append(follow)
        reply = replies[-1] if replies else None
        error_text = ""
        error_info_wire: dict[str, Any] | None = None
        completed_at = ""
        reply_id = ""
        summary = ""
        if reply is not None:
            reply_id = str(getattr(reply, "id", "") or "")
            completed_at = str(
                getattr(reply, "updated_at", "") or getattr(reply, "created_at", "") or ""
            )
            summary = _message_text_summary(reply)
            error_info = getattr(reply, "error_info", None)
            stop_reason = str(getattr(reply, "stop_reason", "") or "").lower()
            if error_info is not None:
                outcome = "failed"
                error_text = str(getattr(error_info, "message", "") or "")
                error_info_wire = (
                    error_info.model_dump(exclude_none=True)
                    if hasattr(error_info, "model_dump")
                    else None
                )
            elif stop_reason in {"cancelled", "canceled", "stopped", "interrupted"}:
                outcome = "stopped"
            else:
                outcome = "completed"
        elif session_busy and idx == len(ordered) - 1:
            outcome = "running"
        else:
            outcome = "running" if session_busy else "queued"
        run_row: dict[str, Any] = {
            "id": turn_id or msg_id,
            "schedule_id": schedule_id,
            "session_id": session_id,
            "turn_id": turn_id,
            "message_id": msg_id,
            "reply_message_id": reply_id,
            "fired_at": str(getattr(msg, "created_at", "") or ""),
            "completed_at": completed_at,
            "outcome": outcome,
            "manual": bool(meta.get("manual_run")),
            "summary": summary,
            "error": error_text,
        }
        if error_info_wire is not None:
            run_row["error_info"] = error_info_wire
        runs.append(run_row)

    # Also read schedule mail items (pending, active, and completed) from task history.
    history = getattr(app.state, "task_history", None)
    if history is not None:
        try:
            mail_items = (
                history.session_mail(session_id)
                if hasattr(history, "session_mail")
                else history.pending_mail(session_id)
            )
        except Exception:  # noqa: BLE001 - best-effort mail projection
            mail_items = ()
        for item in mail_items:
            if getattr(item, "kind", "") != "schedule":
                continue
            try:
                value = history.read_content(item.content)
            except Exception:  # noqa: BLE001
                continue
            meta = value.get("metadata") if isinstance(value, Mapping) else None
            if not isinstance(meta, Mapping) or meta.get("schedule_id") != schedule_id:
                continue
            admission = getattr(item, "admission", None)
            admitted_turn = str(getattr(admission, "turn_id", "") or "")
            if admitted_turn and admitted_turn in seen_turn_ids:
                continue
            if admitted_turn:
                seen_turn_ids.add(admitted_turn)
            replies = list(assistant_by_turn.get(admitted_turn, [])) if admitted_turn else []
            reply = replies[-1] if replies else None
            reply_id = ""
            completed_at = ""
            summary = ""
            error_text = ""
            error_info_wire = None
            if reply is not None:
                reply_id = str(getattr(reply, "id", "") or "")
                reply_meta = getattr(reply, "metadata", None)
                is_live = isinstance(reply_meta, Mapping) and (
                    bool(reply_meta.get("live")) or reply_meta.get("status") == "running"
                )
                error_info = getattr(reply, "error_info", None)
                stop_reason = str(getattr(reply, "stop_reason", "") or "").lower()
                if is_live:
                    outcome = "running"
                elif error_info is not None:
                    outcome = "failed"
                    error_text = str(getattr(error_info, "message", "") or "")
                    error_info_wire = (
                        error_info.model_dump(exclude_none=True)
                        if hasattr(error_info, "model_dump")
                        else None
                    )
                    completed_at = str(
                        getattr(reply, "updated_at", "") or getattr(reply, "created_at", "") or ""
                    )
                elif stop_reason in {"cancelled", "canceled", "stopped", "interrupted"}:
                    outcome = "stopped"
                    completed_at = str(
                        getattr(reply, "updated_at", "") or getattr(reply, "created_at", "") or ""
                    )
                else:
                    outcome = "completed"
                    summary = _message_text_summary(reply)
                    completed_at = str(
                        getattr(reply, "updated_at", "") or getattr(reply, "created_at", "") or ""
                    )
            else:
                outcome = "running" if session_busy and admitted_turn else "queued"
            mail_run_row: dict[str, Any] = {
                "id": admitted_turn or str(getattr(item, "id", "") or ""),
                "schedule_id": schedule_id,
                "session_id": session_id,
                "turn_id": admitted_turn,
                "message_id": "",
                "reply_message_id": reply_id,
                "fired_at": str(getattr(item, "created_at", "") or ""),
                "completed_at": completed_at,
                "outcome": outcome,
                "manual": bool(meta.get("manual_run")),
                "summary": summary,
                "error": error_text,
            }
            if error_info_wire is not None:
                mail_run_row["error_info"] = error_info_wire
            runs.append(mail_run_row)

    return sorted(runs, key=lambda row: str(row.get("fired_at") or ""), reverse=True)


def register_schedules_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the scheduled-turn routes on ``app``.

    Handlers close over the ``app`` argument (FastAPI's decorators need it) and
    reach the schedule store / sessions through ``app.state``. The delete route
    reaches the shared direct-destructive-action guard through ``deps``; the
    actual scheduled-turn firing is owned by the scheduler tick task in
    :mod:`clio_agent.gact.app`, so these handlers only mutate the store.
    """

    from clio_agent.gact.routes.work_controls import register_work_controls_routes
    from clio_agent.gact.session_plan import (
        PlanError,
        mark_person_edit,
        rail_plan,
        update_plan,
    )

    register_work_controls_routes(app)

    @app.get("/v1/sessions/{sid}/work")
    async def session_work(sid: str, cursor: int = Query(default=0, ge=0)) -> dict[str, Any]:
        """Read work state without changing, starting, pausing, or judging work."""
        session = app.state.sessions.get(sid)
        if session is None:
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
        snapshot = work_snapshot(session.metadata or {}, cursor)
        # Off the loop: the first read after a restart rehydrates the session's resident
        # ledger from the store, which the loop thread must never wait on (#1334).
        rows, current_schedules = await run_off_loop(_work_rows, app, sid)
        snapshot.update(
            retained_work_history(
                rows,
                current_todos=snapshot["todos"],
                current_schedules=current_schedules,
                cursor=cursor,
            )
        )
        snapshot["schedules"] = current_schedules
        snapshot["plan"] = await run_off_loop(rail_plan, session, app)
        return snapshot

    @app.put("/v1/sessions/{sid}/plan")
    async def save_session_plan(sid: str, request: Request) -> dict[str, Any]:
        """Save the person's edit of the session plan (the Work rail's Edit).

        The edited plan reaches the agent at its next step, mid-turn too, marked as the
        person's edit (working state, :func:`working_state.offer_person_edit`).
        """
        session = app.state.sessions.get(sid)
        if session is None:
            raise HTTPException(status_code=404, detail=f"session not found: {sid}")
        body = await json_body(request, route="PUT /v1/sessions/{sid}/plan")
        content = body.get("content")
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(status_code=422, detail="content must be the whole plan as text")
        try:
            await join_off_loop(update_plan, app, sid, content=content, source="person_edit")
        except PlanError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        await join_off_loop(mark_person_edit, app, sid)
        return {"plan": await run_off_loop(rail_plan, app.state.sessions.get(sid), app)}

    @app.get("/v1/sessions/{sid}/schedules")
    async def list_schedules(sid: str) -> dict[str, Any]:
        """List a session's scheduled turns. Cron fires in UTC only."""
        if app.state.sessions.get(sid) is None:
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
        rows = [s.to_wire() for s in app.state.schedules.list(session_id=sid)]
        # Each row carries its own ``timezone``; the envelope reports the server's default
        # local zone (P4.3 #1081 — cron is evaluated in local wall clock, DST-correct).
        return {"schedules": rows, "cron_timezone": default_timezone_name()}

    @app.post("/v1/sessions/{sid}/schedules")
    async def add_schedule(sid: str, request: Request) -> dict[str, Any]:
        if app.state.sessions.get(sid) is None:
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
        body = await json_body(request, route="POST /v1/sessions/{sid}/schedules")
        cron = (body.get("cron") or "").strip()
        run_at = (body.get("run_at") or "").strip()
        question = (body.get("question") or "").strip()
        if not question or not (cron or run_at or int(body.get("delay_s") or 0) > 0):
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="internal_error",
                        message="missing required fields: question + a trigger (cron | run_at | delay_s)",
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        try:
            sch = app.state.schedules.create(
                session_id=sid,
                question=question,
                cron=cron,
                run_at=run_at,
                delay_s=int(body.get("delay_s") or 0),
                recurring=bool(body.get("recurring", True)),
                timezone_name=str(body.get("timezone") or ""),
                max_fires=int(body.get("max_fires") or 0),
                until=str(body.get("until") or ""),
                overlap_policy=str(body.get("overlap_policy") or "queue"),
            )
        except CronError as exc:
            # Typed clamp/validation rejection -> 422 with the machine-readable reason.
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(error=exc.reason, message=str(exc), recoverable=True)
                ).model_dump(exclude_none=True),
            ) from exc
        return sch.to_wire()

    def delete_schedule_sync(schedule_id: str) -> Response:
        sch = app.state.schedules.get(schedule_id)
        if sch is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"schedule not found: {schedule_id}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        sess = app.state.sessions.get(sch.session_id)
        question_text = " ".join(str(sch.question or "").split())
        short_question = f"{question_text[:60]}…" if len(question_text) > 60 else question_text
        summary = (
            f"Delete scheduled work: {short_question}"
            if short_question
            else "Delete scheduled work"
        )
        deps.guard_direct_destructive_action(
            app,
            session_id=sch.session_id,
            workspace_id=getattr(sess, "workspace_id", ""),
            tool_name="gact.schedule.delete",
            args={"schedule_id": schedule_id, "session_id": sch.session_id},
            summary=summary,
            reason="user_requested_schedule_delete",
        )
        # Cancel-both: drop the store row AND clear any daemon-side deferred entry so no
        # orphan tick survives (#1081).
        existed = cancel_schedule(app, schedule_id)
        if not existed:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"schedule not found: {schedule_id}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        return Response(status_code=204)

    @app.get("/v1/schedules")
    async def list_all_schedules(session_id: Optional[str] = Query(default=None)) -> dict[str, Any]:
        """List scheduled turns across all conversations (or filtered by session_id)."""
        rows = await run_off_loop(_all_schedules_with_sessions, app, session_id)
        return {"schedules": rows, "cron_timezone": default_timezone_name()}

    @app.get("/v1/schedules/{schedule_id}/runs")
    async def list_schedule_runs(schedule_id: str) -> dict[str, Any]:
        """List past and in-flight runs for a schedule, newest first."""
        sch = app.state.schedules.get(schedule_id)
        if sch is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"schedule not found: {schedule_id}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        runs = await run_off_loop(_schedule_runs, app, schedule_id, sch.session_id)
        return {"schedule_id": schedule_id, "session_id": sch.session_id, "runs": runs}

    @app.post("/v1/schedules/{schedule_id}/run")
    async def run_schedule_now(schedule_id: str) -> dict[str, Any]:
        """Fire a schedule immediately as a manual turn in its owning conversation."""
        from clio_agent.gact.session_host_agent import ensure_host_agent
        from clio_agent.gact.types import PostMessageRequest

        def _load_schedule_and_session() -> tuple[Any, Any]:
            found = app.state.schedules.get(schedule_id)
            if found is None:
                return None, None
            return found, app.state.sessions.get(found.session_id)

        sch, session = await run_off_loop(_load_schedule_and_session)
        if sch is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"schedule not found: {schedule_id}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        if session is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"session not found: {sch.session_id}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        await ensure_host_agent(app, sch.session_id, PostMessageRequest(text=sch.question))

        def _fire_manual() -> tuple[str, Any]:
            accepted_id = accept_session_input(
                app,
                sch.session_id,
                sch.question,
                metadata={
                    "scheduled": True,
                    "schedule_id": sch.id,
                    "schedule_one_shot": not sch.recurring,
                    "manual_run": True,
                },
                steer_message_id=f"schedule:{sch.id}:manual:{uuid4().hex[:8]}",
            )
            conversation_stop_hold.resume(app.state.sessions, sch.session_id)
            conversation_restart_hold.release(app.state.sessions, sch.session_id)
            updated_sch = app.state.schedules.record_manual_fire(sch.id) or sch
            return accepted_id, updated_sch

        input_id, updated = await run_off_loop(_fire_manual)
        conversations = getattr(app.state, "conversations", None)
        if conversations is not None:
            conversations.signal_pending()
        return {
            "schedule": updated.to_wire(),
            "input_id": input_id,
            "session_id": sch.session_id,
        }

    @app.delete("/v1/schedules/{schedule_id}")
    async def delete_schedule(schedule_id: str) -> Response:
        return await join_off_loop(delete_schedule_sync, schedule_id)
