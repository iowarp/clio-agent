"""Register built-ins through FastMCP; retain only live invocation resources here."""

from __future__ import annotations

import asyncio
import contextvars
import copy
import functools
import hashlib
import inspect
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from uuid import uuid4

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import Tool, ToolResult
from jsonschema import Draft202012Validator
from mcp.types import TextContent
from pydantic import PrivateAttr
from referencing import Registry

from clio_agent.arc.task_types import (
    BackendReference,
    SubmissionContext,
    TaskOwner,
    argument_digest,
)
from clio_agent.gact import context
from clio_agent.gact.agents.tool_instrumentation import (
    declare_structured_content,
    pop_declared_structured_content,
)
from clio_agent.gact.node_folders import node_confinement
from clio_agent.gact.tool_observation import (
    CollectedTaskResult,
    PresentedToolResult,
    note_inline_collection,
)
from clio_agent.tools.result_errors import ToolFailure
from clio_agent.tools.task_call_context import TASK_CALL, permission_snapshot

_PRESENTATION_META = "io.iowarp.clio/presentation"
_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"result": {}},
    "required": ["result"],
    "additionalProperties": False,
    "x-fastmcp-wrap-result": True,
}


@dataclass
class Invocation:
    """A callable/context retained until its one short RPC retires, never task authority."""

    submission: SubmissionContext
    function: Callable[..., Any]
    context: contextvars.Context
    notifications: tuple[str, ...] = ()
    read_handles: tuple[str, ...] = ()
    observe_handles: tuple[str, ...] = ()
    collect: bool = True
    claimed: bool = False
    failed: bool = False
    error: BaseException | None = None
    retired: asyncio.Event = field(default_factory=asyncio.Event)


class BuiltinTool(Tool):
    """A schema-preserving MCP registration over a validated invocation reference."""

    _boundary: BuiltinBoundary = PrivateAttr()
    _public_name: str = PrivateAttr()

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        supplied = dict(arguments)
        reference = supplied.pop("_clio_submission")
        invocation = self._boundary.invocations.get(reference)
        if (
            invocation is None
            or invocation.claimed
            or invocation.submission.tool != self._public_name
        ):
            raise PermissionError("Unknown or mismatched built-in invocation")
        saved = invocation.submission
        if saved.argument_digest != argument_digest(supplied):
            raise PermissionError("Built-in arguments differ from trusted request context")
        invocation.claimed = True
        try:
            await self._boundary.app.state.task_history.io.run(self._boundary.authorize, saved)
            if inspect.iscoroutinefunction(invocation.function):

                async def execute() -> tuple[Any, dict[str, Any] | None]:
                    pop_declared_structured_content()
                    try:
                        value = await invocation.function(**supplied)
                        return value, pop_declared_structured_content()
                    finally:
                        pop_declared_structured_content()

                coroutine = invocation.context.run(execute)
                value, presentation = await asyncio.create_task(
                    coroutine, context=invocation.context.copy()
                )
            else:
                value, presentation = await self._boundary.run_callable(invocation, supplied)
            if isinstance(value, CollectedTaskResult):
                invocation.notifications = value.notification_ids
                invocation.read_handles = value.read_handles
                invocation.observe_handles = value.observe_handles
                invocation.collect = value.collect
            result = self.convert_result(value)
            if isinstance(value, ToolFailure):
                # The tool declared it could not do what was asked: MCP's isError carries it.
                invocation.failed = True
                result = ToolResult(
                    content=result.content,
                    structured_content=result.structured_content,
                    meta=result.meta,
                    is_error=True,
                )
            if presentation is not None:
                result.meta = {**(result.meta or {}), _PRESENTATION_META: presentation}
            return result
        except BaseException as error:
            invocation.error = error
            raise
        finally:
            invocation.retired.set()


def _audit_phases(name: str, marks: list[tuple[str, float]]) -> None:
    """One ``builtin.native_call`` stream-audit row: each phase's milliseconds.

    A shell call cost 0.3-0.7 s more than its command (X1, 2026-11); the row says where.
    """
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    phases = {
        f"{label}_ms": round((at - before) * 1000, 2)
        for (_, before), (label, at) in zip(marks, marks[1:], strict=False)
    }
    stream_audit("builtin.native_call", tool=name, **phases)


class BuiltinBoundary:
    """Application-owned short-tool MCP client/server, with no background worker queue."""

    def __init__(self, app: Any, authorize: Callable[[SubmissionContext], None]) -> None:
        self.app, self.authorize = app, authorize
        self.server = FastMCP("clio-builtins")
        self.client = Client(self.server)
        self.invocations: dict[str, Invocation] = {}
        self._registrations: dict[str, str] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._closing = False
        self._retired = asyncio.Event()
        self._retired.set()

    async def __aenter__(self) -> BuiltinBoundary:
        """Retain both SDK endpoints on the application loop, independent of executor reaping."""
        self._loop = asyncio.get_running_loop()
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        """Retire the client after conversation workers and their invocations exit."""
        self._closing = True
        await self._retired.wait()
        await self.client.__aexit__(*exc)

    async def run_callable(
        self, invocation: Invocation, arguments: dict[str, Any]
    ) -> tuple[Any, dict[str, Any] | None]:
        """A synchronous short invocation owns its thread until actual exit."""
        from clio_agent.gact.tool_dispatch import run_owned_callable

        def execute() -> tuple[Any, dict[str, Any] | None]:
            pop_declared_structured_content()
            try:
                value = invocation.function(**arguments)
                return value, pop_declared_structured_content()
            finally:
                pop_declared_structured_content()

        return await run_owned_callable(
            execute,
            captured=invocation.context,
            name="clio-builtin-" + invocation.submission.tool,
        )

    async def call(
        self, tool: Any, arguments: dict[str, Any], captured: contextvars.Context
    ) -> Any:
        """Validate a short in-process RPC; accepted background work persists in its native owner."""
        if self._closing or "_clio_submission" in arguments:
            raise ValueError("Built-in admission is closed or contains an internal argument")
        if tool.name in {
            "shell_bash",
            "bash",
            "connected_data_download",
            "connected_data_connect",
            "connected_data_index",
        }:
            return await self.native_call(tool.name, arguments, captured)
        schema = copy.deepcopy(tool.format_as_litellm_function_call()["function"]["parameters"])
        schema["additionalProperties"] = False
        Draft202012Validator(schema, registry=Registry()).validate(arguments)
        sid = captured.run(context.active_session_id)
        assignment = await self.app.state.task_history.io.run(
            self.app.state.task_history.latest_assignment, sid
        )
        if assignment is None:
            raise ValueError("Built-in calls require an owning assignment")
        session = self.app.state.sessions.get(sid)
        workspace = self.app.state.workspaces.get(session.workspace_id)
        reference = uuid4().hex
        call = captured.run(TASK_CALL.get)
        from clio_agent.gact.agents.tool_instrumentation import READ_ONLY_ATTR

        submission = SubmissionContext(
            reference=reference,
            handle=assignment.handle,
            owner=TaskOwner(
                human_id=assignment.owner.human_id,
                session_id=sid,
                assignment_id=assignment.handle,
                parent_handle=assignment.handle,
            ),
            invocation_id=call.invocation_id or reference,
            tool=tool.name,
            argument_digest=argument_digest(arguments),
            arguments=arguments,
            workspace=workspace.root_path,
            permissions=permission_snapshot(self.app, sid),
            confinement=node_confinement(self.app, sid),
            attribution={
                "agent": captured.run(context.active_react_scope),
                "read_only": bool(getattr(tool.func, READ_ONLY_ATTR, False)),
            },
            execution_limits={},
            backend=BackendReference(owner="conversation", server="clio-builtins"),
        )
        if self.app.state.task_history.requires_recovery:
            raise ValueError("Built-in calls require confirmed Core input recording")

        identity = (
            tool.name
            + ":"
            + hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()
        )
        registered = self._registrations.get(identity)
        if registered is None:
            registered = "builtin_" + hashlib.sha256(identity.encode()).hexdigest()[:32]
            schema["properties"]["_clio_submission"] = {"type": "string"}
            schema["required"] = [*schema.get("required", []), "_clio_submission"]
            component = BuiltinTool(
                name=registered,
                description=tool.desc,
                parameters=schema,
                output_schema=copy.deepcopy(_OUTPUT_SCHEMA),
            )
            component._boundary, component._public_name = self, tool.name
            self.server.add_tool(component)
            self._registrations[identity] = registered
        if self._closing:
            raise RuntimeError("Built-in admission closed before dispatch")
        invocation = Invocation(submission, tool.func, captured)
        self.invocations[reference] = invocation
        self._retired.clear()
        try:
            try:
                reply = await self.client.call_tool(
                    registered, {**arguments, "_clio_submission": reference}, raise_on_error=False
                )
            except BaseException as error:
                if invocation.error is not None:
                    raise invocation.error from error
                raise
            if invocation.error is not None:
                raise invocation.error
            if reply.is_error and not invocation.failed:
                text = next((b.text for b in reply.content if isinstance(b, TextContent)), "")
                raise ToolError(text or f"Built-in {tool.name} failed")
            Draft202012Validator(_OUTPUT_SCHEMA, registry=Registry()).validate(
                reply.structured_content
            )
            value: Any = (
                ToolFailure((reply.structured_content or {})["result"])
                if invocation.failed
                else reply.data
            )
            if invocation.notifications or invocation.read_handles or invocation.observe_handles:
                if not isinstance(value, dict):
                    raise TypeError("A collected task observation must contain an object")
                value = CollectedTaskResult(
                    value,
                    invocation.notifications,
                    invocation.read_handles,
                    observe_handles=invocation.observe_handles,
                    collect=invocation.collect,
                )
            presentation = (reply.meta or {}).get(_PRESENTATION_META)
            if presentation is not None:
                if not isinstance(presentation, dict):
                    raise TypeError("Declared tool presentation must contain an object")
                return PresentedToolResult(value, presentation)
            return value
        finally:
            # The SDK's cancelled client request may finish before the server
            # handler or its synchronous worker. Retain this RPC until actual
            # server retirement; an unclaimed late request fails closed above.
            if invocation.claimed:
                retired = asyncio.create_task(invocation.retired.wait())
                while not retired.done():
                    try:
                        await asyncio.shield(retired)
                    except asyncio.CancelledError:
                        continue
            self.invocations.pop(reference, None)
            if not self.invocations:
                self._retired.set()

    async def native_call(
        self, name: str, arguments: dict[str, Any], captured: contextvars.Context
    ) -> Any:
        """Route task-capable built-ins to their own native root without a gateway queue."""
        from clio_agent.gact.native_work import SUBMISSION_ARGUMENT
        from clio_agent.gact.permission_gate import _invoke_permission_gate
        from clio_agent.gact.spawn_invocation import spawn_invocation_id
        from clio_agent.gact.tool_dispatch import run_owned_callable
        from clio_agent.tools.result_room import result_room, room_limits
        from clio_agent.tools.task_call_context import safe_description

        marks = [("start", time.perf_counter())]
        public = dict(arguments)
        description = public.pop("_clio_task_description", None) or safe_description(name, public)
        if not isinstance(description, str) or len(description) > 2000:
            raise ValueError("Task description must be a string of at most 2000 characters")
        root, kind, tool = (
            ("shell", "Shell", "bash")
            if name in {"bash", "shell_bash"}
            else ("code", "Code", "run_code_task")
            if name in {"run_python", "run_code"}
            else ("storage", "Download", name)
            if name == "connected_data_download"
            else ("storage", "Indexing", name)
        )
        if kind == "Code":
            from clio_agent.gact.native_code import staged  # noqa: PLC0415

            # run_code asked the person with the script shown before staging it; only an
            # approved, staged script reaches this root (taskable run_code CT2).
            if not staged(str(public.get("launch") or "")):
                raise PermissionError("A background script needs an approved launch")
        component = await self.app.state.native_tools.roots[root].server.get_tool(tool)
        if component is None:
            raise ValueError("Native workload is unavailable")
        schema = copy.deepcopy(component.parameters)
        schema.get("properties", {}).pop(SUBMISSION_ARGUMENT, None)
        schema["required"] = [
            key for key in schema.get("required", []) if key != SUBMISSION_ARGUMENT
        ]
        schema["additionalProperties"] = False
        Draft202012Validator(schema, registry=Registry()).validate(public)
        sid = captured.run(context.active_session_id)
        session = self.app.state.sessions.get(sid)
        if session is None:
            raise ValueError("Task submission requires an active session")
        workspace = self.app.state.workspaces.get(session.workspace_id)
        if workspace is None:
            raise ValueError("Task submission requires an active workspace")
        assignment = await self.app.state.task_history.io.run(
            self.app.state.task_history.latest_assignment, sid
        )
        if assignment is None:
            raise ValueError("Task submission requires a confirmed assignment")
        marks.append(("assignment", time.perf_counter()))
        call = captured.run(TASK_CALL.get)
        inherited_approval = (
            kind == "Shell"
            and call.approval is not None
            and call.approval.consume(
                self.app, sid, assignment.handle, call.invocation_id, name, public
            )
        )
        if inherited_approval:
            from clio_agent.gact.folder_access import requested_folders
            from clio_agent.tools.execution import tool_workspace_context

            # Folder/symlink/source policy can change without a tool-policy row.
            with tool_workspace_context(workspace.root_path):
                inherited_approval = not requested_folders("shell_bash", public)
        if inherited_approval and session.approval_mode == "spotter-ai":
            from clio_agent.gact.permission_gate import (
                _record_resolved_permission,
                _spotter_clearance,
            )
            from clio_agent.tools.shell_read_only import shell_call_subject

            denial = await run_owned_callable(
                functools.partial(
                    _spotter_clearance,
                    self.app,
                    sid,
                    session,
                    name,
                    public,
                    shell_call_subject(public),
                    _record_resolved_permission,
                ),
                captured=captured.copy(),
                name="clio-spotter-" + name,
            )
            if denial:
                raise PermissionError(denial)
        approved, permission_arguments, selection_digest = None, public, None
        if name == "connected_data_connect":
            from clio_agent.gact.storage.connect_tool import connection_approval

            (
                approved,
                permission_arguments,
                selection_digest,
            ) = await self.app.state.task_history.io.run(
                captured.copy().run,  # the agent's turn: its organizations are counted
                connection_approval,
                self.app.state.connected_storage,
                session.workspace_id,
                public,
                in_turn=True,
            )
        if approved is None and not inherited_approval and kind != "Code":
            metadata = {"kind": "native"}
            if name == "connected_data_connect":
                metadata["summary"] = f"Connect {public['label']}"
            elif name == "connected_data_download":
                source = await self.app.state.task_history.io.run(
                    self.app.state.connected_storage.get, session.workspace_id, public["source_id"]
                )
                target_site = str(public.get("site") or "").strip()
                metadata["summary"] = (
                    f"Stage {source.source.label} to {target_site}"
                    if target_site
                    else f"Download {source.source.label}"
                )
            gate = (
                getattr(self.app.state, "pending_permission_gate", None)
                or self.app.state.make_permission_gate()
            )
            decision = await run_owned_callable(
                functools.partial(
                    _invoke_permission_gate,
                    gate,
                    name,
                    permission_arguments,
                    metadata,
                    changeable=False,
                ),
                captured=captured.copy(),
                name="clio-permission-" + name,
            )
            if decision != "allow":
                raise PermissionError(decision.message or "Task submission was not approved")
        marks.append(("gate", time.perf_counter()))
        attribution: dict[str, Any] = {"agent": captured.run(context.active_react_scope)}
        if selection_digest is not None:
            attribution["ndp_selection_digest"] = selection_digest
        if root == "storage" and "source_id" in public:
            from clio_agent.gact.native_storage import source_submission_identity

            record = await self.app.state.task_history.io.run(
                self.app.state.connected_storage.get, session.workspace_id, public["source_id"]
            )
            attribution["source_identity"] = source_submission_identity(record)
        elif approved is not None:
            from clio_agent.gact.storage.identity import source_submission_identity

            attribution["source_identity"] = source_submission_identity(approved)
        value = await self.app.state.native_tools.submit(
            root,
            tool,
            public,
            kind=kind,
            owner=TaskOwner(
                human_id=assignment.owner.human_id,
                session_id=sid,
                assignment_id=assignment.handle,
                parent_handle=assignment.handle,
            ),
            invocation_id=call.invocation_id or captured.run(spawn_invocation_id),
            workspace=workspace.root_path,
            permissions=permission_snapshot(self.app, sid),
            # An isolated workflow node's shell writes only its folder (node_folders.py).
            confinement=node_confinement(self.app, sid),
            attribution=attribution,
            # The room the caller's model has for this result; the work runs apart from it.
            execution_limits=room_limits(captured.run(result_room)),
            description=description,
            background=bool(public.get("background", False)) if kind == "Shell" else True,
        )
        marks.append(("submit", time.perf_counter()))
        if (
            kind == "Shell"
            and not public.get("background", False)
            and value.get("pending") is False
        ):
            value = await self.collect_inline(sid, value, captured)
            marks.append(("collect", time.perf_counter()))
        _audit_phases(name, marks)
        return value

    async def collect_inline(
        self, sid: str, value: dict[str, Any], captured: contextvars.Context
    ) -> CollectedTaskResult:
        """A finished foreground task's reply: collect its outcome notice for the caller.

        The reply reaches the model as MCP text, so the collected value is also noted for
        the calling model step (:func:`note_inline_collection`): the step records the
        notice as delivered and the result is not given to the model a second time.
        """
        from clio_agent.gact.task_declarations import _collected

        collected = await self.app.state.task_history.io.run(
            _collected, self.app, self.app.state.conversations.caller(sid), value
        )
        captured.run(note_inline_collection, collected)
        return collected

    @staticmethod
    def bind(tool: Any) -> Any:
        """Describe tools without a running app; require its MCP owner on invocation."""
        if getattr(tool.func, "_clio_mcp_bound", False):
            return tool
        from clio_agent.gact.tool_dispatch import await_on_application, call_on_application

        original = copy.copy(tool)

        def owner() -> tuple[Any, asyncio.AbstractEventLoop]:
            app = context.active_app()
            state = getattr(app, "state", None)
            boundary = getattr(state, "builtin_boundary", None)
            if boundary is not None and boundary._loop is not None:
                return app, boundary._loop
            ready = getattr(state, "native_tools_ready", None)
            if ready is None:
                raise RuntimeError("Built-in MCP transport is not ready")
            return app, ready.get_loop()

        async def dispatch(
            app: Any, arguments: dict[str, Any], captured: contextvars.Context
        ) -> Any:
            from clio_agent.runtime.cancellation import cancellation_requested

            boundary = getattr(app.state, "builtin_boundary", None)
            if boundary is None:
                from clio_agent.gact.task_runtime import ensure_native_tools_ready

                async with asyncio.timeout(30):
                    await ensure_native_tools_ready(app)
                boundary = getattr(app.state, "builtin_boundary", None)
            if boundary is None or boundary._loop is None:
                raise RuntimeError("Built-in MCP transport is not ready")
            # Readiness can win the race with the dispatcher's next Stop poll.
            if captured.run(cancellation_requested):
                raise asyncio.CancelledError
            return await boundary.call(original, arguments, captured)

        def unpack(result: Any) -> Any:
            if isinstance(result, PresentedToolResult):
                declare_structured_content(result.structured_content)
                return result.value
            return result

        @functools.wraps(tool.func)
        def invoke(**arguments: Any) -> Any:
            app, loop = owner()
            return unpack(
                call_on_application(loop, dispatch(app, arguments, contextvars.copy_context()))
            )

        @functools.wraps(tool.func)
        async def invoke_async(**arguments: Any) -> Any:
            app, loop = owner()
            return unpack(
                await await_on_application(
                    loop, dispatch(app, arguments, contextvars.copy_context())
                )
            )

        wrapped = copy.copy(tool)
        wrapped.func = invoke_async if inspect.iscoroutinefunction(tool.func) else invoke
        wrapped.func.__dict__["_clio_mcp_bound"] = True
        return wrapped


async def submit_native_tool(name: str, arguments: dict[str, Any]) -> Any:
    """Delegate a declaration to the application-owned SDK client on its own loop."""
    app = context.active_app()
    if app is None:
        raise ValueError("Native tasks require the product application")
    if getattr(app.state, "builtin_boundary", None) is None:
        task = getattr(app.state, "native_tools_task", None)
        if task is not None and not task.done():
            from clio_agent.gact.task_runtime import ensure_native_tools_ready  # noqa: PLC0415

            if asyncio.get_running_loop() is task.get_loop():
                await ensure_native_tools_ready(app)
            else:
                await asyncio.wrap_future(
                    asyncio.run_coroutine_threadsafe(
                        ensure_native_tools_ready(app), task.get_loop()
                    )
                )
    boundary = app.state.builtin_boundary
    coroutine = boundary.native_call(name, arguments, contextvars.copy_context())
    if asyncio.get_running_loop() is boundary._loop:
        return await coroutine
    return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coroutine, boundary._loop))
