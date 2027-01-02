"""Message and transcript projections for GACT 0.3."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Mapping

from clio_agent.gact.a2ui import project_a2ui_parts
from clio_agent.gact.approval_wait_timing import projected_timing_fields
from clio_agent.gact.command_presentation import legacy_goal_receipt
from clio_agent.gact.evidence import _bounded_tool_call_result
from clio_agent.gact.memory.presentation import memory_used_projection
from clio_agent.gact.protocol.v3 import utcnow_iso
from clio_agent.gact.protocol.v3.action_cards import action_cards
from clio_agent.gact.protocol.v3.artifact_projection import artifact_entity
from clio_agent.gact.protocol.v3.comment_presentation import (
    artifact_review_reference,
    comment_chip,
    is_comment_summary,
    merge_artifact_review,
)
from clio_agent.gact.protocol.v3.injection_reference import (
    dedup_v3_injection_blocks,
    injection_reference,
)
from clio_agent.gact.protocol.v3.summon_presentation import summon_presentation
from clio_agent.gact.protocol.v3.tool_outcome import MISSING_EXECUTION_OUTCOME, tool_execution_state
from clio_agent.gact.protocol.v3.tool_reference import tool_reference
from clio_agent.gact.reasoning_timing import reasoning_timing
from clio_agent.gact.summarization_record import WIRE_METADATA_KEYS, legacy_compaction_block
from clio_agent.gact.tool_result_presentation import project_presentation, recorded_presentation
from clio_agent.hooks.prompt_source import PROMPT_KEY

if TYPE_CHECKING:
    from clio_agent.gact.a2ui_catalogs.registry import CatalogResolver

# Part types that stay on the 0.2 ledger and never become 0.3 blocks.
# ``background_exit`` is the exactly-once consumption receipt for a finished
# background child; every emitter pairs it with the child's terminal
# ``expert_handoff``, which already projects as the ``subagent`` return. Letting
# it fall through to the generic ``routing`` projection painted a second,
# detail-less "Background Exit" row beside that return (gact-tui#342).
_UNPROJECTED_PART_TYPES = frozenset({"background_exit"})


def unprojected(part: Mapping[str, Any]) -> bool:
    """Whether a part has no 0.3 block: a type that never has one, or the plain text of an
    attached comment session, whose own block already shows what the person attached."""
    return part.get("type") in _UNPROJECTED_PART_TYPES or is_comment_summary(part)


#: Of a ``hook_*`` notice: which behaviors of plugins it is about, by name, and the reason one
#: gave (:func:`clio_agent.lm.model_said.notice`).
BEHAVIOR_NOTICE_KEYS = ("by", "reason")

# A stall notice's record as clio-schemas NoticeMetadata declares it (strict: any other
# key is refused, so run internals such as ``actor`` and the variant try stay here).
STALL_NOTICE_KEYS = (
    "provider",
    "stall",
    "action",
    "phase",
    "tries",
    "max_tries",
    "retry_attempt",
    "settled",
    "answered_try",
    "model",
    "model_label",
    "provider_label",
    "reasoning_effort",
    "silent_s",
    "limit_s",
    "next_wait_s",
    "ping_failed",
    "ping_error",
)


def _mapping(value: Any) -> Mapping[str, Any]:
    """Return a typed mapping view for untrusted wire values."""

    return value if isinstance(value, Mapping) else {}


def _metadata_wire_value(value: Any) -> str | list[str | dict[str, str]]:
    """A record metadata value as the wire types it: a list of ids or of names, or text."""
    if isinstance(value, (list, tuple)):
        return [dict(item) if isinstance(item, Mapping) else str(item) for item in value]
    return str(value)


def _list(value: Any) -> list[Any]:
    """Return a typed list view for untrusted wire values."""

    return value if isinstance(value, list) else []


def _message_presentation_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Project only metadata needed to classify visible transcript records.

    Composer prompts expose only the special execution mode needed to label
    Plan and Deep Research turns; ordinary Execute prompts need no marker.
    Native ``ask_user`` answers and approved plans are delivered back to the
    runtime as user-role resume envelopes. The v3 client needs their public
    classification to avoid presenting transport records as human prompts.
    MCP App ``ui/message`` calls are also user-role transport records, but they
    remain visible as their own causal activity rather than masquerading as an
    ordinary composer message. Only the already-public app identity and its
    delivery state cross this boundary; model context, capability data, and
    server-owned routing metadata remain private.

    Answer content and all other runtime metadata stay in their authoritative
    stores and off the public transcript projection.
    """

    projected: dict[str, Any] = {}
    peer = _mapping(metadata.get("external_agent"))
    if peer.get("id"):
        public_peer = {key: peer[key] for key in ("id", "protocol") if key in peer}
        point = _mapping(peer.get("checkpoint"))
        if point:
            public_peer["checkpoint"] = {
                k: point[k] for k in ("ready", "files", "summary", "detail") if k in point
            }
        if isinstance(peer.get("report"), Mapping):
            public_peer["report"] = peer["report"]
        projected["external_agent"] = public_peer
    delivery = metadata.get("steer_delivery")
    if metadata.get("mid_turn_steer") is True and isinstance(delivery, Mapping):
        message_id = delivery.get("assistant_message_id")
        after_part_id = delivery.get("after_part_id")
        if isinstance(message_id, str) and message_id and isinstance(after_part_id, str):
            projected["steer_delivery"] = {
                "assistant_message_id": message_id,
                "after_part_id": after_part_id,
            }
    behavior = metadata.get("behavior")
    if isinstance(behavior, Mapping):
        execution_mode = behavior.get("execution_mode")
        if execution_mode in {"plan", "deep_research"}:
            projected["behavior"] = {"execution_mode": execution_mode}
    projected.update(summon_presentation(metadata))  # summons, loaded skill, MCP prompt
    if metadata.get("plan_exit_resume") is True:
        projected["plan_exit_resume"] = True
    if metadata.get("ask_user_resume") is True:
        question_id = metadata.get("ask_user_question_id")
        if isinstance(question_id, str) and question_id:
            projected.update({"ask_user_resume": True, "ask_user_question_id": question_id})

    mcp_app = metadata.get("mcp_app")
    if isinstance(mcp_app, Mapping):
        app_instance_id = mcp_app.get("app_instance_id")
        if isinstance(app_instance_id, str) and app_instance_id:
            projected["mcp_app_response"] = {
                "app_instance_id": app_instance_id,
                "state": "pending" if metadata.get("pending_steer") is True else "delivered",
            }
    changed = _mapping(metadata.get(PROMPT_KEY))
    if "typed" in changed:  # behaviors of plugins changed the message before it was sent
        by = [str(name) for name in _list(changed.get("by"))]
        projected[PROMPT_KEY] = {"typed": str(changed["typed"]), "by": by}
    if used := memory_used_projection(metadata):
        projected["memory_used"] = used
    resumes = metadata.get("resumes_turn")  # the turn a restart's recovery continued (CC-O1)
    if isinstance(resumes, str) and resumes:
        projected["resumes_turn"] = resumes
    return projected


def _resource_delivery(metadata: Mapping[str, Any]) -> dict[str, str] | None:
    """Project the persisted delivery decision without exposing private metadata."""

    raw = metadata.get("delivery")
    if not isinstance(raw, Mapping):
        return None
    representation = str(raw.get("representation") or "")
    if representation not in {
        "native",
        "bounded_tools",
        "structured_document",
        "sandbox",
        "retrieval",
        "metadata_only",
    }:
        return None
    delivery = {"representation": representation}
    for key in ("evidence_source", "reason"):
        value = str(raw.get(key) or "")
        if value:
            delivery[key] = value
    return delivery


def part_to_v3_block(part: Mapping[str, Any]) -> dict[str, Any]:
    """Project one GACT part into a CLIO message block.

    Unknown structured parts remain visible as labeled routing metadata rather
    than silently disappearing or masquerading as prose.
    """

    if part.get("type") == "compaction":  # stored before the summarization record
        part = legacy_compaction_block(part)
    part = legacy_goal_receipt(part)
    part_id = str(part.get("id") or "")
    part_type = str(part.get("type") or "unknown")
    metadata = _mapping(part.get("metadata"))
    common: dict[str, Any] = {}
    if part.get("agent_id"):
        common["agent_id"] = str(part["agent_id"])
    if isinstance(part.get("sequence"), int) and part["sequence"] > 0:
        common["sequence"] = int(part["sequence"])
    if metadata.get("stream_source"):
        common["stream_source"] = str(metadata["stream_source"])
    if metadata.get("signature_field_name"):
        common["channel"] = str(metadata["signature_field_name"])
    elif part_type == "text":
        # Text parts are the model's visible answer channel unless the provider
        # bridge explicitly identifies a richer signature field.  Keeping this
        # server-owned means consumers never infer channel semantics by looking
        # ahead for a tool call or comparing prose.
        common["channel"] = "answer"
    if part_type == "text":
        return {
            "id": part_id,
            "type": "text",
            "text": str(part.get("text") or ""),
            **common,
        }
    if part_type == "thinking":
        return {
            "id": part_id,
            "type": "reasoning",
            **reasoning_timing(dict(part)),
            "text": str(part.get("text") or ""),
            "source": str(metadata.get("thinking_source") or "provider"),
            **(
                {"provider_source": str(metadata["provider_source"])}
                if metadata.get("provider_source")
                else {}
            ),
            **(
                {"reasoning_source": str(metadata["reasoning_source"])}
                if metadata.get("reasoning_source")
                else {}
            ),
            **(
                {"default_collapsed": metadata["default_collapsed"]}
                if isinstance(metadata.get("default_collapsed"), bool)
                else {}
            ),
            **common,
        }
    if part_type in {"tool_call", "tool_result"}:
        return {
            "id": part_id,
            "type": "tool",
            "tool_id": str(part.get("call_id") or part_id),
            **({"thought": str(part["thought"])} if part.get("thought") else {}),
            **common,
        }
    if part_type == "plan":
        return {
            "id": part_id,
            "type": "plan",
            "title": str(part.get("title") or "Plan"),
            "detail": str(part.get("text") or ""),
            **common,
        }
    if part_type in {"task", "session_task", "task_notification"}:
        return {
            "id": part_id,
            "type": "task",
            "task_id": str(part.get("task_id") or part.get("handle_id") or part_id),
            **common,
        }
    if part_type == "expert_handoff":
        metadata = _mapping(part.get("metadata"))
        stage = str(part.get("stage") or metadata.get("stage") or "")
        task = str(metadata.get("description") or metadata.get("question") or "")
        return {
            "id": part_id,
            "type": "subagent",
            "subagent_id": str(part.get("handle_id") or part_id),
            **({"stage": stage} if stage else {}),
            **({"task": task} if task else {}),
            **common,
        }
    if part_type == "resource_link":
        metadata = _mapping(part.get("metadata"))
        return {
            "id": part_id,
            "type": "artifact",
            "artifact_id": str(metadata.get("artifact_id") or part.get("uri") or part_id),
            **common,
        }
    if part_type == "resource_ref":
        metadata = _mapping(part.get("metadata"))
        delivery = _resource_delivery(metadata)
        return {
            "id": part_id,
            "type": "resource",
            "resource_id": str(part.get("resource_id") or ""),
            "resource_revision": str(part.get("resource_revision") or ""),
            "workspace_id": str(metadata.get("workspace_id") or ""),
            "name": str(part.get("name") or "Attachment"),
            "media_type": str(part.get("media_type") or "application/octet-stream"),
            **({"delivery": delivery} if delivery is not None else {}),
            **common,
        }
    if part_type == "summon":
        # The person named what handles the message: a subagent or an MCP server.
        return {
            "id": part_id,
            "type": "summon",
            "target_kind": str(part.get("target_kind") or ""),
            "target": str(part.get("target") or ""),
            **common,
        }
    if part_type == "context_ref":
        resolved = _mapping(metadata.get("context_reference"))
        navigation = _mapping(resolved.get("navigation"))
        return {
            "id": part_id,
            "type": "context_reference",
            "ref_kind": str(part.get("ref_kind") or ""),
            "ref_id": str(part.get("ref_id") or ""),
            "label": str(part.get("label") or part.get("ref_id") or "Reference"),
            "revision": str(part.get("revision") or ""),
            "media_type": str(resolved.get("media_type") or "application/octet-stream"),
            "navigation": dict(navigation),
            **common,
        }
    if part_type == "injection":
        # Harness data the agent was given (plan reminder, todos, a path hint, ...):
        # clients render it as what it is, never as model or user text.
        # A compaction record's metadata: what it summarized and kept, and the system
        # prompt in force (clio-schemas InjectionMetadata; other keys stay server-side).
        record = {k: _metadata_wire_value(metadata[k]) for k in WIRE_METADATA_KEYS if k in metadata}
        return {
            "id": part_id,
            "type": "injection",
            "source": str(part.get("source") or ""),
            "text": str(part.get("text") or ""),
            "call_id": str(metadata.get("call_id") or ""),
            # A compaction's record (source "summarization"): who asked, and its id.
            **({"trigger": str(part["trigger"])} if part.get("trigger") else {}),
            **({"compaction_id": str(part["compaction_id"])} if part.get("compaction_id") else {}),
            # An injection made inside a variant try (e.g. Refine advice) belongs to that tab.
            **{k: metadata[k] for k in ("variants_id", "try_index") if k in metadata},
            **({"metadata": record} if record else {}),
            **common,
        }
    if part_type == "notice":
        # A UI/provenance record the model was never told (a failed compaction, or
        # what an answer hook did: which hook, and the answer part a revision replaces).
        attributed: dict[str, Any] = {
            k: str(metadata[k]) for k in ("hook", "revises") if metadata.get(k)
        }
        if str(part.get("source") or "").startswith("hook_"):
            attributed |= {k: metadata[k] for k in BEHAVIOR_NOTICE_KEYS if metadata.get(k)}
        if part.get("source") == "model_stream_stall":
            # The typed stall record (providers/stream_stall.py; clio-schemas
            # NoticeMetadata): how the call stopped, its tries and how the episode
            # settled. Clients write the row from it in the person's language and show
            # it under Technical details. Run internals (actor, variant try) stay here.
            attributed.update(
                {
                    k: metadata[k]
                    for k in STALL_NOTICE_KEYS
                    if isinstance(metadata.get(k), (str, int, float, bool))
                }
            )
        return {
            "id": part_id,
            "type": "notice",
            "source": str(part.get("source") or ""),
            "text": str(part.get("text") or ""),
            "code": str(part.get("code") or ""),
            **({"trigger": str(part["trigger"])} if part.get("trigger") else {}),
            **({"compaction_id": str(part["compaction_id"])} if part.get("compaction_id") else {}),
            **({"metadata": attributed} if attributed else {}),
            **common,
        }
    if part_type == "action_card":
        return {
            "id": part_id,
            "type": "action_card",
            "title": str(part.get("title") or "Action required"),
            "detail": str(part.get("body") or ""),
            "source": str(part.get("source") or ""),
            "severity": str(part.get("severity") or "info"),
            "status": str(part.get("status") or "active"),
            "actions": action_cards(part),
            **common,
        }
    if part_type == "mcp_app":
        return {
            "id": part_id,
            "type": "mcp_app",
            "app_instance_id": str(part.get("app_instance_id") or part_id),
            "resource_uri": str(part.get("resource_uri") or ""),
            "source_server": str(part.get("source_server") or ""),
            "tool_name": str(part.get("tool_name") or ""),
            "data_ref": str(part.get("data_ref") or ""),
            "mime_type": str(part.get("mime_type") or "text/html;profile=mcp-app"),
            "display_mode": (
                "fullscreen" if part.get("display_mode") == "fullscreen" else "inline"
            ),
            **({"title": str(part["title"])} if part.get("title") else {}),
            **(
                {"height": int(part["height"])}
                if isinstance(part.get("height"), int) and int(part["height"]) > 0
                else {}
            ),
            **common,
        }
    if part_type == "a2ui":
        return {
            "id": part_id,
            "type": "a2ui",
            "surface_id": str(part.get("surface_id") or part_id),
            **common,
        }
    if part_type == "file_diff":
        return {
            "id": part_id,
            "type": "diff",
            "path": str(part.get("path") or "Unavailable"),
            "unified_diff": str(part.get("unified_diff") or ""),
            **common,
        }
    if part_type == "error":
        metadata = _mapping(part.get("metadata"))
        return {
            "id": part_id,
            "type": "error",
            "code": str(metadata.get("code") or "agent_error"),
            "message": str(part.get("text") or "CLIO reported an error"),
            "recoverable": bool(metadata.get("recoverable", False)),
            **common,
        }
    if part_type == "routing_decision":
        return {
            "id": part_id,
            "type": "routing",
            "label": str(part.get("selected_agent") or "Routing decision"),
            "detail": str(part.get("rationale") or ""),
            **common,
        }
    if part_type == "agent_message":
        return {
            "id": part_id,
            "type": "agent_message",
            "subagent_id": str(part.get("handle_id") or part_id),
            "label": str(part.get("run_label") or part.get("child_agent") or "Child agent"),
            "message": str(part.get("text") or ""),
            "action": str(part.get("message_action") or ""),
            "status": str(part.get("status") or ""),
            **common,
        }
    if part_type == "artifact_review":
        return artifact_review_reference(part, metadata, common)
    if (chip := comment_chip(part_type, metadata)) is not None:
        return {"id": part_id, "type": "routing", **chip, **common}
    text = str(part.get("text") or "")
    return {
        "id": part_id,
        "type": "routing",
        "label": part_type.replace("_", " ").title(),
        **({"detail": text} if text else {}),
        **common,
    }


def message_to_v3(message: Any) -> dict[str, Any]:
    """Project a persisted or live message into ordered CLIO blocks."""

    wire = message.to_wire() if hasattr(message, "to_wire") else dict(message)
    raw_parts = _list(wire.get("parts"))
    role = str(wire.get("role") or "system")
    if role not in {"user", "assistant", "system"}:
        role = "system"
    blocks: list[dict[str, Any]] = []
    tool_blocks: set[str] = set()
    artifact_blocks: set[str] = set()
    for part in raw_parts:
        if not isinstance(part, Mapping):
            continue
        metadata = _mapping(part.get("metadata"))
        if part.get("type") == "a2ui" and metadata.get("projection_only") is True:
            continue
        if unprojected(part):
            continue
        block = part_to_v3_block(part)
        if block["type"] == "tool":
            tool_id = str(block["tool_id"])
            if tool_id in tool_blocks:
                continue
            tool_blocks.add(tool_id)
        if block["type"] == "artifact":
            artifact_id = str(block["artifact_id"])
            if artifact_id in artifact_blocks:
                continue
            artifact_blocks.add(artifact_id)
        if merge_artifact_review(blocks, block):
            continue
        blocks.append(block)
    row: dict[str, Any] = {
        "id": str(wire.get("id") or ""),
        "session_id": str(wire.get("session_id") or ""),
        "role": role,
        "created_at": str(wire.get("created_at") or utcnow_iso()),
        "blocks": blocks,
    }
    turn_id = str(wire.get("turn_id") or "")
    if turn_id:
        row["run_id"] = turn_id
    metadata = _mapping(wire.get("metadata"))
    # A turn's accepted route is historical evidence. Never substitute the
    # session's current choice for a message that did not record one.
    recorded_model = _mapping(metadata.get("effective_model"))
    provider_id = recorded_model.get("provider_id")
    model_id = recorded_model.get("model_id")
    if isinstance(provider_id, str) and provider_id and isinstance(model_id, str) and model_id:
        row["model"] = {"provider_id": provider_id, "model_id": model_id}
    presentation_metadata = _message_presentation_metadata(metadata)
    if presentation_metadata:
        row["metadata"] = presentation_metadata
    tokens = _mapping(wire.get("tokens"))
    row["usage"] = {
        "input": int(tokens.get("input") or 0),
        "output": int(tokens.get("output") or 0),
        "cache_read": int(tokens.get("cache_read") or 0),
        "cache_write": int(tokens.get("cache_write") or 0),
    }
    if wire.get("cost_usd") is not None:  # absent = not reported, never a fabricated $0
        row["cost_usd"] = float(wire["cost_usd"])
    if wire.get("stop_reason"):
        row["stop_reason"] = str(wire["stop_reason"])
    if isinstance(wire.get("error_info"), Mapping):
        row["error_info"] = dict(wire["error_info"])
    # An update (including a completed tool) is not completion of the user turn.
    # Only the finalizer's terminal signal can close the response.
    if wire.get("stop_reason") and wire.get("updated_at"):
        row["completed_at"] = str(wire["updated_at"])
    return row


@dataclass
class _TranscriptProjection:
    session_id: str
    wire: Mapping[str, Any]
    subagent_links: Mapping[str, Mapping[str, Any]]
    active_message_ids: frozenset[str] | None = None
    bodies: bool = True
    artifact_created_at: Callable[[str], str | None] | None = None
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    subagents: dict[str, dict[str, Any]] = field(default_factory=dict)
    artifacts: dict[str, dict[str, Any]] = field(default_factory=dict)


_ERROR_FALLBACK = {"cancelled": "Cancelled", "denied": "Denied"}

_EntityProjector = Callable[[_TranscriptProjection, Mapping[str, Any], str], None]


def _project_tool(context: _TranscriptProjection, part: Mapping[str, Any], part_id: str) -> None:
    tool_id = str(part.get("call_id") or part_id)
    current = context.tools.get(tool_id, {})
    failed = bool(part.get("is_error"))
    part_type = str(part.get("type") or "")
    state = tool_execution_state(context.wire, part, context.active_message_ids)
    # Never downgrade an already-recorded terminal result back to unknown/running
    # if a duplicate or late tool_call part for the same call_id is projected.
    if part_type == "tool_call" and current.get("state") in {
        "succeeded",
        "failed",
        "cancelled",
        "denied",
    }:
        state = str(current["state"])
    output = current.get("output")
    if part_type == "tool_result":
        for key in ("structured_content", "content_blocks", "content", "text"):
            value = part.get(key)
            if value is not None and (key not in {"content", "text"} or value):
                output = value
                break
    presentation = project_presentation(
        recorded_presentation(part, current.get("input")),
        context.session_id,
        tool_id,
        running=state == "running",
        tool_name=str(part.get("tool_name") or current.get("name") or ""),
        message_id=str(context.wire.get("id") or ""),
    ) or current.get("presentation")
    metadata = _mapping(part.get("metadata"))
    carried: dict[str, Any] = {  # timing, and the call a nested call was made from (run_code)
        key: str(metadata.get(key) or current.get(key))
        for key in ("started_at", "completed_at", "parent_call_id")
        if metadata.get(key) or current.get(key)
    }
    if page := metadata.get("page") or current.get("page"):  # a person made it on that page
        carried["page"] = page
    context.tools[tool_id] = {
        "id": tool_id,
        "session_id": context.session_id,
        **({"run_id": str(context.wire["turn_id"])} if context.wire.get("turn_id") else {}),
        "name": str(part.get("tool_name") or current.get("name") or "Tool"),
        **(
            {"title": str(part["tool_title"])}
            if part.get("tool_title")
            else ({"title": current["title"]} if current.get("title") else {})
        ),
        "state": state,
        "input": current.get("input", part.get("input")),
        # The list's reference form bounds or defers the output (tool_reference).
        "output": _bounded_tool_call_result(output) if context.bodies else output,
        **({"presentation": presentation} if presentation is not None else {}),
        **projected_timing_fields(part, current),
        **carried,
        **(
            {"error": str(part.get("text") or _ERROR_FALLBACK.get(state, "Tool failed"))}
            if failed
            else {}
        ),
        **({"error": MISSING_EXECUTION_OUTCOME} if state == "unknown" else {}),
    }


def _project_task(context: _TranscriptProjection, part: Mapping[str, Any], part_id: str) -> None:
    task_id = str(part.get("task_id") or part.get("handle_id") or part_id)
    context.tasks[task_id] = {
        "id": task_id,
        "session_id": context.session_id,
        "title": str(part.get("title") or part.get("run_label") or "Task"),
        "state": str(part.get("live_state") or "completed"),
        "detail": str(part.get("text") or ""),
    }


def _project_subagent(
    context: _TranscriptProjection, part: Mapping[str, Any], part_id: str
) -> None:
    subagent_id = str(part.get("handle_id") or part_id)
    metadata = _mapping(part.get("metadata"))
    link = context.subagent_links.get(subagent_id, {})
    child_session_id = str(part.get("child_session_id") or link.get("child_session_id") or "")
    agent_id = str(
        part.get("child_agent") or metadata.get("agent_id") or link.get("agent_id") or ""
    )
    result = str(metadata.get("output") or link.get("result") or "")
    summary = str(
        metadata.get("error_message")
        or metadata.get("summary")
        or metadata.get("error_reason")
        or metadata.get("error")
        or link.get("summary")
        or result
        or part.get("text")
        or ""
    )
    previous = context.subagents.get(subagent_id, {})
    task = str(
        link.get("task")
        or metadata.get("description")
        or previous.get("task")
        or metadata.get("question")
        or ("Description unavailable for this older task" if link else "")
    )
    context.subagents[subagent_id] = {
        **previous,
        "id": subagent_id,
        "session_id": context.session_id,
        **({"parent_run_id": str(context.wire["turn_id"])} if context.wire.get("turn_id") else {}),
        "title": str(part.get("run_label") or link.get("title") or agent_id or "Subagent"),
        "state": str(part.get("live_state") or part.get("status") or "completed"),
        **({"summary": summary} if summary else {}),
        **({"agent_id": agent_id} if agent_id else {}),
        **({"child_session_id": child_session_id} if child_session_id else {}),
        **({"task": task} if task else {}),
        **({"result": result} if result else {}),
        **(
            {"duration_ms": float(part["duration_ms"])}
            if isinstance(part.get("duration_ms"), int | float)
            else {}
        ),
    }


def subagent_from_part(part: Mapping[str, Any], session_id: str) -> dict[str, Any]:
    """Project a live handoff with the same semantics as its reconnect snapshot."""
    context = _TranscriptProjection(session_id=session_id, wire={}, subagent_links={})
    _project_subagent(context, part, str(part.get("id") or ""))
    return next(iter(context.subagents.values()))


def _project_artifact(
    context: _TranscriptProjection, part: Mapping[str, Any], part_id: str
) -> None:
    metadata = _mapping(part.get("metadata"))
    artifact_id_hint = str(metadata.get("artifact_id") or part.get("uri") or part_id)
    resolved_created_at = (
        context.artifact_created_at(artifact_id_hint)
        if context.artifact_created_at is not None and artifact_id_hint
        else None
    )
    created_at = str(context.wire.get("created_at") or utcnow_iso())
    artifact_id, entity = artifact_entity(
        part,
        part_id,
        session_id=context.session_id,
        created_at=created_at,
        artifact_created_at=resolved_created_at,
    )
    context.artifacts[artifact_id] = entity


_ENTITY_PROJECTORS: dict[str, _EntityProjector] = {
    "tool_call": _project_tool,
    "tool_result": _project_tool,
    "task": _project_task,
    "session_task": _project_task,
    "task_notification": _project_task,
    "expert_handoff": _project_subagent,
    "resource_link": _project_artifact,
}


def transcript_entities(
    messages: list[Any],
    session_id: str,
    *,
    subagent_links: Mapping[str, Mapping[str, Any]] | None = None,
    catalogs: "CatalogResolver | None" = None,
    active_message_ids: frozenset[str] | None = None,
    bodies: bool = True,
    artifact_created_at: Callable[[str], str | None] | None = None,
) -> dict[str, Any]:
    """Return a normalized transcript snapshot and its referenced entities.

    ``active_message_ids`` supplies authoritative runtime ownership when known;
    an empty set marks unfinished historical calls as Unknown, including when
    failed persistence left no terminal stop reason.

    ``bodies=False`` is the list page's form: a tool's larger output and
    presentation are named by reference (:mod:`.tool_reference`), not inlined.

    ``messages`` MUST arrive in ledger order (oldest first) and that order is
    PRESERVED. The projection used to re-sort by the ``created_at`` string, which
    made a wall-clock timestamp -- not the append order the server actually
    recorded -- decide the conversation's shape: two rows stamped in the same
    millisecond ordered arbitrarily, and a row with no ``created_at`` (defaulted
    to *now* by :func:`message_to_v3`) jumped to the end of the transcript.

    The synthetic ``child-relation`` rows are the one exception: they describe a
    child task the parent has not persisted a handoff part for, so they have no
    ledger position. They follow the real transcript, ordered among themselves by
    their link's ``created_at`` with insertion order as a stable tiebreak.
    """

    projected_messages: list[dict[str, Any]] = []
    child_relations: list[tuple[str, int, dict[str, Any]]] = []
    tools: dict[str, dict[str, Any]] = {}
    tasks: dict[str, dict[str, Any]] = {}
    subagents: dict[str, dict[str, Any]] = {}
    artifacts: dict[str, dict[str, Any]] = {}
    # (part recorded_at or its message created_at, arrival index, part). Callers
    # hand this function rows in their own order -- the v3 transcript route pages
    # newest-first -- but an A2UI fold is only correct in transcript order, so
    # the parts are re-sorted chronologically before they are folded.
    transcript_parts: list[tuple[str, int, Any]] = []

    for message in messages:
        wire = message.to_wire() if hasattr(message, "to_wire") else dict(message)
        projected = message_to_v3(wire)
        projected_messages.append(projected)
        context = _TranscriptProjection(
            session_id=session_id,
            wire=wire,
            subagent_links=subagent_links or {},
            active_message_ids=active_message_ids,
            bodies=bodies,
            artifact_created_at=artifact_created_at,
        )
        raw_parts = _list(wire.get("parts"))
        created_at = str(projected.get("created_at") or wire.get("created_at") or "")
        for raw_part in raw_parts:
            metadata = raw_part.get("metadata") if isinstance(raw_part, Mapping) else None
            recorded_at = str((metadata or {}).get("recorded_at") or created_at)
            transcript_parts.append((recorded_at, len(transcript_parts), raw_part))
        for part in raw_parts:
            if not isinstance(part, Mapping):
                continue
            part_id = str(part.get("id") or "")
            part_type = str(part.get("type") or "")
            projector = _ENTITY_PROJECTORS.get(part_type)
            if projector is not None:
                projector(context, part, part_id)

        if not bodies:
            message_id = str(wire.get("id") or "")
            raw_blocks = projected.get("blocks")
            if isinstance(raw_blocks, list):
                projected["blocks"] = [
                    injection_reference(block, message_id)
                    for block in dedup_v3_injection_blocks(raw_blocks)
                ]
            for tool_id, tool in context.tools.items():
                context.tools[tool_id] = tool_reference(tool, message_id)
        tools.update(context.tools)
        tasks.update(context.tasks)
        subagents.update(context.subagents)
        artifacts.update(context.artifacts)

    # A child task is an authoritative relation even when the parent has not yet
    # persisted an expert_handoff part (for example, while detached work is still
    # running).  Project that relation on the server so clients do not mint fake
    # messages, processes, or subagent entities from the sessions list.
    for subagent_id, link in (subagent_links or {}).items():
        if subagent_id in subagents:
            continue
        child_session_id = str(link.get("child_session_id") or "")
        agent_id = str(link.get("agent_id") or "")
        summary = str(link.get("summary") or link.get("result") or "")
        task = str(link.get("task") or "Description unavailable for this older task")
        result = str(link.get("result") or "")
        created_at = str(link.get("created_at") or utcnow_iso())
        subagents[subagent_id] = {
            "id": subagent_id,
            "session_id": session_id,
            **({"parent_run_id": str(link["parent_run_id"])} if link.get("parent_run_id") else {}),
            "title": str(link.get("title") or agent_id or "Subagent"),
            "state": str(link.get("state") or "interrupted"),
            **({"child_session_id": child_session_id} if child_session_id else {}),
            **({"agent_id": agent_id} if agent_id else {}),
            **({"summary": summary} if summary else {}),
            **({"task": task} if task else {}),
            **({"result": result} if result else {}),
            **(
                {"duration_ms": float(link["duration_ms"])}
                if isinstance(link.get("duration_ms"), int | float)
                else {}
            ),
        }
        child_relations.append(
            (
                created_at,
                len(child_relations),
                {
                    "id": f"child-relation:{subagent_id}",
                    "session_id": session_id,
                    **({"run_id": str(link["parent_run_id"])} if link.get("parent_run_id") else {}),
                    "role": "system",
                    "created_at": created_at,
                    "blocks": [
                        {
                            "id": f"child-relation-block:{subagent_id}",
                            "type": "subagent",
                            "subagent_id": subagent_id,
                        }
                    ],
                    "usage": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0},
                },
            )
        )

    child_relations.sort(key=lambda entry: (entry[0], entry[1]))
    projected_messages.extend(row for _created_at, _index, row in child_relations)

    transcript_parts.sort(key=lambda row: (row[0], row[1]))
    if catalogs is None:
        from clio_agent.gact.a2ui_catalogs.registry import CatalogRegistry  # noqa: PLC0415

        catalogs = CatalogRegistry()
    surface_records, a2ui_degradations = project_a2ui_parts(
        [row[2] for row in transcript_parts], session_id, catalogs=catalogs
    )
    surfaces = list(surface_records.values())
    surfaces.sort(key=lambda row: row.created_at)

    return {
        "messages": projected_messages,
        "tools": list(tools.values()),
        "tasks": list(tasks.values()),
        "subagents": list(subagents.values()),
        "artifacts": list(artifacts.values()),
        "surfaces": [surface.to_wire() for surface in surfaces],
        "a2ui_degradations": a2ui_degradations,
    }
