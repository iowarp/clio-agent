"""An offer in a run with nobody to answer, and an offer that carries invalid values (HS3, HS6).

Driven against the real in-process gact app: the script run's offer returns at once with the
typed refusal ``unattended_no_person``, no card exists, and the run's root records it; a
value the agent may not offer is refused with the connector service's own typed code and no
card either. The journey that offers a value to a person is ``e2e/test_offer_values.py``.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from clio_agent.connectors import state
from clio_agent.connectors.entries import Catalog, load_folder
from clio_agent.gact import connector_offer, connector_setup, unattended
from clio_agent.gact.runtime.globals import _gact_app_context

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"


@pytest.fixture(autouse=True)
def _fixture_connectors(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = Catalog()
    load_folder(FIXTURES, catalog)
    monkeypatch.setattr(state, "all_entries", lambda: dict(catalog.entries))
    # The offer asks which connectors the conversation has: none (no agent is resolved).
    monkeypatch.setattr(connector_offer, "conversation_connectors", lambda app, sid: {})


def _session(app: Any, *, unattended: bool) -> Any:
    """A conversation, made straight in the store: no agent has to resolve for an offer."""

    return app.state.sessions.create(
        workspace_id="ws_default",
        title="offer",
        metadata={"unattended": True} if unattended else {},
    )


def _offer(
    app: Any, monkeypatch: pytest.MonkeyPatch, session_id: str, connector: str, **kwargs: Any
) -> dict[str, Any]:
    monkeypatch.setattr(connector_offer, "_session_id", lambda: session_id)

    async def call() -> dict[str, Any]:
        with _gact_app_context(app):
            return await asyncio.wait_for(
                connector_offer.offer_connector(connector, "The task needs it.", **kwargs), 60
            )

    return asyncio.run(call())


def test_a_script_run_offer_for_a_connector_that_is_off_shows_no_card(
    app: Any, client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(app, unattended=True)
    result = _offer(
        app,
        monkeypatch,
        session.id,
        "fixture-value-command",
        required=True,
        values={"program": "/some/python"},
    )
    assert result["refusal"] == unattended.REASON_NO_PERSON == "unattended_no_person"
    assert result["connector"] == "fixture-value-command"
    assert "add Fixture Value in a conversation" in result["message"]
    assert not connector_setup._rows(app)  # no card was ever created
    recorded = app.state.sessions.get(session.id).metadata[unattended.REFUSED_KEY]
    assert [row["what"] for row in recorded] == ["fixture-value-command"]
    assert recorded[0]["reason"] == "unattended_no_person"
    # A script reads it from the session route, and RunResult.refused lists it.
    served = client.sessions.get(session.id).metadata[unattended.REFUSED_KEY]
    assert served == recorded
    from clio_agent.client.run import RunEngine  # noqa: PLC0415

    result = RunEngine(client, session.id).result(None)
    assert [(row["what"], row["reason"]) for row in result.refused] == [
        ("fixture-value-command", "unattended_no_person")
    ]


@pytest.mark.parametrize(
    ("connector", "values", "code"),
    [
        ("fixture-secret", {"token": "s3cret"}, "connector_secret_not_agent_settable"),
        ("fixture-signin", {"account": "x"}, "connector_sign_in_not_a_value"),
        ("fixture-secret", {"nothing": "x"}, "connector_need_unknown"),
        ("fixture-plain", {"anything": "x"}, "connector_need_unknown"),
    ],
)
def test_a_value_the_agent_may_not_offer_is_refused_without_a_card(
    app: Any, monkeypatch: pytest.MonkeyPatch, connector: str, values: dict[str, str], code: str
) -> None:
    session = _session(app, unattended=False)
    result = _offer(app, monkeypatch, session.id, connector, required=True, values=values)
    assert result["refusal"] == code
    assert result["connector"] == connector
    assert "s3cret" not in str(result)
    assert not connector_setup._rows(app)


def test_a_refused_key_lists_the_keys_the_agent_can_set(
    app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(app, unattended=False)
    result = _offer(
        app,
        monkeypatch,
        session.id,
        "fixture-value-command",
        required=True,
        values={"command": "x"},
    )
    assert result["refusal"] == "connector_need_unknown"
    assert result["settable"] == [
        {"key": "program", "label": "Where the program is", "required": True}
    ]
    assert "program (Where the program is)" in result["message"]


def _declined(app: Any, monkeypatch: pytest.MonkeyPatch, connector: str, **kwargs: Any) -> Any:
    """The result of an offer whose card the person answers with Not now."""

    session = _session(app, unattended=False)
    monkeypatch.setattr(connector_offer, "_session_id", lambda: session.id)
    monkeypatch.setattr(connector_offer, "session_agent", lambda app, sid: ((), "", ""))

    async def decline() -> None:
        def pending() -> list[str]:
            return [
                row_id
                for row_id, row in connector_setup._rows(app).items()
                if row["session_id"] == session.id and row["status"] == "pending"
            ]

        while not pending():
            await asyncio.sleep(0.05)
        for row_id in pending():
            await connector_setup.respond(app, {session.id}, row_id, "decline", {})

    async def call() -> dict[str, Any]:
        with _gact_app_context(app):
            offer = connector_offer.offer_connector(connector, "The task needs it.", **kwargs)
            result, _ = await asyncio.wait_for(asyncio.gather(offer, decline()), 60)
            return result

    return asyncio.run(call())


def test_a_declined_offer_says_what_its_card_asked_for_without_a_value(
    app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _declined(app, monkeypatch, "fixture-value-command", required=True)
    assert result["refusal"] == connector_offer.OFFER_DECLINED
    assert result["unfilled"] == [
        {
            "key": "program",
            "label": "Where the program is",
            "help": "The full path to a Python that has fastmcp.",
            "agent_settable": True,
        }
    ]
    assert "Where the program is (key `program`)" in result["message"]
    assert "offering with `values`" in result["message"]
    shown = connector_offer.present({"plugin": "fixture-value-command"}, result, result)
    card = next(b for b in shown["blocks"] if b["id"] == "unfilled")
    assert card["text"] == "Asked for Where the program is, with nothing filled in"
    assert "program" not in card["text"].replace("Where the program is", "")


def test_a_declined_offer_with_every_required_value_is_unchanged(
    app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = _declined(
        app, monkeypatch, "fixture-value-command", required=True, values={"program": "/py"}
    )
    plain = _declined(app, monkeypatch, "fixture-plain", required=True)
    for result in (given, plain):
        assert result["refusal"] == connector_offer.OFFER_DECLINED
        assert "unfilled" not in result
        assert result["message"].endswith("Nothing changed.")


def test_the_offer_reads_with_its_suggestions_desktop_and_refusals() -> None:
    args = {"plugin": "fixture-value-command", "values": {"program": "/py"}, "reason": "r"}
    added = {
        "connector": "fixture-value-command",
        "connector_name": "Fixture Value",
        "enabled_now": True,
        "tools": [],
        "desktop": {"kind": "x11", "reachable": False},
        "values": {
            "offered": {"program": "/py"},
            "kept": [],
            "changed": {"program": "/other"},
            "cleared": [],
            "message": "Of the values offered, the person changed Where the program is.",
        },
    }
    blocks = {b["id"]: b for b in connector_offer.present(args, added, added)["blocks"]}
    assert blocks["values"]["label"] == "Suggested"
    assert blocks["values"]["text"] == "Where the program is: /py"
    assert blocks["desktop"]["text"] == "X11 session, not reachable"
    assert "changed Where the program is" in blocks["outcome"]["text"]

    refused = {
        "refusal": "unattended_no_person",
        "connector": "fixture-value-command",
        "connector_name": "Fixture Value",
        "message": "Nobody is there.",
    }
    row = connector_offer.present(args, refused, refused)
    outcome = next(b for b in row["blocks"] if b["id"] == "outcome")
    assert (outcome["text"], outcome["severity"]) == ("Nobody is there.", "warning")
    assert (row["summary"], row["status"]) == ("Not offered", "degraded")
    assert "unattended_no_person" not in str(row), "the typed code stays in technical details"
