"""Project peer updates through the same live ledger that owns ordinary CLIO replies."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from clio_agent.gact.events import Event
from clio_agent.gact.external_agents.tool_presentation import tool_parts
from clio_agent.gact.external_agents.types import ExternalAgentTurnOutcome, as_mapping
from clio_agent.gact.parts import Part
from clio_agent.gact.tool_result_presentation import project_presentation
from clio_agent.gact.transcript import EventBusTranscriptPublisher, TurnTranscript


@contextmanager
def peer_transcript(app: Any, sid: str, turn_id: str) -> Iterator[TurnTranscript]:
    """Expose the live owner to reconnects until the final message is durable."""
    state = app.state
    ledger = state.turn_transcripts.open_turn(
        sid, turn_id, EventBusTranscriptPublisher(state.bus, sid)
    )
    try:
        state.live_assistant_parts[sid] = ledger.live_parts_alias()
        state.live_assistant_message_ids[sid] = ledger.ensure_message()
        yield ledger
    finally:
        if not ledger.frozen:
            ledger.abandon()
        if state.turn_transcripts.get(sid) is ledger:
            state.turn_transcripts.close(sid)
            state.live_assistant_message_ids.pop(sid, None)
            state.live_assistant_parts.pop(sid, None)


def record_update(app: Any, ledger: TurnTranscript, agent_id: str, event: dict[str, Any]) -> None:
    """Preserve message boundaries and use standard call events for live tool entities."""
    kind = event["type"]
    if kind in {"text_delta", "thought_delta"}:
        if event.get("new_part"):
            ledger.close_open_text()
        field = "answer" if kind == "text_delta" else "provider_thinking:external"
        ledger.append_text_delta(agent_id, field, event["text"])
        return
    sid = ledger.session_id
    header = {"message_id": ledger.message_id, "turn_id": ledger.turn_id, "agent_id": agent_id}
    if kind == "tool_call":
        call = event["tool_call"]
        request, result = tool_parts(call, agent_id)
        first = ledger.mark_part_key(f"external:call:{request.call_id}")
        ledger.upsert_tool_part(request)
        payload = {
            **header,
            "call_id": request.call_id,
            "tool": request.tool_name,
            "tool_title": request.tool_title,
            "args": request.input,
            **request.metadata,
        }
        if first:
            presentation = project_presentation(
                request.presentation,
                sid,
                request.call_id,
                running=True,
                message_id=ledger.message_id,
            )
            app.state.bus.publish(
                Event(
                    type="tool.call.started",
                    session_id=sid,
                    payload={**payload, "presentation": presentation},
                )
            )
        if result is not None:
            ledger.upsert_tool_part(result)
            if not ledger.mark_part_key(f"external:result:{request.call_id}"):
                return
            app.state.bus.publish(
                Event(
                    type="tool.call.completed",
                    session_id=sid,
                    payload={
                        **payload,
                        "ok": not result.is_error,
                        "outcome": request.status,
                        "result": result.structured_content
                        if result.structured_content is not None
                        else result.text,
                        "error": result.text if result.is_error else "",
                        "presentation": project_presentation(
                            result.presentation, sid, request.call_id, message_id=ledger.message_id
                        ),
                        "duration_ms": call.get("duration_ms"),
                    },
                )
            )
    elif kind == "hook":
        app.state.bus.publish(
            Event(
                type="external_agent.hook",
                session_id=sid,
                payload={**header, "hook": event["update"]},
            )
        )
    elif kind == "notice":
        # ACP notices are transient, not assistant prose or conversation history.
        update = as_mapping(event["update"])
        notice = Part(
            type="notice",
            id=f"notice_{uuid4().hex[:12]}",
            source=agent_id,
            agent_id=agent_id,
            text=str(update.get("title") or ""),
            metadata={"severity": update.get("severity")},
        )
        app.state.bus.publish(
            Event(
                type="message.part.added",
                session_id=sid,
                payload={**header, "part": notice.to_wire()},
            )
        )
    elif kind == "permission_declined":
        app.state.bus.publish(
            Event(
                type="external_agent.permission_declined",
                session_id=sid,
                payload={**header, **event},
            )
        )


def finish_parts(
    ledger: TurnTranscript, agent_id: str, outcome: ExternalAgentTurnOutcome
) -> list[Part]:
    """Also accept adapters that return their response without streaming it."""
    if not ledger.snapshot():
        calls = {c["toolCallId"]: c for c in outcome.tool_calls}
        for part in outcome.parts:
            if part["type"] == "tool":
                for record in tool_parts(calls[part["tool_call_id"]], agent_id):
                    if record is not None:
                        ledger.append_part(record)
            else:
                field = "provider_thinking:external" if part["type"] == "reasoning" else "answer"
                ledger.append_text_delta(agent_id, field, part["text"])
                ledger.close_open_text()
        if not outcome.parts and outcome.reply_text:
            ledger.append_text_delta(agent_id, "answer", outcome.reply_text)
    if not ledger.snapshot() and outcome.error:
        ledger.append_text_delta(
            agent_id, "answer", str(outcome.error.get("message") or outcome.stop_reason)
        )
    return ledger.finalize()
