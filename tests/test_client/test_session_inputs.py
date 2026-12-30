"""What a script gives one conversation (``inputs`` of ``POST /v1/sessions``).

An input reaches the conversations of its agent and no other, and no secret's value is in
anything the server stores, sends or logs.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

import pytest

from clio_agent.client import ClioAPIError, ClioClient
from clio_agent.gact import context
from clio_agent.gact.agents.resolution import session_server_set
from clio_agent.gact.app import build_app
from clio_agent.plugins.servers import server_set_declarations
from clio_agent.providers import credentials
from clio_agent.tools.mcp_config import load_mcp_servers
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StubAgent, _fresh_arc

CONNECTORS = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"
PLUGIN = "house"
CONNECTOR = "fixture-secret"
TOKEN = "tok-osprey-7731"
DOCS = "docs-heron-4410"
KEY = "sk-plover-9921"


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("CLIO_CONNECTOR_CATALOG_DIRS", str(CONNECTORS))
    monkeypatch.setenv("CLIO_CONNECTOR_FIXTURE_PYTHON", sys.executable)
    monkeypatch.setenv("CLIO_CONNECTOR_FIXTURE_DIR", str(CONNECTORS.parent))
    monkeypatch.setenv("CLIO_MCP_SESSION_WARMUP", "0")
    for name in ("DOCS_TOKEN", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    docs = {"type": "stdio", "command": "docs-server", "env": {"TOKEN": "${DOCS_TOKEN}"}}
    custom_marketplace(
        tmp_path,
        monkeypatch,
        plugins={
            PLUGIN: {"ext": {"follows": CONNECTOR, "connections": {CONNECTOR: CONNECTOR}}},
            "docs": {"servers": {"docs": docs}},
        },
    )
    return build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )


def new_session(client: ClioClient, inputs: dict[str, Any] | None = None) -> str:
    delta = {"agent_delta": {"add": [PLUGIN, "docs"], "remove": []}}
    fields = {"inputs": inputs} if inputs is not None else {}
    return client.sessions.create(
        agent="clio/standard", unattended=True, metadata=delta, fields=fields
    ).id


def servers(app: Any, session_id: str) -> dict[str, Any]:
    """The servers a session mounts, as they would be started."""

    declared = server_set_declarations(session_server_set(app, session_id))
    return load_mcp_servers(plugin_servers=declared)


def model_key(app: Any, session_id: str) -> str:
    app_token, token = context.set_app(app), context.set_session_id(session_id)
    try:
        return credentials.resolve("anthropic")
    finally:
        context.reset(token)
        context.reset(app_token)


INPUTS = {
    "plugins": {PLUGIN: {"token": TOKEN, "where": "attic"}, "docs": {"DOCS_TOKEN": DOCS}},
    "model_keys": {"anthropic": KEY},
}


def test_an_input_reaches_its_own_conversation_and_no_other(
    app: Any, client: ClioClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-the-servers-own")
    given, plain = new_session(client, INPUTS), new_session(client)

    mounted = servers(app, given)
    assert mounted[CONNECTOR].env["FIXTURE_TOKEN"] == TOKEN
    assert mounted[CONNECTOR].env["FIXTURE_WHERE"] == "attic"
    assert mounted["docs"].env["TOKEN"] == DOCS
    assert model_key(app, given) == KEY

    without = servers(app, plain)
    assert CONNECTOR not in without  # the person has not turned it on
    assert not without["docs"].usable and "DOCS_TOKEN" in without["docs"].validation_errors[0]
    assert model_key(app, plain) == "sk-the-servers-own"

    # Another run's token is another server, and the first one keeps its own.
    second = new_session(client, {"plugins": {PLUGIN: {"token": "tok-other"}}})
    assert servers(app, second)[CONNECTOR].env["FIXTURE_TOKEN"] == "tok-other"
    assert servers(app, given)[CONNECTOR].env["FIXTURE_TOKEN"] == TOKEN
    assert client.connectors.get(CONNECTOR).enabled is False

    # It ends with the conversation.
    client.sessions.delete(given)
    from clio_agent import run_secrets

    assert run_secrets.held(given) is None and run_secrets.held(second) is not None


def test_no_secret_is_stored_sent_or_logged(
    app: Any, client: ClioClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    session_id = new_session(client, INPUTS)
    client.messages.post(session_id, "hello")
    servers(app, session_id)

    row = client._request("GET", f"/v1/sessions/{session_id}").json()
    assert row["metadata"]["session_inputs"] == {
        "connectors": {CONNECTOR: ["token"]},
        "plugins": {"docs": ["DOCS_TOKEN"]},
        "model_keys": ["anthropic"],
    }
    said = [json.dumps(row), caplog.text]
    for path in ("agent", "messages", "settings", "events/history"):
        answer = client._http.get(f"/v1/sessions/{session_id}/{path}")
        said.append(answer.text)
    # A link is not something the server stored: the sandbox links its 300 MB executable three
    # times under here, and reading those took this process past 4 GB.
    said += [
        file.read_bytes().decode("utf-8", "replace")
        for file in tmp_path.rglob("*")
        if file.is_file() and not file.is_symlink()
    ]
    for secret in (TOKEN, DOCS, KEY):
        assert not [text[:200] for text in said if secret in text]


@pytest.mark.parametrize(
    ("inputs", "code", "says"),
    [
        ({"plugins": {PLUGIN: {}}}, "session_inputs_missing", "needs 'token'"),
        ({"plugins": {PLUGIN: {"tokn": TOKEN}}}, "session_input_unknown", "token, where"),
        ({"plugins": {"attic": {}}}, "session_input_plugin_unknown", "attic"),
        ({"plugins": {"docs": {"OTHER": "x"}}}, "session_input_unknown", "DOCS_TOKEN"),
        ({"plugins": {PLUGIN: {"token": TOKEN, "where": "-x"}}}, "session_input_invalid", "'-'"),
        ({"model_keys": {"nobody": KEY}}, "session_input_unknown", "nobody"),
    ],
)
def test_inputs_that_cannot_be_used_are_refused(
    client: ClioClient, inputs: dict[str, Any], code: str, says: str
) -> None:
    with pytest.raises(ClioAPIError) as refused:
        new_session(client, inputs)
    assert refused.value.error == code and says in str(refused.value)
    assert TOKEN not in str(refused.value) and KEY not in str(refused.value)


def test_a_conversation_is_given_its_inputs_again(app: Any, client: ClioClient) -> None:
    """What a script does when it continues a session after the server restarted."""

    from clio_agent import run_secrets

    session_id = new_session(client, INPUTS)
    run_secrets.forget(session_id)  # as after a restart
    assert CONNECTOR not in servers(app, session_id)
    assert model_key(app, session_id) == ""

    answer = client._request("PUT", f"/v1/sessions/{session_id}/inputs", json=INPUTS).json()
    assert answer["inputs"]["connectors"] == {CONNECTOR: ["token"]}
    assert servers(app, session_id)[CONNECTOR].env["FIXTURE_TOKEN"] == TOKEN
    assert model_key(app, session_id) == KEY
