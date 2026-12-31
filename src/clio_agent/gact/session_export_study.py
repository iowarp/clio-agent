"""The study of an exported conversation.

The Science log is a plugin, and the export asks it for the study as its own tab does: the
plugin's ``study`` data function answers with the entries, without what was rewound. The answer is
the transcript's ``science_log``: the interactive export opens it, and the script-free document
shows it as the section built here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from html import escape
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

#: The data function that gives a conversation's study, and the scheme its plugin's tab answers.
_STUDY, _SCHEME = "study", "study"
#: A study with more entries is shown by its answers alone in the document without scripts.
_WHOLE_STUDY_ENTRIES = 40
_ANSWERS = 5
_ANSWER_CHARS = 4_000


def exported_study(
    app: FastAPI, sid: str, excluded_sessions: frozenset[str]
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The study ``sid`` is in, or ``None``, and what the export has to say about reading it.

    Nothing of a conversation in ``excluded_sessions`` is in it.
    """

    from clio_agent.gact.data_sources import (  # noqa: PLC0415
        DataSourceError,
        data_now,
        plugin_giving,
    )
    from clio_agent.plugin_host._record_store import holds_records  # noqa: PLC0415
    from clio_agent.plugin_host._science_records import PLUGIN  # noqa: PLC0415

    try:
        record, _ = plugin_giving(app, sid, _SCHEME)
    except DataSourceError as exc:
        if not holds_records(app, PLUGIN, sid):
            return None, []
        return None, [{"reason": "study_not_read", "message": str(exc)}]
    try:
        study = data_now(app, sid, record, _STUDY, {})
    except DataSourceError as exc:
        return None, [{"reason": "study_not_read", "message": str(exc)}]
    if not isinstance(study, dict) or not study.get("in_study"):
        return None, []

    def kept(rows: Any, name: str) -> list[Any]:
        return [row for row in rows or () if row.get(name) not in excluded_sessions]

    study["branches"] = kept(study.get("branches"), "session_id")
    study["entries"] = kept(study.get("entries"), "branch")
    study["questions"] = kept(study.get("questions"), "session_id")
    study["calls"] = _cited_calls(app, study["entries"])
    return study, []


def _cited_calls(app: FastAPI, entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What each call the study cites ran and where, with its files, by call id."""

    from clio_agent.gact.session_export_active import export_artifact_registry  # noqa: PLC0415

    cited: dict[str, None] = {}
    for entry in entries:
        fields = entry.get("fields") or {}
        claims = [claim for claim in fields.get("claims") or () if isinstance(claim, Mapping)]
        named = [row.get("call_id") for row in fields.get("lineage") or ()]
        named += [row.get("analysis_call") for row in (fields, *claims)]
        cited |= dict.fromkeys(str(name).rpartition("/")[2] for name in named if name)
    registry = export_artifact_registry(app)
    if registry is None:
        return {}
    found = {name: registry.get_transform(name.removeprefix("call:")) for name in cited}
    return {name: record.to_payload() for name, record in found.items() if record is not None}


def study_section(study: dict[str, Any] | None, *, whole: bool = True) -> str:
    """The study as a section of the document; without ``whole``, a long one by its answers."""

    if not isinstance(study, dict) or not study.get("in_study"):
        return ""
    if whole or len(study.get("entries") or ()) <= _WHOLE_STUDY_ENTRIES:
        return _study_section(study)
    return _study_summary(study)


_CHECK_KINDS: dict[str, str] = {
    "invariant": "Invariant",
    "convergence": "Convergence",
    "known_case": "Known case",
    "independent_route": "Independent route",
    "held_out": "Held-out condition",
    "reference": "Reference",
}


def _short(text: str, limit: int = 56) -> str:
    """``text`` on one line, cut at ``limit`` characters."""

    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def _entry_labels(entries: list[dict[str, Any]]) -> dict[str, str]:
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


def _standing_conclusion(entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return the latest non-superseded conclusion entry, or the latest conclusion if all are."""

    conclusions = [e for e in entries if e.get("type") == "conclusion"]
    if not conclusions:
        return None
    active = [
        c for c in conclusions if str(c.get("status") or "") not in {"superseded", "withdrawn"}
    ]
    return active[-1] if active else conclusions[-1]


def _active_targets(entries: list[dict[str, Any]]) -> set[str]:
    """Objective checks in scope of the active question / standing conclusion."""

    conclusion = _standing_conclusion(entries)
    if conclusion is not None:
        raw_checks = (conclusion.get("derived") or {}).get("checks")
        if isinstance(raw_checks, list):
            return {
                str(item["id"])
                for item in raw_checks
                if isinstance(item, dict) and item.get("role") == "objective" and item.get("id")
            }
    return {
        str(entry["id"])
        for entry in entries
        if entry.get("type") == "check"
        and entry.get("status") in ("open", "waived")
        and (entry.get("fields") or {}).get("role") == "objective"
    }


def _check_kind(check: dict[str, Any], *, current_targets: set[str] | None = None) -> str:
    """SL1 human label for a check's ``Kind`` column."""

    fields = check.get("fields") or {}
    role = str(fields.get("role") or "evidence")
    if role == "objective":
        cid = str(check.get("id") or "")
        if current_targets is not None and current_targets and cid not in current_targets:
            return "Target, replaced"
        return "Target"
    raw_kind = str(fields.get("kind") or "").strip()
    if raw_kind in _CHECK_KINDS:
        return f"Evidence ({_CHECK_KINDS[raw_kind]})"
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
        if _standing_conclusion(entries) is not None:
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


def _check_result(
    entries: list[dict[str, Any]],
    check: dict[str, Any],
    *,
    standing_targets: dict[str, dict[str, Any]],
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

    info = check.get("derived") or {}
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
        standing_targets=standing_targets,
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
    conclusion = _standing_conclusion(entries)
    if conclusion is None:
        return {}
    raw_targets = (conclusion.get("derived") or {}).get("targets")
    if isinstance(raw_targets, list):
        return {
            str(item["check"]): item
            for item in raw_targets
            if isinstance(item, dict) and item.get("check")
        }
    return {}


def _run_count(entries: Iterable[Mapping[str, Any]]) -> int:
    """How many distinct calls the study's experiments link as ``ran``: its runs.

    Results (observations) are not runs; every surface that says "N runs" counts this.
    """

    return len(
        {
            str(run.get("call") or "")
            for entry in entries
            if entry.get("type") == "experiment"
            for run in entry.get("runs") or ()
            if isinstance(run, Mapping) and run.get("call")
        }
    )


def _criterion(fields: dict[str, Any]) -> str:
    parts: list[str] = []
    basis = str(fields.get("basis") or "").strip()
    if basis:
        parts.append(basis)
    criterion = fields.get("criterion")
    if isinstance(criterion, dict):
        field = str(criterion.get("field") or "").strip()
        op = str(criterion.get("operator") or "").strip()
        if "min" in criterion or "max" in criterion:
            bounds = f"{criterion.get('min', '')}..{criterion.get('max', '')}".strip(".")
            spec = f"{field} {op} {bounds}".strip()
        elif "expected" in criterion:
            spec = f"{field} {op} {criterion.get('expected')}".strip()
        else:
            spec = f"{field} {op}".strip()
        if spec:
            parts.append(spec)
    return " — ".join(parts)


def _study_counts(entries: list[dict[str, Any]], stops: int) -> str:
    """The Science log header's counts, each with its singular or plural noun."""

    def kind(name: str) -> int:
        return sum(1 for e in entries if e.get("type") == name)

    counts = [
        (kind("hypothesis"), "idea", "ideas"),
        (_run_count(entries), "run", "runs"),
        (kind("observation"), "result", "results"),
        (kind("check"), "check", "checks"),
        (kind("conclusion"), "conclusion", "conclusions"),
    ]
    if stops:
        counts.append((stops, "stop", "stops"))
    return ", ".join(f"{n} {one if n == 1 else many}" for n, one, many in counts)


def _study_section(science_log: dict[str, Any] | None) -> str:
    """Render the Science log archive section (CQ20) using SL1 plain-language vocabulary."""

    if not isinstance(science_log, dict) or not science_log.get("in_study"):
        return ""

    entries = [e for e in science_log.get("entries") or () if isinstance(e, dict)]
    stops = [s for s in science_log.get("stops") or () if isinstance(s, dict)]
    labels = _entry_labels(entries)
    by_id = {str(e.get("id") or ""): e for e in entries}
    prose_id_re = re.compile(
        r"(?i)\b(?:(?:question|hypothesis|experiment|observation|evidence|"
        r"conclusion|check|reframe|conflict)\s+)?([er]_[0-9a-f]{6,})\b"
    )

    def _clean(raw: Any, *, as_status_reason: bool = False) -> str:
        text_val = str(raw or "").strip()
        if not text_val:
            return ""
        if as_status_reason and text_val in labels:
            return f"Replaced by {labels[text_val]}"
        return prose_id_re.sub(
            lambda m: labels.get(m.group(1).lower(), m.group(0)),
            text_val,
        )

    questions = [e for e in entries if e.get("type") == "question"]
    active_questions = [
        q for q in questions if str(q.get("status") or "") not in {"superseded", "reframed"}
    ]
    title_entry = (
        active_questions[-1] if active_questions else (questions[-1] if questions else None)
    )
    study_title = (
        _clean((title_entry.get("fields") or {}).get("statement") or "Study")
        if title_entry is not None
        else "Study"
    )

    ideas = [e for e in entries if e.get("type") == "hypothesis"]
    results = [e for e in entries if e.get("type") == "observation"]
    checks = [e for e in entries if e.get("type") == "check"]
    conclusions = [e for e in entries if e.get("type") == "conclusion"]
    reframes = [e for e in entries if e.get("type") == "reframe"]

    blocks: list[str] = [
        '<section id="science-log" class="export-section">',
        "<h2>Science log</h2>",
        f"<h3>{escape(study_title)}</h3>",
        f'<p class="meta">{_study_counts(entries, len(stops))}</p>',
    ]

    if conclusions:
        blocks.append("<h3>Answer</h3>")
        for conclusion in reversed(conclusions):
            fields = conclusion.get("fields") or {}
            status = str(conclusion.get("status") or "")
            label = labels.get(str(conclusion.get("id") or ""), "Answer")
            badge = (
                f'<span class="science-badge">{escape(status)}</span>'
                if status and status not in {"active", "open", "recorded"}
                else ""
            )
            answer_text = _clean(fields.get("answer"))
            claims = [c for c in fields.get("claims") or () if isinstance(c, dict)]
            unvalidated = [_clean(u) for u in fields.get("unvalidated") or () if _clean(u)]
            derived_raw = conclusion.get("derived")
            derived: dict[str, Any] = derived_raw if isinstance(derived_raw, dict) else {}
            for item in derived.get("open_items") or ():
                if not isinstance(item, dict) or item.get("type") != "experiment":
                    continue
                mname = str(item.get("name") or labels.get(str(item.get("id") or ""), "Method"))
                meta = [str(item.get("status") or "planned")]
                if item.get("detail"):
                    meta.append(str(item["detail"]))
                if item.get("from_branch"):
                    meta.append(f"from {item['from_branch']}")
                mlabel = _clean(item.get("label"))
                note = f"Unclosed method: {mname} ({'; '.join(meta)})" + (
                    f": {mlabel}" if mlabel else ""
                )
                if note not in unvalidated:
                    unvalidated.append(note)
            in_scope_checks = [
                labels.get(str(item.get("id") or ""), "")
                for item in (derived.get("checks") or ())
                if isinstance(item, dict) and item.get("id")
            ]
            in_scope_checks = [c for c in in_scope_checks if c]

            card: list[str] = [f'<div class="science-card"><h4>{escape(label)}{badge}</h4>']
            if answer_text:
                card.append(f"<p><strong>{escape(answer_text)}</strong></p>")
            if claims:
                card.append("<ul>")
                for claim in claims:
                    text = _clean(claim.get("text"))
                    cites = [
                        labels.get(str(cid), "")
                        for cid in claim.get("cites") or ()
                        if labels.get(str(cid), "")
                    ]
                    cite_note = (
                        f' <span class="meta">({escape(", ".join(cites))})</span>' if cites else ""
                    )
                    card.append(f"<li>{escape(text)}{cite_note}</li>")
                card.append("</ul>")
            if in_scope_checks:
                card.append(
                    f'<p class="meta">Checks in scope: {escape(", ".join(in_scope_checks))}</p>'
                )
            if unvalidated:
                card.append("<h5>Not checked</h5><ul>")
                for line in unvalidated:
                    card.append(f"<li>{escape(line)}</li>")
                card.append("</ul>")
            card.append("</div>")
            blocks.append("".join(card))

    blocks.append("<h3>Checks</h3>")
    if checks:
        current_targets = _active_targets(entries)
        standing_targets = _standing_target_map(entries)
        rows_html: list[str] = [
            '<table class="science-table"><thead><tr>'
            "<th>Check</th><th>Kind</th><th>Results</th><th>Result</th><th>Basis</th>"
            "</tr></thead><tbody>"
        ]
        for check in checks:
            fields = check.get("fields") or {}
            derived = check.get("derived") or {}
            statement = _clean(fields.get("statement"))
            kind_text = _check_kind(check, current_targets=current_targets)
            results_count = int(derived.get("results") or 0)
            result_text = _clean(
                _check_result(
                    entries,
                    check,
                    standing_targets=standing_targets,
                )
            )
            basis_text = _clean(_criterion(fields))
            rows_html.append(
                "<tr>"
                f"<td>{escape(statement)}</td>"
                f"<td>{escape(kind_text)}</td>"
                f"<td>{results_count}</td>"
                f"<td>{escape(result_text)}</td>"
                f"<td>{escape(basis_text)}</td>"
                "</tr>"
            )
        rows_html.append("</tbody></table>")
        blocks.append("".join(rows_html))
    else:
        blocks.append('<p class="meta">No checks were declared in this study.</p>')

    blocks.append("<h3>What was tried</h3>")
    if len(questions) > 1 or reframes:
        blocks.append("<h4>Questions</h4><ul>")
        for q in questions:
            qlabel = labels.get(str(q.get("id") or ""), "Study question")
            stmt = _clean((q.get("fields") or {}).get("statement"))
            status = str(q.get("status") or "")
            status_note = f" ({status})" if status and status not in {"open", "active"} else ""
            blocks.append(
                f"<li><strong>{escape(qlabel)}</strong>{escape(status_note)}: {escape(stmt)}</li>"
            )
        for rf in reframes:
            rationale = _clean((rf.get("fields") or {}).get("rationale"))
            blocks.append(f"<li><strong>Question changed</strong>: {escape(rationale)}</li>")
        blocks.append("</ul>")

    if ideas:
        blocks.append("<h4>Ideas</h4><ul>")
        for idea in ideas:
            ilabel = labels.get(str(idea.get("id") or ""), "Idea")
            idea_claim = _clean((idea.get("fields") or {}).get("claim"))
            status = str(idea.get("status") or "")
            reason = _clean(idea.get("status_reason"), as_status_reason=True)
            status_meta = f" — {status}" + (f": {reason}" if reason else "") if status else ""
            blocks.append(
                f'<li><strong>{escape(ilabel)}</strong>: {escape(idea_claim)}<span class="meta">{escape(status_meta)}</span></li>'
            )
        blocks.append("</ul>")

    if results:
        blocks.append("<h4>Results</h4><ul>")
        for result_entry in results:
            rlabel = labels.get(str(result_entry.get("id") or ""), "Result")
            fields = result_entry.get("fields") or {}
            result = _clean(fields.get("result"))
            outcome = fields.get("outcome")
            verdict = (
                str(outcome.get("value") or "") if isinstance(outcome, dict) else str(outcome or "")
            )
            check_names = [
                labels.get(str(lk.get("to") or ""), "")
                for lk in result_entry.get("links") or ()
                if lk.get("relation") == "check" and str(lk.get("to") or "") in by_id
            ]
            check_names = [c for c in check_names if c]
            tag = f" [{verdict}]" if verdict else ""
            for_check = f" ({', '.join(check_names)})" if check_names else ""
            result_status = str(result_entry.get("status") or "")
            result_reason = _clean(result_entry.get("status_reason"), as_status_reason=True)
            status_meta = (
                f" — {result_status}" + (f": {result_reason}" if result_reason else "")
                if result_status and result_status != "recorded"
                else ""
            )
            blocks.append(
                f"<li><strong>{escape(rlabel)}</strong>{escape(tag)}{escape(for_check)}: "
                f'{escape(result)}<span class="meta">{escape(status_meta)}</span></li>'
            )
        blocks.append("</ul>")

    if stops:
        blocks.append("<h4>Stops and decisions</h4><ul>")
        for stop in stops:
            kind = str(stop.get("kind") or "stop")
            heading = "Decision" if kind == "decision" else "Stopped here"
            reason = _clean(stop.get("message") or stop.get("reason"))
            by = _format_actor(stop.get("answered_by"))
            by_note = f" (by {by})" if by else ""
            blocks.append(
                f"<li><strong>{escape(heading)}</strong>{escape(by_note)}: {escape(reason)}</li>"
            )
        blocks.append("</ul>")

    blocks.append("</section>")
    return "".join(blocks)


def _study_summary(science_log: dict[str, Any]) -> str:
    """Render a compact Science log summary when a study has too many entries for static DOM."""

    entries = [e for e in science_log.get("entries") or () if isinstance(e, dict)]
    stops = [s for s in science_log.get("stops") or () if isinstance(s, dict)]
    labels = _entry_labels(entries)
    prose_id_re = re.compile(
        r"(?i)\b(?:(?:question|hypothesis|experiment|observation|evidence|"
        r"conclusion|check|reframe|conflict)\s+)?([er]_[0-9a-f]{6,})\b"
    )

    def _clean(raw: Any) -> str:
        text_val = str(raw or "").strip()
        if not text_val:
            return ""
        return prose_id_re.sub(
            lambda m: labels.get(m.group(1).lower(), m.group(0)),
            text_val,
        )

    questions = [e for e in entries if e.get("type") == "question"]
    active_questions = [
        q for q in questions if str(q.get("status") or "") not in {"superseded", "reframed"}
    ]
    title_entry = (
        active_questions[-1] if active_questions else (questions[-1] if questions else None)
    )
    study_title = (
        _clean((title_entry.get("fields") or {}).get("statement") or "Study")
        if title_entry is not None
        else "Study"
    )
    conclusions = [e for e in entries if e.get("type") == "conclusion"]

    blocks: list[str] = [
        '<section id="science-log" class="export-section">',
        "<h2>Science log</h2>",
        f"<h3>{escape(study_title)}</h3>",
        f'<p class="meta">{_study_counts(entries, len(stops))}</p>',
    ]
    if conclusions:
        blocks.append("<h3>Answer</h3>")
        for conclusion in reversed(conclusions[-_ANSWERS:]):
            fields = conclusion.get("fields") or {}
            label = labels.get(str(conclusion.get("id") or ""), "Answer")
            answer_text = _clean(fields.get("answer"))
            if len(answer_text) > _ANSWER_CHARS:
                answer_text = answer_text[:_ANSWER_CHARS] + "\n\n..."
            blocks.append(
                f'<div class="science-card"><h4>{escape(label)}</h4>'
                + (f"<p><strong>{escape(answer_text)}</strong></p>" if answer_text else "")
                + "</div>"
            )
    blocks.append(
        f'<p class="meta">Complete study log ({len(entries)} entries) is stored in compressed '
        "archive pieces inside this HTML file and opens in the interactive viewer.</p></section>"
    )
    return "".join(blocks)


__all__ = ["exported_study", "study_section"]
