"""Launch-time view opening and typed frame evidence for relay runs and services.

When a ``clio-relay`` ``run`` or ``serve`` operation declares a view descriptor
(``clio.view-descriptor.v1`` on an output's ``metadata.view``), CLIO opens that
run's view for the person as the run starts, routing it through the existing
view tools (ParaView via the run's served ``pvserver`` when relay serves one,
otherwise the declared reader). Nothing here is per-app or per-adapter.

Every failure to open a declared view (no ``pvserver``, missing reader, path not
yet written, invalid descriptor, tool error) is surfaced to both the person and
the agent as typed evidence—never silently dropped or downgraded. While the run
continues, CLIO tracks whether a first frame and a later frame have appeared,
together with the time since the last frame, and attaches that typed evidence to
task wakes and status reads.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.arc.task_types import MailItem, TaskSnapshot
from clio_agent.gact.events import Event
from clio_agent.gact.native_work import now
from clio_agent.gact.relay_run_view_evidence import (
    RelayRunViews,
    RunViewEntry,
    _card_view_outputs,
    _entry_evidence,
    _entry_line,
    _extract_card_software,
    _extract_execution_dir,
    _extract_outputs,
    _extract_pvserver_from_card,
    _extract_pvserver_from_structured,
    _extract_pvserver_link_state,
    _extract_structured_software,
    _extract_view_descriptor,
    _format_run_view_notice_payload,
    _match_connector_versions,
    _output_frame_signals,
    _output_is_available,
    _update_frame_evidence,
    relay_run_views,
    view_evidence,
    view_evidence_line,
)
from clio_agent.runtime.stream_audit import stream_audit
from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META
from clio_agent.tools.tool_observation import quiet_harness_call

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = [
    "RELAY_RUN_VIEW_FAILED",
    "RELAY_RUN_VIEW_OPENED",
    "RELAY_RUN_VIEW_WAITING",
    "RelayRunViews",
    "RunViewEntry",
    "observe_task",
    "relay_run_views",
    "view_evidence",
    "view_evidence_line",
]

logger = logging.getLogger(__name__)

RELAY_RUN_VIEW_OPENED = "relay.run_view.opened"
RELAY_RUN_VIEW_WAITING = "relay.run_view.waiting"
RELAY_RUN_VIEW_FAILED = "relay.run_view.failed"

_VIEW_SCHEMA = "clio.view-descriptor.v1"
_DESCRIBE_TIMEOUT_S = 45.0
_OPEN_VIEW_TIMEOUT_S = 300.0
_ACTIVE_PHASES = frozenset({"running", "ready", "starting", "serving"})
_TERMINAL_PHASES = frozenset(
    {"cancelled", "canceled", "completed", "complete", "failed", "stopped", "ended"}
)
_RELAY_OP_META = "ai.iowarp.relay/operation"
_RETRYABLE_REASONS = frozenset(
    {
        "no_pvserver",
        "path_not_written",
        "pvserver_join_failed",
        "viewer_busy",
        "describe_timeout",
        "open_view_timeout",
    }
)


def _schedule_backoff_retry(
    app: FastAPI,
    relay_server: str,
    task: TaskSnapshot,
    *,
    operation_id: str,
    site: str,
    site_label: str,
    kind: str,
    expect_view: bool,
    card_versions: list[tuple[str, str]] | tuple[tuple[str, str], ...],
) -> None:
    """Retry opening a declared view with backoff while the run is still active."""
    from clio_agent.gact.routes._compute_operations import is_operation_terminal  # noqa: PLC0415

    if is_operation_terminal(app, operation_id):
        relay_run_views(app).cancel_retry(operation_id)
        return
    mgr = relay_run_views(app)
    delay_s = mgr.next_retry_delay(operation_id)
    if delay_s is None:
        return

    async def _delayed() -> None:
        try:
            await asyncio.sleep(delay_s)
        except asyncio.CancelledError:
            return
        if is_operation_terminal(app, operation_id):
            mgr.cancel_retry(operation_id)
            return
        if not mgr.begin_check(operation_id, force=True):
            return
        await _process_operation(
            app,
            relay_server,
            task,
            operation_id=operation_id,
            site=site,
            site_label=site_label,
            kind=kind,
            expect_view=expect_view,
            card_versions=card_versions,
        )

    loop: asyncio.AbstractEventLoop | None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = getattr(getattr(app, "state", None), "mcp_app_loop", None)
    if isinstance(loop, asyncio.AbstractEventLoop) and not loop.is_closed():
        t = loop.create_task(_delayed(), name=f"relay-run-views-retry:{operation_id}")
        mgr.set_retry_task(operation_id, t)


def _version_series(version: str) -> str:
    """Return ``major.minor`` series for version matching (e.g. ``5.13.1`` -> ``5.13``)."""
    parts = [p for p in version.strip().split(".") if p]
    return ".".join(parts[:2]) if len(parts) >= 2 else version.strip()


def _schedule_coro(app: FastAPI, coro: Any, *, name: str) -> bool:
    """Schedule ``coro`` on the running loop or the app's captured event loop."""
    try:
        running_loop = asyncio.get_running_loop()
    except RuntimeError:
        running_loop = None

    if running_loop is not None and not running_loop.is_closed():
        running_loop.create_task(coro, name=name)
        return True

    app_loop = getattr(getattr(app, "state", None), "mcp_app_loop", None)
    if isinstance(app_loop, asyncio.AbstractEventLoop) and not app_loop.is_closed():
        fut = asyncio.run_coroutine_threadsafe(coro, app_loop)

        def _log_future_error(done_fut: Any) -> None:
            try:
                exc = done_fut.exception()
            except Exception:  # noqa: BLE001
                return
            if exc is not None:
                logger.warning("relay_run_views_task_failed name=%s error=%r", name, exc)

        fut.add_done_callback(_log_future_error)
        return True

    coro.close()
    return False


async def _ensure_connector_version(app: FastAPI, connector_id: str, version: str | None) -> bool:
    """Configure a connector's declared ``version`` need from a relay card's typed software.

    Setting the connector value triggers its MCP server (e.g. ``clio-kit``'s
    ParaView server) to prefetch the matching client in the background as soon
    as the service is submitted rather than waiting for the first frame.
    """
    cid = connector_id.strip()
    ver = (version or "").strip()
    if not cid or not ver or app is None:
        return False
    series = _version_series(ver)
    mgr = relay_run_views(app)
    lock = mgr._connector_version_lock
    if not isinstance(lock, asyncio.Lock):
        lock = asyncio.Lock()
        mgr._connector_version_lock = lock
    async with lock:
        if mgr._applied_connector_versions.get(cid) == series:
            return True
        try:
            from clio_agent.connectors import state as connectors_state  # noqa: PLC0415
            from clio_agent.gact import connectors_service  # noqa: PLC0415

            choice = await asyncio.to_thread(connectors_state.choice, cid)
            current = str((choice.values or {}).get("version") or "").strip()
            if current and _version_series(current) == series and choice.enabled:
                mgr._applied_connector_versions[cid] = series
                return True
            if not choice.enabled:
                await asyncio.to_thread(connectors_state.update, cid, enabled=True)
            await connectors_service.set_values(app, cid, {"version": ver}, by_agent=True)
            mgr._applied_connector_versions[cid] = series
            stream_audit(
                "relay.run_view.connector_version",
                connector_id=cid,
                version=ver,
                series=series,
                status="applied",
            )
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "relay_run_views_connector_version_failed connector=%s version=%s error=%r",
                cid,
                ver,
                exc,
            )
            stream_audit(
                "relay.run_view.connector_version",
                connector_id=cid,
                version=ver,
                series=series,
                status="failed",
                error=str(exc),
            )
            return False


def _extract_site(raw_site: Any) -> tuple[str, str]:
    """Extract ``(site_id, site_label)`` from a relay site string or ``{id, label}`` object."""
    if isinstance(raw_site, Mapping):
        site_id = str(raw_site.get("id") or raw_site.get("name") or "").strip()
        site_label = str(raw_site.get("label") or raw_site.get("name") or site_id).strip()
        return site_id, site_label
    text = str(raw_site or "").strip()
    return text, text


def _classify_open_error(detail: str) -> str:
    low = detail.lower()
    if "paraview_version_needed" in low:
        return "paraview_version_needed"
    if "mcp_namespace_instance_held" in low:
        return "viewer_busy"
    if "pvserver_join_failed" in low:
        return "pvserver_join_failed"
    if any(
        tok in low
        for tok in (
            "no such file",
            "does not exist",
            "not found",
            "no files match",
            "empty",
            "cannot find",
            "path not",
            "source_not_ready",
            "not ready",
            "no timesteps",
            "no data yet",
        )
    ):
        return "path_not_written"
    if any(tok in low for tok in ("pvserver", "connection refused", "connect failed")):
        return "no_pvserver"
    if any(tok in low for tok in ("timed out", "timeout")):
        return "open_view_timeout"
    if any(tok in low for tok in ("unknown reader", "no reader", "reader not found")):
        return "reader_missing"
    return "tool_error"


def _describe_view_target(entry: RunViewEntry, *, pvserver: str | None) -> str:
    """Return a plain-language target description for view open errors and timeouts."""
    path = str(entry.descriptor.get("path") or "").strip()
    parts = [f"output {entry.output_name!r}"]
    if path:
        parts.append(f"at {path}")
    if pvserver:
        parts.append(f"via pvserver {pvserver}")
    return " ".join(parts)


def _prepare_namespace(executor: Any, namespace: str) -> bool:
    """Prepare and mount one lazy MCP namespace the way tool calls and plugin tabs do."""

    from clio_agent.gact.mcp_background_prepare import (  # noqa: PLC0415
        ensure_namespace_ready_for_call,
    )

    specs = getattr(executor, "_clio_namespace_specs", None)
    if not isinstance(specs, Mapping) or namespace not in specs:
        return False
    try:
        ensure_namespace_ready_for_call(executor, namespace, specs[namespace])
    except Exception:  # noqa: BLE001
        logger.debug("relay_run_views ensure_namespace_ready_for_call failed ns=%s", namespace)
        return False
    return True


def _prepare_matching_view_namespaces(executor: Any, reader: str) -> bool:
    """Connect and mount any unprepared view-reader MCP namespace matching ``reader`` or ParaView."""

    specs = getattr(executor, "_clio_namespace_specs", None)
    if not isinstance(specs, Mapping):
        return False
    is_prepared = getattr(executor, "is_namespace_prepared", None)
    needles = {"paraview"}
    if reader:
        needles.add(reader.lower())
    prepared_any = False
    for ns in list(specs.keys()):
        low = str(ns).lower()
        if not any(n in low for n in needles):
            continue
        if callable(is_prepared) and is_prepared(ns):
            continue
        if _prepare_namespace(executor, str(ns)):
            prepared_any = True
    return prepared_any


def _select_view_tool(
    executor: Any,
    descriptor: Mapping[str, Any],
    *,
    pvserver: str | None,
    site: str,
    site_label: str = "",
    operation_id: str,
    output_name: str,
) -> tuple[str | None, dict[str, Any], str, str]:
    """Select the existing view tool for ``descriptor``.

    Returns ``(full_tool_name, args, failure_reason, failure_detail)``.
    """

    definitions = executor.get_all_tool_definitions() or {}
    path = str(descriptor.get("path") or "").strip()
    reader = str(descriptor.get("reader") or "").strip()
    fmt = str(descriptor.get("format") or "").strip()
    growing = bool(descriptor.get("growing", True))

    if not path:
        return (
            None,
            {},
            "descriptor_invalid",
            f"View descriptor for {output_name!r} on {operation_id} has no path.",
        )

    def _has_ui_meta(tool: Any) -> bool:
        meta = tool.get("meta") if isinstance(tool, Mapping) else getattr(tool, "meta", None)
        if not isinstance(meta, Mapping):
            meta = tool.get("_meta") if isinstance(tool, Mapping) else None
        if not isinstance(meta, Mapping):
            return False
        ui = meta.get("ui")
        return isinstance(ui, Mapping) and bool(ui.get("resourceUri"))

    def _scan(
        defs: Mapping[str, Any],
    ) -> tuple[str | None, Mapping[str, Any], str | None, Mapping[str, Any]]:
        ov_tool: str | None = None
        ov_props: Mapping[str, Any] = {}
        rm_tool: str | None = None
        rm_props: Mapping[str, Any] = {}
        rm_score = -1
        for full_name, tool in defs.items():
            schema = (
                tool.get("inputSchema")
                if isinstance(tool, Mapping)
                else getattr(tool, "inputSchema", None)
            )
            props = schema.get("properties", {}) if isinstance(schema, Mapping) else {}
            if not isinstance(props, Mapping):
                props = {}
            low_name = full_name.lower()
            if low_name.endswith("_open_view") or low_name == "open_view":
                if "view" in props or "pvserver" in props or "path" in props:
                    ov_tool = full_name
                    ov_props = props
                    continue
            if reader and reader.lower() in low_name and "path" in props:
                has_ui = _has_ui_meta(tool)
                is_open = "open" in low_name
                if not (has_ui or is_open):
                    continue
                score = (2 if has_ui else 0) + (1 if is_open else 0)
                if score > rm_score:
                    rm_score = score
                    rm_tool = full_name
                    rm_props = props
        return ov_tool, ov_props, rm_tool, rm_props

    open_view_tool, open_view_props, reader_match_tool, reader_match_props = _scan(definitions)
    if (pvserver and not open_view_tool) or (not open_view_tool and not reader_match_tool):
        if _prepare_matching_view_namespaces(executor, reader):
            definitions = executor.get_all_tool_definitions() or {}
            open_view_tool, open_view_props, reader_match_tool, reader_match_props = _scan(
                definitions
            )

    if pvserver:
        if not open_view_tool:
            return (
                None,
                {},
                "reader_missing",
                f"Run {operation_id} served pvserver at {pvserver} for view {output_name!r}, "
                "but no ParaView open_view tool is connected.",
            )
        args: dict[str, Any] = {"path": path, "growing": growing}
        if "view" in open_view_props:
            args["view"] = dict(descriptor)
        if "pvserver" in open_view_props:
            args["pvserver"] = pvserver
        return open_view_tool, args, "", ""

    if reader_match_tool and not (
        open_view_tool and reader and reader.lower() in open_view_tool.lower()
    ):
        args = {"path": path}
        if "view" in reader_match_props:
            args["view"] = dict(descriptor)
        return reader_match_tool, args, "", ""

    if open_view_tool:
        is_local = site.lower() in {"", "local", "localhost"} or os.path.exists(path)
        if not is_local:
            display_site = site_label or site
            return (
                None,
                {},
                "no_pvserver",
                f"Run {operation_id} on site {display_site!r} declared view {output_name!r} at "
                f"{path}, which needs a pvserver served for this run in this session (none is "
                "serving yet).",
            )
        args = {"path": path, "growing": growing}
        if "view" in open_view_props:
            args["view"] = dict(descriptor)
        return open_view_tool, args, "", ""

    return (
        None,
        {},
        "reader_missing",
        f"No view tool is available for declared reader {reader or '(unspecified)'!r} "
        f"(format {fmt or '(unspecified)'!r}) on run {operation_id}.",
    )


def _mail_view_change(
    app: FastAPI,
    entry: RunViewEntry,
    *,
    change_kind: str,
    message: str,
    extra: Mapping[str, Any] | None = None,
) -> None:
    history = getattr(app.state, "task_history", None)
    if history is None or not entry.handle or not entry.session_id:
        return
    try:
        with history.serialized():
            payload: dict[str, Any] = {
                "handle": entry.handle,
                "operation_id": entry.operation_id,
                "status": "running",
                "message": message,
                "changes": [{"field": change_kind, "output": entry.output_name, **(extra or {})}],
                "view": _entry_evidence(entry),
                "details": _entry_line(entry),
            }
            content = history.write_content(entry.session_id, payload)
            identity = (
                f"run_view:{entry.handle}:{entry.output_name}:{change_kind}:{uuid.uuid4().hex[:8]}"
            )
            history.record_mail(
                MailItem(
                    id=identity,
                    recipient_session=entry.session_id,
                    kind="task_change",
                    content=content,
                    created_at=now(),
                    handle=entry.handle,
                )
            )
    except Exception:  # noqa: BLE001
        logger.exception(
            "relay_run_view_mail_failed operation=%s output=%s kind=%s",
            entry.operation_id,
            entry.output_name,
            change_kind,
        )


def _record_person_notice(app: FastAPI, entry: RunViewEntry, *, state: str) -> None:
    """Emit a run-view notice through the shared harness injection path (never raw assistant prose)."""

    try:
        from clio_agent.gact.runtime.globals import _iso_from_epoch  # noqa: PLC0415
        from clio_agent.gact.session_store import _append_session_message  # noqa: PLC0415
        from clio_agent.gact.tool_observer import (  # noqa: PLC0415
            _append_live_assistant_part,
            _session_turn_transcript,
        )
        from clio_agent.gact.types import Message, Part  # noqa: PLC0415

        text, meta = _format_run_view_notice_payload(entry, state=state)
        part = Part(
            id=f"part_runview_{uuid.uuid4().hex[:8]}",
            type="injection",
            source="relay_run_view",
            text=text,
            metadata={"actor": "algorithm", **meta},
        )
        if _session_turn_transcript(app, entry.session_id) is not None:
            _append_live_assistant_part(app, entry.session_id, part)
            return
        ts = _iso_from_epoch(time.time())
        message = Message(
            id=f"msg_runview_{uuid.uuid4().hex[:12]}",
            session_id=entry.session_id,
            role="system",
            created_at=ts,
            updated_at=ts,
            parts=[part],
            metadata={"system_injection": True, **meta},
        )
        _append_session_message(app, entry.session_id, message)
        bus = getattr(app.state, "bus", None)
        if bus is not None:
            bus.publish(
                Event(
                    type="message.created", session_id=entry.session_id, payload=message.to_wire()
                )
            )
    except Exception:  # noqa: BLE001
        logger.debug("relay_run_view_person_notice_failed op=%s", entry.operation_id)


async def _publish_waiting_notice(app: FastAPI, entry: RunViewEntry) -> None:
    """Record that a declared view has no frames yet and is waiting to open."""

    ev = _entry_evidence(entry)
    stream_audit(
        RELAY_RUN_VIEW_WAITING,
        session_id=entry.session_id,
        operation_id=entry.operation_id,
        output=entry.output_name,
        path=str(entry.descriptor.get("path") or ""),
    )
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        bus.publish(Event(type=RELAY_RUN_VIEW_WAITING, session_id=entry.session_id, payload=ev))
    await asyncio.to_thread(_record_person_notice, app, entry, state="waiting_for_frame")
    path = str(entry.descriptor.get("path") or "").strip()
    path_note = f" at {path}" if path else ""
    await asyncio.to_thread(
        _mail_view_change,
        app,
        entry,
        change_kind="run_view_waiting",
        message=(
            f"Run view for {entry.operation_id} ({entry.output_name}) is waiting for its "
            f"first frame (no frames written yet{path_note})."
        ),
        extra={"to": "waiting_for_frame", "path": path},
    )


def _publish_failure_notice_sync(app: FastAPI, entry: RunViewEntry) -> None:
    """Synchronous failure publication used when no event loop is available."""

    key = f"{entry.failure_reason}:{entry.failure_detail}"
    if entry.notified_failure_key == key:
        return
    entry.notified_failure_key = key
    ev = _entry_evidence(entry)
    stream_audit(
        RELAY_RUN_VIEW_FAILED,
        session_id=entry.session_id,
        operation_id=entry.operation_id,
        output=entry.output_name,
        reason=entry.failure_reason,
        detail=entry.failure_detail,
    )
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        bus.publish(Event(type=RELAY_RUN_VIEW_FAILED, session_id=entry.session_id, payload=ev))
    _record_person_notice(app, entry, state="failed")
    _mail_view_change(
        app,
        entry,
        change_kind="run_view",
        message=(
            f"Run view for {entry.operation_id} ({entry.output_name}) could not be opened "
            f"[{entry.failure_reason}]: {entry.failure_detail}"
        ),
        extra={"to": "failed", "reason": entry.failure_reason, "detail": entry.failure_detail},
    )


async def _publish_failure_notice(app: FastAPI, entry: RunViewEntry) -> None:
    """Tell the person and the agent plainly why a declared view could not be opened."""

    key = f"{entry.failure_reason}:{entry.failure_detail}"
    if entry.notified_failure_key == key:
        return
    entry.notified_failure_key = key
    ev = _entry_evidence(entry)
    stream_audit(
        RELAY_RUN_VIEW_FAILED,
        session_id=entry.session_id,
        operation_id=entry.operation_id,
        output=entry.output_name,
        reason=entry.failure_reason,
        detail=entry.failure_detail,
    )
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        bus.publish(Event(type=RELAY_RUN_VIEW_FAILED, session_id=entry.session_id, payload=ev))
    await asyncio.to_thread(_record_person_notice, app, entry, state="failed")
    await asyncio.to_thread(
        _mail_view_change,
        app,
        entry,
        change_kind="run_view",
        message=(
            f"Run view for {entry.operation_id} ({entry.output_name}) could not be opened "
            f"[{entry.failure_reason}]: {entry.failure_detail}"
        ),
        extra={"to": "failed", "reason": entry.failure_reason, "detail": entry.failure_detail},
    )


async def _publish_opened_notice(app: FastAPI, entry: RunViewEntry) -> None:
    if entry.notified_open:
        return
    entry.notified_open = True
    ev = _entry_evidence(entry)
    stream_audit(
        RELAY_RUN_VIEW_OPENED,
        session_id=entry.session_id,
        operation_id=entry.operation_id,
        output=entry.output_name,
        tool=entry.tool_name,
        app_instance_id=entry.app_instance_id,
        pvserver=entry.pvserver or "",
    )
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        bus.publish(Event(type=RELAY_RUN_VIEW_OPENED, session_id=entry.session_id, payload=ev))
    where = f"pvserver={entry.pvserver}" if entry.pvserver else "local"
    await asyncio.to_thread(
        _mail_view_change,
        app,
        entry,
        change_kind="run_view",
        message=(
            f"Run view opened for {entry.operation_id} ({entry.output_name}) via {entry.tool_name} "
            f"(app_instance_id={entry.app_instance_id or 'pending'}, {where}, "
            f"path={entry.descriptor.get('path')})."
        ),
        extra={
            "to": "open",
            "tool": entry.tool_name,
            "app_instance_id": entry.app_instance_id,
            "pvserver": entry.pvserver,
        },
    )


async def _describe_operation(
    app: FastAPI, session_id: str, relay_server: str, operation_id: str
) -> tuple[Mapping[str, Any] | None, str, str]:
    from clio_agent.gact.mcp_apps import _run_bound, call_tool_result_to_wire  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_permission_layers import person_answered  # noqa: PLC0415
    from clio_agent.gact.server_actions import (  # noqa: PLC0415
        _listed_name,
        error_text,
        is_error_result,
        server_tools,
    )

    def _call(executor: Any) -> Any:
        tools_by_name = {_listed_name(t): t for t in server_tools(executor, relay_server)}
        if "describe" not in tools_by_name and _prepare_namespace(executor, relay_server):
            tools_by_name = {_listed_name(t): t for t in server_tools(executor, relay_server)}
        if "describe" not in tools_by_name:
            return None
        full = f"{relay_server}_describe"
        with person_answered(full), quiet_harness_call():
            return executor.call_tool_result(full, {"job": operation_id})

    try:
        raw = await asyncio.wait_for(
            _run_bound(app, session_id, _call), timeout=_DESCRIBE_TIMEOUT_S
        )
    except TimeoutError:
        return (
            None,
            "describe_timeout",
            f"Timed out describing operation {operation_id} after {_DESCRIBE_TIMEOUT_S:.0f}s.",
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("relay_run_views describe failed op=%s error=%r", operation_id, exc)
        exc_text = str(exc).strip() or type(exc).__name__
        return None, "describe_failed", f"Could not describe operation {operation_id}: {exc_text}"
    if raw is None:
        return (
            None,
            "describe_unavailable",
            f"Relay server {relay_server!r} has no describe tool for operation {operation_id}.",
        )
    wire = call_tool_result_to_wire(raw)
    structured = wire.get("structuredContent")
    if isinstance(structured, Mapping):
        return structured, "", ""
    if is_error_result(raw):
        return (
            None,
            "describe_failed",
            error_text(raw) or f"describe(job={operation_id!r}) returned an error.",
        )
    return (
        None,
        "describe_empty",
        f"describe(job={operation_id!r}) returned no structured operation data.",
    )


async def _open_view_for_entry(
    app: FastAPI,
    entry: RunViewEntry,
    *,
    pvserver: str | None,
    pvserver_version: str | None = None,
    is_terminal: bool = False,
) -> tuple[bool, bool]:
    from clio_agent.gact.mcp_apps import (  # noqa: PLC0415
        _registry,
        _run_bound,
        call_tool_result_to_wire,
    )
    from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
        clear_service_wait_state,
        find_agent_view_for_run,
        is_service_wait_reason,
        publish_waiting_for_service,
        reconcile_pre_attach_frames,
    )
    from clio_agent.gact.runtime.tool_permission_layers import person_answered  # noqa: PLC0415
    from clio_agent.gact.server_actions import error_text, is_error_result  # noqa: PLC0415

    existing_agent = find_agent_view_for_run(app, entry, pvserver=pvserver)
    if existing_agent is not None:
        entry.status = "superseded"
        entry.app_instance_id = getattr(existing_agent, "app_instance_id", "")
        entry.pvserver = pvserver
        clear_service_wait_state(app, entry)
        return False, False

    if pvserver and pvserver_version:
        await _ensure_connector_version(app, "paraview", pvserver_version)

    entry.status = "opening"
    entry.pvserver = pvserver
    registry = _registry(app)
    before_ids = {
        rec.app_instance_id
        for rec in registry.records_for_session(entry.session_id)
        if getattr(rec, "app_instance_id", None)
    }

    chosen_tool: list[str] = []

    def _call(executor: Any) -> tuple[Any, str, str]:
        tool_name, args, reason, detail = _select_view_tool(
            executor,
            entry.descriptor,
            pvserver=pvserver,
            site=entry.site,
            site_label=entry.site_label,
            operation_id=entry.operation_id,
            output_name=entry.output_name,
        )
        if not tool_name:
            return None, reason, detail
        chosen_tool.append(tool_name)
        from clio_agent.gact import view_call_transcript  # noqa: PLC0415

        with view_call_transcript.collecting(
            app,
            entry.session_id,
            always_record=True,
            origin=view_call_transcript.HARNESS_VIEW_CALL_ORIGIN,
        ):
            with person_answered(tool_name), quiet_harness_call():
                return executor.call_tool_result(tool_name, args), "", ""

    started_at = time.monotonic()
    target_desc = _describe_view_target(entry, pvserver=pvserver)
    try:
        raw, reason, detail = await asyncio.wait_for(
            _run_bound(app, entry.session_id, _call), timeout=_OPEN_VIEW_TIMEOUT_S
        )
    except TimeoutError as exc:
        elapsed_s = time.monotonic() - started_at
        waited_s = elapsed_s if elapsed_s >= 1.0 else _OPEN_VIEW_TIMEOUT_S
        if chosen_tool:
            entry.tool_name = chosen_tool[0]
        tool_label = chosen_tool[0] if chosen_tool else "view tool"
        exc_text = str(exc).strip()
        extra = f": {exc_text}" if exc_text else ""
        entry.status = "failed"
        entry.failure_reason = "open_view_timeout"
        entry.failure_detail = (
            f"Timed out after {waited_s:.0f}s waiting for {tool_label} to open "
            f"{target_desc}{extra}."
        )
        await _publish_failure_notice(app, entry)
        return False, False
    except Exception as exc:  # noqa: BLE001
        if chosen_tool:
            entry.tool_name = chosen_tool[0]
        exc_text = str(exc).strip() or type(exc).__name__
        entry.status = "failed"
        if chosen_tool:
            entry.failure_reason = _classify_open_error(exc_text)
            entry.failure_detail = f"{chosen_tool[0]} failed opening {target_desc}: {exc_text}"
        else:
            entry.failure_reason = "executor_unavailable"
            entry.failure_detail = f"Could not invoke view tool for {target_desc}: {exc_text}"
        await _publish_failure_notice(app, entry)
        return False, False

    if chosen_tool:
        entry.tool_name = chosen_tool[0]

    if reason:
        if is_service_wait_reason(reason) and not is_terminal:
            await publish_waiting_for_service(app, entry, reason=reason, detail=detail)
            return False, False
        clear_service_wait_state(app, entry)
        entry.status = "failed"
        entry.failure_reason = reason
        entry.failure_detail = detail
        await _publish_failure_notice(app, entry)
        return False, False

    if is_error_result(raw):
        clear_service_wait_state(app, entry)
        tool_label = chosen_tool[0] if chosen_tool else "view tool"
        raw_text = (error_text(raw) or "").strip()
        detail_text = (
            raw_text
            if raw_text
            else f"{tool_label} returned an error opening {target_desc} (no error text)."
        )
        entry.status = "failed"
        entry.failure_reason = _classify_open_error(detail_text)
        entry.failure_detail = detail_text
        await _publish_failure_notice(app, entry)
        return False, False

    wire = call_tool_result_to_wire(raw)
    after_records = [
        rec
        for rec in registry.records_for_session(entry.session_id)
        if getattr(rec, "app_instance_id", None) not in before_ids
    ]
    opened_rec = after_records[-1] if after_records else None
    previous_app_id = entry.app_instance_id
    new_app_id = getattr(opened_rec, "app_instance_id", "") if opened_rec else ""
    if previous_app_id and new_app_id and previous_app_id != new_app_id:
        registry.remove(previous_app_id, reason="replaced")
    clear_service_wait_state(app, entry)
    entry.tool_name = chosen_tool[0] if chosen_tool else ""
    entry.app_instance_id = new_app_id
    entry.status = "open"
    entry.failure_reason = ""
    entry.failure_detail = ""
    entry.opened_at = now()
    entry.opened_epoch = time.time()

    view_first, view_later = reconcile_pre_attach_frames(entry, wire)
    await _publish_opened_notice(app, entry)
    return view_first, view_later


def _task_status_signature(task: TaskSnapshot, card: Mapping[str, Any]) -> tuple[Any, ...]:
    """Typed status signature of an observed relay task (never wall-clock timestamps).

    Used to gate fallback ``describe`` calls so they fire only on a real status change
    (or a card-carried view/frame change) instead of polling on a timer.
    """
    phase = str(card.get("phase") or card.get("state") or "").strip().lower()
    outcome = str(card.get("outcome") or "").strip().lower()
    comps_raw = card.get("components")
    comps = tuple(
        sorted(
            (str(item.get("id") or ""), str(item.get("state") or ""))
            for item in (comps_raw if isinstance(comps_raw, list) else ())
            if isinstance(item, Mapping)
        )
    )
    cp = card.get("checkpoint")
    cp_latest = cp.get("latest") if isinstance(cp, Mapping) else None
    cp_key = (
        (
            cp.get("count") if isinstance(cp, Mapping) else None,
            cp_latest.get("revision") if isinstance(cp_latest, Mapping) else None,
            cp_latest.get("written_at") if isinstance(cp_latest, Mapping) else None,
            cp_latest.get("path") if isinstance(cp_latest, Mapping) else None,
        )
        if isinstance(cp, Mapping)
        else None
    )
    health = card.get("health")
    health_state = str(health.get("state") or "") if isinstance(health, Mapping) else ""
    link = card.get("link")
    link_state = str(link.get("state") or "") if isinstance(link, Mapping) else ""
    card_outs = _card_view_outputs(card)
    views_key: tuple[Any, ...] | None = None
    if card_outs is not None:
        sig_items: list[tuple[Any, ...]] = []
        for item in card_outs:
            desc = _extract_view_descriptor(item)
            if desc is None:
                continue
            name = str(item.get("name") or item.get("path") or "view").strip()
            cnt, mtime = _output_frame_signals(item, desc)
            state = (
                str(
                    item.get("state")
                    or (
                        item.get("metadata", {}).get("state")
                        if isinstance(item.get("metadata"), Mapping)
                        else ""
                    )
                    or ""
                )
                .strip()
                .lower()
            )
            sig_items.append((name, state, cnt, mtime))
        views_key = tuple(sorted(sig_items))
    return (task.status, phase, outcome, comps, cp_key, health_state, link_state, views_key)


async def _process_operation(
    app: FastAPI,
    relay_server: str,
    task: TaskSnapshot,
    *,
    operation_id: str,
    site: str,
    site_label: str = "",
    kind: str,
    reply_result: Mapping[str, Any] | None = None,
    card: Mapping[str, Any] | None = None,
    card_outputs: list[dict[str, Any]] | None = None,
    expect_view: bool = False,
    card_versions: list[tuple[str, str]] | tuple[tuple[str, str], ...] = (),
) -> None:
    mgr = relay_run_views(app)
    try:
        for cid, ver in card_versions:
            await _ensure_connector_version(app, cid, ver)

        structured: Mapping[str, Any] | None = None
        if isinstance(reply_result, Mapping):
            sc = reply_result.get("structuredContent")
            if isinstance(sc, Mapping):
                structured = sc
        if structured is None and card_outputs is not None:
            structured = {"job": dict(card or {}), "outputs": card_outputs}
        describe_reason = ""
        describe_detail = ""
        if structured is None:
            structured, describe_reason, describe_detail = await _describe_operation(
                app, task.owner.session_id, relay_server, operation_id
            )
        if structured is None:
            if expect_view or describe_reason:
                entry = mgr.get_or_create(
                    operation_id=operation_id,
                    handle=task.handle,
                    session_id=task.owner.session_id,
                    relay_server=relay_server,
                    site=site,
                    site_label=site_label,
                    kind=kind,
                    output_name="view",
                    descriptor={},
                )
                entry.status = "failed"
                entry.failure_reason = describe_reason or "describe_failed"
                entry.failure_detail = (
                    describe_detail or f"Could not inspect run {operation_id} for views."
                )
                await _publish_failure_notice(app, entry)
            if describe_reason == "describe_timeout":
                _schedule_backoff_retry(
                    app,
                    relay_server,
                    task,
                    operation_id=operation_id,
                    site=site,
                    site_label=site_label,
                    kind=kind,
                    expect_view=expect_view,
                    card_versions=card_versions,
                )
            return

        if not site:
            site, site_label = _extract_site(structured.get("site"))

        own_pvserver = _extract_pvserver_from_structured(structured)
        if own_pvserver:
            mgr.note_pvserver(
                session_id=task.owner.session_id,
                site=site,
                operation_id=operation_id,
                address=own_pvserver,
            )
            from clio_agent.gact import mcp_app_served_address  # noqa: PLC0415

            mcp_app_served_address.note_address(
                app, relay_server, operation_id, "pvserver", own_pvserver, site=site
            )
            from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
                wake_waiting_for_service,
            )

            wake_waiting_for_service(app, session_id=task.owner.session_id, site=site)
        matched_versions = _match_connector_versions(_extract_structured_software(structured))
        own_pvserver_version: str | None = None
        for cid, ver in matched_versions:
            mgr.note_connector_version(
                connector_id=cid,
                session_id=task.owner.session_id,
                site=site,
                operation_id=operation_id,
                version=ver,
            )
            await _ensure_connector_version(app, cid, ver)
            if cid == "paraview" and own_pvserver_version is None:
                own_pvserver_version = ver

        pvserver_link_state = _extract_pvserver_link_state(structured)
        pvserver = own_pvserver or mgr.known_pvserver(
            session_id=task.owner.session_id,
            site=site,
            operation_id=operation_id,
            app=app,
        )
        pvserver_version = own_pvserver_version or mgr.known_connector_version(
            connector_id="paraview",
            session_id=task.owner.session_id,
            site=site,
            operation_id=operation_id,
            app=app,
        )

        execution_dir = _extract_execution_dir(structured)
        outputs = _extract_outputs(structured)

        # Open already-available outputs (e.g. t0 / initial snapshot) before
        # still-producing growing outputs so the earliest frame appears at launch,
        # then growing outputs follow as frames arrive.
        def _output_open_priority(item: Mapping[str, Any]) -> tuple[int, int]:
            desc = _extract_view_descriptor(item, execution=execution_dir)
            if desc is None:
                return (2, 0)
            avail = _output_is_available(item, desc)
            growing = bool(desc.get("growing"))
            return (0 if avail else 1, 1 if growing else 0)

        for output in sorted(outputs, key=_output_open_priority):
            out_name = str(output.get("name") or output.get("path") or "view").strip()
            raw_meta = output.get("metadata")
            meta = raw_meta if isinstance(raw_meta, Mapping) else {}
            view_desc = _extract_view_descriptor(output, execution=execution_dir)
            problems = meta.get("view_problems")

            if isinstance(problems, list) and problems and view_desc is None:
                entry = mgr.get_or_create(
                    operation_id=operation_id,
                    handle=task.handle,
                    session_id=task.owner.session_id,
                    relay_server=relay_server,
                    site=site,
                    site_label=site_label,
                    kind=kind,
                    output_name=out_name,
                    descriptor={"path": str(output.get("path") or "")},
                )
                entry.status = "failed"
                entry.failure_reason = "descriptor_invalid"
                entry.failure_detail = "; ".join(str(p) for p in problems)
                await _publish_failure_notice(app, entry)
                continue

            if view_desc is None:
                continue

            entry = mgr.get_or_create(
                operation_id=operation_id,
                handle=task.handle,
                session_id=task.owner.session_id,
                relay_server=relay_server,
                site=site,
                site_label=site_label,
                kind=kind,
                output_name=out_name,
                descriptor=view_desc,
            )
            first_arrived, later_arrived = _update_frame_evidence(entry, output=output)

            has_data = entry.first_frame_seen or _output_is_available(output, view_desc)
            link_waiting = bool(
                pvserver_link_state and pvserver_link_state != "up" and not pvserver
            )
            op_phase = (
                str(
                    (card or {}).get("phase")
                    or (card or {}).get("state")
                    or structured.get("state")
                    or task.status
                    or ""
                )
                .strip()
                .lower()
            )
            is_terminal = op_phase in _TERMINAL_PHASES and kind != "serve"
            if not has_data and entry.status in {"pending", "waiting_for_frame"}:
                entry.status = "waiting_for_frame"
                if not entry.notified_waiting:
                    entry.notified_waiting = True
                    await _publish_waiting_notice(app, entry)
                should_open = False
                retrying_version_needed = False
            elif (
                has_data
                and link_waiting
                and not is_terminal
                and entry.status in {"pending", "waiting_for_frame", "waiting_for_service"}
            ):
                from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
                    publish_waiting_for_service,
                )

                await publish_waiting_for_service(
                    app,
                    entry,
                    reason="link_not_ready",
                    detail=(
                        f"Waiting for service link ({pvserver_link_state}) before opening "
                        f"{entry.output_name}."
                    ),
                )
                should_open = False
                retrying_version_needed = False
            else:
                retrying_version_needed = (
                    entry.status == "failed"
                    and entry.failure_reason == "paraview_version_needed"
                    and pvserver_version is not None
                )
                should_open = (
                    entry.status in {"pending", "waiting_for_frame", "waiting_for_service"}
                    and has_data
                ) or (
                    entry.status == "failed"
                    and has_data
                    and (
                        (entry.failure_reason == "no_pvserver" and pvserver is not None)
                        or retrying_version_needed
                        or entry.failure_reason
                        in {
                            "path_not_written",
                            "pvserver_join_failed",
                            "viewer_busy",
                            "open_view_timeout",
                        }
                    )
                )
            if retrying_version_needed:
                mgr.paraview_version_needed_retries += 1
                logger.warning(
                    "relay_run_views_paraview_version_needed_retry op=%s version=%s count=%d",
                    operation_id,
                    pvserver_version,
                    mgr.paraview_version_needed_retries,
                )
                stream_audit(
                    "relay.run_view.paraview_version_retry",
                    session_id=task.owner.session_id,
                    operation_id=operation_id,
                    version=pvserver_version,
                    count=mgr.paraview_version_needed_retries,
                )
            if should_open:
                view_first, view_later = await _open_view_for_entry(
                    app,
                    entry,
                    pvserver=pvserver,
                    pvserver_version=pvserver_version,
                    is_terminal=is_terminal,
                )
                first_arrived = first_arrived or view_first
                later_arrived = later_arrived or view_later

            if first_arrived and not entry.notified_first_frame:
                entry.notified_first_frame = True
                if card_outputs is None:
                    await asyncio.to_thread(
                        _mail_view_change,
                        app,
                        entry,
                        change_kind="run_view_frame",
                        message=(
                            f"First frame written for {entry.operation_id} ({entry.output_name}): "
                            f"{_entry_line(entry)}"
                        ),
                        extra={"to": "first_frame", "frame_count": entry.frame_count},
                    )
            if later_arrived and not entry.notified_later_frame:
                entry.notified_later_frame = True
                if card_outputs is None:
                    await asyncio.to_thread(
                        _mail_view_change,
                        app,
                        entry,
                        change_kind="run_view_frame",
                        message=(
                            f"Later frame written for {entry.operation_id} ({entry.output_name}): "
                            f"{_entry_line(entry)}"
                        ),
                        extra={"to": "later_frame", "frame_count": entry.frame_count},
                    )

        from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
            clear_waiting_context,
            remember_waiting_context,
        )

        op_entries = mgr.entries_for_operation(operation_id)
        waiting_service = any(e.status == "waiting_for_service" for e in op_entries)
        if waiting_service:
            remember_waiting_context(
                app,
                relay_server=relay_server,
                task=task,
                operation_id=operation_id,
                site=site,
                site_label=site_label,
                kind=kind,
                expect_view=expect_view,
                card_versions=card_versions,
                card=card,
                card_outputs=card_outputs,
            )
        else:
            clear_waiting_context(app, operation_id)

        needs_retry = waiting_service or any(
            e.status == "failed" and e.failure_reason in _RETRYABLE_REASONS for e in op_entries
        )
        if needs_retry:
            _schedule_backoff_retry(
                app,
                relay_server,
                task,
                operation_id=operation_id,
                site=site,
                site_label=site_label,
                kind=kind,
                expect_view=expect_view,
                card_versions=card_versions,
            )
        else:
            mgr.cancel_retry(operation_id)
    finally:
        mgr.end_check(operation_id)


def observe_task(
    app: FastAPI,
    relay_server: str,
    task: TaskSnapshot,
    *,
    reply_result: Mapping[str, Any] | None = None,
) -> None:
    """Schedule launch-time view opening and frame tracking for a relay task."""

    if app is None or not relay_server:
        return
    meta = task.metadata if isinstance(task.metadata, Mapping) else {}
    card = meta.get(RELAY_JOB_META)
    card = card if isinstance(card, Mapping) else {}
    raw_res_meta = reply_result.get("_meta") if isinstance(reply_result, Mapping) else None
    res_meta: Mapping[str, Any] = raw_res_meta if isinstance(raw_res_meta, Mapping) else {}
    operation_id = str(card.get("operation_id") or res_meta.get(_RELAY_OP_META) or "").strip()
    if not operation_id:
        return

    if isinstance(reply_result, Mapping):
        from clio_agent.gact import mcp_app_served_address  # noqa: PLC0415

        mcp_app_served_address.note(app, relay_server, reply_result)

    site, site_label = _extract_site(card.get("site"))
    kind = str(card.get("kind") or task.tool or "run").strip().lower()
    phase = str(card.get("phase") or card.get("state") or task.status or "").strip().lower()
    status_msg = str(getattr(getattr(task, "progress", None), "message", "") or "")
    mgr = relay_run_views(app)

    is_serve_ready = (
        isinstance(reply_result, Mapping) and task.status == "completed" and kind == "serve"
    )
    card_versions: list[tuple[str, str]] = []
    if phase in _TERMINAL_PHASES and not is_serve_ready:
        mgr.evict_pvserver(operation_id)
        mgr.cancel_retry(operation_id)
        from clio_agent.gact.mcp_app_context import (  # noqa: PLC0415
            retire_views_for_operation,
        )
        from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
            clear_waiting_context,
        )

        clear_waiting_context(app, operation_id)
        retire_views_for_operation(app, task.owner.session_id, operation_id)
    else:
        direct_pvserver = _extract_pvserver_from_card(card)
        if not direct_pvserver and isinstance(reply_result, Mapping):
            sc = reply_result.get("structuredContent")
            if isinstance(sc, Mapping):
                direct_pvserver = _extract_pvserver_from_structured(sc)
        if direct_pvserver:
            mgr.note_pvserver(
                session_id=task.owner.session_id,
                site=site,
                operation_id=operation_id,
                address=direct_pvserver,
            )
            from clio_agent.gact import mcp_app_served_address  # noqa: PLC0415

            mcp_app_served_address.note_address(
                app, relay_server, operation_id, "pvserver", direct_pvserver, site=site
            )
            from clio_agent.gact.relay_run_view_lifecycle import (  # noqa: PLC0415
                wake_waiting_for_service,
            )

            wake_waiting_for_service(app, session_id=task.owner.session_id, site=site)
        software = _extract_card_software(card)
        if not software and isinstance(reply_result, Mapping):
            sc = reply_result.get("structuredContent")
            if isinstance(sc, Mapping):
                software = _extract_structured_software(sc)
        card_versions = _match_connector_versions(software)
        for cid, ver in card_versions:
            mgr.note_connector_version(
                connector_id=cid,
                session_id=task.owner.session_id,
                site=site,
                operation_id=operation_id,
                version=ver,
            )

    has_entries = bool(mgr.entries_for_operation(operation_id))
    card_outputs = _card_view_outputs(card)
    is_running = phase in _ACTIVE_PHASES or "views:" in status_msg.lower()

    if not (is_serve_ready or is_running or has_entries or card_outputs):
        for cid, ver in card_versions:
            _schedule_coro(
                app,
                _ensure_connector_version(app, cid, ver),
                name=f"relay-connector-version:{cid}:{operation_id}",
            )
        return

    status_sig = _task_status_signature(task, card)
    if not mgr.begin_check(operation_id, status_sig=status_sig, force=is_serve_ready):
        for cid, ver in card_versions:
            _schedule_coro(
                app,
                _ensure_connector_version(app, cid, ver),
                name=f"relay-connector-version:{cid}:{operation_id}",
            )
        return

    expect_view = "views:" in status_msg.lower() or has_entries or bool(card_outputs)
    coro = _process_operation(
        app,
        relay_server,
        task,
        operation_id=operation_id,
        site=site,
        site_label=site_label,
        kind=kind,
        reply_result=reply_result,
        card=card,
        card_outputs=card_outputs,
        expect_view=expect_view,
        card_versions=card_versions,
    )

    if _schedule_coro(app, coro, name=f"relay-run-view:{operation_id}"):
        return

    mgr.end_check(operation_id)
    if expect_view:
        entry = mgr.get_or_create(
            operation_id=operation_id,
            handle=task.handle,
            session_id=task.owner.session_id,
            relay_server=relay_server,
            site=site,
            site_label=site_label,
            kind=kind,
            output_name="view",
            descriptor={},
        )
        entry.status = "failed"
        entry.failure_reason = "event_loop_unavailable"
        entry.failure_detail = (
            f"Cannot schedule run view check for {operation_id}: server event loop is not running."
        )
        _publish_failure_notice_sync(app, entry)
