"""Journey: a plugin uses the person's sign-in with a service, and never has it.

The person has saved a connection. They read on the plugin's card which one it uses and where,
and trust it. When the agent's tool needs a key of the plugin's own they are asked for it there:
"Not now" first, then they give it, and the tool goes on and posts to the service. Another host is
asked about, and gets no sign-in. Neither key is in anything CLIO keeps, shows or sends.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from conftest import REPO, Clio, tool_turn, wait_for

from tests.fixtures.protected_service import protected_service, shelf_plugin

pytestmark = pytest.mark.e2e

SAVED = "ndp-t0ken-of-the-person"
DESK = "desk-k3y-of-the-person"
#: The tool name of the question for a sign-in.
KEY = "plugin_sign_in"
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

            heard: list[str] = []

            def listen(path: str) -> None:
                """Keep what an app is sent, until the server stops."""
                with (
                    contextlib.suppress(httpx.HTTPError),
                    httpx.stream(
                        "GET", clio.url + path, headers=clio._headers(), timeout=None
                    ) as stream,
                ):
                    heard.extend(stream.iter_text())

            for path in ("/v1/events", f"/v1/sessions/{sid}/events"):
                threading.Thread(target=listen, args=(path,), daemon=True).start()

            def allow(card: dict[str, Any]) -> None:
                with clio.client() as client:
                    client.permissions.respond(card["id"], "allow")

            def turn(
                said: str,
                tool: str,
                args: dict[str, Any],
                answer: Callable[[dict[str, Any]], None] = allow,
            ) -> tuple[str, list[dict]]:
                """What the agent was told, and the cards the person answered."""
                clio.model.play(tool_turn(said, tool, args, say="On it.", then="{{tool_result}}"))
                shown: list[dict[str, Any]] = []
                with clio.client() as client:
                    before = len(client.messages.list(sid))
                    client.messages.post(sid, said)

                    def ended() -> bool:
                        query = f"/v1/permissions?session_id={sid}&status=pending"
                        for card in clio.get(query)["permissions"]:
                            shown.append(card)
                            (answer if card["tool_call"]["tool_name"] == KEY else allow)(card)
                        return (
                            len(client.messages.list(sid)) > before + 1
                            and client.sessions.get(sid).status == "idle"
                        )

                    wait_for(ended, 200, f"the turn {said!r}")
                    last = [m for m in client.messages.list(sid) if m.role == "assistant"]
                    return max(last, key=lambda m: str(m.created_at)).text(), shown

            # The key it lacks is asked for by its name, and the service is not asked without it.
            def later(card: dict[str, Any]) -> None:
                http.post(f"/v1/permissions/{card['id']}", json={"action": "deny"})

            told, cards = turn("put a lamp there", "put_on_shelf", {"item": "a lamp"}, later)
            (asked,) = [card for card in cards if card["tool_call"]["tool_name"] == KEY]
            assert asked["title"] == "Give Shelf your Desk key"
            assert (
                asked["tool_call"]["input"]["sign_in"]["description"] == "The desk gives it to you"
            )
            assert "no key was given" in told and not service.asked, told + clio.explain()

            refused = http.put(f"{rows}/desk", json={"secret": "two\nlines"})
            assert refused.status_code == 422 and "two" not in refused.text
            assert http.put(f"{rows}/reader", json={"secret": "x"}).status_code == 409

            def give(_card: dict[str, Any]) -> None:
                """Giving it is the answer: the tool that waits goes on."""
                given = http.put(f"{rows}/desk", json={"secret": DESK})
                assert given.status_code == 200 and DESK not in given.text

            told, cards = turn("now put a lamp there", "put_on_shelf", {"item": "a lamp"}, give)
            assert [card["tool_call"]["tool_name"] for card in cards].count(KEY) == 1, cards
            assert reviewed()[1] == {"reader": "ready", "desk": "ready"}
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
            spoken.append(http.get(f"/v1/permissions?session_id={sid}").text)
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
    assert KEY in "".join(heard) and KEY in spoken[-1], "the question was not among what was read"
    for text in (*sent, *spoken, journal, "".join(heard)):
        assert SAVED not in text and DESK not in text
