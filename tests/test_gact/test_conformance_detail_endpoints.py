"""Regression coverage for GACT read/detail endpoints used by conformance."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app

from ._writing_agent import WritingAgent, workspace_session
from .conftest import complete_turn, settle_turn_slot

# Every session runs its pinned plugin agent (the hermetic ``standard``); route its
# module to each test's ``build_app(agent=...)`` host fake.
pytestmark = pytest.mark.usefixtures("host_agent_executor")


@dataclass
class _Pred:
    answer: str = "ok"
    selected_expert: str = "data_expert"
    routing_rationale: str = ""


class _Agent:
    def __init__(self) -> None:
        self._pred = _Pred()

    def forward(self, question: str, session_id: str) -> _Pred:
        return self._pred


def _client(tmp_path: Path) -> TestClient:
    return TestClient(build_app(sessions_path=tmp_path / "s.json", agent=_Agent()))


def test_message_detail_returns_stored_message(tmp_path: Path) -> None:
    # ENTERED: complete_turn drives a real POST /messages turn; an un-entered
    # TestClient's per-request transient portal is torn down (cancelling the turn)
    # the instant the ack lands, before the assistant reply ever settles.
    with _client(tmp_path) as client:
        sid = client.post("/v1/sessions", json={"title": "t"}).json()["id"]
        assistant = complete_turn(client, sid, "hello")

        resp = client.get(f"/v1/sessions/{sid}/messages/{assistant['id']}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == assistant["id"]
    assert body["role"] == "assistant"


def _text_catalog(provider: str, model: str) -> dict[str, Any]:
    return {
        "providers": [
            {
                "id": provider,
                "health": "ready",
                "models": [
                    {
                        "model_id": model,
                        "availability": "available",
                        "modalities": ["text"],
                        "evidence": {"source": "live", "evidenced": True},
                    }
                ],
            }
        ]
    }


def test_retry_only_changes_the_session_model_after_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry uses the pin at admission, not a stale snapshot or an unverified override."""
    from clio_agent.gact import message_submission

    app = build_app(sessions_path=tmp_path / "s.json", agent=_Agent())
    with TestClient(app) as client:
        sid = client.post("/v1/sessions", json={"title": "retry"}).json()["id"]
        reply = complete_turn(client, sid, "hello")
        settle_turn_slot(client, sid)
        root = f"/v1/sessions/{sid}"
        retry = f"{root}/messages/{reply['id']}/retry"
        app.state.lm_config = {"provider_id": "lm_studio", "model": "default"}
        other = {"provider_id": "llama_cpp", "model_id": "other", "variant": ""}
        initial = client.get(root).json()["model"]
        recorded = client.post(retry, json={"model": other}).json()
        assert recorded["status"] == "recorded" and recorded["warning"]
        assert client.get(root).json()["model"] == initial

        async def discover(*args: Any) -> None:
            app.state.provider_catalog = _text_catalog("llama_cpp", "other")

        monkeypatch.setattr(message_submission, "refresh_for_selected_model", discover)
        missing = {**other, "model_id": "not-discovered"}
        refused = client.post(retry, json={"execute": True, "model": missing})
        assert refused.status_code == 501
        assert client.get(root).json()["model"] == initial
        assert len(client.get(f"{root}/attempts").json()["attempts"]) == 1

        def run_retry(**selection: Any) -> dict[str, Any]:
            response = client.post(retry, json={"execute": True, **selection})
            assert response.status_code == 202, response.text
            attempt = response.json()
            assert attempt["status"] == "queued"
            settle_turn_slot(client, sid)
            msg_id = attempt["metadata"]["queued_user_message_id"]
            attempts = client.get(f"{root}/attempts").json()["attempts"]
            settled = next(row for row in attempts if row["id"] == attempt["id"])
            assert settled["status"] == "completed", settled
            assert settled["metadata"]["executed_user_message_id"] == msg_id
            message = client.get(f"{root}/messages/{msg_id}").json()
            assert message["metadata"]["effective_model"] == attempt["metadata"]["effective_model"]
            return message["metadata"]

        assert run_retry()["effective_model"]["model_id"] == "default"
        assert client.get(root).json()["model"] == initial
        assert run_retry(provider_id="llama_cpp", model_id="other")["effective_model"] == other
        assert client.get(root).json()["model"] == other
        assert run_retry()["effective_model"] == other

        async def change_pin(*args: Any) -> None:
            app.state.sessions.update(sid, model={})

        monkeypatch.setattr(message_submission, "refresh_for_selected_model", change_pin)
        assert run_retry()["effective_model"]["model_id"] == "default"
        assert client.get(root).json()["model"] == initial


def test_retry_admission_preserves_image_and_quarantine_gates(tmp_path: Path) -> None:
    """Switching models cannot deliver an image to a text-only model or lift quarantine."""
    from clio_agent.gact.types import Message, Part

    app = build_app(sessions_path=tmp_path / "s.json", agent=_Agent())
    with TestClient(app) as client:
        sid = client.post("/v1/sessions", json={"title": "image"}).json()["id"]
        root = f"/v1/sessions/{sid}"
        app.state.messages[sid] = [
            Message(
                id="original",
                session_id=sid,
                role="user",
                created_at="2026-01-01T00:00:00Z",
                updated_at="2026-01-01T00:00:00Z",
                parts=[
                    Part(type="text", text="Describe"),
                    Part(type="image", media_type="image/png"),
                ],
            )
        ]
        app.state.lm_config = {"provider_id": "lm_studio", "model": "text-only"}
        app.state.provider_catalog = _text_catalog("lm_studio", "text-only")
        model = {"provider_id": "lm_studio", "model_id": "text-only"}
        retry = f"{root}/messages/original/retry"
        before = client.get(root).json()["model"]
        blocked = client.post(retry, json={"model": model, "execute": True})
        assert blocked.status_code == 501 and "unsupported_multimodal_image" in blocked.text
        app.state.sessions.update(sid, metadata_patch={"spotter_quarantine": {"status": "active"}})
        quarantined = client.post(retry, json={"model": model, "execute": True})
        assert quarantined.status_code == 409 and "spotter_quarantined" in quarantined.text
        assert client.get(root).json()["model"] == before
        assert client.get(f"{root}/attempts").json()["attempts"] == []


def test_session_agent_detail_returns_default_standard_agent(tmp_path: Path) -> None:
    """A bare session (no agent requested) pins the default ``clio/standard`` plugin
    agent, and the session-agent detail route returns that pinned resolution."""

    with _client(tmp_path) as client:
        sid = client.post("/v1/sessions", json={"title": "t"}).json()["id"]

        resp = client.get(f"/v1/sessions/{sid}/agent")

    assert resp.status_code == 200
    body = resp.json()
    assert body["session_id"] == sid
    assert body["subagent"] is False
    resolution = body["resolution"]
    assert resolution["agent"]["id"] == "standard"
    assert resolution["agent"]["ref"] == "clio/standard"
    assert "core" in [row["id"] for row in resolution["plugins"]]
    assert resolution["tool_names"]


def test_mcp_server_detail_returns_listed_server(tmp_path: Path) -> None:
    client = _client(tmp_path)
    listed = client.get("/v1/mcp/servers").json()["servers"]
    server_id = listed[0]["id"]

    resp = client.get(f"/v1/mcp/servers/{server_id}")

    assert resp.status_code == 200
    assert resp.json()["id"] == server_id


def test_provider_detail_returns_listed_provider(tmp_path: Path) -> None:
    client = _client(tmp_path)
    listed = client.get("/v1/providers").json()["providers"]
    provider_id = listed[0]["id"]

    resp = client.get(f"/v1/providers/{provider_id}")

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == provider_id
    assert body["name"]


def test_session_and_message_diffs_return_conformance_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "main.py").write_text("old\n", encoding="utf-8")
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    agent = WritingAgent()
    agent.calls = [
        (
            "fs_edit_file",
            {"path": str(root / "main.py"), "old_string": "old", "new_string": "new"},
        )
    ]
    with TestClient(build_app(sessions_path=tmp_path / "s.json", agent=agent)) as client:
        sid = workspace_session(client, root, approval_mode="auto-edits")
        assistant = complete_turn(client, sid, "edit main.py")

        session_body = client.get(f"/v1/sessions/{sid}/diffs").json()
        message_body = client.get(f"/v1/sessions/{sid}/messages/{assistant['id']}/diffs").json()

        assert session_body["diffs"][0]["path"] == str(root / "main.py")
        assert session_body["diffs"][0]["status"] == "applied"
        assert session_body["diffs"][0]["undo_available"] is True
        assert message_body["diffs"][0]["message_id"] == assistant["id"]


def test_the_change_list_names_each_files_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "plan.md").write_text("old\n", encoding="utf-8")
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    agent = WritingAgent()
    plan, made = str(root / "plan.md"), str(root / "made.toml")
    agent.calls = [
        ("fs_edit_file", {"path": plan, "old_string": "old", "new_string": "new"}),
        ("fs_write_file", {"path": made, "content": "x = 1\n"}),
    ]
    with TestClient(build_app(sessions_path=tmp_path / "s.json", agent=agent)) as client:
        sid = workspace_session(client, root, approval_mode="auto-edits")
        complete_turn(client, sid, "change the files")

        def changes() -> dict[str, dict[str, Any]]:
            rows = client.get(f"/v1/sessions/{sid}/diffs").json()["changes"]
            assert len(rows) == 2, agent.results
            return {Path(row["path"]).name: row for row in rows}

        # The live ledger and the artifact record alone (as after a restart) agree.
        live = changes()
        client.app.state.file_changes.clear()
        for found in (live, changes()):
            for row in found.values():
                assert row["detected_by"] == "content_hash" and row["made_by"] == "agent"
                assert row["status"] == "applied" and row["undo_available"] is True
                assert row["id"] and row["call_id"] and row["recorded_at"]
                assert {"sha256", "size_bytes", "mtime"} <= set(row["after"])
            edited, created = found["plan.md"], found["made.toml"]
            assert (edited["kind"], edited["tool_name"]) == ("modified", "fs_edit_file")
            assert (created["kind"], created["tool_name"]) == ("created", "fs_write_file")
            assert edited["before"]["sha256"] != edited["after"]["sha256"]
            assert edited["before"]["artifact_id"] != edited["after"]["artifact_id"]
            assert created["before"] is None
            assert "-old" in edited["unified_diff"] and "+new" in edited["unified_diff"]

        for row in found.values():
            undone = client.post(f"/v1/sessions/{sid}/diffs/revert", json={"id": row["id"]})
            assert undone.status_code == 200, undone.text
        assert (root / "plan.md").read_text(encoding="utf-8") == "old\n"
        assert not (root / "made.toml").exists()
        assert {row["status"] for row in changes().values()} == {"reverted"}


def test_workspace_repo_map_returns_tree_envelope(tmp_path: Path) -> None:
    (tmp_path / "sample.txt").write_text("hello", encoding="utf-8")
    client = _client(tmp_path)
    workspace_id = client.get("/v1/workspaces").json()["workspaces"][0]["id"]

    resp = client.get(f"/v1/workspaces/{workspace_id}/repo_map")

    assert resp.status_code == 200
    body = resp.json()
    assert "tree" in body
    assert "tokens" in body
