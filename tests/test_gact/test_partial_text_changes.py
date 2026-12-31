"""A part of a text a tool holds is changed by naming the passage, on the real stores.

A note of a vault, a file of a linked folder and the conversation's todos: each keeps
everything the call did not name, byte for byte, and a passage that is not there or not
unique changes nothing.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact import context
from clio_agent.gact.agents.tool_instrumentation import pop_declared_structured_content
from clio_agent.gact.app import build_app
from clio_agent.gact.flow_tools import build_run_workflow_tool
from clio_agent.gact.routes.connected_storage import register_connected_storage_routes
from clio_agent.gact.storage.knowledge_tools import knowledge_edit, knowledge_open
from clio_agent.gact.storage.linked import link_folder
from clio_agent.gact.storage.models import CreateSource
from clio_agent.gact.storage.setup_tool import connected_data_write
from clio_agent.gact.todos import TodoError, recorded_todos
from clio_agent.gact.todos import build_write_todos_tool as todos_tool
from clio_agent.tools.exact_replace import ExactReplaceError

NOTE = "# Scan\r\n\r\nSix peaks.\r\nThe lattice constant is 4.15 A.\r\n"
FIXED = NOTE.replace("4.15 A", "4.157 A")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[Any]:
    """The application, one session and its workspace, as the tools see them."""

    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    register_connected_storage_routes(app)
    with TestClient(app) as client:
        sid = client.post("/v1/sessions", json={"title": "Notes", "mode": "edit"}).json()["id"]
        tokens = [context.set_app(app), context.set_session_id(sid)]
        try:
            yield app, app.state.sessions.get(sid)
        finally:
            for token in reversed(tokens):
                context.reset(token)


def _source(app: Any, session: Any, provider: str, root: Path) -> str:
    body = CreateSource(provider=provider, root=str(root), label="Lab", mode="write_enabled")
    return app.state.connected_storage.create(session.workspace_id, body).source.id


def test_a_note_is_changed_by_one_passage(world: Any, tmp_path: Path) -> None:
    app, session = world
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "scan.md").write_bytes(NOTE.encode())
    source = _source(app, session, "obsidian", vault)
    revision = knowledge_open(source, "scan.md")["note"]["revision"]

    with pytest.raises(ExactReplaceError, match="was not found"):
        knowledge_edit(source, "scan.md", revision, old_string="4.2 A", new_string="4.157 A")
    assert (vault / "scan.md").read_bytes() == NOTE.encode()

    result = knowledge_edit(source, "scan.md", revision, old_string="4.15 A", new_string="4.157 A")
    assert (vault / "scan.md").read_bytes() == FIXED.encode()
    # The model reads the receipt; the person's row also has the difference.
    assert "unified_diff" not in result
    assert "+The lattice constant is 4.157 A." in pop_declared_structured_content()["unified_diff"]


def test_a_linked_file_is_changed_by_one_passage_or_written_from_a_file(
    world: Any, tmp_path: Path
) -> None:
    app, session = world
    folder = tmp_path / "linked"
    folder.mkdir()
    (folder / "scan.txt").write_bytes(NOTE.encode())
    source = _source(app, session, "local", folder)
    storage = app.state.connected_storage
    revision = link_folder(storage, storage.get(session.workspace_id, source)).linked_manifest_id

    row = connected_data_write(
        source, "scan.txt", revision, old_string="4.15 A", new_string="4.157 A"
    )
    assert (folder / "scan.txt").read_bytes() == FIXED.encode()
    with pytest.raises(ValueError, match="pass old_string"):
        connected_data_write(source, "scan.txt", row["revision"], old_string="a", content="b")

    # A text the agent has already written to its workspace is named, not sent again.
    workspace = Path(app.state.workspaces.get(session.workspace_id).root_path)
    (workspace / "report.txt").write_bytes(FIXED.encode())
    connected_data_write(source, "copy.txt", row["revision"], content_path="report.txt")
    assert (folder / "copy.txt").read_bytes() == FIXED.encode()
    with pytest.raises(ValueError, match="outside this session's workspace"):
        connected_data_write(source, "x.txt", row["revision"], content_path="/etc/hostname")


def test_todos_take_only_what_changed(world: Any) -> None:
    app, session = world
    write = todos_tool(None)
    first = [
        {"content": "Read the scan", "status": "in_progress"},
        {"content": "Plot it", "status": "pending"},
    ]

    def step(name: str, **arguments: Any) -> str:
        context.set_parent_span(name)
        return str(write(**arguments))

    step("s1", todos=first)
    said = step("s2", changes=[{"item": 1, "status": "completed"}, {"item": 3, "content": "Check"}])
    assert "1. Read the scan: completed" in said and "3. Check: pending" in said
    now = recorded_todos(app.state.sessions.get(session.id))
    assert [(row["content"], row["status"]) for row in now] == [
        ("Read the scan", "completed"),
        ("Plot it", "pending"),
        ("Check", "pending"),
    ]
    with pytest.raises(TodoError, match="Nothing was changed"):
        step("s3", changes=[{"item": 2, "status": "completed"}, {"item": 9, "status": "pending"}])
    assert recorded_todos(app.state.sessions.get(session.id)) == now


def test_a_workflow_is_read_from_its_file(world: Any) -> None:
    app, session = world
    workspace = Path(app.state.workspaces.get(session.workspace_id).root_path)
    steps = [{"id": "fit", "target": "self"}, {"id": "report", "target": "self", "after": ["fti"]}]
    (workspace / "scan.json").write_text(json.dumps({"steps": steps}), encoding="utf-8")
    run = build_run_workflow_tool()
    refused = asyncio.run(run.func(workflow="scan.json"))
    assert refused["reason"] == "workflow_invalid" and "fti" in refused["error"]
    missing = asyncio.run(run.func(workflow="other.json"))
    assert "names no file" in missing["error"]
