"""A session's own model selection starts its first turn with no global provider.

On a fresh install no provider is bound globally (the committed lm_studio default
is not a selection), so the server boots without a runtime host agent. Picking a
model in the composer is a complete choice: the first message builds the host
for that session's provider/model lazily -- no "apply in Settings" step.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact import session_host_agent
from clio_agent.gact.app import build_app

pytestmark = pytest.mark.usefixtures("host_agent_executor")

_CODEX = {"provider_id": "codex", "model_id": "gpt-5.5"}
_CODEX_WITH_VARIANT = [
    {"provider_id": "codex", "model_id": "gpt-5.5", "variant": "sdk"},
    {"provider_id": "codex", "model_id": "gpt-5.5", "variant": "direct"},
]


@dataclass
class _Prediction:
    answer: str
    selected_expert: str = ""
    routing_rationale: str = ""
    route_source: str = ""
    route_reason: str = ""
    error_info: dict[str, Any] | None = None


class _HostAgent:
    """The runtime host the lazy build produces (records its turns)."""

    def __init__(self, provider_config: Any, arc: Any, bind_lm: bool = True) -> None:
        self._provider_config = provider_config
        self.arc = arc
        self.bound = bind_lm
        self.calls: list[str] = []

    def rebind_lms(self, provider_config: Any) -> None:
        self._provider_config = provider_config
        self.bound = True

    def shutdown(self) -> None:
        raise AssertionError("an adopted host keeps its servers")

    def forward(self, question: str, session_id: str) -> Any:
        self.calls.append(question)
        return _Prediction(answer="hello from the session's model")


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> list[_HostAgent]:
    """Capture every lazily built host instead of constructing a real ClioAgent."""

    hosts: list[_HostAgent] = []

    def _construct(
        *, verbose: bool, arc: Any, provider_config: Any = None, bind_lm: bool = True
    ) -> _HostAgent:
        host = _HostAgent(provider_config, arc, bind_lm)
        hosts.append(host)
        return host

    async def _arc(app: Any) -> Any:
        return app.state.arc

    monkeypatch.setattr("clio_agent.agent.ClioAgent", _construct)
    monkeypatch.setattr(session_host_agent, "process_arc_off_loop", _arc)
    monkeypatch.setattr("clio_agent.gact.server_boot.process_arc_off_loop", _arc)
    return hosts


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    app.state.provider_catalog = {
        "providers": [
            {
                "id": "codex",
                "health": "ready",
                "models": [
                    {
                        "model_id": "gpt-5.5",
                        "availability": "available",
                        "modalities": ["text"],
                        "evidence": {"live": True, "generated_at": "2026-09-26T00:00:00+00:00"},
                    }
                ],
            }
        ]
    }
    with TestClient(app) as test_client:
        yield test_client


def _session(client: TestClient, model: dict[str, str] | None = None) -> str:
    body: dict[str, Any] = {"title": "fresh"}
    if model is not None:
        body["model"] = model
    return client.post("/v1/sessions", json=body).json()["id"]


def test_first_message_with_a_model_ref_builds_the_host_and_runs(
    client: TestClient, built: list[_HostAgent]
) -> None:
    from .conftest import complete_turn

    sid = _session(client)
    assistant = complete_turn(client, sid, "hi", json_override={"model": _CODEX})

    assert len(built) == 1
    cfg = built[0]._provider_config
    assert (cfg.provider_id, cfg.model) == ("codex", "gpt-5.5")
    assert built[0].calls == ["hi"]
    assert cast(FastAPI, client.app).state.agent is built[0]
    assert assistant.get("error_info") is None
    assert "hello from the session's model" in str(assistant["parts"])
    chosen = client.get(f"/v1/sessions/{sid}").json()["model"]
    assert (chosen["provider_id"], chosen["model_id"]) == ("codex", "gpt-5.5")


def test_a_session_default_model_is_enough(client: TestClient, built: list[_HostAgent]) -> None:
    from .conftest import complete_turn

    sid = _session(client, model=_CODEX)
    complete_turn(client, sid, "hi")

    assert [host._provider_config.model for host in built] == ["gpt-5.5"]


def test_later_turns_reuse_the_host(client: TestClient, built: list[_HostAgent]) -> None:
    from .conftest import complete_turn

    sid = _session(client)
    complete_turn(client, sid, "one", json_override={"model": _CODEX})
    complete_turn(client, sid, "two", json_override={"model": _CODEX})

    assert len(built) == 1
    assert len(built[0].calls) == 2
    assert built[0].calls[1].endswith("two")


def test_no_model_anywhere_still_reports_no_agent(
    client: TestClient, built: list[_HostAgent]
) -> None:
    sid = _session(client)
    resp = client.post(f"/v1/sessions/{sid}/messages", json={"text": "hi"})

    assert resp.status_code == 503
    assert resp.json()["error"]["error"] == "agent_not_available"
    assert built == []


def test_reserved_input_does_not_construct_a_session_host(
    client: TestClient, built: list[_HostAgent]
) -> None:
    sid = _session(client)
    history = cast(FastAPI, client.app).state.task_history
    previous = history.latest_assignment(sid)
    response = client.post(
        f"/v1/sessions/{sid}/messages",
        json={"text": "hi", "model": _CODEX, "metadata": {"scheduled": True}},
    )
    assert response.status_code == 400, response.text
    assert built == []
    assert history.latest_assignment(sid) == previous
    assert client.get(f"/v1/sessions/{sid}/messages").json()["messages"] == []


def test_replaying_an_accepted_choice_preserves_a_later_session_selection(
    client: TestClient, built: list[_HostAgent]
) -> None:
    from .conftest import complete_turn

    sid = _session(client)
    choice: dict[str, Any] = {"model": _CODEX, "client_message_id": "first-choice"}
    complete_turn(client, sid, "hi", json_override=choice)
    app = cast(FastAPI, client.app)
    original = app.state.task_history.latest_assignment(sid)
    assert original is not None
    # Arrange a later independent human model selection in the actual session store.
    app.state.sessions.update(sid, model={"provider_id": "codex", "model_id": "gpt-6-luna"})
    replay = client.post(f"/v1/sessions/{sid}/messages", json={"text": "hi", **choice})
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["task_handle"] == original.handle
    assert replay.json()["effective_model"]["model_id"] == "gpt-5.5"
    assert client.get(f"/v1/sessions/{sid}").json()["model"]["model_id"] == "gpt-6-luna"
    assert app.state.task_history.latest_assignment(sid).handle == original.handle
    assert len(built) == 1 and built[0].calls == ["hi"]


def test_a_failed_host_build_is_a_typed_refusal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*, verbose: bool, arc: Any, provider_config: Any) -> Any:
        raise RuntimeError("provider exploded")

    async def _arc(app: Any) -> Any:
        return app.state.arc

    monkeypatch.setattr("clio_agent.agent.ClioAgent", _boom)
    monkeypatch.setattr(session_host_agent, "process_arc_off_loop", _arc)
    sid = _session(client)
    resp = client.post(
        f"/v1/sessions/{sid}/messages",
        json={"parts": [{"type": "text", "text": "hi"}], "model": _CODEX},
    )

    assert resp.status_code == 503
    inner = resp.json()["error"]
    assert inner["error"] == "agent_not_available"
    assert "provider exploded" in inner["details"]["agent_init_error"]
    assert client.get(f"/v1/sessions/{sid}/messages").json()["messages"] == []


@pytest.mark.parametrize("ref", _CODEX_WITH_VARIANT)
def test_a_codex_ref_with_a_variant_builds_nothing_and_says_why(
    client: TestClient, built: list[_HostAgent], ref: dict[str, str]
) -> None:
    sid = _session(client)
    resp = client.post(
        f"/v1/sessions/{sid}/messages",
        json={"parts": [{"type": "text", "text": "hi"}], "model": ref},
    )

    assert resp.status_code == 503
    inner = resp.json()["error"]
    assert inner["error"] == "agent_not_available"
    assert "Model variants are no longer used for Codex" in inner["details"]["agent_init_error"]
    assert built == []


@pytest.mark.parametrize("ref", _CODEX_WITH_VARIANT)
def test_with_a_host_a_codex_ref_with_a_variant_is_a_typed_400(
    client: TestClient, built: list[_HostAgent], ref: dict[str, str]
) -> None:
    from .conftest import complete_turn

    sid = _session(client)
    complete_turn(client, sid, "hi", json_override={"model": _CODEX})
    resp = client.post(
        f"/v1/sessions/{sid}/messages",
        json={"parts": [{"type": "text", "text": "again"}], "model": ref},
    )

    assert resp.status_code == 400
    inner = resp.json()["error"]
    assert inner["error"] == "model_transport_removed"
    assert inner["message"] == (
        "Model variants are no longer used for Codex (it always connects directly); "
        "choose the model again from the model picker."
    )
    assert built[0].calls == ["hi"]


def _bound_call(client: TestClient, sid: str) -> Any:
    """Run one out-of-turn executor operation, as a plugin tab or MCP App does."""

    from clio_agent.gact.mcp_apps import _run_bound

    app = cast(FastAPI, client.app)
    return client.portal.call(_run_bound, app, sid, lambda executor: executor)


def test_a_tab_or_app_call_before_any_turn_builds_the_host_from_the_session_model(
    client: TestClient, built: list[_HostAgent]
) -> None:
    sid = _session(client, _CODEX)
    executor = object()
    _HostAgent.tool_executor = executor
    try:
        result = _bound_call(client, sid)
    finally:
        del _HostAgent.tool_executor

    assert result is executor
    assert len(built) == 1
    cfg = built[0]._provider_config
    assert (cfg.provider_id, cfg.model) == ("codex", "gpt-5.5")
    assert built[0].calls == []
    assert cast(FastAPI, client.app).state.agent is built[0]


def test_a_call_before_any_model_opens_the_page_on_a_host_without_a_model(
    client: TestClient, built: list[_HostAgent]
) -> None:
    from .conftest import complete_turn

    app = cast(FastAPI, client.app)
    sid = _session(client)
    executor = object()
    _HostAgent.tool_executor = executor
    try:
        assert _bound_call(client, sid) is executor
        assert _bound_call(client, sid) is executor
        assert len(built) == 1 and built[0].bound is False
        assert app.state.agent is None and app.state.tool_host is built[0]

        resp = client.post(f"/v1/sessions/{sid}/messages", json={"text": "hi"})
        assert resp.status_code == 503
        assert resp.json()["error"]["error"] == "agent_not_available"

        complete_turn(client, sid, "hi", json_override={"model": _CODEX})
    finally:
        del _HostAgent.tool_executor

    assert len(built) == 1
    assert app.state.agent is built[0] and app.state.tool_host is None
    cfg = built[0]._provider_config
    assert (cfg.provider_id, cfg.model) == ("codex", "gpt-5.5")
    assert built[0].bound and built[0].calls == ["hi"]
