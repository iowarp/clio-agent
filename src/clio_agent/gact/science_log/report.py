"""Study report compilation, versioning, tool surface, and side-session writer (SL10).

A study report lives at ``studies/<study>/report.md`` inside the parent session's
workspace, registered and versioned in the workspace's ``ArtifactRegistry`` so
repeated runs advance ``v1 -> v2 -> ...`` and ``WorkspaceFileComments`` attaches
comments to the exact ``(artifact_id, version)``.

The report writer runs in an ephemeral ``study-report-side`` session with the
parent's user messages and context files. Its ACL allows read-only tools plus the
single write tool :func:`write_study_report`, never touching the parent transcript
or the ``ScienceLog``. Regardless of what prose the model produces, the server
compiles the ``## Checks`` table directly from ``study://<study>/checks`` and
normalizes every ``science-entry://`` citation to SL1's plain words.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from clio_agent.gact import context as _ctx
from clio_agent.gact.agents.tool_instrumentation import native_tool
from clio_agent.gact.science_log import checks as _checks
from clio_agent.gact.science_log.sources import source_rows
from clio_agent.gact.science_log.store import science_log
from clio_agent.gact.side_sessions import (
    SIDE_SESSION_METADATA_KEY,
    is_report_writer_side_session,
    open_report_side_session,
    same_report_writer,
)
from clio_agent.gact.transcript_reads import session_messages
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.sessions import Session

#: Tool name exposed ONLY to study-report side sessions.
WRITE_STUDY_REPORT_TOOL_NAME = "write_study_report"

#: HTML comment marker placed on line 1 of ``studies/<study>/report.md``.
_HEADER_PREFIX = "<!-- clio-study-report: "
_HEADER_SUFFIX = " -->"
_HEADER_RE = re.compile(r"^\s*<!--\s*clio-study-report:\s*(\{.*?\})\s*-->\s*\n*", re.DOTALL)

#: Placeholder marker the writer may place where ``## Checks`` belongs.
CHECKS_PLACEHOLDER = "<!-- checks-table -->"

#: Matches Markdown links targeting a science-log entry.
_SCIENCE_LINK_RE = re.compile(r"\[([^\]]*)\]\((science-entry:(?://[^/\s)]+/)?(e_[0-9a-f]{6,}))\)")
#: Matches any raw entry id token (``e_...``) outside a Markdown link URL.
_RAW_ID_RE = re.compile(r"\b(e_[0-9a-f]{6,})\b")
#: Matches a Markdown link so bare-id scrubbing never alters link URLs.
_ANY_LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*\)")
#: Matches a model-authored ``## Checks`` section (replaced by the server table).
_CHECKS_SECTION_RE = re.compile(r"(?ms)^##\s+Checks\b[^\n]*\n.*?(?=^##\s+|\Z)")
#: Matches a ``## Not checked`` heading.
_NOT_CHECKED_HEADING_RE = re.compile(r"(?m)^##\s+Not checked\b")

#: SL1 human labels for ``check.fields.kind``.
CHECK_KIND_LABELS: dict[str, str] = {
    "invariant": "Invariant",
    "convergence": "Convergence",
    "known_case": "Known case",
    "independent_route": "Independent route",
    "held_out": "Held-out condition",
    "reference": "Reference",
}

#: Safe path segment for a study id.
_SAFE_STUDY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class StudyReportStaleDraftError(ValueError):
    """Raised when study history or parent transcript rewound while a report was drafting."""


@dataclass
class _ReportWrite:
    """Last attempt for one study, shared by all its branches in this server."""

    started_at: str
    phase: str = "starting"
    side_id: str = ""
    error: str | None = None
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    loop: asyncio.AbstractEventLoop | None = None
    baseline_entry_ids: tuple[str, ...] | None = None
    baseline_digest: str = ""
    baseline_parent_created_at: str = ""
    baseline_parent_cleared_at: str | None = None
    baseline_parent_rollback_marker: tuple[int, str] | None = None
    baseline_parent_user_msg_ids: tuple[str, ...] | None = None
    observed_entry_ids: set[str] = field(default_factory=set)
    stale_error: str | None = None

    @property
    def writing(self) -> bool:
        return self.phase not in {"failed", "complete"}


def _attempt(app: "FastAPI", study: str) -> _ReportWrite | None:
    return getattr(app.state, "study_report_writes", {}).get(study)


def _parent_cleared_at(parent: Any) -> str:
    meta = getattr(parent, "metadata", None)
    if not isinstance(meta, Mapping):
        return ""
    return str(meta.get("transcript_cleared_at") or "")


def _parent_rollback_marker(parent: Any) -> tuple[int, str]:
    meta = getattr(parent, "metadata", None)
    if not isinstance(meta, Mapping):
        return (0, "")
    raw_history = meta.get("rollback_history")
    count = len(raw_history) if isinstance(raw_history, list) else 0
    last_rb = meta.get("last_rollback")
    last_key = (
        json.dumps(last_rb, sort_keys=True, default=str) if isinstance(last_rb, Mapping) else ""
    )
    return (count, last_key)


def _owner_loop(
    app: "FastAPI", attempt: _ReportWrite | None = None
) -> asyncio.AbstractEventLoop | None:
    for candidate in (
        attempt.loop if attempt is not None else None,
        getattr(getattr(app, "state", None), "mcp_app_loop", None),
    ):
        if isinstance(candidate, asyncio.AbstractEventLoop) and candidate.is_running():
            return candidate
    return None


@asynccontextmanager
async def _lock_study_transcripts(
    app: "FastAPI", parent_session_id: str, study: str
) -> AsyncIterator[None]:
    """Order report snapshots and promotion with parent/study transcript rewinds and clears."""
    from clio_agent.gact.off_loop import join_off_loop  # noqa: PLC0415
    from clio_agent.gact.routes.transcript_change import transcript_write_locks  # noqa: PLC0415

    log = science_log(app)
    sids = tuple(sorted({parent_session_id, *await join_off_loop(log.study_sessions, study)}))
    while True:
        async with transcript_write_locks(app, sids):
            current = set(await join_off_loop(log.study_sessions, study))
            current.add(parent_session_id)
            if current.issubset(sids):
                yield
                return
            sids = tuple(sorted(set(sids) | current))


def report_log_read(
    app: "FastAPI",
    session_id: str,
    study: str,
    *,
    observed_ids: Sequence[str] | None = None,
) -> None:
    """Advance only the active writer and record which study entries it observed."""
    attempt = _attempt(app, study)
    if not attempt or attempt.side_id != session_id or not attempt.writing:
        return
    if attempt.phase == "reading":
        attempt.phase = "drafting"
    raw_now = science_log(app).study_entries(study)
    if observed_ids is None:
        attempt.observed_entry_ids.update(
            str(entry.get("id") or "") for entry in raw_now if entry.get("id")
        )
        return
    seen = {str(eid) for eid in observed_ids if eid}
    attempt.observed_entry_ids.update(seen)
    for entry in raw_now:
        if entry.get("type") != "status":
            continue
        eid = str(entry.get("id") or "")
        if not eid:
            continue
        targets = {
            str(link.get("to") or "")
            for link in (entry.get("links") or ())
            if isinstance(link, dict) and link.get("to")
        }
        if targets & seen:
            attempt.observed_entry_ids.add(eid)


def _validate_inflight_report_entries(
    app: "FastAPI",
    parent_session_id: str,
    study: str,
    attempt: _ReportWrite,
) -> list[dict[str, Any]]:
    """Reject a draft whose study or parent history rewound; return the writer's entry snapshot."""

    def _reject(reason: str, detail: str) -> NoReturn:
        trace.event(
            "SCIENCE-REPORT",
            "study_report_aborted_stale_draft reason=%s session=%s side=%s study=%s detail=%s",
            reason,
            parent_session_id,
            attempt.side_id,
            study,
            detail,
        )
        raise StudyReportStaleDraftError(
            "Study history changed while the report was being drafted; the draft was discarded "
            "so the previous report stays intact. Retry to write a report for the current branch."
        )

    parent = app.state.sessions.get(parent_session_id)
    if parent is None or (
        attempt.baseline_parent_created_at
        and str(getattr(parent, "created_at", "") or "") != attempt.baseline_parent_created_at
    ):
        _reject("parent_session_changed", f"parent={parent_session_id}")

    if attempt.baseline_parent_cleared_at is not None and (
        _parent_cleared_at(parent) != attempt.baseline_parent_cleared_at
    ):
        _reject(
            "parent_transcript_cleared",
            f"parent={parent_session_id} cleared_at={_parent_cleared_at(parent)}",
        )

    if attempt.baseline_parent_rollback_marker is not None and (
        _parent_rollback_marker(parent) != attempt.baseline_parent_rollback_marker
    ):
        _reject(
            "parent_transcript_rewound",
            f"parent={parent_session_id} rollback_changed=true",
        )

    if attempt.baseline_parent_user_msg_ids is not None:
        current_user_ids = tuple(
            str(getattr(m, "id", ""))
            for m in app.state.messages.get(parent_session_id, [])
            if getattr(m, "role", "") == "user" and getattr(m, "id", "")
        )
        expected_users = attempt.baseline_parent_user_msg_ids
        if current_user_ids[: len(expected_users)] != expected_users:
            _reject(
                "parent_transcript_rewound",
                f"expected_user_msgs={len(expected_users)} "
                f"current_user_msgs={len(current_user_ids)}",
            )

    current_raw = science_log(app).study_entries(study)
    current_ids = [str(entry.get("id") or "") for entry in current_raw if entry.get("id")]
    current_id_set = set(current_ids)

    expected_observed = attempt.observed_entry_ids
    missing = sorted(expected_observed - current_id_set)
    if missing:
        _reject(
            "study_entries_removed_or_replaced",
            f"missing={','.join(missing[:5])} missing_count={len(missing)} "
            f"current_count={len(current_raw)}",
        )

    if attempt.baseline_entry_ids is not None:
        baseline_set = set(attempt.baseline_entry_ids)
        preserved_order = [eid for eid in current_ids if eid in baseline_set]
        if tuple(preserved_order) != attempt.baseline_entry_ids:
            _reject(
                "study_entries_reordered",
                f"baseline_count={len(attempt.baseline_entry_ids)} "
                f"current_count={len(current_raw)}",
            )

    if expected_observed or attempt.baseline_entry_ids is not None:
        return [entry for entry in current_raw if str(entry.get("id") or "") in expected_observed]
    return current_raw


#: Latest saved report status per ephemeral side session id.
_SIDE_TURN_RESULTS: dict[str, dict[str, Any]] = {}


def _short(text: str, limit: int = 56) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def _escape_cell(text: str) -> str:
    return " ".join(str(text or "").replace("|", "\\|").split())


def report_relpath(study: str) -> str:
    """Workspace-relative path of a study's report (``studies/<study>/report.md``)."""

    clean = str(study or "").strip()
    if not clean or not _SAFE_STUDY_RE.match(clean) or clean in {".", ".."}:
        raise ValueError(f"invalid study id for report path: {study!r}")
    return f"studies/{clean}/report.md"


def _workspace_info(app: "FastAPI", session_id: str) -> tuple[str, Path | None]:
    session = app.state.sessions.get(session_id)
    if session is None:
        return "", None
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    if not workspace_id:
        return "", None
    ws = app.state.workspaces.get(workspace_id)
    root_raw = str(getattr(ws, "root_path", "") or "").strip() if ws is not None else ""
    if not root_raw:
        return workspace_id, None
    return workspace_id, Path(root_raw).resolve()


def _report_abs_path(root: Path, study: str) -> Path:
    rel = report_relpath(study)
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"report path escapes workspace root: {rel}") from exc
    return target


def parse_report_header(markdown: str) -> dict[str, Any] | None:
    """Parse the line-1 ``<!-- clio-study-report: {...} -->`` metadata comment."""

    match = _HEADER_RE.match(markdown or "")
    if match is None:
        return None
    try:
        parsed = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _entries_digest(entries: list[dict[str, Any]]) -> str:
    """Short deterministic digest over the ordered active study entry IDs."""

    ids = "\0".join(str(entry.get("id") or "") for entry in entries)
    return hashlib.sha256(ids.encode("utf-8")).hexdigest()[:16]


def _parse_utc_dt(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp into an aware UTC datetime, or None."""

    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = f"{raw[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_report_header(
    *,
    study: str,
    version: int,
    entries_at_write: int,
    last_entry_id: str,
    written_at: str,
    entries_digest: str | None = None,
) -> str:
    """Format the line-1 ``<!-- clio-study-report: {...} -->`` metadata comment."""

    payload: dict[str, Any] = {
        "study": study,
        "version": int(version),
        "entries_at_write": int(entries_at_write),
        "last_entry_id": last_entry_id,
        "written_at": written_at,
    }
    if entries_digest:
        payload["entries_digest"] = str(entries_digest)
    return f"{_HEADER_PREFIX}{json.dumps(payload, separators=(',', ':'))}{_HEADER_SUFFIX}"


def human_entry_labels(entries: list[dict[str, Any]]) -> dict[str, str]:
    """Map every entry id in a study to its SL1 plain-language label (no raw ids)."""

    labels: dict[str, str] = {}
    counts: dict[str, int] = {}
    ordered = sorted(
        entries, key=lambda e: (str(e.get("created_at") or ""), str(e.get("id") or ""))
    )
    conclusions = [e for e in ordered if e.get("type") == "conclusion"]
    reframes = [e for e in ordered if e.get("type") == "reframe"]
    stops = [e for e in ordered if e.get("type") == "stop"]

    for entry in ordered:
        eid = str(entry.get("id") or "")
        etype = str(entry.get("type") or "")
        if not eid or not etype:
            continue
        fields = entry.get("fields") or {}
        counts[etype] = counts.get(etype, 0) + 1
        n = counts[etype]
        if etype == "question":
            labels[eid] = "Study question" if n == 1 else f"Question {n}"
        elif etype == "hypothesis":
            labels[eid] = f"Idea {n}"
        elif etype == "experiment":
            labels[eid] = f"Method {n}"
        elif etype == "observation":
            labels[eid] = f"Result {n}"
        elif etype == "evidence":
            labels[eid] = f"Evidence {n}"
        elif etype == "check":
            role = str(fields.get("role") or "evidence")
            stmt = _short(str(fields.get("statement") or ""), 44)
            if role == "objective":
                labels[eid] = f"Target: {stmt}" if stmt else f"Target {n}"
            else:
                labels[eid] = f"Evidence: {stmt}" if stmt else f"Evidence check {n}"
        elif etype == "conclusion":
            labels[eid] = "Answer" if len(conclusions) <= 1 else f"Answer {n}"
        elif etype == "reframe":
            labels[eid] = "Question changed" if len(reframes) <= 1 else f"Question changed {n}"
        elif etype == "conflict":
            labels[eid] = f"Conflict {n}"
        elif etype == "stop":
            labels[eid] = "Stopped here" if len(stops) <= 1 else f"Stopped here {n}"
        elif etype == "view":
            title = _short(str(fields.get("title") or ""), 40)
            labels[eid] = title or f"View {n}"
        else:
            labels[eid] = f"Entry {n}"
    return labels


def standing_conclusion(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the latest non-superseded conclusion entry, or the latest conclusion if all are."""

    conclusions = [e for e in entries if e.get("type") == "conclusion"]
    if not conclusions:
        return None
    active = [
        c for c in conclusions if str(c.get("status") or "") not in {"superseded", "withdrawn"}
    ]
    return active[-1] if active else conclusions[-1]


def active_target_ids(entries: list[dict[str, Any]]) -> set[str]:
    """Objective checks in scope of the active question / standing conclusion."""

    study_idx = _checks.Study(entries)
    conclusion = standing_conclusion(entries)
    if conclusion is not None:
        derived = conclusion.get("derived")
        if not isinstance(derived, dict):
            derived = _checks.conclusion_facts(study_idx, conclusion)
        raw_checks = derived.get("checks")
        if isinstance(raw_checks, list):
            return {
                str(item["id"])
                for item in raw_checks
                if isinstance(item, dict) and item.get("role") == "objective" and item.get("id")
            }
    questions = [e for e in entries if e.get("type") == "question"]
    active_questions = [
        q for q in questions if str(q.get("status") or "") not in {"superseded", "reframed"}
    ]
    q = active_questions[-1] if active_questions else (questions[-1] if questions else None)
    if q is None:
        return set()
    return {
        str(c["id"])
        for c in study_idx.scope(str(q["id"]), statuses=frozenset({"open", "waived"}))
        if str((c.get("fields") or {}).get("role") or "") == "objective"
    }


def check_kind_label(check: dict[str, Any], *, current_targets: set[str] | None = None) -> str:
    """SL1 human label for a check's ``Kind`` column."""

    fields = check.get("fields") or {}
    role = str(fields.get("role") or "evidence")
    if role == "objective":
        cid = str(check.get("id") or "")
        if current_targets is not None and current_targets and cid not in current_targets:
            return "Target, replaced"
        return "Target"
    raw_kind = str(fields.get("kind") or "").strip()
    if raw_kind in CHECK_KIND_LABELS:
        return f"Evidence ({CHECK_KIND_LABELS[raw_kind]})"
    if raw_kind:
        return f"Evidence ({raw_kind.replace('_', ' ').capitalize()})"
    return "Evidence"


def _observation_outcome_value(entry: dict[str, Any]) -> str:
    outcome = (entry.get("fields") or {}).get("outcome")
    if isinstance(outcome, dict):
        return str(outcome.get("value") or "")
    if isinstance(outcome, str):
        return outcome
    return ""


def _latest_failed_summary(entries: list[dict[str, Any]], check_id: str) -> str:
    """Short observed summary from the most recent failed observation on ``check_id``."""

    failed = [
        e
        for e in entries
        if e.get("type") == "observation"
        and any(
            lk.get("relation") == "check" and lk.get("to") == check_id
            for lk in e.get("links") or ()
        )
        and _observation_outcome_value(e) == "fail"
    ]
    if not failed:
        return ""
    latest = failed[-1]
    result = str((latest.get("fields") or {}).get("result") or "").strip()
    if result:
        return _short(result, 80)
    measurements = (latest.get("fields") or {}).get("measurements") or []
    if measurements and isinstance(measurements[0], dict):
        m = measurements[0]
        unit = f" {m['unit']}" if m.get("unit") else ""
        return _short(f"{m.get('name', '')}: {m.get('value', '')}{unit}".strip(": "), 80)
    return ""


def _resolved_check_outcome(
    entries: list[dict[str, Any]],
    check: dict[str, Any],
    derived: dict[str, Any],
    *,
    standing_targets: dict[str, dict[str, Any]],
) -> str:
    """Resolve ``passed | failed | mixed | inconclusive | pending`` for a non-waived check."""

    state = str(derived.get("state") or "unresolved")
    if state in {"unresolved", "pending", ""}:
        return "pending"

    role = str((check.get("fields") or {}).get("role") or "evidence")
    cid = str(check.get("id") or "")
    if role == "objective":
        if standing_conclusion(entries) is not None:
            target_info = standing_targets.get(cid)
            return (
                "passed" if isinstance(target_info, dict) and target_info.get("cited") else "failed"
            )
        return "passed" if int(derived.get("passes") or 0) > 0 else "failed"

    if state in {"pass", "passed"}:
        return "passed"
    if state in {"fail", "failed"}:
        return "failed"
    if state == "mixed":
        return "mixed"
    if state == "inconclusive":
        return "inconclusive"
    return "pending"


def _format_actor(raw: Any) -> str:
    """Human label for a ``status_by`` / ``answered_by`` actor (dict or str)."""

    if isinstance(raw, dict):
        name = str(raw.get("name") or "").strip()
        if name:
            return name
        kind = str(raw.get("kind") or "").strip()
        actor_id = str(raw.get("id") or "").strip()
        if kind == "person" and (actor_id in {"", "local"} or actor_id.startswith("human:clio_")):
            return "person"
        if actor_id.startswith("human:"):
            return actor_id[6:]
        if actor_id:
            return actor_id
        return kind
    return str(raw or "").strip()


def check_result_label(
    entries: list[dict[str, Any]],
    check: dict[str, Any],
    *,
    derived: dict[str, Any] | None = None,
    standing_targets: dict[str, dict[str, Any]] | None = None,
) -> str:
    """SL1 human label for a check's ``Result`` column."""

    status = str(check.get("status") or "")
    fields = check.get("fields") or {}
    role = str(fields.get("role") or "evidence")
    cid = str(check.get("id") or "")

    if status == "waived":
        by = _format_actor(check.get("status_by"))
        reason = str(check.get("status_reason") or "").strip()
        if by and reason:
            return f"Waived (by {by}: {reason})"
        if by:
            return f"Waived (by {by})"
        if reason:
            return f"Waived ({reason})"
        return "Waived"

    if isinstance(derived, dict):
        info = derived
    elif isinstance(check.get("derived"), dict):
        info = dict(check["derived"])
    else:
        info = _checks.check_facts(_checks.Study(entries), check)
    results_count = int(info.get("results") or 0)
    if results_count == 0 and str(info.get("state") or "unresolved") in {
        "unresolved",
        "pending",
        "",
    }:
        return "No result"

    resolved = _resolved_check_outcome(
        entries,
        check,
        info,
        standing_targets=standing_targets or {},
    )
    if resolved == "pending":
        return "No result"
    if resolved == "inconclusive":
        return "Inconclusive"
    if resolved == "mixed":
        passes = int(info.get("passes") or 0)
        failures = int(info.get("failures") or 0)
        return f"{passes} passed, {failures} failed"
    if resolved == "passed":
        return "Met" if role == "objective" else "Passed"
    summary = _latest_failed_summary(entries, cid)
    prefix = "Not met" if role == "objective" else "Failed"
    return f"{prefix} — {summary}" if summary else prefix


def _standing_target_map(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    conclusion = standing_conclusion(entries)
    if conclusion is None:
        return {}
    derived = conclusion.get("derived")
    if not isinstance(derived, dict):
        derived = _checks.conclusion_facts(_checks.Study(entries), conclusion)
    raw_targets = derived.get("targets")
    if isinstance(raw_targets, list):
        return {
            str(item["check"]): item
            for item in raw_targets
            if isinstance(item, dict) and item.get("check")
        }
    return {}


def build_checks_markdown(
    app: "FastAPI",
    study: str,
    entries: list[dict[str, Any]],
) -> str:
    """Compile the deterministic ``## Checks`` section directly from ``study://<study>/checks``."""

    check_rows = source_rows(app, study, "checks")
    checks_by_id = {str(e.get("id") or ""): e for e in entries if e.get("type") == "check"}
    if not check_rows and not checks_by_id:
        return "## Checks\n\n*Filled in from the log. No checks were declared in this study.*"

    study_idx = _checks.Study(entries)
    current_targets = active_target_ids(entries)
    standing_targets = _standing_target_map(entries)

    lines = [
        "## Checks",
        "",
        "*Filled in from the log. The agent did not write this table.*",
        "",
        "| Check | Kind | Results | Result |",
        "| --- | --- | ---: | --- |",
    ]
    seen_ids: set[str] = set()
    for row in check_rows:
        cid = str(row.get("id") or "")
        check = checks_by_id.get(cid)
        if check is None:
            continue
        seen_ids.add(cid)
        derived = {
            "state": row.get("state") or "unresolved",
            "results": row.get("results") or 0,
            "passes": row.get("passes") or 0,
            "failures": row.get("failures") or 0,
            "inconclusive": row.get("inconclusive") or 0,
        }
        statement = _escape_cell(
            str((check.get("fields") or {}).get("statement") or row.get("statement") or cid)
        )
        kind_text = _escape_cell(check_kind_label(check, current_targets=current_targets))
        results_count = int(row.get("results") or 0)
        result_text = _escape_cell(
            check_result_label(
                entries,
                check,
                derived=derived,
                standing_targets=standing_targets,
            )
        )
        lines.append(f"| {statement} | {kind_text} | {results_count} | {result_text} |")

    for cid, check in checks_by_id.items():
        if cid in seen_ids:
            continue
        derived = (
            dict(check["derived"])
            if isinstance(check.get("derived"), dict)
            else _checks.check_facts(study_idx, check)
        )
        statement = _escape_cell(str((check.get("fields") or {}).get("statement") or cid))
        kind_text = _escape_cell(check_kind_label(check, current_targets=current_targets))
        results_count = int(derived.get("results") or 0)
        result_text = _escape_cell(
            check_result_label(
                entries,
                check,
                derived=derived,
                standing_targets=standing_targets,
            )
        )
        lines.append(f"| {statement} | {kind_text} | {results_count} | {result_text} |")

    return "\n".join(lines)


def _normalize_citations(body: str, study: str, labels: dict[str, str]) -> str:
    """Normalize ``science-entry://`` links and scrub bare ``e_...`` ids from visible prose."""

    def _replace_link(match: re.Match[str]) -> str:
        raw_label = match.group(1).strip()
        entry_id = match.group(3)
        canonical_url = f"science-entry://{study}/{entry_id}"
        if not raw_label or _RAW_ID_RE.fullmatch(raw_label):
            label = labels.get(entry_id, "Log entry")
        else:
            label = _RAW_ID_RE.sub(lambda m: labels.get(m.group(1), m.group(1)), raw_label)
        return f"[{label}]({canonical_url})"

    normalized = _SCIENCE_LINK_RE.sub(_replace_link, body)

    # Scrub any bare ``e_...`` tokens outside Markdown link URLs.
    parts: list[str] = []
    pos = 0
    for link_match in _ANY_LINK_RE.finditer(normalized):
        before = normalized[pos : link_match.start()]
        parts.append(_RAW_ID_RE.sub(lambda m: labels.get(m.group(1), m.group(1)), before))
        parts.append(link_match.group(0))
        pos = link_match.end()
    tail = normalized[pos:]
    parts.append(_RAW_ID_RE.sub(lambda m: labels.get(m.group(1), m.group(1)), tail))
    return "".join(parts)


def compile_study_report(
    app: "FastAPI",
    study: str,
    draft_markdown: str,
    *,
    version: int,
    written_at: str | None = None,
    entries: list[dict[str, Any]] | None = None,
) -> str:
    """Normalize model prose, inject server-compiled ``## Checks``, and prepend metadata header."""

    log = science_log(app)
    raw_entries = list(entries) if entries is not None else log.study_entries(study)
    effective_entries = log.effective(study, entries=raw_entries)
    labels = human_entry_labels(effective_entries)
    entries_at_write = len(raw_entries)
    last_entry_id = str(raw_entries[-1]["id"]) if raw_entries else ""
    entries_digest = _entries_digest(raw_entries)
    timestamp = written_at or datetime.now(timezone.utc).isoformat()

    # Strip any prior header comment if the draft repeated one.
    body = _HEADER_RE.sub("", draft_markdown or "").strip()
    body = _normalize_citations(body, study, labels)

    # Strip any model-authored ``## Checks`` section before inserting the authoritative table.
    had_placeholder = CHECKS_PLACEHOLDER in body
    body = _CHECKS_SECTION_RE.sub("", body).strip()

    checks_section = build_checks_markdown(app, study, effective_entries)
    if had_placeholder and CHECKS_PLACEHOLDER in body:
        body = body.replace(CHECKS_PLACEHOLDER, checks_section, 1)
    elif _NOT_CHECKED_HEADING_RE.search(body):
        match = _NOT_CHECKED_HEADING_RE.search(body)
        assert match is not None
        prefix = body[: match.start()].rstrip()
        suffix = body[match.start() :].lstrip()
        body = (
            f"{prefix}\n\n{checks_section}\n\n{suffix}"
            if prefix
            else f"{checks_section}\n\n{suffix}"
        )
    else:
        body = f"{body}\n\n{checks_section}" if body else checks_section

    # Append ``## Not checked`` from standing conclusion's ``unvalidated`` lines and any
    # pre-conclusion methods still left planned/running at report time.
    conclusion = standing_conclusion(effective_entries)
    unvalidated = (
        list((conclusion.get("fields") or {}).get("unvalidated") or []) if conclusion else []
    )
    unclosed_methods: list[tuple[str, str]] = []
    if conclusion is not None:
        from clio_agent.gact.science_log.finish_state import (  # noqa: PLC0415
            undecided_after_conclusion,
        )

        open_rows = undecided_after_conclusion(
            effective_entries, str(conclusion.get("branch") or ""), app=app
        )
        for row in open_rows:
            if row.get("type") != "experiment":
                continue
            name = row.get("name") or "Method"
            meta = [row.get("status") or "planned"]
            if row.get("detail"):
                meta.append(row["detail"])
            if row.get("from_branch"):
                meta.append(f"from {row['from_branch']}")
            desc = f": {row['label']}" if row.get("label") else ""
            unclosed_methods.append(
                (name, f"Unclosed method at report time: {name} ({'; '.join(meta)}){desc}")
            )
    not_checked_match = _NOT_CHECKED_HEADING_RE.search(body)
    if not_checked_match is None:
        extra_lines = [*unvalidated, *(line for _, line in unclosed_methods)]
        if extra_lines:
            bullets = "\n".join(f"- {line}" for line in extra_lines)
            body = f"{body.rstrip()}\n\n## Not checked\n\n{bullets}"
    elif unclosed_methods:
        section_start = not_checked_match.start()
        next_heading = re.search(r"(?m)^##\s+", body[not_checked_match.end() :])
        section_end = (
            not_checked_match.end() + next_heading.start()
            if next_heading is not None
            else len(body)
        )
        section_text = body[section_start:section_end]
        missing_lines = [line for name, line in unclosed_methods if name not in section_text]
        if missing_lines:
            addition = "\n".join(f"- {line}" for line in missing_lines)
            prefix = body[:section_end].rstrip()
            suffix = body[section_end:].lstrip()
            body = f"{prefix}\n{addition}\n\n{suffix}" if suffix else f"{prefix}\n{addition}"

    # Collapse excessive blank lines while preserving clean LF endings.
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    header = format_report_header(
        study=study,
        version=version,
        entries_at_write=entries_at_write,
        last_entry_id=last_entry_id,
        written_at=timestamp,
        entries_digest=entries_digest,
    )
    return f"{header}\n\n{body}\n"


def _existing_artifact_version(
    app: "FastAPI", workspace_id: str, abs_path: Path, *, name: str | None = None
) -> tuple[str | None, int | None]:
    if not workspace_id:
        return None, None
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

    reg = get_registry(app)
    if name:
        rec = reg.get(workspace_id, name)
        if rec is not None and rec.versions:
            ver = max(rec.versions, key=lambda v: v.version)
            return ver.artifact_id, int(ver.version)
    if not abs_path.is_file():
        return None, None
    found = reg.find_version_by_path(workspace_id, str(abs_path))
    if found is None:
        return None, None
    _record, ver = found
    return ver.artifact_id, int(ver.version)


def _report_freshness(
    raw_entries: list[dict[str, Any]],
    *,
    entries_at_write: int | None,
    header_last_entry_id: str | None,
    header_written_at: str | None,
    header_entries_digest: str | None,
) -> tuple[str | None, int, bool]:
    """Compute ``(exposed_last_entry_id, newer_entries, out_of_date)`` against active entries."""

    active_ids = [str(entry.get("id") or "") for entry in raw_entries]
    current_entries = len(active_ids)
    current_last_id = active_ids[-1] if active_ids else ""

    anchor_idx: int | None = None
    last_entry_missing = False
    exposed_last_entry_id = header_last_entry_id
    if header_last_entry_id:
        try:
            anchor_idx = active_ids.index(header_last_entry_id)
        except ValueError:
            last_entry_missing = True
            exposed_last_entry_id = None

    count_changed = entries_at_write is not None and current_entries != entries_at_write
    tail_changed = header_last_entry_id is not None and current_last_id != header_last_entry_id
    digest_changed = (
        bool(header_entries_digest) and _entries_digest(raw_entries) != header_entries_digest
    )
    out_of_date = bool(last_entry_missing or count_changed or tail_changed or digest_changed)
    if not out_of_date:
        return exposed_last_entry_id, 0, False

    count_delta = max(0, current_entries - entries_at_write) if entries_at_write is not None else 0
    if anchor_idx is not None:
        return exposed_last_entry_id, max(current_entries - 1 - anchor_idx, count_delta), True

    if last_entry_missing:
        written_dt = _parse_utc_dt(header_written_at)
        if written_dt is not None:
            after_written = sum(
                1
                for entry in raw_entries
                if (entry_dt := _parse_utc_dt(entry.get("created_at"))) is not None
                and entry_dt > written_dt
            )
            return exposed_last_entry_id, max(after_written, count_delta), True

    return exposed_last_entry_id, count_delta, True


def report_status(
    app: "FastAPI",
    session_id: str,
    study: str,
    entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Current metadata for ``studies/<study>/report.md`` (served on ``science_log_view``)."""

    rel = report_relpath(study)
    log = science_log(app)
    raw_entries = entries if entries is not None else log.study_entries(study)
    current_entries = len(raw_entries)
    attempt = _attempt(app, study)

    workspace_id, root = _workspace_info(app, session_id)
    abs_path = _report_abs_path(root, study) if root is not None else None
    exists = bool(abs_path is not None and abs_path.is_file())

    header: dict[str, Any] | None = None
    updated_at: str | None = None
    if exists and abs_path is not None:
        try:
            text = abs_path.read_text(encoding="utf-8", errors="replace")
            header = parse_report_header(text)
            updated_at = (
                str((header or {}).get("written_at") or "")
                or datetime.fromtimestamp(abs_path.stat().st_mtime, tz=timezone.utc).isoformat()
            )
        except OSError:
            header = None

    artifact_id: str | None = None
    artifact_version: int | None = None
    if exists and abs_path is not None and workspace_id:
        artifact_id, artifact_version = _existing_artifact_version(
            app, workspace_id, abs_path, name=rel
        )

    header_version = (
        int(header["version"])
        if isinstance(header, dict)
        and isinstance(header.get("version"), int)
        and not isinstance(header.get("version"), bool)
        else None
    )
    version = artifact_version if artifact_version is not None else header_version
    entries_at_write = (
        int(header["entries_at_write"])
        if isinstance(header, dict)
        and isinstance(header.get("entries_at_write"), int)
        and not isinstance(header.get("entries_at_write"), bool)
        else None
    )
    header_last_entry_id = (
        str(header["last_entry_id"])
        if isinstance(header, dict) and isinstance(header.get("last_entry_id"), str)
        else None
    )
    header_written_at = (
        str(header["written_at"])
        if isinstance(header, dict) and isinstance(header.get("written_at"), str)
        else None
    )
    header_entries_digest = (
        str(header["entries_digest"])
        if isinstance(header, dict) and isinstance(header.get("entries_digest"), str)
        else None
    )
    if exists:
        last_entry_id, newer_entries, out_of_date = _report_freshness(
            raw_entries,
            entries_at_write=entries_at_write,
            header_last_entry_id=header_last_entry_id,
            header_written_at=header_written_at,
            header_entries_digest=header_entries_digest,
        )
    else:
        last_entry_id, newer_entries, out_of_date = None, 0, False

    return {
        "path": rel,
        "exists": exists,
        "writing": bool(attempt and attempt.writing),
        "started_at": attempt.started_at if attempt else None,
        "phase": attempt.phase if attempt else None,
        "error": attempt.error if attempt else None,
        "version": version if exists else None,
        "artifact_id": artifact_id if exists else None,
        "entries_at_write": entries_at_write if exists else None,
        "last_entry_id": last_entry_id if exists else None,
        "current_entries": current_entries,
        "newer_entries": newer_entries,
        "out_of_date": out_of_date,
        "updated_at": updated_at if exists else None,
    }


def save_study_report(
    app: "FastAPI",
    parent_session_id: str,
    study: str,
    draft_markdown: str,
    *,
    entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compile, write ``studies/<study>/report.md``, and mint/advance its artifact version."""

    workspace_id, root = _workspace_info(app, parent_session_id)
    if root is None or not workspace_id:
        raise ValueError(f"session {parent_session_id!r} has no workspace root for study report")

    abs_path = _report_abs_path(root, study)
    abs_path.parent.mkdir(parents=True, exist_ok=True)

    # Determine next version from existing artifact registry entry and/or file header.
    _prev_art_id, prev_art_ver = _existing_artifact_version(
        app, workspace_id, abs_path, name=report_relpath(study)
    )
    prev_header_ver: int | None = None
    if abs_path.is_file():
        try:
            prev_header = parse_report_header(
                abs_path.read_text(encoding="utf-8", errors="replace")
            )
            if (
                isinstance(prev_header, dict)
                and isinstance(prev_header.get("version"), int)
                and not isinstance(prev_header.get("version"), bool)
            ):
                prev_header_ver = int(prev_header["version"])
        except OSError:
            prev_header_ver = None
    next_version = max(prev_art_ver or 0, prev_header_ver or 0) + 1

    attempt = _attempt(app, study)
    if attempt and attempt.writing:
        attempt.phase = "compiling"
    compiled = compile_study_report(
        app, study, draft_markdown, version=next_version, entries=entries
    )
    if attempt and attempt.writing:
        attempt.phase = "saving"
    abs_path.write_text(compiled, encoding="utf-8", newline="\n")

    from clio_agent.gact.artifacts.minting import mint_artifact  # noqa: PLC0415
    from clio_agent.gact.artifacts.records import ArtifactKind, Mechanism  # noqa: PLC0415
    from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415

    ingested = ingest_artifact_identity(app, abs_path, workspace_root=root)
    mint_artifact(
        app,
        parent_session_id,
        name=report_relpath(study),
        workspace_id=workspace_id,
        evidence=ingested.evidence,
        kind=ArtifactKind.REPORT,
        mechanism=Mechanism.TOOL_SCHEMA,
        producer={
            "designation": "study-report",
            "session_id": parent_session_id,
            "study": study,
        },
        custody=ingested.custody,
        path=str(abs_path),
        ingested=ingested,
        not_ingested_size=ingested.not_ingested_size,
    )

    status = report_status(app, parent_session_id, study)
    trace.event(
        "SCIENCE-REPORT",
        "study_report_saved session=%s study=%s path=%s version=%s artifact_id=%s entries=%s",
        parent_session_id,
        study,
        status["path"],
        status["version"],
        status["artifact_id"],
        status["entries_at_write"],
    )
    return status


def _prepare_write_study_report_call(
    markdown: str,
) -> dict[str, Any] | tuple["FastAPI", str, str, str, str, _ReportWrite | None]:
    app = _ctx.active_app()
    sid = _ctx.active_session_id()
    if app is None or not sid:
        return {"accepted": False, "error": "no_active_session"}
    session = app.state.sessions.get(sid)
    if not is_report_writer_side_session(session):
        return {
            "accepted": False,
            "error": "study_report_side_session_only",
            "message": "write_study_report is only available to the study-report writer.",
        }
    side_meta = (getattr(session, "metadata", None) or {}).get(SIDE_SESSION_METADATA_KEY) or {}
    parent_sid = str(side_meta.get("parent_session_id") or "")
    study = str(side_meta.get("study") or "")
    if not parent_sid or not study:
        return {
            "accepted": False,
            "error": "missing_report_target",
            "message": "Study-report side session is missing its parent session or study id.",
        }
    text = str(markdown or "").strip()
    if not text:
        return {
            "accepted": False,
            "error": "empty_report",
            "message": "markdown must be non-empty.",
        }
    return app, parent_sid, study, sid, text, _attempt(app, study)


def _promote_tool_report_sync(
    app: "FastAPI",
    parent_sid: str,
    study: str,
    sid: str,
    text: str,
    attempt: _ReportWrite | None,
) -> dict[str, Any]:
    writer_entries: list[dict[str, Any]] | None = None
    if attempt is not None:
        if not attempt.writing or attempt.side_id != sid:
            return {
                "accepted": False,
                "error": "stale_report_writer",
                "message": "This study-report writer is no longer the active report attempt.",
            }
        if attempt.stale_error:
            return {
                "accepted": False,
                "error": "study_rewound_during_draft",
                "message": attempt.stale_error,
            }
        try:
            writer_entries = _validate_inflight_report_entries(app, parent_sid, study, attempt)
        except StudyReportStaleDraftError as exc:
            attempt.stale_error = str(exc)
            return {
                "accepted": False,
                "error": "study_rewound_during_draft",
                "message": str(exc),
            }
    saved = save_study_report(app, parent_sid, study, text, entries=writer_entries)
    _SIDE_TURN_RESULTS[sid] = saved
    return {
        "accepted": True,
        "path": saved["path"],
        "version": saved["version"],
        "artifact_id": saved["artifact_id"],
        "entries_at_write": saved["entries_at_write"],
    }


async def _promote_tool_report_locked(
    app: "FastAPI",
    parent_sid: str,
    study: str,
    sid: str,
    text: str,
    attempt: _ReportWrite | None,
) -> dict[str, Any]:
    from clio_agent.gact.off_loop import join_off_loop  # noqa: PLC0415

    async with _lock_study_transcripts(app, parent_sid, study):
        return await join_off_loop(
            _promote_tool_report_sync, app, parent_sid, study, sid, text, attempt
        )


async def _promote_fallback_report_locked(
    app: "FastAPI",
    parent_sid: str,
    study: str,
    side_id: str,
    text: str,
    attempt: _ReportWrite,
) -> dict[str, Any]:
    from clio_agent.gact.off_loop import join_off_loop  # noqa: PLC0415

    def _validate_and_save_fallback() -> dict[str, Any]:
        if not attempt.writing or attempt.side_id != side_id:
            raise RuntimeError("This study-report writer is no longer the active report attempt.")
        if attempt.stale_error:
            raise StudyReportStaleDraftError(attempt.stale_error)
        try:
            writer_entries = _validate_inflight_report_entries(app, parent_sid, study, attempt)
        except StudyReportStaleDraftError as exc:
            attempt.stale_error = str(exc)
            raise
        trace.event(
            "SCIENCE-REPORT",
            "study_report_fallback_compiled reason=model_returned_prose_without_tool "
            "session=%s side=%s study=%s",
            parent_sid,
            side_id,
            study,
        )
        return save_study_report(app, parent_sid, study, text, entries=writer_entries)

    async with _lock_study_transcripts(app, parent_sid, study):
        return await join_off_loop(_validate_and_save_fallback)


async def write_study_report_async(markdown: str) -> dict[str, Any]:
    """Write the compiled study report ordered with parent transcript rewinds and clears."""

    prepared = _prepare_write_study_report_call(markdown)
    if isinstance(prepared, dict):
        return prepared
    app, parent_sid, study, sid, text, attempt = prepared
    owner = _owner_loop(app, attempt)
    if owner is None:
        from clio_agent.gact.off_loop import join_off_loop  # noqa: PLC0415

        return await join_off_loop(
            _promote_tool_report_sync, app, parent_sid, study, sid, text, attempt
        )
    if asyncio.get_running_loop() is owner:
        return await _promote_tool_report_locked(app, parent_sid, study, sid, text, attempt)
    return await asyncio.wrap_future(
        asyncio.run_coroutine_threadsafe(
            _promote_tool_report_locked(app, parent_sid, study, sid, text, attempt),
            owner,
        )
    )


def write_study_report(markdown: str) -> dict[str, Any]:
    """Write the compiled study report to ``studies/<study>/report.md`` (report side session only)."""

    prepared = _prepare_write_study_report_call(markdown)
    if isinstance(prepared, dict):
        return prepared
    app, parent_sid, study, sid, text, attempt = prepared
    owner = _owner_loop(app, attempt)
    if owner is None:
        return _promote_tool_report_sync(app, parent_sid, study, sid, text, attempt)
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is owner:
        raise RuntimeError(
            "write_study_report cannot be called synchronously on the app event loop; "
            "await write_study_report_async or call from a worker thread."
        )
    return asyncio.run_coroutine_threadsafe(
        _promote_tool_report_locked(app, parent_sid, study, sid, text, attempt),
        owner,
    ).result()


def build_write_study_report_tool() -> Any:
    """Native tool exposed exclusively to ``study-report-side`` sessions."""

    return native_tool(
        write_study_report_async,
        presentation="fields:path,version,entries_at_write,error",
        name=WRITE_STUDY_REPORT_TOOL_NAME,
        bookkeeping=True,
        title="Write study report",
        domain="science",
        desc=(
            "Save the written study report to studies/<study>/report.md and advance its "
            "version. Pass the complete report Markdown; the server automatically compiles "
            "the ## Checks table from study://<study>/checks and normalizes citations."
        ),
        args={
            "markdown": {
                "type": "string",
                "description": (
                    "Full study report in Markdown. Use plain words (Idea 1, Run 3, Target, "
                    "Evidence, Answer), cite results with [short label](science-entry://<study>/<id>), "
                    "and place <!-- checks-table --> where ## Checks belongs."
                ),
            }
        },
    )


def build_report_prompt(study: str) -> str:
    """Concise, SL1/SL10-grounded instruction for the ephemeral report-writer side turn."""

    return (
        f"Write a standalone Markdown report for study `{study}` for a reader who has not seen "
        "the science log.\n\n"
        f'First inspect the study using `query_log` — pass `filter={{"study": "{study}", '
        '"type": ["question", "hypothesis", "experiment", "reframe", "conclusion", "conflict", '
        '"check"]}}` for the core structure and `filter={"study": "'
        f'{study}", "type": "observation", "limit": 25}}` (or `ids=[...]` for specific cited '
        "runs) so large studies stay compact — without modifying the log or any workspace files. "
        "Then call `write_study_report(markdown=...)` once with the complete report.\n\n"
        "Requirements:\n"
        "1. Start with `# <Study question / title>` and a clear lead paragraph stating what was "
        "asked and the answer (or current state if there is no standing conclusion yet).\n"
        "2. Add `## What was tried` summarizing the ideas explored, methods and runs performed, "
        "and any revisions, helper branches, or question changes. Distinguish completed standing "
        "methods and runs from superseded, abandoned, withdrawn, or unrun (`planned`, "
        "`deferred`) entries — "
        "never present superseded, abandoned, or unrun planned work as current findings. Use "
        "plain words (`Idea 1`, `Method 1`, `Result 3`, `Target`, `Evidence`, `Answer`, "
        "`Question changed`, `Stopped here`) — NEVER write raw `e_...` entry IDs in visible "
        "prose.\n"
        "3. Every sentence that states a result MUST include a Markdown citation link to the "
        f"entry behind it in the form `[short human label](science-entry://{study}/<entry_id>)` "
        f"(for example `[Result 3](science-entry://{study}/e_...)` or "
        f"`[Idea 1](science-entry://{study}/e_...)`).\n"
        f"4. Place `{CHECKS_PLACEHOLDER}` on its own line where `## Checks` belongs. Do NOT "
        "write a checks table yourself — the server fills `## Checks` directly from "
        f"`study://{study}/checks`.\n"
        "5. Add `## Not checked` covering anything left unvalidated, open gaps, or any method "
        "still open or unrun.\n"
        "6. Call `write_study_report` with the finished Markdown."
    )


def _side_turn_error(messages: list[Any]) -> str:
    for message in reversed(messages):
        if getattr(message, "role", "") != "assistant":
            continue
        err = getattr(message, "error", None)
        if err is not None:
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or err)
            return str(getattr(err, "message", None) or getattr(err, "code", None) or err)
        for part in getattr(message, "parts", None) or ():
            if getattr(part, "type", "") == "error" and getattr(part, "text", None):
                return str(part.text)
    return ""


def _side_turn_assistant_text(messages: list[Any]) -> str:
    for message in reversed(messages):
        role = getattr(message, "role", "")
        if role == "user":
            break
        if role != "assistant":
            continue
        chunks: list[str] = []
        for part in getattr(message, "parts", None) or ():
            if getattr(part, "type", "") == "text" and getattr(part, "text", None):
                chunks.append(str(part.text))
        joined = "\n\n".join(c.strip() for c in chunks if c.strip()).strip()
        if joined:
            return joined
    return ""


async def generate_study_report(app: "FastAPI", session_id: str) -> dict[str, Any]:
    """Run an ephemeral report-writer side turn and return the updated report status."""

    from clio_agent.gact.conversation_copy import copy_conversation  # noqa: PLC0415
    from clio_agent.gact.message_submission_errors import session_not_found  # noqa: PLC0415
    from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop  # noqa: PLC0415
    from clio_agent.gact.routes.session_delete import delete_conversation  # noqa: PLC0415

    parent = app.state.sessions.get(session_id)
    if parent is None:
        raise LookupError(f"session not found: {session_id}")
    workspace_id, root = _workspace_info(app, session_id)
    if root is None or not workspace_id:
        raise ValueError(f"session {session_id} has no workspace directory")

    log = science_log(app)
    # Before a study can be claimed, Core I/O owns the lookup through shutdown.
    study = await app.state.task_history.io.run(log.study_of, session_id)
    if not study:
        raise ValueError(f"session {session_id} is not in a study")

    from clio_agent.gact.events import Event  # noqa: PLC0415

    if app.state.turn_runner.closing:
        raise ValueError("Cannot start a study report during shutdown.")
    previous = _attempt(app, study)
    if previous and previous.writing:
        raise ValueError("A report is already being written for this study.")

    if getattr(app.state, "agent", None) is None:
        from fastapi import HTTPException  # noqa: PLC0415

        from clio_agent.gact.agent_initialization import agent_not_available_error  # noqa: PLC0415
        from clio_agent.gact.session_host_agent import ensure_host_agent  # noqa: PLC0415
        from clio_agent.gact.types import PostMessageRequest  # noqa: PLC0415

        boot = getattr(app.state, "agent_construction_task", None)
        if boot is not None and not boot.done():
            await asyncio.shield(boot)
        if getattr(app.state, "agent", None) is None:
            await ensure_host_agent(app, session_id, PostMessageRequest(text=""))
        if getattr(app.state, "agent", None) is None:
            raise HTTPException(
                status_code=503,
                detail=agent_not_available_error(app, session_id).model_dump(exclude_none=True),
            )

    # Claim the study on the event loop, after all pre-claim awaits. A second
    # click in another tab must not enqueue a second version of the same report.
    if app.state.turn_runner.closing:
        raise ValueError("Cannot start a study report during shutdown.")
    parent = app.state.sessions.get(session_id)
    if parent is None:
        raise LookupError(f"session not found: {session_id}")
    previous = _attempt(app, study)
    if previous and previous.writing:
        raise ValueError("A report is already being written for this study.")
    if not hasattr(app.state, "study_report_writes"):
        app.state.study_report_writes = {}
    attempt = _ReportWrite(
        started_at=datetime.now(timezone.utc).isoformat(),
        loop=asyncio.get_running_loop(),
    )
    app.state.study_report_writes[study] = attempt

    def publish(status: dict[str, Any]) -> None:
        bus = getattr(app.state, "bus", None)
        if bus is not None:
            bus.publish(
                Event(
                    type="science.entry",
                    session_id=session_id,
                    payload={"study": study, "kind": "report", "report": status},
                )
            )

    async def _retire(expected: Session) -> None:
        target = await run_off_loop(app.state.sessions.get, expected.id)
        if target is None:
            missing = session_not_found(expected.id)
            if missing.status_code != 404:
                raise missing
            return
        meta = (target.metadata or {}).get(SIDE_SESSION_METADATA_KEY) or {}
        if (
            not same_report_writer(target, expected)
            or target.parent_session_id != session_id
            or meta.get("study") != study
        ):
            raise RuntimeError("Study report session identity changed before cleanup")
        await delete_conversation(app, app.state.gact_deps, target.id, target.workspace_id)

    retirement_error: Exception | None = None

    async def finish_writer(writer: Session) -> None:
        nonlocal retirement_error
        try:
            await _retire(writer)
        except Exception as exc:  # noqa: BLE001
            # Defer the error so it cannot replace a writer failure or cancellation.
            retirement_error = exc
            trace.event(
                "SCIENCE-REPORT",
                "report_side_retire_failed session=%s side=%s error=%s",
                session_id,
                writer.id,
                exc,
            )

    started: Session | None = None
    saved: dict[str, Any] | None = None
    failure: str | None = None
    try:
        publish(await join_off_loop(report_status, app, session_id, study))
        try:
            deps = app.state.gact_deps
            baseline_snapshot: dict[str, Any] = {}

            def _capture_baseline(dst: str) -> dict[str, Any]:
                parent_now = app.state.sessions.get(session_id)
                if parent_now is None or (
                    str(getattr(parent_now, "created_at", "") or "")
                    != str(getattr(parent, "created_at", "") or "")
                ):
                    raise LookupError(f"session not found: {session_id}")
                baseline_entries = log.study_entries(study)
                baseline_ids = tuple(
                    str(entry.get("id") or "") for entry in baseline_entries if entry.get("id")
                )
                copied_msgs = list(app.state.messages.get(dst, []))
                return {
                    "entries_before": len(baseline_entries),
                    "baseline_ids": baseline_ids,
                    "baseline_digest": _entries_digest(baseline_entries),
                    "parent_created_at": str(getattr(parent_now, "created_at", "") or ""),
                    "parent_cleared_at": _parent_cleared_at(parent_now),
                    "parent_rollback_marker": _parent_rollback_marker(parent_now),
                    "parent_user_msg_ids": tuple(
                        str(getattr(m, "id", ""))
                        for m in copied_msgs
                        if getattr(m, "role", "") == "user" and getattr(m, "id", "")
                    ),
                    "copied_ids": {str(getattr(m, "id", "")) for m in copied_msgs},
                }

            async def _copy(src: str, dst: str) -> int:
                attempt.phase = "copying"
                async with _lock_study_transcripts(app, session_id, study):
                    count = await join_off_loop(
                        copy_conversation, app, src, dst, user_messages_only=True
                    )
                    baseline_snapshot.update(await join_off_loop(_capture_baseline, dst))
                    return count

            async with open_report_side_session(
                app,
                parent,
                study=study,
                copy_context=_copy,
                retire=_retire,
            ) as side:
                attempt.side_id = side.id
                attempt.phase = "reading"
                _SIDE_TURN_RESULTS.pop(side.id, None)
                entries_before = int(baseline_snapshot["entries_before"])
                baseline_ids = tuple(baseline_snapshot["baseline_ids"])
                attempt.baseline_entry_ids = baseline_ids
                attempt.baseline_digest = str(baseline_snapshot["baseline_digest"])
                attempt.observed_entry_ids = set(baseline_ids)
                attempt.baseline_parent_created_at = str(baseline_snapshot["parent_created_at"])
                attempt.baseline_parent_cleared_at = str(baseline_snapshot["parent_cleared_at"])
                attempt.baseline_parent_rollback_marker = baseline_snapshot[
                    "parent_rollback_marker"
                ]
                attempt.baseline_parent_user_msg_ids = tuple(
                    baseline_snapshot["parent_user_msg_ids"]
                )
                copied_ids = set(baseline_snapshot["copied_ids"])
                prompt = build_report_prompt(study)
                await join_off_loop(deps.start_background_user_turn, side.id, side, prompt)

            started = side
            side_id = side.id
            await app.state.turn_runner.run_pending(side_id)

            side_messages = [
                m
                for m in await session_messages(app, side_id)
                if str(getattr(m, "id", "")) not in copied_ids
            ]
            saved = _SIDE_TURN_RESULTS.pop(side_id, None)
            if saved is None:
                if attempt.stale_error:
                    raise StudyReportStaleDraftError(attempt.stale_error)
                turn_err = _side_turn_error(side_messages)
                if turn_err:
                    trace.event(
                        "SCIENCE-REPORT",
                        "study_report_failed reason=side_turn_error session=%s side=%s "
                        "study=%s detail=%s",
                        session_id,
                        side_id,
                        study,
                        turn_err,
                    )
                    raise RuntimeError(f"Study report writer turn failed: {turn_err}")
                fallback_text = _side_turn_assistant_text(side_messages)
                if not fallback_text:
                    trace.event(
                        "SCIENCE-REPORT",
                        "study_report_failed reason=empty_side_turn session=%s side=%s study=%s",
                        session_id,
                        side_id,
                        study,
                    )
                    raise RuntimeError(
                        "Study report writer finished without calling write_study_report or "
                        "returning report Markdown."
                    )

                # Keep the study claimed and ordered with parent rewinds/clears through
                # validation, compilation, file write, and version mint.
                saved = await _promote_fallback_report_locked(
                    app, session_id, study, side_id, fallback_text, attempt
                )

            after_entries = await join_off_loop(log.study_entries, study)
            entries_after = len(after_entries)
            if (
                entries_after != entries_before
                or _entries_digest(after_entries) != attempt.baseline_digest
            ):
                trace.event(
                    "SCIENCE-REPORT",
                    "study_report_log_count_changed session=%s study=%s before=%d after=%d",
                    session_id,
                    study,
                    entries_before,
                    entries_after,
                )
        finally:
            try:
                if started is not None:
                    await join_cleanup(finish_writer(started))
            finally:
                _SIDE_TURN_RESULTS.pop(attempt.side_id, None)
    except (Exception, asyncio.CancelledError) as exc:
        failure = (
            "Report writing was cancelled."
            if isinstance(exc, asyncio.CancelledError)
            else str(exc) or type(exc).__name__
        )
        if retirement_error is not None:
            exc.add_note(f"report_side_retire_failed: {type(retirement_error).__name__}")
            failure += " Cleanup of the temporary writer session also failed."
        raise
    else:
        if retirement_error is not None:
            failure = "The report was saved, but the temporary writer could not be closed."
            raise RuntimeError(failure) from retirement_error
    finally:
        # report_status looks up the current attempt. Keep this one claimed through
        # the read, then release and publish together without yielding to a retry.
        final_status = dict(saved or {})
        try:
            final_status = await join_off_loop(report_status, app, session_id, study)
        except (Exception, asyncio.CancelledError) as exc:
            trace.event("SCIENCE-REPORT", "report_status_failed study=%s error=%s", study, exc)
            if failure is None:
                failure = (
                    "The report was saved, but its status could not be refreshed."
                    if saved is not None
                    else "The report status could not be refreshed."
                )
                raise
        finally:
            attempt.error = failure
            attempt.phase = "failed" if failure is not None else "complete"
            final_status.update(
                writing=False, phase=attempt.phase, error=failure, started_at=attempt.started_at
            )
            try:
                publish(final_status)
            finally:
                attempt.settled.set()
    return final_status


__all__ = [
    "CHECKS_PLACEHOLDER",
    "CHECK_KIND_LABELS",
    "StudyReportStaleDraftError",
    "WRITE_STUDY_REPORT_TOOL_NAME",
    "active_target_ids",
    "build_checks_markdown",
    "build_report_prompt",
    "build_write_study_report_tool",
    "check_kind_label",
    "check_result_label",
    "compile_study_report",
    "format_report_header",
    "generate_study_report",
    "human_entry_labels",
    "parse_report_header",
    "report_relpath",
    "report_status",
    "save_study_report",
    "standing_conclusion",
    "write_study_report",
    "write_study_report_async",
]
