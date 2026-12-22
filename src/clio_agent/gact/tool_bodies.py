"""Tool bodies and media the transcript list names by reference.

The list page (``GET /v1/sessions/{sid}/messages``, GACT 0.3) carries a tool's
header and names a larger body by reference (``protocol/v3/tool_reference.py``).
These read one message's named calls whole, joined to their execution tasks
(the only place a task's recorded result is read for the transcript), and serve
a media block's bytes from the result content block that holds them. Both run
off the event loop and read only the message that holds the call.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from typing import Any, Optional

from clio_agent.gact.protocol.v3.message import _project_tool, _TranscriptProjection
from clio_agent.gact.tool_result_presentation import media_content, recorded_presentation
from clio_agent.gact.transcript_pages import read_tool_message
from clio_agent.gact.types import Message

#: Calls one body request may name.
MAX_TOOL_BODIES = 100


class ToolMediaNotFound(LookupError):
    """The session holds no such media block."""


def tool_entities(
    message: Message,
    session_id: str,
    call_ids: set[str],
    *,
    active_message_ids: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """The whole rows of the named tool calls of one message, as the transcript
    projects them: what the list page's reference form defers."""

    context = _TranscriptProjection(
        session_id=session_id,
        wire=message.model_dump(exclude_none=True, exclude={"parts"}),
        subagent_links={},
        active_message_ids=active_message_ids,
    )
    for part in message.parts:
        if part.type in {"tool_call", "tool_result"} and (part.call_id or part.id) in call_ids:
            _project_tool(context, part.to_wire(), part.id)
    return list(context.tools.values())


def _holding_message(
    app: Any, session_id: str, call_id: str, message_id: str, live: Optional[Message]
) -> Optional[Message]:
    if live is not None and (not message_id or live.id == message_id):
        if any(part.call_id == call_id for part in live.parts):
            return live
    message = read_tool_message(app, session_id, call_id, message_id)
    if message is None and message_id:
        message = read_tool_message(app, session_id, call_id)
    return message


def tool_bodies(
    app: Any,
    session_id: str,
    call_ids: list[str],
    *,
    message_id: str = "",
    live: Optional[Message] = None,
    active_message_ids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """The whole rows of the named calls, as the transcript projected them before
    the list deferred them; ``missing`` names calls the session does not hold."""

    from clio_agent.gact.permission_delivery import overlay_waiting_calls  # noqa: PLC0415
    from clio_agent.gact.tool_execution_projection import join_task_executions  # noqa: PLC0415

    remaining = set(call_ids)
    rows: list[dict[str, Any]] = []
    for call_id in call_ids:
        if call_id not in remaining:
            continue  # projected with an earlier call of the same message
        message = _holding_message(app, session_id, call_id, message_id, live)
        if message is None:
            continue
        projected = tool_entities(
            message, session_id, remaining, active_message_ids=active_message_ids
        )
        remaining -= {str(row["id"]) for row in projected}
        rows.extend(projected)
    rows = join_task_executions(app, session_id, rows)
    known = {str(row["id"]) for row in rows}
    rows = [row for row in overlay_waiting_calls(app, session_id, rows) if row["id"] in known]
    return {"tools": rows, "missing": [call_id for call_id in call_ids if call_id in remaining]}


def tool_media(
    app: Any,
    session_id: str,
    call_id: str,
    block_id: str,
    *,
    message_id: str = "",
    result_sha256: str | None = None,
    live: Optional[Message] = None,
) -> tuple[bytes, str]:
    """``(bytes, media type)`` of one media block of a call's result.

    Raises :class:`ToolMediaNotFound`, or ``ValueError`` when ``result_sha256``
    names a task result that has since changed.
    """

    message = _holding_message(app, session_id, call_id, message_id, live)
    parts = [
        part for part in (message.parts if message is not None else []) if part.call_id == call_id
    ]
    call = next((part for part in parts if part.type == "tool_call"), None)
    found: tuple[str, str] | None = None
    if block_id.startswith("task-result-"):
        from clio_agent.gact.tool_execution_projection import execution_media  # noqa: PLC0415

        source = call or next(iter(parts), None)
        if source is not None:
            found = execution_media(
                app,
                session_id,
                call_id,
                source.tool_name or "",
                source.input,
                block_id.removeprefix("task-result-"),
                result_sha256=result_sha256,
            )
    else:
        arguments = call.input if call is not None else None
        for part in reversed([part for part in parts if part.type == "tool_result"]):
            presentation = recorded_presentation(part.model_dump(), arguments)
            retained = part.metadata.get("result")
            for content in (
                part.content_blocks,
                retained.get("content") if isinstance(retained, Mapping) else None,
            ):
                found = media_content(presentation, content, block_id)
                if found is not None:
                    break
            if found is not None:
                break
    if found is None:
        raise ToolMediaNotFound(block_id)
    media_type, data = found
    try:
        return base64.b64decode(data, validate=True), media_type or "application/octet-stream"
    except (binascii.Error, ValueError):
        raise ToolMediaNotFound(block_id) from None


__all__ = ["MAX_TOOL_BODIES", "ToolMediaNotFound", "tool_bodies", "tool_media"]
