"""What a script's agent brings itself: the record's ``content`` and the script plugin."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from clio import AgentDefinitionError, Secret, Subagent
from clio.marketplace import Marketplace, MarketplaceNotInstalled
from clio.marketplace.default import StandardAgent
from clio.mcp_server import McpServer, PluginRoot
from clio.script_plugin import SecretNotDelivered
from clio.skill import Skill
from clio_agent.client import ClioClient
from clio_agent.client.run_api import AgentNotAvailable
from clio_agent.gact.app import build_app
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StubAgent, _fresh_arc
from tests.test_plugins.helpers import plugin, write

CHEMIST = """
from clio import Agent


class Chemist(Agent):
    id = "chemist"
    version = "1.0.0"
    role = "a chemist"
"""


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    custom_marketplace(tmp_path, monkeypatch, plugins={"ndp": {}})
    return build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )


def write_skill(folder: Path, name: str, body: str = "Read the log first.") -> Skill:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: How to {name}.\n---\n{body}\n", encoding="utf-8"
    )
    return Skill.dir(folder)


def agent_class(tmp_path: Path) -> type[StandardAgent]:
    skill = write_skill(tmp_path / "read_logs", "read-logs")
    (skill.folder / "logo.png").write_bytes(b"\x89PNG\xff\x00")
    server = tmp_path / "stats_server"
    server.mkdir()
    (server / "main.py").write_text("print('hello')\n", encoding="utf-8")

    class Triage(StandardAgent):
        """A bug triager."""

        instructions = "Reproduce before you fix."
        skills = [skill, Skill.text("units", 'Units: "SI", always', "Lengths are in metres.")]
        mcp = [
            McpServer.stdio(
                "stats",
                "python",
                [PluginRoot / "stats_server/main.py"],
                files=[server],
                tools=["x"],
            )
        ]
        subagents = [Subagent("critic", prompt="Review the fix.", description="Reviews.")]

    return Triage


def get(client: ClioClient, path: str) -> dict[str, Any]:
    return dict(client._request("GET", path).json())


def session_agent(client: ClioClient, ref: str, **fields: Any) -> tuple[dict[str, Any], str]:
    created = client.sessions.create(agent=ref, unattended=True, **fields)
    answer = get(client, f"/v1/sessions/{created.id}/agent")
    return answer["resolution"], created.id


def plugin_rows(client: ClioClient) -> list[dict[str, Any]]:
    return list(get(client, "/v1/plugins")["plugins"])


def signed(client: ClioClient, cls: type[StandardAgent], **files: Any) -> dict[str, Any]:
    """``cls``'s record with other content, signed as the client signs it."""

    from clio.agent import _checksum

    body = {key: value for key, value in cls.wire().items() if key != "checksum"}
    body["content"] = {"files": {**body["content"]["files"], **files}}
    return {**body, "checksum": _checksum(body)}


def put(client: ClioClient, record: dict[str, Any]) -> httpx.Response:
    return client._http.put("/v1/agents/script", json=record)


def test_what_a_class_brings_reaches_its_session_and_no_plugin_list(
    client: ClioClient, tmp_path: Path
) -> None:
    cls = agent_class(tmp_path)
    ref = client._agent_ref(cls)
    assert ref == "script/triage"
    resolution, session_id = session_agent(client, ref)

    brought = resolution["plugins"][-1]
    assert (brought["id"], brought["marketplace"]) == ("triage", "script")
    assert brought["provenance"]["label"] == "from the script"
    skill = next(row for row in resolution["skills"] if row["id"] == "read-logs")
    assert skill["plugin"] == "triage"
    assert (Path(skill["path"]).parent / "logo.png").read_bytes() == b"\x89PNG\xff\x00"
    written = next(row for row in resolution["skills"] if row["id"] == "units")
    assert written["description"] == 'Units: "SI", always'
    assert "Lengths are in metres." in Path(written["path"]).read_text(encoding="utf-8")
    server = resolution["mcp_servers"]["stats"]
    assert server["required"] is True and server["offered_tools"] == ["x"]
    assert [row["id"] for row in resolution["subagents"] if row["plugin"] == "triage"] == ["critic"]
    # The script's text is the last thing the agent's prompt says about its work.
    assert resolution["prompt"]["text"].rstrip().endswith("Reproduce before you fix.")

    trusted = client.sessions.get(session_id).metadata["unattended_trusted"]
    assert [(row["plugin"], row["marketplace"]) for row in trusted] == [("triage", "script")]

    assert not [row for row in plugin_rows(client) if row["marketplace"] == "script"]
    markets = get(client, "/v1/plugins/marketplaces")["marketplaces"]
    assert "script" not in {row["name"] for row in markets}
    listed = get(client, "/v1/agents")["agents"]
    row = next(row for row in listed if row["ref"] == ref)
    assert {"ref": "script/triage", "layer": "script"} in row["plugins"]


def test_a_changed_file_is_sent_again_and_reaches_the_next_session(
    client: ClioClient, tmp_path: Path
) -> None:
    cls = agent_class(tmp_path)
    before, _sid = session_agent(client, client._agent_ref(cls) or "")
    write_skill(tmp_path / "read_logs", "read-logs", "Read the newest log first.")
    after, _sid = session_agent(client, client._agent_ref(cls) or "")
    assert after["digest"] != before["digest"]
    path = next(row["path"] for row in after["skills"] if row["id"] == "read-logs")
    assert "newest" in Path(path).read_text(encoding="utf-8")
    # The earlier conversation keeps the files it started with.
    old = next(row["path"] for row in before["skills"] if row["id"] == "read-logs")
    assert "newest" not in Path(old).read_text(encoding="utf-8")

    class Plain(StandardAgent):
        """The same agent, bringing nothing."""

        id = "triage"

    plain, _sid = session_agent(client, client._agent_ref(Plain) or "")
    assert "script" not in {row["marketplace"] for row in plain["plugins"]}


def test_refused_content_names_the_reason_and_keeps_the_earlier_definition(
    client: ClioClient, tmp_path: Path
) -> None:
    cls = agent_class(tmp_path)
    kept = put(client, cls.wire())
    assert kept.status_code == 200, kept.text
    digest = session_agent(client, "script/triage")[0]["digest"]

    big = base64.b64encode(b"\xff" * (2 * 1024 * 1024 + 1)).decode()
    for files, code in (
        ({"ai.iowarp.clio/tools/run.py": "print()"}, "script_content_part_unsupported"),
        ({"hooks/hooks.json": "{}"}, "script_content_part_unsupported"),
        ({"../out.md": "x"}, "script_content_invalid"),
        ({"plugin.json": '{"name": "other"}'}, "script_content_invalid"),
        ({"skills/bad/SKILL.md": "no frontmatter"}, "script_content_invalid"),
        ({"model.bin": {"base64": big}}, "script_content_too_large"),
        ({f"notes/{n}.md": "x" for n in range(128)}, "script_content_too_large"),
    ):
        refused = put(client, signed(client, cls, **files))
        assert (refused.status_code, refused.json()["error"]["error"]) == (422, code), files
    message = refused.json()["error"]["message"]
    assert "128 files" in message and "2097152 bytes" in message
    record = cls.wire()
    record["content"]["files"]["notes.md"] = "changed after signing"
    assert put(client, record).json()["error"]["error"] == "script_agent_checksum_mismatch"
    assert session_agent(client, "script/triage")[0]["digest"] == digest

    class Named(StandardAgent):
        """An agent with the id of a plugin it carries."""

        id = "shell"
        instructions = "Say hello."

    with pytest.raises(AgentNotAvailable, match="give the agent another id"):
        client._agent_ref(Named)


def test_a_subagent_of_the_script_runs_with_its_plugins_and_its_own_prompt(
    app: Any, client: ClioClient, tmp_path: Path
) -> None:
    from clio_agent.gact.agents.resolution import session_resolution

    _resolution, session_id = session_agent(client, client._agent_ref(agent_class(tmp_path)) or "")
    child = app.state.plugin_service.resolve_subagent(session_resolution(app, session_id), "critic")
    assert child.agent["ref"] == "script/triage#critic"
    assert child.prompt_text.startswith("Review the fix.")
    assert "Reproduce before you fix." not in child.prompt_text
    assert "read-logs" in {row["id"] for row in child.skills}


def test_a_marketplace_folder_is_checked_at_once_and_installed_with_the_agent(
    client: ClioClient, tmp_path: Path
) -> None:
    folder = tmp_path / "our-plugins"
    tool = (
        "from clio import tool\n\n\n@tool\ndef fit(x: int) -> int:\n    '''Fit.'''\n    return x\n"
    )
    plugin(folder / "plugins", "fitting", files={"ai.iowarp.clio/tools/fit.py": tool})
    ours = Marketplace.path(folder)
    with pytest.raises(AgentDefinitionError, match=r"no plugin 'fiting'\. It has: fitting\."):
        ours.plugin("fiting")

    class Lab(StandardAgent):
        """Fits spectra."""

        plugins = [ours.plugin("fitting")]

    resolution, session_id = session_agent(client, client._agent_ref(Lab) or "")
    assert "fit" in {row["name"] for row in resolution["tools"]}
    trusted = client.sessions.get(session_id).metadata["unattended_trusted"]
    assert [(row["plugin"], row["marketplace"]) for row in trusted] == [("fitting", "our-plugins")]

    # An edit of the script's own folder reaches the next run, although its code changed.
    plugin(
        folder / "plugins",
        "fitting",
        files={"ai.iowarp.clio/tools/fit.py": tool.replace("def fit", "def refit")},
    )
    changed, _sid = session_agent(client, client._agent_ref(Lab) or "")
    assert "refit" in {row["name"] for row in changed["tools"]}

    write(folder / "agents" / "chemist.py", CHEMIST)
    agent, _sid = session_agent(client, client._agent_ref(ours.agent("chemist")) or "")
    assert (agent["agent"]["ref"], agent["agent"]["role"]) == ("our-plugins/chemist", "a chemist")

    gone = Marketplace("https://127.0.0.1:9/acme/lab-plugins.git", ref="v1")
    with pytest.raises(MarketplaceNotInstalled, match="127.0.0.1:9"):
        client._agent_ref(gone.agent("chemist"))


def test_a_secret_stays_out_of_the_record_and_needs_a_server_the_script_started(
    client: ClioClient,
) -> None:
    class Reader(StandardAgent):
        """Reads the team's documents."""

        mcp = [
            McpServer.http(
                "docs", "https://mcp.example.org/mcp", headers={"Authorization": Secret("hunter2")}
            )
        ]

    assert "hunter2" not in json.dumps(Reader.wire())
    with pytest.raises(SecretNotDelivered, match="docs"):
        client._agent_ref(Reader)
    with pytest.raises(AgentDefinitionError, match="cannot be an argument"):
        McpServer.stdio("docs", "docs-mcp", [Secret("hunter2")])  # type: ignore[list-item]
