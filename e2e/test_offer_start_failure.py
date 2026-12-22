"""Journey: a value the person changes on the offer card makes the server fail to start.

The agent offers a connector run by this Python; the person changes the program on the card
to an interpreter that has none of the server's packages. The server cannot start.
Both the agent (the offer's result) and the person (the conversation's connector row) are
told it is not reachable and why, in the process's own words, and no setup card waits.
"""

from __future__ import annotations

import os
import sys
import venv
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import BUSY, Clio, tool_parts, tool_turn, wait_for

pytestmark = pytest.mark.e2e

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
CONNECTOR = "fixture-value-command"


# A real server boots (about 40 s); the failing server is started by the join and checked
# once more for the reason, each through the write fence.
@pytest.mark.timeout(480)
def test_a_program_that_cannot_run_the_server_is_told_to_agent_and_person(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio(
        extra_env={
            "CLIO_CONNECTOR_CATALOG_DIRS": str(FIXTURES / "connectors"),
            "CLIO_CONNECTOR_FIXTURE_PYTHON": sys.executable,
            "CLIO_CONNECTOR_FIXTURE_DIR": str(FIXTURES),
        }
    )
    offer = {
        "plugin": CONNECTOR,
        "reason": "The task needs the fixture connector.",
        "required": True,
        "values": {"program": sys.executable},
    }
    clio.model.play(
        [
            *tool_turn(
                "use the fixture connector", "offer_plugin", offer, say="Offering.", then="x"
            )[:1],
            {"when": {"after_tool": "offer_plugin"}, "reply": {"text": "Done."}},
        ]
    )
    clio.start()
    # An interpreter that runs but has none of the server's packages: an empty environment.
    environment = clio.root / "bare-environment"
    venv.create(environment, with_pip=False)
    broken = str(environment / ("Scripts" if os.name == "nt" else "bin") / "python")
    with clio.client() as client:
        sid = client.sessions.create(title="Offer", approval_mode="bypass").id
        client.messages.post(sid, "Please use the fixture connector.")

        def pending() -> dict[str, Any] | None:
            rows = clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
            return next(
                (r for r in rows if r["kind"] == "connector_setup" and r["status"] == "pending"),
                None,
            )

        card = wait_for(pending, 240, "the offer card", step=1.0)
        answered = httpx.post(
            f"{clio.url}/v1/sessions/{sid}/interactions/{card['id']}/respond",
            json={"action": "submit", "values": {"program": broken}},
            headers=clio._headers(),
            timeout=300.0,
        )
        assert answered.status_code == 200, answered.text
        wait_for(lambda: client.sessions.get(sid).status not in BUSY, 300, "the turn", 1.0)
        assert pending() is None, "a setup card waits although the server did not start"
        here = clio.get(f"/v1/connectors/{CONNECTOR}?session_id={sid}")
        messages = client.messages.list(sid)

    assert here["state"]["status"] == "unreachable", here["state"]
    assert "exited with code" in here["state"]["error"]["message"], here["state"]
    told = ""  # the stored result text is cut short, so it is read as text, not as JSON
    for part in tool_parts(messages, "offer_plugin"):
        for text in [part.text or "", *(child.text or "" for child in part.content or [])]:
            if '"already_on"' in text:
                told = text
    assert told, "the offer's result was not found"
    assert "The connector is not reachable: Server exited with code" in told, told
