"""Headless Code runs: one prompt on a fresh Code thread, run to completion, reported typed.

``POST /v1/code/runs``, ``clio code run`` and a scheduled Code job all come here. A run
creates its thread exactly as the Code surface does (a new worktree on its own branch,
the engine behind CLIO's model proxy), runs the prompt as one turn and records a
versioned result document on the thread (``code_run`` in its metadata, so no new
store). The thread stays: a person opens it, reviews the diff and lands it. A run
never lands anything itself.

While the turn runs the thread is unattended: its approval mode still applies (by
default Auto-edits, so edits inside the worktree go ahead), and what that mode would
ask a person is refused, typed ``unattended_no_person``, and reported. Afterwards the
flag is cleared so the thread can be continued by hand.

The result's ``causes`` lists why a run did not simply succeed, the deciding one first;
its ``exit_code`` follows that cause (:data:`EXIT_CODES`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI
from pydantic import BaseModel, Field

from clio_agent.gact.acp.turn_ledger import publish_code_event
from clio_agent.gact.acp.types import AcpError, AcpTurnResult
from clio_agent.gact.code_git import CodeGitError
from clio_agent.gact.code_git.diff import worktree_status
from clio_agent.gact.code_git.landing import unlanded_work
from clio_agent.gact.fleet.spend import Spend, tree_spend
from clio_agent.gact.routes.code_sessions import CreateCodeSessionRequest, create_code_thread
from clio_agent.gact.types import ModelRef
from clio_agent.gact.unattended import LIMIT_REACHED_KEY, REASON_NO_PERSON, UNATTENDED_KEY
from clio_agent.gact.workspaces import DEFAULT_WORKSPACE_ID

logger = logging.getLogger(__name__)

SCHEMA = "clio.code.run"
VERSION = 1
RUN_KEY = "code_run"
#: Process exit code per deciding cause; a run with no cause exits 0.
EXIT_CODES: dict[str, int] = {
    "cancelled": 130,
    "not_started": 2,
    "budget_reached": 4,
    "permission_refused": 3,
    "engine_limit": 4,
    "engine_error": 1,
    "model_refused": 1,
    "interrupted": 1,
}
_ENGINE_LIMIT_STOPS = frozenset({"max_tokens", "max_turn_requests"})
_FILES_CAP = 200


class CodeRunRequest(BaseModel):
    """One headless Code run: the repository, the prompt and its settings."""

    repo_path: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    base_ref: str | None = None
    branch_name: str = ""
    title: str = ""
    workspace_id: str = DEFAULT_WORKSPACE_ID
    engine_id: str | None = None
    provider_id: str = ""
    model_id: str = ""
    approval_mode: Literal["auto-edits", "ask", "bypass"] = "auto-edits"
    budget_usd: float | None = Field(default=None, gt=0)
    budget_tokens: int | None = Field(default=None, ge=1)
    interactive: bool = False


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tasks(app: FastAPI) -> dict[str, asyncio.Task[dict[str, Any]]]:
    tasks = getattr(app.state, "code_run_tasks", None)
    if tasks is None:
        tasks = app.state.code_run_tasks = {}
    return tasks


def is_running(app: FastAPI, session_id: str) -> bool:
    """Whether a headless run is still running on ``session_id`` in this process."""
    task = _tasks(app).get(session_id)
    return task is not None and not task.done()


def run_task(app: FastAPI, session_id: str) -> asyncio.Task[dict[str, Any]] | None:
    """The task of ``session_id``'s headless run, while this process holds it."""
    return _tasks(app).get(session_id)


def _bare_result(
    cause: dict[str, Any], *, thread: dict[str, Any] | None, started_at: str
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "outcome": "failed",
        "exit_code": EXIT_CODES[cause["code"]],
        "causes": [cause],
        "thread": thread,
        "started_at": started_at or _now(),
        "ended_at": _now(),
    }


def not_started_result(error: dict[str, Any], *, started_at: str = "") -> dict[str, Any]:
    """The result of a run refused before its thread existed, from the typed error."""
    cause = {
        "code": "not_started",
        "reason": str(error.get("error") or "not_started"),
        "message": str(error.get("message") or ""),
    }
    return _bare_result(cause, thread=None, started_at=started_at)


def interrupted_result(
    sid: str, reason: str, message: str, *, started_at: str = ""
) -> dict[str, Any]:
    """The result of a run whose end was not seen: its thread is kept for review."""
    cause = {"code": "interrupted", "reason": reason, "message": message}
    return _bare_result(cause, thread={"session_id": sid}, started_at=started_at)


async def start_run(
    app: FastAPI, req: CodeRunRequest, *, origin: str = "headless", schedule_id: str = ""
) -> str:
    """Create the run's thread and start its turn; returns the thread's session id.

    Raises:
        HTTPException: the thread could not be created (the Code surface's typed error).
    """
    model = ModelRef(provider_id=req.provider_id, model_id=req.model_id) if req.model_id else None
    create = CreateCodeSessionRequest(
        workspace_id=req.workspace_id,
        title=req.title or req.prompt.strip().splitlines()[0][:80],
        repo_path=req.repo_path,
        branch_name=req.branch_name,
        base_ref=req.base_ref,
        engine_id=req.engine_id,
        model=model,
        approval_mode=req.approval_mode,
        budget_usd=req.budget_usd,
        budget_tokens=req.budget_tokens,
    )
    session = await create_code_thread(app, create)
    sid = str(session.id)
    run = {
        "state": "running",
        "origin": origin,
        "schedule_id": schedule_id,
        "prompt": req.prompt,
        "started_at": _now(),
    }
    app.state.sessions.update(
        sid, metadata_patch={UNATTENDED_KEY: not req.interactive, RUN_KEY: run}
    )
    task = asyncio.create_task(_execute(app, sid, req, run), name=f"code-run:{sid}")
    _tasks(app)[sid] = task
    task.add_done_callback(lambda _t: _tasks(app).pop(sid, None))
    return sid


async def _execute(
    app: FastAPI, sid: str, req: CodeRunRequest, run: dict[str, Any]
) -> dict[str, Any]:
    started = time.monotonic()
    result: AcpTurnResult | None = None
    error: AcpError | None = None
    cancelled = False
    try:
        result = await app.state.acp_supervisor.run_turn(
            sid,
            req.prompt,
            engine_id=req.engine_id or None,
            provider_id=req.provider_id or None,
            model_id=req.model_id or None,
        )
    except AcpError as exc:
        error = exc
    except asyncio.CancelledError:
        cancelled = True  # stopped before the engine took the turn, or the server stops;
        # either way the run ends here with its result recorded
    except (ValueError, OSError) as exc:  # the model route or the engine launch failed
        logger.warning("code run failed reason=run_start_failed session_id=%s", sid, exc_info=True)
        error = AcpError(str(exc), reason="run_start_failed")
    app.state.sessions.update(sid, metadata_patch={UNATTENDED_KEY: False})
    await app.state.acp_supervisor.release_idle(sid)
    elapsed_ms = int(1000 * (time.monotonic() - started))
    document = await asyncio.to_thread(
        build_result, app, sid, run, result, error, cancelled, elapsed_ms
    )
    finished = {**run, "state": "finished", "result": document}
    app.state.sessions.update(sid, metadata_patch={RUN_KEY: finished})
    publish_code_event(
        app,
        sid,
        "code.run.finished",
        {"session_id": sid, "state": "finished", "result": document},
    )
    logger.info(
        "code run finished session_id=%s outcome=%s exit_code=%s",
        sid,
        document["outcome"],
        document["exit_code"],
    )
    return document


def _refused(app: FastAPI, sid: str) -> list[dict[str, Any]]:
    rows = getattr(app.state, "permissions", {}) or {}
    return [
        {
            "permission_id": row.get("id"),
            "tool_name": (row.get("tool_call") or {}).get("tool_name"),
            "title": ((row.get("tool_call") or {}).get("input") or {}).get("title"),
            "at": row.get("resolved_at"),
        }
        for row in list(rows.values())
        if row.get("session_id") == sid and row.get("reason") == REASON_NO_PERSON
    ]


def _changes(
    code: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """The worktree's diff against the thread's base and the commits made on its branch."""
    worktree = Path(str(code.get("worktree_path") or ""))
    base = str(code.get("base_commit") or "") or None
    try:
        status = worktree_status(worktree, base_commit=base)
        commits = unlanded_work(worktree, base_ref=base or "", uncommitted=False).commits
    except CodeGitError as exc:
        return {"error": exc.reason, "message": str(exc)}, [], []
    files = [
        {"path": f.path, "status": f.status, "insertions": f.insertions, "deletions": f.deletions}
        for f in status.files[:_FILES_CAP]
    ]
    diff = {
        "files_changed": len(status.files),
        "insertions": sum(f.insertions for f in status.files),
        "deletions": sum(f.deletions for f in status.files),
        "files_truncated": len(status.files) > _FILES_CAP,
    }
    return diff, files, [{"sha": c.sha, "subject": c.subject} for c in commits]


def _causes(
    *,
    cancelled: bool,
    error: AcpError | None,
    stop_reason: str,
    tokens: int,
    reached: dict[str, Any] | None,
    refused: list[dict[str, Any]],
    result: AcpTurnResult | None = None,
) -> list[dict[str, Any]]:
    """Every reason the run did not simply succeed, the deciding one first."""
    causes: list[dict[str, Any]] = []
    if cancelled or stop_reason == "cancelled":
        causes.append({"code": "cancelled", "message": "the run was cancelled"})
    if error is not None and tokens == 0:
        causes.append({"code": "not_started", "reason": error.reason, "message": str(error)})
    if reached:
        message = f"the run reached its {reached.get('limit')} budget"
        causes.append({"code": "budget_reached", "message": message, **reached})
    if refused:
        message = f"{len(refused)} action(s) needed a person's approval and were refused"
        causes.append({"code": "permission_refused", "message": message, "count": len(refused)})
    if stop_reason in _ENGINE_LIMIT_STOPS:
        causes.append({"code": "engine_limit", "message": f"the engine stopped: {stop_reason}"})
    if error is not None and tokens > 0:
        causes.append({"code": "engine_error", "reason": error.reason, "message": str(error)})
    if stop_reason == "refusal":
        # A refusal the model provider made (a sign-in, a rejected request) names its cause.
        reason = {"reason": result.reason} if result is not None and result.reason else {}
        message = (result.error if result is not None else None) or "the model refused the request"
        causes.append({"code": "model_refused", **reason, "message": message})
    return causes


def build_result(
    app: FastAPI,
    sid: str,
    run: dict[str, Any],
    result: AcpTurnResult | None,
    error: AcpError | None,
    cancelled: bool,
    duration_ms: int,
) -> dict[str, Any]:
    """The versioned result document of the run on ``sid``."""
    session = app.state.sessions.get(sid)
    metadata = dict(getattr(session, "metadata", None) or {})
    code = dict(metadata.get("code") or {})
    by_model = tree_spend(app, sid).by_model
    total = Spend()
    for row in by_model.values():
        total.merge(row)
    usage = {**total.to_dict(), "by_model": {k: v.to_dict() for k, v in by_model.items()}}
    reached = metadata.get(LIMIT_REACHED_KEY)
    refused = _refused(app, sid)
    stop_reason = result.stop_reason if result is not None else ("error" if error else "cancelled")
    causes = _causes(
        cancelled=cancelled,
        error=error,
        stop_reason=stop_reason,
        tokens=int(usage.get("tokens") or 0),
        reached=reached if isinstance(reached, dict) else None,
        refused=refused,
        result=result,
    )
    diff, files, commits = _changes(code)
    winner = causes[0]["code"] if causes else ""
    limits = dict(metadata.get("run_limits") or {})
    return {
        "schema": SCHEMA,
        "version": VERSION,
        "outcome": "succeeded"
        if not causes
        else ("cancelled" if winner == "cancelled" else "failed"),
        "exit_code": EXIT_CODES.get(winner, 0),
        "causes": causes,
        "thread": {
            "session_id": sid,
            "title": str(getattr(session, "title", "") or ""),
            "repo_root": code.get("repo_root"),
            "worktree_path": code.get("worktree_path"),
            "branch": code.get("branch"),
            "base_branch": code.get("base_branch"),
            "base_commit": code.get("base_commit"),
        },
        "origin": run.get("origin"),
        "schedule_id": run.get("schedule_id") or None,
        "stop_reason": stop_reason,
        "text": result.text if result is not None else "",
        "diff": diff,
        "files": files,
        "commits": commits,
        "usage": usage,
        "budget": {
            "max_budget_usd": limits.get("max_budget_usd"),
            "max_budget_tokens": limits.get("max_budget_tokens"),
            "reached": reached if isinstance(reached, dict) else None,
        },
        "permissions": {"refused": refused},
        "started_at": run.get("started_at"),
        "ended_at": _now(),
        "duration_ms": duration_ms,
    }


def run_record(app: FastAPI, sid: str) -> dict[str, Any] | None:
    """The headless run recorded on ``sid``: its state and, once finished, its result."""
    session = app.state.sessions.get(sid)
    record = (getattr(session, "metadata", None) or {}).get(RUN_KEY) if session else None
    if not isinstance(record, dict):
        return None
    if record.get("state") == "running" and not is_running(app, sid):
        # A server restart ended it; the thread and its worktree are still there.
        result = interrupted_result(
            sid,
            "server_restarted",
            "the server stopped while the run was going",
            started_at=str(record.get("started_at") or ""),
        )
        return {"session_id": sid, **record, "state": "interrupted", "result": result}
    return {"session_id": sid, **record}


__all__ = [
    "EXIT_CODES",
    "SCHEMA",
    "VERSION",
    "CodeRunRequest",
    "build_result",
    "interrupted_result",
    "not_started_result",
    "run_record",
    "run_task",
    "start_run",
]
