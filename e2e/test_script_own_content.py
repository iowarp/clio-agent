"""Journey: a script gives its agent instructions, a skill, an MCP server and a subagent.

``examples/sdk/own_content.py`` defines them beside the script. A real server receives them,
starts the MCP server, and the scripted model loads the skill and calls the server's tool.
The model is told what to call, so this shows the mechanism, not the agent's judgement.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio, part_text, tool_parts, tool_turn, wait_for

from clio import LMStudio, Subagent
from clio.deploy import Remote, shared_client
from clio.marketplace import Marketplace
from clio.marketplace.default import StandardAgent
from clio.mcp_server import McpServer
from clio_agent.plugins.manifest import PLUGIN_SCHEMA

EXAMPLES = REPO / "examples" / "sdk"
sys.path.insert(0, str(EXAMPLES))

import own_content  # noqa: E402  # pyright: ignore[reportMissingImports]

pytestmark = pytest.mark.e2e


@pytest.fixture
def target(clio: Clio) -> Iterator[Remote]:
    on = Remote(clio.url, token=clio.token)
    yield on
    shared_client(on).close()


def call(name: str, arguments: dict[str, Any], say: str) -> dict[str, Any]:
    return {"text": say, "calls": [{"name": name, "arguments": arguments}]}


# Boots one real server, and uv downloads the MCP server's packages on its first start.
@pytest.mark.timeout(900)
def test_an_agent_uses_the_skill_and_the_server_its_script_brings(
    clio: Clio, target: Remote, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    folder = own_content.demo_run(tmp_path)
    data = str(folder / "run42.csv")
    report = (
        "# Run 42\n\n## Readings\n\nCount: 10\nMean: 20.116\nStandard deviation: 0.011\n\n"
        "## Outliers\n\nNone\n\n## What it means\n\nThe temperature held.\n"
    )
    ask = {"user": "write up run42"}
    clio.model.play(
        [
            {
                "when": {**ask, "step": 0},
                "reply": call("load_skill", {"skill_id": "lab-report"}, "Reading how we write it."),
            },
            {
                "when": {**ask, "after_tool": "load_skill"},
                "reply": call(
                    "stats_describe", {"path": data, "column_name": "kelvin"}, "Measuring."
                ),
            },
            {
                "when": {**ask, "after_tool": "stats_describe"},
                "reply": call("write_file", {"path": "report.md", "content": report}, "Writing."),
            },
            {"when": {"after_tool": "write_file"}, "reply": {"text": "The report is written."}},
        ]
    )

    with own_content.Reporter(on=target, model=LMStudio(MODEL_ID), workspace=folder) as reporter:
        result = reporter.run("Please write up run42.csv.")

        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert own_content.check(folder), clio.explain()
        assert result.trusted == ["reporter"]

    # What came back from the skill and the server, and which of its tools were offered.
    messages = shared_client(target).messages.list(result.session_id)
    (loaded,) = [row for row in tool_parts(messages, "load_skill") if row.type == "tool_result"]
    assert "keep its headings and their order" in part_text(loaded), clio.explain()
    (measured,) = [row for row in tool_parts(messages, "describe") if row.type == "tool_result"]
    assert '"mean":20.1164' in part_text(measured), clio.explain()
    offered = json.dumps(clio.model.requests())
    assert "stats_histogram" in offered and "stats_delete_column" not in offered

    # What the server recorded: the agent with what the script brought, marked so.
    resolution = clio.get(f"/v1/sessions/{result.session_id}/agent")["resolution"]
    assert "people who ran the instrument" in resolution["prompt"]["text"]
    brought = resolution["plugins"][-1]
    assert (brought["id"], brought["provenance"]["label"]) == ("reporter", "from the script")
    assert {"lab-report"} <= {row["id"] for row in resolution["skills"]}
    assert {"report-checker"} <= {row["id"] for row in resolution["subagents"]}
    rows = clio.get("/v1/plugins")["plugins"]
    assert "script" not in {row["marketplace"] for row in rows}

    banner = capfd.readouterr().err
    assert "instructions, 1 MCP server, 1 skill, 1 subagent from the script" in banner


@pytest.mark.timeout(600)
def test_a_server_that_does_not_start_fails_the_run_before_the_model_is_asked(
    clio: Clio, target: Remote
) -> None:
    class Broken(StandardAgent):
        """An agent whose MCP server cannot start."""

        mcp = [McpServer.stdio("nowhere", command="clio-no-such-program")]

    class Without(StandardAgent):
        """The same agent, which can do without the server."""

        mcp = [McpServer.stdio("nowhere", command="clio-no-such-program", optional=True)]

    clio.model.play([{"when": {"user": "say hello"}, "reply": {"text": "Hello."}}])
    asked = len(clio.model.requests())
    settings: dict[str, Any] = {
        "on": target,
        "model": LMStudio(MODEL_ID),
        "workspace": clio.workspace,
    }
    result = Broken.run("Say hello.", **settings)
    assert result.status == "failed" and result.error is not None, clio.explain()
    assert result.error.details["reason"] == "required_mcp_server_failed"
    assert "clio-no-such-program is not on PATH" in result.error.message
    prompts = [
        row for row in clio.model.requests()[asked:] if "say hello" in json.dumps(row).lower()
    ]
    assert prompts == [], clio.explain()

    assert Without.run("Say hello.", **settings).text.endswith("Hello."), clio.explain()


@pytest.mark.timeout(600)
def test_a_plugin_nobody_trusted_is_used_by_the_run_and_untrusted_after_it(
    clio: Clio, target: Remote, tmp_path: Path
) -> None:
    ours = tmp_path / "our-plugins"
    folder = ours / "plugins" / "checking"
    (folder / "ai.iowarp.clio" / "subagents").mkdir(parents=True)
    (folder / "plugin.json").write_text(
        json.dumps({"$schema": PLUGIN_SCHEMA, "name": "checking", "version": "1.0.0"}),
        encoding="utf-8",
    )
    checker = Subagent("checker", prompt="Check the numbers.", description="Checks numbers.")
    (folder / "ai.iowarp.clio" / "subagents" / "checker.json").write_text(
        json.dumps(checker.describe()), encoding="utf-8"
    )

    class Lab(StandardAgent):
        """An agent with a plugin of the script's own marketplace."""

        plugins = [Marketplace.path(ours).plugin("checking")]

    def trusted() -> bool:
        rows = clio.get("/v1/plugins")["plugins"]
        return next(row["trusted"] for row in rows if row["id"] == "checking")

    clio.model.play(
        [
            {"when": {"user": "say hello"}, "reply": {"text": "Hello."}},
            *tool_turn(
                "check run42",
                "spawn_agent_task",
                {"agent": "checker", "task": "Add them up."},
                say="Asking the checker.",
                then="It is being checked.",
            ),
        ],
        default={"text": "They add up."},
    )
    with Lab(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as lab:
        with lab.session() as chat:
            first = chat.run("Please say hello.")
            assert first.status == "completed", f"{first.error}{clio.explain()}"
            assert first.trusted == ["checking"]
            wait_for(lambda: not trusted(), 60, "the first run's trust to end")

            # The same conversation needs the plugin again: a subagent of it is started.
            second = chat.run("Please check run42.")
            assert second.status == "completed", f"{second.error}{clio.explain()}"
    path = f"/v1/sessions?parent_session_id={second.session_id}&include_all_workspaces=true"
    assert [row["agent"]["id"] for row in clio.get(path)["sessions"]] == ["checker"], clio.explain()
    wait_for(lambda: not trusted(), 60, "the second run's trust to end")


def test_the_website_shows_the_example() -> None:
    source = (EXAMPLES / "own_content.py").read_text(encoding="utf-8")
    page = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "bring-your-own.mdx"
    shown = re.findall(r"```python\n(.*?)```", page.read_text(encoding="utf-8"), re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"
