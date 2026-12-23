"""Drive the installed coding plugin directly and as a shared child task."""

from __future__ import annotations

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

from clio_agent.client import Message

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("CLIO_E2E_CODER_PACKAGE") != "1",
        reason="requires the wheel and its pinned coding engine",
    ),
]


def _edit_rules(request: str, receipt: str) -> list[dict[str, Any]]:
    """Have the engine create and commit the same path on two different branches."""
    write = {"name": "write_file", "arguments": {"path": "receipt.txt", "content": receipt + "\n"}}
    commit = {
        "name": "shell",
        "arguments": {
            "action": "run",
            "command": "git add receipt.txt && git -c user.name=CI -c user.email=ci@example.org "
            "commit -m 'Record receipt'",
        },
    }
    return [
        {"when": {"user": request, "step": 0}, "reply": {"calls": [write]}},
        {"when": {"user": request, "after_tool": "write_file"}, "reply": {"calls": [commit]}},
        {"when": {"user": request, "after_tool": "shell"}, "reply": {"text": receipt}},
    ]


def _review(clio: Clio, sid: str, code: dict[str, Any], receipt: str) -> None:
    """Compare the report, the review endpoint and the actual checkout before landing."""
    review = clio.get(f"/v1/sessions/{sid}/external-agent/diff")
    actual = Path(code["worktree_path"]) / "receipt.txt"
    assert actual.is_file() and actual.read_bytes() == (receipt + "\n").encode(), (
        code,
        clio.model.journal(),
    )
    assert not (clio.workspace / "receipt.txt").exists()
    assert code["files_total"] == 1 and code["additions"] == 1 and code["deletions"] == 0, code
    assert code["files"] == [{"path": "receipt.txt", "status": "A", "additions": 1, "deletions": 0}]
    assert code["diff"] == review["patch"] and f"+{receipt}\n" in code["diff"]
    assert [(row["path"], row["status"]) for row in review["files"]] == [("receipt.txt", "A")]
    assert not review["dirty"] and code["head_commit"] == review["head_commit"], code
    assert code["commits"][0]["sha"] == code["head_commit"]


# The installed server boots Core, runs two confined workers, and reloads after restart.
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
    direct, delegated, extra = uuid4().hex, uuid4().hex, uuid4().hex
    clio.model.play(
        [
            *_edit_rules("direct receipt", direct),
            *_edit_rules("child receipt", delegated),
            *tool_turn(
                "second file",
                "write_file",
                {"path": "extra.txt", "content": extra},
                say="Adding a file.",
                then=extra,
            ),
            *tool_turn(
                "delegate this",
                "spawn_agent_task",
                {"agent": "coder", "task": "Write and commit a child receipt."},
                say="Sending the assignment.",
                then="Assignment sent.",
            ),
        ]
    )
    with clio.client() as client:
        approvals: dict[str, set[str]] = {}

        def answered(sid: str, count: int = 1) -> list[Message]:
            for question in client.permissions.list(session_id=sid, status="pending").permissions:
                tool = question.tool_call.tool_name
                assert tool in {"external_edit", "external_execute"}, question
                client.permissions.respond(question.id, "allow")
                approvals.setdefault(sid, set()).add(tool)
            replies = [
                m for m in client.messages.list(sid) if m.role == "assistant" and m.stop_reason
            ]
            return replies if len(replies) >= count else []

        def report(sid: str, receipt: str) -> tuple[Message, dict[str, Any]]:
            try:
                messages = wait_for(
                    lambda: answered(sid),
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
            assert approvals.get(sid) == {"external_edit", "external_execute"}, code
            return answer, code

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
        client.messages.post(sid, "Write and commit a direct receipt.")
        checkpoint, first = report(sid, direct)
        _review(clio, sid, first, direct)

        parent = client.sessions.create(model=f"lm_studio/{MODEL_ID}", approval_mode="ask").id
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
        child = task["child_session_id"]
        _, second = report(child, delegated)
        wait_for(
            lambda: clio.get(f"/v1/agent-tasks/{handle}")["status"] in {"completed", "failed"},
            90,
            "the delegated coding response",
        )
        result = clio.get(f"/v1/sessions/{parent}/tasks/{handle}/result")["result"]
        assert result["code"] == second, result
        assert second["link"] in result["answer"] and delegated in result["answer"]
        assert second["branch"] != first["branch"]
        _review(clio, child, second, delegated)

        assert checkpoint.metadata["external_agent"]["checkpoint"]["ready"], checkpoint.metadata
        clio.stop()
        clio.start()
        client.messages.post(sid, "Add a second file.")
        later = wait_for(lambda: answered(sid, 2), 90, "edit after restart")[0]
        extra_path = Path(first["worktree_path"]) / "extra.txt"
        assert extra_path.read_text() == extra, later
        wait_for(lambda: client.sessions.get(sid).status == "idle", 30, "the resumed turn")
        dirty = clio.get(f"/v1/sessions/{sid}/external-agent/diff")
        assert dirty["dirty"] and f"+{extra}\n" in dirty["patch"], dirty
        assert not (root / "extra.txt").exists()
        with pytest.raises(httpx.HTTPStatusError) as refused:
            clio.post(f"/v1/sessions/{sid}/external-agent/land", {"strategy": "ff_only"})
        assert refused.value.response.json()["error"]["error"] == "uncommitted_changes"
        restored = clio.post(
            f"/v1/sessions/{sid}/rewind",
            {"message_id": checkpoint.id, "mode": "paired"},
            timeout=90,
        )
        assert restored["mode"] == "paired" and not extra_path.exists()
        assert later.id not in {m.id for m in client.messages.list(sid)}
        _review(clio, sid, first, direct)

        landed = clio.post(f"/v1/sessions/{sid}/external-agent/land", {"strategy": "ff_only"})
        assert landed["landed"] and landed["base_after"] == first["head_commit"], landed
        source = root / "receipt.txt"
        assert source.read_text() == direct + "\n"
        conflict = clio.post(f"/v1/sessions/{child}/external-agent/land", {"strategy": "auto"})
        assert not conflict["landed"] and conflict["conflicts"] == ["receipt.txt"], conflict
        assert (
            conflict["base_after"] == first["head_commit"] and source.read_text() == direct + "\n"
        )
