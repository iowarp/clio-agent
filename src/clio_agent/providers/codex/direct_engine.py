"""Codex direct as a DSPy 3.4 engine: single-transport HTTP SSE over ``/v1/responses``.

Sends validated OpenAI Responses API payloads to
``POST https://api.openai.com/v1/responses`` through
:class:`~clio_agent.providers.codex.sse_wire.CodexSSEWire`. History is resent
each turn (``store=False``, ``stream=True``, no WebSockets, no server-side
continuation).

Auth is obtained per call from :func:`clio_agent.vault.get_vault` with a
5-minute minimum remaining lifetime. An HTTP 401 reports the rejection to the
vault (:meth:`~clio_agent.vault.Vault.rejected`); if the credential is
self-renewing (``Upkeep.ITSELF``) and no output has started yet, the engine
re-acquires once (triggering single-flight refresh) and retries the request once.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import queue
import threading
import uuid
from collections.abc import AsyncGenerator, Iterator
from datetime import timedelta
from typing import Any

from clio_schemas.vault import (
    Bearer,
    Credential,
    CredentialExpired,
    CredentialMissing,
    SignInRequired,
    Upkeep,
)
from dspy.lm15 import (
    AuthError,
    RateLimitError,
    Request,
    Response,
    materialize_response,
)

from clio_agent.providers.codex import constants as c
from clio_agent.providers.codex.audit import (
    emit_call_started,
    emit_call_usage,
    emit_raw_event,
)
from clio_agent.providers.codex.audit import usage_row as _usage_row
from clio_agent.providers.codex.errors import CodexPlanLimitError
from clio_agent.providers.codex.file_inputs import (
    DocumentInputRecovery,
    FilePreparationUnsupportedError,
    is_file_preparation_refusal,
    report_file_recovery,
)
from clio_agent.providers.codex.request_options import PreparedRequest, prepare_request
from clio_agent.providers.codex.sse_wire import CodexSSEWire
from clio_agent.providers.codex.stream_errors import CallOutcome, RetryLog
from clio_agent.providers.codex.stream_tool_calls import ToolCallAssembler
from clio_agent.providers.codex.wire_validation import (
    _check_media as _check_media,
)
from clio_agent.providers.codex.wire_validation import (
    _with_optional_tool_arguments as _with_optional_tool_arguments,
)
from clio_agent.providers.codex.wire_validation import (
    _with_reasoning_summary as _with_reasoning_summary,
)
from clio_agent.providers.stream_queue import AsyncStreamQueue, StreamProducer, StreamSink
from clio_agent.vault import get_vault

__all__ = [
    "AsyncCodexDirectEngine",
    "CodexDirectEngine",
    "PreparedRequest",
    "close_all",
    "default_wire",
    "prepare_request",
]

_END = object()
_MIN_CREDENTIAL_LIFE = timedelta(minutes=5)

logger = logging.getLogger(__name__)
_RETRY_LOG = RetryLog()

_CALL_INDEX_LOCK = threading.Lock()
_CALL_INDEX = 0


def _next_call_index() -> int:
    global _CALL_INDEX  # noqa: PLW0603
    with _CALL_INDEX_LOCK:
        _CALL_INDEX += 1
        return _CALL_INDEX


class _Owner:
    """Daemon event loop bridging sync callers onto the async SSE stream."""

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


def _acquire_credential() -> Credential:
    """Fetch a Codex credential with >= 5 minutes remaining, mapping vault errors to AuthError."""
    try:
        return get_vault().get(c.PROVIDER_ID, min_life=_MIN_CREDENTIAL_LIFE)
    except (CredentialMissing, CredentialExpired, SignInRequired) as exc:
        raise AuthError(str(exc), provider=c.PROVIDER_ID) from exc


def _bearer_token(cred: Credential) -> str:
    if isinstance(cred.secret, Bearer):
        return cred.secret.token
    token = getattr(cred.secret, "token", "")
    if not isinstance(token, str) or not token:
        raise AuthError("Stored Codex credential has no bearer token", provider=c.PROVIDER_ID)
    return token


def _is_401(exc: AuthError) -> bool:
    return getattr(exc, "status", None) == 401 or getattr(exc, "status_code", None) == 401


def default_wire() -> CodexSSEWire:
    """Construct a ``CodexSSEWire`` carrying a live bearer token from the token vault."""
    cred = _acquire_credential()
    return CodexSSEWire(api_key=_bearer_token(cred), base_url=c.OPENAI_API_BASE)


def close_all() -> int:
    """No-op shutdown hook retained for process-tree teardown compatibility."""
    return 0


class AsyncCodexDirectEngine:
    """Async Codex Responses API engine over HTTP SSE."""

    supports_function_calling = True
    supports_reasoning = True

    def __init__(
        self,
        model: str,
        *,
        wire: Any | None = None,
        http: bool | Any = True,
        http_wire: Any | None = None,
    ) -> None:
        self.model = model
        self.http = True
        injected: Any | None = http_wire
        if injected is None and wire is not None:
            injected = wire
        elif injected is None and not isinstance(http, bool) and http is not None:
            injected = http
        self._injected_wire = injected
        self.wire = injected
        self.http_wire = injected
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
        future = StreamProducer(_OWNER.loop(), lambda: self._call(request, events))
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
        """Nothing to release per engine: each turn uses stateless HTTP SSE."""

    async def _call(self, request: Request, out: StreamSink) -> None:
        try:
            _check_media(request)
            request = _with_reasoning_summary(request)
            request = _with_optional_tool_arguments(request)
            request = self._file_inputs.prepare(request)
            try:
                await self._http(request, out)
            except FilePreparationUnsupportedError:
                self._file_inputs.reject(request)
                logger.warning(
                    "codex native file refused reason=codex_file_preparation_unsupported"
                )
                report_file_recovery()
                await self._http(self._file_inputs.prepare(request), out)
        except BaseException as exc:  # noqa: BLE001 - surfaced on the caller's loop
            out.put(exc)
        finally:
            out.put(_END)

    async def _http(self, request: Request, out: StreamSink) -> None:
        """Run one HTTP SSE call against ``https://api.openai.com/v1/responses``."""
        target_request = dataclasses.replace(request, model=self.model)

        for attempt in range(2):
            cred: Credential | None = None
            if self._injected_wire is not None:
                wire = self._injected_wire
            else:
                cred = _acquire_credential()
                wire = CodexSSEWire(
                    api_key=_bearer_token(cred),
                    base_url=c.OPENAI_API_BASE,
                )

            call_id, call_index = uuid.uuid4().hex, _next_call_index()
            emit_call_started(
                call_id=call_id,
                call_index=call_index,
                model=self.model,
                prompt=str(request.system or ""),
            )
            output_started = False
            first_delta = True
            usage: Any = None

            try:
                assembler = ToolCallAssembler()
                async with contextlib.aclosing(wire.stream(target_request)) as events:
                    async for event in events:
                        for assembled in assembler.stream((event,)):
                            if assembled.type == "error" and not output_started:
                                err_code = getattr(assembled.error, "provider_code", None) or ""
                                if err_code in c.USAGE_LIMIT_CODES:
                                    raise CodexPlanLimitError(
                                        assembled.error.message or err_code,
                                        code=err_code,
                                    )
                                if is_file_preparation_refusal(
                                    request, assembled.error.message or ""
                                ):
                                    raise FilePreparationUnsupportedError(assembled.error.message)
                            if assembled.type == "delta":
                                output_started = True
                                if first_delta:
                                    first_delta = False
                                    emit_raw_event(
                                        call_index=call_index,
                                        event_index=1,
                                        source_channel=str(getattr(assembled.delta, "type", "")),
                                        text="",
                                        raw_event_type="delta",
                                    )
                            if assembled.type == "end":
                                usage = assembled.usage
                            out.put(assembled)
                emit_call_usage(
                    call_id=call_id,
                    call_index=call_index,
                    model=self.model,
                    usage=_usage_row(usage),
                    output_chars=0,
                )
                return
            except AuthError as exc:
                if _is_401(exc) and cred is not None:
                    get_vault().rejected(cred)
                    if cred.upkeep == Upkeep.ITSELF and not output_started and attempt == 0:
                        continue
                raise
            except RateLimitError as exc:
                if exc.provider_code in c.USAGE_LIMIT_CODES:
                    raise CodexPlanLimitError(str(exc), code=exc.provider_code) from exc
                raise
            except FilePreparationUnsupportedError:
                raise
            except Exception as exc:  # noqa: BLE001 - translate only explicit file refusal
                if not output_started and is_file_preparation_refusal(request, str(exc)):
                    raise FilePreparationUnsupportedError(str(exc)) from exc
                raise


class CodexDirectEngine(AsyncCodexDirectEngine):
    """Sync twin: runs the same HTTP SSE call on the owner loop."""

    def complete(self, request: Request) -> Response:  # type: ignore[override]
        return materialize_response(self._sync_events(request, listened=False), request)

    def stream(self, request: Request) -> Iterator[Any]:  # type: ignore[override]
        return self._sync_events(request, listened=True)

    def _sync_events(self, request: Request, *, listened: bool) -> Iterator[Any]:
        events: queue.SimpleQueue[Any] = queue.SimpleQueue()
        asyncio.run_coroutine_threadsafe(self._call(request, events), _OWNER.loop())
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
