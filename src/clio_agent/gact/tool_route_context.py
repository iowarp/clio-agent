"""Live route context for a tool call: the routing event and the expert handoff part.

Moved whole from :mod:`clio_agent.gact.tool_observer` (#714 size ratchet); the observer
calls :func:`_emit_live_tool_route_context` just before a live tool call starts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from clio_agent.gact.delegation import _expert_handoff_fields
from clio_agent.gact.types import Part

if TYPE_CHECKING:
    from fastapi import FastAPI


def _routing_event_once(app: "FastAPI", sid: str, key: str) -> bool:
    """Once-per-turn guard for routing events (the part-once key store, reused)."""

    from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

    transcript = _session_turn_transcript(app, sid)
    if transcript is not None:
        if transcript.has_part_key(key):
            return False
        transcript.mark_part_key(key)
        return True
    live_keys = getattr(app.state, "live_assistant_part_keys", None)
    if live_keys is None:
        live_keys = {}
        app.state.live_assistant_part_keys = live_keys
    session_keys = live_keys.setdefault(sid, set())
    if key in session_keys:
        return False
    session_keys.add(key)
    return True


def _emit_live_tool_route_context(app: "FastAPI", sid: str, tool_name: str) -> None:
    """Emit route/handoff context immediately before a live tool call."""

    from clio_agent.gact.tool_observer import (  # noqa: PLC0415 - cycle
        _agent_tool_owner,
        _append_live_assistant_part_once,
    )

    public_agent, owner = _agent_tool_owner(app, tool_name)
    if not public_agent or public_agent in {"chat", "none"}:
        return
    # Clean-wire rule (owner 2026-08-05): a routing decision is OBSERVABILITY,
    # not conversation — it rides the semantic highway (trace + obs SSE), never
    # a transcript part. Same once-per-turn key the part used.
    if not _routing_event_once(app, sid, f"route:{public_agent}"):
        return
    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _active_semantic_trace_id,
        _active_semantic_turn_id,
        _emit_semantic_event,
    )

    _emit_semantic_event(
        app,
        sid,
        "routing.decision",
        turn_id=_active_semantic_turn_id(),
        trace_id=_active_semantic_trace_id(),
        status="completed",
        summary=f"routed to {public_agent}",
        actor={"agent_id": "main", "role": "orchestrator"},
        subject={"selected_agent": public_agent},
        payload={
            "selected_agent": public_agent,
            "rationale": f"Agent planner selected {public_agent} for tool {tool_name}.",
            "route_source": "live_tool_observer",
            "route_reason": f"Resolved from live tool owner {owner}.",
            "execution_path": f"orchestrator -> {public_agent}",
        },
    )
    if owner and owner != public_agent:
        row = {
            "agent_id": owner,
            "parent_id": public_agent,
            "dispatch_target": owner,
            "status": "running",
            "stage": "tool.started",
            "delegation_lifecycle": "sync",
            "execution_mode": "tool",
            "depth": 1,
            # #880: pending state rides the typed status/stage fields, not prose.
        }
        handoff_fields = _expert_handoff_fields(row)
        _append_live_assistant_part_once(
            app,
            sid,
            f"handoff:{public_agent}:{owner}",
            Part(
                id=f"live_handoff_{public_agent}_{owner}",
                type="expert_handoff",
                # Structured fields are the contract; ``text`` is a short label only.
                # The parent (decider) generates the handoff.
                agent_id=public_agent,
                parent_agent=handoff_fields["parent_agent"],
                child_agent=handoff_fields["child_agent"],
                stage=handoff_fields["stage"],
                status=handoff_fields["status"],
                text=f"{public_agent} -> {owner}",
                metadata={**row, "stream_source": "live", "route_source": "live_tool_observer"},
            ),
        )
