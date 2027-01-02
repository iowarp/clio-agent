"""Saving from a plugin's page: what is written, when, and as whose.

On the real app, with the editor of ``tests/fixtures/view_plugin/sample-bench``. The page's side,
the person's click and the agent's next step are gact-tui's ``journey-view-save.spec.ts``.
"""

from __future__ import annotations

import importlib
import os
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.gact.artifacts.registry import get_registry
from clio_agent.plugins.store import Approved

SAMPLE_BENCH = Path(__file__).resolve().parents[1] / "fixtures/view_plugin/sample-bench"
FILE = b"depth,site\n1,Dune\n"
EDITED = b"depth,site\n3,Dune\n"
OPEN = {"kind": "open"}


class _Bench:
    """A server with the sample bench trusted, and a workspace with a table."""

    def __init__(self, tmp_path: Path) -> None:
        self.app = build_app(sessions_path=tmp_path / "sessions.json")
        store = plugin_service(self.app).store
        store.trust(store.install(str(SAMPLE_BENCH))["marketplace"])
        self.client = TestClient(self.app, base_url="http://127.0.0.1:17800")
        self.root = tmp_path / "project"
        self.root.mkdir()
        self.file = self.root / "run.cells"
        self.file.write_bytes(FILE)
        body = {"name": "p", "root_path": str(self.root), "metadata": {}}
        self.workspace = self.client.post("/v1/workspaces", json=body).json()["id"]

    def session(self, **more: Any) -> str:
        body = {"workspace_id": self.workspace, **more}
        return self.client.post("/v1/sessions", json=body).json()["id"]

    def open(
        self,
        session: str | None = None,
        path: str = "run.cells",
        file: dict[str, Any] | None = None,
    ) -> str:
        openings = f"/v1/workspaces/{self.workspace}/views/openings"
        body = {
            "engine": {"name": "chromium", "version": "158"},
            "view": "sample-bench/cells",
            "placement": "viewer",
            "session_id": session,
            "file": file or {"kind": "workspace_file", "path": path},
        }
        reply = self.client.post(openings, json=body)
        assert reply.status_code == 201, reply.text
        return f"{openings}/{reply.json()['id']}"

    def version(self, opening: str, target: dict[str, str] | None = None) -> str:
        """The version the page reads now."""
        reply = self.client.get(
            f"{opening}/file", params=target or OPEN, headers={"Range": "bytes=0-9"}
        )
        return reply.headers["etag"].strip('"')

    def propose(self, opening: str, *files: tuple[dict[str, str], bytes, str | None]) -> Any:
        """Offer the files; the review, or the answer that refused them."""
        rows = [{"target": it, "size": len(data), "version": base} for it, data, base in files]
        body = {"summary": "1 cell changed", "files": rows}
        made = self.client.post(f"{opening}/proposals", json=body)
        if made.status_code != 201:
            return made
        at = f"{opening}/proposals/{made.json()['proposal']}"
        for index, (_, data, _) in enumerate(files):
            assert self.client.put(f"{at}/files/{index}", content=data).status_code == 204
        return self.client.get(at)

    def save(self, opening: str, review: dict[str, Any], keep: str | None = None) -> Any:
        return self.client.post(
            f"{opening}/proposals/{review['proposal']}/save",
            json={"review": review["review"], "keep": keep},
        )

    def versions(self) -> list[tuple[bytes, str]]:
        """Every kept version of the file, the oldest first: its bytes, and who made it."""
        rows = []
        record = get_registry(self.app).find_version_by_path(self.workspace, str(self.file))
        for version in sorted(record[0].versions, key=lambda row: row.version) if record else []:
            reply = self.client.get(f"/v1/artifacts/{version.artifact_id}/bytes")
            rows.append((reply.content, str(version.producer.get("made_by") or "")))
        return rows


@pytest.fixture
def bench(tmp_path: Path) -> Iterator[_Bench]:
    server = _Bench(tmp_path)
    yield server
    server.client.close()


def _reason(reply: Any) -> tuple[int, str]:
    return reply.status_code, reply.json()["error"]["error"]


def test_nothing_is_written_before_save_and_then_it_is_the_persons(bench: _Bench) -> None:
    # The mode that approves everything approves nothing here.
    session = bench.session(approval_mode="bypass")
    bench.file.chmod(0o640)
    opening = bench.open(session)
    review = bench.propose(opening, (OPEN, EDITED, bench.version(opening))).json()
    (change,) = review["changes"]
    assert "-1,Dune\n+3,Dune" in change["diff"]
    assert (change["size_now"], change["changed_since"], change["keeps_earlier"]) == (
        18,
        False,
        True,
    )
    assert bench.file.read_bytes() == FILE

    saved = bench.save(opening, review).json()
    assert (saved["state"], saved["message"]) == ("saved", "")
    assert bench.file.read_bytes() == EDITED
    assert stat.S_IMODE(bench.file.stat().st_mode) == 0o640
    assert saved["files"][0]["version"] == bench.version(opening)
    assert os.listdir(bench.root) == ["run.cells"]
    assert bench.versions() == [(FILE, ""), (EDITED, "person")]
    (row,) = bench.client.get(f"/v1/sessions/{session}/diffs").json()["changes"]
    assert (row["made_by"], row["kind"], row["undo_available"]) == ("person", "modified", True)
    # One proposal is saved once.
    assert _reason(bench.save(opening, review)) == (404, "not_found")
    undone = bench.client.post(f"/v1/sessions/{session}/diffs/revert", json={"id": row["id"]})
    assert (undone.status_code, bench.file.read_bytes()) == (200, FILE)


def test_a_file_that_changed_since_is_the_persons_to_decide(bench: _Bench) -> None:
    opening = bench.open()  # outside any conversation
    theirs, mine = b"depth,site\n2,Dune\n", (OPEN, EDITED, bench.version(opening))
    review = bench.propose(opening, mine).json()
    bench.file.write_bytes(theirs)
    # It changed while the person looked at the change: what they saw is not what is there.
    told = bench.save(opening, review).json()
    assert (told["state"], told["conflict"]["changes"][0]["changed_since"]) == ("conflict", True)
    assert "-2,Dune\n+3,Dune" in told["conflict"]["changes"][0]["diff"]
    assert bench.save(opening, told["conflict"]).json()["state"] == "conflict"
    assert bench.file.read_bytes() == theirs

    both = bench.save(opening, told["conflict"], "both").json()
    assert [row["name"] for row in both["files"]] == ["run (2).cells"]
    assert (bench.file.read_bytes(), (bench.root / "run (2).cells").read_bytes()) == (
        theirs,
        EDITED,
    )

    # Known from the start to be behind, and saved over: what was there is an earlier version.
    review = bench.propose(opening, mine).json()
    assert review["changes"][0]["changed_since"]
    assert bench.save(opening, review, "mine").json()["state"] == "saved"
    assert bench.file.read_bytes() == EDITED
    assert bench.versions() == [(theirs, ""), (EDITED, "person")]


def test_files_are_saved_together_or_not_at_all(
    bench: _Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = {"kind": "companion", "name": "run.log"}
    opening = bench.open()
    files = ((OPEN, EDITED, bench.version(opening)), (log, b"\0\1", None))
    review = bench.propose(opening, *files).json()
    assert [(row["name"], row["size_now"], row["diff"] != "") for row in review["changes"]] == [
        ("run.cells", 18, True),
        ("run.log", None, False),
    ]

    link = os.link

    def full(source: Any, target: Any, **more: Any) -> None:
        if os.path.basename(target) == "run.log":
            raise OSError(28, "No space left on device")
        link(source, target, **more)

    # Loaded before the disk is made to fail: the module decides once, at import, how it moves files.
    importlib.import_module("clio_agent.tools.fs_replace")
    with monkeypatch.context() as disk:
        disk.setattr(os, "link", full)
        failed = bench.save(opening, review)
    assert _reason(failed) == (503, "unavailable")
    assert "No space left" in failed.json()["error"]["message"]
    assert (os.listdir(bench.root), bench.file.read_bytes()) == (["run.cells"], FILE)

    review = bench.client.get(f"{opening}/proposals/{review['proposal']}").json()
    assert bench.save(opening, review, "mine").json()["state"] == "saved"
    assert (bench.root / "run.log").read_bytes() == b"\0\1"


def test_a_version_and_an_attached_file_are_saved_as_the_next(bench: _Bench) -> None:
    log = {"kind": "companion", "name": "run.log"}
    first = bench.open()
    assert bench.save(first, bench.propose(first, (OPEN, EDITED, None)).json(), "mine").is_success
    registry = get_registry(bench.app)
    record, _ = registry.find_version_by_path(bench.workspace, str(bench.file))
    old, newest = sorted(record.versions, key=lambda row: row.version)

    # The version that is in its file has what lies beside it, and a save makes the next one.
    (bench.root / "run.log").write_bytes(b"kept")
    opening = bench.open(
        file={"kind": "artifact", "id": newest.artifact_id, "version": newest.version}
    )
    assert bench.version(opening, log)
    review = bench.propose(opening, (OPEN, b"depth,site\n4,Dune\n", None)).json()
    assert not review["changes"][0]["changed_since"]
    (saved,) = bench.save(opening, review).json()["files"]
    third, version = registry.get_by_artifact_id(saved["version"])
    assert (third.name, version.version) == (record.name, newest.version + 1)
    assert bench.file.read_bytes() == b"depth,site\n4,Dune\n"

    # An earlier one is behind: the person decides, and nothing is beside it any more.
    behind = bench.open(file={"kind": "artifact", "id": old.artifact_id, "version": old.version})
    assert _reason(bench.propose(behind, (log, b"x", None))) == (404, "not_found")
    review = bench.propose(behind, (OPEN, b"depth,site\n9,Dune\n", None)).json()
    assert review["changes"][0]["changed_since"]
    assert bench.save(behind, review).json()["state"] == "conflict"

    # What was attached is no file of the workspace. It becomes one, and replaces none.
    resources = f"/v1/workspaces/{bench.workspace}/resources"
    row = {"name": "run.cells", "size": len(FILE), "media_type": "text/csv"}
    made = bench.client.post(resources, json=row).json()
    sent = bench.client.patch(
        f"{resources}/{made['id']}/content", content=FILE, headers={"Upload-Offset": "0"}
    )
    assert sent.is_success, sent.text
    attached = bench.open(file={"kind": "resource", "id": made["id"]})
    review = bench.propose(attached, (OPEN, EDITED, None)).json()
    assert (review["changes"][0]["name"], review["changes"][0]["size_now"]) == (
        "run (2).cells",
        None,
    )
    assert bench.save(attached, review).json()["files"][0]["name"] == "run (2).cells"
    assert (bench.root / "run (2).cells").read_bytes() == EDITED
    assert bench.file.read_bytes() == b"depth,site\n4,Dune\n"


def test_what_a_page_may_not_save_says_why(bench: _Bench, tmp_path: Path) -> None:
    opening = bench.open()
    for target, refused in (
        ({"kind": "companion", "name": "notes.txt"}, (404, "not_declared")),
        ({"kind": "companion", "name": "../run.log"}, (422, "invalid_request")),
        ({"kind": "artifact", "uri": "artifact:nobody"}, (404, "not_found")),
    ):
        assert _reason(bench.propose(opening, (target, b"x", None))) == refused, target

    def message(path: str) -> str:
        reply = bench.propose(bench.open(path=path), (OPEN, EDITED, "v"))
        assert _reason(reply) == (403, "refused"), reply.text
        return reply.json()["error"]["message"]

    place = bench.root / ".clio-agent/shared/plugins/mine"
    place.mkdir(parents=True)
    (place / "own.cells").write_bytes(FILE)
    assert "Plugins" in message(".clio-agent/shared/plugins/mine/own.cells")
    (bench.root / ".git").mkdir()
    (bench.root / ".git" / "hook.cells").write_bytes(FILE)
    assert "cannot be saved here" in message(".git/hook.cells")

    # Closed, a view takes what it proposed with it.
    review = bench.propose(opening, (OPEN, EDITED, "v")).json()
    bench.client.delete(opening)
    assert _reason(bench.save(opening, review, "mine")) == (404, "view_closed")
    assert bench.file.read_bytes() == FILE


def test_a_page_that_may_saves_by_itself_and_never_over_another_version(bench: _Bench) -> None:
    session = bench.session()
    opening = bench.open(session)
    theirs = b"depth,site\n1,Dune\n2,Terrace\n"

    def put(data: bytes, version: str) -> Any:
        query = {**OPEN, "summary": "1 cell changed", "size": str(len(data))}
        headers = {"If-Match": f'"{version}"'}
        return bench.client.put(f"{opening}/file", params=query, content=data, headers=headers)

    first = bench.version(opening)
    assert _reason(put(EDITED, first)) == (403, "refused")
    store = plugin_service(bench.app).store
    plugin = next(row for row in store.records() if row.id == "sample-bench")
    store.approve(plugin.marketplace, plugin.id, Approved.capability, "save_changes")

    saved = put(EDITED, first).json()
    assert saved["message"] == ""
    assert saved["file"]["version"] == bench.version(opening)
    assert bench.file.read_bytes() == EDITED
    assert bench.versions() == [(FILE, ""), (EDITED, "person")]

    bench.file.write_bytes(theirs)
    assert _reason(put(FILE, saved["file"]["version"])) == (412, "file_changed")
    assert bench.file.read_bytes() == theirs

    # A kept version stays what it is, so a page cannot go on saving over it.
    (version, *_) = (
        get_registry(bench.app).find_version_by_path(bench.workspace, str(bench.file))[0].versions
    )
    opening = bench.open(
        session,
        file={"kind": "artifact", "id": version.artifact_id, "version": version.version},
    )
    assert _reason(put(EDITED, version.artifact_id)) == (403, "off")
