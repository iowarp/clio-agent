"""HTTP routes for plugin-declared external agents (ACP & A2A).

* ``GET  /v1/external-agents`` — catalog of installed external-agent plugins with
  live platform/runtime availability (hover reasons) and A2A Agent Cards.
* ``GET  /v1/external-agents/{agent_id}/availability`` — live availability probe.
* ``GET  /v1/external-agents/{agent_id}/sessions`` — cursor-paged sessions bound
  to an external agent (optional ``workspace_id`` filter).
* ``POST /v1/external-agents/{agent_id}/sessions`` — create a CLIO session bound
  to an external agent and start its connection.
* ``GET  /v1/sessions/{sid}/external-agent/settings`` — unified ACP/A2A settings.
* ``POST /v1/sessions/{sid}/external-agent/settings`` — apply one setting change.
* ``POST /v1/sessions/{sid}/external-agent/steer`` — steer an active turn.
* ``POST /v1/sessions/{sid}/external-agent/cancel`` — cancel an active turn, or
  pass ``?uncertain_task_id=`` to address a retained A2A task after losing its reply.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact.external_agents.acp import AcpExternalAgent
from clio_agent.gact.external_agents.manager import (
    EXTERNAL_AGENT_METADATA_KEY,
    ExternalAgentManager,
)
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.session_records import InvalidCursorError, PageQuery, encode_cursor
from clio_agent.gact.turn_runner import TurnAdmissionError
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def _manager(app: FastAPI) -> ExternalAgentManager:
    mgr = getattr(app.state, "external_agents", None)
    if mgr is None:
        mgr = ExternalAgentManager(app)
        app.state.external_agents = mgr
    return mgr


def _http_error(exc: ExternalAgentError) -> HTTPException:
    status = (
        404
        if exc.reason in {"external_agent_not_found", "session_not_found"}
        else (
            422
            if exc.reason in {"invalid_setting_value", "setting_not_found", "session_not_external"}
            else 503
        )
    )
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error=exc.reason,
                message=str(exc),
                details=exc.details,
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )


def register_external_agent_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register external-agent catalog, session, and shared settings endpoints."""

    @app.get("/v1/external-agents")
    async def list_external_agents() -> dict[str, Any]:
        try:
            rows = await _manager(app).list_agents()
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        return {"agents": rows, "external_agents": rows}

    @app.get("/v1/external-agents/{agent_id}/availability")
    async def get_external_agent_availability(agent_id: str) -> dict[str, Any]:
        try:
            avail = await _manager(app).check_availability(agent_id)
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        return {
            "agent_id": agent_id,
            "available": avail.available,
            "route": avail.route,
            "unavailable": avail.to_unavailable_dict(),
            "availability": avail.to_dict(),
        }

    @app.get("/v1/external-agents/{agent_id}/settings")
    async def get_agent_external_settings(agent_id: str, session_id: str = "") -> dict[str, Any]:
        mgr = _manager(app)
        try:
            state, bound_sid = await mgr.get_agent_settings(agent_id, session_id=session_id.strip())
            avail = await mgr.check_availability(agent_id)
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        return {
            **state.to_dict(),
            "session_id": bound_sid or None,
            "available": avail.available,
            "route": avail.route,
            "unavailable": avail.to_unavailable_dict(),
        }

    @app.get("/v1/external-agents/{agent_id}/sessions")
    async def list_external_agent_sessions(
        agent_id: str,
        workspace_id: str = "",
        limit: int = 20,
        cursor: str = "",
    ) -> dict[str, Any]:
        mgr = _manager(app)
        if mgr.get_declaration(agent_id) is None:
            raise _http_error(
                ExternalAgentError(
                    f"External agent {agent_id!r} is not installed",
                    reason="external_agent_not_found",
                    agent_id=agent_id,
                )
            )
        if limit < 1 or limit > 100:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 100")

        ws_filter = workspace_id.strip() or None
        initial_cursor = cursor.strip() or None

        def _page_agent_sessions() -> tuple[list[dict[str, Any]], str | None]:
            store = app.state.sessions
            scan_cursor = initial_cursor
            batch_size = max(limit * 2, 50)
            matched: list[Any] = []
            while len(matched) <= limit:
                rows, batch_next, _total = store.page(
                    PageQuery(
                        workspace_id=ws_filter,
                        archived=False,
                        limit=batch_size,
                        cursor=scan_cursor,
                    )
                )
                for row in rows:
                    meta = row.metadata if isinstance(row.metadata, dict) else {}
                    ext = meta.get(EXTERNAL_AGENT_METADATA_KEY)
                    if isinstance(ext, dict) and str(ext.get("id") or "").strip() == agent_id:
                        matched.append(row)
                        if len(matched) > limit:
                            break
                if len(matched) > limit or not batch_next:
                    break
                scan_cursor = batch_next
            has_more = len(matched) > limit
            page_rows = matched[:limit]
            next_cur: str | None = None
            if has_more and page_rows:
                last = page_rows[-1]
                next_cur = encode_cursor(last.last_interaction_at or last.created_at, last.id)
            return [row.to_wire() for row in page_rows], next_cur

        try:
            sessions_wire, next_cursor = await run_off_loop(_page_agent_sessions)
        except InvalidCursorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "sessions": sessions_wire,
            "next_cursor": next_cursor,
            "has_more": bool(next_cursor),
        }

    @app.post("/v1/external-agents/{agent_id}/sessions", status_code=201)
    async def create_external_agent_session(agent_id: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/external-agents/{agent_id}/sessions")
        mgr = _manager(app)
        decl = mgr.get_declaration(agent_id)
        if decl is None:
            raise _http_error(
                ExternalAgentError(
                    f"External agent {agent_id!r} is not installed",
                    reason="external_agent_not_found",
                    agent_id=agent_id,
                )
            )
        created_session_id: str = ""
        try:
            avail = await mgr.check_availability(agent_id)
            if not avail.available:
                raise ExternalAgentError(
                    avail.message or f"External agent {agent_id!r} is unavailable",
                    reason=avail.reason or "external_agent_unavailable",
                    unavailable=avail.to_unavailable_dict(),
                )
            workspace_id = str(body.get("workspace_id") or "").strip()
            cwd = str(body.get("cwd") or body.get("repo_path") or "").strip()
            if not workspace_id and not cwd:
                workspaces = app.state.workspaces.list()
                if len(workspaces) == 1:
                    workspace_id = workspaces[0].id
                elif len(workspaces) > 1:
                    raise ExternalAgentError(
                        "Multiple workspaces exist; specify workspace_id explicitly",
                        reason="workspace_required",
                    )
            title = str(body.get("title") or decl.title).strip()
            if not cwd and workspace_id:
                ws = app.state.workspaces.get(workspace_id)
                if ws is not None:
                    cwd = str(getattr(ws, "root_path", "") or "").strip()
            base_ref = str(body.get("base_ref") or body.get("base_branch") or "").strip()
            binding: dict[str, Any] = {
                "id": decl.id,
                "plugin_id": decl.plugin_id,
                "protocol": decl.protocol,
                "title": decl.title,
            }
            if decl.workspace_mode == "worktree":
                binding.update(
                    branch=str(body.get("branch_name") or "").strip(), base_branch=base_ref
                )
            if cwd:
                binding["cwd"] = cwd

            # Capture requested model (or saved session defaults) into session.model.
            req_model: dict[str, str] | None = None
            raw_model = body.get("model")
            if isinstance(raw_model, dict):
                p_id = str(raw_model.get("provider_id") or "").strip()
                m_id = str(raw_model.get("model_id") or "").strip()
                if p_id and m_id:
                    req_model = {"provider_id": p_id, "model_id": m_id}
            else:
                p_id = str(body.get("provider_id") or "").strip()
                m_id = str(body.get("model_id") or "").strip()
                if p_id and m_id:
                    req_model = {"provider_id": p_id, "model_id": m_id}
            if req_model is None:
                defaults_store = getattr(app.state, "session_defaults", None)
                get_defaults = getattr(defaults_store, "get", None)
                if callable(get_defaults):
                    snap = get_defaults()
                    p_id = str(getattr(snap, "provider_id", "") or "").strip()
                    m_id = str(getattr(snap, "model_id", "") or "").strip()
                    if p_id and m_id:
                        req_model = {"provider_id": p_id, "model_id": m_id}

            session = app.state.sessions.create(
                workspace_id=workspace_id,
                title=title,
                model=req_model,
                metadata={EXTERNAL_AGENT_METADATA_KEY: binding},
            )
            created_session_id = session.id
            settings = await mgr.ensure_session(session.id, agent_id=decl.id)
        except Exception as exc:  # noqa: BLE001
            if created_session_id:
                try:
                    await mgr.close_session(created_session_id)
                finally:
                    app.state.sessions.delete(created_session_id)
            if isinstance(exc, ExternalAgentError):
                raise _http_error(exc) from exc
            raise
        refreshed = app.state.sessions.get(session.id) or session
        return {
            "session": refreshed.to_wire(),
            "external_agent": mgr.session_binding(session.id),
            "settings": settings.to_dict(),
        }

    @app.get("/v1/sessions/{sid}/external-agent/settings")
    async def get_session_external_agent_settings(sid: str) -> dict[str, Any]:
        mgr = _manager(app)
        try:
            state = await mgr.list_settings(sid)
            avail = await mgr.check_availability(state.agent_id)
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        return {
            **state.to_dict(),
            "available": avail.available,
            "route": avail.route,
            "unavailable": avail.to_unavailable_dict(),
        }

    @app.post("/v1/sessions/{sid}/external-agent/settings")
    async def set_session_external_agent_setting(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/settings")
        config_id = str(
            body.get("setting_id") or body.get("config_id") or body.get("configId") or ""
        ).strip()
        if not config_id or "value" not in body:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="invalid_request",
                        message="setting_id (or config_id) and value are required",
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        value = body["value"]
        if not isinstance(value, (str, bool)):
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="invalid_setting_value",
                        message="value must be a string or boolean",
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        try:
            state = await _manager(app).set_setting(sid, config_id, value)
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        return state.to_dict()

    @app.post("/v1/sessions/{sid}/external-agent/steer")
    async def steer_session_external_agent(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/steer")
        text = str(body.get("text") or "").strip()
        if not text:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="invalid_request",
                        message="text is required",
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        try:
            return await _manager(app).steer(sid, text)
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc

    @app.post("/v1/sessions/{sid}/external-agent/cancel")
    async def cancel_session_external_agent(
        sid: str, uncertain_task_id: str | None = None
    ) -> dict[str, Any]:
        """Target only a task recorded in this session's ``a2a_uncertain_tasks`` binding."""
        try:
            return await _manager(app).cancel(sid, uncertain_task_id=uncertain_task_id)
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc

    def _session_launcher_op(sid: str, op_name: str) -> tuple[dict[str, Any], Any]:
        mgr = _manager(app)
        binding = mgr.session_binding(sid)
        if binding is None:
            raise _http_error(
                ExternalAgentError(
                    f"Session {sid!r} is not bound to an external agent",
                    reason="session_not_external",
                    session_id=sid,
                )
            )
        try:
            agent_inst = mgr.get_agent(str(binding["id"]))
            if (
                binding.get("plugin_id")
                and binding["plugin_id"] != agent_inst.declaration.plugin_id
            ):
                raise ExternalAgentError(
                    "The owning plugin changed", reason="external_agent_plugin_changed"
                )
            launcher = (
                agent_inst._get_launcher() if isinstance(agent_inst, AcpExternalAgent) else None
            )
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        fn = getattr(launcher, op_name, None)
        if not callable(fn):
            raise HTTPException(
                status_code=501,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="workspace_ops_unsupported",
                        message=f"External agent {binding['id']!r} does not expose {op_name}",
                        recoverable=False,
                    )
                ).model_dump(exclude_none=True),
            )
        return binding, fn

    @app.get("/v1/sessions/{sid}/external-agent/diff")
    async def get_session_external_agent_diff(sid: str) -> dict[str, Any]:
        binding, diff_fn = _session_launcher_op(sid, "worktree_diff")
        cwd = str(binding.get("cwd") or "")
        if not cwd:
            raise _http_error(
                ExternalAgentError("Session has no working directory", reason="cwd_missing")
            )
        base_commit = str(binding.get("base_commit") or "").strip() or None
        base_branch = str(binding.get("base_branch") or "").strip() or None
        try:
            mgr = _manager(app)
            await mgr.settle_workspace(mgr.get_agent(str(binding["id"])), binding)
            payload = dict(await run_off_loop(diff_fn, cwd, base_commit=base_commit))
        except Exception as exc:  # noqa: BLE001
            raise _http_error(
                ExternalAgentError(str(exc), reason=str(getattr(exc, "reason", "git_diff_failed")))
            ) from exc
        if base_branch and not payload.get("base_branch"):
            payload["base_branch"] = base_branch
        return payload

    @app.get("/v1/sessions/{sid}/external-agent/repo")
    async def inspect_session_external_agent_repo(sid: str) -> dict[str, Any]:
        binding, inspect_fn = _session_launcher_op(sid, "inspect_repo")
        target = str(binding.get("repo_root") or binding.get("cwd") or "")
        try:
            return inspect_fn(target)
        except Exception as exc:  # noqa: BLE001
            raise _http_error(
                ExternalAgentError(str(exc), reason=str(getattr(exc, "reason", "not_a_git_repo")))
            ) from exc

    @app.post("/v1/sessions/{sid}/external-agent/land")
    async def land_session_external_agent_branch(sid: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/sessions/{sid}/external-agent/land")
        runner = app.state.turn_runner
        await runner.settle_admission(sid)
        try:
            with runner.session_change(sid):
                return await _land_branch(sid, body)
        except TurnAdmissionError as exc:
            raise _http_error(
                ExternalAgentError("Landing requires an idle session", reason="session_busy")
            ) from exc

    async def _land_branch(sid: str, body: dict[str, Any]) -> dict[str, Any]:
        binding, land_fn = _session_launcher_op(sid, "land_branch")
        cwd = str(binding.get("cwd") or "")
        base_branch = str(
            body.get("base_branch") or body.get("target_branch") or binding.get("base_branch") or ""
        ).strip()
        if not base_branch:
            raise HTTPException(
                status_code=422,
                detail=ErrorEnvelope(
                    error=ErrorInfo(
                        error="invalid_request",
                        message="base_branch is required",
                        recoverable=True,
                    )
                ).model_dump(exclude_none=True),
            )
        strategy = str(body.get("strategy") or "squash").strip()
        message = str(body.get("message") or "").strip() or None
        session = app.state.sessions.get(sid)
        title = str(body.get("title") or (session.title if session else "")).strip()
        if (
            session is None
            or session.status in {"running", "stopping", "waiting_permission", "waiting_user"}
            or binding.get("pending_rewind")
        ):
            raise TurnAdmissionError(sid)
        deps.guard_direct_destructive_action(
            app,
            session_id=sid,
            workspace_id=session.workspace_id,
            tool_name="gact.external_agent.land",
            args={"session_id": sid, "base_branch": base_branch, "strategy": strategy},
            summary=f"land {binding.get('branch')} on {base_branch}",
            reason="user_requested_branch_landing",
        )
        try:
            mgr = _manager(app)
            await join_cleanup(mgr.settle_workspace(mgr.get_agent(str(binding["id"])), binding))
            result = dict(
                await join_off_loop(
                    land_fn,
                    cwd,
                    base_branch=base_branch,
                    strategy=strategy,
                    message=message,
                    title=title,
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise _http_error(
                ExternalAgentError(str(exc), reason=str(getattr(exc, "reason", "land_failed")))
            ) from exc
        result.setdefault("source_branch", str(binding.get("branch") or ""))
        result.setdefault("target_branch", base_branch)
        result.setdefault("commit_sha", str(result.get("commit") or ""))
        return result
