"""Codex direct as a DSPy 3.4 engine: lm15's Responses wire over a kept WebSocket.

The Codex backend (``chatgpt.com/backend-api/codex``) speaks the OpenAI Responses API.
lm15's :class:`OpenAICodexLM` builds the request payload (native function tools,
reasoning pass-back, images, ``prompt_cache_key``) and parses the event stream; this
engine changes only the transport:

* **One WebSocket per conversation.** Inside an agent loop the socket for ``(session,
  scope, model)`` is kept open. A call whose messages repeat everything the
  conversation was sent plus the model's own reply, then add only non-assistant
  messages, sends only the input items for those new messages with
  ``previous_response_id`` -- the continuation lives on the open connection, so it
  works with ``store: false``. Anything else (an edit, a different system prompt or
  tool list, an idle or aged socket) sends the full input, typed on the
  ``provider.stateful`` audit row. Outside a loop every call is a full send on a
  short-lived socket.
* **One build per attempt.** The wire request is built once; the delta is a slice of its
  input items. Whether the kept conversation continues is decided by the item count
  it was sent and a running sha256 over those items (never an element-wise compare
  of the message history).
* **Recoverable file preparation.** A backend file-preparation refusal before any
  model output retries once with an honest observation replacing the rejected
  document. The agent can then extract text or inspect page images. Refused bytes
  are not reattached by later steps; recorded context and source files stay intact.
* **ARC ops reset typed.** The engine takes part in the per-forward scope registry
  (:func:`~clio_agent.providers.stateful_common.register_scope_registry`): an ARC op
  on a forward (compaction, delete) drops the conversations it drove, and the next
  call is a full send audited ``ops_reset`` -- not an inferred ``prefix_mismatch``.
* **An owner loop.** The loop runs each step under its own ``asyncio.run``; a socket
  is bound to the event loop that opened it, so every socket lives on this module's
  own daemon loop and events are bridged to the caller.
* **HTTP mode.** ``CLIO_CODEX_TRANSPORT=sse`` (a proxy that blocks WebSocket
  upgrades) runs lm15's own stateless HTTP transport instead -- an explicit choice,
  never a silent fallback.
* **Errors.** An exhausted plan window is clio's terminal ``CodexPlanLimitError``
  (never retried); a refused sign-in is a typed ``AuthError``; an in-stream failure
  the Codex CLI would retry (an overload, an unknown code) is a
  ``CodexTransientStreamError`` DSPy retries, each retry logged with its attempt
  (:mod:`~clio_agent.providers.codex.stream_errors`); everything else is lm15's
  typed error.
* **A dropped stream** (the connection closed before the response completed) is a
  ``CodexStreamDroppedError``: DSPy retries it -- a full send on a fresh socket, never
  a delta against the unfinished response -- unless the caller already saw part of the
  reply, which DSPy never replays (the log says ``not_retried_partial_output``). Only
  a kept socket found closed before any event is resent here, once, in full.
* **Auth** is clio's own Codex sign-in when there is one (refreshed per call), else
  the local Codex CLI login (``$CODEX_HOME/auth.json``, default ``~/.codex``, read
  by lm15).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import queue
import threading
import time
import uuid
from collections.abc import AsyncGenerator, Iterator
from dataclasses import dataclass, field
from typing import Any

import websockets
from dspy.lm15 import (
    AuthError,
    Request,
    Response,
    ServerError,
    TransportError,
    materialize_response,
)
from dspy.lm15 import TimeoutError as ProviderTimeoutError

from clio_agent.lm.engines.conversations import conversation_key
from clio_agent.providers.codex import constants as c
from clio_agent.providers.codex.audit import (
    emit_call_started,
    emit_call_usage,
    emit_completed_tool_call,
    emit_raw_event,
)
from clio_agent.providers.codex.audit import usage_row as _usage_row
from clio_agent.providers.codex.errors import (
    CodexPlanLimitError,
    is_usage_limit_body,
    is_usage_limit_error,
    usage_limit_resets_at,
)
from clio_agent.providers.codex.file_inputs import (
    DocumentInputRecovery,
    FilePreparationUnsupportedError,
    is_file_preparation_refusal,
    report_file_recovery,
)
from clio_agent.providers.codex.request_options import PreparedRequest, prepare_request
from clio_agent.providers.codex.shutdown import close_kept_sockets
from clio_agent.providers.codex.stream_errors import (
    CallOutcome,
    CodexStreamDroppedError,
    CodexTransientStreamError,
    RetryLog,
    terminal_error,
)
from clio_agent.providers.codex.stream_tool_calls import ToolCallAssembler
from clio_agent.providers.codex.wire_validation import (
    _check_media as _check_media,
)
from clio_agent.providers.codex.wire_validation import (
    _error_code as _error_code,
)
from clio_agent.providers.codex.wire_validation import (
    _error_message as _error_message,
)
from clio_agent.providers.codex.wire_validation import (
    _with_optional_tool_arguments as _with_optional_tool_arguments,
)
from clio_agent.providers.codex.wire_validation import (
    _with_reasoning_summary as _with_reasoning_summary,
)
from clio_agent.providers.stateful_common import (
    active_stateful_scope,
    register_scope_registry,
    stateful_reset_payload,
)
from clio_agent.providers.stream_queue import AsyncStreamQueue, StreamProducer, StreamSink
from clio_agent.providers.usage.capture import record_codex_event

__all__ = [
    "AsyncCodexDirectEngine",
    "CodexDirectEngine",
    "PreparedRequest",
    "close_all",
    "continuation",
    "default_wire",
    "prepare_request",
]

_END = object()
_TERMINAL = frozenset({"response.completed", "response.failed", "response.incomplete", "error"})

logger = logging.getLogger(__name__)
_RETRY_LOG = RetryLog()


@dataclass(frozen=True)
class _WireEvent:
    """One WebSocket message in the shape lm15's Responses parser reads (SSE-like)."""

    event: str
    data: str


def _from_assistant(item: Any) -> bool:
    """Whether an input item renders an assistant message (reply text, reasoning, call)."""
    if not isinstance(item, dict):
        return False
    return item.get("type") in {"reasoning", "function_call"} or item.get("role") == "assistant"


@dataclass
class _Conversation:
    socket: Any
    system: str
    tools: str
    held: int  # messages the provider was sent
    sent_items: int  # input items the provider holds from what it was sent
    digest: str  # running sha256 over those items
    response_id: str
    reply_calls: tuple[str, ...] = ()  # call ids of the function calls the provider replied
    opened_at: float = field(default_factory=time.monotonic)
    used_at: float = field(default_factory=time.monotonic)

    def expired(self, now: float) -> bool:
        return (now - self.opened_at) >= c.WS_MAX_AGE_S or (now - self.used_at) >= c.WS_IDLE_CLOSE_S


def _call_ids(items: Any) -> tuple[str, ...]:
    """The ``call_id`` of every ``function_call`` item, in order."""
    return tuple(
        str(item.get("call_id") or "")
        for item in items
        if isinstance(item, dict) and item.get("type") == "function_call"
    )


def continuation(live: _Conversation, request: Request, prepared: PreparedRequest) -> int | None:
    """The index of the first input item to send on ``live``, or ``None`` (send in full).

    ``request`` continues the kept conversation when the system prompt and tools are the
    same, its messages repeat the ``live.held`` sent ones plus the provider's own reply
    and then add only non-assistant messages, and its first ``live.sent_items`` input
    items hash to what was sent. The reply's items follow -- carrying exactly the
    function calls the provider replied, when it called any -- and the new items are
    the rest.
    """
    messages = request.messages
    if prepared.system != live.system or prepared.tools != live.tools:
        return None
    if len(messages) <= live.held + 1 or messages[live.held].role != "assistant":
        return None
    if any(m.role == "assistant" for m in messages[live.held + 1 :]):
        return None
    items = prepared.items
    if len(items) <= live.sent_items or prepared.digest_at(live.sent_items) != live.digest:
        return None
    first_new = live.sent_items
    while first_new < len(items) and _from_assistant(items[first_new]):
        first_new += 1
    if first_new == live.sent_items or first_new == len(items):
        return None  # no reply items, or nothing new after them
    if live.reply_calls and _call_ids(items[live.sent_items : first_new]) != live.reply_calls:
        # The request's reply is not the provider's (a drafts pick replaced a reply that
        # called draft_alternatives): those calls would stay unanswered on the backend.
        return None
    if any(_from_assistant(item) for item in items[first_new:]):
        return None
    return first_new


class _Owner:
    """The daemon event loop every socket lives on."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None or not self._loop.is_running():
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, name="codex-direct", daemon=True).start()
                self._loop = loop
            return self._loop


_OWNER = _Owner()
_CONVERSATIONS: dict[tuple[str, ...], _Conversation] = {}
_CONVERSATIONS_LOCK = threading.Lock()


class AsyncCodexDirectEngine:
    """Async Codex direct engine (see the module docstring)."""

    supports_function_calling = True
    supports_reasoning = True

    def __init__(
        self,
        model: str,
        *,
        wire: Any | None = None,
        http: bool = False,
        http_wire: Any | None = None,
    ) -> None:
        self.model = model
        self.wire = wire or default_wire()
        # ``http``: the operator chose stateless HTTP (``CLIO_CODEX_TRANSPORT=sse``,
        # e.g. behind a proxy that blocks WebSocket upgrades) -- no kept socket.
        self.http = http
        self.http_wire = http_wire
        if http and http_wire is None:
            if wire is not None:
                raise ValueError(
                    "A custom HTTP wire requires its explicit asynchronous counterpart"
                )
            from clio_agent.providers.codex.sse_wire import CodexSSEWire

            self.http_wire = CodexSSEWire(
                api_key=self.wire.api_key,
                account_id=self.wire.account_id,
                base_url=self.wire.base_url,
                originator=self.wire.originator,
                client_version=self.wire.client_version,
            )
        self._file_inputs = DocumentInputRecovery()

    async def complete(self, request: Request) -> Response:
        """Run one call and return the assembled response."""
        events = self._events(request, listened=False)
        return materialize_response(iter([e async for e in events]), request)

    def stream(self, request: Request) -> AsyncGenerator[Any, None]:
        """Run one call on the owner loop, yielding lm15 stream events to a listener."""
        return self._events(request, listened=True)

    async def _events(self, request: Request, *, listened: bool) -> AsyncGenerator[Any, None]:
        events: AsyncStreamQueue[Any] = AsyncStreamQueue()
        key = _driven_key(conversation_key(self.model))
        future = StreamProducer(_OWNER.loop(), lambda: self._call(request, key, events))
        outcome = CallOutcome(_RETRY_LOG, request, listened=listened)
        try:
            while True:
                item = await future.receive(events.get())
                if item is _END:
                    outcome.ended()
                    break
                outcome.saw(item)
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            outcome.close()
            if not future.done():
                future.cancel()
            await future.retire()

    async def aclose(self) -> None:
        """Nothing to release per engine: sockets belong to their conversations."""

    async def _call(self, request: Request, key: tuple[str, ...] | None, out: StreamSink) -> None:
        try:
            from clio_agent.grants.remote_broker import (  # noqa: PLC0415
                get_active_remote_grant_session,
            )

            remote = get_active_remote_grant_session()
            if remote is not None and remote.covers_provider("codex"):
                from clio_agent.providers.codex.credentials import (  # noqa: PLC0415
                    CodexCredentialMissingError,
                    remote_grant_codex_credential,
                )

                try:
                    remote_grant_codex_credential()
                except CodexCredentialMissingError as exc:
                    raise AuthError(str(exc), provider="codex") from exc
            _check_media(request)  # typed refusal of oversized attachments before any send
            request = _with_reasoning_summary(request)
            request = _with_optional_tool_arguments(request)
            request = self._file_inputs.prepare(request)
            try:
                await self._send(request, key, out)
            except FilePreparationUnsupportedError:
                # A changed input, once, before output; never replay model actions.
                self._file_inputs.reject(request)
                if key is not None:
                    await _drop(key)
                logger.warning(
                    "codex native file refused reason=codex_file_preparation_unsupported"
                )
                report_file_recovery()
                await self._send(self._file_inputs.prepare(request), key, out)
        except BaseException as exc:  # noqa: BLE001 - surfaced on the caller's loop
            if key is not None:
                await _drop(key)
            out.put(exc)
        finally:
            out.put(_END)

    async def _send(self, request: Request, key: tuple[str, ...] | None, out: StreamSink) -> None:
        if self.http:
            await self._http(request, out)
        else:
            await self._run(request, key, out)

    async def _run(self, request: Request, key: tuple[str, ...] | None, out: StreamSink) -> None:
        # The backend takes the bare model id, whatever the dspy.LM model string is.
        request = dataclasses.replace(request, model=self.model)
        prepared = prepare_request(self.wire, request)
        body = prepared.body
        items = prepared.items
        live, first_new, reason = _plan(key, request, prepared)
        frame = body
        if live is not None and first_new is not None:
            frame = {**body, "input": items[first_new:]}
            frame["previous_response_id"] = live.response_id
        socket = live.socket if live is not None else await _connect(prepared.headers, key)
        _audit(key, self.model, request, live is not None, reason, len(frame.get("input") or []))
        try:
            response_id, reply_calls = await _exchange(
                self.wire, request, socket, frame, out, kept=live is not None
            )
        except (_ContinuationLost, _ConnectionLost):
            # The backend no longer holds the previous response, or the kept socket was
            # found closed (a service restart, an idle-closed socket) -- nothing was
            # streamed: resend in full on a fresh socket, typed. A fresh socket that
            # drops is DSPy's retry (CodexStreamDroppedError), never another resend here.
            _close_soon(socket)
            socket = await _connect(prepared.headers, key)
            _audit(key, self.model, request, False, "session_evicted", len(items))
            response_id, reply_calls = await _exchange(
                self.wire, request, socket, body, out, kept=False
            )
        if key is None:
            await socket.close()
            return
        with _CONVERSATIONS_LOCK:
            _CONVERSATIONS[key] = _Conversation(
                socket=socket,
                system=prepared.system,
                tools=prepared.tools,
                held=len(request.messages),
                sent_items=len(items),
                digest=prepared.digest_at(len(items)),
                response_id=response_id,
                reply_calls=reply_calls,
                opened_at=live.opened_at if live is not None else time.monotonic(),
            )

    async def _http(self, request: Request, out: StreamSink) -> None:
        """One stateless HTTP call (lm15's own transport), events forwarded as they come."""
        from dspy.lm15 import RateLimitError  # noqa: PLC0415

        wire = self.http_wire
        if wire is None:
            raise RuntimeError("The Codex HTTP transport was not initialized")
        output_started = False
        try:
            assembler = ToolCallAssembler()
            async with contextlib.aclosing(
                wire.stream(dataclasses.replace(request, model=self.model))
            ) as events:
                async for event in events:
                    for assembled in assembler.stream((event,)):
                        if assembled.type == "error" and not output_started:
                            if is_file_preparation_refusal(request, assembled.error.message or ""):
                                raise FilePreparationUnsupportedError(assembled.error.message)
                        output_started |= assembled.type == "delta"
                        out.put(assembled)
        except RateLimitError as exc:
            if exc.provider_code in c.USAGE_LIMIT_CODES:
                raise CodexPlanLimitError(str(exc)) from exc
            raise
        except FilePreparationUnsupportedError:
            raise
        except Exception as exc:  # noqa: BLE001 - translate only this explicit input refusal
            if not output_started and is_file_preparation_refusal(request, str(exc)):
                raise FilePreparationUnsupportedError(str(exc)) from exc
            raise


class CodexDirectEngine(AsyncCodexDirectEngine):
    """Sync twin: the same owner-loop call, consumed on the calling thread."""

    def complete(self, request: Request) -> Response:  # type: ignore[override]
        return materialize_response(self._sync_events(request, listened=False), request)

    def stream(self, request: Request) -> Iterator[Any]:  # type: ignore[override]
        return self._sync_events(request, listened=True)

    def _sync_events(self, request: Request, *, listened: bool) -> Iterator[Any]:
        events: queue.SimpleQueue[Any] = queue.SimpleQueue()
        asyncio.run_coroutine_threadsafe(
            self._call(request, _driven_key(conversation_key(self.model)), events), _OWNER.loop()
        )
        outcome = CallOutcome(_RETRY_LOG, request, listened=listened)
        try:
            while True:
                item = events.get()
                if item is _END:
                    outcome.ended()
                    return
                outcome.saw(item)
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            outcome.close()

    def close(self) -> None:
        """Nothing to release per engine."""


def default_wire() -> Any:
    """lm15's Codex LM on clio's sign-in (a fresh token per call), else the CLI login.

    The CLI login is ``$CODEX_HOME/auth.json`` (default ``~/.codex``), resolved by
    :func:`~clio_agent.providers.codex.credentials.codex_cli_auth_path` -- lm15's own
    default path ignores ``CODEX_HOME``, so the path is always passed explicitly.
    """
    from dspy.lm15 import OpenAICodexLM  # noqa: PLC0415

    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        get_active_remote_grant_session,
    )
    from clio_agent.providers.codex.credentials import (  # noqa: PLC0415
        CodexCredentialStore,
        codex_cli_auth_path,
        remote_grant_codex_credential,
    )

    remote = get_active_remote_grant_session()
    if remote is not None and remote.covers_provider("codex"):
        _, account_id = remote_grant_codex_credential()
        return OpenAICodexLM(
            api_key=lambda: remote_grant_codex_credential()[0],
            account_id=account_id,
            originator=c.ORIGINATOR,
        )

    store = CodexCredentialStore()
    credential = store.load()
    if credential is None:
        return OpenAICodexLM.from_codex_cli(
            auth_path=codex_cli_auth_path(), originator=c.ORIGINATOR
        )
    return OpenAICodexLM(
        api_key=lambda: store.get_valid_credential().access_token,
        account_id=credential.account_id,
        originator=c.ORIGINATOR,
    )


def close_all() -> int:
    """Close kept sockets concurrently under one shutdown bound; return their count."""
    with _CONVERSATIONS_LOCK:
        conversations = list(_CONVERSATIONS.values())
        _CONVERSATIONS.clear()
    if conversations:
        close_kept_sockets([conversation.socket for conversation in conversations], _OWNER.loop())
    return len(conversations)


def _plan(
    key: tuple[str, ...] | None, request: Request, prepared: PreparedRequest
) -> tuple[_Conversation | None, int | None, str | None]:
    """``(kept conversation, first new item, None)`` to continue, or ``(None, None, why)``."""
    if key is None:
        return None, None, None
    with _CONVERSATIONS_LOCK:
        live = _CONVERSATIONS.pop(key, None)
        pending = _RESETS.pop(key, None)
    if pending is not None:
        if live is not None:
            _close_soon(live.socket)
        return None, None, pending
    if live is None:
        return None, None, "first_call"
    if live.expired(time.monotonic()):
        _close_soon(live.socket)
        return None, None, "session_evicted"
    first_new = continuation(live, request, prepared)
    if first_new is None:
        _close_soon(live.socket)
        return None, None, "prefix_mismatch"
    live.used_at = time.monotonic()
    return live, first_new, None


# Which conversations each per-forward stateful scope drove, and the typed reason the
# next call of a conversation an ARC op reset must report.
_FORWARDS: dict[str, set[tuple[str, ...]]] = {}
_RESETS: dict[tuple[str, ...], str] = {}


def _driven_key(key: tuple[str, ...] | None) -> tuple[str, ...] | None:
    """Note that the active forward drives ``key`` (on the caller's thread: the owner
    loop does not see the forward's context)."""
    forward = active_stateful_scope()
    if key is not None and forward is not None:
        with _CONVERSATIONS_LOCK:
            _FORWARDS.setdefault(forward, set()).add(key)
    return key


class _ScopeParticipant:
    """An ARC op on a forward resets every conversation that forward drove."""

    def mark_reset(self, scope_token: str, reason: str = "ops_reset") -> None:
        stateful_reset_payload(reason)  # a typo is a ValueError, never a silent reason
        with _CONVERSATIONS_LOCK:
            keys = set(_FORWARDS.get(scope_token, set()))
            dropped = [_CONVERSATIONS.pop(key, None) for key in keys]
            for key in keys:
                _RESETS[key] = reason
        loop = _OWNER.loop()
        for conversation in dropped:
            if conversation is not None:
                asyncio.run_coroutine_threadsafe(conversation.socket.close(), loop)

    def release(self, scope_token: str) -> None:
        with _CONVERSATIONS_LOCK:
            _FORWARDS.pop(scope_token, None)


register_scope_registry(_ScopeParticipant())


async def _connect(headers: dict[str, str], key: tuple[str, ...] | None) -> Any:
    session = "::".join(key[:2]) if key is not None else uuid.uuid4().hex
    ws_headers = {
        k: v for k, v in headers.items() if k.lower() not in {"content-type", "openai-beta"}
    }
    ws_headers["OpenAI-Beta"] = c.OPENAI_BETA_WEBSOCKETS
    ws_headers["session-id"] = session
    try:
        return await _open_socket(ws_headers)
    except websockets.InvalidStatus as exc:
        status = exc.response.status_code
        body = bytes(exc.response.body or b"").decode("utf-8", "replace")
        if status == 401:
            raise AuthError(f"Codex rejected the sign-in (HTTP 401): {body[:300]}") from exc
        if is_usage_limit_body(body):
            raise CodexPlanLimitError(body[:500], status_code=status) from exc
        raise ServerError(f"Codex WebSocket handshake failed (HTTP {status})") from exc
    # Typed so DSPy retries them; a lasting failure reaches the user in plain words.
    except TimeoutError as exc:
        raise ProviderTimeoutError(
            "Codex is slow or unresponsive: it did not answer the connection within "
            f"{c.WS_CONNECT_TIMEOUT_S:g} s, nor within {c.WS_CONNECT_RETRY_TIMEOUT_S:g} s "
            "on a retry"
        ) from exc
    except OSError as exc:
        raise TransportError(f"Could not connect to Codex: {exc}") from exc


async def _open_socket(ws_headers: dict[str, str]) -> Any:
    """Open the socket; a handshake that times out is retried once with a longer bound."""
    try:
        return await _open_socket_within(ws_headers, c.WS_CONNECT_TIMEOUT_S)
    except TimeoutError:
        logger.warning(
            "codex websocket open slow reason=codex_ws_open_slow_retrying timeout_s=%g "
            "retry_timeout_s=%g",
            c.WS_CONNECT_TIMEOUT_S,
            c.WS_CONNECT_RETRY_TIMEOUT_S,
        )
    return await _open_socket_within(ws_headers, c.WS_CONNECT_RETRY_TIMEOUT_S)


async def _open_socket_within(ws_headers: dict[str, str], open_timeout: float) -> Any:
    return await websockets.connect(
        c.CODEX_WS_URL,
        additional_headers=ws_headers,
        open_timeout=open_timeout,
        ping_interval=c.WS_PING_INTERVAL_S,
        ping_timeout=c.WS_PING_TIMEOUT_S,
    )


async def _exchange(
    wire: Any,
    request: Request,
    socket: Any,
    frame: dict[str, Any],
    out: StreamSink,
    *,
    kept: bool,
) -> tuple[str, tuple[str, ...]]:
    """Send one ``response.create`` frame; forward parsed events; return the response id
    and the call ids of the reply's function calls.

    Writes the same per-call audit rows as Claude Code (``provider.call_started``,
    the first streamed event, ``provider.call_usage`` with cached input).

    Raises:
        _ConnectionLost: ``socket`` is a ``kept`` one that closed before any event of
            the reply was forwarded (the caller resends in full on a fresh socket).
        CodexStreamDroppedError: Any other close before the response completed: DSPy
            retries the call (a full send) unless the caller already saw output.
    """
    call_id, call_index = uuid.uuid4().hex, _next_call_index()
    emit_call_started(
        call_id=call_id,
        call_index=call_index,
        model=str(frame.get("model") or ""),
        prompt=json.dumps(frame.get("input") or []),
    )
    streamed: list[bool] = []  # set once any event of the reply reached the caller
    try:
        return await _stream(wire, request, socket, frame, out, call_id, call_index, streamed)
    except FilePreparationUnsupportedError:
        await socket.close()
        raise
    except websockets.ConnectionClosed as exc:
        if kept and not streamed:
            raise _ConnectionLost from exc
        reason = f"code {exc.rcvd.code}: {exc.rcvd.reason}" if exc.rcvd else "no close frame"
        when = "during the reply" if streamed else "before replying"
        raise CodexStreamDroppedError(
            f"Codex closed the connection {when} ({reason}); please try again"
        ) from exc


async def _stream(
    wire: Any,
    request: Request,
    socket: Any,
    frame: dict[str, Any],
    out: StreamSink,
    call_id: str,
    call_index: int,
    streamed: list[bool],
) -> tuple[str, tuple[str, ...]]:
    """The body of :func:`_exchange`: send the frame and forward the reply's events."""
    first = True
    output_started = False
    usage: Any = None
    calls: list[str] = []
    tool_calls = ToolCallAssembler()
    await socket.send(json.dumps({"type": "response.create", **frame}))
    async for raw in socket:
        payload = json.loads(raw)
        kind = str(payload.get("type") or "")
        if kind == "codex.rate_limits":
            record_codex_event(payload)
        if kind in {"error", "response.failed"} and _error_code(payload) == (
            c.PREVIOUS_RESPONSE_NOT_FOUND_CODE
        ):
            raise _ContinuationLost
        parsed: Any = None
        if kind in {"error", "response.failed"}:
            message = _error_message(payload)
            if not output_started and is_file_preparation_refusal(request, message):
                raise FilePreparationUnsupportedError(message)
            if is_usage_limit_error(payload):
                # The account's plan window is exhausted: terminal, never retried.
                raise CodexPlanLimitError(
                    message, code=_error_code(payload), resets_at=usage_limit_resets_at(payload)
                )
            failure = terminal_error(wire, request, payload)
            if isinstance(failure, CodexTransientStreamError):
                raise failure  # an overload / unknown code: DSPy retries it
            parsed = [failure]  # lm15's typed error (lm15 parses no response.failed)
        if kind == "response.output_item.done":
            calls.extend(c for c in _call_ids([payload.get("item")]) if c not in calls)
            emit_completed_tool_call(
                call_index=call_index, payload=payload, streamed_arguments=tool_calls.arguments
            )
        if parsed is None:
            parsed = tool_calls.parse(wire, request, _WireEvent(event=kind, data=raw))
        for event in parsed:
            output_started |= event.type == "delta"
            if first and event.type == "delta":
                first = False
                emit_raw_event(
                    call_index=call_index,
                    event_index=1,
                    source_channel=str(getattr(event.delta, "type", "")),
                    text="",
                    raw_event_type=kind,
                )
            if event.type == "end":
                usage = event.usage
            streamed[:] = [True]
            out.put(event)
        if kind in _TERMINAL:
            emit_call_usage(
                call_id=call_id,
                call_index=call_index,
                model=str(frame.get("model") or ""),
                usage=_usage_row(usage),
                output_chars=0,
            )
            response = payload.get("response") or {}
            calls.extend(c for c in _call_ids(response.get("output") or []) if c not in calls)
            return str(response.get("id") or ""), tuple(calls)
    raise ServerError("codex direct: the WebSocket closed before the response completed")


_CALL_INDEX_LOCK = threading.Lock()
_CALL_INDEX = 0


def _next_call_index() -> int:
    global _CALL_INDEX  # noqa: PLW0603
    with _CALL_INDEX_LOCK:
        _CALL_INDEX += 1
        return _CALL_INDEX


class _ContinuationLost(Exception):
    """The backend no longer holds ``previous_response_id`` (before any event)."""


class _ConnectionLost(Exception):
    """A kept WebSocket closed before any event of the reply was forwarded."""


async def _drop(key: tuple[str, ...]) -> None:
    with _CONVERSATIONS_LOCK:
        live = _CONVERSATIONS.pop(key, None)
    if live is not None:
        await live.socket.close()


def _close_soon(socket: Any) -> None:
    asyncio.get_running_loop().create_task(socket.close())


def _audit(
    key: tuple[str, ...] | None,
    model: str,
    request: Request,
    delta: bool,
    reason: str | None,
    sent_items: int,
) -> None:
    """One ``provider.stateful`` audit row per call inside an agent loop."""
    from clio_agent.runtime.stream_audit import stream_audit, stream_audit_enabled  # noqa: PLC0415

    if key is None or not stream_audit_enabled():
        return
    row: dict[str, Any] = {
        "provider": "codex_direct",
        "transport": "websocket",
        "model": f"codex_direct/{model}",
        "stateful_mode": "delta" if delta else "full",
        "total_messages": len(request.messages),
        "sent_items": sent_items,
        "conversation": "::".join(key[:2]),
    }
    if reason is not None:
        row.update(stateful_reset_payload(reason))
    stream_audit("provider.stateful", **row)
