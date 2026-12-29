"""HTTP routes for external agents (ACP & A2A).

* ``GET  /v1/external-agents`` — every peer: of an installed plugin, added by the person,
  or defined by a script (``source``), with live platform/runtime availability (hover
  reasons) and A2A Agent Cards.
* ``POST /v1/external-agents`` — add a peer of the person's own.
* ``POST /v1/external-agents/card`` — read an A2A agent's card, before adding it or of a
  peer that exists. Nothing is saved.
* ``PATCH /v1/external-agents/{agent_id}`` — change one, or the address and token of an A2A
  peer a plugin declares. No answer has a token.
* ``DELETE /v1/external-agents/{agent_id}`` — remove a peer of the person's own.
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

import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI, HTTPException, Request

from clio.external import card_problem
from clio_agent.gact import plugin_authoring
from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.external_agents import address
from clio_agent.gact.external_agents.a2a import load as load_a2a
from clio_agent.gact.external_agents.binding import (
    resolve_bound_cwd,
    resolve_standalone_cwd,
)
from clio_agent.gact.external_agents.manager import (
    EXTERNAL_AGENT_METADATA_KEY,
    ExternalAgentManager,
)
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.routes.external_agent_workspace import (
    http_error as _http_error,
)
from clio_agent.gact.routes.external_agent_workspace import (
    register_external_agent_workspace_routes,
)
from clio_agent.gact.session_records import InvalidCursorError, PageQuery, encode_cursor
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.plugins import person_peers

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps

logger = logging.getLogger(__name__)


def _manager(app: FastAPI) -> ExternalAgentManager:
    mgr = getattr(app.state, "external_agents", None)
    if mgr is None:
        mgr = ExternalAgentManager(app)
        app.state.external_agents = mgr
    return mgr


def _optional_string(
    body: Mapping[str, Any],
    key: str,
    *,
    reason: str = "invalid_request",
) -> str:
    raw = body.get(key)
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        raise ExternalAgentError(f"{key} must be a string", reason=reason)
    value = raw.strip()
    if not value:
        raise ExternalAgentError(f"{key} must not be blank", reason=reason)
    return value


#: What the routes that read a card answer when it cannot be read. Elsewhere the agent is
#: just unavailable, and a 401 would be taken for CLIO's own.
_CARD_STATUS = {
    "peer_invalid": 422,
    "peer_not_found": 404,
    "a2a_card_unavailable": 502,
    "a2a_card_invalid": 502,
    "a2a_token_refused": 401,
}


def _card_error(exc: ExternalAgentError) -> HTTPException:
    error = _http_error(exc)
    if (status := _CARD_STATUS.get(exc.reason)) is not None:
        error.status_code = status
        cast("dict[str, Any]", error.detail)["error"]["recoverable"] = True
    return error


def _read_card(peer_id: str) -> person_peers.CardReader:
    """How the card of the person's peer ``peer_id`` is read while it is being saved."""

    def read(url: str, token: str | None) -> dict[str, Any]:
        at = (
            address.configured(peer_id)
            if token is None
            else address.with_token(url, token, missing="The token cannot be sent")
            if token
            else address.Address(url)
        )
        from clio_agent.gact.external_agents.a2a_card import read_now  # noqa: PLC0415 - heavy

        try:
            return read_now(url, at.headers).snapshot()
        except ExternalAgentError as exc:
            raise person_peers.PeerRefused(exc.reason, str(exc), **exc.details) from exc

    return read


def _card_target(body: Mapping[str, Any]) -> tuple[str, Mapping[str, str]]:
    """The address and headers that ``POST /v1/external-agents/card`` asks about."""

    if "id" in body:
        peer_id = _optional_string(body, "id")
        at = address.configured(peer_id)
        if not at.url:
            raise ExternalAgentError(
                f"No peer {peer_id!r} has an address here", reason="peer_not_found"
            )
        if at.problem:
            raise ExternalAgentError(at.problem, reason="peer_invalid", field="token")
        return at.url, at.headers
    card, token = body.get("card"), _optional_string(body, "token")
    if problem := card_problem(card):
        raise ExternalAgentError(f"card {problem}", reason="peer_invalid", field="card")
    if token and (problem := card_problem(card, with_token=True)):
        raise ExternalAgentError(f"card {problem}", reason="peer_invalid", field="token")
    if not token:
        return str(card).strip(), {}
    at = address.with_token(str(card).strip(), token, missing="The token is not plain text")
    if at.problem:
        raise ExternalAgentError(at.problem, reason="peer_invalid", field="token")
    return at.url, at.headers


def _resolve_create_target(
    app: FastAPI,
    *,
    peer_id: str,
    workspace_mode: str,
    body: Mapping[str, Any],
) -> tuple[str, str]:
    """Resolve ``(workspace_id, cwd)`` for ``POST /v1/external-agents/{agent_id}/sessions``.

    Reuses :func:`resolve_bound_cwd` whenever a workspace is bound (either
    supplied explicitly or auto-selected when omitted with no path), and
    :func:`resolve_standalone_cwd` for the supported path-only mode
    (``workspace_id`` omitted with an explicit absolute ``repo_path`` or
    ``cwd``). Never coerces non-strings or silently switches targets.
    """
    workspace_id = _optional_string(body, "workspace_id", reason="invalid_request")
    raw_cwd = body.get("cwd")
    raw_repo_path = body.get("repo_path")
    cwd_supplied = raw_cwd is not None and raw_cwd != ""
    repo_supplied = raw_repo_path is not None and raw_repo_path != ""

    if not workspace_id and not cwd_supplied and not repo_supplied:
        workspaces = app.state.workspaces.list()
        if len(workspaces) == 1:
            workspace_id = workspaces[0].id
        elif len(workspaces) > 1:
            raise ExternalAgentError(
                "Multiple workspaces exist; specify workspace_id explicitly",
                reason="workspace_required",
            )

    if workspace_id:
        ws = app.state.workspaces.get(workspace_id)
        if ws is None:
            raise ExternalAgentError(
                f"Workspace {workspace_id!r} not found",
                reason="workspace_not_found",
                workspace_id=workspace_id,
            )
        workspace_root = str(getattr(ws, "root_path", "") or "").strip()

        def _resolve(raw: object) -> str:
            try:
                return resolve_bound_cwd(
                    peer_id=peer_id,
                    workspace_id=workspace_id,
                    workspace_root=workspace_root,
                    requested_cwd=raw,
                )
            except ValueError as exc:
                raise ExternalAgentError(str(exc), reason="invalid_path") from exc

        if cwd_supplied and repo_supplied:
            resolved_cwd = _resolve(raw_cwd)
            resolved_repo = _resolve(raw_repo_path)
            if Path(resolved_cwd) != Path(resolved_repo):
                raise ExternalAgentError(
                    "cwd and repo_path must refer to the same directory",
                    reason="invalid_path",
                )
            cwd = resolved_cwd
        elif cwd_supplied:
            cwd = _resolve(raw_cwd)
        elif repo_supplied:
            cwd = _resolve(raw_repo_path)
        else:
            cwd = _resolve(None)
    elif cwd_supplied or repo_supplied:

        def _resolve_standalone(raw: object) -> str:
            try:
                return resolve_standalone_cwd(peer_id=peer_id, requested_cwd=raw)
            except ValueError as exc:
                raise ExternalAgentError(str(exc), reason="invalid_path") from exc

        if cwd_supplied and repo_supplied:
            resolved_cwd = _resolve_standalone(raw_cwd)
            resolved_repo = _resolve_standalone(raw_repo_path)
            if Path(resolved_cwd) != Path(resolved_repo):
                raise ExternalAgentError(
                    "cwd and repo_path must refer to the same directory",
                    reason="invalid_path",
                )
            cwd = resolved_cwd
        elif cwd_supplied:
            cwd = _resolve_standalone(raw_cwd)
        else:
            cwd = _resolve_standalone(raw_repo_path)
    else:
        cwd = ""

    if not cwd and workspace_mode == "worktree":
        raise ExternalAgentError(
            f"Peer {peer_id!r} needs a workspace directory for worktree isolation",
            reason="cwd_missing",
        )
    return workspace_id, cwd


def register_external_agent_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register external-agent catalog, session, and shared settings endpoints."""

    @app.get("/v1/external-agents")
    async def list_external_agents() -> dict[str, Any]:
        try:
            rows = await _manager(app).list_agents()
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        source = await run_off_loop(person_peers.locked_by)
        locked = {"source": source} if source else None
        return {"agents": rows, "external_agents": rows, "locked": locked}

    async def _configure(act: Callable[..., Any], *args: Any) -> Any:
        """Change the person's peers, and have every surface that lists them read again."""

        def with_installed() -> Any:
            service = plugin_service(app)
            service.ready()  # a new server is still installing plugins, whose ids are taken
            return act(*args, service.store.records())

        try:
            result = await join_off_loop(with_installed)
        except person_peers.PeerRefused as exc:
            refused = ExternalAgentError(str(exc), reason=exc.code, **exc.details)
            raise _card_error(refused) from exc
        plugin_authoring.installed_changed(app)
        await _manager(app).retire_changed_plugins()
        return result

    async def _one(agent_id: str) -> dict[str, Any]:
        try:
            rows = await _manager(app).list_agents(only=agent_id)
        except ExternalAgentError as exc:
            raise _http_error(exc) from exc
        return {"agent": rows[0] if rows else None}

    @app.post("/v1/external-agents", status_code=201)
    async def add_external_agent(request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/external-agents")
        peer_id = str(body.get("id") or "").strip()
        return await _one(await _configure(person_peers.add, body, _read_card(peer_id)))

    @app.post("/v1/external-agents/card")
    async def read_agent_card(request: Request) -> dict[str, Any]:
        body = await json_body(request, route="POST /v1/external-agents/card")
        try:
            url, headers = await run_off_loop(_card_target, body)
            await load_a2a()
            from clio_agent.gact.external_agents.a2a_card import read  # noqa: PLC0415 - load_a2a()

            return (await read(url, headers)).to_dict()
        except ExternalAgentError as exc:
            raise _card_error(exc) from exc

    @app.patch("/v1/external-agents/{agent_id}")
    async def change_external_agent(agent_id: str, request: Request) -> dict[str, Any]:
        body = await json_body(request, route="PATCH /v1/external-agents/{agent_id}")
        await _configure(person_peers.change, agent_id, body, _read_card(agent_id))
        return await _one(agent_id)

    @app.delete("/v1/external-agents/{agent_id}")
    async def remove_external_agent(agent_id: str) -> dict[str, Any]:
        await _configure(person_peers.remove, agent_id)
        return {"id": agent_id, "removed": True}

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
        if not await run_off_loop(_manager(app).knows, agent_id):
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
        created_binding: dict[str, Any] | None = None

        async def _cleanup_created_session(sid: str) -> None:
            binding_snapshot = mgr.session_binding(sid) or (
                dict(created_binding) if created_binding is not None else None
            )
            if not await join_off_loop(app.state.sessions.delete, sid):
                return
            try:
                await mgr.close_session(sid, binding_snapshot=binding_snapshot)
            except Exception:  # noqa: BLE001
                logger.warning("external_agent_session_close_failed session=%s", sid, exc_info=True)

        try:
            avail = await mgr.check_availability(agent_id)
            if not avail.available:
                raise ExternalAgentError(
                    avail.message or f"External agent {agent_id!r} is unavailable",
                    reason=avail.reason or "external_agent_unavailable",
                    unavailable=avail.to_unavailable_dict(),
                )
            workspace_id, cwd = _resolve_create_target(
                app,
                peer_id=decl.id,
                workspace_mode=decl.workspace_mode,
                body=body,
            )
            raw_title = body.get("title")
            if raw_title is not None and not isinstance(raw_title, str):
                raise ExternalAgentError("title must be a string", reason="invalid_request")
            title = (raw_title or "").strip() or decl.title
            base_ref_val = _optional_string(body, "base_ref", reason="invalid_request")
            base_branch_val = _optional_string(body, "base_branch", reason="invalid_request")
            if base_ref_val and base_branch_val and base_ref_val != base_branch_val:
                raise ExternalAgentError(
                    "base_ref and base_branch must match when both are provided",
                    reason="invalid_base_ref",
                )
            base_ref = base_ref_val or base_branch_val
            branch_name = _optional_string(body, "branch_name", reason="invalid_request")
            binding: dict[str, Any] = {
                "id": decl.id,
                "plugin_id": decl.plugin_id,
                "protocol": decl.protocol,
                "title": decl.title,
                "workspace_mode": decl.workspace_mode,
            }
            if decl.workspace_mode == "worktree":
                binding.update(branch=branch_name, base_branch=base_ref)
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
            created_binding = binding
            settings = await mgr.ensure_session(session.id, agent_id=decl.id)
        except BaseException as exc:  # noqa: BLE001
            if created_session_id:
                sid_to_clean = created_session_id
                created_session_id = ""
                await join_cleanup(_cleanup_created_session(sid_to_clean))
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

    register_external_agent_workspace_routes(app, deps, _manager)
