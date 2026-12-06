"""``GET /v1/providers/lm`` while the start is still building the configured agent.

A script's client registers once the task runtime is up and then reads the provider. If
the agent is still being built, the provider is ``configuring`` (the client waits),
never ``idle`` and unconfigured (the client would report no provider at all).
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app


def test_a_configured_agent_still_building_reads_as_configuring(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        app.state.agent, app.state.agent_init_error = None, None
        app.state.want_agent = True
        building = client.get("/v1/providers/lm").json()
        assert building["state"] == "configuring" and building["configured"] is False

        app.state.want_agent = False
        nothing = client.get("/v1/providers/lm").json()
        assert nothing["state"] == "idle" and nothing["configured"] is False
