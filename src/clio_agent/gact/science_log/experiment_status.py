"""Derive experiment status from the runs linked to it and hypothesis verdicts.

An experiment's status comes from facts, never from a stored running/done flag:

* ``abandoned`` and ``superseded`` remain explicit acts recorded via ``set_status``.
* ``deferred`` is also recorded via ``set_status``: the person wants the method kept for
  later. It holds while the experiment has no run; once a run is linked, the run facts
  below decide its status as for any other experiment.
* ``running`` holds while any run of the experiment is active: its call's own execution
  task is live, its relay operation is non-final, or the call is still in flight in its
  session's turn.
* ``unknown`` holds when no run is active but at least one could not be resolved: the
  tool accepted it as running and CLIO can no longer find the task or relay operation
  that owns it. An unknown run is never counted as ended, and it is read again on every
  status read until its task or operation document is readable.
* ``awaiting_verdict`` holds once every run has ended, with results waiting to be read
  until the agent records the verdict.
* ``done`` holds once every run has ended and the verdict has been recorded (the tested
  hypothesis was set ``supported``, ``refuted`` or ``superseded`` after the experiment
  was logged, a standing ``conclusion`` claim or ``reframe`` cites the experiment or its
  observations, or a later experiment on the same hypothesis has taken over after its
  observations were written).
* ``planned`` holds while the experiment has no run.

The experiment's runs are only the calls its ``ran`` links name. An observation cites
the calls its evidence came from, which may be startup reads or inspections, so citing
a call does not make it a run. No other call counts, whatever its tool, and no
unclaimed call is attached to an experiment by position or time. A relay operation that
ended before the scheduler got any job of it (relay's ``not_submitted``/``declined``) is
not a run.

A run's state is read from one place for every compute shape (local or remote, CPU or
GPU, serial or MPI, one node or many): the call's own execution task in ``TaskHistory``
(never a Question its elicitation opened under the same invocation) and, when that task
carries a relay job card, the relay operation document the job card itself is read
from. The operation outranks the task: a job keeps running after the task that
submitted it is done, and ends when its operation does.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from clio_agent.gact.relay_job_runs import NOT_A_JOB_OUTCOMES, doc_never_submitted
from clio_agent.gact.science_log.entries import SET_ASIDE
from clio_agent.gact.science_log.lineage import call_reference, parse_reference
from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

EXPLICIT_EXPERIMENT_STATUSES: frozenset[str] = frozenset({"abandoned", "superseded"})
DEFERRED = "deferred"
VERDICT_HYPOTHESIS_STATUSES: frozenset[str] = frozenset({"supported", "refuted", "superseded"})

#: A run's state. ``NOT_A_RUN`` is a linked call that submitted no work (not counted).
ACTIVE, ENDED, UNKNOWN, NOT_A_RUN = "active", "ended", "unknown", ""

ACTIVE_TASK_STATUSES: frozenset[str] = frozenset(
    {
        "accepted",
        "queued",
        "running",
        "working",
        "active",
        "submitting",
        "awaiting_input",
        "input_required",
        "paused",
        "dispatching",
        "started",
        "pending",
    }
)
TERMINAL_TASK_STATUSES: frozenset[str] = frozenset(
    {
        "completed",
        "succeeded",
        "done",
        "failed",
        "cancelled",
        "canceled",
        "stopped",
        "error",
        "timed_out",
        "time_limit",
    }
)
ACTIVE_RELAY_STATES: frozenset[str] = frozenset(
    {
        "awaiting_input",
        "submitting",
        "queued",
        "pending",
        "configuring",
        "running",
        "completing",
        "stopping",
    }
)
TERMINAL_RELAY_STATES: frozenset[str] = frozenset(
    {
        "completed",
        "succeeded",
        "done",
        "failed",
        "cancelled",
        "canceled",
        "stopped",
        "error",
        "timed_out",
        "time_limit",
    }
)

_NON_EXECUTION_KINDS: frozenset[str] = frozenset({"question", "session", "approval", "elicitation"})
_FINAL_RELAY_STATES: frozenset[str] = TERMINAL_RELAY_STATES | frozenset({"complete", "ended"})


@dataclass
class _Claim:
    """A call an experiment's ``ran`` link names as one of its runs."""

    session: str
    call_id: str
    #: The tool and task handle the ``ran`` link recorded.
    tool: str = ""
    handle: str = ""
    #: The call's result was in when it was linked.
    settled: bool = False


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


def _turn_is_live(app: Any, session_id: str) -> bool:
    runner = getattr(app.state, "turn_runner", None)
    if runner is not None and hasattr(runner, "get_active"):
        active = runner.get_active(session_id)
        if active is not None:
            task = getattr(active, "task", None)
            if task is None or not hasattr(task, "done") or not task.done():
                return True
        return False
    sessions = getattr(app.state, "sessions", None)
    session = (
        sessions.get(session_id) if sessions is not None and hasattr(sessions, "get") else None
    )
    return str(getattr(session, "status", "") or "").strip().lower() in ACTIVE_TASK_STATUSES


def _is_execution_snapshot(snap: Any) -> bool:
    """Whether ``snap`` is work a call executes, not a Question or conversation it opened."""
    kind = str(getattr(snap, "kind", "") or "").strip().lower()
    if kind in _NON_EXECUTION_KINDS:
        return False
    backend = getattr(snap, "backend", None)
    owner = str(getattr(backend, "owner", "") or "").strip().lower() if backend else ""
    return owner != "question"


def _snapshot_is_terminal(snap: Any) -> bool:
    status = str(getattr(snap, "status", "") or "").strip().lower()
    return (
        getattr(snap, "terminal_at", None) is not None
        or getattr(snap, "ended_at", None) is not None
        or status in TERMINAL_TASK_STATUSES
    )


def _relay_state(raw: Any) -> str:
    """Classify a relay operation or job state; an unrecognized state is unknown."""
    state = str(raw or "").strip().lower()
    if not state:
        return NOT_A_RUN
    if state in ACTIVE_RELAY_STATES:
        return ACTIVE
    if state in _FINAL_RELAY_STATES:
        return ENDED
    return UNKNOWN


def _relay_card(snap: Any) -> Mapping[str, Any]:
    meta = getattr(snap, "metadata", None)
    card = meta.get(RELAY_JOB_META) if isinstance(meta, Mapping) else None
    return card if isinstance(card, Mapping) else {}


def _read_relay_operation(app: Any, operation_id: str) -> Mapping[str, Any] | None:
    if app is None or not operation_id:
        return None
    from clio_agent.gact.routes._compute_operations import read_operation_doc  # noqa: PLC0415

    return read_operation_doc(app, operation_id)


def _index_study_snapshots(
    app: Any, history: Any, branch_list: list[str]
) -> tuple[dict[str, Any], dict[tuple[str, str], Any]]:
    """Index ``TaskHistory`` snapshots across the claimed calls' task trees in one pass."""
    snap_by_handle: dict[str, Any] = {}
    snap_by_call: dict[tuple[str, str], Any] = {}

    sources = [history]
    arc_history = getattr(getattr(getattr(app, "state", None), "agent", None), "arc", None)
    legacy_history = getattr(arc_history, "task_history", None) if arc_history is not None else None
    if legacy_history is not None and legacy_history is not history:
        sources.append(legacy_history)

    for src in sources:
        if src is None:
            continue
        handles: list[str] = []
        if hasattr(src, "tree_handles"):
            seen_roots: set[str] = set()
            index = getattr(src, "index", None)
            for sid in branch_list:
                root = (
                    str(index.session_root(sid))
                    if index is not None and hasattr(index, "session_root")
                    else sid
                )
                if root in seen_roots:
                    continue
                seen_roots.add(root)
                handles.extend(src.tree_handles(root) or ())
        elif hasattr(src, "session_handles"):
            for sid in branch_list:
                handles.extend(src.session_handles(sid) or ())
        elif hasattr(src, "all_snapshots"):
            for snap in src.all_snapshots() or ():
                h = str(getattr(snap, "handle", "") or "")
                if h and h not in snap_by_handle:
                    snap_by_handle[h] = snap

        if handles:
            for h in dict.fromkeys(handles):
                if not h or h in snap_by_handle:
                    continue
                snap = (
                    src.task_snapshot(h)
                    if hasattr(src, "task_snapshot")
                    else (src.get(h) if hasattr(src, "get") else None)
                )
                if snap is not None:
                    snap_by_handle[h] = snap

    def _keep(key: tuple[str, str], snap: Any) -> None:
        previous = snap_by_call.get(key)
        if previous is None or (
            _snapshot_is_terminal(previous) and not _snapshot_is_terminal(snap)
        ):
            snap_by_call[key] = snap

    # A call's own execution task, never a Question its elicitation opened under the same
    # invocation: an answered Question would otherwise stand in for a still-running job.
    for snap in snap_by_handle.values():
        if not _is_execution_snapshot(snap):
            continue
        owner = getattr(snap, "owner", None)
        owner_sid = str(getattr(owner, "session_id", "") or getattr(snap, "session_id", "") or "")
        inv_id = str(getattr(snap, "invocation_id", "") or "")
        if not owner_sid or not inv_id:
            continue
        _keep((owner_sid, inv_id), snap)
        # A delegated child's task is owned by the child session; the spawn call that
        # started it belongs to the parent that holds the parent handle.
        if str(getattr(snap, "kind", "") or "").strip().lower() == "subagent":
            parent = snap_by_handle.get(str(getattr(owner, "parent_handle", "") or ""))
            parent_sid = str(getattr(getattr(parent, "owner", None), "session_id", "") or "")
            if parent_sid and parent_sid != owner_sid:
                _keep((parent_sid, inv_id), snap)

    return snap_by_handle, snap_by_call


class _RunReader:
    """Reads the state of claimed runs from ``TaskHistory`` and relay operation documents.

    Every read is in memory or one O(1) operation-document file read, so an unresolved
    run is simply read again on the next status read until its record is readable.
    """

    def __init__(self, app: Any, sessions: list[str]) -> None:
        self.app = app
        self.history = getattr(app.state, "task_history", None) if app is not None else None
        self.by_handle, self.by_call = (
            _index_study_snapshots(app, self.history, sessions) if app is not None else ({}, {})
        )
        self._docs: dict[str, Mapping[str, Any] | None] = {}
        self._live: dict[str, bool] = {}

    def _op_doc(self, op_id: str) -> Mapping[str, Any] | None:
        if op_id not in self._docs:
            self._docs[op_id] = _read_relay_operation(self.app, op_id)
        return self._docs[op_id]

    def _turn_live(self, session_id: str) -> bool:
        if session_id not in self._live:
            self._live[session_id] = self.app is not None and _turn_is_live(self.app, session_id)
        return self._live[session_id]

    def _snapshot(self, handle: str) -> Any:
        if not handle:
            return None
        if handle in self.by_handle:
            return self.by_handle[handle]
        history = self.history
        if history is None:
            return None
        if hasattr(history, "task_snapshot"):
            snap = history.task_snapshot(handle)
            if snap is None and hasattr(history, "resolve_handle"):
                resolved = history.resolve_handle(handle)
                if resolved and resolved != handle:
                    snap = history.task_snapshot(resolved)
            return snap
        return history.get(handle) if hasattr(history, "get") else None

    def _task_state(self, snap: Any) -> str:
        """One run state from a task and the relay operation its job card names."""
        card = _relay_card(snap)
        if str(card.get("outcome") or "").strip() in NOT_A_JOB_OUTCOMES:
            return NOT_A_RUN
        op_id = str(card.get("operation_id") or "").strip()
        doc = self._op_doc(op_id) if op_id else None
        if doc is not None:
            if doc_never_submitted(doc):
                return NOT_A_RUN
            op_state = _relay_state(doc.get("state"))
            if op_state in {ACTIVE, ENDED}:
                return op_state
        if _snapshot_is_terminal(snap):
            return ENDED
        status = str(getattr(snap, "status", "") or "").strip().lower()
        return ACTIVE if status in ACTIVE_TASK_STATUSES else UNKNOWN

    def state(self, claim: _Claim) -> str:
        snap = self.by_call.get((claim.session, claim.call_id)) or self._snapshot(claim.handle)
        if snap is not None:
            state = self._task_state(snap)
            own_tool = str(getattr(snap, "tool", "") or "")
            if state == NOT_A_RUN and claim.tool and own_tool and own_tool != claim.tool:
                # A job a linked script tried to submit; the script itself still ran.
                return ENDED if claim.settled or not self._turn_live(claim.session) else ACTIVE
            return state
        if claim.handle:
            # Accepted as running under a task CLIO cannot read now: not known to have ended.
            return UNKNOWN
        if claim.settled:
            return ENDED
        # Still in flight when linked and run by no task: such a call cannot outlive the
        # turn that made it.
        return ACTIVE if self._turn_live(claim.session) else ENDED


def _instant(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _hypothesis_verdict_on(exp: Mapping[str, Any], hyp: Mapping[str, Any]) -> bool:
    """Whether ``hyp`` carries a verdict recorded for ``exp``.

    A hypothesis already supported, refuted or retired before the experiment was logged
    holds a verdict on earlier work; it says nothing about the results of this one.
    """
    if str(hyp.get("status") or "") not in VERDICT_HYPOTHESIS_STATUSES:
        return False
    decided, logged = _instant(hyp.get("status_at")), _instant(exp.get("created_at"))
    return decided is None or logged is None or decided >= logged


def _verdict_recorded(
    exp: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
    linked_obs: Sequence[Mapping[str, Any]],
    cited_in_verdict: set[str],
    later_exp_on_hyp: set[str],
) -> bool:
    exp_id = str(exp["id"])
    hyp_ids = [hid for hid in _link_targets(exp, "hypothesis") if hid in by_id]
    if hyp_ids and all(_hypothesis_verdict_on(exp, by_id[hid]) for hid in hyp_ids):
        return True
    if exp_id in cited_in_verdict or any(str(obs["id"]) in cited_in_verdict for obs in linked_obs):
        return True
    return bool(linked_obs) and exp_id in later_exp_on_hyp


def _claim(claims: dict[str, _Claim], ref: str, default_session: str, **known: Any) -> None:
    session, call_id = parse_reference(ref, default_session)
    if not session or not call_id:
        return
    key = call_reference(session, call_id)
    existing = claims.get(key)
    if existing is None:
        claims[key] = _Claim(session, call_id, **known)
        return
    existing.settled = existing.settled or bool(known.get("settled"))
    existing.tool = existing.tool or str(known.get("tool") or "")
    existing.handle = existing.handle or str(known.get("handle") or "")


def apply_experiment_statuses(
    entries: list[dict[str, Any]], *, app: Any = None
) -> list[dict[str, Any]]:
    """Return ``entries`` with each experiment's status derived from its runs and verdict."""
    experiments = [e for e in entries if e.get("type") == "experiment" and e.get("id")]
    if not experiments:
        return entries

    by_id: dict[str, dict[str, Any]] = {
        str(entry["id"]): entry for entry in entries if entry.get("id")
    }
    obs_by_exp: dict[str, list[dict[str, Any]]] = {str(e["id"]): [] for e in experiments}
    claims: dict[str, dict[str, _Claim]] = {str(e["id"]): {} for e in experiments}
    cited_in_verdict: set[str] = set()

    for exp in experiments:
        branch = str(exp.get("branch") or "")
        for run in exp.get("runs") or ():
            if isinstance(run, Mapping) and run.get("call"):
                _claim(
                    claims[str(exp["id"])],
                    str(run["call"]),
                    branch,
                    tool=str(run.get("tool") or ""),
                    handle=str(run.get("handle") or ""),
                    settled=bool(run.get("settled")),
                )

    for entry in entries:
        etype = entry.get("type")
        if str(entry.get("status") or "") in SET_ASIDE:
            continue
        if etype == "observation":
            for exp_id in _link_targets(entry, "experiment"):
                if exp_id in obs_by_exp:
                    obs_by_exp[exp_id].append(entry)
        elif etype == "reframe":
            cited_in_verdict.update(_link_targets(entry, "triggered_by"))
        elif etype == "conclusion":
            fields = entry.get("fields")
            claims_made = fields.get("claims") if isinstance(fields, Mapping) else None
            for made in claims_made if isinstance(claims_made, list) else ():
                cites = made.get("cites") if isinstance(made, Mapping) else None
                if isinstance(cites, list):
                    cited_in_verdict.update(str(c) for c in cites if isinstance(c, str))

    # Hypotheses that opened a later non-abandoned experiment after an earlier one.
    exps_by_hyp: dict[str, list[dict[str, Any]]] = {}
    for exp in experiments:
        if str(exp.get("status") or "") in EXPLICIT_EXPERIMENT_STATUSES:
            continue
        for hid in _link_targets(exp, "hypothesis"):
            exps_by_hyp.setdefault(hid, []).append(exp)
    later_exp_on_hyp = {
        str(earlier["id"]) for group in exps_by_hyp.values() for earlier in group[:-1]
    }

    claim_sessions = list(
        dict.fromkeys(c.session for rows in claims.values() for c in rows.values())
    )
    reader = _RunReader(app, claim_sessions) if claim_sessions else None

    out: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("type") != "experiment" or not entry.get("id"):
            out.append(entry)
            continue
        current = str(entry.get("status") or "").strip()
        if current in EXPLICIT_EXPERIMENT_STATUSES:
            out.append(entry)
            continue
        exp_id = str(entry["id"])
        states = (
            {reader.state(claim) for claim in claims[exp_id].values()} if reader else set()
        ) - {NOT_A_RUN}

        # One set of run facts decides the status the card, the Method panel and the API
        # all show: any live run keeps the experiment running, and a run whose state CLIO
        # cannot read keeps it unknown, so neither can read as ended.
        if ACTIVE in states:
            derived_status = "running"
        elif UNKNOWN in states:
            derived_status = "unknown"
        elif ENDED in states:
            derived_status = (
                "done"
                if _verdict_recorded(
                    entry, by_id, obs_by_exp[exp_id], cited_in_verdict, later_exp_on_hyp
                )
                else "awaiting_verdict"
            )
        else:
            derived_status = DEFERRED if current == DEFERRED else "planned"

        if derived_status != current:
            entry = {**entry, "status": derived_status}
            by_id[exp_id] = entry
        out.append(entry)
    return out


def run_count(entries: Iterable[Mapping[str, Any]]) -> int:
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


__all__ = [
    "EXPLICIT_EXPERIMENT_STATUSES",
    "VERDICT_HYPOTHESIS_STATUSES",
    "apply_experiment_statuses",
    "run_count",
]
