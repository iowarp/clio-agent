"""Provider sign-in over the public GACT auth route."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.gact.routes import provider_auth_copilot
from clio_agent.providers.copilot import auth, host_login


def test_copilot_host_flow_identifies_account_and_reports_sign_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_auth_copilot, "ensure_copilot_support", lambda: False)
    monkeypatch.setattr(auth, "gh_cli_token", lambda: "")
    config = host_login.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps(
            {
                "lastLoggedInUser": {"host": "https://github.com", "login": "octo"},
                "authTokens": {"https://github.com:octo": {"token": "synthetic"}},
            }
        ),
        encoding="utf-8",
    )
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    url = "/v1/providers/copilot/auth"
    with TestClient(app) as client:
        started = client.post(url, json={"action": "start"})
        assert started.status_code == 200, started.text
        assert "octo" in started.json()["instructions"]
        flow = started.json()["flow_id"]
        assert (
            client.post(url, json={"action": "status", "flow_id": flow}).json()["state"]
            == "complete"
        )
        config.unlink()
        failed = client.post(url, json={"action": "complete", "flow_id": flow})
        assert failed.status_code == 401
        assert failed.json()["error"]["error"] == "copilot_host_login_missing"
