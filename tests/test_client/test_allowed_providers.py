"""The providers an organization allows: the policy's answer, and every refusal's wire shape."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from clio.model import Requires
from clio_agent.client import ClioClient, LMStudio, PermissionDeniedError
from clio_agent.client.model_check import ProviderNotAllowed as ScriptProviderNotAllowed
from clio_agent.client.model_check import check_model
from clio_agent.config import LMProviderConfig, create_lm
from clio_agent.gact.fleet.entries import FleetEntry
from clio_agent.gact.fleet.selection import ModelSelectionRefused, choose_model
from clio_agent.gact.stream_failures import forward_error_info
from clio_agent.policy import loader
from clio_agent.policy.model_providers import (
    ProviderNotAllowed,
    provider_refusal,
    turn_on_provider,
)

pytestmark = pytest.mark.usefixtures("host_agent_executor")

ALLOWED = "models.allowed_providers"
REQUIRE = "models.require_approved_providers"
ONLY_OLLAMA = {REQUIRE: True, ALLOWED: ["ollama"]}
NOWHERE = "http://127.0.0.1:9/v1"
REFUSED = {"provider_id": "lm_studio", "model_id": "m"}


@pytest.fixture
def policy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., None]]:
    """Put an operator's policy file in force."""

    def write(document: dict[str, Any]) -> None:
        path = tmp_path / "policy.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        monkeypatch.setenv("CLIO_MANAGED_POLICY_PATH", str(path))
        loader.reload_managed_policy()

    yield write
    monkeypatch.delenv("CLIO_MANAGED_POLICY_PATH", raising=False)
    loader.reload_managed_policy()


def _profile(**models: Any) -> dict[str, Any]:
    return {"profile_id": "lab", "name": "Lab", "version": "1", "reason": "Set by IT"} | {
        "models": models
    }


@pytest.mark.parametrize(
    ("document", "allowed", "refused"),
    [
        ({"locked": {}}, ["lm_studio", "anthropic"], []),
        # A list that is not required is information.
        (_profile(allowed_providers=["ollama"]), ["lm_studio", "ollama"], []),
        (
            _profile(require_approved_providers=True, allowed_providers=["openai", "argonne"]),
            ["openai", "argonne_sophia", "argonne_metis", ""],
            ["openrouter", "lm_studio", "server-unknown"],
        ),
        # Locks written by hand: the list alone holds, and one without a list allows none.
        ({"locked": {ALLOWED: ["Ollama "]}}, ["ollama"], ["lm_studio"]),
        ({"locked": {REQUIRE: True}}, [], ["ollama"]),
    ],
)
def test_the_policy_says_which_providers_may_be_used(
    policy: Any, document: dict[str, Any], allowed: list[str], refused: list[str]
) -> None:
    policy(document)
    assert [p for p in allowed if provider_refusal(p) is not None] == []
    assert [p for p in refused if provider_refusal(p) is None] == []


def test_a_policy_cannot_be_widened_from_the_computer(
    policy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_MODELS_ALLOWED_PROVIDERS", "lm_studio")
    monkeypatch.setenv("CLIO_MODELS_REQUIRE_APPROVED_PROVIDERS", "true")
    ours = provider_refusal("ollama")
    assert ours is not None and ours.details()["set_by"] == "server"
    assert provider_refusal("lm_studio") is None
    policy({"locked": {REQUIRE: True}})
    refusal = provider_refusal("lm_studio")
    assert refusal is not None and refusal.details()["set_by"] == "organization"


def test_a_running_turn_finishes_and_the_next_is_refused(policy: Any) -> None:
    config = LMProviderConfig(provider="lm_studio", model="m", api_base=NOWHERE)
    with turn_on_provider("lm_studio"):
        policy({"locked": ONLY_OLLAMA})
        create_lm(config)
        # A child of that turn starts a turn of its own.
        with pytest.raises(ProviderNotAllowed), turn_on_provider("lm_studio"):
            pass
    with pytest.raises(ProviderNotAllowed) as refused:
        create_lm(config)
    # What a turn that meets it ends with.
    state = SimpleNamespace(sid="s", user_msg=None, app=None)
    error = forward_error_info(state, refused.value, "")
    assert (error.error, error.details["allowed_providers"]) == ("provider_not_allowed", ["ollama"])


def _requests(client: ClioClient) -> dict[str, Callable[[], Any]]:
    sid = client.sessions.create().id
    fleet = client._request("GET", "/v1/settings/fleet").json()
    saved = {"revision": fleet["revision"], "judges": {}}

    def ask(method: str, path: str, **body: Any) -> Callable[[], Any]:
        return lambda: client._request(method, path, json=body)

    return {
        "server model": ask(
            "PUT", "/v1/providers/lm", provider="lm_studio", api_base=NOWHERE, model="m"
        ),
        "default model": ask("PATCH", "/v1/session-defaults", **REFUSED),
        "new session": ask("POST", "/v1/sessions", model=REFUSED),
        "session model": ask("PATCH", f"/v1/sessions/{sid}", model=REFUSED),
        "message model": ask(
            "POST",
            f"/v1/sessions/{sid}/messages",
            model=REFUSED,
            parts=[{"type": "text", "text": "Hello."}],
        ),
        "helper role": ask(
            "PATCH", "/v1/settings/fleet", **{**saved, "judges": {"goals": REFUSED}}
        ),
        "fast model": ask("PATCH", "/v1/settings/fleet", **{**saved, "fast": REFUSED}),
        "session setting": ask("POST", "/v1/sessions", settings={"fleet.fast": REFUSED}),
        "session subagents": ask(
            "PATCH", f"/v1/sessions/{sid}/settings", **{"fleet.subagents": {"explore": REFUSED}}
        ),
        "session key": ask("POST", "/v1/sessions", inputs={"model_keys": {"lm_studio": "k"}}),
        "sign-in": ask("POST", "/v1/auth/subjects/model:anthropic:default/complete", api_key="k-1"),
        "saved key": ask(
            "POST", "/v1/providers/anthropic/auth", action="save_api_key", api_key="k-1"
        ),
        "model server": ask("POST", "/v1/providers/servers", address=NOWHERE, label="Mine"),
        "provider check": ask("GET", "/v1/providers/lm_studio/handshake"),
    }


def test_every_place_a_provider_is_chosen_refuses_it_alike(client: ClioClient, policy: Any) -> None:
    policy({"locked": ONLY_OLLAMA, "reason": "Set by IT"})
    before = len(client.sessions.list())
    for place, ask in _requests(client).items():
        with pytest.raises(PermissionDeniedError) as refused:
            ask()
        error = refused.value
        assert (error.status_code, error.error) == (403, "provider_not_allowed"), place
        details = error.details
        assert details["reason"] == "provider_not_allowed", place
        assert details["provider_id"] in {"lm_studio", "anthropic", "vllm"}, place
        assert details["allowed_providers"] == ["ollama"], place
        assert (details["set_by"], details["policy_key"]) == ("organization", ALLOWED), place
        assert "Set by IT" in str(error) and "ollama" in str(error), place
    assert len(client.sessions.list()) == before + 1  # the one the requests were about


def test_what_is_reported_is_what_holds(
    client: ClioClient, policy: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_LM_PROVIDER", "lm_studio")
    monkeypatch.setenv("CLIO_LM_MODEL", "m")
    policy({"locked": {ALLOWED: ["ollama"]}})
    lm = client._request("GET", "/v1/providers/lm").json()
    assert (lm["configured"], lm["state"], lm["provider_id"]) == (False, "error", "lm_studio")
    assert lm["refused"]["reason"] == "provider_not_allowed"
    rows = {row["id"]: row for row in client._request("GET", "/v1/providers").json()["providers"]}
    assert "refused" not in rows["ollama"]
    assert rows["lm_studio"]["refused"]["allowed_providers"] == ["ollama"]
    health = client._request("GET", "/v1/health", ok_statuses=(503,)).json()
    row = next(r for r in health["integrations"] if r["name"] == "lm_provider")
    assert (row["status"], row["reason"]) == ("degraded", "provider_not_allowed")
    effective = client._request("GET", "/v1/policy/effective").json()
    assert effective["effective"][REQUIRE]["value"] is True  # the list alone is locked, and holds
    assert effective["effective"][ALLOWED]["value"] == ["ollama"]

    # A script learns it before it has a session, whether it names the model or not.
    for model in (LMStudio("m"), None):
        with pytest.raises(ScriptProviderNotAllowed) as refused:
            check_model(client, model, agent_name="Reader", sends_key=True)
        assert (refused.value.provider_id, refused.value.allowed) == ("lm_studio", ("ollama",))


def _entry(account: str, model: str) -> FleetEntry:
    return FleetEntry(account=account, model=model, tool_calling=True, available=True)


def test_a_subagent_goes_on_to_an_allowed_model_and_says_why(policy: Any) -> None:
    policy({"locked": ONLY_OLLAMA})
    entries = [_entry("lm_studio", "m"), _entry("ollama", "small")]
    common: dict[str, Any] = {"requires": Requires(), "attribution": {}}
    ollama = {"provider_id": "ollama", "model_id": "small"}
    prefers = [{"model": "lm_studio/m", "source": "explore"}]
    chosen = choose_model(entries, explicit="", prefers_chain=prefers, inherited=ollama, **common)
    assert (chosen.ran, chosen.source) == (ollama, "inherited")
    assert "provider_not_allowed" in chosen.reasons[0]
    # A model the catalog does not list normally runs unchecked; not one of a refused provider.
    for asked in (
        {"explicit": "lm_studio/m", "prefers_chain": [], "inherited": ollama},
        {"explicit": "", "prefers_chain": prefers, "inherited": REFUSED},
        {"explicit": "", "prefers_chain": [], "inherited": {**REFUSED, "model_id": "unlisted"}},
    ):
        with pytest.raises(ModelSelectionRefused) as refused:
            choose_model(entries, **asked, **common)
        assert refused.value.code == "provider_not_allowed"
        assert refused.value.details["allowed_providers"] == ["ollama"]
