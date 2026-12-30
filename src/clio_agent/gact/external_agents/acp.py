"""ACP (Agent Client Protocol v1) implementation of :class:`ExternalAgent`."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import threading
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from typing import Any
from uuid import uuid4

from clio_agent import __version__
from clio_agent.gact.external_agents import coder_provider
from clio_agent.gact.external_agents.acp_launch import (
    build_launch_plan,
    check_command_availability,
    check_launcher_availability_async,
    current_platform_name,
    load_launcher,
    service_refusal,
)
from clio_agent.gact.external_agents.acp_paths import PathMapper
from clio_agent.gact.external_agents.acp_turn import AcpSession, ActiveTurn, answered, outcome
from clio_agent.gact.external_agents.lifetime import split_cleanup_exceptions
from clio_agent.gact.external_agents.peer_process import PeerProcess
from clio_agent.gact.external_agents.settings import (
    replace_settings_state,
    validate_setting_value,
)
from clio_agent.gact.external_agents.types import (
    EventCallback,
    ExternalAgent,
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentLauncher,
    ExternalAgentLaunchPlan,
    ExternalAgentSettingsState,
    ExternalAgentTurnOutcome,
    PermissionCallback,
    SettingsCallback,
    as_mapping,
    sanitize_error_diagnostics,
)
from clio_agent.gact.off_loop import join_cleanup, join_off_loop, run_off_loop

logger = logging.getLogger(__name__)

_INIT_TIMEOUT_S = 30.0
_SESSION_TIMEOUT_S = 30.0
_CONFIG_TIMEOUT_S = 20.0
_PROMPT_TIMEOUT_S = 3600.0
#: How long a program told ``session/cancel`` may take to answer the prompt, and after that
#: to end on its closed input, before it is terminated.
_CANCEL_ANSWER_S = 5.0
_CANCEL_EXIT_S = 2.0


async def load() -> None:
    """Import the protocol's SDK, before anything here uses it.

    It costs up to a second and, in a packaged CLIO, may wait for the packages that are
    unpacked after the first start. So it happens for the first ACP program, off the event
    loop, and not when the server starts.
    """
    await run_off_loop(importlib.import_module, "clio_agent.gact.external_agents.acp_client")


class AcpExternalAgent(ExternalAgent):
    """External agent speaking ACP v1 over stdio, through the protocol's SDK."""

    protocol = "acp"

    def __init__(self, declaration: ExternalAgentDeclaration) -> None:
        super().__init__(declaration)
        self._sessions: dict[str, AcpSession] = {}
        self._closing_sessions: dict[int, tuple[AcpSession, int]] = {}
        self._launcher: ExternalAgentLauncher | None = None
        self._launcher_loaded = False
        self.paths = PathMapper(self._get_launcher)
        self._launch_plan_locks: dict[str, tuple[threading.Lock, int]] = {}
        self._launch_plan_locks_guard = threading.Lock()
        self.on_authorize: Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None = (
            None
        )
        self.on_mcp: Callable[[str, Mapping[str, Any]], Awaitable[dict[str, Any]]] | None = None
        self.on_elicitation: (
            Callable[[str, Mapping[str, Any], asyncio.Event], Awaitable[dict[str, Any]]] | None
        ) = None

    @contextlib.contextmanager
    def _session_fs_lock(self, session_id: str) -> Iterator[None]:
        """Serialize off-loop launch-plan prep and session-home cleanup per session."""
        with self._launch_plan_locks_guard:
            lock, waiters = self._launch_plan_locks.get(session_id, (threading.Lock(), 0))
            self._launch_plan_locks[session_id] = (lock, waiters + 1)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()
            with self._launch_plan_locks_guard:
                current = self._launch_plan_locks.get(session_id)
                if current is not None and current[0] is lock:
                    if current[1] <= 1:
                        self._launch_plan_locks.pop(session_id, None)
                    else:
                        self._launch_plan_locks[session_id] = (lock, current[1] - 1)

    def _get_launcher(self) -> ExternalAgentLauncher | None:
        if not self._launcher_loaded:
            self._launcher = load_launcher(self.declaration)
            self._launcher_loaded = True
        return self._launcher

    async def check_availability(self) -> ExternalAgentAvailability:
        current = current_platform_name()
        if self.declaration.platforms and current not in self.declaration.platforms:
            labels = {"linux": "Linux", "darwin": "macOS", "windows": "Windows"}
            supported = ", ".join(labels.get(p, p) for p in self.declaration.platforms)
            return ExternalAgentAvailability(
                available=False,
                reason="platform_unsupported",
                message=f"Only available on {supported}",
                route="unavailable",
            )
        if refusal := service_refusal(self.declaration):
            return refusal
        if self.declaration.launcher_module:
            if not self.declaration.trusted:
                return ExternalAgentAvailability(
                    available=False,
                    reason="plugin_not_trusted",
                    message="Trust this plugin to use its external agent",
                    route="unavailable",
                )
            try:
                launcher = self._get_launcher()
            except ExternalAgentError as exc:
                return ExternalAgentAvailability(
                    available=False,
                    reason=exc.reason,
                    message=str(exc),
                    route="unavailable",
                )
            if launcher is not None:
                try:
                    return await check_launcher_availability_async(self.declaration, launcher)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "acp_availability_probe_failed agent=%s error=%s",
                        self.declaration.id,
                        exc,
                    )
                    return ExternalAgentAvailability(
                        available=False,
                        reason=str(getattr(exc, "reason", "") or "availability_probe_failed"),
                        message=str(exc) or "External agent availability probe failed",
                        fix=str(getattr(exc, "fix", "") or ""),
                        route="unavailable",
                        details={"error_type": type(exc).__name__},
                    )
        return await asyncio.to_thread(check_command_availability, self.declaration.command)

    def map_path_to_agent(self, raw_path: str, *, route: str = "local", distro: str = "") -> str:
        return self.paths.to_agent(raw_path, route=route, distro=distro)

    def map_path_from_agent(self, raw_path: str, *, route: str = "local", distro: str = "") -> str:
        return self.paths.from_agent(raw_path, route=route, distro=distro)

    async def start_session(
        self,
        session_id: str,
        *,
        cwd: str,
        instance_home: str,
        proxy_url: str | None = None,
        proxy_token: str | None = None,
        proxy_token_env: str = "CLIO_MODEL_PROXY_TOKEN",
        model_id: str = "",
        model_protocol: str = "openai-chat-completions",
        model_metadata: Mapping[str, Any] | None = None,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        resume_remote_id: str = "",
        metadata: Mapping[str, Any] | None = None,
        on_settings: SettingsCallback | None = None,
    ) -> ExternalAgentSettingsState:
        existing = self._sessions.get(session_id)
        direct = model_metadata if self.on_authorize else None
        if existing is not None and existing.client.alive and existing.direct_route == direct:
            if on_settings is not None:
                existing.on_settings = on_settings
            return existing.settings
        if existing is not None:
            # Keep the agent's state intact for session/load.
            await self.stop_worker(session_id)

        def _build_plan_locked() -> ExternalAgentLaunchPlan:
            with self._session_fs_lock(session_id):
                return build_launch_plan(
                    self.declaration,
                    self._get_launcher(),
                    session_id=session_id,
                    cwd=cwd,
                    instance_home=instance_home,
                    proxy_url=proxy_url,
                    proxy_token=proxy_token,
                    proxy_token_env=proxy_token_env,
                    model_id=model_id,
                    model_protocol=model_protocol,
                    model_metadata=model_metadata,
                    mcp_servers=mcp_servers,
                    metadata=metadata,
                )

        await load()
        plan = await asyncio.to_thread(_build_plan_locked)
        process: PeerProcess | None = None
        try:
            process = await PeerProcess.spawn(
                plan.argv,
                cwd=plan.cwd or cwd,
                env=plan.env,
                inherit_env=plan.metadata.get("inherit_env") is not False,
                write_roots=[
                    p for p in (plan.cwd or cwd, instance_home, *plan.extra_write_roots) if p
                ],
                egress_root=metadata.get("egress_root") if direct and metadata else None,
                confine=not plan.confined_by_launcher,
                confinement_mechanism=plan.confinement_mechanism,
                label=f"acp:{self.declaration.id}:{session_id[:8]}",
            )
            if plan.route == "wsl2" and coder_provider.first_party(self.declaration):
                from clio_agent.gact.external_agents.coder_windows import connect_guest

                await connect_guest(
                    process,
                    self._get_launcher(),
                    plan.metadata["distro"],
                    plan.metadata.pop("guest_config"),
                )
            record = await self._open(process, session_id, plan, direct, resume_remote_id)
        except (Exception, asyncio.CancelledError) as exc:
            if process is not None:
                await process.aclose(fast=isinstance(exc, asyncio.CancelledError))
            if not resume_remote_id and not (metadata or {}).get("remote_session_id"):
                launcher = self._get_launcher()
                if launcher is not None:
                    cleanup_distro = str(
                        plan.metadata.get("wsl_distro") or plan.metadata.get("distro") or ""
                    ).strip()

                    def _cleanup_failed_start() -> None:
                        with self._session_fs_lock(session_id):
                            try:
                                launcher.cleanup_session(
                                    session_id,
                                    instance_home=instance_home,
                                    route=plan.route,
                                    distro=cleanup_distro,
                                )
                            except TypeError:
                                launcher.cleanup_session(session_id, instance_home=instance_home)

                    try:
                        await join_off_loop(_cleanup_failed_start)
                    except Exception as cleanup_exc:  # noqa: BLE001
                        logger.warning(
                            "acp_failed_start_home_cleanup_error session=%s error=%s",
                            session_id,
                            cleanup_exc,
                        )
                        if isinstance(exc, ExternalAgentError):
                            exc.details["cleanup_error"] = str(cleanup_exc)
            raise

        record.cwd = cwd
        record.instance_home = instance_home
        record.on_settings = on_settings
        self._sessions[session_id] = record
        if on_settings is not None:
            on_settings(record.settings)
        return record.settings

    async def _open(
        self,
        process: PeerProcess,
        session_id: str,
        plan: ExternalAgentLaunchPlan,
        direct: Mapping[str, Any] | None,
        resume_remote_id: str,
    ) -> AcpSession:
        """Introduce CLIO to a started program, and have it begin or load a session."""
        from acp import PROTOCOL_VERSION, schema  # noqa: PLC0415 - load()

        from clio_agent.gact.external_agents import acp_connection as link  # noqa: PLC0415
        from clio_agent.gact.external_agents.acp_client import PeerClient  # noqa: PLC0415

        agent_id = self.declaration.id
        # The SDK answers "method not found" for what CLIO does not offer.
        listener = PeerClient(self, session_id, direct)  # type: ignore[abstract]
        client = listener.connection = link.AcpConnection(process, listener)
        offered = link.client_capabilities(
            self.declaration.client_capabilities or {}, questions=self.on_elicitation is not None
        )
        hello = await client.ask(
            "initialize",
            client.agent.initialize(
                PROTOCOL_VERSION,
                offered,
                schema.Implementation(name="clio", version=__version__),
            ),
            _INIT_TIMEOUT_S,
        )
        link.check_protocol(agent_id, hello)
        if expected := plan.metadata.get("expected_agent_name"):
            version = str(plan.metadata.get("expected_agent_version") or "")
            link.check_identity(hello.agent_info, str(expected), version)
        capabilities = hello.agent_capabilities or schema.AgentCapabilities()
        servers = link.usable_servers(
            agent_id,
            plan.mcp_servers,
            capabilities,
            route=plan.route,
            over_acp=self.on_mcp is not None and direct is not None,
        )
        meta = dict(as_mapping(as_mapping(plan.metadata.get("session_meta")).get("_meta")))
        state: schema.NewSessionResponse | schema.LoadSessionResponse
        if resume_remote_id:
            if not capabilities.load_session:
                raise ExternalAgentError(
                    f"ACP agent {agent_id!r} cannot resume session "
                    f"{resume_remote_id!r} (loadSession capability not advertised)",
                    reason="acp_session_resume_unsupported",
                    agent_id=agent_id,
                    remote_session_id=resume_remote_id,
                )
            loading = client.agent.load_session(
                plan.agent_cwd, resume_remote_id, mcp_servers=servers, **meta
            )
            try:
                loaded = await client.ask("session/load", loading, _SESSION_TIMEOUT_S)
            except ExternalAgentError as exc:
                cause_extra = sanitize_error_diagnostics(exc.details)
                cause_extra.pop("cause_reason", None)
                raise ExternalAgentError(
                    f"Failed to resume ACP session {resume_remote_id!r}: {exc}",
                    reason="acp_session_resume_failed",
                    agent_id=agent_id,
                    remote_session_id=resume_remote_id,
                    cause_reason=exc.reason,
                    **cause_extra,
                ) from exc
            state, remote_id = loaded or schema.LoadSessionResponse(), resume_remote_id
        else:
            making = client.agent.new_session(plan.agent_cwd, mcp_servers=servers, **meta)
            try:
                made = await client.ask("session/new", making, _SESSION_TIMEOUT_S)
            except ExternalAgentError as exc:
                raise link.signed_out(agent_id, exc, hello) from exc
            state, remote_id = made, made.session_id
            if not remote_id.strip():
                raise ExternalAgentError(
                    "ACP session/new returned no sessionId", reason="acp_missing_session_id"
                )
        options = state.config_options
        if ask_mode := plan.metadata.get("ask_mode"):
            options = await link.require_mode(client, remote_id, state, ask_mode, _CONFIG_TIMEOUT_S)
        peer_meta = hello.field_meta or {}
        checkpoints = as_mapping(peer_meta.get("checkpoints"))
        return AcpSession(
            session_id=session_id,
            remote_session_id=remote_id,
            client=client,
            agent_cwd=plan.agent_cwd,
            agent_capabilities=link.wire(capabilities),
            steering=as_mapping(peer_meta.get("steering")).get("supported") is True,
            direct_route=direct,
            settings=self._settings(session_id, options, plan.metadata),
            route=plan.route,
            launch_metadata={
                **plan.metadata,
                "executable": plan.argv[0],
                "hooks": (state.field_meta or {}).get("hooks"),
                "checkpoints": checkpoints.get("supported") is True,
                "idempotent_recovery": checkpoints.get("idempotentRecovery") is True,
            },
        )

    def _settings(
        self, session_id: str, options: Any, metadata: Mapping[str, Any]
    ) -> ExternalAgentSettingsState:
        """The settings of a session, from the options as the program lists them."""
        from clio_agent.gact.external_agents.acp_connection import public_options  # noqa: PLC0415

        return replace_settings_state(
            protocol="acp",
            agent_id=self.declaration.id,
            session_id=session_id,
            raw_options=public_options(options, metadata),
            editable=True,
        )

    def live_session(self, session_id: str) -> AcpSession | None:
        """The session as it is served now, by the program that serves it now."""
        return self._sessions.get(session_id)

    def has_live_session(self, session_id: str) -> bool:
        rec = self._sessions.get(session_id)
        return rec is not None and rec.client.alive

    def remote_session_id(self, session_id: str) -> str:
        rec = self._sessions.get(session_id)
        return rec.remote_session_id if rec is not None else ""

    def session_metadata(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None:
            return {}
        out: dict[str, Any] = {"route": rec.route}
        if expected := rec.launch_metadata.get("expected_agent_name"):
            out["agent_name"] = expected
            out["executable"] = rec.launch_metadata["executable"]
            if rec.launch_metadata.get("hooks"):
                out["hooks"] = rec.launch_metadata["hooks"]
            if rec.launch_metadata.get("guest_confinement"):
                out["guest_confinement"] = rec.launch_metadata["guest_confinement"]
        if rec.launch_metadata.get("checkpoints"):
            out["checkpoints"] = True
        distro = str(rec.launch_metadata.get("distro") or "").strip()
        if distro:
            out["wsl_distro"] = distro
        return out

    def route(self, session_id: str) -> str:
        rec = self._sessions.get(session_id)
        return rec.route if rec is not None else "local"

    def _require_session(self, session_id: str) -> AcpSession:
        rec = self._sessions.get(session_id)
        if rec is None or not rec.client.alive:
            raise ExternalAgentError(
                f"ACP session {session_id!r} is not running",
                reason="session_not_running",
                session_id=session_id,
            )
        return rec

    async def run_turn(
        self,
        session_id: str,
        prompt: str,
        *,
        turn_id: str,
        on_event: EventCallback | None = None,
        on_settings: SettingsCallback | None = None,
        on_permission: PermissionCallback | None = None,
    ) -> ExternalAgentTurnOutcome:
        rec = self._require_session(session_id)
        async with rec.turn_lock:
            turn = ActiveTurn(
                turn_id=turn_id,
                on_event=on_event,
                on_settings=on_settings,
                on_permission=on_permission,
            )
            rec.active_turn = turn
            asked: asyncio.Task[Any] | None = None
            try:
                hooks = as_mapping(rec.launch_metadata.get("hooks"))
                if on_event and hooks.get("reason"):
                    on_event({"type": "hook", "update": {"reason": hooks["reason"]}})
                turn.next_prompts.append(prompt)
                while True:
                    # A task of its own: cancelling this turn must not forget the request,
                    # whose answer says that the program stopped.
                    asked = asyncio.create_task(self._prompt(rec, turn.next_prompts.pop(0)))
                    await asyncio.wait({asked})
                    result = asked.result()
                    # Only replay explicitly dropped, committed mail. An ambiguous
                    # transport failure must never submit the same edit twice.
                    async with rec.steer_lock:
                        if turn.steer_result is not None and result.get("stopReason") == "end_turn":
                            result, turn.steer_result = turn.steer_result, None
                        usage = as_mapping(as_mapping(result.get("_meta")).get("usage"))
                        if rec.direct_route and usage:
                            turn.usage = {
                                **(turn.usage or {}),
                                "billing": rec.direct_route["billing"],
                                "model_id": rec.direct_route["model_id"],
                                "provider_id": rec.direct_route["provider_id"],
                            }
                            for name, value in usage.items():
                                if type(value) is int and value >= 0:
                                    turn.usage[name] = turn.usage.get(name, 0) + value
                        if (
                            turn.cancelled
                            or result.get("stopReason") != "end_turn"
                            or not turn.next_prompts
                        ):
                            rec.active_turn = None
                            break
            except asyncio.CancelledError:
                turn.cancel()
                rec.retire_questions()
                stopped = await self._cancel_prompt(rec, asked)
                if stopped is None:
                    return outcome(turn, status="cancelled", stop_reason="cancelled")
                result = stopped
            except ExternalAgentError as exc:
                if exc.reason == "rpc_timeout":
                    await self._stop_worker_if_current(rec)
                return outcome(
                    turn,
                    status="cancelled" if turn.cancelled else "failed",
                    stop_reason="cancelled" if turn.cancelled else exc.reason,
                    error=None if turn.cancelled else exc.to_error_dict(),
                )
            finally:
                turn.close_approvals()
                rec.retire_questions()
                rec.active_turn = None

            return answered(turn, result)

    async def _prompt(self, rec: AcpSession, text: str) -> dict[str, Any]:
        """Send a prompt and wait for its answer, which comes after its last update."""
        from acp import schema  # noqa: PLC0415 - load()

        from clio_agent.gact.external_agents.acp_connection import wire  # noqa: PLC0415

        prompt: list[Any] = [schema.TextContentBlock(type="text", text=text)]
        asking = rec.client.agent.prompt(rec.remote_session_id, prompt)
        return wire(await rec.client.ask("session/prompt", asking, _PROMPT_TIMEOUT_S))

    async def _cancel_prompt(
        self, rec: AcpSession, asked: asyncio.Task[Any] | None
    ) -> Mapping[str, Any] | None:
        """Have the program stop its work on a prompt, and give it the time to do so.

        A program that works for someone else has work to stop elsewhere, and only it can. One
        that answers stays for the next prompt, as the protocol means it to; one that does
        not answer in time has its input closed, and is terminated if it does not end on that.

        Returns:
            The program's answer to the prompt, or ``None`` when it was stopped without one.
        """
        answered = False
        try:
            if asked is None:
                answered = True
                return None
            if not asked.done():
                with contextlib.suppress(ExternalAgentError):
                    await rec.client.cancel(rec.remote_session_id)
                await asyncio.wait({asked}, timeout=_CANCEL_ANSWER_S)
            if asked.done() and not asked.cancelled() and asked.exception() is None:
                answered = True
                return dict(asked.result())
            if not asked.done():
                logger.warning(
                    "acp_cancel_unanswered agent=%s session=%s waited_s=%s",
                    self.declaration.id,
                    rec.session_id,
                    _CANCEL_ANSWER_S,
                )
                await rec.client.process.end_input(_CANCEL_EXIT_S)
            return None
        finally:
            if not answered:
                await self._stop_worker_if_current(rec)
                if asked is not None:
                    asked.cancel()
                    await asyncio.wait({asked})
                    if not asked.cancelled():
                        with contextlib.suppress(BaseException):
                            asked.exception()

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        rec = self._require_session(session_id)
        turn = rec.active_turn
        async with rec.steer_lock:
            if turn is None or turn is not rec.active_turn or turn.cancelled:
                return {"accepted": False, "reason": "no_active_turn"}
            if not rec.steering:
                return {"accepted": False, "reason": "steering_unsupported"}
            return await self._send_steer(rec, text, uuid4().hex)

    def require_file_rewind(self, session_id: str) -> AcpSession:
        """Check the live peer, not the capabilities saved by a previous connection."""
        rec = self._require_session(session_id)
        if coder_provider.first_party(self.declaration) and not (
            rec.launch_metadata.get("checkpoints")
            and rec.launch_metadata.get("idempotent_recovery")
        ):
            guidance = (
                "Keep the original WSL2 guest, worktree and pending recovery. Save newer edits "
                "separately and ask your administrator to update Code in that guest before retrying."
                if rec.route == "wsl2"
                else "Update clio-coder and reconnect to this session before retrying."
            )
            raise ExternalAgentError(
                f"This Code runtime cannot safely retry file recovery. {guidance}",
                reason="checkpoint_peer_incompatible",
            )
        return rec

    async def prepare_rewind(self, session_id: str) -> dict[str, Any]:
        """Obtain the peer's rollback checkpoint before the host records an intent."""
        rec = self.require_file_rewind(session_id)
        if not rec.launch_metadata.get("checkpoints") or rec.turn_lock.locked():
            raise ExternalAgentError("Cannot capture a checkpoint", reason="checkpoint_busy")
        async with rec.turn_lock:
            point = as_mapping(
                await self._extension(
                    rec,
                    "session/prepare_rewind",
                    {"sessionId": rec.remote_session_id},
                    _SESSION_TIMEOUT_S,
                )
            )
            if not point.get("id") or point.get("files") is not True:
                raise ExternalAgentError("No recovery checkpoint", reason="checkpoint_missing")
            return dict(point)

    async def rewind(
        self,
        session_id: str,
        point: Mapping[str, Any],
        mode: str,
        *,
        before: str = "",
        recovering: bool = False,
    ) -> dict[str, Any]:
        """Ask the connected peer to restore a checkpoint it previously returned."""
        rec = (
            self.require_file_rewind(session_id)
            if mode in ("files", "paired")
            else self._require_session(session_id)
        )
        if not rec.launch_metadata.get("checkpoints"):
            raise ExternalAgentError("Peer has no checkpoints", reason="rewind_unsupported")
        if rec.turn_lock.locked():
            raise ExternalAgentError("A turn is active", reason="checkpoint_busy")
        async with rec.turn_lock:
            try:
                result = as_mapping(
                    await self._extension(
                        rec,
                        "session/rewind",
                        {
                            "sessionId": rec.remote_session_id,
                            "mode": mode,
                            "before": before,
                            "checkpoint": dict(point),
                            **({"recovering": True} if recovering else {}),
                        },
                        _SESSION_TIMEOUT_S,
                    )
                )
                remote = str(result.get("sessionId") or "")
                if not remote or (mode == "files") != (remote == rec.remote_session_id):
                    raise ExternalAgentError(
                        "Invalid rewind identity", reason="rewind_identity_mismatch"
                    )
                if mode != "files":
                    rec.settings = self._settings(
                        session_id, result.get("configOptions"), rec.launch_metadata
                    )
                rec.remote_session_id = remote
                return {"remote_session_id": remote, "archive": result.get("archive")}
            except (ExternalAgentError, asyncio.CancelledError):
                # A failed load can leave the engine on the candidate instead of the old session.
                await self._stop_worker_if_current(rec)
                raise

    async def _extension(
        self, rec: AcpSession, method: str, params: dict[str, Any], timeout: float
    ) -> Any:
        """Call a method of the program's own, which ACP names with an underscore in front."""
        return await rec.client.ask(
            f"_{method}", rec.client.agent.ext_method(method, params), timeout
        )

    async def steer_mail(
        self, session_id: str, turn_id: str, text: str, input_id: str, commit: Callable[[], str]
    ) -> dict[str, Any] | None:
        """Leave mail queued unless the exact turn can take it at the Core boundary."""
        rec = self._sessions.get(session_id)
        if not rec or not rec.steering:
            return None
        async with rec.steer_lock:
            turn = rec.active_turn
            if not turn or turn.turn_id != turn_id or turn.cancelled or not rec.client.alive:
                return None
            if await asyncio.to_thread(commit) != "committed":
                return None
            if rec.active_turn is not turn or turn.cancelled:
                return {"accepted": False, "reason": "turn_ended"}
            receipt = await self._send_steer(rec, text, input_id)
            if receipt.get("reason") == "turn_ended" and not turn.cancelled:
                turn.next_prompts.append(text)
                return {"accepted": True, "delivery": "next_prompt"}
            return receipt

    async def _send_steer(self, rec: AcpSession, text: str, input_id: str) -> dict[str, Any]:
        try:
            res = await self._extension(
                rec,
                "session/steering",
                {
                    "sessionId": rec.remote_session_id,
                    "prompt": [{"type": "text", "text": text}],
                    "_meta": {"steering": {"idleBehavior": "promptRequired", "inputId": input_id}},
                },
                _PROMPT_TIMEOUT_S,
            )
            result = as_mapping(res)
            delivery = {
                "injected": "absorbed",
                "promptRequired": "turn_ended",
                "startedNewTurn": "next_turn",
            }.get(str(result.get("outcome")))
            if delivery in ("absorbed", "next_turn", "own_turn"):
                if delivery == "next_turn" and rec.active_turn and result.get("stopReason"):
                    rec.active_turn.steer_result = result
                return {"accepted": True, "delivery": delivery, "result": res}
            return {"accepted": False, "reason": delivery or "steering_unconfirmed", "result": res}
        except ExternalAgentError as exc:
            return {"accepted": False, "reason": exc.reason, "message": str(exc)}

    async def cancel(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None or not rec.client.alive:
            return {"cancelled": False, "reason": "session_not_running"}
        if rec.active_turn is None:
            return {"cancelled": False, "reason": "no_active_turn"}
        rec.active_turn.cancel()
        rec.retire_questions()
        try:
            await rec.client.cancel(rec.remote_session_id)
            if rec.route == "wsl2" and coder_provider.first_party(self.declaration):
                await self._stop_worker_if_current(rec)
        except ExternalAgentError as exc:
            await self._stop_worker_if_current(rec)
            return {"cancelled": False, "reason": exc.reason, "message": str(exc)}
        return {"cancelled": True, "session_id": session_id}

    async def list_settings(self, session_id: str) -> ExternalAgentSettingsState:
        rec = self._sessions.get(session_id)
        if rec is None:
            return ExternalAgentSettingsState(
                protocol="acp",
                agent_id=self.declaration.id,
                session_id=session_id,
                settings=(),
                editable=False,
            )
        return rec.settings

    def _check_settings_session(self, rec: AcpSession, remote_id: str) -> None:
        if self._sessions.get(rec.session_id) is not rec or rec.remote_session_id != remote_id:
            raise ExternalAgentError(
                "The ACP session changed while applying the setting.",
                reason="external_agent_session_changed",
                session_id=rec.session_id,
            )

    async def set_setting(
        self, session_id: str, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        rec = self._require_session(session_id)
        remote_id = rec.remote_session_id
        # Replies replace the entire list, even when edits target different options.
        async with rec.settings_lock:
            self._check_settings_session(rec, remote_id)
            return await self._set_setting(rec, config_id, value)

    async def _set_setting(
        self, rec: AcpSession, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        session_id = rec.session_id
        before = rec.settings
        setting, clean_value = validate_setting_value(before, config_id, value)
        remote_id = rec.remote_session_id
        reply = await rec.client.ask(
            "session/set_config_option",
            rec.client.agent.set_config_option(setting.id, remote_id, clean_value),
            _CONFIG_TIMEOUT_S,
        )
        self._check_settings_session(rec, remote_id)
        options = reply.config_options if reply else []
        new_state = self._settings(session_id, options, rec.launch_metadata)
        # Some peers send the same snapshot as a config_option_update before replying.
        if rec.settings is not before and rec.settings.settings == new_state.settings:
            return rec.settings
        rec.settings = new_state
        cb = (rec.active_turn.on_settings if rec.active_turn else None) or rec.on_settings
        if cb is not None:
            cb(new_state)
        return new_state

    async def _stop_worker_if_current(self, rec: AcpSession) -> None:
        """A reconnect during peer I/O can reuse both session IDs with a new worker."""
        if self._sessions.get(rec.session_id) is rec:
            await self.stop_worker(rec.session_id)

    async def _close_record_client(self, rec: AcpSession, *, fast: bool) -> None:
        key = id(rec)
        _, count = self._closing_sessions.get(key, (rec, 0))
        self._closing_sessions[key] = (rec, count + 1)
        try:
            await rec.client.aclose(fast=fast)
        finally:
            current = self._closing_sessions.get(key)
            if current is not None:
                if current[1] <= 1:
                    self._closing_sessions.pop(key, None)
                else:
                    self._closing_sessions[key] = (current[0], current[1] - 1)

    async def stop_worker(self, session_id: str, *, fast: bool = False) -> None:
        """Stop the live ACP worker process while preserving resumable session state."""
        rec = self._sessions.pop(session_id, None)
        if rec is None:
            return
        await self._close_record_client(rec, fast=fast)

    async def close_session(
        self,
        session_id: str,
        *,
        cleanup_home: bool = True,
        instance_home: str = "",
        metadata: Mapping[str, Any] | None = None,
        fast: bool = False,
    ) -> None:
        rec = self._sessions.pop(session_id, None)
        if rec is not None:
            await self._close_record_client(rec, fast=fast)
        if not cleanup_home:
            return
        launcher = self._get_launcher()
        if launcher is None:
            return
        resolved_home = (rec.instance_home if rec is not None else "") or instance_home
        meta_map = metadata if isinstance(metadata, Mapping) else {}
        route = (rec.route if rec is not None else "") or str(meta_map.get("route") or "")
        distro = str(
            (rec.launch_metadata.get("wsl_distro") or rec.launch_metadata.get("distro") or "")
            if rec is not None
            else (meta_map.get("wsl_distro") or meta_map.get("distro") or "")
        ).strip()

        def _cleanup() -> None:
            with self._session_fs_lock(session_id):
                try:
                    launcher.cleanup_session(
                        session_id,
                        instance_home=resolved_home,
                        route=route,
                        distro=distro,
                    )
                except TypeError:
                    launcher.cleanup_session(session_id, instance_home=resolved_home)

        with contextlib.suppress(Exception):
            await join_off_loop(_cleanup)

    async def aclose(self, *, fast: bool = False) -> None:
        """Stop all live ACP workers without deleting resumable session homes.

        Preserving the agent home keeps persisted ``remote_session_id`` values resumable via
        ``session/load`` after a restart. Explicit session deletion calls
        :meth:`close_session` with ``cleanup_home=True``.
        """
        await join_cleanup(self._aclose_workers(fast=fast))

    async def _aclose_workers(self, *, fast: bool) -> None:
        records_by_id: dict[int, AcpSession] = {}
        for sid in list(self._sessions):
            rec = self._sessions.pop(sid, None)
            if rec is not None:
                records_by_id[id(rec)] = rec
        for key, (rec, _) in list(self._closing_sessions.items()):
            records_by_id.setdefault(key, rec)
        records = list(records_by_id.values())
        if not records:
            return
        results = await asyncio.gather(
            *(self._close_record_client(rec, fast=fast) for rec in records),
            return_exceptions=True,
        )
        errors: list[BaseException] = []
        cancelled: asyncio.CancelledError | None = None
        for rec, result in zip(records, results, strict=True):
            if isinstance(result, BaseException):
                real, cancel_exc = split_cleanup_exceptions(result)
                for err in real:
                    logger.exception(
                        "acp_worker_close_failed agent_id=%s session_id=%s",
                        self.id,
                        rec.session_id,
                        exc_info=(type(err), err, err.__traceback__),
                    )
                    errors.append(err)
                if cancelled is None and cancel_exc is not None:
                    cancelled = cancel_exc
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(
                f"ACP agent {self.id} failed to close {len(errors)} worker(s)",
                errors,
            )
        if cancelled is not None:
            raise cancelled
