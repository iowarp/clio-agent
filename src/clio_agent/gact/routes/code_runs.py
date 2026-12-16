"""Headless Code runs and scheduled Code jobs over REST (``/v1/code/runs``, ``/v1/code/schedules``)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from clio_agent.gact.acp import AcpError
from clio_agent.gact.code_git import CodeGitError
from clio_agent.gact.code_jobs import CodeScheduleRequest, create_code_schedule, list_code_schedules
from clio_agent.gact.code_runs import CodeRunRequest, run_record, run_task, start_run
from clio_agent.gact.routes.code_git import _error_http, _map_code_git_error
from clio_agent.gact.scheduler import CronError


class CodeRunStartRequest(CodeRunRequest):
    wait: bool = True


def register_code_run_routes(app: FastAPI) -> None:
    """Register headless Code run and scheduled job routes on ``app``."""

    @app.post("/v1/code/runs", response_model=None)
    async def post_code_run(req: CodeRunStartRequest) -> dict[str, Any] | JSONResponse:
        sid = await start_run(app, req)
        task = run_task(app, sid)
        if not req.wait or task is None:
            return JSONResponse({"session_id": sid, "state": "running"}, status_code=202)
        return await asyncio.shield(task)

    @app.get("/v1/code/runs/{sid}")
    async def get_code_run(sid: str) -> dict[str, Any]:
        if (record := await asyncio.to_thread(run_record, app, sid)) is None:
            raise _error_http(404, "not_found", f"no headless run on thread {sid}", {"sid": sid})
        return record

    @app.post("/v1/code/runs/{sid}/cancel")
    async def cancel_code_run(sid: str) -> dict[str, Any]:
        if (task := run_task(app, sid)) is None or task.done():
            raise _error_http(409, "run_not_running", "This run is not running", {"sid": sid})
        try:
            cancelled = await app.state.acp_supervisor.cancel(sid)
        except AcpError as exc:
            raise _error_http(409, exc.reason or "acp_error", str(exc), {"sid": sid}) from exc
        if not cancelled:
            task.cancel()
        return {"session_id": sid, "cancelled": True}

    @app.post("/v1/code/schedules")
    async def post_code_schedule(req: CodeScheduleRequest) -> dict[str, Any]:
        if not (req.cron.strip() or req.run_at.strip()):
            raise _error_http(422, "missing_trigger", "Give a cron or a run_at time", {})
        try:
            return (await asyncio.to_thread(create_code_schedule, app, req)).to_wire()
        except CodeGitError as exc:
            raise _map_code_git_error(exc) from exc
        except (AcpError, CronError) as exc:
            raise _error_http(422, exc.reason, str(exc), {}) from exc

    @app.get("/v1/code/schedules")
    async def get_code_schedules() -> dict[str, Any]:
        return await asyncio.to_thread(list_code_schedules, app)
