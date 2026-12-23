"""What a script relies on to control a run: limits, stopping, steering, going back.

Every run ends on the server, so each test reads the outcome the way a script does: from
the result, and from the session the server keeps.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from clio import Conversation, Effort, Mode
from clio_agent.client import ClioClient, ClioOptions
from clio_agent.client.aio import AsyncClioClient
from clio_agent.client.control import Context
from clio_agent.client.errors import NothingRunning, RunFailed, RunInFlight
from clio_agent.client.results import RunResult
from clio_agent.client.run import BUSY_STATUSES
from tests._harness import emit_live_text, install_scripted_module
from tests.test_client.conftest import StreamingASGITransport, StubPrediction


class Turns:
    """A scripted turn: "wait" runs until it is stopped or released; the rest answers."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.kwargs: list[dict[str, Any]] = []
        self.running = threading.Event()
        self.release = threading.Event()

    def __call__(
        self, question: str, session_id: str, cancel_requested: Callable[[], bool], **kwargs: Any
    ) -> StubPrediction:
        self.asked.append(question)
        self.kwargs.append(kwargs)
        if question.startswith("wait"):
            self.running.set()
            emit_live_text("working on it")
            deadline = time.monotonic() + 60
            while not cancel_requested() and not self.release.is_set():
                assert time.monotonic() < deadline, "the turn was never stopped"
                time.sleep(0.02)
        return StubPrediction(answer=f"answer to: {question}")


@pytest.fixture
def turns(monkeypatch: pytest.MonkeyPatch) -> Iterator[Turns]:
    script = Turns()
    install_scripted_module(monkeypatch, script)
    yield script
    script.release.set()


def _idle(client: ClioClient, session_id: str) -> None:
    """Wait for the session's turn to have answered and let go of the session."""

    deadline = time.monotonic() + 30
    while (
        client.messages.list(session_id)[0].role != "assistant"
        or client.sessions.get(session_id).status in BUSY_STATUSES
    ):
        assert time.monotonic() < deadline, "the session never came to rest"
        time.sleep(0.05)


def test_a_timeout_ends_in_a_cancelled_result(client: ClioClient, turns: Turns) -> None:
    result = client.run("wait for ever", timeout=1.0)

    assert result.status == "cancelled"
    assert result.error is not None and result.error.code == result.error.error == "cancelled"
    assert result.error.details["reason"] == "timeout" and "timeout of 1 s" in result.error.message
    assert result.duration_s >= 1.0
    with pytest.raises(RunFailed) as failed:
        result.raise_for_status()
    assert failed.value.result is result


def test_cancelling_a_stream_ends_it_with_the_result(client: ClioClient, turns: Turns) -> None:
    session = client.session(title="stream")
    stream = session.stream("wait here")
    items = []
    for item in stream:
        items.append(item)
        if turns.running.is_set():
            stream.cancel()
    assert isinstance(items[-1], RunResult) and stream.result is items[-1]
    assert items[-1].status == "cancelled"
    assert not any(isinstance(item, RunResult) for item in items[:-1])

    follow_up = session.run("say hello")
    assert follow_up.status == "completed" and "say hello" in follow_up.text
    assert follow_up.raise_for_status() is follow_up
    assert follow_up.message_id == client.messages.list(session.id)[0].id


def test_a_second_run_does_not_replay_the_first_ones_events(
    client: ClioClient, turns: Turns
) -> None:
    session = client.session(title="twice")
    first = session.run("one")
    seen = [e for e in session.stream("two") if not isinstance(e, RunResult)]
    completed = [e.message_id for e in seen if e.type == "message.completed"]
    assert first.message_id not in completed and len(completed) == 1


def test_a_started_run_is_steered_waited_for_and_cancelled(
    client: ClioClient, turns: Turns
) -> None:
    session = client.session(title="started")
    with pytest.raises(NothingRunning):
        session.steer("too early")

    handle = session.start("wait for the benchmark")
    assert turns.running.wait(30)
    with pytest.raises(TimeoutError):
        handle.result(timeout=0.1)
    with pytest.raises(RunInFlight):
        session.run("something else")
    ack = session.steer("Skip the GPU cases.")
    assert ack.state == "pending_steer"
    turns.release.set()
    # This model never reads mid-turn, so the message gets a turn of its own, and the run
    # is over only once that one is.
    result = handle.result(timeout=60)
    assert result.status == "completed" and handle.done()
    assert "Skip the GPU cases." in turns.asked[-1] and "Skip the GPU cases." in result.text

    turns.release.clear()
    turns.running.clear()
    handle = session.start("wait again")
    assert turns.running.wait(30)
    handle.cancel()
    assert handle.result(timeout=60).status == "cancelled"


def test_leaving_a_session_cancels_its_run(client: ClioClient, turns: Turns) -> None:
    with client.session(title="left") as session:
        handle = session.start("wait for nobody")
        assert turns.running.wait(30)
    assert handle.result(timeout=30).status == "cancelled"


def test_ctrl_c_cancels_the_run_before_the_script_ends(
    client: ClioClient, turns: Turns, transport: StreamingASGITransport
) -> None:
    session_id = ""
    with pytest.raises(KeyboardInterrupt):
        with ClioClient(ClioOptions(url="http://testserver"), transport=_Shared(transport)) as own:
            session = own.session(title="interrupted")
            session_id = session.id
            for _event in session.stream("wait for ctrl-c"):
                if turns.running.is_set():
                    raise KeyboardInterrupt
    _idle(client, session_id)
    answer = client.messages.list(session_id)[0]
    assert answer.stop_reason == "cancelled"


class _Shared(StreamingASGITransport):
    """A second client's view of the test's server; closing it leaves the server up."""

    def __init__(self, server: StreamingASGITransport) -> None:
        self.server = server

    def handle_request(self, request: Any) -> Any:
        return self.server.handle_request(request)

    def close(self) -> None:
        """The server belongs to the fixture."""


def test_rewind_retry_fork_and_export(client: ClioClient, turns: Turns, tmp_path: Path) -> None:
    client.options = ClioOptions(url="http://testserver", workspace=str(tmp_path), banner=False)
    session = client.session(title="history")
    first = session.run("one")
    session.run("two")
    session.rewind(to=first.message_id)
    assert client.messages.list(session.id)[0].id == first.message_id

    again = session.retry(timeout=90)
    assert again.status == "completed" and turns.asked == ["one", "two", "one"]
    # The server keeps the limit too, for a script that is gone by then.
    assert client.sessions.get(session.id).metadata["run_clock"]["timeout_s"] == 90

    fork = session.fork(title="the other fix")
    assert fork.id != session.id and fork.session.title == "the other fix"
    assert "three" in fork.run("three").text
    assert len(client.messages.list(session.id)) < len(client.messages.list(fork.id))

    assert session.export("full").startswith(b"PK")
    assert b"<html" in session.export("transcript").lower()


def test_what_a_session_is_created_with(client: ClioClient, turns: Turns) -> None:
    session = client.session(
        mode=Mode.plan,
        conversation=Conversation.coding,
        title="settings",
        metadata={"ticket": "T-1"},
        memory=False,
        effort=Effort.high,
        context=Context(auto_compact=False, compact_at=0.5),
    )
    stored = client.sessions.get(session.id)
    assert (stored.mode, stored.model_extra["conversation_mode"]) == ("plan", "coding")
    assert stored.metadata["ticket"] == "T-1" and stored.metadata["memory_off"] is True
    preferences = stored.metadata["context_preferences"]
    assert preferences == {"automatic_compaction": False, "autocompact_pct": 0.5}

    session.run("one")
    parent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    session.run("two", effort=Effort.low, traceparent=parent)
    asked = [m for m in reversed(client.messages.list(session.id)) if m.role == "user"]
    assert [m.metadata["behavior"]["reasoning_effort"] for m in asked] == ["high", "low"]
    assert [m.metadata.get("traceparent") for m in asked] == [None, parent]
    with pytest.raises(ValueError, match="W3C trace context"):
        session.run("three", traceparent="4bf92f35")

    kept = client.session(id=session.id, title="renamed", mode=Mode.edit)
    assert kept.id == session.id and client.sessions.get(session.id).title == "renamed"
    with pytest.raises(ValueError, match="memory can only be set when a session is made"):
        client.session(id=session.id, memory=False)


def test_new_sessions_take_the_servers_defaults(client: ClioClient, app: Any) -> None:
    client._request("PATCH", "/v1/session-defaults", json={"mode": "plan"})
    assert client.sessions.create(title="default").mode == "plan"
    assert client.sessions.create(title="given", mode=Mode.edit).mode == "edit"


def test_a_message_sent_twice_under_one_key_starts_one_turn(
    client: ClioClient, turns: Turns
) -> None:
    sid = client.sessions.create(title="retried", unattended=True).id
    first = client.messages.post(sid, "one", idempotency_key="k")
    second = client.messages.post(sid, "one", idempotency_key="k")
    assert second.message_id == first.message_id and second.idempotent_replay
    _idle(client, sid)
    assert client.session(id=sid).run("two").status == "completed"
    assert turns.asked == ["one", "two"]


def test_the_async_client_controls_runs_too(turns: Turns, app: Any) -> None:
    async def script() -> None:
        transport = await asyncio.to_thread(StreamingASGITransport, app)
        async with AsyncClioClient(ClioOptions(url="http://testserver"), transport=transport) as c:
            async with await c.session(title="async") as session:
                items = []
                stream = session.stream("wait here")
                async for item in stream:
                    items.append(item)
                    if turns.running.is_set():
                        await stream.cancel()
                assert items[-1].status == "cancelled"

                turns.running.clear()
                waiting = asyncio.create_task(session.run("wait to be cancelled"))
                await asyncio.to_thread(turns.running.wait, 30)
                waiting.cancel()  # what Ctrl-C does under asyncio.run
                with pytest.raises(asyncio.CancelledError):
                    await waiting
                while (await c.sessions.get(session.id)).status in {"running", "stopping"}:
                    await asyncio.sleep(0.05)
                assert (await session.run("done")).status == "completed"

    asyncio.run(script())
