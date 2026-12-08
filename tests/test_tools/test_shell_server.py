"""Tests for CLIO's local shell utility tool."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from clio_agent import conf
from clio_agent.tools.execution import tool_workspace_context
from clio_agent.tools.servers.shell_server import (
    POWERSHELL_PREAMBLE,
    ShellEnvFacts,
    _detect_shell_env,
    _resolve_cwd,
    _shell_argv,
    _translate_windows_paths_for_bash,
    build_shell_tool_description,
    shell_server,
)


@pytest.mark.skipif(os.name != "nt", reason="PowerShell backend is Windows-only")
def test_powershell_commands_cross_the_pipe_as_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A BOM-less UTF-8 file read with Get-Content, a literal and a Python child's output
    all come back as UTF-8 without a console (the server's case), not ``â€”`` or ``?``."""

    import shutil
    import subprocess

    if not (shutil.which("pwsh.exe") or shutil.which("powershell.exe")):
        pytest.skip("no PowerShell")
    monkeypatch.setenv("CLIO_WINDOWS_SHELL_BACKEND", "powershell")
    script = tmp_path / "script.py"
    script.write_text("print('em — dash, 21°C')\n", encoding="utf-8")
    command = (
        f"Get-Content '{script}'; Write-Output 'literal — 21°C'; "
        f"& '{sys.executable}' '{script}'; "
        f"'piped — 21°C' | & '{sys.executable}' -c \"import sys; print(sys.stdin.read())\"; "
        "exit 5"
    )
    argv = _shell_argv(command)
    assert argv[-1] == POWERSHELL_PREAMBLE + command
    result = subprocess.run(
        argv,
        capture_output=True,
        env={**os.environ, "PYTHONUTF8": "1"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=60,
    )
    text = result.stdout.decode("utf-8")
    assert result.returncode == 5
    assert text.count("em — dash, 21°C") == 2  # the file's text, then the script's output
    assert "literal — 21°C" in text
    assert "piped — 21°C" in text
    assert "â€" not in text and "\ufffd" not in text


@pytest.mark.skipif(os.name != "nt", reason="PowerShell backend is Windows-only")
def test_powershell_drops_only_the_aliases_current_powershell_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``wget`` (dropped by PowerShell 6) runs the ``wget.cmd`` on PATH, while ``ls`` stays
    ``Get-ChildItem`` even with an ``ls.cmd`` on PATH, as in current PowerShell."""

    import shutil
    import subprocess

    if not (shutil.which("pwsh.exe") or shutil.which("powershell.exe")):
        pytest.skip("no PowerShell")
    monkeypatch.setenv("CLIO_WINDOWS_SHELL_BACKEND", "powershell")
    (tmp_path / "wget.cmd").write_text("@echo native wget %*\r\n", encoding="ascii")
    (tmp_path / "ls.cmd").write_text("@echo native ls\r\n", encoding="ascii")
    command = "wget -sS x; (ls | Where-Object Name -like 'w*').Name"
    result = subprocess.run(
        _shell_argv(command),
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["native", "wget", "-sS", "x", "wget.cmd"]


def test_shell_bash_declares_open_world_destructive_annotations() -> None:
    """#1061: shell_bash declares the most-restrictive open-world destructive annotations,
    which PROJECT to NO catalog read/write tag — effectful/unclassifiable, so it is never
    read-only and never an fs-write the auto-edits mode auto-approves (OS fence owns its
    effects)."""
    from clio_agent.tools.catalog import classification_tags, get_tool_entry
    from clio_agent.tools.gateway import _list_tools_sync, _tool_annotations

    listed = {t.name: t for t in _list_tools_sync(shell_server)}
    annotations = _tool_annotations(listed["bash"])
    assert annotations is not None
    assert annotations["readOnlyHint"] is False
    assert annotations["destructiveHint"] is True
    assert annotations["openWorldHint"] is True
    # open-world effectful -> NEITHER read nor write.
    assert classification_tags(annotations) == frozenset()
    entry = get_tool_entry("shell_bash")
    assert entry is not None
    assert "read" not in entry.tags
    assert "write" not in entry.tags


def test_shell_description_windows_warns_off_wsl():
    """On Windows the tool description pins PowerShell and no-WSL (#898)."""
    facts = ShellEnvFacts(
        is_windows=True,
        system_label="Windows",
        shell_label="PowerShell 5.1",
        posix_text_tools=False,
    )
    text = build_shell_tool_description(facts)
    assert "Windows" in text
    assert "PowerShell 5.1" in text
    assert "-NoProfile -NonInteractive -Command" in text
    assert "WSL may not exist here" in text
    assert "wsl" in text.lower()
    assert "are not available" in text  # POSIX text tools absent


def test_shell_description_posix_has_no_wsl():
    """On POSIX the description carries no WSL warning (#898)."""
    facts = ShellEnvFacts(
        is_windows=False,
        system_label="Linux",
        shell_label="bash 5.2",
        posix_text_tools=True,
    )
    text = build_shell_tool_description(facts)
    assert "Linux" in text
    assert "wsl" not in text.lower()
    assert "POSIX conventions" in text
    assert "are available" in text  # POSIX text tools present


def test_shell_argument_rules_live_on_their_arguments():
    """The cwd, timeout and access rules are said once, on the arguments they govern."""
    from clio_agent.tools.gateway import _list_tools_sync

    listed = next(tool for tool in _list_tools_sync(shell_server) if tool.name == "bash")
    props = listed.input_schema["properties"]
    assert "or an approved downloaded source directory" in props["cwd"]["description"]
    assert "0 means no per-command deadline" in props["timeout_s"]["description"]
    access = props["access_paths"]["description"]
    # The parameter contract only: how to recover from a blocked write is said by the
    # blocked call's own result (its ``boundary``, #1905), not here.
    assert "for a move, both source and destination" in access and "approve" in access
    assert "derivatives" not in access
    description = listed.description or ""
    assert "CLIO_ALLOWED_ROOTS" not in description and "access_paths" not in description


def test_detect_shell_env_platform_is_monkeypatchable(monkeypatch):
    """Platform detection reads os.name so tests pin the Windows/POSIX branch (#898).

    The shell module uses the shared ``os``/``shutil`` module objects, so patching
    them here forces the detection branch without running on that OS. Detection
    spawns no subprocess (#898), so no version-probe stub is needed.
    """
    import shutil

    monkeypatch.setattr(shutil, "which", lambda _tool: None)
    monkeypatch.setattr(os, "name", "nt")
    win = _detect_shell_env()
    assert win.is_windows is True
    assert win.posix_text_tools is False

    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(shutil, "which", lambda _tool: "/usr/bin/" + _tool)
    posix = _detect_shell_env()
    assert posix.is_windows is False
    assert posix.posix_text_tools is True


def _parse_result(result: object) -> dict:
    data = getattr(result, "data", result)
    if isinstance(data, dict):
        return data
    if isinstance(data, str):
        return json.loads(data)
    raise AssertionError(f"unexpected result type: {type(data)!r}")


@pytest.mark.asyncio
async def test_shell_bash_runs_simple_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The shell tool should execute a bounded command and return output."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    caplog.set_level(logging.INFO, logger="clio_agent.tools.servers.shell_server")
    conf.reload()
    if os.name == "nt":
        command = f"& '{sys.executable}' -c \"import os; print('CLIO_SHELL_OK'); print(os.environ.get('PYTHONUTF8'))\""
    else:
        command = f"'{sys.executable}' -c \"import os; print('CLIO_SHELL_OK'); print(os.environ.get('PYTHONUTF8'))\""

    try:
        async with Client(shell_server) as client:
            result = await client.call_tool(
                "bash",
                {"command": command, "cwd": str(tmp_path), "timeout_s": 5},
            )
    finally:
        conf.reload()

    data = _parse_result(result)
    assert data["exit_code"] == 0
    assert data["timed_out"] is False
    assert data["stdout"].strip().splitlines() == ["CLIO_SHELL_OK", "1"]
    assert data["stderr"] == ""
    stages = [record for record in caplog.records if record.msg.startswith("shell_phase ")]
    phases: list[tuple[object, ...]] = []
    for record in stages:
        assert isinstance(record.args, tuple)
        phases.append(record.args)
    assert [row[1] for row in phases] == [
        "environment",
        "confinement",
        "process_start",
        "child_lifetime",
        "output_drain",
    ]
    assert len({row[0] for row in phases}) == 1
    assert all(
        row[2] == "completed" and isinstance(row[3], (int, float)) and row[3] >= 0 for row in phases
    )
    assert all(command not in record.getMessage() for record in stages)


@pytest.mark.asyncio
async def test_shell_bash_drops_clio_own_core_pool_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model's shell must not inherit the server's clio-core indexer binding.

    A clio-core program run there against another runtime would route to CLIO's
    indexer pool, which that runtime lacks, and hang on its first call.
    """

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    monkeypatch.setenv("CLIO_CTE_POOL", "564.0")
    monkeypatch.setenv("CLIO_CTE_POOL_BOUND_BY", "clio-agent")
    conf.reload()
    probe = "import os; print(os.environ.get('CLIO_CTE_POOL', '-'), os.environ.get('CLIO_CTE_POOL_BOUND_BY', '-'))"
    prefix = "& " if os.name == "nt" else ""
    command = f"{prefix}'{sys.executable}' -c \"{probe}\""
    try:
        async with Client(shell_server) as client:
            result = await client.call_tool(
                "bash", {"command": command, "cwd": str(tmp_path), "timeout_s": 5}
            )
    finally:
        conf.reload()

    data = _parse_result(result)
    assert data["exit_code"] == 0
    assert data["stdout"].strip() == "- -"


@pytest.mark.asyncio
async def test_shell_bash_pins_default_cwd_to_active_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C3: a managed backend process can outlive its boot-time cwd and serve a
    session bound to a different workspace (e.g. desktop's launcher-inherited
    cwd vs. the active session's workspace root). When the model omits an
    explicit ``cwd``, the shell tool must run in the ACTIVE SESSION'S workspace
    root, never wherever the OS process happened to boot — the desktop bug
    that put ~10 ``sensor_readings_*.md`` files in the install directory
    instead of the workspace."""

    workspace_root = tmp_path / "workspace"
    boot_time_cwd = tmp_path / "install-dir"
    workspace_root.mkdir()
    boot_time_cwd.mkdir()
    monkeypatch.chdir(boot_time_cwd)

    if os.name == "nt":
        command = f"& '{sys.executable}' -c \"import os; print(os.getcwd())\""
    else:
        command = f"'{sys.executable}' -c \"import os; print(os.getcwd())\""

    with tool_workspace_context(str(workspace_root)):
        async with Client(shell_server) as client:
            result = await client.call_tool(
                "bash",
                {"command": command, "timeout_s": 5},
            )

    data = _parse_result(result)
    assert data["exit_code"] == 0
    assert Path(data["stdout"].strip()).resolve() == workspace_root.resolve()
    assert Path(data["cwd"]).resolve() == workspace_root.resolve()
    assert Path(data["cwd"]).resolve() != boot_time_cwd.resolve()


@pytest.mark.asyncio
async def test_shell_bash_passes_requested_cwd_to_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fence and process use the same validated cwd, including a subdirectory."""
    from clio_agent.runtime import sandbox

    workspace = tmp_path / "workspace"
    directory = workspace / "nested"
    directory.mkdir(parents=True)
    (directory / "input.txt").write_text("requested-directory", encoding="utf8")
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(workspace))
    original = sandbox.wrap_confined
    observed: list[dict[str, Any]] = []

    def capture(*args: Any, **kwargs: Any) -> sandbox.ConfinedSpawn:
        observed.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(sandbox, "wrap_confined", capture)
    if os.name == "nt":
        command = "Get-Content -Raw input.txt"
    else:
        command = "cat input.txt"
    with tool_workspace_context(str(workspace)):
        async with Client(shell_server) as client:
            result = await client.call_tool("bash", {"command": command, "cwd": str(directory)})
    data = _parse_result(result)
    assert data["exit_code"] == 0 and data["stdout"].strip() == "requested-directory"
    assert len(observed) == 1
    assert observed[0]["cwd"] == directory.resolve()
    # Writable through a root that contains it; a folder inside a root is not listed as
    # its own root (Codex would rewrite its access list).
    assert any(directory.resolve().is_relative_to(root) for root in observed[0]["write_roots"])


def test_tool_session_context_resolves_the_real_session_workspace_root(
    tmp_path: Path,
) -> None:
    """C3, production path: the pin proven directly above via a manually-bound
    ``tool_workspace_context`` must be fed by the SAME resolution a live GACT turn
    actually uses — ``clio_agent.gact.runtime.globals._tool_session_context`` —
    which derives the workspace root from a REAL ``app.state.sessions`` /
    ``app.state.workspaces`` lookup, never a directly-set contextvar, before
    binding ``tool_workspace_context``.

    Deliberately does not drive a real ``bash`` call through the full MCP +
    permission-gate stack: ``build_app()``'s default gate denies an unapproved
    ``shell_bash`` call, and working around that turned this into a
    multi-minute, gate-plumbing-heavy integration test for a fact this test
    proves directly and in milliseconds — that the production session/workspace
    lookup feeds ``get_active_tool_workspace_root()`` the right value. Composed
    with ``test_shell_bash_pins_default_cwd_to_active_workspace_root`` above
    (which proves ``_resolve_cwd`` trusts that same accessor), the full chain is
    covered without the gate/subprocess overhead.
    """

    import contextvars

    from clio_agent.gact import context as _ctx
    from clio_agent.gact.app import build_app
    from clio_agent.gact.runtime.globals import _tool_session_context
    from clio_agent.tools.execution import get_active_tool_workspace_root

    workspace_root = tmp_path / "workspace"
    workspace_root.mkdir()

    app = build_app(sessions_path=tmp_path / "s.json")
    workspace = app.state.workspaces.create(name="prod-ws", root_path=str(workspace_root))
    session = app.state.sessions.create(workspace_id=workspace.id, title="prod-path")

    observed: dict[str, str] = {}

    def turn_body() -> None:
        # Bare set, isolated to this Context (matches
        # test_tool_runtime_seam.py's convention) so it cannot leak app/session
        # identity into a later test sharing this process.
        _ctx.set_turn_identity(app=app, session_id=session.id, turn_id="t1", trace_id="tr1")
        with _tool_session_context(session.id):
            observed["root"] = get_active_tool_workspace_root()

    contextvars.copy_context().run(turn_body)

    assert Path(observed["root"]).resolve() == workspace_root.resolve()


@pytest.mark.asyncio
async def test_shell_bash_streams_typed_terminal_chunks_before_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Shell stdout reaches MCP progress before the process exits."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    conf.reload()
    script = tmp_path / "stream_probe.py"
    script.write_text(
        "import time\nprint('FIRST', flush=True)\ntime.sleep(0.5)\nprint('SECOND', flush=True)\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        command = f"& '{sys.executable}' -u '{script}'"
    else:
        command = f"'{sys.executable}' -u '{script}'"
    progress_messages: list[str] = []
    first_chunk = asyncio.Event()

    async def on_progress(
        progress: float,
        total: float | None,
        message: str | None,
    ) -> None:
        del progress, total
        if message is not None:
            progress_messages.append(message)
            first_chunk.set()

    try:
        async with Client(shell_server) as client:
            call = asyncio.create_task(
                client.call_tool(
                    "bash",
                    {"command": command, "cwd": str(tmp_path), "timeout_s": 5},
                    progress_handler=on_progress,
                )
            )
            await asyncio.wait_for(first_chunk.wait(), timeout=2.0)
            assert not call.done(), "first output was buffered until process completion"
            result = await call
    finally:
        conf.reload()

    chunks = [json.loads(message) for message in progress_messages]
    assert all(chunk["type"] == "clio.terminal.chunk" for chunk in chunks)
    assert "FIRST" in "".join(chunk["text"] for chunk in chunks)
    data = _parse_result(result)
    assert data["stdout"] == "FIRST\nSECOND\n"


def test_resolve_cwd_falls_back_to_process_cwd_with_a_typed_reason_when_unbound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No silent fallback: with no active workspace root bound (the app-less CLI
    grounding path legitimately has none), _resolve_cwd still falls back to the
    OS process's own cwd, but the fallback is recorded, not silent."""
    # sys.modules, not `import clio_agent.tools.servers.shell_server as x` or
    # `from clio_agent.tools.servers import shell_server`: the servers package's
    # own __init__.py does `from .shell_server import shell_server` (the FastMCP
    # instance), which clobbers the `shell_server` SUBMODULE attribute on the
    # `clio_agent.tools.servers` package object with that instance — any
    # attribute-access import path resolves to the instance, not the module.
    shell_server_mod = sys.modules["clio_agent.tools.servers.shell_server"]
    monkeypatch.chdir(tmp_path)
    events: list[tuple[str, str, tuple[object, ...]]] = []
    orig_event = shell_server_mod.trace.event

    def _spy(tag: str, fmt: str, *args: object) -> None:
        events.append((tag, fmt, args))
        orig_event(tag, fmt, *args)

    monkeypatch.setattr(shell_server_mod.trace, "event", _spy)

    resolved = _resolve_cwd(None)

    assert resolved == tmp_path.resolve()
    assert any("reason=no_active_workspace_root" in fmt for _tag, fmt, _args in events), events


@pytest.mark.asyncio
async def test_shell_bash_rejects_a_cwd_a_read_rule_blocks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shell starts wherever the read rules let it read; a blocked cwd is refused typed.

    Outside the permitted folders is not refused here (writes stay fenced to them); a
    Block read rule is, as by the file tools, before the command runs.
    """

    from clio_agent.runtime import read_rules
    from tests._config_layer import set_config

    allowed = tmp_path / "allowed"
    blocked = tmp_path / "blocked"
    allowed.mkdir()
    blocked.mkdir()
    set_config("tools.file_policy.allowed_roots", [str(allowed)])
    rules = tmp_path / "read-rules-permission-policies.json"
    rules.write_text(
        json.dumps(
            {
                "policies": [
                    {
                        "kind": read_rules.KIND_FS_READ,
                        "path_pattern": str(blocked),
                        "action": "deny",
                        "metadata": {"reason": "test block"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(rules))

    async with Client(shell_server) as client:
        result = await client.call_tool(
            "bash",
            {"command": "echo should-not-run", "cwd": str(blocked)},
        )

    data = _parse_result(result)
    assert data["error"]["type"] == "file_policy"
    assert data["error"]["code"] == read_rules.REASON_READ_BLOCKED
    assert "should-not-run" not in json.dumps(data)


def test_translate_windows_paths_for_bash() -> None:
    """WSL bash receives mounted paths when a model emits Windows paths."""

    command = r'head -5 "D:\Libraries\Documents\projects\data.csv" > D:\tmp\out.csv'

    translated = _translate_windows_paths_for_bash(command)

    assert (
        translated == 'head -5 "/mnt/d/Libraries/Documents/projects/data.csv" > /mnt/d/tmp/out.csv'
    )


def _spawn_tree_command(pid_file: Path, parent_sleep_s: int) -> str:
    """A command whose shell starts a grandchild python that records its pid and sleeps."""

    workdir = pid_file.parent
    child = workdir / "tree_child.py"
    child.write_text(
        "import os, sys, time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\ntime.sleep(120)\n",
        encoding="utf-8",
    )
    parent = workdir / "tree_parent.py"
    parent.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2]])\n"
        f"time.sleep({parent_sleep_s})\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        return f"& '{sys.executable}' '{parent}' '{child}' '{pid_file}'"
    return f"'{sys.executable}' '{parent}' '{child}' '{pid_file}'"


def _wait_for_pid(pid_file: Path, timeout_s: float = 20.0) -> int:
    import time

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pid_file.exists() and pid_file.read_text().strip():
            return int(pid_file.read_text())
        time.sleep(0.1)
    raise AssertionError("grandchild never recorded its pid")


def _pid_gone(pid: int, timeout_s: float = 10.0) -> bool:
    import time

    import psutil

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return True
        except psutil.NoSuchProcess:
            return True
        time.sleep(0.1)
    return False


def _shell_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    conf.reload()


def _sleep_command(seconds: float) -> str:
    code = f"import time; time.sleep({seconds}); print('DONE')"
    if os.name == "nt":
        return f"& '{sys.executable}' -c \"{code}\""
    return f"'{sys.executable}' -c \"{code}\""


@pytest.mark.asyncio
async def test_shell_bash_has_no_timeout_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command with no timeout_s runs to completion; the old 5s default killed it."""

    _shell_env(tmp_path, monkeypatch)
    try:
        async with Client(shell_server) as client:
            result = await client.call_tool(
                "bash", {"command": _sleep_command(6.5), "cwd": str(tmp_path)}
            )
    finally:
        conf.reload()
    data = _parse_result(result)
    assert data["timed_out"] is False
    assert data["exit_code"] == 0
    assert data["stdout"].strip() == "DONE"


@pytest.mark.asyncio
async def test_shell_bash_explicit_timeout_kills_the_whole_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model-requested timeout is honored and reaps grandchildren, not just the shell."""

    _shell_env(tmp_path, monkeypatch)
    pid_file = tmp_path / "grandchild.pid"
    try:
        async with Client(shell_server) as client:
            result = await client.call_tool(
                "bash",
                {
                    "command": _spawn_tree_command(pid_file, parent_sleep_s=120),
                    "cwd": str(tmp_path),
                    "timeout_s": 8,
                },
            )
    finally:
        conf.reload()
    data = _parse_result(result)
    assert data["timed_out"] is True
    assert _pid_gone(_wait_for_pid(pid_file))


@pytest.mark.asyncio
async def test_shell_bash_cancellation_kills_the_whole_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no timeout, a cancelled turn must still stop the command and its children."""

    _shell_env(tmp_path, monkeypatch)
    pid_file = tmp_path / "grandchild.pid"
    try:
        async with Client(shell_server) as client:
            call = asyncio.create_task(
                client.call_tool(
                    "bash",
                    {
                        "command": _spawn_tree_command(pid_file, parent_sleep_s=120),
                        "cwd": str(tmp_path),
                    },
                )
            )
            grandchild = await asyncio.to_thread(_wait_for_pid, pid_file)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            assert await asyncio.to_thread(_pid_gone, grandchild)
    finally:
        conf.reload()


@pytest.mark.asyncio
async def test_shell_bash_rejects_negative_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell_env(tmp_path, monkeypatch)
    try:
        async with Client(shell_server) as client:
            result = await client.call_tool(
                "bash",
                {"command": _sleep_command(0), "cwd": str(tmp_path), "timeout_s": -1},
            )
    finally:
        conf.reload()
    data = _parse_result(result)
    assert data["error"]["code"] == "invalid_timeout"


@pytest.mark.asyncio
async def test_shell_bash_operator_ceiling_bounds_unspecified_and_larger_timeouts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An operator ceiling caps a call without timeout_s and refuses a larger request."""

    import importlib

    module = importlib.import_module("clio_agent.tools.servers.shell_server")
    monkeypatch.setattr(module, "_MAX_TIMEOUT_S", 3.0)
    _shell_env(tmp_path, monkeypatch)
    try:
        async with Client(shell_server) as client:
            capped = _parse_result(
                await client.call_tool(
                    "bash", {"command": _sleep_command(30), "cwd": str(tmp_path)}
                )
            )
            refused = _parse_result(
                await client.call_tool(
                    "bash",
                    {"command": _sleep_command(0), "cwd": str(tmp_path), "timeout_s": 10},
                )
            )
    finally:
        conf.reload()
    assert capped["timed_out"] is True
    assert capped["timeout_s"] == 3.0
    assert refused["error"]["code"] == "invalid_timeout"


@pytest.mark.asyncio
async def test_shell_bash_releases_its_egress_channel_when_the_command_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each command's per-child egress channel closes with the command, not with the server.

    Live, every command left a listener and an accept thread behind until the channel cap.
    """
    from dataclasses import replace

    from clio_agent.runtime import net_chokepoint, sandbox

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(workspace))
    original = sandbox.wrap_confined
    minted: list[str] = []

    def with_channel(*args: Any, **kwargs: Any) -> sandbox.ConfinedSpawn:
        confined = original(*args, **kwargs)
        child = f"child-{len(minted)}"
        minted.append(child)
        details = {**confined.result.details, "net_child_id": child}
        return replace(confined, result=replace(confined.result, details=details))

    closed: list[str] = []
    monkeypatch.setattr(sandbox, "wrap_confined", with_channel)
    monkeypatch.setattr(net_chokepoint, "close_child_channel", closed.append)
    with tool_workspace_context(str(workspace)):
        async with Client(shell_server) as client:
            await client.call_tool("bash", {"command": "echo one"})
            await client.call_tool("bash", {"command": "exit 3"})
    assert closed == minted == ["child-0", "child-1"]


def test_shell_confinement_does_not_hold_the_app_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow fence composition (a cold PowerShell policy query) leaves the loop that every
    other call's timers and exit callbacks share running."""

    import time

    from clio_agent.tools.servers import shell_confinement

    def blocking_confine(*_args: Any, **_kwargs: Any) -> str:
        time.sleep(0.3)
        return "spawn"

    monkeypatch.setattr(shell_confinement, "confine", blocking_confine)

    async def scenario() -> tuple[Any, int]:
        ticks = 0

        async def tick() -> None:
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        ticker = asyncio.create_task(tick())
        spawn = await shell_confinement.confine_off_loop(["x"], Path("."), outside_sandbox=False)
        ticker.cancel()
        return spawn, ticks

    spawn, ticks = asyncio.run(scenario())
    assert spawn == "spawn"
    assert ticks >= 5


def test_cancelled_shell_call_releases_the_spawn_its_confinement_composed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The call goes away while the worker thread composes its fence: the spawn (and its
    egress channel) is released when the thread finishes, not leaked."""

    import threading

    from clio_agent.tools.servers import shell_confinement

    started, proceed, released = threading.Event(), threading.Event(), threading.Event()

    class Spawn:
        def release(self) -> None:
            released.set()

    def slow_confine(*_args: Any, **_kwargs: Any) -> Spawn:
        started.set()
        proceed.wait(5)
        return Spawn()

    monkeypatch.setattr(shell_confinement, "confine", slow_confine)

    async def scenario() -> None:
        call = asyncio.create_task(
            shell_confinement.confine_off_loop(["x"], Path("."), outside_sandbox=False)
        )
        await asyncio.to_thread(started.wait, 5)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert not released.is_set()
        proceed.set()
        await asyncio.to_thread(released.wait, 5)

    asyncio.run(scenario())
    assert released.is_set()
