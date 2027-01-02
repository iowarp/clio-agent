"""A home that a newer CLIO used: the server answers, says what needs a newer one, and leaves
what that one stored as it is."""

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

RULE = {"scope": "workspace", "scope_id": "*"}
RULES = [
    {**RULE, "action": "allow", "tool_name_pattern": "shell_bash", "only_on": "lab-pc"},
    {**RULE, "action": "deny", "tool_name_pattern": "fs_write_file", "only_on": "lab-pc"},
    {**RULE, "action": "allow", "kind": "fs_read", "path_pattern": "~/.ssh", "only_on": "lab-pc"},
]
COMPUTER = {"id": "lab", "label": "Lab", "kind": "ssh", "ssh": {"host": "lab"}, "seat": 4}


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

    space = {"id": "ws_default", "name": "A", "root_path": str(tmp_path / "a"), "seat": 4}
    stored: dict[str, dict[str, Any]] = {
        "permission_policies.json": {"policies": RULES},
        "workspaces.json": {"workspaces": [space]},
        "infrastructure.json": {"schema_version": 1, "targets": {"lab": COMPUTER}},
    }
    for name, body in stored.items():
        write(tmp_path / name, json.dumps(body))
    write(tmp_path / "schedules.json", "{not JSON")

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

    # This CLIO reads for itself what a newer one stored, and the store keeps it as it was, also
    # after the person trusts something of it here.
    store.approve_host("clio", "good", "tiles.example.org")
    with store.changing() as state:
        state["marketplaces"]["clio"]["read_by"] = "99.1"
        good = state["plugins"]["clio/good"]
        good["skills"] = [{"id": "s", "path": "s", "invented": 1}]
        state["plugins"]["clio/newer"] = good | {"id": "newer", "skills": []}
        state["agents"]["clio/lab"] |= {"checksum": "of another form"}
    newer = {table: store.read_state()[table] for table in ("plugins", "agents")}
    start()
    has, without, _root = agent(sid)
    assert has == {"good"} and without["newer"]["reason"] == "plugin_needs_newer_clio"
    store.trust("clio")
    assert {table: store.read_state()[table] for table in newer} == newer
    assert agent(sid)[0] == {"good"}
    assert store.approved_hosts("clio", "good") == ("tiles.example.org",)

    # The CLIO that can read the plugin does so at its start, and the conversation gets it.
    monkeypatch.setattr(marketplace_updates, "current_clio_version", lambda: "99.1")
    assert store.withdraw_host("clio", "good", "tiles.example.org")
    plugin(Path(store.marketplaces()["clio"]["snapshot"]) / "plugins", "newer", ext={})
    start()
    has, without, _root = agent(sid)
    assert has == {"good", "newer", "leans"} and not without

    # The other stores: what is not known of a rule cannot have made it narrower unseen, and a
    # save keeps what this CLIO did not know.
    rules = server.get("/v1/policies").json()
    (denied,) = [row for row in rules["policies"] if row["action"] == "deny" and "modes" not in row]
    assert denied["tool_name_pattern"] == "fs_write_file"
    assert {row["action"] for row in rules["not_applied"]} == {"allow"}
    assert all("newer CLIO" in row["not_applied"] for row in rules["not_applied"])
    assert server.put("/v1/policies", json={"policies": rules["policies"]}).status_code == 200
    made = {"name": "B", "root_path": str(tmp_path / "b")}
    assert server.post("/v1/workspaces", json=made).is_success
    made = {"label": "Second", "kind": "ssh", "ssh": {"host": "second"}}
    assert server.post("/v1/infrastructure/targets", json=made).is_success
    # Taken out by its own id, one that is not in force leaves every other rule.
    gone = rules["not_applied"][0]
    assert server.delete(f"/v1/policies/{gone['id']}").is_success
    left = server.get("/v1/policies").json()
    assert left == {"policies": rules["policies"], "not_applied": rules["not_applied"][1:]}
    now_stored = {name: json.loads((tmp_path / name).read_text("utf-8")) for name in stored}
    kept = now_stored["permission_policies.json"]["policies"]
    assert all(any(rule.items() <= row.items() for row in kept) for rule in RULES[1:])
    assert any(space.items() <= row.items() for row in now_stored["workspaces.json"]["workspaces"])
    assert now_stored["infrastructure.json"]["targets"]["lab"] == COMPUTER
    (aside,) = tmp_path.glob("schedules.unreadable-*.json")
    assert aside.read_text("utf-8") == "{not JSON"
    assert str(aside) in server.get("/v1/health").text
