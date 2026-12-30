"""Journeys: what a person would have to trust, with nobody there and with them there.

A script's agent writes outside its folder and runs a command a plugin's behavior asks about.
By default both go on and the run's result lists them; a run that refuses stops each with a
typed reason. In a conversation a view's data function sends a ``POST``: the person is asked,
and it works after their yes. The model is told what to call, so these show the mechanism, not
the agent's judgement.
"""

from __future__ import annotations

import json
import secrets
import shutil
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import MODEL_ID, REPO, Clio, part_text, tool_parts, wait_for

from clio import HookEvent, LMStudio, Power, UnattendedTrust, hook
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent
from tests.fixtures.protected_service import protected_service, shelf_plugin

pytestmark = pytest.mark.e2e

SHELF = REPO / "tests" / "fixtures" / "plugins" / "shelf"
LISTING = '''
import json

from clio import view_data
from clio.host import HostError, PluginHost


@view_data("listing")
async def listing(request, host: PluginHost):
    """What the page asks for, sent as it says."""

    body = json.dumps({"item": request["item"]}) if "item" in request else ""
    try:
        answer = await host.web.request(request["to"], method=request["method"], body=body)
    except HostError as refused:
        return {"refused": str(refused.reason)}
    return {"items": answer.json()["items"]}
'''


@pytest.fixture
def outside() -> Iterator[Path]:
    """A folder in the home, since every tool may write the temporary folder."""

    folder = Path.home() / f"clio-e2e-trust-{secrets.token_hex(4)}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


def _call(user: str, step: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    calls = [{"name": name, "arguments": arguments}]
    return {"when": {"user": user, "step": step}, "reply": {"text": "On it.", "calls": calls}}


# Boots its own server (clio-core daemon included) and runs two scripts' agents.
@pytest.mark.timeout(900)
def test_a_script_accepts_and_lists_it_or_refuses(
    own_clio: Callable[..., Clio], outside: Path
) -> None:
    clio = own_clio()
    clio.start()

    @hook("tool_call", tools="shell_bash", title="Ask before building", may=[Power.ask])
    def asks(_event: HookEvent) -> Any:
        return hook.ask("Build it?")

    class Carpenter(StandardAgent):
        """Builds what it is told to."""

        hooks = [asks]

    ask = "build it there"
    clio.model.play(
        [
            _call(ask, 0, "shell_bash", {"command": "echo built > built.txt"}),
            _call(ask, 1, "fs_write_file", {"path": str(outside / "a.txt"), "content": "x"}),
            {"when": {"user": ask, "step": 2}, "reply": {"text": "Done."}},
        ]
    )
    target = Remote(clio.url, token=clio.token)
    run: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    run["model"] = LMStudio(MODEL_ID)
    try:
        result = Carpenter.run("Please build it there.", **run)
        assert result.status == "completed", f"{result.error}{clio.explain()}"
        assert (clio.workspace / "built.txt").exists() and (outside / "a.txt").exists()
        listed = [(row["about"], row["answer"]) for row in result.unattended_answers]
        assert listed == [("hook", "accept"), ("folder", "accept")], f"{listed}{clio.explain()}"
        assert result.unattended_answers[0]["question"] == "Build it?"
        assert result.unattended_answers[1]["subject"] == str(outside)
        assert result.settings["unattended_trust"].value == "accept"

        (clio.workspace / "built.txt").unlink()
        (outside / "a.txt").unlink()
        refused = Carpenter.run(
            "Please build it there.", unattended_trust=UnattendedTrust.refuse, **run
        )
        assert refused.status == "completed", f"{refused.error}{clio.explain()}"
        assert not (clio.workspace / "built.txt").exists() and not (outside / "a.txt").exists()
        assert [row["answer"] for row in refused.unattended_answers] == ["refuse", "refuse"]
        messages = shared_client(target).messages.list(refused.session_id)
        for tool in ("shell_bash", "fs_write_file"):
            told = " ".join(part_text(part) for part in tool_parts(messages, tool))
            assert "unattended_trust_refused" in told, told + clio.explain()
    finally:
        shared_client(target).close()


# Boots its own server (clio-core daemon included); no turn runs.
@pytest.mark.timeout(600)
def test_a_views_post_is_asked_about_and_works_after_a_yes(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    clio.start()
    with protected_service() as service, protected_service() as other:
        folder = shelf_plugin(SHELF, clio.root, service.host)
        Path(folder, "ai.iowarp.clio", "data", "listing.py").write_text(LISTING, encoding="utf-8")
        manifest = json.loads((folder / "plugin.json").read_text(encoding="utf-8"))
        viewer = {"id": "file", "title": "Shelf", "page": "views/shelf.html", "files": ["*.shelf"]}
        manifest["extensions"]["ai.iowarp.clio"]["viewers"] = [viewer]
        (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
        market = clio.post("/v1/plugins/marketplaces", {"source": str(folder)}, timeout=120.0)
        name = market["marketplace"]
        trusted = clio.post(f"/v1/plugins/marketplaces/{name}/trust", timeout=120.0)
        assert not trusted["diagnostics"], trusted
        sid = clio.post("/v1/sessions", {"workspace_id": "ws_default", "approval_mode": "ask"})[
            "id"
        ]
        openings = "/v1/workspaces/ws_default/views/openings"
        with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120.0) as http:
            joined = http.patch(f"/v1/sessions/{sid}/agent", json={"add": ["shelf"]})
            assert joined.status_code == 200, joined.text

            def opened(**what: Any) -> str:
                body = {"engine": {"name": "chromium", "version": "158.0.8127.88"}, **what}
                made = http.post(openings, json=body)
                assert made.status_code < 300, made.text
                return f"{openings}/{made.json()['id']}"

            def read(view: str, args: dict[str, Any], got: list[Any]) -> threading.Thread:
                def ask() -> None:
                    answer = httpx.post(
                        f"{clio.url}{view}/data/listing",
                        json={"args": args},
                        headers=clio._headers(),
                        timeout=200.0,
                    )
                    got.append(answer.json())

                thread = threading.Thread(target=ask)
                thread.start()
                return thread

            # Its sign-in's own host is read without a question; a POST there is one.
            view, got = opened(view="shelf/shelf", placement="tab", session_id=sid), list[Any]()
            there = f"http://{service.host}/items"
            read(view, {"to": there, "method": "GET"}, got).join(120)
            assert got == [{"items": ["a book"]}], str(got) + clio.explain()
            sent = {"to": there, "method": "POST", "item": "a lamp"}
            waiting = read(view, sent, got)
            query = f"/v1/permissions?session_id={sid}&status=pending"
            card = wait_for(lambda: clio.get(query)["permissions"], 60, "the question")[0]
            assert card["consent"]["method"] == "POST" and service.host in card["title"], card
            assert len(service.asked) == 1, "it was sent before the person answered"
            clio.post(f"/v1/permissions/{card['id']}", {"action": "allow"})
            waiting.join(120)
            assert got[1:] == [{"items": ["a book", "a lamp"]}], str(got) + clio.explain()
            read(view, {**sent, "item": "a cup"}, got).join(120)
            assert got[2]["items"][-1] == "a cup" and not clio.get(query)["permissions"]

            # Outside a conversation the question is above the view, with the same answer.
            got.clear()
            (clio.workspace / "a.shelf").write_text("a shelf", encoding="utf-8")
            file = {"kind": "workspace_file", "path": "a.shelf"}
            page = opened(view="shelf/file", placement="viewer", session_id=None, file=file)
            waiting = read(page, {"to": f"http://{other.host}/items", "method": "GET"}, got)

            def question() -> dict[str, Any] | None:
                rows = clio.get("/v1/events?limit=500")["events"]
                asked = [row["payload"] for row in rows if row["type"] == "view.host.requested"]
                return asked[-1] if asked else None

            asked = wait_for(question, 60, "the question above the view")
            assert asked["host"] == other.host and not other.asked, asked
            said = http.post(f"{page}/hosts", json={"host": other.host, "allow": True})
            assert said.status_code == 204, said.text
            waiting.join(120)
            assert got == [{"items": ["a book"]}], str(got) + clio.explain()
