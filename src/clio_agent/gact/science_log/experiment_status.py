"""Derive experiment status from run records and hypothesis verdicts.

An experiment's status comes from facts, never from a stored running/done flag:

* ``abandoned`` and ``superseded`` remain explicit acts recorded via ``set_status``.
* ``running`` holds while any of the experiment's linked runs or jobs is active: its
  call's own execution task is live, its relay operation is non-final, or its session
  turn is still running.
* ``unknown`` holds when no linked run is active but at least one could not be
  resolved: the tool accepted it as running and CLIO can no longer find, or no longer
  has contact with, the task or relay operation that owns it. An unknown run is never
  counted as ended.
* ``awaiting_verdict`` holds once every linked run has ended, with results waiting to
  be read until the agent records the verdict.
* ``done`` holds once every linked run has ended and the verdict has been recorded (the
  tested hypothesis has status ``supported``, ``refuted`` or ``superseded``, a standing
  ``conclusion``/``reframe`` cites the experiment's results, or standing ``evidence``
  has read its observations and a later experiment on the same hypothesis has taken
  over).
* ``planned`` holds when no run or job has started or ended yet.

A run's state is read from one place for every compute shape (local or remote, CPU or
GPU, serial or MPI, one node or many): the call's own execution task in ``TaskHistory``
(never a Question its elicitation opened under the same invocation) and, when that task
carries a relay job card, the relay operation document the job card itself is read
from. The operation outranks the task: a job keeps running after the task that
submitted it is done, and ends when its operation does.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypedDict

from clio_agent.gact.science_log.entries import SET_ASIDE
from clio_agent.gact.science_log.lineage import parse_reference
from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

EXPLICIT_EXPERIMENT_STATUSES: frozenset[str] = frozenset({"abandoned", "superseded"})
VERDICT_HYPOTHESIS_STATUSES: frozenset[str] = frozenset({"supported", "refuted", "superseded"})

#: A run's state. ``""`` means no fact was found at all (the run is not counted).
ACTIVE, ENDED, UNKNOWN = "active", "ended", "unknown"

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

_RUN_CODE_TOOLS: frozenset[str] = frozenset({"run_python", "run_code"})
_RUN_SHELL_TOOLS: frozenset[str] = frozenset({"shell_bash", "bash", "run_command"})
_SPAWN_TOOLS: frozenset[str] = frozenset(
    {"spawn_agent_task", "spawn_agents_parallel", "run_workflow"}
)
_READONLY_SHELL_VERBS: frozenset[str] = frozenset(
    {
        "ls",
        "pwd",
        "cat",
        "head",
        "tail",
        "wc",
        "stat",
        "file",
        "which",
        "where",
        "echo",
        "rg",
        "grep",
        "find",
    }
)


@dataclass(frozen=True)
class _RunFact:
    key: str
    branch: str
    started_at: str
    active: bool
    ended: bool
    call_ref: str = ""
    handle: str = ""
    operation_id: str = ""
    job_id: str = ""
    unknown: bool = False


class _FactFlags(TypedDict):
    active: bool
    ended: bool
    unknown: bool


def _fact_flags(state: str) -> _FactFlags:
    return {"active": state == ACTIVE, "ended": state == ENDED, "unknown": state == UNKNOWN}


def _part_get(part: Any, key: str) -> Any:
    return part.get(key) if isinstance(part, Mapping) else getattr(part, key, None)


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


def _base_tool_name(name: str) -> str:
    return str(name or "").strip().rsplit("__", 1)[-1].rsplit(".", 1)[-1].lower()


def _is_readonly_shell(args: Any) -> bool:
    if not isinstance(args, Mapping):
        return False
    cmd = str(args.get("command") or args.get("cmd") or "").strip()
    if not cmd:
        return True
    if any(tok in cmd for tok in (">", "|", ";", "&&", "||", "\n", "$(", "`")):
        return False
    first = cmd.split(None, 1)[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
    return first in _READONLY_SHELL_VERBS


_NON_EXPERIMENT_TOOL_BASES: frozenset[str] = frozenset(
    {
        "serve",
        "relay_serve",
        "packages_manage",
        "packages_read",
        "files_read",
        "files_write",
        "exec_read",
        "describe",
        "cancel",
        "stop",
        "literature_lookup",
        "web_search",
        "web_fetch",
        "log_entry",
        "set_status",
        "add_link",
        "science_log",
        "science_write",
        "read_file",
        "write_file",
        "edit_file",
        "list_directory",
        "glob",
        "grep",
    }
)
_NON_EXPERIMENT_TOOL_SUFFIXES: tuple[str, ...] = (
    "_serve",
    "_packages_manage",
    "_packages_read",
    "_files_read",
    "_files_write",
    "_exec_read",
    "_describe",
    "_cancel",
    "_stop",
)
_RELAY_STATUS_BASES: frozenset[str] = frozenset(
    {"run", "relay_run", "describe", "relay_describe", "jobs", "relay_jobs"}
)
_RELAY_STATUS_SUFFIXES: tuple[str, ...] = ("_run", "_describe", "_jobs")
_MAX_JSON_PARSE_CHARS = 65536


def _is_execution_call(tool_name: str, args: Any) -> bool:
    base = _base_tool_name(tool_name)
    if not base:
        return False
    if base in _RUN_CODE_TOOLS or base in _SPAWN_TOOLS:
        return True
    if base in _RUN_SHELL_TOOLS:
        return not _is_readonly_shell(args)
    if base == "relay_run" or (base.endswith("_run") and "relay" in tool_name.lower()):
        return True
    if base == "run" and ("relay" in tool_name.lower() or isinstance(args, Mapping)):
        return True
    return False


def _is_relay_status_call(tool_name: str) -> bool:
    base = _base_tool_name(tool_name)
    if not base:
        return False
    return base in _RELAY_STATUS_BASES or base.endswith(_RELAY_STATUS_SUFFIXES)


def _is_non_experiment_call(tool_name: str, args: Any) -> bool:
    if _is_execution_call(tool_name, args):
        return False
    lowered = str(tool_name or "").strip().lower()
    if "slicer3d" in lowered:
        return True
    base = _base_tool_name(tool_name)
    if not base:
        return False
    if base in _NON_EXPERIMENT_TOOL_BASES:
        return True
    return base.endswith(_NON_EXPERIMENT_TOOL_SUFFIXES)


def _parse_json_dict(raw: Any) -> Mapping[str, Any] | None:
    if isinstance(raw, Mapping):
        return raw
    if isinstance(raw, str):
        if len(raw) > _MAX_JSON_PARSE_CHARS:
            return None
        stripped = raw.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                return None
            return parsed if isinstance(parsed, dict) else None
    return None


def _extract_part_payload(part: Any) -> Mapping[str, Any] | None:
    structured = _part_get(part, "structured_content")
    if isinstance(structured, Mapping):
        return structured
    meta = _part_get(part, "metadata")
    if isinstance(meta, Mapping):
        meta_res = meta.get("result")
        if isinstance(meta_res, Mapping):
            nested_sc = meta_res.get("structuredContent") or meta_res.get("structured_content")
            if isinstance(nested_sc, Mapping):
                return nested_sc
            return meta_res
        parsed_meta = _parse_json_dict(meta_res)
        if parsed_meta is not None:
            return parsed_meta
    for key in ("result", "output", "content"):
        val = _part_get(part, key)
        parsed = _parse_json_dict(val)
        if parsed is not None:
            return parsed
        if isinstance(val, list):
            for item in val:
                item_text = _part_get(item, "text") if isinstance(item, Mapping) else None
                parsed_item = _parse_json_dict(item_text)
                if parsed_item is not None:
                    return parsed_item
    return None


def _part_call_id(part: Any) -> str:
    return str(
        _part_get(part, "call_id") or _part_get(part, "tool_call_id") or _part_get(part, "id") or ""
    )


def _stored_session_messages(messages_store: Any, session_id: str) -> Iterable[Any]:
    """Read already-resident messages without cold-rehydrating multi-MB transcripts.

    On a live GACT server ``messages_store`` is a ``ResidentLedgerSet`` backed by
    ``clio-core`` message-part atoms while ``TaskHistory`` already holds every durable
    tool/task execution in memory. Calling ``messages_store.get`` on cold branches
    rehydrates 20+ MB transcripts across subagents on every ``GET /science-log`` poll.
    Plain ``dict`` / in-memory stores do not expose ``peek_resident`` and fall through
    to ``get`` / ``list``.
    """
    if messages_store is None:
        return ()
    if hasattr(messages_store, "peek_resident"):
        return messages_store.peek_resident(session_id) or ()
    if hasattr(messages_store, "get"):
        try:
            return messages_store.get(session_id, []) or ()
        except TypeError:
            return messages_store.get(session_id) or ()
    if hasattr(messages_store, "list"):
        return messages_store.list(session_id) or ()
    return ()


def _session_parts(app: Any, session_id: str) -> list[tuple[str, Any]]:
    """Yield ``(fallback_timestamp, part)`` across stored and live active-turn messages."""
    out: list[tuple[str, Any]] = []
    seen_calls: set[str] = set()
    seen_results: set[str] = set()

    messages_store = getattr(app.state, "messages", None)
    for msg in _stored_session_messages(messages_store, session_id):
        ts = str(_part_get(msg, "created_at") or "")
        for part in _part_get(msg, "parts") or ():
            ptype = str(_part_get(part, "type") or "")
            cid = _part_call_id(part)
            if ptype == "tool_call" and cid:
                seen_calls.add(cid)
            elif ptype == "tool_result" and cid:
                seen_results.add(cid)
            out.append((ts, part))

    try:
        from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

        turn_transcript = _session_turn_transcript(app, session_id)
    except (ImportError, AttributeError, RuntimeError):
        turn_transcript = None
    if turn_transcript is not None and hasattr(turn_transcript, "snapshot"):
        for part in turn_transcript.snapshot() or ():
            ptype = str(_part_get(part, "type") or "")
            cid = _part_call_id(part)
            if ptype == "tool_call" and cid and cid in seen_calls:
                continue
            if ptype == "tool_result" and cid and cid in seen_results:
                continue
            if ptype == "tool_call" and cid:
                seen_calls.add(cid)
            elif ptype == "tool_result" and cid:
                seen_results.add(cid)
            out.append(("", part))

    runner = getattr(app.state, "turn_runner", None)
    active = (
        runner.get_active(session_id)
        if runner is not None and hasattr(runner, "get_active")
        else None
    )
    live_messages = getattr(active, "transcript", None) if active is not None else None
    if isinstance(live_messages, Iterable):
        for msg in live_messages:
            ts = str(_part_get(msg, "created_at") or "")
            for part in _part_get(msg, "parts") or ():
                ptype = str(_part_get(part, "type") or "")
                cid = _part_call_id(part)
                if ptype == "tool_call" and cid and cid in seen_calls:
                    continue
                if ptype == "tool_result" and cid and cid in seen_results:
                    continue
                out.append((ts, part))
    return out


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


_NON_EXECUTION_KINDS: frozenset[str] = frozenset({"question", "session", "approval", "elicitation"})
_FINAL_RELAY_STATES: frozenset[str] = TERMINAL_RELAY_STATES | frozenset({"complete", "ended"})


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
        return ""
    if state in ACTIVE_RELAY_STATES:
        return ACTIVE
    if state in _FINAL_RELAY_STATES:
        return ENDED
    return UNKNOWN


def _relay_card(snap: Any) -> Mapping[str, Any]:
    meta = getattr(snap, "metadata", None)
    card = meta.get(RELAY_JOB_META) if isinstance(meta, Mapping) else None
    return card if isinstance(card, Mapping) else {}


def _card_job_id(card: Mapping[str, Any]) -> str:
    jobs = card.get("jobs")
    for row in jobs if isinstance(jobs, list) else ():
        if isinstance(row, Mapping) and str(row.get("job_id") or "").strip():
            return str(row["job_id"]).strip()
    return str(card.get("job_id") or "").strip()


def _payload_reports_active(payload: Mapping[str, Any]) -> bool:
    """Whether a tool result says the work it started is accepted and still going."""
    status = str(payload.get("status") or payload.get("state") or "").strip().lower()
    if status in TERMINAL_TASK_STATUSES or status in _FINAL_RELAY_STATES:
        return False
    return (
        status in ACTIVE_TASK_STATUSES
        or status in ACTIVE_RELAY_STATES
        or payload.get("accepted") is True
    )


def _read_relay_operation(app: Any, operation_id: str) -> Mapping[str, Any] | None:
    if app is None or not operation_id:
        return None
    from clio_agent.gact.routes._compute_operations import read_operation_doc  # noqa: PLC0415

    return read_operation_doc(app, operation_id)


def _operation_job_id(doc: Mapping[str, Any]) -> str:
    from clio_agent.gact.routes._compute_operations import operation_job_id  # noqa: PLC0415

    return operation_job_id(doc)


def _index_study_snapshots(
    app: Any, history: Any, branch_list: list[str]
) -> tuple[dict[str, Any], dict[tuple[str, str], Any]]:
    """Index ``TaskHistory`` snapshots across the study's task trees in one pass."""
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
        previous = snap_by_call.get((owner_sid, inv_id))
        if previous is None or (
            _snapshot_is_terminal(previous) and not _snapshot_is_terminal(snap)
        ):
            snap_by_call[(owner_sid, inv_id)] = snap

    return snap_by_handle, snap_by_call


def _collect_study_runs(
    app: Any,
    branches: Iterable[str],
    experiment_branches: set[str],
    *,
    claimed_calls: set[str] | None = None,
    claimed_handles: set[str] | None = None,
    claimed_ops: set[str] | None = None,
) -> tuple[
    list[_RunFact],
    dict[str, _RunFact],
    dict[str, _RunFact],
    dict[str, _RunFact],
    dict[str, _RunFact],
]:
    """Scan transcripts and ``TaskHistory`` across ``branches`` for execution run facts."""
    branch_list = list(dict.fromkeys(b for b in branches if b))
    branch_set = set(branch_list)
    history = getattr(app.state, "task_history", None) if app is not None else None
    explicit_calls = claimed_calls or set()
    explicit_handles = claimed_handles or set()
    explicit_ops = claimed_ops or set()
    snap_by_handle, snap_by_call = _index_study_snapshots(app, history, branch_list)

    relay_ops: dict[str, dict[str, str]] = {}
    relay_jobs: dict[str, str] = {}
    raw_calls: list[dict[str, Any]] = []
    op_docs: dict[str, Mapping[str, Any] | None] = {}

    def _op_doc(op_id: str) -> Mapping[str, Any] | None:
        if op_id not in op_docs:
            op_docs[op_id] = _read_relay_operation(app, op_id)
        return op_docs[op_id]

    def _lookup_snapshot(handle: str) -> Any:
        if not handle:
            return None
        if handle in snap_by_handle:
            return snap_by_handle[handle]
        if history is None:
            return None
        snap = None
        if hasattr(history, "task_snapshot"):
            snap = history.task_snapshot(handle)
            if snap is None and hasattr(history, "resolve_handle"):
                resolved = history.resolve_handle(handle)
                if resolved and resolved != handle:
                    snap = history.task_snapshot(resolved)
        elif hasattr(history, "get"):
            snap = history.get(handle)
        return snap

    def _task_state(snap: Any) -> str:
        """One run state from a task and the relay operation its job card names."""
        if snap is None:
            return ""
        op_id = str(_relay_card(snap).get("operation_id") or "").strip()
        doc = _op_doc(op_id) if op_id else None
        if doc is not None:
            op_state = _relay_state(doc.get("state"))
            if op_state in {ACTIVE, ENDED}:
                return op_state
        if _snapshot_is_terminal(snap):
            return ENDED
        status = str(getattr(snap, "status", "") or "").strip().lower()
        return ACTIVE if status in ACTIVE_TASK_STATUSES else UNKNOWN

    def _snap_ids(snap: Any) -> tuple[str, str]:
        card = _relay_card(snap) if snap is not None else {}
        op_id = str(card.get("operation_id") or "").strip()
        job_id = _card_job_id(card)
        if op_id and not job_id:
            doc = _op_doc(op_id)
            job_id = _operation_job_id(doc) if doc is not None else ""
        return op_id, job_id

    if app is not None:
        for sid in branch_list:
            parts = _session_parts(app, sid)
            if not parts:
                continue
            calls_by_id: dict[str, dict[str, Any]] = {}
            results_by_id: dict[str, dict[str, Any]] = {}
            for fallback_ts, part in parts:
                ptype = str(_part_get(part, "type") or "")
                cid = _part_call_id(part)
                meta = _part_get(part, "metadata")
                meta_dict = meta if isinstance(meta, Mapping) else {}
                if ptype == "tool_call" and cid:
                    calls_by_id[cid] = {
                        "sid": sid,
                        "cid": cid,
                        "tool_name": str(
                            _part_get(part, "tool_name") or _part_get(part, "name") or ""
                        ),
                        "args": _part_get(part, "input") or _part_get(part, "args") or {},
                        "started_at": str(meta_dict.get("started_at") or fallback_ts or ""),
                    }
                elif ptype == "tool_result" and cid:
                    call_info = calls_by_id.get(cid, {})
                    t_name = str(
                        call_info.get("tool_name")
                        or _part_get(part, "tool_name")
                        or _part_get(part, "name")
                        or ""
                    )
                    t_args = call_info.get("args") or {}
                    call_ref = f"call:{sid}/{cid}"
                    need_payload = (
                        call_ref in explicit_calls
                        or _is_execution_call(t_name, t_args)
                        or _is_relay_status_call(t_name)
                        or not _is_non_experiment_call(t_name, t_args)
                    )
                    payload = _extract_part_payload(part) if need_payload else None
                    results_by_id[cid] = {
                        "completed_at": str(meta_dict.get("completed_at") or fallback_ts or ""),
                        "payload": payload,
                    }
                    if isinstance(payload, Mapping):
                        op_id = str(payload.get("operation_id") or "").strip()
                        op_state = str(payload.get("state") or "").strip().lower()
                        job_id = str(
                            payload.get("job_id")
                            or (
                                payload.get("result", {}).get("job_id")
                                if isinstance(payload.get("result"), Mapping)
                                else ""
                            )
                            or ""
                        ).strip()
                        kind = str(payload.get("kind") or "").strip().lower()
                        tool_base = _base_tool_name(t_name)
                        if op_id and (
                            kind == "run"
                            or tool_base in {"run", "relay_run"}
                            or tool_base.endswith("_run")
                            or op_id in relay_ops
                        ):
                            entry_op = relay_ops.setdefault(
                                op_id,
                                {
                                    "branch": sid,
                                    "started_at": str(call_info.get("started_at") or fallback_ts),
                                    "state": "",
                                    "job_id": "",
                                },
                            )
                            if op_state:
                                entry_op["state"] = op_state
                            if job_id:
                                entry_op["job_id"] = job_id
                        if job_id and op_state:
                            relay_jobs[job_id] = op_state
                        jobs_list = payload.get("jobs")
                        if isinstance(jobs_list, list):
                            for jrow in jobs_list:
                                if isinstance(jrow, Mapping):
                                    jid = str(jrow.get("job_id") or "").strip()
                                    jstate = str(jrow.get("state") or "").strip().lower()
                                    if jid and jstate:
                                        relay_jobs[jid] = jstate

            live_turn = _turn_is_live(app, sid)
            for cid, cinfo in calls_by_id.items():
                rinfo = results_by_id.get(cid)
                raw_calls.append({**cinfo, "result": rinfo, "live_turn": live_turn})

    # A tool result's state is the moment it returned; the relay operation store is the
    # job's current state, the same record the job card reads.
    for op_id, op_info in relay_ops.items():
        doc = _op_doc(op_id)
        if doc is None:
            continue
        doc_state = str(doc.get("state") or "").strip().lower()
        if doc_state:
            op_info["state"] = doc_state
        doc_job = _operation_job_id(doc)
        if doc_job:
            op_info["job_id"] = doc_job
            if doc_state:
                relay_jobs[doc_job] = doc_state

    facts: list[_RunFact] = []
    by_call: dict[str, _RunFact] = {}
    by_handle: dict[str, _RunFact] = {}
    by_op: dict[str, _RunFact] = {}
    by_job: dict[str, _RunFact] = {}
    op_handles: dict[str, set[str]] = {}
    resolved_calls: list[tuple[dict[str, Any], str, str, str, bool]] = []

    for cinfo in raw_calls:
        sid = cinfo["sid"]
        cid = cinfo["cid"]
        tool_name = cinfo["tool_name"]
        args = cinfo["args"]
        rinfo = cinfo["result"]

        snap_call = snap_by_call.get((sid, cid))
        snap_handle = str(getattr(snap_call, "handle", "") or "").strip()
        payload_map: Mapping[str, Any] = {}
        if isinstance(rinfo, Mapping) and isinstance(rinfo.get("payload"), Mapping):
            payload_map = rinfo["payload"]
        handle = str(
            snap_handle or payload_map.get("handle") or payload_map.get("task_id") or ""
        ).strip()
        handle_snap = snap_call if snap_handle else _lookup_snapshot(handle)
        card_op, card_job = _snap_ids(handle_snap)
        op_id = str(payload_map.get("operation_id") or card_op or "").strip()
        job_id = str(
            payload_map.get("job_id")
            or card_job
            or (relay_ops.get(op_id, {}).get("job_id") if op_id else "")
            or ""
        ).strip()
        if op_id and handle:
            op_handles.setdefault(op_id, set()).add(handle)
        is_exec = _is_execution_call(tool_name, args)
        resolved_calls.append((cinfo, handle, op_id, job_id, is_exec))

    exec_ops = {
        op_id for _, handle, op_id, _, is_exec in resolved_calls if op_id and (is_exec or handle)
    }

    def _op_state(op_id: str, job_id: str) -> str:
        """The run state of a relay operation; its operation document outranks everything."""
        op_info = relay_ops.get(op_id, {})
        doc = _op_doc(op_id)
        if doc is not None:
            doc_state = _relay_state(doc.get("state"))
            if doc_state in {ACTIVE, ENDED}:
                return doc_state
        handle_states = {_task_state(_lookup_snapshot(h)) for h in op_handles.get(op_id, ())}
        op_state = _relay_state(op_info.get("state", ""))
        job_state = _relay_state(relay_jobs.get(job_id, "")) if job_id else ""
        if ENDED in {op_state, job_state}:
            return ENDED
        if ACTIVE in {op_state, job_state}:
            # A task that settled at submission says nothing about the job it submitted.
            return UNKNOWN if ENDED in handle_states and ACTIVE not in handle_states else ACTIVE
        for state in (ACTIVE, ENDED, UNKNOWN):
            if state in handle_states:
                return state
        return UNKNOWN if UNKNOWN in {op_state, job_state} else ""

    def _unresolved_state(payload: Mapping[str, Any]) -> str:
        # Work the tool reported accepted or running whose task cannot be read is not
        # known to have ended.
        return UNKNOWN if _payload_reports_active(payload) else ENDED

    for cinfo, handle, op_id, job_id, is_exec in resolved_calls:
        sid = cinfo["sid"]
        cid = cinfo["cid"]
        tool_name = cinfo["tool_name"]
        args = cinfo["args"]
        started_at = cinfo["started_at"]
        rinfo = cinfo["result"]
        call_ref = f"call:{sid}/{cid}"

        if not is_exec:
            if (
                _is_non_experiment_call(tool_name, args)
                and handle not in explicit_handles
                and op_id not in explicit_ops
                and call_ref not in explicit_calls
            ):
                continue
            if not handle and (not (op_id and op_id in relay_ops) or op_id in exec_ops):
                continue

        # Delegated subagent whose child session owns its own experiments does not count
        # as a direct execution run of the parent session's experiment.
        if _base_tool_name(tool_name) in _SPAWN_TOOLS and handle:
            snap = snap_by_handle.get(handle) or (
                history.task_snapshot(handle)
                if history is not None and hasattr(history, "task_snapshot")
                else None
            )
            child_sid = str(getattr(snap, "child_session_id", "") or "")
            if not child_sid and snap is not None:
                snap_owner = getattr(snap, "owner", None)
                cand_sid = str(getattr(snap_owner, "session_id", "") or "")
                if cand_sid and cand_sid != sid:
                    child_sid = cand_sid
            if child_sid and child_sid in experiment_branches:
                continue

        if rinfo is None:
            state = _task_state(_lookup_snapshot(handle)) if handle else ""
            if state in {"", UNKNOWN} and cinfo["live_turn"]:
                state = ACTIVE
            elif not state:
                continue
        else:
            payload_now: Mapping[str, Any] = (
                rinfo["payload"] if isinstance(rinfo.get("payload"), Mapping) else {}
            )
            state = _task_state(_lookup_snapshot(handle)) if handle else ""
            if op_id:
                # The relay operation is the job's own record; it outranks the call's task,
                # which may settle at submission while the job is still queued or running.
                op_now = _op_state(op_id, job_id)
                if op_now:
                    state = op_now
            if not state:
                state = _unresolved_state(payload_now)

        fact = _RunFact(
            key=call_ref,
            branch=sid,
            started_at=started_at,
            call_ref=call_ref,
            handle=handle,
            operation_id=op_id,
            job_id=job_id,
            **_fact_flags(state),
        )
        facts.append(fact)
        by_call[call_ref] = fact
        if handle:
            by_handle[handle] = fact
        if op_id:
            by_op[op_id] = fact
        if job_id:
            by_job[job_id] = fact

    for handle, snap in snap_by_handle.items():
        if handle in by_handle or not _is_execution_snapshot(snap):
            continue
        kind = str(getattr(snap, "kind", "") or "").strip().lower()
        owner = getattr(snap, "owner", None)
        owner_sid = str(getattr(owner, "session_id", "") or getattr(snap, "session_id", "") or "")
        inv_id = str(getattr(snap, "invocation_id", "") or "")
        if kind == "subagent":
            child_sid = str(getattr(snap, "child_session_id", "") or owner_sid or "")
            if child_sid and child_sid in experiment_branches:
                continue
            parent_handle = str(getattr(owner, "parent_handle", "") or "")
            parent_snap = snap_by_handle.get(parent_handle) if parent_handle else None
            parent_owner = getattr(parent_snap, "owner", None) if parent_snap is not None else None
            branch_sid = str(getattr(parent_owner, "session_id", "") or "")
            if not branch_sid or branch_sid not in branch_set:
                continue
        else:
            branch_sid = owner_sid
            if not branch_sid or branch_sid not in branch_set:
                continue

        call_ref = f"call:{branch_sid}/{inv_id}" if inv_id else ""
        existing = by_call.get(call_ref) if call_ref else None
        if existing is not None and existing.active:
            continue

        snap_tool = str(getattr(snap, "tool", None) or getattr(snap, "tool_name", None) or "")
        if kind == "shell" or kind == "shell_bg":
            cmd_text = str(
                getattr(snap, "command", None) or getattr(snap, "description", None) or ""
            )
            if (
                cmd_text
                and _is_readonly_shell({"command": cmd_text})
                and handle not in explicit_handles
                and call_ref not in explicit_calls
            ):
                continue
        elif kind in {"mcp", "mcp_bg"}:
            if (
                snap_tool
                and _is_non_experiment_call(snap_tool, {})
                and handle not in explicit_handles
                and call_ref not in explicit_calls
            ):
                continue
        elif kind not in {"code", "code_bg", "subagent"}:
            if (
                not _is_execution_call(snap_tool, {})
                and handle not in explicit_handles
                and call_ref not in explicit_calls
            ):
                continue

        state = _task_state(snap)
        if not state:
            continue
        snap_op, snap_job = _snap_ids(snap)
        if snap_op and snap_op in by_op:
            continue
        if snap_op:
            op_now = _op_state(snap_op, snap_job)
            if op_now:
                state = op_now
        if existing is not None:
            # The call is already a run; this task only matters if it shows that run is live.
            if state != ACTIVE:
                continue
            facts.remove(existing)
        fact = _RunFact(
            key=f"task:{handle}",
            branch=branch_sid,
            started_at=str(getattr(snap, "created_at", "") or ""),
            call_ref=call_ref,
            handle=handle,
            operation_id=snap_op,
            job_id=snap_job,
            **_fact_flags(state),
        )
        facts.append(fact)
        by_handle[handle] = fact
        if existing is not None:
            for index in (by_handle, by_op, by_job):
                for key in [k for k, v in index.items() if v is existing]:
                    index[key] = fact
        if call_ref:
            by_call[call_ref] = fact
        if snap_op:
            by_op[snap_op] = fact
        if snap_job:
            by_job.setdefault(snap_job, fact)

    for op_id, op_info in relay_ops.items():
        if op_id in by_op:
            continue
        job_id = str(op_info.get("job_id") or "").strip()
        state = _op_state(op_id, job_id)
        if not state:
            continue
        branch_sid = str(op_info.get("branch") or (branch_list[0] if branch_list else ""))
        fact = _RunFact(
            key=f"op:{op_id}",
            branch=branch_sid,
            started_at=str(op_info.get("started_at") or ""),
            operation_id=op_id,
            job_id=job_id,
            **_fact_flags(state),
        )
        facts.append(fact)
        by_op[op_id] = fact
        if job_id:
            by_job.setdefault(job_id, fact)

    return facts, by_call, by_handle, by_op, by_job


def _verdict_recorded(
    exp: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
    linked_obs: Sequence[Mapping[str, Any]],
    cited_in_reframe: set[str],
    obs_with_evidence: set[str],
    later_exp_on_hyp: set[str],
) -> bool:
    exp_id = str(exp["id"])
    hyp_ids = [hid for hid in _link_targets(exp, "hypothesis") if hid in by_id]
    if hyp_ids and all(
        str(by_id[hid].get("status") or "") in VERDICT_HYPOTHESIS_STATUSES for hid in hyp_ids
    ):
        return True
    if exp_id in cited_in_reframe or any(str(obs["id"]) in cited_in_reframe for obs in linked_obs):
        return True
    if linked_obs and exp_id in later_exp_on_hyp:
        return True
    return False


def apply_experiment_statuses(
    entries: list[dict[str, Any]], *, app: Any = None
) -> list[dict[str, Any]]:
    """Return ``entries`` with each experiment's status derived from run and verdict facts."""
    experiments = [e for e in entries if e.get("type") == "experiment" and e.get("id")]
    if not experiments:
        return entries

    by_id: dict[str, dict[str, Any]] = {
        str(entry["id"]): entry for entry in entries if entry.get("id")
    }
    obs_by_exp: dict[str, list[dict[str, Any]]] = {str(e["id"]): [] for e in experiments}
    obs_with_evidence: set[str] = set()
    cited_in_reframe: set[str] = set()
    reframe_stamp_by_target: dict[str, str] = {}
    claimed_calls: dict[str, str] = {}
    set_aside_calls: set[str] = set()
    claimed_handles: dict[str, str] = {}
    claimed_ops: dict[str, str] = {}
    claimed_jobs: dict[str, str] = {}

    for entry in entries:
        etype = entry.get("type")
        if str(entry.get("status") or "") in SET_ASIDE:
            if etype == "observation":
                obs_branch = str(entry.get("branch") or "")
                fields = entry.get("fields") or {}
                for raw_ref in fields.get("from_calls") or ():
                    sid_ref, cid_ref = parse_reference(str(raw_ref or ""), obs_branch)
                    if sid_ref and cid_ref:
                        set_aside_calls.add(f"call:{sid_ref}/{cid_ref}")
                for lin in fields.get("lineage") or ():
                    if isinstance(lin, Mapping):
                        sid_ref, cid_ref = parse_reference(
                            str(lin.get("call") or lin.get("reference") or ""),
                            obs_branch,
                        )
                        if sid_ref and cid_ref:
                            set_aside_calls.add(f"call:{sid_ref}/{cid_ref}")
            continue
        if etype == "observation":
            obs_branch = str(entry.get("branch") or "")
            for exp_id in _link_targets(entry, "experiment"):
                if exp_id in obs_by_exp:
                    obs_by_exp[exp_id].append(entry)
                    fields = entry.get("fields") or {}
                    for raw_ref in fields.get("from_calls") or ():
                        sid_ref, cid_ref = parse_reference(str(raw_ref or ""), obs_branch)
                        if sid_ref and cid_ref:
                            claimed_calls[f"call:{sid_ref}/{cid_ref}"] = exp_id
                    for lin in fields.get("lineage") or ():
                        if isinstance(lin, Mapping):
                            sid_ref, cid_ref = parse_reference(
                                str(lin.get("call") or ""), obs_branch
                            )
                            if sid_ref and cid_ref:
                                claimed_calls[f"call:{sid_ref}/{cid_ref}"] = exp_id
        elif etype == "evidence":
            for obs_id in _link_targets(entry, "observation"):
                obs_with_evidence.add(obs_id)
        elif etype == "reframe":
            rf_stamp = str(entry.get("updated_at") or entry.get("created_at") or "")
            for target_id in _link_targets(entry, "triggered_by"):
                cited_in_reframe.add(target_id)
                if rf_stamp and rf_stamp > reframe_stamp_by_target.get(target_id, ""):
                    reframe_stamp_by_target[target_id] = rf_stamp

    for exp in experiments:
        exp_id = str(exp["id"])
        fields = exp.get("fields") or {}
        for hkey in ("handle", "task", "task_id"):
            hval = str(fields.get(hkey) or "").strip()
            if hval:
                claimed_handles[hval] = exp_id
        op_val = str(fields.get("operation_id") or "").strip()
        if op_val:
            claimed_ops[op_val] = exp_id
        job_val = str(fields.get("job_id") or fields.get("run_id") or "").strip()
        if job_val:
            claimed_jobs[job_val] = exp_id

    # Track hypotheses that opened a later non-abandoned experiment after an earlier one.
    exps_by_hyp: dict[str, list[dict[str, Any]]] = {}
    for exp in experiments:
        if str(exp.get("status") or "") in EXPLICIT_EXPERIMENT_STATUSES:
            continue
        for hid in _link_targets(exp, "hypothesis"):
            exps_by_hyp.setdefault(hid, []).append(exp)
    later_exp_on_hyp: set[str] = set()
    superseded_at_by_exp: dict[str, str] = {}
    for group in exps_by_hyp.values():
        if len(group) > 1:
            for idx, earlier in enumerate(group[:-1]):
                earlier_id = str(earlier["id"])
                later_exp_on_hyp.add(earlier_id)
                later_created = str(group[idx + 1].get("created_at") or "")
                if later_created:
                    prev = superseded_at_by_exp.get(earlier_id, "")
                    if not prev or later_created < prev:
                        superseded_at_by_exp[earlier_id] = later_created

    branches = [
        str(entry.get("branch") or entry.get("session") or "")
        for entry in entries
        if entry.get("branch") or entry.get("session")
    ]
    exp_branches = {str(exp.get("branch") or "") for exp in experiments if exp.get("branch")}
    all_runs, by_call, by_handle, by_op, by_job = _collect_study_runs(
        app,
        branches,
        exp_branches,
        claimed_calls=set(claimed_calls) | set_aside_calls,
        claimed_handles=set(claimed_handles),
        claimed_ops=set(claimed_ops),
    )

    exp_runs: dict[str, list[_RunFact]] = {str(e["id"]): [] for e in experiments}
    assigned_keys: set[str] = set()

    # 1. Explicitly linked runs (observation from_calls or explicit handle/job fields).
    for call_ref, exp_id in claimed_calls.items():
        fact = by_call.get(call_ref)
        if fact is not None and exp_id in exp_runs:
            exp_runs[exp_id].append(fact)
            assigned_keys.add(fact.key)
    for call_ref in set_aside_calls:
        if call_ref in claimed_calls:
            continue
        fact = by_call.get(call_ref)
        if fact is not None:
            assigned_keys.add(fact.key)
    for hval, exp_id in claimed_handles.items():
        fact = by_handle.get(hval)
        if fact is not None and exp_id in exp_runs and fact.key not in assigned_keys:
            exp_runs[exp_id].append(fact)
            assigned_keys.add(fact.key)
    for op_val, exp_id in claimed_ops.items():
        fact = by_op.get(op_val)
        if fact is not None and exp_id in exp_runs and fact.key not in assigned_keys:
            exp_runs[exp_id].append(fact)
            assigned_keys.add(fact.key)
    for job_val, exp_id in claimed_jobs.items():
        fact = by_job.get(job_val)
        if fact is not None and exp_id in exp_runs and fact.key not in assigned_keys:
            exp_runs[exp_id].append(fact)
            assigned_keys.add(fact.key)

    # 2. Unclaimed execution runs on a branch belong to the latest active/open experiment
    #    on that branch created at or before the run started. Once an experiment's verdict
    #    is recorded, later runs on the same branch do not reopen it.
    def _verdict_timestamp(exp: Mapping[str, Any], linked_obs: Sequence[Mapping[str, Any]]) -> str:
        exp_id_local = str(exp["id"])
        stamps: list[str] = []
        hyp_ids = [hid for hid in _link_targets(exp, "hypothesis") if hid in by_id]
        if hyp_ids and all(
            str(by_id[hid].get("status") or "") in VERDICT_HYPOTHESIS_STATUSES for hid in hyp_ids
        ):
            stamps.extend(
                str(by_id[hid].get("updated_at") or by_id[hid].get("created_at") or "")
                for hid in hyp_ids
            )
        if exp_id_local in reframe_stamp_by_target:
            stamps.append(reframe_stamp_by_target[exp_id_local])
        for obs in linked_obs:
            obs_id_str = str(obs["id"])
            if obs_id_str in reframe_stamp_by_target:
                stamps.append(reframe_stamp_by_target[obs_id_str])
        if linked_obs and exp_id_local in superseded_at_by_exp:
            stamps.append(superseded_at_by_exp[exp_id_local])
        stamps = [s for s in stamps if s]
        return max(stamps) if stamps else ""

    exps_by_branch: dict[str, list[dict[str, Any]]] = {}
    verdict_done_ids: set[str] = set()
    verdict_at_by_exp: dict[str, str] = {}
    for exp in experiments:
        if str(exp.get("status") or "") in EXPLICIT_EXPERIMENT_STATUSES:
            continue
        exp_id_str = str(exp["id"])
        linked_obs_exp = obs_by_exp.get(exp_id_str) or []
        if _verdict_recorded(
            exp,
            by_id,
            linked_obs_exp,
            cited_in_reframe,
            obs_with_evidence,
            later_exp_on_hyp,
        ):
            verdict_done_ids.add(exp_id_str)
            verdict_at_by_exp[exp_id_str] = _verdict_timestamp(exp, linked_obs_exp)
        branch = str(exp.get("branch") or "")
        if branch:
            exps_by_branch.setdefault(branch, []).append(exp)

    for fact in all_runs:
        if fact.key in assigned_keys:
            continue
        candidates = exps_by_branch.get(fact.branch) or []
        if not candidates:
            continue
        chosen: dict[str, Any] | None = None
        # A run not known to have ended is treated like a live one.
        live = fact.active or fact.unknown
        if fact.started_at:
            eligible = []
            for exp in candidates:
                eid_cand = str(exp.get("id") or "")
                if not live and str(exp.get("created_at") or "") > fact.started_at:
                    continue
                if eid_cand in verdict_done_ids:
                    v_at = verdict_at_by_exp.get(eid_cand, "")
                    if live or (v_at and fact.started_at > v_at):
                        continue
                eligible.append(exp)
            if eligible:
                chosen = eligible[-1]
        elif len(candidates) == 1:
            eid_only = str(candidates[0].get("id") or "")
            if not (eid_only in verdict_done_ids and live):
                chosen = candidates[0]
        if chosen is not None:
            exp_runs[str(chosen["id"])].append(fact)
            assigned_keys.add(fact.key)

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
        linked_obs = obs_by_exp.get(exp_id) or []
        runs = exp_runs.get(exp_id) or []

        # One set of run facts decides the status the card, the Method panel and the API
        # all show: any live run keeps the experiment running, and a run whose state CLIO
        # cannot read keeps it unknown, so neither can read as ended.
        has_active_run = any(r.active for r in runs)
        has_unknown_run = any(r.unknown for r in runs)
        has_ended_run = bool(linked_obs) or any(r.ended for r in runs)

        if has_active_run:
            derived_status = "running"
        elif has_unknown_run:
            derived_status = "unknown"
        elif has_ended_run:
            if _verdict_recorded(
                entry,
                by_id,
                linked_obs,
                cited_in_reframe,
                obs_with_evidence,
                later_exp_on_hyp,
            ):
                derived_status = "done"
            else:
                derived_status = "awaiting_verdict"
        else:
            derived_status = "planned"

        if derived_status != current:
            entry = {**entry, "status": derived_status}
            by_id[exp_id] = entry
        out.append(entry)
    return out


__all__ = [
    "EXPLICIT_EXPERIMENT_STATUSES",
    "VERDICT_HYPOTHESIS_STATUSES",
    "apply_experiment_statuses",
]
