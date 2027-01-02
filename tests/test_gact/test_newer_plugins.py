"""A home whose plugins are newer than its CLIO: the server answers, and says which plugin needs
a newer one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.plugins import marketplace_updates
from clio_agent.plugins.service import PluginService
from tests.test_plugins.helpers import plugin, write

AGENT = """
    from clio import Agent


    class Lab(Agent):
        "A lab assistant."

        id = "lab"
        version = "1.0.0"
        plugins = ["good", "newer", "leans"]
"""

#: What every new conversation has too.
SCIENCE_MODE = ("scientific-method", "science-log")


def test_a_marketplace_newer_than_the_server_sets_aside_only_what_it_cannot_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    market, now = tmp_path / "market", marketplace_updates.current_clio_version()
    index = {"name": "clio", "min_clio_version": "99.1"}
    write(market / "ai.iowarp.clio" / "marketplace.json", json.dumps(index))
    write(market / "agents" / "lab.py", AGENT)
    for name in ("good", "other", *SCIENCE_MODE):
        plugin(market / "plugins", name, ext={"network": []})
    plugin(market / "plugins", "newer", ext={"teleports": True})
    plugin(market / "plugins", "leans", ext={"requires": ["newer"]})

    monkeypatch.setenv("CLIO_DEFAULT_MARKETPLACE", str(market))
    app = build_app(sessions_path=tmp_path / "sessions.json")
    server = TestClient(app, base_url="http://127.0.0.1:17800")
    store = plugin_service(app).store

    def start() -> None:
        """What a server does with its marketplace as it starts."""
        service = PluginService(store, default_marketplace=True)
        service.ready()
        assert service.ready_error is None

    def agent(sid: str) -> tuple[set[str], dict[str, dict[str, Any]], str]:
        """Its plugins, those it goes without, and where ``good`` is."""
        row = server.get(f"/v1/sessions/{sid}/agent").raise_for_status().json()["resolution"]
        pinned = plugin_service(app).pinned(row["digest"])
        assert pinned is not None
        roots = {it["id"]: it["root"] for it in pinned.plugins if it["marketplace"] == "clio"}
        return (
            set(roots) - set(SCIENCE_MODE),
            {it["id"]: it for it in pinned.removed},
            roots["good"],
        )

    start()
    created = server.post("/v1/sessions", json={"title": "t", "agent": {"id": "clio/lab"}})
    assert created.status_code == 200, created.text
    sid = created.json()["id"]
    has, without, first = agent(sid)
    assert has == {"good"}
    assert without["newer"]["reason"] == "plugin_needs_newer_clio"
    assert "99.1" in without["newer"]["message"] and now in without["newer"]["message"]
    assert (without["leans"]["reason"], without["leans"]["because"]) == ("cascade", "newer")
    (listed,) = server.get("/v1/plugins/marketplaces").json()["marketplaces"]
    assert [(row["plugin"], row["code"]) for row in listed["diagnostics"]] == [
        ("newer", "plugin_needs_newer_clio")
    ]

    # An update that changes none of the conversation's plugins moves its pin to the new copies.
    # While it did not, every look at the conversation pinned it again, within the last one.
    write(market / "plugins" / "other" / "NOTES.md", "New.")
    start()
    has, _without, moved = agent(sid)
    assert has == {"good"} and moved != first and agent(sid)[2] == moved

    # What a newer CLIO stored is read again at the start, and what the person set is kept.
    store.approve_host("clio", "good", "tiles.example.org")
    with store.changing() as state:
        state["marketplaces"]["clio"]["read_by"] = "99.1"
        state["plugins"]["clio/good"]["skills"] = [{"id": "s", "path": "s", "invented": 1}]
        state["agents"]["clio/lab"] |= {"checksum": "of another form"}
    start()
    assert agent(sid)[0] == {"good"}
    assert store.approved_hosts("clio", "good") == ("tiles.example.org",)

    # The CLIO that can read the plugin does so at its start, and the conversation gets it.
    monkeypatch.setattr(marketplace_updates, "current_clio_version", lambda: "99.1")
    plugin(Path(store.marketplaces()["clio"]["snapshot"]) / "plugins", "newer", ext={})
    start()
    has, without, _root = agent(sid)
    assert has == {"good", "newer", "leans"} and not without
