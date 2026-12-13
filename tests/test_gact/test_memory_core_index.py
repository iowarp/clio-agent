"""System-prompt Core + newest-first Index, direct create_memory, pin API, and subagents."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.arc import memory_document as md
from clio_agent.gact import app as app_module
from clio_agent.gact import context
from clio_agent.gact.agents.deferred_tools import never_defer
from clio_agent.gact.app import build_app
from clio_agent.gact.memory import tools as memory_tools
from clio_agent.gact.memory.runtime import memory_service
from clio_agent.gact.memory.scope import record_name
from clio_agent.gact.memory.service import Author
from clio_agent.gact.memory.snapshot import (
    CORE_HEADING,
    MARKER,
    session_snapshot,
    system_prompt_memory,
)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    async def parked_scheduler(_app: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(app_module, "_scheduler_tick", parked_scheduler)
    monkeypatch.setattr("clio_agent.gact.memory.routing.held_fact", lambda *, fact, facts, **_: "")
    monkeypatch.setattr(
        "clio_agent.gact.memory.routing.route_fact",
        lambda *, subject, **_: (
            md.check_slug("-".join(subject.lower().split()) or "notes"),
            f"About {subject}",
        ),
    )
    with TestClient(build_app(sessions_path=tmp_path / "sessions.json")) as started:
        yield started


def test_create_memory_is_listed_directly_not_deferred(client: TestClient) -> None:
    from clio_agent.gact.agents.resolution import plugin_service

    names, _prefixes = never_defer()
    assert "create_memory" in names
    memory_plugin = plugin_service(client.app).registry.get("memory")
    assert memory_plugin is not None
    by_name = {tool.name: tool for tool in memory_plugin.tools}
    assert by_name["create_memory"].defer is False
    assert by_name["memory_search"].defer is False


def test_pin_and_unpin_move_documents_between_core_and_index_and_emit_event(
    client: TestClient,
) -> None:
    app = client.app
    events: list[tuple[str, dict[str, Any]]] = []
    unsubscribe = app.state.events.subscribe_global(
        lambda evt, data: events.append((evt, data)) if evt == "memory.changed" else None
    )
    try:
        created = client.post(
            "/v1/memory/documents",
            json={
                "scope": "user",
                "category": "environments",
                "slug": "ares-cluster",
                "description": "Ares login and partition rules",
                "facts": ["Use compute_zen4 for multi-node MPI runs"],
            },
        )
        assert created.status_code == 200, created.text
        initial = created.json()
        assert initial["tier"] == "index"
        assert initial["default_tier"] == "index"
        assert initial["pinned"] is None

        pinned = client.patch(
            "/v1/memory/documents/user/environments/ares-cluster",
            json={"pinned": True, "expected_sha": initial["sha"]},
        )
        assert pinned.status_code == 200, pinned.text
        promoted = pinned.json()
        assert promoted["pinned"] is True
        assert promoted["tier"] == "core"
        assert promoted["prompt_state"] == "core"

        session = app.state.sessions.create(workspace_id="ws_global", title="Check core")
        snap = session_snapshot(app, session)
        assert snap is not None
        assert CORE_HEADING in snap["text"]
        assert "Use compute_zen4 for multi-node MPI runs" in snap["text"]
        assert "user/environments/ares-cluster" in snap["core"]

        unpinned = client.patch(
            "/v1/memory/documents/user/environments/ares-cluster",
            json={"pinned": False, "expected_sha": promoted["sha"]},
        )
        assert unpinned.status_code == 200, unpinned.text
        demoted = unpinned.json()
        assert demoted["pinned"] is False
        assert demoted["tier"] == "index"
        assert demoted["prompt_state"] == "indexed"
        listing = client.get("/v1/memory/documents").json()
        assert listing["prompt_budget"]["placement"] == "system_prompt"
    finally:
        unsubscribe()

    actions = [payload["action"] for _evt, payload in events]
    assert "created" in actions and actions.count("updated") >= 2


def test_subagent_inherits_parent_core_and_index_system_prompt_block(
    client: TestClient,
) -> None:
    from clio_agent.gact.types import Message, Part

    app = client.app
    writer = app.state.sessions.create(workspace_id="ws_global", title="Writer")
    app.state.messages[writer.id] = [
        Message(
            id="msg_user_w1",
            session_id=writer.id,
            role="user",
            created_at="2026-12-12T00:00:00Z",
            updated_at="2026-12-12T00:00:00Z",
            parts=[Part(type="text", text="Always report throughput in GiB/s")],
        )
    ]
    tokens = [context.set_app(app), context.set_session_id(writer.id)]
    try:
        saved = memory_tools.create_memory(
            "prefs", "Always report throughput in GiB/s", "preferences"
        )
        assert saved["fact"]["message"] == "msg_user_w1"
        memory_tools.create_memory("jarvis", "Stage JARVIS installs on D:", "environments")
    finally:
        for tok in reversed(tokens):
            context.reset(tok)

    parent = app.state.sessions.create(workspace_id="ws_global", title="Parent")
    child = app.state.sessions.create(
        workspace_id="ws_global",
        title="Subagent",
        parent_session_id=parent.id,
        agent={"id": "explore"},
        metadata={"session_type": "agent_task"},
    )
    child_tokens = [
        context.set_app(app),
        context.set_session_id(child.id),
        context.set_turn_id("turn_sub_1"),
    ]
    try:
        block = system_prompt_memory(app.state.sessions.get(child.id))
    finally:
        for tok in reversed(child_tokens):
            context.reset(tok)

    assert block.startswith(MARKER)
    assert "Always report throughput in GiB/s" in block
    assert "user/environments/jarvis (environments): About jarvis" in block
    assert (
        app.state.sessions.get(child.id).metadata["memory_snapshot"]
        == (app.state.sessions.get(parent.id).metadata["memory_snapshot"])
    )


def test_over_100_memories_keeps_newest_in_index_and_expands_on_search(
    client: TestClient,
) -> None:
    app = client.app
    service = memory_service(app)
    for i in range(115):
        slug = f"run-{i:03d}"
        day = (i % 28) + 1
        hour = (i // 28) % 24
        stamp = f"2026-11-{day:02d}T{hour:02d}:{i % 60:02d}:00Z"
        # Monotonic timestamp order: 000 oldest -> 114 newest.
        stamp = f"2026-11-{(i // 10) + 1:02d}T{(i % 10):02d}:00:00Z"
        doc = md.MemoryDocument(
            name=slug,
            description=f"Benchmark note {i:03d} on cluster queue throughput",
            category="topics",
            updated=stamp,
            facts=(
                md.Fact(
                    id=f"f{i:04d}a",
                    text=f"Run {i:03d} achieved {100 + i} GiB/s aggregate I/O",
                    source="user",
                    session="sess_seed",
                    at="2026-11-01",
                ),
            ),
        )
        service.write(
            record_name("user", "topics", slug),
            doc,
            expected_sha=None,
            author=Author("user_edit", "seed"),
        )

    session = app.state.sessions.create(workspace_id="ws_global", title="Scale check")
    snap = session_snapshot(app, session)
    assert snap is not None
    # No 100-entry hard ceiling, and newest documents (114, 113, ...) are at the top!
    assert snap["indexed"][0] == "user/topics/run-114"
    assert "user/topics/run-114" in snap["text"]
    assert "user/topics/run-113" in snap["text"]

    tokens = [context.set_app(app), context.set_session_id(session.id)]
    try:
        found = memory_tools.memory_search("Run 000 achieved 100 GiB/s")
    finally:
        for tok in reversed(tokens):
            context.reset(tok)
    hit = next(row for row in found["hits"] if row["name"] == "user/topics/run-000")
    assert hit["live_facts"][0]["text"] == "Run 000 achieved 100 GiB/s aggregate I/O"
