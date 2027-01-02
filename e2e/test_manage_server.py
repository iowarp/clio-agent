"""Journey: a script sets up a server, and the server keeps what the script asked for.

``examples/sdk/manage_server.py`` runs against a real server. Another client then reads back
the marketplace, the schedule and the rule, a turn meets the rule, and data attached from
the script is downloaded by the server.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent
from clio_agent.client.api.policies import Policies
from clio_agent.client.api.schedules import Schedules
from clio_agent.client.api.sources import Sources
from clio_agent.client.api.tasks import Tasks

pytestmark = pytest.mark.e2e

EXAMPLE = REPO / "examples" / "sdk" / "manage_server.py"
PAGE = REPO / "site" / "src" / "content" / "docs" / "docs" / "python" / "manage-a-server.mdx"


def _marketplace(root: Path) -> Path:
    plugin = root / "plugins" / "survey"
    (plugin / "skills" / "sites").mkdir(parents=True)
    (root / "ai.iowarp.clio").mkdir()
    (root / "ai.iowarp.clio" / "marketplace.json").write_text(
        json.dumps({"name": "lab", "description": "A lab's plugins."}), encoding="utf-8"
    )
    (plugin / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "survey",
                "version": "1.0.0",
                "description": "Field surveys.",
            }
        ),
        encoding="utf-8",
    )
    (plugin / "skills" / "sites" / "SKILL.md").write_text(
        "---\nname: sites\ndescription: How the lab names its survey sites.\n---\nBy river mile.\n",
        encoding="utf-8",
    )
    return root


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_a_script_manages_a_server(clio: Clio, tmp_path: Path) -> None:
    shown = re.findall(r"```python\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.DOTALL)
    source = EXAMPLE.read_text(encoding="utf-8")
    assert shown and all(block in source for block in shown), "the page shows other code"

    lab, folder = _marketplace(tmp_path / "lab-plugins"), tmp_path / "gauges"
    folder.mkdir()
    # The example names no server: its default is CLIO's own port, which is this server.
    env = {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
    }

    def example(*extra: str) -> str:
        done = subprocess.run(  # noqa: S603 - fixed argv
            [sys.executable, str(EXAMPLE), str(lab), "--workspace", str(folder), *extra],
            cwd=clio.root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=300,
            check=False,
        )
        assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{clio.explain()}"
        return done.stdout

    said = example()
    assert "installed lab: survey" in said and "rules: [('deny', 'shell_*')]" in said
    assert re.search(r"next run: \d{4}-.*\(0 7 \* \* 1-5, America/Chicago\)", said)

    with clio.client() as client:
        workspace = next(w for w in client.workspaces.list() if Path(w.root_path) == folder)
        (session,) = client.sessions.list(workspace_id=workspace.id)
        (schedule,) = Schedules(client).list(session.id)
        assert (schedule.timezone, schedule.enabled) == ("America/Chicago", True)
        assert "lab/survey" in {row["ref"] for row in clio.get("/v1/plugins")["plugins"]}
        (rule,) = Policies(client).list(workspace=workspace.id)

        # The rule holds for an agent of that workspace, unattended too.
        clio.model.play(
            tool_turn(
                "how many gauges",
                "shell_bash",
                {"command": "touch counted.txt"},
                say="Counting.",
                then="I may not run commands here.",
            )
        )
        target = Remote(clio.url, token=clio.token)
        agent = StandardAgent(on=target, model=LMStudio(MODEL_ID), workspace=folder)
        result = agent.run("Say how many gauges there are.")
        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert not (folder / "counted.txt").exists(), clio.explain()

        # Data attached from a script is copied by the server, as work of a conversation.
        data = tmp_path / "measured" / "flows"
        data.mkdir(parents=True)
        (data / "daily.csv").write_text("site,flow\nA,1\n", encoding="utf-8")
        (tmp_path / "study").mkdir()
        study = client.workspaces.create("study", root_path=str(tmp_path / "study")).id
        reader = client.sessions.create(title="Reads the flows", workspace_id=study)
        sources = Sources(client)
        attached = sources.add_folder(study, data)
        copying = sources.download(study, attached.id, session_id=reader.id)
        ended = Tasks(client).wait(reader.id, copying.task_handle, timeout=120)
        assert [row.status for row in ended.outcomes] == ["completed"], f"{ended}{clio.explain()}"
        (kept,) = sources.list(study)
        assert kept.local_path and (Path(kept.local_path) / "daily.csv").read_text() == (
            "site,flow\nA,1\n"
        )

        # The person deletes the folder they attached. Commands run as before, and nothing
        # appears where it was.
        shutil.rmtree(data.parent)
        clio.model.play(
            tool_turn(
                "what is there",
                "shell_bash",
                {"command": f"ls '{tmp_path}'"},
                say="Looking.",
                then="There is: {{tool_result}}",
            )
        )
        looked = agent.run("Say what is there.", workspace=tmp_path / "study")
        assert looked.status == "completed", f"{looked.error}{clio.explain()}"
        # The answer repeats the whole listing: the model's journal keeps the start of each text.
        assert "lab-plugins" in looked.text, f"{looked.text}{clio.explain()}"
        assert "measured" not in looked.text and not data.parent.exists(), looked.text
        client.sessions.delete(result.session_id)
        shared_client(target).close()

        example("--undo")
        assert rule.id not in {row.id for row in Policies(client).list()}
        assert Schedules(client).list() == []
        assert not [
            row for row in clio.get("/v1/plugins")["plugins"] if row["marketplace"] == "lab"
        ]
