"""Single-chokepoint ``memory.changed`` lifecycle events and SSE stream routing."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.arc import memory_document as md
from clio_agent.gact import context
from clio_agent.gact.app import build_app
from clio_agent.gact.memory import tools as memory_tools
from clio_agent.gact.memory.events import MEMORY_CHANGED_EVENT, MemoryChange
from clio_agent.gact.memory.proposals import Evidence, ProposalStore
from clio_agent.gact.memory.scope import record_name
from clio_agent.gact.memory.service import Author, MemoryService
from clio_agent.gact.memory.store import open_memory_store
from clio_agent.gact.protocol.v3.event import event_to_v3


def _doc(slug: str, category: str, *facts: str, description: str = "") -> md.MemoryDocument:
    return md.MemoryDocument(
        name=slug,
        description=description or f"About {slug.replace('-', ' ')}",
        category=category,  # type: ignore[arg-type]
        updated="2026-10-23T00:00:00Z",
        facts=tuple(
            md.Fact(id=f"f{i:04d}x", text=text, source="user", session="sess_a", at="2026-10-23")
            for i, text in enumerate(facts)
        ),
    )


@pytest.fixture()
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as started:
        yield started


@pytest.fixture()
def routing(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def route_fact(**kwargs: Any) -> tuple[str, str]:
        calls.append(kwargs)
        existing = [name for name, _ in kwargs["documents"]]
        slug = kwargs["subject"].lower().replace(" ", "-")
        return (slug, "") if slug in existing else (slug, f"About {kwargs['subject']}")

    def held_fact(*, fact: str, facts: list[tuple[str, str]]) -> str:
        calls.append({"held": fact, "facts": facts})
        return next((fid for fid, text in facts if text.casefold() == fact.casefold()), "")

    monkeypatch.setattr("clio_agent.gact.memory.routing.route_fact", route_fact)
    monkeypatch.setattr("clio_agent.gact.memory.routing.held_fact", held_fact)
    return calls


def test_store_chokepoint_emits_every_lifecycle_action_without_bookkeeping_noise() -> None:
    changes: list[MemoryChange] = []
    service = MemoryService(open_memory_store(), on_change=changes.append)
    proposals = ProposalStore(service)

    service.ensure_singleton("user", "profile")
    service.forget("user", ("f99999",), author=Author("user_edit", "seed"))
    assert changes == []

    ares = record_name("user", "environments", "ares-cluster")
    service.write(
        ares,
        _doc("ares-cluster", "environments", "Ares queue is standard"),
        expected_sha=None,
        author=Author("tool_call", "t1:create_memory", session="sess_a"),
    )
    assert len(changes) == 1
    assert changes[-1].action == "created"
    assert changes[-1].origin == "tool_call"
    assert changes[-1].session_id == "sess_a"
    assert changes[-1].name == "user/environments/ares-cluster"
    assert changes[-1].fact_id == "f0000x"

    refined = proposals.propose(
        target=str(ares),
        change="supersede",
        facts=["Ares queue is debug-scaling"],
        replaces=["f0000x"],
        merge_from=[],
        description="",
        evidence=[Evidence("c1", "sess_a", ("m1",), "user", "Ares queue is debug-scaling")],
        rationale="Updated queue.",
        origin="session:sess_a",
        handle="task_1",
        auto_accept="user_stated",
    )
    assert refined.status == "accepted"
    assert len(changes) == 2
    assert changes[-1].action == "refined"
    assert changes[-1].origin == "curator"
    assert changes[-1].session_id == "sess_a"
    assert changes[-1].proposal_id == refined.id
    assert changes[-1].fact_text == "Ares queue is debug-scaling"

    other = record_name("user", "environments", "ares-login")
    service.write(
        other,
        _doc("ares-login", "environments", "Login node is ares-login-01"),
        expected_sha=None,
        author=Author("post_turn", "pt_1", session="sess_b"),
    )
    assert changes[-1].action == "created"
    assert changes[-1].origin == "post_turn"
    assert changes[-1].session_id == "sess_b"

    merged = proposals.propose(
        target=str(ares),
        change="merge",
        facts=[],
        replaces=[],
        merge_from=[str(other)],
        description="",
        evidence=[Evidence("c2", "sess_b", ("m2",), "user", "Same cluster")],
        rationale="Combine Ares docs.",
        origin="session:sess_b",
        handle="task_2",
        auto_accept="all",
    )
    assert merged.status == "accepted"
    assert len(changes) == 4
    assert changes[-1].action == "merged"
    assert changes[-1].origin == "curator"
    assert changes[-1].name == str(ares)

    pending = proposals.propose(
        target=str(ares),
        change="add",
        facts=["Scratch purges after 14 days"],
        replaces=[],
        merge_from=[],
        description="",
        evidence=[Evidence("c3", "sess_b", ("m3",), "tool", "14d purge")],
        rationale="Tool output.",
        origin="session:sess_b",
        handle="task_3",
        auto_accept="user_stated",
    )
    assert pending.status == "pending"
    assert changes[-1].action == "proposed"
    assert changes[-1].origin == "curator"
    assert changes[-1].proposal_id == pending.id
    assert changes[-1].session_id == "sess_b"

    current = service.require(ares)
    live = current.document.live_facts
    assert len(live) == 2
    after_one, _ = service.forget_fact(
        current,
        live[0].id,
        expected_sha=current.sha,
        author=Author("tool_call", "t2:forget", session="sess_b"),
    )
    assert after_one is not None
    assert changes[-1].action == "forgotten"
    assert changes[-1].document_removed is False
    assert changes[-1].fact_id == live[0].id

    after_last, _ = service.forget_fact(
        after_one,
        live[1].id,
        expected_sha=after_one.sha,
        author=Author("tool_call", "t3:forget", session="sess_b"),
    )
    assert after_last is None
    assert changes[-1].action == "forgotten"
    assert changes[-1].document_removed is True
    assert changes[-1].fact_id == live[1].id

    service.restore(
        ares, 2, author=Author("user_edit", "memory_page:restore", session="memory_page")
    )
    assert changes[-1].origin == "restore"
    assert changes[-1].session_id == ""
    assert len({change.event_id for change in changes}) == len(changes)


def test_session_vs_global_sse_routing_and_v3_envelope(
    client: TestClient, routing: list[dict[str, Any]]
) -> None:
    del routing
    app: Any = client.app
    session = app.state.sessions.create(workspace_id="ws_global", title="chat")
    tokens = [context.set_app(app), context.set_session_id(session.id)]
    try:
        created = memory_tools.create_memory(
            "Polaris queue", "Polaris debug queue allows 2 nodes", "environments"
        )
    finally:
        for token in reversed(tokens):
            context.reset(token)

    doc_name = created["memory"]["name"]
    fact_id = created["fact"]["id"]

    session_events = [
        ev
        for ev in app.state.bus.session_events_since(session.id, cursor=1)
        if ev.type == MEMORY_CHANGED_EVENT
    ]
    assert len(session_events) == 1
    v3_session = event_to_v3(session_events[0], session=session)
    assert v3_session["protocol_version"] == "0.3"
    assert v3_session["type"] == "memory.changed"
    assert v3_session["scope"]["session_id"] == session.id
    assert v3_session["entity_id"] == v3_session["payload"]["event_id"]
    assert v3_session["payload"]["action"] == "created"
    assert v3_session["payload"]["origin"] == "tool_call"
    assert v3_session["payload"]["name"] == doc_name

    before_global = app.state.bus.latest_event_id("__global__")
    doc_resp = client.get(f"/v1/memory/documents/{doc_name}")
    assert doc_resp.status_code == 200
    sha = doc_resp.json()["sha"]

    edit_resp = client.post(
        f"/v1/memory/documents/{doc_name}/facts/{fact_id}",
        json={"text": "Polaris debug queue allows 4 nodes", "expected_sha": sha},
    )
    assert edit_resp.status_code == 200

    snap = client.get("/v1/events", params={"cursor": before_global})
    assert snap.status_code == 200
    global_events = [ev for ev in snap.json()["events"] if ev["type"] == MEMORY_CHANGED_EVENT]
    assert len(global_events) == 1
    payload = global_events[0]["payload"]
    assert payload["action"] == "updated"
    assert payload["origin"] == "user_edit"
    assert payload["name"] == doc_name
    assert payload["fact_id"] == fact_id
    assert payload["fact_text"] == "Polaris debug queue allows 4 nodes"

    # Non-session writes stay on /v1/events and must not fan out to session feeds.
    session_events_after = [
        ev
        for ev in app.state.bus.session_events_since(session.id, cursor=1)
        if ev.type == MEMORY_CHANGED_EVENT
    ]
    assert len(session_events_after) == 1
    assert session_events_after[0].payload["origin"] == "tool_call"
