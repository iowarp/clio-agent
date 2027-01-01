"""A server that cannot start in its Windows container starts beside the agent's commands at once."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from clio_agent.runtime import windows_container_findings, windows_containers
from clio_agent.tools import mcp_config
from clio_agent.tools.mcp_runtime import enter_connection, make_mcp_client
from clio_agent.tools.mcp_stderr import attach_mcp_stderr_sink
from clio_agent.tools.spawn_diet_transport import stdio_transport


@pytest.mark.asyncio
async def test_a_start_that_needs_childs_pipes_is_made_again_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(windows_container_findings, "_KNOWN", {})
    refused = tmp_path / "refused.py"
    refused.write_text("import sys; sys.exit('ERR_CLIO_CONTAINER_PIPES: spawn')", encoding="utf-8")
    server = Path(__file__).resolve().parents[1] / "fixtures" / "environment_server.py"
    spec = mcp_config.spec_from_declaration(
        "env", {"command": sys.executable, "args": [str(server)]}
    )
    line = (sys.executable, str(refused))
    transport = stdio_transport(spec, None, False, contained=line)(
        command=sys.executable, args=[str(refused)], env={}, cwd=str(tmp_path)
    )
    attach_mcp_stderr_sink(transport, "env")
    client = make_mcp_client(transport)
    await enter_connection(client)
    try:
        assert [tool.name for tool in await client.list_tools()] == ["environment"]
    finally:
        await client.close()
    assert windows_containers.known_outside(line)
