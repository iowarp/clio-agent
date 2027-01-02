"""Session lifecycle round-trip through the SDK (SPEC §6.2)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest

from clio_agent.arc.task_types import CoreReference
from clio_agent.client import ClioClient, NotFoundError, Session, UserQuestion


def test_session_lifecycle_round_trip(client: ClioClient) -> None:
    created = client.sessions.create(title="sdk lifecycle", mode="plan", approval_mode="auto-edits")

    assert isinstance(created, Session)
    assert created.id.startswith("sess_")
    assert created.workspace_id == "ws_default"
    assert created.title == "sdk lifecycle"
    assert created.mode == "plan"
    assert created.metadata.get("unattended") is None
    assert created.status == "idle"

    fetched = client.sessions.get(created.id)
    assert fetched.id == created.id
    assert fetched.title == "sdk lifecycle"

    listed = client.sessions.list()
    assert created.id in [s.id for s in listed]

    # PATCH: partial update; metadata merges shallowly server-side.
    patched = client.sessions.update(created.id, title="renamed", metadata={"pinned": True})
    assert patched.title == "renamed"
    assert patched.metadata.get("pinned") is True
    patched_again = client.sessions.update(created.id, metadata={"other": 1})
    assert patched_again.metadata.get("pinned") is True, "metadata must merge, not replace"
    assert patched_again.metadata.get("other") == 1

    # Archive: hidden from the active list, visible via archived=True.
    archived = client.sessions.update(created.id, archived=True)
    assert archived.archived is True
    assert created.id not in [s.id for s in client.sessions.list()]
    assert created.id in [s.id for s in client.sessions.list(archived=True)]

    client.sessions.delete(created.id)
    with pytest.raises(NotFoundError):
        client.sessions.get(created.id)


def test_session_fork_preserves_parent_configuration(client: ClioClient) -> None:
    parent = client.sessions.create(title="parent", mode="plan", edit_mode="whole")

    fork = client.sessions.fork(parent.id, title="the fork")

    assert fork.id != parent.id
    assert fork.parent_session_id == parent.id
    assert fork.title == "the fork"
    # An independent branch continues with the source conversation's settings.
    assert fork.mode == parent.mode == "plan"
    assert fork.edit_mode == parent.edit_mode == "whole"
    assert fork.metadata["session_kind"] == "branch"

    # Both remain listed and independently fetchable.
    ids = [s.id for s in client.sessions.list()]
    assert parent.id in ids and fork.id in ids


def test_fork_unknown_session_raises_not_found(client: ClioClient) -> None:
    with pytest.raises(NotFoundError):
        client.sessions.fork("sess_missing")


def test_questions_and_answer_round_trip(client: ClioClient) -> None:
    """The ask-user question surface round-trips through the SDK: a seeded
    pending question is listed, answered, and then no longer pending."""

    sess = client.sessions.create(title="ask-user round trip")
    # Seed a pending question the way the orchestrator would (no
    # resume_on_answer, so answering just settles the session — no agent
    # needed for this SDK-level check).
    created = client._request(
        "POST",
        f"/v1/sessions/{sess.id}/questions",
        json={"prompt": "Which dataset should I analyze?", "kind": "freeform"},
    )
    assert created.status_code == 201

    pending = client.sessions.questions(sess.id, status="pending")
    assert len(pending) == 1
    assert isinstance(pending[0], UserQuestion)
    assert pending[0].prompt == "Which dataset should I analyze?"
    assert pending[0].status == "pending"

    answered = client.sessions.answer_question(sess.id, pending[0].id, answer="the HDF5 one")
    assert isinstance(answered, UserQuestion)
    assert answered.status == "answered"
    assert answered.answer == "the HDF5 one"

    assert client.sessions.questions(sess.id, status="pending") == []


def test_answer_question_with_option_selection(client: ClioClient) -> None:
    """``option_id`` is sent as a selected option and validated server-side."""

    sess = client.sessions.create(title="choice question")
    created = client._request(
        "POST",
        f"/v1/sessions/{sess.id}/questions",
        json={
            "prompt": "Pick a compressor",
            "kind": "choice",
            "options": [
                {"label": "GZIP", "value": "gzip"},
                {"label": "LZF", "value": "lzf"},
            ],
        },
    )
    assert created.status_code == 201
    qid = created.json()["id"]

    answered = client.sessions.answer_question(sess.id, qid, option_id="lzf")
    assert answered.status == "answered"
    assert "lzf" in answered.selected_options


def test_answer_records_whether_the_recommended_option_was_accepted(client: ClioClient) -> None:
    """The asker reads whose choice an answer was: taking the recommended option is
    approval of the asker's choice, not the person's own proposal."""

    sess = client.sessions.create(title="recommended choice")
    created = client._request(
        "POST",
        f"/v1/sessions/{sess.id}/questions",
        json={
            "prompt": "Pick a compressor",
            "kind": "choice",
            "options": [
                {"label": "GZIP", "value": "gzip", "recommended": True},
                {"label": "LZF", "value": "lzf"},
            ],
        },
    )
    assert created.status_code == 201
    qid = created.json()["id"]

    client.sessions.answer_question(sess.id, qid, option_id="gzip")
    reply = client._request("GET", f"/v1/sessions/{sess.id}/tasks/{qid}/result").json()["result"]
    assert reply["selected_options"] == ["gzip"]
    assert reply["accepted_recommendation"] is True


@pytest.mark.parametrize("collect", ["wait", "result"])
def test_slow_task_content_does_not_block_another_session(
    app: Any, client: ClioClient, monkeypatch: pytest.MonkeyPatch, collect: str
) -> None:
    """Other sessions can read and collect their answers while a result is still loading."""

    def answered(text: str) -> tuple[str, str]:
        sid = client.sessions.create(title=text).id
        question = client._request(
            "POST", f"/v1/sessions/{sid}/questions", json={"prompt": "Which site?"}
        ).json()
        client.sessions.answer_question(sid, question["id"], answer=text)
        # The answer starts a turn, which reads it too: only what the person asks is held.
        turn = app.state.task_history.latest_assignment(sid).handle
        assert client.tasks.wait(sid, turn).outcomes
        return sid, question["id"]

    slow, other = answered("Oslo"), answered("Bergen")
    held = CoreReference.model_validate(client.tasks.result(*slow)["result_reference"])
    started, release = Event(), Event()
    history = app.state.task_history
    read = history.read_content

    def delayed(reference: CoreReference) -> Any:
        if reference == held:
            started.set()
            release.wait()
        return read(reference)

    monkeypatch.setattr(history, "read_content", delayed)

    def collect_answer() -> str:
        if collect == "wait":
            return client.tasks.wait(*slow).outcomes[0].result["answer"]
        return client.tasks.result(*slow)["result"]["answer"]

    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(collect_answer)
        pending.add_done_callback(lambda _: started.set())  # an error ends the wait too
        try:
            started.wait()
            assert not pending.done(), pending.exception()
            assert client.tasks.result(*other)["result"]["answer"] == "Bergen"
            assert client.tasks.wait(*other).outcomes[0].result["answer"] == "Bergen"
            assert not pending.done()
        finally:
            release.set()
        assert pending.result() == "Oslo"
