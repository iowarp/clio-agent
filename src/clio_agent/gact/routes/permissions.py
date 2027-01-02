"""Permission, policy, and unscoped-attention routes for the GACT server (#714).

This concern owns the UNSCOPED (cross-session) "something needs the user"
surfaces the gact-tui attention lane polls, plus the policy CRUD behind them:

* **Permissions** (SPEC BBB23) -- the human-in-the-loop ledger of tool-call
  permission requests. ``GET /v1/permissions`` lists/filters them;
  ``POST /v1/permissions/{pid}`` resolves a pending one
  (``allow`` | ``deny`` | ``allow_session`` | ``allow_workspace``), wakes any
  tool-call thread blocked on the request's event, and -- for the
  ``allow_session``/``allow_workspace`` actions -- derives a sticky policy.
* **Questions** -- ``GET /v1/questions`` is the ask-user half of the same
  attention lane: the pending ``UserQuestion`` rows across EVERY session, in the
  same wire shape the per-session ``GET /v1/sessions/{sid}/questions`` serves.
  It lives beside ``/v1/permissions`` because a client polling "what is waiting
  on me right now?" needs both halves and gets them from one concern; the
  per-session question CRUD stays in ``routes/sessions.py`` with the session
  lifecycle it belongs to.
* **Policies** (SPEC §6.11.b) -- the declarative ``allow``/``deny``/``ask``
  rules consulted at the permission boundary.
  ``GET /v1/policies`` lists them; ``PUT /v1/policies`` atomically replaces the
  whole list (matching the gact-tui ``PutPolicies`` shape), validating every row
  before persisting so a typoed deny rule can never be silently dropped.
  ``POST /v1/policies`` adds one rule and ``DELETE /v1/policies/{rule_id}`` removes one,
  so a script changes its own rule without racing another writer of the list
  (:mod:`clio_agent.gact.runtime.policy_rules`). Every rule is served with its ``id``.

The data layer (validation, load/flush, resolution-derived policy) lives in
:mod:`clio_agent.gact.runtime.permission_policies` so this module and the
``build_app`` startup path share one implementation. Handlers close over the
``app`` argument (FastAPI's decorators need it) and read/write the live ledger +
policy list via ``app.state``. The permission-resolution body is shared with the
in-process reviewer path via :func:`clio_agent.gact.permission_gate.resolve_permission`
(#1044) — a sibling ``gact`` module, NOT ``clio_agent.gact.app``; the route→gate
import direction is safe (``permission_gate`` never imports routes), so the no-cycle
invariant holds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response

from clio_agent.gact.hook_question import InvalidChoice, settled
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.permission_gate import resolve_permission
from clio_agent.gact.plugin_questions import QuestionMoved
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.runtime.grant_resolver import migrate_priorities
from clio_agent.gact.runtime.grants import GRANTOR_USER
from clio_agent.gact.runtime.newer_rules import not_applied_views
from clio_agent.gact.runtime.permission_actions import STANDARD_ANSWERS, offered
from clio_agent.gact.runtime.permission_policies import (
    _PERMISSION_POLICY_ACTIONS,
    _PERMISSION_POLICY_SCOPES,
    POLICY_LOCK,
    _flush_permission_policies,
    _validate_permission_policies,
)
from clio_agent.gact.runtime.policy_rules import InvalidRule, add_rule, remove_rule, rule_view
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def register_permissions_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the permission-request + permission-policy CRUD routes on ``app``.

    Handlers close over the ``app`` argument (FastAPI's decorators need it) and
    reach the live state through ``app.state.permissions`` /
    ``app.state.permission_policies`` / ``app.state.permission_events`` /
    ``app.state.bus``; the permission-policy data machinery comes from
    :mod:`clio_agent.gact.runtime.permission_policies`. ``deps`` is accepted to
    match the uniform ``register_<concern>_routes(app, deps)`` factory signature.
    """

    # ---- /v1/permissions (BBB23) --------------------------------------

    @app.get("/v1/permissions")
    async def list_permissions(
        session_id: str = "",
        status: str = "",
        limit: int = 100,
    ) -> dict[str, Any]:
        """List permission requests.

        ?session_id=<sid> narrows to a session; ?status=pending
        hides resolved rows; ?status=all returns the audit ledger.
        """

        rows = list(app.state.permissions.values())
        total_before_filters = len(rows)
        if session_id:
            rows = [r for r in rows if r.get("session_id") == session_id]
        total_after_session_filter = len(rows)
        if status and status != "all":
            rows = [r for r in rows if r.get("status") == status]
        total_after_status_filter = len(rows)
        rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        if limit <= 0:
            limit = 100
        limit = min(limit, 500)
        return {
            "permissions": rows[:limit],
            "metadata": {
                "session_id": session_id,
                "status": status or "all",
                "limit": limit,
                "total": total_after_status_filter,
                "returned": min(total_after_status_filter, limit),
                "truncated": total_after_status_filter > limit,
                "total_before_filters": total_before_filters,
                "total_after_session_filter": total_after_session_filter,
            },
        }

    # ---- /v1/questions (unscoped attention lane) ----------------------

    @app.post("/v1/permissions/{pid}")
    async def respond_permission(pid: str, request: Request) -> Response:
        """Resolve a pending permission. Body: ``{action}`` where
        action is ``allow | deny | allow_session | allow_workspace``.
        A card with hooks' questions (``hook.questions``) also takes ``choices``, the
        answer to each question by its hook's id; the action may then be left out.
        Idempotent when the row is already resolved (returns the
        existing resolution rather than erroring).
        """

        row = app.state.permissions.get(pid)
        if row is None:

            def projected() -> dict[str, Any] | None:
                from clio_agent.gact.question_surface import question_view
                from clio_agent.hooks.turn_approval import project

                task = app.state.task_history.task_snapshot(pid)
                if (
                    task is None
                    or task.kind != "Question"
                    or task.tool != "hook_defer"
                    or task.owner.human_id != app.state.human_principal
                ):
                    return None
                project(app, task, question_view(app, task))
                return app.state.permissions[pid]

            row = await run_off_loop(projected)
        if row is None:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"permission not found: {pid}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        body = await json_body(request, route="POST /v1/permissions/{pid}")
        try:  # a card with hooks' questions may be answered by its choices alone
            action, choices = settled(row, body.get("action") or "", body.get("choices"))
        except InvalidChoice as wrong:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(error="invalid_choice", message=str(wrong), recoverable=True)
                ).model_dump(exclude_none=True),
            ) from wrong
        if row.get("kind") == "folder_access" and action not in row.get("actions", []):
            raise HTTPException(
                status_code=422, detail=f"Choose one of: {', '.join(row['actions'])}"
            )
        if not offered(row, action):
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="invalid_action",
                        message="action must be one this question offers: "
                        + ", ".join(row.get("actions") or STANDARD_ANSWERS),
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        # #1044: the resolution core (status flip, sticky-policy derivation, bridge-thread
        # wake, permission.resolved emit) lives in ``permission_gate.resolve_permission`` so
        # the HTTP route and the in-process ai-review reviewer share ONE path. The route
        # resolves as ``GRANTOR_USER`` — byte-identical to the prior inline body, now with the
        # grantor stamped on the audit row + both resolved payloads.
        #
        # P2.6: an APPROVED PreToolUse defer may additionally carry the modify/synthesize the
        # approval decides — an optional ``input`` (run the tool with modified args) OR
        # ``result`` (skip the real call, use this synthesized result). Only honored on an
        # allow; ignored on a deny. Passed through as ``intercept``.
        intercept: dict[str, Any] | None = None
        if isinstance(body.get("input"), dict):
            intercept = {"input": body["input"]}
        elif "result" in body:
            intercept = {"result": body["result"]}
        try:
            await run_off_loop(
                lambda: resolve_permission(
                    app,
                    pid,
                    action,
                    grantor=GRANTOR_USER,
                    intercept=intercept,
                    comment=str(body.get("answer") or ""),  # the person's comment, as above
                    choices=choices,
                )
            )
        except QuestionMoved as moved:
            raise HTTPException(
                status_code=409,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="plugin_question_moved", message=str(moved), recoverable=True
                    )
                ).model_dump(exclude_none=True),
            ) from moved
        except (ValueError, PermissionError) as error:
            raise HTTPException(
                status_code=403 if isinstance(error, PermissionError) else 409, detail=str(error)
            ) from error
        return Response(status_code=204)

    # ---- /v1/policies (SPEC §6.11.b permission policies) -------------
    #
    # Declarative allow/deny/ask rules consulted at the permission
    # boundary. PUT replaces the whole list (matches the
    # gact-tui client's PutPolicies shape) and persists it locally.

    async def policies_view() -> dict[str, Any]:
        """The rules in force, and those stored that are not in force here, with why."""
        rows = await run_off_loop(not_applied_views, app.state.permission_policies_path)
        return {
            "policies": [rule_view(row) for row in app.state.permission_policies],
            "not_applied": rows,
        }

    @app.get("/v1/policies")
    async def list_policies() -> dict[str, Any]:
        return await policies_view()

    @app.put("/v1/policies")
    async def put_policies(request: Request) -> dict[str, Any]:
        body = await json_body(request, route="PUT /v1/policies")
        policies = body.get("policies")
        if not isinstance(policies, list):
            raise HTTPException(
                status_code=400,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="invalid_request",
                        message="body must be {'policies': [...]}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        clean, errors = _validate_permission_policies(policies)
        if errors:
            raise _invalid_policies(
                "invalid permission policies; no policy changes were applied", errors
            )
        for row in clean:
            row.pop("id", None)  # served, computed from the rule, never stored
        # Materialize the priority band on the whole list before persisting (P0.1 #1059): rows
        # that omit ``priority`` gain a unique DESCENDING priority by insertion index (first row
        # highest), so the stored order is the resolver's highest-wins band order and reload is a
        # no-op. Explicit priorities the client sent are preserved verbatim.
        migrate_priorities(clean)
        with POLICY_LOCK:
            before = list(app.state.permission_policies)
            app.state.permission_policies = clean
            _flush_permission_policies(app)
        _read_rules_changed(before, clean)
        return await policies_view()

    @app.post("/v1/policies", status_code=201)
    async def add_policy(request: Request, response: Response) -> dict[str, Any]:
        """Add one rule: 201 with the rule and its ``id``, or 200 when it was there."""

        body = await json_body(request, route="POST /v1/policies")
        before = list(app.state.permission_policies)
        try:
            rule, created = await run_off_loop(add_rule, app, body)
        except InvalidRule as exc:
            raise _invalid_policies(str(exc), exc.errors) from exc
        _read_rules_changed(before, [*before, rule])
        if not created:
            response.status_code = 200
        return {"policy": rule_view(rule), "created": created}

    @app.delete("/v1/policies/{rule_id}")
    async def remove_policy(rule_id: str) -> dict[str, Any]:
        """Remove one rule by its ``id``."""

        before = list(app.state.permission_policies)
        removed = await run_off_loop(remove_rule, app, rule_id)
        if not removed:
            raise HTTPException(
                status_code=404,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="not_found",
                        message=f"no permission rule {rule_id!r}; GET /v1/policies lists each "
                        "rule with its id",
                        details={"rule_id": rule_id},
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        _read_rules_changed(before, [row for row in before if row not in removed])
        return {"removed": [rule_view(row) for row in removed]}

    def _read_rules_changed(before: list[Any], after: list[Any]) -> None:
        from clio_agent.gact.runtime.default_read_rules import (  # noqa: PLC0415
            restart_fleets_on_read_change,
        )

        restart_fleets_on_read_change(app, before, after)


def _invalid_policies(message: str, errors: list[dict[str, Any]]) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="invalid_request",
                message=message,
                details={
                    "policy_errors": errors,
                    "allowed_scopes": sorted(_PERMISSION_POLICY_SCOPES),
                    "allowed_actions": sorted(_PERMISSION_POLICY_ACTIONS),
                },
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )
