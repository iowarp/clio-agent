"""What a plugin's page reads through the app: the kit, a file's bytes and a data function.

On the real app, with the plugin of ``tests/fixtures/view_plugin/field-lab``, which gact-tui's
browser journey opens too.
"""

from __future__ import annotations

import hashlib
import json
import struct
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.views.changes import _Watch
from clio_agent.gact.views.contract import ViewChanged
from clio_agent.plugin_host.processes import close_programs
from clio_agent.plugins import own_access

FIELD_LAB = Path(__file__).resolve().parents[1] / "fixtures/view_plugin/field-lab"
HEIGHTS = [1.5, 4.0, 2.25]
TRACK = struct.pack("<3f", *HEIGHTS)
OPEN = {"kind": "open"}


class _Lab:
    """A server with the field lab trusted, a conversation that has it, and a workspace."""

    def __init__(self, tmp_path: Path, market: str = "") -> None:
        self.app = build_app(sessions_path=tmp_path / "sessions.json")
        self.app.state.peer_address_getter = lambda _scope: "127.0.0.1"
        store = plugin_service(self.app).store
        self.market = store.install(str(FIELD_LAB), name=market)["marketplace"]
        store.trust(self.market)
        self.store = store
        self.client = TestClient(self.app, base_url="http://127.0.0.1:17800")
        self.root = tmp_path / "project"
        self.root.mkdir()
        (self.root / "walk.track").write_bytes(TRACK)
        (self.root / "walk.marks").write_text("start")
        (self.root / "secret.txt").write_text("not a companion")
        made = self.client.post(
            "/v1/workspaces", json={"name": "p", "root_path": str(self.root), "metadata": {}}
        )
        self.workspace = made.json()["id"]

    def open(self, **changes: Any) -> str:
        body = {
            "engine": {"name": "chromium", "version": "158"},
            "view": "field-lab/track",
            "placement": "viewer",
            "session_id": None,
            "file": {"kind": "workspace_file", "path": "walk.track"},
        }
        path = f"/v1/workspaces/{self.workspace}/views/openings"
        reply = self.client.post(path, json={**body, **changes})
        assert reply.status_code == 201, reply.text
        return f"{path}/{reply.json()['id']}"

    def read(self, opening: str, target: dict[str, str], span: str = "bytes=0-99", **more: str):
        return self.client.get(f"{opening}/file", params=target, headers={"Range": span, **more})

    def data(self, opening: str, name: str, args: Any = None, **headers: str):
        return self.client.post(
            f"{opening}/data/{name}", json={"args": args or {}}, headers=headers
        )


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[_Lab]:
    server = _Lab(tmp_path)
    try:
        yield server
    finally:
        server.client.close()
        close_programs()  # the plugin's processes, which a server that stops ends


def _reason(reply: Any) -> tuple[int, str]:
    return reply.status_code, reply.json()["error"]["error"]


def test_a_page_loads_the_kit_from_its_own_address(lab: _Lab) -> None:
    page = f"/v1/views/{lab.open().rpartition('/')[2]}/page"
    own = lab.client.get(f"{page}/track.js")
    policy = "content-security-policy"
    for name, kind in (
        ("view-kit.js", "text/javascript"),
        ("view-kit.css", "text/css"),
        ("view-kit-react.js", "text/javascript"),
        ("view-kit-react.css", "text/css"),
        ("view-kit-mesh.js", "text/javascript"),
        ("view-kit-a2ui.js", "text/javascript"),
        ("view-kit-a2ui.css", "text/css"),
        ("view-kit-markdown.js", "text/javascript"),
        ("view-kit-markdown.css", "text/css"),
        ("draco/draco_decoder.wasm", "application/wasm"),
    ):
        kit = lab.client.get(f"{page}/@clio/{name}", headers={"Origin": "null"})
        assert (kit.status_code, kit.headers["content-type"].split(";")[0]) == (200, kind), name
        assert kit.headers["access-control-allow-origin"] == "*"
        # The kit is under the same policy as the page's own files, and widens nothing.
        assert kit.headers[policy] == own.headers[policy]
    for path in ("@clio/kit_files.py", "@clio/../track.js", "@clio/"):
        assert lab.client.get(f"{page}/{path.replace('..', '%2e%2e')}").status_code == 404, path


def test_a_file_is_read_by_range_and_never_by_path(lab: _Lab) -> None:
    opening = lab.open()
    first = lab.read(opening, OPEN, "bytes=0-3")
    assert (first.status_code, first.content) == (206, TRACK[:4])
    assert first.headers["content-range"] == "bytes 0-3/12"
    version = first.headers["etag"]
    rest = lab.read(opening, OPEN, "bytes=4-999", **{"If-Match": version})
    assert (rest.content, rest.headers["content-range"]) == (TRACK[4:], "bytes 4-11/12")
    past = lab.read(opening, OPEN, "bytes=12-20")
    assert (past.content, past.headers["content-range"]) == (b"", "bytes */12")
    marks = lab.read(opening, {"kind": "companion", "name": "walk.marks"})
    assert (marks.content, marks.headers["etag"] != version) == (b"start", True)

    (lab.root / "walk.track").write_bytes(TRACK + TRACK)
    assert _reason(lab.read(opening, OPEN, **{"If-Match": version})) == (412, "file_changed")
    for target, refused in (
        ({"kind": "companion", "name": "secret.txt"}, (404, "not_found")),
        ({"kind": "companion", "name": "walk.track"}, (404, "not_found")),
        ({"kind": "companion", "name": "../secret.txt"}, (422, "invalid_request")),
        ({"kind": "artifact", "uri": "artifact:artifact_nobody"}, (404, "not_found")),
        ({"kind": "open", "path": "secret.txt"}, (422, "invalid_request")),
        ({}, (422, "invalid_request")),
    ):
        assert _reason(lab.read(opening, target)) == refused, target
    assert _reason(lab.read(opening, OPEN, "bytes=0-67108864")) == (413, "too_large")
    assert _reason(lab.read(opening, OPEN, "bytes=-5")) == (422, "invalid_request")
    lab.client.delete(opening)
    assert _reason(lab.read(opening, OPEN)) == (404, "view_closed")


def test_an_artifact_of_the_workspace_is_read_with_its_content_checked(lab: _Lab) -> None:
    session = lab.client.post("/v1/sessions", json={"workspace_id": lab.workspace}).json()["id"]
    pinned = lab.client.post(f"/v1/sessions/{session}/artifacts/pin", json={"path": "walk.track"})
    artifact = pinned.json()["pinned"]
    assert artifact["sha256"] == hashlib.sha256(TRACK).hexdigest()
    target = {"kind": "artifact", "uri": f"artifact:{artifact['artifact_id']}"}
    file = {"kind": "artifact", "id": artifact["artifact_id"], "version": artifact["version"]}
    for reply in (lab.read(lab.open(), target), lab.read(lab.open(file=file), OPEN)):
        assert (reply.content, reply.headers["etag"]) == (TRACK, f'"{artifact["artifact_id"]}"')


def test_a_data_function_answers_a_value_or_bytes(lab: _Lab) -> None:
    session = lab.client.post("/v1/sessions", json={"workspace_id": lab.workspace}).json()["id"]
    lab.client.patch(f"/v1/sessions/{session}/agent", json={"add": ["field-lab"]})
    tab = lab.open(view="field-lab/notes", placement="tab", session_id=session, file=None)
    asked = {"title": "Field notes"}
    notes = lab.data(tab, "notes", asked)
    assert (notes.headers["x-clio-data"], notes.json()) == ("value", {**asked, "notes": []})
    again = lab.data(tab, "notes", asked, **{"If-None-Match": notes.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")

    # Outside a conversation, on the open file.
    viewer = lab.open()
    turned = lab.data(viewer, "reversed")
    assert (turned.headers["x-clio-data"], turned.content) == (
        "bytes",
        struct.pack("<3f", *reversed(HEIGHTS)),
    )
    assert _reason(lab.data(viewer, "nobody")) == (404, "not_declared")
    assert _reason(lab.data(viewer, "notes", ["no", "object"])) == (422, "invalid_request")
    broken = lab.data(viewer, "broken")
    assert _reason(broken) == (502, "plugin_failed")
    assert "the scale is not connected" in broken.json()["error"]["message"]


@pytest.fixture
def named(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[_Lab]:
    """The lab under a name of its own: a process prepares a plugin's packages once."""
    server = _Lab(tmp_path, request.param)
    try:
        yield server
    finally:
        server.client.close()
        close_programs()


@pytest.mark.parametrize("named", ["bench"], indirect=True)
def test_a_view_asks_before_its_plugin_runs_with_nothing_to_confine_it(
    named: _Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plugin was trusted where a sandbox held it, and this computer has lost that."""

    lab = named
    monkeypatch.setattr(own_access, "can_confine", lambda: False)
    with lab.store.changing() as state:
        state["marketplaces"][lab.market].pop("own_access", None)
    folder = lab.root.parent / "other"
    folder.mkdir()
    (folder / "walk.track").write_bytes(TRACK)
    other = lab.client.post(
        "/v1/workspaces", json={"name": "q", "root_path": str(folder), "metadata": {}}
    ).json()["id"]

    def answered(workspace: str, allow: bool) -> Any:
        """Read a data function, and answer the question above its view."""
        lab.workspace = workspace
        viewer, got = lab.open(), list[Any]()
        assert lab.client.post(f"{viewer}/access", json={"allow": True}).status_code == 404
        reading = threading.Thread(target=lambda: got.append(lab.data(viewer, "reversed")))
        reading.start()
        asked = {"opening": viewer.rpartition("/")[2], "plugin": "field-lab"}
        deadline = time.monotonic() + 60
        while not (rows := [row for row in _heard(lab) if asked.items() <= row.items()]):
            assert time.monotonic() < deadline and not got, got and got[0].text
            time.sleep(0.05)
        assert rows[0]["title"] == "Track"
        reply = lab.client.post(f"{viewer}/access", json={"allow": allow})
        assert reply.status_code == 204, reply.text
        reading.join(120)
        return got[0]

    first = lab.workspace
    assert _reason(answered(first, False)) == (502, "plugin_failed")
    # The no holds in that workspace; a yes is kept with the plugin's trust.
    before = len(_heard(lab))
    assert _reason(lab.data(lab.open(), "reversed")) == (502, "plugin_failed")
    assert len(_heard(lab)) == before
    allowed = answered(other, True)
    assert allowed.status_code == 200, allowed.text
    lab.workspace = first
    assert lab.data(lab.open(), "reversed").status_code == 200


@pytest.mark.parametrize("named", ["shelf"], indirect=True)
def test_a_file_the_open_one_names_is_read_when_the_person_says_so(named: _Lab) -> None:
    lab = named
    (lab.root.parent / "raw.track").write_bytes(TRACK * 2)
    (lab.root.parent / "other.track").write_bytes(TRACK)
    viewer = lab.open()
    # The workspace needs no question, and a list of links raises none.
    assert lab.data(viewer, "beside", {"file": "walk.marks"}).json() == 5
    quiet = lab.data(viewer, "beside", {"file": "../raw.track", "ask": False})
    assert "nobody allowed reading it" in quiet.json()["error"]["message"]
    gone = lab.data(viewer, "beside", {"file": "../gone.track"})
    assert "which is not there" in gone.json()["error"]["message"]
    closed = lab.data(viewer, "beside", {"file": str(plugin_service(lab.app).store.state_path)})
    assert "closed to every plugin" in closed.json()["error"]["message"]
    assert not _heard(lab)

    def answered(name: str, allow: bool) -> Any:
        got: list[Any] = []
        reading = threading.Thread(
            target=lambda: got.append(lab.data(viewer, "beside", {"file": f"../{name}"}))
        )
        reading.start()
        file, deadline = str(lab.root.parent / name), time.monotonic() + 60
        while not [row for row in _heard(lab) if row["file"] == file]:
            assert time.monotonic() < deadline and not got, got and got[0].text
            time.sleep(0.05)
        # The answer is to the question about this file, and to no other.
        assert lab.client.post(f"{viewer}/access", json={"allow": True}).status_code == 404
        reply = lab.client.post(f"{viewer}/access", json={"allow": allow, "file": file})
        assert reply.status_code == 204, reply.text
        reading.join(60)
        return got[0]

    assert _reason(answered("other.track", False)) == (502, "plugin_failed")
    assert answered("raw.track", True).json() == len(TRACK) * 2
    # Both answers hold.
    before = len(_heard(lab))
    assert lab.data(viewer, "beside", {"file": "../raw.track", "ask": False}).json() == 24
    assert _reason(lab.data(viewer, "beside", {"file": "../other.track"})) == (502, "plugin_failed")
    assert len(_heard(lab)) == before


def _heard(lab: _Lab) -> list[dict[str, Any]]:
    rows = lab.client.get("/v1/events", params={"limit": 500}).json()["events"]
    return [row["payload"] for row in rows if row["type"] == "view.access.requested"]


def test_the_app_hears_what_changed(lab: _Lab) -> None:
    opening = lab.open()
    watch = _Watch(lab.app)
    assert watch.look() == []
    (lab.root / "walk.marks").write_text("start and finish")
    (told,) = watch.look()
    assert (told.opening, told.file is not None) == (opening.rpartition("/")[2], True)
    assert [(row.name, row.size) for row in told.companions] == [("walk.marks", 16)]
    assert ViewChanged.decode(json.loads(json.dumps(told.encode()))) == told
    assert watch.look() == []

    lab.client.delete(opening)
    assert watch.look() == []
