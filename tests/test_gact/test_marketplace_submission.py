"""What a person is shown before a private plugin goes to the public marketplace.

Nothing here reaches GitHub: the answers are the ones given before a submission is sent.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio._rules import MCP_SCHEMA, NAMESPACE
from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.plugins.local import PRIVATE_MARKETPLACE
from tests.test_plugins.helpers import plugin, write

CLASS = """
    from pathlib import Path

    from clio import Plugin

    class Lab(Plugin):
        "Does lab work."
        version = "1.0.0"
        author = "A. Person"
        license = "MIT"
        instructions = "Weigh first."
"""
APPROVED = {"title": "Add lab", "body": "It weighs.", "approved": True}


@pytest.fixture()
def server(tmp_path: Path) -> TestClient:
    app = build_app(sessions_path=tmp_path / "sessions.json")
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    app.state.peer_user_check = lambda _scope: True
    return TestClient(app, base_url="http://127.0.0.1:17800")


def _private(server: TestClient) -> Path:
    root = plugin_service(server.app).store.root
    return root / "local" / PRIVATE_MARKETPLACE / "plugins"


def _status(server: TestClient) -> dict[str, Any]:
    reply = server.get("/v1/plugins/local/lab/marketplace-submission")
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_a_person_sees_what_a_submission_sends_and_what_it_does_not(server: TestClient) -> None:
    root = plugin(
        _private(server),
        "lab",
        manifest_extra={"description": "Does lab work."},
        files={"skills/weigh/SKILL.md": "---\nname: weigh\ndescription: Weighs.\n---\nWeigh.\n"},
    )
    write(root / ".env", "TOKEN=shh-1")
    status = _status(server)
    assert status["files"] == ["plugin.json", "skills/weigh/SKILL.md"]
    assert status["left_out"] == [{"path": ".env", "reason": "credential"}]
    assert ".env" not in status["draft"]["body"] and "shh-1" not in json.dumps(status)


def test_a_plugin_file_is_submitted_as_its_package(server: TestClient) -> None:
    root = _private(server) / "lab"
    write(root / "plugin.py", CLASS)
    write(root / "notes.ipynb", "{}")
    status = _status(server)
    assert status["files"] == [f"{NAMESPACE}/source/plugin.py", "plugin.json"]
    assert status["left_out"] == [{"path": "notes.ipynb", "reason": "not_named"}]
    assert (status["validation"]["errors"], status["plugin"]["version"]) == ([], "1.0.0")
    assert sorted(path.name for path in root.iterdir()) == ["notes.ipynb", "plugin.py"]


@pytest.mark.parametrize("form", ["released", "class"])
def test_a_submission_that_uses_a_credential_is_refused(server: TestClient, form: str) -> None:
    if form == "class":
        write(_private(server) / "lab" / "plugin.py", CLASS + "\n    KEYS = Path('.env')\n")
    else:
        entry = {"type": "stdio", "command": "cat", "args": ["${PLUGIN_ROOT}/.env"]}
        servers = {"$schema": MCP_SCHEMA, "mcpServers": {"keys": entry}}
        plugin(_private(server), "lab", files={"mcp.json": json.dumps(servers)})
    write(_private(server) / "lab" / ".env", "TOKEN=shh-1")
    assert _status(server)["validation"]["errors"][0]["code"] == "plugin_names_credential"
    reply = server.post("/v1/plugins/local/lab/marketplace-submission", json=APPROVED)
    assert reply.status_code == 422
    error = reply.json()["error"] if "error" in reply.json() else reply.json()["detail"]["error"]
    assert error["error"] == "validation_failed" and "Secret.env" in error["message"]
