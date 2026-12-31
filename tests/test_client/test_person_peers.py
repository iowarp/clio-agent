"""The peers a person adds: the routes the app's settings use, and what is kept of them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from clio import AcpExternalAgent, Agent, PeerWorkspace, Secret
from clio_agent.client import ClioClient, InvalidRequestError, NotFoundError
from clio_agent.client.api.peers import PeerSource
from clio_agent.client.errors import ClioAPIError, ConflictError
from clio_agent.gact.app import build_app
from clio_agent.user_config_document import user_config_path
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StubAgent, _fresh_arc
from tests.test_plugins.helpers import plugin, write

TOKEN = "s3cret-station-token"
#: Nothing listens there, so a probe is refused at once.
NOWHERE = "http://127.0.0.1:9"

_PEER = """
from clio import A2aExternalAgent


class Forecast(A2aExternalAgent):
    id = "forecast"
    subagent = "forecast"
    title = "Forecast"
"""


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    forecast = {"files": {"ai.iowarp.clio/peers/forecast.py": _PEER}}
    custom_marketplace(tmp_path, monkeypatch, plugins={"ndp": {}, "forecast": forecast})
    return build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )


def test_a_person_adds_changes_and_removes_a_peer_and_never_reads_its_token(
    client: ClioClient,
) -> None:
    added = client.peers.add(
        "station",
        card=NOWHERE,
        token=Secret(TOKEN),
        required_skills=["forecast"],
        title="Weather station",
        description="Gives a forecast",
    )
    assert (added.source, added.title, added.endpoint) == (
        PeerSource.person,
        "Weather station",
        NOWHERE,
    )
    assert added.removable and added.token_set and added.required_skills == ["forecast"]
    assert set(added.editable) == {"title", "description", "card", "token", "required_skills"}
    program = client.peers.add("publisher", command="no-such-program", args=["acp"])
    assert (program.command, program.args, program.workspace_mode) == (
        "no-such-program",
        ["acp"],
        "cwd",
    )
    assert program.availability.reason == "command_not_found"
    assert {row.id for row in client.peers.list()} == {"forecast", "station", "publisher"}

    # No answer has the token, and neither has the configuration file.
    listed = client._request("GET", "/v1/external-agents").text
    listed += client._request("GET", "/v1/plugins").text
    assert TOKEN not in listed and TOKEN not in user_config_path().read_text(encoding="utf-8")

    renamed = client.peers.change("station", title="Station", card=NOWHERE + "/agent")
    assert renamed.title == "Station" and renamed.token_set
    moved = client.peers.change("publisher", workspace_mode=PeerWorkspace.worktree)
    assert moved.workspace_mode == "worktree"
    with pytest.raises(InvalidRequestError) as elsewhere:
        client.peers.change("station", card="https://elsewhere.example.org")
    assert elsewhere.value.error == "peer_token_needed"
    assert not client.peers.change("station", remove_token=True).token_set

    client.peers.remove("station")
    client.peers.remove("publisher")
    assert [row.id for row in client.peers.list()] == ["forecast"]
    with pytest.raises(NotFoundError):
        client.peers.remove("station")


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"id": "s", "protocol": "smtp"}, 422, "invalid_request"),
        ({"id": "Not An Id", "protocol": "a2a", "card": NOWHERE}, 422, "invalid_request"),
        ({"id": "s", "protocol": "a2a", "card": "ftp://host"}, 422, "peer_card_invalid"),
        ({"id": "s", "protocol": "a2a"}, 422, "peer_card_invalid"),
        (
            {"id": "s", "protocol": "a2a", "card": "http://10.0.0.5", "token": TOKEN},
            422,
            "peer_auth_requires_https",
        ),
        ({"id": "s", "protocol": "acp"}, 422, "invalid_request"),
        (
            {"id": "s", "protocol": "acp", "command": "x", "card": NOWHERE},
            422,
            "peer_field_not_editable",
        ),
        ({"id": "ndp", "protocol": "acp", "command": "x"}, 409, "peer_id_taken"),
    ],
)
def test_a_peer_that_cannot_be_added_is_refused_and_nothing_is_kept(
    client: ClioClient, body: dict[str, Any], status: int, code: str
) -> None:
    with pytest.raises(ClioAPIError) as refused:
        client._request("POST", "/v1/external-agents", json=body)
    assert (refused.value.status_code, refused.value.error) == (status, code)
    assert TOKEN not in str(refused.value) and len(client.peers.list()) == 1


def test_locked_peers_say_so_in_the_list_and_when_changed(
    client: ClioClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert client._request("GET", "/v1/external-agents").json()["locked"] is None
    monkeypatch.setenv("CLIO_PEERS", '{"forecast": {"card": "http://127.0.0.1:9"}}')
    listed = client._request("GET", "/v1/external-agents").json()
    assert listed["locked"] == {"source": "environment"}
    with pytest.raises(ClioAPIError) as refused:
        client.peers.add("publisher", command="x")
    assert (refused.value.status_code, refused.value.error) == (403, "peers_locked")
    assert refused.value.details["source"] == "environment"


def test_of_a_plugins_peer_only_the_address_and_token_are_set(client: ClioClient) -> None:
    forecast = client.peers.get("forecast")
    assert (forecast.source, forecast.editable) == (PeerSource.plugin, ["card", "token"])
    assert forecast.availability.reason == "a2a_url_missing" and not forecast.removable
    bound = client.peers.change("forecast", card=NOWHERE, token=Secret(TOKEN))
    assert bound.endpoint == NOWHERE and bound.token_set
    assert bound.availability.reason == "a2a_card_unavailable"
    assert TOKEN not in client._request("GET", "/v1/external-agents").text
    with pytest.raises(InvalidRequestError) as named:
        client.peers.change("forecast", title="Mine")
    assert named.value.error == "peer_field_not_editable"
    with pytest.raises(ConflictError) as kept:
        client.peers.remove("forecast")
    assert kept.value.error == "peer_not_removable"
    unset = client.peers.change("forecast", card="")
    assert not unset.endpoint and not unset.token_set


def test_a_conversation_and_a_script_have_a_persons_peer_by_its_id(client: ClioClient) -> None:
    client.peers.add("publisher", command="python3", description="Publishes notes")
    refs = {row["ref"] for row in client._request("GET", "/v1/plugins").json()["plugins"]}
    assert "clio-peers/publisher" in refs

    class Publisher(AcpExternalAgent):
        """The person's peer, by its id."""

        id = "publisher"

    class Desk(Agent):
        """A desk that has it."""

        plugins = ["publisher"]

    client._agent_ref(Publisher)
    ref = client._agent_ref(Desk)

    def resolved(**query: str) -> dict[str, Any]:
        params = {"ref": ref, **query}
        return dict(client._request("GET", "/v1/agents/resolve", params=params).json())

    plugins = {row["id"]: row for row in resolved()["plugins"]}
    assert plugins["publisher"]["peers"][0]["subagent"]["description"] == "Publishes notes"
    client.peers.remove("publisher")
    client._agent_ref(bare := type("Bare", (Agent,), {"__doc__": "A desk."}))
    left = client._request(
        "GET", "/v1/agents/resolve", params={"ref": "script/bare", "add": "clio-peers/publisher"}
    ).json()
    assert bare.id == "bare"
    assert [row["reason"] for row in left["removed"]] == ["peer_removed"]


def test_a_conversation_follows_its_persons_peer(client: ClioClient) -> None:
    """The routes the app reads: ``@`` names, the pinned agent and why a peer left it."""

    client.peers.add("publisher", command="python3", description="Publishes notes")
    sid = client._request("POST", "/v1/sessions", json={}).json()["id"]

    def names() -> tuple[dict[str, str], set[str]]:
        found = client._request("GET", f"/v1/sessions/{sid}/summon-targets").json()
        plugins = {row["id"] for row in found["plugins"]}
        return {row["id"]: row["description"] for row in found["subagents"]}, plugins

    agents, plugins = names()
    assert "publisher" in plugins and "publisher" not in agents

    # Added by its id alone: the conversation keeps the full reference, so it can tell later
    # that the person removed a peer.
    agent = client._request(
        "PATCH", f"/v1/sessions/{sid}/agent", json={"add": ["publisher"], "apply": "note"}
    ).json()
    assert agent["delta"]["add"] == ["clio-peers/publisher"]
    agents, plugins = names()
    assert agents["publisher"] == "Publishes notes" and "publisher" not in plugins

    client.peers.change("publisher", description="Prints posters")
    assert names()[0]["publisher"] == "Prints posters"

    client.peers.remove("publisher")
    agents, plugins = names()
    assert "publisher" not in agents and "publisher" not in plugins
    left = client._request("GET", f"/v1/sessions/{sid}/agent").json()["resolution"]["removed"]
    assert [row["reason"] for row in left if row["id"] == "publisher"] == ["peer_removed"]

    client.peers.add("publisher", command="python3", description="Is back")
    assert names()[0]["publisher"] == "Is back"

    # Nothing here hands work to it without the delegation plugin: it is not offered as if
    # it could be named, and naming it says what is missing.
    body = {"add": ["clio-peers/publisher"], "remove": ["delegation"]}
    client._request("PATCH", f"/v1/sessions/{sid}/agent", json=body)
    found = client._request("GET", f"/v1/sessions/{sid}/summon-targets").json()
    (missing,) = [row for row in found["unavailable"] if row["target_kind"] == "subagent"]
    assert not found["subagents"] and "publisher" in missing["targets"]
    assert (missing["tool"], missing["plugins"]) == ("spawn_agent_task", ["delegation"])
    part = {"type": "summon", "target_kind": "subagent", "target": "publisher"}
    with pytest.raises(InvalidRequestError) as refused:
        client.messages.post(sid, "@publisher print this", parts=[part])
    assert refused.value.error == "summon_unavailable" and "delegation" in str(refused.value)


def test_an_agent_goes_on_without_what_it_names_that_has_left(
    client: ClioClient, tmp_path: Path
) -> None:
    """A removed peer and an uninstalled plugin, named by a script's and a person's agent."""

    extra = tmp_path / "extra"
    write(extra / "ai.iowarp.clio" / "marketplace.json", '{"name": "extra"}')
    plugin(extra / "plugins", "tides")
    client._request("POST", "/v1/plugins/marketplaces", json={"source": str(extra)})
    client.peers.add("publisher", command="python3", description="Publishes notes")

    class Desk(Agent):
        """A desk that has both."""

        plugins = ["publisher", "tides"]

    user = {"id": "mine", "extends": "clio/standard", "add": ["publisher", "extra/tides"]}
    refs = [client._agent_ref(Desk)]
    refs.append(client._request("POST", "/v1/agents/user", json=user).json()["ref"])
    held = [
        client._request("POST", "/v1/sessions", json={"metadata": {"agent_ref": ref}}).json()["id"]
        for ref in refs
    ]

    def resolution(sid: str) -> tuple[set[str], dict[str, str]]:
        found = client._request("GET", f"/v1/sessions/{sid}/agent").json()["resolution"]
        left = {row["id"]: row["reason"] for row in found["removed"]}
        return {row["id"] for row in found["plugins"]}, left

    client.peers.remove("publisher")
    for sid in held:  # an open conversation: the peer is gone, and nothing keeps it
        plugins, left = resolution(sid)
        assert left["publisher"] == "peer_removed"
        assert "publisher" not in plugins and "tides" in plugins
        targets = client._request("GET", f"/v1/sessions/{sid}/summon-targets")
        assert "publisher" not in targets.text

    client._request("DELETE", "/v1/plugins/marketplaces/extra")
    for ref, sid in zip(refs, held, strict=True):
        assert "tides" in resolution(sid)[0]  # it runs the copy it was pinned to
        new = client._request("POST", "/v1/sessions", json={"metadata": {"agent_ref": ref}})
        plugins, left = resolution(new.json()["id"])
        assert not {"publisher", "tides"} & plugins
        assert left == {"publisher": "peer_removed", "tides": "plugin_uninstalled"}

    # The script sends the same class again, from another process: it is told.
    client._script_agents.clear()
    assert client._agent_ref(Desk) == refs[0]
    assert {row["id"]: row["reason"] for row in client._left_out[refs[0]]} == left
    # What no definition named before is refused, as a misspelled name must be.
    for body in ({**user, "id": "other"}, {**user, "add": ["tidse"]}):
        with pytest.raises(ClioAPIError) as unknown:
            client._request("POST", "/v1/agents/user", json=body)
        assert unknown.value.details["errors"][0]["code"] == "plugin_not_installed"

    client.peers.add("publisher", command="python3", description="Is back")
    client._request("POST", "/v1/plugins/marketplaces", json={"source": str(extra)})
    assert all({"publisher", "tides"} <= resolution(sid)[0] for sid in [*held, new.json()["id"]])
