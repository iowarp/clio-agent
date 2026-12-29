"""What an ACP program reports of a turn, and what it asks permission for."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from typing import Any

from clio_agent.gact.code_task_context import peer_approval_scope
from clio_agent.gact.external_agents.acp_connection import deep_merge, public_options
from clio_agent.gact.external_agents.acp_paths import PathMapper
from clio_agent.gact.external_agents.acp_turn import AcpSession
from clio_agent.gact.external_agents.permission_relay import select_permission_outcome
from clio_agent.gact.external_agents.settings import replace_settings_state
from clio_agent.gact.external_agents.tool_presentation import TERMINAL_TOOL_STATUSES
from clio_agent.gact.external_agents.types import ExternalAgentError, as_mapping

logger = logging.getLogger(__name__)

_CANCELLED = {"outcome": {"outcome": "cancelled"}}


def _content_text(content: Mapping[str, Any]) -> str:
    """What a content block of a message says, for a transcript that holds text."""
    kind = content.get("type")
    if kind == "resource_link":
        uri = str(content.get("uri") or "")
        return f"[{content.get('title') or content.get('name') or uri}]({uri})"
    if kind == "resource":
        resource = as_mapping(content.get("resource"))
        return str(resource.get("text") or f"[Attached: {resource.get('uri')}]")
    if kind in ("image", "audio"):
        return f"[{str(kind).capitalize()} not shown: {content.get('mimeType')}]"
    return str(content.get("text") or "")


def apply_update(
    agent_id: str, paths: PathMapper, rec: AcpSession, update: Mapping[str, Any]
) -> None:
    """Take in one update of the session, in the form it has on the wire."""
    session_id = rec.session_id
    kind = str(update.get("sessionUpdate") or "").strip()

    if kind == "config_option_update":
        new_state = replace_settings_state(
            protocol="acp",
            agent_id=agent_id,
            session_id=session_id,
            raw_options=public_options(update["configOptions"], rec.launch_metadata),
            editable=True,
        )
        rec.settings = new_state
        cb = (rec.active_turn.on_settings if rec.active_turn else None) or rec.on_settings
        if cb is not None:
            cb(new_state)
        return

    turn = rec.active_turn
    if turn is None:
        return

    if kind in ("agent_message_chunk", "agent_thought_chunk"):
        text = _content_text(as_mapping(update.get("content")))
        if text:
            turn.append_text(
                "text" if kind == "agent_message_chunk" else "reasoning",
                text,
                str(update.get("messageId") or ""),
            )
    elif kind == "notice":
        if turn.on_event:
            turn.on_event({"type": "notice", "turn_id": turn.turn_id, "update": dict(update)})
    elif kind in ("tool_call", "tool_call_update"):
        call_id = str(update.get("toolCallId") or "").strip()
        if not call_id:
            return
        existing: dict[str, Any] = dict(turn.tool_calls.get(call_id) or {"toolCallId": call_id})
        for field_name in ("name", "title", "kind", "status"):
            value = update.get(field_name)
            if isinstance(value, str) and value.strip():
                if field_name == "status" and existing.get("status") in TERMINAL_TOOL_STATUSES:
                    existing["peer_status"] = update[field_name]
                    continue
                existing[field_name] = value
        # ACP: an update replaces a field. A program that sends only what is new says so.
        adds = as_mapping(as_mapping(update.get("_meta")).get("clio")).get("adds") is True
        unmapped_error = ""
        for structured_field in ("rawInput", "rawOutput", "content"):
            if structured_field in update and update[structured_field] is not None:
                try:
                    mapped = paths.payload(
                        update[structured_field], route=rec.route, distro=rec.distro
                    )
                    if adds and structured_field == "rawInput" and isinstance(mapped, Mapping):
                        mapped = deep_merge(dict(as_mapping(existing.get("rawInput"))), mapped)
                    if adds and structured_field == "content" and isinstance(mapped, list):
                        prior = existing.get("content")
                        if (
                            isinstance(prior, list)
                            and existing.get("status") not in TERMINAL_TOOL_STATUSES
                        ):
                            mapped = [*prior, *mapped]
                    existing[structured_field] = mapped
                except ExternalAgentError as exc:
                    unmapped_error = str(exc)
                    logger.warning(
                        "acp_unmapped_guest_path session=%s call_id=%s field=%s error=%s",
                        session_id,
                        call_id,
                        structured_field,
                        exc,
                    )
        if "locations" in update and update["locations"] is not None:
            try:
                existing["locations"] = paths.locations(
                    update["locations"], route=rec.route, distro=rec.distro
                )
            except ExternalAgentError as exc:
                unmapped_error = str(exc)
                logger.warning(
                    "acp_unmapped_guest_path session=%s call_id=%s field=locations error=%s",
                    session_id,
                    call_id,
                    exc,
                )
        if unmapped_error:
            existing["_unmapped_guest_path_error"] = unmapped_error
        turn.record_tool(existing)
    elif kind == "usage_update":
        # In Code this notification is context occupancy, not provider consumption.
        if not rec.direct_route:
            turn.usage = dict(update)
        if turn.on_event is not None:
            turn.on_event({"type": "usage", "turn_id": turn.turn_id, "usage": dict(update)})
    elif kind in ("plan", "current_mode_update", "available_commands_update"):
        if turn.on_event is not None:
            turn.on_event({"type": kind, "turn_id": turn.turn_id, "update": dict(update)})


async def ask_permission(
    paths: PathMapper,
    rec: AcpSession | None,
    params: Mapping[str, Any],
    withdrawn: threading.Event,
) -> Mapping[str, Any]:
    """Have the turn's owner decide a permission request.

    Args:
        paths: How the program's paths read on this machine.
        rec: Its session, if there is still one.
        params: The request, in the form it has on the wire.
        withdrawn: Set when the program no longer wants the answer.

    Returns:
        The answer, in the form it has on the wire.
    """
    turn = rec.active_turn if rec is not None else None
    if (
        rec is None
        or turn is None
        or turn.cancelled
        or turn.on_permission is None
        or params["sessionId"] != rec.remote_session_id
    ):
        return _CANCELLED
    session_id = rec.session_id
    mapped = dict(params)
    tc = as_mapping(params.get("toolCall"))
    call_id = str(tc.get("toolCallId") or "").strip()
    stored = turn.tool_calls.get(call_id) if call_id else None

    # Merge incoming request fields over the previously reported (and already host-mapped)
    # tool call so ID-only permission requests retain their kind, title, locations, and rawInput
    # without ever double-mapping guest paths.
    merged_tc: dict[str, Any] = (
        {k: v for k, v in stored.items() if k != "presentation"} if stored else {}
    )
    if call_id:
        merged_tc["toolCallId"] = call_id
    for scalar_field in ("name", "title", "kind", "status"):
        val = tc.get(scalar_field)
        if val is not None and (not isinstance(val, str) or val.strip()):
            merged_tc[scalar_field] = val

    unmapped_err = str(merged_tc.pop("_unmapped_guest_path_error", "") or "")
    if not unmapped_err and tc:
        try:
            if "locations" in tc and tc["locations"] is not None:
                merged_tc["locations"] = paths.locations(
                    tc.get("locations"), route=rec.route, distro=rec.distro
                )
            for structured_field in ("rawInput", "rawOutput", "content"):
                if structured_field in tc and tc[structured_field] is not None:
                    mapped_val = paths.payload(
                        tc[structured_field], route=rec.route, distro=rec.distro
                    )
                    if isinstance(mapped_val, Mapping) and isinstance(
                        merged_tc.get(structured_field), Mapping
                    ):
                        merged_tc[structured_field] = deep_merge(
                            dict(merged_tc[structured_field]), mapped_val
                        )
                    else:
                        merged_tc[structured_field] = mapped_val
        except ExternalAgentError as exc:
            unmapped_err = str(exc)

    # A permission can name the requested access rather than the operation.
    # Keep its raw title for the gate, not as a rename of the same tool call.
    operation = dict(merged_tc)
    if (
        stored
        and stored.get("title")
        and all(stored.get(key) == merged_tc.get(key) for key in ("name", "kind"))
    ):
        operation["title"] = stored["title"]

    def _record_declined(reason_code: str, notice_text: str) -> None:
        if not call_id:
            return
        entry = {**turn.tool_calls.get(call_id, {}), **operation}
        entry["toolCallId"] = call_id
        entry["status"] = "denied"
        entry["error"] = notice_text
        entry["declined_reason"] = reason_code
        turn.record_tool(entry)

    if unmapped_err:
        logger.warning(
            "acp_permission_declined_unmapped_guest_path session=%s call_id=%s error=%s",
            session_id,
            call_id,
            unmapped_err,
        )
        notice = (
            "Declined external tool call because a guest path could not be translated "
            f"to a host path: {unmapped_err}"
        )
        _record_declined("unmapped_guest_path", notice)
        if turn.on_event is not None:
            kind_name = str(merged_tc.get("kind") or "other").strip().lower() or "other"
            turn.on_event(
                {
                    "type": "permission_declined",
                    "turn_id": turn.turn_id,
                    "tool_call_id": call_id,
                    "tool_name": f"external_{kind_name}",
                    "title": str(merged_tc.get("title") or kind_name),
                    "reason": "unmapped_guest_path",
                    "message": notice,
                }
            )
        return select_permission_outcome(params, action="deny")

    if merged_tc:
        mapped["toolCall"] = {**merged_tc, "tool_title": operation.get("title")}
        if call_id:
            turn.record_tool(operation)
    turn.approvals.add(withdrawn)
    try:
        with peer_approval_scope(withdrawn):
            raw_outcome = await turn.on_permission(session_id, mapped)
    finally:
        turn.approvals.discard(withdrawn)
    if rec.active_turn is not turn or turn.cancelled or withdrawn.is_set():
        return _CANCELLED
    if isinstance(raw_outcome, Mapping):
        outcome_out = dict(raw_outcome)
        declined = outcome_out.pop("_clio_declined", None)
        if isinstance(declined, Mapping):
            _record_declined(
                str(declined.get("reason") or "permission_declined"),
                str(declined.get("message") or "Permission declined"),
            )
        return outcome_out
    return raw_outcome
