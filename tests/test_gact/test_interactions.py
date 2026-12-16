"""ACP permission projection contract via /v1/sessions/{sid}/interactions."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app

HEADERS = {"X-GACT-Version": "0.3", "X-A2UI-Version": "0.9.1"}


def test_acp_code_permissions_project_through_shared_interactions(tmp_path: Path) -> None:
    """Keep ACP call identity and outcome through the shared interaction projection."""
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    session = app.state.sessions.create(workspace_id="ws_default", title="code thread")
    app.state.permissions["perm_edit"] = {
        "id": "perm_edit",
        "session_id": session.id,
        "status": "pending",
        "created_at": "2026-10-03T11:00:00Z",
        "summary": "Edit calc.py",
        "tool_call": {
            "tool_name": "acp:edit",
            "input": {
                "tool_call_id": "call_edit",
                "kind": "edit",
                "title": "Edit calc.py",
                "locations": ["calc.py"],
                "input_excerpt": '{"path": "calc.py"}',
            },
        },
    }
    app.state.permissions["perm_done"] = {
        "id": "perm_done",
        "session_id": session.id,
        "status": "resolved",
        "action": "allow_session",
        "created_at": "2026-10-03T10:59:00Z",
        "summary": "pytest -q",
        "tool_call": {
            "tool_name": "acp:execute",
            "input": {
                "tool_call_id": "call_run",
                "kind": "execute",
                "title": "pytest -q",
                "locations": [],
                "input_excerpt": '{"command": "pytest -q"',
            },
        },
    }
    app.state.permissions["perm_interrupted"] = {
        "id": "perm_interrupted",
        "session_id": session.id,
        "status": "interrupted",
        "action": "deny",
        "created_at": "2026-10-03T10:58:00Z",
        "summary": "make test",
        "tool_call": {
            "tool_name": "acp:execute",
            "input": {"tool_call_id": "call_int", "kind": "execute", "title": "make test"},
        },
    }

    with TestClient(app) as client:
        response = client.get(
            f"/v1/sessions/{session.id}/interactions?include_recent_resolved=true",
            headers=HEADERS,
        )

    assert response.status_code == 200
    by_id = {row["id"]: row for row in response.json()["interactions"]}

    edit = by_id["permission:perm_edit"]
    assert edit["kind"] == "permission"
    assert edit["status"] == "pending"
    assert edit["requires_human_response"] is True
    assert edit["source"]["invocation_id"] == "call_edit"
    assert edit["payload"]["permission_id"] == "perm_edit"
    assert edit["payload"]["access"]["paths"] == ["calc.py"]
    assert edit["payload"]["access"]["access"] == "read_write"
    assert edit["payload"]["tool_call"]["input"] == {"path": "calc.py"}

    done = by_id["permission:perm_done"]
    assert done["status"] == "answered"
    assert done["requires_human_response"] is False
    assert done["source"]["invocation_id"] == "call_run"
    assert done["payload"]["code_action"] == "allow_session"
    assert done["payload"]["decision"] == "allow_session"
    assert done["payload"]["tool_call"]["input"] == {"input_excerpt": '{"command": "pytest -q"'}

    interrupted = by_id["permission:perm_interrupted"]
    assert interrupted["status"] == "cancelled"
    assert interrupted["requires_human_response"] is False
    assert interrupted["source"]["invocation_id"] == "call_int"
