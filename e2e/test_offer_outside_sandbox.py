"""Journey: a connector that needs to run outside the sandbox is asked about when it is added.

The agent offers a connector whose entry declares that its server must run outside CLIO's
sandbox. The person presses Add. Before the connector's server is started or checked even
once, a second card asks whether it may run outside the sandbox; nothing has started while
the two cards wait. Allowing it keeps the decision on the connector, and the server's first
start is the unconfined one. The fixture server records every start it makes, so "no start
before the answer" is read from what the servers wrote. A later turn-on asks nothing.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import BUSY, Clio, tool_parts, tool_turn, wait_for

pytestmark = pytest.mark.e2e

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
CONNECTOR = "fixture-outside"
SCOPE = "connector_outside_sandbox"


def _pending(clio: Clio, session_id: str, *, question: bool) -> dict[str, Any] | None:
    """The pending offer card (``question`` false) or the outside-sandbox question."""
    if question:
        rows = clio.get(f"/v1/permissions?session_id={session_id}&status=pending")["permissions"]
        return next((r for r in rows if (r.get("consent") or {}).get("scope") == SCOPE), None)
    body = clio.get(f"/v1/sessions/{session_id}/interactions")
    return next(
        (
            row
            for row in body["interactions"]
            if row["kind"] == "connector_setup" and row["status"] == "pending"
        ),
        None,
    )


# A real server boots (about 40 s), then the fixture starts through the write fence or
# outside it (a cold launch takes 10 to 25 s on Windows) for the join and the check.
@pytest.mark.timeout(480)
def test_the_outside_sandbox_question_comes_at_add_before_any_start(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio(
        extra_env={
            "CLIO_CONNECTOR_CATALOG_DIRS": str(FIXTURES / "connectors"),
            "CLIO_CONNECTOR_FIXTURE_PYTHON": sys.executable,
            "CLIO_CONNECTOR_FIXTURE_DIR": str(FIXTURES),
        }
    )
    offer = {"plugin": CONNECTOR, "reason": "The task needs the fixture connector."}
    clio.model.play(
        [
            *tool_turn(
                "use the fixture connector",
                "offer_plugin",
                {**offer, "required": True},
                say="Offering the connector.",
                then="unused",
            )[:1],
            {
                "when": {"after_tool": "offer_plugin"},
                "reply": {"text": "Done."},
            },
        ]
    )
    clio.start()
    assert clio.get("/v1/system/sandbox").get("active") is True, "the OS fence is not active"
    starts_file = clio.workspace / ".fixture-starts"
    with clio.client() as client:
        waits = {"settings": {"trust.unattended": "ask"}}
        sid = client.sessions.create(title="Offer", approval_mode="bypass", fields=waits).id
        client.messages.post(sid, "Please use the fixture connector.")
        try:
            card = wait_for(
                lambda: _pending(clio, sid, question=False), 240, "the offer card", step=1.0
            )
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")
        assert not starts_file.exists(), "a server started while the offer card waited"

        # Add blocks until the second card is answered, so it is pressed on its own thread.
        outcome: dict[str, Any] = {}

        def press_add() -> None:
            outcome["response"] = httpx.post(
                f"{clio.url}/v1/sessions/{sid}/interactions/{card['id']}/respond",
                json={"action": "submit", "values": {}},
                headers=clio._headers(),
                timeout=300.0,
            )

        adding = threading.Thread(target=press_add)
        adding.start()
        try:
            question = wait_for(
                lambda: _pending(clio, sid, question=True), 120, "the question", step=0.5
            )
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")
        assert not starts_file.exists(), "a server started before the question was answered"
        row = clio.get(f"/v1/connectors/{CONNECTOR}")
        assert row["outside_sandbox"]["decision"] is None
        assert "outside CLIO's sandbox" in question["summary"]

        clio.post(f"/v1/permissions/{question['id']}", {"action": "allow"})
        adding.join(timeout=300.0)
        assert not adding.is_alive(), "Add never returned after the answer"
        assert outcome["response"].status_code == 200, outcome["response"].text
        try:
            wait_for(lambda: client.sessions.get(sid).status not in BUSY, 300, "the turn", 1.0)
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")
        row = clio.get(f"/v1/connectors/{CONNECTOR}")
        assert row["outside_sandbox"]["decision"] == "allow", row["outside_sandbox"]
        assert row["state"]["status"] == "ready", row["state"]
        assert starts_file.exists(), "the server never started after the allow"

        # Turning it off and on again asks nothing: the decision is kept.
        clio.post(f"/v1/connectors/{CONNECTOR}/disable")
        clio.post(f"/v1/connectors/{CONNECTOR}/enable", timeout=120.0)
        assert _pending(clio, sid, question=True) is None
        messages = client.messages.list(sid)

    assert tool_parts(messages, "offer_plugin"), f"the agent never offered{clio.explain()}"
