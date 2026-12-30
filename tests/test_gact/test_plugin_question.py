"""The question about trusting a plugin: its payload, who is asked, and what an answer does.

gact-tui decodes ``tests/fixtures/plugin_card/question_*.json`` too: the golden payloads of the
card a person answers in the conversation.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact import plugin_questions
from clio_agent.gact.app import build_app
from clio_agent.gact.authored_trust import find_record, permit_child_plugins, permit_plugin
from clio_agent.gact.trust_question import PluginQuestion
from tests.test_plugins.helpers import write

FIXTURES = Path(__file__).parents[1] / "fixtures"
QUESTIONS = ("new_tab", "new_viewer", "change", "project", "marketplace_flow")
BENCH = """
    from clio import Plugin, tool


    @tool
    def weigh(sample: str) -> str:
        "Weighs a sample."
        return sample


    class Bench(Plugin):
        "Weighs."

        instructions = "{says}"
        tools = [weigh]
"""


@pytest.mark.parametrize("name", QUESTIONS)
def test_a_golden_question_decodes_and_encodes_to_itself(name: str) -> None:
    path = FIXTURES / "plugin_card" / f"question_{name}.json"
    golden = json.loads(path.read_text(encoding="utf-8"))
    assert PluginQuestion.model_validate(golden).encode() == golden


class Lab:
    """A conversation in a project with a plugin file, and the person who is asked."""

    def __init__(self, tmp_path: Path) -> None:
        self.app = build_app(sessions_path=tmp_path / "sessions.json")
        self.app.state.peer_address_getter = lambda _scope: "127.0.0.1"
        self.app.state.peer_user_check = lambda _scope: True
        self.http = TestClient(self.app, base_url="http://127.0.0.1:17800")
        self.file = tmp_path / "work" / ".clio-agent" / "shared" / "plugins" / "bench.py"
        write(self.file, BENCH.format(says="Weigh twice."))
        body = {"name": "work", "root_path": str(tmp_path / "work"), "metadata": {}}
        workspace = self.http.post("/v1/workspaces", json=body).json()["id"]
        self.sid = self.app.state.sessions.create(workspace_id=workspace).id
        plugin_questions.notice(self.app, str(tmp_path / "work"))
        self.asked: list[dict[str, Any]] = []

    def record(self) -> Any:
        return find_record(self.app, "bench", self.sid)

    def answering(self, **answer: Any) -> threading.Thread:
        def person() -> None:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                rows = self.http.get("/v1/permissions?status=pending").json()["permissions"]
                if rows:
                    self.asked.append(rows[0])
                    self.http.post(f"/v1/permissions/{rows[0]['id']}", json=answer)
                    return
                time.sleep(0.05)

        thread = threading.Thread(target=person, daemon=True)
        thread.start()
        return thread

    def permit(self) -> dict[str, Any]:
        return asyncio.run(
            permit_plugin(
                self.app, self.sid, self.record(), tool="offer_plugin", call={}, where="here"
            )
        )


@pytest.fixture()
def lab(tmp_path: Path) -> Iterator[Lab]:
    yield Lab(tmp_path)


def test_a_projects_file_is_asked_about_and_a_no_is_not_asked_again(lab: Lab) -> None:
    lab.answering(action="deny", answer="not on this bench")
    refused = asyncio.run(permit_child_plugins(lab.app, lab.sid, {"add": ["bench"]}))
    assert refused is not None
    assert (refused["reason"], refused["state"]) == ("plugin_not_trusted", "declined")
    assert refused["comment"] == "not on this bench"
    shown = PluginQuestion.model_validate(
        {key: it for key, it in lab.asked[0]["tool_call"]["input"].items() if key != "plugins"}
    )
    assert shown.place == "project" and shown.card is not None
    assert "project" in {line.kind for line in shown.card.lines}

    # The same files are not asked about again; other ones are, and a yes has them run.
    assert lab.permit()["state"] == "declined" and len(lab.asked) == 1
    write(lab.file, BENCH.format(says="Weigh three times."))
    plugin_questions.notice(lab.app, str(lab.file.parents[3]))
    lab.answering(action="allow").join(0)
    assert lab.permit()["state"] == "accepted" and len(lab.asked) == 2
    assert lab.permit() == {"trusted": True, "plugin": "bench", "asked": False}


def test_a_policy_forbids_a_projects_file_without_a_question(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = lab.record()
    monkeypatch.setenv("CLIO_PROJECT_PLUGINS", "false")
    refused = asyncio.run(
        permit_plugin(lab.app, lab.sid, record, tool="offer_plugin", call={}, where="here")
    )
    assert (refused["reason"], refused["state"]) == ("plugin_place_off", "refused")
    assert not lab.app.state.permissions
