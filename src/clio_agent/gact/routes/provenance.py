"""Provider-neutral execution-provenance query routes."""

from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Annotated, Any

import pydantic_core
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import Response

from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.provenance.child_projection import project_child_execution
from clio_agent.gact.provenance.jsonl import JsonlProvenanceProvider
from clio_agent.gact.provenance.normalization import normalize_semantic_events
from clio_agent.gact.provenance.protocol import ExecutionProvenanceReader
from clio_agent.gact.semantic_events import semantic_event_from_events_content
from clio_agent.gact.semantic_trace_file import JOURNAL_SEQ
from clio_agent.gact.session_descendants import descendant_session_ids
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def _typed_error(
    *, status_code: int, error: str, message: str, details: dict[str, Any]
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=error,
                message=message,
                details=details,
                recoverable=status_code >= 500,
            )
        ).model_dump(exclude_none=True),
    )


#: The ARC event plane refused to hand over one session's segments. Reported per
#: session rather than allowed to fail the whole query: one unreadable child must
#: not cost the caller its parent's timeline.
CHILD_EVENTS_UNREADABLE = "child_events_unreadable"
#: No ARC event plane is configured at all, so the native provider has nothing to
#: read. Previously an empty list indistinguishable from "this session did nothing".
NATIVE_EVENT_PLANE_ABSENT = "native_event_plane_absent"


def _child_session_ids(app: FastAPI, sid: str) -> list[str]:
    """Return every descendant session, delegated children and user forks alike.

    Both substrates, one walk (:func:`descendant_sessions`): the task registry
    cannot see a fork and the session store cannot say which task owns a child.
    The lineage rows carry which is which, so the projection attributes them
    honestly rather than this walk deciding one of them does not exist.
    """

    return descendant_session_ids(app, sid)


def _native_events(
    app: FastAPI, session_ids: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Read each session's semantic segments, naming any the plane refuses."""

    arc = getattr(app.state, "arc", None)
    live = getattr(arc, "_live", None)
    iterator = getattr(live, "iter_session_event_segments", None)
    if arc is None or not callable(iterator):
        return [], [
            {
                "reason": NATIVE_EVENT_PLANE_ABSENT,
                "session_id": session_ids[0] if session_ids else "",
                "detail": "no ARC live event plane is installed; the native timeline is empty",
            }
        ]
    from clio_agent.gact.task_event_merge import session_log_segments  # noqa: PLC0415

    events: list[dict[str, Any]] = []
    degradations: list[dict[str, str]] = []
    for session_id in session_ids:
        try:
            # The whole log: a task event's one record is its lane (task_event_lane).
            segments = list(session_log_segments(arc, session_id))
        except Exception as exc:  # noqa: BLE001 - one child must not fail the parent
            degradations.append(
                {
                    "reason": CHILD_EVENTS_UNREADABLE,
                    "session_id": session_id,
                    "detail": f"{type(exc).__name__}: {exc}",
                }
            )
            continue
        for segment in segments:
            event = semantic_event_from_events_content(
                segment.content,
                session_id=session_id,
                turn_id=str(segment.turn_id or ""),
                event_id=str(getattr(segment, "id", "") or ""),
            )
            events.append(event.to_dict())
    return events, degradations


def register_provenance_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register provider discovery and normalized execution queries."""
    del deps
    # The attention view reads provenance (lm.call + Flowcept attention records);
    # its routes are owned by gact/attention and mounted alongside these.
    from clio_agent.gact.attention.routes import register_attention_routes  # noqa: PLC0415

    register_attention_routes(app)

    @app.get("/v1/provenance/providers")
    async def list_provenance_providers() -> dict[str, Any]:
        from clio_agent.provenance_config import configured_agentic_store  # noqa: PLC0415

        backend = getattr(app.state, "semantic_trace_backend", None)
        health_method = getattr(backend, "health", None)
        rows = health_method() if callable(health_method) else []
        active_store = configured_agentic_store()
        native_row = next((row for row in rows if row.get("name") == "jsonl"), None)
        flowcept_row = next((row for row in rows if row.get("name") == "flowcept"), None)
        providers: list[dict[str, Any]] = []
        if active_store == "flowcept" or (active_store != "native" and flowcept_row is not None):
            row = flowcept_row or {}
            providers.append(
                {
                    "name": "flowcept",
                    "configured": True,
                    "queryable": bool(row.get("queryable")),
                    "durable": bool(row.get("durable", False)),
                    "status": str(row.get("status") or "ready"),
                    "source": "flowcept",
                    "health": row,
                }
            )
            default_provider = "flowcept"
        elif active_store == "native":
            providers.append(
                {
                    "name": "native",
                    "configured": True,
                    "queryable": True,
                    "durable": bool(native_row and native_row.get("durable")),
                    "status": str((native_row or {}).get("status") or "ready"),
                    "source": "arc+jsonl" if native_row else "arc",
                    "health": native_row or {},
                }
            )
            default_provider = "native"
        else:
            default_provider = "native"
        artifact_backend = getattr(app.state, "artifact_provenance_backend", None)
        artifact_health = getattr(artifact_backend, "health", None)
        artifact_row = artifact_health() if callable(artifact_health) else {}
        artifact_provider = str(getattr(artifact_backend, "provider_name", "native") or "native")
        return {
            "schema_version": "clio.provenance_providers.v1",
            "store": active_store,
            "default_provider": default_provider,
            "providers": providers,
            "artifact": {
                "provider": artifact_provider,
                "queryable": bool(artifact_row.get("queryable", True)),
                "durable": bool(artifact_row.get("durable", True)),
                "status": str(artifact_row.get("status") or "ready"),
                "health": artifact_row,
            },
        }

    @app.post("/v1/provenance/hygiene/prune")
    async def prune_provenance_journals(
        max_total_mb: Annotated[float | None, Query(gt=0)] = None,
        retention_days: Annotated[int | None, Query(ge=1)] = None,
    ) -> dict[str, Any]:
        from clio_agent.gact.provenance.jsonl_rotation import (  # noqa: PLC0415
            prune_native_journals,
        )
        from clio_agent.provenance_config import (  # noqa: PLC0415
            configured_agentic_store,
            configured_jsonl_root,
        )

        active_store = configured_agentic_store()
        if active_store != "native":
            return {
                "store": active_store,
                "skipped": True,
                "reason": "native_store_inactive",
                "deleted_files": 0,
                "reclaimed_bytes": 0,
            }
        root = configured_jsonl_root()
        result = await run_off_loop(
            prune_native_journals,
            root,
            max_total_mb=max_total_mb,
            retention_days=retention_days,
            executor=_provenance_executor(),
        )
        return {"store": "native", "skipped": False, **result}

    @app.get("/v1/sessions/{sid}/provenance/execution", response_model=dict[str, Any])
    async def get_execution_provenance(
        sid: str,
        request: Request,
        provider: str | None = None,
        include_children: bool = True,
        limit: Annotated[int, Query(ge=1, le=10000)] = 2000,
        cursor: str | None = None,
        scope: str = "audit",
    ) -> Response:
        from clio_agent.gact.provenance.active_projection import (  # noqa: PLC0415
            parse_active_cursor,
        )
        from clio_agent.provenance_config import configured_agentic_store  # noqa: PLC0415

        if app.state.sessions.get(sid) is None:
            raise _typed_error(
                status_code=404,
                error="not_found",
                message=f"session not found: {sid}",
                details={"session_id": sid},
            )
        selected_scope = (scope or "audit").strip().lower()
        if selected_scope not in {"audit", "active"}:
            raise _typed_error(
                status_code=400,
                error="invalid_scope",
                message=f"invalid provenance scope: {scope}",
                details={"session_id": sid, "scope": scope},
            )
        after_seq: int | None = None
        cursor_epoch: str | None = None
        if selected_scope == "active":
            cursor_epoch, after_seq, cursor_valid = parse_active_cursor(cursor)
            if not cursor_valid:
                raise _typed_error(
                    status_code=400,
                    error="invalid_cursor",
                    message=f"invalid provenance cursor: {cursor}",
                    details={"session_id": sid, "cursor": cursor},
                )
        elif cursor is not None and cursor.strip():
            raw_cursor = cursor.strip()
            if not raw_cursor.isdigit():
                raise _typed_error(
                    status_code=400,
                    error="invalid_cursor",
                    message=f"invalid provenance cursor: {cursor}",
                    details={"session_id": sid, "cursor": cursor},
                )
            after_seq = int(raw_cursor)
        default_store = configured_agentic_store()
        fallback = default_store if default_store in {"native", "flowcept"} else "native"
        selected = (provider or "").strip().lower() or fallback
        if_none_match = request.headers.get("if-none-match")
        # One hop on the provenance pool for the whole read: flush, journal read,
        # projection AND JSON encoding. Each separate hop queued behind every other
        # sync route on the shared pool, and encoding a multi-megabyte result held
        # the event loop.
        return await run_off_loop(
            _execution_response,
            app,
            sid,
            selected,
            include_children=include_children,
            limit=limit,
            after_seq=after_seq,
            if_none_match=if_none_match,
            scope=selected_scope,
            cursor_epoch=cursor_epoch,
            raw_cursor=(cursor or "").strip() if cursor is not None else None,
            executor=_provenance_executor(),
        )


def _etag_matches(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    return any(tag.strip() in {etag, "*"} for tag in if_none_match.split(","))


def _execution_response(
    app: FastAPI,
    sid: str,
    selected: str,
    *,
    include_children: bool,
    limit: int,
    after_seq: int | None = None,
    if_none_match: str | None = None,
    scope: str = "audit",
    cursor_epoch: str | None = None,
    raw_cursor: str | None = None,
) -> Response:
    # Fast-path ETag check on append-only JSONL journals avoids reading/normalizing
    # 200+ lines on unchanged polls when the client supplies If-None-Match.
    stat_etag: str | None = None
    if selected == "native":
        backend = getattr(app.state, "semantic_trace_backend", None)
        reader_method = getattr(backend, "reader", None)
        reader = reader_method("jsonl") if callable(reader_method) else None
        if isinstance(reader, JsonlProvenanceProvider):
            child_ids = _companion_trace_ids(app, sid, include_children=include_children)
            sig = reader.stat_signature(sid, child_ids)
            if scope == "active":
                from clio_agent.gact.provenance.active_projection import (  # noqa: PLC0415
                    fast_active_etag_state,
                )

                active_sig = fast_active_etag_state(app, sid, include_children=include_children)
                raw_sig = pydantic_core.to_json(
                    [sid, selected, scope, include_children, limit, raw_cursor, active_sig, sig]
                )
            else:
                raw_sig = pydantic_core.to_json(
                    [sid, selected, include_children, limit, after_seq, sig]
                )
            stat_etag = f'"{hashlib.sha256(raw_sig).hexdigest()[:16]}"'
            if _etag_matches(if_none_match, stat_etag):
                return Response(status_code=304, headers={"ETag": stat_etag})

    # One pydantic-core pass (Rust), as FastAPI's response serialization did, but
    # here on the provenance pool instead of the event loop.
    payload = pydantic_core.to_json(
        _execution_provenance(
            app,
            sid,
            selected,
            include_children=include_children,
            limit=limit,
            after_seq=after_seq,
            scope=scope,
            cursor_epoch=cursor_epoch,
        )
    )
    etag = stat_etag or f'"{hashlib.sha256(payload).hexdigest()[:16]}"'
    if _etag_matches(if_none_match, etag):
        return Response(status_code=304, headers={"ETag": etag})
    return Response(
        content=payload,
        media_type="application/json",
        headers={"ETag": etag},
    )


def _companion_trace_ids(
    app: FastAPI,
    sid: str,
    *,
    include_children: bool,
) -> list[str]:
    """Child session IDs plus shared workspace/fleet trace IDs linked to ``sid``."""
    from clio_agent.gact.trace_attribution import linked_trace_ids_for_session  # noqa: PLC0415

    ids: list[str] = list(_child_session_ids(app, sid)) if include_children else []
    seen = set(ids)
    for trace_id in linked_trace_ids_for_session(app, sid):
        if trace_id not in seen:
            seen.add(trace_id)
            ids.append(trace_id)
    return ids


def _linked_shared_trace_ids(app: FastAPI, sid: str) -> list[str]:
    from clio_agent.gact.trace_attribution import linked_trace_ids_for_session  # noqa: PLC0415

    return list(linked_trace_ids_for_session(app, sid))


def _session_events_loader(app: FastAPI, reader: Any) -> Any:
    def _load(session_id: str) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        if isinstance(reader, JsonlProvenanceProvider):
            return list(reader.session_events(session_id)), []
        return _native_events(app, [session_id])

    return _load


def _execution_provenance(
    app: FastAPI,
    sid: str,
    selected: str,
    *,
    include_children: bool,
    limit: int,
    after_seq: int | None = None,
    scope: str = "audit",
    cursor_epoch: str | None = None,
) -> dict[str, Any]:
    child_ids = _companion_trace_ids(app, sid, include_children=include_children)
    backend = getattr(app.state, "semantic_trace_backend", None)
    flush = getattr(backend, "flush", None)
    if callable(flush):
        flush()

    if selected == "native":
        reader_method = getattr(backend, "reader", None)
        reader = reader_method("jsonl") if callable(reader_method) else None
        if scope == "active":
            from clio_agent.gact.provenance.active_projection import (  # noqa: PLC0415
                build_active_native_provenance,
            )

            return build_active_native_provenance(
                app,
                sid,
                include_children=include_children,
                limit=limit,
                cursor_epoch=cursor_epoch,
                cursor_seq=after_seq,
                shared_trace_ids=_linked_shared_trace_ids(app, sid),
                events_loader=_session_events_loader(app, reader),
            )
        # JSONL is the native provider's durable, complete view. ARC may
        # already have released older event segments after the downstream
        # durability receipt, so returning ARC merely because it still has
        # *some* rows produces a silently truncated timeline. Use ARC only
        # when no native durable reader is configured.
        if not isinstance(reader, ExecutionProvenanceReader):
            events, read_degradations = _native_events(app, [sid, *child_ids])
            if after_seq is not None:
                events = [
                    e
                    for e in events
                    if not (isinstance(e.get(JOURNAL_SEQ), int) and e[JOURNAL_SEQ] <= after_seq)
                ]
            max_seq = max(
                (e[JOURNAL_SEQ] for e in events if isinstance(e.get(JOURNAL_SEQ), int)),
                default=after_seq,
            )
            normalized = normalize_semantic_events(
                events,
                provider="native",
                session_id=sid,
                limit=limit,
            )
            normalized["scope"] = "audit"
            normalized["cursor"] = str(max_seq) if max_seq is not None else None
            if after_seq is not None:
                normalized["delta"] = True
            normalized["degradations"] = [
                *(normalized.get("degradations") or []),
                *read_degradations,
            ]
            return project_child_execution(app, sid, normalized, include_children=include_children)
    else:
        reader_method = getattr(backend, "reader", None)
        reader = reader_method(selected) if callable(reader_method) else None

    if not isinstance(reader, ExecutionProvenanceReader):
        raise _typed_error(
            status_code=503,
            error="provenance_provider_unavailable",
            message=f"execution provenance provider is not configured: {selected}",
            details={"session_id": sid, "provider": selected},
        )
    try:
        if isinstance(reader, JsonlProvenanceProvider):
            result = reader.query_execution(
                session_id=sid,
                child_session_ids=child_ids,
                limit=limit,
                after_seq=after_seq,
            )
            result["scope"] = "audit"
            return project_child_execution(app, sid, result, include_children=include_children)
        result = reader.query_execution(
            session_id=sid,
            child_session_ids=child_ids,
            limit=limit,
        )
        if scope == "active":
            from clio_agent.gact.provenance.active_projection import (  # noqa: PLC0415
                filter_provider_result_for_active_branch,
            )

            jsonl_reader = reader_method("jsonl") if callable(reader_method) else None
            return filter_provider_result_for_active_branch(
                app,
                sid,
                result,
                include_children=include_children,
                shared_trace_ids=_linked_shared_trace_ids(app, sid),
                events_loader=_session_events_loader(app, jsonl_reader),
                cursor_epoch=cursor_epoch,
                cursor_seq=after_seq,
            )
        result["scope"] = "audit"
        return project_child_execution(app, sid, result, include_children=include_children)
    except Exception as exc:
        raise _typed_error(
            status_code=503,
            error="provenance_query_failed",
            message=f"execution provenance query failed for provider {selected}",
            details={
                "session_id": sid,
                "provider": selected,
                "reason": f"{type(exc).__name__}: {exc}",
            },
        ) from exc


_PROVENANCE_EXECUTOR: ThreadPoolExecutor | None = None
_PROVENANCE_EXECUTOR_LOCK = threading.Lock()


def _provenance_executor() -> ThreadPoolExecutor:
    """Return the small pool that serves execution-provenance reads."""
    global _PROVENANCE_EXECUTOR  # noqa: PLW0603
    with _PROVENANCE_EXECUTOR_LOCK:
        if _PROVENANCE_EXECUTOR is None:
            _PROVENANCE_EXECUTOR = ThreadPoolExecutor(
                max_workers=2, thread_name_prefix="gact-provenance-read"
            )
        return _PROVENANCE_EXECUTOR
