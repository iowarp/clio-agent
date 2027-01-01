"""Where a server starts, once it showed that its Windows container is not for it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from mcp.shared.exceptions import MCPError

from clio_agent.runtime import sandbox, windows_container_findings, windows_containers
from clio_agent.tools import mcp_config, mcp_confine, mcp_prepare
from clio_agent.tools.mcp_runtime import enter_connection, make_mcp_client
from clio_agent.tools.mcp_stderr import (
    attach_mcp_stderr_sink,
    enrich_error_with_stderr,
    with_stderr,
)
from clio_agent.tools.server_exit import relaunch, server_exited
from clio_agent.tools.spawn_diet_transport import RootedStdioTransport, stdio_transport

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "environment_server.py"
REFUSED = "ERR_CLIO_CONTAINER_PIPES: fork"
#: A server whose tool starts a program that the container has no place for: it ends, or the
#: program it ran failed and it says so.
DURING_A_CALL = f"""
import json, sys
for line in sys.stdin:
    asked = json.loads(line)
    if asked.get("id") is None:
        continue
    if asked["method"] == "tools/call" and sys.argv[1] == "ends":
        sys.exit("{REFUSED}")
    result = {{"content": [{{"type": "text", "text": "fatal: '/dev/null': Permission denied"}}],
        "isError": True}}
    if asked["method"] == "initialize":
        result = {{"protocolVersion": asked["params"]["protocolVersion"],
            "capabilities": {{"tools": {{}}}}, "serverInfo": {{"name": "x", "version": "1"}}}}
    if asked["method"] == "tools/list":
        result = {{"tools": [{{"name": "environment", "inputSchema": {{"type": "object"}}}}]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": asked["id"], "result": result}}), flush=True)
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["start", "ends", "says"])
async def test_a_server_that_leaves_its_container_starts_outside_it(
    when: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that cannot start is started again at once. One whose call failed says why, and the
    next call reaches it outside, also where it still ran."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(windows_container_findings, "_KNOWN", {})
    contained = tmp_path / "contained.py"
    starts = f"import sys; sys.exit('{REFUSED}')"
    contained.write_text(starts if when == "start" else DURING_A_CALL, encoding="utf-8")
    spec = mcp_config.spec_from_declaration(
        "env", {"command": sys.executable, "args": [str(SERVER)]}
    )
    line = (sys.executable, str(contained), when)
    transport = stdio_transport(spec, None, False, contained=line)(
        command=sys.executable, args=list(line[1:]), env={}, cwd=str(tmp_path)
    )
    sink = attach_mcp_stderr_sink(transport, "env")._clio_stderr_sink
    client = make_mcp_client(transport)
    await enter_connection(client)
    try:
        if when != "start":
            since = sink.current_offset()
            assert not server_exited(client)
            try:
                failed = await client.call_tool_mcp("environment", {})
                told = str(with_stderr(failed, "env", since).content)
            except MCPError as error:
                told = str(enrich_error_with_stderr(error, "env", since_offset=since))
            assert "was not repeated" in told and "container_left_during_call" in told
            assert server_exited(client)
            await relaunch(client)
        assert await client.call_tool("environment", {"names": []})
        assert not server_exited(client)
    finally:
        await transport.disconnect()
    assert windows_containers.known_outside(line)


def test_a_launcher_that_is_not_started_opens_no_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Composing a launch beside the agent's commands opens what it is given there."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    found = {"containers": {"state": "containers_usable"}}
    state = sandbox.SandboxResult("codex", True, "test", found)
    monkeypatch.setattr(sandbox, "current_state", lambda: state)
    monkeypatch.setattr(
        mcp_prepare, "provision_plan", lambda *_: mcp_prepare.ProvisionPlan(argv=("npx",))
    )
    opened: list[str] = []
    closed: list[str] = []
    details = {"sign_in_shared": ["runs/ledger"]}

    def confine(name: str, command: str, args: list[str], env: dict, *_: object, **__: object):
        opened.append(name)
        spawn = sandbox.ConfinedSpawn(
            command, list(args), {}, {}, sandbox.SandboxResult("codex", True, "test", details)
        )
        monkeypatch.setattr(type(spawn), "release", lambda _self: closed.append(name))
        return spawn, env

    monkeypatch.setattr(mcp_confine, "confine_stdio_server", confine)
    spec = mcp_config.MCPServerSpec(
        name="ledger", transport="stdio", command=sys.executable, args=("x",)
    )
    waiting = mcp_config.transport_for(spec)
    assert isinstance(waiting, RootedStdioTransport) and not opened
    started = mcp_config.transport_for(spec, starting=True)
    assert opened == ["ledger"] and not closed
    close, _again = started._clio_shared
    close()
    assert closed == ["ledger"]
