"""Scheduled Code jobs: a prompt that runs on a fresh Code thread at each fire.

A Code job is a row of the existing schedule store (``gact/scheduler.py``) whose
``code`` field holds the run's settings (repository, base, model, approval mode,
budgets) and whose ``question`` is the prompt. Each fire starts a headless run
(``gact/code_runs.py``) on a new worktree and lands nothing; the person opens the run's
thread, reviews it and lands it. A fire while the job's previous run is still running
is skipped, typed ``schedule_overlap_skipped``. Deleting a job is
``DELETE /v1/schedules/{id}``, like any schedule.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from pydantic import Field

from clio_agent.gact.acp import AcpError
from clio_agent.gact.acp.engines import resolve_acp_model_route
from clio_agent.gact.code_git import resolve_repo_root
from clio_agent.gact.code_runs import RUN_KEY, CodeRunRequest, is_running, start_run
from clio_agent.gact.providers.config import _active_lm_model_ref
from clio_agent.gact.scheduler import Schedule, default_timezone_name
from clio_agent.gact.session_records import PageQuery

logger = logging.getLogger(__name__)

#: How long a fire waits for its thread (and worktree) to be created.
_START_TIMEOUT_S = 120.0
_RECENT_RUNS = 5


class CodeScheduleRequest(CodeRunRequest):
    """A Code job: a run's settings plus its trigger (``cron`` or ``run_at``)."""

    cron: str = ""
    run_at: str = ""
    timezone: str = ""
    max_fires: int = Field(default=0, ge=0)
    until: str = ""


def _spec(req: CodeRunRequest) -> dict[str, Any]:
    return req.model_dump(include=set(CodeRunRequest.model_fields) - {"prompt"})


def _job_model(app: FastAPI, req: CodeScheduleRequest) -> tuple[str, str]:
    """The job's model, pinned at creation as a new Code thread pins its own.

    A job that names none takes the session default, else the server's active model.

    Raises:
        AcpError: ``model_unconfigured``, there is neither.
    """
    if req.model_id:
        return req.provider_id, req.model_id
    try:
        return resolve_acp_model_route(app, None)
    except AcpError as exc:
        active = _active_lm_model_ref(app)
        if active["provider_id"] and active["model_id"]:
            return active["provider_id"], active["model_id"]
        raise AcpError(
            "Pick a model for this job, or set a default model in Settings > Session defaults",
            reason="model_unconfigured",
        ) from exc


def create_code_schedule(app: FastAPI, req: CodeScheduleRequest) -> Schedule:
    """Register a Code job on the schedule store.

    Raises:
        AcpError: ``model_unconfigured``, the job names no model and the server has none.
        CodeGitError: ``repo_path`` is not a git repository.
        CronError: the trigger is malformed or below the scheduler's clamps.
    """
    root = resolve_repo_root(Path(req.repo_path).expanduser())
    provider_id, model_id = _job_model(app, req)
    spec = {**_spec(req), "repo_path": str(root), "provider_id": provider_id}
    spec["model_id"] = model_id
    return app.state.schedules.create(
        session_id="",
        question=req.prompt,
        cron=req.cron,
        run_at=req.run_at,
        recurring=not req.run_at,
        timezone_name=req.timezone,
        max_fires=req.max_fires,
        until=req.until,
        overlap_policy="skip",
        code=spec,
    )


def _runs_by_schedule(app: FastAPI) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for session in app.state.sessions.select(PageQuery(kinds=frozenset({"code"}))):
        run = (session.metadata or {}).get(RUN_KEY)
        if not isinstance(run, dict) or not run.get("schedule_id"):
            continue
        result = run.get("result")
        if not isinstance(result, dict):
            result = {}
        running = run.get("state") == "running" and is_running(app, session.id)
        out.setdefault(str(run["schedule_id"]), []).append(
            {
                "session_id": session.id,
                "title": session.title,
                "state": "running" if running else str(run.get("state") or ""),
                "outcome": result.get("outcome"),
                "exit_code": result.get("exit_code"),
                "started_at": run.get("started_at"),
            }
        )
    for runs in out.values():
        runs.sort(key=lambda row: str(row.get("started_at") or ""), reverse=True)
    return out


def list_code_schedules(app: FastAPI) -> dict[str, Any]:
    """Every Code job with its most recent runs, newest first."""
    runs = _runs_by_schedule(app)
    jobs = [
        {**sch.to_wire(), "runs": runs.get(sch.id, [])[:_RECENT_RUNS]}
        for sch in app.state.schedules.list()
        if sch.code
    ]
    return {"schedules": jobs, "cron_timezone": default_timezone_name()}


def _last_runs(app: FastAPI) -> dict[str, str]:
    last = getattr(app.state, "code_job_last_run", None)
    if last is None:
        last = app.state.code_job_last_run = {}
    return last


def fire_code_job(app: FastAPI, sch: Schedule) -> None:
    """Start one occurrence of a Code job; called on the scheduler's worker thread.

    Raises:
        HTTPException: the run's thread could not be created (the store records a
            retry, typed, and disables the job once retries run out).
    """
    current = app.state.schedules.get(sch.id)
    if current is None or not current.enabled:
        return
    previous = _last_runs(app).get(sch.id, "")
    if previous and is_running(app, previous):
        app.state.schedules.mark_fired(sch.id)
        logger.info(
            "scheduler overlap skipped reason=schedule_overlap_skipped schedule_id=%s "
            "session_id=%s",
            sch.id,
            previous,
        )
        return
    req = CodeRunRequest(prompt=sch.question, **sch.code)
    started = asyncio.run_coroutine_threadsafe(
        start_run(app, req, origin="schedule", schedule_id=sch.id), app.state.scheduler_loop
    )
    sid = started.result(timeout=_START_TIMEOUT_S)
    _last_runs(app)[sch.id] = sid
    app.state.schedules.mark_fired(sch.id)
    logger.info("scheduler code job fired schedule_id=%s session_id=%s", sch.id, sid)


__all__ = [
    "CodeScheduleRequest",
    "create_code_schedule",
    "fire_code_job",
    "list_code_schedules",
]
