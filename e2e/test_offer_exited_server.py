"""Journey: a program the person's card names exits at once, after the connector worked.

The connector was offered with a Python that runs the fixture server, so its tools were
listed once. In another conversation the agent offers it with a program that exits at once
and is no MCP server. That conversation's server never starts, so the connector is not
ready there: the offer's result and the conversation's connector row say it is not
reachable and why (the exit code), and the connector's tool, listed once with other values,
is not handed to the agent as if it ran. Nothing waits on a process that is gone.
"""

from __future__ import annotations

import shutil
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
FIRST = "use the fixture connector once"
SECOND = "use the fixture connector again"


def _exits_at_once() -> str:
    """A program that exits at once, prints nothing and opens no window."""
    found = shutil.which("where.exe") if sys.platform == "win32" else shutil.which("true")
    assert found, "no program that exits at once on this machine"
    return found


def _offer(program: str) -> dict[str, Any]:
    return {
        "plugin": CONNECTOR,
        "reason": "The task needs the fixture connector.",
        "required": True,
        "values": {"program": program},
    }


def _pending(clio: Clio, sid: str) -> dict[str, Any] | None:
    rows = clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
    return next(
        (r for r in rows if r["kind"] == "connector_setup" and r["status"] == "pending"), None
    )


def _answer(clio: Clio, sid: str) -> None:
    card = wait_for(lambda: _pending(clio, sid), 240, "the offer card", step=1.0)
    answered = httpx.post(
        f"{clio.url}/v1/sessions/{sid}/interactions/{card['id']}/respond",
        json={"action": "submit", "values": {}},
        headers=clio._headers(),
        timeout=300.0,
    )
    assert answered.status_code == 200, answered.text


def _told(messages: Any, tool: str, marker: str) -> str:
    """The text of ``tool``'s result that holds ``marker`` (stored results are cut short)."""
    for part in tool_parts(messages, tool):
        for text in [part.text or "", *(child.text or "" for child in part.content or [])]:
            if marker in text:
                return text
    return ""


# Two conversations, each with a join through the write fence, after a server boot.
@pytest.mark.timeout(900)
def test_a_server_that_exits_at_once_is_not_ready_and_its_call_fails(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio(
        extra_env={
            "CLIO_CONNECTOR_CATALOG_DIRS": str(FIXTURES / "connectors"),
            "CLIO_CONNECTOR_FIXTURE_PYTHON": sys.executable,
            "CLIO_CONNECTOR_FIXTURE_DIR": str(FIXTURES),
        }
    )
    clio.model.play(
        [
            *tool_turn(FIRST, "offer_plugin", _offer(sys.executable), say="Offering.", then="x")[
                :1
            ],
            *tool_turn(SECOND, "offer_plugin", _offer(_exits_at_once()), say="Offering.", then="x")[
                :1
            ],
            {"when": {"user": SECOND, "after_tool": "offer_plugin"}, "reply": {"text": "Done."}},
            {"when": {"after_tool": "offer_plugin"}, "reply": {"text": "Done."}},
        ]
    )
    clio.start()
    with clio.client() as client:
        first = client.sessions.create(title="First", approval_mode="bypass").id
        client.messages.post(first, FIRST)
        _answer(clio, first)
        wait_for(lambda: client.sessions.get(first).status not in BUSY, 300, "first turn", 1.0)
        assert clio.get(f"/v1/connectors/{CONNECTOR}?session_id={first}")["state"]["status"] == (
            "ready"
        )

        second = client.sessions.create(title="Second", approval_mode="bypass").id
        client.messages.post(second, SECOND)
        _answer(clio, second)
        wait_for(lambda: client.sessions.get(second).status not in BUSY, 420, "second turn", 1.0)
        here = clio.get(f"/v1/connectors/{CONNECTOR}?session_id={second}")
        messages = client.messages.list(second)

    assert here["state"]["status"] == "unreachable", here["state"]
    assert "exited with code" in here["state"]["error"]["message"], here["state"]
    offered = _told(messages, "offer_plugin", '"already_on"')
    assert "The connector is not reachable: Server exited with code" in offered, offered
    # The tool of a server that did not start is not offered to the agent as if it ran.
    assert not tool_parts(messages, "fixture_started"), "a tool of the dead server was offered"
