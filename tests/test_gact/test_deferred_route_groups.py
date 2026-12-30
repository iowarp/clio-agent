"""A request mounts the route group it needs, not every group the server has.

A path that no group claims is answered after all of them are mounted: on a cold server
that is seconds of imports before the first answer.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from starlette.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.gact.lazy_routes_tier2 import ALL_TIER2_GROUPS, tier2_groups_for_path


def _paths(routes: Any) -> Iterator[str]:
    for route in routes:
        if (path := getattr(route, "path", None)) is not None:
            yield path
        elif (router := getattr(route, "original_router", None)) is not None:
            yield from _paths(router.routes)


def test_every_deferred_path_names_the_group_that_answers_it(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    deferred = app.state.deferred_routes
    deferred.mount_chat_core()
    seen = set(_paths(app.router.routes))
    unclaimed = []
    for group in ALL_TIER2_GROUPS:
        deferred.mount_group(group)
        now = set(_paths(app.router.routes))
        for path in sorted(now - seen):
            if group not in tier2_groups_for_path(re.sub(r"\{[^}]+\}", "x", path)):
                unclaimed.append(f"{path} belongs to {group} (lazy_routes_tier2.py)")
        seen = now
    assert unclaimed == []


def test_a_request_is_answered_without_the_groups_it_does_not_need(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        workspace = client.get("/v1/workspaces").json()["workspaces"][0]["id"]
        assert client.get("/v1/settings/runtime").status_code == 200
        assert client.get("/v1/policies").status_code == 200
        assert not app.state.deferred_routes.mounted
        # A store its own routes would have made, had they been asked first.
        draft = {"session_id": "none", "path": "a.txt"}
        answer = client.post(f"/v1/workspaces/{workspace}/sources/none/draft", json=draft)
        assert answer.status_code == 404
