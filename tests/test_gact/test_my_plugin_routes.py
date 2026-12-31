"""A person's plugin files over HTTP: a workspace's among them, and what is refused."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from tests.test_plugins.helpers import write

PLUGIN = """
    from clio import Plugin


    class {name}(Plugin):
        "Does lab work."

        instructions = "{says}"
        network = ["api.example.org"]
"""


@pytest.fixture()
def server(tmp_path: Path) -> TestClient:
    app = build_app(sessions_path=tmp_path / "sessions.json")
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    app.state.peer_user_check = lambda _scope: True
    return TestClient(app, base_url="http://127.0.0.1:17800")


def _refused(reply: Any) -> tuple[int, str]:
    return reply.status_code, reply.json()["error"]["error"]


@pytest.mark.usefixtures("floor_sandbox")  # where nothing is confined, a change always asks
def test_a_workspace_lists_its_projects_plugins_and_the_persons(
    server: TestClient, tmp_path: Path
) -> None:
    project = tmp_path / "work"
    shared = project / ".clio-agent" / "shared" / "plugins"
    write(shared / "bench.py", PLUGIN.format(name="Bench", says="Weigh."))
    write(
        plugin_service(server.app).store.my_plugins / "scale.py",
        PLUGIN.format(name="Scale", says="Weigh."),
    )
    body = {"name": "work", "root_path": str(project), "metadata": {}}
    workspace = server.post("/v1/workspaces", json=body).json()["id"]

    def mine(**query: str) -> dict[str, dict[str, Any]]:
        rows = server.get("/v1/plugins/mine", params=query).json()["plugins"]
        return {row["plugin"]: row for row in rows}

    assert set(mine()) == {"scale"} and set(mine(workspace_id=workspace)) == {"scale", "bench"}
    bench = mine(workspace_id=workspace)["bench"]
    assert (bench["place"], bench["path"]) == ("project", str(shared / "bench.py"))
    asked = {
        "ref": bench["ref"],
        "version": bench["waiting"]["version"],
        "workspace_id": workspace,
    }
    accept = "/v1/plugins/mine/accept"
    assert _refused(server.post(accept, json=asked | {"version": "0"})) == (
        409,
        "trust_content_changed",
    )
    assert _refused(server.post(accept, json=asked | {"keep_applying": True})) == (
        422,
        "keep_applying_not_offered",
    )
    # Without its workspace there is no such plugin.
    alone = {key: value for key, value in asked.items() if key != "workspace_id"}
    assert _refused(server.post(accept, json=alone)) == (404, "plugin_not_installed")
    accepted = server.post(accept, json=asked).json()
    assert accepted["running"] and accepted["waiting"] is None and not accepted["can_undo"]
    assert _refused(server.post("/v1/plugins/mine/undo", json=asked)) == (409, "nothing_to_undo")
    assert mine(workspace_id=workspace)["bench"] == accepted
    picked = server.patch("/v1/plugins/mine", json=asked | {"applies_to": "here"})
    assert picked.json()["applies_to"] == "here"


def test_a_person_takes_the_approval_of_a_host_back(server: TestClient) -> None:
    store = plugin_service(server.app).store
    write(store.my_plugins / "scale.py", PLUGIN.format(name="Scale", says="Weigh."))
    server.get("/v1/plugins/mine")
    store.approve_host("private-local", "scale", "tiles.example.org")
    (row,) = server.get("/v1/plugins/mine").json()["plugins"]
    assert row["approved_hosts"] == ["tiles.example.org"]
    asked = {"ref": row["ref"], "host": "tiles.example.org"}
    answer = server.delete("/v1/plugins/approved-hosts", params=asked)
    assert answer.json() == {
        "ref": row["ref"],
        "approved_hosts": [],
        "approved_methods": [],
        "approved_sign_ins": [],
        "approved_capabilities": [],
    }
    again = server.delete("/v1/plugins/approved-hosts", params=asked)
    assert _refused(again) == (404, "host_not_approved")


def test_a_plugin_is_started_from_an_example_undone_as_one_row_and_removed(
    server: TestClient,
) -> None:
    examples = server.get("/v1/plugins/examples").json()["examples"]
    assert {row["id"] for row in examples} == {"tab", "viewer", "tool", "behavior"}
    assert all(row["description"] for row in examples)
    body = {"name": "lab-guard", "example": "behavior"}
    row = server.post("/v1/plugins/mine", json=body).json()
    assert row["running"] is None and row["waiting"]["card"], row
    assert _refused(server.post("/v1/plugins/mine", json=body)) == (409, "plugin_file_taken")

    def accept() -> None:
        (now,) = server.get("/v1/plugins/mine").json()["plugins"]
        asked = {"ref": now["ref"], "version": now["waiting"]["version"]}
        assert server.post("/v1/plugins/mine/accept", json=asked).status_code == 200

    accept()
    file = Path(row["path"])
    file.write_text(file.read_text(encoding="utf-8") + "\nLATER = 1\n", encoding="utf-8")
    accept()
    assert server.post("/v1/plugins/mine/undo", json={"ref": row["ref"]}).status_code == 200
    listed = server.get("/v1/plugins").json()["plugins"]
    (one,) = [entry for entry in listed if entry["ref"] == row["ref"]]
    assert one["trusted"] and one["waiting"]["set_aside"]

    removed = server.delete("/v1/plugins/mine", params={"ref": row["ref"]})
    assert removed.json() == {"removed": str(file)} and not file.exists()
    assert server.get("/v1/plugins/mine").json()["plugins"] == []


def test_a_plugins_setting_is_set_by_kind_and_cleared(server: TestClient) -> None:
    text = PLUGIN.replace("from clio import Plugin", "from clio import Plugin, Setting")
    text += '        settings = [Setting("limit", "Most rows", 20)]\n'
    write(
        plugin_service(server.app).store.my_plugins / "scale.py",
        text.format(name="Scale", says="Weigh."),
    )
    server.get("/v1/plugins/mine")
    at = "/v1/plugins/private-local/scale/settings"
    (row,) = server.get(at).json()["settings"]
    assert (row["title"], row["value"], row["set"]) == ("Most rows", 20, False)
    (row,) = server.put(f"{at}/limit", json={"value": 5}).json()["settings"]
    assert (row["value"], row["set"]) == (5, True)
    assert _refused(server.put(f"{at}/limit", json={"value": "many"})) == (422, "invalid_request")
    assert _refused(server.put(f"{at}/other", json={"value": 1})) == (404, "setting_not_found")
    (row,) = server.delete(f"{at}/limit").json()["settings"]
    assert (row["value"], row["set"]) == (20, False)
