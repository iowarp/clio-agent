"""Event projections and SSE framing for GACT 0.3."""

from __future__ import annotations

import json
from typing import Any, Callable, Mapping

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.protocol.v3 import CONNECTION_ID, GACT_V3, Projection
from clio_agent.gact.protocol.v3.composer import COMPOSER_PROJECTORS
from clio_agent.gact.protocol.v3.message import (
    UNPROJECTED_PART_TYPES,
    _message_presentation_metadata,
    message_to_v3,
    part_to_v3_block,
    subagent_from_part,
)
from clio_agent.gact.protocol.v3.session import session_to_v3
from clio_agent.gact.protocol.v3.variant import project_variant_event

# Cancellation facts that live ONLY on a session.status_changed payload (they are
# per-attempt, so the Session record cannot carry them) and must ride the v3
# session projection rather than being discarded with the rest of the payload.
_CANCELLATION_FIELDS = (
    "execution_cancellation",
    "composer_autostart",
)

_LIVE_WORK_STATE = {
    "queued": "queued",
    "running": "running",
    "working": "running",
    "pause_requested": "pause_requested",
    "paused": "paused",
    # A standing watcher (spotter-ai) between checks: RUNNING in the registry,
    # live state "waiting". Armed and alive, so running -- never interrupted.
    "waiting": "running",
    "input_required": "waiting_user",
    "waiting_permission": "waiting_permission",
    "waiting_user": "waiting_user",
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
    "interrupted": "interrupted",
}


def _mapping(value: Any) -> Mapping[str, Any]:
    """Return a typed mapping view for untrusted event payload values."""

    return value if isinstance(value, Mapping) else {}


def _event_identity(event_type: str, payload: Mapping[str, Any]) -> str | None:
    keys_by_type = {
        "session": ("session_id",),
        "message": ("message_id", "id"),
        "tool": ("call_id",),
        "permission": ("permission_id", "id"),
        "task": ("task_id", "handle_id", "id"),
        "artifact": ("artifact_id", "uri", "id"),
        "a2ui": ("surface_id", "id"),
        # Composer lanes. Without an entry each of these falls back to a bare
        # "id" the payload does not carry, so the v3 envelope would ship a null
        # entity_id and a client could not correlate the update with the row it
        # already holds.
        "resource": ("resource_id", "id"),
        "queued_message": ("queued_message_id", "id"),
        "pending_steer": ("message_id", "id"),
        "provider_catalog": ("catalog_id", "provider_id", "id"),
        "auth": ("subject_id", "id"),
        "memory": ("event_id", "name", "id"),
    }
    family = event_type.split(".", 1)[0]
    for key in keys_by_type.get(family, ("id",)):
        value = payload.get(key)
        if value:
            return str(value)
    return None


_Projection = Projection

_Projector = Callable[[Event, dict[str, Any], Any], _Projection | None]


def _stream_live(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del event, session
    return _Projection("stream.live", payload)


def _session_upsert(event: Event, payload: dict[str, Any], session: Any) -> _Projection | None:
    del event
    if session is None:
        return None
    projected = session_to_v3(session)
    # The cancellation envelope is computed by the SAME transition that publishes
    # this event and lives ONLY on its payload (the Session record cannot carry
    # it -- it is per-attempt, not per-session). Dropping it made the v3 wire
    # claim a clean `state: cancelled` while the 0.2 wire honestly reported that
    # executor work may still be running.
    cancellation = {
        key: payload[key] for key in _CANCELLATION_FIELDS if payload.get(key) is not None
    }
    if cancellation:
        projected["cancellation"] = cancellation
    return _Projection("session.upserted", projected, str(projected["id"]))


def _session_updated(event: Event, payload: dict[str, Any], session: Any) -> _Projection | None:
    """The conversation, and what became of its plugins when that is why it is sent: a client
    reads their tabs again and says which changed. The Session record cannot carry it."""

    projected = _session_upsert(event, payload, session)
    if projected is None or payload.get("reason") != "plugin_updated":
        return projected
    said: dict[str, Any] = {
        key: payload[key] for key in ("reason", "plugins", "files", "mistakes") if key in payload
    }
    return _Projection("session.updated", {**projected.payload, **said}, projected.entity_id)


def _message_upsert(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del event, session
    projected = message_to_v3(payload)
    return _Projection("message.upserted", projected, str(projected["id"]))


def _message_block_upsert(
    event: Event, payload: dict[str, Any], session: Any
) -> _Projection | None:
    del session
    part = _mapping(payload.get("part"))
    if not part.get("id"):
        return None  # a patch-only update: there is no block to project
    if part.get("type") in UNPROJECTED_PART_TYPES:
        # No 0.3 block exists for it; the frame passes through untranslated and a
        # 0.3 client ignores the 0.2 event type (see message.UNPROJECTED_PART_TYPES).
        return None
    block = part_to_v3_block(part)
    projected = {"message_id": str(payload.get("message_id") or ""), "block": block}
    if part.get("type") == "expert_handoff":
        projected["subagent"] = subagent_from_part(part, event.session_id)
    return _Projection("message.block.upserted", projected, str(block.get("id") or ""))


def _message_block_delta(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del event, session
    raw_delta = payload.get("delta")
    delta = raw_delta.get("text_append") if isinstance(raw_delta, Mapping) else raw_delta
    block_id = str(payload.get("part_id") or "")
    projected = {
        "message_id": str(payload.get("message_id") or ""),
        "block_id": block_id,
        "delta": str(delta or ""),
    }
    return _Projection("message.block.delta", projected, block_id)


def _message_block_completed(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del event, session
    block_id = str(payload.get("part_id") or "")
    projected: dict[str, Any] = {
        "message_id": str(payload.get("message_id") or ""),
        "block_id": block_id,
        "text": str(payload.get("final_text") or ""),
    }
    if part := _mapping(payload.get("part")):
        projected["block"] = part_to_v3_block(part)
    return _Projection("message.block.completed", projected, block_id)


def _message_completed(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del session
    tokens = _mapping(payload.get("tokens"))
    message_id = str(payload.get("message_id") or "")
    projected = {
        "message_id": message_id,
        "completed_at": event.occurred_at,
        "stop_reason": str(payload.get("stop_reason") or "end_turn"),
        "tokens": {
            "input": int(tokens.get("input") or 0),
            "output": int(tokens.get("output") or 0),
            "cache_read": int(tokens.get("cache_read") or 0),
            "cache_write": int(tokens.get("cache_write") or 0),
        },
        "cost_usd": payload.get("cost_usd"),
        **({"error_info": payload["error_info"]} if payload.get("error_info") else {}),
    }
    # What the turn learned at its end (e.g. the memory it used), same public subset as
    # the message itself, so a live view need not reload to show it.
    metadata = _mapping(_mapping(payload.get("message")).get("metadata"))
    if public := _message_presentation_metadata({**metadata, **_mapping(payload.get("metadata"))}):
        projected["metadata"] = public
    return _Projection("message.completed", projected, message_id)


def _message_deleted(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del session
    message_id = str(payload.get("message_id") or payload.get("id") or "")
    projected: dict[str, Any] = {
        "id": message_id,
        "message_id": message_id,
        "session_id": str(payload.get("session_id") or event.session_id),
        "deleted_at": event.occurred_at,
        **({"operation": str(payload["operation"])} if payload.get("operation") else {}),
    }
    return _Projection("message.deleted", projected, message_id)


def _session_rollback(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del session
    session_id = str(payload.get("session_id") or event.session_id)
    deleted_ids = [str(mid) for mid in (payload.get("deleted_message_ids") or []) if mid]
    operation = event.type.split(".", 1)[1] if "." in event.type else "rewind"
    projected: dict[str, Any] = {
        "id": session_id,
        "session_id": session_id,
        "operation": operation,
        "deleted_message_ids": deleted_ids,
        "target_message_id": str(payload.get("target_message_id") or ""),
        "include_target": bool(payload.get("include_target", False)),
        "occurred_at": event.occurred_at,
    }
    return _Projection(event.type, projected, session_id)


def _tool_started(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del session
    entity_id = str(payload.get("call_id") or "")
    projected = {
        "id": entity_id,
        "session_id": event.session_id,
        **({"run_id": str(payload["turn_id"])} if payload.get("turn_id") else {}),
        "name": str(payload.get("tool") or "Tool"),
        **({"title": str(payload["tool_title"])} if payload.get("tool_title") else {}),
        "state": "running",
        "started_at": str(payload.get("started_at") or event.occurred_at),
        "input": payload.get("args"),
        **(
            {"presentation": payload["presentation"]}
            if payload.get("presentation") is not None
            else {}
        ),
        **(
            {"parent_call_id": str(payload["parent_call_id"])}
            if payload.get("parent_call_id")
            else {}
        ),
        **({"page": payload["page"]} if payload.get("page") else {}),
    }
    return _Projection("tool.upserted", projected, entity_id)


def _tool_waiting(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    """A call held by a pending permission: the row it keeps once it runs or is refused."""

    del session
    entity_id = str(payload.get("call_id") or "")
    projected = {
        "id": entity_id,
        "session_id": event.session_id,
        "name": str(payload.get("tool") or "Tool"),
        **({"title": str(payload["tool_title"])} if payload.get("tool_title") else {}),
        "state": "pending",
        "input": payload.get("args"),
        **(
            {"permission_id": str(payload["permission_id"])} if payload.get("permission_id") else {}
        ),
        **(
            {"parent_call_id": str(payload["parent_call_id"])}
            if payload.get("parent_call_id")
            else {}
        ),
        **({"page": payload["page"]} if payload.get("page") else {}),
    }
    return _Projection("tool.upserted", projected, entity_id)


def _tool_resumed(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    """A running call that waited for its own approval runs again once allowed."""

    projected = _tool_waiting(event, payload, session)
    return _Projection(
        projected.event_type, {**projected.payload, "state": "running"}, projected.entity_id
    )


def _tool_progress(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    """Project correlated MCP progress onto the live tool entity."""

    del session
    entity_id = str(payload.get("call_id") or "")
    projected = {
        "id": entity_id,
        "session_id": event.session_id,
        "name": str(payload.get("tool") or "Tool"),
        "state": "running",
        **(
            {"output_stream": str(payload["output_stream"])}
            if payload.get("output_stream") is not None and not payload.get("presentation_delta")
            else {}
        ),
        **(
            {"progress_message": str(payload["progress_message"])}
            if payload.get("progress_message")
            else {}
        ),
        **(
            {"progress": float(payload["progress"])}
            if isinstance(payload.get("progress"), int | float)
            else {}
        ),
        **(
            {"progress_total": float(payload["total"])}
            if isinstance(payload.get("total"), int | float)
            else {}
        ),
    }
    return _Projection("tool.upserted", projected, entity_id)


def _tool_completed(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    from clio_agent.gact.tool_result_presentation import project_presentation

    del session
    entity_id = str(payload.get("call_id") or "")
    if isinstance(payload.get("execution"), Mapping):
        return _Projection("tool.upserted", dict(payload["execution"]), entity_id)
    ok = bool(payload.get("ok"))
    outcome = payload.get("outcome")
    projected = {
        "id": entity_id,
        "session_id": event.session_id,
        "name": str(payload.get("tool") or "Tool"),
        **({"title": str(payload["tool_title"])} if payload.get("tool_title") else {}),
        "state": (
            "succeeded" if ok else outcome if outcome in {"cancelled", "denied"} else "failed"
        ),
        "completed_at": str(payload.get("completed_at") or event.occurred_at),
        "output": payload.get("result"),
        **(
            {
                "presentation": project_presentation(
                    payload["presentation"],
                    event.session_id,
                    entity_id,
                    tool_name=str(payload.get("tool") or ""),
                )
            }
            if payload.get("presentation") is not None
            else {}
        ),
        "duration_ms": payload.get("duration_ms"),
        **(
            {"run_duration_ms": payload["run_duration_ms"]}
            if payload.get("run_duration_ms") is not None
            else {}
        ),
        **(
            {"wait_duration_ms": payload["wait_duration_ms"]}
            if payload.get("wait_duration_ms") is not None
            else {}
        ),
        **({"approval_waits": payload["approval_waits"]} if payload.get("approval_waits") else {}),
        **(
            {"startup_duration_ms": payload["startup_duration_ms"]}
            if payload.get("startup_duration_ms") is not None
            else {}
        ),
        **({"startups": payload["startups"]} if payload.get("startups") else {}),
        **({"error": str(payload["error"])} if payload.get("error") else {}),
        **(
            {"parent_call_id": str(payload["parent_call_id"])}
            if payload.get("parent_call_id")
            else {}
        ),
        **({"page": payload["page"]} if payload.get("page") else {}),
    }
    return _Projection("tool.upserted", projected, entity_id)


def _tool_presentation_delta(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del event, session
    return _Projection("tool.presentation.delta", payload, str(payload.get("call_id") or ""))


def _permission_requested(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    from clio_agent.gact.permission_delivery import permission_title  # noqa: PLC0415

    del session
    tool_call = _mapping(payload.get("tool_call"))
    entity_id = str(payload.get("permission_id") or payload.get("id") or "")
    invocation_id = str(
        payload.get("invocation_id")
        or tool_call.get("invocation_id")
        or tool_call.get("call_id")
        or ""
    )
    projected = {
        "id": entity_id,
        "session_id": str(payload.get("session_id") or event.session_id),
        "tool_name": str(
            tool_call.get("tool_name")
            or payload.get("tool_name")
            or payload.get("kind")
            or "Protected action"
        ),
        "input": tool_call.get("input", payload.get("input")),
        "summary": str(payload.get("summary") or "Protected action requires approval"),
        **({"title": title} if (title := permission_title(payload)) else {}),
        "status": "pending",
        "created_at": str(payload.get("created_at") or event.occurred_at),
        **({"reason": str(payload["reason"])} if payload.get("reason") else {}),
        **({"risk": str(payload["risk"])} if payload.get("risk") else {}),
        # The held call's tool entity id, as the interaction's ``source.invocation_id``.
        **({"invocation_id": invocation_id} if invocation_id else {}),
    }
    return _Projection("approval.upserted", projected, entity_id)


def _permission_resolved(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del session
    entity_id = str(payload.get("permission_id") or payload.get("id") or "")
    action = str(payload.get("action") or "deny")
    projected = {
        "id": entity_id,
        "action": action,
        "status": "approved" if action.startswith("allow") else "denied",
        "resolved_at": event.occurred_at,
    }
    return _Projection("approval.resolved", projected, entity_id)


def _question_upsert(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del event, session
    entity_id = str(payload.get("id") or payload.get("question_id") or "")
    return _Projection("question.upserted", payload, entity_id)


def _task_path(payload: dict[str, Any]) -> list[str]:
    """Project confirmed ancestry; legacy events without Core retain their own ID."""
    from clio_agent.gact.context import active_app

    handle = str(payload.get("handle") or payload.get("task_id") or "")
    history = getattr(getattr(active_app(), "state", None), "task_history", None)
    path: list[str] = []
    while handle and handle not in path:
        path.append(handle)
        task = history.task_snapshot(handle) if history is not None else None
        handle = task.owner.parent_handle or "" if task is not None else ""
    return list(reversed(path))


def _subagent_upsert(event: Event, payload: dict[str, Any], session: Any) -> _Projection:
    del session
    entity_id = str(payload.get("task_id") or payload.get("handle_id") or "")
    agent_ref = _mapping(payload.get("agent_ref"))
    run_index = int(payload.get("run_index") or 0)
    expert_id = str(agent_ref.get("expert_id") or "agent")
    title = str(payload.get("run_label") or f"{expert_id} #{run_index + 1}")
    raw_state = str(payload.get("live_state") or payload.get("status") or "interrupted")
    summary = payload.get("error_reason")
    result = payload.get("result")
    answer_excerpt = ""
    if not summary and isinstance(result, Mapping):
        answer_excerpt = str(result.get("answer_excerpt") or "")
        summary = answer_excerpt
    projected: dict[str, Any] = {
        "id": entity_id,
        "session_id": str(payload.get("parent_session_id") or event.session_id),
        **(
            {"parent_run_id": str(payload["parent_turn_id"])}
            if payload.get("parent_turn_id")
            else {}
        ),
        "title": title,
        "state": _LIVE_WORK_STATE.get(raw_state, "interrupted"),
        "task": str(payload.get("description") or "Description unavailable for this older task"),
        "agent_id": expert_id,
        "task_path": _task_path(payload),
        **(
            {"child_session_id": str(payload["child_session_id"])}
            if payload.get("child_session_id")
            else {}
        ),
        **({"summary": str(summary)} if summary else {}),
        **({"result": answer_excerpt} if answer_excerpt else {}),
    }
    from clio_agent.gact.context import active_app
    from clio_agent.gact.fleet.child_model import recorded_choice

    if choice := recorded_choice(active_app(), str(payload.get("child_session_id") or "")):
        projected["model_choice"] = choice
    return _Projection("subagent.upserted", projected, entity_id)


#: Highway events served to v3 as their own typed events (payload: the event's payload).
_COMPACTION_EVENTS = frozenset({"compaction.started", "compaction.completed", "compaction.failed"})


def _semantic_event(event: Event, payload: dict[str, Any], session: Any) -> _Projection | None:
    """A highway event served as its own typed v3 event, else ``None``.

    A compaction's event becomes ``compaction.started|completed|failed``; a variant
    run's tries and selection get their own frames (the try tabs). Every other semantic
    event keeps its generic ``semantic.event`` envelope.
    """
    event_type = str(payload.get("event_type") or "")
    if event_type not in _COMPACTION_EVENTS:
        return project_variant_event(event, payload, session)
    body = dict(_mapping(payload.get("payload")))
    return _Projection(event_type, body, str(body.get("compaction_id") or "") or None)


def _external_agent_permission_declined(
    event: Event, payload: dict[str, Any], session: Any
) -> _Projection | None:
    """Project an external-agent permission decline onto its live tool row."""
    del session
    tool_call_id = str(payload.get("tool_call_id") or "").strip()
    if not tool_call_id:
        return None
    reason = str(payload.get("reason") or "permission_declined").strip()
    message = str(payload.get("message") or "").strip() or reason
    tool_name = str(payload.get("tool_name") or payload.get("title") or "external_tool").strip()
    title = str(payload.get("title") or "").strip()
    projected: dict[str, Any] = {
        "id": tool_call_id,
        "session_id": event.session_id,
        **({"run_id": str(payload["turn_id"])} if payload.get("turn_id") else {}),
        "name": tool_name,
        **({"title": title} if title else {}),
        "state": "denied",
        "completed_at": event.occurred_at,
        "error": message,
    }
    return _Projection("tool.upserted", projected, tool_call_id)


_EVENT_PROJECTORS: dict[str, _Projector] = {
    "semantic.event": _semantic_event,
    "server.connected": _stream_live,
    "session.snapshot": _session_upsert,
    "session.status_changed": _session_upsert,
    "session.updated": _session_updated,
    "session.rewind": _session_rollback,
    "session.undo": _session_rollback,
    "message.created": _message_upsert,
    "message.deleted": _message_deleted,
    "message.part.added": _message_block_upsert,
    "message.part.updated": _message_block_upsert,
    "message.part.delta": _message_block_delta,
    "message.part.completed": _message_block_completed,
    "message.completed": _message_completed,
    "tool.call.started": _tool_started,
    "tool.call.waiting": _tool_waiting,
    "tool.call.resumed": _tool_resumed,
    "tool.call.progress": _tool_progress,
    "tool.presentation.delta": _tool_presentation_delta,
    "tool.call.completed": _tool_completed,
    "external_agent.permission_declined": _external_agent_permission_declined,
    "permission.requested": _permission_requested,
    "permission.resolved": _permission_resolved,
    **COMPOSER_PROJECTORS,
}

_PREFIX_PROJECTORS: tuple[tuple[str, _Projector], ...] = (
    ("user_question.", _question_upsert),
    ("agent.task.", _subagent_upsert),
)


def _projector_for(event_type: str) -> _Projector | None:
    projector = _EVENT_PROJECTORS.get(event_type)
    if projector is not None:
        return projector
    return next(
        (candidate for prefix, candidate in _PREFIX_PROJECTORS if event_type.startswith(prefix)),
        None,
    )


def event_to_v3(
    event: Event,
    *,
    session: Any = None,
    workspace_id: str = "",
    entity_revision: int | None = None,
) -> dict[str, Any]:
    """Translate a live 0.2 event into the canonical scoped 0.3 envelope.

    ``entity_revision`` defaults to the event's own timeline id. A caller that
    emits a connection-local frame ABOUT an entity — the reconnect preamble's
    ``session.snapshot``, whose wire id is pinned to 0 so the served frames stay
    monotonic — passes the entity's real revision here instead, so a
    revision-guarding client does not discard the authoritative snapshot as older
    than what it already holds.
    """

    payload: dict[str, Any] = dict(event.payload)
    event_type = event.type
    entity_id = _event_identity(event_type, payload)

    projector = _projector_for(event_type)
    if projector is not None:
        projected = projector(event, payload, session)
        if projected is not None:
            event_type = projected.event_type
            payload = projected.payload
            entity_id = projected.entity_id

    scope: dict[str, str] = {"connection_id": CONNECTION_ID}
    effective_sid = "" if event.session_id == GLOBAL_EVENT_STREAM else event.session_id
    effective_workspace = ""
    if effective_sid:
        effective_workspace = workspace_id or str(getattr(session, "workspace_id", "") or "")
    elif workspace_id:
        effective_workspace = workspace_id
    elif event_type == "memory.changed":
        doc_name = str(payload.get("name") or "")
        if doc_name.startswith("project/") and doc_name.count("/") >= 2:
            effective_workspace = doc_name.split("/", 2)[1]
    if effective_workspace:
        scope["workspace_id"] = effective_workspace
    if effective_sid:
        scope["session_id"] = effective_sid
    run_id = payload.get("run_id") or payload.get("turn_id")
    if run_id:
        scope["run_id"] = str(run_id)

    envelope: dict[str, Any] = {
        "protocol_version": GACT_V3,
        "type": event_type,
        "occurred_at": event.occurred_at,
        "scope": scope,
        "entity_revision": event.id if entity_revision is None else int(entity_revision),
        "payload": payload,
    }
    if entity_id:
        envelope["entity_id"] = entity_id
    if event.replay:
        envelope["replay"] = True
    return envelope


def format_sse_v3(
    event: Event,
    *,
    session: Any = None,
    workspace_id: str = "",
    entity_revision: int | None = None,
) -> bytes:
    """Render an event as an SSE frame containing a GACT 0.3 envelope.

    A TRANSIENT event (the ``server.heartbeat`` keepalive) is framed WITHOUT an
    ``id:`` line, and ``runtime.globals._format_sse`` mirrors it for 0.2. Per the
    SSE spec a frame with no id leaves the client's ``lastEventId`` untouched,
    which is exactly right for a keepalive: it never enters the replay history
    and never advances ``bus.highest_event_id``, so putting its id on the wire
    pushed the client's resume cursor PAST the timeline head and made the next
    reconnect look like a process-epoch reset.
    """

    envelope = event_to_v3(
        event, session=session, workspace_id=workspace_id, entity_revision=entity_revision
    )
    event_type = str(envelope["type"])
    id_line = "" if event.transient else f"id: {event.id}\n"
    return (
        f"event: {event_type}\n{id_line}data: {json.dumps(envelope, separators=(',', ':'))}\n\n"
    ).encode()
