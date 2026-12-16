"""Deterministic offline pytest suite covering Milestone 3 ACP deliverables."""

from __future__ import annotations

import hashlib
import io
import shlex
import stat
import subprocess
import sys
import tarfile
import uuid
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp import types as mcp_types

from clio_agent.arc.memory import ARCMemory
from clio_agent.arc.storage import make_arc_store
from clio_agent.gact import code_boot, message_submission, session_store
from clio_agent.gact.acp import (
    AcpEngineSpec,
    AcpError,
    AcpSupervisor,
    engines,
    register_custom_engine,
)
from clio_agent.gact.acp.bridge_mcp import CodeBridge, attach_bridge
from clio_agent.gact.acp.code_contract import CodeTask, capped_posture
from clio_agent.gact.acp.fx_packaging import (
    FxReleaseAsset,
    detect_platform_key,
    install_verified_fx_binary,
    resolve_fx_binary,
)
from clio_agent.gact.acp.task_report import (
    child_prompt,
    commands_run,
    report_answer,
)
from clio_agent.gact.acp.transport_routing import (
    AcpTransportTarget,
    build_transport_command,
    engine_proxy_endpoint,
    transport_env,
    transport_stdin_preamble,
    windows_to_wsl_path,
)
from clio_agent.gact.acp.turn_ledger import TurnAccumulator, apply_acp_update
from clio_agent.gact.events import EventBus
from clio_agent.gact.parts import Part
from clio_agent.gact.session_defaults import SessionDefaultsStore
from clio_agent.gact.sessions import SessionStore
from clio_agent.gact.task_history import TaskHistory
from clio_agent.gact.types import Message
from clio_agent.gact.workspaces import WorkspaceStore
from clio_agent.plugins.service import PluginService

FAKE_ACP_SERVER = Path(__file__).resolve().parent / "fake_acp_server.py"


def _init_git_repo(repo_dir: Path) -> Path:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "tester@clio.local"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "CLIO Tester"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    (repo_dir / "README.md").write_text("# test repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
    )
    return repo_dir


def _build_test_app(instance_home: Path) -> FastAPI:
    app = FastAPI()
    app.state.sessions = SessionStore()
    app.state.workspaces = WorkspaceStore()
    app.state.bus = EventBus()
    app.state.messages = defaultdict(list)
    # Code turns record through the canonical Core transcript, as production does.
    app.state.arc = ARCMemory(
        data_dir=str(instance_home / "arc"), store=make_arc_store(backend="cte")
    )
    app.state.permissions = {}
    app.state.permission_events = {}
    app.state.permission_policies = []
    app.state.instance_home = instance_home
    app.state.session_defaults = SessionDefaultsStore(None)
    app.state.plugin_service = PluginService()
    app.state.acp_supervisor = AcpSupervisor(
        app,
        instance_home=instance_home,
        confine=False,
    )
    code_boot.install(app)
    return app


@pytest.fixture()
def task_history() -> Any:
    arc = ARCMemory(store=make_arc_store(backend="cte", namespace=f"acp-{uuid.uuid4().hex[:8]}"))
    yield TaskHistory(arc)
    arc._store.clear()


def _durable_messages(monkeypatch: Any) -> None:
    """Route the durable message append to the test app's in-memory transcript."""
    monkeypatch.setattr(
        session_store,
        "_append_session_message",
        lambda app_, sid, message: app_.state.messages[sid].append(message),
    )


def _accepting(app: FastAPI, monkeypatch: Any, reply: str = "") -> list[tuple[str, Any, Any]]:
    """Record what reaches message acceptance, which appends the person's message and, given
    a ``reply``, the turn's answer."""
    accepted: list[tuple[str, Any, Any]] = []
    app.state.gact_deps = None

    async def accept(app_: Any, _deps: Any, sid: str, req: Any, **kw: Any) -> Any:
        mid = f"msg_accepted_{len(accepted)}"
        text = "".join(p.text or "" for p in req.parts)
        app_.state.messages[sid].append(_message(sid, mid, "user", text))
        accepted.append((sid, req, kw.get("server_metadata")))
        if reply:
            app_.state.messages[sid].append(_message(sid, f"a{mid}", "assistant", reply))
        return SimpleNamespace(message_id=mid), 202

    monkeypatch.setattr(message_submission, "accept_message_async", accept)
    return accepted


def _message(sid: str, mid: str, role: str, text: str) -> Message:
    stamp = "2026-01-01T00:00:00Z"
    return Message(
        id=mid,
        session_id=sid,
        turn_id="turn_1",
        role=role,
        created_at=stamp,
        updated_at=stamp,
        parts=[Part(id=f"prt_{mid}", type="text", text=text)],
    )


@pytest.fixture()
def fake_engines() -> Any:
    saved = dict(engines._CUSTOM_ENGINES)
    register_custom_engine(
        AcpEngineSpec(
            id="fake-acp",
            name="Fake ACP (test)",
            command=sys.executable,
            args=(str(FAKE_ACP_SERVER),),
            auth_mode="native",
            supports_steer=True,
            supports_load=True,
        )
    )
    try:
        yield
    finally:
        engines._CUSTOM_ENGINES.clear()
        engines._CUSTOM_ENGINES.update(saved)


def test_report_without_changes_says_landed_work_is_on_the_base() -> None:
    landed = {"repo_root": "/r/demo", "branch": "clio/fix", "base_branch": "main", "files": []}
    assert report_answer("done", landed).endswith(
        "**Changes** on `clio/fix` in `demo`: nothing `main` does not already have."
    )
    on_base = {**landed, "branch": "main"}
    assert report_answer("done", on_base).endswith("on `main` in `demo`: no files changed.")


def test_child_brief_says_where_a_folder_thread_works() -> None:
    folder = {"repo_root": "", "worktree_path": "/w/notes", "branch": ""}
    brief = child_prompt("Fix it.", {"files": ["units.py"]}, folder)
    assert "- Working in /w/notes, a folder no git repository holds; edits apply there" in brief
    assert "Repository" not in brief

    worktree = {"repo_root": "/r", "worktree_path": "/wt", "branch": "clio/x"}
    bare = child_prompt("Test mode().", {}, worktree, ["stats/core.py"])
    assert "- Uncommitted changes in the checkout at /r (stats/core.py) are not in" in bare

    task = CodeTask(
        task="Fix test_mean", acceptance=[" pytest -q "], context=["Mean is unweighted"]
    )
    stated = child_prompt(task.task, task.brief(None), worktree)
    assert "- Context: Mean is unweighted" in stated
    assert "- Acceptance check, run it as written: `pytest -q`" in stated


def test_code_task_title_and_posture_capped_by_the_parent() -> None:
    assert CodeTask(task="\nAdd a --verbose flag to the CLI\nthen test it").thread_title("x") == (
        "Add a --verbose flag to the CLI"
    )
    assert CodeTask(task="", title=" Named ").thread_title("fallback") == "Named"
    assert CodeTask(task="").thread_title("fallback") == "fallback"
    assert capped_posture(None, "bypass") == "bypass"
    assert capped_posture("bypass", "auto-edits") == "auto-edits"
    assert capped_posture("ask", "bypass") == "ask"
    assert capped_posture(None, "spotter-ai") == "auto-edits"
    assert capped_posture(None, "ai-review") == "ask"


def test_report_commands_settle_waits_and_keep_streamed_output() -> None:
    pytest_cmd = "python -m pytest"
    cut = "\n... output truncated ..."

    def start(call: str, **raw_input: str) -> dict[str, Any]:
        return {"toolCallId": call, "kind": "execute", "status": "pending", "rawInput": raw_input}

    def update(call: str, status: str | None, text: str = "", **extra: Any) -> dict[str, Any]:
        content = [{"type": "content", "content": {"type": "text", "text": text}}]
        frame = {"toolCallId": call, "content": content, **extra}
        return frame if status is None else {**frame, "status": status}

    result = {"kind": "command", "command": pytest_cmd, "exit_code": 0}
    frames = [
        start("run", command=pytest_cmd),
        update("run", "completed"),
        # A yielded run prints after its card completed, as content without a status.
        update("run", None, "collected 5 items\n"),
        update("run", None, "5 passed\n"),
        start("ls", command="ls"),
        update("ls", "in_progress", "a\n"),
        update("ls", "in_progress", "b\n"),
        update("ls", "completed", "a" + cut, command_result={"command": "ls", "exit_code": 0}),
        start("wait", session_id="s2"),
        update("wait", "completed", "collected 5 items" + cut, command_result=result),
        start("orphan", session_id="s3"),
        update(
            "orphan", "completed", "Error 2\n", command_result={"command": "make", "exit_code": 2}
        ),
    ]
    rows = [(c["command"], c["exit_code"], c["status"], c["output"]) for c in commands_run(frames)]
    assert rows == [
        (pytest_cmd, 0, "completed", "collected 5 items\n5 passed\n"),
        ("ls", 0, "completed", "a\nb\n"),
        ("make", 2, "completed", "Error 2\n"),
    ]


@pytest.mark.asyncio
async def test_bridge_answers_each_code_session_from_live_state(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app = _build_test_app(tmp_path / "home_bridge")
    accepted = _accepting(app, monkeypatch, reply="42 K")
    agent = app.state.sessions.create(workspace_id="ws_default", title="Fix the tests")
    brief = CodeTask(task="Fix test_mean", files=["calc/stats.py"]).brief(agent)
    code = app.state.sessions.create(
        workspace_id="ws_default",
        title="Code",
        parent_session_id=agent.id,
        metadata={"kind": "code", "handoff": brief, "code": {"branch": "clio/fix"}},
    )

    def branch(app_: Any, source: Any, **kw: Any) -> Any:
        return app_.state.sessions.create(
            workspace_id="ws_default", title=kw["title"], parent_session_id=source.id
        )

    monkeypatch.setattr("clio_agent.gact.conversation_copy.create_branch", branch)
    app.state.turn_runner = SimpleNamespace(busy=lambda _sid: False)
    lone = app.state.sessions.create(workspace_id="ws_default", title="Lone")

    assert await attach_bridge(app, code.id, "native") == []
    entry, *_ = await attach_bridge(app, code.id, "proxy")
    other, *_ = await attach_bridge(app, lone.id, "proxy")
    bridge: CodeBridge = app.state.acp_bridge
    try:
        assert entry["type"] == "http" and entry["url"].startswith("http://127.0.0.1:")

        async def call(server: dict[str, Any], tool: str, **args: Any) -> dict[str, Any]:
            headers = {h["name"]: h["value"] for h in server["headers"]}
            transport = StreamableHttpTransport(server["url"], headers=headers)
            async with Client(transport) as client:
                listed = {t.name: t for t in await client.list_tools()}
                writes = {n for n, t in listed.items() if not t.annotations.read_only_hint}
                assert writes == {"clio_ask_agent"}
                return (await client.call_tool(tool, args)).structured_content

        ctx = await call(entry, "clio_workspace_context")
        assert ctx["repository"]["branch"] == "clio/fix"
        assert ctx["handoff"]["files"] == ["calc/stats.py"]
        asked = await call(entry, "clio_ask_agent", question="What temperature unit?")
        assert asked["answer"] == "42 K"
        branch_sid = asked["session_id"]
        assert app.state.sessions.get(branch_sid).parent_session_id == agent.id
        assert accepted[-1][2] == {"author": "agent", "asked_by_code": code.id}
        # Every question of the thread goes to the same branch.
        again = await call(entry, "clio_ask_agent", question="And the pressure?")
        assert again["session_id"] == branch_sid
        assert (await call(other, "clio_ask_agent", question="?"))["reason"] == (
            "no_agent_conversation"
        )
        monkeypatch.setattr("clio_agent.gact.memory.policy.memory_enabled", lambda: False)
        assert (await call(entry, "clio_memory_search", query="api"))["reason"] == (
            "memory_disabled"
        )

        # fx relays only a result's first bytes; the thread records the whole one it was served.
        acc = TurnAccumulator()
        opened = {"toolCallId": "c1", "name": "mcp_clio-bridge_clio_ask_agent"}
        apply_acp_update(app, code.id, acc, {"update": {"sessionUpdate": "tool_call", **opened}})
        done = {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"}
        apply_acp_update(app, code.id, acc, {"update": done})
        assert acc.tool_calls[-1]["clio_result"] == again
        apply_acp_update(app, code.id, acc, {"update": {**done, "toolCallId": "c2"}})
        assert "clio_result" not in acc.tool_calls[-1]

        bridge.release(code.id)
        assert (await call(entry, "clio_workspace_context"))["reason"] == "bridge_token_unknown"
    finally:
        await bridge.aclose()


class _Fleet:
    """The session agent's tool executor: a plugin server, CLIO's own fs, a person's server
    and the gateway's web and literature tools."""

    _clio_namespace_specs = {
        "hdf5": SimpleNamespace(source="plugin:hdf5"),
        "fs": SimpleNamespace(source="plugin:core"),
        "notes": SimpleNamespace(source="user"),
    }

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        schema = {"type": "object", "properties": {"path": {"type": "string"}}}
        self.defs = {
            name: mcp_types.Tool(name=name, description=f"{name} tool", inputSchema=schema)
            for name in (
                "hdf5_read",
                "hdf5_fail",
                "fs_write_file",
                "notes_add",
                "web_search",
                "web_fetch",
                "literature_search",
            )
        }

    def to_dspy_tools(self) -> list[Any]:
        return [SimpleNamespace(name=name) for name in self.defs]

    def get_all_tool_definitions(self) -> dict[str, Any]:
        return dict(self.defs)

    def call_tool_result(self, name: str, args: dict[str, Any]) -> Any:
        self.calls.append((name, args))
        if name == "notes_add":
            raise PermissionError("Denied by the person")
        text = mcp_types.TextContent(type="text", text=f"{name} {args.get('path', '')}")
        return SimpleNamespace(
            content=[text], structured_content={"rows": 3}, is_error=name == "hdf5_fail"
        )


@pytest.mark.asyncio
async def test_a_code_session_calls_its_agents_tools_through_clio(
    tmp_path: Path, monkeypatch: Any, task_history: TaskHistory
) -> None:
    from contextlib import contextmanager

    from clio_agent.gact.acp import fleet_tools
    from clio_agent.gact.acp.permission_relay import relay_acp_permission

    app = _build_test_app(tmp_path / "home_fleet")
    app.state.task_history, app.state.human_principal = task_history, "human_test"
    worktree, workspace = tmp_path / "wt", tmp_path / "ws"
    worktree.mkdir(), workspace.mkdir()
    (worktree / "sample.h5").write_bytes(b"")
    code = app.state.sessions.create(
        workspace_id="ws_default", title="Code", metadata={"code": {"worktree_path": str(worktree)}}
    )
    fleet, bound = _Fleet(), []
    fleet._server_cwd = lambda _name: str(workspace)

    @contextmanager
    def fake_bound(_app: Any, session_id: str) -> Any:
        bound.append(session_id)
        yield fleet

    async def no_host(*_args: Any) -> None:
        return None

    monkeypatch.setattr(fleet_tools, "_bound", fake_bound)
    gateway = ["web_search", "web_fetch", "literature_search"]
    monkeypatch.setattr(
        "clio_agent.gact.agents.resolution.session_resolution",
        lambda *_a: SimpleNamespace(
            mcp_servers={"hdf5": {}, "fs": {}},
            tools=[{"name": name, "kind": "native"} for name in gateway],
        ),
    )
    monkeypatch.setattr(
        "clio_agent.gact.agents.resolution.resolution_agent_def",
        lambda _r: SimpleNamespace(tools=gateway),
    )
    monkeypatch.setattr("clio_agent.gact.session_host_agent.ensure_session_host", no_host)
    _, *entries = await attach_bridge(app, code.id, "proxy")
    servers = {entry["name"]: entry for entry in entries}
    bridge: CodeBridge = app.state.acp_bridge

    def client(server: str) -> Client:
        entry = servers[server]
        headers = {h["name"]: h["value"] for h in entry["headers"]}
        return Client(StreamableHttpTransport(entry["url"], headers=headers))

    async def listing(server: str) -> list[str]:
        async with client(server) as listed:
            return sorted(t.name for t in await listed.list_tools())

    try:
        # One server per tool group; CLIO's fs stays with the engine, which edits inside its
        # own fence, and the engine fetches a URL itself.
        assert sorted(servers) == ["clio-hdf5", "clio-literature", "clio-notes", "clio-web"]
        assert all(e["_meta"]["fx"]["alwaysLoaded"] is False for e in entries)
        assert await listing("clio-web") == ["search"]
        assert await listing("clio-literature") == ["search"]
        assert await listing("clio-notes") == ["add"]
        async with client("clio-hdf5") as hdf5:
            assert sorted(t.name for t in await hdf5.list_tools()) == ["fail", "read"]
            served = await hdf5.call_tool("read", {"path": "/a.h5"})
            assert served.structured_content == {"rows": 3}
            # The engine's relative path is the worktree's, not the server's folder's.
            await hdf5.call_tool("read", {"path": "sample.h5"})
            failed = await hdf5.call_tool("fail", {"path": "/b"}, raise_on_error=False)
            assert failed.is_error
        async with client("clio-notes") as notes:
            failed = await notes.call_tool("add", {"path": "/b"}, raise_on_error=False)
            assert failed.is_error and "Denied by the person" in failed.content[0].text
        assert bound and set(bound) == {code.id}
        # The thread's settled anchor owns the calls on external servers.
        assert task_history.latest_assignment(code.id).status == "completed"
        assert [name for name, _ in fleet.calls] == [
            "hdf5_read",
            "hdf5_read",
            "hdf5_fail",
            "notes_add",
        ]
        assert fleet.calls[1][1] == {"path": str(worktree / "sample.h5")}

        acc = TurnAccumulator()
        calls = (("c1", "read", "/a.h5", "completed"), ("c2", "fail", "/b", "failed"))
        for call_id, tool, path, status in calls:
            opened = {"toolCallId": call_id, "name": f"mcp_clio-hdf5_{tool}"}
            opened["rawInput"] = {"path": path}
            update = {"sessionUpdate": "tool_call", **opened}
            apply_acp_update(app, code.id, acc, {"update": update})
            done = {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": status}
            apply_acp_update(app, code.id, acc, {"update": done})
        whole, refused = (row["clio_result"] for row in acc.tool_calls if row.get("status"))
        assert whole["structuredContent"] == {"rows": 3}
        assert whole["presentation"]["blocks"]
        # A refused or failed call keeps CLIO's own result too, so a retry never reads it.
        assert refused["isError"]

        # CLIO's gate decides a fleet call where it runs; the relay does not ask first.
        ask = {"toolCall": {"toolCallId": "c3", "name": "mcp_clio-notes_add"}}
        ask["options"] = [
            {"optionId": "allow", "kind": "allow_once"},
            {"optionId": "reject", "kind": "reject_once"},
        ]
        outcome = await relay_acp_permission(app, code.id, ask)
        assert outcome["outcome"]["optionId"] == "allow"
    finally:
        await bridge.aclose()


def test_transport_routing_local_wsl2_and_ssh(tmp_path: Path) -> None:
    assert windows_to_wsl_path(r"C:\Users\dev\repo") == "/mnt/c/Users/dev/repo"
    assert windows_to_wsl_path("D:/work/app") == "/mnt/d/work/app"
    assert windows_to_wsl_path("/home/dev/repo") == "/home/dev/repo"

    with pytest.raises(AcpError) as unc_err:
        windows_to_wsl_path(r"\\server\share\repo")
    assert unc_err.value.reason == "invalid_wsl_path"

    with pytest.raises(AcpError) as empty_err:
        windows_to_wsl_path("   ")
    assert empty_err.value.reason == "invalid_wsl_path"

    # Local on Linux
    cmd, argv, cwd = build_transport_command(
        "/usr/local/bin/fx",
        ["acp"],
        cwd="/tmp/repo",
        target=AcpTransportTarget(mode="local"),
        platform="linux",
    )
    assert (cmd, argv, cwd) == ("/usr/local/bin/fx", ["acp"], "/tmp/repo")

    # Local on win32 rejected without allow_native_windows
    with pytest.raises(AcpError) as win_err:
        build_transport_command(
            "fx",
            ["acp"],
            cwd=r"C:\Users\dev\repo",
            target=AcpTransportTarget(mode="local"),
            platform="win32",
        )
    assert win_err.value.reason == "windows_requires_wsl2_or_ssh"

    # WSL2 command
    wsl_cmd, wsl_args, wsl_cwd = build_transport_command(
        "fx",
        ["acp", "--stdio"],
        cwd=r"C:\Users\dev\repo",
        env={"FX_HOME": "/tmp/fx_home"},
        target=AcpTransportTarget(mode="wsl2", wsl_distro="Ubuntu"),
        platform="win32",
    )
    assert wsl_cmd == "wsl.exe"
    assert wsl_cwd is None
    assert wsl_args == [
        "-d",
        "Ubuntu",
        "--cd",
        "/mnt/c/Users/dev/repo",
        "--",
        "fx",
        "acp",
        "--stdio",
    ]
    wsl = AcpTransportTarget(mode="wsl2")
    assert transport_env({"FX_HOME": r"C:\fx", "TOKEN": "t"}, wsl)["WSLENV"].endswith(
        "FX_HOME/p:TOKEN"
    )
    assert transport_stdin_preamble({"TOKEN": "t"}, wsl, ("TOKEN",)) == b""

    # SSH: the proxy port is reverse-forwarded, the token travels on stdin, and the
    # engine's secret-free settings are recreated remotely.
    settings = tmp_path / "fx home" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"model": "it\'s"}', encoding="utf-8")
    ssh = AcpTransportTarget(
        mode="ssh", ssh_host="dev.example.com", ssh_user="alice", ssh_port=2222
    )
    env = {"FX_HOME": "/tmp/fx home", "TOKEN": "s3cret"}
    ssh_cmd, ssh_args, ssh_cwd = build_transport_command(
        "fx",
        ["acp"],
        cwd="/srv/my repo",
        env=env,
        target=ssh,
        platform="linux",
        secret_env=("TOKEN",),
        forward_ports=((4567, 1234),),
        mirror_files=(settings,),
    )
    assert (ssh_cmd, ssh_cwd) == ("ssh", None)
    assert ssh_args[:-2] == [
        "-T",
        "-o",
        "BatchMode=yes",
        "-p",
        "2222",
        "-o",
        "ExitOnForwardFailure=yes",
        "-R",
        "127.0.0.1:4567:127.0.0.1:1234",
    ]
    assert ssh_args[-2] == "alice@dev.example.com"
    assert "s3cret" not in " ".join(ssh_args)
    assert transport_stdin_preamble(env, ssh, ("TOKEN",)) == b"s3cret\n"
    assert transport_env(env, ssh) is None
    url, forwards = engine_proxy_endpoint(ssh, "http://127.0.0.1:1234/v1")
    ((tunnel, local),) = forwards
    assert (url, local) == (f"http://127.0.0.1:{tunnel}/v1", 1234) and tunnel != 1234
    assert engine_proxy_endpoint(wsl, "http://127.0.0.1:1234/v1") == (
        "http://127.0.0.1:1234/v1",
        (),
    )
    assert shlex.quote("FX_HOME=/tmp/fx home") in ssh_args[-1]
    assert f"cd {shlex.quote('/srv/my repo')} && " in ssh_args[-1]

    # The remote script itself, run by a local shell: it recreates the settings and
    # exports the token it read from stdin into the engine (here ``env``).
    script = build_transport_command(
        "env",
        [],
        cwd=str(tmp_path),
        env=env,
        target=ssh,
        secret_env=("TOKEN",),
        mirror_files=(settings,),
    )[1][-1]
    settings.unlink()
    remote = subprocess.run(
        ["sh", "-c", script], input=b"s3cret\n", capture_output=True, check=True
    )
    assert b"TOKEN=s3cret" in remote.stdout.splitlines()
    assert settings.read_text(encoding="utf-8") == '{"model": "it\'s"}'

    # Leading-dash host injection rejected
    with pytest.raises(AcpError) as inj_err:
        build_transport_command(
            "fx",
            ["acp"],
            cwd="/tmp",
            target=AcpTransportTarget(mode="ssh", ssh_host="-oProxyCommand=evil"),
            platform="linux",
        )
    assert inj_err.value.reason == "invalid_ssh_host"


def _fx_archive(binary: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo("fx")
        info.size, info.mode = len(binary), 0o755
        tar.addfile(info, io.BytesIO(binary))
    return buf.getvalue()


def test_fx_packaging_sha256_verification_and_dev_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert detect_platform_key(system="Darwin", machine="arm64") == "darwin-arm64"
    assert detect_platform_key(system="Linux", machine="aarch64") == "linux-arm64"
    assert detect_platform_key(system="Windows", machine="AMD64") is None

    binary_bytes = b"#!/bin/sh\necho fake-fx\n"
    archive = _fx_archive(binary_bytes)
    manifest = {
        "linux-x86_64": FxReleaseAsset(
            platform_key="linux-x86_64",
            version="0.0.18",
            url="https://example.invalid/fx-linux-x86_64.tar.gz",
            sha256=hashlib.sha256(archive).hexdigest(),
            binary_sha256=hashlib.sha256(binary_bytes).hexdigest(),
        )
    }

    def install(cache: Path, body: bytes, key: str = "linux-x86_64") -> Path:
        return install_verified_fx_binary(
            cache,
            platform_key=key,
            manifest=manifest,
            http_transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body)),
        )

    # (a) An archive matching its pin installs an executable fx the resolver trusts.
    cache_root = tmp_path / "cache_ok"
    installed = install(cache_root, archive)
    assert installed.read_bytes() == binary_bytes
    assert stat.S_IMODE(installed.stat().st_mode) & 0o111
    resolved = resolve_fx_binary(
        env={}, cache_root=cache_root, manifest=manifest, platform_key="linux-x86_64"
    )
    assert resolved == (installed, "packaged:0.0.18")

    # (b) A cached binary that no longer matches the pin is refused.
    installed.write_bytes(b"tampered-binary-bytes")
    tampered_path, tampered_reason = resolve_fx_binary(
        env={}, cache_root=cache_root, manifest=manifest, platform_key="linux-x86_64"
    )
    assert tampered_path is None
    assert tampered_reason == "packaged_checksum_mismatch"

    # (c) A mismatched archive, or a platform fx does not publish, leaves no files.
    bad_cache = tmp_path / "cache_bad"
    with pytest.raises(AcpError) as bad_err:
        install(bad_cache, _fx_archive(b"other"))
    assert bad_err.value.reason == "fx_checksum_mismatch"
    with pytest.raises(AcpError) as windows:
        install(bad_cache, archive, key="windows-x86_64")
    assert windows.value.reason == "fx_release_unavailable_for_platform"
    leftovers = [p for p in bad_cache.rglob("*") if p.is_file()]
    assert leftovers == []

    # (d) CLIO_FX_BIN overrides packaged cache when present, and reports missing path cleanly
    dev_bin = tmp_path / "dev-fx"
    dev_bin.write_bytes(b"#!/bin/sh\n")
    override_path, override_source = resolve_fx_binary(
        env={"CLIO_FX_BIN": str(dev_bin)},
        cache_root=cache_root,
        manifest=manifest,
        platform_key="linux-x86_64",
    )
    assert override_path == dev_bin.resolve()
    assert override_source == "env:CLIO_FX_BIN"

    missing_bin = tmp_path / "does-not-exist-fx"
    missing_path, missing_reason = resolve_fx_binary(
        env={"CLIO_FX_BIN": str(missing_bin)},
        cache_root=cache_root,
        manifest=manifest,
        platform_key="linux-x86_64",
    )
    assert missing_path is None
    assert "missing" in missing_reason
    assert str(missing_bin) in missing_reason

    # (e) A Desktop runtime's own fx wins over the cache; without one, the hint names
    # this interpreter, since a Desktop person has no `python` of their own.
    runtime = tmp_path / "gact-runtime"
    (runtime / "bin").mkdir(parents=True)
    (runtime / "bin" / "fx").write_bytes(b"signed-copy")
    assert resolve_fx_binary(
        env={},
        cache_root=cache_root,
        manifest=manifest,
        platform_key="linux-x86_64",
        runtime_root=runtime,
    ) == (runtime / "bin" / "fx", "bundled:0.0.18")
    monkeypatch.setattr("clio_agent.gact.acp.fx_packaging.shutil.which", lambda _name: None)
    none_path, none_reason = resolve_fx_binary(
        env={},
        cache_root=tmp_path / "empty",
        manifest=manifest,
        platform_key="linux-x86_64",
        runtime_root=tmp_path / "no-runtime",
    )
    assert none_path is None
    assert f"{sys.executable} -m clio_agent.gact.acp" in none_reason


def test_fx_install_if_missing_keeps_a_verified_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from clio_agent.gact.acp import fx_packaging

    binary_bytes = b"#!/bin/sh\necho fake-fx\n"
    asset = FxReleaseAsset(
        platform_key="linux-x86_64",
        version="0.0.18",
        url="https://example.invalid/fx.tar.gz",
        sha256="0" * 64,
        binary_sha256=hashlib.sha256(binary_bytes).hexdigest(),
    )
    monkeypatch.setattr(fx_packaging, "FX_RELEASE_MANIFEST", {"linux-x86_64": asset})
    monkeypatch.setattr(fx_packaging, "detect_platform_key", lambda: "linux-x86_64")
    downloads: list[Path | None] = []

    def fake_install(cache_root: Path | None) -> Path:
        downloads.append(cache_root)
        cached = fx_packaging.fx_cache_dir(cache_root) / "0.0.18" / "linux-x86_64" / "fx"
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(binary_bytes)
        return cached

    monkeypatch.setattr(fx_packaging, "install_verified_fx_binary", fake_install)
    args = ["--if-missing", "--cache-root", str(tmp_path)]

    assert fx_packaging.main(args) == 0
    assert fx_packaging.main(args) == 0
    assert downloads == [tmp_path]
    cached = tmp_path / "fx" / "0.0.18" / "linux-x86_64" / "fx"
    cached.write_bytes(b"tampered")
    assert fx_packaging.main(args) == 0
    assert downloads == [tmp_path, tmp_path]
    assert capsys.readouterr().out.splitlines() == [str(cached)] * 3


def test_a_thread_without_a_task_reports_every_prompt_and_absorbed_steer() -> None:
    """A standalone thread has no task to anchor its intent: every person prompt, and a steer
    a running turn absorbed, reach ``requests``; a later task starts the list again."""
    from clio_agent.gact.acp import task_report

    def said(role: str, text: str = "", **meta: Any) -> SimpleNamespace:
        part = SimpleNamespace(type="text", text=text)
        return SimpleNamespace(role=role, parts=[part] if text else [], metadata=meta)

    steer = {"type": "code.turn.steered", "payload": {"text": "use  ints", "delivery": "absorbed"}}
    rows = [
        said("user", "fix calc", origin="prompt"),
        said("assistant", "ok", code_timeline=[steer]),
    ]
    app = SimpleNamespace(state=SimpleNamespace(messages={"s": rows}))
    assert task_report.thread_requests(app, "s") == ["fix calc", "use ints"]
    rows += [said("user", "task", origin=task_report.TASK_ORIGIN), said("user", "and docs")]
    assert task_report.thread_requests(app, "s") == ["and docs"]
