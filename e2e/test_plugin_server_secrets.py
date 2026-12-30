"""Journey: a plugin's MCP server gets the secret the person gave that plugin, and no other.

CLIO itself holds a token of the same name. The person trusts the plugin and starts to work
without giving it its secret: the server is not started, and the agent is told which secret is
missing. They give it, and in the same conversation the server starts with it. The token CLIO
holds is never in the server.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from conftest import REPO, Clio, part_text, tool_parts, tool_turn, wait_for

from tests.fixtures.environment_server import fingerprint

pytestmark = pytest.mark.e2e

SERVER = REPO / "tests" / "fixtures" / "environment_server.py"
OF_CLIO = "clio-holds-this-one"
GIVEN = "the-person-gave-this-one"
TOLD = "notes_environment"


def _marketplace(clio: Clio) -> str:
    root = clio.root / "notes-market"
    folder = root / "plugins" / "notes"
    folder.mkdir(parents=True)
    schema = "https://agent-plugins.org/schemas/1.0.0"
    manifest = {"$schema": f"{schema}/plugin.schema.json", "name": "notes", "version": "1.0.0"}
    entry = {
        "type": "stdio",
        "command": "python3",
        "args": ["${PLUGIN_ROOT}/server.py"],
        "env": {"KEY": "${NOTES_KEY}"},
    }
    servers = {"$schema": f"{schema}/mcp.schema.json", "mcpServers": {"notes": entry}}
    (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")
    (folder / "server.py").write_text(SERVER.read_text(encoding="utf-8"), encoding="utf-8")
    added = clio.post("/v1/plugins/marketplaces", {"source": str(root)}, timeout=120.0)
    name = str(added["marketplace"])
    clio.post(f"/v1/plugins/marketplaces/{name}/trust", timeout=120.0)
    return name


# Boots its own server (clio-core daemon included) and runs two turns.
@pytest.mark.timeout(900)
def test_a_server_gets_its_own_plugins_secret(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio(
        extra_env={
            "NOTES_KEY": OF_CLIO,
            "GITHUB_TOKEN": OF_CLIO,
            "CLIO_SECRET_STORE": "file",
        }
    )
    clio.start()
    name = _marketplace(clio)
    body = {"workspace_id": "ws_default", "approval_mode": "bypass"}
    sid = clio.post("/v1/sessions", body)["id"]
    with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120.0) as http:
        joined = http.patch(f"/v1/sessions/{sid}/agent", json={"add": ["notes"]})
        assert joined.status_code == 200, joined.text

        def turn(said: str, tool: str, rules: list[dict[str, Any]]) -> list[Any]:
            clio.model.play(rules)
            with clio.client() as client:
                before = len(client.messages.list(sid))
                client.messages.post(sid, said)
                wait_for(
                    lambda: (
                        len(client.messages.list(sid)) > before + 1
                        and client.sessions.get(sid).status == "idle"
                    ),
                    240,
                    f"the turn {said!r}",
                )
                return tool_parts(client.messages.list(sid), tool)

        said = "find the notes tool"
        search = {"name": "search_tools", "arguments": {"query": f"select:{TOLD}"}}
        look = [
            {"when": {"user": said, "step": 0}, "reply": {"text": "Looking.", "calls": [search]}},
            {"when": {"after_tool": "search_tools"}, "reply": {"text": "It is not there."}},
        ]
        found = turn(said, "search_tools", look)
        said = str([part.to_dict() if hasattr(part, "to_dict") else part for part in found])
        assert "NOTES_KEY" in said and "needs_secret" in said, said + clio.explain()

        rows = f"/v1/plugins/{name}/notes/sign-ins"
        (row,) = http.get(rows).json()["sign_ins"]
        assert (row["name"], row["state"], row["servers"]) == (
            "NOTES_KEY",
            "needs_secret",
            ["notes"],
        )
        given = http.put(f"{rows}/NOTES_KEY", json={"secret": GIVEN})
        assert given.status_code == 200 and GIVEN not in given.text

        # The next message starts the server, beside the work; its tool is there soon after.
        said = "carry on"
        turn(said, "none", [{"when": {"user": said}, "reply": {"text": "Going on."}}])
        said, names = "ask the notes server", {"names": ["KEY", "GITHUB_TOKEN", "NOTES_KEY"]}
        parts = turn(said, TOLD, tool_turn(said, TOLD, names, say="On it.", then="Done."))
        (told,) = [part_text(part) for part in parts if part.type == "tool_result"]
        assert fingerprint(GIVEN) in told, told + clio.explain()
        assert "GITHUB_TOKEN" not in told and "NOTES_KEY" not in told, told
    clio.stop()

    # The vault has the secret, and no other file CLIO wrote.
    vault = clio.home / "config" / "storage-auth"
    files = [path for path in clio.root.rglob("*") if path.is_file() and not path.is_symlink()]
    held = [path for path in files if GIVEN.encode() in path.read_bytes()]
    assert held and all(path.is_relative_to(vault) for path in held), held
