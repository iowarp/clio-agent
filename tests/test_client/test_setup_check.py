"""What a script lacks on a machine: listed all at once before a session, and then given."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from clio import Anthropic, McpServer, Secret, data
from clio.data import attach
from clio.marketplace import Marketplace
from clio.marketplace.default import ClioCoder, StandardAgent
from clio.script_secrets import secrets_with_session
from clio.settings import SettingValue
from clio.setup_check import (
    MissingSetting,
    Question,
    SetupRequired,
    from_environment,
    give,
    look,
    require,
)
from clio_agent.client import ClioClient
from clio_agent.client.connection import MissingModel
from clio_agent.client.model_check import ModelUse
from clio_agent.gact.app import build_app
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StubAgent, _fresh_arc

CONNECTORS = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"
OURS = Marketplace.path(CONNECTORS / "marketplace")
KEEPER = OURS.plugin("fixture-secret-skills")


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("CLIO_CONNECTOR_CATALOG_DIRS", str(CONNECTORS))
    monkeypatch.setenv("CLIO_CONNECTOR_FIXTURE_PYTHON", sys.executable)
    monkeypatch.setenv("CLIO_CONNECTOR_FIXTURE_DIR", str(CONNECTORS.parent))
    for name in ("ANTHROPIC_API_KEY", "KEEPER_TOKEN", "S3_ID", "S3_KEY"):
        monkeypatch.delenv(name, raising=False)
    custom_marketplace(tmp_path, monkeypatch, plugins={"coding": {}})
    return build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )


class Keeper(StandardAgent):
    """A keeper."""

    plugins = [KEEPER(token=Secret.env("KEEPER_TOKEN"))]


class Everything(Keeper):
    """An agent that lacks one of each."""

    mcp = [McpServer.stdio("docs", "docs-server", env={"KEY": Secret.vault("docs-key")})]


def sent(client: ClioClient, cls: type[StandardAgent]) -> type[StandardAgent]:
    with secrets_with_session():
        client._agent_ref(cls)
    return cls


def test_only_the_builtin_coding_launcher_requires_a_server_model(
    app: Any, client: ClioClient
) -> None:
    class OtherLauncher(ClioCoder):
        launcher = {"module": "other.launcher", "attr": "CoderLauncher"}

    app.state.agent = None
    assert require(client, OtherLauncher, {}) == ModelUse("", "", "server")
    with pytest.raises(MissingModel):
        require(client, ClioCoder, {})

    chosen = {"provider_id": "ollama", "model_id": "qwen3"}
    client._request("PATCH", "/v1/session-defaults", json=chosen)
    assert require(client, ClioCoder, {}) == ModelUse("ollama", "qwen3", "server")


def test_everything_missing_is_listed_at_once(
    client: ClioClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = {
        "model": SettingValue(Anthropic("claude-sonnet-5-5"), "class:Everything"),
        "data": SettingValue(
            [
                data.s3("s3://lab/runs", access_key=Secret.env("S3_ID"), secret_key=Secret("k")),
                data.globus("9d6d-collection"),
            ],
            "class:Everything",
        ),
    }
    with pytest.raises(SetupRequired) as refused:
        require(client, sent(client, Everything), settings)
    lacks = {(item.kind, item.lacks) for item in refused.value.missing}
    assert lacks == {
        ("model", "no API key"),
        ("plugin", "needs 'token' (a secret); KEEPER_TOKEN is not set"),
        ("server", "needs KEY: no secret is saved as 'docs-key'"),
        ("data", "needs access_key_id, which Secret.env('S3_ID') does not have"),
        ("data", "needs a Globus sign-in"),
    }
    assert "clio-agent setup" in str(refused.value)
    assert not client.sessions.list()

    # On a machine nobody is at, each answer comes from the variable the item names.
    (docs,) = [item for item in refused.value.missing if item.kind == "server"]
    monkeypatch.setenv("DOCS_KEY", "key-of-docs")
    assert give(client, docs, from_environment, say=lambda _text: None)
    assert Secret.vault("docs-key").reveal() == "key-of-docs"
    assert docs not in look(client, Everything, settings)[1]


def test_an_input_saved_once_is_not_missing_again(
    client: ClioClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-of-this-script")
    settings = {"model": SettingValue(Anthropic("claude-sonnet-5-5"), "class:Keeper")}
    with pytest.raises(MissingSetting) as refused:
        require(client, sent(client, Keeper), settings)
    (item,) = refused.value.missing

    asked: list[Question] = []

    def answer(question: Question) -> str:
        asked.append(question)
        return "tok-saved"

    assert give(client, item, answer, say=lambda _text: None)
    assert asked[0].secret and asked[0].item is item
    model, missing = look(client, Keeper, settings)
    assert missing == [] and model is not None


def test_a_source_is_attached_once(client: ClioClient, tmp_path: Path) -> None:
    folder, root = tmp_path / "gauges", tmp_path / "work"
    folder.mkdir()
    root.mkdir()
    workspace = client.workspaces.create(name="work", root_path=str(root)).id
    (first,) = attach(client, workspace, [data.folder(folder, label="gauges")])
    assert (first.provider, first.label, first.mode) == ("local", "gauges", "read_only")
    client.sources.disconnect(workspace, first.id)
    (again,) = attach(client, workspace, [data.folder(folder, label="gauges")])
    assert again.id == first.id and again.connected
    assert len(client.sources.list(workspace)) == 1
