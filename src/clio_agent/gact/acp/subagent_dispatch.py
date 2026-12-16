"""Unified resolution and spawn dispatch for ``CodingEngine`` defined subagents.

A coding engine is a defined subagent kind (``CodingEngine("code", engine="fx")``).
Both ``spawn_agent_task`` and flow ``ctx.call`` route through ``Conversations.spawn``,
which consults this module so coding engines are one declared kind rather than a
separate side path.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from clio_agent.gact.acp.code_contract import CodeReport, CodeTask
from clio_agent.gact.acp.engines import resolve_engine
from clio_agent.gact.acp.types import AcpError, as_mapping

_ROUTING_ONLY = frozenset({"owner", "placement", "code_session_id", "session_id"})
_WORKFLOW_STEP_KEYS = frozenset({"task", "instructions", "inputs"})


def coding_engines(resolution: Any, *, allow_internal: bool = False) -> list[dict[str, Any]]:
    """Every ``coding_engine`` subagent declared on ``resolution``."""
    rows = getattr(resolution, "subagents", None) or ()
    return [
        dict(row)
        for row in rows
        if isinstance(row, Mapping)
        and row.get("kind") == "coding_engine"
        and (allow_internal or not row.get("internal"))
    ]


def coding_engine_available(engine_id: str) -> bool:
    """Whether ``engine_id``'s local binary is available to spawn."""
    try:
        return bool(resolve_engine(engine_id).available)
    except AcpError:
        return False


def find_coding_engine(
    resolution: Any,
    target: str,
    strategy: Mapping[str, Any] | None = None,
    *,
    allow_internal: bool = False,
) -> dict[str, Any] | None:
    """Return the declared ``coding_engine`` subagent matching ``target``, or ``None``.

    Matches a coding engine by its declared subagent id (e.g. ``"code"``), or by the
    ``"acp"`` alias (or ``strategy={"owner": "acp"}``) when the resolution declares a
    coding engine subagent. Returns ``None`` when the agent carries no coding engine.
    """
    declared = coding_engines(resolution, allow_internal=allow_internal)
    if not declared:
        return None
    name = str(target or "").strip()
    exact = next((row for row in declared if row.get("id") == name), None)
    if exact is not None:
        return exact
    acp_owner = isinstance(strategy, Mapping) and str(strategy.get("owner") or "") == "acp"
    if name == "acp" or acp_owner:
        preferred = next((row for row in declared if row.get("id") == "code"), None)
        return preferred or declared[0]
    return None


def resolve_subagent_target(resolution: Any, name: str) -> str | None:
    """Resolve ``name`` to a subagent id on ``resolution`` (exact id or ``acp`` alias)."""
    if resolution is None:
        return None
    if any(row["id"] == name for row in resolution.subagents):
        return name
    coding = find_coding_engine(resolution, name, allow_internal=True)
    return str(coding["id"]) if coding is not None else None


def session_coding_engine(
    app: Any,
    session_id: str,
    target: str,
    strategy: Mapping[str, Any] | None = None,
    *,
    allow_internal: bool = False,
) -> dict[str, Any] | None:
    """Resolve ``target`` against ``session_id``'s pinned resolution, if plugin service exists."""
    if getattr(getattr(app, "state", None), "plugin_service", None) is None or not session_id:
        return None
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_resolution,
    )

    try:
        resolution = session_resolution(app, session_id)
    except SessionAgentUnavailable:
        return None
    return find_coding_engine(resolution, target, strategy, allow_internal=allow_internal)


def _format_dependency_excerpt(name: str, value: Any) -> str:
    if isinstance(value, str):
        body = value.strip()
    else:
        body = json.dumps(value, indent=2, sort_keys=True, default=str)
    return f"From step {name}:\n{body}"


def build_code_task(
    task: Any,
    *,
    title: str = "",
    options: Mapping[str, Any] | None = None,
) -> tuple[CodeTask, str]:
    """Normalize any caller payload into ``(CodeTask, existing_code_session_id)``.

    Accepts a :class:`CodeTask`, a mapping of ``CodeTask`` fields, a workflow step's
    implicit dependency mapping (``task`` / ``instructions`` / ``inputs``), or plain text.
    """
    opts = {k: v for k, v in (options or {}).items() if v is not None}
    code_sid = str(opts.pop("code_session_id", "") or opts.pop("session_id", "") or "").strip()
    opts = {k: v for k, v in opts.items() if k not in _ROUTING_ONLY}

    if isinstance(task, CodeTask):
        data = task.model_dump()
        if title.strip() and not data.get("title"):
            data["title"] = title.strip()
        data.update(opts)
        return CodeTask.model_validate(data), code_sid

    if isinstance(task, Mapping):
        raw = dict(task)
        if not code_sid:
            code_sid = str(
                raw.pop("code_session_id", "") or raw.pop("session_id", "") or ""
            ).strip()
        raw = {k: v for k, v in raw.items() if k not in _ROUTING_ONLY}
        # A workflow step with ``after=[...]`` and no explicit input delivers its task,
        # instructions and upstream step outputs; fold those into CodeTask cleanly.
        if raw and set(raw) <= _WORKFLOW_STEP_KEYS and ("inputs" in raw or "instructions" in raw):
            parts = [str(raw.get("task") or "").strip(), str(raw.get("instructions") or "").strip()]
            objective = "\n\n".join(p for p in parts if p)
            inputs = as_mapping(raw.get("inputs"))
            excerpts = [_format_dependency_excerpt(str(k), v) for k, v in inputs.items()]
            merged_context = [*excerpts, *list(opts.pop("context", ()) or ())]
            payload: dict[str, Any] = {
                **opts,
                "task": objective,
                **({"context": merged_context} if merged_context else {}),
                **({"title": title.strip()} if title.strip() and not opts.get("title") else {}),
            }
            return CodeTask.model_validate(payload), code_sid
        if title.strip() and not raw.get("title"):
            raw["title"] = title.strip()
        raw.update(opts)
        return CodeTask.model_validate(raw), code_sid

    payload = {
        **opts,
        "task": str(task or ""),
        **({"title": title.strip()} if title.strip() and not opts.get("title") else {}),
    }
    return CodeTask.model_validate(payload), code_sid


def extract_code_report(value: Any) -> CodeReport | None:
    """Validate and return a :class:`CodeReport` from a settled task result, if present."""
    if isinstance(value, CodeReport):
        return value
    if not isinstance(value, Mapping):
        return None
    raw = value.get("code")
    if not isinstance(raw, Mapping) or not raw.get("session_id"):
        return None
    return CodeReport.model_validate(raw)


async def maybe_dispatch_coding_subagent(
    conversations: Any,
    caller: Any,
    assignment: Any,
    agent_id: str,
    invocation_id: str,
    *,
    code_task: Any = None,
    strategy: Mapping[str, Any] | None = None,
    parent_handle: str | None = None,
    session_metadata: Mapping[str, Any] | None = None,
    model: str = "",
    plugins: dict[str, list[str]] | None = None,
    execution_deadline: str | None = None,
) -> dict[str, Any] | None:
    """Dispatch through ``AcpTaskOwner`` when ``agent_id`` is a declared ``CodingEngine``.

    Returns ``None`` for ordinary conversation subagents so ``Conversations.spawn``
    continues along its normal path.
    """
    app = conversations.app
    coding = session_coding_engine(
        app,
        caller.session_id,
        agent_id,
        strategy,
        allow_internal=bool(parent_handle),
    )
    if coding is None:
        if code_task is not None:
            raise ValueError("code options apply only to a coding engine subagent")
        return None
    if plugins and (plugins.get("add") or plugins.get("remove")):
        raise ValueError(
            "a defined subagent's plugins are fixed by its plugin; give the plugins to a "
            "copy of yourself (agent omitted) or to an installed agent instead"
        )
    if strategy and any(
        k not in _ROUTING_ONLY and k not in CodeTask.model_fields for k in strategy
    ):
        return {
            "accepted": False,
            "reason": "invalid_strategy",
            "error": "strategy does not apply to a coding engine subagent",
        }
    acp_tasks = getattr(app.state, "acp_tasks", None)
    if acp_tasks is None:
        return {
            "accepted": False,
            "reason": "acp_unavailable",
            "error": "ACP task owner is not installed",
        }
    title = str((session_metadata or {}).get("subagent_name") or "").strip()
    options: dict[str, Any] = {}
    if isinstance(strategy, Mapping):
        options.update(strategy)
    if isinstance(code_task, Mapping) and not isinstance(code_task, CodeTask):
        if (
            isinstance(assignment, str)
            and assignment.strip()
            and not any(k in code_task for k in ("task", "prompt", "instructions", "inputs"))
        ):
            options.update(code_task)
            raw_task: Any = assignment
        else:
            raw_task = code_task
    elif isinstance(code_task, CodeTask):
        raw_task = code_task
    else:
        raw_task = code_task if code_task is not None else assignment
    try:
        validated, code_session_id = build_code_task(raw_task, title=title, options=options)
    except ValueError as exc:
        return {"accepted": False, "reason": "invalid_code_task", "error": str(exc)}
    if not validated.task.strip():
        raise ValueError("Subagent assignment cannot be empty")
    handle = (
        "task_" + hashlib.sha256((caller.session_id + "\0" + invocation_id).encode()).hexdigest()
    )

    def preflight() -> tuple[Any, str]:
        with conversations.history.serialized():
            existing = conversations.history.task_snapshot(handle)
            if existing is not None:
                return existing, ""
            parent = (
                conversations.history.task_snapshot(parent_handle)
                if parent_handle
                else conversations.history.latest_assignment(caller.session_id)
            )
            if (
                parent is None
                or parent.terminal_at is not None
                or parent.owner.session_id != caller.session_id
                or parent.owner.human_id != caller.human_id
            ):
                raise ValueError("Spawning requires an active owning assignment")
            conversations.require_admission(parent)
            return None, parent.handle

    existing, resolved_parent = await conversations.history.io.run(preflight)
    if existing is not None:
        return {
            "accepted": True,
            "handle": existing.handle,
            "task_id": existing.handle,
            "kind": "Subagent",
            "session_id": existing.owner.session_id,
            "owner": "acp",
            "engine_id": str(coding.get("engine") or ""),
            "status": existing.status,
        }
    return await acp_tasks.spawn(
        caller,
        validated.task,
        invocation_id,
        engine_id=str(coding.get("engine") or ""),
        model=str(model or "").strip(),
        name=validated.title,
        code_task=validated,
        code_session_id=code_session_id,
        handle=handle,
        parent_handle=resolved_parent,
        execution_deadline=execution_deadline,
        metadata=session_metadata,
    )


__all__ = [
    "build_code_task",
    "coding_engine_available",
    "coding_engines",
    "extract_code_report",
    "find_coding_engine",
    "maybe_dispatch_coding_subagent",
    "session_coding_engine",
]
