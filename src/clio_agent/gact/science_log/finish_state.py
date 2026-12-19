"""Whether a conversation's study is in a state its agent may end a turn on.

Four states are read from what the log, the task history and the transcript hold, never
from the agent's prose:

* **Concluded, with entries undecided.** The branch has a standing Conclusion while a
  question, a hypothesis or an experiment written before it still carries its first
  status. A reader of the Science log sees a finished study whose question is open. One
  ``set_status`` per entry settles it, so the turn is held until none is left.
* **Empirical science turn with no study opened.** A root ``science`` conversation on a
  science agent (or one that inspected ``list_studies`` / ``query_log``) made empirical
  calls in fewer than ``finish_check``'s 10-call window and ended with no study open in
  the log. Held once so short bench/analysis turns get the same factual reminder as longer
  turns; work that measures nothing ends cleanly on the next step.
* **Open study after empirical runs, with checks or conclusion unfinished.** Empirical
  calls ran in the conversation, no active plan already owns the turn-end reminder, and
  the branch's question still has no standing Conclusion (including any standing checks
  reported by :func:`clio_agent.gact.science_log.checks.open_checks`). Held once so the
  agent records check outcomes and the conclusion — or asks/ends when genuinely waiting
  on the person.
* **Work since the last entry.** After the branch's latest entry the conversation made
  empirical calls that run or change something, and none of them is in the log. Held
  once so the agent records them or ends the turn.

Turns in plan mode, stopped by the person, or waiting on an open question, pending
approval or running background task are never held.

:func:`stop_decision` is what the science-log plugin's ``stop`` hook returns. The hold
itself is the bounded Stop re-drive (:mod:`clio_agent.gact.hooks.stop_loop`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from clio_agent.gact.science_log.unsettled import said, unsettled

LOG_TOOLS = frozenset(
    {
        "log_entry",
        "link",
        "set_status",
        "query_log",
        "list_studies",
        "export_measurements",
        "write_study_report",
    }
)
#: Tools that display/inspect views, manage browser pages or A2UI surfaces, maintain plans
#: or todos, ask the person, or inspect/await already-launched tasks without running new
#: empirical study work. Excluded from ``work_after_last_entry`` so reopening a view,
#: taking a screenshot, or updating a dashboard/plan never coerces trivia into the log.
NON_EMPIRICAL_TOOLS = LOG_TOOLS | frozenset(
    {
        "browser_open",
        "browser_pages",
        "browser_close",
        "browser_navigate",
        "browser_snapshot",
        "browser_read",
        "browser_act",
        "browser_wait",
        "browser_screenshot",
        "browser_evaluate",
        "view_image",
        "create_a2ui_surface",
        "update_a2ui_components",
        "update_a2ui_data_model",
        "delete_a2ui_surface",
        "publish_dashboard_report",
        "designate_artifact",
        "plan_create",
        "plan_update",
        "plan_exit",
        "write_todos",
        "ask_user",
        "load_skill",
        "list_tasks",
        "observe_tasks",
        "wait_tasks",
        "get_task_result",
        "read_task_output",
        "cancel_tasks",
        "observe_agent_tasks",
        "wait_agent_tasks",
        "send_agent_message",
        "pause_agent",
        "resume_agent",
        "restart_agent",
        "web_fetch",
        "web_search",
        "literature_search",
        "literature_lookup",
    }
)
CODE_TOOLS = frozenset({"run_python", "run_code"})
STANDING = frozenset({"recorded"})
NAMED_TOOLS = 8


def undecided_after_conclusion(entries: list[dict[str, Any]], branch: str) -> list[dict[str, str]]:
    """The branch's entries that a standing Conclusion left undecided.

    Only entries written before the branch's latest standing Conclusion count: an
    experiment started after it is new work, and one that waits on the person's review
    is rightly still ``running`` when the turn ends.
    """
    concluded = [
        str(entry.get("created_at") or "")
        for entry in entries
        if entry.get("type") == "conclusion"
        and entry.get("branch") == branch
        and entry.get("status") in STANDING
    ]
    if not concluded:
        return []
    latest = max(concluded)
    earlier = [entry for entry in entries if str(entry.get("created_at") or "") <= latest]
    return unsettled(earlier, branch=branch)


def _part(part: Any, key: str) -> Any:
    return part.get(key) if isinstance(part, Mapping) else getattr(part, key, None)


def calls_since(
    messages: Iterable[Any], since: str, counts: Callable[[str, Any], bool]
) -> Counter[str]:
    """Tool calls started after ``since`` (an ISO time) for which ``counts`` is true."""
    found: Counter[str] = Counter()
    for message in messages:
        fallback = str(_part(message, "created_at") or "")
        for part in _part(message, "parts") or ():
            if _part(part, "type") != "tool_call":
                continue
            started = str((_part(part, "metadata") or {}).get("started_at") or fallback)
            name = str(_part(part, "tool_name") or "")
            if name and started > since and counts(name, _part(part, "input")):
                found[name] += 1
    return found


def work_message(calls: Counter[str], since: str) -> str:
    """What the agent reads when work ran after the study's last entry."""
    named = ", ".join(
        f"{name} ×{count}" if count > 1 else name for name, count in calls.most_common(NAMED_TOOLS)
    )
    more = len(calls) - NAMED_TOOLS
    if more > 0:
        named += f" and {more} more"
    return (
        f"This conversation's study has no entry after {since[11:19]} UTC, and "
        f"{sum(calls.values())} calls that run or change something were made since: {named}. "
        "The Science log is what the person checks your answer against. Record what those "
        "calls ran and found (an experiment, its observations, the evidence), and supersede "
        "a conclusion they overturn; an assumption you worked from that the person could "
        "contest is a hypothesis. If none of them belongs to the study, end the turn."
    )


def _tool_read_only_lookup(app: Any) -> Callable[[str, Any], bool]:
    """Build a per-check read-only classifier spanning native, catalog, and workspace MCP tools."""
    from clio_agent.gact.permission_context import _external_mcp_permission_context  # noqa: PLC0415
    from clio_agent.gact.routes.catalog_runtime_tools import runtime_tool_value  # noqa: PLC0415
    from clio_agent.gact.runtime.app_state import per_app_dict  # noqa: PLC0415
    from clio_agent.gact.runtime.grant_resolver import is_read_only  # noqa: PLC0415
    from clio_agent.gact.tool_settings_page import (  # noqa: PLC0415
        _mcp_definitions,
        _native_tool_facts,
    )
    from clio_agent.tools.catalog import normalize_mcp_annotations  # noqa: PLC0415

    native_facts = _native_tool_facts()
    app_facts = per_app_dict("tool_facts", app=app) if app is not None else {}
    mcp_annotations: dict[str, dict[str, Any] | None] = {}
    if app is not None:
        for key, definition in _mcp_definitions(app).items():
            resolved_name = str(runtime_tool_value(definition, "name") or key)
            norm = normalize_mcp_annotations(definition)
            mcp_annotations.setdefault(str(key), norm)
            if resolved_name:
                mcp_annotations.setdefault(resolved_name, norm)

    def _check(name: str, arguments: Any) -> bool:
        fact = app_facts.get(name) or native_facts.get(name)
        if isinstance(fact, Mapping) and bool(fact.get("read_only")):
            return True
        ext_ctx = (
            _external_mcp_permission_context(mcp_annotations[name])
            if name in mcp_annotations and mcp_annotations[name] is not None
            else None
        )
        return is_read_only(
            "tool",
            name,
            arguments if isinstance(arguments, Mapping) else None,
            ext_ctx,
        )

    return _check


def _counts(
    name: str,
    arguments: Any,
    *,
    read_only_fn: Callable[[str, Any], bool] | None = None,
) -> bool:
    if name in NON_EMPIRICAL_TOOLS:
        return False
    if read_only_fn is not None:
        return not read_only_fn(name, arguments)
    from clio_agent.gact.runtime.grant_resolver import is_read_only  # noqa: PLC0415

    return not is_read_only(
        "tool", name, arguments if isinstance(arguments, Mapping) else None, None
    )


def empirical_calls_since(messages: Iterable[Any], since: str, *, app: Any = None) -> Counter[str]:
    """Empirical tool calls started after ``since`` that run or mutate study work.

    Excludes failed calls, read-only calls (built-in catalog, native ``READ_ONLY_ATTR``,
    and workspace MCP ``readOnlyHint`` annotations), :data:`NON_EMPIRICAL_TOOLS` (views,
    dashboards, browser/screenshots, plans/todos, ``ask_user``, task waits), and
    ``run_python`` / ``run_code`` scripts whose nested ``parent_call_id`` calls are
    non-empty and consist solely of read-only or non-empirical calls.
    """
    read_only_fn = _tool_read_only_lookup(app)
    message_list = list(messages)
    failed_ids: set[str] = set()
    children_by_parent: dict[str, list[tuple[str, Any, str]]] = {}
    top_calls: list[tuple[str, Any, str]] = []

    for message in message_list:
        fallback = str(_part(message, "created_at") or "")
        for part in _part(message, "parts") or ():
            ptype = _part(part, "type")
            if ptype == "tool_result":
                cid = str(
                    _part(part, "call_id") or _part(part, "tool_call_id") or _part(part, "id") or ""
                )
                structured = _part(part, "structured_content")
                status = (
                    str(structured.get("status") or "") if isinstance(structured, Mapping) else ""
                )
                if bool(_part(part, "is_error")) or status in {"failed", "error", "cancelled"}:
                    if cid:
                        failed_ids.add(cid)
            elif ptype == "tool_call":
                meta = _part(part, "metadata") or {}
                started = str(
                    (meta.get("started_at") if isinstance(meta, Mapping) else "") or fallback
                )
                name = str(_part(part, "tool_name") or "")
                cid = str(_part(part, "call_id") or _part(part, "id") or "")
                parent_id = str(
                    (meta.get("parent_call_id") if isinstance(meta, Mapping) else "") or ""
                )
                inp = _part(part, "input")
                if parent_id:
                    children_by_parent.setdefault(parent_id, []).append((name, inp, cid))
                elif name and started > since:
                    top_calls.append((name, inp, cid))

    found: Counter[str] = Counter()
    for name, inp, cid in top_calls:
        if cid and cid in failed_ids:
            continue
        if not _counts(name, inp, read_only_fn=read_only_fn):
            continue
        if name in CODE_TOOLS and cid and cid in children_by_parent:
            children = children_by_parent[cid]
            if children and all(
                (child_id and child_id in failed_ids)
                or not _counts(child_name, child_inp, read_only_fn=read_only_fn)
                for child_name, child_inp, child_id in children
            ):
                continue
        found[name] += 1
    return found


def _pauses_turn(app: Any, session_id: str) -> bool:
    """True when the turn ended in plan mode, on a user stop, or waiting on a person/task."""
    from clio_agent.gact.session_input import stopped_by_person  # noqa: PLC0415

    sessions = getattr(app.state, "sessions", None)
    session = (
        sessions.get(session_id) if sessions is not None and hasattr(sessions, "get") else None
    )
    if session is not None and str(getattr(session, "mode", "") or "") == "plan":
        return True
    permissions = getattr(app.state, "permissions", None)
    if isinstance(permissions, Mapping) and any(
        isinstance(row, Mapping)
        and str(row.get("session_id") or "") == session_id
        and row.get("status") == "pending"
        for row in list(permissions.values())
    ):
        return True
    history = getattr(app.state, "task_history", None)
    if history is None:
        return False
    if hasattr(history, "latest_assignment") and stopped_by_person(
        history.latest_assignment(session_id)
    ):
        return True
    if hasattr(history, "tree_handles") and hasattr(history, "task_snapshot"):
        for handle in history.tree_handles(session_id, active_only=True):
            snap = history.task_snapshot(handle)
            if snap is not None and snap.terminal_at is None and snap.kind != "Session":
                return True
    return False


def _has_open_plan(app: Any, session_id: str) -> bool:
    """True when an active or approved plan already owns the turn-end study-check reminder."""
    from clio_agent.gact.session_plan import plan_state  # noqa: PLC0415

    sessions = getattr(app.state, "sessions", None)
    session = (
        sessions.get(session_id) if sessions is not None and hasattr(sessions, "get") else None
    )
    if session is None:
        return False
    return str(plan_state(session).get("status") or "") in {"approved", "active"}


def unconcluded_study_message(
    entries: list[dict[str, Any]],
    branch: str,
    *,
    calls_after: Counter[str] | None = None,
    since: str = "",
) -> str:
    """What the agent reads when empirical runs happened on an unconcluded open study."""
    from clio_agent.gact.science_log.checks import (  # noqa: PLC0415
        open_checks,
        open_checks_text,
    )

    has_conclusion = any(
        entry.get("type") == "conclusion"
        and entry.get("branch") == branch
        and entry.get("status") in STANDING
        for entry in entries
    )
    if has_conclusion:
        return ""
    open_questions = [
        str(entry["id"])
        for entry in entries
        if entry.get("type") == "question"
        and entry.get("branch") == branch
        and entry.get("status") == "open"
    ]
    checks = open_checks(entries)
    if not open_questions and not checks:
        return ""
    parts: list[str] = []
    if calls_after and since:
        named = ", ".join(
            f"{name} ×{count}" if count > 1 else name
            for name, count in calls_after.most_common(NAMED_TOOLS)
        )
        parts.append(
            f"Since the study's last entry at {since[11:19]} UTC, "
            f"{sum(calls_after.values())} empirical call"
            f"{'s' if sum(calls_after.values()) != 1 else ''} ran ({named})."
        )
    q_label = f" ({', '.join(open_questions)})" if open_questions else ""
    if checks:
        parts.append(
            f"This study's question{q_label} has no recorded conclusion yet, and "
            f"{len(checks)} standing check{'s are' if len(checks) != 1 else ' is'} still open:\n"
            f"{open_checks_text(checks)}"
        )
    else:
        parts.append(f"This study's question{q_label} is still open with no recorded conclusion.")
    parts.append(
        "If the study has reached an answer, record each check's outcome on an observation "
        "(links={experiment, check}, fields={from_calls, outcome={call, field}, result}), "
        "write the conclusion, and settle the question, hypotheses and experiments with "
        "set_status. Where no run can meet an objective check, ask the person with ask_user "
        "or set_status(status='waived'); if already waiting on the person, end the turn."
    )
    return "\n".join(parts)


def _latest_user_at(messages: Iterable[Any]) -> str:
    user_times = [
        str(_part(message, "created_at") or "")
        for message in messages
        if _part(message, "role") == "user"
    ]
    return max(user_times) if user_times else ""


def _is_dedicated_science_turn(
    app: Any, session_id: str, session_messages: list[Any], since: str
) -> bool:
    sessions = getattr(app.state, "sessions", None)
    session = (
        sessions.get(session_id) if sessions is not None and hasattr(sessions, "get") else None
    )
    if session is not None:
        if str(getattr(session, "parent_session_id", "") or ""):
            return False
        if str(getattr(session, "conversation_mode", "science") or "science") != "science":
            return False
    agent = getattr(session, "agent", None) if session is not None else None
    agent_id = str(agent.get("id") or "") if isinstance(agent, Mapping) else ""
    meta = getattr(session, "metadata", None) if session is not None else None
    agent_ref = str(meta.get("agent_ref") or "") if isinstance(meta, Mapping) else ""
    general_refs = {"", "main", "standard", "clio/standard"}
    if agent_id not in general_refs or agent_ref not in general_refs:
        return True
    return bool(
        calls_since(
            session_messages,
            since,
            lambda name, _inp: name in {"list_studies", "query_log"},
        )
    )


def study_not_opened_message(calls: Counter[str]) -> str:
    """What the agent reads when empirical calls ran in a science turn with no open study."""
    named = ", ".join(
        f"{name} ×{count}" if count > 1 else name for name, count in calls.most_common(NAMED_TOOLS)
    )
    total = sum(calls.values())
    return (
        f"None of this turn's empirical calls ({total}: {named}) wrote to the science log, "
        "and no study is open in this conversation. If the work answers a question of the "
        "person's by running or measuring something, its record is the Science log as well "
        "as your answer: load `run-a-study`, open the study, record the question, hypotheses, "
        "experiments, checks, observations (citing the calls in `from_calls`, with `outcome` "
        "where checks apply), and conclusion, and settle statuses with `set_status`. Work "
        "that measures nothing needs no study; end the turn."
    )


def _opened_in_current_redrive(
    app: Any,
    session_id: str,
    session_messages: list[Any],
    effective: list[dict[str, Any]],
    study: str,
) -> bool:
    """True when ``study_not_opened`` just re-drove once and this re-drive created ``study``."""
    from clio_agent.gact.hooks.stop_loop import read_stop_loop_state  # noqa: PLC0415

    sessions = getattr(app.state, "sessions", None)
    session = (
        sessions.get(session_id) if sessions is not None and hasattr(sessions, "get") else None
    )
    if read_stop_loop_state(session).get("count", 0) != 1:
        return False
    curr_asst_started = max(
        (
            str(_part(m, "created_at") or "")
            for m in session_messages
            if _part(m, "role") == "assistant"
        ),
        default="",
    )
    root = next((entry for entry in effective if entry.get("id") == study), None)
    root_created = str((root or {}).get("created_at") or "")
    return bool(curr_asst_started and root_created and root_created >= curr_asst_started)


def stop_decision(session_id: str, *, held_before: bool = False) -> dict[str, str] | None:
    """A ``deny`` with its reason while the study is not in a state to end on; else None.

    ``held_before`` is the Stop envelope's ``stop_hook_active``: this stop follows a hold.
    """
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.science_log.store import science_log  # noqa: PLC0415

    app = context.active_app()
    if app is None or not session_id or _pauses_turn(app, session_id):
        return None
    messages = getattr(app.state, "messages", {})
    session_messages = list(messages.get(session_id, [])) if hasattr(messages, "get") else []
    log = science_log(app)
    study = log.study_of(session_id)
    if study is None:
        if held_before or _has_open_plan(app, session_id):
            return None
        turn_since = _latest_user_at(session_messages)
        if not _is_dedicated_science_turn(app, session_id, session_messages, turn_since):
            return None
        turn_calls = empirical_calls_since(session_messages, turn_since, app=app)
        if not turn_calls:
            return None
        return {
            "decision": "deny",
            "reason": study_not_opened_message(turn_calls),
            "state": "study_not_opened",
        }
    effective = log.effective(study)
    rows = undecided_after_conclusion(effective, session_id)
    if rows:
        return {"decision": "deny", "reason": said(rows), "state": "undecided_after_conclusion"}
    just_opened = held_before and _opened_in_current_redrive(
        app, session_id, session_messages, effective, study
    )
    if held_before and not just_opened:
        return None
    own = [entry for entry in log.session_entries(session_id) if entry.get("type") != "stop"]
    if not own:
        return None
    since = max(str(entry.get("created_at") or "") for entry in own)
    calls = empirical_calls_since(session_messages, since, app=app)
    if not _has_open_plan(app, session_id) and empirical_calls_since(session_messages, "", app=app):
        unconcluded = unconcluded_study_message(
            effective, session_id, calls_after=calls, since=since
        )
        if unconcluded:
            return {"decision": "deny", "reason": unconcluded, "state": "study_unconcluded"}
    if held_before or not calls:
        return None
    return {
        "decision": "deny",
        "reason": work_message(calls, since),
        "state": "work_after_last_entry",
    }


__all__ = [
    "NON_EMPIRICAL_TOOLS",
    "calls_since",
    "empirical_calls_since",
    "stop_decision",
    "study_not_opened_message",
    "unconcluded_study_message",
    "undecided_after_conclusion",
    "work_message",
]
