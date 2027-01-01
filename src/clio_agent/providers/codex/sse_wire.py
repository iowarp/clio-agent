"""Codex's native lm15 HTTP SSE wire against ``https://api.openai.com/v1/responses``.

DSPy 3.4's ``AsyncOpenAILM`` builds standard OpenAI Responses payloads and
parses the SSE event stream. This subclass enforces the ChatGPT plan usage wire
contract before any network I/O:

* ``base_url`` defaults to ``https://api.openai.com/v1``.
* ``store`` defaults to ``False`` (an explicit ``store=True`` is rejected).
* ``instructions`` is always sent as a top-level string (never as a system item
  in ``input``).
* Every outgoing payload is checked with :func:`validate_codex_payload`.
* Outgoing headers are strictly ``Authorization: Bearer <token>`` and
  ``Content-Type: application/json``.
* The SSE parser enforces CLIO's operator-configurable byte ceiling.
* A failure inside the stream, and a stream that closes before the response completed, are
  typed by :mod:`~clio_agent.providers.codex.stream_errors`.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import AsyncIterator
from importlib import import_module
from typing import Any, TypeAlias

from dspy.lm15 import (
    AsyncOpenAILM,
    ProviderError,
    Request,
    StreamDeltaEvent,
    StreamEndEvent,
    StreamErrorEvent,
    StreamStartEvent,
    TransportError,
)

from clio_agent import conf
from clio_agent.providers.codex import constants as c
from clio_agent.providers.codex.stream_errors import CodexStreamDroppedError, terminal_error
from clio_agent.providers.codex.wire_validation import validate_codex_payload
from clio_agent.providers.usage.capture import record_codex_headers

StreamEvent: TypeAlias = StreamStartEvent | StreamDeltaEvent | StreamEndEvent | StreamErrorEvent
# Keep private SDK hooks in this one pinned boundary, rather than importing
# private subpackages into DSPy's untyped public package graph during analysis.
_sdk = import_module("dspy._vendor.lm15.providers.async_base")


def sse_limit() -> int:
    """Resolve the Codex HTTP line ceiling; a larger line also raises the event ceiling."""
    limit = conf.resolve(
        "lm15.sse_limit", env="CLIO_LM15_SSE_LIMIT", default=1_048_576, cast=conf.as_int
    )
    if limit < 1:
        raise ValueError("lm15.sse_limit must be a positive byte count")
    return limit


#: The frames that end a response some other way than ``response.completed``.
_FAILED = frozenset({"error", "response.error", "response.failed"})
_INCOMPLETE = "response.incomplete"


def _frame(raw: Any) -> dict[str, Any]:
    """The JSON object of one SSE event (empty for the bare ``[DONE]`` terminator)."""
    if not raw.data or raw.data == "[DONE]":
        return {}
    payload = json.loads(raw.data)
    return payload if isinstance(payload, dict) else {}


def _extract_item_text(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return ""


class CodexSSEWire(AsyncOpenAILM):
    """OpenAI Responses SSE wire for ChatGPT plan usage with strict validation."""

    def __init__(self, *args: Any, base_url: str = c.OPENAI_API_BASE, **kwargs: Any) -> None:
        super().__init__(*args, base_url=base_url, **kwargs)

    def _prepare(self, request: Request) -> Request:
        """Default ``store=False`` when unset; preserve an explicit caller value for validation."""
        if request.config.store is None:
            return dataclasses.replace(
                request,
                config=dataclasses.replace(request.config, store=False),
            )
        return request

    def _finalize(self, req: Any, request: Request) -> Any:
        """Normalize ``instructions``, validate payload, and strip to the two allowed headers."""
        raw_body = req.body.decode("utf-8") if isinstance(req.body, bytes) else str(req.body)
        payload = json.loads(raw_body)
        if not isinstance(payload, dict):
            raise ValueError("Codex Responses API request body must be a JSON object")

        if "instructions" not in payload:
            if request.system:
                input_items = payload.get("input")
                if (
                    isinstance(input_items, list)
                    and input_items
                    and isinstance(input_items[0], dict)
                    and input_items[0].get("role") == "system"
                    and _extract_item_text(input_items[0]) == request.system
                ):
                    input_items.pop(0)
                payload["instructions"] = request.system
            else:
                payload["instructions"] = ""

        validate_codex_payload(payload)

        auth_val = ""
        for key, value in req.headers:
            if key.lower() == "authorization":
                auth_val = value
                break
        if not auth_val and self.api_key:
            token = self.api_key() if callable(self.api_key) else self.api_key
            if token:
                auth_val = f"Bearer {token}"

        headers = [
            ("Authorization", auth_val),
            ("Content-Type", "application/json"),
        ]
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return dataclasses.replace(req, headers=headers, body=body)

    def build_request(self, request: Request, *, stream: bool = True) -> Any:
        """Build and validate the exact wire request before network submission."""
        prepared = self._prepare(request)
        req = self._inner.build_request(prepared, stream=stream)
        return self._finalize(req, prepared)

    async def _astream(self, request: Request) -> AsyncIterator[StreamEvent]:
        prepared = self._prepare(request)
        async for event in super()._astream(prepared):
            yield event

    async def _stream_raw(
        self, request: Request, req: object | None = None
    ) -> AsyncIterator[StreamEvent]:
        limit = sse_limit()  # Reject an invalid policy before transport submission.
        prepared = self._prepare(request)
        if req is None:
            req = await self._build(self._inner.build_request, prepared, stream=True)
        final_req = self._finalize(req, prepared)
        try:
            async with self.transport.stream(final_req) as response:
                record_codex_headers(response.headers)
                if response.status >= 400:
                    body = await response.read()
                    error = self._inner.normalize_error(
                        response.status, body.decode("utf-8", errors="replace")
                    )
                    _sdk._attach_error_metadata(error, response.headers)
                    raise error
                over = False
                try:
                    async for raw in _sdk.aparse_sse(
                        _sdk._aiter_lines(response),
                        max_line_bytes=limit,
                        max_event_bytes=max(limit, 1024 * 1024),
                    ):
                        frame = _frame(raw)
                        if frame.get("type") in _FAILED:
                            failed = terminal_error(self._inner, prepared, frame)
                            yield _sdk._stream_error_metadata(failed, response.headers)
                            return
                        over |= frame.get("type") == _INCOMPLETE
                        for event in self._inner.parse_stream_events(prepared, raw):
                            if event is not None:
                                over |= event.type == "end"
                                yield _sdk._stream_error_metadata(event, response.headers)
                except _sdk.NetworkTransportError as error:
                    raise CodexStreamDroppedError(str(error)) from error
                except ProviderError as error:
                    _sdk._attach_error_metadata(error, response.headers)
                    raise
                if not over:
                    raise CodexStreamDroppedError(
                        "Codex closed the connection before the reply was complete"
                    )
        except _sdk.NetworkTransportError as error:
            raise TransportError(str(error)) from error
