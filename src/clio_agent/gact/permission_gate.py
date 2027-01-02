"""Tool permission gating + cancellation for the GACT server (#714 decomposition).

This module is the single owner of the *enforcement* side of CLIO's tool-call
safety model: applying the declarative permission policies (SPEC §6.11.b)
consulted before the interactive gate, recording resolved permission audit rows,
and building the closures the tool-execution boundary calls
(``permission_gate`` / cancellation checker).

Whether a call needs approval is decided structurally, not by tool-name substrings, and
the layers' order lives in :mod:`clio_agent.gact.runtime.tool_permission_layers` (TD53).
A call's ``PreToolUse`` hooks run before all of it (:mod:`clio_agent.gact.call_hooks`), and
every check then judges the arguments they left.
A provably read-only call (:func:`is_read_only`) runs unless a rule or its default denies
or asks; every other call proceeds to the policy match and interactive prompt. There is no separate plan/architect lock step: plan/architect
enforcement is a set of built-in ``plan_acl`` policy rows (P1.1 #1063) that
:func:`~clio_agent.gact.runtime.grant_resolver.resolve` consults for every
``kind="tool"`` call whose session ``mode`` is plan-restricted — the same ONE
matcher that resolves every other policy row, dynamically prioritized above any
matching user row so it can never be outranked (adversarial-review fix, #1063).
A resulting deny is recorded with the same ``reason: "policy_deny"`` as any other
policy denial — there is no separate ``session_mode_readonly`` reason. Policy
matching delegates to the one :func:`~clio_agent.gact.runtime.grant_resolver.resolve`
matcher (#1032) — the former ``_is_destructive`` substring set and the bounded
``shell_bash`` parser are deleted (their read-only diagnostics are now covered by
:func:`is_read_only`).

It pairs with :mod:`clio_agent.gact.runtime.permission_policies`, which owns the
*data* layer (validation, on-disk load/flush, resolution-derived policies) and
exports :func:`_permission_path_from_args`, reused here for policy path matching.

Boundaries (preserving the no-cycle invariant): this module imports only stdlib,
FastAPI/Starlette wire types, the gact ``events``/``types`` wire models, and the
``runtime`` leaves it needs (``globals._resolve_tool_session`` for the
turn-driving session, ``permission_policies._permission_path_from_args``,
``grant_resolver.resolve``/``is_read_only``). It NEVER imports
:mod:`clio_agent.gact.app`. ``build_app`` and ``GactDeps`` import
:func:`_make_permission_gate`, :func:`_guard_direct_destructive_action`, etc.
from here so the ``app.state.make_permission_gate`` seam and the route/turn
dependents keep working.

Responsibilities:

* :func:`_policy_action_for_tool` -- match the active permission policies (a thin
  shim over :func:`~clio_agent.gact.runtime.grant_resolver.resolve`).
* :func:`_record_resolved_permission` -- emit a resolved permission audit row +
  ``permission.resolved`` event.
* :func:`_direct_permission_denied` / :func:`_guard_direct_destructive_action`
  -- policy/audit semantics for explicit direct (route-initiated) destructive
  actions.
* :func:`_make_permission_gate` -- build the executors' permission gate
  closure (the interactive blocking gate).
* :func:`_make_cancellation_checker` -- build the tool-executor cancellation
  checker for the active session.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from clio_agent.gact import (
    call_hooks,
    hook_question,
    mcp_app_view_grants,
    permission_timeout,
    plugin_place_question,
    unattended,
    workspace_limits_question,
)
from clio_agent.gact.call_ledger import answer_of
from clio_agent.gact.cancellation_check import (
    make_cancellation_checker as _make_cancellation_checker,  # noqa: F401 - compatibility export
)
from clio_agent.gact.code_mode import grants as script_grants
from clio_agent.gact.code_task_context import question_cancel_token
from clio_agent.gact.folder_access import bind_folder_gate
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.permission_comment import person_decision
from clio_agent.gact.permission_context import (
    _external_mcp_permission_context as _external_mcp_permission_context,
)
from clio_agent.gact.permission_context import (
    _invoke_permission_gate as _invoke_permission_gate,
)
from clio_agent.gact.permission_context import (
    _is_external_mcp_permission_context as _is_external_mcp_permission_context,
)
from clio_agent.gact.permission_context import (
    _normalize_mcp_tool_annotations as _normalize_mcp_tool_annotations,
)
from clio_agent.gact.permission_context import (
    external_agent_action_subject,
    is_external_agent_permission_context,
)
from clio_agent.gact.permission_delivery import (
    implicit_tool_allow,
    permission_summary,
    publish_permission_event,
    publish_waiting_call,
    sanitize_title,
)
from clio_agent.gact.permission_delivery import (
    record_resolved_permission as _record_resolved_permission,
)
from clio_agent.gact.permission_evidence import emit_permission_resolution, permission_identity
from clio_agent.gact.permission_outside_sandbox import (
    answer_fields,
    answered_or_outside,
    approved_already,
)
from clio_agent.gact.planning import active_playbook_allowed_tools
from clio_agent.gact.runtime import tool_permission_layers as layers
from clio_agent.gact.runtime.conversation_rules import rules_for
from clio_agent.gact.runtime.globals import _resolve_tool_session
from clio_agent.gact.runtime.grant_resolver import (
    EXTERNAL_MCP_CONTEXT_KIND,
    is_closed_world_write,
    is_read_only,
    resolve,
    resolve_detail,
)
from clio_agent.gact.runtime.grants import GRANTOR_REVIEWER, GRANTOR_USER
from clio_agent.gact.runtime.permission_actions import allows
from clio_agent.gact.runtime.permission_policies import (
    _append_permission_policy_from_resolution,
    _flush_permission_policies,
    _permission_path_from_args,
    append_surface_consent_policies,
    standing_scope,
)
from clio_agent.gact.runtime.retention import enforce_dict_bound
from clio_agent.gact.side_sessions import policy_deny_reason, policy_deny_source, policy_mode
from clio_agent.gact.spotter_permission import enforce_spotter_clearance as _spotter_clearance
from clio_agent.plugin_host._caller import CALLING_PAGE
from clio_agent.tools.argument_check import problem_with
from clio_agent.tools.catalog import action_subject
from clio_agent.tools.tool_observation import call_identity_claimed, peek_call_identity

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)
#: The gate ``context`` kind marking an external MCP tool call. Single-sourced in
#: :mod:`grant_resolver`; re-exported here under its historical private name for the
#: routes/builders/tests that bind ``permission_gate._EXTERNAL_MCP_PERMISSION_CONTEXT_KIND``.
_EXTERNAL_MCP_PERMISSION_CONTEXT_KIND = EXTERNAL_MCP_CONTEXT_KIND
#: #1034 typed approval-mode reasons stamped on the resolved / pending permission row so the
#: trace always shows WHY a non-read call was auto-approved or still prompted (never silent).
REASON_APPROVAL_BYPASS = "approval_mode_bypass"
REASON_APPROVAL_AUTO_EDITS = "approval_mode_auto_edits"
REASON_SPOTTER_WATCHER_CONTAINMENT = "approval_profile_spotter_watcher_containment"
#: ai-review still PROMPTS today (the reviewer agent is the split follow-up slice); the pending
#: row carries this typed reason so the ask is attributable to the reviewer-pending state.
REASON_AI_REVIEW_REVIEWER_PENDING = "ai_review_reviewer_pending"
#: The tools whose approval is a script's, which then covers the calls the script names.
_SCRIPT_TOOLS = frozenset({"run_python", "run_code"})


def default_decision(
    approval_mode: str,
    kind: str,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None = None,
) -> str:
    """Decide a non-read tool call at the gate's PROMPT boundary from the approval mode (#1034).

    Consulted ONLY after :func:`is_read_only` fast-allow, the plan/architect read-only lock, and
    the explicit-policy resolve have all declined to decide the call — so an explicit ``allow`` /
    ``deny`` policy always WINS over a mode default. Reads never reach here. The approval axis is
    orthogonal to ``session.mode`` and only ever relaxes toward auto-approve or falls through to
    the existing interactive prompt; it never manufactures a denial (that stays with the lock and
    explicit deny policies above). Returns:

    * ``allow`` — ``bypass`` (any non-read call), ``auto-edits`` for a bounded closed-world
      WRITE (:func:`is_closed_world_write`: the catalog ``write`` tag, or the same projection of
      the call ``context``'s MCP annotations for a tool joined after boot), or the server-owned
      ``spotter-watcher`` profile for CLIO's native ``raise_alert_card`` (containment itself
      is CLIO's SPOTTER clearance, not a tool call);
    * ``ask``   — ``ask`` (default), ``auto-edits`` for a non-write (e.g. ``shell_bash``, whose
      writes live behind the OS fence, not a catalog ``write`` tag), ``ai-review`` (the caller
      stamps the typed ``ai_review_reviewer_pending`` reason on the pending row), or
      ``spotter-watcher`` for every other tool.

    ``spotter-ai`` is bypass plus the SPOTTER watcher: it returns ``allow`` like ``bypass``.
    The human is not prompted; SPOTTER's clearance (``_spotter_clearance``, consulted before
    this default) is what can still stop a call it has contained.

    ``kind``/``args`` are accepted for a stable signature (a future kind may inspect them) but the
    current signals (mode, the catalog ``write`` tag, the call's annotations) do not consult them.
    """

    _ = (kind, args)
    if approval_mode == "spotter-watcher":
        return "allow" if name == "raise_alert_card" else "ask"
    if approval_mode in ("bypass", "spotter-ai"):
        return "allow"
    if approval_mode == "auto-edits":
        return "allow" if is_closed_world_write(name, context) else "ask"
    if approval_mode in ("ask", "ai-review"):
        # ask (default) and ai-review route to the existing interactive prompt.
        return "ask"
    # Unknown/future mode: never manufacture a denial (see docstring) — fall through to
    # the same interactive prompt as the default.
    return "ask"


def _policy_action_for_tool(
    app: "FastAPI",
    *,
    session_id: str,
    session: Any | None,
    tool_name: str,
    args: Mapping[str, Any],
    mode: str = "",
) -> str:
    """Return the winning permission policy action for a tool call.

    A thin shim over :func:`~clio_agent.gact.runtime.grant_resolver.resolve`
    (``kind="tool"``): it resolves the call's target path + workspace from the
    session and hands the active policy list to the one matcher. The
    ``/v1/policies`` endpoint is user-facing configuration, so storing policies
    without enforcing them is a silent safety bypass; matching stays small and
    predictable (scope, tool glob, optional path glob, then the raw action).
    Kept as a named shim because ``file_change_revert`` binds it.

    ``mode`` (P1.1 #1063) is the session's mode: passing it makes ``resolve``
    consult the built-in plan-mode ACL (deny every non-read tool in
    plan/architect; the sole ``<plans>/*.md`` write carve-out in plan), so the
    plan/architect read-only lock is now this ONE data-driven path — no longer a
    predicate copy-pasted here + in ``enrichment`` + ``proposal_effects``. The
    three former lock sites pass ``mode``; direct route actions
    (:func:`_guard_direct_destructive_action`) leave it empty, unchanged.
    """

    path = _permission_path_from_args(args)
    workspace_id = getattr(session, "workspace_id", "") if session is not None else ""
    return resolve(
        "tool",
        tool_name,
        policies=rules_for(app, session_id),
        session_id=session_id,
        workspace_id=workspace_id,
        path=path,
        mode=mode,
        playbook_allowed=active_playbook_allowed_tools(session),
    )


def _policy_detail_for_tool(
    app: "FastAPI",
    *,
    session_id: str,
    session: Any | None,
    tool_name: str,
    args: Mapping[str, Any],
    mode: str = "",
) -> tuple[str, str]:
    """Return ``(action, deny_message)`` for a tool call (P1.2 #1064).

    The detail-returning companion to :func:`_policy_action_for_tool`: it resolves the
    call through the SAME one matcher (:func:`~clio_agent.gact.runtime.grant_resolver.resolve_detail`)
    but also carries the plan-mode deny message. ``deny_message`` is non-empty ONLY when
    the winning deny is authored by the built-in plan_acl mode-lock, so the interactive
    gate can raise the mode-aware text (states the restriction, points at the plan file,
    says what IS allowed) while the ``policy_deny`` audit reason is unchanged.
    """

    path = _permission_path_from_args(args)
    workspace_id = getattr(session, "workspace_id", "") if session is not None else ""
    return resolve_detail(
        "tool",
        tool_name,
        policies=rules_for(app, session_id),
        session_id=session_id,
        workspace_id=workspace_id,
        path=path,
        mode=mode,
        playbook_allowed=active_playbook_allowed_tools(session),
    )


def resolve_permission(
    app: "FastAPI",
    pid: str,
    action: str,
    *,
    grantor: str = GRANTOR_USER,
    intercept: Mapping[str, Any] | None = None,
    comment: str = "",
    choices: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve a request (with the person's ``comment`` and, for hooks' questions, what they
    chose: :func:`clio_agent.gact.hook_question.settled`), serializing folder grants."""
    from clio_agent.gact.folder_access import FOLDER_RESOLUTION_LOCK

    with FOLDER_RESOLUTION_LOCK:
        return _resolve_permission(app, pid, action, grantor, intercept, comment, choices)


def _resolve_permission(
    app: "FastAPI",
    pid: str,
    action: str,
    grantor: str = GRANTOR_USER,
    intercept: Mapping[str, Any] | None = None,
    comment: str = "",
    choices: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve one pending permission row and wake any blocked bridge thread.

    Lifted verbatim from ``routes/permissions.py::respond_permission`` (#1044) so the
    HTTP route (``grantor=GRANTOR_USER`` — byte-identical to the prior inline body) and
    the in-process ai-review reviewer (``grantor=GRANTOR_REVIEWER``) share ONE
    resolution path. Flips the row to ``resolved``, derives + flushes any sticky policy
    (emitting a domain ``boundary.granted`` where applicable), pops+sets the request's
    ``threading.Event`` so a waiting tool-call thread unblocks, and emits
    ``permission.resolved`` on both the semantic highway and the bus.

    The ``grantor`` is stamped on the audit row and included in both
    ``permission.resolved`` payloads, and drives the semantic ``actor`` (was hardcoded
    ``role: "user"``), so every resolution is attributable to WHO decided it — never
    silent.

    Returns the resolved row, or ``None`` when ``pid`` is unknown or already resolved
    (idempotent — a double-resolve is a no-op, matching the route's prior behaviour).
    """

    from clio_agent.hooks.turn_approval import SOURCE, respond

    history = getattr(app.state, "task_history", None)
    task = history.task_snapshot(pid) if history is not None else None
    if task is not None and task.kind == "Question" and task.tool == SOURCE:
        return respond(app, task, action, grantor, comment)
    row = app.state.permissions.get(pid)
    if row is not None and row.get("kind") == "turn_defer":
        raise ValueError(
            "Legacy hook approval lacks its verified Core input binding; gate retained"
        )
    if row is None or row.get("status") != "pending":
        return None
    from clio_agent.gact.folder_access import FOLDER_ACCESS_KIND, apply_folder_permission
    from clio_agent.gact.plugin_questions import check_seen

    check_seen(row, (intercept or {}).get("input"))
    action, chosen = hook_question.settled(row, action, choices)
    row.update({"choices": chosen} if chosen else {})
    if row.get("kind") == FOLDER_ACCESS_KIND:
        apply_folder_permission(app, row, action, grantor)
    row["status"] = "resolved"
    row["action"] = action
    row["resolved_at"] = datetime.now(timezone.utc).isoformat()
    row["grantor"] = grantor
    row.update({"comment": comment.strip()} if comment.strip() else {})  # the person's words
    # P2.6: an APPROVED PreToolUse defer may carry the modify/synthesize the approval
    # decides — kept on the row BEFORE the event wake below so the parked call reads
    # it and the gate judges the call as the approver left it (gact/call_hooks.py).
    if intercept is not None and allows(action):
        if "result" in intercept:
            row["resolution_result"] = intercept.get("result")
        elif isinstance(intercept.get("input"), Mapping):
            row["resolution_input"] = dict(intercept["input"])
    policy = (
        None
        if row.get("kind") == FOLDER_ACCESS_KIND
        else _append_permission_policy_from_resolution(app, row=row, action=action)
    )
    if policy is not None:
        row["policy"] = policy
        if consented := append_surface_consent_policies(app, row=row, policy=policy):
            row["consent_policies"] = consented
        # iowarp/clio-agent#759: sticky grants must survive a server restart, so flush
        # the derived policy to disk.
        _flush_permission_policies(app)
        # B5 #979.5: a derived ``host_pattern`` policy (a deny-mode ``network_egress`` grant)
        # is an effective DOMAIN boundary — emit ``boundary.granted{kind: domain}`` with its
        # provenance. A generic tool-permission sticky policy is not a boundary and emits
        # nothing (handled inside the helper).
        from clio_agent.gact.runtime.grants import (  # noqa: PLC0415
            emit_boundary_for_derived_policy,
        )

        emit_boundary_for_derived_policy(app, row, policy)
    # iowarp/clio-agent#7: wake any tool-call thread waiting on this permission.
    # A parked PreToolUse defer (P2.6) waits on this SAME event, so approving/denying
    # it out-of-band wakes the parked call, which reads ``row["action"]`` and returns
    # allow (runs the tool / applies the approval's modify/synthesize) or a typed deny.
    evt = app.state.permission_events.pop(pid, None)
    if evt is not None:
        evt.set()
    emit_permission_resolution(app, row)
    owner_session_id = str(row.get("session_id") or "")
    publish_permission_event(
        app,
        "permission.resolved",
        owner_session_id=owner_session_id,
        payload={
            "permission_id": pid,
            "action": action,
            "session_id": owner_session_id,
            "grantor": grantor,
            **({"reason": row["reason"]} if row.get("reason") else {}),
            **(
                {"policy_refresh_source": row["policy_refresh_source"]}
                if row.get("policy_refresh_source")
                else {}
            ),
        },
    )
    if policy is not None:
        from clio_agent.gact.permission_policy_refresh import settle_pending_tool_grants

        settle_pending_tool_grants(app, row)
    return row


def _ask_person(
    app: "FastAPI",
    sid: str,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    subject: str,
    approval_mode: str,
    policy_action: str,
    cancelled: Any,
) -> GateDecision:
    """Publish a pending permission and wait for the answer (or the AI reviewer's).

    ``trust_question`` in ``context``: the caller asked what becomes of the question where
    nobody is there (:mod:`clio_agent.gact.unattended_trust`), and it waits for a person."""
    waits = bool(context and context.get("trust_question"))
    if not waits and (refused := unattended.refuse_ask(app, sid, name, args, approval_mode)):
        return refused  # nobody to ask in an unattended run: denied, typed
    from clio_agent.gact import mcp_server_confirm  # noqa: PLC0415

    if mcp_server_confirm.may_defer(app, sid, context, approval_mode, policy_action):
        return mcp_server_confirm.defer(app, sid, name, args, subject)  # one ask: its card
    running, holder = call_identity_claimed(), dict[str, Any]()
    decision = _ask_and_wait(
        app, sid, name, args, context, subject, approval_mode, policy_action, cancelled, holder
    )
    # A call that was already running while it waited reads as running again.
    if running and decision == "allow" and holder.get("row"):
        publish_waiting_call(app, holder["row"], resumed=True)
    return decision


def _ask_and_wait(
    app: "FastAPI",
    sid: str,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
    subject: str,
    approval_mode: str,
    policy_action: str,
    cancelled: Any,
    holder: dict[str, Any],
) -> GateDecision:
    if not sid:
        return GateDecision.deny(f"{name} needs an answer and no conversation can show it.")
    pid = f"perm_{uuid.uuid4().hex[:12]}"
    evt = threading.Event()
    # A peer already projects its own tool. Link the approval without publishing
    # a native waiting row that would replace the peer's name and arguments.
    invocation_id = (context or {}).get("permission_invocation_id")
    call_id = peek_call_identity() if invocation_id is None else ""
    row = {
        "id": pid,
        "session_id": sid,
        **permission_identity(app, sid),
        **({"invocation_id": invocation_id} if invocation_id else {}),
        "tool_call": {
            "tool_name": name,
            "input": dict(args),
            # A question about why a call may not run yet shows that call.
            **((context or {}).get("held_call") or {}),
            # The waiting call's own row identity (the tool entity's id).
            **({"call_id": call_id} if call_id else {}),
        },
        "summary": permission_summary(name, context, subject),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending",
    }
    if title := sanitize_title((context or {}).get("permission_title")):
        row["title"] = title
    if page := (context or {}).get("asked_by"):
        row["asked_by"] = dict(page)  # the plugin's page that caused the question
    elif used := CALLING_PAGE.get():
        row["asked_by"] = used.wire()  # the person used a plugin's page
    if _is_external_mcp_permission_context(context):
        row["kind"] = _EXTERNAL_MCP_PERMISSION_CONTEXT_KIND
        from clio_agent.gact import surface_consent  # noqa: PLC0415

        # A person acting on a server's surface answers once for all its view-only tools.
        if (consent := surface_consent.covering(name)) is not None:
            row["summary"] = consent.summary
            row["consent"] = consent.wire()
    row.update(answer_fields(context))  # its answers, and a run_code script's grant
    row.update(standing_scope(args, row.get("actions")))  # where a lasting allow reaches
    # #1044: the ai-review reviewer runs only when there is no explicit ``ask`` policy —
    # an explicit ``ask`` is a deliberate "always confirm THIS tool with a HUMAN" and beats
    # the mode (uniform with #1034: explicit policy > mode), so it must NOT be reviewer-
    # auto-decided. When the reviewer WILL run, stamp the typed reviewer-pending reason so
    # the ledger attributes the ask to the ai-review mode (never a silent default).
    if approval_mode == "ai-review" and policy_action != "ask":
        row["reason"] = REASON_AI_REVIEW_REVIEWER_PENDING
    elif layers.unconfined(app, sid, name):
        row["reason"] = layers.REASON_UNCONFINED
    # A responder may act as soon as the pending row is visible.
    app.state.permission_events[pid] = evt
    app.state.permissions[pid] = row
    enforce_dict_bound(app, app.state.permissions, "permissions", session_id=sid)
    publish_permission_event(
        app,
        "permission.requested",
        owner_session_id=sid,
        payload=row,
    )
    if call_id:
        holder["row"] = row
        publish_waiting_call(app, row)
    # #1044: one-shot AI reviewer (ai-review approval mode only). The pending row +
    # event are already on the ledger (auditable that a review happened, carrying the
    # typed reviewer-pending reason). Ask the in-process reviewer; on a confident
    # allow/deny, resolve the row now (grantor=reviewer, recorded + emitted) and
    # return. On escalate — OR any fail-safe (no LM / reviewer error / timeout) — stamp
    # the TYPED reason and FALL THROUGH to the existing human ``evt.wait`` below: a
    # human decides, never a silent auto-allow. The reviewer runs NO tools and spawns
    # nothing, so it cannot re-enter this (blocked) gate — no deadlock, no starvation.
    if approval_mode == "ai-review" and policy_action != "ask":
        from clio_agent.gact.runtime.ai_review import ai_review_verdict  # noqa: PLC0415

        verdict, reason = ai_review_verdict(app, sid, name, args, context, subject=subject)
        row["reason"] = reason
        if reason.startswith("ai_review_risk_"):
            row["risk_level"] = reason.removeprefix("ai_review_risk_")
        if verdict in {"allow", "deny"}:
            resolve_permission(app, pid, verdict, grantor=GRANTOR_REVIEWER)
            return GateDecision(verdict, answers=(answer_of(row),))
        # escalate/no-LM/error/timeout: the row stays pending with its typed escalation
        # reason and the call falls through to the human wait below (fail-safe).
    # Block the bridge thread until POST /v1/permissions/{pid}
    # sets the event (or we time out).
    if decision := permission_timeout.wait_for_permission(
        app, pid, row, evt, tool_name=name, cancelled=cancelled
    ):
        return decision
    script_grants.answered(row, name, args)
    answer = person_decision(row)  # carries the comment the person wrote, if any
    if answer == "allow" and row.get("grantor") == GRANTOR_USER:
        mcp_app_view_grants.person_allowed(name, row)  # held for reopening the view it opens
    return answer


def _layered_deny(
    app: "FastAPI",
    sid: str,
    name: str,
    args: Mapping[str, Any],
    subject: str,
    layered: layers.Layered,
    mode: str,
    plan_deny_message: str = "",
) -> GateDecision:
    """Record and return a deny from a person's rule or the tool's default permission."""
    by_rule = layered.source == "rule"
    _record_resolved_permission(
        app,
        session_id=sid,
        tool_name=name,
        args=args,
        status="auto_denied",
        action="deny",
        summary=f"{subject} {name!r} blocked by "
        + ("permission policy" if by_rule else "its default permission"),
        reason=policy_deny_reason(mode) if by_rule else layers.REASON_DEFAULT_DENY,
    )
    # P1.2 #1064: a plan_acl deny's message is mode-aware; ``decided_by`` is for the person.
    return GateDecision.deny(
        plan_deny_message, policy_deny_source(mode, plan_deny_message, by_rule)
    )


def _network_refusal(
    app: "FastAPI", sid: str, name: str, args: Mapping[str, Any]
) -> GateDecision | None:
    """The denial of a tool whose server is on a host this session may not reach."""
    from clio_agent.gact import run_network  # noqa: PLC0415

    message = run_network.refused_tool(app, sid, name, args) if sid else ""
    if not message:
        return None
    _record_resolved_permission(
        app,
        session_id=sid,
        tool_name=name,
        args=dict(args),
        status="auto_denied",
        action="deny",
        summary=f"{name!r} would reach a host this run may not",
        reason=run_network.EGRESS_NOT_ALLOWED,
    )
    return GateDecision.deny(message, "the network rules blocked it")


def _subject(name: str, args: Mapping[str, Any], context: Mapping[str, Any] | None) -> str:
    """The noun an audit row and a card use for this call."""
    if _is_external_mcp_permission_context(context):
        return "external MCP tool"
    if is_external_agent_permission_context(context):
        return external_agent_action_subject(context)
    return action_subject(name, args)


@dataclass(frozen=True)
class _Judged:
    """What the rules, the mode and the tool's default say about a call."""

    reads: bool
    layered: layers.Layered
    #: The session's mode, whose lock a rule's deny may be; reads are under no lock.
    mode: str = ""
    plan_deny_message: str = ""


def _judged(
    app: "FastAPI",
    sid: str,
    current: Any | None,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
) -> _Judged:
    """Read the layers for a call with exactly ``args`` (TD53: deny from any layer, then
    the person's rules, then the tool's default permission, then the approval mode)."""
    approval_mode = script_grants.approval_mode(current)
    default = layers.tool_default(app, sid, name)
    if is_read_only("tool", name, args, context):
        path = _permission_path_from_args(args)
        rule = layers.person_rule(app, current, sid, name, path)
        return _Judged(True, layers.decide(rule, default, approval_mode=approval_mode))
    # P1.1 #1063: the plan/architect/read-only-side lock is built-in plan_acl rows the ONE
    # resolver evaluates; ``mode`` makes ``resolve`` deny every non-read tool there.
    mode = policy_mode(current)
    rule, message = _policy_detail_for_tool(
        app, session_id=sid, session=current, tool_name=name, args=args, mode=mode
    )
    return _Judged(False, layers.decide(rule, default, approval_mode=approval_mode), mode, message)


def _make_permission_gate(app: "FastAPI") -> Callable[..., GateDecision]:
    """Build the permission gate the executors call.

    The gate runs the call's hooks, then judges the call they left: every check below reads
    those final arguments, and the :class:`GateDecision` carries them to the caller.
    Bind the session's workspace before resolving paths. Reads inside permitted
    folders are allowed without a question (#1032). External folder access
    requires a separate human grant. Other calls consult modes and policies, then
    publish a pending permission and await resolution. Missing sessions and expired
    requests fail closed.
    """

    def gate(
        name: str,
        args: Mapping[str, Any],
        context: Mapping[str, Any] | None = None,
        *,
        changeable: bool = True,
    ) -> GateDecision:
        mcp_app_view_grants.clear()
        # Prefer the session currently driving the turn. Recency is
        # only a fallback for truly out-of-band tool calls.
        sid, current = _resolve_tool_session(app)
        cancelled = question_cancel_token(app, sid)

        def standing_refusal(final: Mapping[str, Any]) -> GateDecision | None:
            found = _judged(app, sid, current, name, final, context)
            if found.layered.action != "deny":
                return None
            subject = _subject(name, final, context)
            return _layered_deny(
                app, sid, name, final, subject, found.layered, found.mode, found.plan_deny_message
            )

        hooked = call_hooks.hook_call(
            call_hooks.GatedCall(
                app=app,
                session_id=sid,
                session=current,
                name=name,
                context=context,
                approval_mode=script_grants.approval_mode(current),
                cancelled=cancelled,
                changeable=changeable,
                read_only=lambda final: is_read_only("tool", name, final, context),
                standing_refusal=standing_refusal,
                subject=lambda final: _subject(name, final, context),
                problem=lambda final: problem_with(
                    name, (context or {}).get("input_schema"), final
                ),
            ),
            args,
        )
        if isinstance(hooked, GateDecision):
            return hooked
        return hooked.settle(_judge(app, sid, current, name, context, hooked, cancelled))

    return bind_folder_gate(app, gate)


def _where_it_runs(
    app: "FastAPI",
    sid: str,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
) -> GateDecision | None:
    """The checks on where a call would run and what host it would reach."""
    from clio_agent.gact.connector_outside import ask_if_needed  # noqa: PLC0415

    ask_if_needed(app, name, args, context)  # where the server runs, asked once
    if refused := _network_refusal(app, sid, name, args):
        return refused  # a host this run may not reach, whatever else would allow the call
    # A person approved this very call, or must for outside_sandbox.
    return answered_or_outside(app, name, args, context)


def _judge(
    app: "FastAPI",
    sid: str,
    current: Any | None,
    name: str,
    context: Mapping[str, Any] | None,
    hooked: call_hooks.HookedCall,
    cancelled: Any,
) -> GateDecision:
    """CLIO's own checks on the call its hooks left."""
    from clio_agent.gact.folder_access import (
        request_folder_access,
        requested_folders,
        requested_reads,
    )

    args = hooked.arguments
    subject = _subject(name, args, context)
    by_person = {"action": "allow", "grantor": GRANTOR_USER}
    # A call a hook answered runs nothing: it reaches no host, folder or command. Whether
    # it is allowed at all is still judged below.
    if hooked.answered:
        if approved_already(name, context):
            return GateDecision.allow()
    elif decided := _where_it_runs(app, sid, name, args, context):
        if decided == "allow" and name in _SCRIPT_TOOLS:
            script_grants.answered(by_person, name, args)
        return decided
    runs_code = name == "shell_bash" or name in _SCRIPT_TOOLS
    if runs_code and not hooked.answered:
        if stopped := workspace_limits_question.settle(app, sid, name, args, cancelled):
            return stopped
    folders = [] if hooked.answered else requested_folders(name, args)
    approval_mode = script_grants.approval_mode(current)  # a script keeps its accepted mode
    judged = _judged(app, sid, current, name, args, context)
    layered = judged.layered

    def ask(policy_action: str) -> GateDecision:
        return _ask_person(
            app, sid, name, args, context, subject, approval_mode, policy_action, cancelled
        )

    if judged.reads:
        # #1032: reads inside permitted territory need no action approval (MCP readOnlyHint
        # annotation OR a static catalog ``read`` tag), whatever the plan/architect lock.
        # TD53: a deny from any layer, or an ask rule or default, holds for reads too.
        if layered.action == "deny":
            return _layered_deny(app, sid, name, args, subject, layered, "")
        asked = GateDecision.allow()
        if layered.action == "ask" and not hooked.approved:
            asked = ask("ask")
        if asked != "allow" or not (folders and sid):
            return asked
        # A yes to the tool is not a yes to a folder it may not read.
        answer = request_folder_access(app, sid, current, name, args, folders)
        if asked.note and not answer.note:
            answer.note = asked.note
        answer.answers = (*asked.answers, *answer.answers)
        return answer
    if denial := _spotter_clearance(
        app, sid, current, name, args, subject, _record_resolved_permission
    ):
        return GateDecision.deny(denial)
    # A decision only a person makes (trusting code before it runs): it asks even under
    # bypass or ai-review, and an allow does not stand in for it. A deny still wins.
    always_ask = bool(context and context.get("always_ask"))
    if always_ask and layered.action != "deny":
        layered = layers.Layered("ask", layered.source, layered.rule)
    if layered.action == "deny":
        return _layered_deny(
            app, sid, name, args, subject, layered, judged.mode, judged.plan_deny_message
        )
    places = [] if hooked.answered else plugin_place_question.written_places(name, args)
    if places:
        answer = plugin_place_question.ask(
            app,
            sid,
            name,
            places,
            lambda card: _ask_person(
                app, sid, name, args, card, subject, approval_mode, "ask", cancelled
            ),
        )
        if answer != "allow" or not folders:
            return answer
    if folders:
        only_reads = set(folders) <= set(requested_reads(name, args))
        answer = request_folder_access(app, sid, current, name, args, folders)
        if answer != "allow" or not only_reads:
            return answer
        # A yes to reading a path is not a yes to the command: that is judged as ever.
        judged_call = _judge(app, sid, current, name, context, hooked, cancelled)
        if answer.note and not judged_call.note:
            judged_call.note = answer.note
        judged_call.answers = (*answer.answers, *judged_call.answers)
        return judged_call
    if layered.action == "allow":
        by_rule = layered.source == "rule"
        if by_rule and name in _SCRIPT_TOOLS:
            script_grants.answered(by_person, name, args)
        _record_resolved_permission(
            app,
            session_id=sid,
            tool_name=name,
            args=args,
            status="auto_approved",
            action="allow",
            summary=f"{subject} {name!r} allowed by "
            + ("permission policy" if by_rule else "its default permission"),
            reason=f"policy_{layered.rule}" if by_rule else layers.REASON_DEFAULT_ALLOW,
        )
        return GateDecision.allow()
    if bool(context and context.get("trust_accepted")):
        return GateDecision.allow()  # recorded by who asks (gact/unattended_trust.py)
    if hooked.approved and not always_ask:
        # The person said yes to a hook's question about this exact call.
        if name in _SCRIPT_TOOLS:
            script_grants.answered(by_person, name, args)
        return GateDecision.allow()
    # The approval mode decides only when no layer did; an ``ask`` from a rule or the
    # tool's default survives auto-approving modes, the reviewer and script grants.
    policy_action = "ask" if layered.action == "ask" else ""
    approval_profile = (
        str(getattr(current, "approval_profile", "") or "") if current is not None else ""
    )
    decision_posture = approval_profile or approval_mode
    if (
        policy_action != "ask"
        and default_decision(decision_posture, "tool", name, args, context) == "allow"
    ):
        # bypass or auto-edits: auto-approve, still on the record (the OS fence is untouched).
        _record_resolved_permission(
            app,
            session_id=sid,
            tool_name=name,
            args=args,
            status="auto_approved",
            action="allow",
            summary=f"{subject} {name!r} allowed by approval posture={decision_posture!r}",
            reason=(
                REASON_APPROVAL_BYPASS
                if approval_mode == "bypass"
                else (
                    REASON_SPOTTER_WATCHER_CONTAINMENT
                    if approval_profile == "spotter-watcher"
                    else REASON_APPROVAL_AUTO_EDITS
                )
            ),
        )
        return GateDecision.allow()
    with script_grants.question():
        if policy_action != "ask" and implicit_tool_allow(app, sid, name, args, subject):
            return GateDecision.allow()
        if policy_action != "ask" and script_grants.covers(decision_posture, name, args):
            _record_resolved_permission(
                app,
                session_id=sid,
                tool_name=name,
                args=args,
                status="auto_approved",
                action="allow",
                summary=f"{subject} {name!r} covered by its script's approval",
                reason=script_grants.REASON_SCRIPT_GRANT,
            )
            return GateDecision.allow()
        return ask(policy_action)
