"""What a plugin's tabs, left-bar page and viewers become on the real app.

The plugins are packages the store installs, the rows are read as the app reads them, and the
rule that picks a viewer runs over the table the app runs too.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.views.contract import PageTabRow, ViewerList
from clio_agent.gact.views.viewer_choices import set_viewer_choice
from clio_agent.plugins.check import check
from clio_agent.plugins.personal import PersonalPlugins
from clio_agent.user_config_document import user_config_path

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CRYSTAL_LAB = FIXTURES / "view_plugin" / "crystal-lab"
TABLE = json.loads((FIXTURES / "plugin_views" / "viewer-selection.json").read_text("utf-8"))
ENGINE = {"name": "chromium", "version": "158.0.8127.88"}


class _Server:
    def __init__(self, tmp_path: Path) -> None:
        self.app = build_app(sessions_path=tmp_path / "sessions.json")
        self.app.state.peer_address_getter = lambda _scope: "127.0.0.1"
        self.app.state.peer_user_check = lambda _scope: True
        self.store = plugin_service(self.app).store
        self.client = TestClient(self.app, base_url="http://127.0.0.1:17800")
        self.workspace = self.open_folder(tmp_path / "project")
        self.views = f"/v1/workspaces/{self.workspace}/views"

    def open_folder(self, folder: Path) -> str:
        folder.mkdir()
        body = {"name": folder.name, "root_path": str(folder), "metadata": {}}
        return self.client.post("/v1/workspaces", json=body).json()["id"]

    def install(self, source: Path, *, trust: bool = True, **how: Any) -> str:
        market = self.store.install(str(source), **how)["marketplace"]
        if trust:
            self.store.trust(market)
        return market

    def session(self, *add: str) -> str:
        sid = self.client.post("/v1/sessions", json={"workspace_id": self.workspace}).json()["id"]
        if add:
            reply = self.client.patch(f"/v1/sessions/{sid}/agent", json={"add": list(add)})
            assert reply.status_code == 200, reply.text
        return sid

    def tabs(self, session: str, **headers: str) -> list[dict[str, Any]]:
        reply = self.client.get(f"/v1/sessions/{session}/plugin-tabs", headers=headers)
        return [PageTabRow.decode(row).encode() for row in reply.json()["tabs"]]

    def viewers(self, workspace: str = "", **query: Any) -> dict[str, Any]:
        views = f"/v1/workspaces/{workspace or self.workspace}/views"
        reply = self.client.get(f"{views}/viewers", params=query)
        assert reply.status_code == 200, reply.text
        ViewerList.decode(reply.json())
        return reply.json()

    def draft_tabs(self, **query: Any) -> dict[str, bool]:
        """Which tabs a new conversation will have, and whether each waits for it to begin."""
        reply = self.client.get("/v1/plugin-tabs", params={"workspace_id": self.workspace, **query})
        assert reply.status_code == 200, reply.text
        return {row["id"]: row.pop("needs_conversation") for row in reply.json()["tabs"]}

    def open(self, view: str, placement: str, session: str | None) -> Any:
        body = {"engine": ENGINE, "view": view, "placement": placement, "session_id": session}
        return self.client.post(f"{self.views}/openings", json=body)


@pytest.fixture
def server(tmp_path: Path) -> Iterator[_Server]:
    made = _Server(tmp_path)
    try:
        yield made
    finally:
        made.client.close()


def test_a_tab_is_listed_and_opened_where_the_agent_has_the_plugin(server: _Server) -> None:
    market = server.install(CRYSTAL_LAB)
    without, session = server.session(), server.session("crystal-lab")

    assert server.tabs(without) == []
    row = {
        "id": "crystal-lab/structures",
        "plugin": "crystal-lab",
        "marketplace": market,
        "plugin_title": "Crystal lab",
        "view": "structures",
        "title": "Structures",
        "titles": {"es": "Estructuras"},
        "icon": "gem",
        "available": True,
        "reason": "",
        "detail": "",
        "content": "page",
        "placement": "tab",
        "links": [],
    }
    assert server.tabs(session) == [row]
    assert server.tabs(session, **{"X-Clio-Locale": "es"})[0]["title"] == "Estructuras"

    refused = server.open("crystal-lab/structures", "tab", without)
    assert (refused.status_code, refused.json()["error"]["error"]) == (409, "view_plugin_off")
    opened = server.open("crystal-lab/structures", "tab", session)
    assert opened.status_code == 201, opened.text
    frame = opened.json()["frame"]
    assert server.client.get(frame).status_code == 200
    as_resource = server.client.post(
        f"/v1/sessions/{session}/plugin-tabs/crystal-lab/structures/open", json={}
    )
    assert as_resource.json()["error"]["error"] == "plugin_tab_is_page"

    # Taking the plugin out of the conversation ends what it shows there.
    server.client.patch(f"/v1/sessions/{session}/agent", json={"add": []})
    assert server.tabs(session) == []
    assert server.client.get(frame).status_code == 404


def test_a_new_conversation_has_its_tabs_before_the_first_message(server: _Server) -> None:
    before = server.draft_tabs()
    server.install(CRYSTAL_LAB)
    server.install(CRYSTAL_LAB.with_name("field-lab"))

    # The agent chosen for it has the plugins, as it will in the conversation.
    chosen = server.draft_tabs(add=["crystal-lab", "field-lab"])
    added = {"crystal-lab/structures": False, "field-lab/notes": True}
    assert chosen == {**before, **added}
    assert server.draft_tabs() == before

    opened = server.open("crystal-lab/structures", "tab", None)
    assert opened.status_code == 201, opened.text
    assert opened.json()["scope"] == "workspace"
    assert "tools/call" in [row["request"] for row in opened.json()["off"]]
    waits = server.open("field-lab/notes", "tab", None)
    assert (waits.status_code, waits.json()["error"]["error"]) == (409, "view_needs_conversation")

    # A tab that follows the answer and has CLIO listen is there before the first message: it
    # has nothing to follow yet, and what the person says to it becomes that message.
    server.install(CRYSTAL_LAB.with_name("talking-tab"))
    assert server.draft_tabs(add=["talking-tab"]) == {**before, "talking-tab/talk": False}
    talks = server.open("talking-tab/talk", "tab", None)
    assert talks.status_code == 201, talks.text
    off = {row["request"] for row in talks.json()["off"]}
    assert {"clio/answer", "clio/listen"}.isdisjoint(off)
    assert {"tools/call", "clio/draft"} <= off


def test_the_left_bar_page_opens_in_its_own_context(server: _Server) -> None:
    server.install(CRYSTAL_LAB, trust=False)

    def page() -> dict[str, Any]:
        (row,) = server.client.get("/v1/plugin-pages").json()["pages"]
        PageTabRow.decode(row)
        return row

    asked = "/v1/plugin-pages/crystal-lab/page/open"
    assert (page()["available"], page()["reason"]) == (False, "plugin_not_trusted")
    assert server.client.post(asked, json={}).json()["error"]["error"] == "plugin_not_trusted"
    server.store.trust(page()["marketplace"])
    assert (page()["title"], page()["placement"], page()["available"]) == (
        "Library",
        "primary",
        True,
    )

    opened = server.client.post(asked, json={}).json()
    context = opened["context_session_id"]
    assert (opened["surfaces"], opened["page"]["content"]) == ([], "page")
    assert page()["context_session_id"] == context
    status = server.client.get("/v1/plugin-pages/crystal-lab/page/status").json()
    assert status["state"] == "ready"

    body = {"engine": ENGINE, "view": "crystal-lab/page", "placement": "page"}
    home = server.app.state.sessions.get(context).workspace_id
    path = f"/v1/workspaces/{home}/views/openings"
    view = server.client.post(path, json={**body, "session_id": context})
    assert (view.status_code, view.json()["scope"]) == (201, "page")
    elsewhere = server.open("crystal-lab/page", "page", server.session("crystal-lab"))
    assert elsewhere.json()["error"]["error"] == "view_not_found"


def test_a_page_is_code_a_person_trusts(server: _Server, tmp_path: Path) -> None:
    """A plugin of nothing but pages asks for trust, and asks again when a page changes."""
    from clio_agent.gact.authored_trust import needs_trust

    source = tmp_path / "crystal-lab"
    shutil.copytree(CRYSTAL_LAB, source)
    market = server.install(source, trust=False)
    (record,) = server.store.installed_records()
    assert needs_trust(server.store, record)
    server.store.trust(market)
    (source / "views" / "lab.js").write_text("changed()")
    server.store.install(str(source))
    (waiting,) = server.store.pending()
    assert waiting.id == "crystal-lab" and needs_trust(server.store, waiting)


def test_a_page_that_is_not_in_the_plugin_is_found_when_it_is_read(tmp_path: Path) -> None:
    source = tmp_path / "crystal-lab"
    shutil.copytree(CRYSTAL_LAB, source)
    (source / "views" / "structures.html").unlink()
    report = check(source)
    assert not report.ok
    (found,) = [row for row in report.targets[0].diagnostics if row.severity == "error"]
    assert (found.code, found.file) == ("manifest_invalid", "plugin.json")
    assert "views/structures.html" in found.message and found.fix

    # An exported package keeps the author's folder whole, and its pages start there.
    folder = source / "ai.iowarp.clio" / "source"
    shutil.copytree(CRYSTAL_LAB / "views", folder / "views")
    shutil.rmtree(source / "views")
    (folder / "plugin.py").write_text(
        "from clio import Plugin\n\n\nclass CrystalLab(Plugin):\n    pass\n"
    )
    assert not [row for row in check(source).targets[0].diagnostics if "views/" in row.message]


def _package(folder: Path, name: str, row: dict[str, Any]) -> None:
    manifest = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": name,
        "version": "1.0.0",
        "extensions": {
            "ai.iowarp.clio": {
                "viewers": [
                    {
                        "id": row["view"],
                        "title": row["title"],
                        "files": row["files"],
                        "page": "views/page.html",
                        "default": row["default"],
                    }
                ]
            }
        },
    }
    (folder / name / "views").mkdir(parents=True)
    (folder / name / "plugin.json").write_text(json.dumps(manifest))
    (folder / name / "views" / "page.html").write_text("<!doctype html>")


@pytest.fixture
def workspaces(server: _Server, tmp_path: Path) -> dict[str, str]:
    """The two workspaces of the table, by their ids there."""
    return {"ws_1": server.workspace, "ws_rocks": server.open_folder(tmp_path / "rocks")}


@pytest.fixture
def table(server: _Server, workspaces: dict[str, str], tmp_path: Path) -> _Server:
    """A server with the plugins of the table, from the places they come from."""
    project = tmp_path / "rocks"
    places = {
        "personal": server.store.my_plugins,
        "project": project / ".clio-agent" / "shared" / "plugins",
        "default_marketplace": tmp_path / "clio" / "plugins",
        "marketplace": tmp_path / "lab" / "plugins",
    }
    for row in TABLE["viewers"]:
        _package(places[row["origin"]], row["plugin"], row)
    server.install(tmp_path / "clio", trust=False, name="clio", default=True)
    server.install(tmp_path / "lab", name="lab")
    files = PersonalPlugins(server.store, project)
    files.refresh()
    for waiting in files.waiting():
        files.accept(waiting.ref, waiting.version)
    for row in TABLE["viewers"]:
        record = next(r for r in server.store.records(project) if r.id == row["plugin"])
        if row["only_when_picked"]:
            server.store.set_only_when_picked(record.marketplace, record.id, True)
        if not row["available"]:
            (Path(record.root) / "views" / "page.html").unlink()
    return server


def test_the_viewers_of_a_file_follow_the_rule(table: _Server, workspaces: dict[str, str]) -> None:
    listed = {row["id"]: row for row in table.viewers(workspaces["ws_rocks"])["viewers"]}
    keys = ("marketplace", "origin", "default", "available", "files", "only_when_picked")
    for row in TABLE["viewers"]:
        got = listed[row["id"]]
        for key in keys:
            assert (row["id"], key, got[key]) == (row["id"], key, row[key])
        assert (row["id"], got["workspace_id"]) == (row["id"], workspaces.get(row["workspace_id"]))

    for case in TABLE["cases"]:
        expected = case["expect"]
        kind = table.viewers(path=case["file"])["file_type"]
        set_viewer_choice(kind, case.get("choice"))
        got = table.viewers(
            workspaces[case["workspace_id"]],
            path=f"data/{case['file']}",
            clio_viewer=case["clio_viewer"],
            declined=case.get("declined", []),
        )
        set_viewer_choice(kind, None)
        assert (case["why"], got["viewer"], got["why"], got["open_with"]) == (
            case["why"],
            expected["viewer"],
            expected["why"],
            expected["open_with"],
        )
        assert [row["id"] for row in got["viewers"]] == [
            name for name in expected["open_with"] if name not in ("clio", "text")
        ]


def test_another_marketplace_cannot_take_the_place_of_clios_viewer(
    table: _Server, tmp_path: Path
) -> None:
    row = {"view": "model", "title": "Mine", "files": ["*.step"], "default": True}
    _package(tmp_path / "acme" / "plugins", "cad", row)
    table.install(tmp_path / "acme", name="acme")
    (cad,) = [row for row in table.viewers()["viewers"] if row["plugin"] == "cad"]
    assert cad["marketplace"] == "clio"


def test_the_person_picks_a_viewer_for_a_type_of_file(server: _Server) -> None:
    server.install(CRYSTAL_LAB)
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("gact:\n  port: 17801\n")

    def pick(file_type: str, viewer: str | None) -> tuple[int, Any]:
        body = {"file_type": file_type, "viewer": viewer}
        reply = server.client.put(f"{server.views}/viewers/choice", json=body)
        value = reply.json()
        return reply.status_code, value.get("choices", value.get("error", {}).get("error"))

    assert server.viewers(path="a/salt.CIF")["viewer"] == "text"
    assert pick(".cif", "crystal-lab/crystal") == (200, {".cif": "crystal-lab/crystal"})
    assert pick(".tar.gz", "text")[0] == 200
    got = server.viewers(path="a/salt.CIF")
    assert (got["viewer"], got["why"]) == ("crystal-lab/crystal", "chosen")
    assert yaml.safe_load(path.read_text())["gact"] == {
        "port": 17801,
        "views": {"viewer_for": {".cif": "crystal-lab/crystal", ".tar.gz": "text"}},
    }
    assert pick(".cif", None) == (200, {".tar.gz": "text"})
    assert server.viewers(path="salt.cif")["viewer"] == "text"

    assert pick(".cif", "nobody/crystal") == (404, "view_not_found")
    assert pick("salt.cif", "text") == (422, "invalid_request")
    path.write_text("gact: 3\n")
    assert pick(".cif", "text") == (500, "viewer_choice_not_saved")
    assert path.read_text() == "gact: 3\n"


def test_an_artifact_is_a_file_too(server: _Server, tmp_path: Path) -> None:
    server.install(CRYSTAL_LAB)
    (tmp_path / "project" / "salt.cif").write_text("data_NaCl")
    pin = f"/v1/sessions/{server.session()}/artifacts/pin"
    made = server.client.post(pin, json={"path": "salt.cif"}).json()["pinned"]
    got = server.viewers(artifact=made["artifact_id"], version=1)
    assert (got["file_type"], got["open_with"]) == (".cif", ["crystal-lab/crystal", "text"])


def test_a_file_is_named_one_way(server: _Server) -> None:
    def refused(**query: Any) -> tuple[int, str]:
        reply = server.client.get(f"{server.views}/viewers", params=query)
        return reply.status_code, reply.json()["error"]["error"]

    assert refused(path="a.cif", resource="res_1") == (422, "invalid_request")
    assert refused(path="../a.cif") == (422, "invalid_request")
    assert refused(artifact="artifact_nobody") == (422, "invalid_request")
    assert refused(artifact="artifact_nobody", version=1) == (404, "view_file_not_found")
    assert refused(resource="res_nobody") == (404, "view_file_not_found")
