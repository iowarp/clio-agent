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

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("CLIO_E2E_CODER_PACKAGE") != "1",
        reason="requires the wheel and its pinned coding engine",
    ),
]


# The installed server boots Core and starts two confined coding workers.
@pytest.mark.timeout(600)
def test_installed_coder(own_clio: Callable[..., Clio]) -> None:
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

        def report(sid: str, receipt: str) -> dict[str, Any]:
            try:
                messages = wait_for(
                    lambda: [
                        m
                        for m in client.messages.list(sid)
                        if m.role == "assistant" and m.stop_reason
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
            assert Path(code["repo_root"]).samefile(root)
            assert not Path(code["worktree_path"]).samefile(root)
            return code

        availability = clio.get("/v1/external-agents/clio-coder/availability")["availability"]
        if availability["reason"] == "peer_services_isolated":
            assert not availability["available"]
            with pytest.raises(httpx.HTTPStatusError) as refused:
                clio.post("/v1/external-agents/clio-coder/sessions", {"workspace_id": "ws_default"})
            response = refused.value.response
            assert response.status_code == 503
            assert response.json()["error"]["error"] == availability["reason"]
            assert not (root / ".git" / "worktrees").exists()
            assert not clio.model.requests()
            pytest.skip(f"BLOCKED: {availability['message']}")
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
        first = report(sid, direct)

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
        second = report(task["child_session_id"], delegated)
        assert second["link"] in json.dumps(result)
        assert second["branch"] != first["branch"]
