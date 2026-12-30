"""A script defines its own peers: an agent at an address, and a program CLIO starts."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for
from test_external_agent import weather

from clio import (
    A2aExternalAgent,
    AcpExternalAgent,
    Allow,
    Attended,
    Deny,
    LMStudio,
    PeerWorkspace,
    Secret,
)
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent
from clio_agent.client import Status
from clio_agent.client.attended import AskedPermission
from clio_agent.client.run_api import AgentNotAvailable
from tests.fixtures.a2a_station import Station as WeatherStation

__all__ = ["weather"]  # a fixture

pytestmark = pytest.mark.e2e

_NOTEBOOK = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "acp_notebook.py"


#: Tries to write in CLIO's own home, says in its folder how that went, and ends.
_ESCAPE = """
import sys
try:
    open(sys.argv[1], "w").close()
    said = "written"
except OSError:
    said = "refused"
open("escape", "w").write(said)
"""


class Notebook(AcpExternalAgent):
    """Publishes a notebook from the workspace."""

    command = sys.executable
    args = ("-I", "-B", str(_NOTEBOOK))
    workspace_mode = PeerWorkspace.cwd


def _station(at: WeatherStation) -> type[A2aExternalAgent]:
    """What a script writes for the fake agent, with the token in its own environment."""

    os.environ["STATION_CARD"] = f"{at.url}/.well-known/agent-card.json"

    class Station(A2aExternalAgent):  # its card says what it does
        card = os.environ["STATION_CARD"]
        auth = Secret(at.token)
        required_skills = ("forecast",)

    return Station


def _nowhere(clio: Clio, token: str) -> None:
    """No file under the server's home holds ``token``: no record, log or definition."""

    needle = token.encode()
    held = []
    for path in clio.home.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            found = needle in path.read_bytes()
        except PermissionError:
            # Windows refuses to read a lock file another process holds. A lock holds
            # nothing a person wrote, and any other unreadable file is a failure.
            assert path.suffix == ".lock", path
            continue
        if found:
            held.append(path)
    assert not held


@pytest.mark.timeout(420)
def test_a_scripts_a2a_peer_runs_and_is_delegated_to_with_its_token(
    own_clio: Callable[..., Clio], weather: WeatherStation
) -> None:
    clio = own_clio()
    clio.start()
    clio.model.play(
        tool_turn(
            "Oslo",
            "spawn_agent_task",
            {"agent": "station", "task": "Oslo forecast"},
            say="Asking the station.",
            then="Asked.",
        )
    )
    Station = _station(weather)  # noqa: N806 - a class

    class Desk(StandardAgent):
        """A desk that may ask the station."""

        peers = [Station]

    target = Remote(clio.url, token=clio.token)
    client = shared_client(target)
    here: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    try:
        with Station(**here).session() as chat:
            result = chat.run("Oslo forecast", timeout=60)
            assert result.completed and weather.forecast in result.text, result.error
            question = chat.stream("Get a forecast", timeout=60).finish()
            assert question.status == Status.input_required
            assert client.peers.cancel(chat.id).cancelled and len(weather.cancelled) == 1
            assert [row.id for row in client.peers.sessions(Station)] == [chat.id]
            session = client._request("GET", f"/v1/sessions/{chat.id}").json()
            targets = client._request("GET", f"/v1/sessions/{chat.id}/summon-targets").json()
            assert not targets["subagents"]  # the peer answers here, and starts none of them
            assert {row["reason"] for row in targets["unavailable"]} == {"conversation_with_peer"}
        assert weather.token not in json.dumps(session)
        assert client.peers.get(Station).agent == "script/station"
        assert client.peers.availability(Station)
        assert client.peers.check(Station).name == "Weather station"

        with Desk(model=LMStudio(MODEL_ID), **here) as desk:
            run = desk.run("What is the weather in Oslo?", timeout=120)
            assert run.completed, f"{run.error}{clio.explain()}"
            named = clio.get(f"/v1/sessions/{run.session_id}/summon-targets")["subagents"]
            (listed,) = [row for row in named if row["id"] == "station"]
            assert "forecast for a city" in listed["description"]  # its card, read for the run
            (task,) = clio.get(f"/v1/sessions/{run.session_id}/agent-tasks")["tasks"]
            done = wait_for(
                lambda: (
                    row
                    if (row := clio.get(f"/v1/agent-tasks/{task['task_id']}"))["status"]
                    in {"completed", "failed"}
                    else None
                ),
                60,
                "the station's answer",
            )
            assert done["status"] == "completed", clio.explain()
            answers = client.messages.list(task["child_session_id"])
            assert any(weather.forecast in message.text() for message in answers)

        # The token was in memory alone: the script that continues brings it again.
        clio.stop()
        clio.start()
        wait_for(lambda: "agent_ready" in clio.get("/v1/health")["boot"]["marks"], 90, "the agent")
        with Station(**here).session(id=chat.id) as again:
            result = again.run("Oslo forecast", timeout=60)
            assert result.completed and weather.forecast in result.text, result.error
        assert weather.token not in json.dumps(clio.get("/v1/external-agents"))
        _nowhere(clio, weather.token)
    finally:
        client.close()


@pytest.mark.timeout(420)
def test_a_scripts_program_runs_in_the_fence_and_is_delegated_to(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    clio.start()
    clio.model.play(
        tool_turn(
            "notebook",
            "spawn_agent_task",
            {"agent": "notebook", "task": "Wait"},
            say="Asking the notebook.",
            then="Asked.",
        )
    )

    class Desk(StandardAgent):
        """A desk that may ask the notebook."""

        peers = [Notebook]

    def answer(request: AskedPermission) -> Allow | Deny:
        return Allow() if request.input["tool_call_id"] == "copy" else Deny("Nothing on paper")

    def nothing(question: object) -> Deny:
        return Deny("It asks nothing")

    attended = Attended(question=nothing, permission=answer)
    target = Remote(clio.url, token=clio.token)
    client = shared_client(target)
    here: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    try:
        with Notebook(**here, attended=attended).session() as chat:
            assert client.peers.set(chat.id, "compact", True)["compact"].current_value is True
            result = chat.run("Publish notes", timeout=90)
            assert result.completed and "Copy only: " in result.text, result.error
            assert len(result.refused) == 1
        assert client.peers.get(Notebook).command == sys.executable

        outside = clio.home / "planted"

        class Escape(AcpExternalAgent):
            """Writes where it may not."""

            command = sys.executable
            args = ("-I", "-c", _ESCAPE, str(outside))

        result = Escape.run("Go", timeout=60, **here)
        assert not result.completed and result.error is not None
        assert (Path(clio.workspace) / "escape").read_text() == "refused" and not outside.exists()

        with Desk(model=LMStudio(MODEL_ID), **here) as desk:
            run = desk.run("Ask the notebook to wait.", timeout=120)
            assert run.completed, f"{run.error}{clio.explain()}"
        (task,) = clio.get(f"/v1/sessions/{run.session_id}/agent-tasks")["tasks"]
        marker = Path(clio.workspace) / "waiting"
        wait_for(lambda: marker.exists() and marker.stat().st_size, 60, "the delegated notebook")
        assert client.peers.cancel(task["child_session_id"]).cancelled
        wait_for(
            lambda: (
                clio.get(f"/v1/agent-tasks/{task['task_id']}")["status"]
                in {"completed", "failed", "cancelled"}
            ),
            60,
            "the notebook to stop",
        )
    finally:
        client.close()


@pytest.mark.timeout(300)
def test_an_operator_forbids_peers_that_scripts_define(
    own_clio: Callable[..., Clio], tmp_path: Path, weather: WeatherStation
) -> None:
    policy = tmp_path / "policy.json"
    locked = {"external_agents.allow_script_defined": False}
    policy.write_text(json.dumps({"reason": "Set by IT", "locked": locked}), encoding="utf-8")
    clio = own_clio(extra_env={"CLIO_MANAGED_POLICY_PATH": str(policy)})
    clio.start()
    Station = _station(weather)  # noqa: N806 - a class

    class Desk(StandardAgent):
        """A desk that may ask the station."""

        peers = [Station]

    target = Remote(clio.url, token=clio.token)
    try:
        for agent in (Station, Notebook, Desk):
            with pytest.raises(AgentNotAvailable, match="organization does not allow") as refused:
                agent(on=target, workspace=clio.workspace, banner=False).run("Oslo forecast")
            assert refused.value.reason == "script_peers_not_allowed"
        assert not weather.cards and not weather.messages
    finally:
        shared_client(target).close()
