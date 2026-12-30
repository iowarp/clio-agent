"""What a plugin's MCP server is given: its plugin's secrets and settings, and nothing of
CLIO's own environment. A real server says what it was started with."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from clio_agent import paths
from clio_agent.gact.agents.resolution import session_server_set
from clio_agent.gact.app import build_app
from clio_agent.plugins.check import check
from clio_agent.plugins.servers import server_set_declarations
from clio_agent.tools.mcp_config import MCPServerSpec, load_mcp_servers, transport_for
from tests._plugin_fixtures import custom_marketplace
from tests.fixtures.environment_server import fingerprint
from tests.test_client.conftest import StubAgent, _fresh_arc
from tests.test_plugins.helpers import plugin, write

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "environment_server.py"
#: What CLIO's own process holds. No server of a plugin may see one of them.
OWN = {
    "ANTHROPIC_API_KEY": "sk-ant-of-clio",
    "CLIO_AUTH_TOKEN": "clio-token",
    "GITHUB_TOKEN": "ghp-of-clio",
    "API_KEY": "key-in-clios-environment",
}
GIVEN = {"first": "osprey-1", "second": "plover-2"}
#: What a server names to sign in to other machines as the person.
SIGNS_IN = {"SSH_AUTH_SOCK": "${CLIO_SSH_AGENT:-}", "KRB5CCNAME": "${CLIO_KERBEROS_TICKET:-}"}
DEFAULTS = {"EXTRA": "none", "PLACE": "attic", "OFFSET": ""}


def servers(**fields: Any) -> dict[str, Any]:
    entry = {"type": "stdio", "command": "python3", "args": ["${PLUGIN_ROOT}/server.py"]}
    return {**entry, **fields}


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for name, value in OWN.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CLIO_MCP_SESSION_WARMUP", "0")
    code = {"server.py": SERVER.read_text(encoding="utf-8")}
    where = {"name": "WHERE", "title": "Where", "default": "attic"}
    offset = {"name": "OFFSET", "title": "Offset", "default": ""}
    first = servers(
        env={
            "KEY": "${API_KEY}",
            "EXTRA": "${EXTRA_KEY:-none}",
            "PLACE": "${WHERE}",
            "OFFSET": "${OFFSET}",
        }
    )
    first["args"].append("--where=${WHERE}")
    custom_marketplace(
        tmp_path,
        monkeypatch,
        plugins={
            "first": {
                "servers": {"first-env": first},
                "ext": {"settings": [where, offset]},
                "files": code,
            },
            "second": {
                "servers": {"second-env": servers(env={"KEY": "${API_KEY}", **SIGNS_IN})},
                "files": code,
            },
        },
    )
    app = build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )
    with TestClient(app, headers={"Authorization": f"Bearer {OWN['CLIO_AUTH_TOKEN']}"}) as http:
        app.state.plugin_service.ready()
        yield http


def conversation(client: TestClient, **fields: Any) -> str:
    delta = {"agent_delta": {"add": ["first", "second"], "remove": []}}
    body = {"agent": {"id": "clio/standard"}, "metadata": delta, **fields}
    made = client.post("/v1/sessions", json=body)
    assert made.status_code < 300, made.text
    return str(made.json()["id"])


def specs(client: TestClient, session: str) -> dict[str, MCPServerSpec]:
    declared = server_set_declarations(session_server_set(client.app, session))
    assert not any(value in json.dumps(declared) for value in (*GIVEN.values(), *OWN.values()))
    return load_mcp_servers(plugin_servers=declared)


async def told(spec: MCPServerSpec, folder: Path) -> dict[str, Any]:
    """What a started server says of itself."""

    async with Client(transport_for(spec, cwd=str(folder))) as server:
        answer = await server.call_tool("environment", {})
    return dict(json.loads(answer.content[0].text))


def market(client: TestClient) -> str:
    rows = client.get("/v1/plugins").json()["plugins"]
    return next(str(row["marketplace"]) for row in rows if row["id"] == "first")


async def test_each_plugin_gets_its_own_secret_and_nothing_of_clios(
    client: TestClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    session, name = conversation(client), market(client)

    # Before the person gives it, the server waits, and says for what.
    waiting = specs(client, session)["first-env"]
    assert waiting.needs_secret == ("API_KEY",) and not waiting.usable
    rows = client.get(f"/v1/plugins/{name}/first/sign-ins").json()["sign_ins"]
    states = {row["name"]: (row["state"], row["servers"], row["optional"]) for row in rows}
    assert states == {
        "API_KEY": ("needs_secret", ["first-env"], False),
        "EXTRA_KEY": ("needs_secret", ["first-env"], True),
    }

    answers = [
        client.put(f"/v1/plugins/{name}/{owner}/sign-ins/API_KEY", json={"secret": value})
        for owner, value in GIVEN.items()
    ]
    assert [answer.status_code for answer in answers] == [200, 200]

    started = specs(client, session)
    first = await told(started["first-env"], tmp_path)
    second = await told(started["second-env"], tmp_path)
    assert first["environment"]["KEY"] == fingerprint(GIVEN["first"])
    assert second["environment"]["KEY"] == fingerprint(GIVEN["second"])
    others = {name: first["environment"][name] for name in ("EXTRA", "PLACE", "OFFSET")}
    assert others == {name: fingerprint(text) for name, text in DEFAULTS.items()}
    assert first["arguments"] == ["--where=attic"]
    for told_by in (first, second):
        assert told_by["environment"]["PATH"]
        for held, value in OWN.items():
            assert held not in told_by["environment"], held
            assert fingerprint(value) not in told_by["environment"].values(), held

    # Nothing CLIO keeps, says or logs has either value.
    said = [answer.text for answer in answers] + [caplog.text]
    for path in ("", "/agent", "/messages"):
        said.append(client.get(f"/v1/sessions/{session}{path}").text)
    said.append(client.get(f"/v1/plugins/{name}/review").text)
    said.append(client.get("/v1/mcp/servers", params={"session_id": session}).text)
    said += [
        file.read_bytes().decode("utf-8", "replace")
        for file in tmp_path.rglob("*")
        if file.is_file() and not file.is_symlink()
    ]
    for value in GIVEN.values():
        assert not [text[:200] for text in said if value in text]

    gone = client.delete(f"/v1/plugins/{name}/first/sign-ins/API_KEY")
    assert gone.status_code == 200
    assert specs(client, session)["first-env"].needs_secret == ("API_KEY",)
    assert specs(client, session)["second-env"].usable


def test_a_claude_code_plugin_is_given_its_secret_too(client: TestClient, tmp_path: Path) -> None:
    market = tmp_path / "claude-market"
    row = {"name": "notes", "source": "./plugins/notes", "description": "Notes."}
    listed = {"name": "notes-market", "owner": {"name": "Ada"}, "plugins": [row]}
    kv = {"command": "kv", "args": ["serve"], "env": {"KV": "${KV_KEY}"}}
    write(market / ".claude-plugin" / "marketplace.json", json.dumps(listed))
    folder = market / "plugins" / "notes"
    write(folder / ".claude-plugin" / "plugin.json", json.dumps({"name": "notes"}))
    write(folder / ".mcp.json", json.dumps({"mcpServers": {"kv": kv}}))
    added = client.post("/v1/plugins/marketplaces", json={"source": str(market)})
    assert added.status_code == 201, added.text

    (shown,) = client.get("/v1/plugins/notes-market/review").json()["cards"]
    lines = {line["kind"]: line for line in shown["card"]["lines"]}
    assert lines["starts"]["command"] == ["kv", "serve"]
    assert (lines["secret"]["name"], lines["secret"]["holder"]) == ("KV_KEY", "kv")
    given = client.put("/v1/plugins/notes-market/notes/sign-ins/KV_KEY", json={"secret": "k"})
    assert [row["state"] for row in given.json()["sign_ins"]] == ["ready"]


async def test_a_script_gives_each_plugin_its_own(client: TestClient, tmp_path: Path) -> None:
    given = {"plugins": {"first": {"API_KEY": "run-1", "WHERE": "cellar"}}}
    session = conversation(client, unattended=True, inputs=given)
    started = specs(client, session)
    first = await told(started["first-env"], tmp_path)
    given_first = [first["environment"][name] for name in ("KEY", "PLACE")]
    assert given_first == [fingerprint("run-1"), fingerprint("cellar")]
    assert started["second-env"].needs_secret == ("API_KEY",)


async def test_only_a_server_that_names_the_ssh_agent_gets_it(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, name = conversation(client), market(client)
    for owner, value in GIVEN.items():
        client.put(f"/v1/plugins/{name}/{owner}/sign-ins/API_KEY", json={"secret": value})
    socket = str(tmp_path / "agent.sock")
    monkeypatch.setenv("SSH_AUTH_SOCK", socket)
    monkeypatch.delenv("KRB5CCNAME", raising=False)
    started = specs(client, session)
    named = (await told(started["second-env"], tmp_path))["environment"]
    other = (await told(started["first-env"], tmp_path))["environment"]
    assert named["SSH_AUTH_SOCK"] == fingerprint(socket) and "SSH_AUTH_SOCK" not in other
    assert "KRB5CCNAME" not in named  # the person has no ticket: it is not set to nothing

    review = client.get(f"/v1/plugins/{name}/review").json()["cards"]
    said = {
        row["card"]["id"]: [
            (line["identity"], line["holder"])
            for line in row["card"]["lines"]
            if line["kind"] == "identity"
        ]
        for row in review
        if row["card"]["id"] in GIVEN
    }
    assert said == {
        "first": [],
        "second": [("ssh_agent", "second-env"), ("kerberos", "second-env")],
    }


def test_a_prompt_reads_the_plugins_settings_and_nothing_of_clios(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", OWN["GITHUB_TOKEN"])
    setting = {"name": "LAB", "title": "Lab", "default": "Basement 2"}
    text = "---\nid: notes.lab\nsection: domain\n---\nThe lab is {{env.LAB}}.%s\n"
    where = "ai.iowarp.clio/prompt/lab.md"
    good = plugin(tmp_path, "notes", ext={"settings": [setting]}, files={where: text % ""})
    from clio_agent.plugins.compose import compose
    from clio_agent.plugins.loader import load_plugin
    from clio_agent.plugins.server_variables import setting_texts

    record = load_plugin(good, trusted=True)
    made = compose(
        identity={},
        fragments=[("notes", fragment) for fragment in record.fragments],
        tools=(),
        plugins=("notes",),
        settings={"notes": setting_texts(record)},
    )
    assert "The lab is Basement 2." in made.text
    write(good / where, text % " {{env.GITHUB_TOKEN}}")
    (row,) = [row for target in check(good).targets for row in target.diagnostics if not target.ok]
    assert row.code == "plugin_variable_undeclared" and "GITHUB_TOKEN" in row.message


@pytest.mark.parametrize(
    "entry",
    [
        {"args": ["${PLUGIN_ROOT}/server.py", "--key=${API_KEY}"]},
        {"type": "streamable-http", "url": "https://${API_HOST}.example.org/mcp"},
    ],
)
def test_a_name_nothing_fills_is_a_finding(tmp_path: Path, entry: dict[str, Any]) -> None:
    remote = entry.get("type") == "streamable-http"
    folder = plugin(tmp_path, "open", servers={"open": entry if remote else servers(**entry)})
    report = check(folder)
    (row,) = [row for target in report.targets for row in target.diagnostics if not target.ok]
    assert row.code == "plugin_variable_undeclared" and "Secret.env" in row.fix


def test_a_class_names_a_secret_with_secret_env(tmp_path: Path) -> None:
    text = """
        from clio import McpServer, Plugin, Secret

        class Notes(Plugin):
            \"\"\"Notes.\"\"\"
            mcp = [McpServer.stdio("notes", "notes", env={"KEY": %s})]
    """
    for given, codes in (
        ('Secret.env("API_KEY")', []),
        ('"${API_KEY}"', ["plugin_variable_undeclared"]),
    ):
        file = write(tmp_path / "notes.py", textwrap.dedent(text % given))
        report = check(file)
        rows = [row for target in report.targets for row in target.diagnostics]
        assert [row.code for row in rows if row.severity == "error"] == codes


async def test_a_peers_program_gets_what_its_class_names(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.gact.external_agents.acp_launch import build_launch_plan
    from clio_agent.gact.external_agents.peer_process import PeerProcess
    from clio_agent.gact.external_agents.types import ExternalAgentDeclaration, ExternalAgentError
    from clio_agent.plugins.plugin_secrets import set_plugin_secret

    show = "import json, os; print(json.dumps(sorted(os.environ)), flush=True)"
    peer = ExternalAgentDeclaration(
        id="notebook",
        plugin_id="notebook",
        protocol="acp",
        title="Notebook",
        marketplace="notes-market",
        command=sys.executable,
        args=("-c", show),
        env=("API_KEY",),
    )

    def plan() -> Any:
        return build_launch_plan(
            peer,
            None,
            session_id="s",
            cwd=str(tmp_path),
            instance_home=str(tmp_path),
            proxy_url=None,
            proxy_token=None,
            proxy_token_env="CLIO_PROXY",
            model_id="",
            model_protocol="",
            model_metadata=None,
            mcp_servers=(),
            metadata=None,
        )

    with pytest.raises(ExternalAgentError) as lacking:
        plan()
    assert lacking.value.reason == "needs_secret" and "API_KEY" in str(lacking.value)
    set_plugin_secret("notes-market", "notebook", "API_KEY", "heron-3")
    made = plan()
    assert made.env == {"API_KEY": "heron-3"}
    process = await PeerProcess.spawn(made.argv, cwd=made.cwd, env=made.env)
    try:
        seen = json.loads(await process.process.stdout.readline())
    finally:
        await process.aclose()
    assert {"API_KEY", "PATH"} <= set(seen)
    assert not {"ANTHROPIC_API_KEY", "CLIO_AUTH_TOKEN", "GITHUB_TOKEN"} & set(seen)


async def test_a_persons_own_server_gets_what_their_file_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in {**OWN, "UV_INDEX_URL": "https://me:pass@index.example.org"}.items():
        monkeypatch.setenv(name, value)
    home = tmp_path / "home"
    monkeypatch.setenv("CLIO_AGENT_HOME", str(home))
    copied = shutil.copy(SERVER, tmp_path / "server.py")
    declared = {"mine": {"command": sys.executable, "args": [str(copied)]}}
    declared["mine"]["env"] = {"GITHUB_TOKEN": "${GITHUB_TOKEN}"}
    # A file cannot name a plugin's secrets.
    declared["mine"]["plugin_variables"] = {"plugin": "first", "secrets": ["API_KEY"]}
    write(
        paths.user_config_dir_for(Path.home(), os.environ) / "mcp.yaml",
        json.dumps({"mcp_servers": declared}),
    )
    spec = load_mcp_servers(cwd=tmp_path)["mine"]
    seen = (await told(spec, tmp_path))["environment"]
    assert seen["GITHUB_TOKEN"] == fingerprint(OWN["GITHUB_TOKEN"])
    assert not {"ANTHROPIC_API_KEY", "CLIO_AUTH_TOKEN", "API_KEY", "UV_INDEX_URL"} & set(seen)
