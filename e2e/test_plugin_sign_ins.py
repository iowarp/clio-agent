"""Journey: a plugin uses the person's sign-in with a service, and never has it.

The person has saved a connection. They read on the plugin's card which one it uses and where,
trust it, and give it a key of its own. The agent's tool then posts to the service. Another
host is asked about, and gets no sign-in. Neither key is in anything CLIO keeps or shows.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from conftest import REPO, Clio, tool_turn, wait_for

from tests.fixtures.protected_service import protected_service, shelf_plugin

pytestmark = pytest.mark.e2e

SAVED = "ndp-t0ken-of-the-person"
DESK = "desk-k3y-of-the-person"
SHELF = REPO / "tests" / "fixtures" / "plugins" / "shelf"
SAVE = """
import sys
from datetime import UTC, datetime
from clio_schemas.vault import Bearer, Credential, SignedInOrigin, Upkeep
from clio_agent.vault import get_vault
get_vault().put(Credential(id="ndp/ada", provider="ndp", kind="oauth", account="ada",
    secret=Bearer(token=sys.stdin.read()), upkeep=Upkeep.NOTHING, origin=SignedInOrigin(),
    updated_at=datetime.now(UTC)))
"""


# Boots its own server (clio-core daemon included) and runs four turns.
@pytest.mark.timeout(900)
def test_a_plugin_uses_a_sign_in_it_never_has(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    clio.extra_env["CLIO_SECRET_STORE"] = "file"
    subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", SAVE],
        input=SAVED,
        env=clio.env(),
        text=True,
        check=True,
        timeout=120,
    )
    clio.start()
    with protected_service(x_desk_key=DESK) as service, protected_service() as other:
        folder = shelf_plugin(SHELF, clio.root, service.host)
        market = clio.post("/v1/plugins/marketplaces", {"source": str(folder)}, timeout=120.0)
        name = market["marketplace"]
        rows = f"/v1/plugins/{name}/shelf/sign-ins"

        def reviewed() -> tuple[dict[str, Any], dict[str, Any]]:
            """The card's line of each sign-in, and its state."""
            (row,) = clio.get(f"/v1/plugins/{name}/review", timeout=120.0)["cards"]
            lines = {line["name"]: line for line in row["card"]["lines"] if "hosts" in line}
            return lines, {sign_in["name"]: sign_in["state"] for sign_in in row["sign_ins"]}

        lines, states = reviewed()
        reader = lines["reader"]
        assert reader["connection_title"] == "National Data Platform" and reader["views"]
        assert reader["hosts"] == lines["desk"]["hosts"] == [service.host]
        assert states == {"reader": "ready", "desk": "needs_secret"}

        trusted = clio.post(f"/v1/plugins/marketplaces/{name}/trust", timeout=120.0)
        assert not trusted["diagnostics"], trusted
        created = {"workspace_id": "ws_default", "approval_mode": "ask"}
        sid = clio.post("/v1/sessions", created)["id"]
        with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120.0) as http:
            joined = http.patch(f"/v1/sessions/{sid}/agent", json={"add": ["shelf"]})
            assert joined.status_code == 200, joined.text

            def turn(said: str, tool: str, args: dict[str, Any]) -> tuple[str, list[dict]]:
                """What the agent was told, and the cards the person said yes to."""
                clio.model.play(tool_turn(said, tool, args, say="On it.", then="{{tool_result}}"))
                shown: list[dict[str, Any]] = []
                with clio.client() as client:
                    before = len(client.messages.list(sid))
                    client.messages.post(sid, said)

                    def ended() -> bool:
                        query = f"/v1/permissions?session_id={sid}&status=pending"
                        for card in clio.get(query)["permissions"]:
                            shown.append(card)
                            client.permissions.respond(card["id"], "allow")
                        return (
                            len(client.messages.list(sid)) > before + 1
                            and client.sessions.get(sid).status == "idle"
                        )

                    wait_for(ended, 200, f"the turn {said!r}")
                    last = [m for m in client.messages.list(sid) if m.role == "assistant"]
                    return max(last, key=lambda m: str(m.created_at)).text(), shown

            # The key it lacks is said by its name, and the service is not asked without it.
            told, _ = turn("put a lamp there", "put_on_shelf", {"item": "a lamp"})
            assert "Desk key" in told and not service.asked, told + clio.explain()

            refused = http.put(f"{rows}/desk", json={"secret": "two\nlines"})
            assert refused.status_code == 422 and "two" not in refused.text
            assert http.put(f"{rows}/reader", json={"secret": "x"}).status_code == 409
            given = http.put(f"{rows}/desk", json={"secret": DESK})
            assert given.status_code == 200 and DESK not in given.text
            assert reviewed()[1] == {"reader": "ready", "desk": "ready"}

            told, _ = turn("now put a lamp there", "put_on_shelf", {"item": "a lamp"})
            assert "a lamp" in told and "[sign-in]" in told, told + clio.explain()
            assert [path for path, _ in service.asked] == ["POST /items"]
            assert service.asked[0][1]["x-desk-key"] == DESK
            assert "authorization" not in service.asked[0][1]

            # Its sign-in goes nowhere else; another host is asked about, then gets none.
            elsewhere = {"address": f"http://{other.host}/items"}
            told, cards = turn("take it elsewhere", "carry_elsewhere", elsewhere)
            assert f"is for {service.host}" in told and not other.asked, told
            told, cards = turn("look elsewhere", "look_elsewhere", elsewhere)
            asked = [card for card in cards if (card.get("consent") or {}).get("host")]
            assert [card["consent"]["host"] for card in asked] == [other.host], cards
            assert "a book" in told and len(other.asked) == 1, told + clio.explain()
            assert SAVED not in str(other.asked) and DESK not in str(other.asked)

            opened = http.post(
                "/v1/workspaces/ws_default/views/openings",
                json={
                    "view": "shelf/shelf",
                    "placement": "tab",
                    "session_id": sid,
                    "engine": {"name": "chromium", "version": "158.0.8127.88"},
                },
            )
            assert opened.status_code < 300, opened.text
            page = f"{clio.url}/v1/views/{opened.json()['id']}/page/"
            sent = [httpx.get(page + file).text for file in ("shelf.html", "shelf.js")]
            spoken = [http.get(f"/v1/sessions/{sid}/{part}").text for part in ("messages", "agent")]
        journal = json.dumps(clio.model.requests(), default=str)
        clio.stop()

    vault = clio.home / "config" / "storage-auth"
    held = {
        key: [
            path
            for path in clio.root.rglob("*")
            if path.is_file() and key.encode() in path.read_bytes()
        ]
        for key in (SAVED, DESK)
    }
    # The vault has each once, and no other file: no log, trace, transcript or record.
    assert all(
        paths and {p.is_relative_to(vault) for p in paths} == {True} for paths in held.values()
    ), held
    for text in (*sent, *spoken, journal):
        assert SAVED not in text and DESK not in text
