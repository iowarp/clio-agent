"""Browser ticket one-use loopback sign-in contract."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app


def test_browser_ticket_one_use_loopback_sign_in_and_reuse_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A one-use browser ticket signs in a non-owner loopback peer for /v1/code/sessions once."""
    monkeypatch.delenv("CLIO_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("CLIO_GACT_BEARER_TOKEN", raising=False)
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    same_user = False
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    app.state.peer_user_check = lambda _scope: same_user

    with TestClient(app, base_url="http://127.0.0.1") as client:
        refused = client.get("/v1/code/sessions")
        assert refused.status_code == 401
        assert refused.json()["error"]["error"] == "authentication_required"

        same_user = True
        minted = client.post("/v1/browser-tickets")
        assert minted.status_code == 200
        ticket_path = minted.json()["path"]

        same_user = False
        redeemed = client.get(ticket_path, follow_redirects=False)
        assert redeemed.status_code == 303
        set_cookie = redeemed.headers["set-cookie"]
        assert {"httponly", "samesite=strict", "path=/"} <= {
            part.strip().lower() for part in set_cookie.split(";")
        }
        assert client.get("/v1/code/sessions").status_code == 200

        client.cookies.clear()
        reused = client.get(ticket_path, follow_redirects=False)
        assert reused.status_code == 401
        assert reused.json()["error"]["error"] == "authentication_required"
        assert "set-cookie" not in reused.headers
