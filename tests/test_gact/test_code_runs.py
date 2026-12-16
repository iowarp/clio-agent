"""Headless Code runs, scheduled Code jobs and the approval/budget rules they rely on."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from clio_agent.gact import code_jobs, code_runs
from clio_agent.gact.acp.permission_relay import relay_acp_permission
from clio_agent.gact.acp.types import AcpError, AcpTurnResult
from clio_agent.gact.events import EventBus
from clio_agent.gact.run_limits import set_budget
from clio_agent.gact.scheduler import ScheduleStore
from clio_agent.gact.sessions import SessionStore
from clio_agent.gact.unattended import LIMIT_REACHED_KEY, RUN_LIMITS_KEY, UNATTENDED_KEY

_OPTIONS = [
    {"optionId": "allow", "kind": "allow_once", "name": "Allow"},
    {"optionId": "reject", "kind": "reject_once", "name": "Reject"},
]


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


def _repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "tester@clio.local")
    _git(path, "config", "user.name", "CLIO Tester")
    (path / "README.md").write_text("# repo\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-q", "-m", "initial")
    return path


def _app() -> FastAPI:
    app = FastAPI()
    app.state.sessions = SessionStore()
    app.state.bus = EventBus()
    app.state.permissions = {}
    app.state.permission_events = {}
    app.state.permission_policies = []
    return app


def _ask(kind: str, path: str) -> dict[str, Any]:
    return {
        "toolCall": {"toolCallId": f"tc_{kind}", "title": f"{kind} {path}", "kind": kind},
        "locations": [{"path": path}],
        "options": _OPTIONS,
    }


def _thread(app: FastAPI, worktree: Path, *, approval_mode: str = "auto-edits", **meta: Any):
    code = {"worktree_path": str(worktree), "base_commit": _git(worktree, "rev-parse", "HEAD")}
    return app.state.sessions.create(
        workspace_id="ws_default",
        approval_mode=approval_mode,
        metadata={"session_kind": "code", "code": code, **meta},
    )


def _choice(answer: dict[str, Any]) -> str:
    return str(answer["outcome"].get("optionId") or answer["outcome"]["outcome"])


@pytest.mark.asyncio
async def test_auto_edits_applies_worktree_edits_and_a_headless_run_refuses_every_ask(
    tmp_path: Path,
) -> None:
    app = _app()
    worktree = _repo(tmp_path / "wt")
    sid = _thread(app, worktree, **{UNATTENDED_KEY: True}).id

    inside = await relay_acp_permission(app, sid, _ask("edit", "src/a.py"))
    outside = await relay_acp_permission(app, sid, _ask("edit", str(tmp_path / "elsewhere.py")))
    shell = await relay_acp_permission(app, sid, _ask("execute", str(worktree)))

    assert (_choice(inside), _choice(outside), _choice(shell)) == ("allow", "reject", "reject")
    refused = [row for row in app.state.permissions.values() if row.get("status") == "auto_denied"]
    assert [row["reason"] for row in refused] == ["unattended_no_person"] * 2
    events = [ev.type for ev in app.state.bus.session_events_since(sid, cursor=0)]
    assert events.count("code.permission.refused") == 2


@pytest.mark.asyncio
async def test_clio_bridge_reads_need_no_approval(tmp_path: Path) -> None:
    """CLIO's read-only bridge answers even a headless run; another server's tool still asks."""
    app = _app()
    sid = _thread(app, _repo(tmp_path / "wt"), **{UNATTENDED_KEY: True}).id

    def call(name: str, kind: str = "other") -> dict[str, Any]:
        tool = {"toolCallId": f"tc_{name}", "name": name, "title": name, "kind": kind}
        return {"toolCall": tool, "options": _OPTIONS}

    answers = [
        _choice(await relay_acp_permission(app, sid, call(name, kind)))
        for name, kind in [
            ("mcp_clio-bridge_clio_workspace_context", "other"),
            ("mcp_clio-bridge_clio_memory_search", "search"),
            ("mcp_other_clio_workspace_context", "other"),
            ("mcp_clio-bridge_clio_workspace_context", "execute"),
        ]
    ]
    assert answers == ["allow", "allow", "reject", "reject"]


@pytest.mark.asyncio
async def test_interactive_permission_resolution_is_noted_in_code_timeline(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Interactive approvals and denials persist ``code.permission.resolved`` in the turn timeline."""
    from types import SimpleNamespace

    from clio_agent.gact import permission_gate
    from clio_agent.gact.acp.turn_ledger import TurnAccumulator

    app = _app()
    sid = _thread(app, _repo(tmp_path / "wt")).id
    acc = TurnAccumulator()

    def _note(session_id: str, event_type: str, payload: dict[str, Any]) -> None:
        assert session_id == sid
        acc.record(event_type, payload)

    app.state.acp_supervisor = SimpleNamespace(note=_note)

    def _run_resolution(action: str, decision: str):
        def _fake_ask(_app: Any, _sid: str, *_args: Any) -> str:
            holder = _args[-1]
            holder["row"] = {
                "id": f"perm_{action}",
                "session_id": sid,
                "status": "resolved",
                "action": action,
                "grantor": "user",
            }
            return decision

        return _fake_ask

    monkeypatch.setattr(permission_gate, "_ask_and_wait", _run_resolution("allow_session", "allow"))
    allowed = await relay_acp_permission(app, sid, _ask("execute", str(tmp_path)))
    assert _choice(allowed) == "allow"

    monkeypatch.setattr(permission_gate, "_ask_and_wait", _run_resolution("deny", "deny"))
    denied = await relay_acp_permission(app, sid, _ask("execute", str(tmp_path)))
    assert _choice(denied) == "reject"

    resolved_frames = [f for f in acc.timeline if f["type"] == "code.permission.resolved"]
    assert [(f["payload"]["tool_call_id"], f["payload"]["action"]) for f in resolved_frames] == [
        ("tc_execute", "allow_session"),
        ("tc_execute", "deny"),
    ]
    assert all(f["payload"]["permission_id"].startswith("perm_") for f in resolved_frames)


class _Supervisor:
    """Runs a turn that edits the worktree and asks to run a shell command."""

    def __init__(self, app: FastAPI, worktree: Path) -> None:
        self.app = app
        self.worktree = worktree
        self.released: list[str] = []

    async def run_turn(self, sid: str, prompt: str, **_kw: Any) -> AcpTurnResult:
        assert self.app.state.sessions.get(sid).metadata[UNATTENDED_KEY] is True
        (self.worktree / "README.md").write_text(f"# repo\n{prompt}\n", encoding="utf-8")
        await relay_acp_permission(self.app, sid, _ask("execute", str(self.worktree)))
        return AcpTurnResult(
            session_id=sid, acp_session_id="acp_1", stop_reason="end_turn", text="done"
        )

    async def release_idle(self, sid: str, *_a: Any) -> bool:
        self.released.append(sid)
        return True


@pytest.mark.asyncio
async def test_a_headless_run_reports_its_changes_and_refusals_and_hands_the_thread_back(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app = _app()
    worktree = _repo(tmp_path / "wt")
    app.state.acp_supervisor = _Supervisor(app, worktree)
    created: list[Any] = []

    async def _create(app_: FastAPI, req: Any) -> Any:
        assert (req.approval_mode, req.budget_tokens) == ("auto-edits", 5000)
        meta = {RUN_LIMITS_KEY: {"max_budget_tokens": req.budget_tokens}}
        created.append(_thread(app_, worktree, **meta))
        return created[-1]

    monkeypatch.setattr(code_runs, "create_code_thread", _create)
    req = code_runs.CodeRunRequest(repo_path=str(worktree), prompt="add a line", budget_tokens=5000)
    sid = await code_runs.start_run(app, req)
    result = await code_runs.run_task(app, sid)

    assert (result["schema"], result["version"]) == ("clio.code.run", 1)
    assert (result["outcome"], result["exit_code"]) == ("failed", 3)
    assert [c["code"] for c in result["causes"]] == ["permission_refused"]
    assert result["diff"]["files_changed"] == 1
    assert result["files"][0]["path"] == "README.md"
    assert result["budget"]["max_budget_tokens"] == 5000
    assert result["thread"]["session_id"] == sid
    metadata = app.state.sessions.get(sid).metadata
    assert metadata[UNATTENDED_KEY] is False
    assert app.state.acp_supervisor.released == [sid]
    assert code_runs.run_record(app, sid)["state"] == "finished"


def test_a_run_left_running_by_a_restart_reads_back_as_interrupted(tmp_path: Path) -> None:
    app = _app()
    run = {"state": "running", "origin": "headless", "started_at": "2026-01-01T00:00:00+00:00"}
    sid = _thread(app, _repo(tmp_path / "wt"), code_run=run).id

    record = code_runs.run_record(app, sid)

    assert record["state"] == "interrupted"
    assert record["result"]["exit_code"] == 1
    assert record["result"]["causes"][0]["reason"] == "server_restarted"


def test_raising_a_budget_clears_the_reached_stop(tmp_path: Path) -> None:
    app = _app()
    reached = {"limit": "max_budget_tokens", "value": 100.0, "observed": 140.0}
    meta = {RUN_LIMITS_KEY: {"max_budget_tokens": 100}, LIMIT_REACHED_KEY: reached}
    sid = _thread(app, _repo(tmp_path / "wt"), **meta).id

    set_budget(app, sid, usd=2.5, tokens=0)

    metadata = app.state.sessions.get(sid).metadata
    assert metadata[RUN_LIMITS_KEY] == {"max_budget_usd": 2.5}
    assert metadata[LIMIT_REACHED_KEY] is None


@pytest.fixture()
def scheduler_loop() -> Iterator[asyncio.AbstractEventLoop]:
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_a_code_job_fires_a_run_and_skips_a_fire_while_that_run_is_going(
    tmp_path: Path, monkeypatch: Any, scheduler_loop: asyncio.AbstractEventLoop, caplog: Any
) -> None:
    app = _app()
    app.state.schedules = ScheduleStore(path=tmp_path / "schedules.json")
    app.state.scheduler_loop = scheduler_loop
    started: list[tuple[str, str, str]] = []

    async def _start(app_: FastAPI, req: Any, *, origin: str, schedule_id: str) -> str:
        started.append((req.prompt, origin, schedule_id))
        return "sess_run_1"

    monkeypatch.setattr(code_jobs, "start_run", _start)
    monkeypatch.setattr(code_jobs, "is_running", lambda _app, sid: sid == "sess_run_1")
    active = {"provider_id": "", "model_id": ""}
    monkeypatch.setattr(code_jobs, "_active_lm_model_ref", lambda _app: active)
    req = code_jobs.CodeScheduleRequest(
        repo_path=str(_repo(tmp_path / "repo")), prompt="tidy the docs", cron="*/5 * * * *"
    )
    # A job that names no model pins the one a new thread would use, refused if there is none.
    with pytest.raises(AcpError) as refused:
        code_jobs.create_code_schedule(app, req)
    assert refused.value.reason == "model_unconfigured"
    active.update(provider_id="codex", model_id="gpt-6.2-sol")
    job = code_jobs.create_code_schedule(app, req)
    assert (job.code["provider_id"], job.code["model_id"]) == ("codex", "gpt-6.2-sol")

    with caplog.at_level(logging.INFO, logger=code_jobs.logger.name):
        code_jobs.fire_code_job(app, job)
        code_jobs.fire_code_job(app, app.state.schedules.get(job.id))

    assert started == [("tidy the docs", "schedule", job.id)]
    assert app.state.schedules.get(job.id).fire_count == 2
    assert "reason=schedule_overlap_skipped" in caplog.text
    assert app.state.schedules.get(job.id).code["repo_path"] == str((tmp_path / "repo").resolve())
