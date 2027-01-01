"""The API's access key: every caller needs it, one on this computer too."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from starlette.testclient import TestClient

from clio_agent.gact.app import build_app

KEY = "the-access-key"
#: What a caller without the key reaches: each is open for the reason `auth._open_without_key`
#: gives, or says only that CLIO answers. A route added to the API is closed until named here.
OPEN = {
    "GET /v1/health",
    "POST /v1/sign-in",
    "GET /v1/sessions/{sid}/source-ranges/{handle}",
    "GET /v1/sessions/{sid}/source-ranges/{handle}/{name:path}",
    "GET /v1/views/{opening}/frame",
    "GET /v1/views/{opening}/page/{path:path}",
    "POST /v1/views/{opening}/report",
}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = build_app(sessions_path=tmp_path / "sessions.json")
    app.state.deferred_routes.mount_all()
    app.state.bearer_token = KEY
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    yield TestClient(app, base_url="http://127.0.0.1:17800", raise_server_exceptions=False)


def test_a_caller_on_this_computer_reaches_only_the_open_routes(client: TestClient) -> None:
    reached = set()
    for route in client.app.routes:  # type: ignore[attr-defined]
        if not isinstance(route, APIRoute) or not route.path.startswith("/v1"):
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            answer = client.request(method, re.sub(r"\{[^}]+\}", "x" * 24, route.path))
            refused = answer.json().get("error", {}) if answer.status_code == 401 else {}
            if not (
                isinstance(refused, dict) and refused.get("error") == "authentication_required"
            ):
                reached.add(f"{method} {route.path}")
    assert reached == OPEN
    assert client.get("/v1/health").json() == {"status": "answering"}
    client.app.state.peer_address_getter = lambda _scope: "192.0.2.7"  # type: ignore[attr-defined]
    assert client.get("/v1/health").status_code == 401


def test_a_page_a_launcher_opened_gets_the_key_once(client: TestClient) -> None:
    signed = {"Authorization": f"Bearer {KEY}"}
    code = client.post("/v1/sign-in/codes", headers=signed).json()["code"]
    assert client.post("/v1/sign-in", json={"code": code}).json() == {"bearer_token": KEY}
    again = client.post("/v1/sign-in", json={"code": code})
    assert (again.status_code, "sign_in_code_used" in again.text) == (401, True), again.text
    foreign = {"Origin": "https://example.org"}
    assert client.post("/v1/sign-in", json={"code": "x"}, headers=foreign).status_code == 403
