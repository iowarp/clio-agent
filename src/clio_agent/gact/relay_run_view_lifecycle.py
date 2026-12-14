"""Lifecycle helpers for relay run views: service-wait, wakeups, and view deduplication.

Keeps service-readiness gating, pre-attach frame reconciliation, and agent-vs-harness
view deduplication in a focused owner module instead of accreting onto ``relay_run_views.py``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.events import Event
from clio_agent.gact.relay_run_view_evidence import (
    RunViewEntry,
    _entry_evidence,
    _extract_timesteps_from_view_result,
    _update_frame_evidence,
    relay_run_views,
)
from clio_agent.runtime.stream_audit import stream_audit

logger = logging.getLogger(__name__)

#: Reasons from view-tool selection that mean a required service is not serving yet.
SERVICE_WAIT_REASONS = frozenset({"no_pvserver", "service_not_ready", "link_not_ready"})

#: Event name reused for all typed waiting states (frame or service).
RELAY_RUN_VIEW_WAITING = "relay.run_view.waiting"

_LOCK = threading.Lock()


@dataclass
class _WaitingContext:
    relay_server: str
    task: Any
    operation_id: str
    session_id: str
    site: str
    site_label: str
    kind: str
    expect_view: bool
    card_versions: list[tuple[str, str]]
    card: Mapping[str, Any] | None = None
    card_outputs: list[dict[str, Any]] | None = None


def is_service_wait_reason(reason: str) -> bool:
    """Return True when ``reason`` indicates a required backing service is not serving yet."""
    return reason in SERVICE_WAIT_REASONS


def _waiting_map(app: Any) -> dict[str, _WaitingContext]:
    state = getattr(app, "state", None)
    if state is None:
        return {}
    mapping = getattr(state, "_relay_run_view_waiting_contexts", None)
    if not isinstance(mapping, dict):
        mapping = {}
        state._relay_run_view_waiting_contexts = mapping
    return mapping


def _service_wait_notices(app: Any) -> dict[tuple[str, str], str]:
    state = getattr(app, "state", None)
    if state is None:
        return {}
    mapping = getattr(state, "_relay_run_view_service_wait_keys", None)
    if not isinstance(mapping, dict):
        mapping = {}
        state._relay_run_view_service_wait_keys = mapping
    return mapping


def remember_waiting_context(
    app: Any,
    *,
    relay_server: str,
    task: Any,
    operation_id: str,
    site: str,
    site_label: str,
    kind: str,
    expect_view: bool,
    card_versions: Sequence[tuple[str, str]],
    card: Mapping[str, Any] | None = None,
    card_outputs: list[dict[str, Any]] | None = None,
) -> None:
    """Remember how to re-run ``_process_operation`` when a service comes up."""
    if app is None or not operation_id:
        return
    session_id = str(getattr(getattr(task, "owner", None), "session_id", "") or "")
    with _LOCK:
        _waiting_map(app)[operation_id] = _WaitingContext(
            relay_server=relay_server,
            task=task,
            operation_id=operation_id,
            session_id=session_id,
            site=site,
            site_label=site_label,
            kind=kind,
            expect_view=expect_view,
            card_versions=list(card_versions),
            card=dict(card) if isinstance(card, Mapping) else None,
            card_outputs=list(card_outputs) if isinstance(card_outputs, list) else None,
        )


def clear_waiting_context(app: Any, operation_id: str) -> None:
    """Drop stored service-wait context once an operation no longer waits."""
    if app is None or not operation_id:
        return
    with _LOCK:
        _waiting_map(app).pop(operation_id, None)


def wake_waiting_for_service(
    app: Any,
    *,
    session_id: str = "",
    site: str = "",
) -> int:
    """Immediately re-check operations waiting for a service to start serving."""
    if app is None:
        return 0
    mgr = relay_run_views(app)
    with _LOCK:
        candidates = list(_waiting_map(app).values())
    woken = 0
    from clio_agent.gact.relay_run_views import (  # noqa: PLC0415
        _process_operation,
        _schedule_coro,
    )

    for ctx in candidates:
        if session_id and ctx.session_id and ctx.session_id != session_id:
            continue
        if site and ctx.site and ctx.site != site:
            continue
        entries = mgr.entries_for_operation(ctx.operation_id)
        if not any(e.status == "waiting_for_service" for e in entries):
            clear_waiting_context(app, ctx.operation_id)
            continue
        mgr.cancel_retry(ctx.operation_id)
        if not mgr.begin_check(ctx.operation_id, force=True):
            continue
        coro = _process_operation(
            app,
            ctx.relay_server,
            ctx.task,
            operation_id=ctx.operation_id,
            site=ctx.site,
            site_label=ctx.site_label,
            kind=ctx.kind,
            reply_result=None,
            card=ctx.card,
            card_outputs=ctx.card_outputs,
            expect_view=ctx.expect_view,
            card_versions=ctx.card_versions,
        )
        if _schedule_coro(app, coro, name=f"relay-run-view-wake:{ctx.operation_id}"):
            woken += 1
        else:
            mgr.end_check(ctx.operation_id)
    return woken


async def publish_waiting_for_service(
    app: Any,
    entry: RunViewEntry,
    *,
    reason: str,
    detail: str,
) -> None:
    """Record a typed pending state while waiting for a backing service to serve."""
    entry.status = "waiting_for_service"
    entry.failure_reason = ""
    entry.failure_detail = ""
    entry.descriptor["_waiting_reason"] = reason
    entry.descriptor["_waiting_detail"] = detail

    notice_key = f"{reason}:{detail}"
    entry_key = (entry.operation_id, entry.output_name)
    with _LOCK:
        notices = _service_wait_notices(app)
        if notices.get(entry_key) == notice_key:
            return
        notices[entry_key] = notice_key

    ev = _entry_evidence(entry)
    ev["waiting_reason"] = reason
    ev["waiting_detail"] = detail
    stream_audit(
        RELAY_RUN_VIEW_WAITING,
        session_id=entry.session_id,
        operation_id=entry.operation_id,
        output=entry.output_name,
        state="waiting_for_service",
        reason=reason,
        detail=detail,
    )
    bus = getattr(getattr(app, "state", None), "bus", None)
    if bus is not None:
        bus.publish(Event(type=RELAY_RUN_VIEW_WAITING, session_id=entry.session_id, payload=ev))

    from clio_agent.gact.relay_run_views import (  # noqa: PLC0415
        _mail_view_change,
        _record_person_notice,
    )

    await asyncio.to_thread(_record_person_notice, app, entry, state="waiting_for_service")
    await asyncio.to_thread(
        _mail_view_change,
        app,
        entry,
        change_kind="run_view_waiting",
        message=(
            f"Run view for {entry.operation_id} ({entry.output_name}) is waiting for its "
            f"service to start ({reason}): {detail}"
        ),
        extra={"to": "waiting_for_service", "reason": reason, "detail": detail},
    )


def clear_service_wait_state(app: Any, entry: RunViewEntry) -> None:
    """Remove transient waiting metadata once a view attaches or ends."""
    entry.descriptor.pop("_waiting_reason", None)
    entry.descriptor.pop("_waiting_detail", None)
    with _LOCK:
        _service_wait_notices(app).pop((entry.operation_id, entry.output_name), None)


def reconcile_pre_attach_frames(
    entry: RunViewEntry,
    wire: Mapping[str, Any],
) -> tuple[bool, bool]:
    """Read frames written before a view attached and return ``(first_arrived, later_arrived)``."""
    timesteps = _extract_timesteps_from_view_result(wire)
    if timesteps <= 0:
        return False, False
    return _update_frame_evidence(entry, view_timesteps=timesteps)


def _norm_path(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return ""
    return os.path.normpath(raw.strip()).replace("\\", "/").rstrip("/")


def _collect_strings(value: Any) -> list[str]:
    out: list[str] = []
    if isinstance(value, str):
        if value.strip():
            out.append(value.strip())
    elif isinstance(value, Mapping):
        for item in value.values():
            out.extend(_collect_strings(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            out.extend(_collect_strings(item))
    return out


def _record_matches_entry(
    app: Any,
    record: Any,
    entry: RunViewEntry,
    *,
    pvserver: str | None = None,
) -> bool:
    """Return True when ``record`` views the same run/service/output as ``entry``."""
    tool_input = getattr(record, "tool_input", None)
    if not isinstance(tool_input, Mapping):
        return False
    texts = _collect_strings(tool_input)
    if not texts:
        return False

    target_pv = (pvserver or entry.pvserver or "").strip()
    if target_pv and any(target_pv in text for text in texts):
        return True

    target_path = _norm_path(entry.descriptor.get("path"))
    if target_path:
        norm_texts = [_norm_path(t) for t in texts]
        if any(
            nt == target_path or nt.endswith(f"/{os.path.basename(target_path)}")
            for nt in norm_texts
            if nt
        ):
            # Require either exact path match or same parent folder to avoid coincidental basenames.
            parent = os.path.dirname(target_path)
            if any(nt == target_path or (parent and parent in nt) for nt in norm_texts):
                return True

    if entry.operation_id and any(entry.operation_id in text for text in texts):
        return True

    from clio_agent.gact import mcp_app_served_address  # noqa: PLC0415

    for item in mcp_app_served_address.provenance(app, tool_input):
        if item.get("operation") == entry.operation_id:
            return True
        if target_pv and item.get("token") == target_pv:
            return True
    return False


def find_agent_view_for_run(
    app: Any,
    entry: RunViewEntry,
    *,
    pvserver: str | None = None,
) -> Any | None:
    """Return a live non-harness view already showing this run, if one exists."""
    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    mgr = relay_run_views(app)
    harness_app_ids = {
        e.app_instance_id
        for e in mgr.entries_for_operation(entry.operation_id)
        if e.app_instance_id and e.status != "superseded"
    }
    registry = _registry(app)
    for rec in reversed(registry.records_for_session(entry.session_id)):
        app_id = getattr(rec, "app_instance_id", "")
        if not app_id or app_id in harness_app_ids:
            continue
        if _record_matches_entry(app, rec, entry, pvserver=pvserver):
            return rec
    return None


def retire_auto_views_for_agent_view(app: Any, record: Any) -> list[str]:
    """Retire any harness auto-opened view superseded by an agent-opened ``record``."""
    from clio_agent.gact import view_call_transcript  # noqa: PLC0415

    if view_call_transcript.is_harness_call():
        return []
    session_id = getattr(record, "session_id", "")
    new_app_id = getattr(record, "app_instance_id", "")
    if not session_id or not new_app_id:
        return []

    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    mgr = relay_run_views(app)
    registry = _registry(app)
    retired: list[str] = []
    with mgr._lock:
        entries = [e for e in mgr._entries.values() if e.session_id == session_id]
    for entry in entries:
        old_id = entry.app_instance_id
        if not old_id or old_id == new_app_id or entry.status == "superseded":
            continue
        if not _record_matches_entry(app, record, entry):
            continue
        entry.app_instance_id = new_app_id
        entry.status = "superseded"
        clear_service_wait_state(app, entry)
        registry.remove(old_id, reason="replaced")
        retired.append(old_id)
    return retired


__all__ = [
    "RELAY_RUN_VIEW_WAITING",
    "SERVICE_WAIT_REASONS",
    "clear_service_wait_state",
    "clear_waiting_context",
    "find_agent_view_for_run",
    "is_service_wait_reason",
    "publish_waiting_for_service",
    "reconcile_pre_attach_frames",
    "remember_waiting_context",
    "retire_auto_views_for_agent_view",
    "wake_waiting_for_service",
]
