"""A page's presentation on the wire gact-tui reads, and when a page keeps it.

The Browser tab draws a page as a website or as content from ``presentation`` on the
session's page list (``GET /v1/sessions/{sid}/browser/pages``). The list this server sends
is pinned to the fixture gact-tui's decoder test reads
(``external/gact-tui/packages/core/src/v3/fixtures/server-browser-pages.json``), so a field
one side renames fails on both. Regenerate the fixture with
``CLIO_BROWSER_PAGES_FIXTURE_REGEN=1`` and commit it in gact-tui.

The pages here are records with a stand-in for Chromium's page: the routes and the rule are
the real ones, and no browser starts.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact.browser import page_presentation
from clio_agent.gact.browser.live import register_browser_routes
from clio_agent.gact.browser.service import PageRecord, service

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "external/gact-tui/packages/core/src/v3/fixtures/server-browser-pages.json"
)
SESSION = "sess_presentation"


def _page(page_id: str, url: str, label: str, presentation: str) -> PageRecord:
    record = PageRecord(
        id=page_id,
        session_id=SESSION,
        label=label,
        profile="default",
        page=SimpleNamespace(url=url),
        lock=asyncio.Lock(),
        title=label,
    )
    page_presentation.present(record, presentation, url)
    return record


@pytest.fixture
def pages() -> Iterator[dict[str, PageRecord]]:
    records = {
        "p1": _page("p1", "https://docs.example.org/guide", "Guide", "browser"),
        "p2": _page("p2", "http://127.0.0.1:22001/?access_token=t0k3n", "Decay rates", "app"),
        "p3": _page("p3", "file:///work/scene.html", "", page_presentation.choose(None, "file:")),
    }
    svc = service()
    svc.pages.update(records)
    try:
        yield records
    finally:
        for page_id in records:
            svc.pages.pop(page_id, None)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.state.sessions = {}
    register_browser_routes(app)
    return TestClient(app)


def _listed(client: TestClient) -> dict[str, Any]:
    response = client.get(f"/v1/sessions/{SESSION}/browser/pages")
    assert response.status_code == 200
    return response.json()


def test_page_list_carries_presentation_as_gact_tui_reads_it(
    client: TestClient, pages: dict[str, PageRecord]
) -> None:
    listed = _listed(client)
    assert {page["id"]: page["presentation"] for page in listed["pages"]} == {
        "p1": "browser",
        "p2": "app",
        "p3": "app",  # a local file is content
    }
    if os.environ.get("CLIO_BROWSER_PAGES_FIXTURE_REGEN") == "1":
        FIXTURE.write_text(json.dumps(listed, indent=2) + "\n", encoding="utf-8")
    assert listed == json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_app_page_that_leaves_its_place_shows_its_address_for_good(
    client: TestClient, pages: dict[str, PageRecord]
) -> None:
    svc = service()
    app_page, file_page = pages["p2"], pages["p3"]

    # Another path of the same local server, and the same file's fragment, are the same place.
    page_presentation.navigated(svc, app_page, "http://127.0.0.1:22001/other?x=1")
    page_presentation.navigated(svc, file_page, "file:///work/scene.html#camera")
    assert (app_page.presentation, file_page.presentation) == ("app", "app")

    # Another origin, and another file, are not what was opened for the person.
    page_presentation.navigated(svc, app_page, "https://elsewhere.example/")
    page_presentation.navigated(svc, file_page, "file:///work/other.html")
    # Coming back does not hide the address again.
    page_presentation.navigated(svc, app_page, "http://127.0.0.1:22001/")
    listed = {page["id"]: page["presentation"] for page in _listed(client)["pages"]}
    assert listed == {"p1": "browser", "p2": "browser", "p3": "browser"}


def test_person_shows_the_address_of_an_app_page(
    client: TestClient, pages: dict[str, PageRecord]
) -> None:
    shown = client.post(f"/v1/sessions/{SESSION}/browser/pages/p2/show-address")
    assert shown.status_code == 200
    assert shown.json()["page"]["presentation"] == "browser"
    assert shown.json()["page"]["url"] == "http://127.0.0.1:22001/?access_token=t0k3n"
    listed = {page["id"]: page["presentation"] for page in _listed(client)["pages"]}
    assert listed["p2"] == "browser"
    # Another conversation cannot reach the page.
    other = client.post("/v1/sessions/sess_other/browser/pages/p3/show-address")
    assert other.status_code == 404
    assert pages["p3"].presentation == "app"
