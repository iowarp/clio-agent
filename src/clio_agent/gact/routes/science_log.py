"""``GET /v1/sessions/{sid}/science-log``: the study a session belongs to, for the
Science log tab: its branches (the sessions holding its entries, with how each relates
to the others), every entry with its current status and links, and the study's views
(Addendum B): each attached dashboard with its owner's current surface.

A session that is in no study gets ``{"in_study": false}``, and the tab stays hidden.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException

from clio_agent.gact.off_loop import run_off_loop


def _branch(app: Any, session_id: str, root: str) -> dict[str, Any]:
    from clio_agent.gact.session_kind import session_kind  # noqa: PLC0415

    history = app.state.task_history
    session = app.state.sessions.get(session_id)
    metadata = dict(getattr(session, "metadata", None) or {})
    task = history.latest_assignment(session_id)
    origin = metadata.get("fork_origin") or {}
    step = metadata.get("workflow_step_of") or {}
    parent_task = (
        history.task_snapshot(task.owner.parent_handle)
        if task is not None and task.owner.parent_handle
        else None
    )
    if task is not None and task.fork_of:
        relation = "fork"
    elif session_id == root:
        relation = "root"
    elif origin and session_kind(session) == "branch":
        relation = "fork" if (origin.get("author") or {}).get("kind") == "agent" else "branch"
    elif step:
        relation = "step"
    else:
        relation = "delegated"
    forked = history.task_snapshot(task.fork_of) if task is not None and task.fork_of else None
    return {
        "session_id": session_id,
        "title": str(metadata.get("subagent_name") or getattr(session, "title", "") or ""),
        "agent": str((getattr(session, "agent", None) or {}).get("id") or ""),
        "relation": relation,
        "parent_session_id": parent_task.owner.session_id
        if parent_task is not None
        else str(origin.get("session_id") or getattr(session, "parent_session_id", "") or ""),
        "fork_of_session_id": forked.owner.session_id if forked is not None else "",
        "workflow_step": str(step.get("step") or ""),
        "node_folder": str(metadata.get("node_folder") or ""),
        "handle": task.handle if task is not None else "",
        "task_status": task.status if task is not None else "",
        "note": str(
            origin.get("note") or (task.description if relation == "fork" and task else "") or ""
        ),
    }


_ACTIVE_TASK_STATUSES = frozenset({"accepted", "queued", "running", "working", "active"})


def _branch_has_active_run(app: Any, session_id: str) -> bool:
    """Return True when ``session_id`` or any delegated task beneath it is actively running."""

    session = app.state.sessions.get(session_id)
    if str(getattr(session, "status", "") or "").lower() in _ACTIVE_TASK_STATUSES:
        return True
    history = getattr(app.state, "task_history", None)
    if history is None:
        return False
    task = history.latest_assignment(session_id)
    if task is None:
        return False
    if str(getattr(task, "status", "") or "").lower() in _ACTIVE_TASK_STATUSES:
        return True
    if hasattr(history, "descendant_handles"):
        for handle in history.descendant_handles(task.handle):
            child = history.task_snapshot(handle)
            if (
                child is not None
                and str(getattr(child, "status", "") or "").lower() in _ACTIVE_TASK_STATUSES
            ):
                return True
    return False


def _reconcile_running_experiments(
    app: Any, entries: list[dict[str, Any]], branch_ids: list[str]
) -> list[dict[str, Any]]:
    """Flag experiments still marked ``running`` when their branch has no active run."""

    active_by_branch = {
        branch_id: _branch_has_active_run(app, branch_id) for branch_id in branch_ids
    }
    reconciled: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("type") == "experiment" and entry.get("status") == "running":
            branch_id = str(entry.get("branch") or "")
            has_active = active_by_branch.get(branch_id)
            if has_active is None:
                has_active = _branch_has_active_run(app, branch_id)
                active_by_branch[branch_id] = has_active
            if not has_active:
                entry = {
                    **entry,
                    "status_stale": True,
                    "status_stale_reason": "No active run in this branch",
                }
        reconciled.append(entry)
    return reconciled


def science_log_view(app: Any, sid: str) -> dict[str, Any]:
    """The Science log tab's data for session ``sid`` (off the loop)."""

    from clio_agent.gact.science_log.report import report_status  # noqa: PLC0415
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415
    from clio_agent.gact.science_log.views import study_views  # noqa: PLC0415

    log = science_log(app)
    study = log.study_of(sid)
    if study is None:
        return {"session_id": sid, "in_study": False}
    raw_entries = log.study_entries(study)
    entries = log.effective(study)
    sessions = log.study_sessions(study)
    root = next(
        (e["branch"] for e in entries if e["id"] == study), sessions[0] if sessions else sid
    )
    branch_ids = list(dict.fromkeys([root, *sessions, sid]))
    reconciled = _reconcile_running_experiments(app, entries, branch_ids)
    return {
        "session_id": sid,
        "in_study": True,
        "study": study,
        "root_session_id": root,
        "branches": [_branch(app, branch, root) for branch in branch_ids],
        "entries": reconciled,
        "views": study_views(app, reconciled, root),
        "stops": log.stops(study),
        "builds_on": _builds_on(log, reconciled),
        "questions": _waiting_questions(app, branch_ids),
        "report": report_status(app, sid, study, raw_entries),
    }


def _builds_on(log: Any, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What this study's questions start from in other studies of the workspace (SL12)."""

    from clio_agent.gact.science_log.sources import _summary  # noqa: PLC0415

    rows = []
    for entry in entries:
        for link in entry.get("links") or ():
            if link.get("relation") != "builds_on":
                continue
            target = log.find_entry(str(link["to"]), workspace_of=str(entry["branch"]))
            if target is None:
                continue
            root = next(
                (e for e in log.study_entries(target["study"]) if e["id"] == target["study"]),
                None,
            )
            rows.append(
                {
                    "from": entry["id"],
                    "entry": target["id"],
                    "type": target["type"],
                    "study": target["study"],
                    "session_id": str((root or target).get("branch") or ""),
                    "question": str(((root or {}).get("fields") or {}).get("statement") or ""),
                    "summary": _summary(target),
                }
            )
    return rows


def _waiting_questions(app: Any, branch_ids: list[str]) -> list[dict[str, Any]]:
    """The questions from this study's conversations that wait on the person."""

    from clio_agent.arc.task_types import QuestionDefinition  # noqa: PLC0415

    history = getattr(app.state, "task_history", None)
    if history is None:
        return []
    rows = []
    human = getattr(app.state, "human_principal", "")
    with history.serialized():
        seen: set[str] = set()
        for session_id in branch_ids:
            order = history.task_order(
                "tree", session_id, human_id=human, kind="Question", active_only=True
            )
            for _created, handle in order:
                task = history.task_snapshot(handle)
                if (
                    handle in seen
                    or task is None
                    or task.owner.session_id not in branch_ids
                    or task.raw_status != "pending"
                    or task.details is None
                ):
                    continue
                seen.add(handle)
                definition = QuestionDefinition.model_validate(history.read_content(task.details))
                rows.append(
                    {
                        "handle": task.handle,
                        "session_id": task.owner.session_id,
                        "prompt": definition.prompt,
                        "source": definition.source,
                        "options": [
                            {"label": option.label, "value": option.value}
                            for option in definition.options
                        ],
                        "decision": str(definition.metadata.get("science_decision") or ""),
                        "check": str(definition.metadata.get("science_check") or ""),
                        "asked_at": task.created_at,
                    }
                )
    return sorted(rows, key=lambda row: str(row["asked_at"]))


def register_science_log_routes(app: FastAPI) -> None:
    """Register the read and report routes the Science log tab and its views use."""

    from clio_agent.gact.routes.study_sources import register_study_source_routes  # noqa: PLC0415
    from clio_agent.gact.science_log.report import generate_study_report  # noqa: PLC0415
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415
    from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415

    register_study_source_routes(app)

    def _error(status: int, code: str, message: str, sid: str) -> HTTPException:
        return HTTPException(
            status_code=status,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error=code,
                    message=message,
                    details={"session_id": sid},
                    recoverable=status != 404,
                )
            ).model_dump(exclude_none=True),
        )

    @app.get("/v1/sessions/{sid}/science-log")
    async def get_science_log(sid: str) -> dict[str, Any]:
        if app.state.sessions.get(sid) is None:
            raise HTTPException(status_code=404, detail=f"session not found: {sid}")
        return await run_off_loop(science_log_view, app, sid)

    @app.post("/v1/sessions/{sid}/science-log/report")
    async def post_science_log_report(sid: str) -> dict[str, Any]:
        session = app.state.sessions.get(sid)
        if session is None:
            raise _error(404, "not_found", f"session not found: {sid}", sid)
        workspace_id = str(getattr(session, "workspace_id", "") or "")
        ws = app.state.workspaces.get(workspace_id) if workspace_id else None
        if ws is None or not str(getattr(ws, "root_path", "") or "").strip():
            raise _error(
                409,
                "workspace_required",
                "A workspace directory is required to write a study report.",
                sid,
            )
        study = await run_off_loop(lambda: science_log(app).study_of(sid))
        if not study:
            raise _error(
                409,
                "not_in_study",
                "This session does not belong to a study.",
                sid,
            )
        try:
            return await generate_study_report(app, sid)
        except LookupError as exc:
            raise _error(404, "not_found", str(exc), sid) from exc
        except ValueError as exc:
            raise _error(409, "invalid_report_state", str(exc), sid) from exc
        except RuntimeError as exc:
            raise _error(502, "report_generation_failed", str(exc), sid) from exc


__all__ = ["register_science_log_routes", "science_log_view"]
