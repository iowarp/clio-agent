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
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any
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
            rows.append(
                {
                    "id": decl.id,
                    "plugin_id": decl.plugin_id,
                    "marketplace": decl.marketplace,
                    "protocol": decl.protocol,
                    "title": decl.title,
                    "description": decl.description,
                    "platforms": list(decl.platforms),
                    "profile": decl.profile,
                    "workspace_mode": decl.workspace_mode,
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

    def delegable_external_subagents(self) -> list[dict[str, str]]:
        """List installed external-agent subagent roles available for opt-in delegation."""
        rows: list[dict[str, str]] = []
        for decl in self.discover_declarations().values():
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

    def _workspace_cwd(self, session: Any) -> str:
        workspaces = getattr(self._app.state, "workspaces", None)
        if workspaces is not None and getattr(session, "workspace_id", ""):
            ws = workspaces.get(session.workspace_id)
            if ws is not None and getattr(ws, "root_path", ""):
                return str(ws.root_path)
        meta = getattr(session, "metadata", {}) or {}
        if isinstance(meta, Mapping) and meta.get("cwd"):
            return str(meta["cwd"])
        return str(Path.cwd())

    def _instance_home(self, agent_id: str, session_id: str) -> str:
        root = paths.user_data_dir() / "external-agents" / agent_id / session_id
        root.mkdir(parents=True, exist_ok=True)
        return str(root)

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
        meta = dict(getattr(session, "metadata", None) or {})
        updated_binding = dict(binding)
        if settings is not None:
            updated_binding["settings"] = settings.to_dict()
        meta[EXTERNAL_AGENT_METADATA_KEY] = updated_binding
        self._app.state.sessions.update(session_id, metadata=meta)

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
        meta = as_mapping(getattr(session, "metadata", None))
        model_id = str(getattr(session, "model_id", "") or meta.get("model_id") or "").strip()
        provider_id = str(
            getattr(session, "provider_id", "") or meta.get("provider_id") or ""
        ).strip()
        if not model_id or not provider_id:
            agent = getattr(self._app.state, "agent", None)
            if agent is not None:
                if not model_id:
                    model_id = str(
                        getattr(agent, "model_id", "") or getattr(agent, "model", "") or ""
                    )
                if not provider_id:
                    provider_id = str(getattr(agent, "provider_id", "") or "")
        return provider_id, model_id

    async def _prepare_model_proxy(
        self, session_id: str, session: Any, decl: ExternalAgentDeclaration
    ) -> tuple[str | None, str | None, str, str, dict[str, Any]]:
        """Acquire a loopback vault-backed model proxy lease if the agent requests one."""
        provider_id, model_id = self._resolve_session_model(session)
        if not decl.model_proxy:
            return None, None, model_id, "openai-chat-completions", {}
        try:
            from clio_agent.gact.external_agents.proxy_session import (  # noqa: PLC0415
                ensure_proxy_lease,
            )
        except ImportError:
            logger.warning(
                "external_agent_proxy_not_installed agent=%s session=%s", decl.id, session_id
            )
            return None, None, model_id, "openai-chat-completions", {}
        lease = await ensure_proxy_lease(
            self._app,
            session_id=session_id,
            provider_id=provider_id,
            model_id=model_id,
        )
        self._proxy_leases[session_id] = lease
        return lease.url, lease.token, lease.model_id, lease.protocol, dict(lease.model_metadata)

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
            resolved_id = (agent_id or str(binding.get("id") or "")).strip()
            if not resolved_id:
                raise ExternalAgentError(
                    f"Session {session_id!r} is not bound to an external agent",
                    reason="session_not_external",
                    session_id=session_id,
                )
            agent = self.get_agent(resolved_id)
            avail = await agent.check_availability()
            if not avail.available:
                raise ExternalAgentError(
                    avail.message or f"External agent {resolved_id!r} is unavailable",
                    reason=avail.reason or "external_agent_unavailable",
                    unavailable=avail.to_unavailable_dict(),
                )
            cwd = str(binding.get("cwd") or self._workspace_cwd(session))
            instance_home = self._instance_home(resolved_id, session_id)
            (
                proxy_url,
                proxy_token,
                model_id,
                model_protocol,
                model_meta,
            ) = await self._prepare_model_proxy(session_id, session, agent.declaration)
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
                resume_remote_id=resume_id,
                metadata=binding,
                on_settings=_on_settings,
            )
            new_binding = {
                **binding,
                "id": agent.declaration.id,
                "plugin_id": agent.declaration.plugin_id,
                "protocol": agent.declaration.protocol,
                "title": agent.declaration.title,
                "cwd": cwd,
                "remote_session_id": (
                    agent.remote_session_id(session_id)
                    if isinstance(agent, AcpExternalAgent)
                    else resume_id
                ),
                "route": (
                    agent.route(session_id) if isinstance(agent, AcpExternalAgent) else avail.route
                ),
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
        turn_id = segment.turn_id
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
        _append_session_message(self._app, sid, assistant_msg)
        self._app.state.bus.publish(
            Event(type="message.created", session_id=sid, payload=assistant_msg.to_wire())
        )

        try:
            await self.ensure_session(sid, agent_id=agent_id)
            agent = self.get_agent(agent_id)
        except ExternalAgentError as exc:
            err = exc.to_error_dict()
            return self._finish_turn(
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

        def _on_event(evt: dict[str, Any]) -> None:
            etype = evt.get("type")
            if etype == "text_delta":
                delta = str(evt.get("text") or "")
                if delta:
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
        refreshed_binding = self.session_binding(sid) or binding
        return self._finish_turn(
            segment=segment,
            assistant_msg=assistant_msg,
            outcome=outcome,
            agent_id=agent_id,
            cwd=str(refreshed_binding.get("cwd") or ""),
        )

    def _finish_turn(
        self,
        *,
        segment: Any,
        assistant_msg: Message,
        outcome: ExternalAgentTurnOutcome,
        agent_id: str,
        cwd: str,
    ) -> ConversationOutcome:
        sid = segment.session_id
        turn_id = segment.turn_id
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
                parts.append(
                    Part(
                        id=str(raw_part.get("tool_call_id") or f"{assistant_msg.id}:tool:{idx}"),
                        type="tool_call",
                        tool_name=str(raw_part.get("tool_name") or "tool"),
                        status=str(raw_part.get("status") or "completed"),
                        agent_id=agent_id,
                        metadata={"presentation": dict(pres)} if pres else {},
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

        # Persist updated assistant message cleanly via session_store replacement.
        from clio_agent.gact.session_store import _replace_session_messages  # noqa: PLC0415

        current_msgs = list(self._app.state.messages.get(sid, []))
        replaced = [assistant_msg if m.id == assistant_msg.id else m for m in current_msgs]
        _replace_session_messages(self._app, sid, replaced)

        completed_payload: dict[str, Any] = {
            "turn_id": turn_id,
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
            if outcome.status == "completed"
            else ("cancelled" if outcome.status == "cancelled" else "error")
        )
        updated = self._app.state.sessions.update(sid, status=next_status)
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
            **({"git": git_evidence} if git_evidence else {}),
        }
        if outcome.status == "failed":
            return ConversationOutcome(
                outputs=outputs,
                disposition="complete" if is_subagent else "yield",
                error=outcome.error
                or {"error": "external_agent_failed", "message": "External agent turn failed"},
            )
        if outcome.status == "cancelled":
            return ConversationOutcome(
                outputs=outputs,
                disposition="complete" if is_subagent else "yield",
                error={"error": "cancelled", "message": "External agent turn was cancelled"},
            )
        return ConversationOutcome(
            outputs=outputs,
            disposition="complete" if is_subagent else "yield",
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
        return await agent.cancel(session_id)

    async def close_session(self, session_id: str) -> None:
        binding = self.session_binding(session_id)
        if binding is not None:
            agent = self._agents.get(str(binding["id"]))
            if agent is not None:
                await agent.close_session(session_id)
        lease = self._proxy_leases.pop(session_id, None)
        if lease is not None:
            with contextlib.suppress(Exception):
                await lease.revoke()

    async def aclose(self) -> None:
        for sid in list(self._proxy_leases):
            lease = self._proxy_leases.pop(sid, None)
            if lease is not None:
                with contextlib.suppress(Exception):
                    await lease.revoke()
        for agent in list(self._agents.values()):
            with contextlib.suppress(Exception):
                await agent.aclose()
        self._agents.clear()
        proxy = getattr(self._app.state, "external_model_proxy", None)
        if proxy is not None:
            with contextlib.suppress(Exception):
                await proxy.aclose()
            self._app.state.external_model_proxy = None
