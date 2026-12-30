"""Route-level SSE resume integrity for /v1/sessions/{sid}/events (#773).

The endpoint's ``Last-Event-ID`` resume path (routes/misc.py) is the
seam a reconnecting TUI relies on to catch up without gaps or dupes.
``test_sse.py`` covers the EventBus replay primitive in isolation and
the 404 smoke; this module drives the *route* end to end so the header
parse, the pinned-id preamble, and the ``bus.subscribe(last_event_id=)``
wiring are exercised together.

TestClient deadlocks on the unbounded SSE StreamingResponse (see the
note at the bottom of test_sse.py), and httpx's ASGITransport buffers
SSE chunks. So we drive the ASGI app directly: construct the http scope
ourselves, collect each ``http.response.body`` message (Starlette emits
one per ``yield`` in the stream generator), and cancel the request task
once we have the frames we need. The per-test limit ends a read that a
regression leaves without its frame.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import pytest

from clio_agent.gact.app import build_app
from clio_agent.gact.events import Event

# ---- ASGI driving helpers -------------------------------------------------


def _parse_frame(frame: bytes) -> dict[str, Any]:
    """Decode one ``event:/id:/data:`` SSE frame into its parts."""

    text = frame.decode("utf-8")
    ev_type: str | None = None
    ev_id: int | None = None
    data: dict[str, Any] | None = None
    for line in text.splitlines():
        if line.startswith("event: "):
            ev_type = line.removeprefix("event: ")
        elif line.startswith("id: "):
            ev_id = int(line.removeprefix("id: "))
        elif line.startswith("data: "):
            data = json.loads(line.removeprefix("data: "))
    assert ev_type is not None and ev_id is not None and data is not None, text
    return {"type": ev_type, "id": ev_id, "data": data}


class _SSEConnection:
    """A live ASGI request against the SSE route.

    Runs the app coroutine as a task and exposes each streamed frame via
    a queue. Cancels the task (which cancels the route's heartbeat task
    in its ``finally``) on exit.
    """

    def __init__(
        self,
        app: Any,
        sid: str,
        last_event_id: str | None,
        *,
        gact_version: str = "",
        a2ui_version: str = "",
    ) -> None:
        self._app = app
        self._sid = sid
        self._last_event_id = last_event_id
        self._gact_version = gact_version
        self._a2ui_version = a2ui_version
        self._frames: asyncio.Queue[bytes] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self.status: int | None = None

    async def __aenter__(self) -> "_SSEConnection":
        headers: list[tuple[bytes, bytes]] = [(b"host", b"testserver")]
        if self._last_event_id is not None:
            headers.append((b"last-event-id", self._last_event_id.encode("utf-8")))
        if self._gact_version:
            headers.append((b"x-gact-version", self._gact_version.encode("utf-8")))
        if self._a2ui_version:
            headers.append((b"x-a2ui-version", self._a2ui_version.encode("utf-8")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": f"/v1/sessions/{self._sid}/events",
            "raw_path": f"/v1/sessions/{self._sid}/events".encode("utf-8"),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "server": ("testserver", 80),
            "client": ("testclient", 12345),
        }

        async def receive() -> dict[str, Any]:
            # No request body; keep the connection "open" so the stream
            # doesn't see a disconnect until we cancel the task.
            await asyncio.sleep(3600)
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                self.status = message["status"]
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                if body:
                    self._frames.put_nowait(body)

        self._task = asyncio.create_task(self._app(scope, receive, send))
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(BaseException):
                await self._task

    async def read_raw_frame(self) -> bytes:
        """The next frame; fails when the request ends without one.

        The first one waits for the server's routes to be imported, which has no fixed
        length. A dropped frame ends at the per-test limit, or at the next heartbeat.
        """

        assert self._task is not None
        frame = asyncio.ensure_future(self._frames.get())
        await asyncio.wait({frame, self._task}, return_when=asyncio.FIRST_COMPLETED)
        if not frame.done():
            frame.cancel()
            self._task.result()
            raise AssertionError("the stream ended")
        return frame.result()

    async def read_frame(self) -> dict[str, Any]:
        return _parse_frame(await self.read_raw_frame())

    async def read_frames(self, n: int) -> list[dict[str, Any]]:
        return [await self.read_frame() for _ in range(n)]

    async def assert_no_frame(self, timeout: float = 0.3) -> None:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(self._frames.get(), timeout)


async def _wait_subscribed(app: Any, sid: str) -> None:
    """Block until the route has registered its bus subscriber queue."""

    while app.state.bus.subscriber_count(sid) < 1:
        await asyncio.sleep(0.01)


def _make_app_with_session(tmp_path: Any) -> tuple[Any, str]:
    app = build_app(sessions_path=tmp_path / "s.json")
    sess = app.state.sessions.create(workspace_id="ws_default", title="t")
    return app, sess.id


def _seed_history(app: Any, sid: str, n: int) -> list[Event]:
    """Publish ``n`` real timeline events into the bus replay history.

    No SSE subscriber exists yet, so ``publish`` only appends to the
    per-session replay log (events.py `_deliver`). Returns them so tests
    can key on their monotonic ids.
    """

    events: list[Event] = []
    for i in range(n):
        ev = Event(type="message.created", session_id=sid, payload={"n": i})
        app.state.bus.publish(ev)
        events.append(ev)
    return events


# ---- Preamble helpers -----------------------------------------------------

_PREAMBLE_TYPES = ("server.connected", "session.snapshot")


async def _read_preamble(conn: _SSEConnection) -> list[dict[str, Any]]:
    """Read + assert the two connection-meta frames (both pinned id 0)."""

    preamble = await conn.read_frames(2)
    assert [f["type"] for f in preamble] == list(_PREAMBLE_TYPES)
    # Pinned to id 0 so the served wire stays monotonic on reconnect
    # (routes/misc.py preamble comment) and never marked replay.
    assert all(f["id"] == 0 for f in preamble)
    assert all("replay" not in f["data"] for f in preamble)
    return preamble


# ---- (a) exact resume -----------------------------------------------------


async def test_resume_replays_exactly_after_last_event_id(tmp_path: Any) -> None:
    """Last-Event-ID k → replay exactly k+1..N as monotonic replay events."""

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 5)
    cutoff = events[1].id  # client already has up through the 2nd event
    expected_ids = [e.id for e in events[2:]]

    async with _SSEConnection(app, sid, last_event_id=str(cutoff)) as conn:
        await _read_preamble(conn)
        replayed = await conn.read_frames(len(expected_ids))

    assert [f["id"] for f in replayed] == expected_ids  # exactly k+1..N
    assert [f["id"] for f in replayed] == sorted({f["id"] for f in replayed})  # monotonic, no dupes
    assert all(f["type"] == "message.created" for f in replayed)
    assert all(f["data"]["replay"] is True for f in replayed)
    # Nothing at or below the cutoff is re-sent.
    assert all(f["id"] > cutoff for f in replayed)


# ---- (b) malformed header pins current full-replay behavior ---------------


@pytest.mark.parametrize("bad_header", ["not-an-int", "", "12abc", "3.5", "  "])
async def test_malformed_last_event_id_falls_back_to_full_replay(
    tmp_path: Any, bad_header: str
) -> None:
    """Unparseable Last-Event-ID → full replay from 0 (pins routes/misc.py).

    This documents/locks the CURRENT behavior: the header parse swallows
    TypeError/ValueError to ``last_event_id = 0``, so the whole history
    replays. This is a characterization test — do NOT change route
    behavior to make it pass; if the route changes, update this pin
    deliberately.
    """

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 4)
    all_ids = [e.id for e in events]

    async with _SSEConnection(app, sid, last_event_id=bad_header) as conn:
        await _read_preamble(conn)
        replayed = await conn.read_frames(len(all_ids))

    assert [f["id"] for f in replayed] == all_ids  # everything, from the start
    assert all(f["data"]["replay"] is True for f in replayed)


async def test_absent_last_event_id_full_replay(tmp_path: Any) -> None:
    """No header at all → same full replay from 0 (default branch)."""

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 3)
    all_ids = [e.id for e in events]

    async with _SSEConnection(app, sid, last_event_id=None) as conn:
        await _read_preamble(conn)
        replayed = await conn.read_frames(len(all_ids))

    assert [f["id"] for f in replayed] == all_ids
    assert all(f["data"]["replay"] is True for f in replayed)


# ---- (c) beyond-head ------------------------------------------------------


async def test_beyond_head_replays_nothing(tmp_path: Any) -> None:
    """Last-Event-ID far past the head → no stale replay at all.

    A client claiming an id beyond everything in this session's history
    must not have old events re-sent to it (no dupes). We assert the
    stream settles at the preamble with nothing behind it.
    """

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 3)
    beyond = events[-1].id + 10_000

    async with _SSEConnection(app, sid, last_event_id=str(beyond)) as conn:
        await _read_preamble(conn)
        # No history clears the beyond-head high-water mark.
        await conn.assert_no_frame()


async def test_v3_beyond_process_head_emits_gap_and_restarts_replay(tmp_path: Any) -> None:
    """GACT 0.3 identifies a cursor from a previous process timeline."""

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 3)
    beyond = events[-1].id + 10_000

    async with _SSEConnection(
        app,
        sid,
        last_event_id=str(beyond),
        gact_version="0.3",
    ) as conn:
        preamble = await conn.read_frames(2)
        gap = await conn.read_frame()
        replayed = await conn.read_frames(len(events))

    assert [frame["type"] for frame in preamble] == ["stream.live", "session.upserted"]
    assert gap["id"] == 0
    assert gap["type"] == "stream.gap"
    assert gap["data"]["payload"] == {
        "reason": "cursor_epoch_reset",
        "requested_cursor": str(beyond),
        "new_timeline_head": str(events[-1].id),
    }
    assert [frame["id"] for frame in replayed] == [event.id for event in events]
    assert all(frame["data"]["replay"] is True for frame in replayed)


async def test_head_resume_replays_nothing_but_keeps_live(tmp_path: Any) -> None:
    """Last-Event-ID == head → no stale replay, fresh live event delivered.

    A well-behaved client's Last-Event-ID is the highest id it has seen,
    the session head. Resume must re-send nothing (no dupes) yet keep
    streaming events published after the reconnect. Because ids are a
    monotonic global counter, the head is the maximal 'client holds the
    whole timeline' mark for which the *next* published event still
    clears the route's ``id <= last_event_id`` live filter.
    """

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 3)
    head = events[-1].id

    async with _SSEConnection(app, sid, last_event_id=str(head)) as conn:
        await _read_preamble(conn)
        # Nothing in history is strictly newer than the head.
        await conn.assert_no_frame()

        await _wait_subscribed(app, sid)
        live = Event(type="message.completed", session_id=sid, payload={"k": "v"})
        app.state.bus.publish(live)

        frame = await conn.read_frame()

    assert frame["id"] == live.id
    assert frame["id"] > head
    assert frame["type"] == "message.completed"
    # Live delivery is not a replay.
    assert "replay" not in frame["data"]


async def test_v3_route_emits_scoped_revisioned_envelopes(tmp_path: Any) -> None:
    """Negotiation reaches the real unbounded SSE route, not only pure projection."""

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 3)
    async with _SSEConnection(
        app,
        sid,
        last_event_id=str(events[-1].id),
        gact_version="0.3",
        a2ui_version="0.9.1",
    ) as conn:
        connected, snapshot = await conn.read_frames(2)

    assert connected["type"] == "stream.live"
    assert connected["data"]["protocol_version"] == "0.3"
    assert connected["data"]["scope"]["session_id"] == sid
    assert snapshot["type"] == "session.upserted"
    # The snapshot IS authoritative: it carries the session's real revision (the
    # head of its timeline), not a placeholder 0 a revision-guarding client would
    # discard as older than what it already holds. The SSE ``id:`` line stays
    # pinned at 0 so the served wire remains monotonic.
    assert snapshot["id"] == 0
    assert snapshot["data"]["entity_revision"] == events[-1].id
    assert snapshot["data"]["payload"]["id"] == sid


# ---- (d) heartbeats + cursor convention (#composer fix round F3) -----------


async def test_heartbeat_frame_carries_no_id_line(tmp_path: Any) -> None:
    """A keepalive must not advance the client's replay cursor.

    ``heartbeat_event`` mints a real id off the global counter but is transient,
    so it never enters the timeline and never advances ``highest_event_id``.
    Emitting that id on the wire made a spec-conformant client's ``lastEventId``
    jump PAST the timeline head, and the next reconnect was answered with a bogus
    ``stream.gap reason=cursor_epoch_reset`` plus a forced replay from 0. Per the
    SSE spec a frame with no ``id:`` field leaves ``lastEventId`` untouched, so
    the keepalive is emitted without one.
    """

    from clio_agent.gact.events import heartbeat_event  # noqa: PLC0415

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 2)

    async with _SSEConnection(app, sid, last_event_id=str(events[-1].id)) as conn:
        await _read_preamble(conn)
        await _wait_subscribed(app, sid)
        app.state.bus.publish(heartbeat_event(sid))
        raw = await conn.read_raw_frame()

    text = raw.decode("utf-8")
    assert "event: server.heartbeat" in text
    assert not any(line.startswith("id:") for line in text.splitlines())


async def test_reconnect_after_heartbeat_replays_nothing_and_declares_no_gap(
    tmp_path: Any,
) -> None:
    """The whole round trip: heartbeat, reconnect at the head, silence."""

    from clio_agent.gact.events import heartbeat_event  # noqa: PLC0415

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 3)
    head = events[-1].id

    async with _SSEConnection(app, sid, last_event_id=str(head), gact_version="0.3") as conn:
        await conn.read_frames(2)
        await _wait_subscribed(app, sid)
        app.state.bus.publish(heartbeat_event(sid))
        await conn.read_raw_frame()

    async with _SSEConnection(app, sid, last_event_id=str(head), gact_version="0.3") as conn:
        preamble = await conn.read_frames(2)
        assert [frame["type"] for frame in preamble] == ["stream.live", "session.upserted"]
        await conn.assert_no_frame()


async def test_message_state_cursor_resumes_the_stream_seamlessly(tmp_path: Any) -> None:
    """GET /message-state's cursor is directly usable as ``Last-Event-ID``.

    It used to return ``last id + 1`` (an inclusive convention) while the SSE
    resume cursor is exclusive, so a client feeding one into the other tripped
    the epoch guard on its very first reconnect.
    """

    import httpx  # noqa: PLC0415

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 4)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        snapshot = (await http.get(f"/v1/sessions/{sid}/message-state")).json()

    assert snapshot["next_cursor"] == events[-1].id

    async with _SSEConnection(app, sid, last_event_id=str(snapshot["next_cursor"])) as conn:
        await _read_preamble(conn)
        await conn.assert_no_frame()


async def test_epoch_reset_reason_reaches_the_stream_audit(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A genuinely impossible cursor still resets — and says so on the audit."""

    from clio_agent.gact.routes import misc as misc_routes  # noqa: PLC0415

    rows: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        misc_routes,
        "stream_audit",
        lambda stage, **fields: rows.append((stage, fields)),
    )

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    events = _seed_history(app, sid, 2)
    impossible = events[-1].id + 10_000

    async with _SSEConnection(app, sid, last_event_id=str(impossible), gact_version="0.3") as conn:
        await conn.read_frames(2)
        gap = await conn.read_frame()

    assert gap["type"] == "stream.gap"
    audited = [fields for stage, fields in rows if stage == "sse.stream_gap"]
    assert audited, "the epoch reset never reached the stream audit"
    assert audited[0]["reason"] == "cursor_epoch_reset"
    assert audited[0]["requested_cursor"] == impossible
    assert audited[0]["new_timeline_head"] == events[-1].id


async def test_managed_shutdown_closes_live_sse_streams_immediately(
    tmp_path: Any,
) -> None:
    """Managed shutdown ends open SSE feeds so uvicorn does not stall before lifespan teardown."""

    from types import SimpleNamespace  # noqa: PLC0415

    from clio_agent.gact import desktop_lifecycle  # noqa: PLC0415

    app, sid = await asyncio.to_thread(_make_app_with_session, tmp_path)
    fake_server = SimpleNamespace(should_exit=False)
    app.state.uvicorn_server = fake_server

    try:
        async with _SSEConnection(app, sid, last_event_id="0") as conn:
            await _read_preamble(conn)
            await _wait_subscribed(app, sid)
            outcome = desktop_lifecycle.request_managed_shutdown(app, "desktop")
            assert outcome.exit_path == "should_exit"
            assert conn._task is not None
            await asyncio.wait_for(conn._task, timeout=1.0)
            assert app.state.bus.subscriber_count(sid) == 0

        # A late reconnect racing shutdown is refused at once (503 ``server_shutting_down``,
        # as every request is while stopping) instead of holding the server open.
        async with _SSEConnection(app, sid, last_event_id="0") as late_conn:
            assert late_conn._task is not None
            await asyncio.wait_for(late_conn._task, timeout=1.0)
            assert late_conn.status == 503
    finally:
        desktop_lifecycle.reset_for_boot()


async def test_managed_shutdown_cancels_in_flight_provider_handshake(
    monkeypatch: Any,
) -> None:
    """Managed shutdown aborts in-flight provider handshakes without caching a shutdown report."""

    from types import SimpleNamespace  # noqa: PLC0415

    import httpx  # noqa: PLC0415

    from clio_agent.gact import desktop_lifecycle  # noqa: PLC0415
    from clio_agent.providers import handshake as handshake_mod  # noqa: PLC0415
    from clio_agent.providers.handshake import cache as handshake_cache  # noqa: PLC0415
    from clio_agent.providers.handshake.lmstudio import LMStudioHandshake  # noqa: PLC0415

    started = asyncio.Event()
    blocked = asyncio.Event()

    class _BlockingHandshake(handshake_mod.ProviderHandshake):
        async def check_connectivity(self, client: Any, ctx: Any) -> Any:
            started.set()
            await blocked.wait()
            raise AssertionError("unreachable")

        async def discover_models(self, client: Any, ctx: Any) -> list[dict[str, Any]]:
            return []

        async def discover_model_config(self, client: Any, ctx: Any, raw: dict[str, Any]) -> Any:
            raise AssertionError("unreachable")

    app = SimpleNamespace(state=SimpleNamespace(uvicorn_server=SimpleNamespace(should_exit=False)))
    ctx = handshake_mod.HandshakeContext(
        provider_id="lm_studio",
        provider_kind="lm_studio",
        api_base="http://127.0.0.1:19999/v1",
        auth_mode="passive",
        allow_external_sources=False,
    )
    key = handshake_cache.cache_key(ctx.provider_id, ctx.api_base)
    handshake_cache.invalidate(key)
    monkeypatch.setattr(
        handshake_mod, "get_handshake_for", lambda _kind, _provider=None: _BlockingHandshake(None)
    )

    try:
        task = asyncio.create_task(handshake_mod.run_handshake(ctx, force=True))
        await asyncio.wait_for(started.wait(), timeout=1.0)
        desktop_lifecycle.request_managed_shutdown(app, "serve")
        report = await asyncio.wait_for(task, timeout=1.0)
        assert report.error_code == "server_shutting_down"
        assert handshake_cache.get_cached(key) is None
    finally:
        desktop_lifecycle.reset_for_boot()
        handshake_cache.invalidate(key)

    # Unreachable LM Studio stops after the first ConnectError instead of retrying 3 paths.
    attempted_urls: list[str] = []

    class _RefusingClient:
        async def get(self, url: str) -> Any:
            attempted_urls.append(url)
            raise httpx.ConnectError("connection refused")

    res = await LMStudioHandshake(None).check_connectivity(_RefusingClient(), ctx)
    assert res.connectivity == handshake_mod.ConnectivityState.UNREACHABLE
    assert res.error_code == "server_not_running"
    assert attempted_urls == ["http://127.0.0.1:19999/api/v1/models"]

    # HTTP 404 on native endpoints still falls back to /api/v0/models and {api_base}/models.
    fallback_urls: list[str] = []

    class _FallbackClient:
        async def get(self, url: str) -> Any:
            fallback_urls.append(url)
            status = 200 if url.endswith("/v1/models") else 404
            return SimpleNamespace(status_code=status, json=lambda: {})

    ok_res = await LMStudioHandshake(None).check_connectivity(_FallbackClient(), ctx)
    assert ok_res.connectivity == handshake_mod.ConnectivityState.OK
    assert fallback_urls == [
        "http://127.0.0.1:19999/api/v1/models",
        "http://127.0.0.1:19999/api/v0/models",
        "http://127.0.0.1:19999/v1/models",
    ]
