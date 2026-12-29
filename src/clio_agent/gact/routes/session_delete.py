"""Deleting a conversation, shared by ``DELETE /v1/sessions/{sid}`` and workspace removal.

A conversation is deletable once no turn runs and no accepted work in its task tree is
active. Before checking, an admission check in flight is settled and the assignment Stop
held for it is cancelled (:mod:`clio_agent.gact.session_delete_settle`): neither is
running work. Deleting is the person's decision to discard the conversation, so work
that still runs is stopped (:func:`stop_for_delete`, as Stop with ``children: "stop"``)
and no new turn is admitted for it, not even a wake on an obligation or an arriving
task outcome. Only work that does not settle within ``sessions.delete_settle_s`` keeps
the 409. Deleting then removes the conversation's record and everything the service
holds for it, and the workspace's MCP servers stop once no conversation is left to use
them (:func:`close_workspace_fleet`).

Removing a workspace deletes its conversations the same way. It checks every one first
and deletes nothing while any of them still has running work, so the person never ends
up with a removed workspace whose conversations survive without one.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio_agent.gact.autonomous_loop import stop_session_loop
from clio_agent.gact.compaction import forget_system_prompts
from clio_agent.gact.goal import stop_session_goal
from clio_agent.gact.mcp_apps import cleanup_session_mcp_apps
from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop
from clio_agent.gact.routes.transcript_change import drain_transcript_writers
from clio_agent.gact.session_delete_settle import settle_held_assignments
from clio_agent.gact.session_erase import erase_session_record, erase_session_stores
from clio_agent.gact.session_processes import close_session_processes
from clio_agent.gact.session_records import PageQuery
from clio_agent.gact.session_tool_output import delete_session_tool_output
from clio_agent.gact.side_sessions import side_session_guard
from clio_agent.gact.transcript_file import TranscriptEraseError, erase_failure_message
from clio_agent.gact.turn_reasoning import forget_session_reasoning
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.lm.session_clients import close_session_model_clients

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps

logger = logging.getLogger(__name__)

#: Typed reasons the workspace fleet closes for (logged with the outcome).
REASON_FLEET_SESSION_DELETED = "session_deleted"
REASON_FLEET_WORKSPACE_DELETED = "workspace_deleted"


def _refusal(status_code: int, code: str, message: str, details: dict[str, Any]) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, details=details, recoverable=True)
        ).model_dump(exclude_none=True),
    )


async def active_work(
    app: Any, sid: str, *, settle_timeout: float | None = None
) -> tuple[bool, list[str]]:
    """Whether work still blocks deleting the conversation, and its active task handles.

    Settles first what is not running work: an admission check in flight and the
    assignment Stop held. A running turn blocks deletion even with no active task.
    """
    if settle_timeout is None:
        await app.state.turn_runner.settle_admission(sid)  # an input check is not work
    else:
        await app.state.turn_runner.settle_admission(sid, settle_timeout)
    await settle_held_assignments(app, sid)  # Stop's held assignment is not running work
    active = sorted(await run_off_loop(app.state.task_history.tree_handles, sid, active_only=True))
    return bool(active) or app.state.turn_runner.busy(sid), active


def delete_settle_s() -> float:
    """How long deleting waits for the work it stopped to settle before refusing (409)."""
    from clio_agent import conf  # noqa: PLC0415

    return conf.resolve(
        "sessions.delete_settle_s",
        env="CLIO_SESSION_DELETE_SETTLE_S",
        default=60.0,
        cast=conf.as_float,
    )


async def stop_for_delete(app: Any, deps: "GactDeps", sid: str) -> tuple[bool, list[str]]:
    """Stop everything the conversation runs so it can be deleted; what still blocks it.

    Deleting is the person's decision to discard the conversation, so it stops the turn
    and every task the conversation started, as Stop with ``children: "stop"`` does
    (recorded ``conversation_stop``), and admits no new turn for it meanwhile: a wake
    or a task outcome arriving now does not bring it back. It then waits for that work
    to settle. Work that has not settled by :func:`delete_settle_s` keeps the 409, and
    the conversation's admission reopens so it is usable again.
    """
    from clio_agent.gact.routes.session_cancellation import (  # noqa: PLC0415
        cancel_session_state_async,
    )
    from clio_agent.gact.task_access import TaskCaller  # noqa: PLC0415

    runner = app.state.turn_runner
    already_retired = runner.retired(sid)
    if not already_retired:
        runner.retire_admission(sid)
    logger.info("session_delete_stopping_work session=%s", sid)
    await cancel_session_state_async(app, deps, sid, "stop")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + delete_settle_s()
    while True:
        blocked, active = await active_work(
            app, sid, settle_timeout=max(0.0, deadline - loop.time())
        )
        remaining = deadline - loop.time()
        if not blocked or remaining <= 0:
            break
        if active:
            caller = TaskCaller("", app.state.human_principal, human_action=True)
            await app.state.task_operations.wait(
                caller, active, "all", timeout_s=min(remaining, 5.0)
            )
        else:
            await asyncio.sleep(min(remaining, 0.2))  # the stopped turn retires
    if blocked:
        if not already_retired:
            runner.reopen_admission(sid)
        logger.warning("session_delete_work_unsettled session=%s handles=%s", sid, ",".join(active))
    return blocked, active


def session_has_active_work(sid: str, handles: list[str]) -> HTTPException:
    """The 409 for a conversation whose work still runs."""
    return _refusal(
        409,
        "session_has_active_work",
        "Cancel and settle active work before deleting this session.",
        {"session_id": sid, "handles": handles},
    )


async def close_workspace_fleet(app: Any, workspace_id: str, reason: str) -> str:
    """Stop the workspace's MCP servers once no conversation is left to use them.

    Its fenced servers otherwise ran on until the idle reaper's TTL, holding the
    workspace's folder (a connector's lock, a port). A conversation still in the
    workspace keeps the shared fleet. Busy servers close at the reaper's next safe
    boundary, never mid-call. Returns the restart outcome, or "" when nothing applied.
    """
    agent = getattr(app.state, "agent", None)
    restart = getattr(agent, "request_fleet_restart", None)
    workspace = app.state.workspaces.get(workspace_id) if workspace_id else None
    root = str(getattr(workspace, "root_path", "") or "")
    if not callable(restart) or not root:
        return ""
    if reason == REASON_FLEET_SESSION_DELETED:
        query = PageQuery(workspace_id=workspace_id, archived=None)
        if await run_off_loop(app.state.sessions.ids, query):
            return ""
    outcome = str(await run_off_loop(restart, root))
    logger.info(
        "workspace_fleet_close_requested workspace=%s reason=%s outcome=%s",
        workspace_id,
        reason,
        outcome,
    )
    return outcome


async def delete_session(
    app: Any, deps: "GactDeps", sid: str, workspace_id: str, *, deleted: list[str] | None = None
) -> bool:
    """Remove a deletable conversation and what the service holds for it.

    Returns whether its record existed. The caller has checked :func:`active_work`.
    """
    # P4.1 #1079 cancel-both: a deleted session must not orphan its loop wakeup.
    await join_off_loop(stop_session_loop, app, sid)
    await join_off_loop(stop_session_goal, app, sid)
    try:
        await cleanup_session_mcp_apps(app, sid)
    except RuntimeError as exc:
        details: dict[str, Any] = {"session_id": sid, "reason": str(exc)}
        if deleted:
            details["deleted_session_ids"] = deleted
        raise _refusal(
            502,
            "mcp_app_cleanup_failed",
            erase_failure_message(
                "The session was kept because an owned MCP App failed to close.", details
            ),
            details,
        ) from exc
    # Cancellation must not release the aside guard while a worker can still erase the parent.
    await join_off_loop(deps.delete_session_messages, app, sid)  # clio-core first: 503 keeps it
    session = await run_off_loop(app.state.sessions.get, sid)  # its plan file, read first
    ext_meta = getattr(session, "metadata", None) if session is not None else None
    ext_binding = (
        dict(ext_meta["external_agent"])
        if isinstance(ext_meta, dict) and isinstance(ext_meta.get("external_agent"), dict)
        else None
    )
    # Every store keyed by the conversation, before its record: a store that refuses
    # raises the typed 503 and the conversation is kept, so a retry finishes the erase.
    # An interrupted move can leave an owned child in a different workspace.
    owner = session.workspace_id if session is not None else workspace_id
    await join_off_loop(erase_session_stores, app, sid, session, owner)

    async def finish_erase() -> bool:
        if not await run_off_loop(erase_session_record, app, sid):
            return False
        ext_mgr = getattr(app.state, "external_agents", None)
        if ext_mgr is not None and (ext_binding is not None or hasattr(ext_mgr, "close_session")):
            try:
                await ext_mgr.close_session(sid, binding_snapshot=ext_binding)
            except Exception:  # noqa: BLE001
                logger.warning("external_agent_session_close_failed session=%s", sid, exc_info=True)
        forget_session_reasoning(app, sid)
        await run_off_loop(close_session_model_clients, app, sid)
        deps.delete_session_context_files(app, sid)
        await run_off_loop(forget_system_prompts, sid)
        if session is not None and session.id == sid:
            await run_off_loop(delete_session_tool_output, app, session, workspace_id)
        await run_off_loop(close_session_processes, app, sid)  # its kernels and pages (BR23)
        await run_off_loop(deps.release_session_arc, app, sid)  # #1334: drops _events scopes
        await run_off_loop(app.state.task_history.restore)
        from clio_agent.gact.a2ui_capabilities import forget_live_renderer  # noqa: PLC0415

        forget_live_renderer(app, sid)
        app.state.a2ui_catalogs.forget_session(sid)
        app.state.a2ui_store.forget_session(sid)
        return True

    # Once the row is gone, a retry cannot find it to finish teardown. Join
    # only this record so cancellation still stops the batch before the next.
    return await join_cleanup(finish_erase())


async def _settle_for_delete(
    app: Any, deps: "GactDeps", targets: list[str], workspace_id: str
) -> None:
    """Settle input before counting work, then stop it and drain admitted controls."""
    busy = {}
    handles: list[str]
    loop = asyncio.get_running_loop()
    for sid in targets:
        # A synchronous producer can still be opening an assignment. The active
        # tree is a read view, not a barrier on Core's confirmed writer.
        deadline = loop.time() + delete_settle_s()
        try:
            async with asyncio.timeout(max(0.0, deadline - loop.time())):
                await app.state.turn_runner.drain_input_commit(sid)
        except TimeoutError:
            blocked, handles = True, []
        else:
            blocked, handles = await active_work(
                app, sid, settle_timeout=max(0.0, deadline - loop.time())
            )
            if blocked:
                blocked, handles = await stop_for_delete(app, deps, sid)
        if not blocked:
            try:
                async with asyncio.timeout(delete_settle_s()):
                    await drain_transcript_writers(app, sid)
            except TimeoutError:
                blocked = True
        if blocked:
            if not workspace_id:
                raise session_has_active_work(sid, handles)
            busy[sid] = handles
    if busy:
        raise _refusal(
            409,
            "workspace_has_active_work",
            "Cancel and settle the work its conversations started before removing this workspace.",
            {"workspace_id": workspace_id, "sessions": busy},
        )


async def _delete_checked(
    app: Any, deps: "GactDeps", sids: list[str], workspace_id: str
) -> list[str]:
    """Record only confirmed deletions from this request, in erase order."""
    deleted: list[str] = []
    try:
        for sid in sids:
            if await delete_session(app, deps, sid, workspace_id, deleted=deleted):
                deleted.append(sid)
    except TranscriptEraseError as exc:
        if deleted:
            exc.details["deleted_session_ids"] = deleted
        raise
    return deleted


async def _reopen_survivors(app: Any, targets: list[str]) -> None:
    """Reopening admission signals pending work, so never wake a removed session."""
    if targets:
        query = PageQuery(ids=frozenset(targets), archived=None)
        surviving = set(await run_off_loop(app.state.sessions.ids, query))
        for sid in targets:
            if sid in surviving:
                app.state.turn_runner.reopen_admission(sid)
            else:
                app.state.turn_runner.forget_admission(sid)


@asynccontextmanager
async def _guarded_targets(
    app: Any,
    deps: "GactDeps",
    snapshot: Callable[[], Awaitable[list[str]]],
    *,
    root: str = "",
    workspace_id: str = "",
) -> AsyncIterator[list[str]]:
    """Drain aside copies, then check and erase only a fresh, fully reserved snapshot."""
    runner = app.state.turn_runner
    targets = {root} if root else set(await snapshot())
    while True:
        async with side_session_guard(app, *targets):
            current = await snapshot()
            if targets.issuperset(current):
                retired = []
                erased = False
                try:
                    # Close admission for every target before waiting so new
                    # inputs, commands, or probes cannot open work while
                    # deletion drains in-flight commits and settles work.
                    for sid in current:
                        runner.retire_admission(sid)
                        retired.append(sid)
                    await _settle_for_delete(app, deps, current, workspace_id)
                    # A finishing turn may have added a child during settlement.
                    settled = await snapshot()
                    if set(current) == set(settled):
                        yield settled
                        erased = True
                        return
                finally:
                    if erased:
                        for sid in current:
                            runner.forget_admission(sid)
                    else:
                        await join_cleanup(_reopen_survivors(app, retired))
                current = settled
        # Include newly discovered children without holding a partial reservation
        # while waiting for them: another delete may overlap.
        targets = set(current)


async def delete_conversation(app: Any, deps: "GactDeps", sid: str, workspace_id: str) -> bool:
    """Delete a conversation with the agent and side sessions it owns (children first).

    Its subagents' sessions are the conversation's own: they leave with it, or their
    transcripts, traces and plans would stay findable. Every one is checked (and its
    work stopped) before any is deleted; one that still holds work keeps the 409 for all.
    Returns whether the conversation's own record existed.
    """
    from clio_agent.gact.session_move import owned_sessions  # noqa: PLC0415

    async def family() -> list[str]:
        if await run_off_loop(app.state.sessions.get, sid) is None:
            return []  # Another delete finished while we waited.
        owned = await run_off_loop(owned_sessions, app, sid)
        return [sid, *(child.id for child in owned)]

    async with _guarded_targets(app, deps, family, root=sid) as targets:
        return sid in await _delete_checked(app, deps, targets[::-1], workspace_id)


async def delete_workspace_sessions(app: Any, deps: "GactDeps", wid: str) -> list[str]:
    """Delete every conversation in the workspace, or none while any still has work.

    Raises a 409 ``workspace_has_active_work`` naming the conversations that hold it.
    Returns the deleted ids, newest first (children before the parents that started them).
    """
    query = PageQuery(workspace_id=wid, archived=None)

    async def workspace() -> list[str]:
        return await run_off_loop(app.state.sessions.ids, query)

    async with _guarded_targets(app, deps, workspace, workspace_id=wid) as sids:
        deleted = await _delete_checked(app, deps, sids, wid)
    await close_workspace_fleet(app, wid, REASON_FLEET_WORKSPACE_DELETED)
    return deleted


__all__ = [
    "REASON_FLEET_SESSION_DELETED",
    "REASON_FLEET_WORKSPACE_DELETED",
    "active_work",
    "close_workspace_fleet",
    "delete_conversation",
    "delete_session",
    "delete_workspace_sessions",
    "session_has_active_work",
    "stop_for_delete",
]
