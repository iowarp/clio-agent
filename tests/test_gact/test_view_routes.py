"""The routes a plugin's page is opened and loaded by, on the real app.

What an engine does with the headers is proven by gact-tui's containment run; here is what
the server admits, serves and refuses.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.views.hosts import approve_host, reachable_hosts
from clio_agent.gact.views.openings import LEASE_SECONDS, ViewOpenings
from clio_agent.gact.views.page_source import page_source
from clio_agent.gact.views.protocol import ViewPlacement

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
                    "extensions": {
                        "ai.iowarp.clio": {
                            "title": "Crystals",
                            "tabs": [{"id": "gone", "title": "Gone", "page": "views/gone.html"}],
                            "viewers": [
                                {
                                    "id": "crystal",
                                    "title": "Crystal",
                                    "page": "views/crystal.html",
                                    "files": ["*.cif"],
                                    "companions": ["*.bin"],
                                }
                            ],
                            "network": ["api.example.org"],
                        }
                    },
                }
            )
        )
        (plugin / "outside.js").write_text("outside")
        views = {
            "crystal.html": "<!doctype html><script type=module src=crystal.js></script>",
            "crystal.js": "export {}",
            "gone.html": "<!doctype html>",
        }
        for name, text in views.items():
            (plugin / "views" / name).write_text(text)
        self.plugin = plugin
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
    report = f"http://{HOST}/v1/views/{opening['id']}/report"

    frame = views.client.get(opening["frame"])
    policy = _policy(frame)
    assert frame.status_code == 200
    assert policy["frame-src"] == [page]
    assert policy["report-uri"] == [report]
    assert policy["sandbox"] == ["allow-scripts"]
    assert policy["default-src"] == ["'none'"]
    assert f"{page}crystal.html" in frame.text
    assert frame.headers["connection-allowlist"] == f'("{page}*" "{report}")'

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
        f'("{page}*" "{report}" "https://api.example.org/*" "wss://api.example.org/*")'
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

    # As an image or a script, which carries no origin; a redirect makes a page do that.
    embed = {"Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Site": "cross-site"}
    assert views.client.get(files[1], headers=embed).status_code == 200
    assert views.client.get("/v1/sessions", headers=embed).status_code == 403
    embed["Sec-Fetch-Site"] = "same-origin"
    assert views.client.get("/v1/sessions", headers=embed).status_code == 200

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
    assert (reply.status_code, reply.json()) == (
        200,
        {"lease_seconds": LEASE_SECONDS, "current": True},
    )
    views.now += 2
    assert served(renewed)
    assert not served(left)
    assert views.client.post(f"{views.openings}/{left['id']}/renew").status_code == 404

    # Its plugin changes: it goes on, and the app is told to open the new version.
    (views.plugin / "views" / "crystal.js").write_text("export const next = 1")
    views.store.update(views.market)
    views.store.trust(views.market)
    reply = views.client.post(f"{views.openings}/{renewed['id']}/renew")
    assert (reply.status_code, reply.json()["current"]) == (200, False)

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
    assert refused(view="crystals/gone", **tab) == (409, "view_plugin_off")
    views.client.patch(f"/v1/sessions/{session['id']}/agent", json={"add": ["crystals"]})
    (Path(views.store.installed_records()[-1].root) / "views" / "gone.html").unlink()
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
        ({"name": "webkitgtk", "version": "2.50.4"}, "contained"),
        ({"name": "webkitgtk", "version": "2.50.3"}, "requests_only"),
        ({"name": "webkitgtk", "version": ""}, "requests_only"),
        ({"name": "firefox", "version": "999.0"}, "requests_only"),
        ({"name": "other", "version": ""}, "requests_only"),
    ],
)
def test_the_opening_says_how_well_the_engine_holds_the_page(
    views: _Views, engine: dict[str, str], level: str
) -> None:
    assert views.ask(engine=engine).json()["containment"] == level


# -- a host the plugin did not declare --------------------------------------------------


def _blocked(address: str, directive: str = "connect-src") -> dict[str, Any]:
    """A report as WebKit, Chromium and Firefox send it."""
    return {
        "csp-report": {
            "document-uri": "http://127.0.0.1:17800/",
            "blocked-uri": address,
            "effective-directive": directive,
            "violated-directive": directive,
        }
    }


def _report(views: _Views, opening: dict[str, Any], address: str, **kind: str) -> int:
    reply = views.client.post(
        f"/v1/views/{opening['id']}/report",
        content=json.dumps(_blocked(address, **kind)),
        headers={"Content-Type": "application/csp-report", "Origin": "null"},
    )
    return reply.status_code


def _events(views: _Views) -> list[tuple[str, dict[str, Any]]]:
    rows = views.client.get("/v1/events", params={"limit": 500}).json()["events"]
    return [(row["type"], row["payload"]) for row in rows if row["type"].startswith("view.")]


def test_a_blocked_host_is_asked_about_and_added(views: _Views) -> None:
    opening = views.open()
    answers = f"{views.openings}/{opening['id']}/hosts"
    assert _report(views, opening, "https://data.example.net/secret?q=1") == 204
    assert _report(views, opening, "wss://data.example.net/again") == 204
    asked = {
        "opening": opening["id"],
        "plugin": "crystals",
        "plugin_title": "Crystals",
        "title": "Crystal",
        "host": "data.example.net",
        "place": "internet",
        "needs_https": False,
        "method": "",
        "sign_in": "",
    }
    assert _events(views) == [("view.host.requested", asked)]

    # What the person could not add, or need not, is no question.
    for address in (
        *("https://api.example.org/declared", "https://[::1]:8888/", "https://0.0.0.0/"),
        *("http://plain.example.net/", "inline", "data", "https://*.example.net/"),
    ):
        assert _report(views, opening, address) == 204, address
    assert _report(views, opening, "https://elsewhere.example/", directive="frame-src") == 204
    assert len(_events(views)) == 1

    reply = views.client.post(answers, json={"host": "other.example.net", "allow": True})
    assert reply.status_code == 404
    reply = views.client.post(answers, json={"host": "data.example.net", "allow": True})
    assert reply.status_code == 204
    assert _events(views)[1:] == [
        (
            "view.host.settled",
            {"opening": opening["id"], "host": "data.example.net", "method": "", "sign_in": ""},
        ),
        (
            "view.reload",
            {"opening": opening["id"], "approved": ["data.example.net"], "allowed": []},
        ),
    ]
    script = views.client.get(f"/v1/views/{opening['id']}/page/crystal.js")
    assert "https://data.example.net" in _policy(script)["connect-src"]
    again = views.open()
    assert (again["network"], again["approved"]) == (["api.example.org"], ["data.example.net"])

    # The approval is the plugin's: it goes with it.
    views.store.uninstall(views.market)
    views.store.install(str(views.plugin))
    views.store.trust(views.market)
    assert views.open()["approved"] == []


def test_a_page_cannot_flood_the_person_with_questions(views: _Views) -> None:
    opening = views.open()
    for number in range(10):
        assert _report(views, opening, f"https://h{number}.example.net:8443/") == 204
    asked = [payload["host"] for _kind, payload in _events(views)]
    assert asked == [f"h{number}.example.net:8443" for number in range(3)]

    answer = {"host": asked[0], "allow": False}
    assert (
        views.client.post(f"{views.openings}/{opening['id']}/hosts", json=answer).status_code == 204
    )
    before = len(_events(views))
    assert _report(views, views.open(), f"https://{asked[0]}/") == 204
    assert len(_events(views)) == before, "a refused host was asked about again"

    path = f"/v1/views/{opening['id']}/report"
    report = {"Content-Type": "application/csp-report"}
    assert views.client.post(path, content=b"{}").status_code == 415
    assert views.client.post(path, content=b"{}", headers=report).status_code == 422
    assert views.client.post(path, content=b" " * 70_000, headers=report).status_code == 413
    assert views.client.delete(f"{views.openings}/{opening['id']}").status_code == 204
    assert [kind for kind, _ in _events(views)[before:]] == ["view.host.settled"] * 2
    assert _report(views, opening, "https://late.example.net/") == 404

    # A view nobody closed ends with its lease, and its questions with it.
    left = views.open()
    for number in range(20, 23):
        assert _report(views, left, f"https://h{number}.example.net/") == 204
    views.now += LEASE_SECONDS + 1
    assert _report(views, views.open(), "https://h23.example.net/") == 204
    kinds = [kind for kind, _ in _events(views)[-4:]]
    assert kinds == ["view.host.settled"] * 3 + ["view.host.requested"]


def test_in_a_conversation_the_question_is_a_permission(views: _Views) -> None:
    session = views.client.post("/v1/sessions", json={"workspace_id": views.workspace}).json()
    opening = views.ask(session_id=session["id"]).json()
    assert _report(views, opening, "https://data.example.net/") == 204

    def pending() -> list[dict[str, Any]]:
        rows = views.client.get("/v1/permissions", params={"session_id": session["id"]}).json()
        return [row for row in rows["permissions"] if row["status"] == "pending"]

    deadline = time.monotonic() + 10
    while not pending() and time.monotonic() < deadline:
        time.sleep(0.05)
    (question,) = pending()
    assert question["title"] == "Let Crystals connect to data.example.net"
    assert question["actions"] == ["allow", "deny"]
    reply = views.client.post(f"/v1/permissions/{question['id']}", json={"action": "allow"})
    assert reply.status_code == 204, reply.text
    while not _events(views) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _events(views) == [
        ("view.reload", {"opening": opening["id"], "approved": ["data.example.net"], "allowed": []})
    ]


def test_a_capability_the_plugin_does_not_list_is_asked_about(views: _Views) -> None:
    opening = views.open()
    asks = f"{views.openings}/{opening['id']}/capabilities"
    page = f"/v1/views/{opening['id']}/page/crystal.js"

    def answered(capability: str, *, allow: bool) -> bool:
        """What the page is told, after the person answered the question above it."""
        before = len(_events(views))
        with ThreadPoolExecutor(1) as pool:
            told = pool.submit(views.client.post, f"{asks}/{capability}")
            deadline = time.monotonic() + 10
            while len(_events(views)) == before and time.monotonic() < deadline:
                time.sleep(0.05)
            kind, asked = _events(views)[before]
            assert (kind, asked["capability"]) == ("view.access.requested", capability)
            answer = {"allow": allow, "capability": capability}
            reply = views.client.post(f"{views.openings}/{opening['id']}/access", json=answer)
            assert reply.status_code == 204, reply.text
            return bool(told.result().json()["allowed"])

    assert views.client.post(f"{asks}/sound").status_code == 422, "every page may play sound"
    assert not answered("camera", allow=False)
    before = len(_events(views))
    assert views.client.post(f"{asks}/camera").json() == {"allowed": False}, "asked once"
    assert len(_events(views)) == before

    served = views.client.get(page)
    assert _policy(served)["webrtc"] == ["'block'"]
    assert not served.headers["connection-allowlist"].endswith("webrtc=allow")
    assert answered("live_connections", allow=True)
    kind, reload = _events(views)[-1]
    assert (kind, reload["allowed"]) == ("view.reload", ["live_connections"])
    served = views.client.get(page)
    assert _policy(served)["webrtc"] == ["'allow'"]
    assert served.headers["connection-allowlist"].endswith(";webrtc=allow")
    again = views.open()
    assert (again["allowed"], again["containment"]) == (["live_connections"], "requests_only")

    ref = f"{views.market}/crystals"
    back = {"ref": ref, "capability": "live_connections"}
    reply = views.client.request("DELETE", "/v1/plugins/approved-hosts", params=back)
    assert reply.json()["approved_capabilities"] == []
    assert _policy(views.client.get(page))["webrtc"] == ["'block'"]


def test_this_computer_and_the_local_network_are_asked_about_too(views: _Views) -> None:
    opening = views.open()
    for address in ("http://127.0.0.1:8888/api", "ws://10.0.0.5/", "http://beamline-7:9000/"):
        assert _report(views, opening, address) == 204
    asked = [(row["host"], row["place"], row["needs_https"]) for _kind, row in _events(views)]
    assert asked == [
        ("127.0.0.1:8888", "this_computer", False),
        ("10.0.0.5", "local_network", False),
        ("beamline-7:9000", "local_network", False),
    ]
    answers = f"{views.openings}/{opening['id']}/hosts"
    reply = views.client.post(answers, json={"host": "127.0.0.1:8888", "allow": True})
    assert reply.status_code == 204
    script = views.client.get(f"/v1/views/{opening['id']}/page/crystal.js")
    reached = _policy(script)["connect-src"]
    for scheme in ("http", "https", "ws", "wss"):
        assert f"{scheme}://127.0.0.1:8888" in reached


def test_over_https_a_plain_address_on_the_network_needs_https(views: _Views) -> None:
    views.client.base_url = f"https://{HOST}"
    opening = views.open()
    for address in ("http://10.0.0.5:8080/", "http://localhost:8888/"):
        assert _report(views, opening, address) == 204
    asked = {row["host"]: row["needs_https"] for _kind, row in _events(views)}
    assert asked == {"10.0.0.5:8080": True, "localhost:8888": False}


def test_clio_itself_stays_closed_whatever_was_approved(
    views: _Views, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The app reached the server on 17800 through a forward; it listens on 9100.
    monkeypatch.setattr("clio_agent.server_port._CLAIMED", 9100)
    monkeypatch.setenv("CLIO_GACT_ALLOWED_HOSTS", "clio.example.org")
    opening = views.open()
    own = [
        *("127.0.0.1:17800", "localhost:17800", "127.0.0.2:17800", "x.localhost:17800"),
        *("localhost:9100", "clio.example.org:9100"),
    ]
    for host in own:
        assert _report(views, opening, f"https://{host}/v1/sessions") == 204
    assert _events(views) == []
    source = page_source(views.app, views.workspace, "crystals/crystal", ViewPlacement.viewer)
    for host in (*own, "localhost:8888"):
        approve_host(views.app, *source.plugin, host)
    # The plugin's worker gets the same answer.
    assert reachable_hosts(views.app, *source.plugin, own[:1], service=f"http://{HOST}") == (
        "localhost:8888",
    )
    script = views.client.get(f"/v1/views/{opening['id']}/page/crystal.js")
    page = f"http://{HOST}/v1/views/{opening['id']}/page/"
    named = {source for source in _policy(script)["connect-src"] if "17800" in source}
    assert named == {page}
    assert "9100" not in script.headers["content-security-policy"]
    assert "9100" not in script.headers["connection-allowlist"]
