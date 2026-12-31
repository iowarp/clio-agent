"""Message / multimodal + ask-user helpers for the GACT server (#714).

Behavior-preserving extraction from :mod:`clio_agent.gact.app`. This module owns
the cohesive cluster that shapes a turn's *message I/O* — building transcript
parts, bridging image parts to native-vision model inputs, coercing/rendering
ask-user planner actions, and summarizing predictions/subagent inputs for the
trace. It is the single source of truth for:

* **Multimodal message parts** — whether an agent's ``forward`` accepts native
  inputs, assembling transcript parts for a user
  turn while preserving image parts (:func:`_user_message_parts`), bounded
  image-part metadata for logging without raw base64
  (:func:`_image_part_summaries`), and converting GACT image parts to DSPy image
  inputs (:func:`_dspy_images_from_parts`, :func:`_dspy_files_from_parts`).
* **Ask-user planner actions** — extracting an ask-user action from a prediction
  (:func:`_coerce_ask_user_action`), turning it into typed question options
  (:func:`_ask_user_options_from_action`), and rendering an answered question
  back into resume text (:func:`_ask_user_resume_text`).
* **Trace summaries** — the routing/predict trace payload for a prediction
  (:func:`_prediction_summary`) and a human-readable rendering of a materialized
  subagent input (:func:`_format_subagent_input`).

The module imports stdlib, the runtime id primitive, the shared wire coercer,
and the GACT message/question types. ``dspy`` is imported lazily inside
:func:`_dspy_images_from_parts` to keep this module free of any heavy engine
import at module top. It never imports :mod:`clio_agent.gact.app`.
"""

from __future__ import annotations

import base64
import inspect
import json
import logging
from collections.abc import Mapping
from typing import Any

from fastapi import HTTPException

from clio_agent.gact.native_delivery_outcome import (
    NATIVE_ATTACHMENT_SKIP_REASONS,
    note_delivery_outcome,
)
from clio_agent.gact.runtime.globals import _new_part_id
from clio_agent.gact.types import (
    ErrorEnvelope,
    ErrorInfo,
    Message,
    Part,
    UserQuestion,
    UserQuestionOption,
)
from clio_agent.hooks.defer import HOOK_DEFER_RESUME_META
from clio_agent.providers.native_attachment_bounds import (
    NativeAttachmentTooLargeError,
    check_block_bytes,
)
from clio_agent.tools.mcp_runtime import wire_value

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------------- #
# Reserved client-metadata keys (#1057 B2)                                   #
# ------------------------------------------------------------------------- #

# Internal turn-control metadata keys that server-side producers stamp on a
# staged/resumed/steered message to drive privileged turn behaviour (skip a
# just-approved hook, redrive a deferred stop, resume a plan-exit, mark a turn
# synthetic/scheduled, ...). A client message body must NEVER be allowed to carry
# any of these: a smuggled ``hook_defer_resume`` bypasses the UserPromptSubmit
# hook outright (the B2 blocker), and the rest are equivalent privilege-escalation
# vectors. The POST /messages ingest rejects (never strips — stripping is silent
# coercion) any client metadata intersecting this set with a typed 400.
#
# Each literal names the OWNER module that legitimately produces it; the one
# defined owner constant (``HOOK_DEFER_RESUME_META``) is imported rather than
# duplicated. Keys marked "P4" are forward-compat reservations for the loop/goal
# merge (feat/p4-loop-goal-cron) so a client can never race the feature in.
RESERVED_CLIENT_METADATA_KEYS: frozenset[str] = frozenset(
    {
        HOOK_DEFER_RESUME_META,  # hooks/defer.py — UserPromptSubmit resume once-gate
        "retry_attempt_id",  # routes/sessions.py — retry staging
        "ask_user_resume",  # routes/sessions.py — ask-user answer fold
        "hook_prompt",  # hooks/user_prompt.py — what the hooks made of the message
        "plugin_follow_up",  # hooks/turn_settled.py — a plugin started the turn
        "plugin_turns",  # hooks/turn_settled.py — how many turns in a row plugins started
        "question_id",  # plan_mode.py / hooks/defer.py — pending-question join key
        "plan_exit_resume",  # plan_mode.py — plan-exit approval resume
        "plan_exit_result",  # plan_mode.py — plan-exit outcome
        "plan_exit_mode",  # plan_mode.py — approved plan-exit mode
        "plan_exit_context_cleared",  # plan_mode.py — plan-exit context-clear marker
        "output_request",  # agents/typed_output.py — the message's typed-result schema
        "output_correction",  # agents/typed_output.py — an agent sent back for its output
        "traceparent",  # run_trace.py — the trace of the program that sent the message
        "steer_requested",  # agents/typed_output.py — sent to add to the running turn
        "plan_reminder",  # plan_reminder.py — open-plan reminder at turn end
        "stop_defer_redrive",  # hooks/defer.py — Stop-defer redrive
        "recipient_input",  # derived from confirmed Core input; never a client claim
        "external_command_receipt",  # trusted command dispatch, not a client assertion
        "goal_redrive",  # goal.py (P4) — goal redrive
        "goal_id",  # goal.py (P4)
        "goal_iters",  # goal.py (P4)
        "goal_reason",  # goal.py (P4)
        "mid_turn_steer",  # loop_inbox.py — mid-turn steer marker
        "steer_delivery",  # steer_delivery.py — recorded iteration boundary
        "scheduled",  # app.py — scheduler-fired turn marker
        "schedule_id",  # app.py — scheduler-fired turn id
        "loop_id",  # scheduler_runtime.py — monitoring wake identity
        "mcp_app",  # authenticated MCP App context/attribution is server-owned
        "task_completion_wake",  # historical internal marker remains forbidden to clients
        "synthetic",  # compaction/catalog — server-synthesized message marker
    }
)


def reserved_metadata_keys(metadata: Mapping[str, Any] | None) -> list[str]:
    """Return the sorted reserved control keys a client metadata mapping carries.

    Args:
        metadata: The client-supplied per-message metadata (may be ``None``).

    Returns:
        The sorted list of keys in ``metadata`` that intersect
        :data:`RESERVED_CLIENT_METADATA_KEYS`; empty when the mapping is benign.
    """

    if not metadata:
        return []
    return sorted(RESERVED_CLIENT_METADATA_KEYS.intersection(metadata))


def raise_on_reserved_metadata(session_id: str, metadata: Mapping[str, Any] | None) -> None:
    """Reject client metadata that carries a reserved internal turn-control key.

    The single typed-rejection chokepoint shared by every client-writable message
    ingest (POST ``/messages`` and the ``/retry`` sibling): a smuggled
    ``hook_defer_resume`` (or any :data:`RESERVED_CLIENT_METADATA_KEYS` member) would
    ride the client mapping onto the staged ``user_msg.metadata`` the UserPromptSubmit
    hook reads, bypassing governance (the B2 blocker). The mapping is rejected, never
    stripped — stripping is silent coercion.

    Args:
        session_id: The session the ingest targets; echoed in the error detail.
        metadata: The client-supplied per-message metadata (may be ``None``).

    Raises:
        HTTPException: 400 ``reserved_metadata_key`` naming the offending keys when
            ``metadata`` intersects :data:`RESERVED_CLIENT_METADATA_KEYS`.
    """

    offending = reserved_metadata_keys(metadata)
    if not offending:
        return
    raise HTTPException(
        status_code=400,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="reserved_metadata_key",
                message=(
                    "request metadata carried reserved internal control "
                    f"key(s): {', '.join(offending)}"
                ),
                details={"session_id": session_id, "reserved_keys": offending},
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )


# ------------------------------------------------------------------------- #
# Trace summaries                                                            #
# ------------------------------------------------------------------------- #


def _prediction_summary(pred: Any) -> dict[str, Any]:
    summary = {
        "selected_expert": str(getattr(pred, "selected_expert", "") or ""),
        "route_source": str(getattr(pred, "route_source", "") or ""),
        "route_reason": str(
            getattr(pred, "route_reason", "") or getattr(pred, "routing_rationale", "") or ""
        ),
        "answer": str(getattr(pred, "answer", "") or ""),
        "expert_handoffs": wire_value(
            getattr(pred, "expert_handoffs", None) or [], mode="gact_runtime"
        ),
        "tools_called": wire_value(getattr(pred, "tools_called", None) or [], mode="gact_runtime"),
        "error_info": wire_value(getattr(pred, "error_info", None), mode="gact_runtime"),
    }
    # Full capture (durable trace): a ChainOfThought prediction's reasoning. It is
    # in SENSITIVE_KEYS, so the SSE projection strips it while the canonical trace
    # keeps it. Only attached when present to keep the payloads lean.
    reasoning = getattr(pred, "reasoning", None)
    if reasoning:
        summary["reasoning"] = str(reasoning)
    outcome = getattr(pred, "outcome", None)
    if isinstance(outcome, str) and outcome:
        summary["outcome"] = outcome
    return summary


def _format_subagent_input(spawn_input: Any) -> str:
    """Format a materialized nanoagent input without a raw Python-dict look."""

    if isinstance(spawn_input, str):
        return spawn_input
    try:
        return "Subagent input:\n" + json.dumps(spawn_input, indent=2, sort_keys=True)
    except (TypeError, ValueError):
        return f"Subagent input:\n{spawn_input}"


# ------------------------------------------------------------------------- #
# Ask-user planner actions                                                  #
# ------------------------------------------------------------------------- #


def _coerce_ask_user_action(pred: Any) -> dict[str, Any]:
    """Extract an ask-user planner action from a prediction-like object."""

    candidates = [
        getattr(pred, "ask_user", None),
        getattr(pred, "user_question", None),
        getattr(pred, "action", None),
    ]
    action_json = getattr(pred, "action_json", None)
    if isinstance(action_json, str) and action_json.strip():
        try:
            candidates.append(json.loads(action_json))
        except json.JSONDecodeError:
            pass
    for raw in candidates:
        if raw is None:
            continue
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                continue
        if not isinstance(raw, Mapping):
            continue
        action = str(raw.get("action") or raw.get("type") or "").strip().lower()
        if action and action not in {"ask_user", "question", "user_question"}:
            continue
        question = str(raw.get("question") or raw.get("prompt") or "").strip()
        if not question:
            continue
        choices_raw = raw.get("choices") or raw.get("options") or []
        choices = choices_raw if isinstance(choices_raw, list) else []
        return {
            "question": question,
            "choices": [c for c in choices if isinstance(c, Mapping)],
            "allow_freeform": bool(raw.get("allow_freeform", True)),
            "kind": str(raw.get("kind") or "").strip(),
            "reason": str(raw.get("reason") or raw.get("category") or "").strip(),
            "caller": raw.get("caller") if isinstance(raw.get("caller"), Mapping) else {},
            "metadata": raw.get("metadata") if isinstance(raw.get("metadata"), Mapping) else {},
        }
    return {}


def _ask_user_options_from_action(action: Mapping[str, Any]) -> list[UserQuestionOption]:
    options: list[UserQuestionOption] = []
    for idx, choice in enumerate(action.get("choices", []) or []):
        if not isinstance(choice, Mapping):
            continue
        label = str(choice.get("label") or choice.get("title") or choice.get("id") or "").strip()
        value = str(choice.get("value") or choice.get("id") or label).strip()
        description = str(choice.get("description") or "").strip()
        if not label:
            continue
        options.append(
            UserQuestionOption(
                label=label,
                value=value or f"choice_{idx + 1}",
                description=description,
            )
        )
    return options


def _ask_user_resume_text(question: UserQuestion) -> str:
    selected = ", ".join(question.selected_options)
    answer = question.answer.strip()
    lines = [
        "[Answer to agent question]",
        f"Question: {question.prompt}",
    ]
    if selected:
        lines.append(f"Selected option(s): {selected}")
    if answer:
        lines.append(f"Answer: {answer}")
    return "\n".join(lines)


# ------------------------------------------------------------------------- #
# Multimodal message parts                                                  #
# ------------------------------------------------------------------------- #


def _agent_accepts_images(agent: Any) -> bool:
    """Return whether agent.forward can receive native image inputs.

    #1334: resolve ``forward`` STATICALLY. ``dspy.Module.__getattribute__`` intercepts
    exactly this attribute name and runs ``inspect.stack()`` (its "don't call forward
    directly" check) — an O(frames) walk that reads and ``realpath``s every frame's source
    file. Under uvicorn's deep loop stack the live #1334 legs measured 0.6-2.5 s for that
    ONE getattr, on the server loop, right before the stream opens (plus a bogus DSPy
    warning). ``getattr_static`` skips ``__getattribute__`` entirely; an object that only
    exposes ``forward`` dynamically (``__getattr__``) still resolves through the fallback,
    so the predicate's answer is unchanged for every agent shape.
    """

    try:
        forward: Any = inspect.getattr_static(agent, "forward")
    except AttributeError:
        forward = getattr(agent, "forward", None)
    if isinstance(forward, (staticmethod, classmethod)):
        forward = forward.__func__
    if not callable(forward):
        return False
    try:
        params = inspect.signature(forward).parameters
    except (TypeError, ValueError):
        return False
    if "images" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _user_message_parts(
    *,
    request_parts: list[Part],
    user_text: str,
) -> list[Part]:
    """Return transcript parts for a user turn, preserving typed user parts."""

    if not request_parts:
        return [Part(id=_new_part_id(), type="text", text=user_text)]
    parts: list[Part] = []
    has_text = False
    for part in request_parts:
        if part.type not in {
            "text",
            "image",
            "artifact_review",
            "resource_ref",
            "context_ref",
            "comment_session",
            "summon",
        }:
            continue
        metadata = dict(part.metadata)
        if part.type == "image":
            metadata.setdefault("clio_multimodal", "preserved")
        copied = part.model_copy(
            update={
                "id": part.id or _new_part_id(),
                "metadata": metadata,
            }
        )
        if copied.type == "text" and copied.text:
            has_text = True
        parts.append(copied)
    if not has_text and user_text:
        parts.insert(0, Part(id=_new_part_id(), type="text", text=user_text))
    return parts or [Part(id=_new_part_id(), type="text", text=user_text)]


def _image_part_summaries(parts: list[Part]) -> list[dict[str, Any]]:
    """Return bounded metadata for image parts without logging raw base64."""

    rows: list[dict[str, Any]] = []
    for index, part in enumerate(parts):
        if part.type != "image":
            continue
        rows.append(
            {
                "index": index,
                "id": part.id,
                "media_type": part.media_type or part.metadata.get("media_type", ""),
                "has_data": bool(part.data),
                "data_length": len(part.data or ""),
                "url": part.url,
                "metadata": {
                    key: value
                    for key, value in part.metadata.items()
                    if key not in {"data", "base64", "file"}
                },
            }
        )
    return rows


def _resource_attachment_reason(
    part: Part, *, app: Any | None, workspace_id: str, expected: str
) -> tuple[Any, str]:
    """Return ``(record, reason)`` for one native-planned resource attachment.

    ``reason`` is empty exactly when the record is eligible; otherwise it is a
    typed code from :data:`NATIVE_ATTACHMENT_SKIP_REASONS` naming which of the
    eligibility conditions failed. The two attach helpers used to return ``None``
    on five distinct conditions with no reason at all, so a resource the user
    attached could simply not arrive with nothing anywhere saying why.

    Args:
        part: The ``resource_ref`` part being attached.
        app: The GACT app owning the resource store (``None`` outside a turn).
        workspace_id: The session's workspace.
        expected: ``"image/"`` (prefix match) or an exact media type.
    """

    delivery = part.metadata.get("delivery")
    representation = str(delivery.get("representation") or "") if isinstance(delivery, dict) else ""
    if representation != "native":
        return None, "delivery_not_native"
    if app is None or not workspace_id:
        return None, "no_workspace_context"
    record = app.state.resource_store.get(workspace_id, part.resource_id)
    if record is None:
        return None, "resource_missing"
    if str(record.revision) != str(part.resource_revision):
        return record, "resource_revision_mismatch"
    if record.state != "ready":
        return record, "resource_not_ready"
    matches = (
        record.detected_mime.startswith(expected)
        if expected.endswith("/")
        else record.detected_mime == expected
    )
    if not matches:
        return record, "resource_media_type_mismatch"
    try:
        check_block_bytes(
            "image" if expected.endswith("/") else "document",
            int(record.received_size or 0),
            label=record.name,
        )
    except NativeAttachmentTooLargeError:
        # Checked against the RECORDED size, before the file is read and
        # base64-expanded: an oversized attachment costs neither the read nor the
        # 1.33x expansion nor a doomed provider round-trip.
        return record, "resource_over_attachment_bound"
    return record, ""


def _attach_outcome(
    app: Any | None,
    part: Part,
    reason: str,
    *,
    kind: str,
    record: Any = None,
) -> None:
    """Record why one planned native attachment did not ride the request.

    A plan that says ``native`` is a promise the ledger later reports as
    delivered. When the attach step declines, the delivery record must learn the
    reason instead of quietly disagreeing with the plan.
    """

    if not reason or app is None:
        return
    note_delivery_outcome(
        app,
        resource_id=part.resource_id,
        revision=str(part.resource_revision),
        kind=kind,
        reason=reason,
        detail=NATIVE_ATTACHMENT_SKIP_REASONS.get(reason, ""),
        resource_name=getattr(record, "name", "") or part.name or "",
    )


def _resource_ref_image(part: Part, *, app: Any | None, workspace_id: str) -> Any | None:
    """Return the DSPy image for a resource whose delivery plan chose ``native``."""

    record, reason = _resource_attachment_reason(
        part, app=app, workspace_id=workspace_id, expected="image/"
    )
    if reason:
        _attach_outcome(app, part, reason, kind="image", record=record)
        return None
    import dspy  # noqa: PLC0415

    original = app.state.resource_store.content_path(record).read_bytes()  # type: ignore[union-attr]
    encoded = base64.b64encode(original).decode("ascii")
    return dspy.Image(f"data:{record.detected_mime};base64,{encoded}")


def _resource_ref_file(part: Part, *, app: Any | None, workspace_id: str) -> Any | None:
    """Return a DSPy PDF for a resource whose delivery plan chose ``native``."""

    record, reason = _resource_attachment_reason(
        part, app=app, workspace_id=workspace_id, expected="application/pdf"
    )
    if reason:
        _attach_outcome(app, part, reason, kind="document", record=record)
        return None
    import dspy  # noqa: PLC0415

    original = app.state.resource_store.content_path(record).read_bytes()  # type: ignore[union-attr]
    return dspy.File.from_bytes(
        original,
        filename=record.name,
        mime_type=record.detected_mime,
    )


def _dspy_images_from_parts(
    parts: list[Part],
    *,
    app: Any | None = None,
    workspace_id: str = "",
) -> list[Any]:
    """Convert native-planned GACT image parts and resources to DSPy images.

    ``resource_ref`` is the normal upload contract. Its immutable original is
    eligible only when delivery planning explicitly selected ``native`` from a
    live provider handshake; text-only or unknown models therefore keep using
    bounded resource tools and never receive image bytes optimistically.
    """

    images: list[Any] = []
    for part in parts:
        if part.type == "resource_ref":
            resource_image = _resource_ref_image(part, app=app, workspace_id=workspace_id)
            if resource_image is not None:
                images.append(resource_image)
            continue
        if part.type != "image":
            continue
        try:
            import dspy  # noqa: PLC0415

            if part.url:
                images.append(dspy.Image(part.url))
                continue
            if part.data:
                data = part.data
                if data.startswith("data:"):
                    images.append(dspy.Image(data))
                    continue
                media_type = part.media_type or part.metadata.get("media_type") or "image/png"
                images.append(dspy.Image(f"data:{media_type};base64,{data}"))
        except Exception as exc:  # noqa: BLE001 - typed below, never a silent drop
            # An INLINE image part has no delivery record to stamp (only uploaded
            # resources are planned), so the typed reason lands in the log rather
            # than the ledger -- but it lands.
            logger.warning(
                "dropped an inline image part reason=image_part_undecodable part_id=%s error=%r",
                part.id,
                exc,
            )
            continue
    return images


def _dspy_files_from_parts(
    parts: list[Part],
    *,
    app: Any | None = None,
    workspace_id: str = "",
) -> list[Any]:
    """Convert native-planned immutable PDF resources to DSPy file inputs.

    A PDF reaches the model only when the resource delivery planner selected
    ``native`` from a live provider handshake. Other documents stay on the
    existing structured-conversion and bounded-tool paths.
    """

    files: list[Any] = []
    for part in parts:
        if part.type != "resource_ref":
            continue
        resource_file = _resource_ref_file(part, app=app, workspace_id=workspace_id)
        if resource_file is not None:
            files.append(resource_file)
    return files


def queued_user_input(
    app: Any, session_id: str, payload: dict[str, Any], *, joins_turn: bool = False
) -> dict[str, Any]:
    """Render retained typed human input, including native media, before input commitment.

    ``joins_turn``: it is read by a turn that runs already, so what hooks added to it comes with
    it. The turn a message starts has that as an addition of its own; an agent outside CLIO has
    no other way to read it.
    """
    from dspy.lm15 import Message as ModelMessage
    from dspy.lm15 import TextPart

    from clio_agent.gact.agents.clio_react import _media_part
    from clio_agent.gact.agents.clio_react_record import user_to_record
    from clio_agent.gact.context_reference_delivery import enrich_with_context_references
    from clio_agent.gact.resource_enrichment import enrich_with_workspace_resources

    message = Message.model_validate(payload["message"])
    session = app.state.sessions.get(session_id)
    if session is None or message.session_id != session_id or message.role != "user":
        raise ValueError("Queued human input belongs to another session or role")
    parts = list(message.parts)
    text = payload.get("model_text", payload.get("text", ""))
    if not isinstance(text, str):
        raise ValueError("Queued model text must be a string")
    if any(part.type == "context_ref" for part in parts):
        text = enrich_with_context_references(app, session_id, payload.get("text", ""), message)
    text = enrich_with_workspace_resources(app, session_id, text, message)
    peers = getattr(app.state, "external_agents", None)
    if joins_turn or (peers is not None and peers.is_external_session(session_id)):
        from clio_agent.gact.injection_parts import emit_injection
        from clio_agent.hooks.user_prompt import Judged
        from clio_agent.injections.marks import said_by
        from clio_agent.tools.harness_notes import HOOK_MARKER

        judged = Judged.of(message.metadata)
        if judged is not None and judged.context:
            added = f"{HOOK_MARKER}{judged.context}"
            text = f"{text}\n\n{added}"
            emit_injection("hook", said_by(added, judged.context_by))
    media = [
        *_dspy_images_from_parts(parts, app=app, workspace_id=session.workspace_id),
        *_dspy_files_from_parts(parts, app=app, workspace_id=session.workspace_id),
    ]
    return user_to_record(
        ModelMessage(
            role="user", parts=(TextPart(text=text), *(_media_part(item) for item in media))
        )
    )
