"""A trusted notebook plugin follows the shared ACP lifecycle, without a coding engine."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from conftest import Clio, tool_parts, wait_for

pytestmark = pytest.mark.e2e


def _install_notebook(clio: Clio, root: Path) -> str:
    namespace = root / "ai.iowarp.clio"
    (namespace / "peers").mkdir(parents=True)
    (namespace / "plugin.py").write_text(
        'from clio import Plugin\nplugin = Plugin("notebook")\n', encoding="utf-8"
    )
    script = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "acp_notebook.py"
    (namespace / "peers" / "notebook.py").write_text(
        "from clio import AcpExternalAgent\n"
        "class Notebook(AcpExternalAgent):\n"
        "    id = 'notebook'\n"
        f"    command = {sys.executable!r}\n"
        f"    args = ('-I', '-B', {str(script)!r})\n",
        encoding="utf-8",
    )
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "notebook",
                "version": "1.0.0",
                "description": "Notebook publisher",
            }
        ),
        encoding="utf-8",
    )
    market = clio.post("/v1/plugins/marketplaces", {"source": str(root)})["marketplace"]
    assert not any(row["id"] == "notebook" for row in clio.get("/v1/external-agents")["agents"])
    trusted = clio.post(f"/v1/plugins/marketplaces/{market}/trust")
    assert "notebook" in trusted["plugins"], trusted["diagnostics"]
    return market


# The second server must actually reload the first server's remote session.
@pytest.mark.timeout(900)
def test_notebook_peer(own_clio: Callable[..., Clio], tmp_path: Path) -> None:
    clio = own_clio()
    clio.start()
    market = _install_notebook(clio, tmp_path / "notebook")
    assert clio.get("/v1/external-agents/notebook/availability")["available"]
    created = clio.post("/v1/external-agents/notebook/sessions", {"workspace_id": "ws_default"})
    sid = created["session"]["id"]
    remote = created["external_agent"]["remote_session_id"]
    route = f"/v1/sessions/{sid}/external-agent"
    assert created["settings"]["settings"][0]["current_value"] is False
    updated = clio.post(route + "/settings", {"config_id": "compact", "value": True})
    assert updated["settings"][0]["current_value"] is True
    with clio.client() as client:
        client.messages.post(sid, "Publish notes")
        (question,) = wait_for(
            lambda: client.permissions.list(session_id=sid, status="pending").permissions,
            60,
            "the notebook's request for permission",
        )
        assert question.tool_call.tool_name == "external_execute"
        assert question.tool_call.input["title"] == "publication_access"
        (card,) = clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
        assert card["title"] == "Publish notes"
        client.permissions.respond(question.id, "deny")
        wait_for(
            lambda: (
                any(f"Not published: {remote}" in m.text() for m in client.messages.list(sid))
                and client.sessions.get(sid).status == "idle"
            ),
            60,
            "the peer to acknowledge the rejection",
        )
        parts = tool_parts(client.messages.list(sid), "publish_notes")
        (call,) = [part for part in parts if part.type == "tool_call"]
        assert call.call_id == "print" and call.tool_title == card["title"]
    clio.stop()
    clio.start()
    with clio.client() as client:
        client.messages.post(sid, "Wait")
        marker = clio.workspace / "waiting"
        wait_for(lambda: marker.exists() and marker.stat().st_size, 60, "the reloaded peer")
        assert marker.read_text(encoding="utf-8") == remote
        assert clio.post(route + "/cancel")["cancelled"]
        wait_for(
            lambda: any(m.stop_reason == "cancelled" for m in client.messages.list(sid)),
            60,
            "a cancelled turn",
        )
        client.messages.post(sid, "Refuse")
        wait_for(
            lambda: any(
                m.error_info and m.error_info.error == "agent_refusal"
                for m in client.messages.list(sid)
            ),
            60,
            "a peer failure instead of a successful reply",
        )
    response = httpx.delete(
        f"{clio.url}/v1/plugins/marketplaces/{market}",
        headers={"Authorization": f"Bearer {clio.token}"},
        timeout=30,
    )
    assert response.is_success, response.text
    assert not any(row["id"] == "notebook" for row in clio.get("/v1/external-agents")["agents"])
    with pytest.raises(httpx.HTTPStatusError) as missing:
        clio.get(route + "/settings")
    assert missing.value.response.status_code == 404
