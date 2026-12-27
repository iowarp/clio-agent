"""A trusted notebook plugin follows the shared ACP lifecycle, without a coding engine."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from conftest import Clio, assert_peer_idle_order, tool_parts, wait_for

from clio import AcpExternalAgent, Attended, Deny
from clio.deploy import Remote, shared_client
from clio_agent.client import MessagePartDelta

pytestmark = pytest.mark.e2e


def _install_notebook(clio: Clio, root: Path, *, mcp_bridge: bool = False) -> str:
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
        f"    mcp_bridge = {mcp_bridge!r}\n"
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


# A separate worker must initialize and use the bridge through its managed HTTP transport.
@pytest.mark.timeout(420)
def test_notebook_workspace_context(own_clio: Callable[..., Clio], tmp_path: Path) -> None:
    clio = own_clio()
    clio.start()
    _install_notebook(clio, tmp_path / "notebook", mcp_bridge=True)
    route = "/v1/external-agents/notebook"
    availability = clio.get(route + "/availability")["availability"]
    if not availability["available"]:
        assert availability["reason"] == "peer_services_isolated", availability
        with pytest.raises(httpx.HTTPStatusError) as refused:
            clio.post(route + "/sessions", {"workspace_id": "ws_default"})
        assert "peer_services_isolated" in refused.value.response.text
        pytest.skip("The active fence isolates the peer from the loopback HTTP bridge")
    sid = clio.post(route + "/sessions", {"workspace_id": "ws_default"})["session"]["id"]
    with clio.client() as client:
        client.messages.post(sid, "Read workspace")
        (answer,) = wait_for(
            lambda: [
                m for m in client.messages.list(sid) if m.role == "assistant" and m.stop_reason
            ],
            90,
            "the notebook's workspace context",
        )
        assert answer.text().strip() == f"ws_default: {sid}", answer.error_info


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

        def pending_cards() -> list[dict]:
            cards = clio.get(f"/v1/sessions/{sid}/interactions")["interactions"]
            return cards if len(cards) == 2 else []

        cards = wait_for(
            pending_cards,
            60,
            "both notebook requests for permission",
        )
        by_id = {card["source"]["invocation_id"]: card for card in cards}
        assert by_id.keys() == {"print", "copy"}
        for call_id, card in by_id.items():
            tool = card["payload"]["tool_call"]
            assert tool["tool_name"] == "external_execute"
            assert tool["input"]["title"] == "publication_access"
            assert tool["input"]["tool_call_id"] == call_id
            assert card["title"] == "Publish notes"

        def waiting_assignment() -> str:
            (task,) = client.tasks.query(sid, kind="Session", active=True)
            assert task.activity == "waiting_permission"
            sessions = clio.get("/v1/activity")["active_sessions"]
            assert [s["state"] for s in sessions if s["session_id"] == sid] == [
                "waiting_permission"
            ]
            return task.handle

        assignment = waiting_assignment()
        client.permissions.respond(by_id["copy"]["payload"]["permission_id"], "allow")
        assert waiting_assignment() == assignment
        client.permissions.respond(by_id["print"]["payload"]["permission_id"], "deny")
        wait_for(
            lambda: (
                any(f"Copy only: {remote}" in m.text() for m in client.messages.list(sid))
                and client.sessions.get(sid).status == "idle"
            ),
            60,
            "the peer to acknowledge the rejection",
        )
        parts = tool_parts(client.messages.list(sid), "publish_notes")
        calls = [part for part in parts if part.type == "tool_call"]
        assert sorted((call.call_id, call.status) for call in calls) == [
            ("copy", "completed"),
            ("print", "denied"),
        ]
        assert all(call.tool_title == by_id[call.call_id]["title"] for call in calls)
        assert not client.tasks.query(sid, kind="Session", active=True)
        assert_peer_idle_order(client, sid, assignment)
    clio.stop()
    clio.start()
    with clio.client() as client:
        client.messages.post(sid, "Wait")
        marker = clio.workspace / "waiting"
        wait_for(lambda: marker.exists() and marker.stat().st_size, 60, "the reloaded peer")
        assert marker.read_text(encoding="utf-8") == remote
        (watching,) = client.tasks.query(sid, kind="Session", active=True)
        assert watching.activity == "busy"
        assert all(
            task.activity != "waiting_permission"
            for task in client.tasks.query(sid, kind="Session")
        )
        assert clio.post(route + "/cancel")["cancelled"]
        wait_for(
            lambda: any(m.stop_reason == "cancelled" for m in client.messages.list(sid)),
            60,
            "a cancelled turn",
        )

        clio.post(route + "/settings", {"config_id": "compact", "value": True})
        client.messages.post(sid, "Publish notes")
        unanswered = wait_for(pending_cards, 60, "both unanswered notebook approvals")
        approval_ids = {card["payload"]["permission_id"] for card in unanswered}
        assert len(approval_ids) == 2
        assert clio.post(route + "/cancel")["cancelled"]

        def retired_approvals() -> bool:
            rows = clio.get(f"/v1/permissions?session_id={sid}&status=all")["permissions"]
            retired = {
                row["id"]
                for row in rows
                if row["status"] == "resolved"
                and row.get("grantor") == "system"
                and row.get("reason") == "permission_request_cancelled"
            }
            return approval_ids <= retired and not client.tasks.query(
                sid, kind="Session", active=True
            )

        wait_for(retired_approvals, 30, "peer cancellation to retire both approval waits")

        class Notebook(AcpExternalAgent):
            id = "notebook"

        def refuse(request: object) -> Deny:
            return Deny("Watching notes needs no interaction")

        target = Remote(clio.url, token=clio.token)
        notebook = Notebook(on=target, banner=False)
        try:
            with notebook.session(
                id=sid, attended=Attended(question=refuse, permission=refuse)
            ) as chat:
                stream = chat.stream("Wait", timeout=60)
                for event in stream:
                    if isinstance(event, MessagePartDelta) and event.text_append:
                        stream.cancel()
                        break
                result = stream.finish()
        finally:
            shared_client(target).close()
        assert result.status == "cancelled" and result.message_id
        assert result.error and result.error.details["reason"] == "cancel"
        stopped = client.messages.get(sid, result.message_id)
        assert stopped.stop_reason == "cancelled" and stopped.text() == "Watching notes"
        wait_for(
            lambda: client.sessions.get(sid).status not in {"running", "stopping"},
            60,
            "the cancelled peer to retire",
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
