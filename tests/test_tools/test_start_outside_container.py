"""Where a server starts, once it showed that its Windows container is not for it."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from clio_agent.runtime import sandbox, windows_container_findings, windows_containers
from clio_agent.tools import mcp_config, mcp_confine, mcp_prepare
from clio_agent.tools.mcp_runtime import enter_connection, make_mcp_client
from clio_agent.tools.mcp_stderr import attach_mcp_stderr_sink
from clio_agent.tools.server_exit import server_exited
from clio_agent.tools.spawn_diet_transport import RootedStdioTransport, stdio_transport

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "environment_server.py"
REFUSED = "ERR_CLIO_CONTAINER_PIPES: fork"
#: A server that works until its tool is called.
DURING_A_CALL = f"""
import runpy, sys, threading
class In:
    def __iter__(self):
        for line in sys.__stdin__:
            if "tools/call" in line:
                sys.exit("{REFUSED}")
            yield line
sys.stdin = In()
runpy.run_path({str(SERVER)!r}, run_name="__main__")
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["start", "call"])
async def test_a_server_that_leaves_its_container_starts_outside_it(
    when: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that cannot start is started again at once; no one sees that it failed."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(windows_container_findings, "_KNOWN", {})
    contained = tmp_path / "contained.py"
    starts = f"import sys; sys.exit('{REFUSED}')"
    contained.write_text(starts if when == "start" else DURING_A_CALL, encoding="utf-8")
    spec = mcp_config.spec_from_declaration(
        "env", {"command": sys.executable, "args": [str(SERVER)]}
    )
    line = (sys.executable, str(contained))
    transport = stdio_transport(spec, None, False, contained=line)(
        command=sys.executable, args=[str(contained)], env={}, cwd=str(tmp_path)
    )
    attach_mcp_stderr_sink(transport, "env")
    client = make_mcp_client(transport)
    await enter_connection(client)
    try:
        if when == "call":
            with pytest.raises(Exception, match="Connection closed"):
                await client.call_tool("environment", {"names": []})
            assert server_exited(client)
            # The same transport is used again by whoever calls next, without closing it first.
            async with make_mcp_client(transport) as another:
                assert await another.call_tool("environment", {"names": []})
        else:
            assert await client.call_tool("environment", {"names": []})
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
