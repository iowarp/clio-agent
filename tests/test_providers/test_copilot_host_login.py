"""The host's ``copilot login`` as an HTTP wire for Code's model proxy.

* the token comes from ``$COPILOT_HOME/config.json`` (JSONC), keyed by the last user;
* each model's protocol follows the ``supported_endpoints`` its ``/models`` row lists,
  on the plan's own API host, and is cached so a forward does not re-read GitHub;
* every failure is typed: no login, a refused login, an unreachable API, a model the
  account does not offer, and ``wire_route`` carries the same reason.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from clio_agent.providers import http_wire
from clio_agent.providers.copilot import host_login

_API = "https://api.business.githubcopilot.com"
_MODELS = [
    {"id": "claude-haiku-5.5", "supported_endpoints": ["/v1/messages", "/chat/completions"]},
    {"id": "gpt-6.2-sol", "supported_endpoints": ["/responses", "/chat/completions"]},
    {"id": "gemini-4-neon", "supported_endpoints": ["/chat/completions"]},
    {"id": "embedder", "supported_endpoints": ["/embeddings"]},
]


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    host_login.clear_cache()
    yield
    host_login.clear_cache()


def _login(token: str = "gho_host") -> None:
    home = Path(os.environ["COPILOT_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    body = {
        "lastLoggedInUser": {"host": "https://github.com", "login": "octo"},
        "authTokens": {"https://github.com:octo": {"token": token}},
    }
    (home / "config.json").write_text("// managed by copilot\n" + json.dumps(body, indent=1))


def _transport(seen: list[httpx.Request], *, user_status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/copilot_internal/user":
            return httpx.Response(user_status, json={"endpoints": {"api": _API}})
        if str(request.url) == f"{_API}/models":
            return httpx.Response(200, json={"data": _MODELS})
        return httpx.Response(404)

    return httpx.MockTransport(handle)


@pytest.mark.parametrize(
    ("model", "base", "protocol"),
    [
        ("claude-haiku-5.5", f"{_API}/v1", "anthropic-messages"),
        ("gpt-6.2-sol", _API, "openai-responses"),
        ("gemini-4-neon", _API, "openai-chat-completions"),
    ],
)
def test_each_model_takes_the_wire_its_row_lists(model: str, base: str, protocol: str) -> None:
    _login()
    seen: list[httpx.Request] = []
    wire = host_login.model_wire(model, transport=_transport(seen))
    assert (wire.api_base, wire.protocol) == (base, protocol)
    assert wire.headers == {
        "authorization": "Bearer gho_host",
        "copilot-integration-id": "copilot-developer-cli",
    }
    assert seen[0].headers["authorization"] == "token gho_host"
    assert seen[1].headers["authorization"] == "Bearer gho_host"


def test_the_plan_host_and_model_list_are_cached() -> None:
    _login()
    seen: list[httpx.Request] = []
    transport = _transport(seen)
    host_login.model_wire("gpt-6.2-sol", transport=transport)
    host_login.model_wire("claude-haiku-5.5", transport=transport)
    assert len(seen) == 2


def test_a_model_without_an_engine_wire_is_typed() -> None:
    _login()
    for model in ("embedder", "not-offered"):
        with pytest.raises(host_login.HostLoginError) as caught:
            host_login.model_wire(model, transport=_transport([]))
        assert caught.value.reason == host_login.MODEL_UNAVAILABLE
        assert str(caught.value) == (
            f"GitHub Copilot does not offer {model!r} to this account; choose another of its models"
        )


def test_a_refused_login_is_typed() -> None:
    _login()
    with pytest.raises(host_login.HostLoginError) as caught:
        host_login.model_wire("gpt-6.2-sol", transport=_transport([], user_status=401))
    assert caught.value.reason == host_login.LOGIN_REFUSED
    assert "copilot login" in str(caught.value)


def test_an_unreadable_login_is_typed() -> None:
    home = Path(os.environ["COPILOT_HOME"])
    home.mkdir(parents=True)
    (home / "config.json").write_text("{not json")
    with pytest.raises(host_login.HostLoginError) as caught:
        host_login.host_token()
    assert caught.value.reason == host_login.LOGIN_UNREADABLE


def test_wire_route_serves_copilot_as_a_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    _login()
    transport = _transport([])
    real = host_login.model_wire
    monkeypatch.setattr(
        host_login, "model_wire", lambda model, **_kw: real(model, transport=transport)
    )
    route = http_wire.wire_route("copilot", model_id="claude-haiku-5.5")
    assert (route.api_base, route.protocol) == (f"{_API}/v1", "anthropic-messages")
    assert route.billing == "subscription"
    assert route.headers["copilot-integration-id"] == "copilot-developer-cli"


def test_wire_route_without_a_login_refuses_with_its_reason() -> None:
    with pytest.raises(http_wire.WireRouteError) as refused:
        http_wire.wire_route("copilot", model_id="gpt-6.2-sol")
    assert refused.value.reason == host_login.LOGIN_MISSING


def test_the_picker_lists_the_chat_models_an_engine_can_reach() -> None:
    _login()
    rows = [
        {**row, "model_picker_enabled": True, "capabilities": {"type": "chat"}} for row in _MODELS
    ]
    rows[0]["policy"] = {"state": "disabled"}
    rows[1]["policy"] = {"state": "enabled"}
    rows.append({"id": "hidden", "supported_endpoints": ["/responses"], "capabilities": {}})

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/copilot_internal/user":
            return httpx.Response(200, json={"endpoints": {"api": _API}})
        return httpx.Response(200, json={"data": rows})

    listed = host_login.picker_models(transport=httpx.MockTransport(handle))
    assert [row["id"] for row in listed] == ["gpt-6.2-sol", "gemini-4-neon"]
