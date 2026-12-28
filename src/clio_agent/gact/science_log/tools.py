"""The science log's tools, claimed by the ``science-log`` plugin.

``log_entry`` writes a finding, ``link`` adds a relation later, ``set_status``
records a status change, ``query_log`` reads a study (measurements as rows),
``list_studies`` lists the workspace's studies, and ``export_measurements`` writes
measurements to a data file for the agent's own analysis. A refusal is a typed result
(``accepted: false`` with a ``reason``); the log never judges whether a claim is right.

Two writes ask the person first, on the question path a fork's approval uses: waiving a
check, and changing or withdrawing one that already has an outcome
(:mod:`clio_agent.gact.science_log.approval`).
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

from clio_agent.gact.science_log.entries import ENTRY_TYPES, EntryRejected, type_signatures
from clio_agent.gact.science_log.experiment_status import run_count
from clio_agent.gact.science_log.finish_state import undecided_after_conclusion
from clio_agent.gact.science_log.unsettled import open_conflicts, said, said_conflicts

#: Every tool name the ``science-log`` plugin may claim.
SCIENCE_LOG_TOOLS: tuple[str, ...] = (
    "log_entry",
    "link",
    "set_status",
    "query_log",
    "list_studies",
    "export_measurements",
)


def _context() -> tuple[Any, str, str]:
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.artifacts.observer_bridge import current_call_id  # noqa: PLC0415
    from clio_agent.tools.task_call_context import TASK_CALL  # noqa: PLC0415

    app, session_id = context.active_app(), context.active_session_id()
    if app is None or not session_id:
        raise RuntimeError("the science log needs an active session")
    # The call that writes the entry: its id keys the entry, so a replay writes nothing
    # twice, and it locates the turn that wrote it.
    return app, session_id, current_call_id() or TASK_CALL.get().invocation_id or uuid4().hex


def _native(func: Any, fields: str, *, read_only: bool = False, **declaration: Any) -> Any:
    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415

    return native_tool(
        func,
        presentation=f"fields:{fields}",
        domain="science",
        read_only=read_only,
        bookkeeping=True,  # the study's own record: writing it is not a run
        **declaration,
    )


def _summary(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "accepted": True,
        "id": entry["id"],
        "type": entry["type"],
        "study": entry["study"],
        "branch": entry["branch"],
        "status": entry["status"],
    }


async def _decided(
    app: Any, session_id: str, ask: dict[str, Any] | None, invocation: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """``(decision, refusal)`` for a write that may need the person's answer."""

    if ask is None:
        return None, None
    from clio_agent.gact.science_log.approval import ask_person  # noqa: PLC0415

    decision = await ask_person(app, session_id, ask, invocation)
    if decision is None:
        return None, {
            "accepted": False,
            "reason": "approval_pending",
            "error": "approval_pending: the question to the person is still open",
            "checks": [ask["check"]],
        }
    return decision, None


async def log_entry(type: str, fields: dict[str, Any], links: Any = None) -> dict[str, Any]:  # noqa: A002
    """Write one entry of the study log."""

    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    app, session_id, invocation = _context()
    log = science_log(app)
    try:
        ask = await asyncio.to_thread(log.approval_for_write, session_id, type, fields, links)
        decision, waiting = await _decided(app, session_id, ask, invocation)
        if waiting is not None:
            return waiting
        entry = await asyncio.to_thread(
            log.write, session_id, type, fields, links, invocation, decision=decision
        )
    except EntryRejected as refused:
        return refused.to_dict()
    summary = _summary(entry)
    if entry["type"] == "conclusion":
        effective = await asyncio.to_thread(log.effective, entry["study"])
        rows = undecided_after_conclusion(effective, entry["branch"], app=app)
        if rows:
            summary["unsettled"] = rows
            summary["not_closed"] = said(rows)
        conflicts = open_conflicts(effective, concluding_branch=entry["branch"], app=app)
        if conflicts:
            summary["open_conflicts"] = conflicts
            summary["open_conflicts_note"] = said_conflicts(conflicts)
    return summary


def link(from_id: str, relation: str, to_id: str) -> dict[str, Any]:
    """Add a relation between two entries of the study."""

    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    app, session_id, invocation = _context()
    try:
        return _summary(science_log(app).link(session_id, from_id, relation, to_id, invocation))
    except EntryRejected as refused:
        return refused.to_dict()


async def set_status(entry_id: str, status: str, reason: str) -> dict[str, Any]:
    """Record a status change of an entry, with its reason."""

    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    app, session_id, invocation = _context()
    log = science_log(app)
    try:
        ask = await asyncio.to_thread(log.approval_for_status, session_id, entry_id, status, reason)
        decision, waiting = await _decided(app, session_id, ask, invocation)
        if waiting is not None:
            return waiting
        entry = await asyncio.to_thread(
            log.set_status, session_id, entry_id, status, reason, invocation, decision=decision
        )
        summary = {
            **_summary(entry),
            **({"answered_by": decision["answered_by"]} if decision else {}),
        }
        effective = await asyncio.to_thread(log.effective, entry["study"])
        rows = undecided_after_conclusion(effective, session_id, app=app)
        if rows:
            summary["unsettled"] = rows
            summary["not_closed"] = said(rows)
        return summary
    except EntryRejected as refused:
        return refused.to_dict()


def _study_to_read(log: Any, session_id: str, wanted: str) -> str:
    """The caller's own study, or another study of its workspace named by id (SL12)."""

    own = log.study_of(session_id)
    if wanted and wanted != own:
        if wanted in log.workspace_studies(session_id):
            return wanted
        if log.study_sessions(wanted):
            raise EntryRejected(
                "study_outside_workspace",
                f"study {wanted!r} belongs to another workspace: a study reads the "
                "studies of its own workspace",
            )
        raise EntryRejected("study_not_found", f"no study {wanted!r} on this server")
    if own is None:
        raise EntryRejected(
            "study_missing",
            "this session is not in a study: name one of the workspace's studies in "
            "filter.study (list_studies lists them)",
        )
    return str(own)


def _select(
    app: Any, session_id: str, filter: dict[str, Any] | None
) -> tuple[str, list[dict[str, Any]]]:  # noqa: A002
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    log = science_log(app)
    wanted = dict(filter or {})
    study = _study_to_read(log, session_id, str(wanted.get("study") or ""))
    entries = log.effective(study)

    def keep(entry: dict[str, Any]) -> bool:
        if wanted.get("type") and entry["type"] not in _many(wanted["type"]):
            return False
        if wanted.get("branch") and entry["branch"] not in _many(wanted["branch"]):
            return False
        if wanted.get("status") and entry["status"] not in _many(wanted["status"]):
            return False
        if wanted.get("ids") and entry["id"] not in _many(wanted["ids"]):
            return False
        if wanted.get("links_to") and not any(
            row["to"] in _many(wanted["links_to"])
            and (not wanted.get("relation") or row["relation"] == wanted["relation"])
            for row in entry["links"]
        ):
            return False
        text = str(wanted.get("text") or "").lower()
        return not text or text in str(entry["fields"]).lower()

    selected = [entry for entry in entries if keep(entry)]
    limit = int(wanted.get("limit") or 0)
    return study, selected[-limit:] if limit > 0 else selected


def _many(value: Any) -> set[str]:
    return {str(v) for v in value} if isinstance(value, list) else {str(value)}


def query_log(filter: dict[str, Any] | None = None) -> dict[str, Any]:  # noqa: A002
    """Read a study's entries, filtered; Observations' measurements also as rows.

    Filter ``type`` accepts entry types (``"question"``, ``"hypothesis"``, ``"experiment"``,
    ``"observation"``, ``"evidence"``, ``"reframe"``, ``"conclusion"``, ``"conflict"``,
    ``"view"``, ``"check"``). Table sources on a study expose ``study://<study>/measurements``,
    ``study://<study>/entries``, ``study://<study>/checks``, and ``study://<study>/records/<view>``
    (covering questions, hypotheses, experiments, observations, conclusions, conflicts, and checks).
    """

    from clio_agent.gact.science_log.measurements import rows  # noqa: PLC0415
    from clio_agent.gact.science_log.report import report_log_read  # noqa: PLC0415
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    app, session_id, _invocation = _context()
    try:
        study, selected = _select(app, session_id, filter)
    except EntryRejected as refused:
        return refused.to_dict()
    report_log_read(
        app,
        session_id,
        study,
        observed_ids=[str(entry.get("id") or "") for entry in selected if entry.get("id")],
    )
    return {
        "study": study,
        "branch": session_id,
        "entries": selected,
        "measurements": rows(selected),
        "stops": science_log(app).stops(study),
    }


def study_summary(log: Any, study: str) -> dict[str, Any]:
    """One study as ``list_studies`` and the tab's "Builds on" show it."""

    entries = log.effective(study)
    root = next((entry for entry in entries if entry["id"] == study), None)
    everything = log.study_entries(study)

    def count(kind: str) -> int:
        return sum(1 for entry in entries if entry["type"] == kind)

    return {
        "study": study,
        "question": str(((root or {}).get("fields") or {}).get("statement") or ""),
        "session_id": str((root or {}).get("branch") or ""),
        "concluded": any(
            entry["type"] == "conclusion" and entry["status"] == "recorded" for entry in entries
        ),
        "ideas": count("hypothesis"),
        "runs": run_count(entries),
        "results": count("observation"),
        "checks": count("check"),
        "last_written": str(everything[-1].get("created_at") or "") if everything else "",
    }


def list_studies() -> dict[str, Any]:
    """The studies of this conversation's workspace."""

    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    app, session_id, _invocation = _context()
    log = science_log(app)
    own = log.study_of(session_id)
    return {
        "own_study": own or "",
        "studies": [study_summary(log, study) for study in log.workspace_studies(session_id)],
    }


def export_measurements(
    filter: dict[str, Any] | None = None, format: str = "parquet"
) -> dict[str, Any]:  # noqa: A002
    """Write the matching Observations' measurements to a data file with a manifest."""

    from clio_agent.gact.science_log.measurements import (  # noqa: PLC0415
        export_folder,
        write_export,
    )

    app, session_id, invocation = _context()
    try:
        study, selected = _select(app, session_id, {**(filter or {}), "type": "observation"})
        stem = "measurements-" + invocation.replace("/", "_")[-24:]
        written = write_export(
            export_folder(app, session_id), selected, dict(filter or {}), format, stem
        )
    except EntryRejected as refused:
        return refused.to_dict()
    return {"accepted": True, "study": study, **written}


_TYPES = ", ".join(ENTRY_TYPES)


def build_log_entry_tool() -> Any:
    return _native(
        log_entry,
        "type,id,status,reason,not_closed",
        name="log_entry",
        title="Log entry",
        desc=(
            f"Write one entry of the study log: one of {_TYPES}. fields hold the type's "
            "fields; links name the entries it relates to ({relation: id}). Per type: "
            f"{type_signatures()}. A measurement is {{metric, value?, source?: {{call, field}}, "
            "unit?, conditions?}} (source.field is a path into the call's result, such as "
            "readings.0.value); a conclusion claim is {{text, cites, analysis_call?}}. An Observation "
            "cites the recorded calls behind it in from_calls (the call: reference each tool "
            "result carries) as each empirical run lands — refuting pilots, candidate runs "
            "whose repeats disagreed, and confirmation runs alike, so every run the answer "
            "recounts is in the log; a Conclusion's claims each cite entries. A check states what "
            "must hold before the run that decides it: role objective is a target on the "
            "phenomenon or candidate that the person asked the result to reach (absent in "
            "measurement, characterization or hypothesis-testing studies with no target), "
            "while role evidence tests whether the measurement, method or model can be trusted "
            "(including plan_item checks when no target was set); method names the "
            "engine and the result field that is the verdict, basis where the criterion and "
            "its numbers came from; plan_item binds it to that item of the approved plan's "
            "acceptance checklist and takes the item's text as its statement. An Observation "
            "resolves a check with a check link and outcome {{call, field}}: the log copies "
            "the verdict from that field of the cited call's result (true or false, the text "
            "pass, fail or inconclusive, or a process's exit_code) and never takes it from "
            "your words. An incomplete read of a result is not a failed measurement or a "
            "repeat run. Record the read limitation separately from the check's verdict. "
            "Every run stays on the record under its idea: when a check is "
            "repeated across runs, each repeat is its own observation on that check so "
            "passes and failures accumulate (state mixed when both occur). A conflict "
            "(links: {between: [...]}) records disagreement on the same inputs. It starts "
            "open; describing a resolution does not change its status. conclusion_facts "
            "flags any target cited from a passing repeat "
            "when other repeats on the same inputs failed. A Conclusion is "
            "accepted when every check in its scope has an outcome, a claim cites a passing "
            "run of each objective, and either an evidence check has an outcome or "
            "unvalidated says what could not be checked here and why. When a run refutes an "
            "initial hypothesis or surfaces a law or candidate explanation not yet in the "
            "study, that new explanation is its own hypothesis entry with its own experiment "
            "and confirmation observations rather than an untested claim placed straight "
            "into conclusion. A hypothesis may record where it came from (arises_from in "
            "links: the observations, evidence or hypotheses that prompted it or the ideas "
            "it combines); a question may record an earlier question of this study that it "
            "changes (reframes) or the conclusion or question of an earlier study it starts "
            "from (builds_on). A view attaches a "
            "dashboard this conversation published (dashboard_id: the report id "
            "publish_dashboard_report returned; build it with the create-dashboard skill) to "
            "the study; its charts and tables can read study://<study>/measurements, "
            "/entries, /checks or /records/<name>, which stay current as entries arrive. Returns the "
            "entry id; a conclusion also returns the entries of the study (including helper "
            "branches) still open, planned or running (not_closed); a refusal names its reason."
        ),
        args={
            "type": {"type": "string", "enum": list(ENTRY_TYPES)},
            "fields": {
                "type": "object",
                "description": (
                    "Type-specific fields object (no extra keys). Follow exact field types "
                    f"and enum literals: {type_signatures()}."
                ),
            },
            "links": {
                "anyOf": [{"type": "object"}, {"type": "array"}, {"type": "null"}],
                "default": None,
            },
        },
    )


def build_link_tool() -> Any:
    return _native(
        link,
        "id,type,reason",
        name="link",
        title="Link entries",
        desc="Add a relation between two entries of the study, such as evidence that "
        "supports another branch's hypothesis. ran links an experiment to a run of it: to_id "
        "is the call: reference its tool result carries, linked as the run starts so the "
        "experiment shows running while it runs. Only runs linked this way count toward "
        "its status; calls an observation cites, such as input reads or setup, are evidence, "
        "not runs.",
        args={
            "from_id": {"type": "string"},
            "relation": {
                "type": "string",
                "enum": [
                    "supports",
                    "refutes",
                    "relates_to",
                    "cites",
                    "derived_from",
                    "answers",
                    "merges",
                    "ran",
                ],
            },
            "to_id": {"type": "string"},
        },
    )


def build_set_status_tool() -> Any:
    return _native(
        set_status,
        "id,status,reason,not_closed",
        name="set_status",
        title="Set entry status",
        desc="Record a status change of an entry (for a question: answered or superseded; "
        "for a hypothesis: supported, refuted or superseded; for a dropped, unrun or "
        "superseded experiment: abandoned or superseded; deferred for one the person wants "
        "kept for later), with the reason. For a conflict, use "
        "resolved with the evidence that reconciled it, or open while the disagreement stands. An "
        "incorrect observation can be superseded by a corrected reading of the same run; "
        "a later run does not supersede an earlier failure. Experiment running, unknown, "
        "awaiting_verdict and done states come automatically from the runs linked to it and "
        "verdicts. The entry "
        "itself is never edited. Waiving a check (status waived) asks the person first and "
        "records who answered; so does withdrawing a check that already has an outcome. A "
        "no returns not_approved and the check stays open.",
        args={
            "entry_id": {"type": "string"},
            "status": {"type": "string"},
            "reason": {"type": "string"},
        },
    )


def build_query_log_tool() -> Any:
    return _native(
        query_log,
        "study,branch",
        name="query_log",
        title="Query study log",
        desc=(
            "Read the study's entries, every branch's, with sources and current status. "
            "filter may hold type (question, hypothesis, experiment, observation, evidence, "
            "reframe, conclusion, conflict, view, check — across questions, hypotheses, "
            "experiments, observations, conclusions, conflicts, and checks), branch, status, "
            "ids, links_to (with relation), text and limit. Observations' measurements also "
            "come back as rows. A check comes back with what the log derives for it (derived: "
            "its state, its results, its outcomes grouped by idea, and whether it was written "
            "after a run or changed after a result), a conclusion with the checks in its "
            "scope, and stops lists the writes the log refused and the person's decisions. "
            "Table views can also read study://<study>/checks alongside /measurements, "
            "/entries, and /records/<name>. filter.study reads another study of this "
            "workspace by its id (list_studies gives the ids): what an earlier study found "
            "can inform this one, and stays that study's record."
        ),
        args={"filter": {"anyOf": [{"type": "object"}, {"type": "null"}], "default": None}},
        read_only=True,
    )


def build_list_studies_tool() -> Any:
    return _native(
        list_studies,
        "own_study",
        name="list_studies",
        title="List studies",
        desc=(
            "List the studies of this workspace: each one's id, its root question, whether "
            "it is concluded, how many ideas, runs (calls linked to an experiment as ran), "
            "results (observations) and checks it holds and when it was last written. Read "
            "one with query_log and filter.study."
        ),
        args={},
        read_only=True,
    )


def build_export_measurements_tool() -> Any:
    return _native(
        export_measurements,
        "output_path,saved_path,reason",
        name="export_measurements",
        title="Export measurements",
        desc=(
            "Write the measurements of the Observations matching filter to a data file "
            "(parquet, or csv) next to a manifest with the Observation ids, condition keys "
            "and the file's SHA-256, for your own analysis code."
        ),
        args={
            "filter": {"anyOf": [{"type": "object"}, {"type": "null"}], "default": None},
            "format": {"type": "string", "enum": ["parquet", "csv"], "default": "parquet"},
        },
    )


BUILDERS = {
    "log_entry": build_log_entry_tool,
    "link": build_link_tool,
    "set_status": build_set_status_tool,
    "query_log": build_query_log_tool,
    "list_studies": build_list_studies_tool,
    "export_measurements": build_export_measurements_tool,
}

__all__ = ["BUILDERS", "SCIENCE_LOG_TOOLS", "study_summary"]
