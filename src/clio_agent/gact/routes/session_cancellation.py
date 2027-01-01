"""Conversation Stop: the turn, and on request everything the conversation started.

``children="keep"`` ends the turn and its waiter; accepted work continues and reports
back. ``children="stop"`` also cancels the conversation's current assignment through
the ordinary subtree cancellation (or, once that assignment has ended, each open task
it started), recorded with ``reason: conversation_stop``. See
``docs/design/stop-and-restart.md``.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Collection
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from clio_agent.gact import conversation_stop_hold
from clio_agent.gact.events import Event
from clio_agent.gact.human_controls import intervene
from clio_agent.gact.off_loop import run_off_loop

#: What Stop does to the work the conversation started.
StopChildren = Literal["keep", "stop"]

#: How a conversation's last turn ended. With no turn to stop, a Stop leaves it as it is.
_ENDED_STATUSES = frozenset({"idle", "error", "cancelled"})

#: The reason recorded on a cancellation that a conversation Stop requested.
CONVERSATION_STOP = "conversation_stop"


class StopRequest(BaseModel):
    """The optional body of ``POST /v1/sessions/{sid}/cancel``."""

    model_config = ConfigDict(extra="forbid")
    children: StopChildren = "keep"


def _collect_stop_targets(
    app: Any,
    sid: str,
    assignment: Any,
    *,
    include_current: bool | Callable[[], bool] = True,
    exclude: Collection[str] | Callable[[], Collection[str]] = (),
) -> tuple[list[dict[str, Any]], list[tuple[str, int, bool]]]:
    """Atomically read open stop scope and pin each target handle to its observed turn."""
    history = app.state.task_history
    entries: list[tuple[dict[str, Any], int]] = []
    with history.read_view():
        handles = history.tree_handles(sid)
        excluded = set(exclude() if callable(exclude) else exclude)
        own = history.session_handles(sid) - excluded
        for handle in handles:
            if handle in excluded:
                continue
            task = history.task_snapshot(handle)
            if task is None or task.terminal_at is not None:
                continue
            if task.owner.session_id == sid and task.kind in {"Session", "Subagent"}:
                continue
            if task.owner.session_id != sid and task.owner.parent_handle not in own:
                continue
            entries.append(
                (
                    {
                        "handle": task.handle,
                        "kind": task.kind,
                        "label": task.label,
                        "description": task.description or "",
                        "status": task.status,
                        "activity": task.activity,
                        "session_id": task.owner.session_id,
                        "created_at": task.created_at,
                    },
                    task.turn,
                )
            )
        entries.sort(key=lambda item: item[0]["created_at"])
        scope = [row for row, _ in entries]
        targets: list[tuple[str, int, bool]] = [
            (row["handle"], turn, False) for row, turn in entries
        ]
        should_include = include_current() if callable(include_current) else include_current
        if should_include and assignment is not None and scope:
            current = history.task_snapshot(assignment.handle)
            if (
                current is not None
                and current.terminal_at is None
                and current.turn == assignment.turn
            ):
                targets.insert(0, (current.handle, assignment.turn, True))
    return scope, targets


def stop_scope(
    app: Any,
    sid: str,
    *,
    exclude: Collection[str] | Callable[[], Collection[str]] = (),
) -> list[dict[str, Any]]:
    """The open work Stop can reach: the conversation's own tasks and direct children.

    The conversation's own assignments are the turn itself and are not listed; a
    child's descendants are covered by cancelling the child.
    """
    scope, _ = _collect_stop_targets(app, sid, None, include_current=False, exclude=exclude)
    return scope


async def _stop_children(
    app: Any,
    sid: str,
    assignment: Any,
    *,
    include_current: bool | Callable[[], bool] = True,
    exclude: Collection[str] | Callable[[], Collection[str]] = (),
) -> dict[str, Any]:
    """Cancel what the conversation started; every request names ``conversation_stop``."""
    scope, targets = await app.state.task_history.io.run(
        lambda: _collect_stop_targets(
            app,
            sid,
            assignment,
            include_current=include_current,
            exclude=exclude,
        )
    )
    # Everything open, each by its own handle and pinned turn: a turn's cancel does not
    # reach a tool call the turn is waiting on (that call outlives the reply on
    # "Stop reply only"), and a follow-up or continued turn on the same handle must not
    # be cancelled by an earlier Stop.
    requests: list[dict[str, Any]] = []
    for handle, expected_turn, is_current in targets:
        if is_current and callable(include_current) and not include_current():
            continue
        try:
            effect = await intervene(
                app,
                handle,
                "cancel",
                reason=CONVERSATION_STOP,
                expected_turn=expected_turn,
                cancel_allowed=(
                    include_current if (is_current and callable(include_current)) else None
                ),
            )
        except ValueError as error:
            requests.append({"handle": handle, "error": str(error)})
        else:
            if "error" in effect:
                requests.append({"handle": handle, "error": str(effect["error"])})
            else:
                requests.append(
                    {
                        "handle": handle,
                        "cancellation_requested": bool(effect.get("cancellation_requested")),
                        "status": effect.get("status", "cancellation_requested"),
                    }
                )
    return {"stopped_children": scope, "cancellations": requests}


async def cancel_session_state_async(
    app: Any, deps: Any, sid: str, children: StopChildren = "keep"
) -> dict[str, Any]:
    """Show Stopping until the session's actual worker retires.

    ``children`` says what happens to the work the conversation started: ``keep``
    leaves it running, ``stop`` cancels it with a recorded ``conversation_stop``.
    """
    if children not in {"keep", "stop"}:
        raise ValueError("children must be 'keep' or 'stop'")
    from fastapi import HTTPException

    from clio_agent.gact.autonomous_loop import stop_session_loop
    from clio_agent.gact.composer_runtime import stop_session_composer_autostart
    from clio_agent.gact.goal import stop_session_goal

    # Capture the active turn and admitted-turn sequence synchronously before yielding
    # off-loop, and observe newly recorded task identities for the duration of this Stop
    # so any turn admitted after Stop entry (whether still running or already ended) is
    # excluded from target resolution, stop_scope, hold arming, and status projection.
    runner = app.state.turn_runner
    reservation, entry_admitted = runner.capture_stop(sid)
    entry_resume_token = conversation_stop_hold.capture_resume_token(app.state.sessions, sid)
    stopping = reservation is not None
    created_lock = threading.Lock()
    created_handles: set[str] = set()
    admitted_assignments: set[str] = set()
    new_assignment_opened = False

    def _observe_created(snapshot: Any) -> None:
        nonlocal new_assignment_opened
        with created_lock:
            if snapshot.owner.session_id == sid and snapshot.kind in {"Session", "Subagent"}:
                created_handles.add(snapshot.handle)
                new_assignment_opened = True
                return
            if (
                snapshot.owner.assignment_id in created_handles
                or snapshot.owner.parent_handle in created_handles
            ):
                created_handles.add(snapshot.handle)
                return
        with runner.holding(sid, reservation) as still_holding:
            if not still_holding:
                with created_lock:
                    created_handles.add(snapshot.handle)

    def _observe_admission(admission: Any) -> None:
        with created_lock:
            admitted_assignments.add(admission.assignment_id)

    def _snapshot_excluded() -> frozenset[str]:
        with created_lock:
            return frozenset(created_handles)

    def _superseded() -> bool:
        with created_lock:
            opened = new_assignment_opened or bool(admitted_assignments)
        return (
            opened
            or conversation_stop_hold.resumed_since(app.state.sessions, sid, entry_resume_token)
            or runner.turn_superseded(sid, reservation, entry_admitted)
        )

    with (
        app.state.task_history.observe_new_tasks(sid, _observe_created),
        app.state.task_history.observe_mail_admissions(sid, _observe_admission),
    ):

        def _load_stop_target() -> tuple[Any, Any, frozenset[str]]:
            session = app.state.sessions.get(sid)
            if session is None:
                return None, None, frozenset()
            target, turns = app.state.task_history.latest_assignment_with_turns(
                sid, exclude=_snapshot_excluded
            )
            return session, target, turns

        session, assignment, entry_turns = await run_off_loop(_load_stop_target)
        if session is None:
            raise HTTPException(status_code=404, detail="Session unavailable")

        def _assignment_advanced() -> bool:
            if assignment is None:
                return False
            with created_lock:
                if assignment.handle in admitted_assignments:
                    return True
            live = app.state.task_history.task_snapshot(assignment.handle)
            if live is not None and live.turn != assignment.turn:
                return True
            return app.state.task_history.assignment_turns(assignment.handle) != entry_turns

        await app.state.task_history.io.run(stop_session_loop, app, sid)
        await app.state.task_history.io.run(stop_session_goal, app, sid)
        composer = await app.state.task_history.io.run(stop_session_composer_autostart, app, sid)
        # A stopped turn no longer waits on its person: its servers idle out with the fleet.
        from clio_agent.gact.session_warmup import release_session_fleet  # noqa: PLC0415

        release_session_fleet(sid)
        before: dict[str, str] = {}
        if stopping:
            app.state.conversations.retain_control(
                "stop-reservation:" + sid,
                asyncio.create_task(_let_go_when_stopped(app, sid, reservation, before)),
            )
        if assignment is None:
            with runner.holding(sid, reservation) as still_stopping:
                busy = runner.working(sid, include_transcript_replacement=False)
            effect: dict[str, Any] = {
                "status": "stopping" if still_stopping else "running" if busy else "idle",
                "accepted_tasks_continue": True,
            }
            if children == "stop":  # what it started outlives no assignment either
                effect.update(
                    await _stop_children(app, sid, None, exclude=_snapshot_excluded),
                    accepted_tasks_continue=False,
                )
        else:
            effect = await intervene(
                app,
                assignment.handle,
                "stop",
                stop_reservation=reservation,
                stop_reservation_captured=True,
            )
            if children == "stop":

                def _arm_stop_hold() -> None:
                    if _assignment_advanced():
                        return
                    with runner.holding(sid, reservation):
                        if not _superseded():
                            conversation_stop_hold.stop(
                                app.state.sessions,
                                sid,
                                expected_resume_token=entry_resume_token,
                            )

                await app.state.task_history.io.run(_arm_stop_hold)
                effect.update(
                    await _stop_children(
                        app,
                        sid,
                        assignment,
                        include_current=lambda: not _superseded(),
                        exclude=_snapshot_excluded,
                    ),
                    accepted_tasks_continue=False,
                )
        effect.update(composer_autostart=composer, children=children)
        return await app.state.task_history.io.run(
            _project_stop,
            app,
            sid,
            reservation,
            effect,
            before,
            _superseded,
            _assignment_advanced,
        )


def _project_stop(
    app: Any,
    sid: str,
    reservation: threading.Event | None,
    effect: dict[str, Any],
    before: dict[str, str],
    superseded: bool | Callable[[], bool] = False,
    assignment_advanced: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Show ``stopping`` while the stopped turn still holds the session, and only then.

    The turn settles by itself, often before this request is done, and its terminal status
    is the last word: written after it, ``stopping`` would never be cleared. A Stop that
    finds no turn (a run's own time limit firing as the run ends) keeps that word too.

    ``before`` receives, when this writes ``stopping``, the status to go back to if no turn
    settles: how the last turn ended, or ``idle``.
    """
    shown = {"session_id": sid, **effect}

    def show(status: str) -> None:
        shown["status"] = status
        app.state.sessions.update(sid, status=status)
        app.state.bus.publish(
            Event(type="session.status_changed", session_id=sid, payload=dict(shown))
        )

    def ended() -> str:
        session = app.state.sessions.get(sid)
        return session.status if session and session.status in _ENDED_STATUSES else "idle"

    advanced = assignment_advanced() if assignment_advanced is not None else False
    with app.state.turn_runner.holding(sid, reservation) as held:
        busy = app.state.turn_runner.working(sid, include_transcript_replacement=False)
        is_superseded = advanced or (superseded() if callable(superseded) else superseded)
        if held:
            session = app.state.sessions.get(sid)
            if session is not None and session.status != "stopping":
                before["status"] = ended()  # else the Stop that wrote it goes back from it
            show("stopping")
        elif reservation is None and not busy and not is_superseded:
            show(ended())
    if held or (reservation is None and not busy and not is_superseded):
        return shown
    settled = app.state.sessions.get(sid)
    shown["status"] = settled.status if settled is not None else ("running" if busy else "idle")
    return shown


async def _let_go_when_stopped(
    app: Any, sid: str, reservation: threading.Event, before: dict[str, str]
) -> None:
    """Once the stop is over, end a ``stopping`` that no turn settled (none was admitted).

    The conversation goes back to ``before``, which :func:`_project_stop` wrote: how its
    last turn ended is not undone by a Stop that reached only a check for pending input.
    """
    runner = app.state.turn_runner
    released = asyncio.Event()
    with runner.holding(sid, reservation) as held:
        if held:
            runner.run_when_released(sid, released.set)
        else:
            released.set()
    await released.wait()

    def go_back() -> None:
        session = app.state.sessions.get(sid)
        status = before.get("status")
        if status is None or session is None or session.status != "stopping":
            return
        if runner.working(sid):
            return
        app.state.sessions.update(sid, status=status)
        app.state.bus.publish(
            Event(type="session.status_changed", session_id=sid, payload={"status": status})
        )

    await app.state.task_history.io.run(go_back)


def cancel_session_state(
    app: Any, deps: Any, sid: str, children: StopChildren = "keep"
) -> dict[str, Any]:
    """Synchronous action callers use the same application-owned Stop operation."""
    from clio_agent.gact.tool_dispatch import call_on_application

    return call_on_application(
        app.state.mcp_app_loop, cancel_session_state_async(app, deps, sid, children)
    )
