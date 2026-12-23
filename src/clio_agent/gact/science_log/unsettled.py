"""What a study still shows as open or undecided when a conclusion is written.

A conclusion says the study reached an answer, yet the question it answers, the
hypotheses it weighed, and any methods (experiments) still marked ``planned``,
``running`` or ``unknown`` keep those open statuses until ``set_status`` records how
they ended or that the person deferred them (or a ``ran`` link names its run). A reader of the Science log would
otherwise see a concluded study holding stale planned work or an open question. The log
does not decide those outcomes; it reports, in the app's own words and with helper-branch
attribution, which entries still wait to be closed.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from clio_agent.gact.science_log.entries import SET_ASIDE

#: Statuses that mean "nobody has recorded how this ended", per entry type.
#: Note: ``conflict`` (``open`` = unresolved disagreement kept as a standing caveat),
#: ``check`` (``open`` = active standing check whose verdict is derived from Observations
#: and gated at conclusion write time by
#: :func:`clio_agent.gact.science_log.checks.gate_conclusion`), and experiments in
#: ``awaiting_verdict`` (which automatically transition to ``done`` once their tested
#: hypothesis is settled or a conclusion cites their results) are intentionally excluded.
UNSETTLED: dict[str, frozenset[str]] = {
    "question": frozenset({"open"}),
    "hypothesis": frozenset({"open"}),
    "experiment": frozenset({"planned", "running", "unknown"}),
}
LABEL_CHARS = 60


def _link_targets(entry: Mapping[str, Any], relation: str) -> list[str]:
    links = entry.get("links")
    if isinstance(links, Mapping):
        raw = links.get(relation)
        if isinstance(raw, list | tuple | set):
            return [str(v) for v in raw if v]
        return [str(raw)] if raw else []
    if isinstance(links, Iterable) and not isinstance(links, str | bytes):
        return [
            str(row["to"])
            for row in links
            if isinstance(row, Mapping) and row.get("relation") == relation and row.get("to")
        ]
    return []


def _label(entry: dict[str, Any]) -> str:
    fields = entry.get("fields") or {}
    for key in ("statement", "claim", "method", "description"):
        value = fields.get(key)
        if isinstance(value, str) and value.strip():
            text = " ".join(value.split())
            return text if len(text) <= LABEL_CHARS else text[: LABEL_CHARS - 1].rstrip() + "…"
    return ""


def _root_branch(entries: list[dict[str, Any]]) -> str:
    for entry in entries:
        if entry.get("type") == "question" and entry.get("id") == entry.get("study"):
            return str(entry.get("branch") or "")
    for entry in entries:
        if entry.get("type") == "question":
            return str(entry.get("branch") or "")
    return ""


def _branch_attribution(
    app: Any, branch_id: str, *, root_branch: str = "", concluding_branch: str = ""
) -> str:
    """Human attribution for an entry written on a different branch (e.g. a helper sub-agent)."""
    if not branch_id or (concluding_branch and branch_id == concluding_branch):
        return ""
    if root_branch and branch_id == root_branch:
        return "main conversation"
    sessions = getattr(getattr(app, "state", None), "sessions", None) if app is not None else None
    session = sessions.get(branch_id) if sessions is not None and hasattr(sessions, "get") else None
    if session is None:
        return f"branch {branch_id}"
    metadata = dict(getattr(session, "metadata", None) or {})
    step = metadata.get("workflow_step_of") or {}
    origin = metadata.get("fork_origin") or {}
    title = str(
        metadata.get("subagent_name")
        or (step.get("step") if isinstance(step, Mapping) else "")
        or getattr(session, "title", "")
        or ""
    ).strip()
    if isinstance(step, Mapping) and step:
        relation = "step"
    elif isinstance(origin, Mapping) and origin:
        relation = "fork" if (origin.get("author") or {}).get("kind") == "agent" else "branch"
    elif getattr(session, "parent_session_id", ""):
        relation = "delegated"
    else:
        relation = "helper"
    if relation in {"step", "delegated", "helper"}:
        if title:
            return f"helper '{title}' ({relation})"
        return f"helper {branch_id} ({relation})"
    if title:
        return f"{relation} '{title}'"
    return f"{relation} {branch_id}"


def _experiment_detail(
    entry: dict[str, Any], all_entries: list[dict[str, Any]], labels: dict[str, str]
) -> str:
    status = str(entry.get("status") or "")
    if status == "running":
        return "run still in progress"
    if status == "unknown":
        return "run state unknown; CLIO cannot tell whether it is still running"
    exp_id = str(entry.get("id") or "")
    aside: list[tuple[str, str]] = []
    for candidate in all_entries:
        if candidate.get("type") != "observation":
            continue
        obs_status = str(candidate.get("status") or "")
        if obs_status not in SET_ASIDE:
            continue
        if exp_id in _link_targets(candidate, "experiment"):
            obs_id = str(candidate.get("id") or "")
            aside.append((labels.get(obs_id, obs_id or "Result"), obs_status))
    if aside:
        names = ", ".join(name for name, _ in aside)
        verbs = sorted({st for _, st in aside})
        verb = verbs[0] if len(verbs) == 1 else "/".join(verbs)
        noun = "result" if len(aside) == 1 else "results"
        copula = "was" if len(aside) == 1 else "were"
        return f"{noun} {names} {copula} {verb}; no run is linked to it"
    return "no run linked to it"


def unsettled(
    entries: list[dict[str, Any]],
    *,
    branch: str = "",
    all_entries: list[dict[str, Any]] | None = None,
    concluding_branch: str = "",
    app: Any = None,
) -> list[dict[str, str]]:
    """Entries of a study (as :meth:`ScienceLog.effective` gives them) not yet closed.

    ``branch`` narrows it to one branch's entries; empty reads every entry passed in.
    ``all_entries`` supplies full study context for consistent app labels and superseded-run
    lookup when ``entries`` is already scoped (for example to pre-conclusion entries).
    """
    from clio_agent.gact.science_log.report import human_entry_labels  # noqa: PLC0415

    context_entries = all_entries if all_entries is not None else entries
    labels = human_entry_labels(context_entries)
    root = _root_branch(context_entries)
    out: list[dict[str, str]] = []
    for entry in entries:
        kind, status = str(entry.get("type") or ""), str(entry.get("status") or "")
        if status not in UNSETTLED.get(kind, ()):
            continue
        entry_branch = str(entry.get("branch") or "")
        if branch and entry_branch != branch:
            continue
        eid = str(entry["id"])
        row: dict[str, str] = {
            "id": eid,
            "type": kind,
            "name": labels.get(eid, kind),
            "status": status,
            "label": _label(entry),
        }
        if entry_branch:
            row["branch"] = entry_branch
        attribution = _branch_attribution(
            app, entry_branch, root_branch=root, concluding_branch=concluding_branch
        )
        if attribution:
            row["from_branch"] = attribution
        if kind == "experiment":
            row["detail"] = _experiment_detail(entry, context_entries, labels)
        out.append(row)
    return out


def open_conflicts(
    entries: list[dict[str, Any]],
    *,
    all_entries: list[dict[str, Any]] | None = None,
    concluding_branch: str = "",
    app: Any = None,
) -> list[dict[str, str]]:
    """Open conflicts in the study, formatted in the app's own words (advisory, non-blocking)."""
    from clio_agent.gact.science_log.report import human_entry_labels  # noqa: PLC0415

    context_entries = all_entries if all_entries is not None else entries
    labels = human_entry_labels(context_entries)
    root = _root_branch(context_entries)
    out: list[dict[str, str]] = []
    for entry in entries:
        if entry.get("type") != "conflict" or str(entry.get("status") or "") != "open":
            continue
        eid = str(entry["id"])
        entry_branch = str(entry.get("branch") or "")
        row: dict[str, str] = {
            "id": eid,
            "type": "conflict",
            "name": labels.get(eid, "Conflict"),
            "status": "open",
            "label": _label(entry),
        }
        if entry_branch:
            row["branch"] = entry_branch
        attribution = _branch_attribution(
            app, entry_branch, root_branch=root, concluding_branch=concluding_branch
        )
        if attribution:
            row["from_branch"] = attribution
        out.append(row)
    return out


def _format_row(row: dict[str, str]) -> str:
    name = row.get("name") or row["type"]
    meta_parts = [f"{row['type']} {row['id']}", row["status"]]
    if row.get("detail"):
        meta_parts.append(row["detail"])
    if row.get("from_branch"):
        meta_parts.append(f"from {row['from_branch']}")
    head = f"{name} ({'; '.join(meta_parts)})"
    return f"{head}: {row['label']}" if row.get("label") else head


def said(rows: list[dict[str, str]]) -> str:
    """One clear sentence for the person and the agent; empty when everything is closed."""
    if not rows:
        return ""
    listed = "; ".join(_format_row(row) for row in rows)
    types_present = {row.get("type") for row in rows}
    actions: list[str] = []
    if "question" in types_present:
        actions.append("a question as answered or superseded")
    if "hypothesis" in types_present:
        actions.append("an idea (hypothesis) as supported, refuted or superseded")
    if "experiment" in types_present:
        actions.append(
            "a planned or running method (experiment) as superseded or abandoned, or "
            "deferred if the person wants it kept for later (or link its run to it as ran "
            "if that run still belongs in the study)"
        )
    guidance = (
        f"set_status records how each ended ({'; '.join(actions)}), with the reason."
        if actions
        else "set_status records how each ended, with the reason."
    )
    return f"Still open in this study: {listed}. {guidance}"


def said_conflicts(rows: list[dict[str, str]]) -> str:
    """Advisory sentence for open conflicts; empty when none are open."""
    if not rows:
        return ""
    listed = "; ".join(_format_row(row) for row in rows)
    return (
        f"Open conflicts in this study: {listed}. Use set_status(..., 'resolved', reason) "
        "for any disagreement that has been reconciled, or leave genuine disagreements open."
    )


__all__ = ["UNSETTLED", "open_conflicts", "said", "said_conflicts", "unsettled"]
