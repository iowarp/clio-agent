"""One streamed model request, with cancellation and safe interruption detection."""

from __future__ import annotations

import contextlib
import logging
import math
from typing import Any

import anyio
import dspy
from dspy.lm15 import LM15Error, Request, Response, ToolCallPart
from dspy.utils.exceptions import LMUnexpectedError

from clio_agent.gact.agents import clio_react_stream as stream
from clio_agent.gact.agents.clio_react_canvas import SnapshotStream
from clio_agent.gact.agents.clio_react_recovery import StreamProgress, interrupted_stream
from clio_agent.gact.agents.clio_react_reply import ShownReply, nothing_shown
from clio_agent.gact.tool_input_stream import INTERVAL_S, ToolInputWriter
from clio_agent.lm.diffusion import diffusion_requested
from clio_agent.lm.engines.lm_loop import run_on_lm_loop
from clio_agent.lm.model_points import AskAgain, HookDeniedModelCall, asking_of

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# The streamed LM call                                                        #
# --------------------------------------------------------------------------- #
#: How often an in-flight LM call checks the turn's cooperative cancellation.
_CANCEL_POLL_SECONDS = 0.25


def call_lm(lm: Any, request: Request) -> Response:
    """One streamed call: text and thinking reach the live lanes as they arrive.

    A reply a hook may change is held back until the hook has run
    (:class:`~clio_agent.gact.agents.clio_react_reply.ShownReply`).

    Raises:
        AskAgain: A hook wants another reply; nothing of this one counts.
    """
    from clio_agent.gact import context as _ctx  # noqa: PLC0415
    from clio_agent.gact.agents.clio_react import (  # noqa: PLC0415
        _raise_if_cancelled,
        _turn_cancelled,
    )
    from clio_agent.runtime.lm_activity import note_lm_call_start  # noqa: PLC0415

    session_id = _ctx.active_session_id() or ""
    progress = StreamProgress()
    # A call that asked a diffusion model to show its steps streams whole snapshots:
    # the one snapshot owner reads it (replace lane), never the append path.
    snapshots = SnapshotStream() if diffusion_requested(lm) else None
    # Each model call's text is its own part: the boundary is ordered after the
    # previous call's deltas and before this call's first one.
    note_lm_call_start()
    asking = asking_of(lm)
    shown = ShownReply(lm, rewrites=snapshots is not None)
    # A call shows while it is written, unless a hook may still change or refuse the reply.
    inputs = None if shown.held or snapshots is not None else ToolInputWriter()

    async def run() -> Response:
        send, receive = anyio.create_memory_object_stream[Any](math.inf)
        response: Response | None = None
        failure: Exception | None = None
        router = stream.StreamRouter()
        consumed = anyio.Event()
        amended = False

        async def show(pieces: list[Any], *, unclosed: bool = False) -> None:
            # Text that is kept back is no answer the person has read: such a call may still
            # be repeated when its connection breaks.
            seen = pieces if shown.held else progress.observe(pieces)
            if shown.pieces(seen, unclosed=unclosed):
                await anyio.to_thread.run_sync(shown.tell)

        async def consume() -> None:
            async with receive:
                async for chunk in receive:
                    progress.emitted = True
                    progress.saw(chunk)
                    if inputs is not None and inputs.feed(chunk):
                        group.start_soon(beat, inputs)
                    if snapshots is None:
                        await show(router.feed(chunk))
                        continue
                    with nothing_shown() if shown.held else contextlib.nullcontext():
                        pieces = snapshots.feed(chunk)
                    await show(pieces)
                    progress.answer |= bool(snapshots.canvas) and not shown.held
            if snapshots is None:
                await show(router.finish(), unclosed=router.incomplete)
            consumed.set()

        async def beat(inputs: ToolInputWriter) -> None:
            # From the first call on: what came since the last beat is shown on this one.
            while not consumed.is_set():
                with anyio.move_on_after(INTERVAL_S):
                    await consumed.wait()
                inputs.flush()

        async def last_canvas(reply: Response) -> Response:
            # What such a model streamed last is its reply: hooks are given that.
            nonlocal amended
            assert snapshots is not None
            await send.aclose()
            await consumed.wait()
            amended = True
            with nothing_shown() if shown.held else contextlib.nullcontext():
                return snapshots.finish(reply, app=_ctx.active_app(), session_id=session_id)

        if asking is not None:
            asking.amend = last_canvas if snapshots is not None else None

        async def watch_cancel() -> None:
            # A cancel lands mid-call too (F038): raising here cancels the call's
            # scope, which closes the HTTP stream so the server stops generating
            # instead of finishing a prefill and a full answer nobody reads.
            while not finished.is_set():
                with anyio.move_on_after(_CANCEL_POLL_SECONDS):
                    await finished.wait()
                if not finished.is_set():
                    _raise_if_cancelled()

        finished = anyio.Event()
        handle = None
        try:
            async with anyio.create_task_group() as group:
                handle = stream.register_stream(lm, session_id, group.cancel_scope)
                group.start_soon(consume)
                group.start_soon(watch_cancel)
                try:
                    with dspy.context(send_stream=send):
                        owner = getattr(
                            getattr(_ctx.active_app(), "state", None), "conversations", None
                        )
                        slot = (
                            owner.inference_slot(session_id)
                            if owner is not None
                            else contextlib.nullcontext()
                        )
                        async with slot:
                            response = await lm.acall(request)
                except Exception as exc:
                    failure = exc
                    if not isinstance(exc, AskAgain | HookDeniedModelCall):
                        logger.warning(
                            "model stream failed reason=lm_stream_drain_before_raise error_type=%s",
                            type(exc).__name__,
                        )
                    # Let the consumer finish before this error cancels the task
                    # group. Keep a direct re-raise: failures never become results.
                    finished.set()
                    await send.aclose()
                    await consumed.wait()
                    raise
                finally:
                    finished.set()
                    await send.aclose()
                    stream.unregister_stream(handle)
        except BaseExceptionGroup as group_error:
            # The task group wraps the call's own error; the caller handles it typed.
            # (Not ``from None``: that would erase the leaf's own ``__cause__``.)
            leaf = _sole(group_error)
            if (
                leaf is failure
                and isinstance(leaf, Exception)
                and (interrupted := interrupted_stream(target(), request, progress, leaf))
            ):
                raise interrupted from leaf
            leaf.__suppress_context__ = True
            raise leaf  # noqa: B904 - the leaf keeps its own cause chain
        if response is None and handle is not None and handle.aborted:
            raise _turn_cancelled()  # the session cancel closed the stream (abort handle)
        assert response is not None
        if inputs is not None and response.finish_reason != "length":
            inputs.settle(p for p in response.message.parts if isinstance(p, ToolCallPart))
        if snapshots is not None and not amended:
            return await last_canvas(response)
        return response

    def target() -> Any:
        """The model that was asked: the one of the loop, or one a hook chose."""
        return asking.target if asking is not None and asking.target is not None else lm

    try:
        # One persistent LM loop: connections survive across steps, turns and agents.
        response = run_on_lm_loop(run)
        shown.settle(response, asking)
        return response
    except AskAgain:
        shown.settle(None, asking)
        raise
    except LMUnexpectedError as exc:
        # DSPy wraps an engine's own typed error (a refused sign-in, an exhausted plan,
        # a Codex transport failure) as unexpected; the turn classifies the original.
        # Keep the original's own cause: ``from exc`` would close a cause cycle
        # (exc.__cause__ is cause) and drop the engine's real reason.
        cause = exc.__cause__
        if isinstance(cause, Exception) and not isinstance(cause, LM15Error):
            raise cause from cause.__cause__
        raise


def _sole(group: BaseExceptionGroup) -> BaseException:
    """The one leaf error of a task-group failure (the group itself when there are more)."""
    leaves: list[BaseException] = []
    pending: list[BaseException] = [group]
    while pending:
        exc = pending.pop()
        if isinstance(exc, BaseExceptionGroup):
            pending.extend(exc.exceptions)
        else:
            leaves.append(exc)
    return leaves[0] if len(leaves) == 1 else group
