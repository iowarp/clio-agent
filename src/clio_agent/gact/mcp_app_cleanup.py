"""Closing MCP Apps through their declared cleanup tool, and telling the UI (MA7).

Moved out of :mod:`clio_agent.gact.mcp_apps` (its size ratchet). A record leaves the
registry when its view is closed, cleaned up, expired, or when its server stopped
(:mod:`clio_agent.gact.mcp_app_fleet`); :func:`app_closed` withdraws its view's tools and
answers what waits on it, then :func:`publish_closed` tells the session's UI,
so a card or a tab whose app the server closed shows the app ended and offers Reopen
(MA19) instead of keeping a dead frame.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio_agent.gact import view_call_cancel
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.mcp_apps import MCPAppRecord

logger = logging.getLogger(__name__)

#: The session event a server-side close publishes: ``{session_id, app_instance_id, reason}``.
APP_CLOSED_EVENT = "mcp_app_closed"
_CLOSED_REASON_LIMIT = 512

_CLOSED_MESSAGES: dict[str, tuple[str, str]] = {
    "run_ended": (
        "mcp_app_run_ended",
        "This {server} view ended because its run finished. Reopen it to inspect the saved output.",
    ),
    "server_stopped": (
        "mcp_app_server_stopped",
        "The {server} server stopped, so this view is no longer live. Reopen it to start it again.",
    ),
    "replaced": (
        "mcp_app_replaced",
        "This {server} view was replaced by a newer view.",
    ),
    "expired": (
        "mcp_app_expired",
        "This {server} view expired after being idle. Reopen it to start it again.",
    ),
    "closed": (
        "mcp_app_closed",
        "This {server} view was closed. Reopen it to start it again.",
    ),
}


def _digest(data_ref: str) -> str:
    return hashlib.sha256(data_ref.encode("utf-8")).hexdigest()


def _closed_ledger(app: Any) -> OrderedDict[tuple[str, str], tuple[str, str, str]]:
    state = getattr(app, "state", None)
    if state is None:
        return OrderedDict()
    ledger = getattr(state, "mcp_app_closed_reasons", None)
    if not isinstance(ledger, OrderedDict):
        ledger = OrderedDict()
        state.mcp_app_closed_reasons = ledger
    return ledger


def _record_closed_reason(app: Any, record: Any, reason: str) -> None:
    ledger = _closed_ledger(app)
    sid = getattr(record, "session_id", "")
    app_id = getattr(record, "app_instance_id", "")
    data_ref = getattr(record, "data_ref", "")
    if not (sid and app_id and data_ref):
        return
    server = str(getattr(record, "source_namespace", None) or getattr(record, "tool_name", "app"))
    key = (sid, app_id)
    ledger[key] = (reason, server, _digest(data_ref))
    ledger.move_to_end(key)
    while len(ledger) > _CLOSED_REASON_LIMIT:
        ledger.popitem(last=False)


def closed_view_error(app: Any, sid: str, app_id: str, data_ref: str) -> HTTPException | None:
    """Explain why a previously live view is no longer resolvable, when capability-bound."""
    from clio_agent.gact.mcp_app_closed_views import get_closed_view  # noqa: PLC0415

    closed_view = get_closed_view(app, sid, app_id, data_ref)
    if closed_view is not None:
        return HTTPException(
            status_code=404,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error=str(closed_view.get("reason_code") or "mcp_app_closed"),
                    message=str(closed_view.get("message") or "This view is no longer live."),
                    recoverable=True,
                    details={"closed_view": closed_view},
                )
            ).model_dump(exclude_none=True),
        )
    entry = _closed_ledger(app).get((sid, app_id))
    if entry is None:
        return None
    reason, server, stored_digest = entry
    if not secrets.compare_digest(stored_digest, _digest(data_ref)):
        return None
    code, template = _CLOSED_MESSAGES.get(
        reason,
        (
            "mcp_app_closed",
            f"This {{server}} view is no longer live ({reason}). Reopen it to start it again.",
        ),
    )
    return HTTPException(
        status_code=404,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=code,
                message=template.format(server=server),
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )


def publish_closed(
    app: Any,
    record: Any,
    reason: str,
    *,
    closed_view: dict[str, Any] | None = None,
) -> None:
    """Tell ``record``'s session that the server closed its app (transient event)."""
    from clio_agent.gact.events import Event  # noqa: PLC0415

    bus = getattr(getattr(app, "state", None), "bus", None)
    if bus is None:
        return
    payload: dict[str, Any] = {
        "session_id": record.session_id,
        "app_instance_id": record.app_instance_id,
        "reason": reason,
    }
    if closed_view is not None:
        payload["closed_view"] = closed_view
    bus.publish(
        Event(
            type=APP_CLOSED_EVENT,
            session_id=record.session_id,
            payload=payload,
            transient=True,
        )
    )


def app_closed(app: Any, record: Any, reason: str) -> None:
    """``record`` left the registry: its tools and looks end where it closed.

    The view's tools leave the agent's list and every call or look waiting on it is
    answered not-open (naming the tool that opens it again) now, by whatever closed it
    (a close, an expiry, its server stopping), not by a later poll. Then the UI is told.
    """
    from clio_agent.gact.mcp_app_closed_views import record_closed_view  # noqa: PLC0415
    from clio_agent.gact.mcp_app_context import forget_app_context  # noqa: PLC0415
    from clio_agent.gact.mcp_app_look import look_table  # noqa: PLC0415
    from clio_agent.gact.mcp_app_tools import app_tool_table  # noqa: PLC0415

    app_tool_table(app).drop_app(record.session_id, record.app_instance_id)
    look_table(app).drop_app(record.session_id, record.app_instance_id)
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is not None and sessions.get(record.session_id) is not None:
        try:
            forget_app_context(app, record.session_id, record.app_instance_id)
        except Exception:  # noqa: BLE001 - typed; context cleanup never blocks a close
            logger.exception("mcp_app_context_forget_failed reason=%s", reason)
    _record_closed_reason(app, record, reason)
    closed_view: dict[str, Any] | None = None
    try:
        closed_view = record_closed_view(app, record, reason)
    except Exception:  # noqa: BLE001 - typed; metadata persistence never blocks a close
        logger.exception("mcp_app_closed_view_record_failed reason=%s", reason)
    publish_closed(app, record, reason, closed_view=closed_view)


async def _cleanup_record(app: "FastAPI", record: "MCPAppRecord") -> None:
    """Run one declared App cleanup through the normal tool boundary."""

    from clio_agent.gact import mcp_apps  # noqa: PLC0415 - module cycle

    if record.cleanup is None:
        return
    cleanup_tool, cleanup_args = record.cleanup

    def cleanup(executor: Any) -> Any:
        from clio_agent.tools.tool_observation import quiet_harness_call  # noqa: PLC0415

        full_name = mcp_apps._resolve_app_tool(executor, record, cleanup_tool)
        with quiet_harness_call():
            return executor.call_tool_result(full_name, cleanup_args)

    result = await mcp_apps._run_bound(app, record.session_id, cleanup, record=record)
    if mcp_apps.call_tool_result_to_wire(result).get("isError") is True:
        raise RuntimeError(f"MCP App cleanup tool {cleanup_tool!r} returned an error result")


def _schedule_rejected_cleanup(app: "FastAPI", record: "MCPAppRecord") -> None:
    """Immediately clean a post-call result whose UI admission was rejected.

    The compact cleanup record remains in the registry until this succeeds. If
    no running host loop is available, normal session/process teardown retries
    it instead of losing the ownership identity.
    """

    if record.cleanup is None:
        return
    loop = getattr(app.state, "mcp_app_loop", None)
    if not isinstance(loop, asyncio.AbstractEventLoop) or not loop.is_running():
        logger.error(
            "MCP App admission rejected; cleanup retained for teardown app_instance_id=%s",
            record.app_instance_id,
        )
        return

    from clio_agent.gact import mcp_apps  # noqa: PLC0415 - module cycle

    async def attempt() -> None:
        try:
            await _cleanup_record(app, record)
        except Exception:  # noqa: BLE001 - retain ownership and retry on teardown
            logger.exception(
                "MCP App rejected-admission cleanup failed; retained app_instance_id=%s",
                record.app_instance_id,
            )
        else:
            mcp_apps._registry(app).remove(record.app_instance_id)

    asyncio.run_coroutine_threadsafe(attempt(), loop)


async def cleanup_session_mcp_apps(app: "FastAPI", session_id: str) -> None:
    """Close every App owned by a session before destroying that session.

    Each cleanup runs through the same namespace routing, permission gate,
    observers, and session context as an ordinary tool call. Successfully
    closed records are removed immediately; failed records remain available so
    the operator can retry instead of silently leaking the remote attachment.
    """

    from clio_agent.gact import mcp_apps  # noqa: PLC0415 - module cycle
    from clio_agent.gact.mcp_app_service import close_app_service  # noqa: PLC0415
    from clio_agent.gact.mcp_app_tools import app_tool_table  # noqa: PLC0415

    registry = mcp_apps._registry(app)
    failures: list[str] = []
    app_tool_table(app).drop_session(session_id)
    for record in registry.records_for_session(session_id):
        try:
            await _cleanup_record(app, record)
        except Exception as exc:  # noqa: BLE001 - forwards: into the raised RuntimeError
            failures.append(f"{record.app_instance_id}: {exc}")
        else:
            registry.remove(record.app_instance_id)
            await close_app_service(app, record.app_instance_id)
    if failures:
        raise RuntimeError("; ".join(failures))


async def cleanup_all_mcp_apps(app: "FastAPI") -> None:
    """Close every retained App before the host tears down MCP transports."""

    from clio_agent.gact import mcp_apps, view_pending  # noqa: PLC0415 - module cycle

    view_call_cancel.cancel_all(app)  # in-flight view calls end now, not with the process
    view_pending.cancel_all(app)
    registry = mcp_apps._registry(app)
    failures: list[str] = []
    for session_id in registry.session_ids():
        try:
            await cleanup_session_mcp_apps(app, session_id)
        except RuntimeError as exc:
            failures.append(f"{session_id}: {exc}")
    if failures:
        raise RuntimeError("; ".join(failures))


__all__ = [
    "APP_CLOSED_EVENT",
    "_schedule_rejected_cleanup",
    "app_closed",
    "cleanup_all_mcp_apps",
    "cleanup_session_mcp_apps",
    "publish_closed",
]
