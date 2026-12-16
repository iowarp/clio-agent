"""GACT v3 session projection contract for Code checkout identity and conversation mode."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app


def test_v3_session_exposes_only_code_checkout_identity_and_conversation_mode(
    tmp_path: Path,
) -> None:
    """A v3 session read exposes only Code checkout identity and conversation_mode."""
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    session = app.state.sessions.create(
        workspace_id="ws_default",
        title="Code thread",
        conversation_mode="coding",
        metadata={
            "session_kind": "code",
            "private_note": "hidden",
            "code": {
                "engine_id": "fx",
                "repo_root": "/repo",
                "worktree_path": "/repo/.wt/clio-code-1",
                "branch": "clio/code-1",
                "base_commit": "abc123",
                "fx_profile": {"mcpServers": {}},
            },
        },
    )

    with TestClient(app) as client:
        response = client.get(
            f"/v1/sessions/{session.id}",
            headers={"X-GACT-Version": "0.3"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["session_kind"] == "code"
    assert body["conversation_mode"] == "coding"
    assert body["metadata"] == {
        "code": {
            "engine_id": "fx",
            "repo_root": "/repo",
            "worktree_path": "/repo/.wt/clio-code-1",
            "branch": "clio/code-1",
        }
    }
