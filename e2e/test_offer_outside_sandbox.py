"""Journey: a connector that needs to run outside the sandbox is asked about when it is added.

The agent offers a connector whose entry declares that its server must run outside CLIO's
sandbox. The person presses Add. Before the connector's server is started or checked even
once, a second card asks whether it may run outside the sandbox; nothing has started while
the two cards wait. Another conversation that adds it meanwhile shows the same question, one
answer is for both, and a stopped one does not wait. Allowing it keeps the decision on the connector, and the server's first
start is the unconfined one. The fixture server records every start it makes, so "no start
before the answer" is read from what the servers wrote. A later turn-on asks nothing.

On Windows without its newer sandbox a connector whose program runs in no container of its own
shares its key with the agent's commands. That is asked about at the same place.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from conftest import BUSY, Clio, tool_parts, tool_turn, wait_for

pytestmark = pytest.mark.e2e

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
CONNECTOR = "fixture-outside"
SCOPES = ("connector_outside_sandbox", "connector_shared_sign_in")


def _pending(clio: Clio, session_id: str, *, question: bool) -> dict[str, Any] | None:
    """The pending offer card (``question`` false) or the outside-sandbox question."""
    if question:
        rows = clio.get(f"/v1/permissions?session_id={session_id}&status=pending")["permissions"]
        return next((r for r in rows if (r.get("consent") or {}).get("scope") in SCOPES), None)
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
        sids = [client.sessions.create(title="Offer", approval_mode="bypass").id for _ in range(3)]
        outcome: dict[str, httpx.Response] = {}

        # Add blocks until the second card is answered, so it is pressed on its own thread.
        def press_add(sid: str, card: str) -> None:
            outcome[sid] = httpx.post(
                f"{clio.url}/v1/sessions/{sid}/interactions/{card}/respond",
                json={"action": "submit", "values": {}},
                headers=clio._headers(),
                timeout=300.0,
            )

        cards, asked, adding = [], {}, {}
        try:
            for sid in sids:
                client.messages.post(sid, "Please use the fixture connector.")
                cards.append(
                    wait_for(
                        lambda sid=sid: _pending(clio, sid, question=False),
                        240,
                        "the offer card",
                        step=1.0,
                    )
                )
            assert not starts_file.exists(), "a server started while the offer card waited"
            # The same question in each conversation that needs its answer.
            for sid, card in zip(sids, cards, strict=True):
                adding[sid] = threading.Thread(target=press_add, args=(sid, card["id"]))
                adding[sid].start()
                asked[sid] = wait_for(
                    lambda sid=sid: _pending(clio, sid, question=True),
                    120,
                    "the question",
                    step=0.5,
                )
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")
        sid, other, stopped = sids
        question = asked[sid]
        assert len({row["shared_question"] for row in asked.values()}) == 1, asked
        assert not starts_file.exists(), "a server started before the question was answered"
        # Stopped there, it starts inside the sandbox, as after every question that ended unanswered.
        client.sessions.cancel(stopped)
        adding[stopped].join(timeout=60.0)
        assert not adding[stopped].is_alive(), "Stop did not end its wait"
        assert _pending(clio, sid, question=True) and _pending(clio, other, question=True)
        row = clio.get(f"/v1/connectors/{CONNECTOR}")
        assert row["outside_sandbox"]["decision"] is None
        assert "outside CLIO's sandbox" in question["summary"]

        clio.post(f"/v1/permissions/{asked[other]['id']}", {"action": "allow"})  # in either
        for one in (sid, other):
            adding[one].join(timeout=300.0)
            assert not adding[one].is_alive(), "Add never returned after the answer"
            assert outcome[one].status_code == 200, outcome[one].text
        assert _pending(clio, sid, question=True) is None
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


# Two servers' starts under the fence, as above.
@pytest.mark.timeout(480)
@pytest.mark.skipif(os.name != "nt", reason="only Windows' older fence has programs share one")
def test_a_connectors_key_is_shared_only_after_a_yes(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    key, catalog = "the-key-of-the-person", tmp_path / "catalog"
    catalog.mkdir()
    server = FIXTURES / "connector_fixture_server.py"
    (catalog / "bridge.cmd").write_text(
        f'@"{sys.executable}" -B "{server}" --mode secret\n', encoding="utf-8"
    )
    entry = {
        "id": "bridge",
        "name": "Bridge",
        "description": "A test connector whose program is a command file",
        "server": {
            "command": str(catalog / "bridge.cmd"),
            "args": [],
            "env": {"FIXTURE_TOKEN": "${need.token}"},
        },
        "needs": [{"key": "token", "kind": "secret", "label": "Access token"}],
    }
    (catalog / "connectors.yaml").write_text(yaml.safe_dump([entry]), encoding="utf-8")
    clio = own_clio(extra_env={"CLIO_CONNECTOR_CATALOG_DIRS": str(catalog)})
    offer = {"plugin": "bridge", "reason": "The task needs the bridge.", "required": True}
    play = tool_turn("use the bridge", "offer_plugin", offer, say="Offering it.", then="Done.")
    clio.model.play(play)
    clio.start()
    with clio.client() as client:
        sid = client.sessions.create(title="Offer", approval_mode="ask").id
        client.messages.post(sid, "Please use the bridge.")
        card = wait_for(lambda: _pending(clio, sid, question=False), 240, "the offer card", 1.0)
        outcome: dict[str, Any] = {}

        def press_add() -> None:
            outcome["response"] = httpx.post(
                f"{clio.url}/v1/sessions/{sid}/interactions/{card['id']}/respond",
                json={"action": "submit", "values": {"token": key}},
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
        assert question["consent"]["scope"] == "connector_shared_sign_in"
        assert "can read the key" in question["summary"] and key not in str(question)
        clio.post(f"/v1/permissions/{question['id']}", {"action": "allow"})
        adding.join(timeout=300.0)
        assert outcome["response"].status_code == 200, outcome["response"].text
        wait_for(lambda: client.sessions.get(sid).status not in BUSY, 300, "the turn", 1.0)
    row = clio.get("/v1/connectors/bridge")
    assert row["state"]["status"] == "ready", f"{row['state']}{clio.explain()}"
    log = clio.log_path().read_text(encoding="utf-8", errors="replace")
    assert "reason=sign_in_shared part=bridge/token" in log and key not in log, clio.explain()


@pytest.mark.timeout(480)
@pytest.mark.skipif(os.name != "nt", reason="only Windows' older fence has programs share one")
def test_a_server_of_mcp_yaml_gets_its_values_only_after_a_yes(
    own_clio: Callable[..., Clio],
) -> None:
    """The person wrote it by hand. They are asked with their next message, and once."""
    clio = own_clio()
    server = FIXTURES / "connector_fixture_server.py"
    lab = {
        "command": sys.executable,
        "args": ["-B", str(server), "--mode", "secret"],
        "env": {"FIXTURE_TOKEN": "the-key-of-the-person"},
    }
    (clio.home / "config").mkdir(parents=True, exist_ok=True)
    (clio.home / "config" / "mcp.yaml").write_text(
        yaml.safe_dump({"mcp_servers": {"lab": lab}}), encoding="utf-8"
    )
    for said in ("hello there", "hello again"):
        clio.model.play([{"when": {"user": said}, "reply": {"text": "Hello."}}])
    clio.start()
    started = "reason=sign_in_shared part=mcp.yaml:user:lab/FIXTURE_TOKEN"

    def log() -> str:
        return clio.log_path().read_text(encoding="utf-8", errors="replace")

    with clio.client() as client:
        sid = client.sessions.create(title="Lab", approval_mode="ask").id
        client.messages.post(sid, "hello there")
        try:
            question = wait_for(
                lambda: _pending(clio, sid, question=True), 240, "the question", step=0.5
            )
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")
        assert "the values you gave it (FIXTURE_TOKEN)" in question["summary"]
        assert started not in log(), "it had them before the answer"
        clio.post(f"/v1/permissions/{question['id']}", {"action": "allow"})
        wait_for(lambda: client.sessions.get(sid).status not in BUSY, 300, "the turn", 1.0)
        wait_for(lambda: started in log(), 120, f"its start{clio.explain()}", 1.0)
        client.messages.post(sid, "hello again")
        wait_for(lambda: len(client.messages.list(sid)) > 3, 300, "the answer", 1.0)
        assert _pending(clio, sid, question=True) is None
    assert "the-key-of-the-person" not in log()
