"""The Code picker's catalog lists what a Code turn can reach.

* Copilot is answered from the host's ``copilot login``, not the Agent's SDK gate, and a
  missing or refused login names ``copilot login``;
* Claude Code follows the claude engine and ``claude auth status``;
* Codex always shows, signed out when its login is gone; any other provider shows only
  when ready.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.providers import code_models
from clio_agent.providers.copilot import host_login

_READY_ENGINE = SimpleNamespace(available=True, unavailable_reason="", fix="")


def _row(provider_id: str, health: str = "unavailable", models: int = 0) -> dict[str, Any]:
    return {
        "id": provider_id,
        "name": provider_id,
        "kind": provider_id,
        "endpoint": f"{provider_id}://",
        "health": health,
        "failure": "support is not installed" if health != "ready" else "",
        "client": {"source": "installed"},
        "models": [{"model_id": f"{provider_id}-{i}"} for i in range(models)],
    }


def _catalog(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"catalog_id": "c", "authoritative": "x", "providers": list(rows)}


def _ids(view: dict[str, Any]) -> dict[str, list[str]]:
    return {row["id"]: [m["model_id"] for m in row["models"]] for row in view["providers"]}


@pytest.fixture(autouse=True)
def _signed_out_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(code_models, "_claude_signed_in", lambda _binary: (False, "signed out"))


def test_copilot_is_answered_from_the_host_login(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = [
        {"id": "gpt-6.1-sol", "capabilities": {"limits": {"max_output_tokens": 64}}},
        {"id": "gemini-4-argon", "name": "Gemini 4 Argon"},
    ]
    monkeypatch.setattr(host_login, "picker_models", lambda **_: listed)

    view = code_models.code_catalog(_catalog(_row("copilot")), claude_engine=_READY_ENGINE)

    (copilot,) = view["providers"]
    assert (copilot["health"], copilot["failure"]) == ("ready", "")
    assert _ids(view) == {"copilot": ["gpt-6.1-sol", "gemini-4-argon"]}
    sol, gemini = copilot["models"]
    assert sol["output_limit"] == 64
    assert "display_name" not in sol
    assert gemini["display_name"] == "Gemini 4 Argon"
    assert "client" not in copilot


@pytest.mark.parametrize(
    ("reason", "says", "auth"),
    [
        (host_login.LOGIN_MISSING, "run `copilot login`", "missing"),
        (host_login.LOGIN_REFUSED, "expired", "rejected"),
        (host_login.API_UNREACHABLE, "no", "deferred"),
    ],
)
def test_a_copilot_login_problem_names_what_to_run(
    monkeypatch: pytest.MonkeyPatch, reason: str, says: str, auth: str
) -> None:
    def refuse(**_: Any) -> list[dict[str, Any]]:
        raise host_login.HostLoginError("no", reason=reason)

    monkeypatch.setattr(host_login, "picker_models", refuse)

    (copilot,) = code_models.code_catalog(_catalog(_row("copilot")), claude_engine=_READY_ENGINE)[
        "providers"
    ]

    assert copilot["health"] == "unavailable" and copilot["models"] == []
    assert says in copilot["failure"]
    assert copilot["auth"] == auth


def test_claude_follows_its_engine_and_sign_in() -> None:
    missing = SimpleNamespace(
        available=False, unavailable_reason="claude is not installed", fix="install it"
    )
    (no_cli,) = code_models.code_catalog(_catalog(_row("claude_code")), claude_engine=missing)[
        "providers"
    ]
    (signed_out,) = code_models.code_catalog(
        _catalog(_row("claude_code")), claude_engine=_READY_ENGINE
    )["providers"]

    assert "claude is not installed install it" in no_cli["failure"]
    assert "`/login`" in signed_out["failure"] and signed_out["models"] == []
    assert (no_cli["auth"], signed_out["auth"]) == ("deferred", "missing")


def test_a_claude_sign_out_since_the_last_check_reads_as_signed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signed_in = True
    monkeypatch.setattr(code_models, "_claude_signed_in", lambda _binary: (signed_in, ""))
    catalog = _catalog(_row("claude_code", "ready", 2))

    (still,) = code_models.code_catalog(catalog, claude_engine=_READY_ENGINE)["providers"]
    signed_in = False
    (gone,) = code_models.code_catalog(catalog, claude_engine=_READY_ENGINE)["providers"]

    assert (still["health"], len(still["models"])) == ("ready", 2)
    assert (gone["health"], gone["auth"], gone["models"]) == ("unavailable", "missing", [])
    assert "`/login`" in gone["failure"]


def test_only_codex_and_ready_providers_stay() -> None:
    view = code_models.code_catalog(
        _catalog(_row("codex"), _row("openai"), _row("lm_studio", "ready", 2)),
        claude_engine=_READY_ENGINE,
    )

    assert _ids(view) == {"codex": [], "lm_studio": ["lm_studio-0", "lm_studio-1"]}


def test_a_codex_sign_out_since_the_last_check_reads_as_signed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signed_in = True
    monkeypatch.setattr(code_models.codex_credentials, "direct_signed_in", lambda: signed_in)
    catalog = _catalog(_row("codex", "ready", 2))

    (still,) = code_models.code_catalog(catalog, claude_engine=_READY_ENGINE)["providers"]
    signed_in = False
    (gone,) = code_models.code_catalog(catalog, claude_engine=_READY_ENGINE)["providers"]

    assert (still["health"], len(still["models"])) == ("ready", 2)
    assert (gone["health"], gone["auth"], gone["models"]) == ("unavailable", "missing", [])
    assert "`codex login`" in gone["failure"]


def test_the_code_models_route_names_an_unknown_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from clio_agent.gact import provider_catalog_snapshot
    from clio_agent.gact.routes.code_sessions import register_code_session_routes

    async def unknown(_app: Any, **kwargs: Any) -> dict[str, Any]:
        raise provider_catalog_snapshot.UnknownCatalogProviderError(kwargs["provider_id"])

    monkeypatch.setattr(provider_catalog_snapshot, "read_catalog", unknown)
    app = FastAPI()
    register_code_session_routes(app)

    response = TestClient(app).get("/v1/code/models", params={"provider": "nope"})

    assert response.status_code == 404
    assert "unknown provider: nope" in response.text


def test_a_refresh_asks_the_codex_backend_again_before_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from clio_agent.gact import provider_catalog_snapshot
    from clio_agent.gact.routes.code_sessions import register_code_session_routes
    from clio_agent.providers import model_discovery

    order: list[str] = []

    async def rechecked(presets: list[Any]) -> list[dict[str, Any]]:
        order.append(f"recheck:{presets[0].id}")
        return []

    async def read(_app: Any, **kwargs: Any) -> dict[str, Any]:
        order.append(f"read:{kwargs['refresh']}")
        return _catalog()

    monkeypatch.setattr(code_models.codex_credentials, "direct_signed_in", lambda: True)
    monkeypatch.setattr(model_discovery, "refresh_all", rechecked)
    monkeypatch.setattr(provider_catalog_snapshot, "read_catalog", read)
    app = FastAPI()
    register_code_session_routes(app)
    client = TestClient(app)

    client.get("/v1/code/models")
    client.get("/v1/code/models", params={"refresh": "true", "provider": "copilot"})
    client.get("/v1/code/models", params={"refresh": "true", "provider": "codex"})

    assert order == ["read:False", "read:True", "recheck:codex", "read:True"]
