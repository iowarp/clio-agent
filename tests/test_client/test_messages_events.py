"""Message post + SSE consumption through the SDK (SPEC §6.3 + §7).

Drives a stubbed turn end-to-end against the real in-process app:
post → ack → live SSE events → settled ledger, plus Last-Event-ID
resume semantics and the bounded, logged reconnect path.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from clio_agent.client import (
    ClioClient,
    ClioConnectionError,
    ClioOptions,
    Message,
    MessageCompleted,
    MessageCreated,
    ServerConnected,
    SessionSnapshot,
    SessionStatusChanged,
    StreamEvent,
)
from clio_agent.gact import plugin_update_follow
from tests.test_client.conftest import StreamingASGITransport, StubAgent
from tests.turn_signals import TURN_SIGNAL_BACKSTOP_S, wait_for_terminal_status

# #948 S4b: default sessions run the blueprint react ``main``; route it to each
# test's ``build_app(agent=...)`` host/stub fake.
pytestmark = pytest.mark.usefixtures("host_agent_executor")


def _wait_for_settled_turn(
    client: ClioClient,
    session_id: str,
    user_message_id: str,
    timeout: float = TURN_SIGNAL_BACKSTOP_S,
) -> Message:
    """Poll the ledger until the assistant reply for one turn lands.

    ``timeout`` is a hang detector, not a timing budget: a cold first turn on a loaded
    box takes well over the 10 s this used to allow.
    """

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for message in client.messages.list(session_id):
            if (
                message.role == "assistant"
                and message.turn_id == user_message_id
                and not message.metadata.get("live")
            ):
                return message
        time.sleep(0.05)
    raise TimeoutError(f"turn {user_message_id} did not settle within {timeout:g}s")


def test_post_text_and_read_settled_ledger(client: ClioClient, stub_agent: StubAgent) -> None:
    sess = client.sessions.create(title="turn test")

    ack = client.messages.post(sess.id, text="hello clio")
    assert ack.message_id.startswith("msg_")
    assert ack.accepted_at

    assistant = _wait_for_settled_turn(client, sess.id, ack.message_id)
    assert stub_agent.calls == [("hello clio", sess.id)]
    assert "stub answer" in assistant.text()
    assert assistant.stop_reason == "end_turn"

    fetched = client.messages.get(sess.id, ack.message_id)
    assert fetched.role == "user"
    assert fetched.text() == "hello clio"
    assert fetched.turn_id == ack.message_id


def _why(event: StreamEvent) -> str:
    """Why an event that should not be there was sent: its reason and what it says changed first."""

    said = ("reason", "plugins", "files", "mistakes")
    rest = {key: value for key, value in event.payload.items() if key not in said}
    return json.dumps({**{key: event.payload.get(key) for key in said}, **rest}, default=str)


def test_live_sse_consume_of_a_stubbed_turn(client: ClioClient, app: Any) -> None:
    sess = client.sessions.create(title="sse live")

    with client.sessions.events(sess.id) as stream:
        events = iter(stream)

        # Preamble (SPEC §7.1): server.connected + session.snapshot, id 0.
        connected = next(events)
        assert isinstance(connected, ServerConnected)
        assert connected.id == 0
        assert connected.server_version
        snapshot = next(events)
        assert isinstance(snapshot, SessionSnapshot)
        assert snapshot.id == 0
        assert snapshot.status == "idle"

        # The look at the open conversations, every two seconds, can come now: nothing that
        # this one runs changed, so it is told nothing.
        # It looks at those a window is open on, which the stream is once it waits for more.
        deadline = time.monotonic() + TURN_SIGNAL_BACKSTOP_S
        while not app.state.bus.watcher(sess.id):
            assert time.monotonic() < deadline, "the stream was never listened to"
            time.sleep(0.01)
        plugin_update_follow.follow_open_sessions(app)
        ack = client.messages.post(sess.id, text="stream me")

        seen: list[StreamEvent] = []
        for event in events:
            seen.append(event)
            if isinstance(event, MessageCompleted):
                break

        types = [e.type for e in seen]
        # Durable root-task acceptance precedes dispatch/running and uses the
        # same handle returned in the SDK acknowledgement.
        first = seen[0]
        assert first.type == "task.updated", f"{types}\n{_why(first)}"
        accepted = first.payload
        assert isinstance(ack.task_handle, str) and ack.task_handle.startswith("task_")
        assert accepted["handle"] == ack.task_handle
        assert accepted["kind"] == "Session"
        task = app.state.task_history.task_snapshot(ack.task_handle)
        assert task is not None and task.kind == "Session"
        assert task.owner.session_id == sess.id
        assert task.owner.assignment_id == ack.task_handle
        assert task.invocation_id == ack.message_id
        assert task.backend is not None and task.backend.task_id == ack.task_handle
        running = next(
            event
            for event in seen
            if isinstance(event, SessionStatusChanged) and event.status == "running"
        )
        assert seen.index(running) > seen.index(first)
        assert running.status == "running"

        created = [e for e in seen if isinstance(e, MessageCreated)]
        roles = [e.message.role for e in created]
        assert roles[0] == "user"
        assert created[0].message.id == ack.message_id
        assert "assistant" in roles

        completed = seen[-1]
        assert isinstance(completed, MessageCompleted)
        assert completed.stop_reason == "end_turn"
        assert completed.error_info is None

        # Real event ids are >= 1, strictly ascending (SPEC §7.1).
        real_ids = [e.id for e in seen]
        assert all(i >= 1 for i in real_ids)
        assert real_ids == sorted(real_ids)
        # Live events never carry the replay marker.
        assert not any(e.replay for e in seen)


def test_replay_and_last_event_id_resume(app: Any, client: ClioClient) -> None:
    sess = client.sessions.create(title="sse resume")
    cursor = app.state.bus.latest_event_id(sess.id)
    client.messages.post(sess.id, text="replay me")
    # The whole turn is replayable only once its LAST event is on the bus. The ledger
    # gets the assistant message before ``message.completed`` publishes (#1469), so a
    # ledger hit let ``message.completed`` arrive live below. The terminal
    # ``session.status_changed`` publishes after the turn released its slot (#1466),
    # i.e. after every other event of the turn (replaces #1476's 10 s status poll).
    assert wait_for_terminal_status(app.state.bus, sess.id, after_event_id=cursor) == "idle"

    # Full replay from 0: everything re-delivered with replay=True.
    replayed: list[StreamEvent] = []
    with client.sessions.events(sess.id) as stream:
        for event in stream:
            if event.id == 0:
                continue  # preamble
            replayed.append(event)
            if isinstance(event, MessageCompleted):
                break
    assert replayed, "settled turn must be replayable"
    assert all(e.replay for e in replayed)
    assert stream.last_event_id == replayed[-1].id

    # Resume mid-stream: only events with id > Last-Event-ID arrive.
    cursor = replayed[1].id
    with client.sessions.events(sess.id, last_event_id=cursor) as resumed_stream:
        resumed: list[StreamEvent] = []
        for event in resumed_stream:
            if event.id == 0:
                continue
            resumed.append(event)
            if isinstance(event, MessageCompleted):
                break
    assert resumed
    assert all(e.id > cursor for e in resumed)
    assert [e.id for e in resumed] == [e.id for e in replayed if e.id > cursor]


class _DropAfterStream(httpx.SyncByteStream):
    """Wraps a response stream and injects a ReadError after N chunks."""

    def __init__(self, inner: httpx.SyncByteStream, allowed_chunks: int) -> None:
        self._inner = inner
        self._allowed = allowed_chunks

    def __iter__(self) -> Iterator[bytes]:
        for i, chunk in enumerate(self._inner):
            if i >= self._allowed:
                self._inner.close()
                raise httpx.ReadError("injected connection drop")
            yield chunk

    def close(self) -> None:
        self._inner.close()


class _FlakyTransport(httpx.BaseTransport):
    """Drops the FIRST SSE response after a few frames; passthrough after."""

    def __init__(self, inner: StreamingASGITransport, allowed_chunks: int = 4) -> None:
        self._inner = inner
        self._allowed_chunks = allowed_chunks
        self.drops = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        response = self._inner.handle_request(request)
        if request.url.path.endswith("/events") and self.drops == 0:
            self.drops += 1
            return httpx.Response(
                status_code=response.status_code,
                headers=response.headers,
                stream=_DropAfterStream(response.stream, self._allowed_chunks),  # type: ignore[arg-type]
                request=request,
            )
        return response


def test_graceful_reconnect_resumes_without_duplicates(
    transport: StreamingASGITransport,
    caplog: pytest.LogCaptureFixture,
) -> None:
    flaky = _FlakyTransport(transport)
    with ClioClient(ClioOptions(url="http://testserver"), transport=flaky) as client:
        sess = client.sessions.create(title="sse reconnect")
        ack = client.messages.post(sess.id, text="drop me")
        _wait_for_settled_turn(client, sess.id, ack.message_id)

        seen: list[StreamEvent] = []
        with caplog.at_level(logging.WARNING, logger="clio_agent.client"):
            with client.sessions.events(
                sess.id, reconnect_attempts=2, reconnect_wait_s=0.0
            ) as stream:
                for event in stream:
                    if event.id == 0:
                        continue
                    seen.append(event)
                    if isinstance(event, MessageCompleted):
                        break

    assert flaky.drops == 1, "the first SSE connection must have been dropped"
    # The reconnect is explicit and logged — never silent.
    assert any("reconnecting with Last-Event-ID" in r.message for r in caplog.records)
    # Resume must not re-deliver events the first connection already yielded.
    real_ids = [e.id for e in seen]
    assert len(real_ids) == len(set(real_ids)), f"duplicate event ids: {real_ids}"
    assert isinstance(seen[-1], MessageCompleted)


def test_stream_drop_without_reconnect_budget_raises(
    transport: StreamingASGITransport,
) -> None:
    flaky = _FlakyTransport(transport, allowed_chunks=2)
    with ClioClient(ClioOptions(url="http://testserver"), transport=flaky) as client:
        sess = client.sessions.create(title="sse no budget")
        ack = client.messages.post(sess.id, text="drop hard")
        _wait_for_settled_turn(client, sess.id, ack.message_id)

        with pytest.raises(ClioConnectionError):
            with client.sessions.events(sess.id) as stream:
                for _ in stream:
                    pass


def test_unknown_event_types_are_preserved_not_dropped(app: Any, client: ClioClient) -> None:
    """SPEC §2: an unrecognized event type must parse into the base
    StreamEvent with its payload intact, never fail or vanish."""

    from clio_agent.gact.events import Event

    sess = client.sessions.create(title="unknown events")

    with client.sessions.events(sess.id) as stream:
        events = iter(stream)
        assert next(events).type == "server.connected"
        assert next(events).type == "session.snapshot"

        app.state.bus.publish(
            Event(type="vendor.future_thing", session_id=sess.id, payload={"k": "v"})
        )

        event = next(events)
        assert type(event) is StreamEvent
        assert event.type == "vendor.future_thing"
        assert event.payload == {"k": "v"}
        assert event.id >= 1
