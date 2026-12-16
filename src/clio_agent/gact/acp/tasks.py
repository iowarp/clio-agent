"""ACP task owner for ``spawn_agent_task`` workers and bidirectional Agent <-> Code handoff."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from clio_agent.arc.task_types import BackendReference, TaskOwner, TaskSnapshot
from clio_agent.gact.acp import task_report, task_setup
from clio_agent.gact.acp.code_contract import (
    CodeReport,
    CodeTask,
    capped_posture,
)
from clio_agent.gact.acp.engines import (
    engine_for_model,
    resolve_acp_model_route,
    resolve_engine,
)
from clio_agent.gact.acp.subagent_dispatch import build_code_task
from clio_agent.gact.acp.turn_ledger import (
    code_meta,
    require_session,
    utcnow_iso,
)
from clio_agent.gact.acp.types import AcpError
from clio_agent.gact.code_git import CodeGitError
from clio_agent.gact.fleet.selection import MODEL_CHOICE_KEY
from clio_agent.gact.owner_loop import on_owner_loop
from clio_agent.gact.parts import Part
from clio_agent.gact.session_defaults import default_session_fields
from clio_agent.gact.session_kind import session_kind
from clio_agent.gact.task_publication import publish_task_notice
from clio_agent.gact.workspaces import DEFAULT_WORKSPACE_ID

logger = logging.getLogger(__name__)

_RETURNED_TO_KEY = "returned_to_agent"
"""Code-thread metadata naming the conversation its result went to when it had none."""


def _settle(
    history: Any,
    snap: TaskSnapshot,
    *,
    status: str,
    raw_status: str,
    result: Any = None,
    cancelled: bool = False,
) -> None:
    """Record the terminal snapshot and mail its outcome to the parent (blocking Core I/O)."""
    stamp = utcnow_iso()
    update: dict[str, Any] = {
        "raw_status": raw_status,
        "status": status,
        "activity": "stopped",
        "updated_at": stamp,
        "terminal_at": stamp,
        "settlement": "confirmed",
        "supported_actions": ("get_result",) if result is not None else ("observe",),
    }
    if result is not None:
        update["result"] = result
    if cancelled:
        update["cancellation_requested_at"] = stamp
    settled = snap.model_copy(update=update)
    history.record_snapshot(settled, observation_id=uuid.uuid4().hex)
    publish_task_notice(history, settled)


def code_thread_report(
    app: Any, code_sid: str, tool_calls: Any, *, status: str, reply: str
) -> CodeReport:
    """The typed report of a Code thread from its worktree and the commands it ran (blocking)."""
    session = app.state.sessions.get(code_sid)
    facts = task_report.code_report(code_meta(session) if session else {}, tool_calls)
    brief = ((session.metadata or {}).get("handoff") or {}) if session is not None else {}
    return CodeReport.model_validate(
        {
            **facts,
            "status": status,
            "reply": reply,
            "session_id": code_sid,
            "link": task_report.session_link(session) if session is not None else "",
            "title": str(getattr(session, "title", "") or ""),
            "approval_mode": str(getattr(session, "approval_mode", "") or ""),
            "acceptance": brief.get("acceptance") or [],
            "requests": task_report.thread_requests(app, code_sid),
        }
    )


def _settle_with_report(
    history: Any, app: Any, snap: TaskSnapshot, code_sid: str, outcome: dict[str, Any]
) -> None:
    """Settle a finished child with its typed report (blocking)."""
    latest = history.task_snapshot(snap.handle) or snap
    if latest.terminal_at is not None:
        return
    report = code_thread_report(
        app, code_sid, outcome["tool_calls"], status=outcome["status"], reply=outcome["text"]
    ).model_dump(mode="json")
    answer = task_report.report_answer(
        outcome["text"], report, stopped_in_code=outcome.get("stopped_in_code", False)
    )
    content = {"answer": answer, "code": report}
    if outcome["status"] == "failed":
        content["error"] = outcome["text"] or outcome["raw_status"]
    ref = history.write_content(code_sid, content)
    _settle(history, latest, status=outcome["status"], raw_status=outcome["raw_status"], result=ref)


class AcpTaskOwner:
    """Owns ACP subagent tasks and bidirectional Agent <-> Code session handoffs."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._handle_to_session: dict[str, str] = {}
        self._handoff_turns: set[asyncio.Task[None]] = set()
        self._deadlines: dict[str, asyncio.TimerHandle] = {}
        self._cancelling: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None  # where the turns run

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind this owner to the server's event loop so off-loop callers hop onto it."""
        self._loop = loop

    def _model_engine(self) -> str:
        """The engine the default model runs on; a turn re-derives it from the thread's model."""
        provider_id, _ = resolve_acp_model_route(self.app, None, auth_mode="native")
        return engine_for_model(provider_id)

    @on_owner_loop
    async def spawn(
        self,
        caller: Any,
        task: str,
        invocation_id: str,
        *,
        engine_id: str = "",
        model: str = "",
        name: str = "",
        strategy: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        code_task: CodeTask | Mapping[str, Any] | None = None,
        code_session_id: str = "",
        handle: str | None = None,
        parent_handle: str | None = None,
        execution_deadline: str | None = None,
    ) -> dict[str, Any]:
        """Spawn an ACP subagent task tracked in ``TaskHistory``."""
        strat = dict(strategy or {})
        pinned = str(engine_id or "").strip()
        engine_status = resolve_engine(pinned or self._model_engine())
        spec = engine_status.spec
        if not engine_status.available:
            return {
                "accepted": False,
                "reason": engine_status.reason_code or "engine_unavailable",
                "error": engine_status.unavailable_reason or f"engine {spec.id!r} is unavailable",
            }
        task_handle = handle or f"acp_{uuid.uuid4().hex[:12]}"
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        try:
            validated, strat_sid = build_code_task(
                code_task if code_task is not None else task,
                title=name,
                options=strat or None,
            )
        except ValueError as exc:
            return {"accepted": False, "reason": "invalid_code_task", "error": str(exc)}
        existing_sid = code_session_id.strip() or strat_sid
        try:
            code_sid = await self._resolve_or_create_code_session(
                caller, spec, bool(pinned), model, validated, existing_sid, metadata
            )
        except (AcpError, CodeGitError) as exc:
            # The typed refusal spawn_child returns: nothing started.
            return {"accepted": False, "reason": exc.reason, "error": str(exc)}
        history = self.app.state.task_history
        parent = (
            await history.io.run(history.task_snapshot, parent_handle)
            if parent_handle
            else await history.io.run(history.latest_assignment, caller.session_id)
        )
        stamp = utcnow_iso()
        session = self.app.state.sessions.get(code_sid)
        snapshot = TaskSnapshot(
            handle=task_handle,
            kind="Subagent",
            owner=TaskOwner(
                human_id=caller.human_id,
                session_id=code_sid,
                assignment_id=task_handle,
                parent_handle=parent.handle if parent is not None else None,
            ),
            label=(
                name.strip()
                or (str(session.title) if session is not None and session.title else "")
                or f"acp:{spec.id}"
            ),
            description=validated.task,
            description_missing=False,
            invocation_id=invocation_id,
            tool="spawn_agent_task",
            created_at=stamp,
            updated_at=stamp,
            backend=BackendReference(
                owner="acp",
                server=spec.id,
                session=code_sid,
                task_id=task_handle,
                transport="stdio",
                placement=str(strat.get("placement") or "local"),
            ),
            raw_status="running",
            status="active",
            activity="executing",
            supported_actions=("observe", "wait", "message", "cancel"),
        )
        await history.io.run(history.record_snapshot, snapshot, observation_id=uuid.uuid4().hex)
        self._handle_to_session[task_handle] = code_sid
        git = code_meta(session)
        changed = await asyncio.to_thread(task_setup.checkout_changes, git)
        prompt = task_report.child_prompt(
            validated.task, (session.metadata or {}).get("handoff") or {}, git, changed
        )
        # A proxy session's model is pinned on it; a native engine takes the id as named.
        worker_model = "" if spec.auth_mode == "proxy" else model
        coro = self._run_worker(task_handle, code_sid, snapshot, prompt, pinned, worker_model)
        self._tasks[task_handle] = asyncio.create_task(coro, name=f"clio-acp-task-{task_handle}")
        self._arm_deadline(task_handle, caller, execution_deadline)
        spawned: dict[str, Any] = {
            "accepted": True,
            "kind": "Subagent",
            "handle": task_handle,
            "task_id": task_handle,
            "session_id": code_sid,
            "owner": "acp",
            "engine_id": spec.id,
            "status": "active",
            "title": session.title,
            "approval_mode": session.approval_mode,
        }
        if changed:
            spawned["checkout"] = task_report.checkout_note(str(git["repo_root"]), changed)
        return spawned

    def _arm_deadline(self, handle: str, caller: Any, deadline: str | None) -> None:
        if prev := self._deadlines.pop(handle, None):
            prev.cancel()
        if not deadline or self._loop is None:
            return
        remaining = max(
            0.0, (datetime.fromisoformat(deadline) - datetime.now(timezone.utc)).total_seconds()
        )

        def expire() -> None:
            self._deadlines.pop(handle, None)
            if handle in self._tasks and self._loop is not None:
                asyncio.ensure_future(self.cancel(handle, caller=caller), loop=self._loop)

        self._deadlines[handle] = self._loop.call_later(remaining, expire)

    async def _resolve_or_create_code_session(
        self,
        caller: Any,
        spec: Any,
        pinned: bool,
        model: str,
        code_task: CodeTask,
        existing_sid: str,
        metadata: Mapping[str, Any] | None,
    ) -> str:
        caller_sess = self.app.state.sessions.get(caller.session_id)
        if existing_sid:
            existing = require_session(self.app, existing_sid)
            caller_wid = (
                getattr(caller_sess, "workspace_id", None) if caller_sess is not None else None
            )
            if session_kind(existing) != "code" or (
                caller_wid and getattr(existing, "workspace_id", None) != caller_wid
            ):
                raise AcpError(
                    f"invalid code session: {existing_sid}", reason="invalid_code_session"
                )
            # The report carries the acceptance checks of the task the thread is given now.
            self.app.state.sessions.update(
                existing_sid, metadata_patch={"handoff": code_task.brief(caller_sess)}
            )
            return existing_sid
        if caller_sess is None:
            raise AcpError(f"unknown session: {caller.session_id}", reason="session_not_found")
        if repo_path := code_task.repo_path.strip():
            wid = str(caller_sess.workspace_id or DEFAULT_WORKSPACE_ID)
            await task_setup.approve_repository(self.app, caller.session_id, wid, repo_path)
        created = await self._create_thread(
            caller_sess, code_task, spec, pinned, model=model, metadata=metadata
        )
        return str(created.id)

    async def _create_thread(
        self,
        source: Any,
        code_task: CodeTask,
        spec: Any,
        pinned: bool,
        *,
        model: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> Any:
        """A new Code thread for ``code_task``, the child of the conversation ``source``, under
        the posture the task asks for, capped by the conversation's."""
        wid = str(getattr(source, "workspace_id", None) or DEFAULT_WORKSPACE_ID)
        # Resolve and check proxy model compatibility before allocating any worktree or branch.
        model_ref: dict[str, str] | None = {"model_id": model} if model else None
        choice: dict[str, Any] = {}
        if spec.auth_mode == "proxy":
            model_ref, choice = await task_setup.proxy_model(self.app, source, model)
        git_fields = await task_setup.bind_thread(
            self.app,
            wid,
            code_task.repo_path.strip(),
            code_task.create_worktree,
            code_task.branch_name,
            code_task.base_ref,
        )
        meta_code = {
            **git_fields,
            "engine_id": spec.id,
            "engine_pinned": pinned,
            "auth_mode": spec.auth_mode,
            "acp_session_id": "",
        }
        source_title = str(getattr(source, "title", "") or "") or str(source.id)
        return self.app.state.sessions.create(
            workspace_id=wid,
            parent_session_id=str(source.id),
            title=code_task.thread_title(f"Code: {source_title}"),
            metadata={
                **dict(metadata or {}),
                "session_kind": "code",
                "code": meta_code,
                **({MODEL_CHOICE_KEY: choice} if choice else {}),
                "handoff": code_task.brief(source),
            },
            model=model_ref,
            approval_mode=capped_posture(
                code_task.approval_mode, str(getattr(source, "approval_mode", "") or "")
            ),
        )

    async def _run_worker(
        self,
        handle: str,
        code_sid: str,
        initial: TaskSnapshot,
        prompt: str,
        engine_id: str,
        model: str,
    ) -> None:
        history = self.app.state.task_history
        outcome: dict[str, Any] = {
            "status": "completed",
            "raw_status": "end_turn",
            "text": "",
            "tool_calls": (),
        }
        try:
            res = await self.app.state.acp_supervisor.run_turn(
                code_sid,
                prompt,
                engine_id=engine_id or None,
                model_id=model.strip() or None,
                origin=task_report.TASK_ORIGIN,
            )
            raw = res.stop_reason or "end_turn"
            outcome.update(raw_status=raw, text=res.text, tool_calls=res.tool_calls)
            if raw == "cancelled":
                # Only the Code session's own Stop cancels the engine turn outside cancel().
                outcome.update(status="cancelled", stopped_in_code=handle not in self._cancelling)
            elif raw == "error" or res.error:
                outcome.update(status="failed", text=res.text or res.error or "")
        except asyncio.CancelledError:
            outcome.update(status="cancelled", raw_status="cancelled")
        except (AcpError, ValueError, RuntimeError, OSError) as exc:
            logger.warning(
                "acp_subagent_failed handle=%s session=%s error=%s", handle, code_sid, exc
            )
            reason = getattr(exc, "reason", "") or type(exc).__name__
            outcome.update(status="failed", raw_status="error", text=f"{reason}: {exc}")
        finally:
            if timer := self._deadlines.pop(handle, None):
                timer.cancel()
            self._tasks.pop(handle, None)
            self._handle_to_session.pop(handle, None)
            await history.io.run(_settle_with_report, history, self.app, initial, code_sid, outcome)

    @on_owner_loop
    async def message(self, code_sid: str, text: str) -> dict[str, Any]:
        """Steer the running turn of a Code thread; its engine never reads the session mailbox.

        ``ValueError`` when no task of this owner runs there or the engine refuses the steer.
        """
        if code_sid not in self._handle_to_session.values():
            raise ValueError(
                f"Code thread {code_sid} is not running a turn; spawn_agent_task with "
                f"strategy code_session_id={code_sid} continues it"
            )
        res = await self.app.state.acp_supervisor.steer(code_sid, text)
        if not res.accepted:
            raise ValueError(f"Code thread {code_sid} did not take the message: {res.reason}")
        return {"accepted": True, "session_id": code_sid, "delivery": res.delivery}

    @on_owner_loop
    async def cancel(self, handle: str, *, caller: Any) -> dict[str, Any]:
        """Cancel an active ACP subagent task and record terminal cancellation.

        ``caller``'s control right was checked by the task runtime that routed here.
        """
        history = self.app.state.task_history
        snap = await history.io.run(history.task_snapshot, handle)
        code_sid = self._handle_to_session.pop(handle, "") or (
            snap.backend.session if snap is not None and snap.backend is not None else ""
        )
        acp = getattr(self.app.state, "acp_supervisor", None)
        self._cancelling.add(handle)
        try:
            if acp is not None and code_sid:
                try:
                    await acp.cancel(code_sid)
                except (AcpError, OSError) as exc:
                    logger.warning("acp_task_cancel_failed handle=%s error=%s", handle, exc)
            bg = self._tasks.pop(handle, None)
            if bg is not None and not bg.done():
                bg.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await bg
        finally:
            self._cancelling.discard(handle)
        snap = await history.io.run(history.task_snapshot, handle)
        if snap is not None and snap.terminal_at is None:
            await history.io.run(
                _settle, history, snap, status="cancelled", raw_status="cancelled", cancelled=True
            )
        out = {"handle": handle, "cancellation_requested": True}
        return {**out, "status": "cancelled", "settlement": "confirmed"}

    async def handoff_agent_to_code(
        self,
        source_session_id: str,
        code_task: CodeTask,
        *,
        engine_id: str = "",
        start_turn: bool = False,
    ) -> dict[str, Any]:
        """Create a Code thread for ``code_task``, linked to the Agent conversation it came
        from, and start its first turn when asked and the task is stated."""
        source = require_session(self.app, source_session_id)
        pinned = engine_id.strip()
        spec = resolve_engine(pinned or self._model_engine()).spec
        code_sess = await self._create_thread(source, code_task, spec, bool(pinned))
        git_fields = code_meta(code_sess)
        turn_started = bool(code_task.task.strip() and start_turn)
        if turn_started:
            brief = task_report.child_prompt(
                code_task.task, (code_sess.metadata or {}).get("handoff") or {}, git_fields
            )
            task = asyncio.create_task(
                self._run_handoff_turn(str(code_sess.id), brief, pinned),
                name=f"clio-acp-handoff-{code_sess.id}",
            )
            self._handoff_turns.add(task)
            task.add_done_callback(self._handoff_turns.discard)
        return {
            "session_id": str(code_sess.id),
            "workspace_id": str(code_sess.workspace_id),
            "source_session_id": source_session_id,
            "engine_id": spec.id,
            "title": code_sess.title,
            "approval_mode": code_sess.approval_mode,
            **{k: git_fields.get(k, "") for k in ("repo_root", "worktree_path", "branch")},
            "turn_started": turn_started,
        }

    async def _run_handoff_turn(self, code_sid: str, prompt: str, engine_id: str) -> None:
        try:
            await self.app.state.acp_supervisor.run_turn(
                code_sid, prompt, engine_id=engine_id or None, origin=task_report.TASK_ORIGIN
            )
        except (AcpError, ValueError, RuntimeError, OSError) as exc:
            # The thread already shows it: code.turn.refused, or the turn's own completion.
            reason = getattr(exc, "reason", "") or type(exc).__name__
            logger.warning("acp_handoff_turn_failed session=%s reason=%s", code_sid, reason)

    def origin_conversation(self, code_sess: Any) -> Any:
        """The Agent conversation a Code thread came from, else the one it last returned to,
        while it still exists."""
        returned = (code_sess.metadata or {}).get(_RETURNED_TO_KEY) or {}
        for sid in (
            str(getattr(code_sess, "parent_session_id", "") or ""),
            str(returned.get("session_id") or "") if isinstance(returned, dict) else "",
        ):
            found = self.app.state.sessions.get(sid) if sid else None
            if found is not None and session_kind(found) != "code":
                return found
        return None

    def _open_conversation(self, code_sess: Any, wid: str, metadata: dict[str, Any]) -> Any:
        """A new Agent conversation for a thread's result, started like New conversation."""
        title = str(getattr(code_sess, "title", "") or "Code thread")
        fields = default_session_fields(self.app, metadata)
        target = self.app.state.sessions.create(
            workspace_id=wid, title=f"Agent: {title}", metadata=metadata, **fields
        )
        # Later results from this thread continue the same conversation.
        self.app.state.sessions.update(
            str(code_sess.id), metadata_patch={_RETURNED_TO_KEY: {"session_id": str(target.id)}}
        )
        return target

    async def handoff_code_to_agent(
        self, code_session_id: str, *, target_session_id: str = "", note: str = ""
    ) -> dict[str, Any]:
        """Send a Code thread's typed report to an Agent conversation as the person's message:
        to the one named, else the one the thread came from, else a new conversation in the
        thread's workspace. The message starts that conversation's turn like any other."""
        from clio_agent.gact.message_contract import PostMessageRequest  # noqa: PLC0415
        from clio_agent.gact.message_submission import accept_message_async  # noqa: PLC0415

        code_sess = require_session(self.app, code_session_id)
        reply = task_report.last_reply(self.app, code_session_id)
        tool_calls = task_report.thread_tool_calls(self.app, code_session_id)
        report = await asyncio.to_thread(
            code_thread_report,
            self.app,
            code_session_id,
            tool_calls,
            status="completed",
            reply=reply,
        )
        wid = str(getattr(code_sess, "workspace_id", None) or DEFAULT_WORKSPACE_ID)
        target = (
            require_session(self.app, target_session_id.strip())
            if target_session_id.strip()
            else self.origin_conversation(code_sess)
        )
        if target is None:
            metadata = {"handoff_from_code": {"source_code_session_id": code_session_id}}
            target = await asyncio.to_thread(self._open_conversation, code_sess, wid, metadata)
        objective = str(((code_sess.metadata or {}).get("handoff") or {}).get("objective") or "")
        dumped = report.model_dump(mode="json")
        body = "\n\n".join(
            [
                f"**Result of the Code thread** {report.link}",
                *([f"Goal: {objective}"] if objective else []),
                *([f"Note: {note.strip()}"] if note.strip() else []),
                task_report.report_answer(reply, dumped),
            ]
        )
        dumped.pop("diff", None)
        ack, _status = await accept_message_async(
            self.app,
            self.app.state.gact_deps,
            str(target.id),
            PostMessageRequest(parts=[Part(type="text", text=body)]),
            server_metadata={"code_report": dumped},
        )
        return {
            "session_id": str(target.id),
            "workspace_id": str(getattr(target, "workspace_id", "") or wid),
            "source_code_session_id": code_session_id,
            "handoff_message_id": ack.message_id,
            "report": dumped,
        }

    async def shutdown(self) -> None:
        """Cancel any remaining in-flight ACP subagent and handoff tasks cleanly."""
        for timer in self._deadlines.values():
            timer.cancel()
        self._deadlines.clear()
        pending = [*self._tasks.values(), *self._handoff_turns]
        self._tasks.clear()
        self._handle_to_session.clear()
        self._handoff_turns.clear()
        for task in pending:
            if not task.done():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


__all__ = ["AcpTaskOwner"]
