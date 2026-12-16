"""Exclusive server-PTY interactive leases for running fx's TUI on a Code thread."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from clio_agent.gact.acp import (
    bridge_mcp,
    engine_model,
    fx_adapter,
    locks,
    proxy_session,
    turn_ledger,
    worker,
)
from clio_agent.gact.acp import types as acp_types
from clio_agent.gact.acp.model_proxy import AcpModelProxy
from clio_agent.gact.code_terminal import CodeTerminal, CodeTerminalError, TerminalLaunch
from clio_agent.gact.session_records import PageQuery
from clio_agent.runtime.session_scratch import system_temp_roots

logger = logging.getLogger(__name__)
LEASE_METADATA_KEY = "interactive_lease"
BRIDGE_TOKEN_ENV = "CLIO_ACP_BRIDGE_TOKEN"


def _warn(event: str, reason: str, sid: str, exc: BaseException) -> None:
    logger.warning("%s reason=%s session_id=%s error=%r", event, reason, sid, exc)


def _usage(u: acp_types.AcpUsage) -> dict[str, Any]:
    return {k: getattr(u, k) for k in ("input_tokens", "output_tokens", "total_tokens", "cost_usd")}


def _record_usage(app: Any, sid: str, mref: str, d: acp_types.AcpUsage) -> None:
    if (d.total_tokens or d.cost_usd is not None) and (s := app.state.sessions.get(sid)):
        u = acp_types.merge_usage_by_model(getattr(s, "usage_by_model", None), mref, d)
        kw = {"add_tokens_input": d.input_tokens, "add_tokens_output": d.output_tokens}
        app.state.sessions.update(sid, add_cost_usd=d.cost_usd, usage_by_model=u, **kw)


def _stage_tui_mcp(fx_home: Path, srvs: list[dict[str, Any]]) -> tuple[dict[str, str], list[int]]:
    """Merge bridge, fleet and thread-profile MCP servers into ``fx_home/mcp.json``."""
    dest, entries, env_out, ports = fx_home / "mcp.json", dict[str, Any](), {}, []
    if dest.is_file():
        try:
            entries.update((json.loads(dest.read_text("utf-8")) or {}).get("mcp") or {})
        except (OSError, ValueError, AttributeError) as exc:
            _warn("code_interactive_mcp_read_failed", "mcp_json_unreadable", str(dest), exc)
    for srv in srvs:
        if not (name := str(srv.get("name") or "").strip()):
            continue
        if url := str(srv.get("url") or "").strip():
            hdrs, row = {}, {"type": "http", "url": url}
            for h in srv.get("headers") or ():
                k, v = str(h.get("name") or "").strip(), str(h.get("value") or "")
                if k.lower() == "authorization" and v.lower().startswith("bearer "):
                    env_out[BRIDGE_TOKEN_ENV] = v[7:].strip()
                    row["bearer_token_env"] = BRIDGE_TOKEN_ENV
                elif k:
                    hdrs[k] = v
            entries[name] = {**row, "headers": hdrs} if hdrs else row
            if (p := urlsplit(url)).port and (p.hostname or "").lower() in (
                "127.0.0.1",
                "localhost",
            ):
                ports.append(int(p.port))
        elif cmd := str(srv.get("command") or "").strip():
            entries[name] = {"type": "stdio", "command": cmd, "args": list(srv.get("args") or ())}
    if entries:
        dest.write_text(json.dumps({"mcp": entries}, indent=2) + "\n", encoding="utf-8")
    return env_out, ports


def _set_lease_meta(app: Any, sid: str, rec: dict[str, Any] | None) -> None:
    if not (sess := app.state.sessions.get(sid)):
        return
    meta = turn_ledger.code_meta(sess)
    if rec is not None:
        meta[LEASE_METADATA_KEY] = rec
    elif meta.pop(LEASE_METADATA_KEY, None) is None:
        return
    app.state.sessions.update(sid, metadata_patch={"code": meta})


@dataclass
class InteractiveLease:
    """Active server-PTY fx session; keeps ``fx_home``, ``cwd`` and ``acp_session_id`` for Stage 2."""

    record: dict[str, Any]
    session_id: str
    acp_session_id: str
    fx_home: Path
    cwd: str
    proxy: AcpModelProxy
    held_lock: contextlib.ExitStack
    exit_code: int | None = None

    def wire(self, term: CodeTerminal | None = None) -> dict[str, Any]:
        path = f"/v1/sessions/{self.session_id}/terminal/stream?lease_id={self.record['lease_id']}"
        out = {**self.record, "session_id": self.session_id, "acp_session_id": self.acp_session_id}
        return {**out, "stream_path": path, **({"terminal": term.info()} if term else {})}


class CodeInteractiveOwner:
    """Owns exclusive interactive fx PTY leases for one GACT app."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._leases: dict[str, InteractiveLease] = {}

    def get(self, sid: str) -> InteractiveLease | None:
        return self._leases.get(sid)

    def is_open(self, sid: str) -> bool:
        return sid in self._leases

    def terminal_for(self, sid: str, lease_id: str) -> CodeTerminal | None:
        lease = self._leases.get(sid)
        if not lease or lease.record["lease_id"] != lease_id:
            return None
        return self.app.state.code_terminals.get(f"{sid}:interactive")

    async def open(
        self,
        sid: str,
        *,
        who: str = "",
        cols: int = 80,
        rows: int = 24,
        provider_id: str | None = None,
        model_id: str | None = None,
    ) -> tuple[InteractiveLease, CodeTerminal]:
        """Acquire an exclusive interactive lease and launch a fenced fx PTY."""
        err, app = acp_types.AcpError, self.app
        sup, terms = app.state.acp_supervisor, app.state.code_terminals
        if sys.platform == "win32":
            raise err("Interactive terminals need a POSIX PTY", reason="terminal_unsupported")
        if sid in self._leases:
            raise err("Thread already open in terminal.", reason="code_interactive_open")
        sess = turn_ledger.require_session(app, sid)
        for bad, why in (
            (bool((sess.metadata or {}).get("code_rewind_pending")), "checkpoint_recovering"),
            (sid in sup._retiring, "code_session_retiring"),
            (sup.is_active(sid), "code_turn_running"),
        ):
            if bad:
                raise err(why.replace("_", " "), reason=why)
        held = contextlib.ExitStack()
        held.enter_context(locks.run_lock(sup.lock_dir, sid))
        proxy: AcpModelProxy | None = None
        tkey = f"{sid}:interactive"
        try:
            await sup.release_idle(sid, reason="interactive_lease")
            plan = worker.resolve_launch(app, sess, "fx", provider_id, model_id)
            if plan.target.mode != "local":
                raise err("Local fx required", reason="interactive_requires_local_fx")
            if plan.auth_mode != "proxy":
                raise err("Proxy auth required", reason="interactive_requires_proxy_auth")
            assert plan.status.resolved_binary is not None
            prov_id, mod_id = plan.route
            on_use = lambda m, d: _record_usage(app, sid, m, d)  # noqa: E731
            proxy, route = await proxy_session.open_session_proxy(
                app, sess, prov_id, mod_id, on_usage=on_use
            )
            srvs: list[dict[str, Any]] = []
            if sup._enable_bridge_mcp:
                srvs = await bridge_mcp.attach_bridge(app, sid, "proxy", "local")
            bport = bridge_mcp.bridge_port(app) if srvs else 0
            facts = await asyncio.to_thread(engine_model.model_facts, *plan.route, route.api_base)
            prof = plan.meta.get("fx_profile", {})
            fx_home, fx_env = fx_adapter.prepare_fx_home(
                sup.instance_home,
                sid,
                proxy_url=proxy.base_url,
                proxy_token_env=worker.PROXY_TOKEN_ENV,
                model_id=mod_id,
                protocol=route.protocol,
                model_metadata=fx_adapter.model_metadata(facts, route.protocol),
                bridge_questions=False,
                workspaces=prof.get("workspaces") if isinstance(prof, Mapping) else None,
            )
            names = fx_adapter.approved_profile_mcp_names(plan.meta)
            _, miss, p_ports = await asyncio.to_thread(
                fx_adapter.stage_profile_mcp_servers, fx_home, names
            )
            if miss:
                ev = {"reason": "profile_mcp_server_not_found", "servers": list(miss)}
                turn_ledger.publish_code_event(app, sid, "code.mcp.profile_skipped", ev)
            prof_srvs = fx_adapter.approved_servers(prof) if isinstance(prof, Mapping) else []
            mcp_env, s_ports = await asyncio.to_thread(_stage_tui_mcp, fx_home, [*srvs, *prof_srvs])
            acp_sid = str(plan.meta.get("acp_session_id") or "").strip()
            env = {**fx_env, **mcp_env, "PYTHONDONTWRITEBYTECODE": "1"}
            env[worker.PROXY_TOKEN_ENV] = proxy.token
            raw_p = (proxy.port, *([bport] if bport else ()), *p_ports, *s_ports)
            ports = tuple(dict.fromkeys(raw_p))
            fx_args = ("--resume", acp_sid) if acp_sid else ()
            roots = (fx_home, *system_temp_roots())
            on_exit = lambda t: self._release(sid, reason="process_exited", exit_code=t.exit_code)  # noqa: E731
            launch = TerminalLaunch(
                plan.status.resolved_binary, fx_args, env, roots, ports, "fx", on_exit
            )
            try:
                term = await terms.open(tkey, plan.cwd, cols=cols, rows=rows, launch=launch)
            except CodeTerminalError as exc:
                raise err(str(exc), reason=exc.reason) from exc
            who_v = who.strip() or os.environ.get("USER") or "cli"
            rec: dict[str, Any] = {"lease_id": f"ilease_{uuid.uuid4().hex[:12]}", "who": who_v}
            rec.update(since=turn_ledger.utcnow_iso(), pid=term.process.pid)
            lease = InteractiveLease(rec, sid, acp_sid, fx_home, plan.cwd, proxy, held)
            self._leases[sid] = lease
            _set_lease_meta(app, sid, rec)
            ev = {**rec, "acp_session_id": acp_sid}
            turn_ledger.publish_code_event(app, sid, "code.interactive.opened", ev)
            return lease, term
        except BaseException:
            await self._teardown(sid, proxy, held, "code_interactive_rollback_failed", True)
            raise

    async def _teardown(
        self, sid: str, proxy: AcpModelProxy | None, held: contextlib.ExitStack, ev: str, stop: bool
    ) -> None:
        tkey, terms = f"{sid}:interactive", self.app.state.code_terminals
        steps: list[tuple[str, Any]] = (
            [("terminal_close_failed", terms.close(tkey))] if stop else []
        )
        if proxy is not None:
            steps.append(("proxy_close_failed", proxy.aclose()))
        try:
            for why, coro in steps:
                try:
                    await coro
                except (OSError, RuntimeError) as exc:
                    _warn(ev, why, sid, exc)
            bridge_mcp.release_bridge(self.app, sid)
            _set_lease_meta(self.app, sid, None)
        finally:
            held.close()
            if not stop and (t := terms.get(tkey)) and not t.running:
                await terms.close(tkey)

    async def close(self, sid: str, *, reason: str = "closed") -> dict[str, Any]:
        """End an open interactive lease, stop its PTY process, and roll up usage."""
        if (lease := self._leases.get(sid)) is None:
            return {"session_id": sid, "closed": False, "lease_id": None}
        await self.app.state.code_terminals.close(f"{sid}:interactive")
        await self._release(sid, reason=reason)
        lid = lease.record["lease_id"]
        out: dict[str, Any] = {"session_id": sid, "closed": True, "lease_id": lid}
        return {**out, "exit_code": lease.exit_code, "usage": _usage(lease.proxy.usage)}

    async def _release(self, sid: str, *, reason: str, exit_code: int | None = None) -> None:
        if (lease := self._leases.pop(sid, None)) is None:
            return
        lease.exit_code = lease.exit_code if exit_code is None else exit_code
        await self._teardown(
            sid, lease.proxy, lease.held_lock, "code_interactive_release_degraded", False
        )
        ev = {"lease_id": lease.record["lease_id"], "reason": reason, "exit_code": lease.exit_code}
        ev.update(acp_session_id=lease.acp_session_id, usage=_usage(lease.proxy.usage))
        turn_ledger.publish_code_event(self.app, sid, "code.interactive.closed", ev)

    async def shutdown(self) -> None:
        for sid in list(self._leases):
            try:
                await self.close(sid, reason="server_shutdown")
            except (acp_types.AcpError, OSError, RuntimeError) as exc:
                _warn("code_interactive_shutdown_failed", "close_failed", sid, exc)


def reconcile_stale_leases(app: Any) -> int:
    """Clear ``metadata.code.interactive_lease`` markers left by a previous server process."""
    cleared = 0
    for s in app.state.sessions.select(PageQuery(kinds=frozenset({"code"}))):
        if (meta := turn_ledger.code_meta(s)).pop(LEASE_METADATA_KEY, None) is not None:
            app.state.sessions.update(s.id, metadata_patch={"code": meta})
            cleared += 1
    return cleared


__all__ = ["CodeInteractiveOwner", "reconcile_stale_leases"]
