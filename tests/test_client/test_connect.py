"""Where CLIO runs, and whether the server there can run what the script asks for."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

import clio_agent
from clio_agent.client import ClioClient, ClioOptions
from clio_agent.client import connection as conn
from clio_agent.client.connection import (
    MissingModel,
    ModelNotReachable,
    ServerUnavailable,
    VersionMismatch,
)
from clio_agent.client.deploy import Local, Remote
from clio_agent.client.inprocess import StreamingASGITransport
from clio_agent.client.model_check import ModelUse, check_model
from clio_agent.client.providers import Anthropic, Ollama
from clio_agent.client.secret import Secret, SecretUnavailable

# --------------------------------------------------------------------------- #
# targets and secrets
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"home": "/srv/clio", "isolated": True}, "not both"),
        ({"own_vault": True}, "home of its own"),
        ({"in_process": True, "port": 17811}, "no port"),
        ({"isolated": True, "launch": False}, "always starts a server"),
        ({"home": "/srv/clio", "launch": False}, "give its port="),
    ],
)
def test_a_target_that_contradicts_itself_fails_where_it_is_written(
    kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        Local(**kwargs)


def test_a_secret_is_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = Secret("sk-hidden")
    shown = [
        secret,
        Anthropic("m", api_key=secret),
        Anthropic("m", api_key="sk-hidden"),
        Remote("https://clio.example.org", token=secret),
        Remote("https://clio.example.org", token="sk-hidden"),
        ClioOptions(token=secret, provider=Anthropic("m", api_key=secret)),
        ClioOptions(token="sk-hidden"),
    ]
    for value in shown:
        assert "sk-hidden" not in f"{value} {value!r}"
    assert Anthropic("m", api_key=secret).server_env()["ANTHROPIC_API_KEY"] == "sk-hidden"
    assert secret == Secret("sk-hidden") and secret != Secret("sk-other")

    named = Secret.env("TEAM_KEY")
    monkeypatch.delenv("TEAM_KEY", raising=False)
    with pytest.raises(SecretUnavailable, match="TEAM_KEY"):
        named.reveal()
    monkeypatch.setenv("TEAM_KEY", "sk-hidden")  # read when it is used
    assert named.reveal() == "sk-hidden"


# --------------------------------------------------------------------------- #
# connecting
# --------------------------------------------------------------------------- #


@pytest.fixture()
def attached(
    transport: StreamingASGITransport, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ClioClient]:
    """A client attached to a server it did not start: the real application, which has no
    model of its own."""

    monkeypatch.setattr(conn, "_answers", lambda *_a: True)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    client = ClioClient(ClioOptions(url="http://127.0.0.1:9", banner=False))
    client._http = httpx.Client(base_url="http://127.0.0.1:9", transport=transport)
    yield client
    client.close()


def test_a_server_of_another_version_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conn, "_answers", lambda *_a: True)
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        body = {"capabilities": {}, "versions": {"clio_agent": "0.1.2"}}
        return httpx.Response(200, json=body)

    http = httpx.Client(base_url="http://127.0.0.1:9", transport=httpx.MockTransport(handle))
    with pytest.raises(VersionMismatch) as raised:
        conn.open_connection(ClioOptions(url="http://127.0.0.1:9"), http)
    assert clio_agent.__version__ in str(raised.value) and "0.1.2" in str(raised.value)
    assert seen == ["/v1/capabilities"]  # nothing was registered with it


def test_a_connection_the_server_closed_is_made_again_or_named(
    transport: StreamingASGITransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy server closes an idle connection just as a request goes out on it."""

    monkeypatch.setattr(conn, "_answers", lambda *_a: True)
    left = {"closes": 1}

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/providers/lm" and left["closes"]:
            left["closes"] -= 1
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return transport.handle_request(request)

    for target in (Local(port=9), Remote("http://127.0.0.1:9")):
        for closes, connects in ((1, True), (100, False)):
            left["closes"] = closes
            client = ClioClient(ClioOptions(banner=False), on=target)
            client._http = httpx.Client(
                base_url="http://127.0.0.1:9", transport=httpx.MockTransport(handle)
            )
            if connects:
                assert client.open().connection is not None
            else:
                with pytest.raises(ServerUnavailable, match="broke while it was being set up"):
                    client.open()
            client.close()


def test_a_server_that_refuses_the_token_is_not_reported_as_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conn.httpx, "get", lambda *_a, **_k: httpx.Response(401))
    client = ClioClient(on=Remote("https://clio.example.org", token=Secret("sk-hidden")))
    with pytest.raises(ServerUnavailable, match="refused this script's token") as raised:
        client.open()
    client.close()
    assert "sk-hidden" not in str(raised.value)


# --------------------------------------------------------------------------- #
# the model a run will use
# --------------------------------------------------------------------------- #


def test_a_script_that_names_its_model_needs_none_on_the_server(
    app: Any, attached: ClioClient
) -> None:
    app.state.agent = None
    attached.open()
    assert attached.connection is not None and attached.connection.started is False
    use = check_model(attached, Ollama("qwen3"), agent_name="Triage")
    assert use == ModelUse("ollama", "qwen3", "script")


def test_no_model_anywhere_names_every_way_to_set_one(app: Any, attached: ClioClient) -> None:
    app.state.agent = None  # a server builds its agent only once it has a model
    with pytest.raises(MissingModel) as raised:
        check_model(attached, None, agent_name="Summarizer")
    message = str(raised.value)
    assert message.startswith("Summarizer has no model, and the CLIO server at ")
    assert "Summarizer.run(..., model=" in message and "CLIO_LM_MODEL" in message


def test_the_servers_default_for_new_sessions_is_used(attached: ClioClient) -> None:
    chosen = {"provider_id": "ollama", "model_id": "qwen3"}
    attached._request("PATCH", "/v1/session-defaults", json=chosen)
    assert check_model(attached, None, agent_name="Triage") == ModelUse("ollama", "qwen3", "server")


def test_a_provider_without_a_key_on_the_server_is_not_reachable(
    attached: ClioClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = "claude-sonnet-5-5"
    with pytest.raises(ModelNotReachable, match="no API key"):
        check_model(attached, Anthropic(model), agent_name="Triage")
    # A key the script names stays in the script: this server was already running.
    with pytest.raises(ModelNotReachable, match="never sent") as raised:
        check_model(attached, Anthropic(model, api_key=Secret("sk-hidden")), agent_name="Triage")
    assert "sk-hidden" not in str(raised.value)
    # The application reads this process's environment: now it has a key of its own.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-server")
    use = check_model(attached, Anthropic(model), agent_name="Triage")
    assert use == ModelUse("anthropic", model, "script")
