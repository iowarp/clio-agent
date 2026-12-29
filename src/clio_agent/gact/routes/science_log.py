"""``GET /v1/sessions/{sid}/science-log``: the study a session belongs to, for the
Science log tab: its branches (the sessions holding its entries, with how each relates
to the others), every entry with its current status and links, and the study's views
(Addendum B): each attached dashboard with its owner's current surface.

A session that is in no study gets ``{"in_study": false}``, and the tab stays hidden.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException

from clio_agent.gact.off_loop import join_off_loop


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
    entries = log.effective(study, entries=raw_entries)
    sessions = log.study_sessions(study)
    root = next(
        (e["branch"] for e in entries if e["id"] == study), sessions[0] if sessions else sid
    )
    branch_ids = list(dict.fromkeys([root, *sessions, sid]))
    return {
        "session_id": sid,
        "in_study": True,
        "study": study,
        "root_session_id": root,
        "branches": [_branch(app, branch, root) for branch in branch_ids],
        "entries": entries,
        "views": study_views(app, entries, root),
        "stops": log.stops(study, entries=raw_entries),
        "builds_on": _builds_on(log, entries),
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
    from clio_agent.gact.session_export_active import TaskRollbackFilter  # noqa: PLC0415

    history = getattr(app.state, "task_history", None)
    if history is None or not branch_ids:
        return []
    human = getattr(app.state, "human_principal", "")
    branch_set = set(branch_ids)
    rollback_filter = TaskRollbackFilter(app, history)
    index = getattr(history, "index", None)
    roots = list(
        dict.fromkeys(
            str(index.session_root(sid))
            if index is not None and hasattr(index, "session_root")
            else sid
            for sid in branch_ids
        )
    )
    pending_tasks: list[Any] = []
    seen: set[str] = set()
    for root_sid in roots:
        order = history.task_order(
            "tree", root_sid, human_id=human, kind="Question", active_only=True
        )
        for _created, handle in order:
            if handle in seen:
                continue
            task = history.task_snapshot(handle)
            if (
                task is None
                or task.owner.session_id not in branch_set
                or task.raw_status != "pending"
                or task.details is None
                or rollback_filter.is_discarded(task)
            ):
                continue
            seen.add(handle)
            pending_tasks.append(task)
    if not pending_tasks:
        return []
    rows = []
    with history.serialized():
        for task in pending_tasks:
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
        def read() -> dict[str, Any]:
            if app.state.sessions.get(sid) is None:
                raise HTTPException(status_code=404, detail=f"session not found: {sid}")
            return science_log_view(app, sid)

        # Register before yielding: shutdown must see the reader even if the
        # HTTP task is cancelled while the worker is still using Core.
        reads: set[asyncio.Event] | None = app.state.science_log_reads
        if reads is None:
            raise _error(503, "server_stopping", "The server is stopping.", sid)
        settled = asyncio.Event()
        reads.add(settled)
        try:
            return await join_off_loop(read)
        finally:
            reads.remove(settled)
            settled.set()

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
        study = await app.state.task_history.io.run(science_log(app).study_of, sid)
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
