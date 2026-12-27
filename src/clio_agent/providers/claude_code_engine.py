"""Claude Code as a DSPy 3.4 engine (``complete``/``stream`` over ``dspy.lm15.Request``).

The Claude Agent SDK is a provider only: one pooled client per GACT session
(:mod:`.claude_code_sessions`) answers one query at a time with Claude Code's own tools,
MCP servers, plugins and skills off (:func:`.claude_code_options.build_sdk_options`).
This engine carries the typed request across:

* **Text tool calls.** No native tools, so the request's tools and messages render as
  text (:mod:`clio_agent.lm.engines.text_tools`) and the reply's one ``tool_calls``
  block comes back as typed calls. Images and documents (PDFs) ride as native content
  blocks next to the text.
* **One conversation per client.** Inside an agent loop the pooled client's
  conversation is kept (:mod:`.claude_code_conversation`): an append-only call sends
  only the new messages; anything else clears the CLI and sends in full, with a typed
  reset reason on the ``provider.stateful`` audit row. Calls outside a loop run on the
  session's side client.
* **Streaming.** Thinking deltas as thinking, text deltas held back at the tool-call
  block, then the calls, then usage (cache reads and writes included).
* **Errors.** Transport failures and timeouts raise ``dspy.lm15`` types, so DSPy owns
  retries; a refused sign-in, a rejected model and an exhausted plan raise clio's typed
  errors (never retried; the loop re-raises them as themselves). A CLI that compacts its
  own session (``compact_boundary``) refuses the call as a ``ContextLengthError`` with
  the CLI's numbers (audited ``provider.history_dropped``, reset ``provider_truncated``):
  the loop compacts clio's transcript and sends the step again, never over a history
  the CLI rewrote.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import re
import threading
import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import aclosing
from typing import Any

from dspy.lm15 import (
    ContextLengthError,
    DocumentPart,
    FunctionTool,
    ImagePart,
    Message,
    Request,
    Response,
    ServerError,
    StreamDeltaEvent,
    StreamEndEvent,
    StreamStartEvent,
    TextDelta,
    TextPart,
    ThinkingDelta,
    ThinkingPart,
    ToolCallDelta,
    ToolCallPart,
    Usage,
)
from dspy.lm15 import TimeoutError as LMTimeoutError

from clio_agent.lm.engines.conversations import conversation_key
from clio_agent.lm.engines.invoke_calls import (
    plain_call_tags,
    repeated_call_end,
    text_tool_protocol,
    writing_past_block,
)
from clio_agent.lm.engines.text_tools import (
    FENCE,
    INVALID_TOOL_CALL,
    ReplySplit,
    StreamSplitter,
    ToolSchemas,
    callable_tools,
    render_messages,
    render_system,
    split_reply,
    turn_reminder,
)
from clio_agent.providers import claude_code_bridge as _bridge
from clio_agent.providers.claude_code_audit import emit_call_started, emit_call_usage
from clio_agent.providers.claude_code_clear import side_key
from clio_agent.providers.claude_code_conversation import Send, plan, record_sent
from clio_agent.providers.claude_code_conversation import reset as reset_conversation
from clio_agent.providers.claude_code_cwd import session_cwd
from clio_agent.providers.claude_code_expiry import (
    ClaudeCodeIdleTimeout,
    StreamSilence,
    stall_first_wait_s,
)
from clio_agent.providers.claude_code_lifecycle import DEAD_ENTRY_MARKER
from clio_agent.providers.claude_code_multimodal import native_blocks
from clio_agent.providers.claude_code_options import require_claude_agent_sdk, thinking_key
from clio_agent.providers.claude_code_output_progress import PROTOCOL_WORD as _PROTOCOL_WORD
from clio_agent.providers.claude_code_output_progress import FormattingProgress
from clio_agent.providers.claude_code_plan_limit import plan_limit_from_rate_limit_event
from clio_agent.providers.claude_code_result_errors import (
    ClaudeCodeStructuredOutputError,
    raise_classified_result_error,
    result_error_detail,
)
from clio_agent.providers.claude_code_sessions import (
    _STREAM_CLIENT_POOL,
    _active_gact_session_id,
    transient_transport_error_message,
    transient_transport_error_types,
)
from clio_agent.providers.claude_code_stall import _cancel_requested, _StallLadder
from clio_agent.providers.claude_code_stream_events import (
    note_redacted_thinking,
    stream_event_text,
    stream_event_thinking,
)
from clio_agent.providers.stateful_common import stateful_reset_payload
from clio_agent.providers.usage.capture import record_rate_limit_usage

__all__ = ["AsyncClaudeCodeEngine", "ClaudeCodeEngine"]


logger = logging.getLogger(__name__)

#: How often (in characters) a reply with a call block is checked for text past it.
_PAST_CALLS_STRIDE = 128
#: A reply's opening lines that are each blank or one protocol word.
_PROTOCOL_LINES = re.compile(r"(?:[ \t]*(?:_[a-z][a-z0-9_]*)?[ \t]*\r?\n)+")
#: A system message's envelope, not the numbers it reports.
_SYSTEM_MESSAGE_KEYS = frozenset({"type", "subtype", "session_id", "uuid"})


def _sdk_output_format(request: Request) -> dict[str, Any] | None:
    """Translate ``request.config.response_format`` into SDK ``output_format``.

    Only applied to non-tool requests (typed predictors); ordinary agent turns
    that carry CLIO tools keep the text-block tool protocol untouched.
    """
    if request.tools:
        return None
    rf = request.config.response_format
    if not isinstance(rf, dict) or rf.get("type") != "json_schema":
        return None
    schema = rf.get("schema")
    if not isinstance(schema, dict):
        nested = rf.get("json_schema")
        schema = nested.get("schema") if isinstance(nested, dict) else None
    if not isinstance(schema, dict):
        return None
    return {"type": "json_schema", "schema": schema}


class AsyncClaudeCodeEngine:
    """Async Claude Code engine (see the module docstring)."""

    supports_function_calling = True
    supports_reasoning = True
    supports_response_schema = True
    supported_params = frozenset({"response_format"})
    tool_protocol = "text_block"

    def __init__(
        self,
        model: str,
        *,
        thinking: dict[str, Any] | None = None,
        cwd: str | None = None,
        idle_timeout_s: float | None = None,
    ) -> None:
        self.model = model
        self.thinking = thinking
        self.cwd = cwd  # None: the session's workspace (claude_code_cwd)
        self.idle_timeout_s = idle_timeout_s

    def idle_timeout(self) -> float:
        """The first stall wait: silence this long starts a visible retry (#1577).

        The explicit bound when one was given, else ``limits.lm_stall_wait_s`` (30 s).
        Each later stall waits longer (:func:`.claude_code_expiry.stall_waits`); none
        fails the turn. The connect has its own progress-based bound.
        """
        if self.idle_timeout_s is not None:
            return self.idle_timeout_s
        return stall_first_wait_s()

    async def complete(self, request: Request) -> Response:
        """Run one query and return the assembled response."""
        return _assemble(request, [event async for event in self.stream(request)])

    async def stream(self, request: Request) -> AsyncGenerator[Any, None]:
        """Run one query, yielding lm15 stream events."""
        system = render_system(request.system, request.tools)
        cwd = self.cwd or session_cwd(_active_gact_session_id())
        identity = (self.model, cwd, thinking_key(self.thinking) or "")
        output_format = _sdk_output_format(request)
        kept = output_format is None and conversation_key(*identity) is not None
        async for event in self._query(
            request, system, cwd, identity, kept, output_format=output_format
        ):
            yield event

    async def aclose(self) -> None:
        """Nothing to release: the pooled clients belong to their GACT sessions."""

    async def _query(
        self,
        request: Request,
        system: str,
        cwd: str,
        identity: tuple[str, ...],
        kept: bool,
        *,
        output_format: dict[str, Any] | None = None,
    ) -> AsyncGenerator[Any, None]:
        # The one SDK import seam: installs once when absent (joining any background
        # worker install via tool_install_lock), else a typed ClaudeCodeCLIUnavailableError.
        if importlib.util.find_spec("claude_agent_sdk") is None:
            logger.info("Preparing Claude Code support (waiting for install if in progress)...")
        await asyncio.to_thread(require_claude_agent_sdk)
        from clio_schemas.vault import (  # noqa: PLC0415
            CredentialExpired,
            CredentialMissing,
        )

        from clio_agent.vault import get_vault  # noqa: PLC0415

        vault_cred = None
        site_vault = bool(os.environ.get("CLIO_VAULT_DIR", "").strip())
        try:
            vault_cred = await asyncio.to_thread(get_vault().get, "claude_code")
        except CredentialExpired:
            _STREAM_CLIENT_POOL.release_all_nonblocking()
            raise
        except CredentialMissing:
            if site_vault:
                _STREAM_CLIENT_POOL.release_all_nonblocking()
                raise
            vault_cred = None
        gact_session = _active_gact_session_id()
        # One-shot calls run on the session's side client: never on an agent's conversation.
        pool_key = gact_session if kept else side_key(gact_session)
        entry = _STREAM_CLIENT_POOL.entry_for(session_id=pool_key, gact_session_id=pool_key)
        send = plan(entry, request, system, identity, kept=kept)
        body, blocks = _payload(request, send)  # typed refusal before any send
        session_id = send.handle or uuid.uuid4().hex
        _audit(send, self.model, len(request.messages), session_id, pool_key)
        call_index = _next_call_index()
        emit_call_started(
            call_id=send.call_id,
            call_index=call_index,
            model=self.model,
            transport="sdk",
            prompt=body,
        )
        available_tools = callable_tools(
            [tool.name for tool in request.tools if isinstance(tool, FunctionTool)]
        )
        schemas = ToolSchemas(
            {tool.name: tool.parameters for tool in request.tools if isinstance(tool, FunctionTool)}
        )

        def new_turn(sid: str) -> _Turn:
            return _Turn(
                self.model,
                call_index,
                sid,
                available_tools=available_tools,
                schemas=schemas,
                structured_output=output_format is not None,
            )

        turn = new_turn(session_id)
        yield StreamStartEvent(model=request.model)
        received = False
        dead_entry_retried = False
        stall = _StallLadder(self.idle_timeout())
        try:
            while True:
                try:
                    async with aclosing(
                        entry.stream(
                            payload=body,
                            native_blocks=blocks,
                            session_id=session_id,
                            idle_timeout=stall.wait_s,
                            on_construct=_STREAM_CLIENT_POOL.bump_construct,
                            model=self.model,
                            cwd=cwd,
                            thinking=self.thinking,
                            system_prompt=system,
                            output_format=output_format,
                            fresh=send.handle is None,
                            on_silence=stall.on_silence,
                        )
                    ) as messages:
                        async for message in messages:
                            if isinstance(message, StreamSilence):
                                stall.still_waiting(message)
                                continue
                            received = True
                            for out in turn.handle(message):
                                stall.observe(out)
                                yield out
                            if turn.protocol_error or turn.past_calls:
                                break
                    break
                except ClaudeCodeIdleTimeout as exc:
                    # Nothing of the reply is on screen yet: resend on a fresh client
                    # and wait longer. Never a fixed clock that fails the turn; the
                    # person sees each retry and can stop it.
                    if stall.shown or _cancel_requested():
                        raise
                    _reset(entry, send)
                    stall.resend(exc)
                    entry = _STREAM_CLIENT_POOL.entry_for(
                        session_id=pool_key, gact_session_id=pool_key
                    )
                    send = plan(entry, request, system, identity, kept=kept)
                    body, blocks = _payload(request, send)
                    session_id = send.handle or uuid.uuid4().hex
                    turn = new_turn(session_id)
                    received = False
                except RuntimeError as exc:
                    # The session's pooled entry was released (an abandoned stream, a
                    # turn-end release, the idle sweep) after this call took it and
                    # before anything was sent. Its typed error is retryable: take the
                    # session's fresh entry once and plan again against it (it holds
                    # no conversation, so the send is full). On the record, never silent.
                    if received or dead_entry_retried or DEAD_ENTRY_MARKER not in str(exc):
                        raise
                    dead_entry_retried = True
                    logger.info(
                        "claude_code query reconnected reason=dead_entry_reconnect "
                        "model=%s session=%s",
                        self.model,
                        gact_session,
                    )
                    entry = _STREAM_CLIENT_POOL.entry_for(
                        session_id=pool_key, gact_session_id=pool_key
                    )
                    send = plan(entry, request, system, identity, kept=kept)
                    body, blocks = _payload(request, send)
                    session_id = send.handle or session_id
        except TimeoutError as exc:  # typed by claude_code_expiry: connect vs stream idle
            _reset(entry, send)
            raise LMTimeoutError(f"{exc} (model={self.model})") from exc
        except transient_transport_error_types() as exc:
            _reset(entry, send)
            raise ServerError(
                transient_transport_error_message(
                    self.model, exc, call_index=call_index, stderr_tail=entry.stderr_ring.tail()
                )
            ) from exc
        except ContextLengthError:
            # Too long for the model, or the CLI compacted its own session: the loop
            # compacts clio's transcript and sends the step again on a fresh session.
            if send.kept:
                reset_conversation(
                    entry, "provider_truncated" if turn.provider_compacted else "provider_error"
                )
            raise
        except BaseException as exc:
            _reset(entry, send)
            if vault_cred is not None and (
                getattr(exc, "status_code", None) == 401
                or getattr(exc, "status", None) == 401
                or type(exc).__name__ in {"ClaudeCodeAuthError", "AuthenticationError"}
            ):
                await asyncio.to_thread(get_vault().rejected, vault_cred)
                _STREAM_CLIENT_POOL.release_all_nonblocking()
            raise
        finally:
            emit_call_usage(
                call_id=send.call_id,
                call_index=call_index,
                model=self.model,
                transport="sdk",
                usage=turn.usage,
                output_chars=turn.output_chars(),
            )
        closing = turn.finish(send.call_id)  # records this call's cost share
        stall.answered()
        if not send.kept:
            _forget_costs([session_id])  # a one-shot conversation is never continued
        elif turn.protocol_error:
            _reset(entry, send)
        elif turn.overran:
            reset_conversation(entry, "reply_past_calls")
        elif replaced := record_sent(entry, send, session_id, request, system):
            _forget_costs([replaced])  # the conversation it replaced is over
        for out in closing:
            yield out


def _payload(request: Request, send: Send) -> tuple[str, Any]:
    """The text body and native media blocks of ``send``'s messages."""
    body, media = render_messages(send.messages, media=(ImagePart, DocumentPart))
    if request.tools:
        body = f"{body}{chr(10) * 2}{turn_reminder()}"
    return body, native_blocks(media)


class ClaudeCodeEngine(AsyncClaudeCodeEngine):
    """Sync twin: drives the async query on this thread's private event loop."""

    def complete(self, request: Request) -> Response:  # type: ignore[override]
        return _assemble(request, list(self.stream(request)))

    def stream(self, request: Request) -> Iterator[Any]:  # type: ignore[override]
        loop = asyncio.new_event_loop()
        events = AsyncClaudeCodeEngine.stream(self, request)
        try:
            while True:
                try:
                    yield loop.run_until_complete(anext(events))
                except StopAsyncIteration:
                    return
        finally:
            loop.run_until_complete(events.aclose())
            loop.close()

    def close(self) -> None:
        """Nothing to release: the pooled clients belong to their GACT sessions."""


# --------------------------------------------------------------------------- #
# One SDK query -> lm15 events                                                #
# --------------------------------------------------------------------------- #
class _Turn:
    """Folds the SDK's messages into lm15 deltas, usage and the final reply."""

    #: Names the transport in this turn's own errors.
    label = "claude agent sdk"
    #: Anthropic usage: the SDK's ``input_tokens`` leaves out the cache read and written.
    input_excludes_cache = True

    def __init__(
        self,
        model: str,
        call_index: int = 0,
        session_id: str = "",
        *,
        available_tools: frozenset[str] = frozenset(),
        schemas: dict[str, Any] | None = None,
        structured_output: bool = False,
    ) -> None:
        self.model = model
        self.call_index = call_index
        self.session_id = session_id
        self.available_tools = available_tools
        self.schemas = schemas or {}
        self.structured_output_requested = structured_output
        self.has_structured_output = False
        self.structured_output: Any = None
        self.events = 0
        self.redacted_tokens = 0
        self.reply = ""
        self.fallback = ""
        self.usage: dict[str, Any] = {}
        self.stop_reason = ""
        self.assistant_error: str | None = None
        # The CLI compacted its own session (``compact_boundary``): its context no longer
        # matches clio-core's, so the call is refused typed and the conversation reset.
        self.provider_compacted = False
        # The model wrote on past its call block; the CLI's history holds the invented rest.
        self.overran = False
        invoke = text_tool_protocol() == "invoke"
        self._splitter = StreamSplitter(available_tools if invoke else ())
        # The reply went on past its first call block: the stream stops there, since
        # nothing past the block is ever the step's (``reply_past_calls``). Checked every
        # :data:`_PAST_CALLS_STRIDE` characters once a call block has begun.
        self.past_calls = False
        self._past_check_at = 0
        self.protocol_error: str | None = None
        self._progress = FormattingProgress(enabled=bool(available_tools))
        self._held = ""  # streamed text held back while it could still be non-progress
        self.dropped_word = ""  # one word written before the fence, not shown
        self._released = False  # whether any of this reply's text was released yet

    def handle(self, message: Any) -> list[Any]:
        if self.protocol_error:
            return []
        kind = type(message).__name__
        self.events += 1
        if kind == "StreamEvent":
            out: list[Any] = []
            thinking = stream_event_thinking(message.event)
            if thinking:
                out.append(StreamDeltaEvent(delta=ThinkingDelta(text=thinking, part_index=0)))
            else:
                # A redacted thinking delta has no text to stream: record it, typed.
                self.redacted_tokens = note_redacted_thinking(
                    message.event,
                    call_index=self.call_index,
                    event_index=self.events,
                    total=self.redacted_tokens,
                )
            text = stream_event_text(message.event)
            if text:
                if self.structured_output_requested:
                    # Structured output arrives on ResultMessage; hold streamed prose
                    # so _assemble never concatenates preamble/echoes onto the JSON.
                    self.reply += text
                else:
                    self._on_text(text, out)
            return out
        if kind == "AssistantMessage":
            self.assistant_error = getattr(message, "error", None) or self.assistant_error
            texts = [b.text for b in message.content if type(b).__name__ == "TextBlock"]
            if texts:
                self.fallback = "".join(texts)
            self._note_usage(message)
        elif kind == "ResultMessage":
            self._note_usage(message)
            if not self.fallback and getattr(message, "result", None):
                self.fallback = str(message.result)
            if getattr(message, "is_error", False):
                raise_classified_result_error(
                    message, model=self.model, assistant_error=self.assistant_error
                )
                raise ServerError(
                    f"claude agent sdk returned an error for model={self.model}: "
                    f"{result_error_detail(message)}"
                )
            if (
                self.structured_output_requested
                and getattr(message, "structured_output", None) is not None
            ):
                self.structured_output = message.structured_output
                self.has_structured_output = True
        elif kind == "RateLimitEvent":
            record_rate_limit_usage(message)
            plan_limit = plan_limit_from_rate_limit_event(message, model=self.model)
            if plan_limit is not None:
                raise plan_limit
        elif kind == "SystemMessage":
            if getattr(message, "subtype", "") == "compact_boundary":
                raise self._dropped_history(message)
        else:
            _audit_message("provider.message_unhandled", self.model, message)
        return []

    def _dropped_history(self, message: Any) -> ContextLengthError:
        """The typed refusal for a session the CLI compacted, with every number it gave.

        The CLI replaced clio's history with its own summary to fit the model's window, so
        a reply from it would not be the step's: the call is refused as a context limit,
        and the loop compacts clio's transcript and sends the step again.
        """
        self.provider_compacted = True
        data = getattr(message, "data", None)
        data = data if isinstance(data, dict) else {}
        meta = data.get("compact_metadata")
        meta = meta if isinstance(meta, dict) else data
        numbers = {
            key: value
            for key, value in meta.items()
            if key not in _SYSTEM_MESSAGE_KEYS and isinstance(value, int | str | float | bool)
        }
        _audit_message("provider.history_dropped", self.model, message, numbers)
        said = ", ".join(f"{key}={value}" for key, value in numbers.items())
        return ContextLengthError(
            "Claude Code compacted its own session to fit the model's context window "
            f"(compact_boundary{': ' + said if said else ''}; model={self.model})",
            provider="claude_code",
            provider_code="compact_boundary",
        )

    def _on_text(self, text: str, out: list[Any]) -> None:
        """Fold one streamed text delta: held back while undecided, split at the fence."""
        cutoff = self._progress.cutoff(text)
        if cutoff is not None:
            self.protocol_error = "formatting_only_repetition"
            self.reply = (self.reply + text[:cutoff])[:4096]
            self._held = ""  # never shown
            return
        self.reply += text
        if (
            self._splitter.stopped
            and self.available_tools
            and len(self.reply) >= self._past_check_at
        ):
            self._past_check_at = len(self.reply) + _PAST_CALLS_STRIDE
            if writing_past_block(self.reply, self.available_tools):
                self.past_calls = True
                logger.info(
                    "provider reply stopped past call block reason=reply_past_calls "
                    "model=%s chars=%d",
                    self.model,
                    len(self.reply),
                )
            elif (end := repeated_call_end(self.reply, self.available_tools)) is not None:
                # One identical call written over and over: stop at the last whole one.
                self.reply, self.past_calls = plain_call_tags(self.reply)[:end], True
                logger.info(
                    "provider reply stopped repeating one call reason=tool_calls_collapsed "
                    "model=%s chars=%d",
                    self.model,
                    end,
                )
        if self._progress.undecided:
            self._held += text
            return
        release, self._held = self._without_word_preamble(self._held, text), ""
        shown = self._splitter.push(release)
        if shown:
            out.append(StreamDeltaEvent(delta=TextDelta(text=shown, part_index=1)))

    def _without_word_preamble(self, held: str, text: str) -> str:
        """Text released to the splitter. In the reply's first release, opening lines of
        protocol words (``_projectid_placeholder`` a few times, then prose) and one such word
        right before the fence are not a preamble and are not shown."""
        release, first, self._released = held + text, not self._released, True
        if not first:
            return release
        if (lines := _PROTOCOL_LINES.match(release)) and "_" in lines.group():
            self.dropped_word, release = lines.group().strip(), release[lines.end() :]
        fence_at = release.find(FENCE)
        before = release[:fence_at].strip() if fence_at >= 0 else ""
        if _PROTOCOL_WORD.fullmatch(before):
            self.dropped_word = f"{self.dropped_word}\n{before}".strip()
            release = release[fence_at:]
        return release

    def _note_usage(self, message: Any) -> None:
        from clio_agent.providers.capabilities.dialects.claude_code import (  # noqa: PLC0415
            resolve_configured_model_id,
        )

        resolved_model = resolve_configured_model_id(self.model)
        if usage := _bridge.sdk_result_usage(
            message, model=self.model, resolved_model=resolved_model
        ):
            self.usage = usage
        if getattr(message, "stop_reason", None):
            self.stop_reason = str(message.stop_reason)

    def _end_usage(self) -> Usage:
        """The call's usage in lm15's convention for a provider not named ``anthropic``.

        lm15 and DSPy read ``input_tokens`` as the whole prompt, with the cache counts as
        parts of it (``prompt_tokens``, the context reading, the cost split). Anthropic
        reports the uncached rest only, so the cache read and written are added here.
        """
        cache_read = self.usage.get("cache_read_input_tokens")
        cache_write = self.usage.get("cache_creation_input_tokens")
        input_tokens = self.usage.get("input_tokens")
        if input_tokens is not None and self.input_excludes_cache:
            input_tokens = int(input_tokens) + int(cache_read or 0) + int(cache_write or 0)
        return Usage(
            input_tokens=input_tokens,
            output_tokens=self.usage.get("output_tokens"),
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
        )

    def output_chars(self) -> int:
        if self.has_structured_output:
            return len(json.dumps(self.structured_output, ensure_ascii=False))
        return len(self.reply)

    def finish(self, call_id: str) -> list[Any]:
        if self.structured_output_requested:
            return self._finish_structured_output(call_id)
        reply = self.reply or self.fallback
        # Some SDK routes return only an assembled AssistantMessage/ResultMessage.
        if not self.reply and self._progress.cutoff(reply) is not None:
            self.protocol_error = "formatting_only_repetition"
            reply = reply[:4096]
            self.fallback = reply
        if not self.protocol_error and self._progress.only_repeats():
            # A whole reply of one word repeated (``_call_placeholder`` twice) is not an
            # answer either; the model gets the same feedback instead of ending the turn.
            self.protocol_error = "formatting_only_repetition"
            reply = reply[:4096]
        if not reply.strip():
            raise ServerError(f"{self.label} returned empty content (model={self.model})")
        out: list[Any] = []
        if not self.reply and not self.protocol_error:
            shown = self._splitter.push(self.fallback)
            if shown:
                out.append(StreamDeltaEvent(delta=TextDelta(text=shown, part_index=1)))
        held, self._held = ("" if self.protocol_error else self._held), ""
        split = (
            ReplySplit(
                text="",
                calls=[
                    ToolCallPart(
                        id=f"call_{call_id[:8]}_0",
                        name=INVALID_TOOL_CALL,
                        input={
                            "reason": self.protocol_error,
                            "error": "The response repeated only line breaks or one word without an action. "
                            "Continue with meaningful text or one complete tool_calls block. "
                            "No operation was submitted by this response; accepted tasks still run.",
                        },
                    )
                ],
            )
            if self.protocol_error
            else split_reply(
                reply,
                call_prefix=f"call_{call_id[:8]}",
                available_tools=self.available_tools,
                schemas=self.schemas,
            )
        )
        if self.dropped_word:
            # Opening protocol words were not a preamble and were never shown. On the record.
            logger.info(
                "provider reply text dropped word reason=%s model=%s call_id=%s chars=%d "
                "fenced_calls=%d",
                "word_only_beside_calls" if split.calls else "protocol_words_before_text",
                self.model,
                call_id,
                len(self.dropped_word),
                len(split.calls),
            )
        if held and split.calls and _PROTOCOL_WORD.fullmatch(held.strip()):
            # A step's only text was one protocol word beside its calls (such as
            # ``_tool_call_placeholder``): not a preamble, so it is not shown. On the record.
            logger.info(
                "provider reply text dropped word reason=word_only_beside_calls "
                "model=%s call_id=%s chars=%d fenced_calls=%d",
                self.model,
                call_id,
                len(held),
                len(split.calls),
            )
        elif held and (shown := self._splitter.push(held)):
            out.append(StreamDeltaEvent(delta=TextDelta(text=shown, part_index=1)))  # an answer
        if words := self._splitter.dropped_fence_words:
            logger.info(
                "provider reply text dropped fence words reason=fence_word_in_text "
                "model=%s call_id=%s lines=%d fenced_calls=%d",
                self.model,
                call_id,
                words,
                len(split.calls),
            )
        if dropped := self._splitter.dropped_invoke_markup:
            # The model also wrote its calls as invoke markup in its prose; only the fenced
            # block runs, so the markup was not shown. On the record, never silent.
            logger.info(
                "provider reply text dropped invoke markup reason=invoke_markup_in_text "
                "model=%s call_id=%s fragments=%d fenced_calls=%d",
                self.model,
                call_id,
                dropped,
                len(split.calls),
            )
        if split.overrun:
            # Written past the call block, before any result existed (invented results,
            # prose about them, more calls): never run or shown. On the record.
            self.overran = True
            logger.info(
                "provider reply text dropped past call block reason=reply_past_calls "
                "model=%s call_id=%s chars=%d invented_results=%s later_calls=%d calls=%d",
                self.model,
                call_id,
                len(split.overrun),
                "[tool results]" in split.overrun or "<function_results>" in split.overrun,
                split.overrun.count("<invoke "),
                len(split.calls),
            )
        for index, call in enumerate(split.calls):
            out.append(
                StreamDeltaEvent(
                    delta=ToolCallDelta(
                        input=json.dumps(call.input),
                        part_index=2 + index,
                        id=call.id,
                        name=call.name,
                    )
                )
            )
        finish = "length" if self.stop_reason == "max_tokens" else None
        out.append(
            StreamEndEvent(
                finish_reason=finish or ("tool_call" if split.calls else "stop"),
                usage=self._end_usage(),
                # The SDK's own subscription-priced cost and per-prompt context reading.
                provider_data=_end_provider_data(self.usage, self.session_id),
            )
        )
        return out

    def _finish_structured_output(self, call_id: str) -> list[Any]:
        """Emit the SDK's structured output payload verbatim for the DSPy adapter."""
        if not self.has_structured_output:
            # Even schema-shaped text may be an echo of the prompt, not an SDK result.
            logger.warning(
                "claude_code structured output absent on ResultMessage "
                "reason=structured_output_missing model=%s call_id=%s",
                self.model,
                call_id,
            )
            raise ClaudeCodeStructuredOutputError(
                f"{self.label} returned no structured_output (model={self.model})"
            )
        payload = json.dumps(self.structured_output, ensure_ascii=False)
        finish = "length" if self.stop_reason == "max_tokens" else "stop"
        return [
            StreamDeltaEvent(delta=TextDelta(text=payload, part_index=1)),
            StreamEndEvent(
                finish_reason=finish,
                usage=self._end_usage(),
                provider_data=_end_provider_data(self.usage, self.session_id),
            ),
        ]


def _assemble(request: Request, events: list[Any]) -> Response:
    """Build the ``Response`` a non-streamed call returns from the query's events."""
    thinking = "".join(
        e.delta.text for e in events if e.type == "delta" and e.delta.type == "thinking"
    )
    text = "".join(e.delta.text for e in events if e.type == "delta" and e.delta.type == "text")
    calls = [
        ToolCallPart(id=e.delta.id, name=e.delta.name, input=json.loads(e.delta.input))
        for e in events
        if e.type == "delta" and e.delta.type == "tool_call"
    ]
    end = next(e for e in events if e.type == "end")
    parts: list[Any] = []
    if thinking:
        parts.append(ThinkingPart(text=thinking))
    if text:
        parts.append(TextPart(text=text))
    parts.extend(calls)
    return Response(
        id=None,
        model=request.model,
        message=Message.assistant(parts or [TextPart(text="")]),
        finish_reason=end.finish_reason or "stop",
        usage=end.usage or Usage(),
        provider_data=end.provider_data,
    )


# --------------------------------------------------------------------------- #
# helpers                                                                     #
# --------------------------------------------------------------------------- #
_CALL_INDEX_LOCK = threading.Lock()
_CALL_INDEX = 0


def _next_call_index() -> int:
    global _CALL_INDEX  # noqa: PLW0603
    with _CALL_INDEX_LOCK:
        _CALL_INDEX += 1
        return _CALL_INDEX


_SESSION_COST_LOCK = threading.Lock()
_SESSION_COST: dict[str, float] = {}  # SDK session id -> cumulative cost reported so far


def _cost_data(usage: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    """This call's own ``{"cost_usd": ...}``, else ``None`` when the SDK reported none.

    The SDK reports ``total_cost_usd`` cumulatively for its session (measured live:
    a kept session's second call reported the first call's cost plus its own), so the
    call's share is the increase since the session's previous report.
    """
    cost = usage.get("cost_usd")
    if cost is None:
        return None
    with _SESSION_COST_LOCK:
        previous = _SESSION_COST.get(session_id, 0.0)
        _SESSION_COST[session_id] = float(cost)
    return {"cost_usd": max(0.0, float(cost) - previous)}


def _end_provider_data(usage: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    """Combine per-call cost and unambiguous per-prompt context reading for ``StreamEndEvent``."""
    data = dict(_cost_data(usage, session_id) or {})
    context_window = usage.get("context_window")
    context_tokens = usage.get("context_tokens")
    if (
        isinstance(context_window, int)
        and not isinstance(context_window, bool)
        and context_window > 0
        and isinstance(context_tokens, int)
        and not isinstance(context_tokens, bool)
        and context_tokens > 0
    ):
        from clio_agent.lm.provider_measure import (  # noqa: PLC0415
            CONTEXT_LIMIT_KEY,
            CONTEXT_TOKENS_KEY,
        )

        data[CONTEXT_TOKENS_KEY] = context_tokens
        data[CONTEXT_LIMIT_KEY] = context_window
    elif usage.get("aggregate_billing_only") is True:
        data["aggregate_billing_only"] = True
    return data or None


def _forget_costs(session_ids: list[str]) -> None:
    with _SESSION_COST_LOCK:
        for session_id in session_ids:
            _SESSION_COST.pop(session_id, None)


def _audit_message(
    stage: str, model: str, message: Any, numbers: dict[str, Any] | None = None
) -> None:
    """Record an SDK message the engine does not turn into output (never a silent drop)."""
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    stream_audit(
        stage,
        provider="claude_code",
        model=model,
        message_type=type(message).__name__,
        subtype=str(getattr(message, "subtype", "") or ""),
        **(numbers or {}),
    )


def _reset(entry: Any, send: Send) -> None:
    """A failed query leaves the conversation in an unknown state: resend in full next."""
    if send.kept:
        reset_conversation(entry, "provider_error")


def _audit(send: Send, model: str, total: int, session_id: str, conversation: str) -> None:
    """One ``provider.stateful`` audit row per call inside an agent loop."""
    from clio_agent.runtime.stream_audit import stream_audit, stream_audit_enabled  # noqa: PLC0415

    if not send.kept or not stream_audit_enabled():
        return
    row: dict[str, Any] = {
        "provider": "claude_code_sdk",
        "transport": "sdk",
        "model": f"claude_code/{model}",
        "call_id": send.call_id,
        "stateful_mode": "delta" if send.handle else "full",
        "total_messages": total,
        "sent_messages": len(send.messages),
        "conversation": conversation,
        "session_id": session_id,
    }
    if send.reason is not None:
        row.update(stateful_reset_payload(send.reason))
    stream_audit("provider.stateful", **row)
