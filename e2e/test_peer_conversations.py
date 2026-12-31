"""Journey: a peer the person added is a subagent of the conversations that have it.

The agent offers it like any plugin the person has, and once added can hand work to it. The
person names it with @, edits it and removes it: each next turn has it as it is now.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from conftest import BUSY, Clio, scripted, tool_turn, wait_for

from tests.fixtures.a2a_station import Station, serve

pytestmark = pytest.mark.e2e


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
