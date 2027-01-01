"""A person's request on a conversation another writer holds: it waits, and nothing is lost.

After a restart, recovery holds a conversation's stored transcript while it re-reads it.
A route that reads or changes the conversation in that moment must neither be refused
(503 ``transcript_not_ready``) nor overwrite what recovery adds.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app
from clio_agent.gact.conversation_recovery import write_transcript
from clio_agent.gact.message_submission import open_assignment
from clio_agent.gact.native_work import now
from clio_agent.gact.part_atoms import MESSAGE_PART_SCOPE
from clio_agent.gact.restart_interruptions import mark_restart_interrupted
from clio_agent.gact.session_store import append_confirmed_message
from clio_agent.gact.types import Message


def _message(sid: str, mid: str, role: str, minute: int) -> Message:
    at = f"2026-07-01T11:{minute:02d}:00Z"
    return Message.model_validate(
        {
            "id": mid,
            "session_id": sid,
            "turn_id": mid,
            "role": role,
            "created_at": at,
            "updated_at": at,
            "parts": [{"id": f"{mid}_t", "type": "text", "text": mid}],
        }
    )


@contextmanager
def _held_by_another_writer(app: Any, sid: str) -> Iterator[None]:
    """Hold the conversation's stored transcript from another thread, its ledger cold."""
    app.state.messages.discard(sid)
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with app.state.arc._segments._lock_for(sid, MESSAGE_PART_SCOPE):
            holding.set()
            release.wait(30)

    writer = threading.Thread(target=hold)
    writer.start()
    assert holding.wait(10)
    try:
        yield
    finally:
        release.set()
        writer.join()


def test_a_request_waits_for_the_writer_and_keeps_what_recovery_adds(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client, ThreadPoolExecutor(2) as requests:
        sid = client.post("/v1/sessions", json={"title": "Restarted"}).json()["id"]
        app.state.messages[sid] = []
        for minute, (mid, role) in enumerate(
            [("u1", "user"), ("a1", "assistant"), ("u2", "user"), ("a2", "assistant")]
        ):
            append_confirmed_message(app, sid, _message(sid, mid, role, minute))

        with _held_by_another_writer(app, sid):
            read = requests.submit(client.get, f"/v1/sessions/{sid}/messages/a1")
            time.sleep(0.5)
            assert not read.done(), read.result().text
        assert read.result(30).json()["id"] == "a1"

        # Undo has reserved the conversation and waits to read it; recovery then adds a row.
        with _held_by_another_writer(app, sid):
            undo = requests.submit(client.post, f"/v1/sessions/{sid}/undo", json={"count": 1})
            time.sleep(0.5)
            assert not undo.done(), undo.result().text
            recovery = client.portal.start_task_soon(
                write_transcript,
                app.state.conversations,
                sid,
                lambda: append_confirmed_message(app, sid, _message(sid, "note", "system", 9)),
            )
            time.sleep(0.2)
        assert undo.result(30).json()["deleted_message_ids"] == ["a2"]
        recovery.result(30)
        app.state.messages.discard(sid)
        assert [row.id for row in app.state.messages[sid]] == ["u1", "a1", "u2", "note"]


@pytest.mark.parametrize(
    ("left", "reply", "status"),
    [
        ("stopping", "cancelled", "cancelled"),
        ("stopping", "", "error"),
        ("running", "end_turn", "idle"),
        ("running", "cancelled", "cancelled"),
        ("running", "", "error"),
        ("waiting_user", "", "error"),
    ],
)
def test_what_the_service_did_not_live_to_record_is_settled_as_it_starts(
    tmp_path: Path, left: str, reply: str, status: str
) -> None:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        sid = client.post("/v1/sessions", json={"title": "Left"}).json()["id"]
        app.state.messages[sid] = []
        append_confirmed_message(app, sid, _message(sid, "u1", "user", 0))
        _begin_turn(app, sid)
        if reply:
            row = _message(sid, "a1", "assistant", 1)
            row.stop_reason, row.updated_at = reply, datetime.now(UTC).isoformat()
            append_confirmed_message(app, sid, row)
        app.state.sessions.update(sid, status=left)

        mark_restart_interrupted(app)  # what the next start does with what it finds

        def listed() -> str:
            rows = client.get("/v1/sessions").json()["sessions"]
            return next(row["status"] for row in rows if row["id"] == sid)

        before = listed()
        opened = client.get(f"/v1/sessions/{sid}/messages").json()["messages"]
        assert (before, listed()) == (status, status), "opening it changed what the list says"
        if status == "error":
            app.state.restart_interruptions.settle(sid)
            opened = client.get(f"/v1/sessions/{sid}/messages").json()["messages"]
            reasons = [row["error_info"]["error"] for row in opened if row.get("error_info")]
            assert reasons == ["server_restart_interrupted"] and listed() == status


def test_the_reply_before_a_turn_that_was_cut_does_not_speak_for_it(tmp_path: Path) -> None:
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        sid = client.post("/v1/sessions", json={"title": "Woken"}).json()["id"]
        app.state.messages[sid] = []
        append_confirmed_message(app, sid, _message(sid, "u1", "user", 0))
        row = _message(sid, "a1", "assistant", 1)
        row.stop_reason = "end_turn"
        append_confirmed_message(app, sid, row)
        # A finished task woke the next turn: nothing of it is in the transcript yet.
        _begin_turn(app, sid)
        app.state.sessions.update(sid, status="running")

        mark_restart_interrupted(app)
        assert client.get(f"/v1/sessions/{sid}").json()["status"] == "error"


def _begin_turn(app: Any, sid: str) -> None:
    """Record that a turn of the conversation began now, as its admission does."""

    with app.state.task_history.serialized():
        opened = open_assignment(app.state.conversations, sid, "u1", "u1")
    app.state.task_history.record_snapshot(
        opened.model_copy(update={"activity": "busy", "updated_at": now()}),
        observation_id="begin:" + sid,
    )
