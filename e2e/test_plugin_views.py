"""Journey: a plugin of three pages, from its folder to what the app loads.

The person installs and trusts a plugin that declares a tab, a page in the left bar and a
viewer for ``.cif`` files. The tab is there in the conversation that has the plugin, the
viewer is offered for the file and can be picked, and an opening serves the page itself.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from conftest import REPO, Clio

pytestmark = pytest.mark.e2e

CRYSTAL_LAB = REPO / "tests" / "fixtures" / "view_plugin" / "crystal-lab"


# Boots one real server (clio-core daemon included) before the first request.
@pytest.mark.timeout(600)
def test_a_plugins_pages_are_listed_opened_and_served(clio: Clio) -> None:
    market = clio.post("/v1/plugins/marketplaces", {"source": str(CRYSTAL_LAB)}, timeout=120.0)[
        "marketplace"
    ]
    clio.post(f"/v1/plugins/marketplaces/{market}/trust", {}, timeout=120.0)
    folder = clio.workspace / "salt"
    folder.mkdir()
    (folder / "salt.cif").write_text("data_NaCl\n")
    workspace = clio.post(
        "/v1/workspaces", {"name": "Salt", "root_path": str(folder), "metadata": {}}
    )["id"]
    session = clio.post("/v1/sessions", {"workspace_id": workspace})["id"]
    views = f"/v1/workspaces/{workspace}/views"

    def tabs() -> list[str]:
        rows = clio.get(f"/v1/sessions/{session}/plugin-tabs", timeout=120.0)["tabs"]
        return [row["id"] for row in rows if row.get("content") == "page"]

    def served(opening: dict[str, Any]) -> httpx.Response:
        """The page as the frame asks for it: by its address alone, with no token."""
        page = f"{clio.url}/v1/views/{opening['id']}/page/"
        frame = httpx.get(clio.url + opening["frame"], headers={"Origin": "null"})
        assert frame.status_code == 200 and page in frame.text, clio.explain()
        assert httpx.get(page + "lab.js", headers={"Origin": "null"}).status_code == 200
        return httpx.get(page + f"{opening['view'].split('/')[1]}.html")

    def opened(**request: Any) -> dict[str, Any]:
        engine = {"name": "chromium", "version": "158.0.8127.88"}
        return clio.post(f"{views}/openings", {"engine": engine, **request}, timeout=120.0)

    # The default agent's own plugins may have tabs: this journey is about the one it adds.
    before = tabs()
    assert "crystal-lab/structures" not in before
    reply = httpx.patch(
        f"{clio.url}/v1/sessions/{session}/agent",
        json={"add": ["crystal-lab"]},
        headers=clio._headers(),
        timeout=120.0,
    )
    assert reply.status_code == 200, reply.text
    assert [tab for tab in tabs() if tab not in before] == ["crystal-lab/structures"], (
        clio.explain()
    )
    pages = {row["id"]: row for row in clio.get("/v1/plugin-pages", timeout=120.0)["pages"]}
    assert pages["crystal-lab/page"]["title"] == "Library"

    # Not one of CLIO's own, so it waits under Open with until the person picks it.
    found = clio.get(f"{views}/viewers?path=salt.cif")
    assert (found["viewer"], found["open_with"]) == ("text", ["crystal-lab/crystal", "text"])
    picked = httpx.put(
        f"{clio.url}{views}/viewers/choice",
        json={"file_type": found["file_type"], "viewer": "crystal-lab/crystal"},
        headers=clio._headers(),
        timeout=30.0,
    )
    assert picked.status_code == 200, picked.text
    assert clio.get(f"{views}/viewers?path=salt.cif")["viewer"] == "crystal-lab/crystal"

    tab = opened(view="crystal-lab/structures", placement="tab", session_id=session)
    assert "<title>structures</title>" in served(tab).text
    file = {"kind": "workspace_file", "path": "salt.cif"}
    viewer = opened(view="crystal-lab/crystal", placement="viewer", file=file)
    assert viewer["file"]["name"] == "salt.cif"
    assert "<title>crystal</title>" in served(viewer).text
