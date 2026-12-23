"""Runtime coordinator for plugin-declared external agents (ACP & A2A).

CLIO core never imports any specific coding agent package. Every external agent
is discovered from installed plugins declaring ``ai.iowarp.clio.external_agent``,
instantiated through :data:`_PROTOCOL_REGISTRY`, and driven through the same
``Conversations.run_segment`` lifecycle as native CLIO turns.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
from collections.abc import Collection, Mapping
from functools import partial
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from clio_agent import paths
from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.conversation_assignments import ConversationOutcome
from clio_agent.gact.events import Event
from clio_agent.gact.external_agents.a2a import A2aExternalAgent
from clio_agent.gact.external_agents.acp import AcpExternalAgent
from clio_agent.gact.external_agents.availability import (
    check_plugin_availability_sync,
    declaration_from_plugin,
)
from clio_agent.gact.external_agents.mcp_bridge import ExternalMcpBridge
from clio_agent.gact.external_agents.permission_relay import relay_permission
from clio_agent.gact.external_agents.types import (
    ExternalAgent,
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentSettingsState,
    ExternalAgentTurnOutcome,
    as_mapping,
)
from clio_agent.gact.native_work import now
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.parts import Part
from clio_agent.gact.session_store import _append_session_message
from clio_agent.gact.types import ErrorInfo, Message

logger = logging.getLogger(__name__)

EXTERNAL_AGENT_METADATA_KEY = "external_agent"

_PROTOCOL_REGISTRY: dict[str, type[ExternalAgent]] = {
    "acp": AcpExternalAgent,
    "a2a": A2aExternalAgent,
}


def register_external_agent_protocol(protocol: str, cls: type[ExternalAgent]) -> None:
    """Register an additional external-agent protocol adapter."""
    _PROTOCOL_REGISTRY[protocol.strip().lower()] = cls


class ExternalAgentManager:
    """Owns external-agent instances, session bindings, and turn execution."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._agents: dict[str, ExternalAgent] = {}
        self._declarations: dict[str, ExternalAgentDeclaration] = {}
        self._proxy_leases: dict[str, Any] = {}
        self._mcp_bridge: ExternalMcpBridge | None = None
        self._mcp_tokens: dict[str, str] = {}
        self._lock = asyncio.Lock()

    def discover_declarations(self) -> dict[str, ExternalAgentDeclaration]:
        """Scan installed plugins for ``external_agent`` declarations."""
        service = plugin_service(self._app)
        try:
            service.ready()
            records = service.store.records()
        except Exception as exc:  # noqa: BLE001
            logger.debug("external_agent_discovery_skipped reason=%s", exc)
            return dict(self._declarations)
        found: dict[str, ExternalAgentDeclaration] = {}
        for rec in records:
            trusted = service.store.trusted(rec)
            decl = declaration_from_plugin(rec, trusted=trusted)
            if decl is not None:
                found[decl.id] = decl
        self._declarations = found
        return found

    def get_declaration(self, agent_id: str) -> ExternalAgentDeclaration | None:
        found = self.discover_declarations()
        return found.get(agent_id)

    def find_subagent_declaration(self, subagent_id: str) -> ExternalAgentDeclaration | None:
        """Find an external agent whose declared ``subagent.id`` matches ``subagent_id``."""
        target = subagent_id.strip()
        if not target:
            return None
        for decl in self.discover_declarations().values():
            sub = decl.subagent
            if isinstance(sub, Mapping) and str(sub.get("id") or "").strip() == target:
                return decl
            if decl.id == target and sub is not None:
                return decl
        return None

    def get_agent(self, agent_id: str) -> ExternalAgent:
        decl = self.get_declaration(agent_id)
        if decl is None:
            raise ExternalAgentError(
                f"External agent {agent_id!r} is not installed",
                reason="external_agent_not_found",
                agent_id=agent_id,
            )
        existing = self._agents.get(agent_id)
        if existing is not None and existing.declaration == decl:
            return existing
        cls = _PROTOCOL_REGISTRY.get(decl.protocol)
        if cls is None:
            raise ExternalAgentError(
                f"Unsupported external agent protocol {decl.protocol!r}",
                reason="protocol_unsupported",
                protocol=decl.protocol,
            )
        agent = cls(decl)
        self._agents[agent_id] = agent
        return agent

    async def list_agents(self) -> list[dict[str, Any]]:
        decls = self.discover_declarations()
        rows: list[dict[str, Any]] = []
        for agent_id, decl in sorted(decls.items()):
            agent = self.get_agent(agent_id)
            avail = await agent.check_availability()
            card: dict[str, Any] | None = None
            if decl.protocol == "a2a" and avail.available:
                with contextlib.suppress(Exception):
                    state = await agent.list_settings("")
                    card = state.agent_card
            plugin_ref = (
                f"{decl.plugin_id}@{decl.marketplace}" if decl.marketplace else decl.plugin_id
            )
            rows.append(
                {
                    "id": decl.id,
                    "plugin_id": decl.plugin_id,
                    "plugin_ref": plugin_ref,
                    "marketplace": decl.marketplace,
                    "protocol": decl.protocol,
                    "title": decl.title,
                    "description": decl.description,
                    "platforms": list(decl.platforms),
                    "profile": decl.profile,
                    "endpoint": decl.url or None,
                    "workspace_mode": decl.workspace_mode,
                    "surfaces": list(decl.surfaces),
                    "model_proxy": decl.model_proxy,
                    "mcp_bridge": decl.mcp_bridge,
                    "subagent": dict(decl.subagent) if decl.subagent else None,
                    "available": avail.available,
                    "route": avail.route,
                    "unavailable": avail.to_unavailable_dict(),
                    "availability": avail.to_dict(),
                    **({"agent_card": card} if card else {}),
                }
            )
        return rows

    async def check_availability(self, agent_id: str) -> ExternalAgentAvailability:
        agent = self.get_agent(agent_id)
        return await agent.check_availability()

    def check_availability_sync(self, agent_id: str) -> ExternalAgentAvailability:
        """Synchronously evaluate availability for spawn resolution and prompt discovery."""
        service = plugin_service(self._app)
        try:
            service.ready()
            records = service.store.records()
        except Exception as exc:  # noqa: BLE001
            return ExternalAgentAvailability(
                available=False,
                reason="plugin_store_unavailable",
                message=str(exc),
                route="unavailable",
            )
        for rec in records:
            trusted = service.store.trusted(rec)
            decl = declaration_from_plugin(rec, trusted=trusted)
            if decl is not None and decl.id == agent_id:
                return check_plugin_availability_sync(rec, trusted=trusted)
        return ExternalAgentAvailability(
            available=False,
            reason="external_agent_not_found",
            message=f"External agent {agent_id!r} is not installed",
            route="unavailable",
        )

    def delegable_external_subagents(
        self, *, allowed_plugins: Collection[str] | None = None
    ) -> list[dict[str, str]]:
        """List external-agent subagent roles opted into by ``allowed_plugins``."""
        allowed = set(allowed_plugins) if allowed_plugins is not None else None
        rows: list[dict[str, str]] = []
        for decl in self.discover_declarations().values():
            if allowed is not None and decl.plugin_id not in allowed:
                continue
            sub = decl.subagent
            if not isinstance(sub, Mapping):
                continue
            sub_id = str(sub.get("id") or decl.id).strip()
            if not sub_id:
                continue
            avail = self.check_availability_sync(decl.id)
            if not avail.available:
                continue
            desc = str(sub.get("description") or decl.description or decl.title).strip()
            rows.append({"id": sub_id, "plugin": decl.plugin_id, "description": desc})
        return rows

    def session_binding(self, session_id: str) -> dict[str, Any] | None:
        session = self._app.state.sessions.get(session_id)
        if session is None:
            return None
        meta = getattr(session, "metadata", None)
        if not isinstance(meta, Mapping):
            return None
        binding = meta.get(EXTERNAL_AGENT_METADATA_KEY)
        if isinstance(binding, Mapping) and binding.get("id"):
            return dict(binding)
        return None

    def is_external_session(self, session_id: str) -> bool:
        return self.session_binding(session_id) is not None

    def _workspace_cwd(self, session: Any, *, allow_process_cwd: bool = True) -> str:
        workspaces = getattr(self._app.state, "workspaces", None)
        if workspaces is not None and getattr(session, "workspace_id", ""):
            ws = workspaces.get(session.workspace_id)
            if ws is not None and getattr(ws, "root_path", ""):
                return str(ws.root_path)
        meta = getattr(session, "metadata", {}) or {}
        if isinstance(meta, Mapping) and meta.get("cwd"):
            return str(meta["cwd"])
        if allow_process_cwd:
            return str(Path.cwd())
        raise ExternalAgentError(
            "This external agent requires a workspace directory, but the session has no workspace bound.",
            reason="workspace_cwd_missing",
        )

    def _instance_home(self, agent_id: str, session_id: str) -> str:
        root = paths.user_data_dir() / "external-agents" / agent_id / session_id
        root.mkdir(parents=True, exist_ok=True)
        return str(root)

    def provision_worktree(
        self,
        decl: ExternalAgentDeclaration,
        *,
        source_cwd: str,
        branch_name: str | None = None,
        base_ref: str | None = None,
    ) -> dict[str, Any]:
        """Provision an isolated Git worktree via the agent's launcher when supported."""
        agent_inst = self.get_agent(decl.id)
        launcher = agent_inst._get_launcher() if isinstance(agent_inst, AcpExternalAgent) else None
        create_wt = getattr(launcher, "create_worktree", None)
        if not callable(create_wt):
            raise ExternalAgentError(
                f"External agent {decl.id!r} declares workspace_mode='worktree' but its launcher has no create_worktree",
                reason="worktree_unsupported",
                agent_id=decl.id,
            )
        wt_root = paths.user_data_dir() / "external-agents" / decl.id / "worktrees"
        try:
            wt_raw = create_wt(
                source_cwd,
                str(wt_root),
                branch_name=(branch_name or None),
                base_ref=(base_ref or None),
            )
        except Exception as exc:  # noqa: BLE001
            err_details: dict[str, Any] = {}
            raw_details = getattr(exc, "details", None)
            if isinstance(raw_details, Mapping):
                err_details.update(dict(raw_details))
            fix = str(getattr(exc, "fix", "") or "").strip()
            if fix and "fix" not in err_details:
                err_details["fix"] = fix
            raise ExternalAgentError(
                str(exc),
                reason=str(getattr(exc, "reason", "worktree_create_failed")),
                **err_details,
            ) from exc
        wt: dict[str, Any] = dict(wt_raw) if isinstance(wt_raw, dict) else {}
        wt_path = str(wt.get("worktree_path") or "").strip()
        if not wt_path:
            raise ExternalAgentError(
                f"Launcher for {decl.id!r} did not return a worktree_path",
                reason="worktree_create_failed",
            )
        return {
            "repo_root": str(wt.get("repo_root") or source_cwd),
            "cwd": wt_path,
            "worktree_path": wt_path,
            "branch": str(wt.get("branch") or ""),
            "base_commit": str(wt.get("base_commit") or ""),
            "base_branch": (base_ref or str(wt.get("base_branch") or wt.get("base_ref") or "")),
        }

    def rollback_worktree(
        self,
        decl: ExternalAgentDeclaration,
        *,
        repo_root: str,
        worktree_path: str,
        branch_name: str | None = None,
    ) -> list[str]:
        """Remove a newly provisioned worktree when session startup fails.

        Returns a list of error strings for any leftover worktree/branch state so
        callers can surface rollback failures alongside the startup error.
        """
        if not worktree_path:
            return []
        errors: list[str] = []
        try:
            agent_inst = self.get_agent(decl.id)
            launcher = (
                agent_inst._get_launcher() if isinstance(agent_inst, AcpExternalAgent) else None
            )
            remove_wt = getattr(launcher, "remove_worktree", None)
            if callable(remove_wt):
                remove_wt(repo_root, worktree_path, branch_name=branch_name)
                return []
            wt_proc = subprocess.run(
                ["git", "-C", repo_root, "worktree", "remove", "--force", worktree_path],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if wt_proc.returncode != 0:
                msg = f"worktree remove failed (rc={wt_proc.returncode}): {(wt_proc.stderr or '').strip()}"
                errors.append(msg)
                logger.warning(
                    "external_agent_worktree_rollback_failed agent=%s path=%s %s",
                    decl.id,
                    worktree_path,
                    msg,
                )
            prune_proc = subprocess.run(
                ["git", "-C", repo_root, "worktree", "prune"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if prune_proc.returncode != 0:
                msg = f"worktree prune failed (rc={prune_proc.returncode}): {(prune_proc.stderr or '').strip()}"
                errors.append(msg)
                logger.warning(
                    "external_agent_worktree_prune_failed agent=%s path=%s %s",
                    decl.id,
                    worktree_path,
                    msg,
                )
            if branch_name:
                br_proc = subprocess.run(
                    ["git", "-C", repo_root, "branch", "-D", branch_name],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                if br_proc.returncode != 0:
                    msg = f"branch delete {branch_name!r} failed (rc={br_proc.returncode}): {(br_proc.stderr or '').strip()}"
                    errors.append(msg)
                    logger.warning(
                        "external_agent_branch_rollback_failed agent=%s branch=%s %s",
                        decl.id,
                        branch_name,
                        msg,
                    )
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            logger.warning(
                "external_agent_worktree_rollback_error agent=%s path=%s error=%s",
                decl.id,
                worktree_path,
                exc,
            )
        return errors

    def _persist_binding(
        self,
        session_id: str,
        *,
        binding: dict[str, Any],
        settings: ExternalAgentSettingsState | None = None,
    ) -> None:
        session = self._app.state.sessions.get(session_id)
        if session is None:
            return
        updated_binding = dict(binding)
        if settings is not None:
            updated_binding["settings"] = settings.to_dict()
        self._app.state.sessions.update(
            session_id,
            metadata_patch={EXTERNAL_AGENT_METADATA_KEY: updated_binding},
        )

    def _publish_settings(self, session_id: str, state: ExternalAgentSettingsState) -> None:
        binding = self.session_binding(session_id) or {
            "id": state.agent_id,
            "protocol": state.protocol,
        }
        self._persist_binding(session_id, binding=binding, settings=state)
        self._app.state.bus.publish(
            Event(
                type="external_agent.settings_updated",
                session_id=session_id,
                payload=state.to_dict(),
            )
        )

    def _resolve_session_model(self, session: Any) -> tuple[str, str]:
        provider_id = ""
        model_id = ""
        session_model = getattr(session, "model", None)
        if isinstance(session_model, Mapping):
            provider_id = str(session_model.get("provider_id") or "").strip()
            model_id = str(session_model.get("model_id") or "").strip()
        meta = as_mapping(getattr(session, "metadata", None))
        if not provider_id:
            provider_id = str(
                getattr(session, "provider_id", "") or meta.get("provider_id") or ""
            ).strip()
        if not model_id:
            model_id = str(getattr(session, "model_id", "") or meta.get("model_id") or "").strip()
        if (not provider_id or not model_id) and hasattr(self._app.state, "session_defaults"):
            defaults_store = getattr(self._app.state, "session_defaults", None)
            get_defaults = getattr(defaults_store, "get", None)
            if callable(get_defaults):
                try:
                    defaults = get_defaults()
                except Exception:  # noqa: BLE001
                    defaults = None
                if defaults is not None:
                    if not provider_id:
                        provider_id = str(getattr(defaults, "provider_id", "") or "").strip()
                    if not model_id:
                        model_id = str(getattr(defaults, "model_id", "") or "").strip()
        if not model_id or not provider_id:
            agent = getattr(self._app.state, "agent", None)
            if agent is not None:
                if not model_id:
                    model_id = str(
                        getattr(agent, "model_id", "") or getattr(agent, "model", "") or ""
                    ).strip()
                if not provider_id:
                    provider_id = str(getattr(agent, "provider_id", "") or "").strip()
        if "/" in model_id and not provider_id:
            prefix, rest = model_id.split("/", 1)
            provider_id = prefix.strip()
            model_id = rest.strip()
        return provider_id, model_id

    async def _prepare_model_proxy(
        self, session_id: str, session: Any, decl: ExternalAgentDeclaration
    ) -> tuple[str | None, str | None, str, str, dict[str, Any], bool]:
        """Acquire or reuse a loopback vault-backed model proxy lease."""
        provider_id, model_id = self._resolve_session_model(session)
        if not decl.model_proxy:
            return None, None, model_id, "openai-chat-completions", {}, False
        from clio_agent.gact.external_agents.proxy_session import (  # noqa: PLC0415
            ensure_proxy_lease,
        )

        lease, rotated = await ensure_proxy_lease(
            self._app,
            session_id=session_id,
            provider_id=provider_id,
            model_id=model_id,
            existing_lease=self._proxy_leases.get(session_id),
        )
        self._proxy_leases[session_id] = lease
        return (
            lease.url,
            lease.token,
            lease.model_id,
            lease.protocol,
            dict(lease.model_metadata),
            rotated,
        )

    async def _prepare_mcp_bridge(
        self, session_id: str, decl: ExternalAgentDeclaration
    ) -> tuple[list[dict[str, Any]], bool]:
        """Attach or reuse CLIO's scoped loopback HTTP MCP bridge for ``session_id``."""
        if not decl.mcp_bridge:
            return [], False
        if self._mcp_bridge is None:
            self._mcp_bridge = ExternalMcpBridge(self._app)
        existing_tok = self._mcp_tokens.get(session_id)
        if (
            self._mcp_bridge.running
            and existing_tok
            and self._mcp_bridge.has_valid_token(session_id, existing_tok)
        ):
            return [self._mcp_bridge.mcp_entry(existing_tok)], False
        entries, token = await self._mcp_bridge.attach(session_id)
        self._mcp_tokens[session_id] = token
        return entries, True

    async def ensure_session(
        self, session_id: str, *, agent_id: str | None = None
    ) -> ExternalAgentSettingsState:
        async with self._lock:
            session = self._app.state.sessions.get(session_id)
            if session is None:
                raise ExternalAgentError(
                    f"Session {session_id!r} not found",
                    reason="session_not_found",
                    session_id=session_id,
                )
            binding = self.session_binding(session_id) or {}
            pre_binding = dict(binding)
            resolved_id = (agent_id or str(binding.get("id") or "")).strip()
            if not resolved_id:
                raise ExternalAgentError(
                    f"Session {session_id!r} is not bound to an external agent",
                    reason="session_not_external",
                    session_id=session_id,
                )
            agent = self.get_agent(resolved_id)
            decl = agent.declaration
            avail = await agent.check_availability()
            if not avail.available:
                raise ExternalAgentError(
                    avail.message or f"External agent {resolved_id!r} is unavailable",
                    reason=avail.reason or "external_agent_unavailable",
                    unavailable=avail.to_unavailable_dict(),
                )
            source_cwd = str(
                binding.get("cwd")
                or self._workspace_cwd(
                    session, allow_process_cwd=(decl.workspace_mode != "worktree")
                )
            )
            created_worktree: dict[str, Any] | None = None
            instance_home = self._instance_home(resolved_id, session_id)
            proxy_rotated = False
            mcp_rotated = False
            try:
                if decl.workspace_mode == "worktree" and not binding.get("worktree_path"):
                    created_worktree = self.provision_worktree(
                        decl,
                        source_cwd=source_cwd,
                        base_ref=(str(binding.get("base_branch") or "").strip() or None),
                    )
                    binding = {**binding, **created_worktree}
                    self._persist_binding(session_id, binding=binding)
                cwd = str(binding.get("cwd") or source_cwd)
                (
                    proxy_url,
                    proxy_token,
                    model_id,
                    model_protocol,
                    model_meta,
                    proxy_rotated,
                ) = await self._prepare_model_proxy(session_id, session, decl)
                mcp_servers, mcp_rotated = await self._prepare_mcp_bridge(session_id, decl)
                if agent.has_live_session(session_id) and (proxy_rotated or mcp_rotated):
                    # Grant rotated or invalidated: restart the worker without deleting
                    # its resumable fx-home so session/load succeeds with the fresh token.
                    await agent.stop_worker(session_id)
                resume_id = str(binding.get("remote_session_id") or "")

                def _on_settings(new_state: ExternalAgentSettingsState) -> None:
                    self._publish_settings(session_id, new_state)

                state = await agent.start_session(
                    session_id,
                    cwd=cwd,
                    instance_home=instance_home,
                    proxy_url=proxy_url,
                    proxy_token=proxy_token,
                    model_id=model_id,
                    model_protocol=model_protocol,
                    model_metadata=model_meta,
                    mcp_servers=mcp_servers,
                    resume_remote_id=resume_id,
                    metadata=binding,
                    on_settings=_on_settings,
                )
            except Exception as exc:
                if proxy_rotated and not agent.has_live_session(session_id):
                    lease = self._proxy_leases.pop(session_id, None)
                    if lease is not None:
                        with contextlib.suppress(Exception):
                            await lease.revoke()
                if mcp_rotated and not agent.has_live_session(session_id):
                    self._mcp_tokens.pop(session_id, None)
                    if self._mcp_bridge is not None:
                        with contextlib.suppress(Exception):
                            self._mcp_bridge.release(session_id)
                rollback_errors: list[str] = []
                if created_worktree is not None:
                    rollback_errors = self.rollback_worktree(
                        decl,
                        repo_root=str(created_worktree.get("repo_root") or source_cwd),
                        worktree_path=str(created_worktree.get("worktree_path") or ""),
                        branch_name=str(created_worktree.get("branch") or "") or None,
                    )
                    self._persist_binding(session_id, binding=pre_binding)
                if rollback_errors:
                    leftover_wt = (
                        str(created_worktree.get("worktree_path") or "") if created_worktree else ""
                    )
                    leftover_br = (
                        str(created_worktree.get("branch") or "") if created_worktree else ""
                    )
                    if isinstance(exc, ExternalAgentError):
                        exc.details.update(
                            {
                                "rollback_errors": rollback_errors,
                                "leftover_worktree": leftover_wt,
                                "leftover_branch": leftover_br,
                            }
                        )
                        raise
                    raise ExternalAgentError(
                        f"{exc} (rollback left worktree {leftover_wt!r} / branch {leftover_br!r}: {'; '.join(rollback_errors)})",
                        reason="external_agent_start_rollback_incomplete",
                        rollback_errors=rollback_errors,
                        leftover_worktree=leftover_wt,
                        leftover_branch=leftover_br,
                    ) from exc
                raise
            extra_meta = agent.session_metadata(session_id)
            remote_id = agent.remote_session_id(session_id) or resume_id
            new_binding: dict[str, Any] = {
                **binding,
                **extra_meta,
                "id": decl.id,
                "plugin_id": decl.plugin_id,
                "protocol": decl.protocol,
                "title": decl.title,
                "cwd": cwd,
                "remote_session_id": remote_id,
                "route": str(extra_meta.get("route") or avail.route),
            }
            self._persist_binding(session_id, binding=new_binding, settings=state)
            return state

    def _collect_git_evidence(self, cwd: str) -> dict[str, Any]:
        """Collect concise git status/diff-stat evidence for truthful delegation reporting."""
        try:
            proc = subprocess.run(
                ["git", "-C", cwd, "status", "--short"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode != 0:
                return {}
            changed = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
            branch_proc = subprocess.run(
                ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            return {
                "branch": branch_proc.stdout.strip() if branch_proc.returncode == 0 else "",
                "changed_files": changed[:50],
                "changed_count": len(changed),
            }
        except Exception:  # noqa: BLE001
            return {}

    async def run_segment(
        self, segment: Any, user_message: Message, model_text: str
    ) -> ConversationOutcome:
        """Execute one conversation segment on the session's bound external agent."""
        sid = segment.session_id
        turn_id = str(user_message.turn_id or user_message.id or segment.turn_id)
        binding = self.session_binding(sid) or {}
        agent_id = str(binding.get("id") or "")
        assistant_msg_id = f"msg_{uuid4().hex[:12]}"
        stamp = now()
        text_part_id = f"{assistant_msg_id}:text"
        thought_part_id = f"{assistant_msg_id}:reasoning"

        assistant_msg = Message(
            id=assistant_msg_id,
            session_id=sid,
            turn_id=turn_id,
            role="assistant",
            created_at=stamp,
            updated_at=stamp,
            parts=[],
            metadata={"external_agent": {"id": agent_id, "protocol": binding.get("protocol", "")}},
        )

        try:
            await self.ensure_session(sid, agent_id=agent_id)
            agent = self.get_agent(agent_id)
        except ExternalAgentError as exc:
            if await run_off_loop(self._is_trigger_withdrawn, segment):
                return await self._settle_uncommitted(
                    sid=sid,
                    agent_id=agent_id,
                    status="withdrawn",
                )
            err = exc.to_error_dict()
            return await self._finish_turn(
                segment=segment,
                assistant_msg=assistant_msg,
                outcome=ExternalAgentTurnOutcome(
                    status="failed",
                    stop_reason=exc.reason,
                    error=err,
                ),
                agent_id=agent_id,
                cwd=str(binding.get("cwd") or ""),
            )

        runner = getattr(getattr(self._app, "state", None), "turn_runner", None)
        if runner is not None and runner.cancellation(sid).is_set():
            raise asyncio.CancelledError

        commit_state = await run_off_loop(self._commit_segment_input, segment, model_text)
        if commit_state != "committed":
            return await self._settle_uncommitted(
                sid=sid,
                agent_id=agent_id,
                status=commit_state,
            )
        assistant_announced = False

        def _announce_assistant() -> None:
            nonlocal assistant_announced
            if assistant_announced:
                return
            assistant_announced = True
            self._app.state.bus.publish(
                Event(type="message.created", session_id=sid, payload=assistant_msg.to_wire())
            )

        def _on_event(evt: dict[str, Any]) -> None:
            etype = evt.get("type")
            if etype == "text_delta":
                delta = str(evt.get("text") or "")
                if delta:
                    _announce_assistant()
                    self._app.state.bus.publish(
                        Event(
                            type="message.part_delta",
                            session_id=sid,
                            payload={
                                "message_id": assistant_msg_id,
                                "turn_id": turn_id,
                                "part_id": text_part_id,
                                "part_type": "text",
                                "delta": delta,
                            },
                        )
                    )
            elif etype == "thought_delta":
                delta = str(evt.get("text") or "")
                if delta:
                    _announce_assistant()
                    self._app.state.bus.publish(
                        Event(
                            type="message.part_delta",
                            session_id=sid,
                            payload={
                                "message_id": assistant_msg_id,
                                "turn_id": turn_id,
                                "part_id": thought_part_id,
                                "part_type": "reasoning",
                                "delta": delta,
                            },
                        )
                    )
            elif etype == "tool_call":
                self._app.state.bus.publish(
                    Event(
                        type="external_agent.tool_call",
                        session_id=sid,
                        payload={
                            "message_id": assistant_msg_id,
                            "turn_id": turn_id,
                            "agent_id": agent_id,
                            "tool_call": evt.get("tool_call"),
                            "presentation": evt.get("presentation"),
                        },
                    )
                )
            elif etype == "permission_declined":
                self._app.state.bus.publish(
                    Event(
                        type="external_agent.permission_declined",
                        session_id=sid,
                        payload={
                            "message_id": assistant_msg_id,
                            "turn_id": turn_id,
                            "agent_id": agent_id,
                            "tool_call_id": evt.get("tool_call_id") or "",
                            "tool_name": evt.get("tool_name") or "",
                            "title": evt.get("title") or "",
                            "reason": evt.get("reason") or "permission_declined",
                            "message": evt.get("message") or "",
                        },
                    )
                )

        def _on_settings(new_state: ExternalAgentSettingsState) -> None:
            self._publish_settings(sid, new_state)

        outcome = await agent.run_turn(
            sid,
            model_text,
            turn_id=turn_id,
            on_event=_on_event,
            on_settings=_on_settings,
            on_permission=partial(relay_permission, self._app),
        )
        refreshed_binding = dict(self.session_binding(sid) or binding)
        extra_meta = agent.session_metadata(sid)
        if extra_meta:
            merged_binding = {**refreshed_binding, **extra_meta}
            if merged_binding != refreshed_binding:
                self._persist_binding(sid, binding=merged_binding)
                refreshed_binding = merged_binding
        return await self._finish_turn(
            segment=segment,
            assistant_msg=assistant_msg,
            outcome=outcome,
            agent_id=agent_id,
            cwd=str(refreshed_binding.get("cwd") or ""),
        )

    def _is_trigger_withdrawn(self, segment: Any) -> bool:
        """Return whether Core already withdrew ``segment.trigger``."""
        owner = getattr(getattr(self._app, "state", None), "conversations", None)
        sid = str(getattr(segment, "session_id", "") or "")
        trigger = getattr(segment, "trigger", None)
        trigger_id = str(getattr(trigger, "id", "") or "")
        if owner is None or not sid or not trigger_id:
            return False
        with owner.history.serialized():
            return bool(owner.history.mail_withdrawn(sid, trigger_id))

    async def _settle_uncommitted(
        self,
        *,
        sid: str,
        agent_id: str,
        status: Literal["withdrawn", "recheck", "already_consumed", "unavailable"],
    ) -> ConversationOutcome:
        """Restore idle session status and return control to Core without peer dispatch."""
        await run_off_loop(self._app.state.sessions.update, sid, status="idle")
        self._app.state.bus.publish(
            Event(
                type="session.status_changed",
                session_id=sid,
                payload={"session_id": sid, "status": "idle"},
            )
        )
        base_outputs: dict[str, Any] = {
            "external_agent_id": agent_id,
            "child_session_id": sid,
        }
        if status == "withdrawn":
            return ConversationOutcome(
                outputs={
                    **base_outputs,
                    "status": "cancelled",
                    "stop_reason": "trigger_withdrawn",
                },
                disposition="complete",
                error={
                    "error": "cancelled",
                    "message": "Pending prompt was withdrawn before dispatch",
                },
            )
        if status == "recheck":
            return ConversationOutcome(
                outputs={
                    **base_outputs,
                    "status": "deferred",
                    "stop_reason": "input_recheck",
                },
                disposition="yield",
            )
        if status == "already_consumed":
            return ConversationOutcome(
                outputs={
                    **base_outputs,
                    "status": "deferred",
                    "stop_reason": "trigger_already_consumed",
                },
                disposition=None,
            )
        return ConversationOutcome(
            outputs={
                **base_outputs,
                "status": "failed",
                "stop_reason": "input_commit_unavailable",
            },
            disposition="complete",
            error={
                "error": "input_commit_unavailable",
                "message": "Core input commit boundary unavailable before dispatch",
            },
        )

    def _commit_segment_input(
        self, segment: Any, model_text: str
    ) -> Literal["committed", "withdrawn", "recheck", "already_consumed", "unavailable"]:
        """Atomically verify and commit the exact admitted trigger before peer dispatch.

        Serializes on ``owner.history.serialized()`` alongside pending-steer
        cancellation (``DELETE /v1/sessions/{sid}/pending-steers/{id}``):
        - If cancellation won first, ``mail_withdrawn`` is True -> returns
          ``"withdrawn"`` and ``run_segment`` makes no peer call.
        - If this commit wins first, ``owner.mail.commit`` records ``trigger.id``
          in ``acknowledged_notifications`` so any later cancel sees
          ``state == "consumed"`` and returns HTTP 409.
        - If the trigger was edited, held, gated, or the admitted context epoch
          changed during cold reconnect, returns ``"recheck"`` so Core regains
          control without sending stale text.
        """
        from clio_agent.arc.task_types import ContextBoundary  # noqa: PLC0415
        from clio_agent.gact.session_mail import StagedInput  # noqa: PLC0415
        from clio_agent.gact.session_store import project_accepted_mail_messages  # noqa: PLC0415

        owner = getattr(getattr(self._app, "state", None), "conversations", None)
        if owner is None:
            return "unavailable"
        sid = str(getattr(segment, "session_id", "") or "")
        trigger = getattr(segment, "trigger", None)
        trigger_id = str(getattr(trigger, "id", "") or "")
        assignment = str(getattr(getattr(segment, "assignment", None), "handle", "") or "")
        if not sid or trigger is None or not trigger_id or not assignment:
            return "unavailable"

        context_epoch = str(getattr(segment, "context_epoch", "") or "")
        scope = f"external_agent#epoch:{context_epoch}" if context_epoch else "external_agent"
        caller = owner.caller(sid)
        staged_trigger = StagedInput((trigger,), (), (trigger_id,))

        with owner.history.serialized():
            if owner.history.mail_withdrawn(sid, trigger_id):
                return "withdrawn"
            if trigger_id in owner.history.acknowledged_notifications(sid):
                return "already_consumed"
            current = owner.history.mail_item(sid, trigger_id)
            if current is None:
                return "withdrawn"
            pending = {item.id: item for item in owner.history.pending_mail(sid)}
            if pending.get(trigger_id) != trigger:
                return "recheck"

            rendered_refs = tuple(
                owner.history.write_content(sid, {"text": model_text, "source": "external_agent"})
                for _ in staged_trigger.items
            )
            boundary = ContextBoundary(
                session_id=sid,
                scope=scope,
                logical_time=0,
            )
            try:
                owner.mail.commit(
                    caller,
                    staged_trigger,
                    assignment_id=assignment,
                    iteration_id=f"{segment.turn_id}:external:0",
                    boundary=boundary,
                    turn_id=str(getattr(segment, "turn_id", "") or ""),
                    rendered_content=rendered_refs,
                )
            except ValueError as exc:
                logger.info(
                    "External agent input commit deferred for session %s trigger %s: %s",
                    sid,
                    trigger_id,
                    exc,
                )
                if owner.history.mail_withdrawn(sid, trigger_id):
                    return "withdrawn"
                if trigger_id in owner.history.acknowledged_notifications(sid):
                    return "already_consumed"
                return "recheck"
            project_accepted_mail_messages(self._app, owner.history, sid, staged_trigger.items)
            return "committed"

    async def _finish_turn(
        self,
        *,
        segment: Any,
        assistant_msg: Message,
        outcome: ExternalAgentTurnOutcome,
        agent_id: str,
        cwd: str,
    ) -> ConversationOutcome:
        sid = segment.session_id
        parts: list[Part] = []
        for idx, raw_part in enumerate(outcome.parts):
            ptype = str(raw_part.get("type") or "text")
            if ptype == "text":
                parts.append(
                    Part(
                        id=f"{assistant_msg.id}:text",
                        type="text",
                        text=str(raw_part.get("text") or ""),
                        agent_id=agent_id,
                    )
                )
            elif ptype == "reasoning":
                parts.append(
                    Part(
                        id=f"{assistant_msg.id}:reasoning",
                        type="reasoning",
                        text=str(raw_part.get("text") or ""),
                        agent_id=agent_id,
                    )
                )
            elif ptype == "tool":
                pres = as_mapping(raw_part.get("presentation"))
                call_id = str(raw_part.get("tool_call_id") or f"{assistant_msg.id}:tool:{idx}")
                tool_name = str(raw_part.get("tool_name") or "tool")
                status_raw = str(raw_part.get("status") or "completed").strip().lower()
                err_text = str(raw_part.get("error") or "").strip()
                declined_reason = str(raw_part.get("declined_reason") or "").strip()
                call_meta: dict[str, Any] = {"presentation": dict(pres)} if pres else {}
                if declined_reason:
                    call_meta["declined_reason"] = declined_reason
                parts.append(
                    Part(
                        id=call_id,
                        call_id=call_id,
                        type="tool_call",
                        tool_name=tool_name,
                        status=status_raw,
                        agent_id=agent_id,
                        metadata=call_meta,
                    )
                )
                if status_raw in (
                    "completed",
                    "succeeded",
                    "failed",
                    "error",
                    "cancelled",
                    "denied",
                ):
                    is_err = status_raw in ("failed", "error", "cancelled", "denied")
                    result_meta: dict[str, Any] = {}
                    if status_raw in ("denied", "cancelled"):
                        result_meta["execution_outcome"] = status_raw
                    if declined_reason:
                        result_meta["declined_reason"] = declined_reason
                    result_text = err_text if is_err else str(pres.get("result_text") or "")
                    parts.append(
                        Part(
                            id=f"{call_id}:result",
                            call_id=call_id,
                            type="tool_result",
                            tool_name=tool_name,
                            is_error=is_err,
                            text=result_text or (status_raw.title() if is_err else ""),
                            agent_id=agent_id,
                            metadata=result_meta,
                        )
                    )
        if not parts and outcome.error:
            parts.append(
                Part(
                    id=f"{assistant_msg.id}:error",
                    type="text",
                    text=str(outcome.error.get("message") or "External agent turn failed"),
                    agent_id=agent_id,
                )
            )

        assistant_msg.parts = parts
        assistant_msg.updated_at = now()
        assistant_msg.stop_reason = outcome.stop_reason
        if outcome.error:
            assistant_msg.error_info = ErrorInfo(
                error=str(outcome.error.get("error") or "external_agent_error"),
                message=str(outcome.error.get("message") or "External agent failed"),
                recoverable=bool(outcome.error.get("recoverable", True)),
            )

        # Persist completed assistant message off the event loop after the user turn.
        await run_off_loop(_append_session_message, self._app, sid, assistant_msg)
        self._app.state.bus.publish(
            Event(type="message.created", session_id=sid, payload=assistant_msg.to_wire())
        )

        completed_payload: dict[str, Any] = {
            "turn_id": assistant_msg.turn_id,
            "message_id": assistant_msg.id,
            "stop_reason": outcome.stop_reason,
            "message": assistant_msg.to_wire(),
        }
        if assistant_msg.error_info is not None:
            completed_payload["error_info"] = assistant_msg.error_info.model_dump(exclude_none=True)
        self._app.state.bus.publish(
            Event(type="message.completed", session_id=sid, payload=completed_payload)
        )

        next_status = (
            "idle"
            if outcome.status in ("completed", "waiting")
            else ("cancelled" if outcome.status == "cancelled" else "error")
        )
        updated = self._app.state.sessions.update(
            sid,
            status=next_status,
            message_count=len(self._app.state.messages.get(sid, [])),
        )
        if updated is not None:
            self._app.state.bus.publish(
                Event(
                    type="session.status_changed",
                    session_id=sid,
                    payload={
                        "session_id": sid,
                        "status": updated.status,
                        "updated_at": updated.updated_at,
                    },
                )
            )

        is_subagent = getattr(getattr(segment, "assignment", None), "kind", "") == "Subagent"
        git_evidence = self._collect_git_evidence(cwd) if is_subagent and cwd else {}
        outputs: dict[str, Any] = {
            "reply": outcome.reply_text,
            "status": outcome.status,
            "stop_reason": outcome.stop_reason,
            "external_agent_id": agent_id,
            "child_session_id": sid,
            "tool_call_count": len(outcome.tool_calls),
            **(
                {"resumable": True, "waiting_reason": outcome.stop_reason}
                if outcome.status == "waiting"
                else {}
            ),
            **({"git": git_evidence} if git_evidence else {}),
        }
        if outcome.status == "waiting":
            return ConversationOutcome(
                outputs=outputs,
                disposition="yield",
            )
        if outcome.status == "failed":
            return ConversationOutcome(
                outputs=outputs,
                disposition="complete",
                error=outcome.error
                or {"error": "external_agent_failed", "message": "External agent turn failed"},
            )
        if outcome.status == "cancelled":
            return ConversationOutcome(
                outputs=outputs,
                disposition="complete",
                error={"error": "cancelled", "message": "External agent turn was cancelled"},
            )
        return ConversationOutcome(
            outputs=outputs,
            disposition="complete",
        )

    async def list_settings(self, session_id: str) -> ExternalAgentSettingsState:
        binding = self.session_binding(session_id)
        if binding is None:
            raise ExternalAgentError(
                f"Session {session_id!r} is not bound to an external agent",
                reason="session_not_external",
                session_id=session_id,
            )
        agent_id = str(binding["id"])
        agent = self.get_agent(agent_id)
        state = await agent.list_settings(session_id)
        if not state.settings and isinstance(binding.get("settings"), Mapping):
            # If the process hasn't been booted yet in this server lifetime, try starting or return cached.
            with contextlib.suppress(ExternalAgentError):
                state = await self.ensure_session(session_id, agent_id=agent_id)
        return state

    async def set_setting(
        self, session_id: str, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        binding = self.session_binding(session_id)
        if binding is None:
            raise ExternalAgentError(
                f"Session {session_id!r} is not bound to an external agent",
                reason="session_not_external",
                session_id=session_id,
            )
        agent_id = str(binding["id"])
        await self.ensure_session(session_id, agent_id=agent_id)
        agent = self.get_agent(agent_id)
        new_state = await agent.set_setting(session_id, config_id, value)
        self._publish_settings(session_id, new_state)
        return new_state

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        binding = self.session_binding(session_id)
        if binding is None:
            return {"accepted": False, "reason": "session_not_external"}
        agent = self.get_agent(str(binding["id"]))
        return await agent.steer(session_id, text)

    async def cancel(self, session_id: str) -> dict[str, Any]:
        binding = self.session_binding(session_id)
        if binding is None:
            return {"cancelled": False, "reason": "session_not_external"}
        agent = self._agents.get(str(binding["id"]))
        if agent is None:
            return {"cancelled": False, "reason": "agent_not_started"}
        result = await agent.cancel(session_id)
        if result.get("cancelled"):
            extra_meta = agent.session_metadata(session_id)
            if extra_meta:
                refreshed_binding = dict(self.session_binding(session_id) or binding)
                merged_binding = {**refreshed_binding, **extra_meta}
                if merged_binding != refreshed_binding:
                    self._persist_binding(session_id, binding=merged_binding)
        return result

    async def get_agent_settings(
        self, agent_id: str, *, session_id: str = ""
    ) -> tuple[ExternalAgentSettingsState, str]:
        """Read agent-level read-only card/settings, or live settings for an explicit session."""
        agent = self.get_agent(agent_id)
        requested_sid = session_id.strip()
        if requested_sid:
            binding = self.session_binding(requested_sid)
            if binding and str(binding.get("id") or "") == agent_id:
                return await self.list_settings(requested_sid), requested_sid
        return await agent.list_settings(""), ""

    async def close_session(
        self,
        session_id: str,
        *,
        binding_snapshot: Mapping[str, Any] | None = None,
    ) -> None:
        binding = self.session_binding(session_id) or (
            dict(binding_snapshot) if isinstance(binding_snapshot, Mapping) else None
        )
        if binding is not None:
            agent_id = str(binding.get("id") or "").strip()
            agent = self._agents.get(agent_id)
            if agent is None and agent_id:
                with contextlib.suppress(ExternalAgentError):
                    agent = self.get_agent(agent_id)
            if agent is not None:
                await agent.close_session(
                    session_id,
                    cleanup_home=True,
                    instance_home=self._instance_home(agent_id, session_id),
                    metadata=binding,
                )
        lease = self._proxy_leases.pop(session_id, None)
        if lease is not None:
            with contextlib.suppress(Exception):
                await lease.revoke()
        self._mcp_tokens.pop(session_id, None)
        if self._mcp_bridge is not None:
            with contextlib.suppress(Exception):
                self._mcp_bridge.release(session_id)

    async def aclose(self) -> None:
        for sid in list(self._proxy_leases):
            lease = self._proxy_leases.pop(sid, None)
            if lease is not None:
                with contextlib.suppress(Exception):
                    await lease.revoke()
        self._mcp_tokens.clear()
        if self._mcp_bridge is not None:
            with contextlib.suppress(Exception):
                await self._mcp_bridge.aclose()
            self._mcp_bridge = None
        for agent in list(self._agents.values()):
            with contextlib.suppress(Exception):
                await agent.aclose()
        self._agents.clear()
        proxy = getattr(self._app.state, "external_model_proxy", None)
        if proxy is not None:
            with contextlib.suppress(Exception):
                await proxy.aclose()
            self._app.state.external_model_proxy = None
