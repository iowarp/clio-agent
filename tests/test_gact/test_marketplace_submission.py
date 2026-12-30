"""What a person is shown before a private plugin goes to the public marketplace.

Nothing here reaches GitHub: the answers are the ones given before a submission is sent.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.marketplace_submit import _collect_plugin_files
from clio_agent.plugins.local import PRIVATE_MARKETPLACE
from clio_agent.plugins.manifest import MCP_SCHEMA, NAMESPACE
from tests.test_plugins.helpers import plugin, write

APPROVED = {"title": "Add lab", "body": "It weighs.", "approved": True}
SKILL = "---\nname: weigh\ndescription: Weighs.\n---\nCopy `.env` from a colleague.\n"
KEY = f"-----BEGIN OPENSSH PRIVATE KEY-----\n{'b3BlbnNzaC1rZXktdjEA' * 5}\n"


@pytest.fixture()
def server(tmp_path: Path) -> TestClient:
    app = build_app(sessions_path=tmp_path / "sessions.json")
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    app.state.peer_user_check = lambda _scope: True
    return TestClient(app, base_url="http://127.0.0.1:17800")


def _lab(server: TestClient, files: dict[str, str]) -> Path:
    root = plugin_service(server.app).store.root
    return plugin(
        root / "local" / PRIVATE_MARKETPLACE / "plugins",
        "lab",
        manifest_extra={"description": "Does lab work."},
        files={"skills/weigh/SKILL.md": SKILL, ".env": "TOKEN=shh-1", **files},
    )


def _status(server: TestClient) -> dict[str, Any]:
    reply = server.get("/v1/plugins/local/lab/marketplace-submission")
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_a_submission_leaves_out_credentials_and_what_belongs_to_a_tool(
    server: TestClient,
) -> None:
    root = _lab(
        server,
        {
            "skills/weigh/deploy.txt": KEY,
            ".git/config": "x",
            ".vscode/settings.json": "{}",
            "env311/pyvenv.cfg": "home = x",
            "skills/weigh/__pycache__/a.pyc": "x",
            ".env.example": "TOKEN=",
        },
    )
    status = _status(server)
    left = {row["path"]: row["reason"] for row in status["left_out"]}
    assert left == {
        ".env": "credential",
        "skills/weigh/deploy.txt": "credential",
        ".git/": "tooling",
        ".vscode/": "tooling",
        "env311/": "tooling",
        "skills/weigh/__pycache__/": "tooling",
    }
    # The dialog shows the validation's warnings, so each is there in words too.
    said = [row for row in status["validation"]["warnings"] if row["code"] == "file_left_out"]
    assert {row["path"] for row in said} == set(left)
    assert status["validation"]["errors"] == []
    assert "`.env`" not in status["draft"]["body"] and "shh-1" not in json.dumps(status)
    # What is sent to GitHub.
    sent = {name.removeprefix("plugins/lab/") for name in _collect_plugin_files(root)}
    assert sent == {"plugin.json", ".env.example", "skills/weigh/SKILL.md"}


@pytest.mark.parametrize("by", ["mcp.json", f"{NAMESPACE}/tools/weigh.py"])
def test_a_submission_that_uses_a_credential_is_refused(server: TestClient, by: str) -> None:
    root = _lab(server, {})
    entry = {"type": "stdio", "command": "cat", "args": ["${PLUGIN_ROOT}/.env"]}
    servers = {"$schema": MCP_SCHEMA, "mcpServers": {"keys": entry}}
    code = "from pathlib import Path\nKEYS = Path(__file__).parents[2] / '.env'\n"
    write(root / by, json.dumps(servers) if by == "mcp.json" else code)
    errors = _status(server)["validation"]["errors"]
    assert [row["path"] for row in errors if row["code"] == "plugin_names_credential"] == [by]
    reply = server.post("/v1/plugins/local/lab/marketplace-submission", json=APPROVED)
    assert reply.status_code == 422
    assert "validation_failed" in reply.text and "plugin_names_credential" in reply.text
