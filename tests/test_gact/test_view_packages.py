"""The npm packages of a plugin's page: served to its own pages alone, and found by name."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.app import build_app
from clio_agent.plugins.npm_resolve import resolve
from tests.fixtures.npm_registry import Registry

HOST = "127.0.0.1:17800"


@pytest.fixture
def npm(monkeypatch: pytest.MonkeyPatch) -> Iterator[Registry]:
    served = Registry()
    monkeypatch.setenv("npm_config_registry", served.url)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    served.publish("plot", "3.1.0", {"index.js": "export const plot = 42;"}, type="module")
    yield served
    served.close()


class _Pages:
    """A server with two trusted plugins of one marketplace, each with a page."""

    def __init__(self, folder: Path) -> None:
        for name, needs in {"charts": ["plot@3.1.0"], "plain": []}.items():
            plugin = folder / "lab/plugins" / name
            (plugin / "views").mkdir(parents=True)
            (plugin / "views/page.html").write_text("<!doctype html><html><head></head></html>")
            tab = {"id": "page", "title": "Page", "page": "views/page.html"}
            stated = {"tabs": [tab], **({"npm_requirements": needs} if needs else {})}
            manifest = {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": name,
                "version": "1.0.0",
                "description": name,
                "extensions": {"ai.iowarp.clio": stated},
            }
            (plugin / "plugin.json").write_text(json.dumps(manifest))
        self.app = build_app(sessions_path=folder / "sessions.json")
        self.app.state.peer_address_getter = lambda _scope: "127.0.0.1"
        self.store = plugin_service(self.app).store
        self.client = TestClient(self.app, base_url=f"http://{HOST}")
        made = {"name": "p", "root_path": str(folder / "project"), "metadata": {}}
        (folder / "project").mkdir()
        workspace = self.client.post("/v1/workspaces", json=made).json()["id"]
        self.openings = f"/v1/workspaces/{workspace}/views/openings"

    def trust(self, folder: Path) -> None:
        self.store.trust(self.store.install(str(folder / "lab"))["marketplace"])

    def ask(self, plugin: str) -> Any:
        engine = {"name": "chromium", "version": "158.0.8127.88"}
        body = {"engine": engine, "view": f"{plugin}/page", "placement": "tab", "session_id": None}
        return self.client.post(self.openings, json=body)

    def open(self, plugin: str) -> str:
        """The address of its page, asked for until its packages are there."""

        until = time.monotonic() + 90
        while (reply := self.ask(plugin)).status_code != 201 and time.monotonic() < until:
            assert reply.json()["error"]["error"] == "view_packages_preparing", reply.text
            time.sleep(0.2)
        return f"/v1/views/{reply.json()['id']}/page/"


@pytest.mark.timeout(240)  # a process of its own fetches the packages
def test_a_page_imports_its_plugins_packages_and_no_other_page_has_them(
    npm: Registry, tmp_path: Path
) -> None:
    pages = _Pages(tmp_path)
    (tmp_path / "lab/plugins/charts/npm-lock.json").write_text(resolve(["plot@3.1.0"]).text)
    pages.trust(tmp_path)
    address = pages.open("charts")

    document = pages.client.get(f"{address}page.html")
    found = re.search(r'<head><script type="importmap">(.*?)</script>', document.text)
    assert found, document.text
    assert json.loads(found[1])["imports"]["plot"] == "./@packages/plot/index.js"
    digest = base64.b64encode(hashlib.sha256(found[1].encode()).digest()).decode()
    policy = document.headers["content-security-policy"]
    assert f"'sha256-{digest}'" in policy and policy.count("'sha256-") == 1
    module = pages.client.get(f"{address}@packages/plot/index.js")
    assert module.text == "export const plot = 42;"
    assert module.headers["content-type"].startswith("text/javascript")
    assert "sha256-" not in module.headers["content-security-policy"]
    for outside in ("@packages/%2e%2e/environment.json", "@packages/plot/../../imports.json"):
        assert pages.client.get(address + outside).status_code == 404

    other = pages.open("plain")
    assert "importmap" not in pages.client.get(f"{other}page.html").text
    assert pages.client.get(f"{other}@packages/plot/index.js").status_code == 404


def test_a_package_without_its_lock_is_not_looked_up_but_refused(
    npm: Registry, tmp_path: Path
) -> None:
    pages = _Pages(tmp_path)
    pages.trust(tmp_path)
    refused = pages.ask("charts")
    assert refused.status_code == 502
    assert refused.json()["error"]["error"] == "view_packages_failed"
    assert "npm-lock.json" in refused.json()["error"]["message"]
    assert npm.authorized == [] and npm.asked == []
