"""``Provider``: the model a script's runs use, its server environment and its sessions."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from clio_agent.client import ClioOptions, Provider
from clio_agent.client import connection as conn


def test_server_env_names_the_provider_model_and_its_own_key_variable() -> None:
    provider = Provider("anthropic", model="claude-sonnet-5-5", api_key="sk-test")
    assert provider.server_env() == {
        "CLIO_LM_PROVIDER": "anthropic",
        "CLIO_LM_MODEL": "claude-sonnet-5-5",
        "ANTHROPIC_API_KEY": "sk-test",
    }


def test_a_key_from_the_environment_is_not_copied_and_never_printed() -> None:
    signed_in = Provider("claude_code", model="claude-sonnet-5-5")
    assert signed_in.server_env() == {
        "CLIO_LM_PROVIDER": "claude_code",
        "CLIO_LM_MODEL": "claude-sonnet-5-5",
    }
    keyed = Provider("openai", model="gpt-5", api_key="sk-secret", api_base="http://proxy/v1")
    assert "sk-secret" not in repr(keyed) and "sk-secret" not in repr(ClioOptions(provider=keyed))
    assert keyed.server_env()["CLIO_LM_API_BASE"] == "http://proxy/v1"
    assert keyed.key_env == "OPENAI_API_KEY"


def test_a_provider_without_its_own_key_variable_uses_the_generic_one() -> None:
    assert Provider("vllm", model="local").key_env == "CLIO_LM_API_KEY"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"id": "claud", "model": "x"}, "Unknown provider 'claud'; choose one of: "),
        ({"id": "anthropic", "model": " "}, "needs a model"),
        ({"id": "", "model": "x"}, "must not be empty"),
    ],
)
def test_a_wrong_provider_fails_when_written(kwargs: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Provider(**kwargs)


def test_sessions_run_on_the_provider_unless_a_model_is_named() -> None:
    provider = Provider("claude_code", model="claude-haiku-5-5")
    assert ClioOptions(provider=provider).session_model == "claude_code/claude-haiku-5-5"
    assert ClioOptions(provider=provider, model="openai/gpt-5").session_model == "openai/gpt-5"
    assert ClioOptions().session_model is None
    overridden = ClioOptions(provider=provider).with_overrides(model="anthropic/claude-opus-5-5")
    assert overridden.session_model == "anthropic/claude-opus-5-5"


def test_a_started_server_gets_the_provider_in_its_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from clio_agent import serve

    seen: dict[str, Any] = {}

    def fake_ensure(port: int, host: str, **kwargs: Any) -> str:
        seen.update(kwargs)
        return f"http://{host}:{port}"

    monkeypatch.setattr(serve, "ensure_server", fake_ensure)
    monkeypatch.setattr(serve, "last_action", lambda: {"reason": "spawned"})
    provider = Provider("anthropic", model="claude-sonnet-5-5", api_key="sk-test")
    monkeypatch.setattr(conn, "_answers", lambda *_a: False)
    http = httpx.Client(base_url="http://127.0.0.1:9")
    options = ClioOptions(url="http://127.0.0.1:9", provider=provider)
    assert conn._attach_or_start(options, http, None, {"EXTRA": "1"}).started
    assert seen["env"]["ANTHROPIC_API_KEY"] == "sk-test"
    assert seen["env"]["CLIO_LM_MODEL"] == "claude-sonnet-5-5"
    assert seen["env"]["EXTRA"] == "1"
    seen.clear()
    conn._attach_or_start(ClioOptions(url="http://127.0.0.1:9"), http, None, None)
    assert seen["env"] is None  # no provider: the server reads CLIO's own settings


@pytest.mark.parametrize(
    ("text", "cls", "model"),
    [
        ("claude_code/claude-sonnet-5-5", "ClaudeCode", "claude-sonnet-5-5"),
        ("anthropic/claude-sonnet-5-5", "Anthropic", "claude-sonnet-5-5"),
        ("openrouter/anthropic/claude-sonnet-5-5", "OpenRouter", "anthropic/claude-sonnet-5-5"),
    ],
)
def test_parse_gives_the_provider_class(text: str, cls: str, model: str) -> None:
    import clio  # noqa: PLC0415

    provider = Provider.parse(text)
    assert type(provider) is getattr(clio, cls)
    assert provider.model == model


def test_parse_passes_a_key_only_to_a_provider_that_takes_one() -> None:
    assert Provider.parse("anthropic/claude-sonnet-5-5", api_key="sk-x").api_key == "sk-x"
    with pytest.raises(ValueError, match="claude_code takes no api_key"):
        Provider.parse("claude_code/claude-sonnet-5-5", api_key="sk-x")


@pytest.mark.parametrize(
    ("text", "message"),
    [("claude_code", "<provider>/<model>"), ("claud/x", "choose one of: .*claude_code")],
)
def test_parse_names_what_is_wrong(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Provider.parse(text)
