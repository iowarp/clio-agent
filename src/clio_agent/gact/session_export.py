"""Lossless session archives, independent of the bounded live UI projection."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.errors import ClioError
from clio_agent.gact.semantic_events import semantic_event_from_events_content
from clio_agent.gact.semantic_trace_file import FileSemanticTraceBackend
from clio_agent.gact.session_descendants import descendant_walk
from clio_agent.gact.transcript_file import file_transcript_enabled

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.assignment_rewind import ExcludedFollowUps
    from clio_agent.gact.session_export_active import ActiveBranchScope

logger = logging.getLogger(__name__)


def _trace_event(line: bytes) -> dict[str, Any]:
    """One recorded event of a trace file.

    Raises:
        ValueError: The line is not one: it was cut off, or is still being written.
    """
    event = json.loads(line)
    if not isinstance(event, dict) or not event.get("event_id"):
        raise ValueError("it is not a recorded event")
    return event


def _events(
    app: FastAPI, sid: str, issues: list[dict[str, Any]] | None = None
) -> tuple[list[dict[str, Any]], str]:
    """A session's recorded events, and where they were read from.

    A damaged line does not cost the others: it is left out and logged, and an export passes
    ``issues`` to say in its place which line it lacks.
    """
    backend = getattr(app.state, "semantic_trace_backend", None)
    flush = getattr(backend, "flush", None)
    if callable(flush):
        flush()
    roots: list[Path | str] = list(getattr(backend, "replay_paths", ()))
    if isinstance(backend, FileSemanticTraceBackend):
        roots.append(backend.path)
    events: dict[str, dict[str, Any]] = {}
    for root in roots:
        root = Path(root)
        path = (
            root
            if root.suffix.lower() in FileSemanticTraceBackend._FILE_SUFFIXES
            else root / f"{sid}.semantic.jsonl"
        )
        if not path.exists():
            continue
        with path.open("rb") as stream:
            for number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    event = _trace_event(line)
                except ValueError as exc:
                    logger.warning(
                        "trace line unreadable file=%s line=%d reason=%s", path, number, exc
                    )
                    if issues is not None:
                        issues.append(
                            {
                                "reason": "semantic_trace_line_unreadable",
                                "file": path.name,
                                "line": number,
                                "detail": str(exc),
                            }
                        )
                    continue
                if event.get("session_id") == sid:
                    events[str(event["event_id"])] = event
    if events:
        return list(events.values()), "durable_trace"
    live = getattr(getattr(app.state, "arc", None), "_live", None)
    iterator: Callable[[str], Iterator[Any]] | None = getattr(
        live, "iter_session_event_segments", None
    )
    if callable(iterator):
        from clio_agent.gact.task_event_merge import session_log_segments  # noqa: PLC0415

        for segment in session_log_segments(app.state.arc, sid):  # task events: their lane
            event = semantic_event_from_events_content(
                segment.content,
                session_id=sid,
                turn_id=str(segment.turn_id or ""),
                event_id=str(segment.id),
            ).to_dict("full")
            if not event.get("span_id"):
                event["span_id"] = str(segment.id)
            events[str(event["event_id"])] = event
    return list(events.values()), "arc" if events else "unavailable"


def _tool_records(
    messages: list[dict[str, Any]], events: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    calls: dict[str, dict[str, Any]] = {}
    for event in events:
        kind = event.get("event_type")
        if kind not in {"tool.call.started", "tool.call.completed", "tool.call.failed"}:
            continue
        payload = event.get("payload") or {}
        cid = str(payload.get("call_id") or (event.get("subject") or {}).get("call_id") or "")
        if not cid:
            continue
        row = calls.setdefault(cid, {"call_id": cid, "source": "semantic_trace"})
        row["tool"] = payload.get("tool", row.get("tool", ""))
        row["status"] = event.get("status")
        row.setdefault("event_ids", []).append(event["event_id"])
        if kind == "tool.call.started":
            row["input"] = payload.get("args", {})
        elif "result" in payload:
            row["output"] = payload["result"]
        if payload.get("error"):
            row["error"] = payload["error"]
    # Older sessions may only have their bounded message rows. Preserve them,
    # explicitly labelled, rather than inventing the missing original bytes.
    for message in messages:
        for part in message.get("parts", []):
            if part.get("type") not in {"tool_call", "tool_result"}:
                continue
            cid = str(part.get("call_id") or part.get("id") or "")
            row = calls.setdefault(cid, {"call_id": cid, "source": "message_history"})
            key = "input" if part["type"] == "tool_call" else "output"
            if key in row:
                continue
            if row["source"] == "semantic_trace":
                row["source"] = "mixed_history"
            row["tool"] = part.get("name") or part.get("tool_name") or row.get("tool", "")
            row[key] = part.get("input") if key == "input" else part.get("result", part.get("text"))
    return list(calls.values())


def recorded_skills(
    events: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Match legacy loads by requested identity, including overlapping tool calls.

    Historical bodies are complete recorded tool responses, which may include
    several bundled references. An ambiguous association remains a gap rather
    than assigning whichever parallel call happened to start last.
    """
    active: dict[str, dict[str, Any]] = {}
    by_call = {row["call_id"]: row for row in tools}
    skills: list[dict[str, Any]] = []
    for event in events:
        kind = event.get("event_type")
        payload = event.get("payload") or {}
        cid = str(payload.get("call_id") or (event.get("subject") or {}).get("call_id") or "")
        if kind == "tool.call.started" and payload.get("tool") == "load_skill":
            args = by_call.get(cid, {}).get("input") or payload.get("args") or {}
            if isinstance(args, dict):
                active[cid] = args.get("kwargs", args)
        elif kind == "skill.loaded":
            skill = {"event_id": event["event_id"], **payload}
            candidates = []
            for call_id, args in active.items():
                if args.get("skill_id") != skill.get("skill_id"):
                    continue
                files = [str(args.get("file") or ""), *(args.get("files") or [])]
                if str(skill.get("file") or "") in files:
                    candidates.append(call_id)
            if "content" not in skill and len(candidates) == 1:
                call_id = candidates[0]
                response = by_call.get(call_id, {}).get("output")
                if isinstance(response, str):
                    skill.update(
                        content=response,
                        content_source="recorded_tool_response",
                        content_scope="complete_tool_response",
                        call_id=call_id,
                    )
            skills.append(skill)
        elif kind in {"tool.call.completed", "tool.call.failed"}:
            active.pop(cid, None)
    return skills


def _offer_result_mapping(output: Any) -> dict[str, Any] | None:
    if isinstance(output, dict):
        structured = output.get("structured_content")
        if isinstance(structured, dict):
            return structured
        return output
    if isinstance(output, str):
        stripped = output.lstrip()
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                return None
            if isinstance(parsed, dict):
                return parsed
    return None


def _missing_offer_history_issues(
    app: FastAPI,
    sid: str,
    tools: list[dict[str, Any]],
    interactions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Report pre-fix cold-start sessions whose resolved offer card was never persisted."""
    from collections import Counter  # noqa: PLC0415

    from clio_agent.gact import unattended  # noqa: PLC0415

    setup_rows = [row for row in interactions if str(row.get("kind") or "") == "connector_setup"]
    recorded_invocations: set[str] = set()
    unlinked_by_target: Counter[str] = Counter()
    for row in setup_rows:
        source = row.get("source")
        inv_id = str(source.get("invocation_id") or "").strip() if isinstance(source, dict) else ""
        if inv_id:
            recorded_invocations.add(inv_id)
            continue
        payload = row.get("payload")
        if isinstance(payload, dict):
            target = str(payload.get("plugin_id") or payload.get("connector_id") or "").strip()
            if target:
                unlinked_by_target[target] += 1

    shown_calls: list[tuple[str, str]] = []
    is_unattended: bool | None = None
    for row in tools:
        if str(row.get("tool") or "") != "offer_plugin":
            continue
        result = _offer_result_mapping(row.get("output"))
        if result is None:
            continue
        outcome = str(result.get("outcome") or "")
        refusal = str(result.get("refusal") or "")
        error = str(result.get("error") or "")
        plugin_id = str(result.get("plugin") or result.get("connector") or "").strip()
        card_shown = (
            outcome == "plugin_offer_shown"
            or refusal in {"plugin_offer_declined", "connector_offer_declined"}
            or (refusal == "connector_values_declined" and "reason" in result)
            or error in {"plugin_offer_cancelled", "connector_offer_cancelled"}
        )
        added_now = (
            result.get("already_here") is False
            or result.get("already_on") is False
            or result.get("already") is False
        )
        needs_set = isinstance(result.get("needs_set"), list) and bool(result.get("needs_set"))
        if (
            not card_shown
            and (added_now or needs_set)
            and plugin_id
            and not result.get("trusted_now")
        ):
            if is_unattended is None:
                is_unattended = unattended.is_unattended(app, sid)
            card_shown = not is_unattended
        if not card_shown:
            continue
        call_id = str(row.get("call_id") or "").strip()
        shown_calls.append((call_id, plugin_id))

    # Match invocation-linked rows strictly by call_id so a retained offer for
    # one invocation can never mask missing history for a distinct invocation
    # of the same plugin. Unlinked legacy rows (empty invocation_id) account
    # for at most one remaining unmatched invocation per plugin/connector.
    unmatched = [
        (call_id, plugin_id)
        for call_id, plugin_id in shown_calls
        if not (call_id and call_id in recorded_invocations)
    ]

    issues: list[dict[str, Any]] = []
    for call_id, plugin_id in unmatched:
        if plugin_id and unlinked_by_target[plugin_id] > 0:
            unlinked_by_target[plugin_id] -= 1
            continue
        issues.append(
            {
                "reason": "connector_setup_history_unavailable",
                "call_id": call_id,
                "plugin_id": plugin_id,
                "detail": (
                    "An interactive plugin offer card was shown in this session before resolved "
                    "offer history was durably persisted; the original resolved interaction "
                    "record is unavailable on cold start."
                ),
            }
        )
    return issues


def _session_transcript(
    app: FastAPI, sid: str, excluded: ExcludedFollowUps | None = None
) -> tuple[dict[str, Any], ActiveBranchScope]:
    from clio_agent.gact.routes.interactions import recorded_session_interactions
    from clio_agent.gact.session_export_review import active_visuals

    session = app.state.sessions.get(sid)
    if session is None:
        raise KeyError(sid)
    workspace = app.state.workspaces.get(session.workspace_id)
    message_issues: list[dict[str, Any]] = []
    try:
        message_rows = app.state.messages.get(sid, [])
    except ClioError as exc:
        # An archive must remain obtainable from the recorded file ledger
        # when a cold ARC projection is damaged. Keep the diagnostic explicit
        # and never substitute an empty transcript for an unavailable store.
        store = getattr(app.state, "message_store", None)
        if not file_transcript_enabled(app) or store is None:
            raise ValueError(f"recorded transcript unavailable: {exc}") from exc
        message_rows = store.load_session(sid)
        if message_rows is None:
            raise ValueError(f"recorded transcript unavailable: {exc}") from exc
        message_issues.append(
            {
                "reason": "message_projection_unavailable",
                "message_source": "durable_file",
                "detail": str(exc),
            }
        )
    messages = [
        m.model_dump(mode="json", exclude_none=True)
        for m in message_rows
        if not excluded or m.turn_id not in excluded.turn_ids
    ]
    trace_issues: list[dict[str, Any]] = []
    raw_events, source = _events(app, sid, trace_issues)
    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        _event_permission_id,
        filter_session_interactions,
        resolve_active_branch,
        strip_export_session_metadata,
    )

    scope = resolve_active_branch(
        app,
        sid,
        session=session,
        messages=messages,
        raw_events=raw_events,
        excluded=excluded,
        for_export=True,
    )
    messages, scope = active_visuals(app, scope, messages)
    raw_interactions = recorded_session_interactions(app, sid)
    interactions, interaction_issues, excluded_interaction_ids = filter_session_interactions(
        scope, raw_interactions
    )
    events = list(scope.active_events)
    if excluded_interaction_ids:
        events = [
            ev
            for ev in events
            if not (
                str(ev.get("event_type") or "") in ("permission.requested", "permission.resolved")
                and _event_permission_id(ev) in excluded_interaction_ids
            )
        ]
    tools = _tool_records(messages, events)
    skills = recorded_skills(events, tools)
    issues = [*message_issues, *trace_issues] + [
        {"reason": "historical_tool_record_only", "call_id": row["call_id"]}
        for row in tools
        if row["source"] != "semantic_trace"
    ]
    issues.extend(
        {"reason": "skill_content_not_recorded", "event_id": row["event_id"]}
        for row in skills
        if "content" not in row
    )
    issues.extend(scope.ambiguous_issues)
    issues.extend(interaction_issues)
    issues.extend(_missing_offer_history_issues(app, sid, tools, interactions))
    if source == "unavailable" and messages:
        issues.append({"reason": "semantic_trace_unavailable"})
    session_wire = session.to_wire()
    binding = session_wire.get("metadata", {}).get("external_agent")
    if isinstance(binding, dict) and "command_profile" in binding:
        issues.append({"reason": "command_profile_not_portable"})
    session_wire, _ = strip_export_session_metadata(session_wire)
    return (
        {
            "session": session_wire,
            "workspace": workspace.to_wire() if workspace else None,
            "messages": messages,
            "context_files": [dict(row) for row in app.state.context_files.get(sid, {}).values()],
            "semantic_events": events,
            "tool_records": tools,
            "loaded_skills": skills,
            "interactions": interactions,
            "recording": {"source": source, "issues": issues},
        },
        scope,
    )


def build_transcript_with_scopes(
    app: FastAPI, sid: str
) -> tuple[dict[str, Any], dict[str, ActiveBranchScope]]:
    """Export recorded messages, full events, tools and skills plus each session's active scope."""
    from clio_agent.gact.session_export_active import (  # noqa: PLC0415
        is_descendant_active_for_parent,
        is_peer_continuation,
    )

    root, root_scope = _session_transcript(app, sid)
    scopes: dict[str, ActiveBranchScope] = {sid: root_scope}
    retained_rows: dict[str, dict[str, Any]] = {sid: root}
    excluded_sessions: set[str] = set()
    walk, truncated = descendant_walk(app, sid)
    children: list[dict[str, Any]] = []
    for item in walk:
        if item.parent_session_id in excluded_sessions:
            excluded_sessions.add(item.session_id)
            continue
        parent_scope = scopes.get(item.parent_session_id)
        if parent_scope is not None and not is_descendant_active_for_parent(
            app, item, parent_scope, retained_rows.get(item.parent_session_id)
        ):
            excluded_sessions.add(item.session_id)
            continue
        session = app.state.sessions.get(item.session_id)
        if session is None:
            root["recording"]["issues"].append(
                {"reason": "child_session_unavailable", "session_id": item.session_id}
            )
            if not item.task_id:
                excluded_sessions.add(item.session_id)
            continue
        if is_peer_continuation(session):
            excluded_sessions.add(item.session_id)
            continue
        excluded = None
        if item.task_id and parent_scope and parent_scope.has_discarded_history:
            from clio_agent.gact.assignment_rewind import excluded_follow_ups

            excluded = excluded_follow_ups(
                app.state.task_history,
                item.parent_session_id,
                item.session_id,
                parent_scope.discarded_turn_ids
                | parent_scope.unobserved_discarded_turn_ids
                | parent_scope.discarded_call_ids
                | parent_scope.discarded_message_ids,
            )
        child, child_scope = _session_transcript(app, item.session_id, excluded)
        scopes[item.session_id] = child_scope
        retained_rows[item.session_id] = child
        children.append({**child, "relationship": asdict(item)})
    # A durable task edge can outlive its session. Keep the missing child's
    # capture out of the review without changing the walk of its descendants.
    excluded_descendants = frozenset(
        item.session_id for item in walk if item.session_id not in scopes
    )
    scopes[sid] = replace(
        root_scope,
        excluded_descendants=excluded_descendants,
    )
    if excluded_descendants or any(sc.has_discarded_history for sc in scopes.values()):
        from clio_agent.gact.artifacts.active_projection import (  # noqa: PLC0415
            build_active_artifact_tree_from_scopes,
        )
        from clio_agent.gact.session_export_active import (  # noqa: PLC0415
            export_artifact_registry,
            filter_session_artifact_metadata,
        )

        active_tree = build_active_artifact_tree_from_scopes(
            sid,
            scopes,
            discarded_sessions=excluded_descendants,
        )
        registry = export_artifact_registry(app)
        for row in (root, *children):
            row_session = row.get("session")
            if not isinstance(row_session, dict):
                continue
            row_sid = str(row_session.get("id") or "")
            filtered_session, _ = filter_session_artifact_metadata(
                row_session,
                scope=scopes.get(row_sid),
                registry=registry,
                active_tree=active_tree,
            )
            row["session"] = filtered_session
    if truncated:
        root["recording"]["issues"].append({"reason": "descendant_depth_limit"})
    from clio_agent.gact.session_export_study import exported_study  # noqa: PLC0415

    study, study_issues = exported_study(app, sid, frozenset(excluded_sessions))
    root["recording"]["issues"].extend(study_issues)
    payload: dict[str, Any] = {
        "version": "1",
        "export_schema": "clio.session-export.v2",
        "mode": "transcript",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        **root,
        "children": children,
    }
    if study is not None:
        payload["science_log"] = study
    return payload, scopes


def build_transcript(app: FastAPI, sid: str) -> dict[str, Any]:
    """Export recorded messages, full events, tools and loaded skills, including children.

    The legacy top-level JSON shape remains importable. The archive extension is
    versioned separately; no event or tool payload is capped for UI rendering.
    """
    transcript, _ = build_transcript_with_scopes(app, sid)
    return transcript
