"""The session plan: a CLIO-held Markdown document the agent keeps current.

The plan is the file plan mode writes under CLIO's state folder, its path on
``session.metadata['plan_file']`` (no new store) and its status beside it on
``session.metadata['plan_status']``:

- ``draft`` while it is written in plan mode (``plan_enter``);
- ``approved`` after the person approves it at ``plan_exit``;
- ``active`` when the agent wrote it outside plan mode, to carry out itself (no one
  approved it, so it is not called approved);
- ``done`` or ``abandoned`` when the agent says so with ``plan_update``.

Where it was written (``plan_mode`` or ``outside_plan_mode``) is kept on
``session.metadata['plan_origin']``, since a done or abandoned status no longer says it.

``plan_update`` writes the whole plan or replaces one exact passage, in plan mode and
outside it, so the agent replans at any step without a mode switch. While a plan is
``draft``, ``approved`` or ``active`` it is offered as working state (:func:`plan_injection`) at
turn start and after a compaction; todos stay separate (``write_todos``). A plan the agent
wrote itself is already in its context as its ``plan_update`` calls, so it is offered again
only once those calls are gone (a compaction, a rebuilt context) or the text changed under
it (the person's edit).
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from clio_agent.platform_paths import win_extended_path

__all__ = [
    "ACTIVE_STATUSES",
    "PLAN_SOURCE",
    "PERSON_EDIT_KEY",
    "PLAN_STATUS_KEY",
    "PlanError",
    "build_plan_enter_tool",
    "build_plan_update_tool",
    "mark_person_edit",
    "take_person_edit",
    "plan_injection",
    "plan_state",
    "rail_plan",
    "set_plan_status",
]

PLAN_STATUS_KEY = "plan_status"
#: Where the current plan was written: ``plan_mode`` or ``outside_plan_mode``. Kept beside the
#: status because a done or abandoned status no longer says it.
PLAN_ORIGIN_KEY = "plan_origin"
#: Digest of the plan text as the agent's last ``plan_update`` call left it (a person's
#: edit through the Work rail does not set it: the agent has not seen that text).
WRITTEN_KEY = "plan_written_digest"
#: The person edited the plan on the Work rail; it is offered to the agent at its next step.
PERSON_EDIT_KEY = "plan_person_edit"
#: What an abandoned plan reached and how the work changed course from it.
ABANDON_REASON_KEY = "plan_abandon_reason"
#: Injection source of the plan offered as working state, and its reminder.
PLAN_SOURCE = "plan"
#: Reminders for the person's edit of the plan and for a plan cut to the window's share.
PLAN_PERSON_EDIT_SOURCE = "plan_person_edit"
PLAN_TRUNCATED_SOURCE = "plan_truncated"
#: Statuses in which the plan is offered as working state.
ACTIVE_STATUSES = frozenset({"draft", "approved", "active"})
_CLOSED = frozenset({"done", "abandoned"})
_SETTABLE = frozenset({"active", "done", "abandoned"})


class PlanError(ValueError):
    """A plan call was refused; ``reason`` is typed."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


#: Typed reason: the window is unknown, so the plan is offered whole.
PLAN_WINDOW_UNKNOWN = "plan_window_unknown"


def _cut_plan(text: str) -> str | None:
    """The part of the plan offered, or ``None`` when it is offered whole.

    The plan is the agent's own file, so the only reason to cut it is the context window:
    like any one result it may use the window's share (``tools.result_share``,
    :mod:`clio_agent.tools.result_room`). The room left is not used: it is measured from
    the last prompt, which is stale at the points the plan is offered (turn start, after a
    compaction). Unknown window: there is nothing to cut to, so it is offered whole, traced
    as :data:`PLAN_WINDOW_UNKNOWN`.
    """
    from clio_agent.gact.runtime.context_tokens import _estimate_text_tokens  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415
    from clio_agent.tools.result_room import CHARS_PER_TOKEN, window_share_tokens  # noqa: PLC0415

    tokens = window_share_tokens()
    if tokens is None:
        trace.event("TOOLS", "%s: the plan is offered whole", PLAN_WINDOW_UNKNOWN)
        return None
    if _estimate_text_tokens(text) <= tokens:
        return None
    return text[: tokens * CHARS_PER_TOKEN].rstrip()


def _plan_is_file(path: Path) -> bool:
    return os.path.isfile(win_extended_path(path.absolute()))


def _read_plan_text(path: Path) -> str:
    ext = win_extended_path(path.absolute())
    if not os.path.isfile(ext):
        return ""
    with open(ext, encoding="utf-8") as fh:
        return fh.read()


def _write_plan_text(path: Path, text: str) -> None:
    ext = win_extended_path(path.absolute())
    os.makedirs(os.path.dirname(ext), exist_ok=True)
    with open(ext, "w", encoding="utf-8") as fh:
        fh.write(text)


def plan_state(session: Any) -> dict[str, Any]:
    """``{path, status, text, exists}`` for a session's plan (text ``""`` when absent)."""
    metadata = getattr(session, "metadata", None) or {}
    path = str(metadata.get("plan_file") or "")
    status = str(metadata.get(PLAN_STATUS_KEY) or "")
    text = ""
    if path:
        try:
            text = _read_plan_text(Path(path))
        except OSError:
            text = ""
    return {"path": path, "status": status, "text": text, "exists": bool(path and text)}


def rail_plan(session: Any, app: Any = None) -> dict[str, Any] | None:
    """The plan as the Work rail shows it, or ``None`` when the session has none.

    With ``app``, ``waiting_on`` lists the running tasks the open plan waits on.
    """
    state = plan_state(session)
    if not state["exists"]:
        return None
    status = state["status"] or "draft"
    metadata = getattr(session, "metadata", None) or {}
    origin = str(metadata.get(PLAN_ORIGIN_KEY) or "") or _ORIGIN_BY_STATUS.get(status)
    plan: dict[str, Any] = {"path": state["path"], "status": status, "text": state["text"]}
    if origin:
        plan["origin"] = origin
    if status == "abandoned" and metadata.get(ABANDON_REASON_KEY):
        plan["reason"] = str(metadata[ABANDON_REASON_KEY])
    if app is not None and status in ACTIVE_STATUSES:
        from clio_agent.gact.plan_reminder import running_waits  # noqa: PLC0415

        if waits := running_waits(app, session):
            plan["waiting_on"] = waits
    return plan


#: The origin a status implies, for plans written before the origin was recorded.
_ORIGIN_BY_STATUS = {
    "draft": "plan_mode",
    "approved": "plan_mode",
    "active": "outside_plan_mode",
}


def set_plan_status(app: Any, session_id: str, status: str) -> None:
    """Record the plan's status (``approved`` is set when plan_exit is approved)."""
    app.state.sessions.update(session_id, metadata_patch={PLAN_STATUS_KEY: status})


def _digest(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def plan_injection(app: Any, session_id: str, session: Any, *, force_full: bool = False) -> str:
    """The plan as working state, while it is active (:data:`ACTIVE_STATUSES`) outside plan mode.

    In plan mode the plan-mode reminder already names the file. The model judges whether
    the plan still applies; CLIO only says it exists and shows it. A plan the person edited
    on the Work rail is offered in any mode, once, marked as theirs. The wording is the
    reminders ``plan``, ``plan_person_edit`` and ``plan_truncated``.

    A plan whose text is what the agent's last ``plan_update`` wrote is returned
    :func:`~clio_agent.injections.held_by` ``plan_update``: the recorder skips it while
    such a call is in context. ``force_full`` (right after a compaction) offers it plainly.
    """
    from clio_agent import injections  # noqa: PLC0415

    state = plan_state(session)
    if not state["exists"]:
        return ""
    where = {"app": app, "session_id": session_id}
    text = state["text"].strip()
    if (cut := _cut_plan(text)) is not None:
        note = injections.render(PLAN_TRUNCATED_SOURCE, {"path": state["path"]}, **where)
        text = cut + (f"\n\n{note}" if note else "")
    if (getattr(session, "metadata", None) or {}).get(PERSON_EDIT_KEY):
        edited = injections.render(
            PLAN_PERSON_EDIT_SOURCE, {"path": state["path"], "plan": text}, **where
        )
        if edited is not None:  # switched off: the plan is offered as usual below
            return edited
    if str(getattr(session, "mode", "") or "") == "plan" or state["status"] not in ACTIVE_STATUSES:
        return ""
    variables = {"status": state["status"], "path": state["path"], "plan_text": text}
    offered = injections.render(PLAN_SOURCE, variables, **where) or ""
    written = (getattr(session, "metadata", None) or {}).get(WRITTEN_KEY)
    if offered and not force_full and written == _digest(state["text"]):
        return injections.held_by(offered, "plan_update")
    return offered


def mark_person_edit(app: Any, session_id: str) -> None:
    """The person saved an edit of the plan: offer it to the agent at its next step."""
    app.state.sessions.update(session_id, metadata_patch={PERSON_EDIT_KEY: True})


def take_person_edit(app: Any, session_id: str) -> str:
    """The person's edited plan to offer now (``""`` when there is none), then clear the mark."""
    session = app.state.sessions.get(session_id)
    if session is None or not (session.metadata or {}).get(PERSON_EDIT_KEY):
        return ""
    text = plan_injection(app, session_id, session)
    app.state.sessions.update(session_id, metadata_patch={PERSON_EDIT_KEY: False})
    return text


def _session(app: Any, session_id: str) -> Any:
    session = app.state.sessions.get(session_id)
    if session is None:
        raise PlanError("The conversation could not be found.", "no_active_session")
    return session


def _plan_path(app: Any, session_id: str, session: Any) -> Path:
    from clio_agent.gact.plan_mode import (  # noqa: PLC0415
        _compute_plan_file_path,
        _session_plans_dir,
    )
    from clio_agent.gact.plan_review import ensure_owned_plan_directory  # noqa: PLC0415

    recorded = str((getattr(session, "metadata", None) or {}).get("plan_file") or "")
    path = Path(recorded) if recorded else _compute_plan_file_path(app, session_id, session)
    owned = _session_plans_dir(app, session, fallback=path.resolve(strict=False).parent)
    ensure_owned_plan_directory(str(path), owned_directory=owned)
    if not recorded:
        app.state.sessions.update(session_id, metadata_patch={"plan_file": str(path)})
    return path


def enter_plan(app: Any, session_id: str, reason: str = "") -> str:
    """Switch the session to plan mode; the plan-mode reminder is the result."""
    from clio_agent.gact.plan_mode import plan_mode_reminder  # noqa: PLC0415

    session = _session(app, session_id)
    if str(getattr(session, "mode", "") or "") != "plan":
        app.state.sessions.update(
            session_id,
            mode="plan",
            metadata_patch={PLAN_STATUS_KEY: "draft", PLAN_ORIGIN_KEY: "plan_mode"},
        )
    session = _session(app, session_id)
    _plan_path(app, session_id, session)
    session = _session(app, session_id)
    reminder = plan_mode_reminder(app, session_id, session, force_full=True)
    head = f"Plan mode entered{f' ({reason.strip()})' if reason.strip() else ''}."
    return f"{head}\n\n{reminder}".strip()


def _record_plan_version(
    app: Any,
    session_id: str,
    path: Path,
    *,
    source: str = "plan_update",
) -> None:
    """Record a plan write as an immutable artifact version at the moment it happens."""
    if not _plan_is_file(path):
        return
    try:
        from clio_agent.gact import context as _ctx  # noqa: PLC0415
        from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
            _session_workspace_id,
            _workspace_root,
            mint_artifact_outcome,
        )
        from clio_agent.gact.artifacts.records import ArtifactKind, Mechanism  # noqa: PLC0415
        from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415
        from clio_agent.gact.plan_reuse import SAVED_PLAN_KIND  # noqa: PLC0415

        workspace_id = _session_workspace_id(app, session_id)
        if not workspace_id:
            return
        root = _workspace_root(app, workspace_id)
        if root is None:
            return
        ingested = ingest_artifact_identity(app, path, workspace_root=root)
        is_person = source == "person_edit"
        turn_id = "" if is_person else (_ctx.active_turn_id() or "")
        trace_id = "" if is_person else (_ctx.active_trace_id() or "")
        summary = "Edited plan document" if is_person else "Updated plan document"
        producer: dict[str, Any] = (
            {
                "designation": "plan-person-edit",
                "actor": "user",
                "summary": summary,
                "session_id": session_id,
                "turn_id": "",
            }
            if is_person
            else {
                "designation": "plan-update",
                "tool": "plan_update",
                "summary": summary,
                "session_id": session_id,
                "turn_id": turn_id,
            }
        )
        mint_artifact_outcome(
            app,
            session_id,
            name=path.name,
            workspace_id=workspace_id,
            evidence=ingested.evidence,
            kind=ArtifactKind(SAVED_PLAN_KIND),
            mechanism=Mechanism.HARNESS,
            producer=producer,
            custody=ingested.custody,
            path=str(path),
            annotation=summary,
            turn_id=turn_id,
            trace_id=trace_id,
            ingested=ingested,
            not_ingested_size=ingested.not_ingested_size,
        )
    except Exception:  # noqa: BLE001 - plan writes must not fail on artifact indexing
        import logging  # noqa: PLC0415

        logging.getLogger(__name__).warning(
            "plan artifact version skipped reason=plan_version_mint_failed session=%s path=%s",
            session_id,
            path,
            exc_info=True,
        )


def update_plan(
    app: Any,
    session_id: str,
    *,
    content: str | None = None,
    old: str | None = None,
    new: str | None = None,
    status: str | None = None,
    evidence: list[Any] | None = None,
    waiting_on: Any = None,
    reason: str | None = None,
    source: str = "plan_update",
) -> dict[str, Any]:
    """Write the plan or one exact passage of it, record checklist evidence, set its status.

    ``done`` is refused while an acceptance checklist item has no evidence
    (:mod:`clio_agent.gact.plan_checklist`). ``waiting_on`` links the open plan to running
    async tasks (:mod:`clio_agent.gact.plan_reminder`); closing or rewriting it ends the wait.
    """
    from clio_agent.gact import plan_checklist as checklist  # noqa: PLC0415
    from clio_agent.gact import plan_checks  # noqa: PLC0415
    from clio_agent.gact import plan_reminder as reminder  # noqa: PLC0415

    session = _session(app, session_id)
    if content is None and old is None and not status and evidence is None and waiting_on is None:
        raise PlanError(
            "Give content, an old/new passage, evidence, a status, or waiting_on.",
            "plan_update_empty",
        )
    if status and status not in _SETTABLE:
        raise PlanError("status may be active, done, or abandoned.", "plan_status_invalid")
    if status == "abandoned" and not (reason or "").strip():
        raise PlanError(
            "Status abandoned needs reason: what was reached, and how the work changed course "
            "from the plan (findings changed the question, or the person told you to stop or "
            "set a different goal; a no to one request is not that). The plan stays open.",
            "plan_abandon_unexplained",
        )
    waits = reminder.check_wait(app, session_id, waiting_on) if waiting_on is not None else None
    if waits and status:
        raise PlanError(
            f"A plan set {status} waits on nothing; give waiting_on only while it stays open.",
            "plan_wait_with_close",
        )
    path = _plan_path(app, session_id, session)
    before = _read_plan_text(path)
    change, after = "", before
    if content is not None:
        if not content.strip():
            raise PlanError("content is empty; give the whole plan.", "plan_content_empty")
        change, after = "whole", content.rstrip() + "\n"
    elif old is not None:
        if new is None:
            raise PlanError("Give new with old.", "plan_passage_incomplete")
        count = before.count(old) if old else 0
        if count != 1:
            raise PlanError(
                f"old must appear exactly once in the plan; it appears {count} times.",
                "plan_passage_not_unique" if count else "plan_passage_missing",
            )
        change, after = "passage", before.replace(old, new, 1)
    metadata = getattr(session, "metadata", None) or {}
    current = str(metadata.get(PLAN_STATUS_KEY) or "")
    reopened = (
        (bool(change) and (current in _CLOSED or not current))
        or (status == "active" and current in _CLOSED)
        or (
            current == "abandoned"
            and status != "abandoned"
            and (evidence is not None or waiting_on is not None)
        )
    )
    if waits and not (after.strip() and (reopened or current not in _CLOSED)):
        raise PlanError(
            f"The plan is {current or 'not written'}, so there is no open plan to wait for.",
            "plan_wait_no_open_plan",
        )
    items = checklist.checklist_items(after)
    given = checklist.parse_evidence(evidence, items)
    bound = plan_checks.bound_items(app, session_id, items)
    checklist.refuse_bound_evidence(items, given, bound)
    if status == "done":
        open_checks = plan_checks.open_study_checks(app, session_id)
        if open_checks:
            message = (
                f"The plan stays {current or 'open'}: this conversation is in a study, and "
                f"{len(open_checks)} of its checks {'are' if len(open_checks) != 1 else 'is'} "
                "still open (a check with no outcome, or a target with no passing run):\n"
                f"{plan_checks.open_study_checks_text(open_checks)}\n"
                "A plan in a study closes when every check has an outcome and every target "
                "has a passing run. Run what decides each one and log the observation with "
                "its outcome; or ask the person to waive a check, or supersede it with one "
                "the person agrees to. Nothing in this call was written."
            )
            plan_checks.record_refused_close(app, session_id, open_checks, message)
            raise PlanError(message, "plan_checks_open")
    if status == "done" and items:
        held = {} if reopened else checklist.evidence_of(session)
        rows = checklist.rows_with(items, {**held, **given}, bound)
        if checklist.unanswered_items(rows):
            if not change:  # nothing else in this call: keep what was given for the retry
                checklist.record_evidence(app, session_id, session, items, given)
            raise PlanError(
                checklist.unanswered_message(rows, current, kept=not change),
                "plan_checklist_unanswered",
            )
    if change:
        _write_plan_text(path, after)
        _record_plan_version(app, session_id, path, source=source)
    if reopened:
        checklist.clear_evidence(app, session_id)
        session = _session(app, session_id)
    if items and (given or change):
        checklist.record_evidence(app, session_id, session, items, given)
    if status:
        next_status = status
    elif reopened or not current:
        # Writing or resuming a plan after it was closed (or before any) makes it current again.
        next_status = "draft" if str(getattr(session, "mode", "")) == "plan" else "active"
    else:
        next_status = current
    if next_status != current and next_status in {"draft", "active"}:
        patch: dict[str, Any] = {PLAN_STATUS_KEY: next_status}
        if not metadata.get(PLAN_ORIGIN_KEY):
            patch[PLAN_ORIGIN_KEY] = _ORIGIN_BY_STATUS[next_status]
        app.state.sessions.update(session_id, metadata_patch=patch)
    elif next_status != current:
        set_plan_status(app, session_id, next_status)
    if status or reopened:
        reminder.store_wait(app, session_id, [])
        app.state.sessions.update(
            session_id,
            metadata_patch={
                ABANDON_REASON_KEY: (reason or "").strip() if status == "abandoned" else ""
            },
        )
    if waits is not None and not status:
        reminder.store_wait(app, session_id, waits)
    _publish_work(app, session_id)
    text = _read_plan_text(path)
    result: dict[str, Any] = {
        "plan_file": str(path),
        "status": next_status,
        "change": change
        or ("status" if status else "evidence" if evidence is not None else "wait"),
        "old": old if change == "passage" else None,
        "new": new if change == "passage" else None,
        "chars": len(text),
    }
    if waits is not None and not status:
        result["waiting_on"] = waits
    if status == "abandoned":
        result["reason"] = (reason or "").strip()
    if items:
        result["checklist"] = checklist.rows_with(
            items, checklist.evidence_of(_session(app, session_id)), bound
        )
    return result


def _unfinished_todos(app: Any, session_id: str) -> int:
    """How many of the session's todos (``write_todos``) are not completed."""
    from clio_agent.gact.todos import recorded_todos  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    todos = recorded_todos(session) if session is not None else []
    return sum(1 for todo in todos if todo.get("status") != "completed")


def _publish_work(app: Any, session_id: str) -> None:
    from clio_agent.gact.work_events import publish_work_updated  # noqa: PLC0415

    publish_work_updated(app, session_id, "plan")


def _active(tool: str) -> tuple[Any, str]:
    from clio_agent.gact import context as _ctx  # noqa: PLC0415

    app, session_id = _ctx.active_app(), _ctx.active_session_id() or ""
    if app is None or not session_id:
        raise PlanError(f"{tool} needs an active conversation.", "no_active_session")
    return app, session_id


def build_plan_enter_tool() -> Any:
    """``plan_enter``: enter plan mode and return the session's plan file path."""
    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415

    def plan_enter(reason: str = "") -> str:
        """Enter plan mode to investigate and write a plan before changing anything."""
        app, session_id = _active("plan_enter")
        return enter_plan(app, session_id, reason)

    return native_tool(
        plan_enter,
        name="plan_enter",
        bookkeeping=True,
        callers="direct",
        presentation="text",
        domain="planning",
        title="Enter plan mode",
        desc=(
            "Enter plan mode when the person asks to plan something, or before work that is "
            "costly or hard to undo (jobs, spend, installs, deletions, a wide change), runs "
            "through several dependent stages whose details must be worked out first, has "
            "several sound approaches, or depends on what the person wants where their answer "
            "changes the work. Work already authorized, with one obvious way to do it, needs "
            "no plan, and its single missing detail is a question for ask_user. When there "
            "is a plan to make, enter first: the plan's questions are asked in plan mode. "
            "In plan mode the project and outside systems stay unchanged while you find out "
            "what the plan needs (reading, the web, scratch run_code, child agents, ask_user) "
            "and write it with plan_update; plan_exit hands it back for approval. A list of "
            "steps you carry out yourself is not a plan: keep it with write_todos."
        ),
        args={"reason": {"type": "string", "description": "Why planning first helps here."}},
    )


def build_plan_update_tool() -> Any:
    """``plan_update``: write the plan, replace a passage, or close it."""
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declare_structured_content,
        native_tool,
    )
    from clio_agent.gact.session_plan_presentation import present  # noqa: PLC0415

    def plan_update(
        content: str | None = None,
        old: str | None = None,
        new: str | None = None,
        status: str | None = None,
        evidence: list[Any] | None = None,
        waiting_on: list[str] | None = None,
        reason: str | None = None,
    ) -> str:
        """Write the whole plan, replace one exact passage, give checklist evidence, or close it."""
        app, session_id = _active("plan_update")
        result = update_plan(
            app,
            session_id,
            content=content,
            old=old,
            new=new,
            status=status,
            evidence=evidence,
            waiting_on=waiting_on,
            reason=reason,
        )
        if result["change"] in {"whole", "passage"}:  # the agent holds this text as this call
            text = _read_plan_text(Path(result["plan_file"]))
            app.state.sessions.update(session_id, metadata_patch={WRITTEN_KEY: _digest(text)})
        declare_structured_content(result)
        what = {
            "whole": "Plan written",
            "passage": "Plan passage replaced",
            "evidence": "Checklist evidence recorded",
            "wait": "Plan wait set",
        }.get(result["change"], "Plan status set")
        reply = f"{what} ({result['status']}, {result['plan_file']})."
        rows = result.get("checklist") or []
        if rows:
            answered = sum(1 for row in rows if row["evidence"])
            reply += (
                f" Acceptance checklist: {len(rows)} item{'s' if len(rows) != 1 else ''}, "
                f"{answered} with evidence"
            )
            if result["status"] == "done":
                bound = [
                    str(row["evidence"]) for row in rows if row.get("check") and row.get("evidence")
                ]
                reply += f" ({'; '.join(bound)})." if bound else "."
            else:
                reply += "; done takes evidence for each."
        if result["status"] == "done" and (left := _unfinished_todos(app, session_id)):
            reply += f" The todos still list {left} item{'s' if left != 1 else ''} not completed."
        waits = result.get("waiting_on")
        if waits:
            named = "; ".join(f"{w['label'] or w['kind']} ({w['handle']})" for w in waits)
            reply += (
                f" Waiting on: {named}. Its outcome wakes this conversation; until it ends, "
                "the turn can end without a plan reminder."
            )
        elif waits is not None:
            reply += " The plan waits on nothing."
        return reply

    return native_tool(
        plan_update,
        name="plan_update",
        bookkeeping=True,
        callers="direct",
        presentation=present,
        domain="planning",
        title="Update plan",
        desc=(
            "Write the plan document and keep it current as it grows: content writes the "
            "whole plan; old and new replace one exact passage. Not for step lists or "
            "progress: keep those with write_todos. The plan's acceptance checklist is the "
            "section headed 'Acceptance checklist' (a heading or a bold line); its items are "
            "that section's top-level list items or table rows, numbered from 1. A plan being "
            "carried out ends in one of two ways. Status active reopens a saved or abandoned plan "
            "you are carrying out without rewriting it. Status done needs evidence for every item: "
            'give evidence=[{"item": <number>, "evidence": "what showed it"}], with done or '
            "before it as you check each item. An item that is a check of a study takes its "
            "evidence from the check's recorded runs and none in words, and a plan in a study "
            "closes once every check has an outcome and every target a passing run. Status abandoned is for when the work changed "
            "course from the plan (findings changed the question, or the person told you to "
            "stop or set a different goal; a no to one request is not that): give reason, what was reached and why the plan no longer holds. It is not "
            "a way out of unfinished items. While the plan is open, a turn that ends is "
            "reminded of it, unless it ends on a question to the person or waits on running "
            "work: waiting_on links the plan to async tasks you started that are still "
            "running (a background command, a child agent, a relay operation, a flow), by "
            "their task handles; each one's outcome wakes this conversation. [] ends the wait."
        ),
        args={
            "content": {"type": "string", "description": "The whole plan, as Markdown."},
            "old": {"type": "string", "description": "A passage that appears once in the plan."},
            "new": {"type": "string", "description": "What replaces old."},
            "status": {"type": "string", "enum": ["active", "done", "abandoned"]},
            "reason": {
                "type": "string",
                "description": "With status abandoned: what was reached, and how the work "
                "changed course from the plan.",
            },
            "waiting_on": {
                "type": "array",
                "description": "Handles of running async tasks the open plan waits on.",
                "items": {"type": "string"},
            },
            "evidence": {
                "type": "array",
                "description": "What showed each acceptance checklist item is met.",
                "items": {
                    "type": "object",
                    "properties": {
                        "item": {"type": "integer", "description": "The item's number, from 1."},
                        "evidence": {
                            "type": "string",
                            "description": "The result that showed it: a test, a measurement, "
                            "an inspected output, a job's final state.",
                        },
                    },
                    "required": ["item", "evidence"],
                },
            },
        },
    )
