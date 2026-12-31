"""CLIO's A2A client against an agent built on the protocol's own server classes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest

from clio import A2aExternalAgent, Agent, Secret
from clio.marketplace.default import StandardAgent
from clio_agent.client import ClioClient
from clio_agent.client.api.peers import PeerTextSource
from clio_agent.client.errors import ClioAPIError
from clio_agent.gact.agents.resolution import session_resolution
from clio_agent.gact.external_agents import script_peers
from clio_agent.gact.external_agents.a2a import A2aExternalAgent as Adapter
from clio_agent.gact.external_agents.types import ExternalAgentDeclaration, ExternalAgentTurnOutcome
from clio_agent.plugins.resolve import peer_targets
from tests.fixtures.a2a_station import CARD_PATH, Station, serve

TOKEN = "s3cret-station-token"

_WIRES = [
    pytest.param({"version": version, "binding": binding, "streaming": streaming}, id=name)
    for version, binding, streaming, name in (
        ("1.0", "JSONRPC", False, "1.0-jsonrpc"),
        ("1.0", "JSONRPC", True, "1.0-jsonrpc-stream"),
        ("1.0", "HTTP+JSON", True, "1.0-rest-stream"),
        ("0.3", "JSONRPC", False, "0.3-jsonrpc"),
        ("0.3", "JSONRPC", True, "0.3-jsonrpc-stream"),
        ("0.3", "HTTP+JSON", False, "0.3-rest"),
    )
]


@pytest.fixture()
def station(request: pytest.FixtureRequest) -> Iterator[Station]:
    with serve(Station(**getattr(request, "param", {}))) as running:
        yield running


def _adapter(station: Station, token: str = "") -> Adapter:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return Adapter(
        ExternalAgentDeclaration(
            id="station",
            plugin_id="station",
            protocol="a2a",
            title="Station",
            url=station.url,
            headers=headers,
        )
    )


def _run(station: Station, talk: Callable[[Adapter], Awaitable[None]], *, token: str = "") -> None:
    async def session() -> None:
        adapter = _adapter(station, token)
        await adapter.start_session("s1", cwd="", instance_home="")
        try:
            await talk(adapter)
        finally:
            await adapter.aclose()

    asyncio.run(session())


async def _ask(adapter: Adapter, text: str) -> tuple[ExternalAgentTurnOutcome, str]:
    """The outcome of a turn, and the text shown while it ran."""

    shown: list[str] = []
    outcome = await adapter.run_turn(
        "s1", text, turn_id=f"turn-{text}", on_event=lambda event: shown.append(event["text"])
    )
    return outcome, "".join(shown)


@pytest.mark.parametrize("station", _WIRES, indirect=True)
def test_an_agent_answers_asks_and_is_continued(station: Station) -> None:
    async def talk(adapter: Adapter) -> None:
        answer, shown = await _ask(adapter, "Oslo forecast")
        assert (answer.status, answer.reply_text) == ("completed", station.forecast), answer.error
        assert shown == station.forecast

        question, _ = await _ask(adapter, "Get a forecast")
        assert (question.status, question.stop_reason) == ("waiting", "input_required")
        assert question.reply_text == "Which city?"
        ((task, context),) = station.tasks.items()

        done, shown = await _ask(adapter, "Oslo")
        assert (done.status, done.reply_text) == ("completed", station.forecast), done.error
        assert shown == station.forecast and not station.tasks
        assert (station.messages[-1]["task"], station.messages[-1]["context"]) == (task, context)

        refused, _ = await _ask(adapter, "Atlantis forecast")
        assert refused.status == "failed" and refused.error
        # The SDK's own client drops the words of a refusal over HTTP+JSON 0.3.
        if (station.version, station.binding) == ("0.3", "HTTP+JSON"):
            assert refused.stop_reason == "a2a_http_error"
        else:
            assert "No such city" in refused.error["message"]

    _run(station, talk)


@pytest.mark.parametrize("station", [{"streaming": True}], indirect=True)
def test_an_answer_that_replaces_what_was_shown_is_shown_too(station: Station) -> None:
    """The protocol lets an agent replace an artifact, and text once shown stays."""

    async def talk(adapter: Adapter) -> None:
        shown: list[dict[str, Any]] = []
        answer = await adapter.run_turn(
            "s1", "Second thoughts on Oslo", turn_id="turn-1", on_event=shown.append
        )
        assert (answer.status, answer.reply_text) == ("completed", station.forecast), answer.error
        assert "".join(event["text"] for event in shown[:-1]) == "Snow, maybe."
        assert (shown[-1]["text"], shown[-1]["new_part"]) == (station.forecast, True)

    _run(station, talk)


@pytest.mark.parametrize("station", _WIRES, indirect=True)
def test_a_working_agent_is_cancelled(station: Station) -> None:
    async def talk(adapter: Adapter) -> None:
        if not station.card.capabilities.streaming:
            # Its task's id is known only when it answers, so the pause is what is cancelled.
            await _ask(adapter, "Get a forecast")
        else:
            turn = asyncio.create_task(_ask(adapter, "Watch the storm"))
            async with asyncio.timeout(20):
                while not adapter.session_metadata("s1")["a2a_active_task_id"]:
                    await asyncio.sleep(0.05)
            turn.cancel()
            await asyncio.wait([turn])
        if adapter.session_metadata("s1")["a2a_active_task_id"]:
            assert (await adapter.cancel("s1"))["cancelled"]
        assert len(station.cancelled) == 1 and not station.tasks
        assert not adapter.session_metadata("s1")["a2a_uncertain_tasks"]

    _run(station, talk)


@pytest.mark.parametrize(
    "station", [{"token": TOKEN}, {"token": TOKEN, "version": "0.3"}], indirect=True
)
def test_an_agent_that_wants_a_token_is_called_with_it(
    station: Station, client: ClioClient
) -> None:
    card = client.peers.check(station.url, token=Secret(TOKEN))
    assert card and card.auth.required and card.auth.schemes == ["bearer"] and card.auth.token_given
    for token in (None, Secret("another")):
        with pytest.raises(ClioAPIError) as refused:
            client.peers.check(station.url, token=token)
        assert (refused.value.status_code, refused.value.error) == (401, "a2a_token_refused")
        assert refused.value.details["field"] == "token" and "another" not in str(refused.value)

    async def talk(adapter: Adapter) -> None:
        assert (await _ask(adapter, "Oslo forecast"))[0].reply_text == station.forecast
        station.token = "changed since"
        refused, _ = await _ask(adapter, "Oslo forecast")
        assert refused.stop_reason == "a2a_token_refused"

    _run(station, talk, token=TOKEN)

    station.open_card = True
    unsigned = client.peers.check(station.url)
    assert not unsigned and [row.code for row in unsigned.problems] == ["a2a_token_required"]


@pytest.mark.parametrize("station", [{}, {"version": "0.3"}], indirect=True)
def test_the_card_is_read_in_full(station: Station, client: ClioClient) -> None:
    card = client.peers.check(station.url)
    assert card.usable and not card.problems and card.card_url == station.url + CARD_PATH
    assert (card.name, card.version) == ("Weather station", "2.1.0")
    assert card.description == "Gives the forecast for a city."
    assert card.provider and card.provider.organization == "Example Org"
    (skill,) = card.skills
    assert (skill.id, skill.name, skill.tags) == ("forecast", "Forecast", ["rain"])
    assert skill.description == "Rain forecast for a city" and skill.examples == [
        "Forecast for Oslo"
    ]
    assert card.protocol and card.protocol.binding == "JSONRPC"
    assert card.protocol.version.startswith(station.version)

    del station.card.supported_interfaces[1:]
    station.card.supported_interfaces[0].protocol_binding = "GRPC"
    grpc = client.peers.check(station.url)
    assert grpc.protocol is None and [row.code for row in grpc.problems] == [
        "a2a_binding_unsupported"
    ]


@pytest.mark.parametrize(
    ("address", "status", "code"),
    [
        ("ftp://host", 422, "peer_invalid"),
        ("http://127.0.0.1:9", 502, "a2a_card_unavailable"),
        ("http://10.0.0.5", 422, "peer_invalid"),
    ],
)
def test_an_address_without_a_card_says_why(
    client: ClioClient, address: str, status: int, code: str
) -> None:
    token = Secret(TOKEN) if "10.0.0.5" in address else None
    with pytest.raises(ClioAPIError) as refused:
        client.peers.check(address, token=token)
    assert (refused.value.status_code, refused.value.error) == (status, code)
    assert refused.value.details["field"] == ("token" if token else "card")


def test_a_peer_is_described_by_the_card_it_was_added_with(
    station: Station, client: ClioClient
) -> None:
    with pytest.raises(ClioAPIError) as unread:
        client.peers.add("nowhere", card="http://127.0.0.1:9")
    assert unread.value.error == "a2a_card_unavailable"

    def described() -> str:
        """What an agent that has the peer is told of it."""

        class Desk(Agent):
            """A desk that has it."""

            plugins = ["station"]

        ref = client._agent_ref(Desk)
        plan: Any = client._request("GET", "/v1/agents/resolve", params={"ref": ref}).json()
        (row,) = [row for row in plan["plugins"] if row["id"] == "station"]
        return str(row["peers"][0]["subagent"]["description"])

    added = client.peers.add("station", card=station.url)
    assert added.title == "Weather station" and added.title_source == PeerTextSource.card
    assert added.agent_card and added.agent_card.fetched_at and not added.card_changed
    said = "Gives the forecast for a city. Skills: Forecast: Rain forecast for a city"
    assert added.description == said == described()

    station.card.description = "Gives nothing any more."
    changed = client.peers.change("station", required_skills=["forecast"])
    assert changed.card_changed and changed.description == said == described()
    assert client.peers.check(changed).description == "Gives nothing any more."
    taken = client.peers.change("station", refresh_card=True)
    assert not taken.card_changed and taken.description.startswith("Gives nothing any more.")
    mine = client.peers.change("station", description="Ask it about rain")
    assert mine.description == "Ask it about rain" == described()
    assert mine.description_source == PeerTextSource.person


def test_a_scripts_class_without_a_docstring_is_described_by_its_card(
    app: Any, client: ClioClient
) -> None:
    with serve(Station(token=TOKEN)) as station:
        spot = type("Spot", (A2aExternalAgent,), {"card": station.url, "auth": Secret(TOKEN)})
        assert client.peers.check(spot).name == "Weather station"  # read with its own token
    with serve(Station()) as station:
        spot = type("Spot", (A2aExternalAgent,), {"card": station.url})
        desk = type("Desk", (StandardAgent,), {"__doc__": "A desk.", "peers": [spot]})
        session = client.sessions.create(agent=client._agent_ref(desk), unattended=True)
        (target,) = peer_targets(session_resolution(app, session.id))
        assert not target["description"]
        (told,) = script_peers.described(app, session.id, [target])
        assert told["description"].endswith("Skills: Forecast: Rain forecast for a city")
        read = station.cards
        assert script_peers.described(app, session.id, [target]) == [told]
        assert station.cards == read  # what an agent is told does not change under it
