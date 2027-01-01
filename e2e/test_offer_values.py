"""Journey: the agent offers a connector with a value, and one click of Add starts it.

The agent needs a connector whose command is a program on this computer. It offers the
connector with the program's path as a value. The person's card shows the path already
filled in; they press Add without typing anything (the card sends back only what a person
changed). Nothing starts a server while the card waits. After Add the server runs with
that program and the agent's next steps call it. The fixture server records every start it
makes with the Python it runs under, so "with that value" and "no start before Add" are
read from what the servers themselves wrote: every start, however many the join makes,
ran with the offered program.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import BUSY, Clio, tool_parts, tool_turn, wait_for

pytestmark = pytest.mark.e2e

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
CONNECTOR = "fixture-value-command"


def _pending_offer(clio: Clio, session_id: str) -> dict[str, Any] | None:
    body = clio.get(f"/v1/sessions/{session_id}/interactions")
    return next(
        (
            row
            for row in body["interactions"]
            if row["kind"] == "connector_setup" and row["status"] == "pending"
        ),
        None,
    )


def _report(parts: list[Any]) -> dict[str, Any]:
    """The fixture tool's JSON report from its result parts."""
    for part in parts:
        for text in [part.text or "", *(child.text or "" for child in part.content or [])]:
            if '"starts"' in text:
                return json.loads(text[text.find("{") : text.rfind("}") + 1])
    raise AssertionError("no tool result carried the fixture's report")


# Measured at about 140 to 215 s: a real server boots (about 40 s), then the fixture starts
# three times through the write fence (each cold launch takes 10 to 25 s on Windows) and the
# join waits on the first. The default limit is far below that; this leaves 2x headroom.
@pytest.mark.timeout(480)
def test_a_value_reaches_the_server_it_starts_with(own_clio: Callable[..., Clio]) -> None:
    program = sys.executable
    clio = own_clio(
        extra_env={
            "CLIO_CONNECTOR_CATALOG_DIRS": str(FIXTURES / "connectors"),
            "CLIO_CONNECTOR_FIXTURE_PYTHON": program,
            "CLIO_CONNECTOR_FIXTURE_DIR": str(FIXTURES),
        }
    )
    offer: dict[str, Any] = {
        "plugin": CONNECTOR,
        "reason": "The task needs the fixture connector, run by this Python.",
        "required": True,
    }
    offer["values"] = {"program": program}
    clio.model.play(
        [
            *tool_turn(
                "use the fixture connector",
                "offer_plugin",
                offer,
                say="Offering the connector.",
                then="unused",
            )[:1],
            {
                "when": {"after_tool": "offer_plugin"},
                "reply": {
                    "text": "Loading its tool.",
                    "calls": [
                        {
                            "name": "search_tools",
                            "arguments": {"query": "+fixture_started fixture_started"},
                        }
                    ],
                },
            },
            {
                "when": {"after_tool": "search_tools"},
                "reply": {
                    "text": "Calling it.",
                    "calls": [{"name": "fixture_started", "arguments": {}}],
                },
            },
            {"when": {"after_tool": "fixture_started"}, "reply": {"text": "It answered."}},
        ]
    )
    clio.start()
    starts_file = clio.workspace / ".fixture-starts"
    with clio.client() as client:
        # A person's conversation (the library's own session() is a script run), with
        # tool calls allowed so only the offer asks anything.
        sid = client.sessions.create(title="Offer", approval_mode="bypass").id
        client.messages.post(sid, "Please use the fixture connector.")
        try:
            card = wait_for(lambda: _pending_offer(clio, sid), 240, "the offer card", step=1.0)
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")

        need = card["payload"]["missing"][0]
        assert need["key"] == "program"
        assert need.get("offered") == program
        assert not starts_file.exists(), "a server started while the card waited"

        # The card sends back only what a person changed: nothing, the value was offered.
        answered = httpx.post(
            f"{clio.url}/v1/sessions/{sid}/interactions/{card['id']}/respond",
            json={"action": "submit", "values": {}},
            headers=clio._headers(),
            timeout=120.0,
        )
        assert answered.status_code == 200, answered.text
        try:
            wait_for(lambda: client.sessions.get(sid).status not in BUSY, 300, "the turn", 1.0)
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")
        messages = client.messages.list(sid)
        # The value lives in this conversation only (Save as default was left off): the
        # conversation has nothing left to ask and sees the connector ready, while the
        # person's own view of it still needs the value, in words and without an error.
        assert _pending_offer(clio, sid) is None, "a setup card asked again for the same value"
        here = clio.get(f"/v1/connectors/{CONNECTOR}?session_id={sid}")
        assert here["state"]["status"] == "ready", here["state"]
        elsewhere = clio.get(f"/v1/connectors/{CONNECTOR}")
        assert elsewhere["state"]["status"] == "needs", elsewhere["state"]
        assert elsewhere["state"]["needs"] == ["program"]
        assert elsewhere["state"]["error"] is None

    assert tool_parts(messages, "offer_plugin"), f"the agent never offered{clio.explain()}"
    started = tool_parts(messages, "fixture_started")
    assert started, f"the connector's tool was not called{clio.explain()}"
    try:
        report = _report(started)
    except AssertionError as exc:
        pytest.fail(f"{exc}{clio.explain()}")
    assert Path(report["program"]).resolve() == Path(program).resolve()
    recorded = starts_file.read_text(encoding="utf-8").splitlines()
    ran_under = [Path(line.split(" ", 1)[1]).resolve() for line in recorded]
    assert recorded and set(ran_under) == {Path(program).resolve()}, recorded
