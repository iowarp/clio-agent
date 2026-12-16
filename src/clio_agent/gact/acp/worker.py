"""One ACP worker process: its handle, environment, ACP session, reconciliation and engine mode."""

from __future__ import annotations

import asyncio
import logging
import math
import socket
import threading
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio_agent import __version__, conf, paths
from clio_agent.gact.acp import (
    bridge_mcp,
    engine_model,
    engine_state,
    engines,
    fx_adapter,
    permission_relay,
    proxy_session,
    steering,
    turn_ledger,
    wsl_discovery,
)
from clio_agent.gact.acp import transport_routing as tr
from clio_agent.gact.acp import types as acp_types
from clio_agent.gact.acp.jsonrpc_client import AcpJsonRpcClient
from clio_agent.gact.acp.model_proxy import AcpModelProxy
from clio_agent.gact.acp.types import AcpEngineSession, AcpError, AcpSessionReconciliation, AuthMode
from clio_agent.gact.code_git import commit_fence
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.runtime.session_scratch import system_temp_roots

logger = logging.getLogger(__name__)
PROXY_TOKEN_ENV = "CLIO_ACP_PROXY_TOKEN"


async def _relay_elicitation(app: Any, sid: str, params: Any, handle: AcpWorkerHandle) -> Any:
    from clio_agent.gact.acp import bridge_questions  # noqa: PLC0415

    return await bridge_questions.relay_elicitation(
        app, sid, params, handle.waits, handle.pending_elicitations
    )


async def _complete_elicitation(app: Any, handle: AcpWorkerHandle, params: Any) -> None:
    from clio_agent.gact.acp import bridge_questions  # noqa: PLC0415

    await bridge_questions.complete_elicitation(app, handle, params)


_INVALID_PARAMS = -32602
_METHOD_NOT_FOUND = -32601
_AUTH_REQUIRED = -32000
_LIFECYCLE_RPC_TIMEOUT_S = 10.0
_LIST_PAGES = 20
_INIT_PARAMS = {
    "protocolVersion": 1,
    "clientInfo": {"name": "clio-agent", "version": __version__},
    "clientCapabilities": steering.CLIENT_CAPABILITIES,
}


@dataclass
class AcpWorkerHandle:
    """Live subprocess, optional loopback proxy and turn routing for one CLIO session."""

    session_id: str
    engine_spec: acp_types.AcpEngineSpec
    auth_mode: AuthMode
    provider_id: str
    model_id: str
    cwd: str
    client: AcpJsonRpcClient | None = None
    proxy: AcpModelProxy | None = None
    acp_session_id: str = ""
    loop: asyncio.AbstractEventLoop | None = None
    mcp_servers: list[dict[str, Any]] = field(default_factory=list)
    steer_style: str = steering.STYLE_NONE
    session_result: Any = None
    turn: turn_ledger.OpenTurn | None = None
    opening: asyncio.Event | None = None
    pending: dict[int, steering.PendingSteer] = field(default_factory=dict)
    resend: list[str] = field(default_factory=list)
    user_cancelled: bool = False
    stop_forced: bool = False
    busy: bool = False
    waits: dict[threading.Event, str] = field(default_factory=dict)
    pending_elicitations: dict[str, str] = field(default_factory=dict)
    loading: bool = False
    replayed_updates: int = 0
    replayed_images: list[dict[str, Any]] = field(default_factory=list)
    idle_timer: asyncio.TimerHandle | None = None
    notes: list[dict[str, Any]] = field(default_factory=list)
    pending_options: dict[str, Any] = field(default_factory=dict)
    profile_mcp_enabled: bool = False
    supports_session_list: bool = False
    reconciliation: AcpSessionReconciliation | None = None
    checkpoint_binary: Path | None = None
    owns_local_worktree: bool = False
    preparing_rewind: bool = False

    @property
    def running(self) -> bool:
        return self.client is not None and self.client.is_running

    @property
    def active(self) -> bool:
        return bool(self.busy or self.turn or self.pending or self.resend or self.waits)


@dataclass(frozen=True)
class LaunchPlan:
    meta: dict[str, Any]
    status: acp_types.AcpEngineStatus
    auth_mode: AuthMode
    route: tuple[str, str]
    switched: str
    cwd: str
    target: tr.AcpTransportTarget


def resolve_instance_home(app: Any, instance_home: Path | None) -> Path:
    state = getattr(app, "state", None)
    if (raw := instance_home or getattr(state, "instance_home", None)) is not None:
        return Path(raw)
    sessions_path = getattr(getattr(state, "sessions", None), "_path", None)
    return Path(sessions_path).parent if sessions_path else paths.user_state_dir()


def idle_timeout_s() -> float:
    """Seconds an idle ACP worker stays alive before release; 0 disables idle release."""
    value = conf.resolve(
        "code.acp.idle_timeout_s",
        env="CLIO_ACP_IDLE_TIMEOUT_S",
        default=600.0,
        cast=conf.as_float,
    )
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"code.acp.idle_timeout_s must be non-negative, not {value}")
    return value


def _rpc_code(exc: AcpError) -> Any:
    return (
        exc.details["error"].get("code") if isinstance(exc.details.get("error"), Mapping) else None
    )


def resolve_launch(
    app: Any,
    session: Any,
    engine_id: str | None = None,
    provider_id: str | None = None,
    model_id: str | None = None,
    auth_mode: AuthMode | None = None,
    *,
    checkpoint: str | None = None,
) -> LaunchPlan:
    meta = turn_ledger.code_meta(session)
    if checkpoint is not None:
        meta = {**meta, "acp_session_id": checkpoint}
    prov, mod = provider_id or "", model_id or ""
    chosen_prov, _ = engines.resolve_acp_model_route(
        app, session, provider_id=prov, model_id=mod, auth_mode="native"
    )
    chosen = engines.choose_engine(meta, chosen_prov, engine_id or "")
    status = engines.resolve_engine(chosen)
    if not status.available or status.resolved_binary is None:
        msg = status.unavailable_reason or f"engine {chosen!r} unavailable"
        raise AcpError(
            msg,
            reason="engine_unavailable",
            engine_id=chosen,
            cause=status.reason_code,
            fix=status.fix,
        )
    switched = ""
    if str(meta.get("engine_id") or "") not in ("", status.spec.id):
        switched = str(meta["engine_id"]) if meta.get("acp_session_id") else ""
        meta = {**meta, "acp_session_id": "", "auth_mode": None}
    auth: AuthMode = auth_mode or meta.get("auth_mode") or status.spec.auth_mode
    route = engines.resolve_acp_model_route(
        app, session, provider_id=prov, model_id=mod, auth_mode=auth
    )
    cwd, raw_t = turn_ledger.resolve_cwd(meta), meta.get("transport")
    raw_map = raw_t if isinstance(raw_t, Mapping) else None
    target = tr.parse_transport_target(raw_map, engine_id=status.spec.id, route=status.route)
    if target.mode == "local" and not Path(cwd).is_dir():
        msg = f"this Code thread's folder no longer exists on disk: {cwd}"
        raise AcpError(msg, reason="code_worktree_missing", path=cwd)
    return LaunchPlan(meta, status, auth, route, switched, cwd, target)


async def launch_worker(
    app: Any,
    instance_home: Path,
    session: Any,
    plan: LaunchPlan,
    note: fx_adapter.Note,
    *,
    confine: bool,
    enable_bridge_mcp: bool,
    preparing_rewind: bool = False,
) -> tuple[AcpWorkerHandle, dict[str, Any] | None, bool]:
    spec, auth_mode, (provider_id, model_id), cwd, target = (
        plan.status.spec,
        plan.auth_mode,
        plan.route,
        plan.cwd,
        plan.target,
    )
    sid, local = str(getattr(session, "id", "") or ""), target.mode == "local"
    assert plan.status.resolved_binary is not None
    engine_homes = engines.native_write_roots(spec)
    for home in engine_homes:
        home.mkdir(parents=True, exist_ok=True)
    fence = await asyncio.to_thread(commit_fence, Path(cwd)) if local else None
    env: dict[str, str] = {
        **dict(spec.env_overlay),
        **(fence.env if fence else {}),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    write_roots: list[Path] = [
        Path(cwd),
        paths.workspace_cache_dir(cwd),
        *engine_homes,
        *(fence.roots if fence else ()),
    ]
    proxy: AcpModelProxy | None = None
    allow_ports: tuple[int, ...] = ()
    forwards: tuple[tuple[int, int], ...] = ()
    mirror_files: list[Path] = []
    mcp_servers: list[dict[str, Any]] = []
    model_facts: dict[str, Any] | None = None
    profile_mcp = False
    try:
        if enable_bridge_mcp and spec.id == "fx":
            mcp_servers = await bridge_mcp.attach_bridge(app, sid, auth_mode, target.mode)
            if mcp_servers:
                allow_ports = (bridge_mcp.bridge_port(app),)
        approved = fx_adapter.approved_profile_mcp_names(plan.meta) if spec.id == "fx" else ()
        if auth_mode == "proxy":
            proxy, proxy_route = await proxy_session.open_session_proxy(
                app, session, provider_id, model_id
            )
            allow_ports = (proxy.port, *allow_ports)
            proxy_url, forwards = tr.engine_proxy_endpoint(target, proxy.base_url)
            if spec.id != "fx":
                msg = f"engine {spec.id!r} has no setting that points it at the CLIO model proxy; use the engine's own sign-in"
                raise AcpError(msg, reason="engine_proxy_unsupported", engine_id=spec.id)
            facts = await asyncio.to_thread(
                engine_model.model_facts, provider_id, model_id, proxy_route.api_base
            )
            model_facts = engine_model.facts_frame(facts)
            profile = plan.meta.get("fx_profile", {}) if local else {}
            state_home = await asyncio.to_thread(
                wsl_discovery.engine_state_home, instance_home, target
            )
            meta_fx = fx_adapter.model_metadata(facts, proxy_route.protocol)
            fx_home, fx_env = fx_adapter.prepare_fx_home(
                state_home,
                sid,
                proxy_url=proxy_url,
                proxy_token_env=PROXY_TOKEN_ENV,
                model_id=model_id,
                protocol=proxy_route.protocol,
                model_metadata=meta_fx,
                bridge_questions=bool(mcp_servers),
                workspaces=profile.get("workspaces"),
            )
            staged, missing, mcp_ports = await asyncio.to_thread(
                fx_adapter.stage_profile_mcp_servers, fx_home, approved
            )
            profile_mcp, allow_ports = bool(staged), (*allow_ports, *mcp_ports)
            if missing:
                payload = {"reason": "profile_mcp_server_not_found", "servers": list(missing)}
                turn_ledger.publish_code_event(app, sid, "code.mcp.profile_skipped", payload)
            mcp_servers.extend(fx_adapter.approved_servers(profile))
            env.update({**fx_env, PROXY_TOKEN_ENV: proxy.token})
            write_roots.extend([fx_home, *system_temp_roots()])
            mirror_files = sorted(fx_home.glob("*.json"))
        elif approved:
            payload = {"reason": "profile_mcp_requires_isolated_home", "servers": list(approved)}
            turn_ledger.publish_code_event(app, sid, "code.mcp.profile_skipped", payload)
    except BaseException:
        if mcp_servers:
            bridge_mcp.release_bridge(app, sid)
        if proxy is not None:
            await proxy.aclose()
        raise
    handle = AcpWorkerHandle(
        sid,
        spec,
        auth_mode,
        provider_id,
        model_id,
        tr.engine_cwd(cwd, target),
        proxy=proxy,
        loop=asyncio.get_running_loop(),
        mcp_servers=tr.engine_mcp_servers(mcp_servers, target),
        profile_mcp_enabled=profile_mcp,
        preparing_rewind=preparing_rewind,
        owns_local_worktree=bool(plan.meta.get("owns_worktree")) and local,
        checkpoint_binary=fx_adapter.fork_binary(
            spec.id, auth_mode, target.mode, plan.status.resolved_binary
        ),
    )
    engine_args = spec.args
    if spec.loopback_port_flag and local:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            own_port = int(probe.getsockname()[1])
        engine_args, allow_ports = (
            (*engine_args, spec.loopback_port_flag, str(own_port)),
            (*allow_ports, own_port),
        )
    exec_cmd, exec_args, exec_cwd = tr.build_transport_command(
        plan.status.resolved_binary,
        engine_args,
        cwd=cwd,
        env=env,
        target=target,
        secret_env=(PROXY_TOKEN_ENV,),
        forward_ports=forwards,
        mirror_files=mirror_files,
    )

    async def guarded(what: str, step: Awaitable[None]) -> None:
        try:
            await step
        except Exception as exc:  # noqa: BLE001 - a store failure must not stop the reader
            logger.exception("acp_%s_routing_failed session=%s", what, sid)
            payload = {"reason": f"{what}_routing_failed", "detail": f"{type(exc).__name__}: {exc}"}
            turn_ledger.publish_code_event(app, sid, "code.worker.error", payload)

    async def on_update(params: dict[str, Any]) -> None:
        if handle.preparing_rewind:
            return
        if handle.loading and not engine_model.describes_session(params):
            handle.replayed_updates += 1
            if img := engine_model.replayed_image(params):
                handle.replayed_images.append(img)
                turn_ledger.publish_code_event(app, sid, "code.session.replayed_image", img)
            return
        await guarded("update", steering.route_update(app, handle, params))

    handle.client = AcpJsonRpcClient(
        exec_cmd,
        exec_args,
        cwd=exec_cwd,
        env=tr.transport_env(env, target),
        stdin_preamble=tr.transport_stdin_preamble(env, target, (PROXY_TOKEN_ENV,)),
        write_roots=write_roots,
        confine=confine and local,
        allow_connect_ports=allow_ports,
        on_update=on_update,
        notifications=fx_adapter.hook_notifications(handle, note),
        on_permission=lambda p: permission_relay.relay_acp_permission(app, sid, p, handle.waits),
        on_elicitation=lambda p: _relay_elicitation(app, sid, p, handle),
        on_elicitation_complete=lambda p: _complete_elicitation(app, handle, p),
        on_response=lambda rid, msg: guarded(
            "response", steering.route_response(app, handle, rid, msg)
        ),
    )
    try:
        await handle.client.start()
        resumed = await open_acp_session(app, handle, plan.meta)
        await engine_model.apply_engine_settings(app, handle, plan.meta.get("engine_options"))
    except BaseException:
        await close_worker(handle)
        raise
    return handle, model_facts, resumed


async def list_engine_sessions(client: AcpJsonRpcClient) -> tuple[list[AcpEngineSession], bool]:
    params: dict[str, Any] = {}
    found: list[AcpEngineSession] = []
    for _ in range(_LIST_PAGES):
        page = acp_types.as_mapping(await client.request("session/list", params))
        sessions = page.get("sessions")
        found.extend(
            AcpEngineSession(
                session_id=sid,
                cwd=str(r.get("cwd") or ""),
                title=str(r.get("title") or ""),
                updated_at=str(r.get("updatedAt") or ""),
            )
            for r in (sessions if isinstance(sessions, list) else ())
            if isinstance(r, Mapping) and (sid := str(r.get("sessionId") or ""))
        )
        if not page.get("nextCursor"):
            return found, True
        params = {"cursor": page["nextCursor"]}
    return found, False


async def reconcile_engine_sessions(
    app: Any,
    handle: AcpWorkerHandle,
    listed: list[AcpEngineSession],
    complete: bool,
    *,
    held_session_id: str = "",
) -> AcpSessionReconciliation:
    """Compare ``session/list`` against CLIO's held Code threads and surface untracked sessions."""
    from clio_agent.gact.code_git import threads  # noqa: PLC0415
    from clio_agent.gact.session_records import PageQuery  # noqa: PLC0415

    target = held_session_id or handle.acp_session_id
    held_ids = {target} if target else set()
    if (sessions := getattr(getattr(app, "state", None), "sessions", None)) is not None and hasattr(
        sessions, "select"
    ):
        for sess in sessions.select(PageQuery(archived=None, kinds=frozenset({"code"}))):
            if aid := str(turn_ledger.code_meta(sess).get("acp_session_id") or "").strip():
                held_ids.add(aid)
            points = (getattr(sess, "metadata", None) or {}).get(threads.POINTS)
            if isinstance(points, Mapping):
                for point in points.values():
                    if isinstance(point, Mapping) and (
                        fid := str(point.get("fork_id") or "").strip()
                    ):
                        held_ids.add(fid)
    held_present = (
        None
        if not target
        else (
            True if any(r.session_id == target for r in listed) else (False if complete else None)
        )
    )
    untracked = tuple(r for r in listed if r.session_id not in held_ids)
    rec = AcpSessionReconciliation(target, held_present, untracked, complete)
    handle.reconciliation = rec
    await join_off_loop(engine_state.put, app, handle.session_id, reconciliation=rec.to_wire())
    if untracked:
        turn_ledger.publish_code_event(
            app, handle.session_id, "code.session.reconciled", rec.to_wire()
        )
    return rec


async def reconcile_sessions(
    app: Any, handle: AcpWorkerHandle | None, session_id: str
) -> dict[str, Any]:
    """Return live, cached, or unavailable engine ``session/list`` reconciliation state."""
    session = turn_ledger.require_session(app, session_id)
    if handle and handle.running and handle.client and handle.supports_session_list:
        rows, complete = await list_engine_sessions(handle.client)
        return {
            "source": "live",
            **(await reconcile_engine_sessions(app, handle, rows, complete)).to_wire(),
        }
    if isinstance(kept := engine_state.state_of(session).get("reconciliation"), Mapping):
        return {"source": "cached", **dict(kept)}
    return {
        "source": "unavailable",
        "reason": "engine_list_unsupported" if handle and handle.running else "worker_not_running",
        **AcpSessionReconciliation(
            str(turn_ledger.code_meta(session).get("acp_session_id") or ""), complete=False
        ).to_wire(),
    }


async def open_acp_session(app: Any, handle: AcpWorkerHandle, code_meta: Mapping[str, Any]) -> bool:
    """Initialize the engine, then reopen the saved ACP session or create one."""
    assert (client := handle.client) is not None
    init = await client.request("initialize", _INIT_PARAMS)
    caps = acp_types.as_mapping(acp_types.as_mapping(init).get("agentCapabilities"))
    offered = acp_types.as_mapping(caps.get("sessionCapabilities"))
    handle.steer_style, handle.supports_session_list = (
        steering.detect_style(init),
        "list" in offered,
    )
    extra: dict[str, Any] = {
        "mcpServers": handle.mcp_servers,
        **(
            fx_adapter.session_meta(profile_mcp=handle.profile_mcp_enabled)
            if handle.engine_spec.id == "fx"
            else {}
        ),
    }
    saved = str(code_meta.get("acp_session_id") or "").strip()
    try:
        if saved and await _reopen(app, handle, caps, offered, saved, extra, code_meta):
            return True
        if saved and handle.preparing_rewind:
            raise AcpError(
                "Engine cannot load this checkpoint", reason="checkpoint_load_unsupported"
            )
        if handle.engine_spec.id == "fx":
            extra.update(fx_adapter.system_prompt(code_meta))
        created = await client.request("session/new", {"cwd": handle.cwd, **extra})
    except AcpError as exc:
        if _rpc_code(exc) == _AUTH_REQUIRED:
            eid = handle.engine_spec.id
            raise AcpError(
                f"engine {eid!r} needs a login of its own before CLIO can start it: {exc}",
                reason="engine_auth_required",
                engine_id=eid,
            ) from exc
        raise
    if not (acp_sid := str(acp_types.as_mapping(created).get("sessionId") or "")):
        raise AcpError(
            "ACP agent returned empty sessionId from session/new", reason="invalid_session_id"
        )
    handle.acp_session_id, handle.session_result = acp_sid, created
    return False


async def _reopen(
    app: Any,
    handle: AcpWorkerHandle,
    caps: Mapping[str, Any],
    offered: Mapping[str, Any],
    saved: str,
    extra: Mapping[str, Any],
    code_meta: Mapping[str, Any],
) -> bool:
    assert (client := handle.client) is not None

    def fail(reason: str, detail: str = "") -> bool:
        logger.info(
            "acp_session_reopen_failed session=%s acp=%s reason=%s",
            handle.session_id,
            saved,
            reason,
        )
        payload = turn_ledger.tool_presentation.with_notice(
            "code.worker.resume_failed",
            {"acp_session_id": saved, "reason": reason, "detail": detail},
        )
        turn_ledger.publish_code_event(app, handle.session_id, "code.worker.resume_failed", payload)
        handle.notes.append({"type": "code.worker.resume_failed", "payload": payload})
        return False

    method = "session/resume" if "resume" in offered else "session/load"
    if method == "session/load" and caps.get("loadSession") is not True:
        return fail("engine_cannot_reopen")
    listed_present: bool | None = None
    if "list" in offered:
        rows, complete = await list_engine_sessions(client)
        if (
            listed_present := (
                await reconcile_engine_sessions(app, handle, rows, complete, held_session_id=saved)
            ).held_present
        ) is False:
            return fail("acp_session_not_listed")
    handle.loading = method == "session/load"
    try:
        reopened = await client.request(method, {"sessionId": saved, "cwd": handle.cwd, **extra})
    except AcpError as exc:
        not_found = _rpc_code(exc) in (-32004, _INVALID_PARAMS) or any(
            n in str(exc).lower()
            for n in ("session not found", "unknown session", "no such session")
        )
        if handle.preparing_rewind or listed_present or not not_found:
            raise
        return fail("acp_session_not_found", str(exc))
    finally:
        handle.loading = False
    if handle.replayed_images:
        await turn_ledger.record_replayed_images(app, handle.session_id, handle.replayed_images)
    handle.acp_session_id = saved
    handle.session_result = engine_model.with_kept_options(app, handle, reopened, code_meta)
    return True


def arm_idle_timer(handle: AcpWorkerHandle, release: Any) -> None:
    cancel_idle_timer(handle)
    if (timeout := idle_timeout_s()) > 0 and (loop := handle.loop) is not None:
        handle.idle_timer = loop.call_later(
            timeout, lambda: loop.create_task(release(handle.session_id, "idle_timeout"))
        )


def cancel_idle_timer(handle: AcpWorkerHandle) -> None:
    if handle.idle_timer is not None:
        handle.idle_timer.cancel()
        handle.idle_timer = None


def cancel_waits(handle: AcpWorkerHandle, reason: str) -> int:
    for flag in list(handle.waits):
        handle.waits[flag] = handle.waits[flag] or reason
        flag.set()
    return len(handle.waits)


async def close_acp_session(
    app: Any, handle: AcpWorkerHandle, *, reason: str = "archived"
) -> dict[str, Any]:
    acp_sid = handle.acp_session_id
    if not handle.running or handle.client is None or not acp_sid:
        return {"method": "session/close", "closed": False, "reason": "worker_not_running"}
    try:
        await handle.client.request(
            "session/close", {"sessionId": acp_sid}, timeout=_LIFECYCLE_RPC_TIMEOUT_S
        )
    except AcpError as exc:
        err = (
            "session_close_unsupported"
            if _rpc_code(exc) == _METHOD_NOT_FOUND
            else "session_close_failed"
        )
        logger.warning(
            "acp_session_close_failed session=%s acp=%s reason=%s error=%s",
            handle.session_id,
            acp_sid,
            err,
            exc,
        )
        payload = {
            "method": "session/close",
            "closed": False,
            "acp_session_id": acp_sid,
            "reason": err,
            "detail": str(exc),
        }
    else:
        payload = {
            "method": "session/close",
            "closed": True,
            "acp_session_id": acp_sid,
            "reason": reason,
        }
    turn_ledger.publish_code_event(app, handle.session_id, "code.session.closed", payload)
    return payload


remove_fx_home = fx_adapter.remove_fx_home


async def close_worker(handle: AcpWorkerHandle) -> None:
    cancel_idle_timer(handle)
    cancel_waits(handle, "worker_closed" if handle.running else "engine_exited")
    if handle.client is not None:
        await handle.client.close()
    if handle.proxy is not None:
        await handle.proxy.aclose()
