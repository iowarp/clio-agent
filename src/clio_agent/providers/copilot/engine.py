"""GitHub Copilot as a DSPy 3.4 engine (``complete``/``stream`` over ``dspy.lm15.Request``).

The Copilot SDK is a model transport only: one pooled runtime per GACT session
(:mod:`.sessions`) answers one send at a time with every Copilot tool, MCP server,
skill, instruction file and hook off (:mod:`.options`). This engine carries the typed
request across the same way the Claude Code engine does:

* **Native tool calls.** The request's tools are registered on the session as client
  tools without handlers (:mod:`.native_tools`); the model calls them natively and each
  call comes back as the runtime's own ``external_tool.requested`` (its id, name and
  arguments), never read from the reply's text. The turn stays open on the runtime
  while CLIO runs the calls; the next step answers them in that turn, so past calls
  stay in the runtime's history in its native form. Images and PDFs ride as inline
  ``blob`` attachments (tool-result media as the result's binary parts).
* **One conversation per Copilot session.** Inside an agent loop the conversation is
  kept (:mod:`clio_agent.providers.claude_code_conversation`): an append-only call
  continues the session with only the new messages; anything else starts a new session
  with the whole transcript, with a typed reset reason on the ``provider.stateful``
  audit row. A new session cannot be seeded with past calls, so a full send carries them
  as a boundary-framed record (:func:`.native_tools.render_transcript`) separating model
  prose from host-recorded calls and results, never as call syntax.
  Calls outside a loop run on the session's side entry.
* **Streaming.** Reasoning deltas as thinking, text deltas as they arrive, then the
  calls, then usage.
* **Errors.** Transport failures raise ``dspy.lm15`` types, so DSPy owns retries. A
  silent stream is not one: the model may think for minutes (178 s at effort ``max``
  live), so the transport waits in growing steps while the runtime answers a ping,
  recording each step without showing it (:mod:`clio_agent.providers.stream_stall`).
  A runtime that stops answering, or a model silent past ``limits.lm_stream_silence_s``,
  is a timeout the person is shown. A request over the model's prompt budget raises
  ``ContextLengthError``
  with the runtime's words, so the agent loop compacts and retries. So does a call on
  which the runtime cut its own history to fit (:mod:`.native_turn`): the conversation
  is dropped with the typed ``provider_truncated`` reset, never continued over a
  history CLIO did not choose, and never resent in full before CLIO compacts. A
  refused sign-in, a missing seat, a policy-disabled model and an exhausted premium
  allowance raise the typed errors in :mod:`.errors` (never retried).
* **Size.** The runtime's own count of the prompt (``session.usage_info``) rides on
  the response's ``provider_data``; CLIO's auto compaction reads it, so it compacts on
  the size the runtime enforces rather than the smaller billed count.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import aclosing
from typing import Any

from dspy.lm15 import (
    ContextLengthError,
    Request,
    Response,
    ServerError,
    StreamStartEvent,
    TextPart,
)
from dspy.lm15 import TimeoutError as LMTimeoutError

from clio_agent.lm.engines.conversations import conversation_key
from clio_agent.lm.provider_measure import attach_reading
from clio_agent.providers.claude_code_clear import side_key
from clio_agent.providers.claude_code_conversation import Send, plan, record_sent
from clio_agent.providers.claude_code_conversation import reset as reset_conversation
from clio_agent.providers.claude_code_cwd import session_cwd
from clio_agent.providers.claude_code_engine import _assemble, _next_call_index, _reset
from clio_agent.providers.claude_code_multimodal import native_blocks
from clio_agent.providers.copilot.errors import (
    CopilotContextLimitError,
    CopilotError,
    CopilotHistoryTruncatedError,
    CopilotRuntimeUnresponsive,
    CopilotStreamSilent,
    sdk_transport_errors,
)
from clio_agent.providers.copilot.native_tools import (
    Continuation,
    NativeContinuationLost,
    NativeTools,
    continuation,
    render_transcript,
)
from clio_agent.providers.copilot.native_turn import NativeTurn
from clio_agent.providers.copilot.sessions import (
    DEAD_ENTRY_MARKER,
    MODEL_OUTPUT_EVENTS,
    SESSION_POOL,
    active_gact_session_id,
    event_type,
    require_copilot_sdk,
)
from clio_agent.providers.phase_bounds import ProviderPhaseTimeout
from clio_agent.providers.stateful_common import stateful_reset_payload
from clio_agent.providers.stream_stall import (
    StreamSilence,
    call_tries,
    duration,
    model_name,
    retry_notice_text,
    retry_settled_text,
    settle_stall_notices,
    stall_first_wait_s,
    stall_notice,
    stall_waiting,
    stream_silence_limit_s,
)
from clio_agent.runtime.lm_activity import note_lm_output_for

__all__ = ["AsyncCopilotEngine", "CopilotEngine", "blob_attachments"]

logger = logging.getLogger(__name__)

PROVIDER_LABEL = "copilot_sdk"


class AsyncCopilotEngine:
    """Async GitHub Copilot engine (see the module docstring)."""

    supports_function_calling = True
    supports_reasoning = True
    tool_protocol = "native"

    def __init__(
        self,
        model: str,
        *,
        reasoning_effort: str | None = None,
        cwd: str | None = None,
        stall_wait_s: float | None = None,
    ) -> None:
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.cwd = cwd  # None: the session's workspace
        self.stall_wait_s = stall_wait_s

    def stall_wait(self) -> float:
        """The first silence that counts as a stall (``limits.lm_stall_wait_s`` by default).

        Not a deadline: each stall pings the runtime and the call keeps waiting while it
        answers (:mod:`clio_agent.providers.stream_stall`)."""
        return self.stall_wait_s if self.stall_wait_s is not None else stall_first_wait_s()

    async def complete(self, request: Request) -> Response:
        """Run one send and return the assembled response."""
        return _assemble(request, [event async for event in self.stream(request)])

    async def stream(self, request: Request) -> AsyncGenerator[Any, None]:
        """Run one send, yielding lm15 stream events."""
        system = _system_text(request.system)
        cwd = self.cwd or session_cwd(active_gact_session_id())
        identity = (self.model, cwd, self.reasoning_effort or "")
        kept = conversation_key(*identity) is not None
        async for event in self._query(request, system, cwd, identity, kept):
            yield event

    async def aclose(self) -> None:
        """Nothing to release: the pooled runtimes belong to their GACT sessions."""

    async def _query(
        self, request: Request, system: str, cwd: str, identity: tuple[str, ...], kept: bool
    ) -> AsyncGenerator[Any, None]:
        await asyncio.to_thread(require_copilot_sdk)
        from clio_schemas.vault import VaultError  # noqa: PLC0415

        from clio_agent.providers.copilot.auth import (  # noqa: PLC0415
            get_vault_copilot_credential,
        )
        from clio_agent.vault import get_vault  # noqa: PLC0415

        vault_cred = None
        try:
            vault_cred = await asyncio.to_thread(get_vault_copilot_credential)
        except VaultError:
            SESSION_POOL.release_all()
            raise
        gact_session = active_gact_session_id()
        pool_key = gact_session if kept else side_key(gact_session)
        entry = SESSION_POOL.entry_for(pool_key)
        tools = NativeTools.of(request.tools)
        send, cont = _plan(entry, request, system, identity, kept)
        body, blobs = _payload(send, cont)  # typed refusal before any send
        handle = send.handle or send.call_id
        _audit_stateful(send, self.model, len(request.messages), handle, pool_key)
        call_index = _next_call_index()
        _audit_call("provider.call_started", send.call_id, call_index, self.model, chars=len(body))
        turn = NativeTurn(self.model)
        yield StreamStartEvent(model=request.model)
        received = False
        try:
            for attempt in range(2):
                try:
                    async with aclosing(
                        entry.stream(
                            payload=body,
                            attachments=blobs,
                            handle=handle,
                            fresh=send.handle is None,
                            model=self.model,
                            system_prompt=system,
                            cwd=cwd,
                            reasoning_effort=self.reasoning_effort,
                            stall_wait_s=self.stall_wait(),
                            on_construct=SESSION_POOL.bump_construct,
                            tools=tools,
                            answers=cont.answers if cont else None,
                            silence_limit_s=stream_silence_limit_s(),
                        )
                    ) as events:
                        async for event in events:
                            if isinstance(event, StreamSilence):
                                _record_silence(event, self.model, self.reasoning_effort)
                                continue
                            received = True
                            if event_type(event) in MODEL_OUTPUT_EVENTS:
                                # Output CLIO relays as no delta (a long tool call's
                                # bytes) still shows the turn guard the call is alive.
                                note_lm_output_for(gact_session)
                            for out in turn.handle(event):
                                yield out
                    break
                except NativeContinuationLost as exc:
                    # The live session refused this step's tools or answers before
                    # anything was relayed: start the conversation over once (full).
                    if received or attempt:
                        raise
                    logger.info(
                        "copilot query restarted reason=%s model=%s session=%s",
                        exc.reason,
                        self.model,
                        gact_session,
                    )
                    reset_conversation(entry, exc.reason)
                    send, cont = _plan(entry, request, system, identity, kept)
                    body, blobs = _payload(send, cont)
                    handle = send.handle or send.call_id
                except RuntimeError as exc:
                    # The entry was released after this call took it and before anything
                    # was sent: take the session's fresh entry once and plan again (full).
                    if received or attempt or DEAD_ENTRY_MARKER not in str(exc):
                        raise
                    logger.info(
                        "copilot query reconnected reason=dead_entry_reconnect model=%s session=%s",
                        self.model,
                        gact_session,
                    )
                    entry = SESSION_POOL.entry_for(pool_key)
                    send, cont = _plan(entry, request, system, identity, kept)
                    body, blobs = _payload(send, cont)
                    handle = send.handle or send.call_id
        except CopilotContextLimitError as exc:
            # Too long for the model, or the runtime cut its own history to fit: the
            # loop compacts and sends the step again, as a fresh session carrying the
            # compacted transcript.
            truncated = isinstance(exc, CopilotHistoryTruncatedError)
            if send.kept:
                reset_conversation(entry, "provider_truncated" if truncated else "provider_error")
            refused = ContextLengthError(
                str(exc) if truncated else (exc.detail or str(exc)),
                provider="copilot",
                provider_code=exc.error_code,
                status=exc.status_code,
            )
            if exc.reading is not None:
                attach_reading(refused, *exc.reading)
            raise refused from exc
        except CopilotError as exc:
            _reset(entry, send)
            if vault_cred is not None and (
                getattr(exc, "status_code", None) == 401
                or type(exc).__name__ == "CopilotAuthRequiredError"
            ):
                await asyncio.to_thread(get_vault().rejected, vault_cred)
                SESSION_POOL.release_all()
            raise
        except CopilotStreamSilent as exc:
            _reset(entry, send)
            _show_silence_failed(exc, self.model, self.reasoning_effort)
            raise LMTimeoutError(f"{exc} (model={self.model})") from exc
        except ProviderPhaseTimeout as exc:
            _reset(entry, send)
            _show_phase_failed(exc, self.model, self.reasoning_effort)
            raise LMTimeoutError(f"{exc} (model={self.model})") from exc
        except CopilotRuntimeUnresponsive as exc:
            _reset(entry, send)
            _show_runtime_lost(exc, self.model, self.reasoning_effort)
            raise LMTimeoutError(f"{exc} (model={self.model})") from exc
        except TimeoutError as exc:
            _reset(entry, send)
            raise LMTimeoutError(f"{exc} (model={self.model})") from exc
        except (ConnectionError, OSError, EOFError) as exc:
            _reset(entry, send)
            raise ServerError(
                f"copilot runtime transport failed mid-stream (model={self.model}): "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        except BaseException as exc:
            _reset(entry, send)
            if _is_sdk_transport_error(exc):
                raise ServerError(
                    f"copilot runtime transport failed mid-stream (model={self.model}): "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            raise
        finally:
            _audit_call(
                "provider.call_usage",
                send.call_id,
                call_index,
                self.model,
                chars=len(turn.reply),
                usage=turn.usage,
            )
        closing = turn.finish()
        # This try answered: a stall row about the call's earlier tries says so now.
        settle_stall_notices("copilot", _stall_keys_of(self.model))
        # A one-shot session is replaced by the next one-shot call: nothing to record.
        if send.kept:
            record_sent(entry, send, handle, request, system)
        for out in closing:
            yield out


def _record_silence(silence: StreamSilence, model: str, effort: str | None) -> None:
    """Record a silent stretch the runtime answered through: the model is still working."""
    stall_waiting(
        "copilot",
        silent_s=round(silence.silent_s, 1),
        next_wait_s=silence.next_wait_s,
        model=model,
        reasoning_effort=effort or "",
        action="wait",
    )


#: The provider's name in its notices (``gact.stream_failures.provider_label`` spells it so).
_PROVIDER = "GitHub Copilot"


def _stall_keys_of(model: str) -> Callable[[str], bool]:
    """Whether a stall notice's ``repeat_key`` is about a call to ``model``."""
    return lambda key: key.startswith("copilot:") and key.endswith(f":{model}")


def _show_silence_failed(exc: CopilotStreamSilent, model: str, effort: str | None) -> None:
    """Tell the person a silent model call was ended, and whether it is tried again."""
    name, limit, silent = model_name(model), call_tries(), duration(exc.silent_s)
    ended = f"{name} sent nothing for {silent}"
    stall_notice(
        "copilot",
        lambda n: retry_notice_text(f"{name} has sent nothing for {silent}", ended, n, limit),
        repeat_key=f"copilot:silent:{model}",
        settled_text=lambda n, outcome: retry_settled_text(ended, n, limit, outcome),
        stall="silent",
        max_tries=limit,
        model_label=name,
        provider_label=_PROVIDER,
        silent_s=round(exc.silent_s, 1),
        limit_s=exc.limit_s,
        model=model,
        reasoning_effort=effort or "",
        action="fail",
    )


def _show_runtime_lost(exc: CopilotRuntimeUnresponsive, model: str, effort: str | None) -> None:
    """Tell the person the runtime stopped answering during a silent stretch."""
    limit, silent = call_tries(), duration(exc.silent_s)
    lost = f"{_PROVIDER} stopped responding after {silent}"
    stall_notice(
        "copilot",
        lambda n: retry_notice_text(lost, lost, n, limit),
        repeat_key=f"copilot:runtime_lost:{model}",
        settled_text=lambda n, outcome: retry_settled_text(lost, n, limit, outcome),
        stall="runtime_lost",
        max_tries=limit,
        model_label=model_name(model),
        provider_label=_PROVIDER,
        silent_s=round(exc.silent_s, 1),
        ping_failed=True,
        ping_error=exc.reason,
        model=model,
        reasoning_effort=effort or "",
        action="fail",
    )


def _show_phase_failed(exc: ProviderPhaseTimeout, model: str, effort: str | None) -> None:
    """Tell the person a silent Copilot setup/send phase was ended."""
    limit, silent = call_tries(), duration(exc.silent_s)
    ended = f"{_PROVIDER} didn't respond for {silent}"
    stall_notice(
        "copilot",
        lambda n: retry_notice_text(f"{_PROVIDER} hasn't responded for {silent}", ended, n, limit),
        repeat_key=f"copilot:phase:{exc.phase}:{model}",
        settled_text=lambda n, outcome: retry_settled_text(ended, n, limit, outcome),
        stall="phase",
        max_tries=limit,
        model_label=model_name(model),
        provider_label=_PROVIDER,
        phase=exc.phase,
        silent_s=round(exc.silent_s, 1),
        limit_s=exc.limit_s,
        ping_failed=exc.ping_failed,
        model=model,
        reasoning_effort=effort or "",
        action="fail",
    )


def _system_text(system: Any) -> str:
    """The system prompt as the runtime's text-only system message.

    A non-text system part raises: the runtime has no slot for it, and dropping it
    would change the prompt silently.
    """
    if system is None or isinstance(system, str):
        return (system or "").strip()
    parts = (
        [system] if isinstance(system, TextPart) or not isinstance(system, tuple | list) else system
    )
    texts: list[str] = []
    for part in parts:
        if isinstance(part, str):
            texts.append(part)
        elif isinstance(part, TextPart):
            texts.append(part.text)
        else:
            raise TypeError(
                f"GitHub Copilot takes a text-only system prompt; got {type(part).__name__}"
            )
    return "".join(texts).strip()


def _is_sdk_transport_error(exc: BaseException) -> bool:
    """The SDK's own JSON-RPC and process-exit errors (typed, never parsed from prose)."""
    return isinstance(exc, sdk_transport_errors())


def blob_attachments(parts: list[Any]) -> list[dict[str, Any]]:
    """Copilot ``blob`` attachments for image and PDF parts, bounded like Claude's blocks.

    Raises:
        ValueError: An unsupported media type, or a remote URL source (a blob is inline).
        NativeAttachmentTooLargeError: Over the shared per-kind or per-request ceiling.
    """
    blobs: list[dict[str, Any]] = []
    for index, block in enumerate(native_blocks(parts)):
        source = block["source"]
        if source.get("type") != "base64":
            raise ValueError(
                "GitHub Copilot takes inline attachments only; a remote "
                f"{block['type']} URL cannot be sent"
            )
        blobs.append(
            {
                "type": "blob",
                "data": source["data"],
                "mimeType": source["media_type"],
                "displayName": f"{block['type']}-{index + 1}",
            }
        )
    return blobs


def _plan(
    entry: Any, request: Request, system: str, identity: tuple[str, ...], kept: bool
) -> tuple[Send, Continuation | None]:
    """Plan the call; a delta answering the calls the live turn waits on continues it.

    A delta that does not answer exactly those calls cannot continue the open turn:
    the conversation starts over (``tool_calls_unanswered``).
    """
    send = plan(entry, request, system, identity, kept=kept)
    if send.handle is None or not entry.pending_calls:
        return send, None
    if (cont := continuation(entry.pending_calls, send.messages)) is not None:
        return send, cont
    reset_conversation(entry, "tool_calls_unanswered")
    return plan(entry, request, system, identity, kept=kept), None


def _payload(send: Send, cont: Continuation | None) -> tuple[str, list[dict[str, Any]]]:
    """The text sent with this call: the steered messages of a continuation, else the
    planned messages, as a transcript; their images and PDFs as blob attachments."""
    body, media = render_transcript(cont.steer if cont is not None else send.messages)
    return body, blob_attachments(media)


class CopilotEngine(AsyncCopilotEngine):
    """Sync twin: drives the async send on this thread's private event loop."""

    def complete(self, request: Request) -> Response:  # type: ignore[override]
        return _assemble(request, list(self.stream(request)))

    def stream(self, request: Request) -> Iterator[Any]:  # type: ignore[override]
        loop = asyncio.new_event_loop()
        events = AsyncCopilotEngine.stream(self, request)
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
        """Nothing to release: the pooled runtimes belong to their GACT sessions."""


def _audit_call(
    stage: str,
    call_id: str,
    call_index: int,
    model: str,
    *,
    chars: int,
    usage: dict[str, Any] | None = None,
) -> None:
    from clio_agent.runtime.stream_audit import stream_audit, stream_audit_enabled  # noqa: PLC0415

    if not stream_audit_enabled():
        return
    row: dict[str, Any] = {
        "provider": PROVIDER_LABEL,
        "transport": "sdk",
        "model": model,
        "call_id": call_id,
        "call_index": call_index,
    }
    if usage is None:
        row["prompt_chars"] = chars
    else:
        row.update(output_chars=chars, usage=json.loads(json.dumps(usage, default=str)))
    stream_audit(stage, **row)


def _audit_stateful(send: Send, model: str, total: int, handle: str, conversation: str) -> None:
    """One ``provider.stateful`` audit row per call inside an agent loop."""
    from clio_agent.runtime.stream_audit import stream_audit, stream_audit_enabled  # noqa: PLC0415

    if not send.kept or not stream_audit_enabled():
        return
    row: dict[str, Any] = {
        "provider": PROVIDER_LABEL,
        "transport": "sdk",
        "model": f"copilot/{model}",
        "call_id": send.call_id,
        "stateful_mode": "delta" if send.handle else "full",
        "total_messages": total,
        "sent_messages": len(send.messages),
        "conversation": conversation,
        "session_id": handle,
    }
    if send.reason is not None:
        row.update(stateful_reset_payload(send.reason))
    stream_audit("provider.stateful", **row)
