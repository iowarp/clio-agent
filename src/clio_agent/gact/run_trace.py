"""The trace a run is exported in: ``traceparent`` on the message that starts it.

Exported spans form one trace per turn (:mod:`clio_agent.telemetry.otel_mapping`). A message
that carries the caller's W3C ``traceparent`` puts its run in the caller's trace instead:
each turn of the run, the turns that continue it and its subagents' turns become spans
under the caller's. The value is kept with the root session (:data:`RUN_TRACE_KEY`), so a
turn resumed after a restart stays in that trace, until a message starts another run.

A message that steers a running turn does not change the turn's trace.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.unattended import RUN_TRACE_KEY, run_root

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

#: The user message's metadata key holding what its request carried.
TRACEPARENT_KEY = "traceparent"
#: The assistant message's metadata key naming the trace its turn was exported in.
TRACE_ID_KEY = "otel_trace_id"
#: Messages of a person or a client that answer the run they belong to, not start another.
_ANSWERS = frozenset({"ask_user_resume", "question_id", "plan_exit_resume"})


def _starts_a_run(message: Any) -> bool:
    from clio_agent.gact.agents.typed_output import CONTINUES  # noqa: PLC0415

    metadata = message.metadata or {}
    return message.role == "user" and not any(metadata.get(k) for k in (*CONTINUES, *_ANSWERS))


def open_turn(state: TurnState) -> str:
    """Settle which trace the turn's spans are exported in, before its first event.

    Returns:
        That trace's id, or ``""`` when this server exports no traces.
    """

    from clio_agent.telemetry import get_telemetry_service, load_telemetry_config  # noqa: PLC0415
    from clio_agent.telemetry.otel_mapping import derive_trace_id  # noqa: PLC0415
    from clio_agent.traceparent import parse_traceparent  # noqa: PLC0415

    root = run_root(state.app, state.sid)
    metadata: Mapping[str, Any] = (root.metadata or {}) if root is not None else {}
    kept = str(metadata.get(RUN_TRACE_KEY) or "")
    if root is not None and root.id == state.sid and _starts_a_run(state.user_msg):
        given = str((state.user_msg.metadata or {}).get(TRACEPARENT_KEY) or "")
        if given != kept:
            state.app.state.sessions.update(
                state.sid, metadata_patch={RUN_TRACE_KEY: given or None}
            )
        kept = given
    config = load_telemetry_config()
    if not config.enabled or "traces" not in config.signals:
        return ""
    if not kept:
        return derive_trace_id(state.sid, state.turn_id)
    parent = parse_traceparent(kept)
    get_telemetry_service().join_trace(state.turn_id, parent)
    return parent.trace_id


__all__ = ["RUN_TRACE_KEY", "TRACEPARENT_KEY", "TRACE_ID_KEY", "open_turn"]
