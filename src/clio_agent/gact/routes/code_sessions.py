"""Code surface session lifecycle, engine discovery, and ACP turn routes."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from clio_agent.gact.acp import (
    AcpError,
    AuthMode,
    engine_model,
    engine_state,
    engines,
    locks,
    permission_relay,
    steering,
    task_setup,
    turn_ledger,
)
from clio_agent.gact.acp.code_contract import CodeTask
from clio_agent.gact.agents.resolution import SessionAgentUnavailable
from clio_agent.gact.code_git import CodeGitError, retire_thread, threads
from clio_agent.gact.code_read_cache import StaleWhileRevalidateCache
from clio_agent.gact.code_terminal import CodeTerminalError
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.routes.code_git import _error_http, _get_code_session, _map_code_git_error
from clio_agent.gact.routes.code_images import CodePromptImage, admit_images
from clio_agent.gact.routes.session_creation import agent_unavailable_envelope
from clio_agent.gact.run_limits import budget_limits, set_budget
from clio_agent.gact.session_kind import session_kind
from clio_agent.gact.session_processes import close_session_processes
from clio_agent.gact.session_records import PageQuery
from clio_agent.gact.session_store import _delete_session_messages as delete_session_messages
from clio_agent.gact.transcript_file import TranscriptEraseError
from clio_agent.gact.types import ModelRef, Session
from clio_agent.gact.unattended import RUN_LIMITS_KEY
from clio_agent.gact.workspaces import DEFAULT_WORKSPACE_ID
from clio_agent.providers.custom_transports import CLAUDE_CODE_PROVIDER

logger = logging.getLogger(__name__)
_WITHDRAW_WINDOW_S = 2.0
_READ_CACHE_TTL_S = 30.0
_ENGINE_WIRE_KEYS = (
    "id",
    "name",
    "command",
    "auth_mode",
    "supports_steer",
    "supports_load",
    "supports_images",
)


def _file_stat(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def _read_caches(app: FastAPI) -> dict[str, StaleWhileRevalidateCache[dict[str, Any]]]:
    caches = getattr(app.state, "_code_read_caches", None)
    if caches is None:
        caches = {
            "engines": StaleWhileRevalidateCache("code_engines", ttl_s=_READ_CACHE_TTL_S),
            "models": StaleWhileRevalidateCache("code_models", ttl_s=_READ_CACHE_TTL_S),
        }
        app.state._code_read_caches = caches
    return caches


def _models_revision(app: FastAPI) -> tuple[Any, ...]:
    from clio_agent.gact.provider_catalog_snapshot import catalog_revision  # noqa: PLC0415
    from clio_agent.providers.copilot import host_login  # noqa: PLC0415

    return (
        catalog_revision(app),
        engines.catalog_revision(),
        _file_stat(host_login.config_path()),
    )


def _build_code_engines_payload() -> dict[str, Any]:
    out = []
    for item in engines.list_engines():
        d = asdict(item)
        d.pop("spec", None)
        out.append(
            {
                **{k: getattr(item.spec, k) for k in _ENGINE_WIRE_KEYS},
                "args": list(item.spec.args),
                **d,
            }
        )
    return {
        "engines": out,
        "provider_engines": engines.PROVIDER_ENGINES,
        "default_engine_id": engines.engine_for_model(""),
    }


async def _get_code_engines_cached(app: FastAPI) -> dict[str, Any]:
    return await _read_caches(app)["engines"].get(
        engines.catalog_revision,
        lambda: asyncio.to_thread(_build_code_engines_payload),
    )


class CreateCodeSessionRequest(BaseModel):
    workspace_id: str = DEFAULT_WORKSPACE_ID
    title: str = ""
    repo_path: str = ""
    create_worktree: bool = True
    branch_name: str = ""
    base_ref: str | None = None
    engine_id: str | None = None
    auth_mode: AuthMode | None = None
    model: ModelRef | None = None
    approval_mode: str = permission_relay.CODE_APPROVAL_DEFAULT
    budget_usd: float | None = Field(default=None, gt=0)
    budget_tokens: int | None = Field(default=None, ge=1)


class CodeTurnRequest(BaseModel):
    prompt: str
    engine_id: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    wait: bool = True
    images: list[CodePromptImage] = Field(default_factory=list)


class RewindRequest(BaseModel):
    turn_id: str
    mode: turn_ledger.RewindMode


class CodeSteerRequest(BaseModel):
    text: str
    input_id: str = ""


class CodeConfigPatchRequest(BaseModel):
    engine_id: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    approval_mode: str | None = None
    auth_mode: AuthMode | None = None
    engine_options: dict[str, str | bool] | None = None
    budget_usd: float | None = Field(default=None, ge=0)
    budget_tokens: int | None = Field(default=None, ge=0)


class AgentToCodeHandoffRequest(CodeTask):
    source_session_id: str
    engine_id: str = ""
    start_turn: bool = False


class CodeToAgentHandoffRequest(BaseModel):
    target_session_id: str = ""
    note: str = ""


_ACP_STATUS: dict[str, int] = {
    "fx_folder_refused": 403,
    "session_not_found": 404,
    **dict.fromkeys(
        "run_locked code_turn_running code_interactive_open checkpoint_recovering "
        "not_a_code_session fx_profile_not_local code_session_unbound code_worktree_missing "
        "code_session_retiring steer_already_consumed steer_not_withdrawn "
        "session_active workspace_folder_missing interactive_requires_local_fx "
        "interactive_requires_proxy_auth".split(),
        409,
    ),
    **dict.fromkeys(
        "unknown_engine model_unconfigured engine_setting_invalid fx_command_failed".split(), 422
    ),
    **dict.fromkeys(
        "engine_unavailable engine_auth_required skill_fs_unsupported "
        "fx_command_unavailable fx_command_unconfined terminal_unsupported "
        "loopback_port_carve_unavailable".split(),
        503,
    ),
}


def _map_acp_error(exc: AcpError) -> HTTPException:
    reason = exc.reason or "acp_error"
    status = _ACP_STATUS.get(
        reason,
        404 if reason.endswith("_not_found") else 400 if reason.startswith("invalid_") else 502,
    )
    return _error_http(status, reason, str(exc), dict(exc.details), recoverable=status < 500)


def _session_payload(sess: Any) -> dict[str, Any]:
    return {**Session(**sess.to_wire()).model_dump(exclude_none=True), "session_kind": "code"}


async def create_code_thread(app: FastAPI, req: CreateCodeSessionRequest) -> Any:
    """Create a Code thread (its repository binding and worktree)."""
    wid = req.workspace_id or DEFAULT_WORKSPACE_ID
    if (ws := getattr(app.state, "workspaces", None)) is not None and ws.get(wid) is None:
        raise _error_http(404, "not_found", f"workspace not found: {wid}", {"workspace_id": wid})
    model_dict = req.model.model_dump(exclude_none=True) if req.model is not None else None
    try:
        provider = req.model.provider_id if req.model is not None else ""
        if not provider:
            provider, default_model = engines.resolve_acp_model_route(app, None, auth_mode="native")
            if provider != "unknown":
                model_dict = {"provider_id": provider, "model_id": default_model}
        st = engines.resolve_engine(req.engine_id or engines.engine_for_model(provider))
        binding = await task_setup.bind_thread(
            app,
            wid,
            req.repo_path,
            req.create_worktree,
            req.branch_name,
            req.base_ref,
            prefix_branch=False,
            allow_unheld=False,
        )
    except AcpError as exc:
        raise _map_acp_error(exc) from exc
    except CodeGitError as exc:
        raise _map_code_git_error(exc) from exc
    code = {
        **binding,
        "engine_id": st.spec.id,
        "engine_pinned": req.engine_id is not None,
        "auth_mode": req.auth_mode or st.spec.auth_mode,
        "acp_session_id": "",
    }
    lim = budget_limits({}, req.budget_usd, req.budget_tokens)
    meta = {"session_kind": "code", "code": code, **({RUN_LIMITS_KEY: lim} if lim else {})}
    return app.state.sessions.create(
        workspace_id=wid,
        title=req.title,
        metadata=meta,
        model=model_dict,
        approval_mode=req.approval_mode,
    )


async def _compute_code_models_catalog(
    app: FastAPI, *, refresh: bool = False, provider: str = ""
) -> dict[str, Any]:
    from clio_agent.gact.provider_catalog_snapshot import UnknownCatalogProviderError, read_catalog  # noqa: PLC0415
    from clio_agent.providers.code_models import code_catalog, recheck_codex  # noqa: PLC0415

    if refresh:
        await recheck_codex(provider)
    claude_task = asyncio.create_task(
        asyncio.to_thread(engines.resolve_engine, engines.engine_for_model(CLAUDE_CODE_PROVIDER))
    )
    try:
        catalog = await read_catalog(app, refresh=refresh, provider_id=provider)
    except UnknownCatalogProviderError as exc:
        claude_task.cancel()
        try:
            await claude_task
        except asyncio.CancelledError:
            pass
        except Exception as resolve_exc:  # noqa: BLE001 - log secondary failure while returning 404
            logger.warning(
                "code_models_engine_resolve_failed reason=%s error=%s",
                type(resolve_exc).__name__,
                resolve_exc,
            )
        raise _error_http(
            404, "not_found", f"unknown provider: {exc.args[0]}", recoverable=False
        ) from exc
    claude = await claude_task
    providers = list(catalog.get("providers") or ())
    if not refresh and len(providers) > 1:
        # Probe slow providers (Copilot HTTPS, Claude CLI auth, Codex credentials) in parallel.
        parts = await asyncio.gather(
            *(
                asyncio.to_thread(
                    code_catalog,
                    {**catalog, "providers": [row]},
                    claude_engine=claude,
                    refresh=False,
                )
                for row in providers
            )
        )
        merged = [row for part in parts for row in (part.get("providers") or ())]
        return {**catalog, "providers": merged}
    return await asyncio.to_thread(code_catalog, catalog, claude_engine=claude, refresh=refresh)


async def _code_models_catalog(
    app: FastAPI, *, refresh: bool = False, provider: str = ""
) -> dict[str, Any]:
    cache = _read_caches(app)["models"]
    if not refresh and not provider:
        return await cache.get(
            lambda: _models_revision(app),
            lambda: _compute_code_models_catalog(app, refresh=False, provider=""),
        )
    result = await _compute_code_models_catalog(app, refresh=refresh, provider=provider)
    if not provider:
        cache.set(_models_revision(app), result)
    elif refresh:
        cache.invalidate()
    return result


async def warm_code_read_caches(app: FastAPI) -> None:
    """Populate Code engine and model catalog caches off the request critical path."""
    results = await asyncio.gather(
        _get_code_engines_cached(app),
        _code_models_catalog(app, refresh=False, provider=""),
        return_exceptions=True,
    )
    for name, outcome in zip(("code_engines", "code_models"), results, strict=True):
        if isinstance(outcome, BaseException) and not isinstance(outcome, asyncio.CancelledError):
            logger.warning(
                "code_read_warmup_failed cache=%s reason=%s error=%s",
                name,
                getattr(outcome, "reason", "") or type(outcome).__name__,
                outcome,
            )


def stop_code_read_caches(app: FastAPI) -> None:
    """Cancel any in-flight Code read-cache background refreshes on shutdown."""
    caches = getattr(app.state, "_code_read_caches", None)
    if isinstance(caches, dict):
        for cache in caches.values():
            cache.cancel()


def register_code_session_routes(app: FastAPI) -> None:
    """Register ``/v1/code`` engine and session lifecycle routes on ``app``."""

    @app.get("/v1/code/engines")
    async def get_code_engines() -> dict[str, Any]:
        return await _get_code_engines_cached(app)

    @app.get("/v1/code/models")
    async def get_code_models(refresh: bool = False, provider: str = "") -> dict[str, Any]:
        return await _code_models_catalog(app, refresh=refresh, provider=provider.strip())

    @app.post("/v1/code/sessions")
    async def create_code_session(req: CreateCodeSessionRequest) -> dict[str, Any]:
        return _session_payload(await create_code_thread(app, req))

    @app.post("/v1/code/sessions/{sid}/rewind")
    async def post_rewind(sid: str, req: RewindRequest) -> dict:
        sess = _get_code_session(app, sid)
        app.state.gact_deps.guard_direct_destructive_action(
            app,
            session_id=sid,
            workspace_id=sess.workspace_id,
            tool_name="gact.session.rewind",
            args=req.model_dump(),
            summary="Rewind the Code thread",
            reason="user_requested_session_rewind",
        )
        try:
            return await turn_ledger.rewind(app, sid, req.turn_id, req.mode)
        except (*turn_ledger.CHECKPOINT_ERRORS, CodeTerminalError) as exc:
            why = getattr(exc, "reason", "checkpoint_io_failed")
            raise _error_http(409, why, str(exc), getattr(exc, "details", None)) from exc

    @app.get("/v1/code/sessions")
    async def list_code_sessions(
        workspace_id: str | None = None, repo_root: str | None = None
    ) -> dict[str, Any]:
        sessions_out = []
        by_repo: dict[str, list[dict[str, Any]]] = {}
        for sess in app.state.sessions.select(
            PageQuery(workspace_id=workspace_id, kinds=frozenset({"code"}))
        ):
            if session_kind(sess) != "code":
                continue
            sess_repo = str(turn_ledger.code_meta(sess).get("repo_root") or "")
            if repo_root is not None and sess_repo != repo_root:
                continue
            item = _session_payload(sess)
            sessions_out.append(item)
            by_repo.setdefault(sess_repo, []).append(item)
        return {"sessions": sessions_out, "by_repo": by_repo}

    @app.get("/v1/code/sessions/{sid}/engine-sessions")
    async def get_code_engine_sessions(sid: str) -> dict[str, Any]:
        _get_code_session(app, sid)
        return await app.state.acp_supervisor.reconcile_sessions(sid)

    @app.post("/v1/code/sessions/{sid}/turns", response_model=None)
    async def post_code_turn(sid: str, req: CodeTurnRequest) -> dict[str, Any] | JSONResponse:
        sess = _get_code_session(app, sid)
        interactive = getattr(app.state, "code_interactive", None)
        if interactive is not None and interactive.is_open(sid):
            raise _error_http(
                409,
                "code_interactive_open",
                "This Code thread is open in an interactive terminal; close it before running a turn.",
                {"session_id": sid},
            )
        route = req.model_dump(include={"engine_id", "provider_id", "model_id"})
        images = admit_images(app, sess, req.images, **route)
        await join_off_loop(engine_state.name_from_first_message, app, sid, req.prompt)
        if not req.wait:
            task = app.state.acp_supervisor.start_turn(sid, req.prompt, **route, images=images)
            task.add_done_callback(
                lambda t: (
                    logger.warning(
                        "code_background_turn_failed session_id=%s reason=%s",
                        sid,
                        getattr(exc, "reason", "") or type(exc).__name__,
                    )
                    if not t.cancelled() and (exc := t.exception()) is not None
                    else None
                )
            )
            return JSONResponse(status_code=202, content={"accepted": True, "session_id": sid})
        try:
            res = await app.state.acp_supervisor.run_turn(sid, req.prompt, **route, images=images)
            return asdict(res)
        except ValueError as exc:
            raise _error_http(422, "validation_error", str(exc)) from exc

    @app.get("/v1/code/sessions/{sid}/live")
    async def get_code_live_turn(sid: str) -> dict[str, Any]:
        _get_code_session(app, sid)
        acp = getattr(app.state, "acp_supervisor", None)
        turn = getattr(acp._workers.get(sid) if acp else None, "turn", None)
        tl = (
            [{"type": f["type"], "payload": dict(f["payload"])} for f in turn.acc.timeline]
            if turn
            else []
        )
        return {
            "turn_id": turn.turn_id if turn else None,
            "timeline": tl,
            "cursor": str(app.state.bus.latest_event_id(sid)),
        }

    @app.post("/v1/code/sessions/{sid}/steer")
    async def post_code_steer(sid: str, req: CodeSteerRequest) -> dict[str, Any]:
        _get_code_session(app, sid)
        res = await app.state.acp_supervisor.steer(sid, req.text, input_id=req.input_id)
        if not res.accepted:
            raise _error_http(
                409,
                "steer_rejected",
                res.detail or "steer rejected",
                {"session_id": sid, "delivery": res.delivery},
            )
        out = {
            "accepted": res.accepted,
            "delivery": res.delivery,
            "detail": res.detail,
            "steer_id": res.steer_id,
        }
        return {**out, **({"input_id": res.input_id} if res.input_id else {})}

    @app.delete("/v1/code/sessions/{sid}/steers/{steer_id}")
    async def withdraw_code_steer(sid: str, steer_id: int) -> dict[str, Any]:
        _get_code_session(app, sid)
        await steering.withdraw(
            app.state.acp_supervisor._workers.get(sid), steer_id, _WITHDRAW_WINDOW_S
        )
        return {"session_id": sid, "steer_id": steer_id, "outcome": steering.WITHDRAWN}

    @app.post("/v1/code/sessions/{sid}/cancel")
    async def post_code_cancel(sid: str) -> dict[str, Any]:
        _get_code_session(app, sid)
        return {"session_id": sid, "cancelled": await app.state.acp_supervisor.cancel(sid)}

    @app.patch("/v1/code/sessions/{sid}/config")
    async def patch_code_config(sid: str, req: CodeConfigPatchRequest) -> dict[str, Any]:
        sess = _get_code_session(app, sid)
        if owned := sorted(set(req.engine_options or ()) & engine_model.CLIO_OWNED_OPTIONS):
            msg = f"CLIO sets {', '.join(owned)} itself; use model_id or approval_mode"
            raise _error_http(422, "engine_option_owned_by_clio", msg)
        cur, code = dict(getattr(sess, "model", None) or {}), turn_ledger.code_meta(sess)
        pairs = (
            (req.engine_id, code.get("engine_id")),
            (req.auth_mode, code.get("auth_mode")),
            (req.provider_id, cur.get("provider_id")),
            (req.model_id, cur.get("model_id")),
        )
        route_changing = any(v is not None and v != prev for v, prev in pairs)
        if req.engine_options and not route_changing:
            offered = {
                o["id"]: o
                for o in (code.get("engine_offered") or ())
                if isinstance(o, Mapping) and isinstance(o.get("id"), str) and o["id"]
            }
            for oid, val in req.engine_options.items():
                if isinstance(opt := offered.get(oid), Mapping):
                    allowed = [
                        v["value"]
                        for v in (opt.get("values") or ())
                        if isinstance(v, Mapping) and "value" in v
                    ]
                    if allowed and not any(v == val and type(v) is type(val) for v in allowed):
                        msg = f"engine does not offer {oid!r} value {val!r}; allowed: {', '.join(map(str, allowed))}"
                        raise _error_http(
                            422,
                            "engine_option_value_not_offered",
                            msg,
                            {"option_id": oid, "value": val, "allowed_values": allowed},
                        )
        model_validation = None
        if req.provider_id is not None or req.model_id is not None:
            provider = (req.provider_id or str(cur.get("provider_id") or "")).strip()
            model = (req.model_id or str(cur.get("model_id") or "")).strip()
            if provider and model:
                unv = {
                    "verified": False,
                    "provider_id": provider,
                    "model_id": model,
                    "reason": "provider_model_list_unavailable",
                }
                try:
                    view = await _code_models_catalog(app, provider=provider)
                except Exception as exc:  # noqa: BLE001 - catalog probe failure must not block PATCH
                    detail = str(getattr(exc, "detail", f"{type(exc).__name__}: {exc}"))
                    model_validation = {**unv, "detail": detail}
                else:
                    row = next(
                        (r for r in view.get("providers") or () if r.get("id") == provider), None
                    )
                    models = row.get("models") if row and row.get("health") == "ready" else None
                    offered_m = {
                        n
                        for m in models or ()
                        for n in (m.get("model_id"), *(m.get("aliases") or ()))
                        if isinstance(n, str) and n
                    }
                    if not offered_m:
                        detail = str(
                            (row or {}).get("failure")
                            or f"provider {provider!r} model list unavailable"
                        )
                        model_validation = {**unv, "detail": detail}
                    elif model not in offered_m:
                        d = {
                            "provider_id": provider,
                            "model_id": model,
                            "available_models": sorted(offered_m),
                        }
                        raise _error_http(
                            422, "model_not_offered", f"{provider!r} does not offer {model!r}", d
                        )
        sup = app.state.acp_supervisor
        interactive = getattr(app.state, "code_interactive", None)
        if interactive is not None and interactive.is_open(sid):
            raise _error_http(
                409,
                "code_interactive_open",
                "Close the interactive terminal before changing thread settings",
                {"session_id": sid},
            )
        with contextlib.nullcontext() if sup.is_active(sid) else locks.run_lock(sup.lock_dir, sid):
            await sup.update_config(
                sid,
                engine_id=req.engine_id,
                provider_id=req.provider_id,
                model_id=req.model_id,
                permission_mode=req.approval_mode,
                auth_mode=req.auth_mode,
                engine_options=req.engine_options,
            )
        if model_validation is not None:
            logger.warning("code_config_model_unverified session_id=%s %s", sid, model_validation)
            sup.note(sid, "code.config.model_unverified", model_validation)
        if req.budget_usd is not None or req.budget_tokens is not None:
            set_budget(app, sid, req.budget_usd, req.budget_tokens)
        updated = _get_code_session(app, sid)
        out = {"session": _session_payload(updated), "config": turn_ledger.code_meta(updated)}
        return {
            **out,
            **({"model_validation": model_validation} if model_validation is not None else {}),
        }

    @app.delete("/v1/code/sessions/{sid}")
    async def delete_code_session(
        sid: str, remove_worktree: bool = True, delete_branch: bool = True, discard: bool = False
    ) -> dict[str, Any]:
        sess = _get_code_session(app, sid)
        acp, terminals = (
            getattr(app.state, "acp_supervisor", None),
            getattr(app.state, "code_terminals", None),
        )
        async with acp.retiring(sid) if acp is not None else contextlib.nullcontext():
            if terminals is not None:
                await terminals.close(sid)
            await join_off_loop(threads.recover, app, sess)
            try:
                retired = await asyncio.to_thread(
                    retire_thread,
                    turn_ledger.code_meta(sess),
                    remove=remove_worktree,
                    delete_branch=delete_branch,
                    discard=discard,
                )
            except CodeGitError as exc:
                raise _map_code_git_error(exc) from exc
            try:
                await join_off_loop(threads.retire_checkpoints, app, sess)
                await asyncio.to_thread(delete_session_messages, app, sid)
            except TranscriptEraseError as exc:
                raise _error_http(
                    503, "transcript_erase_failed", str(exc), {"session_id": sid}
                ) from exc
            app.state.sessions.delete(sid)
            await join_off_loop(close_session_processes, app, sid)
        return {"session_id": sid, "deleted": True, **asdict(retired)}

    def tasks_owner() -> Any:
        if (acp_tasks := getattr(app.state, "acp_tasks", None)) is None:
            raise _error_http(503, "acp_unavailable", "ACP task owner is not installed")
        return acp_tasks

    @app.post("/v1/code/sessions/handoff")
    async def post_agent_to_code_handoff(req: AgentToCodeHandoffRequest) -> dict[str, Any]:
        task = CodeTask.model_validate(
            req.model_dump(exclude={"source_session_id", "engine_id", "start_turn"})
        )
        try:
            return await tasks_owner().handoff_agent_to_code(
                req.source_session_id, task, engine_id=req.engine_id, start_turn=req.start_turn
            )
        except CodeGitError as exc:
            raise _map_code_git_error(exc) from exc

    @app.post("/v1/code/sessions/{sid}/handoff")
    async def post_code_to_agent_handoff(
        sid: str, req: CodeToAgentHandoffRequest
    ) -> dict[str, Any]:
        _get_code_session(app, sid)
        try:
            return await tasks_owner().handoff_code_to_agent(
                sid, target_session_id=req.target_session_id, note=req.note
            )
        except CodeGitError as exc:
            raise _map_code_git_error(exc) from exc
        except SessionAgentUnavailable as exc:
            raise HTTPException(status_code=422, detail=agent_unavailable_envelope(exc)) from exc
