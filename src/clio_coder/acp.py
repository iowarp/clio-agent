"""clio-coder as an ACP agent: the SDK's agent side to the client, its client side to fx.

:class:`CodingAgent` answers the client. What only the engine can do it asks of fx over a
second ACP connection, and :class:`EngineClient` answers what fx asks in turn. Each request
runs in a task of its own, so the two directions can cross, and a cancelled request is
cancelled at the other end too.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import sys
from collections.abc import Callable, Coroutine, Iterator, Mapping
from pathlib import Path
from typing import Any, Concatenate, cast
from uuid import uuid4

from acp import Agent, Client, RequestError, run_agent, schema
from pydantic import BaseModel

from clio_coder import __version__, engines, fx_adapter
from clio_coder.checkpoints import CHECKPOINT_ERRORS, Checkpoints
from clio_coder.engine_wire import HOOK, connect
from clio_coder.progress import Progress
from clio_coder.provider_auth import EngineAccess
from clio_coder.types import CoderError

_ENGINE_LINE_LIMIT = 16 * 1024 * 1024


def wire(model: BaseModel) -> dict[str, Any]:
    """A message as it is on the wire."""
    return model.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_unset=True)


def _refusing[**P, T](
    method: Callable[Concatenate[CodingAgent, P], Coroutine[Any, Any, T]],
) -> Callable[Concatenate[CodingAgent, P], Coroutine[Any, Any, T]]:
    """Answer the client's request with why it cannot be done, or with fx's own error."""

    @functools.wraps(method)
    async def answer(self: CodingAgent, *args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return await method(self, *args, **kwargs)
        except RequestError as exc:
            raise self.access.explain(exc) if self.access else exc from exc
        except ConnectionError:
            # The engine is gone, so this process ends: that is the answer, with its exit code.
            return await asyncio.Future()
        except (*CHECKPOINT_ERRORS, KeyError, TypeError) as exc:
            reason = getattr(exc, "reason", "coder_request_failed")
            details = getattr(exc, "details", {})
            raise RequestError(-32603, str(exc), {"reason": reason, **details}) from exc

    return cast("Callable[Concatenate[CodingAgent, P], Coroutine[Any, Any, T]]", answer)


class CodingAgent(Agent):
    """One isolated coding session, served to one client by one engine process."""

    def __init__(
        self, sid: str, workspace: dict[str, Any], command: tuple[str, ...], model: str
    ) -> None:
        self.workspace = workspace
        self.model = model
        self.points = Checkpoints(sid, workspace, command)
        self.progress = Progress()
        self.client: Client
        self.engine: Agent
        self.access: EngineAccess | None = None
        self.session = ""
        self.prompting = False
        self.rewinding = False
        self._requests = 0
        self._steering = False
        self._options_owned = {"mode", "provider"} | ({"model"} if model else set())
        self._setup: dict[str, Any] = {}
        self._before_rewind = ""

    def on_connect(self, conn: Client) -> None:
        self.client = conn
        if self.access:
            self.access.client = conn

    # -- the state of the session ----------------------------------------------- #

    def _check(self, session_id: str) -> None:
        if not self.session or session_id != self.session or self.rewinding:
            raise CoderError("Session is not ready or has changed", reason="session_busy")

    @contextlib.contextmanager
    def _request(self) -> Iterator[None]:
        """Count a request that must not overlap a new session or a rewind."""
        self._requests += 1
        try:
            yield
        finally:
            self._requests -= 1

    @property
    def _idle(self) -> bool:
        return not self._requests and not self.rewinding

    def public_options(self, options: list[Any] | None) -> list[Any] | None:
        """The account, model and permission ceiling belong to the launching client."""
        if options is None:
            return None
        return [option for option in options if option.id not in self._options_owned]

    async def _settled(self, session: str, state: Any) -> dict[str, Any]:
        """Finish an engine session before any prompt: what the client is told of it."""
        options = await engines.settle(self.engine, session, state.config_options, self.model)
        self.session = session
        if self.access:
            self.access.session = session
        meta = dict(state.field_meta or {})
        version = (meta.get("fx") or {}).get("hooksVersion")
        meta["hooks"] = (
            {"version": 1, "captureContent": False}
            if type(version) is int and version == 1
            else {"reason": "engine_hooks_not_negotiated"}
        )
        return {"config_options": self.public_options(options), "field_meta": meta}

    async def _open(
        self, cwd: str, servers: list[Any] | None, *, resume: bool = False, **more: Any
    ) -> dict[str, Any]:
        """Have the engine start a session, or take up the one named by ``session_id``.

        ``resume`` takes it up without saying again what was said in it.
        """
        given = [
            self.access.mcp_server(row)
            if self.access and isinstance(row, schema.AcpMcpServer)
            else row
            for row in fx_adapter.session_servers(servers)
        ]
        more["fx"] = {"hooks": {"captureContent": False}}
        if known := more.get("session_id", ""):
            again = self.engine.resume_session if resume else self.engine.load_session
            loaded = await again(cwd=cwd, mcp_servers=given, **more)
            return await self._settled(known, loaded or schema.LoadSessionResponse())
        prompt = fx_adapter.session_prompt(self.workspace, more.pop("system_prompt", None))
        made = await self.engine.new_session(
            cwd=cwd, mcp_servers=given, system_prompt=prompt, **more
        )
        return await self._settled(made.session_id, made)

    async def _first(self, cwd: str, servers: list[Any] | None, **more: Any) -> dict[str, Any]:
        if not self._idle or self.session:
            raise CoderError("Use one engine process per session", reason="session_busy")
        with self._request():
            self._setup = {"cwd": cwd, "servers": servers}
            return await self._open(cwd, servers, **more)

    # -- what a client asks ------------------------------------------------------ #

    @_refusing
    async def initialize(
        self,
        protocol_version: int,
        client_capabilities: schema.ClientCapabilities | None = None,
        client_info: schema.Implementation | None = None,
        **meta: Any,
    ) -> schema.InitializeResponse:
        caps = (client_capabilities or schema.ClientCapabilities()).model_copy()
        caps.field_meta = {**(caps.field_meta or {}), "fx": {"configOptionUpdates": True}}
        caps.session = (caps.session or schema.ClientSessionCapabilities()).model_copy()
        caps.session.notices = schema.NoticeCapabilities()
        with self._request():
            answer = await self.engine.initialize(protocol_version, caps, client_info, **meta)
        has = answer.agent_capabilities or schema.AgentCapabilities()
        self._steering = ((has.field_meta or {}).get("fx") or {}).get("steering") is True
        if self.workspace:
            # The engine reaches the client's own MCP server through EngineAccess.
            has.mcp_capabilities = has.mcp_capabilities or schema.McpCapabilities()
            has.mcp_capabilities.acp = True
        if has.session_capabilities:  # one process has one session
            has.session_capabilities.list = None
        return schema.InitializeResponse(
            protocol_version=answer.protocol_version,
            agent_capabilities=has,
            agent_info=schema.Implementation(name="clio-coder", version=__version__),
            auth_methods=answer.auth_methods,
            field_meta={
                **(answer.field_meta or {}),
                "engine": "fx",
                "steering": {"supported": self._steering},
                "checkpoints": {
                    "supported": bool(self.workspace),
                    "idempotentRecovery": bool(self.workspace),
                },
            },
        )

    @_refusing
    async def authenticate(self, method_id: str, **meta: Any) -> schema.AuthenticateResponse | None:
        return await self.engine.authenticate(method_id, **meta)

    @_refusing
    async def new_session(
        self,
        cwd: str,
        additional_directories: list[str] | None = None,
        mcp_servers: list[Any] | None = None,
        system_prompt: schema.SystemPrompt | None = None,
        config_options: list[Any] | None = None,
        **meta: Any,
    ) -> schema.NewSessionResponse:
        meta.update(additional_directories=additional_directories, config_options=config_options)
        state = await self._first(cwd, mcp_servers, system_prompt=system_prompt, **meta)
        return schema.NewSessionResponse(session_id=self.session, **state)

    @_refusing
    async def load_session(
        self,
        cwd: str,
        session_id: str,
        mcp_servers: list[Any] | None = None,
        additional_directories: list[str] | None = None,
        system_prompt: schema.SystemPrompt | None = None,
        config_options: list[Any] | None = None,
        **meta: Any,
    ) -> schema.LoadSessionResponse:
        meta.update(
            additional_directories=additional_directories,
            system_prompt=system_prompt,
            config_options=config_options,
        )
        state = await self._first(cwd, mcp_servers, session_id=session_id, **meta)
        return schema.LoadSessionResponse(**state)

    @_refusing
    async def resume_session(
        self,
        session_id: str,
        cwd: str,
        additional_directories: list[str] | None = None,
        mcp_servers: list[Any] | None = None,
        system_prompt: schema.SystemPrompt | None = None,
        config_options: list[Any] | None = None,
        **meta: Any,
    ) -> schema.ResumeSessionResponse:
        meta.update(
            additional_directories=additional_directories,
            system_prompt=system_prompt,
            config_options=config_options,
        )
        state = await self._first(cwd, mcp_servers, session_id=session_id, resume=True, **meta)
        return schema.ResumeSessionResponse(**state)

    @_refusing
    async def close_session(
        self, session_id: str, **meta: Any
    ) -> schema.CloseSessionResponse | None:
        self._check(session_id)
        with self._request():
            return await self.engine.close_session(session_id, **meta)

    @_refusing
    async def set_config_option(
        self, config_id: str, session_id: str, value: str | bool, **meta: Any
    ) -> schema.SetSessionConfigOptionResponse:
        self._check(session_id)
        if config_id in self._options_owned:
            raise CoderError("Setting controlled by the launcher", reason="host_owned_setting")
        with self._request():
            answer = await self.engine.set_config_option(config_id, session_id, value, **meta)
        options = self.public_options(answer.config_options if answer else [])
        return schema.SetSessionConfigOptionResponse(config_options=options or [])

    @_refusing
    async def set_session_mode(self, session_id: str, mode_id: str, **_meta: Any) -> None:
        raise CoderError("Setting controlled by the launcher", reason="host_owned_setting")

    async def cancel(self, session_id: str, **meta: Any) -> None:
        with contextlib.suppress(ConnectionError):
            await self.engine.cancel(session_id, **meta)

    @_refusing
    async def prompt(
        self, session_id: str, prompt: list[Any], **meta: Any
    ) -> schema.PromptResponse:
        self._check(session_id)
        if self.prompting:
            raise CoderError("Session is not idle or has changed", reason="session_busy")
        with self._request():
            self.progress.start(uuid4().hex, [wire(block) for block in prompt])
            self.prompting = True
            stop = ""
            try:
                answer = await self.engine.prompt(session_id, prompt, **meta)
                stop = answer.stop_reason
            finally:
                self.prompting = False
                await self.tell(self.progress.finish(stop))
            return await self._with_checkpoint(answer)

    async def _with_checkpoint(self, answer: schema.PromptResponse) -> schema.PromptResponse:
        if self.workspace:
            point = await asyncio.to_thread(self.points.capture, self.session)
            answer.field_meta = {**(answer.field_meta or {}), "checkpoint": point}
        return answer

    @_refusing
    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "session/steering":
            return await self._steer(params)
        if method not in ("session/prepare_rewind", "session/rewind"):
            raise RequestError.method_not_found(f"_{method}")
        if not self._idle or not self.session or params.get("sessionId") != self.session:
            raise CoderError("Rewind requires the idle session", reason="checkpoint_busy")
        self.rewinding = True
        try:
            if method == "session/rewind":
                return await self._rewind(params)
            self._before_rewind = await asyncio.to_thread(self.points.snapshot)
            return {"id": self._before_rewind, "files": True}
        finally:
            self.rewinding = False

    async def _steer(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Give the running prompt more to go on, where the engine still takes it."""
        if not self._steering or params.get("sessionId") != self.session or not self.prompting:
            return {"outcome": "promptRequired"}
        request = schema.PromptRequest.model_validate(params)
        meta = fx_adapter.steer_meta(request.field_meta or {})
        with self._request():
            answer = await self.engine.prompt(request.session_id, request.prompt, **meta)
            delivery = fx_adapter.steer_result(wire(answer))
            if delivery["outcome"] != "startedNewTurn":
                return dict(delivery)
            return {**wire(await self._with_checkpoint(answer)), **delivery}

    async def _rewind(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Restore the files of a checkpoint, the conversation up to it, or both."""
        before, self._before_rewind = self._before_rewind, ""
        point, mode = params["checkpoint"], params["mode"]
        if not self.workspace or not isinstance(point, dict):
            raise CoderError("No checkpoint for this session", reason="checkpoint_missing")
        if mode in ("files", "paired") and (not before or before != params.get("before")):
            raise CoderError("Recovery snapshot changed", reason="checkpoint_binding_changed")
        if mode == "files":
            archive = await asyncio.to_thread(
                self.points.restore, point, before, recovering=params.get("recovering") is True
            )
            return {"sessionId": self.session, "archive": archive}
        if mode not in ("paired", "summary"):
            raise CoderError("Invalid rewind mode", reason="invalid_rewind_mode")
        if not self.points.command:
            raise CoderError("No local session history", reason="checkpoint_no_native_session")
        more: dict[str, Any] = {}
        if mode == "paired":
            more["session_id"] = await asyncio.to_thread(self.points.clone, point)
        state = await self._open(self._setup["cwd"], self._setup["servers"], **more)
        result = wire(schema.NewSessionResponse(session_id=self.session, **state))
        if mode == "paired":
            result["archive"] = await asyncio.to_thread(self.points.restore, point, before)
        return result

    # -- what the engine reports -------------------------------------------------- #

    async def tell(self, notice: Mapping[str, Any] | None) -> None:
        """Send the client a notice about the session, or nothing."""
        if notice:
            await self.client.session_update(
                self.session, schema.SessionUpdateNotice.model_validate(notice)
            )


class EngineClient(Client):
    """The client of fx: passes on what it says and asks, in the contract of ours."""

    def __init__(self, agent: CodingAgent) -> None:
        self.agent = agent
        #: The SDK starts these handlers in the order of the messages; this keeps it.
        self._order = asyncio.Lock()

    async def session_update(self, session_id: str, update: Any, **meta: Any) -> None:
        async with self._order:
            agent = self.agent
            if agent.rewinding:
                return
            notice = agent.progress.update(wire(update))
            await agent.tell(notice)
            if isinstance(update, schema.ToolCallStart | schema.ToolCallProgress):
                if notice is not None:  # a report of a subagent, not a call to show
                    return
                # fx sends what is new of a call, where ACP replaces what was there.
                update.field_meta = {**(update.field_meta or {}), "clio": {"adds": True}}
            elif isinstance(update, schema.ConfigOptionUpdate):
                update.config_options = agent.public_options(update.config_options) or []
            await agent.client.session_update(session_id, update, **meta)

    async def request_permission(
        self, session_id: str, tool_call: schema.ToolCallUpdate, options: list[Any], **meta: Any
    ) -> schema.RequestPermissionResponse:
        async with self._order:  # after the call it is about
            pass
        return await self.agent.client.request_permission(session_id, tool_call, options, **meta)

    async def create_elicitation(self, message: str, mode: Any, **meta: Any) -> Any:
        async with self._order:
            pass
        return await self.agent.client.create_elicitation(message, mode, **meta)

    async def complete_elicitation(self, elicitation_id: str, **meta: Any) -> None:
        await self.agent.client.complete_elicitation(elicitation_id, **meta)

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        if method != HOOK:
            return
        if self.agent.access:
            self.agent.access.hook(params)
        if self.agent.prompting:
            frame = {"sessionId": self.agent.session, **fx_adapter.hook_frame(params)}
            await self.agent.client.ext_notification("session/hook", frame)


async def _end(engine: asyncio.subprocess.Process) -> None:
    """Close the engine's input, and end it when it does not end on that."""
    assert engine.stdin
    engine.stdin.close()
    for stop in (engine.terminate, engine.kill):
        try:
            await asyncio.wait_for(engine.wait(), 3)
            return
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                stop()
    await engine.wait()


async def _serve(argv: list[str], agent: CodingAgent, env: dict[str, str] | None) -> int:
    environ = dict(os.environ if env is None else env)
    expected = environ.pop("CLIO_CODER_PROVIDER_CONFIG", "")
    with contextlib.ExitStack() as stack:
        if agent.workspace and os.name == "posix":
            agent.access = stack.enter_context(EngineAccess(Path(environ["FX_HOME"]), expected))
            environ.update(agent.access.env)
        engine = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            env=environ,
            limit=_ENGINE_LINE_LIMIT,
        )
        agent.engine = link = connect(EngineClient(agent), engine)  # type: ignore[abstract]
        work: list[asyncio.Task[Any]] = [
            asyncio.create_task(run_agent(agent, use_unstable_protocol=True)),
            asyncio.create_task(engine.wait()),
        ]
        if agent.access:
            work.append(asyncio.create_task(agent.access.serve(engine.pid)))
        try:
            done, _ = await asyncio.wait(work, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in work:
                task.cancel()
            await asyncio.gather(*work, return_exceptions=True)
            await _end(engine)
            await link.close()
    return engine.returncode or 0


def serve(
    argv: list[str],
    sid: str,
    workspace: dict[str, Any],
    *,
    env: dict[str, str] | None = None,
    model: str = "",
) -> int:
    """Serve ACP on stdio until the client leaves or the engine ends.

    The host's fence also covers the engine child.
    """
    # Retain the full verified engine command, including the guest write fence, for forks.
    command = tuple(argv[:-1]) if argv[-1] == "acp" else ()
    agent = CodingAgent(sid, workspace, command, model)  # type: ignore[abstract]
    code = asyncio.run(_serve(argv, agent, env))
    if os.name == "nt":
        # The SDK reads stdin on a thread there, which would stop the interpreter from ending.
        sys.stdout.flush()
        os._exit(code)
    return code
