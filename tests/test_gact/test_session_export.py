"""Session export/import contract for non-portable Code fx_profile metadata."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app


def test_fx_profile_approval_is_not_portable(tmp_path: Path) -> None:
    """Export strips fx_profile with a typed issue and import rejects blobs carrying it."""
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    metadata = {"session_kind": "code", "code": {"fx_profile": {"mcpServers": {}}}}
    src = app.state.sessions.create(workspace_id="ws_default", metadata=metadata)

    with TestClient(app) as client:
        exported = client.get(f"/v1/sessions/{src.id}/export")
        assert exported.status_code == 200
        blob = exported.json()
        assert {"reason": "fx_profile_not_portable"} in blob["recording"]["issues"]
        assert "fx_profile" not in blob["session"]["metadata"]["code"]
        assert "fx_profile" in src.metadata["code"]
        assert client.post("/v1/sessions/import", json=blob).is_success

        blob["session"]["metadata"] = metadata
        refused = client.post("/v1/sessions/import", json=blob)
        assert refused.status_code == 422
        assert refused.json()["error"]["error"] == "fx_profile_not_portable"
