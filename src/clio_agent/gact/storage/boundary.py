"""Apply source permission changes only after existing tool processes have drained."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from clio_agent.runtime import trace
from clio_agent.tools.reaper import RESTART_NO_RESIDENT, RESTART_RESTARTED_LIVE


class ActiveTurnsBlockingError(ValueError):
    """Raised when one or more visible user turns are actively running."""

    def __init__(self, blocking_turns: list[dict[str, Any]]) -> None:
        self.blocking_turns = blocking_turns
        super().__init__(_format_blocking_message(blocking_turns))


def _turn_label(turn: dict[str, Any]) -> str:
    title = str(turn.get("session_title") or "").strip()
    if title:
        return f'"{title}"'
    return str(turn.get("session_id") or "Untitled conversation")


def _format_blocking_message(blocking_turns: list[dict[str, Any]]) -> str:
    if not blocking_turns:
        return "Wait for active CLIO turns to finish before changing data access"
    if len(blocking_turns) == 1:
        label = _turn_label(blocking_turns[0])
        return (
            f"Wait for active CLIO turn {label} to finish before changing data access, "
            "or stop it first."
        )
    labels = ", ".join(_turn_label(turn) for turn in blocking_turns)
    return (
        f"Wait for active CLIO turns ({labels}) to finish before changing data access, "
        "or stop them first."
    )


def visible_active_turns(app: Any) -> list[dict[str, Any]]:
    """Return real running turns that the person can see and stop.

    Hidden plugin-page contexts (such as the Compute tab's page session),
    background warmups, side lookups, and idle admission probes are excluded.
    Active subagent turns are attributed to their visible root conversation so
    the person knows which conversation to stop.
    """
    state = getattr(app, "state", None)
    turn_runner = getattr(state, "turn_runner", None)
    sessions_store = getattr(state, "sessions", None)
    if turn_runner is None or sessions_store is None or not hasattr(sessions_store, "get"):
        return []
    from clio_agent.gact.routes.session_cancellation import stop_scope  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_session import _tree_root  # noqa: PLC0415
    from clio_agent.gact.session_kind import session_kind  # noqa: PLC0415

    active_fn = getattr(turn_runner, "active_sessions", None)
    working_fn = getattr(turn_runner, "working", None)
    if not callable(active_fn):
        return []
    active_sids: Any = active_fn()
    seen: dict[str, dict[str, Any]] = {}
    for sid in active_sids:
        if not sid or sid.startswith("plugin_page:"):
            continue
        if callable(working_fn) and not working_fn(sid):
            continue
        session = sessions_store.get(sid)
        if session is None or getattr(session, "archived_at", None):
            continue
        kind = session_kind(session)
        if kind in {"page", "lookup"}:
            continue
        visible_sid = sid
        visible_session = session
        if kind == "agent":
            root_sid = _tree_root(app, sid)
            root_session = sessions_store.get(root_sid) if root_sid else None
            if root_session is not None and not getattr(root_session, "archived_at", None):
                root_kind = session_kind(root_session)
                if root_kind in {"page", "lookup"}:
                    continue
                visible_sid = root_sid
                visible_session = root_session
        if visible_sid in seen:
            continue
        try:
            scope = stop_scope(app, visible_sid) if getattr(state, "task_history", None) else []
        except Exception:  # noqa: BLE001 - best-effort scope metadata
            scope = []
        seen[visible_sid] = {
            "session_id": visible_sid,
            "session_title": str(getattr(visible_session, "title", "") or "").strip(),
            "workspace_id": str(getattr(visible_session, "workspace_id", "") or ""),
            "has_children": bool(scope),
            "child_count": len(scope),
            "cancel_path": f"/v1/sessions/{visible_sid}/cancel",
        }
    return list(seen.values())


@contextmanager
def source_policy_change(agent: Any, *, app: Any = None) -> Iterator[None]:
    """Exclude concurrent turn leases while recycling children with compiled permissions.

    Source exclusions are host-wide. When ``app`` is provided, only real running
    turns visible to the person refuse the change (identifying each blocking
    conversation so it can be stopped); background warmups, hidden plugin-page
    reads, and residency holds never refuse and instead queue a deferred fleet
    restart if momentarily in flight. When called standalone without ``app``,
    conservatively guards on turn leases and busy executors.
    """
    if app is not None:
        blocking = visible_active_turns(app)
        if blocking:
            raise ActiveTurnsBlockingError(blocking)
    if agent is None:
        yield
        return
    if not callable(getattr(agent, "_workspace_state", None)):
        if callable(getattr(agent, "_active_tool_executor", None)):
            raise ValueError("This agent does not expose a safe tool-process restart boundary")
        # Protocol-only agents have no CLIO-owned tool fleet to drain. Their
        # running turns are still protected by the caller's revision gate.
        yield
        return
    lock, executors, leases = agent._workspace_state()
    reaper = getattr(agent, "_workspace_reaper", None)
    with lock:
        if getattr(agent, "_source_policy_changing", False):
            raise ValueError("Another data access change is already in progress; try again")
        if app is None:
            # Standalone fallback when no FastAPI app / TurnRunner is supplied.
            turn_leased = (
                any(reaper.turn_leased(root) for root in leases)
                if reaper is not None
                else any(leases.values())
            )
            if (
                turn_leased
                or bool(getattr(agent, "_fleet_resolves_in_flight", 0))
                or any(executor.busy for executor in executors.values())
            ):
                raise ValueError("Wait for active CLIO turns to finish before changing data access")
        agent._source_policy_changing = True
        agent._source_policy_epoch = getattr(agent, "_source_policy_epoch", 0) + 1
        roots = list(executors)
    try:
        if app is not None:
            blocking = visible_active_turns(app)
            if blocking:
                raise ActiveTurnsBlockingError(blocking)
        for root in roots:
            outcome = agent.request_fleet_restart(root)
            if outcome not in {RESTART_RESTARTED_LIVE, RESTART_NO_RESIDENT}:
                if app is not None:
                    blocking = visible_active_turns(app)
                    if blocking:
                        raise ActiveTurnsBlockingError(blocking)
                    # Only non-turn background activity (plugin-page read, open view,
                    # warmup) held the fleet; request_fleet_restart already queued it in
                    # _pending_restarts so it recycles as soon as it settles.
                    trace.event(
                        "TOOLS",
                        "source_policy_restart_deferred root=%s reason=non_turn_busy outcome=%s",
                        root,
                        outcome,
                    )
                    continue
                raise RuntimeError("CLIO could not safely refresh data access; try again when idle")
        yield
    finally:
        with lock:
            agent._source_policy_changing = False
