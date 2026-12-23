"""A plan's acceptance checklist bound to the study's checks.

A check that names ``plan_item: n`` is that item of the approved plan: the log copied the
item's text as the check's statement when it was written. From then on the item's evidence
is read from the check and is not given in words:

* an objective item's evidence is empty until its check has a passing run, and then lists
  the passing runs;
* an evidence item's evidence is empty until its check has an outcome, and then lists every
  standing outcome;
* a waived check's item reads the waive, with who allowed it.

A plan of a conversation in a study closes only when every standing check of the study has
an outcome and every objective has a passing run (:func:`open_study_checks`). Nothing here
judges a value: the readings are the log's own derived facts.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

__all__ = [
    "bound_items",
    "open_study_checks",
    "open_study_checks_text",
    "record_refused_close",
]


def _log(app: Any) -> Any:
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    return science_log(app) if getattr(app.state, "task_history", None) is not None else None


def _evidence(check: dict[str, Any]) -> str:
    derived = check.get("derived") or {}
    outcomes = list(derived.get("outcomes") or [])
    if check.get("status") == "waived":
        by = check.get("status_by") or {}
        who = str(by.get("id") or by.get("policy") or by.get("kind") or "")
        reason = str(check.get("status_reason") or "").strip()
        return f"waived{' by ' + who if who else ''}: {reason} (check {check['id']})"
    if (check.get("fields") or {}).get("role") == "objective":
        outcomes = [row for row in outcomes if row.get("value") == "pass"]
    if not outcomes:
        return ""
    listed = ", ".join(f"{row['value']} ({row['observation']})" for row in outcomes)
    return f"check {check['id']}: {listed}"


def bound_items(app: Any, session_id: str, items: list[str]) -> dict[int, dict[str, str]]:
    """``{item number: {"check", "evidence"}}`` for the checklist items a standing check is.

    A check binds an item when it names its number, was written in this conversation's task
    tree and still carries the item's text. The newest such check wins.
    """

    log = _log(app)
    study = log.study_of(session_id) if log is not None else None
    if not study or not items:
        return {}
    index = app.state.task_history.index
    bound: dict[int, dict[str, str]] = {}
    for entry in log.effective(study):
        if entry.get("type") != "check" or entry.get("status") not in {"open", "waived"}:
            continue
        fields = entry.get("fields") or {}
        number = fields.get("plan_item")
        if not isinstance(number, int) or not 1 <= number <= len(items):
            continue
        if index.session_root(str(entry.get("branch") or "")) != session_id:
            continue
        if str(fields.get("statement") or "") != items[number - 1]:
            continue
        bound[number] = {"check": str(entry["id"]), "evidence": _evidence(entry)}
    return bound


def open_study_checks(app: Any, session_id: str) -> list[dict[str, Any]]:
    """The checks of ``session_id``'s study that hold a plan open, or ``[]`` outside one."""

    from clio_agent.gact.science_log.checks import open_checks  # noqa: PLC0415

    log = _log(app)
    study = log.study_of(session_id) if log is not None else None
    return open_checks(log.effective(study)) if study else []


def open_study_checks_text(rows: list[dict[str, Any]]) -> str:
    from clio_agent.gact.science_log.checks import open_checks_text  # noqa: PLC0415

    return open_checks_text(rows)


def record_refused_close(
    app: Any, session_id: str, rows: list[dict[str, Any]], message: str
) -> None:
    """Put a plan close refused over open checks on the study's record."""

    from clio_agent.gact.artifacts.observer_bridge import current_call_id  # noqa: PLC0415
    from clio_agent.gact.science_log.entries import EntryRejected  # noqa: PLC0415

    log = _log(app)
    if log is None:
        return
    refused = EntryRejected("plan_checks_open", message, checks=[str(row["id"]) for row in rows])
    log.record_stop(session_id, "close_plan", refused, current_call_id() or uuid4().hex)
