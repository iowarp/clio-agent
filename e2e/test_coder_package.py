"""Drive the installed coding plugin directly and as a shared child task."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for

from clio import CodeReport, CodeTask, LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import ClioCoder, Standard, coding
from clio_agent.client import ClioClient, Message
from clio_agent.client.errors import error_from_response
from clio_agent.runtime.report_redaction import redactor_for_this_computer
from clio_agent.vault import EncryptedFileStore, PasteSignInFlow, Vault
from clio_coder.fx_packaging import resolve_fx_binary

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


def _sign_in(clio: Clio) -> str:
    """Use only synthetic keys and an isolated vault, never the runner's keychain."""
    vault = Vault.open(clio.root / "vault", env=clio.env())
    assert isinstance(vault.store, EncryptedFileStore)
    flow = vault.sign_in("lm_studio")
    assert isinstance(flow, PasteSignInFlow)
    key = uuid4().hex
    flow.submit(key)
    vault.lock()
    with clio.model.script.lock:
        clio.model.script.expected_authorization = f"Bearer {key}"
    return key


def _start_coding_server(clio: Clio) -> None:
    """Task routes may be ready before the configured agent can accept a message."""
    clio.start()

    def agent_ready() -> bool:
        health = clio.get("/v1/health")
        for row in health.get("integrations") or []:
            if row.get("reason") == "agent_init_failed":
                pytest.fail(f"{row['summary']}\n{clio.log_tail()}")
        return "agent_ready" in health["boot"]["marks"]

    wait_for(agent_ready, 90, "the configured coding host to accept messages")


@pytest.fixture
def coding_server(own_clio: Callable[..., Clio]) -> Clio:
    engine, source = resolve_fx_binary()
    assert engine is not None, source
    version = subprocess.check_output([engine, "--version"], text=True)
    assert "0.0.21" in {token.removeprefix("v") for token in version.split()}, version
    clio = own_clio()
    clio.extra_env.update(
        CLIO_HOME_VAULT_DIR=str(clio.root / "vault"),
        CLIO_VAULT_DIR="",
        CLIO_SECRET_STORE="encrypted_file",
        CLIO_VAULT_PASSPHRASE=uuid4().hex,
    )
    # A Linux network namespace has its own loopback. Declare just the fixture's
    # ephemeral TCP endpoint; the normal workspace egress gate still applies.
    endpoint = urlsplit(clio.model.base_url).netloc
    if sys.platform == "linux":
        clio.extra_env["CLIO_SANDBOX_FORWARD_TCP"] = endpoint
    _sign_in(clio)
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
    _start_coding_server(clio)
    if sys.platform == "linux":
        grant = clio.post("/v1/workspaces/ws_default/grants", {"domain": endpoint})
        assert grant["domain"] == {"granted": True, "host_pattern": endpoint}, grant
    clio.post("/v1/providers/servers", {"preset_id": "lm_studio", "address": clio.model.base_url})
    return clio


def _edit_rules(request: str, receipt: str) -> list[dict[str, Any]]:
    """Have the engine create and commit the same path on two different branches."""
    write = {"name": "write_file", "arguments": {"path": "receipt.txt", "content": receipt + "\n"}}
    commit = {
        "name": "shell",
        "arguments": {
            "action": "run",
            "command": "! env | grep -Eq '^(CLIO_MODEL_PROXY_|CLIO_VAULT_|CLIO_AUTH_TOKEN=|OPENAI_API_KEY=)' "
            "&& git add receipt.txt && git -c user.name=CI -c user.email=ci@example.org "
            "commit -m 'Record receipt'",
        },
    }
    context = {
        "name": "toolbox",
        "arguments": {"run": "mcp_clio-bridge_clio_workspace_context", "arguments": {}},
    }
    return [
        {"when": {"user": request, "step": 0}, "reply": {"calls": [write]}},
        {"when": {"user": request, "after_tool": "write_file"}, "reply": {"calls": [commit]}},
        {"when": {"user": request, "after_tool": "shell"}, "reply": {"calls": [context]}},
        {"when": {"user": request, "after_tool": "toolbox"}, "reply": {"text": receipt}},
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


def _answered(
    client: ClioClient, sid: str, approvals: set[str] | None, count: int = 1
) -> list[Message]:
    if approvals is not None:
        for question in client.permissions.list(session_id=sid, status="pending").permissions:
            tool = question.tool_call.tool_name
            assert tool in {"external_edit", "external_execute", "external_other"}, question
            client.permissions.respond(question.id, "allow")
            approvals.add(tool)
    replies = [m for m in client.messages.list(sid) if m.role == "assistant" and m.stop_reason]
    return replies if len(replies) >= count else []


def _report(
    clio: Clio,
    client: ClioClient,
    sid: str,
    receipt: str,
    *,
    attended: bool = False,
    count: int = 1,
) -> tuple[Message, dict[str, Any]]:
    approvals: set[str] | None = set() if attended else None
    try:
        messages = wait_for(
            lambda: _answered(client, sid, approvals, count),
            90,
            "the coding worker's response",
        )
    except pytest.fail.Exception:
        print(clio.model.journal())
        lines = clio.log_path().read_text(encoding="utf-8", errors="replace").splitlines()
        print(
            "\n".join(
                line for line in lines if " HTTP/1.1" not in line and "session_warmup" not in line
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
    usage = peer["usage"]
    assert usage["provider_id"] == "lm_studio" and usage["model_id"] == MODEL_ID
    assert usage["inputTokens"] > 0 and usage["outputTokens"] > 0
    code = peer["report"]
    assert receipt in code["reply"] and sid in code["link"]
    assert not code["changes_unavailable"], code
    assert Path(code["repo_root"]).samefile(clio.workspace)
    assert not Path(code["worktree_path"]).samefile(clio.workspace)
    if approvals is not None:
        assert {"external_edit", "external_execute"} <= approvals, code
        assert any(
            r["after_tool"] == "toolbox" and sid in r["tool_result"] for r in clio.model.requests()
        ), clio.model.journal()
    return answer, code


def _direct_requests(clio: Clio, request: str) -> None:
    rows = [r for r in clio.model.requests() if request in r["user"].lower()]
    assert rows, clio.model.journal()
    assert all(r["model"] == MODEL_ID and r["authorized"] for r in rows), clio.model.journal()
    # A CLIO proxy would reissue the upstream HTTP request with its own client.
    assert all(r["user_agent"] == "fx/0.0.21" for r in rows), clio.model.journal()


def _coding_task(clio: Clio, client: ClioClient, parent: str) -> list[dict[str, Any]]:
    """Attend the parent's spawn without granting any of the child's edits."""
    if client.sessions.get(parent).status == "error":
        pytest.fail("Parent failed before delegating the coding task")
    for question in client.permissions.list(session_id=parent, status="pending").permissions:
        assert question.tool_call.tool_name == "spawn_agent_task", question
        assert question.tool_call.input.get("agent") == "coder", question
        client.permissions.respond(question.id, "allow")
    return clio.get(f"/v1/sessions/{parent}/agent-tasks")["tasks"]


def _rewind_failure(clio: Clio, response: httpx.Response) -> str:
    """Keep the refusal and peer reason, never the raw body, stderr or recovery token."""
    elapsed = response.elapsed.total_seconds()
    status = f"Paired rewind: HTTP {response.status_code} after {elapsed:.2f}s"
    try:
        info = error_from_response(response).info
    except ValueError:
        return f"{status}: malformed error envelope"
    if info.details.get("non_envelope_body"):
        return f"{status}: no error envelope"
    fields = {"error": info.error, "message": info.message}
    for key in ("reason", "method", "code", "readiness", "cause", "native_code"):
        if isinstance(value := info.details.get(key), (str, int)):
            fields[key] = str(value)
    secrets = [clio.token]
    data = info.details.get("data")
    if isinstance(data, dict):
        if isinstance(data.get("reason"), str):
            fields["peer_reason"] = data["reason"]
        if isinstance(recovery_id := data.get("recovery_id"), str) and recovery_id:
            secrets.append(recovery_id)
            fields["recovery_id_present"] = "yes"
    redact = redactor_for_this_computer(None, extra=secrets)
    safe = {key: redact.apply(value).partition("\n")[0][:300] for key, value in fields.items()}
    return f"{status}: {json.dumps(safe)}"


# The installed server boots Core, runs two confined workers, and reloads after restart.
@pytest.mark.timeout(600)
def test_installed_coder(coding_server: Clio) -> None:
    clio = coding_server
    direct, delegated, extra = uuid4().hex, uuid4().hex, uuid4().hex
    clio.model.play(
        [
            *_edit_rules("direct receipt", direct),
            *_edit_rules("child receipt", delegated),
            {"when": {"user": "confirm the new sign-in"}, "reply": {"text": "Confirmed."}},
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
        before = len(clio.model.requests())
        availability = clio.get("/v1/external-agents/clio-coder/availability")["availability"]
        assert availability["available"], availability
        with pytest.raises(httpx.HTTPStatusError) as unsupported:
            clio.post(
                "/v1/external-agents/clio-coder/sessions",
                {"workspace_id": "ws_default", "provider_id": "claude_code", "model_id": "test"},
            )
        assert unsupported.value.response.json()["error"]["error"] == "provider_has_no_http_wire"
        assert len(clio.model.requests()) == before
        try:
            created = clio.post(
                "/v1/external-agents/clio-coder/sessions",
                {"workspace_id": "ws_default"},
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
        checkpoint, first = _report(clio, client, sid, direct, attended=True)
        _direct_requests(clio, "direct receipt")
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
        try:
            (task,) = wait_for(lambda: _coding_task(clio, client, parent), 90, "a coding task")
        except pytest.fail.Exception:
            print("Parent:", client.sessions.get(parent).status)
            print("Messages:", client.messages.list(parent))
            print("Pending:", client.permissions.list(session_id=parent, status="pending"))
            print(clio.explain())
            raise
        assert any(
            row["authorized"] and any(call["name"] == "spawn_agent_task" for call in row["calls"])
            for row in clio.model.requests()
        ), clio.model.journal()
        handle = task["task_id"]
        child = task["child_session_id"]
        _, second = _report(clio, client, child, delegated, attended=True)
        _direct_requests(clio, "child receipt")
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
        fresh = _sign_in(clio)
        client.messages.post(sid, "Confirm the new sign-in.")
        wait_for(lambda: _answered(client, sid, None, 2), 90, "new sign-in on the same worker")
        _direct_requests(clio, "confirm the new sign-in")
        assert fresh not in clio.log_path().read_text(encoding="utf-8", errors="replace")
        assert fresh not in str(client.messages.list(sid))
        homes = list(clio.home.rglob("fx-home/settings.json"))
        assert homes
        for path in homes:
            text = path.read_text(encoding="utf-8")
            assert fresh not in text
            assert json.loads(text)["providers"]["clio_direct"]["base_url"] == clio.model.base_url
        clio.stop()
        _start_coding_server(clio)
        client.messages.post(sid, "Add a second file.")
        approvals: set[str] = set()
        later = wait_for(lambda: _answered(client, sid, approvals, 3), 90, "edit after restart")[0]
        _direct_requests(clio, "second file")
        extra_path = Path(first["worktree_path"]) / "extra.txt"
        assert extra_path.read_text() == extra, later
        wait_for(lambda: client.sessions.get(sid).status == "idle", 30, "the resumed turn")
        dirty = clio.get(f"/v1/sessions/{sid}/external-agent/diff")
        assert dirty["dirty"] and f"+{extra}\n" in dirty["patch"], dirty
        assert not (clio.workspace / "extra.txt").exists()
        with pytest.raises(httpx.HTTPStatusError) as refused:
            clio.post(f"/v1/sessions/{sid}/external-agent/land", {"strategy": "ff_only"})
        assert refused.value.response.json()["error"]["error"] == "uncommitted_changes"
        try:
            restored = clio.post(
                f"/v1/sessions/{sid}/rewind",
                {"message_id": checkpoint.id, "mode": "paired"},
                timeout=90,
            )
        except httpx.HTTPStatusError as exc:
            pytest.fail(_rewind_failure(clio, exc.response), pytrace=False)
        assert restored["mode"] == "paired" and not extra_path.exists()
        assert later.id not in {m.id for m in client.messages.list(sid)}
        _review(clio, sid, first, direct)

        landed = clio.post(f"/v1/sessions/{sid}/external-agent/land", {"strategy": "ff_only"})
        assert landed["landed"] and landed["base_after"] == first["head_commit"], landed
        source = clio.workspace / "receipt.txt"
        assert source.read_text() == direct + "\n"
        conflict = clio.post(f"/v1/sessions/{child}/external-agent/land", {"strategy": "auto"})
        assert not conflict["landed"] and conflict["conflicts"] == ["receipt.txt"], conflict
        assert (
            conflict["base_after"] == first["head_commit"] and source.read_text() == direct + "\n"
        )
        clio.post("/v1/auth/vault/lock")
        before = len(clio.model.requests())
        with pytest.raises(httpx.HTTPStatusError) as locked:
            clio.post("/v1/external-agents/clio-coder/sessions", {"workspace_id": "ws_default"})
        assert locked.value.response.json()["error"]["error"] == "vault_locked"
        assert len(clio.model.requests()) == before


# The installed worker resolves its own model even when the host catalog lists only MODEL_ID.
@pytest.mark.timeout(240)
def test_installed_coder_model_pin(coding_server: Clio) -> None:
    clio = coding_server
    model, receipt = "peer-" + uuid4().hex, uuid4().hex
    clio.model.play([{"when": {"user": "pinned receipt"}, "reply": {"text": receipt}}])
    with clio.client() as client:
        created = clio.post(
            "/v1/external-agents/clio-coder/sessions",
            {"workspace_id": "ws_default", "provider_id": "lm_studio", "model_id": model},
            timeout=90,
        )
        sid = created["session"]["id"]
        client.messages.post(sid, "Return a pinned receipt.")
        answer = wait_for(lambda: _answered(client, sid, None), 90, "the pinned model")[0]
        assert receipt in answer.text(), answer
        assert answer.metadata["external_agent"]["usage"]["model_id"] == model
        rows = [r for r in clio.model.requests() if "pinned receipt" in r["user"].lower()]
        assert rows and all(r["authorized"] and r["model"] == model for r in rows)


# Restart the installed server and resume the same native thread before editing and landing.
@pytest.mark.timeout(420)
def test_installed_coder_repo_path(coding_server: Clio) -> None:
    clio = coding_server
    initial, receipt = uuid4().hex, uuid4().hex
    clio.model.play(
        [
            {"when": {"user": "identify this checkout"}, "reply": {"text": initial}},
            *_edit_rules("resumed receipt", receipt),
        ]
    )
    source = clio.workspace
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source)
    with clio.client() as client:
        created = clio.post(
            "/v1/external-agents/clio-coder/sessions", {"repo_path": str(source)}, timeout=90
        )
        sid = created["session"]["id"]
        assert created["session"]["workspace_id"] == ""
        binding = created["external_agent"]
        assert binding["remote_session_id"]
        client.messages.post(sid, "Identify this checkout.")
        _, first = _report(clio, client, sid, initial)
        _direct_requests(clio, "identify this checkout")
        wait_for(lambda: client.sessions.get(sid).status == "idle", 30, "the initial turn")
        clio.stop()
        _start_coding_server(clio)
        client.messages.post(sid, "Write and commit a resumed receipt.")
        _, resumed = _report(clio, client, sid, receipt, attended=True, count=2)
        _direct_requests(clio, "resumed receipt")
        wait_for(lambda: client.sessions.get(sid).status == "idle", 30, "the resumed edit")
        session = client.sessions.get(sid)
        assert session.workspace_id == ""
        assert (
            session.metadata["external_agent"]["remote_session_id"] == binding["remote_session_id"]
        )
        assert first["session_id"] == resumed["session_id"] == sid
        assert first["branch"] == resumed["branch"] == binding["branch"]
        assert Path(first["worktree_path"]).samefile(resumed["worktree_path"])
        _review(clio, sid, resumed, receipt)
        assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source) == head
        assert not subprocess.check_output(["git", "status", "--porcelain"], cwd=source)

        landed = clio.post(f"/v1/sessions/{sid}/external-agent/land", {"strategy": "ff_only"})
        assert landed["landed"] and landed["base_after"] == resumed["head_commit"], landed
        assert (source / "receipt.txt").read_text() == receipt + "\n"


# These journeys start fresh servers so an early REST failure cannot hide SDK failures.
@pytest.mark.timeout(300)
def test_sdk_peer_session(coding_server: Clio) -> None:
    clio = coding_server
    sdk = uuid4().hex
    clio.model.play([{"when": {"user": "sdk receipt"}, "reply": {"text": sdk}}])
    target = Remote(clio.url, token=clio.token)
    try:
        with ClioCoder(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as coder:
            brief = CodeTask(
                task="Return an SDK receipt.", branch_name="sdk-proof", acceptance=["git diff"]
            )
            with coder.session() as chat:
                run = chat.stream(brief, timeout=90).finish()
            assert run.completed, f"{run.error}{clio.explain()}"
            assert isinstance(run.output, CodeReport)
            client = shared_client(target)
            _, report = _report(clio, client, run.session_id, sdk)
            assert run.output == CodeReport.model_validate(report)
            assert run.output.branch.endswith("/sdk-proof")
            assert run.output.acceptance == brief.acceptance
            messages = client.messages.list(run.session_id)
            user = next(m for m in messages if m.role == "user")
            assert user.text() == brief.task and user.metadata["peer_task"]["task"] == brief.task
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
    try:
        with Maintainer(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as agent:
            run = agent.run("Collect receipts.", timeout=180)
        assert run.completed and flow in run.text, f"{run.error}{clio.explain()}"
        tasks = clio.get(f"/v1/sessions/{run.session_id}/agent-tasks")["tasks"]
        assert len(tasks) == 2 and all(t["task_id"] in run.text for t in tasks)
        called, launched = run.text.split()[:2]
        children = {t["task_id"]: t["child_session_id"] for t in tasks}
        client = shared_client(target)
        _, called_report = _report(clio, client, children[called], flow)
        _, started_report = _report(clio, client, children[launched], started)
        assert called_report["acceptance"] == ["git status"]
        assert started_report["session_id"] == children[launched]
    finally:
        shared_client(target).close()
