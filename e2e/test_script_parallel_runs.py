"""A script runs two agents in one folder at the same time, and each runs commands."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import MODEL_ID, Clio

from clio import Conversation, LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import Standard, browser


class Tester(Standard):
    """A tester who runs a project's checks."""

    without = [browser]
    conversation = Conversation.coding


class Reviewer(Standard):
    """A reviewer who reads a project's history."""

    without = [browser]
    conversation = Conversation.coding


# Boots one real server, then three rounds of two runs with ten commands each.
@pytest.mark.timeout(600)
def test_two_agents_in_one_folder_run_their_commands_at_once(clio: Clio) -> None:
    commands = [
        {"name": "bash", "arguments": {"command": f"echo line-{n}; sleep 0.1"}} for n in range(5)
    ]
    clio.model.play(
        [
            {"when": {"user": "go", "step": 0}, "reply": {"text": "Running.", "calls": commands}},
            {
                "when": {"after_tool": "bash", "step": 1},
                "reply": {"text": "Again.", "calls": commands},
            },
            {"when": {"after_tool": "bash"}, "reply": {"text": "Done."}},
        ]
    )
    target = Remote(clio.url, token=clio.token)
    settings = {"on": target, "model": LMStudio(MODEL_ID), "workspace": clio.workspace}
    try:
        for _round in range(3):
            with ThreadPoolExecutor(max_workers=2) as pool:
                running = [pool.submit(agent.run, "go", **settings) for agent in (Tester, Reviewer)]
                results = [future.result() for future in running]
            for result in results:
                assert result.status == "completed", f"{result.error}{clio.explain()}"
                said = json.dumps(clio.get(f"/v1/sessions/{result.session_id}/messages"))
                # Every command ran inside the fence, none failed to start in it.
                assert '"exit_code": 1' not in said and "line-4" in said, clio.explain()
    finally:
        shared_client(target).close()
