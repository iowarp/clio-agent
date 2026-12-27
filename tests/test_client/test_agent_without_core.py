"""An agent without ``core`` over HTTP: what it resolves to, and who may leave core out."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from clio import Agent
from clio_agent.gact.app import build_app
from clio_agent.plugins.resolve import Resolution
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StreamingASGITransport, StubAgent, _fresh_arc
from tests.test_client.test_script_agent_extends import listed, put, session_agent, signed

#: ``clio/barebone`` as the marketplace had it for CLIO 0.9.7.
OLD_BAREBONE = """
from clio import Agent


class BareboneAgent(Agent):
    id = "barebone"
    version = "1.0.0"
    name = "Barebone"
    role = "the bare model, answering from the conversation alone"
    plugins = ["core"]
    bare = True
"""


class Alone(Agent):
    """A model on its own."""

    without = ["core", "memory", "guide", "builder"]


class Speechless(Alone):
    role = ""


@pytest.fixture()
def http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[httpx.Client]:
    custom_marketplace(tmp_path, monkeypatch, agents={"barebone.py": OLD_BAREBONE})
    app = build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )
    transport = StreamingASGITransport(app)
    with httpx.Client(transport=transport, base_url="http://testserver", timeout=60) as client:
        # Boot installs the marketplace behind the first chat; these tests read it at once.
        app.state.plugin_service.ready()
        yield client
    transport.close()


def _prompt(resolution: dict[str, Any]) -> str:
    return resolution["prompt"]["text"]


def test_an_agent_without_plugins_is_its_role_and_the_react_loop(http: httpx.Client) -> None:
    for agent in (Alone, Speechless):
        accepted = put(http, agent.wire())
        assert accepted.status_code == 200, accepted.text
    alone = session_agent(http, "script/alone")
    assert alone["plugins"] == alone["tools"] == [] and alone["agent"]["flow"]["id"] == "react"
    assert _prompt(alone) == "You are Alone, a model on its own."
    assert _prompt(session_agent(http, "script/speechless")) == ""

    # The app starts a conversation in science mode; that adds nothing here either.
    body = {"agent": {"id": "script/alone"}, "conversation_mode": "science"}
    created = http.post("/v1/sessions", json=body).json()
    science = http.get(f"/v1/sessions/{created['id']}/agent").json()
    assert science["conversation_mode"] == "science"
    assert science["resolution"]["plugins"] == []


def test_a_script_drops_core_from_an_installed_agent(http: httpx.Client) -> None:
    assert put(http, signed(extends="clio/standard@^1", remove=["core"])).status_code == 200
    parent = {row["id"] for row in session_agent(http, "clio/standard")["plugins"]}
    child = session_agent(http, "script/triage")
    assert {"core", "shell"} <= parent
    carried = {row["id"] for row in child["plugins"]}
    assert "shell" in carried and "core" not in carried
    # A script agent below it inherits that, and may take core again.
    assert put(http, signed(id="second", extends="script/triage", add=["core"])).status_code == 200
    assert "core" in {row["id"] for row in session_agent(http, "script/second")["plugins"]}


def test_a_person_cannot_take_core_out(http: httpx.Client) -> None:
    created = http.post("/v1/sessions", json={"agent": {"id": "clio/standard"}}).json()
    menu = http.patch(f"/v1/sessions/{created['id']}/agent", json={"add": [], "remove": ["core"]})
    saved = http.post(
        "/v1/agents/user",
        json={"id": "mine", "extends": "clio/standard", "add": [], "remove": ["core"]},
    )
    for refused in (menu, saved):
        assert refused.status_code >= 400
        assert "core_not_removable" in refused.text


def test_a_marketplace_that_still_says_bare_keeps_its_agent(http: httpx.Client) -> None:
    assert listed(http, "clio/barebone")["plugins"] == []
    resolution = session_agent(http, "clio/barebone")
    assert resolution["plugins"] == resolution["tools"] == []
    assert _prompt(resolution) == ""


def test_a_conversation_pinned_to_a_bare_agent_keeps_its_model_alone(http: httpx.Client) -> None:
    """Conversations started before the change hold the resolution of that time."""

    pinned = session_agent(http, "clio/standard")
    pinned = {key: value for key, value in pinned.items() if key in Resolution.__dataclass_fields__}
    old = Resolution.from_dict({**pinned, "agent": {**pinned["agent"], "bare": True}})
    assert old.digest == pinned["digest"] and old.agent["id"] == pinned["agent"]["id"]
    assert (old.plugins, old.tools, old.skills, old.prompt_text) == ([], [], [], "")
    assert old.model == pinned["model"]
