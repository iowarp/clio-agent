"""``PUT /v1/agents/script`` with ``extends``: an installed agent plus a script's changes."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from clio import Agent
from clio_agent.gact.app import build_app
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StreamingASGITransport, StubAgent, _fresh_arc

SOLO = """
from clio.flow import Flow


class Solo(Flow):
    id = "solo"
    description = "A second flow."

    def forward(self, task):
        return task
"""


@pytest.fixture()
def http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[httpx.Client]:
    custom_marketplace(
        tmp_path,
        monkeypatch,
        plugins={
            "ndp": {},
            "solo-flow": {"files": {"ai.iowarp.clio/flows/solo.py": SOLO}},
        },
    )
    app = build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )
    transport = StreamingASGITransport(app)
    with httpx.Client(transport=transport, base_url="http://testserver", timeout=60) as client:
        # Boot installs the marketplace behind the first chat; these tests read it at once.
        app.state.plugin_service.ready()
        yield client
    transport.close()


def signed(**body: Any) -> dict[str, Any]:
    """The record as a client sends it: ``checksum`` over the canonical JSON of the rest."""

    record = {"id": "triage", "version": "0.0.0", "name": "Triage", "source": "script", **body}
    blob = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return {**record, "checksum": hashlib.sha256(blob.encode("utf-8")).hexdigest()}


def put(http: httpx.Client, body: dict[str, Any]) -> httpx.Response:
    return http.put("/v1/agents/script", json=body)


def listed(http: httpx.Client, ref: str) -> dict[str, Any]:
    rows = http.get("/v1/agents").json()
    rows = rows["agents"] if isinstance(rows, dict) else rows
    return next(row for row in rows if row["ref"] == ref)


def session_agent(http: httpx.Client, ref: str) -> dict[str, Any]:
    created = http.post("/v1/sessions", json={"agent": {"id": ref}, "conversation_mode": "coding"})
    assert created.status_code in (200, 201), created.text
    answer = http.get(f"/v1/sessions/{created.json()['id']}/agent").json()
    return answer.get("resolution", answer)


def error(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["error"]


def test_a_subclass_runs_as_the_installed_parent_plus_its_changes(http: httpx.Client) -> None:
    accepted = put(
        http,
        signed(
            description="Triages bugs.",
            role="a bug triager",
            extends="clio/standard@^1",
            add=["ndp", "solo-flow"],
            remove=["shell"],
            flow={"id": "solo", "options": {}},
            requires={"vision": True},
        ),
    )
    assert accepted.status_code == 200, accepted.text
    row = listed(http, "script/triage")
    left_out = [{"id": "document-runtime", "reason": "cascade", "because": "shell"}]
    assert {**row, "left_out": left_out} == accepted.json()
    assert (row["kind"], row["extends"]) == ("script", "clio/standard@^1")
    assert (row["id"], row["name"], row["description"]) == ("triage", "Triage", "Triages bugs.")

    parent = {plugin["id"] for plugin in session_agent(http, "clio/standard")["plugins"]}
    child = session_agent(http, "script/triage")
    agent = child["agent"]
    assert (agent["ref"], agent["kind"]) == ("script/triage", "script")
    assert (agent["role"], agent["flow"]["id"]) == ("a bug triager", "solo")
    assert child["model"]["requires"]["vision"] is True
    # The parent's set, plus ``add``, minus ``remove`` and what required it.
    gone = {"shell", "document-runtime"}
    assert {row["id"] for row in child["plugins"]} == (parent | {"ndp", "solo-flow"}) - gone
    assert {row["id"]: row["reason"] for row in child["removed"]} == {
        "shell": "removed",
        "document-runtime": "cascade",
    }


def test_what_the_record_leaves_out_is_the_parents(http: httpx.Client) -> None:
    assert put(http, signed(extends="clio/standard", role="a first agent")).status_code == 200
    # A script agent may itself be the parent.
    assert put(http, signed(id="second", extends="script/triage", add=["ndp"])).status_code == 200
    agent = session_agent(http, "script/second")["agent"]
    assert (agent["role"], agent["flow"]["id"]) == ("a first agent", "react")


def test_a_refused_record_leaves_the_earlier_definition(http: httpx.Client) -> None:
    kept = put(http, signed(extends="clio/standard@^1", role="kept"))
    assert kept.status_code == 200
    good = signed(extends="clio/standard@^1")

    assert error(put(http, signed(extends="clio/standard@^1", plugins=["ndp"]))) == (
        422,
        "script_agent_unknown_key",
    )
    assert error(put(http, {**good, "role": "changed after signing"})) == (
        422,
        "script_agent_checksum_mismatch",
    )
    assert error(put(http, signed(extends="standard"))) == (422, "invalid_request")
    assert error(put(http, signed(extends="script/triage"))) == (409, "user_agent_cycle")
    put(http, signed(id="second", extends="script/triage"))
    assert error(put(http, signed(extends="script/second"))) == (409, "user_agent_cycle")
    for body, code in (
        ({"extends": "clio/standard@^1", "add": ["not-installed"]}, "plugin_not_installed"),
        ({"extends": "clio/standard@^2"}, "agent_version_mismatch"),
        ({"extends": "clio/absent"}, "agent_not_installed"),
    ):
        refused = put(http, signed(**body))
        assert error(refused) == (422, "agent_resolution_failed")
        assert refused.json()["error"]["details"]["errors"][0]["code"] == code

    assert listed(http, "script/triage").items() <= kept.json().items()


def test_a_dropped_plugin_stays_out_with_what_requires_it(http: httpx.Client) -> None:
    """One rule for an agent of the script's own and for one below a shipped agent."""

    class Own(Agent):
        """An agent of the script's own."""

        without = ["guide"]

    for body in (Own.wire(), signed(id="own", extends="clio/standard", remove=["guide"])):
        accepted = put(http, body)
        assert accepted.json()["left_out"] == [
            {"id": "builder", "reason": "cascade", "because": "guide"}
        ]
        resolved = session_agent(http, "script/own")
        assert not {"guide", "builder"} & {plugin["id"] for plugin in resolved["plugins"]}
        assert {"builder": "guide"}.items() <= {
            row["id"]: row["because"] for row in resolved["removed"]
        }.items()


def test_two_plugins_of_one_name_are_refused(http: httpx.Client) -> None:
    carried = next(
        row for row in session_agent(http, "clio/standard")["plugins"] if row["id"] == "shell"
    )
    other = "ndp-market/shell"
    refused = put(http, signed(extends="clio/standard", add=[other]))
    assert error(refused) == (422, "agent_resolution_failed")
    (problem,) = refused.json()["error"]["details"]["errors"]
    assert problem["code"] == "plugin_name_taken"
    assert other in problem["message"] and f"{carried['marketplace']}/shell" in problem["message"]
