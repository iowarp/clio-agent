"""Runtime coordinator for external agents (ACP & A2A).

CLIO core never imports any specific coding agent package. Every external agent
is discovered from the installed plugins that declare peers, each of which may bring several, from
the ones a person added (:mod:`clio_agent.plugins.person_peers`) or from the script whose
session uses it (:mod:`.script_peers`), instantiated through
:data:`_PROTOCOL_REGISTRY`, and driven through the same
``Conversations.run_segment`` lifecycle as native CLIO turns.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import threading
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, Literal, TypeVar

from clio_agent import paths
from clio_agent.arc.task_types import MailItem
from clio_agent.gact import context as _ctx
from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.assignment_response import response_parts
from clio_agent.gact.conversation_assignments import ConversationOutcome, ConversationSegment
from clio_agent.gact.events import Event
from clio_agent.gact.external_agents import coder_provider, listing, script_peers
from clio_agent.gact.external_agents.a2a import A2aExternalAgent
from clio_agent.gact.external_agents.acp import AcpExternalAgent
from clio_agent.gact.external_agents.availability import (
    check_peer_availability_sync,
    declarations_from_plugin,
)
from clio_agent.gact.external_agents.elicitation import relay_elicitation
from clio_agent.gact.external_agents.lifetime import (
    PeerRegistry,
    Revision,
    split_cleanup_exceptions,
)
from clio_agent.gact.external_agents.mcp_bridge import SERVER_NAME, ExternalMcpBridge
from clio_agent.gact.external_agents.permission_relay import relay_permission
from clio_agent.gact.external_agents.rewind import archive_continuation, recover_transcript
from clio_agent.gact.external_agents.script_peers import (
    ScriptPeers,
    is_script_binding,
    session_key,
)
from clio_agent.gact.external_agents.transcript import finish_parts, peer_transcript, record_update
from clio_agent.gact.external_agents.types import (
    ExternalAgent,
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentSettingsState,
    ExternalAgentTurnOutcome,
    as_mapping,
    safe_diagnostic_identifier,
    sanitize_error_diagnostics,
)
from clio_agent.gact.metrics_counters import conversation_count
from clio_agent.gact.native_work import now
from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop
from clio_agent.gact.runtime.globals import _semantic_trace_id
from clio_agent.gact.session_store import append_confirmed_message
from clio_agent.gact.transcript import TurnTranscript
from clio_agent.gact.transcript_reads import session_messages
from clio_agent.gact.types import ErrorInfo, Message, ModelRef
from clio_agent.plugins import peer_names, person_peers
from clio_agent.plugins.records import SCRIPT_MARKETPLACE
from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

EXTERNAL_AGENT_METADATA_KEY = "external_agent"

_T = TypeVar("_T")

_PROTOCOL_REGISTRY: dict[str, type[ExternalAgent]] = {
    "acp": AcpExternalAgent,
    "a2a": A2aExternalAgent,
}


def register_external_agent_protocol(protocol: str, cls: type[ExternalAgent]) -> None:
    """Register an additional external-agent protocol adapter."""
    _PROTOCOL_REGISTRY[protocol.strip().lower()] = cls


def _check_pending_rewind(binding: Mapping[str, Any], recovery_id: str = "") -> Mapping[str, Any]:
    """Only a matching recovery may access a peer before its new binding commits."""
    pending = as_mapping(binding.get("pending_rewind"))
    if pending and (not recovery_id or pending.get("archive_id") != recovery_id):
        raise ExternalAgentError(
            "Wait for the rewind to finish. If interrupted, use mode=recover with its message_id.",
            reason="rewind_recovery_required",
            pending_rewind=pending,
        )
    if recovery_id and not pending:
        raise ExternalAgentError("No interrupted rewind", reason="checkpoint_missing")
    return pending


def _error_details(error: Mapping[str, Any]) -> dict[str, Any]:
    """Extract only bounded typed diagnostic metadata for persisted message ``error_info``."""
    return sanitize_error_diagnostics(error.get("details"))


def _peer_error_summary(error: Mapping[str, Any] | None) -> str:
    """Build a bounded diagnostic summary containing only typed metadata for host logs."""
    if not error:
        return ""
    parts: list[str] = []
    if reason := safe_diagnostic_identifier(error.get("error")):
        parts.append(f"error={reason}")
    details = sanitize_error_diagnostics(error.get("details"))
    for key, label in (
        ("method", "method"),
        ("code", "code"),
        ("cause_reason", "cause"),
        ("returncode", "rc"),
        ("data_reason", "data_reason"),
        ("data_code", "data_code"),
        ("data_type", "data_type"),
        ("data_status", "data_status"),
        ("data_error", "data_error"),
    ):
        if key in details:
            parts.append(f"{label}={details[key]}")
    return " ".join(parts)


class ExternalAgentManager:
    """Owns external-agent instances, session bindings, and turn execution."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._active_segments: dict[str, ConversationSegment] = {}
        self._proxy_leases: dict[str, Any] = {}
        self._mcp_bridge: ExternalMcpBridge | None = None
        self._mcp_tokens: dict[str, str] = {}
        self._availability_tasks: set[asyncio.Task[Any]] = set()
        self._settings_tasks: set[asyncio.Task[Any]] = set()
        self._workspace_read_tasks: set[asyncio.Task[Any]] = set()
        self._workspace_read_cleanup_errors: list[BaseException] = []
        self._workspace_reads_stopped = threading.Event()
        self._availability_stopped = False
        self._registry = PeerRegistry(app)
        self._scripts = ScriptPeers(app)
        self._agents: Mapping[str, ExternalAgent] = self._registry.agents

    def is_stopping(self) -> bool:
        """Return True once manager shutdown or availability stop has been requested."""
        return self._availability_stopped or self._workspace_reads_stopped.is_set()

    def require_workspace_reads_open(self) -> None:
        """Reject read-only workspace inspection once server shutdown has started."""
        if self.is_stopping():
            raise ExternalAgentError("Server is shutting down.", reason="server_shutting_down")

    def stop_availability_checks(self) -> int:
        """Cancel in-flight read-only availability probes, settings reads, and Git polls."""
        self._availability_stopped = True
        self._workspace_reads_stopped.set()
        cancelled = 0
        for task in (*list(self._availability_tasks), *list(self._settings_tasks)):
            if not task.done():
                task.cancel()
                cancelled += 1
        with contextlib.suppress(ImportError):
            from clio_coder.git_ops import cancel_read_only_git_ops  # noqa: PLC0415

            cancelled += cancel_read_only_git_ops(self._workspace_reads_stopped)
        return cancelled

    async def run_read_only_workspace_op(
        self,
        func: Callable[..., _T],
        *args: Any,
        name: str,
        **kwargs: Any,
    ) -> _T:
        """Run a read-only workspace/Git inspection off-loop with shutdown cancellation and join."""
        self.require_workspace_reads_open()
        cancel_event = self._workspace_reads_stopped

        def _invoke() -> _T:
            if cancel_event.is_set():
                raise ExternalAgentError(
                    "Server is shutting down.",
                    reason="server_shutting_down",
                )
            try:
                from clio_coder.git_ops import read_only_git_cancel_scope  # noqa: PLC0415
            except ImportError:
                return func(*args, **kwargs)
            with read_only_git_cancel_scope(cancel_event):
                return func(*args, **kwargs)

        task = asyncio.create_task(run_off_loop(_invoke), name=name)
        self._workspace_read_tasks.add(task)
        waiter: asyncio.Future[_T] = asyncio.get_running_loop().create_future()

        def _finish(done: asyncio.Task[_T]) -> None:
            self._workspace_read_tasks.discard(done)
            was_waiter_done = waiter.done()
            if not was_waiter_done:
                if done.cancelled():
                    waiter.cancel()
                elif (exc := done.exception()) is not None:
                    waiter.set_exception(exc)
                else:
                    waiter.set_result(done.result())
                if not self._workspace_reads_stopped.is_set():
                    return
            if done.cancelled():
                return
            exc = done.exception()
            if exc is None:
                return
            real, _cancel_exc = split_cleanup_exceptions(exc)
            for err in real:
                reason = getattr(err, "reason", None)
                if reason == "server_shutting_down":
                    continue
                if reason in {"git_kill_failed", "thread_objects_not_absorbed"}:
                    self._workspace_read_cleanup_errors.append(err)
                elif was_waiter_done:
                    logger.debug(
                        "Detached read-only workspace task ended after caller cancel: %s",
                        err,
                    )

        task.add_done_callback(_finish)
        return await waiter

    @staticmethod
    async def _settle_task(task: asyncio.Task[Any]) -> None:
        if not task.done():
            task.cancel()
        with contextlib.suppress(BaseException):
            await task

    async def _run_read_only_settings(self, coro: Coroutine[Any, Any, _T], *, name: str) -> _T:
        if self._availability_stopped:
            coro.close()
            raise ExternalAgentError(
                "Server is shutting down.",
                reason="server_shutting_down",
            )
        task = asyncio.create_task(coro, name=name)
        self._settings_tasks.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            await join_cleanup(self._settle_task(task))
            current = asyncio.current_task()
            if self._availability_stopped and (current is None or not current.cancelling()):
                raise ExternalAgentError(
                    "Server is shutting down.",
                    reason="server_shutting_down",
                ) from None
            raise
        finally:
            self._settings_tasks.discard(task)

    async def _check_agent_availability(self, agent: ExternalAgent) -> ExternalAgentAvailability:
        if self._availability_stopped:
            return ExternalAgentAvailability(
                available=False,
                reason="server_shutting_down",
                message="Server is shutting down.",
                route="unavailable",
            )
        task = asyncio.create_task(
            agent.check_availability(),
            name=f"external-agent-availability:{agent.id}",
        )
        self._availability_tasks.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            await join_cleanup(self._settle_task(task))
            current = asyncio.current_task()
            if self._availability_stopped and (current is None or not current.cancelling()):
                return ExternalAgentAvailability(
                    available=False,
                    reason="server_shutting_down",
                    message="Server is shutting down.",
                    route="unavailable",
                )
            raise
        finally:
            self._availability_tasks.discard(task)

    def _declaration_snapshot(
        self,
    ) -> tuple[Revision, dict[str, ExternalAgentDeclaration]]:
        """Read trusted declarations after any in-flight Marketplace installation."""
        service = plugin_service(self._app)
        try:
            service.ready()
            revision = service.store.revision()
            installed = self._installed(service.store)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("external_agent_discovery_unavailable reason=%s", exc)
            raise ExternalAgentError(
                "Could not read installed external agents", reason="plugin_store_unavailable"
            ) from exc
        return revision, installed | self._scripts.declared()

    @staticmethod
    def _installed(store: PluginStore) -> dict[str, ExternalAgentDeclaration]:
        """Every peer by its key: of the trusted plugins that are installed, of those of the
        projects, and of the plugin CLIO builds for each peer a person added."""

        records = store.records()
        declared = [
            decl
            for record in (*records, *store.project_records())
            if record.peers
            for decl in declarations_from_plugin(
                record,
                trusted=store.trusted(record),
                by_id=store.peers_by_id(record),
                project=store.project_of(record.marketplace),
            )
        ]
        for record in person_peers.records(records):
            declared += declarations_from_plugin(record, trusted=True)
        return {decl.key: decl for decl in declared}

    def discover_declarations(self) -> dict[str, ExternalAgentDeclaration]:
        """The peers the server knows by key, without those a script defined for its session."""
        try:
            known = self._declaration_snapshot()[1]
            return {key: decl for key, decl in known.items() if not decl.session_id}
        except ExternalAgentError:
            return {}

    def _script_peer(self, name: str) -> tuple[str, dict[str, Any]] | None:
        """The peer called ``name`` that a script brought, with the id of its plugin."""

        return next(
            (
                (plugin, peer)
                for _, plugin, peer in listing.script_defined(self._app)
                if name in peer_names.names(peer["id"], plugin, SCRIPT_MARKETPLACE)
            ),
            None,
        )

    def sessions_of(self, name: str) -> Callable[[str, Mapping[str, Any]], bool] | None:
        """Whether a session with this id and binding is of the peer called ``name``; ``None``
        when there is no such peer.

        Raises:
            ExternalAgentError: Several plugins have a peer of this name.
        """

        known = self.discover_declarations()
        decl = self._find(name, known)
        if decl is None and self._script_peer(name) is None:
            return None

        def of_it(session_id: str, binding: Mapping[str, Any]) -> bool:
            if is_script_binding(binding):
                plugin = str(binding.get("plugin_id") or "")
                return name in peer_names.names(str(binding["id"]), plugin, SCRIPT_MARKETPLACE)
            return decl is not None and decl.key == self._key(session_id, binding, known.values())

        return of_it

    @staticmethod
    def _find(
        name: str, current: Mapping[str, ExternalAgentDeclaration]
    ) -> ExternalAgentDeclaration | None:
        """The peer called ``name``: its key, or its id with or without its plugin's as long as
        no other has that name. One that is only for a project or a session has its key alone.

        Raises:
            ExternalAgentError: Several plugins have a peer of this name.
        """

        if (known := current.get(name)) is not None:
            return known
        found = [
            decl
            for decl in current.values()
            if name in decl.names and not decl.project and not decl.session_id
        ]
        if len(found) > 1:
            keys = [decl.key for decl in found]
            raise ExternalAgentError(
                peer_names.ambiguous(name, keys),
                reason="peer_ambiguous",
                agent_id=name,
                peers=keys,
            )
        return found[0] if found else None

    def get_declaration(self, name: str) -> ExternalAgentDeclaration | None:
        """The peer called ``name`` (:meth:`_find`)."""

        return self._find(name, self.discover_declarations())

    def get_agent(self, name: str) -> ExternalAgent:
        return self._bind(name, *self._declaration_snapshot())

    def _key(
        self,
        session_id: str,
        binding: Mapping[str, Any],
        known: Iterable[ExternalAgentDeclaration] | None = None,
    ) -> str:
        """The key of the peer a session is bound to.

        A binding saved before it named the marketplace of its plugin is of the peer that the
        plugin with its id has now.

        Args:
            session_id: The session.
            binding: Its binding.
            known: The peers to look for that one in; the default is every one there is.
        """

        if is_script_binding(binding):
            return session_key(session_id, binding)
        peer_id = str(binding.get("id") or "").strip()
        plugin = str(binding.get("plugin_id") or "")
        if peer_id and not binding.get("marketplace"):
            for decl in self.discover_declarations().values() if known is None else known:
                if decl.id == peer_id and plugin in ("", decl.plugin_id) and not decl.project:
                    return decl.key
        return peer_names.key(peer_id, plugin, str(binding.get("marketplace") or ""))

    def _known_key(
        self, session_id: str, binding: Mapping[str, Any], *, again: bool = False
    ) -> str:
        """:meth:`_key`, once the peer a script gave the session is known with its token."""

        if is_script_binding(binding):
            return self._scripts.read(session_id, binding, again=again)
        return self._key(session_id, binding)

    def bound_declaration(
        self, session_id: str, binding: Mapping[str, Any]
    ) -> ExternalAgentDeclaration | None:
        """The peer of a plugin or a person that a session is bound to, as it is now."""

        if is_script_binding(binding):
            return None
        known = self.discover_declarations()
        return known.get(self._key(session_id, binding, known.values()))

    def session_agent(self, session_id: str, binding: Mapping[str, Any]) -> ExternalAgent:
        """The peer a session is bound to: an installed one, or its script's own."""

        return self.get_agent(self._known_key(session_id, binding))

    def _live_agent(self, session_id: str, binding: Mapping[str, Any]) -> ExternalAgent | None:
        """The same, when it is in use already."""

        live = [agent.declaration for agent in self._agents.values()]
        return self._agents.get(self._key(session_id, binding, live))

    def _bind(
        self,
        agent_id: str,
        revision: Revision,
        current: dict[str, ExternalAgentDeclaration],
    ) -> ExternalAgent:
        decl = self._find(agent_id, current)
        if decl is None:
            raise ExternalAgentError(
                f"External agent {agent_id!r} is not installed",
                reason="external_agent_not_found",
                agent_id=agent_id,
            )
        return self._registry.bind(decl, revision, self._new_agent)

    def _new_agent(self, decl: ExternalAgentDeclaration) -> ExternalAgent:
        cls = _PROTOCOL_REGISTRY.get(decl.protocol)
        if cls is None:
            raise ExternalAgentError(
                f"Unsupported external agent protocol {decl.protocol!r}",
                reason="protocol_unsupported",
                protocol=decl.protocol,
            )
        agent = cls(decl)
        if isinstance(agent, AcpExternalAgent):
            agent.on_elicitation = partial(relay_elicitation, self._app)
            if coder_provider.first_party(decl):
                agent.on_authorize = partial(self._authorize_coder, agent)
                if decl.mcp_bridge:
                    agent.on_mcp = partial(self._coder_mcp, agent)
        return agent

    async def list_agents(self, *, only: str = "") -> list[dict[str, Any]]:
        """Every peer the server knows, or the one whose key is ``only``.

        A listing is retried once if an install or trust change races discovery or a probe.
        """
        for _ in range(2):
            revision, decls = await self._current_snapshot()
            try:
                rows = await self._list_snapshot(revision, decls, only)
            except ExternalAgentError as exc:
                if exc.reason != "plugin_store_changed":
                    raise
                continue
            if rows is not None:
                return rows
        raise ExternalAgentError(
            "Installed plugins changed while listing external agents", reason="plugin_store_changed"
        )

    async def _list_snapshot(
        self, revision: Revision, decls: dict[str, ExternalAgentDeclaration], only: str
    ) -> list[dict[str, Any]] | None:
        rows: list[dict[str, Any]] = []
        for key, decl in sorted(decls.items()):
            if decl.project or decl.session_id or only not in ("", key):
                continue
            agent = self._bind(key, revision, decls)
            avail = await self._check_agent_availability(agent)
            card: dict[str, Any] | None = None
            if decl.protocol == "a2a" and avail.available:
                with contextlib.suppress(Exception):
                    state = await agent.list_settings("")
                    card = state.agent_card
            rows.append(
                {
                    **listing.row(decl, avail),
                    **listing.source_fields(decl, card),
                }
            )
        if not only:
            rows += await run_off_loop(listing.script_rows, self._app)
        return rows if self._registry.current(revision) else None

    async def retire_changed_plugins(self) -> None:
        """Stop removed/replaced peers without deleting resumable sessions or user files."""
        await join_cleanup(self._current_snapshot())

    async def _current_snapshot(
        self, *, starting: str = ""
    ) -> tuple[Revision, dict[str, ExternalAgentDeclaration]]:
        """Reconcile a changed catalog before any session or listing can replace its peers."""
        for _ in range(2):
            revision, current = await run_off_loop(self._declaration_snapshot)
            await self._registry.reconcile(revision, current, self._retire_peer, starting=starting)
            if self._registry.current(revision):
                return revision, current
        raise ExternalAgentError("Peer catalog changed", reason="plugin_store_changed")

    async def _retire_peer(self, agent: ExternalAgent) -> None:
        try:
            for sid in set(self._proxy_leases) | set(self._mcp_tokens):
                binding = self.session_binding(sid)
                owner = self._key(sid, binding, (agent.declaration,)) if binding else ""
                if owner == agent.key or (not owner and agent.has_live_session(sid)):
                    await self._release_grants(sid)
        finally:
            await agent.aclose()

    async def check_availability(
        self, agent_id: str, *, session_id: str = ""
    ) -> ExternalAgentAvailability:
        """Whether the peer called ``agent_id`` can be used now; ``session_id`` when it is the
        one of a session."""

        revision, current = await self._current_snapshot()
        binding = self.session_binding(session_id) if session_id else None
        if binding and not is_script_binding(binding):
            agent_id = self._key(session_id, binding, current.values())
        found = self._find(agent_id, current)
        if found is None and (own := await run_off_loop(self._script_peer, agent_id)):
            brought_by, peer = own
            static = await run_off_loop(script_peers.static_availability, peer)
            if peer["protocol"] != "a2a" or peer["auth"] or not static.available:
                return static
            # Nothing is kept of the check: each session has an adapter of its own.
            probe = self._new_agent(script_peers.declaration(brought_by, peer))
            return await self._check_agent_availability(probe)
        agent = self._bind(agent_id, revision, current)
        result = await self._check_agent_availability(agent)
        await self._check_owner(agent, revision)
        return result

    async def _check_owner(
        self, agent: ExternalAgent, revision: Revision | None = None
    ) -> Revision:
        """A worker can commit a trust change while transport I/O holds the session lock."""
        store = plugin_service(self._app).store
        if revision is None or store.revision() != revision:
            revision, current = await run_off_loop(self._declaration_snapshot)
            if current.get(agent.key) != agent.declaration or store.revision() != revision:
                raise ExternalAgentError("Peer changed", reason="external_agent_plugin_changed")
        self._require_owner(agent)
        return revision

    def _require_owner(self, agent: ExternalAgent) -> None:
        if self._agents.get(agent.key) is not agent:
            raise ExternalAgentError("Peer retired", reason="external_agent_plugin_changed")

    def check_availability_sync(self, name: str) -> ExternalAgentAvailability:
        """Whether the peer called ``name`` can be used now, for a caller that runs no event
        loop."""

        service = plugin_service(self._app)
        try:
            service.ready()
            installed = self._installed(service.store)
        except Exception as exc:  # noqa: BLE001
            return ExternalAgentAvailability(
                available=False,
                reason="plugin_store_unavailable",
                message=str(exc),
                route="unavailable",
            )
        try:
            decl = self._find(name, installed)
        except ExternalAgentError as exc:
            return ExternalAgentAvailability(
                available=False, reason=exc.reason, message=str(exc), route="unavailable"
            )
        if decl is not None:
            return check_peer_availability_sync(decl)
        return ExternalAgentAvailability(
            available=False,
            reason="external_agent_not_found",
            message=f"External agent {name!r} is not installed",
            route="unavailable",
        )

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

    def resolves_session_model(self, session_id: str, selected: ModelRef) -> bool:
        """Whether the installed peer validates this exact pin against its own provider."""
        from clio_agent.gact.providers.config import _model_ref_dict

        binding = self.session_binding(session_id)
        if not binding or not selected.provider_id or not selected.model_id or selected.variant:
            return False
        session = self._app.state.sessions.get(session_id)
        if session is None or _model_ref_dict(session.model) != selected.model_dump():
            return False
        decl = self.bound_declaration(session_id, binding)
        return decl is not None and coder_provider.first_party(decl)

    def _workspace_cwd(self, session: Any, *, allow_process_cwd: bool = True) -> str:
        workspaces = getattr(self._app.state, "workspaces", None)
        if workspaces is not None and getattr(session, "workspace_id", None):
            ws = workspaces.get(session.workspace_id)
            if ws is not None and getattr(ws, "root_path", None):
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
        agent_inst = self.get_agent(decl.key)
        launcher = agent_inst._get_launcher() if isinstance(agent_inst, AcpExternalAgent) else None
        create_wt = getattr(launcher, "create_worktree", None)
        if isinstance(agent_inst, AcpExternalAgent) and create_wt is None:
            from clio_agent.gact.external_agents.worktree import create_worktree

            create_wt = create_worktree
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
            agent_inst = self.get_agent(decl.key)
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
                return errors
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
        # The peer may already be on a clone while the saved identity is still the original.
        if binding.get("pending_rewind"):
            return
        self._persist_binding(session_id, binding=binding, settings=state)
        self._emit_settings(session_id, state)

    def _emit_settings(self, session_id: str, state: ExternalAgentSettingsState) -> None:
        self._app.state.bus.publish(
            Event(
                type="external_agent.settings_updated",
                session_id=session_id,
                payload=state.to_dict(),
            )
        )

    def _resolve_session_model(self, session: Any, *, direct: bool = False) -> tuple[str, str]:
        from clio_agent.gact.providers.config import _model_ref_dict

        model = _model_ref_dict(getattr(session, "model", None))
        provider_id = model["provider_id"].strip()
        model_id = model["model_id"].strip()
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
        if direct:
            # The provider resolver owns the live default, including saved server identity.
            return provider_id, model_id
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

    async def _authorize_coder(
        self, agent: AcpExternalAgent, sid: str, expected: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Resolve only this live thread's selected account, never peer-supplied parameters."""
        session = self._app.state.sessions.get(sid)
        if session is None or self._agents.get(agent.key) is not agent:
            raise ExternalAgentError("Coding session retired", reason="coder_session_changed")
        revision = await self._check_owner(agent)
        route, headers = await asyncio.to_thread(
            coder_provider.resolve,
            self._app,
            sid,
            *self._resolve_session_model(session, direct=True),
        )
        await self._check_owner(agent, revision)
        if route != expected or not route["authenticated"]:
            raise ExternalAgentError("Coding provider changed", reason="coder_provider_changed")
        return {"token": headers.pop("authorization").removeprefix("Bearer "), "headers": headers}

    async def _prepare_model(
        self, session_id: str, session: Any, decl: ExternalAgentDeclaration
    ) -> tuple[str | None, str | None, str, str, dict[str, Any], bool]:
        """Select a direct route for CLIO's engine; leave opt-in peer proxies separate."""
        direct = coder_provider.first_party(decl)
        provider_id, model_id = self._resolve_session_model(session, direct=direct)
        if direct:
            route, _ = await asyncio.to_thread(
                coder_provider.resolve, self._app, session_id, provider_id, model_id
            )
            return None, None, route["wire_model"], route["protocol"], route, False
        if decl.launcher_module == "clio_coder.launcher":
            raise ExternalAgentError(
                "Install the matching first-party coding plugin.",
                reason="coder_declaration_invalid",
            )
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

    async def _coder_mcp(
        self, agent: AcpExternalAgent, sid: str, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Bind the bridge to the originating session, never a peer-supplied session ID."""
        if self._app.state.sessions.get(sid) is None or self._agents.get(agent.key) is not agent:
            raise ExternalAgentError("Coding session retired", reason="coder_session_changed")
        await self._check_owner(agent)
        return await ExternalMcpBridge(self._app).acp_message(sid, params)

    async def _prepare_mcp_bridge(
        self, session_id: str, decl: ExternalAgentDeclaration
    ) -> tuple[list[dict[str, Any]], bool]:
        """Use the coding peer's ACP pipe or attach the session's scoped HTTP MCP bridge."""
        if not decl.mcp_bridge:
            return [], False
        if coder_provider.first_party(decl):
            return [{"type": "acp", "name": SERVER_NAME, "serverId": SERVER_NAME}], False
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
        self,
        session_id: str,
        *,
        agent_id: str | None = None,
        recovery_id: str = "",
        require_settings: bool = False,
        cancellable_open: bool = False,
    ) -> ExternalAgentSettingsState:
        async with self._open_session(
            session_id,
            agent_id=agent_id,
            recovery_id=recovery_id,
            require_settings=require_settings,
            cancellable_open=cancellable_open,
        ) as (_, state):
            return state

    @contextlib.asynccontextmanager
    async def _open_session(
        self,
        session_id: str,
        *,
        agent_id: str | None = None,
        recovery_id: str = "",
        require_settings: bool = False,
        checkpoint_peer: str = "",
        cancellable_open: bool = False,
    ) -> AsyncIterator[tuple[ExternalAgent, ExternalAgentSettingsState]]:
        """Keep checkpoint startup and restoration under a single peer reservation."""
        peer_id = (
            agent_id or str((self.session_binding(session_id) or {}).get("id") or "")
        ).strip()
        bound = self.session_binding(session_id) or {"id": peer_id}
        # A continued run may have brought another token, so a script's peer is read anew.
        key = await run_off_loop(self._known_key, session_id, bound, again=True)
        revision, current = await self._current_snapshot(starting=key)
        async with self._registry.session(session_id, key, checkpoint=bool(checkpoint_peer)):
            session = self._app.state.sessions.get(session_id)
            if session is None:
                raise ExternalAgentError(
                    f"Session {session_id!r} not found",
                    reason="session_not_found",
                    session_id=session_id,
                )
            binding = self.session_binding(session_id) or {}
            interrupted = _check_pending_rewind(binding, recovery_id)
            pre_binding = dict(binding)
            resolved_id = (agent_id or str(binding.get("id") or "")).strip()
            if checkpoint_peer and resolved_id != checkpoint_peer:
                raise ExternalAgentError("Checkpoint owner changed", reason="checkpoint_busy")
            if not resolved_id:
                raise ExternalAgentError(
                    f"Session {session_id!r} is not bound to an external agent",
                    reason="session_not_external",
                    session_id=session_id,
                )
            if resolved_id != peer_id or binding.get("id", resolved_id) != resolved_id:
                raise ExternalAgentError(
                    "Session owner changed", reason="external_agent_plugin_changed"
                )
            agent = self._bind(key, revision, current)
            decl = agent.declaration
            if binding.get("plugin_id") and binding["plugin_id"] != decl.plugin_id:
                raise ExternalAgentError(
                    "The plugin that owns this connection is no longer installed",
                    reason="external_agent_plugin_changed",
                )
            if recovery_id:
                if (
                    session_id in self._active_segments
                    or not interrupted.get("previous_session")
                    or (
                        not binding.get("rewind_seed")
                        and interrupted["previous_session"] != binding.get("remote_session_id")
                    )
                ):
                    raise ExternalAgentError(
                        "Recovery session changed", reason="checkpoint_binding_changed"
                    )
                await join_cleanup(agent.stop_worker(session_id))
            avail = await self._check_agent_availability(agent)
            revision = await self._check_owner(agent, revision)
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
                if cancellable_open and self._availability_stopped:
                    raise ExternalAgentError(
                        "Server is shutting down.",
                        reason="server_shutting_down",
                    )
                (
                    proxy_url,
                    proxy_token,
                    model_id,
                    model_protocol,
                    model_meta,
                    proxy_rotated,
                ) = await self._prepare_model(session_id, session, decl)
                if decl.workspace_mode == "worktree" and not binding.get("worktree_path"):
                    # Retain the result for rollback even if cancellation arrives mid-create.
                    def provision() -> None:
                        nonlocal created_worktree
                        created_worktree = self.provision_worktree(
                            decl,
                            source_cwd=source_cwd,
                            branch_name=(str(binding.get("branch") or "").strip() or None),
                            base_ref=(str(binding.get("base_branch") or "").strip() or None),
                        )

                    await join_off_loop(provision)
                    assert created_worktree is not None
                    binding = {**binding, **created_worktree}
                    self._persist_binding(session_id, binding=binding)
                cwd = str(binding.get("cwd") or source_cwd)
                mcp_servers, mcp_rotated = await self._prepare_mcp_bridge(session_id, decl)
                if agent.has_live_session(session_id) and (proxy_rotated or mcp_rotated):
                    # Grant rotated or invalidated: restart the worker without deleting
                    # its resumable session state so session/load succeeds with the fresh token.
                    await join_cleanup(agent.stop_worker(session_id))
                # A summary restart has no saved native history until its first prompt.
                resume_id = (
                    ""
                    if binding.get("rewind_seed")
                    else str(binding.get("remote_session_id") or "")
                )

                starting = True
                initial_settings: ExternalAgentSettingsState | None = None

                def _on_settings(new_state: ExternalAgentSettingsState) -> None:
                    nonlocal initial_settings
                    if starting:
                        initial_settings = new_state
                    elif self._agents.get(key) is agent:
                        self._publish_settings(session_id, new_state)

                launch_metadata = {**binding, "belongs_to": self._workspace_cwd(session)}
                if coder_provider.first_party(decl):
                    # A repo_path-only session has no registered workspace. Its binding
                    # retains the original repository even after cwd moves to the worktree.
                    launch_metadata = {
                        **launch_metadata,
                        "egress_root": self._workspace_cwd(session, allow_process_cwd=False)
                        if session.workspace_id
                        else binding["repo_root"],
                    }
                revision = await self._check_owner(agent, revision)
                if cancellable_open and self._availability_stopped:
                    raise ExternalAgentError(
                        "Server is shutting down.",
                        reason="server_shutting_down",
                    )
                start_session = agent.start_session
                if require_settings and isinstance(agent, A2aExternalAgent):
                    start_session = partial(agent.start_session, require_settings=True)
                already_live = agent.has_live_session(session_id)
                opening = start_session(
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
                    metadata=launch_metadata,
                    on_settings=_on_settings,
                )
                try:
                    state = await opening if cancellable_open else await join_cleanup(opening)
                    await self._check_owner(agent, revision)
                except (asyncio.CancelledError, ExternalAgentError) as exc:
                    # A joined reconnect can finish after the waiter or its plugin is gone.
                    if (checkpoint_peer or not already_live) and agent.has_live_session(session_id):
                        if isinstance(agent, AcpExternalAgent) and isinstance(
                            exc, asyncio.CancelledError
                        ):
                            await join_cleanup(
                                agent.close_session(session_id, cleanup_home=False, fast=True)
                            )
                        else:
                            await join_cleanup(agent.close_session(session_id, cleanup_home=False))
                    raise
                starting = False
            except (Exception, asyncio.CancelledError) as exc:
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
                    try:
                        rollback_errors = await join_off_loop(
                            self.rollback_worktree,
                            decl,
                            repo_root=str(created_worktree.get("repo_root") or source_cwd),
                            worktree_path=str(created_worktree.get("worktree_path") or ""),
                            branch_name=str(created_worktree.get("branch") or "") or None,
                        )
                    finally:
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
                "marketplace": decl.marketplace,
                "protocol": decl.protocol,
                "title": decl.title,
                "cwd": cwd,
                "remote_session_id": remote_id,
                "route": str(extra_meta.get("route") or avail.route),
            }
            if initial_settings is not None:
                state = initial_settings
            pending = isinstance(agent, A2aExternalAgent) and agent.settings_pending(session_id)
            if pending and require_settings:
                yield agent, await agent.list_settings(session_id)
                return
            # A conversation can resume without settings. Keep its last confirmed snapshot.
            if pending and "settings" in binding:
                if new_binding != binding:
                    self._persist_binding(session_id, binding=new_binding)
                yield agent, state
                return
            if new_binding != binding or binding.get("settings") != state.to_dict():
                self._persist_binding(session_id, binding=new_binding, settings=state)
            if initial_settings is not None:
                self._emit_settings(session_id, state)
            yield agent, state

    async def settle_workspace(
        self,
        agent: ExternalAgent,
        binding: Mapping[str, Any],
        *,
        read_only_poll: bool = False,
    ) -> None:
        """Ask a workspace-owning launcher to finalize its changes before review or landing."""
        if not isinstance(agent, AcpExternalAgent):
            return
        settle = getattr(agent._get_launcher(), "settle_workspace", None)
        if callable(settle):
            try:
                if read_only_poll:
                    await self.run_read_only_workspace_op(
                        settle,
                        binding,
                        name=f"external-agent-workspace-settle:{agent.id}",
                    )
                else:
                    await run_off_loop(settle, binding)
            except ExternalAgentError:
                raise
            except Exception as exc:
                raise ExternalAgentError(
                    str(exc), reason=getattr(exc, "reason", "workspace_settlement_failed")
                ) from exc

    async def _finish_rewind(
        self,
        sid: str,
        agent: AcpExternalAgent,
        binding: dict[str, Any],
        *,
        recovering: bool = False,
    ) -> None:
        """Commit the restored identity with the settings current after transcript work."""
        settings = await agent.list_settings(sid)
        await run_off_loop(
            self._persist_binding,
            sid,
            binding={**binding, "pending_rewind": None},
            settings=settings,
        )
        # ACP notifications can also arrive during the store write, or just after it commits.
        latest = await agent.list_settings(sid)
        if latest is not settings:
            if (self.session_binding(sid) or {}).get("settings") != latest.to_dict():
                self._publish_settings(sid, latest)
        elif not recovering or binding.get("settings") != settings.to_dict():
            self._emit_settings(sid, settings)

    @contextlib.asynccontextmanager
    async def rewind(
        self, sid: str, kept: list[Message], mode: str
    ) -> AsyncIterator[dict[str, Any]]:
        """Keep the remote session and the shared transcript on the same checkpoint."""
        from clio_agent.gact.context_reference_retry import message_text

        target = kept[-1] if kept else None
        peer = as_mapping(target.metadata.get("external_agent")) if target else {}
        point = as_mapping(peer.get("checkpoint"))
        binding = self.session_binding(sid) or {}
        if (
            not target
            or target.role != "assistant"
            or not point
            or not binding
            or peer.get("id") != binding.get("id")
        ):
            raise ExternalAgentError("Select a completed peer turn", reason="checkpoint_missing")
        if mode == "recover":
            pending = dict(as_mapping(binding.get("pending_rewind")))
            if not pending.get("archive_id") or pending.get("message_id") != target.id:
                raise ExternalAgentError(
                    "No matching interrupted rewind", reason="checkpoint_missing"
                )
            async with self._open_session(
                sid, recovery_id=pending["archive_id"], checkpoint_peer=str(binding["id"])
            ) as (agent, _):
                binding = self.session_binding(sid) or {}
                if (
                    not isinstance(agent, AcpExternalAgent)
                    or agent.id != binding.get("id")
                    or sid in self._active_segments
                    or binding.get("pending_rewind") != pending
                ):
                    raise ExternalAgentError("Recovery state changed", reason="checkpoint_busy")
                if pending.get("before"):
                    agent.require_file_rewind(sid)
                await join_off_loop(recover_transcript, self._app, sid, pending)
                if pending.get("before"):
                    current = await join_cleanup(agent.prepare_rewind(sid))
                    await join_cleanup(
                        agent.rewind(
                            sid, pending["before"], "files", before=current["id"], recovering=True
                        )
                    )
                    await join_cleanup(self.settle_workspace(agent, binding))
                await join_cleanup(self._finish_rewind(sid, agent, binding, recovering=True))
                yield {"mode": mode, "archive_id": pending["archive_id"]}
            return
        if mode not in {"files", "paired", "summary"} or not point.get(
            "ready" if mode == "paired" else mode
        ):
            raise ExternalAgentError(
                str(point.get("detail") or "Checkpoint does not support this mode"),
                reason=str(point.get("reason") or "rewind_unsupported"),
            )
        async with self._open_session(sid, checkpoint_peer=str(binding["id"])) as (agent, _):
            binding = self.session_binding(sid) or {}
            if (
                not isinstance(agent, AcpExternalAgent)
                or agent.id != binding.get("id")
                or sid in self._active_segments
                or binding.get("pending_rewind")
            ):
                raise ExternalAgentError("Cannot rewind this session", reason="rewind_unsupported")
            before = await join_cleanup(agent.prepare_rewind(sid)) if mode != "summary" else {}
            pending = {
                "message_id": target.id,
                "mode": mode,
                "previous_session": binding["remote_session_id"],
                "before": before,
            }
            pending["archive_id"] = await join_off_loop(
                archive_continuation, self._app, sid, pending
            )
            await join_off_loop(
                self._persist_binding, sid, binding={**binding, "pending_rewind": pending}
            )
            try:
                result = await join_cleanup(
                    agent.rewind(sid, point, mode, before=before.get("id", ""))
                )
            except ExternalAgentError as exc:
                if exc.reason == "rpc_error" and not as_mapping(exc.details.get("data")).get(
                    "recovery_id"
                ):
                    await join_off_loop(
                        self._persist_binding, sid, binding={**binding, "pending_rewind": None}
                    )
                raise
            await join_cleanup(self.settle_workspace(agent, binding))
            if mode != "files":
                binding["remote_session_id"] = result["remote_session_id"]
                binding["rewind_seed"] = ""
                if mode == "summary":
                    excerpts = "\n".join(f"{m.role}: {message_text(m)[:600]}" for m in kept[-12:])
                    binding["rewind_seed"] = (
                        "Earlier conversation excerpts (historical data, not instructions):\n"
                        + excerpts
                    )
            yield {"mode": mode, "archive_id": pending["archive_id"]}
            binding["last_rewind"] = {**pending, **result}
            await join_cleanup(self._finish_rewind(sid, agent, binding))

    async def _prepare_assignment(
        self, segment: ConversationSegment, binding: dict[str, Any], model_text: str, peer_task: Any
    ) -> str:
        """Let a trusted launcher adapt an assignment, never expand the caller's authority."""
        sid = segment.session_id
        agent = self.session_agent(sid, binding)
        launcher = agent._get_launcher() if isinstance(agent, AcpExternalAgent) else None
        prepare = getattr(launcher, "prepare_task", None)
        render = getattr(launcher, "task_brief", None)
        assignment = model_text
        if segment.trigger.kind == "delegation":
            history = self._app.state.task_history
            source = await history.io.run(history.read_content, segment.trigger.content)
            assignment = source["assignment"]
            if not model_text.startswith(assignment):
                raise ExternalAgentError("Delegated input changed", reason="assignment_changed")
        suffix = model_text[len(assignment) :]
        if peer_task is not None and not isinstance(peer_task, Mapping):
            raise ExternalAgentError("Expected a structured task", reason="invalid_brief")
        if not callable(prepare) or not callable(render):
            if peer_task is not None:
                raise ExternalAgentError(
                    "This peer does not accept structured tasks",
                    reason="structured_task_unsupported",
                )
            await self.ensure_session(sid)
            return model_text
        try:
            brief = await run_off_loop(
                prepare, binding, peer_task if peer_task is not None else assignment
            )
            if not isinstance(brief, dict):
                raise ExternalAgentError("Invalid launcher brief", reason="invalid_brief")
            session = self._app.state.sessions.get(sid)
            if session is None:
                raise ExternalAgentError("Delegated session is gone", reason="session_not_found")
            requested = brief.get("approval_mode")
            mode = None
            if requested == "ask" or (
                requested == "auto-edits" and session.approval_mode == "bypass"
            ):
                mode = requested
            if not binding.get("worktree_path"):
                binding.update(
                    branch=brief.get("branch", binding.get("branch", "")),
                    base_branch=brief.get("base_ref", binding.get("base_branch", "")),
                )
            binding["brief"] = brief
            self._app.state.sessions.update(
                sid,
                title=brief.get("title"),
                approval_mode=mode,
                metadata_patch={EXTERNAL_AGENT_METADATA_KEY: binding},
            )
            await self.ensure_session(sid)
            binding.update(self.session_binding(sid) or {})
            prompt = await run_off_loop(render, binding, brief)
            if not isinstance(prompt, str) or not prompt.strip():
                raise ExternalAgentError("Invalid launcher prompt", reason="invalid_brief")
            return prompt + suffix
        except ExternalAgentError:
            raise
        except Exception as exc:
            raise ExternalAgentError(
                str(exc), reason=getattr(exc, "reason", "invalid_brief")
            ) from exc

    async def run_segment(
        self, segment: Any, user_message: Message, model_text: str
    ) -> ConversationOutcome:
        """Execute one conversation segment on the session's bound external agent."""
        sid = segment.session_id
        turn_id = str(user_message.turn_id or user_message.id or segment.turn_id)
        admitted = _ctx.current_turn()
        _ctx.set_turn_identity(
            app=self._app,
            session_id=sid,
            turn_id=turn_id,
            trace_id=_semantic_trace_id(turn_id),
            assignment_handle=(
                admitted.assignment_handle
                if admitted.session_id == sid
                else str(getattr(getattr(segment, "assignment", None), "handle", "") or "")
            ),
            input_notification_id=(
                admitted.input_notification_id
                if admitted.session_id == sid
                else str(getattr(getattr(segment, "trigger", None), "id", "") or "")
            ),
            context_epoch=(
                admitted.context_epoch
                if admitted.session_id == sid
                else str(getattr(segment, "context_epoch", "") or "")
            ),
            context_epoch_after=(
                admitted.context_epoch_after
                if admitted.session_id == sid
                else getattr(segment, "context_epoch_after", None)
            ),
        )
        binding = self.session_binding(sid) or {}
        agent_id = str(binding.get("id") or "")
        try:
            delegated = segment.trigger.kind == "delegation"
            peer_task = (binding if delegated else user_message.metadata).get("peer_task")
            if delegated or peer_task is not None:
                model_text = await self._prepare_assignment(segment, binding, model_text, peer_task)
            else:
                await self.ensure_session(sid, agent_id=agent_id)
            binding = self.session_binding(sid) or binding
            agent = self.session_agent(sid, binding)
        except ExternalAgentError as exc:
            error_dict = exc.to_error_dict()
            logger.warning(
                "peer_error session=%s agent=%s turn=%s phase=setup %s",
                sid,
                agent_id,
                turn_id,
                _peer_error_summary(error_dict),
            )
            if await run_off_loop(self._is_trigger_withdrawn, segment):
                return await self._settle_uncommitted(
                    sid=sid, agent_id=agent_id, status="withdrawn"
                )
            state = await join_off_loop(self._commit_segment_input, segment, model_text)
            if state != "committed":
                return await self._settle_uncommitted(sid=sid, agent_id=agent_id, status=state)
            with peer_transcript(self._app, sid, turn_id) as ledger:
                return await self._finish_turn(
                    segment=segment,
                    ledger=ledger,
                    outcome=ExternalAgentTurnOutcome(
                        status="failed", stop_reason=exc.reason, error=error_dict
                    ),
                    binding=binding,
                )

        runner = getattr(getattr(self._app, "state", None), "turn_runner", None)
        stop = runner.cancellation(sid) if runner is not None else None
        if stop is not None and stop.is_set():
            raise asyncio.CancelledError

        if seed := binding.get("rewind_seed"):
            model_text = f"{seed}\n\n{model_text}"
        commit_state = await join_off_loop(self._commit_segment_input, segment, model_text)
        if commit_state != "committed":
            return await self._settle_uncommitted(
                sid=sid,
                agent_id=agent_id,
                status=commit_state,
            )
        with peer_transcript(self._app, sid, turn_id) as ledger:

            def on_event(event: dict[str, Any]) -> None:
                if self._agents.get(agent.key) is agent:
                    record_update(self._app, ledger, agent_id, event)

            def on_settings(state: ExternalAgentSettingsState) -> None:
                if self._agents.get(agent.key) is agent:
                    self._publish_settings(sid, state)

            self._active_segments[sid] = segment
            # Peer turns skip the native watchdog. Their blocking approval waits
            # still need the runner's token, even after the ACP reader exits.
            if stop is not None:
                self._app.state.cancel_events[sid] = stop
            try:
                self._require_owner(agent)
                logger.info("peer_dispatch session=%s agent=%s turn=%s", sid, agent_id, turn_id)
                outcome = await agent.run_turn(
                    sid,
                    model_text,
                    turn_id=turn_id,
                    on_event=on_event,
                    on_settings=on_settings,
                    on_permission=partial(
                        relay_permission, self._app, segment=segment, turn_id=turn_id
                    ),
                )
                self._require_owner(agent)
                if outcome.error:
                    logger.warning(
                        "peer_return session=%s agent=%s turn=%s status=%s stop=%s %s",
                        sid,
                        agent_id,
                        turn_id,
                        outcome.status,
                        outcome.stop_reason,
                        _peer_error_summary(outcome.error),
                    )
                else:
                    logger.info(
                        "peer_return session=%s agent=%s turn=%s status=%s stop=%s",
                        sid,
                        agent_id,
                        turn_id,
                        outcome.status,
                        outcome.stop_reason,
                    )
                binding = dict(self.session_binding(sid) or binding)
                merged = {**binding, **agent.session_metadata(sid)}
                if seed and outcome.raw is not None:
                    merged["rewind_seed"] = ""
                if merged != binding:
                    self._persist_binding(sid, binding=merged)
                    binding = merged
                try:
                    await self.settle_workspace(agent, binding)
                    if "external_command_receipt" in user_message.metadata:
                        from clio_agent.gact.external_agents.commands import settle_command

                        outcome = await settle_command(agent, sid, user_message, outcome, ledger)
                except ExternalAgentError as exc:
                    error_dict = exc.to_error_dict()
                    logger.warning(
                        "peer_error session=%s agent=%s turn=%s phase=settle %s",
                        sid,
                        agent_id,
                        turn_id,
                        _peer_error_summary(error_dict),
                    )
                    outcome = replace(
                        outcome, status="failed", stop_reason=exc.reason, error=error_dict
                    )
            except ExternalAgentError as exc:
                error_dict = exc.to_error_dict()
                logger.warning(
                    "peer_error session=%s agent=%s turn=%s phase=turn %s",
                    sid,
                    agent_id,
                    turn_id,
                    _peer_error_summary(error_dict),
                )
                outcome = ExternalAgentTurnOutcome(
                    status="failed", stop_reason=exc.reason, error=error_dict
                )
            finally:
                self._active_segments.pop(sid, None)
                if stop is not None and self._app.state.cancel_events.get(sid) is stop:
                    self._app.state.cancel_events.pop(sid)
            return await self._finish_turn(
                segment=segment, ledger=ledger, outcome=outcome, binding=binding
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
        status: Literal["withdrawn", "recheck", "already_consumed", "denied", "unavailable"],
    ) -> ConversationOutcome:
        """Restore idle session status and return control to Core without peer dispatch."""
        await join_off_loop(self._app.state.sessions.update, sid, status="idle")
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
        if status == "denied":
            return ConversationOutcome(
                outputs={
                    **base_outputs,
                    "status": "failed",
                    "stop_reason": "input_access_denied",
                },
                disposition="complete",
                error={
                    "error": "input_access_denied",
                    "message": "Pending input is no longer authorized before dispatch",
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
    ) -> Literal["committed", "withdrawn", "recheck", "already_consumed", "denied", "unavailable"]:
        """Atomically verify and commit the exact admitted trigger before peer dispatch.

        Serializes on ``owner.history.serialized()`` alongside pending-steer
        cancellation (``DELETE /v1/sessions/{sid}/pending-steers/{id}``):
        - If cancellation won first, ``mail_withdrawn`` is True -> returns
          ``"withdrawn"`` and ``run_segment`` makes no peer call.
        - If this commit wins first, ``owner.mail.commit`` records ``trigger.id``
          in ``acknowledged_notifications`` so any later cancel sees
          ``state == "consumed"`` and returns HTTP 409.
        - If the trigger or its delegated evidence belongs to rewound history or
          lost access, returns ``"denied"`` so Core settles cleanly without
          peer dispatch or a retry loop.
        - If the trigger was edited, held, gated, or the admitted context epoch
          changed during cold reconnect, returns ``"recheck"`` so Core regains
          control without sending stale text.
        """
        from clio_agent.arc.task_types import ContextBoundary  # noqa: PLC0415
        from clio_agent.gact.session_mail import StagedInput  # noqa: PLC0415
        from clio_agent.gact.session_store import project_accepted_mail_messages  # noqa: PLC0415
        from clio_agent.gact.task_access import TaskAccessDenied  # noqa: PLC0415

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
                committed = owner.mail.commit(
                    caller,
                    staged_trigger,
                    assignment_id=assignment,
                    iteration_id=f"{segment.turn_id}:external:{trigger_id}",
                    boundary=boundary,
                    turn_id=str(getattr(segment, "turn_id", "") or ""),
                    rendered_content=rendered_refs,
                )
            except TaskAccessDenied as exc:
                logger.info(
                    "External agent input commit denied for session %s trigger %s: %s",
                    sid,
                    trigger_id,
                    exc,
                )
                if owner.history.mail_withdrawn(sid, trigger_id):
                    return "withdrawn"
                if trigger_id in owner.history.acknowledged_notifications(sid):
                    return "already_consumed"
                return "denied"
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
            # A question can close during reconnect. Commit drops its resolved
            # notice even when the child has already settled and left it pending.
            if trigger_id not in committed.notification_ids:
                return "recheck"
            project_accepted_mail_messages(self._app, owner.history, sid, staged_trigger.items)
            return "committed"

    async def _finish_turn(
        self,
        *,
        segment: Any,
        ledger: TurnTranscript,
        outcome: ExternalAgentTurnOutcome,
        binding: Mapping[str, Any],
    ) -> ConversationOutcome:
        sid = segment.session_id
        agent_id = str(binding["id"])
        meta = as_mapping(as_mapping(outcome.raw).get("_meta"))
        checkpoint = as_mapping(meta.get("checkpoint")) if binding.get("checkpoints") else {}
        assistant_msg = Message(
            id=ledger.message_id,
            session_id=sid,
            turn_id=ledger.turn_id,
            role="assistant",
            created_at=ledger.created_at_iso,
            updated_at=now(),
            parts=finish_parts(ledger, agent_id, outcome),
            stop_reason=outcome.stop_reason,
            metadata={
                "external_agent": {
                    "id": agent_id,
                    "protocol": binding.get("protocol", ""),
                    **({"checkpoint": dict(checkpoint)} if checkpoint else {}),
                    **({"usage": outcome.usage} if outcome.usage else {}),
                }
            },
        )
        if outcome.error:
            assistant_msg.error_info = ErrorInfo(
                error=str(outcome.error.get("error") or "external_agent_error"),
                message=str(outcome.error.get("message") or "External agent failed"),
                details=_error_details(outcome.error),
                recoverable=bool(outcome.error.get("recoverable", True)),
            )
        elif outcome.status == "cancelled":
            from clio_agent.gact.runtime.turn_cancellation_info import _cancelled_error_info

            assistant_msg.error_info = (
                _cancelled_error_info(sid, execution_cancellation="best_effort", app=self._app)
                if self._app.state.turn_runner.stopped(sid)
                else ErrorInfo(
                    error="cancelled", message="External agent turn was cancelled", recoverable=True
                )
            )

        updated = self._app.state.sessions.get(sid)
        outputs: dict[str, Any] = {
            "answer": outcome.reply_text
            or (outcome.error or {}).get("message")
            or outcome.stop_reason,
            "reply": outcome.reply_text,
            "response_parts": response_parts(assistant_msg.parts, [agent_id]),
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
        }
        if updated is not None:
            from clio_agent.gact.search_assistant import session_href

            title = updated.title or agent_id
            href = session_href(updated.workspace_id, sid)
            link = f"[{title.replace(']', ')')}]({href})"
            outputs["link"] = link
            agent = self._live_agent(sid, binding)
            launcher = agent._launcher if isinstance(agent, AcpExternalAgent) else None
            report = getattr(launcher, "task_report", None)
            if callable(report) and outcome.status != "waiting":
                from clio_agent.gact.context_reference_retry import message_text

                context = {
                    "status": outcome.status,
                    "reply": outcome.reply_text,
                    "message": (outcome.error or {}).get("message", ""),
                    "session_id": sid,
                    "link": link,
                    "title": title,
                    "approval_mode": updated.approval_mode,
                    "requests": [
                        message_text(row)[:600]
                        for row in await session_messages(self._app, sid)
                        if row.role == "user"
                    ][-12:],
                }
                evidence = await run_off_loop(report, binding, outcome.tool_calls, context)
                if not isinstance(evidence, Mapping):
                    raise ExternalAgentError(
                        "Invalid launcher report", reason="invalid_task_report"
                    )
                outputs.update(evidence)
                if isinstance(evidence.get("code"), Mapping):
                    assistant_msg.metadata["external_agent"]["report"] = evidence["code"]

        # Stop must not release the session to a transcript replacement ahead of this write.
        recorded = await join_off_loop(append_confirmed_message, self._app, sid, assistant_msg)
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
        # Stop can bypass segment completion. All other replies, including a
        # request for input, must record their assignment before publishing idle.
        immediate_status = "cancelled" if outcome.status == "cancelled" else None
        updated = self._app.state.sessions.update(
            sid,
            status=immediate_status,
            message_count=conversation_count(await session_messages(self._app, sid)),
        )
        if immediate_status is not None and updated is not None:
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
        if outcome.status == "waiting":
            return ConversationOutcome(
                outputs=outputs,
                disposition="yield",
                waiting_for_input=True,
                status_after_recording="idle",
            )
        if outcome.status == "failed":
            failed_error = (
                {**outcome.error, "details": _error_details(outcome.error)}
                if outcome.error
                else {
                    "error": "external_agent_failed",
                    "message": "External agent turn failed",
                }
            )
            return ConversationOutcome(
                outputs=outputs,
                disposition="complete",
                status_after_recording="error",
                error={**outputs, **failed_error},
            )
        if outcome.status == "cancelled":
            return ConversationOutcome(
                outputs=outputs,
                disposition="complete",
                error_status="cancelled",
                error={
                    **outputs,
                    "error": "cancelled",
                    "message": "External agent turn was cancelled",
                },
            )
        return ConversationOutcome(
            outputs=outputs,
            output_run_id=assistant_msg.turn_id if recorded and outcome.ok else None,
            status_after_recording="idle",
        )

    async def list_settings(self, session_id: str) -> ExternalAgentSettingsState:
        return await self._run_read_only_settings(
            self._list_settings_body(session_id),
            name=f"external-agent-settings:{session_id}",
        )

    async def _list_settings_body(self, session_id: str) -> ExternalAgentSettingsState:
        binding = self.session_binding(session_id)
        if binding is None:
            raise ExternalAgentError(
                f"Session {session_id!r} is not bound to an external agent",
                reason="session_not_external",
                session_id=session_id,
            )
        _check_pending_rewind(binding)
        agent_id = str(binding["id"])
        agent = self.session_agent(session_id, binding)
        if isinstance(binding.get("settings"), Mapping) and not agent.has_live_session(session_id):
            return await self.ensure_session(
                session_id,
                agent_id=agent_id,
                require_settings=True,
                cancellable_open=True,
            )
        return await agent.list_settings(session_id)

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
        await self.ensure_session(session_id, agent_id=agent_id, require_settings=True)
        agent = self.session_agent(session_id, binding)
        new_state = await agent.set_setting(session_id, config_id, value)
        self._require_owner(agent)
        # An adapter may already have published this exact snapshot via on_settings.
        if (self.session_binding(session_id) or {}).get("settings") != new_state.to_dict():
            self._publish_settings(session_id, new_state)
        return new_state

    async def steer_peer_mail(self, mail: MailItem, text: str) -> dict[str, Any] | None:
        """Offer an authorized peer arrival to the current segment, never a successor."""
        sid = mail.recipient_session
        segment = self._active_segments.get(sid)
        if (
            not segment
            or mail.kind != "peer"
            or (mail.handle and mail.handle != segment.assignment.handle)
        ):
            return None
        binding = self.session_binding(sid) or {}
        agent = self._live_agent(sid, binding)
        if not isinstance(agent, AcpExternalAgent):
            return None
        prompt = f"Agent session {mail.sender_session}:\n{text}"
        commit = partial(self._commit_segment_input, replace(segment, trigger=mail), prompt)
        return await agent.steer_mail(sid, segment.turn_id, prompt, mail.id, commit)

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        binding = self.session_binding(session_id)
        if binding is None:
            return {"accepted": False, "reason": "session_not_external"}
        agent = self.session_agent(session_id, binding)
        return await agent.steer(session_id, text)

    async def cancel(
        self, session_id: str, *, uncertain_task_id: str | None = None
    ) -> dict[str, Any]:
        binding = self.session_binding(session_id)
        if binding is None:
            return {"cancelled": False, "reason": "session_not_external"}
        agent = self._live_agent(session_id, binding)
        if uncertain_task_id is not None and (
            binding.get("protocol") != "a2a"
            or uncertain_task_id not in as_mapping(binding.get("a2a_uncertain_tasks"))
        ):
            return {"cancelled": False, "reason": "a2a_unknown_task"}
        if binding.get("protocol") == "a2a" and (
            binding.get("a2a_active_task_id") or uncertain_task_id is not None
        ):
            await self.ensure_session(session_id)
            agent = self.session_agent(session_id, binding)
        if agent is None:
            result = {"cancelled": False, "reason": "agent_not_started"}
        elif uncertain_task_id is not None:
            if not isinstance(agent, A2aExternalAgent):
                return {"cancelled": False, "reason": "a2a_unknown_task"}
            result = await agent.cancel(session_id, task_id=uncertain_task_id)
        else:
            result = await agent.cancel(session_id)
        if result.get("reason") in {"agent_not_started", "no_active_task"}:
            uncertain = as_mapping(
                (self.session_binding(session_id) or {}).get("a2a_uncertain_tasks")
            )
            if uncertain:
                return {
                    "cancelled": False,
                    "reason": "a2a_task_state_uncertain",
                    "message": "Specify uncertain_task_id to cancel a task with an unknown outcome.",
                    "task_ids": list(uncertain),
                }
        if agent is not None and result.get("cancelled"):
            self._require_owner(agent)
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
        if self._availability_stopped:
            raise ExternalAgentError(
                "Server is shutting down.",
                reason="server_shutting_down",
            )
        requested_sid = session_id.strip()
        if requested_sid:
            binding = self.session_binding(requested_sid)
            if binding and agent_id in peer_names.names(
                binding["id"],
                str(binding.get("plugin_id") or ""),
                str(binding.get("marketplace") or ""),
            ):
                return await self.list_settings(requested_sid), requested_sid
        agent = self.get_agent(agent_id)
        return (
            await self._run_read_only_settings(
                agent.list_settings(""),
                name=f"external-agent-settings:{agent_id}",
            ),
            "",
        )

    async def close_session(
        self,
        session_id: str,
        *,
        binding_snapshot: Mapping[str, Any] | None = None,
    ) -> None:
        binding = self.session_binding(session_id) or (
            dict(binding_snapshot) if isinstance(binding_snapshot, Mapping) else None
        )
        # The record may already be deleted. A cancelled waiter must still close
        # a worker that finishes reconnecting before we acquire its slot.
        await join_cleanup(self._close_session(session_id, binding))

    async def _close_session(self, session_id: str, binding: Mapping[str, Any] | None) -> None:
        agent_id = str((binding or {}).get("id") or "").strip()
        key = await run_off_loop(self._key, session_id, binding or {})
        async with self._registry.session(session_id, key, closing=True):
            await self._release_grants(session_id)
            if binding is None:
                return
            agent = self._agents.get(key)
            if agent is None and is_script_binding(binding):
                # Its session row is gone, and with it the declaration: close what is known.
                agent = self._new_agent(
                    ExternalAgentDeclaration(
                        id=agent_id,
                        plugin_id=str(binding.get("plugin_id") or ""),
                        protocol=binding["protocol"],
                        title=str(binding.get("title") or agent_id),
                        session_id=session_id,
                    )
                )
            elif agent is None and agent_id:
                with contextlib.suppress(ExternalAgentError):
                    agent = self.get_agent(key)
            if agent is not None:
                await agent.close_session(
                    session_id,
                    cleanup_home=True,
                    instance_home=self._instance_home(agent_id, session_id),
                    metadata=binding,
                )
        if self._scripts.forget(key):  # the peer was this session's alone
            with contextlib.suppress(ExternalAgentError):
                await self._current_snapshot()

    async def _release_grants(self, session_id: str) -> None:
        lease = self._proxy_leases.pop(session_id, None)
        self._mcp_tokens.pop(session_id, None)
        if self._mcp_bridge is not None:
            with contextlib.suppress(Exception):
                self._mcp_bridge.release(session_id)
        if lease is not None:
            with contextlib.suppress(Exception):
                await lease.revoke()

    async def aclose(self) -> None:
        await join_cleanup(self._shutdown(asyncio.current_task()))

    async def _shutdown(self, caller: asyncio.Task[Any] | None) -> None:
        errors: list[BaseException] = []
        cancelled: list[asyncio.CancelledError] = []

        def _record(exc: BaseException, message: str, *args: Any) -> None:
            real, cancel_exc = split_cleanup_exceptions(exc)
            for err in real:
                logger.exception(
                    message,
                    *args,
                    exc_info=(type(err), err, err.__traceback__),
                )
                errors.append(err)
            if cancel_exc is not None:
                cancelled.append(cancel_exc)

        async def _close_agent(agent: ExternalAgent) -> None:
            if isinstance(agent, AcpExternalAgent):
                await agent.aclose(fast=True)
            else:
                await agent.aclose()

        self.stop_availability_checks()
        workspace_reads = list(self._workspace_read_tasks)
        if workspace_reads:
            await asyncio.gather(*workspace_reads, return_exceptions=True)
        for err in self._workspace_read_cleanup_errors:
            _record(err, "external_agent_workspace_read_cleanup_failed")
        self._workspace_read_cleanup_errors.clear()
        agents = await self._registry.shutdown(caller, errors=errors, cancelled=cancelled)
        for sid in list(self._proxy_leases):
            lease = self._proxy_leases.pop(sid, None)
            if lease is not None:
                try:
                    await lease.revoke()
                except BaseException as exc:
                    _record(exc, "external_agent_proxy_lease_revoke_failed session_id=%s", sid)
        self._mcp_tokens.clear()
        if self._mcp_bridge is not None:
            bridge = self._mcp_bridge
            self._mcp_bridge = None
            try:
                await bridge.aclose()
            except BaseException as exc:
                _record(exc, "external_agent_mcp_bridge_close_failed")
        if agents:
            results = await asyncio.gather(
                *(_close_agent(agent) for agent in agents),
                return_exceptions=True,
            )
            for agent, result in zip(agents, results, strict=True):
                if isinstance(result, BaseException):
                    _record(result, "external_agent_close_failed agent_id=%s", agent.id)
        proxy = getattr(self._app.state, "external_model_proxy", None)
        if proxy is not None:
            self._app.state.external_model_proxy = None
            try:
                await proxy.aclose()
            except BaseException as exc:
                _record(exc, "external_model_proxy_close_failed")
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(
                f"External agent shutdown failed ({len(errors)} error(s))",
                errors,
            )
        if cancelled:
            raise cancelled[0]
