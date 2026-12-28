"""Writing and reading the science log on the task layer's one writer.

An entry is a ``science.entry`` semantic event in the event log of the session that
wrote it (its branch), recorded by ``TaskHistory`` with the confirmed-write path task
observations use. A study belongs to the session that wrote its root Question; its
id is that Question's id. Which sessions hold a study's entries is found through two
derived ``task_lookup`` list rows (``sci.s.<session>`` and ``sci.study.<study>``),
written before the event they describe, so a crash can only leave a hint the next
read re-checks. Entries load on demand from each session's log; nothing is replayed
at boot.

Every branch reads the whole study (siblings and cousins included) and writes only
its own entries. A session's study is the study of the first entry it wrote, else the
study its task tree's root belongs to, else (a person's branch of a conversation in a
study) the study of the conversation it was forked from.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from clio_agent.gact.science_log.checks import derive, gate_conclusion
from clio_agent.gact.science_log.entries import (
    CROSS_STUDY_RELATIONS,
    DEFAULT_STATUS,
    LATER_RELATIONS,
    LINKS,
    META_TYPES,
    RAN_RELATION,
    STATUSES,
    EntryRejected,
    normalize_links,
    validate_fields,
)

logger = logging.getLogger(__name__)

EVENT_TYPE = "science.entry"
_SESSION_ROW = "sci.s."
_STUDY_ROW = "sci.study."


def entry_id(session_id: str, invocation: str) -> str:
    """A replay of the same call writes the same entry, never a second one."""

    return "e_" + hashlib.sha256((session_id + "\0" + invocation).encode()).hexdigest()[:12]


class ScienceLog:
    """The study log for one app: reads per session on demand, writes through history."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.history = app.state.task_history
        self._entries: dict[str, list[dict[str, Any]]] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------- reading
    def _raw_session_entries(self, session_id: str) -> list[dict[str, Any]]:
        """Append-only entries ``session_id`` wrote, in order (loaded from ARC once)."""

        with self._lock:
            cached = self._entries.get(session_id)
            if cached is not None:
                return list(cached)
        rows: list[dict[str, Any]] = []
        live = getattr(self.history.arc, "_live", None)
        for segment in live.iter_session_event_segments(session_id) if live is not None else ():
            content = segment.content
            if str(content.get("event_type", "")) != EVENT_TYPE:
                continue
            record = (content.get("payload") or {}).get("record")
            if isinstance(record, dict) and not any(r["id"] == record.get("id") for r in rows):
                rows.append(record)
        with self._lock:
            self._entries.setdefault(session_id, rows)
            return list(self._entries[session_id])

    def session_entries(self, session_id: str) -> list[dict[str, Any]]:
        """Active-branch entries ``session_id`` wrote, excluding rewound/cleared calls."""

        from clio_agent.gact.science_log.active_branch import (  # noqa: PLC0415
            filter_active_science_entries,
            is_discarded_science_branch,
            session_discarded_science_state,
        )

        if is_discarded_science_branch(self.app, session_id):
            return []
        raw = self._raw_session_entries(session_id)
        if not raw:
            return raw
        discarded, retained, clear_ts = session_discarded_science_state(self.app, session_id)
        if not discarded and clear_ts is None:
            return raw
        kept, _ = filter_active_science_entries(
            raw,
            discarded_calls_by_branch={session_id: discarded} if discarded else {},
            retained_calls_by_branch={session_id: retained} if retained else {},
            clear_cutoff_by_branch={session_id: clear_ts} if clear_ts is not None else {},
        )
        return kept

    def study_of(self, session_id: str, *, _seen: frozenset[str] = frozenset()) -> str | None:
        """The study ``session_id`` belongs to, or ``None``."""

        from clio_agent.gact.science_log.active_branch import (  # noqa: PLC0415
            is_discarded_science_branch,
        )

        if (
            not session_id
            or session_id in _seen
            or is_discarded_science_branch(self.app, session_id)
        ):
            return None
        for entry in self.session_entries(session_id):
            candidate = str(entry.get("study") or "").strip()
            if candidate and any(
                row.get("id") == candidate for row in self.study_entries(candidate)
            ):
                return candidate
        index = self.history.index
        rows = index.rows(_SESSION_ROW, session_id)
        for row in rows:
            candidate = str(row)
            if any(entry.get("id") == candidate for entry in self.study_entries(candidate)):
                return candidate
        root = index.session_root(session_id)
        if root != session_id:
            found = self.study_of(root, _seen=_seen | {session_id})
            if found:
                return found
        session = self.app.state.sessions.get(session_id)
        meta = getattr(session, "metadata", None) or {}
        side = meta.get("side_session")
        if isinstance(side, dict):
            side_study = str(side.get("study") or "").strip()
            if side_study and any(
                entry.get("id") == side_study for entry in self.study_entries(side_study)
            ):
                return side_study
            parent_sid = str(side.get("parent_session_id") or "").strip()
            if parent_sid:
                found = self.study_of(parent_sid, _seen=_seen | {session_id})
                if found:
                    return found
        origin = (meta.get("fork_origin") or {}).get("session_id")
        return self.study_of(str(origin), _seen=_seen | {session_id}) if origin else None

    def study_sessions(self, study: str, *, include_discarded: bool = False) -> list[str]:
        """The sessions holding a study's entries (its branches), root first.

        Active reads omit branches discarded by an ancestor's rewind; pass
        ``include_discarded=True`` for append-only audit/index maintenance.
        """

        rows = list(dict.fromkeys(str(row) for row in self.history.index.rows(_STUDY_ROW, study)))
        if include_discarded or not rows:
            return rows
        from clio_agent.gact.science_log.active_branch import (  # noqa: PLC0415
            active_science_branches,
        )

        active, _ = active_science_branches(self.app, rows)
        return active

    def study_entries(self, study: str) -> list[dict[str, Any]]:
        """Every active-branch entry of the study, in the order each branch wrote them."""

        from clio_agent.gact.science_log.active_branch import (  # noqa: PLC0415
            active_science_branches,
            filter_active_science_entries,
            session_discarded_science_state,
        )

        all_branches = self.study_sessions(study, include_discarded=True)
        _, excluded_branches = active_science_branches(self.app, all_branches)
        raw: list[dict[str, Any]] = []
        discarded_by_branch: dict[str, frozenset[str]] = {}
        retained_by_branch: dict[str, frozenset[str]] = {}
        clear_by_branch: dict[str, float] = {}
        for session_id in all_branches:
            raw.extend(
                entry
                for entry in self._raw_session_entries(session_id)
                if entry.get("study") == study
            )
            if session_id in excluded_branches:
                continue
            d_cids, r_cids, clear_ts = session_discarded_science_state(self.app, session_id)
            if d_cids:
                discarded_by_branch[session_id] = d_cids
            if r_cids:
                retained_by_branch[session_id] = r_cids
            if clear_ts is not None:
                clear_by_branch[session_id] = clear_ts
        raw.sort(key=lambda e: (str(e.get("created_at")), str(e.get("id"))))
        if not discarded_by_branch and not clear_by_branch and not excluded_branches:
            return raw
        kept, _ = filter_active_science_entries(
            raw,
            discarded_calls_by_branch=discarded_by_branch,
            retained_calls_by_branch=retained_by_branch,
            clear_cutoff_by_branch=clear_by_branch,
            excluded_branches=excluded_branches,
            study_id=study,
        )
        return kept

    def effective(
        self, study: str, *, entries: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        """The study's findings with status changes and later links applied."""

        raw = entries if entries is not None else self.study_entries(study)
        return derive(self._applied(raw), app=self.app)

    @staticmethod
    def _applied(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The findings among ``entries`` with status changes and later links applied."""

        by_id = {entry["id"]: entry for entry in entries if entry.get("id")}
        status: dict[str, dict[str, Any]] = {}
        later: dict[str, list[dict[str, str]]] = {}
        runs: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            if entry["type"] == "status":
                target_id = entry["fields"]["entry"]
                target = by_id.get(target_id)
                if (
                    target is not None
                    and target.get("type") == "experiment"
                    and entry["fields"].get("status") not in STATUSES["experiment"]
                ):
                    continue
                status[target_id] = entry
            elif entry["type"] == "link":
                fields = entry["fields"]
                if fields["relation"] == RAN_RELATION:
                    # A run is a recorded call, not an entry: it stays out of ``links``.
                    runs.setdefault(fields["from"], []).append(
                        {"call": fields["to"], "by": entry["id"], **(fields.get("run") or {})}
                    )
                    continue
                later.setdefault(fields["from"], []).append(
                    {"relation": fields["relation"], "to": fields["to"], "by": entry["id"]}
                )
        out = []
        for entry in entries:
            if entry["type"] in META_TYPES:
                continue
            change = status.get(entry["id"])
            decided = (change or {}).get("fields", {}).get("answered_by")
            out.append(
                {
                    **entry,
                    "status": change["fields"]["status"] if change else entry["status"],
                    **(
                        {
                            "status_reason": change["fields"]["reason"],
                            "status_at": change.get("created_at", ""),
                            "status_branch": change.get("branch", ""),
                        }
                        if change
                        else {}
                    ),
                    **({"status_by": decided} if decided else {}),
                    **({"runs": runs[entry["id"]]} if entry["id"] in runs else {}),
                    "links": [*entry["links"], *later.get(entry["id"], [])],
                }
            )
        return out

    def stops(
        self, study: str, *, entries: list[dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        """The study's stops and decisions, in time order (SL9).

        A stop is a write the log refused on structure: what was attempted, the reason
        code, the checks named and the writer's branch. A decision is a person's (or the
        question policy's) answer to a waive, a withdrawal or a changed criterion: a
        "no" is a stop entry whose reason is ``not_approved``, and a "yes" is the status
        entry it allowed.
        """

        rows = []
        raw = entries if entries is not None else self.study_entries(study)
        for entry in raw:
            fields = entry.get("fields") or {}
            if entry["type"] == "stop":
                rows.append(
                    {
                        "id": entry["id"],
                        "kind": "decision" if fields.get("answered_by") else "stop",
                        "attempted": fields.get("attempted", ""),
                        "reason": fields.get("reason", ""),
                        "message": fields.get("message", ""),
                        "checks": list(fields.get("checks") or []),
                        "approved": False if fields.get("answered_by") else None,
                        "answered_by": fields.get("answered_by"),
                        "question": fields.get("question", ""),
                        "branch": entry.get("branch", ""),
                        "at": entry.get("created_at", ""),
                    }
                )
            elif entry["type"] == "status" and fields.get("answered_by"):
                rows.append(
                    {
                        "id": entry["id"],
                        "kind": "decision",
                        "attempted": fields.get("decision", ""),
                        "reason": fields.get("reason", ""),
                        "message": "",
                        "checks": [fields.get("entry", "")],
                        "approved": True,
                        "answered_by": fields.get("answered_by"),
                        "question": fields.get("question", ""),
                        "branch": entry.get("branch", ""),
                        "at": entry.get("created_at", ""),
                    }
                )
        return rows

    # ------------------------------------------------------------- writing
    def write(
        self,
        session_id: str,
        entry_type: str,
        fields: Any,
        links: Any,
        invocation: str,
        *,
        decision: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Validate and record one finding; returns it, or raises :class:`EntryRejected`.

        ``decision`` is the person's answer when the write needed one
        (:meth:`approval_for_write`): ``{"approved", "answered_by", "question"}``.
        """

        from clio_agent.gact.science_log.lineage import observation_sources  # noqa: PLC0415

        clean = validate_fields(entry_type, fields)
        rows = normalize_links(entry_type, links)
        if entry_type == "observation":
            self._check_outcome_pair(clean, rows)
        identity = entry_id(session_id, invocation)
        with self.history.serialized(writing=True):
            existing = self._existing(session_id, identity)
            if existing is not None:
                return existing
            study = self.study_of(session_id)
            local = [row for row in rows if row["relation"] not in CROSS_STUDY_RELATIONS]
            if study is None:
                if entry_type != "question" or local:
                    raise EntryRejected(
                        "study_missing",
                        "write the study's question first: this session is not in a study",
                    )
                study = identity  # the root Question names the study
            elif clean.get("budget") is not None:
                raise EntryRejected(
                    "budget_not_root", "only a study's root question declares a budget"
                )
            visible = {entry["id"]: entry for entry in self.study_entries(study)}
            self._check_links(entry_type, local, visible)
            self._check_cross_study(session_id, study, entry_type, rows)
            if entry_type == "conclusion":
                for claim in clean["claims"]:
                    self._check_cited(claim["cites"], visible)
                question = next(row["to"] for row in rows if row["relation"] == "question")
                try:
                    gate_conclusion(self.effective(study), question, clean)
                except EntryRejected as refused:
                    self._record_stop_locked(
                        session_id, study, "conclusion", refused, invocation, question=question
                    )
                    raise
            if entry_type == "check":
                clean = self._bind_plan_item(session_id, clean)
                self._check_supersede(session_id, study, clean, rows, invocation, decision)
            if entry_type == "observation":
                clean = observation_sources(self.app, session_id, clean)
                self._charge(study, visible, clean)
            if entry_type == "view":
                clean["dashboard_id"] = self._check_view_dashboard(session_id, clean)
            entry = {
                "id": identity,
                "study": study,
                "branch": session_id,
                "session": session_id,
                "type": entry_type,
                "fields": clean,
                "links": rows,
                "status": DEFAULT_STATUS[entry_type],
                "created_at": datetime.now(timezone.utc).isoformat(),
                "invocation": invocation,
            }
            self._record(session_id, study, entry)
            if entry_type == "check":
                self._record_superseded_locked(session_id, study, entry, decision)
            return entry

    # ------------------------------------------------------------- checks
    @staticmethod
    def _check_outcome_pair(fields: dict[str, Any], rows: list[dict[str, str]]) -> None:
        """An outcome and a check link come together."""

        linked = any(row["relation"] == "check" for row in rows)
        if fields.get("outcome") and not linked:
            raise EntryRejected(
                "outcome_without_check",
                "an outcome is the verdict of a check: link the check this run decides",
            )
        if linked and not fields.get("outcome"):
            raise EntryRejected(
                "outcome_missing",
                "an observation that links a check names its verdict: outcome {call, field}, "
                "the field of a cited call's result that holds it. The log copies the value",
            )

    def _bind_plan_item(self, session_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        """A check that is a checklist item takes the item's text as its statement (CK9)."""

        number = fields.get("plan_item")
        if number is None:
            return fields
        from clio_agent.gact.plan_checklist import checklist_items  # noqa: PLC0415
        from clio_agent.gact.session_plan import plan_state  # noqa: PLC0415

        root = self.app.state.sessions.get(self.history.index.session_root(session_id))
        plan = plan_state(root) if root is not None else {}
        if not plan.get("text") or plan.get("status") not in {"approved", "active"}:
            raise EntryRejected(
                "plan_missing",
                "a check names a plan_item of an approved plan, and this conversation has "
                "none that is approved or active",
            )
        items = checklist_items(str(plan["text"]))
        if not 1 <= int(number) <= len(items):
            raise EntryRejected(
                "plan_item_unknown",
                f"the plan's acceptance checklist has {len(items)} item"
                f"{'s' if len(items) != 1 else ''}; there is no item {number}",
            )
        return {**fields, "statement": items[int(number) - 1]}

    def _outcome_count(self, study: str, check: str) -> int:
        return sum(
            1
            for entry in self.study_entries(study)
            if entry["type"] == "observation"
            and (entry.get("fields") or {}).get("outcome")
            and any(r["relation"] == "check" and r["to"] == check for r in entry["links"])
        )

    def approval_for_write(
        self, session_id: str, entry_type: str, fields: Any, links: Any
    ) -> dict[str, Any] | None:
        """The question a write needs answered first, or ``None``.

        Only a check that supersedes one that already has an outcome asks: a criterion
        is not changed after its result without someone seeing it (CK4).
        """

        if entry_type != "check":
            return None
        try:
            clean = validate_fields(entry_type, fields)
            rows = normalize_links(entry_type, links)
        except EntryRejected:
            return None  # the write itself refuses it, with its reason
        old_id = next((row["to"] for row in rows if row["relation"] == "supersedes"), "")
        study = self.study_of(session_id)
        if not old_id or study is None:
            return None
        old = next((e for e in self.study_entries(study) if e["id"] == old_id), None)
        runs = self._outcome_count(study, old_id)
        if old is None or old["type"] != "check" or not runs:
            return None
        try:
            clean = self._bind_plan_item(session_id, clean)
        except EntryRejected:
            return None
        was = str((old.get("fields") or {}).get("statement") or "")
        return {
            "decision": "supersede",
            "check": old_id,
            "study": study,
            "prompt": (
                f"Change check {was!r} to {clean['statement']!r} (from: {clean['basis']}). "
                f"The check already has {runs} recorded outcome{'s' if runs != 1 else ''}. "
                "Allow?"
            ),
        }

    def approval_for_status(
        self, session_id: str, target: str, status: str, reason: str
    ) -> dict[str, Any] | None:
        """The question a status change needs answered first, or ``None``.

        Waiving a check asks the person (CK5). So does withdrawing one that already has
        an outcome, for the reason superseding one does.
        """

        study = self.study_of(session_id)
        if study is None:
            return None
        entry = next((e for e in self.study_entries(study) if e["id"] == target), None)
        if entry is None or entry["type"] != "check":
            return None
        statement = str((entry.get("fields") or {}).get("statement") or "")
        if status == "waived":
            verb = "Waive"
        elif status == "withdrawn" and self._outcome_count(study, target):
            verb = "Withdraw"
        else:
            return None
        return {
            "decision": "waive" if status == "waived" else "withdraw",
            "check": target,
            "study": study,
            "prompt": f"{verb} check {statement!r}: {str(reason).strip().rstrip('.')}. Allow?",
        }

    def _check_supersede(
        self,
        session_id: str,
        study: str,
        fields: dict[str, Any],
        rows: list[dict[str, str]],
        invocation: str,
        decision: dict[str, Any] | None,
    ) -> None:
        old_id = next((row["to"] for row in rows if row["relation"] == "supersedes"), "")
        if not old_id or not self._outcome_count(study, old_id):
            return
        self._require_approval(session_id, study, "supersede", [old_id], invocation, decision)

    def _require_approval(
        self,
        session_id: str,
        study: str,
        attempted: str,
        checks: list[str],
        invocation: str,
        decision: dict[str, Any] | None,
    ) -> None:
        """Refuse ``not_approved`` unless the person allowed it; a "no" is put on record."""

        if decision is None:
            raise EntryRejected(
                "approval_required",
                "this change to a check needs the person's answer, which the tool asks for",
                checks=checks,
            )
        if decision.get("approved"):
            return
        refused = EntryRejected(
            "not_approved",
            "the person did not allow it: the check stays as it is",
            checks=checks,
        )
        self._record_stop_locked(session_id, study, attempted, refused, invocation, decision)
        raise refused

    def _record_superseded_locked(
        self,
        session_id: str,
        study: str,
        check: dict[str, Any],
        decision: dict[str, Any] | None,
    ) -> None:
        """Writing a check that supersedes another records ``superseded`` on the old one,
        a derived status entry with the new check's id as its reason (CK4)."""

        for row in check["links"]:
            if row["relation"] != "supersedes":
                continue
            invocation = f"derived:check_superseded:{row['to']}:{check['id']}"
            identity = entry_id(session_id, invocation)
            if self._existing(session_id, identity) is not None:
                continue
            fields: dict[str, Any] = {
                "entry": row["to"],
                "status": "superseded",
                "reason": check["id"],
            }
            if decision is not None and decision.get("approved"):
                fields.update(
                    decision="supersede",
                    answered_by=decision.get("answered_by"),
                    question=str(decision.get("question") or ""),
                )
            self._record(
                session_id,
                study,
                {
                    "id": identity,
                    "study": study,
                    "branch": session_id,
                    "session": session_id,
                    "type": "status",
                    "fields": fields,
                    "links": [],
                    "status": "recorded",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "invocation": invocation,
                },
            )

    def record_stop(
        self,
        session_id: str,
        attempted: str,
        refused: EntryRejected,
        invocation: str,
        decision: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Put a refused write on the study's record (SL9); ``None`` outside a study."""

        with self.history.serialized(writing=True):
            study = self.study_of(session_id)
            if study is None:
                return None
            return self._record_stop_locked(
                session_id, study, attempted, refused, invocation, decision
            )

    def _record_stop_locked(
        self,
        session_id: str,
        study: str,
        attempted: str,
        refused: EntryRejected,
        invocation: str,
        decision: dict[str, Any] | None = None,
        *,
        question: str = "",
    ) -> dict[str, Any]:
        """A ``stop`` meta entry: what was attempted, the reason code, the checks named
        and the writer's branch, keyed by the writing call."""

        identity = entry_id(session_id, invocation + ":stop")
        existing = self._existing(session_id, identity)
        if existing is not None:
            return existing
        fields: dict[str, Any] = {
            "attempted": attempted,
            "reason": refused.reason,
            "message": str(refused),
            "checks": list(refused.checks),
        }
        if question:
            fields["question_entry"] = question
        if decision is not None:
            fields.update(
                answered_by=decision.get("answered_by"),
                question=str(decision.get("question") or ""),
            )
        entry = {
            "id": identity,
            "study": study,
            "branch": session_id,
            "session": session_id,
            "type": "stop",
            "fields": fields,
            "links": [],
            "status": "recorded",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "invocation": invocation + ":stop",
        }
        self._record(session_id, study, entry)
        return entry

    def link(
        self, session_id: str, source: str, relation: str, target: str, invocation: str
    ) -> dict[str, Any]:
        """Add a relation between two visible entries later (a ``link`` entry).

        ``ran`` ties an experiment to a recorded call that runs it: the target is the
        call's ``call:`` reference, resolved in the writer's transcript or a delegate's.
        """

        if relation not in LATER_RELATIONS:
            raise EntryRejected(
                "link_relation_invalid",
                f"relation must be one of {', '.join(sorted(LATER_RELATIONS))}",
            )
        if relation == RAN_RELATION:
            from clio_agent.gact.science_log.lineage import run_claim  # noqa: PLC0415

            call, run = run_claim(self.app, session_id, target)
            return self._meta(
                session_id,
                "link",
                {"from": source, "relation": relation, "to": call, "run": run},
                (source,),
                invocation,
            )
        return self._meta(
            session_id,
            "link",
            {"from": source, "relation": relation, "to": target},
            (source, target),
            invocation,
        )

    def set_status(
        self,
        session_id: str,
        target: str,
        status: str,
        reason: str,
        invocation: str,
        *,
        decision: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a status change of a visible entry (a ``status`` entry).

        ``decision`` is the person's answer when the change needed one
        (:meth:`approval_for_status`).
        """

        if not str(reason or "").strip():
            raise EntryRejected("status_reason_missing", "a status change gives its reason")
        fields: dict[str, Any] = {"entry": target, "status": status, "reason": reason}
        return self._meta(session_id, "status", fields, (target,), invocation, decision=decision)

    # ------------------------------------------------------------- internals
    def _check_view_dashboard(self, session_id: str, fields: dict[str, Any]) -> str:
        """A view attaches a dashboard the writing session published: its report id."""

        from clio_agent.gact.dashboard_reports import list_dashboard_reports  # noqa: PLC0415

        wanted = str(fields.get("dashboard_id") or "").removeprefix("artifact://").strip()
        if not wanted:
            raise EntryRejected(
                "view_needs_dashboard",
                "a view attaches a dashboard: build it with the create-dashboard skill, "
                "publish it with publish_dashboard_report, and give its report id as "
                "dashboard_id",
            )
        for report in list_dashboard_reports(self.app, session_id):
            if wanted in (report["id"], report["artifact_id"]):
                return str(report["id"])
        raise EntryRejected(
            "view_dashboard_missing",
            f"this session published no dashboard {wanted!r}: publish it with "
            "publish_dashboard_report first; a view attaches a dashboard of the session "
            "that writes it",
        )

    def _meta(
        self,
        session_id: str,
        kind: str,
        fields: dict[str, Any],
        targets: Iterable[str],
        invocation: str,
        *,
        decision: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        identity = entry_id(session_id, invocation)
        with self.history.serialized(writing=True):
            existing = self._existing(session_id, identity)
            if existing is not None:
                return existing
            study = self.study_of(session_id)
            if study is None:
                raise EntryRejected("study_missing", "this session is not in a study")
            visible = {entry["id"]: entry for entry in self.study_entries(study)}
            for target in targets:
                if target not in visible:
                    raise EntryRejected(
                        "entry_unknown", f"{target!r} is not an entry of this study"
                    )
            if (
                kind == "link"
                and fields["relation"] == RAN_RELATION
                and visible[fields["from"]]["type"] != "experiment"
            ):
                raise EntryRejected(
                    "run_link_needs_experiment",
                    f"{fields['from']!r} is a {visible[fields['from']]['type']}: a run is "
                    "linked to the experiment it runs",
                )
            if kind == "status":
                changed = visible[fields["entry"]]
                allowed = STATUSES[changed["type"]]
                if fields["status"] not in allowed:
                    detail = (
                        f"a {changed['type']} is one of {', '.join(sorted(allowed))}"
                        if changed["type"] != "experiment"
                        else (
                            "an experiment's running, unknown, awaiting_verdict and done states "
                            "come from its runs and verdict; set_status only records "
                            f"{', '.join(sorted(allowed))}"
                        )
                    )
                    raise EntryRejected("status_invalid", detail)
                if changed["type"] == "check":
                    fields = self._check_status(
                        session_id, study, changed, fields, invocation, decision
                    )
            entry = {
                "id": identity,
                "study": study,
                "branch": session_id,
                "session": session_id,
                "type": kind,
                "fields": fields,
                "links": [],
                "status": "recorded",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "invocation": invocation,
            }
            self._record(session_id, study, entry)
            return entry

    def _check_status(
        self,
        session_id: str,
        study: str,
        check: dict[str, Any],
        fields: dict[str, Any],
        invocation: str,
        decision: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """A check's status change: ``superseded`` is only ever derived, and a waive (or a
        withdrawal after an outcome) carries the person's answer."""

        status = fields["status"]
        if status == "superseded":
            raise EntryRejected(
                "status_invalid",
                "a check is superseded by writing the check that replaces it, with a "
                "supersedes link",
            )
        asks = status == "waived" or (
            status == "withdrawn" and self._outcome_count(study, check["id"])
        )
        if not asks:
            return fields
        attempted = "waive" if status == "waived" else "withdraw"
        self._require_approval(session_id, study, attempted, [check["id"]], invocation, decision)
        assert decision is not None
        return {
            **fields,
            "decision": attempted,
            "answered_by": decision.get("answered_by"),
            "question": str(decision.get("question") or ""),
        }

    def _check_cross_study(
        self, session_id: str, study: str, entry_type: str, rows: list[dict[str, str]]
    ) -> None:
        """``builds_on`` names a conclusion or a question of another study in the
        writer's workspace (SL12). It is the one link that leaves the study."""

        for row in rows:
            if row["relation"] not in CROSS_STUDY_RELATIONS:
                continue
            target = self.find_entry(row["to"], workspace_of=session_id)
            if target is None:
                raise EntryRejected(
                    "link_target_unknown",
                    f"{row['to']!r} is not an entry of another study in this workspace: "
                    "builds_on names the conclusion or the question a new study starts from",
                )
            if target["study"] == study:
                question_id = (
                    target["id"]
                    if target["type"] == "question"
                    else next(
                        (
                            link["to"]
                            for link in target.get("links") or ()
                            if link.get("relation") == "question"
                        ),
                        study,
                    )
                )
                raise EntryRejected(
                    "link_target_unknown",
                    f"{row['to']!r} is in this same study ({study!r}), whereas builds_on "
                    "links to an earlier study in this workspace; when a new question "
                    "changes or follows up an earlier question in the same study, link "
                    f"that question ({question_id!r}) with reframes",
                )
            types = LINKS[entry_type][row["relation"]][0]
            if target["type"] not in types:
                raise EntryRejected(
                    "link_target_type",
                    f"{row['relation']!r} links to a {' or '.join(sorted(types))}, "
                    f"not a {target['type']}",
                )

    # ------------------------------------------------------------- other studies
    def workspace_studies(self, session_id: str) -> list[str]:
        """The studies with a branch in ``session_id``'s workspace, oldest first."""

        from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

        sessions = self.app.state.sessions
        own = getattr(sessions.get(session_id), "workspace_id", None)
        if not own:
            root = sessions.get(self.history.index.session_root(session_id))
            own = getattr(root, "workspace_id", None)
        if not own:
            return []
        index = self.history.index
        found: dict[str, None] = {}
        for member in sessions.ids(PageQuery(workspace_id=str(own), archived=None)):
            for study in index.rows(_SESSION_ROW, member):
                candidate = str(study)
                if candidate not in found and any(
                    entry.get("id") == candidate for entry in self.study_entries(candidate)
                ):
                    found[candidate] = None
        return sorted(found, key=lambda study: self._study_started(study))

    def _study_started(self, study: str) -> str:
        entries = self.study_entries(study)
        return str(entries[0].get("created_at") or "") if entries else ""

    def find_entry(self, wanted: str, *, workspace_of: str) -> dict[str, Any] | None:
        """An entry by id in any study of ``workspace_of``'s workspace, or ``None``."""

        for study in self.workspace_studies(workspace_of):
            for entry in self.study_entries(study):
                if entry["id"] == wanted:
                    return entry
        return None

    def _existing(self, session_id: str, identity: str) -> dict[str, Any] | None:
        return next((e for e in self.session_entries(session_id) if e["id"] == identity), None)

    @staticmethod
    def _check_links(
        entry_type: str, rows: list[dict[str, str]], visible: dict[str, dict[str, Any]]
    ) -> None:
        for row in rows:
            target = visible.get(row["to"])
            if target is None:
                raise EntryRejected(
                    "link_target_unknown", f"{row['to']!r} is not an entry of this study"
                )
            types = LINKS[entry_type][row["relation"]][0]
            if target["type"] not in types:
                raise EntryRejected(
                    "link_target_type",
                    f"{row['relation']!r} links to a {' or '.join(sorted(types))}, "
                    f"not a {target['type']}",
                )

    @staticmethod
    def _check_cited(cites: list[str], visible: dict[str, dict[str, Any]]) -> None:
        for cited in cites:
            if cited not in visible:
                raise EntryRejected(
                    "citation_unknown", f"claim cites {cited!r}, which is not an entry here"
                )

    @staticmethod
    def _charge(study: str, visible: dict[str, dict[str, Any]], fields: dict[str, Any]) -> None:
        root = visible.get(study)
        budget = (root or {}).get("fields", {}).get("budget") if root else None
        if not budget:
            return
        cost = fields.get("cost")
        if cost is None:
            raise EntryRejected(
                "cost_missing",
                f"this study has a budget of {budget['amount']} {budget['unit']}: "
                "an observation states its cost",
            )
        spent = sum(
            float(entry["fields"].get("cost") or 0)
            for entry in visible.values()
            if entry["type"] == "observation"
        )
        if spent + float(cost) > float(budget["amount"]):
            raise EntryRejected(
                "budget_exhausted",
                f"the study's budget of {budget['amount']} {budget['unit']} has "
                f"{float(budget['amount']) - spent:g} left; this observation costs {cost}",
            )

    def _record(self, session_id: str, study: str, entry: dict[str, Any]) -> None:
        """Index hints first, then the event, then this process's cache."""

        from clio_agent.gact.science_log.active_branch import (  # noqa: PLC0415
            is_discarded_science_branch,
        )
        from clio_agent.gact.task_index_records import list_row  # noqa: PLC0415

        index = self.history.index
        root = index.session_root(session_id)
        writer_discarded = is_discarded_science_branch(self.app, session_id)
        # The writer and its task tree's root both name the study, so every session
        # of the tree finds it, whichever branch wrote first. A discarded writer
        # keeps its own audit hint without claiming an active tree root's slot.
        # Keep prior hints for audit and append a replacement study once earlier
        # hints on the root are no longer active, without crossing an active study.
        hint_members = (session_id,) if writer_discarded else dict.fromkeys((session_id, root))
        for member in hint_members:
            known = list(dict.fromkeys(str(row) for row in index.rows(_SESSION_ROW, member)))
            if study in known:
                continue
            if member != session_id and any(
                existing.get("id") == prior
                for prior in known
                for existing in self.study_entries(prior)
            ):
                continue
            index.put_lookup(list_row(_SESSION_ROW, member, [*known, study]))
        all_members = self.study_sessions(study, include_discarded=True)
        if session_id not in all_members:
            index.put_lookup(list_row(_STUDY_ROW, study, [*all_members, session_id]))
        self.history._record(EVENT_TYPE, session_id, entry["id"], entry)
        with self._lock:
            self._entries.setdefault(session_id, []).append(entry)
        bus = getattr(self.app.state, "bus", None)
        if bus is not None and not writer_discarded:
            from clio_agent.gact.events import Event  # noqa: PLC0415

            # The writer's stream, its tree root's (where the person reads the study) and
            # every active branch's that holds entries, so a tab open on any branch stays live.
            active_members = self.study_sessions(study)
            recipients = [
                member
                for member in dict.fromkeys((session_id, root, *active_members))
                if member == session_id
                or member in active_members
                or not is_discarded_science_branch(self.app, member)
            ]
            for member in recipients:
                bus.publish(Event(type="science.entry", session_id=member, payload=entry))


def science_log(app: Any) -> ScienceLog:
    """The app's science log (created on first use)."""

    log = getattr(app.state, "science_log", None)
    if log is None:
        log = ScienceLog(app)
        app.state.science_log = log
    return log


__all__ = ["EVENT_TYPE", "ScienceLog", "entry_id", "science_log"]
