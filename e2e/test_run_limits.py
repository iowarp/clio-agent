"""Journey: the server keeps a run's limits, whatever happens to the script.

The step count survives a restart of the server; a run whose script is gone is stopped
when its time is up; and a plugin's tool that passes its own limit fails with a typed
result while the run goes on.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import BUSY, REPO, Clio, tool_turn, wait_for

from clio_agent.plugins.manifest import MCP_SCHEMA, PLUGIN_SCHEMA

pytestmark = pytest.mark.e2e


# Two cold boots of a real server on the same store.
@pytest.mark.timeout(900)
def test_steps_are_counted_across_a_restart_and_time_without_a_client(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    clio.model.play(
        [{"when": {"user": "hang"}, "reply": {"text": "Never.", "delay_s": 600}}],
        default={"text": "Here."},
    )
    clio.start()
    with clio.client() as client:
        limited = client.session(max_turns=2, title="Two steps")
        assert limited.run("One.").status == "completed", clio.explain()
        # Only the message says how long: nobody follows this run.
        timed = client.sessions.create(title="Timed", unattended=True).id
        client.messages.post(timed, "Please hang.", fields={"timeout_s": 4})
        reached = wait_for(
            lambda: client.sessions.get(timed).metadata.get("run_limit_reached"), 60, "the limit"
        )
        ended = wait_for(
            lambda: next((m for m in client.messages.list(timed) if m.error_info), None),
            60,
            "the stopped turn",
        )
        wait_for(lambda: client.sessions.get(timed).status not in BUSY, 60, "the run to stop")
        assert (reached["limit"], reached["value"]) == ("timeout_s", 4)
        assert ended.error_info.error == "cancelled"
        assert ended.error_info.details["reason"] == "run_limit_reached"
        # The limit was that run's: the conversation goes on.
        assert client.session(id=timed).run("Hello?").status == "completed", clio.explain()
    clio.stop()
    clio.start()
    with clio.client() as client:
        again = client.session(id=limited.id)
        assert again.run("Two.").status == "completed", clio.explain()
        over = again.run("Three.")
        assert over.status == "failed" and over.error is not None
        assert over.error.code == "run_limit_reached" and over.error.details["limit"] == "max_turns"


def _slow_marketplace(root: Path) -> Path:
    """The suite's small marketplace with a plugin whose tools outlast their limits."""

    market = root / "marketplace"
    shutil.copytree(REPO / "tests" / "fixtures" / "plugin_marketplace", market)
    plugin = market / "plugins" / "slow"
    (plugin / "ai.iowarp.clio" / "tools").mkdir(parents=True)
    servers = {"laggard": {"timeout_s": 60, "tools": {"reindex": {"timeout_s": 2}}}}
    manifest = {
        "$schema": PLUGIN_SCHEMA,
        "name": "slow",
        "version": "1.0.0",
        "extensions": {"ai.iowarp.clio": {"servers": servers}},
    }
    (plugin / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    launch = {
        "type": "stdio",
        "command": Path(sys.executable).name,
        "args": ["${PLUGIN_ROOT}/server.py"],
    }
    (plugin / "mcp.json").write_text(
        json.dumps({"$schema": MCP_SCHEMA, "mcpServers": {"laggard": launch}}), encoding="utf-8"
    )
    (plugin / "server.py").write_text(
        textwrap.dedent(
            '''
            import asyncio

            from fastmcp import FastMCP

            server = FastMCP("laggard")


            @server.tool
            async def reindex() -> str:
                """Rebuild the index."""
                await asyncio.sleep(120)
                return "rebuilt"


            server.run()
            '''
        ),
        encoding="utf-8",
    )
    (plugin / "ai.iowarp.clio" / "tools" / "slow.py").write_text(
        textwrap.dedent(
            '''
            import time

            from clio import tool


            @tool(read_only=True, timeout=1)
            def tickets(state: str) -> str:
                """List the tickets."""
                time.sleep(20 if state == "open" else 0)
                return f"no {state} tickets"
            '''
        ),
        encoding="utf-8",
    )
    (market / "agents" / "slow.py").write_text(
        textwrap.dedent(
            '''
            from clio import Agent


            class Slow(Agent):
                """An agent whose tools are slow."""

                id = "slow"
                version = "1.0.0"
                plugins = Agent.plugins + ["slow"]
            '''
        ),
        encoding="utf-8",
    )
    return market


# Boots a real server on its own marketplace, and starts the plugin's MCP server.
@pytest.mark.timeout(600)
def test_a_tool_that_passes_its_own_limit_fails_and_the_run_goes_on(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    clio = own_clio(
        extra_env={
            "CLIO_DEFAULT_MARKETPLACE": str(_slow_marketplace(tmp_path)),
            # A plugin names a program, not a path: this Python, which has FastMCP.
            "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])),
        }
    )
    calls = {
        "list the closed tickets": ("tickets", {"state": "closed"}),
        "list the open tickets": ("tickets", {"state": "open"}),
        "rebuild the index": ("laggard_reindex", {}),
    }
    clio.model.play(
        [
            rule
            for asked, (tool, arguments) in calls.items()
            for rule in tool_turn(
                asked, tool, arguments, say="Calling.", then="Got: {{tool_result}}"
            )
        ]
    )
    clio.start()
    answers = {}
    with clio.client() as client:
        chat = client.session(agent="slow")
        for asked in calls:
            answers[asked] = chat.run(f"Please {asked}.")
            assert answers[asked].status == "completed", f"{answers[asked].error}{clio.explain()}"
    quick, slow, server = answers.values()
    assert "no closed tickets" in quick.text, clio.explain()
    # The model reads why, and whether it may simply call again.
    assert "tool_timeout" in slow.text and "calling it again is safe" in slow.text, slow.text
    assert "tool_timeout" in server.text and "check before you call" in server.text, (
        f"{server.text}{clio.explain()}"
    )
    assert slow.duration_s < 20 and server.duration_s < 60  # neither was waited out
