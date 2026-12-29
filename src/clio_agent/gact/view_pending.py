"""A view's slow call answers ``202`` with a status location, so it never holds a connection.

Mounting a view, reopening one and a view's own ``tools/call`` or resource read can wait
for minutes: the server is spawned or reconnected, and a ParaView node half waits up to
120 s for its pvserver, one call after another. Each such request held one HTTP/1.1
connection the whole time. A browser opens at most six per origin, so a conversation
with a few views reopening used every connection: the page's own reads (messages,
interactions, ``/v1/health``) queued behind them and the UI looked hung while the agent
answered everyone else at once (take 1t).

A client that sends ``Prefer: respond-async`` (RFC 7240, optionally with ``wait=N``)
gets the answer when it is ready within that wait, as before. Otherwise the call keeps
running on the server and the request answers ``202`` at once with::

    {"view_call_pending": {"id": ..., "location": ..., "route": ..., "retry_after_ms": ...}}

``GET location`` answers the same ``202`` while the call runs, and then exactly what the
original request would have answered (its result, or its error status and body).
``DELETE location`` cancels the call. Each poll renews the call's lease: when nobody has
polled for :data:`LEASE_S` seconds the page is gone, and the call is cancelled exactly as
a dropped request cancels it (:mod:`.view_call_cancel`). A client without the header
keeps the held request.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, NoReturn, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.requests import empty_receive

from clio_agent.gact.view_call_cancel import VIEW_CALL_CANCELLED, VIEW_CALL_CANCELLED_TEXT

logger = logging.getLogger(__name__)

PENDING_KEY = "view_call_pending"
PENDING_UNKNOWN = "mcp_app_pending_unknown"
#: A view's call failed with an error no handler types: it answers ``502`` with this code,
#: so the view's bridge reports an MCP error naming the cause, not an unhandled ``500``.
VIEW_CALL_FAILED = "mcp_app_call_failed"
#: How long a request waits for the answer before it answers ``202`` (unless ``wait=N``).
DEFAULT_WAIT_S = 2.0
MAX_WAIT_S = 10.0
#: A pending call nobody polled for this long is cancelled (its page went away).
LEASE_S = 20.0
RETRY_AFTER_MS = 1000


def preferred_wait(request: Any) -> float | None:
    """The ``Prefer: respond-async`` wait in seconds, or ``None`` without the preference."""

    headers = getattr(request, "headers", None)
    raw = headers.get("prefer", "") if headers is not None else ""
    tokens = [token.strip().lower() for token in raw.split(",") if token.strip()]
    if "respond-async" not in tokens:
        return None
    wait = DEFAULT_WAIT_S
    for token in tokens:
        name, _, value = token.partition("=")
        if name.strip() == "wait":
            try:
                wait = float(value.strip())
            except ValueError:
                continue
    return min(max(wait, 0.0), MAX_WAIT_S)


class _Lease:
    """Stands in for the request that asked: "disconnected" once the call is abandoned.

    Pre-202 disconnects are owned solely by :func:`respond`'s single request watcher,
    which sets :attr:`cancelled` directly. The lease never calls ``request.receive()``
    or ``request.is_disconnected()``, preventing concurrent ASGI receive consumers and
    ensuring the ``202`` response's own connection close can never cancel a detached call.
    """

    def __init__(self) -> None:
        self._detached = False
        self.polled = time.monotonic()
        self.cancelled = False

    def detach(self) -> None:
        self._detached = True  # answered 202: disconnect is now governed by the poll lease
        self.polled = time.monotonic()

    def renew(self) -> None:
        self.polled = time.monotonic()

    async def is_disconnected(self) -> bool:
        if self.cancelled:
            return True
        if not self._detached:
            return False
        if time.monotonic() - self.polled > LEASE_S:
            logger.info("%s reason=lease_expired", PENDING_KEY)
            self.cancelled = True
        return self.cancelled


def _consume_exception(task: asyncio.Future[Any]) -> None:
    if task.done() and not task.cancelled():
        task.exception()  # retrieved: an uncollected failure is not "never retrieved"


def _abandon(task: asyncio.Future[Any]) -> None:
    if task.done():
        _consume_exception(task)
    else:
        task.cancel()
        task.add_done_callback(_consume_exception)


async def _is_request_disconnected(request: Any) -> bool:
    check = getattr(request, "is_disconnected", None)
    if not callable(check):
        return False
    check_fn = cast(Callable[[], Awaitable[Any]], check)
    try:
        return bool(await check_fn())
    except RuntimeError:
        return False


def _request_receive(request: Any) -> Callable[[], Awaitable[Any]] | None:
    receive = getattr(request, "receive", None)
    if callable(receive) and receive is not empty_receive:
        return cast(Callable[[], Awaitable[Any]], receive)
    return None


async def _watch_disconnect(receive: Callable[[], Awaitable[Any]]) -> bool:
    """Wait for ``http.disconnect`` as the sole ASGI receive consumer pre-202."""

    while True:
        message = await receive()
        if isinstance(message, dict) and message.get("type") == "http.disconnect":
            return True


async def _stop_watcher(watcher: asyncio.Task[bool] | None) -> tuple[bool, bool]:
    if watcher is None:
        return False, False
    if not watcher.done():
        watcher.cancel()
        try:
            await asyncio.wait({watcher})
        except asyncio.CancelledError:
            watcher.add_done_callback(_consume_exception)
            raise
    if watcher.cancelled():
        return False, False
    try:
        return bool(watcher.result()), False
    except Exception:  # noqa: BLE001 - failed receive channel must not trigger early 202
        logger.debug("%s reason=disconnect_watcher_error", PENDING_KEY, exc_info=True)
        return False, True


async def _cancel_pre_202(
    lease: _Lease,
    task: asyncio.Future[Any],
    route: str,
    sid: str,
) -> NoReturn:
    lease.cancelled = True
    if not task.done():
        task.cancel()
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.add_done_callback(_consume_exception)
            raise
    _consume_exception(task)
    logger.info(
        "%s reason=request_disconnected route=%s session=%s",
        VIEW_CALL_CANCELLED,
        route,
        sid,
    )
    raise HTTPException(status_code=409, detail=VIEW_CALL_CANCELLED_TEXT)


@dataclass
class _Pending:
    task: asyncio.Future[Any]
    session_id: str
    route: str
    lease: _Lease
    done_at: float | None = field(default=None)
    expiry: asyncio.TimerHandle | None = field(default=None)


def _registry(app: FastAPI) -> dict[str, _Pending]:
    pending = getattr(app.state, "view_calls_pending", None)
    if not isinstance(pending, dict):
        pending = app.state.view_calls_pending = {}
    return pending


def _cancelling(app: FastAPI) -> set[asyncio.Future[Any]]:
    cancelling = getattr(app.state, "view_calls_cancelling", None)
    if not isinstance(cancelling, set):
        cancelling = app.state.view_calls_cancelling = set()
    return cancelling


def _cancel_expiry(entry: _Pending) -> None:
    handle = entry.expiry
    if handle is not None:
        entry.expiry = None
        handle.cancel()


def _discard(app: FastAPI, pid: str, entry: _Pending) -> None:
    pending = _registry(app)
    if pending.get(pid) is entry:
        pending.pop(pid, None)
    _cancel_expiry(entry)
    _consume_exception(entry.task)


def _arm_expiry(app: FastAPI, pid: str, entry: _Pending, delay: float) -> None:
    _cancel_expiry(entry)
    loop = entry.task.get_loop()
    if loop.is_closed():
        _discard(app, pid, entry)
        return
    entry.expiry = loop.call_later(max(delay, 0.0), _expire, app, pid)


def _expire(app: FastAPI, pid: str) -> None:
    entry = _registry(app).get(pid)
    if entry is None:
        return
    entry.expiry = None
    if entry.done_at is None:
        return
    remaining = LEASE_S - (time.monotonic() - entry.done_at)
    if remaining > 0:
        _arm_expiry(app, pid, entry, remaining)
        return
    _discard(app, pid, entry)


def _sweep(app: FastAPI) -> None:
    """Drop answers nobody collected within a lease (the page went away)."""

    now = time.monotonic()
    pending = _registry(app)
    for pid, entry in list(pending.items()):
        if entry.done_at is not None and now - entry.done_at > LEASE_S:
            _discard(app, pid, entry)


def _location(sid: str, pid: str) -> str:
    return f"/v1/sessions/{sid}/mcp-apps/pending/{pid}"


def _pending_answer(sid: str, pid: str, route: str) -> JSONResponse:
    location = _location(sid, pid)
    return JSONResponse(
        {
            PENDING_KEY: {
                "id": pid,
                "location": location,
                "route": route,
                "retry_after_ms": RETRY_AFTER_MS,
            }
        },
        status_code=202,
        headers={
            "Location": location,
            "Retry-After": str(max(1, RETRY_AFTER_MS // 1000)),
            "Preference-Applied": "respond-async",
            "Cache-Control": "no-store",
        },
    )


def _has_own_handler(app: FastAPI, exc: Exception) -> bool:
    """Whether the app types ``exc`` itself (an ``HTTPException``, a recording refusal)."""

    handlers = getattr(app, "exception_handlers", None) or {}
    return any(cls in handlers for cls in type(exc).__mro__ if cls is not Exception)


def _typed(
    app: FastAPI, route: str, operation: Callable[[Any], Awaitable[Any]]
) -> Callable[[Any], Awaitable[Any]]:
    """``operation`` whose untyped failure answers ``502`` with :data:`VIEW_CALL_FAILED`."""

    async def typed(cancel_source: Any) -> Any:
        try:
            return await operation(cancel_source)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - forwards: as the view's typed 502 answer
            if _has_own_handler(app, exc):
                raise
            logger.warning(
                "%s route=%s error=%s: %s",
                VIEW_CALL_FAILED,
                route,
                type(exc).__name__,
                exc,
                exc_info=True,
            )
            raise HTTPException(
                status_code=502,
                detail={
                    "error": VIEW_CALL_FAILED,
                    "message": f"The view's {route} failed: {type(exc).__name__}: {exc}",
                    "recoverable": True,
                },
            ) from exc

    return typed


async def respond(
    app: FastAPI,
    request: Request,
    sid: str,
    route: str,
    operation: Callable[[Any], Awaitable[Any]],
) -> Any:
    """Answer ``operation(cancel_source)`` now, or ``202`` with its status location.

    ``cancel_source`` is what the call is bound to for cancellation
    (:func:`view_call_cancel.run`'s ``request``): the request itself when the client
    holds it, else a lease the polls renew. A failure no handler types answers ``502``
    :data:`VIEW_CALL_FAILED` on either path.
    """

    operation = _typed(app, route, operation)
    wait = preferred_wait(request)
    if wait is None:
        return await operation(request)
    if await _is_request_disconnected(request):
        logger.info(
            "%s reason=request_disconnected route=%s session=%s",
            VIEW_CALL_CANCELLED,
            route,
            sid,
        )
        raise HTTPException(status_code=409, detail=VIEW_CALL_CANCELLED_TEXT)
    lease = _Lease()
    task = asyncio.ensure_future(operation(lease))
    receive = _request_receive(request) if wait > 0.0 else None
    watcher: asyncio.Task[bool] | None = (
        asyncio.create_task(_watch_disconnect(receive)) if receive is not None else None
    )
    deadline = time.monotonic() + wait
    try:
        disconnected = False
        if watcher is None:
            await asyncio.wait({task}, timeout=wait)
        else:
            await asyncio.wait(
                {task, watcher},
                timeout=wait,
                return_when=asyncio.FIRST_COMPLETED,
            )
            disconnected, watcher_failed = await _stop_watcher(watcher)
            watcher = None
            if watcher_failed and not task.done():
                if await _is_request_disconnected(request):
                    disconnected = True
                else:
                    remaining = deadline - time.monotonic()
                    if remaining > 0.0:
                        await asyncio.wait({task}, timeout=remaining)
        if task.done():
            return task.result()
        if disconnected or await _is_request_disconnected(request):
            await _cancel_pre_202(lease, task, route, sid)
        if task.done():
            return task.result()
    except asyncio.CancelledError:
        lease.cancelled = True
        if watcher is not None:
            _abandon(watcher)
        _abandon(task)
        raise
    _sweep(app)
    pid = secrets.token_urlsafe(12)
    entry = _Pending(task=task, session_id=sid, route=route, lease=lease)
    lease.detach()

    def settled(done_task: asyncio.Future[Any]) -> None:
        _cancelling(app).discard(done_task)
        pending = _registry(app)
        if pending.get(pid) is not entry:
            _cancel_expiry(entry)
            _consume_exception(done_task)
            return
        if entry.lease.cancelled:
            _discard(app, pid, entry)
            return
        entry.done_at = time.monotonic()
        _arm_expiry(app, pid, entry, LEASE_S)

    _registry(app)[pid] = entry
    task.add_done_callback(settled)
    logger.info("%s route=%s session=%s id=%s", PENDING_KEY, route, sid, pid)
    return _pending_answer(sid, pid, route)


def _unknown() -> HTTPException:
    return HTTPException(
        status_code=404,
        detail={
            "error": PENDING_UNKNOWN,
            "message": "This view call is not pending here: it was collected, cancelled "
            "or forgotten (CLIO restarted). Ask again.",
        },
    )


def register_view_pending_routes(app: FastAPI) -> None:
    """``GET``/``DELETE /v1/sessions/{sid}/mcp-apps/pending/{pid}``."""

    def entry_of(sid: str, pid: str) -> _Pending:
        entry = _registry(app).get(pid)
        if entry is None or entry.session_id != sid:
            raise _unknown()
        return entry

    @app.get("/v1/sessions/{sid}/mcp-apps/pending/{pid}")
    async def get_pending_view_call(sid: str, pid: str) -> Any:
        _sweep(app)
        entry = entry_of(sid, pid)
        entry.lease.renew()
        if not entry.task.done():
            return _pending_answer(sid, pid, entry.route)
        _registry(app).pop(pid, None)
        _cancel_expiry(entry)
        return entry.task.result()  # its error raises here, as the original would have

    @app.delete("/v1/sessions/{sid}/mcp-apps/pending/{pid}")
    async def cancel_pending_view_call(sid: str, pid: str) -> dict[str, Any]:
        _sweep(app)
        entry = entry_of(sid, pid)
        entry.lease.cancelled = True  # the call is cancelled as a dropped request's call
        if entry.task.done():
            _discard(app, pid, entry)
        else:
            _registry(app).pop(pid, None)
            _cancel_expiry(entry)
            _cancelling(app).add(entry.task)
        return {"id": pid, "cancelled": True}


def cancel_all(app: FastAPI) -> int:
    """Cancel every pending view call (CLIO is shutting down)."""

    pending = _registry(app)
    entries = list(pending.values())
    pending.clear()
    for entry in entries:
        entry.lease.cancelled = True
        _cancel_expiry(entry)
        if entry.task.done():
            _consume_exception(entry.task)
        else:
            entry.task.cancel()
    cancelling = _cancelling(app)
    in_flight = list(cancelling)
    cancelling.clear()
    for task in in_flight:
        if task.done():
            _consume_exception(task)
        else:
            task.cancel()
    return len(entries) + len(in_flight)


__all__ = [
    "DEFAULT_WAIT_S",
    "LEASE_S",
    "PENDING_KEY",
    "PENDING_UNKNOWN",
    "VIEW_CALL_FAILED",
    "cancel_all",
    "preferred_wait",
    "register_view_pending_routes",
    "respond",
]
