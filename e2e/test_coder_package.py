"""Drive the installed coding plugin directly and as a shared child task."""

from __future__ import annotations

import json
import os
import subprocess
import sysconfig
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for

from clio import CodeReport, CodeTask, LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import ClioCoder, Standard, coding
from clio_agent.client import AgentNotAvailable

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("CLIO_E2E_CODER_PACKAGE") != "1",
        reason="requires the wheel and its pinned coding engine",
    ),
]


def _install_flow(clio: Clio, root: Path) -> None:
    """Load the caller through a trusted plugin, just as an installed flow runs."""
    namespace = root / "ai.iowarp.clio"
    (namespace / "flows").mkdir(parents=True)
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "receipt-flow",
                "version": "1.0.0",
                "description": "Check coding receipts",
            }
        ),
        encoding="utf-8",
    )
    (namespace / "plugin.py").write_text(
        'from clio import Plugin\nplugin = Plugin("receipt-flow")\n', encoding="utf-8"
    )
    (namespace / "flows" / "receipt.py").write_text(
        """from clio import CodeReport, CodeTask, Flow
from clio.marketplace.default import ClioCoder

class Receipt(Flow):
    id = "receipt-flow"

    async def forward(self, task, ctx):
        result = await ctx.call(ClioCoder, CodeTask(task="Return a flow receipt.",
                                                   acceptance=["git status"]))
        assert isinstance(result.report, CodeReport)
        assert result.report.acceptance == ["git status"]
        assert result.report.session_id == result.child_session_id
        started = await ctx.start(ClioCoder, CodeTask(task="Return a started receipt."))
        return {"answer": f"{result.handle} {started} {result.report.reply}"}
""",
        encoding="utf-8",
    )
    installed = clio.post("/v1/plugins/marketplaces", {"source": str(root)})
    trusted = clio.post(f"/v1/plugins/marketplaces/{installed['marketplace']}/trust")
    assert "receipt-flow" in trusted["plugins"], trusted["diagnostics"]


@pytest.fixture
def coding_server(own_clio: Callable[..., Clio]) -> Clio:
    clio = own_clio()
    root = clio.workspace
    subprocess.run(["git", "init", "-b", "main"], cwd=root, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=CI",
            "-c",
            "user.email=ci@example.org",
            "commit",
            "--allow-empty",
            "-m",
            "Initial",
        ],
        cwd=root,
        check=True,
    )
    clio.start()
    clio.post("/v1/providers/servers", {"preset_id": "lm_studio", "address": clio.model.base_url})
    return clio


def _blocked(clio: Clio, before: int) -> None:
    """A confined worker cannot reach its services. It must not have been started."""
    availability = clio.get("/v1/external-agents/clio-coder/availability")["availability"]
    assert not availability["available"] and availability["reason"] == "peer_services_isolated"
    assert not (clio.workspace / ".git" / "worktrees").exists()
    assert len(clio.model.requests()) == before
    pytest.skip(f"BLOCKED: {availability['reason']}: {availability['message']}")


def _report(clio: Clio, sid: str, receipt: str) -> dict[str, Any]:
    with clio.client() as client:
        try:
            messages = wait_for(
                lambda: [
                    m for m in client.messages.list(sid) if m.role == "assistant" and m.stop_reason
                ],
                90,
                "the coding worker's response",
            )
        except pytest.fail.Exception:
            print(clio.model.journal())
            lines = clio.log_path().read_text(encoding="utf-8", errors="replace").splitlines()
            print(
                "\n".join(
                    line
                    for line in lines
                    if " HTTP/1.1" not in line and "session_warmup" not in line
                )[-20000:]
            )
            print("Session:", client.sessions.get(sid).status)
            print("Messages:", client.messages.list(sid))
            print("Pending:", client.permissions.list(session_id=sid, status="pending"))
            print("Tasks:", clio.get(f"/v1/sessions/{sid}/tasks/query"))
            raise
    answer = messages[0]
    assert receipt in answer.text(), f"{answer}{clio.explain()}"
    peer = answer.metadata["external_agent"]
    assert peer["id"] == "clio-coder" and peer["protocol"] == "acp"
    code = peer["report"]
    assert receipt in code["reply"] and sid in code["link"]
    assert not code["changes_unavailable"], code
    assert Path(code["repo_root"]).samefile(clio.workspace)
    assert not Path(code["worktree_path"]).samefile(clio.workspace)
    return code


# The installed server boots Core and starts two confined coding workers.
@pytest.mark.timeout(600)
def test_installed_coder(coding_server: Clio) -> None:
    clio = coding_server
    direct, delegated = uuid4().hex, uuid4().hex
    clio.model.play(
        [
            {"when": {"user": "direct receipt"}, "reply": {"text": direct}},
            {"when": {"user": "child receipt"}, "reply": {"text": delegated}},
            *tool_turn(
                "delegate this",
                "spawn_agent_task",
                {"agent": "coder", "task": "Return a child receipt."},
                say="Sending the assignment.",
                then="Assignment sent.",
            ),
        ]
    )
    with clio.client() as client:
        before = len(clio.model.requests())
        availability = clio.get("/v1/external-agents/clio-coder/availability")["availability"]
        if availability["reason"] == "peer_services_isolated":
            with pytest.raises(httpx.HTTPStatusError) as refused:
                clio.post("/v1/external-agents/clio-coder/sessions", {"workspace_id": "ws_default"})
            response = refused.value.response
            assert response.status_code == 503
            assert response.json()["error"]["error"] == availability["reason"]
            _blocked(clio, before)
        try:
            created = clio.post(
                "/v1/external-agents/clio-coder/sessions",
                {"workspace_id": "ws_default", "provider_id": "lm_studio", "model_id": MODEL_ID},
                timeout=90,
            )
        except httpx.HTTPStatusError as exc:
            pytest.fail(f"{exc.response.text}{clio.explain()}")
        binding = created["external_agent"]
        assert binding["agent_name"] == "clio-coder"
        assert Path(binding["executable"]).samefile(
            Path(sysconfig.get_path("scripts")) / "clio-coder"
        )
        sid = created["session"]["id"]
        client.messages.post(sid, "Return a direct receipt.")
        first = _report(clio, sid, direct)

        parent = client.sessions.create(model=f"lm_studio/{MODEL_ID}", approval_mode="bypass").id
        response = httpx.patch(
            f"{clio.url}/v1/sessions/{parent}/agent",
            headers={"Authorization": f"Bearer {clio.token}"},
            json={"add": ["delegation", "coding"]},
            timeout=30,
        )
        assert response.is_success, response.text
        client.messages.post(parent, "Delegate this to the coding agent.")
        (task,) = wait_for(
            lambda: clio.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"], 90, "a coding task"
        )
        handle = task["task_id"]
        wait_for(
            lambda: clio.get(f"/v1/agent-tasks/{handle}")["status"] in {"completed", "failed"},
            90,
            "the delegated coding response",
        )
        result = clio.get(f"/v1/sessions/{parent}/tasks/{handle}/result")["result"]
        assert delegated in json.dumps(result), f"{result}{clio.explain()}"
        second = _report(clio, task["child_session_id"], delegated)
        assert second["link"] in json.dumps(result)
        assert second["branch"] != first["branch"]


# These journeys start fresh servers so an early REST failure cannot hide SDK failures.
@pytest.mark.timeout(300)
def test_sdk_peer_session(coding_server: Clio) -> None:
    clio = coding_server
    sdk = uuid4().hex
    clio.model.play([{"when": {"user": "sdk receipt"}, "reply": {"text": sdk}}])
    target = Remote(clio.url, token=clio.token)
    before = len(clio.model.requests())
    try:
        with ClioCoder(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as coder:
            brief = CodeTask(
                task="Return an SDK receipt.", branch_name="sdk-proof", acceptance=["git diff"]
            )
            with coder.session() as chat:
                run = chat.stream(brief, timeout=90).finish()
            assert run.completed, f"{run.error}{clio.explain()}"
            assert isinstance(run.output, CodeReport)
            assert run.output == CodeReport.model_validate(_report(clio, run.session_id, sdk))
            assert run.output.branch.endswith("/sdk-proof")
            assert run.output.acceptance == brief.acceptance
            messages = shared_client(target).messages.list(run.session_id)
            user = next(m for m in messages if m.role == "user")
            assert user.text() == brief.task and user.metadata["peer_task"]["task"] == brief.task
    except AgentNotAvailable as exc:
        if exc.reason == "peer_services_isolated":
            _blocked(clio, before)
        raise
    finally:
        shared_client(target).close()


# The flow starts two independent worktrees and waits on the first handle.
@pytest.mark.timeout(420)
def test_sdk_peer_flow(coding_server: Clio, tmp_path: Path) -> None:
    clio = coding_server
    _install_flow(clio, tmp_path / "receipt-flow")

    class Maintainer(Standard):
        plugins = [coding, "receipt-flow"]
        flow = "receipt-flow"

    flow, started = uuid4().hex, uuid4().hex
    clio.model.play(
        [
            {"when": {"user": "flow receipt"}, "reply": {"text": flow}},
            {"when": {"user": "started receipt"}, "reply": {"text": started}},
        ]
    )
    target = Remote(clio.url, token=clio.token)
    before = len(clio.model.requests())
    try:
        with Maintainer(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as agent:
            run = agent.run("Collect receipts.", timeout=180)
        if run.error and run.error.details.get("reason_code") == "peer_services_isolated":
            assert run.error.code == "call_refused"
            assert not clio.get(f"/v1/sessions/{run.session_id}/agent-tasks")["tasks"]
            _blocked(clio, before)
        assert run.completed and flow in run.text, f"{run.error}{clio.explain()}"
        tasks = clio.get(f"/v1/sessions/{run.session_id}/agent-tasks")["tasks"]
        assert len(tasks) == 2 and all(t["task_id"] in run.text for t in tasks)
        called, launched = run.text.split()[:2]
        children = {t["task_id"]: t["child_session_id"] for t in tasks}
        assert _report(clio, children[called], flow)["acceptance"] == ["git status"]
        assert _report(clio, children[launched], started)["session_id"] == children[launched]
    finally:
        shared_client(target).close()
