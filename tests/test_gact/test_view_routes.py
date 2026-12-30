"""The routes a plugin's page is opened and loaded by, on the real app.

What an engine does with the headers is proven by gact-tui's containment run; here is what
the server admits, serves and refuses.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.views.openings import LEASE_SECONDS, ViewOpenings

HOST = "127.0.0.1:17800"
TOKEN = "a-bearer-token"
CHROMIUM = {"name": "chromium", "version": "158.0.8127.88"}


class _Views:
    """A server with one trusted plugin that has a viewer and a tab, and a workspace."""

    def __init__(self, tmp_path: Path) -> None:
        plugin = tmp_path / "crystals"
        (plugin / "views").mkdir(parents=True)
        (plugin / "plugin.json").write_text(
            json.dumps(
                {
                    "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                    "name": "crystals",
                    "version": "1.0.0",
                    "description": "Crystals",
                    "extensions": {"ai.iowarp.clio": {"title": "Crystals"}},
                }
            )
        )
        (plugin / "outside.js").write_text("outside")
        views = {
            "crystal.html": "<!doctype html><script type=module src=crystal.js></script>",
            "crystal.js": "export {}",
            "crystal.json": {
                "title": "Crystal",
                "placement": "viewer",
                "page": "views/crystal.html",
                "files": ["*.cif"],
                "companions": ["*.bin"],
                "network": ["api.example.org"],
            },
            "gone.json": {"title": "Gone", "placement": "tab", "page": "views/gone.html"},
        }
        for name, content in views.items():
            text = content if isinstance(content, str) else json.dumps(content)
            (plugin / "views" / name).write_text(text)
        self.app = build_app(sessions_path=tmp_path / "sessions.json")
        self.app.state.peer_address_getter = lambda _scope: "127.0.0.1"
        self.app.state.peer_user_check = lambda _scope: True
        self.store = plugin_service(self.app).store
        self.market = self.store.install(str(plugin))["marketplace"]
        self.store.trust(self.market)
        self.now = 0.0
        self.app.state.view_openings = ViewOpenings(clock=lambda: self.now)
        self.client = TestClient(self.app, base_url=f"http://{HOST}", follow_redirects=False)
        self.root = tmp_path / "project"
        self.root.mkdir()
        for name in ("salt.cif", "salt.bin", "notes.txt"):
            (self.root / name).write_text(name)
        made = self.client.post(
            "/v1/workspaces", json={"name": "p", "root_path": str(self.root), "metadata": {}}
        )
        self.workspace = made.json()["id"]
        self.openings = f"/v1/workspaces/{self.workspace}/views/openings"

    def ask(self, **changes: Any) -> Any:
        body = {
            "engine": CHROMIUM,
            "view": "crystals/crystal",
            "placement": "viewer",
            "session_id": None,
            "file": {"kind": "workspace_file", "path": "salt.cif"},
        }
        return self.client.post(self.openings, json={**body, **changes})

    def open(self) -> dict[str, Any]:
        reply = self.ask()
        assert reply.status_code == 201, reply.text
        return reply.json()


@pytest.fixture
def views(tmp_path: Path) -> Iterator[_Views]:
    server = _Views(tmp_path)
    try:
        yield server
    finally:
        server.client.close()


def _policy(reply: Any) -> dict[str, list[str]]:
    rows = (row.split() for row in reply.headers["content-security-policy"].split(";"))
    return {name: sources for name, *sources in rows}


def test_an_opening_serves_its_page_and_nothing_else(views: _Views) -> None:
    opening = views.open()
    assert opening["file"]["name"] == "salt.cif"
    assert [row["name"] for row in opening["companions"]] == ["salt.bin"]
    assert opening["network"] == ["api.example.org"]
    page = f"http://{HOST}/v1/views/{opening['id']}/page/"

    frame = views.client.get(opening["frame"])
    policy = _policy(frame)
    assert frame.status_code == 200
    assert policy["frame-src"] == [page]
    assert policy["sandbox"] == ["allow-scripts"]
    assert policy["default-src"] == ["'none'"]
    assert f"{page}crystal.html" in frame.text
    assert frame.headers["connection-allowlist"] == f'("{page}*")'

    script = views.client.get(f"{page}crystal.js", headers={"Origin": "null"})
    policy = _policy(script)
    assert (script.status_code, script.text) == (200, "export {}")
    assert script.headers["content-type"].startswith("text/javascript")
    assert script.headers["access-control-allow-origin"] == "*"
    assert script.headers["referrer-policy"] == "no-referrer"
    assert policy["connect-src"] == [
        *(page, "blob:", "data:", "https://api.example.org", "wss://api.example.org")
    ]
    assert policy["frame-src"] == ["'none'"]
    assert policy["sandbox"] == ["allow-scripts"]
    assert "'self'" not in script.headers["content-security-policy"]
    assert script.headers["connection-allowlist"] == (
        f'("{page}*" "https://api.example.org/*" "wss://api.example.org/*")'
    )

    assert views.client.post(f"{page}crystal.js").status_code == 405
    for path in ("..%2foutside.js", "%2e%2e/%2e%2e/%2e%2e/sessions", "..%5coutside.js", "none.js"):
        assert views.client.get(f"{page}{path}").status_code == 404, path
    if os.name == "nt":
        return  # Making a link needs a right the test user may not have.
    link = Path(views.store.installed_records()[-1].root) / "views" / "link.js"
    link.symlink_to(link.parent.parent / "outside.js")
    assert views.client.get(f"{page}link.js").status_code == 404


def test_only_the_two_view_routes_are_open_to_a_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_GACT_BEARER_TOKEN", TOKEN)
    views = _Views(tmp_path)
    opening = views.open()
    files = [opening["frame"], f"/v1/views/{opening['id']}/page/crystal.js"]

    # On this computer, where a request needs no token: a document without an origin.
    for path in files:
        assert views.client.get(path, headers={"Origin": "null"}).status_code == 200
    for path in ("/v1/sessions", "/v1/workspaces", f"{views.openings}/{opening['id']}"):
        refused = views.client.get(path, headers={"Origin": "null"})
        assert (refused.status_code, refused.json()["error"]["error"]) == (
            403,
            "origin_not_allowed",
        ), path

    # From another computer, by a name nobody configured: the opening admits its own files.
    views.app.state.peer_address_getter = lambda _scope: "192.0.2.7"
    views.client.headers["Host"] = "beamline.example:17800"
    for path in files:
        assert views.client.get(path, headers={"Origin": "null"}).status_code == 200
    for path in ("/v1/sessions", "/v1/views", f"/v1/views/{opening['id']}/state"):
        assert views.client.get(path).status_code == 401, path
    assert views.ask().status_code == 401
    allowed = {"Authorization": f"Bearer {TOKEN}"}
    assert views.client.get("/v1/sessions", headers=allowed).status_code == 200


def test_an_opening_ends(views: _Views) -> None:
    def served(opening: dict[str, Any]) -> bool:
        reply = views.client.get(opening["frame"])
        if reply.status_code == 200:
            return True
        assert (reply.status_code, reply.json()["error"]["error"]) == (404, "view_closed")
        return False

    closed, renewed, left = views.open(), views.open(), views.open()
    assert views.client.delete(f"{views.openings}/{closed['id']}").status_code == 204
    assert views.client.delete(f"{views.openings}/{closed['id']}").status_code == 204
    assert not served(closed)
    views.now += LEASE_SECONDS - 1
    reply = views.client.post(f"{views.openings}/{renewed['id']}/renew")
    assert (reply.status_code, reply.json()) == (200, {"lease_seconds": LEASE_SECONDS})
    views.now += 2
    assert served(renewed)
    assert not served(left)
    assert views.client.post(f"{views.openings}/{left['id']}/renew").status_code == 404

    views.store.uninstall(views.market)
    assert not served(renewed)
    assert views.ask().json()["error"]["error"] == "view_plugin_off"


def test_what_cannot_be_opened_says_why(views: _Views) -> None:
    def refused(**changes: Any) -> tuple[int, str]:
        reply = views.ask(**changes)
        return reply.status_code, reply.json()["error"]["error"]

    def file(path: str) -> dict[str, str]:
        return {"kind": "workspace_file", "path": path}

    session = views.client.post("/v1/sessions", json={"workspace_id": views.workspace}).json()
    tab = {"placement": "tab", "file": None, "session_id": session["id"]}
    assert refused(view="nobody/crystal") == (409, "view_plugin_off")
    assert refused(view="crystals/other") == (404, "view_not_found")
    assert refused(view="crystals/crystal", **tab) == (404, "view_not_found")
    assert refused(view="crystals/gone", **tab) == (404, "view_page_missing")
    assert refused(file=file("none.cif")) == (404, "view_file_not_found")
    assert refused(file=file("notes.txt")) == (422, "view_file_not_matched")
    assert refused(file=file("../salt.cif"))[0] == 422
    assert refused(session_id="sess_nobody") == (404, "not_found")
    assert refused(engine={"name": "netscape", "version": "4"})[0] == 422
    views.client.headers["Host"] = "[::1]:17800"
    assert refused() == (400, "view_address_unsupported")


@pytest.mark.parametrize(
    ("engine", "level"),
    [
        (CHROMIUM, "contained"),
        ({"name": "chromium", "version": "157.0.9999.99"}, "requests_only"),
        ({"name": "webkitgtk", "version": "2.52.6"}, "contained"),
        ({"name": "webkitgtk", "version": "2.52.5"}, "requests_only"),
        ({"name": "webkitgtk", "version": ""}, "requests_only"),
        ({"name": "firefox", "version": "999.0"}, "requests_only"),
        ({"name": "other", "version": ""}, "requests_only"),
    ],
)
def test_the_opening_says_how_well_the_engine_holds_the_page(
    views: _Views, engine: dict[str, str], level: str
) -> None:
    assert views.ask(engine=engine).json()["containment"] == level
