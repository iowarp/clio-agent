"""Tool execution boundaries for CLIO experts."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import hashlib
import inspect
import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Optional, Protocol, cast

from clio_agent import conf, injections
from clio_agent.errors import ClioError
from clio_agent.runtime import commitment_activity
from clio_agent.runtime.cancellation import with_scope_stop
from clio_agent.runtime.stream_audit import stream_audit
from clio_agent.tools import foreground_cancellation as foreground_cancel
from clio_agent.tools import (
    harness_notes,
    mcp_result_media,
    server_confirm,
    stall_watch,
    task_descriptions,
    tool_presentation,
)
from clio_agent.tools import task_call_context as task_calls
from clio_agent.tools import tool_path_contract as tool_paths
from clio_agent.tools.mcp_a2ui_result import model_result
from clio_agent.tools.mcp_client_lifecycle import EXECUTOR_CLOSE_S, log_close_failure
from clio_agent.tools.mcp_executor import (
    SYNC_TOOL_RESULT_GRACE_SECONDS,
    AsyncMCPToolExecutor,
    ClientFactory,
    MCPClientProtocol,
    UncertainMutatingToolOutcomeError,
    _clean_tool_timeouts,
    _tool_annotations,
    _tool_input_schema,
    _tool_visible_to_model,
)
from clio_agent.tools.mcp_namespace_executor import SyncNamespacePreparationMixin
from clio_agent.tools.path_hints import missing_path_hint
from clio_agent.tools.result_errors import FailedObservation, structured_tool_result_error
from clio_agent.tools.tool_hooks import InterceptDecision, PostToolHook, assemble_model_observation
from clio_agent.tools.tool_observation import (
    LegacyToolObserver,
    ToolObserver,
    call_identity_scope,
    notify_refused_call,
    notify_tool_observer,
    observer_progress_handler,
)

if TYPE_CHECKING:
    import dspy

logger = logging.getLogger(__name__)
# iowarp/clio-agent#7 + #2 + #735: the tool-runtime hooks are resolved per
# call through the ``ToolRuntimeHooks`` seam below — gact
MCPAppObserver = Callable[[str, Mapping[str, Any], Any, Any, str | None], None]
PermissionGate = (
    Callable[[str, Mapping[str, Any]], str]
    | Callable[[str, Mapping[str, Any], Mapping[str, Any]], str]
)
# The active session workspace root rides its own ContextVar (kept: it is read on
# the app-less CLI grounding path where no app resolves — see ``agent.py`` /
# ``file_policy.py`` — so it cannot fold into the ``active_app()``-keyed bundle).
_ACTIVE_TOOL_WORKSPACE_ROOT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "clio_active_tool_workspace_root",
    default="",
)
# The session's plugin MCP server set, for the SAME reason the workspace root
# gets its own ContextVar (#1232 pt 1): ``agent.py``'s per-workspace tool-gateway
# builder reads this to decide which plugin-declared MCP servers mount for the
# active turn -- only the session's resolved plugins' servers, never at boot
# (see :mod:`clio_agent.plugins.servers`).
_ACTIVE_TOOL_SERVER_SET: contextvars.ContextVar[str] = contextvars.ContextVar(
    "clio_active_tool_server_set",
    default="",
)


@contextmanager
def tool_workspace_context(root: str | Path | None) -> Iterator[None]:
    """Bind the active session workspace root for default tool artifacts."""

    token = _ACTIVE_TOOL_WORKSPACE_ROOT.set(str(root or ""))
    try:
        yield
    finally:
        _ACTIVE_TOOL_WORKSPACE_ROOT.reset(token)


def get_active_tool_workspace_root() -> str:
    """Return the active session workspace root, or ``""`` when none is bound."""

    return _ACTIVE_TOOL_WORKSPACE_ROOT.get()


@contextmanager
def tool_server_set_context(server_set: str | None) -> Iterator[None]:
    """Bind the session's plugin MCP server set (``""`` mounts no plugin servers)."""

    token = _ACTIVE_TOOL_SERVER_SET.set(str(server_set or ""))
    try:
        yield
    finally:
        _ACTIVE_TOOL_SERVER_SET.reset(token)


def get_active_tool_server_set() -> str:
    """Return the active session's plugin MCP server set key, or ``""``."""

    return _ACTIVE_TOOL_SERVER_SET.get()


# --------------------------------------------------------------------------- #
# iowarp/clio-agent#735 — the tool-runtime hooks SEAM (unified concurrency §2). #
# This is the SOLE tool-hook mechanism: the resolver is the in-turn path and the #
# single ``_FALLBACK_TOOL_RUNTIME`` bundle is the reason-logged app-less net.    #


@dataclass(frozen=True)
class ToolRuntimeHooks:
    """The per-tool-call hook bundle resolved for the live turn (#735).

    A frozen value object carrying the tool-runtime hooks. ``None`` on any
    field means "no such hook" (a no-op), never "look elsewhere".
    """

    permission_gate: PermissionGate | None = None
    tool_observer: Optional[ToolObserver | LegacyToolObserver] = None
    tool_interceptor: Optional[Callable[[str, Mapping[str, Any]], "InterceptDecision | None"]] = (
        None
    )
    cancellation_checker: Optional[Callable[[], bool]] = None
    # The ordinary observer gets only the sanitized public MCP projection; MCP Apps
    # need the full CallToolResult (private ``_meta``) held in a session-local store.
    mcp_app_observer: Optional[MCPAppObserver] = None
    # P2.3 PostToolUse: applied after a tool result (or a synthesized one) to
    # observe / rewrite the model-visible observation / feed a deny reason back.
    post_tool: Optional[PostToolHook] = None


# One installed resolver slot (gact fills it once) + one retained fallback bundle
# used ONLY when no app resolves (out-of-band / app-less caller).
_TOOL_RUNTIME_RESOLVER: Optional[Callable[[], "ToolRuntimeHooks | None"]] = None
_FALLBACK_TOOL_RUNTIME: ToolRuntimeHooks = ToolRuntimeHooks()


def set_tool_runtime_resolver(fn: Optional[Callable[[], "ToolRuntimeHooks | None"]]) -> None:
    """Install the stateless per-call resolver (gact does this once in build_app).

    The resolver returns the live turn's hooks, or ``None`` when app-less so
    ``current_tool_runtime`` takes the reason-logged fallback path.
    """

    global _TOOL_RUNTIME_RESOLVER
    _TOOL_RUNTIME_RESOLVER = fn


def set_tool_runtime_fallback(hooks: ToolRuntimeHooks) -> None:
    """Set the neutral app-less fallback bundle (defaults to empty hooks).

    Production leaves this NEUTRAL: gact's per-app install stamps ``app.state``
    only and the resolver dispatches on ``active_app()``, so an app-less resolve
    never returns a sibling app's live hooks (#735 unified §1). This setter exists
    for explicit out-of-band / test callers that deliberately exercise the app-less
    path; such callers own resetting it back to ``ToolRuntimeHooks()``.
    """

    global _FALLBACK_TOOL_RUNTIME
    _FALLBACK_TOOL_RUNTIME = hooks


# Structured reason catalog for a degraded tool-runtime resolve — modeled on the
# ``stream_fallback`` catalog (a typed reason, recorded + queryable after the
# fact). Every app-less resolve emits one of these instead of silently returning
# an empty bundle (the no-silent-fallback ground rule): a dropped permission gate
# must always be observable in the audit sink.
_TOOL_RUNTIME_REASON_DEFINITIONS: dict[str, dict[str, Any]] = {
    "tool_runtime_appless_fallback": {
        "severity": "warning",
        "detail": (
            "no app resolved for this tool call; used the retained last-installed "
            "hook bundle (out-of-band / app-less caller)"
        ),
    },
    "tool_runtime_unresolved": {
        "severity": "warning",
        "detail": (
            "no app resolved and the retained fallback bundle carries no permission "
            "gate or observer; the tool call runs unhooked"
        ),
    },
}

_TOOL_RUNTIME_REASONS: "deque[dict[str, Any]]" = deque(maxlen=256)
_TOOL_RUNTIME_REASONS_LOCK = threading.Lock()


def _emit_tool_runtime_reason(reason: str, **fields: Any) -> dict[str, Any]:
    """Record a typed tool-runtime resolve reason to the low-layer audit sink.

    Appends to the bounded, queryable in-process ring (``recorded_tool_runtime_reasons``)
    and to the ``stream_audit`` JSONL. Does NOT import gact.
    """

    definition = _TOOL_RUNTIME_REASON_DEFINITIONS.get(reason)
    if definition is None:
        raise ValueError(f"Unknown tool-runtime reason: {reason}")
    payload: dict[str, Any] = {"reason": reason, **definition, **fields}
    with _TOOL_RUNTIME_REASONS_LOCK:
        _TOOL_RUNTIME_REASONS.append(payload)
    stream_audit("tool_runtime_fallback", **payload)
    logger.debug(
        "tool-runtime resolve degraded reason=%s detail=%s",
        reason,
        definition["detail"],
    )
    return payload


def recorded_tool_runtime_reasons() -> list[dict[str, Any]]:
    """Return a snapshot of recorded tool-runtime resolve reasons (queryable audit)."""

    with _TOOL_RUNTIME_REASONS_LOCK:
        return list(_TOOL_RUNTIME_REASONS)


def resolved_tool_runtime() -> ToolRuntimeHooks | None:
    """The live turn's hooks when an app resolves them, else ``None`` (no fallback, no reason).

    For a probe that only reads a hook when one is bound (a wait that ends on Stop).
    """

    resolver = _TOOL_RUNTIME_RESOLVER
    return resolver() if resolver is not None else None


def current_tool_runtime() -> ToolRuntimeHooks:
    """Resolve the live tool-runtime hook bundle for THIS tool call (#735 seam).

    Prefers the installed resolver (gact dispatches on ``active_app()`` so N apps
    in one process each read their own ``app.state.pending_*``). When no app
    resolves it falls back to the single retained ``_FALLBACK_TOOL_RUNTIME``
    bundle — but LOUDLY: it emits a structured reason so the degradation reaches
    the audit sink rather than silently dropping a gate.
    """

    resolver = _TOOL_RUNTIME_RESOLVER
    resolved = resolver() if resolver is not None else None
    if resolved is not None:
        return resolved
    fallback = _FALLBACK_TOOL_RUNTIME
    _emit_tool_runtime_reason(
        "tool_runtime_appless_fallback"
        if fallback.permission_gate is not None or fallback.tool_observer is not None
        else "tool_runtime_unresolved"
    )
    return fallback


# Marker on a tool CALLABLE whose execution path already reaches the observer
# (stamped by _make_dspy_tool here and by gact.agents.tool_instrumentation), so
# the default-on instrumentation seam never double-notifies a call.
TOOL_OBSERVED_ATTR = "_clio_tool_observed"


def notify_global_tool_observer(
    name: str,
    args: Mapping[str, Any],
    phase: str,
    error: str | None = None,
    result: Any | None = None,
) -> Any | None:
    """Notify the active tool observer (per-turn override, else global fallback).

    Prefers the current turn's observer so an in-turn caller (a live-observed
    agent, a native tool shim) reaches THIS app's observer rather than a sibling
    app's process-global (iowarp/clio-agent#735).
    """

    return notify_tool_observer(
        current_tool_runtime().tool_observer,
        name,
        args,
        phase,
        error,
        result,
    )


class AsyncToolExecutor(Protocol):
    """Native async tool execution interface for API/service callers."""

    async def start(self) -> "AsyncToolExecutor":
        """Initialize backing tool resources and discover tools."""
        ...

    async def call_tool(self, name: str, args: Mapping[str, Any]) -> str:
        """Call a named tool asynchronously and return a string result."""
        ...

    def get_tool_names(self) -> list[str]:
        """Return all discovered tool names."""
        ...

    async def aclose(self) -> None:
        """Release async tool resources."""
        ...


class SyncToolExecutor(Protocol):
    """Synchronous tool execution interface used by CLI and native expert callers."""

    def call_tool(self, name: str, args: Mapping[str, Any]) -> str:
        """Call a named tool and return a string result."""
        ...

    def get_tool_names(self) -> list[str]:
        """Return all tool names exposed by this executor."""
        ...

    def to_dspy_tools(self) -> list[dspy.Tool]:
        """Convert executor-backed tools to DSPy tool objects."""
        ...

    def close(self) -> None:
        """Release tool resources."""
        ...


ToolExecutor = SyncToolExecutor


def _invoke_permission_gate(
    gate: PermissionGate,
    name: str,
    args: Mapping[str, Any],
    context: Mapping[str, Any] | None,
) -> str:
    """Invoke a permission gate with MCP context when its signature accepts it.

    Two-argument permission hooks are a public compatibility seam. Signature
    binding selects the legacy form before invocation instead of catching a
    ``TypeError`` from inside the hook and accidentally executing it twice.
    """

    if context is None:
        return gate(name, args)  # type: ignore[call-arg]
    try:
        gate_signature = inspect.signature(gate)
    except (TypeError, ValueError):
        return gate(name, args, context)  # type: ignore[call-arg]
    try:
        gate_signature.bind(name, args, context)
    except TypeError:
        return gate(name, args)  # type: ignore[call-arg]
    return gate(name, args, context)  # type: ignore[call-arg]


def _declared_mcp_permission_context(
    name: str,
    tool: Any,
    namespace_servers: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return annotation context for a tool owned by a declared MCP server.

    Built-in ``fs``/``shell`` tools retain their existing explicit semantics.
    Every configured server in ``namespace_servers`` is an external MCP
    capability, so missing or malformed annotations remain visible to the GACT
    gate and fail closed there.
    """

    namespace, separator, _bare_name = name.partition("_")
    if not separator or namespace not in namespace_servers:
        return None
    title = tool.get("title") if isinstance(tool, Mapping) else getattr(tool, "title", None)
    context: dict[str, Any] = {
        "kind": "external_mcp",
        "annotations": dict(_tool_annotations(tool)),
        "server": namespace,
    }
    if server_confirm.declares(tool):  # its server asks the person itself (one card)
        context["server_confirm"] = True
    return {**context, "title": title} if title else context  # a view-only tool's own title


def create_async_tool_executor(
    server: Any,
    *,
    timeout: float = 30.0,
    tool_timeouts: Mapping[str, float] | None = None,
    client_factory: ClientFactory | None = None,
    preloaded_tools: Mapping[str, Any] | None = None,
    namespace_servers: Mapping[str, Any] | None = None,
    server_id: str = "",
) -> "AsyncMCPToolExecutor":
    """Create an async FastMCP-backed tool executor.

    The caller owns startup and shutdown:

    - `await executor.start()` or `async with executor`
    - `await executor.aclose()`
    """
    return AsyncMCPToolExecutor(
        server,
        timeout=timeout,
        tool_timeouts=tool_timeouts,
        client_factory=client_factory,
        preloaded_tools=preloaded_tools,
        namespace_servers=namespace_servers,
        server_id=server_id,
    )


def create_sync_tool_executor(
    server: Any,
    *,
    timeout: float | None = None,
    tool_timeouts: Mapping[str, float] | None = None,
    client_factory: ClientFactory | None = None,
    preloaded_tools: Mapping[str, Any] | None = None,
    namespace_servers: Mapping[str, Any] | None = None,
    server_id: str = "",
) -> SyncToolExecutor:
    """Create a sync executor for CLI and deterministic expert call sites."""
    # #1186/#1244: config-resolved per-call ceiling. The default is a RUNAWAY
    # BACKSTOP, not an operational clock — the precise clocks are the tool's
    # declared #1230 budget, the caller's arg, or #1225 wait_for_terminal.
    effective_timeout = (
        conf.resolve(
            "tools.mcp.call_timeout_s",
            env="CLIO_MCP_CALL_TIMEOUT_S",
            default=600.0,
            cast=conf.as_float,
        )
        if timeout is None
        else timeout
    )
    return SyncMCPToolExecutor(
        server,
        timeout=effective_timeout,
        tool_timeouts=tool_timeouts,
        client_factory=client_factory,
        preloaded_tools=preloaded_tools,
        namespace_servers=namespace_servers,
        server_id=server_id,
    )


class SyncMCPToolExecutor(SyncNamespacePreparationMixin):
    """Sync adapter for async MCP tools.

    This is the CLI/DSPy path. It owns one event-loop thread per executor and
    delegates all FastMCP work to `AsyncMCPToolExecutor`, making the sync/async
    boundary explicit and replaceable.
    """

    def __init__(
        self,
        server: Any,
        timeout: float = 30.0,
        tool_timeouts: Mapping[str, float] | None = None,
        client_factory: ClientFactory | None = None,
        permission_gate: PermissionGate | None = None,
        tool_observer: Optional[ToolObserver | LegacyToolObserver] = None,
        preloaded_tools: Mapping[str, Any] | None = None,
        namespace_servers: Mapping[str, Any] | None = None,
        server_id: str = "",
    ):
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        cleaned_tool_timeouts = _clean_tool_timeouts(tool_timeouts)

        self._timeout = timeout
        self._tool_timeouts = cleaned_tool_timeouts
        self._async_executor = AsyncMCPToolExecutor(
            server,
            timeout=timeout,
            preloaded_tools=preloaded_tools,
            namespace_servers=namespace_servers,
            tool_timeouts=cleaned_tool_timeouts,
            client_factory=client_factory,
            server_id=server_id,
        )
        # Explicit hooks win; omitted hooks resolve the current runtime dynamically.
        # The permission gate must allow each invocation before dispatch.
        self._permission_gate = permission_gate
        # iowarp/clio-agent#2: optional observer called BEFORE
        # ("started") and AFTER ("completed", error?) every tool
        # invocation. Same global-fallback story.
        self._tool_observer = tool_observer
        self._failure_lock = threading.Lock()
        self._consecutive_failures: dict[str, int] = {}
        self._closed = False
        self._close_lock = threading.Lock()
        # Reaper instrumentation (#933): last-activity clock + in-flight count.
        self._last_activity = time.monotonic()
        self._inflight = 0
        self._inflight_lock = threading.Lock()

        app_loop = task_calls.executor_loop()  # sessions on the app loop
        self._owns_loop = app_loop is None
        self._loop = app_loop or asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="clio-sync-mcp-tool-executor",
            daemon=True,
        )
        if self._owns_loop:
            self._thread.start()

        try:  # progress-based: waits while the servers it starts keep working
            self._run_while_server_works(self._async_executor.start(), action="executor setup")
        except TimeoutError:
            self.close()
            raise
        except Exception as exc:
            from clio_agent.errors import CancellationError  # noqa: PLC0415

            self.close()
            if isinstance(exc, CancellationError):
                raise  # the person stopped the turn; it is not a setup failure
            raise RuntimeError(f"SyncMCPToolExecutor setup failed: {exc}") from exc

    @property
    def closed(self) -> bool:
        """Return whether the executor has been closed."""
        return self._closed

    @property
    def busy(self) -> bool:
        """Return whether a tool call is currently in flight (#933 drain guard)."""
        with self._inflight_lock:
            return self._inflight > 0

    def idle_for(self) -> float:
        """Seconds since the last call started or finished (#933 idle TTL clock)."""
        with self._inflight_lock:
            return time.monotonic() - self._last_activity

    @property
    def _mcp_tools(self) -> dict[str, Any]:
        """Compatibility access to discovered MCP tool definitions."""
        return self._async_executor._mcp_tools

    def __enter__(self) -> "SyncMCPToolExecutor":
        """Return this executor from a sync context manager."""
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Close this executor from a sync context manager."""
        self.close()

    def _run_loop(self) -> None:
        """Run the background event loop until close()."""
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            pending = [task for task in asyncio.all_tasks(self._loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            with suppress(Exception):
                self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.close()

    def call_tool(self, name: str, args: Mapping[str, Any]) -> str:
        """Call an MCP tool synchronously via the background event loop.

        Two optional injection points fire around the underlying FastMCP call:
          1. ``permission_gate(name, args) -> {"allow"|"deny"}`` —
             when configured, runs first. "deny" raises PermissionError;
             the ReAct loop reports it back as the assistant answer.
          2. ``tool_observer(name, args, phase, error?, result?)`` —
             non-blocking notifications of "started" + "completed"
             so the GACT layer can publish tool.call.* events and bounded
             returned evidence.
        """

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        with self._inflight_lock:
            self._inflight += 1
            self._last_activity = time.monotonic()
        try:
            with call_identity_scope(), stall_watch.watch("tool_call_before_started", name):
                return self._call_tool_inner(name, args, return_raw=False)
        finally:
            with self._inflight_lock:
                self._inflight -= 1
                self._last_activity = time.monotonic()

    def call_tool_result(self, name: str, args: Mapping[str, Any]) -> Any:
        """Call a tool through the normal gate/observers and return CallToolResult.

        This is reserved for the MCP Apps bridge. Agent-facing callers must use
        :meth:`call_tool`, whose result is the legacy trace-safe text projection.
        """

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        with self._inflight_lock:
            self._inflight += 1
            self._last_activity = time.monotonic()
        try:
            with call_identity_scope(), stall_watch.watch("tool_call_before_started", name):
                return self._call_tool_inner(name, args, return_raw=True)
        finally:
            with self._inflight_lock:
                self._inflight -= 1
                self._last_activity = time.monotonic()

    def _server_cwd(self, name: str) -> str:
        """The working directory tool ``name``'s server resolves a relative path in.

        A stdio server's is the folder CLIO started it in; CLIO's in-process built-ins
        resolve one as its file policy does. ``""`` when the server's files are not on
        this machine (a remote one) or its directory is unknown.
        """

        from clio_agent.tools import namespace_instances  # noqa: PLC0415
        from clio_agent.tools.builtin_gateway import builtin_servers  # noqa: PLC0415
        from clio_agent.tools.file_policy import relative_base  # noqa: PLC0415

        namespace = name.partition("_")[0]
        proxy = self._async_executor._namespace_servers.get(namespace)
        if proxy is not None:
            return namespace_instances.server_cwd(proxy)
        if namespace in {builtin for builtin, _server in builtin_servers()}:
            base = relative_base()
            return str(base) if base is not None else ""
        return ""

    def _call_tool_inner(
        self,
        name: str,
        args: Mapping[str, Any],
        *,
        return_raw: bool,
    ) -> Any:
        hooks = current_tool_runtime()
        permission_gate = self._permission_gate or hooks.permission_gate
        tool_observer = self._tool_observer or hooks.tool_observer
        mcp_app_observer = hooks.mcp_app_observer
        cancellation_checker = with_scope_stop(hooks.cancellation_checker)

        def raise_if_cancelled(stage: str) -> None:
            if cancellation_checker is not None and cancellation_checker():
                raise foreground_cancel._tool_cancellation_error(name, stage)

        # The call runs exactly as the agent asked: a relative path is the server's to
        # resolve, against its working directory; a failed call gets a "did you mean"
        # hint, never a rewrite.
        tool_paths.bind_call(name, self._mcp_tools.get(name))  # its paths
        effective_args = dict(args)
        _bind_server_cwd(name, self._server_cwd(name))

        approval = task_calls.capture_approval(name, effective_args) if permission_gate else None
        decision_seen: Any = None
        if permission_gate is not None:
            permission_context = _declared_mcp_permission_context(
                name,
                self._mcp_tools.get(name),
                self._async_executor._namespace_servers,
            )
            try:
                decision = _invoke_permission_gate(
                    permission_gate,
                    name,
                    dict(effective_args),
                    permission_context,
                )
            except Exception as exc:  # noqa: BLE001
                raise PermissionError(f"permission gate raised: {exc!r}") from exc
            if decision != "allow":
                # Preserve mode-aware denials without importing GACT; legacy string hooks
                # retain the generic refusal. The typed policy audit reason is unchanged.
                deny_message = getattr(decision, "deny_message", "")
                message = deny_message or f"tool call {name!r} denied by permission gate"
                raise notify_refused_call(tool_observer, name, effective_args, message, decision)
            decision_seen = decision

        raise_if_cancelled("tool_call_before")

        # P2.3: gate-stashed, single-fire PreToolUse decision. ``modify`` mutates input;
        # ``synthesize`` skips the call for a fabricated result (no PostToolUse if raw).
        intercept = (
            hooks.tool_interceptor(name, dict(effective_args)) if hooks.tool_interceptor else None
        )
        hook_note = ""
        if (
            intercept is not None
            and intercept.kind == "modify"
            and intercept.modified_args is not None
        ):
            effective_args = dict(intercept.modified_args)
            arguments = json.dumps(effective_args, default=str)
            hook_note = harness_notes.hook_note("arguments_changed", arguments=arguments)
            injections.note("hook", hook_note)
        elif intercept is not None and intercept.kind == "synthesize":
            notify_tool_observer(tool_observer, name, effective_args, "started", None)
            notify_tool_observer(
                tool_observer, name, effective_args, "completed", None, intercept.result
            )
            self._record_tool_success(name)
            if return_raw:
                return intercept.result  # MCP Apps bridge is not model-facing: no PostToolUse
            synthesized = harness_notes.hook_note("tool_answered")
            injections.note("hook", synthesized)
            observation = assemble_model_observation(
                hooks.post_tool,
                name,
                effective_args,
                intercept.result,
                is_error=False,
                synthetic=True,
            )
            return f"{synthesized}\n\n{observation}"

        stall_watch.passed()
        observer_handle = notify_tool_observer(tool_observer, name, effective_args, "started", None)
        presentation_snapshot = tool_presentation.capture_tool_presentation(name, effective_args)
        forward_progress = observer_progress_handler(
            tool_observer, name, effective_args, observer_handle
        )

        app_loop = task_calls.application_loop()
        timeout = foreground_cancel.inline_timeout(self._async_executor, name, effective_args)
        task_call_token = task_calls.begin_invocation(
            approval=approval, server_confirm=bool(getattr(decision_seen, "server_confirm", False))
        )
        try:
            with commitment_activity.track(timeout is None):
                outcome = foreground_cancel._run_foreground_coroutine(
                    app_loop or self._loop,
                    self._async_executor.call_tool_result(
                        name,
                        effective_args,
                        progress_handler=forward_progress,
                    ),
                    timeout=(None if timeout is None else timeout + SYNC_TOOL_RESULT_GRACE_SECONDS),
                    action=f"MCP tool {name!r}",
                    cancellation_checker=cancellation_checker,
                    wait_for_settlement=app_loop is not None,
                    cancellation_error=lambda wire_settled: (
                        foreground_cancel._tool_cancellation_error(
                            name,
                            "tool_call_in_flight",
                            wire_settled=wire_settled,
                        )
                    ),
                )
        except Exception as exc:
            if (
                timeout is not None
                and isinstance(exc, TimeoutError)
                and not self._async_executor._tool_timeout_is_retry_safe(name)
            ):
                uncertain = self._async_executor.mark_uncertain_mutating_timeout(
                    name, effective_args, cast(float, timeout)
                )
                error_text = repr(uncertain)
                notify_tool_observer(tool_observer, name, effective_args, "completed", error_text)
                raise uncertain from exc
            error_text = repr(exc)
            if hint := missing_path_hint(effective_args):
                exc.add_note(hint)
                injections.note("path_hint", hint)
            from clio_agent.tools.tool_hooks import boundary_error_note  # noqa: PLC0415

            if note := boundary_error_note(name, effective_args):  # #1905: fence refusal
                exc.add_note(note)
            if not isinstance(exc, UncertainMutatingToolOutcomeError):
                if warning := self._record_tool_failure(name, error_text):
                    exc.add_note(warning)
                    injections.note("circuit_breaker", warning)
            trace = {"error": exc.to_dict()} if isinstance(exc, ClioError) else None
            notify_tool_observer(
                tool_observer, name, effective_args, "completed", error_text, trace
            )
            raise
        finally:
            task_calls.TASK_CALL.reset(task_call_token)
        result = model_result(name, outcome, return_raw=return_raw)  # caller's thread: custody
        mcp_result_media.show_to_model(outcome.raw_result, name)  # its images reach the model
        observer_result = tool_presentation.observe_mcp_result(
            name, outcome.raw_result, effective_args, presentation_snapshot
        )
        structured_error = structured_tool_result_error(outcome.raw_result)
        breaker_warning = ""
        if structured_error:
            breaker_warning = self._record_tool_failure(name, structured_error, effective_args)
            notify_tool_observer(
                tool_observer,
                name,
                effective_args,
                "completed",
                structured_error,
                observer_result,
            )
        else:
            self._record_tool_success(name)
            notify_tool_observer(
                tool_observer,
                name,
                effective_args,
                "completed",
                None,
                observer_result,
            )
            if mcp_app_observer is not None:
                try:
                    mcp_app_observer(
                        name,
                        effective_args,
                        self._mcp_tools.get(name),
                        outcome.raw_result,
                        outcome.source_namespace,
                    )
                except Exception as exc:  # noqa: BLE001 - the tool itself succeeded
                    logger.exception(
                        "MCP App result admission failed tool=%r reason=mcp_app_admission_failed: %s",
                        name,
                        exc,
                    )

        if return_raw:
            return outcome.raw_result  # MCP Apps bridge is not model-facing: no PostToolUse
        if structured_error and (hint := missing_path_hint(effective_args)):
            result = f"{hint}\n\n{result}"
            injections.note("path_hint", hint)
        if breaker_warning:
            result = f"{breaker_warning}\n\n{result}"
            injections.note("circuit_breaker", breaker_warning)
        if hook_note := "\n\n".join(filter(None, (getattr(decision_seen, "note", ""), hook_note))):
            result = f"{hook_note}\n\n{result}"  # a person's comment on their Allow comes first
        # The model-visible observation (minted artifact identity, then P2.3 PostToolUse),
        # assembled AFTER the observer recorded the real effect (the trace keeps the result).
        result = assemble_model_observation(
            hooks.post_tool,
            name,
            effective_args,
            result,
            is_error=structured_error is not None,
            synthetic=False,
        )
        if structured_error is not None and isinstance(result, str):
            # The transport's isError reaches the calling loop with the text (gap 2).
            result = FailedObservation(result)
        return result

    def read_resource(self, namespace: str | None, uri: str) -> Any:
        """Read one resource from the exact originating MCP namespace."""

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        return self._run_coroutine(
            self._async_executor.read_resource(namespace, uri),
            timeout=self._timeout,
            action=f"MCP resource {uri!r}",
        )

    def _record_tool_failure(
        self, name: str, error_text: str, arguments: Mapping[str, Any] | None = None
    ) -> str:
        """Count a failure; at the reminder's ``after``, return the fact the agent gets.

        Nothing is blocked: the next call runs and returns its own result or error. A
        call that raised (the tool did not answer) counts against the tool. A call the
        tool answered with an error (``arguments`` given) counts against that same call
        only: a read-only command that exits non-zero, polled beside others, is not
        the tool failing (W17 take 1o: ``relay_exec_read`` warned after a missing
        result file and a disabled ``sacct``). Any success of the tool resets both.
        """
        del error_text  # every failure counts; its wording is not classified
        key = name
        if arguments is not None:
            digest = hashlib.sha256(
                json.dumps(arguments, sort_keys=True, default=str).encode()
            ).hexdigest()[:16]
            key = f"{name}\x00{digest}"
        with self._failure_lock:
            count = self._consecutive_failures.get(key, 0) + 1
            self._consecutive_failures[key] = count
        if count != harness_notes.failure_warning_after():
            return ""
        return harness_notes.circuit_warning_note(name, count)

    def _record_tool_success(self, name: str) -> None:
        """Clear repeated-failure state after a successful tool call."""

        prefix = f"{name}\x00"
        with self._failure_lock:
            self._consecutive_failures.pop(name, None)
            for key in [key for key in self._consecutive_failures if key.startswith(prefix)]:
                del self._consecutive_failures[key]

    def _timeout_for_tool(self, name: str) -> float:
        """Return the effective timeout for a single tool invocation."""

        return self._tool_timeouts.get(name, self._timeout)

    def get_tool_names(self) -> list[str]:
        """Return names of all available tools."""
        return self._async_executor.get_tool_names()

    def get_all_tool_definitions(self) -> dict[str, Any]:
        """Return all definitions, including app-only tools."""

        return self._async_executor.get_all_tool_definitions()

    def namespaces(self) -> tuple[str, ...]:
        """Declared server namespaces this executor routes to (#1201 gact readers)."""
        return self._async_executor.namespaces()

    def to_dspy_tools(self) -> list[dspy.Tool]:
        """Convert MCP tools to DSPy Tool objects."""
        return _make_dspy_tools(self._async_executor.get_tool_definitions(), self.call_tool)

    def close(self) -> None:
        """Shut down the executor, closing the client and event loop."""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True

            if self._loop.is_running():
                try:
                    # The close bounds itself; waiting less stops the loop under the
                    # servers' shielded stops and leaves their process trees running.
                    self._run_coroutine(
                        self._async_executor.aclose(),
                        timeout=EXECUTOR_CLOSE_S,
                        action="MCP executor close",
                    )
                except TimeoutError as exc:
                    log_close_failure("executor", exc)
                except Exception as exc:  # noqa: BLE001 - client-close error logged at debug; teardown continues
                    logger.debug("Error closing SyncMCPToolExecutor client: %s", exc)

            if self._owns_loop and not self._loop.is_closed():
                with suppress(RuntimeError):
                    self._loop.call_soon_threadsafe(self._loop.stop)

        if self._owns_loop and threading.current_thread() is not self._thread:
            self._thread.join(timeout=5)

    def _run_coroutine(self, coro: Any, *, timeout: float, action: str) -> Any:
        from clio_agent.tools.loop_wait import loop_result  # noqa: PLC0415

        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return loop_result(future, timeout)
        except concurrent.futures.TimeoutError as exc:
            if future.done():
                raise
            future.cancel()
            raise TimeoutError(f"{action} timed out after {timeout:g}s") from exc


class MCPToolBridge(SyncMCPToolExecutor):
    """Backward-compatible name for the sync MCP tool executor."""


# The designation module owns where an output path lands (#966); imported LAZILY
# because execution.py loads during ``clio_agent.gact`` package init.


def _bind_server_cwd(name: str, cwd: str) -> None:
    from clio_agent.gact.artifacts.designation import bind_server_cwd  # noqa: PLC0415

    bind_server_cwd(name, cwd)


def _make_dspy_tools(
    mcp_tools: Mapping[str, Any],
    call_tool: Callable[[str, Mapping[str, Any]], str],
) -> list[dspy.Tool]:
    """Convert discovered MCP tool definitions to DSPy Tool objects."""
    return [
        _make_dspy_tool(name, mcp_tool, call_tool)
        for name, mcp_tool in mcp_tools.items()
        if _tool_visible_to_model(name, mcp_tool)
    ]


def _make_dspy_tool(
    name: str,
    mcp_tool: Any,
    call_tool: Callable[[str, Mapping[str, Any]], str],
) -> dspy.Tool:
    # Keep DSPy off the agent-less desktop startup path until a tool is constructed.
    from clio_agent.tools.dspy_mcp_tool import MCPBoundTool, bind_input_contract

    description = task_descriptions.mcp_task_description(mcp_tool, fallback=name)

    def tool_fn(**kwargs: Any) -> str:
        return call_tool(name, kwargs)

    tool_fn.__name__ = name
    tool_fn.__doc__ = description
    # Bridged calls notify here; prevent instrumentation from adding a duplicate.
    setattr(tool_fn, TOOL_OBSERVED_ATTR, True)
    from clio_agent.gact.agents.tool_instrumentation import stamp_mcp_tool_title  # noqa: PLC0415

    stamp_mcp_tool_title(tool_fn, mcp_tool)

    properties = task_calls.task_arguments(_tool_input_schema(mcp_tool).get("properties", {}))

    tool = MCPBoundTool(func=tool_fn, name=name, desc=description, args=properties)
    return bind_input_contract(tool, _tool_input_schema(mcp_tool))


__all__ = [
    "AsyncMCPToolExecutor",
    "AsyncToolExecutor",
    "ClientFactory",
    "MCPClientProtocol",
    "MCPToolBridge",
    "SyncMCPToolExecutor",
    "SyncToolExecutor",
    "TOOL_OBSERVED_ATTR",
    "ToolExecutor",
    "ToolRuntimeHooks",
    "UncertainMutatingToolOutcomeError",
    "create_async_tool_executor",
    "create_sync_tool_executor",
    "current_tool_runtime",
    "get_active_tool_server_set",
    "get_active_tool_workspace_root",
    "notify_global_tool_observer",
    "notify_tool_observer",
    "recorded_tool_runtime_reasons",
    "set_tool_runtime_fallback",
    "set_tool_runtime_resolver",
    "tool_server_set_context",
    "tool_workspace_context",
]
