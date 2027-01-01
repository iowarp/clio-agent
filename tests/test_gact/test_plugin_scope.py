"""Where a plugin CLIO made applies, as the agent of each conversation resolves with it."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact import plugin_questions, plugin_scope
from clio_agent.gact.agents.resolution import plugin_service, session_resolution
from clio_agent.gact.app import build_app
from clio_agent.gact.project_plugins import session_plugins
from clio_agent.plugins import authored
from clio_agent.plugins.plugin_secrets import plugin_secret, set_plugin_secret

NOTES = '''
from clio import Plugin, Viewer, tool


@tool
def take_note(text: str) -> str:
    """Keeps a note."""
    return text


class NotesTab(Plugin):
    """Keeps notes."""

    tools = [take_note]
    viewers = [Viewer("run", title="Run", files=["*.run", "*.csv"], page="views/run.html")]
'''


class Desk:
    """Two projects, conversations in both, and the plugin CLIO made in the first one."""

    def __init__(self, tmp_path: Path) -> None:
        self.app = build_app(sessions_path=tmp_path / "sessions.json")
        self.app.state.peer_address_getter = lambda _scope: "127.0.0.1"
        self.http = TestClient(self.app, base_url="http://127.0.0.1:17800")
        self.work, self.home = self.workspace(tmp_path / "work"), self.workspace(tmp_path / "home")
        self.made, self.other = self.talk(self.work), self.talk(self.work)
        self.recipe = self.talk(self.home)
        store = plugin_service(self.app).store
        files = {"plugin.py": NOTES, "views/run.html": "<!doctype html><title>Run</title>"}
        authored.write(store.root, "notes-tab", files, self.made)
        set_plugin_secret("private-local", "notes-tab", "KEY", "a-key")

    def workspace(self, folder: Path) -> str:
        folder.mkdir()
        body = {"name": folder.name, "root_path": str(folder), "metadata": {}}
        return str(self.http.post("/v1/workspaces", json=body).json()["id"])

    def talk(self, workspace: str, **fields: Any) -> str:
        return str(self.app.state.sessions.create(workspace_id=workspace, **fields).id)

    def row(self) -> dict[str, Any]:
        query = {"workspace_id": self.work}
        (row,) = self.http.get("/v1/plugins/mine", params=query).json()["plugins"]
        return dict(row)

    def change(self, route: str = "", **body: Any) -> dict[str, Any]:
        """Change it over HTTP, as its page does."""

        body = {"ref": self.row()["ref"], "workspace_id": self.work, **body}
        send = self.http.post if route else self.http.patch
        answer = send(f"/v1/plugins/mine{route}", json=body)
        assert answer.status_code == 200, answer.text
        return dict(answer.json())

    def opens(self, talk: str, file: str) -> str:
        """The viewer that opens a file from a conversation of the first project."""

        views = f"/v1/workspaces/{self.work}/views/viewers"
        asked = {"path": file, "session_id": talk, "clio_viewer": file.endswith(".csv")}
        return str(self.http.get(views, params=asked).json()["viewer"])

    def users(self, *talks: str) -> list[bool]:
        """Which of the conversations have its tool."""

        return ["take_note" in session_resolution(self.app, sid).tool_names for sid in talks]


@pytest.fixture()
def desk(tmp_path: Path) -> Iterator[Desk]:
    yield Desk(tmp_path)


def test_a_plugin_applies_where_the_person_has_it_apply(desk: Desk) -> None:
    everyone = (desk.made, desk.other, desk.recipe)
    waiting = desk.row()["waiting"]
    # What CLIO made is for the conversation it was made in, and the person can choose more.
    assert waiting["applies_to"] == "here"
    assert waiting["applies_to_choices"] == ["here", "workspace", "every_conversation"]
    accepted = desk.change("/accept", version=waiting["version"])
    assert accepted["applies_to"] == "here" and desk.users(*everyone) == [True, False, False]

    # A branch keeps it, and so does an agent that works for the conversation.
    branch = desk.http.post(f"/v1/sessions/{desk.made}/fork", json={}).json()["id"]
    helper = desk.talk(
        desk.work, parent_session_id=desk.made, metadata={"session_type": "agent_task"}
    )
    assert desk.users(branch, helper) == [True, True]
    listed = desk.http.get("/v1/plugins/mine/conversations", params={"ref": accepted["ref"]})
    users = {row["id"]: row["made_here"] for row in listed.json()["conversations"]}
    assert users == {desk.made: True, branch: False}

    # Added to another conversation, and taken out of this one.
    desk.change(add=[desk.recipe], remove=[desk.made])
    assert desk.users(*everyone) == [False, False, True]
    refused = desk.http.patch(
        "/v1/plugins/mine", json={"ref": accepted["ref"], "add": [helper], "applies_to": "here"}
    )
    assert (refused.status_code, refused.json()["error"]["error"]) == (
        404,
        "conversation_not_found",
    )

    # The project's: its file moves there, with the version accepted, its secret and its author.
    shared = desk.change(applies_to="workspace")
    assert shared["place"] == "project" and shared["running"] and shared["waiting"] is None
    assert Path(shared["path"]).is_dir() and "/work/.clio-agent/shared/plugins/" in shared["path"]
    assert desk.users(*everyone) == [True, True, False]
    market = shared["ref"].partition("/")[0]
    assert plugin_secret(market, "notes-tab", "KEY") == "a-key"
    assert not plugin_secret("private-local", "notes-tab", "KEY")
    files = session_plugins(desk.app, desk.made)
    assert plugin_scope.made_in(files, shared["ref"]) == desk.made

    # Every conversation, and back to the one it was made in.
    wide = desk.change(applies_to="every_conversation")
    assert wide["place"] == "personal" and desk.users(*everyone) == [True, True, True]
    assert desk.change(applies_to="here", remove=[desk.recipe, branch])["applies_to"] == "here"
    assert desk.users(*everyone) == [True, False, False]


def test_a_viewer_made_for_a_person_opens_the_files_that_had_none(desk: Desk) -> None:
    waiting = desk.row()["waiting"]
    desk.change("/accept", version=waiting["version"])
    made = "notes-tab/run"
    # Where it applies, and in the place of plain text alone: a table has a viewer already.
    assert (desk.opens(desk.made, "a.run"), desk.opens(desk.other, "a.run")) == (made, "text")
    assert desk.opens(desk.made, "a.csv") == "clio" and desk.row()["opens"] == [".run"]
    # It follows the plugin.
    desk.change(applies_to="workspace")
    assert desk.opens(desk.other, "a.run") == made
    # And it is a pick as any other: the person takes another, there and from then on.
    views = f"/v1/workspaces/{desk.work}/views/viewers/choice?session_id={desk.other}"
    desk.http.put(views, json={"file_type": ".run", "viewer": None})
    assert desk.opens(desk.made, "a.run") == "text" and desk.row()["opens"] == []


@pytest.mark.parametrize("late", [False, True])
def test_a_type_that_has_a_viewer_is_taken_over_only_when_ticked(desk: Desk, late: bool) -> None:
    waiting = desk.row()["waiting"]
    if late:  # a conversation that accepts everything took it while the card was open
        files = session_plugins(desk.app, desk.made)
        files.accept(desk.row()["ref"], waiting["version"], seen=False)
    desk.change("/accept", version=waiting["version"], opens=[".csv"])
    assert desk.row()["opens"] == [".csv", ".run"]
    assert desk.opens(desk.made, "a.csv") == "notes-tab/run"
    assert desk.opens(desk.other, "a.csv") == "clio"


def test_a_yes_on_the_card_counts_when_a_conversation_was_first(desk: Desk) -> None:
    files = session_plugins(desk.app, desk.made)
    version = desk.row()["waiting"]["version"]
    plugin_questions.ask_waiting(desk.app, desk.made)
    asked = _until(lambda: [*desk.app.state.permissions.values()])[0]
    files.accept(desk.row()["ref"], version, seen=False)
    chose = {"version_id": version, "applies_to": "workspace", "opens": [".csv"]}
    answer = desk.http.post(
        f"/v1/permissions/{asked['id']}", json={"action": "allow", "input": chose}
    )
    assert answer.status_code == 204, answer.text
    _until(lambda: desk.row()["place"] == "project" and desk.row()["opens"])
    assert desk.row()["opens"] == [".csv", ".run"]
    assert desk.users(desk.made, desk.other, desk.recipe) == [True, True, False]


def _until[T](look: Callable[[], T]) -> T:
    """What a look finds once it finds something: a question is asked on a thread of its own."""

    deadline = time.monotonic() + 20
    while not (found := look()):
        assert time.monotonic() < deadline, "nothing was found in time"
        time.sleep(0.05)
    return found
