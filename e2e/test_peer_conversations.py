"""Journeys: a peer is a subagent of the conversations that have it.

The agent offers it like any plugin the person has, and once added can hand work to it. The
person names it with @, edits it and removes it: each next turn has it as it is now. A plugin
may bring several: each is listed, given an address, handed work and refused by itself.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from conftest import BUSY, Clio, scripted, tool_turn, wait_for

from tests.fixtures.a2a_station import Station, serve

pytestmark = pytest.mark.e2e

#: What the other station answers to.
TOKEN = "other-station-token"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every request the model gets with tools, whole: the journal keeps only the starts."""

    requests: list[dict[str, Any]] = []
    answer = scripted.Handler._complete

    def keep(handler: Any, body: dict[str, Any]) -> None:
        if body.get("tools"):
            requests.append(body)
        answer(handler, body)

    monkeypatch.setattr(scripted.Handler, "_complete", keep)
    return requests


@pytest.fixture
def station() -> Iterator[Station]:
    with serve(Station()) as served:
        yield served


@pytest.fixture
def other() -> Iterator[Station]:
    with serve(Station(token=TOKEN)) as served:
        yield served


def _call(clio: Clio, method: str, path: str, body: Any = None) -> Any:
    response = httpx.request(
        method, clio.url + path, headers=clio._headers(), json=body, timeout=120
    )
    assert response.is_success, response.text
    return response.json()


def _say(clio: Clio, sid: str, text: str, *summons: dict[str, str]) -> None:
    with clio.client() as client:  # it waits for a server whose agent is still starting
        client.messages.post(sid, text, parts=[{"type": "summon", **row} for row in summons])


def _settled(clio: Clio, sid: str) -> None:
    try:
        wait_for(lambda: clio.get(f"/v1/sessions/{sid}")["status"] not in BUSY, 120, "the turn")
    except pytest.fail.Exception as exc:
        pytest.fail(f"{exc}{clio.explain()}")


def _cached(request: dict[str, Any]) -> Any:
    """What the provider caches at the front of a request: the system prompt and the tools."""

    return request["messages"][0], request["tools"]


def _spawn_text(request: dict[str, Any]) -> str:
    """What a request to the model says of the agents it may start."""

    (spawn,) = [
        tool["function"]
        for tool in request["tools"]
        if tool["function"]["name"] == "spawn_agent_task"
    ]
    return str(spawn["parameters"]["properties"]["agent"]["description"])


@pytest.mark.timeout(600)  # one real server and five turns
def test_a_peer_is_offered_named_edited_and_removed(
    own_clio: Callable[..., Clio], station: Station, sent: list[dict[str, Any]]
) -> None:
    clio = own_clio()
    clio.start()
    clio.post(
        "/v1/external-agents",
        {"id": "station", "protocol": "a2a", "card": f"{station.url}/.well-known/agent-card.json"},
    )
    sid = clio.post("/v1/sessions", {"title": "Weather", "approval_mode": "bypass"})["id"]
    named = {"target_kind": "subagent", "target": "station"}
    targets = clio.get(f"/v1/sessions/{sid}/summon-targets")
    assert "station" in {row["id"] for row in targets["plugins"]}
    assert "station" not in {row["id"] for row in targets["subagents"]}

    # The agent offers it; the person adds it; it is usable from the next step and turn.
    offer = {"plugin": "station", "reason": "It knows the forecast.", "required": True}
    clio.model.play(tool_turn("ask someone", "offer_plugin", offer, say="Asking.", then="Added."))
    _say(clio, sid, "Can you ask someone about the weather?")

    def card() -> Any:
        rows = clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
        return next((r for r in rows if r["status"] == "pending"), None)

    offered = wait_for(card, 120, "the offer card")
    assert offered["payload"]["plugin_ref"] == "clio-peers/station"
    path = f"/v1/sessions/{sid}/interactions/{offered['id']}/respond"
    _call(clio, "POST", path, {"action": "submit", "values": {}, "apply": "note"})
    _settled(clio, sid)
    assert "an agent you can hand work to" in json.dumps(sent[-1]["messages"])
    results = [
        r["tool_result"] for r in clio.model.requests() if r["after_tool"].endswith("offer_plugin")
    ]
    assert results and 'agent=\\"station\\"' in results[-1], results

    # The person names it: the agent is told, and its call starts the peer for the person.
    task = {"agent": "station", "task": "Oslo forecast"}
    clio.model.play(tool_turn("Oslo", "spawn_agent_task", task, say="Asking it.", then="Sent."))
    targets = clio.get(f"/v1/sessions/{sid}/summon-targets")
    assert "station" in {row["id"] for row in targets["subagents"]}
    assert "station" not in {row["id"] for row in targets["plugins"]}
    _say(clio, sid, "@station what is the forecast for Oslo?", named)
    (child,) = wait_for(
        lambda: [
            row
            for row in clio.get(f"/v1/sessions/{sid}/agent-tasks")["tasks"]
            if row["status"] == "completed"
        ],
        120,
        "the peer's answer",
    )
    # Its answer wakes the agent for a turn of its own when it comes after the last one: what the
    # person says while that runs joins it, and a turn has its agents as they were at its start.
    wait_for(lambda: "[CLIO; task_result;" in json.dumps(sent[-1]["messages"]), 120, "its report")
    _settled(clio, sid)
    assert station.messages[-1]["text"].startswith("Oslo forecast")
    started = clio.get(f"/v1/sessions/{child['child_session_id']}")["metadata"]["started_by"]
    assert started["kind"] == "person"
    read = json.dumps(sent[-1]["messages"])
    assert "The person asked for station to work on this message" in read
    assert "You can hand work to the agent station" in read
    assert "Gives the forecast for a city. Skills: Forecast" in read
    # It was added as a note: the prompt and the tools the model has cached are as they were.
    assert _cached(sent[-1]) == _cached(sent[0])

    # The person edits it: nobody watches this conversation, and its next turn has the text.
    _call(clio, "PATCH", "/v1/external-agents/station", {"description": "Knows the tides."})
    clio.model.play([], default={"text": "Noted."})
    _say(clio, sid, "What can you ask now?")
    wait_for(
        lambda: "What can you ask now?" in json.dumps(sent[-1]["messages"]), 120, "the next turn"
    )
    _settled(clio, sid)
    assert "station: Knows the tides." in _spawn_text(sent[-1])
    assert "Gives the forecast for a city." not in _spawn_text(sent[-1])

    # The person removes it: it is gone from the next turn, with the reason, and cannot be named.
    _call(clio, "DELETE", "/v1/external-agents/station")
    _say(clio, sid, "And now?")
    wait_for(lambda: "And now?" in json.dumps(sent[-1]["messages"]), 120, "the next turn")
    _settled(clio, sid)
    assert "station" not in _spawn_text(sent[-1])
    removed = clio.get(f"/v1/sessions/{sid}/agent")["resolution"]["removed"]
    assert {"id": "station", "reason": "peer_removed", "because": "station"} in removed
    refused = httpx.post(
        f"{clio.url}/v1/sessions/{sid}/messages",
        headers=clio._headers(),
        json={"parts": [{"type": "text", "text": "@station?"}, {"type": "summon", **named}]},
        timeout=60,
    )
    assert refused.json()["error"]["error"] == "summon_unknown_target", refused.text


LAB = """from clio import A2aExternalAgent, AcpExternalAgent, Plugin


class Weather(A2aExternalAgent):
    'Knows the forecast.'

    title = 'Weather'
    card = {card!r}


class Notebook(AcpExternalAgent):
    'Keeps the notes.'

    title = 'Notebook'
    command = {python!r}
    args = ('-I', '-B', {script!r})


class Plotter(AcpExternalAgent):
    'Draws.'

    title = 'Plotter'
    command = 'no-such-plotter'


class Lab(Plugin):
    'The agents of the lab.'

    title = 'Lab'
    peers = [Weather, Notebook, Plotter]
"""


ONE = """from clio import A2aExternalAgent, Plugin


class Weather(A2aExternalAgent):
    'Knows the forecast.'

    title = 'Weather'
    card = {card!r}


class {name}(Plugin):
    'One agent.'

    title = {name!r}
    peers = [Weather]
"""


@pytest.mark.timeout(600)  # one real server, six turns and five peers
def test_each_peer_of_a_plugin_is_a_peer_of_its_own(
    own_clio: Callable[..., Clio],
    station: Station,
    other: Station,
    sent: list[dict[str, Any]],
    tmp_path: Path,
) -> None:
    clio = own_clio()
    clio.start()
    script = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "acp_notebook.py"
    folder = tmp_path / "lab"
    folder.mkdir()
    text = LAB.format(card=station.url, python=sys.executable, script=str(script))
    (folder / "plugin.py").write_text(text, encoding="utf-8")

    def of_the_lab() -> dict[str, Any]:
        rows = clio.get("/v1/external-agents")["agents"]
        return {row["id"]: row for row in rows if row["plugin_id"] == "lab"}

    def plugin() -> dict[str, Any]:
        (row,) = [row for row in clio.get("/v1/plugins")["plugins"] if row["id"] == "lab"]
        return dict(row)

    # The card names each before the person trusts it; then each is listed with its own state.
    market = clio.post("/v1/plugins/marketplaces", {"source": str(folder)})["marketplace"]
    review = json.dumps(clio.get(f"/v1/plugins/{market}/review"))
    assert all(f'"name": "{name}"' in review for name in ("weather", "notebook", "plotter"))
    assert of_the_lab() == {}
    assert {row["unavailable"]["reason"] for row in plugin()["peers"]} == {"plugin_not_trusted"}
    clio.post(f"/v1/plugins/marketplaces/{market}/trust")
    listed = of_the_lab()
    assert {key: row["available"] for key, row in listed.items()} == {
        "weather": True,
        "notebook": True,
        "plotter": False,
    }
    missing = listed["plotter"]["unavailable"]
    assert missing["reason"] and "no-such-plotter" in missing["message"]
    row = plugin()
    assert row["unavailable"] is None  # two of three can be used
    assert [(peer["id"], (peer["unavailable"] or {}).get("reason")) for peer in row["peers"]] == [
        ("weather", None),
        ("notebook", None),
        ("plotter", missing["reason"]),
    ]

    # The person sets the address of one: the others are as they were.
    path = "/v1/external-agents/weather"
    moved = _call(clio, "PATCH", path, {"card": f"{station.url}/.well-known/agent-card.json"})
    assert moved["agent"]["card"].endswith("agent-card.json") and moved["agent"]["available"]
    assert of_the_lab()["notebook"] == listed["notebook"]
    assert _call(clio, "PATCH", path, {"card": ""})["agent"]["card"] == station.url

    # Added to a conversation, the agent is offered each and asks one after the other.
    sid = clio.post("/v1/sessions", {"title": "Lab", "approval_mode": "bypass"})["id"]
    _call(clio, "PATCH", f"/v1/sessions/{sid}/agent", {"add": [f"{market}/lab"]})
    targets = clio.get(f"/v1/sessions/{sid}/summon-targets")
    assert {"weather", "notebook", "plotter"} <= {row["id"] for row in targets["subagents"]}

    asked: set[str] = set()

    def ask(agent: str, task: str) -> dict[str, Any]:
        call = {"agent": agent, "task": task}
        clio.model.play(tool_turn(task, "spawn_agent_task", call, say="Asking.", then="Sent."))
        _say(clio, sid, f"Please: {task}")
        (row,) = wait_for(
            lambda: [
                row
                for row in clio.get(f"/v1/sessions/{sid}/agent-tasks")["tasks"]
                if row["status"] == "completed" and row["child_session_id"] not in asked
            ],
            120,
            f"the answer of {agent}",
        )
        asked.add(row["child_session_id"])
        _settled(clio, sid)
        bound = clio.get(f"/v1/sessions/{row['child_session_id']}")["metadata"]["external_agent"]
        return dict(bound)

    weather, notebook = ask("weather", "Oslo forecast"), ask("notebook", "List notes")
    assert (weather["id"], weather["protocol"]) == ("weather", "a2a")
    assert (notebook["id"], notebook["protocol"]) == ("notebook", "acp")
    assert weather["plugin_id"] == notebook["plugin_id"] == "lab"
    assert station.messages[-1]["text"].startswith("Oslo forecast")
    wait_for(lambda: "Two notes" in json.dumps(sent[-1]["messages"]), 120, "the notebook's report")
    _settled(clio, sid)
    offered = _spawn_text(sent[-1])
    assert "- weather: Knows the forecast." in offered
    assert "- notebook: Keeps the notes." in offered

    # A second plugin brings a peer with the id of one, which a setting saved before peers were
    # told apart names by the id alone: it goes on for the first, and each has its own.
    settings = clio.home / "config" / "config.yaml"
    config = yaml.safe_load(settings.read_text(encoding="utf-8")) or {}
    config["peers"] = {"weather": {"card": f"{station.url}/.well-known/agent-card.json"}}
    settings.write_text(yaml.safe_dump(config), encoding="utf-8")
    folder = tmp_path / "field"
    folder.mkdir()
    text = ONE.format(name="Field", card=other.url)
    (folder / "plugin.py").write_text(text, encoding="utf-8")
    second = clio.post("/v1/plugins/marketplaces", {"source": str(folder)})["marketplace"]
    clio.post(f"/v1/plugins/marketplaces/{second}/trust")

    def weathers() -> dict[str, Any]:
        rows = clio.get("/v1/external-agents")["agents"]
        return {row["plugin_id"]: row for row in rows if row["id"] == "weather"}

    both = weathers()
    assert both["lab"]["available"] and not both["field"]["available"]
    assert both["lab"]["card"].endswith("agent-card.json")
    assert both["field"]["card"] == other.url
    path = f"/v1/external-agents/{both['field']['key']}"
    assert _call(clio, "PATCH", path, {"token": TOKEN})["agent"]["available"]
    assert {key: row["token_set"] for key, row in weathers().items()} == {
        "lab": False,
        "field": True,
    }
    unclear = httpx.patch(
        f"{clio.url}/v1/external-agents/weather", headers=clio._headers(), json={"card": ""}
    )
    assert unclear.json()["error"]["error"] == "peer_ambiguous", unclear.text

    # In one conversation each is offered by its plugin, and a task reaches the one it names.
    sid = clio.post("/v1/sessions", {"title": "Both", "approval_mode": "bypass"})["id"]
    _call(clio, "PATCH", f"/v1/sessions/{sid}/agent", {"add": [f"{market}/lab", f"{second}/field"]})
    named = {row["id"] for row in clio.get(f"/v1/sessions/{sid}/summon-targets")["subagents"]}
    assert {"weather@lab", "weather@field", "notebook"} <= named and "weather" not in named
    # Asked for by the id alone, the agent reads which there are, and so does the person's app.
    call = {"agent": "weather", "task": "Oslo forecast"}
    clio.model.play(tool_turn("either", "spawn_agent_task", call, say="Asking.", then="Which?"))
    _say(clio, sid, "Please ask either.")
    wait_for(lambda: "Which?" in json.dumps(clio.get(f"/v1/sessions/{sid}/messages")), 120, "it")
    _settled(clio, sid)
    bare = {"parts": [{"type": "summon", "target_kind": "subagent", "target": "weather"}]}
    path = f"{clio.url}/v1/sessions/{sid}/messages"
    refused = httpx.post(path, headers=clio._headers(), json=bare, timeout=60).text
    for said in (refused, clio.model.requests()[-1]["tool_result"]):
        assert "weather@lab, weather@field" in said, said
    for plugin_id, hears in (("field", other), ("lab", station)):
        heard = len(hears.messages)
        bound = ask(f"weather@{plugin_id}", "Oslo forecast")
        assert (bound["id"], bound["plugin_id"]) == ("weather", plugin_id)
        assert len(hears.messages) == heard + 1
        report = hears.forecast
        wait_for(lambda text=report: text in json.dumps(sent[-1]["messages"]), 120, "the report")
        _settled(clio, sid)

    # A plugin file of the project brings one too: it is of that project's conversations alone.
    file = clio.workspace / ".clio-agent" / "shared" / "plugins" / "shore.py"
    file.parent.mkdir(parents=True)
    file.write_text(ONE.format(name="Shore", card=station.url), encoding="utf-8")
    place = clio.get(f"/v1/sessions/{sid}")["workspace_id"]
    files = clio.get(f"/v1/plugins/mine?workspace_id={place}")["plugins"]
    (shore,) = [row for row in files if row["plugin"] == "shore"]
    accepted = {"ref": shore["ref"], "version": shore["waiting"]["version"]}
    _call(clio, "POST", "/v1/plugins/mine/accept", {**accepted, "workspace_id": place})
    assert set(weathers()) == {"lab", "field"}
    sid = clio.post("/v1/sessions", {"title": "Shore", "approval_mode": "bypass"})["id"]
    _call(clio, "PATCH", f"/v1/sessions/{sid}/agent", {"add": [shore["ref"]]})
    heard = len(station.messages)
    assert ask("weather", "Oslo forecast")["plugin_id"] == "shore"
    assert len(station.messages) == heard + 1

    # Without the plugin there is none of them, and the other one is as it was.
    _call(clio, "DELETE", f"/v1/plugins/marketplaces/{market}")
    assert of_the_lab() == {}
    assert [(key, row["token_set"]) for key, row in weathers().items()] == [("field", True)]
