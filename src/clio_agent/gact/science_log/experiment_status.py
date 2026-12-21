"""Derive experiment status from run records and hypothesis verdicts.

An experiment's status comes from facts, never from a stored running/done flag:

* ``abandoned`` and ``superseded`` remain explicit acts recorded via ``set_status``.
* ``running`` holds only while one of the experiment's linked runs or jobs is
  actively executing in live task history, an active session turn, or a non-final
  remote job record.
* ``awaiting_verdict`` holds once its runs have ended and no linked run or job is
  active, with results waiting to be read until the agent records the verdict.
* ``done`` holds once its runs have ended, no linked run or job is active, and the
  verdict has been recorded (the tested hypothesis has status ``supported``,
  ``refuted`` or ``superseded``, a standing ``conclusion``/``reframe`` cites the
  experiment's results, or standing ``evidence`` has read its observations and a
  later experiment on the same hypothesis has taken over).
* ``planned`` holds when no run or job has started or ended yet.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.science_log.entries import SET_ASIDE
from clio_agent.gact.science_log.lineage import find_call, parse_reference

EXPLICIT_EXPERIMENT_STATUSES: frozenset[str] = frozenset({"abandoned", "superseded"})
VERDICT_HYPOTHESIS_STATUSES: frozenset[str] = frozenset({"supported", "refuted", "superseded"})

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


def _parse_json_dict(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                return None
            return parsed if isinstance(parsed, dict) else None
    return None


def _extract_part_payload(part: Any) -> dict[str, Any] | None:
    structured = _part_get(part, "structured_content")
    if isinstance(structured, Mapping):
        return dict(structured)
    meta = _part_get(part, "metadata")
    if isinstance(meta, Mapping):
        meta_res = meta.get("result")
        if isinstance(meta_res, Mapping):
            nested_sc = meta_res.get("structuredContent") or meta_res.get("structured_content")
            if isinstance(nested_sc, Mapping):
                return dict(nested_sc)
            return dict(meta_res)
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
    if messages_store is None:
        return ()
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


def _snapshot_state(history: Any, handle: str) -> tuple[bool, bool, str]:
    """Return ``(active, ended, created_at)`` for a ``TaskHistory`` handle."""
    if history is None or not handle or not hasattr(history, "task_snapshot"):
        return False, False, ""
    snap = history.task_snapshot(handle)
    if snap is None:
        return False, False, ""
    status = str(getattr(snap, "status", "") or "").strip().lower()
    terminal_at = getattr(snap, "terminal_at", None)
    created_at = str(getattr(snap, "created_at", "") or "")
    if terminal_at is not None or status in TERMINAL_TASK_STATUSES:
        return False, True, created_at
    if status in ACTIVE_TASK_STATUSES:
        return True, False, created_at
    return False, False, created_at


def _collect_study_runs(
    app: Any,
    branches: Iterable[str],
    experiment_branches: set[str],
    *,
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
    history = getattr(app.state, "task_history", None) if app is not None else None
    explicit_handles = claimed_handles or set()
    explicit_ops = claimed_ops or set()

    relay_ops: dict[str, dict[str, str]] = {}
    relay_jobs: dict[str, str] = {}
    raw_calls: list[dict[str, Any]] = []

    if app is not None:
        for sid in branch_list:
            parts = _session_parts(app, sid)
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
                    payload = _extract_part_payload(part)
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
                        call_info = calls_by_id.get(cid, {})
                        tool_base = _base_tool_name(str(call_info.get("tool_name") or ""))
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

        resolved = find_call(app, sid, cid) if app is not None else None
        running_handle = str((resolved or {}).get("running_handle") or "").strip()
        payload_map: Mapping[str, Any] = {}
        if isinstance(rinfo, Mapping) and isinstance(rinfo.get("payload"), Mapping):
            payload_map = rinfo["payload"]
        elif isinstance(resolved, Mapping) and isinstance(resolved.get("structured"), Mapping):
            payload_map = resolved["structured"]
        handle = str(
            running_handle or payload_map.get("handle") or payload_map.get("task_id") or ""
        ).strip()
        op_id = str(payload_map.get("operation_id") or "").strip()
        job_id = str(
            payload_map.get("job_id")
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

    def _op_active_ended(op_id: str, job_id: str) -> tuple[bool, bool]:
        saw_active_handle = False
        for h in op_handles.get(op_id, ()):
            h_active, h_ended, _ = _snapshot_state(history, h)
            if h_ended and not h_active:
                return False, True
            if h_active:
                saw_active_handle = True
        op_info = relay_ops.get(op_id, {})
        op_state = op_info.get("state", "")
        job_state = relay_jobs.get(job_id, "") if job_id else ""
        if op_state in TERMINAL_RELAY_STATES or job_state in TERMINAL_RELAY_STATES:
            return False, True
        if saw_active_handle or op_state in ACTIVE_RELAY_STATES or job_state in ACTIVE_RELAY_STATES:
            return True, False
        return False, False

    for cinfo, handle, op_id, job_id, is_exec in resolved_calls:
        sid = cinfo["sid"]
        cid = cinfo["cid"]
        tool_name = cinfo["tool_name"]
        started_at = cinfo["started_at"]
        rinfo = cinfo["result"]
        call_ref = f"call:{sid}/{cid}"

        if not is_exec:
            if (
                _is_non_experiment_call(tool_name, args)
                and handle not in explicit_handles
                and op_id not in explicit_ops
            ):
                continue
            if not handle and (not (op_id and op_id in relay_ops) or op_id in exec_ops):
                continue

        # Delegated subagent whose child session owns its own experiments does not count
        # as a direct execution run of the parent session's experiment.
        if _base_tool_name(tool_name) in _SPAWN_TOOLS and history is not None and handle:
            snap = history.task_snapshot(handle) if hasattr(history, "task_snapshot") else None
            child_sid = str(getattr(snap, "child_session_id", "") or "")
            if child_sid and child_sid in experiment_branches:
                continue

        if rinfo is None:
            if not cinfo["live_turn"]:
                continue
            active, ended = True, False
        elif handle:
            active, ended, _ = _snapshot_state(history, handle)
            if not active and not ended:
                active, ended = False, True
        elif op_id and op_id in relay_ops:
            active, ended = _op_active_ended(op_id, job_id)
            if not active and not ended:
                active, ended = False, True
        else:
            active, ended = False, True

        fact = _RunFact(
            key=call_ref,
            branch=sid,
            started_at=started_at,
            active=active,
            ended=ended,
            call_ref=call_ref,
            handle=handle,
            operation_id=op_id,
            job_id=job_id,
        )
        facts.append(fact)
        by_call[call_ref] = fact
        if handle:
            by_handle[handle] = fact
        if op_id:
            by_op[op_id] = fact
        if job_id:
            by_job[job_id] = fact

    if history is not None and (
        hasattr(history, "tree_handles") or hasattr(history, "session_handles")
    ):
        for sid in branch_list:
            handles_iter = (
                history.tree_handles(sid)
                if hasattr(history, "tree_handles")
                else history.session_handles(sid)
            )
            for handle in handles_iter or ():
                if handle in by_handle:
                    continue
                snap = history.task_snapshot(handle)
                if snap is None:
                    continue
                kind = str(getattr(snap, "kind", "") or "").strip().lower()
                if kind in {"session", "question", "approval", "elicitation"}:
                    continue
                if kind == "subagent":
                    child_sid = str(getattr(snap, "child_session_id", "") or "")
                    if not child_sid:
                        owner = getattr(snap, "owner", None)
                        child_sid = str(getattr(owner, "session_id", "") or "")
                        if child_sid == sid:
                            child_sid = ""
                    if child_sid and child_sid in experiment_branches:
                        continue
                elif kind == "mcp":
                    snap_tool = str(
                        getattr(snap, "tool", None) or getattr(snap, "tool_name", None) or ""
                    )
                    if (
                        snap_tool
                        and _is_non_experiment_call(snap_tool, {})
                        and handle not in explicit_handles
                    ):
                        continue
                elif kind not in {"code", "shell"}:
                    snap_tool = str(
                        getattr(snap, "tool", None) or getattr(snap, "tool_name", None) or ""
                    )
                    if not _is_execution_call(snap_tool, {}) and handle not in explicit_handles:
                        continue
                active, ended, created_at = _snapshot_state(history, handle)
                if not active and not ended:
                    continue
                fact = _RunFact(
                    key=f"task:{handle}",
                    branch=sid,
                    started_at=created_at,
                    active=active,
                    ended=ended,
                    handle=handle,
                )
                facts.append(fact)
                by_handle[handle] = fact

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
    claimed_calls: dict[str, str] = {}
    claimed_handles: dict[str, str] = {}
    claimed_ops: dict[str, str] = {}
    claimed_jobs: dict[str, str] = {}

    for entry in entries:
        if str(entry.get("status") or "") in SET_ASIDE:
            continue
        etype = entry.get("type")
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
            for target_id in _link_targets(entry, "triggered_by"):
                cited_in_reframe.add(target_id)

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
        for entry_other in entries:
            if str(entry_other.get("status") or "") in SET_ASIDE:
                continue
            if entry_other.get("type") == "reframe":
                t_ids = set(_link_targets(entry_other, "triggered_by"))
                if exp_id_local in t_ids or any(str(obs["id"]) in t_ids for obs in linked_obs):
                    stamps.append(
                        str(entry_other.get("updated_at") or entry_other.get("created_at") or "")
                    )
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
        if fact.started_at:
            eligible = []
            for exp in candidates:
                eid_cand = str(exp.get("id") or "")
                if not fact.active and str(exp.get("created_at") or "") > fact.started_at:
                    continue
                if eid_cand in verdict_done_ids:
                    v_at = verdict_at_by_exp.get(eid_cand, "")
                    if fact.active or (v_at and fact.started_at > v_at):
                        continue
                eligible.append(exp)
            if eligible:
                chosen = eligible[-1]
        elif len(candidates) == 1:
            eid_only = str(candidates[0].get("id") or "")
            if not (eid_only in verdict_done_ids and fact.active):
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

        has_active_run = any(r.active for r in runs)
        has_ended_run = bool(linked_obs) or any(r.ended for r in runs)

        if has_active_run:
            derived_status = "running"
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
