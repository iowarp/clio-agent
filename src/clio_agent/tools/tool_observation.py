"""Failure-isolated tool-observer notification and progress correlation."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Optional

from clio_agent.runtime import net_refusals
from clio_agent.tools import recorded_results, view_only_results

logger = logging.getLogger(__name__)

#: The structured-value lane: when a caller binds a list here (a ``run_code`` script's
#: nested call), each completed MCP call appends ``(error, observer_result)``, so the
#: script gets the call's structured content while the model-facing text stays bounded.
RESULT_SINK: ContextVar[list[tuple[str | None, Any]] | None] = ContextVar(
    "clio_tool_result_sink", default=None
)
#: Set only in a background ``run_code`` script's context: an object whose ``observe``
#: records repeated successful nested calls as one counted record per window
#: (:mod:`clio_agent.gact.code_task_records`). Unset, every call is recorded as it happens.
OBSERVATION_GROUP: ContextVar[Any | None] = ContextVar("clio_observation_group", default=None)
#: True while a refused call's completion is reported (:func:`notify_refused_call`), so
#: the observer records it as denied, not as a call that ran and failed.
REFUSED_CALL: ContextVar[bool] = ContextVar("clio_refused_call", default=False)
#: What refused that call when no person did (a gate decision's ``decided_by``, such as
#: the session's mode); empty when a person refused it or nothing named a source.
REFUSED_BY: ContextVar[str] = ContextVar("clio_refused_by", default="")
#: The completed call's result before its record was bounded, for the observer's effects
#: (a write's change record and previous content), which must see it whole. Set only for
#: the observer call.
WHOLE_RESULT: ContextVar[Any | None] = ContextVar("clio_whole_result", default=None)
#: True while the harness itself performs a background MCP call (e.g. a relay read,
#: view-open, cleanup, or Compute-page query) that is NOT an agent action. The agent's
#: tool observer is skipped so no conversation tool row or last-turn attribution is
#: emitted, while permission checks and ``RESULT_SINK`` / ``mcp_app_observer`` stay live.
HARNESS_QUIET_CALL: ContextVar[bool] = ContextVar("clio_harness_quiet_call", default=False)


@contextmanager
def quiet_harness_call() -> Iterator[None]:
    """Run a harness-internal MCP call without attributing it to the agent's transcript."""

    token = HARNESS_QUIET_CALL.set(True)
    try:
        yield
    finally:
        HARNESS_QUIET_CALL.reset(token)


class RefusedCallError(PermissionError):
    """A self-gated tool refused its own call before doing anything (``run_code``'s
    approval was denied). The call's row is completed as denied, not as a failure."""


@contextmanager
def refusal_reported(exc: BaseException) -> Iterator[None]:
    """Report the completion of a call that raised ``exc`` as refused when it is one."""

    token = REFUSED_CALL.set(True) if isinstance(exc, RefusedCallError) else None
    try:
        yield
    finally:
        if token is not None:
            REFUSED_CALL.reset(token)


#: One tool call's identity, shared by its permission request and its observed row. A
#: mutable holder so a copied context (a worker thread) still sees one identity.
_CALL_IDENTITY: ContextVar[dict[str, Any] | None] = ContextVar("clio_call_identity", default=None)


@contextmanager
def call_identity_scope(identity: str = "") -> Iterator[None]:
    """Give the tool call made inside this scope one identity from gate to result.

    A permission request raised before the call starts names the identity the call's
    row will carry, so a client can show the waiting call beside its question. Each
    scope is fresh, so a nested call (a script's call, an MCP call under a native one)
    gets its own identity. ``identity`` is the one the call already has, when a person saw
    it being written (:mod:`clio_agent.gact.tool_input_stream`).
    """

    token = _CALL_IDENTITY.set({"id": identity, "taken": False, "shown": bool(identity)})
    try:
        with net_refusals.watching():  # the egress the call's channels are refused
            yield
    finally:
        _CALL_IDENTITY.reset(token)


def hand_on_identity() -> str:
    """The identity this scope's call was shown under, for the scope that will run it.

    An MCP tool's own path opens a scope of its own under the agent loop's. ``""`` when the
    call was not shown while it was written, or already has its row: the inner call is then
    another one.
    """

    holder = _CALL_IDENTITY.get()
    if holder is None or holder["taken"] or not holder["shown"]:
        return ""
    holder["taken"] = True
    return str(holder["id"])


def noted(outcome: Any) -> Any:
    """``outcome`` with the egress refused on its call's channels added to its ``value``.

    For a seam that owns its result (a native tool); MCP results get it where the model's
    observation is assembled (:func:`clio_agent.tools.tool_hooks.merge_egress_refusals`).
    """

    outcome.value = net_refusals.with_call_notice(outcome.value)
    return outcome


def peek_call_identity() -> str:
    """Return this scope's call identity, minting it on first use (``""`` outside one)."""

    holder = _CALL_IDENTITY.get()
    if holder is None:
        return ""
    if not holder["id"]:
        holder["id"] = f"call_{uuid.uuid4().hex[:12]}"
    return str(holder["id"])


def call_facts() -> dict[str, Any] | None:
    """What is kept of this scope's call for its record (``None`` outside a scope).

    :mod:`clio_agent.gact.call_ledger` writes and reads it; the threads a call runs on share it.
    """

    holder = _CALL_IDENTITY.get()
    return None if holder is None else holder.setdefault("facts", {})


def call_identity_claimed() -> bool:
    """Whether this scope's call has already started (its row exists)."""

    holder = _CALL_IDENTITY.get()
    return bool(holder is not None and holder["taken"])


def claim_call_identity() -> str:
    """Claim this scope's identity for the call's observed row, once.

    Returns the identity a permission request already named, or mints it, so a
    request raised later inside the running call (a script's own approval) names the
    same row. ``""`` outside a scope or once claimed: the caller mints its own.
    """

    holder = _CALL_IDENTITY.get()
    if holder is None or holder["taken"]:
        return ""
    holder["taken"] = True
    return peek_call_identity()


ToolObserver = Callable[
    [str, Mapping[str, Any], Optional[str], Optional[str], Any | None],
    Any | None,
]
LegacyToolObserver = Callable[[str, Mapping[str, Any], Optional[str], Optional[str]], None]


def notify_tool_observer(
    observer: Optional[ToolObserver | LegacyToolObserver],
    name: str,
    args: Mapping[str, Any],
    phase: str,
    error: str | None = None,
    result: Any | None = None,
) -> Any | None:
    """Notify an observer of one tool-call phase.

    The observer records the call in clio-core (the transcript and the UI read it from
    there). A failure to record is NOT swallowed: clio-core would no longer hold what the
    agent did, so it propagates typed to the caller.
    """

    sink = RESULT_SINK.get() if phase == "completed" else None
    if sink is not None:
        sink.append((error, result))
    if observer is None or HARNESS_QUIET_CALL.get():
        return None
    # The record keeps a bounded copy: no content of a view-only call (MC-F3), and a
    # large result as its head and a file (GG-F3). The caller keeps the whole result.
    args = view_only_results.recorded_arguments(args)
    whole = WHOLE_RESULT.set(result if phase == "completed" else None)
    try:
        if phase == "completed":
            result = recorded_results.observed(result)
        return _observe(observer, name, args, phase, error, result)
    finally:
        WHOLE_RESULT.reset(whole)


def _observe(
    observer: ToolObserver | LegacyToolObserver,
    name: str,
    args: Mapping[str, Any],
    phase: str,
    error: str | None,
    result: Any | None,
) -> Any | None:
    group = OBSERVATION_GROUP.get()
    if group is not None:  # a background script's nested call: recorded grouped (CT5)
        return group.observe(observer, name, args, phase, error, result)
    if result is None:
        return observer(name, dict(args), phase, error)  # type: ignore[misc, call-arg, no-any-return]
    try:
        return observer(  # type: ignore[misc, call-arg, no-any-return]
            name, dict(args), phase, error, result
        )
    except TypeError:
        return observer(name, dict(args), phase, error)  # type: ignore[misc, call-arg, no-any-return]


def notify_refused_call(
    observer: Optional[ToolObserver | LegacyToolObserver],
    name: str,
    args: Mapping[str, Any],
    reason: str,
    decision: Any = None,
) -> Exception:
    """Record a call the permission gate or a hook refused; return the error to raise.

    The refused call is part of what the agent did, so the transcript and the UI
    show it as a refused (denied) call rather than leaving only the model's account of it.

    A gate ``decision`` whose ``outcome`` is ``"cancelled"`` was not refused: the turn
    was stopped, or the server shut down, while its approval waited. That call is
    completed with the cancellation's own error and recorded as cancelled.
    """

    notify_tool_observer(observer, name, args, "started", None)
    if getattr(decision, "outcome", "") == "cancelled":
        from clio_agent.tools.foreground_cancellation import (  # noqa: PLC0415
            _tool_cancellation_error,
        )

        error = _tool_cancellation_error(
            name,
            "permission_wait",
            before_approval=f"{name!r} did not run",
        )
        notify_tool_observer(observer, name, args, "completed", str(error))
        return error
    token = REFUSED_CALL.set(True)
    by_token = REFUSED_BY.set(str(getattr(decision, "decided_by", "") or ""))
    try:
        boundary = getattr(decision, "boundary", None)
        shown = {"structuredContent": {"boundary": boundary}} if boundary else None
        notify_tool_observer(observer, name, args, "completed", reason, result=shown)
    finally:
        REFUSED_BY.reset(by_token)
        REFUSED_CALL.reset(token)
    return PermissionError(reason)


def observer_progress_handler(
    observer: Optional[ToolObserver | LegacyToolObserver],
    name: str,
    args: Mapping[str, Any],
    observer_handle: object,
) -> Callable[[float, float | None, str | None], Awaitable[None]]:
    """Return an async MCP progress callback carrying the observer's start handle."""

    async def forward(progress: float, total: float | None, message: str | None) -> None:
        notify_tool_observer(
            observer,
            name,
            args,
            "progress",
            result={
                "observer_handle": observer_handle,
                "progress": progress,
                "total": total,
                "message": message,
            },
        )

    return forward


__all__ = [
    "HARNESS_QUIET_CALL",
    "LegacyToolObserver",
    "ToolObserver",
    "call_facts",
    "call_identity_scope",
    "call_identity_claimed",
    "claim_call_identity",
    "notify_refused_call",
    "notify_tool_observer",
    "observer_progress_handler",
    "peek_call_identity",
    "quiet_harness_call",
]
