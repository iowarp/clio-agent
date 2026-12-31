"""Tool execution boundaries for CLIO experts."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import hashlib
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

from clio.hooks.words import CallOrigin, Power
from clio_agent import conf, injections
from clio_agent.errors import ClioError
from clio_agent.runtime import commitment_activity
from clio_agent.runtime.cancellation import with_scope_stop
from clio_agent.runtime.stream_audit import stream_audit
from clio_agent.tools import foreground_cancellation as foreground_cancel
from clio_agent.tools import (
    harness_notes,
    mcp_result_media,
    mount_failures,
    stall_watch,
    start_failure,
    tool_presentation,
)
from clio_agent.tools import task_call_context as task_calls
from clio_agent.tools import tool_path_contract as tool_paths
from clio_agent.tools.mcp_a2ui_result import model_result
from clio_agent.tools.mcp_client_lifecycle import EXECUTOR_CLOSE_S, log_close_failure
from clio_agent.tools.mcp_dspy_tools import (  # noqa: F401
    TOOL_OBSERVED_ATTR,
    _make_dspy_tool,
    _make_dspy_tools,
)
from clio_agent.tools.mcp_executor import (
    SYNC_TOOL_RESULT_GRACE_SECONDS,
    AsyncMCPToolExecutor,
    ClientFactory,
    MCPClientProtocol,
    UncertainMutatingToolOutcomeError,
    _clean_tool_timeouts,
    _tool_input_schema,
)
from clio_agent.tools.mcp_namespace_executor import SyncNamespacePreparationMixin
from clio_agent.tools.mcp_permission_context import (
    _declared_mcp_permission_context,
    _invoke_permission_gate,
)
from clio_agent.tools.path_hints import missing_path_hint
from clio_agent.tools.result_errors import FailedObservation, structured_tool_result_error
from clio_agent.tools.tool_hooks import (
    CALL_ORIGIN,
    HookedResult,
    PostToolHook,
    answered_note,
    apply_post_tool_hook,
    arguments_note,
    assemble_model_observation,
    hook_answer,
    raised_result,
    raw_result,
    with_notes,
)
from clio_agent.tools.tool_observation import (
    LegacyToolObserver,
    ToolObserver,
    call_identity_scope,
    hand_on_identity,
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
            shown_as = hand_on_identity()
            with (
                call_identity_scope(shown_as),
                stall_watch.watch("tool_call_before_started", name),
            ):
                return self._call_tool_inner(name, args, return_raw=False)
        finally:
            with self._inflight_lock:
                self._inflight -= 1
                self._last_activity = time.monotonic()

    def call_tool_result(
        self, name: str, args: Mapping[str, Any], *, for_agent: bool = False
    ) -> Any:
        """Call a tool through the normal gate, hooks and observers and return CallToolResult.

        For the callers that need the server's own result: an MCP App's page, CLIO itself, and
        an agent outside CLIO (``for_agent``), which also reads what hooks add. CLIO's agents
        use :meth:`call_tool`, whose result is text.
        """

        if self._closed:
            raise RuntimeError("SyncMCPToolExecutor is closed")
        with self._inflight_lock:
            self._inflight += 1
            self._last_activity = time.monotonic()
        origin = CALL_ORIGIN.set(CALL_ORIGIN.get() if for_agent else CallOrigin.view)
        try:
            with call_identity_scope(), stall_watch.watch("tool_call_before_started", name):
                return self._call_tool_inner(name, args, return_raw=True, for_agent=for_agent)
        finally:
            CALL_ORIGIN.reset(origin)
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

    def bind_paths(self, name: str) -> None:
        """Tell this context's checks which arguments of ``name`` are paths, and from where."""
        tool_paths.bind_call(name, self._mcp_tools.get(name))
        _bind_server_cwd(name, self._server_cwd(name))

    def gate_context(self, name: str) -> dict[str, Any]:
        """What the permission gate is told of the tool ``name``: what its server says of it."""
        definition = self._mcp_tools.get(name)
        said = _declared_mcp_permission_context(
            name, definition, self._async_executor._namespace_servers
        )
        return {**(said or {}), "input_schema": _tool_input_schema(definition)}

    def _call_tool_inner(
        self,
        name: str,
        args: Mapping[str, Any],
        *,
        return_raw: bool,
        for_agent: bool = True,
    ) -> Any:
        hooks = current_tool_runtime()
        #: What the reader of the result cannot take: a page has no agent to tell something.
        lacks = frozenset[Power]() if for_agent else frozenset({Power.add})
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
        self.bind_paths(name)
        effective_args = dict(args)

        approval = task_calls.capture_approval(name) if permission_gate else None
        decision_seen: Any = None
        changed = False
        if permission_gate is not None:
            permission_context = self.gate_context(name)
            try:
                decision = _invoke_permission_gate(
                    permission_gate,
                    name,
                    dict(effective_args),
                    permission_context,
                )
            except Exception as exc:  # noqa: BLE001
                raise PermissionError(f"permission gate raised: {exc!r}") from exc
            # The gate's decision carries the call to run: a hook, or the person who
            # approved it, may have changed the arguments or given the result.
            changed = bool(getattr(decision, "changed", False))
            if changed:
                effective_args = dict(cast(Any, decision).arguments)
            if decision != "allow":
                # A custom gate's plain word keeps the generic refusal.
                message = (
                    getattr(decision, "message", "")
                    or f"tool call {name!r} denied by permission gate"
                )
                raise notify_refused_call(tool_observer, name, effective_args, message, decision)
            decision_seen = decision
            if approval is not None:
                approval.allow(effective_args)

        raise_if_cancelled("tool_call_before")

        said = [getattr(decision_seen, "note", "")]  # a person's comment on their Allow
        if getattr(decision_seen, "answered", False):
            hook_answer(tool_observer, name, effective_args, decision_seen.result)
            self._record_tool_success(name)
            if return_raw:
                return raw_result(
                    None,
                    apply_post_tool_hook(
                        hooks.post_tool,
                        name,
                        effective_args,
                        decision_seen.result,
                        is_error=False,
                        synthetic=True,
                        lacks=lacks,
                    ),
                )
            answered = assemble_model_observation(
                hooks.post_tool,
                name,
                effective_args,
                decision_seen.result,
                is_error=False,
                synthetic=True,
            )
            read = with_notes([*said, answered_note()], answered.read())
            return FailedObservation(read) if answered.failed else read
        if changed:
            said.append(arguments_note(effective_args))

        # Refresh any relay-served loopback address (e.g. an idle-released pvserver
        # forward) before dialling a view/consumer tool so reattach succeeds on try 1.
        _served_app = getattr(mcp_app_observer, "_clio_app", None)
        if _served_app is not None and not name.endswith("_describe"):
            from clio_agent.gact import mcp_app_served_address  # noqa: PLC0415
            from clio_agent.gact.mcp_apps import call_tool_result_to_wire  # noqa: PLC0415

            effective_args = mcp_app_served_address.refresh_for_call(
                _served_app,
                self,
                name,
                effective_args,
                to_wire=call_tool_result_to_wire,
            )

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
            _ns, _sep, _ = name.partition("_")
            _ns_spec = (
                (getattr(self, "_clio_namespace_specs", None) or {}).get(_ns) if _sep else None
            )
            if _ns_spec is not None:
                from clio_agent.gact.mcp_background_prepare import (  # noqa: PLC0415
                    ensure_namespace_ready_for_call,
                )

                ensure_namespace_ready_for_call(
                    self, _ns, _ns_spec, cancellation_checker=cancellation_checker
                )
                mount_failures.clear(get_active_tool_workspace_root(), _ns)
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
                if made := raised_result(
                    hooks.post_tool, name, effective_args, uncertain, lacks=lacks
                ):
                    return _hooked_error(made, said, return_raw=return_raw)
                raise uncertain from exc
            error_text = repr(exc)
            if (typed := start_failure.describe(exc)) is not None:  # DC5: the typed reason
                exc.add_note(typed.for_agent)
                mount_failures.record(get_active_tool_workspace_root(), _ns, exc)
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
            if made := raised_result(hooks.post_tool, name, effective_args, exc, lacks=lacks):
                return _hooked_error(made, said, return_raw=return_raw)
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
            return raw_result(
                outcome.raw_result,
                apply_post_tool_hook(
                    hooks.post_tool,
                    name,
                    effective_args,
                    outcome.model_text,
                    is_error=structured_error is not None,
                    synthetic=False,
                    lacks=lacks,
                ),
            )
        if structured_error and (hint := missing_path_hint(effective_args)):
            result = f"{hint}\n\n{result}"
            injections.note("path_hint", hint)
        if breaker_warning:
            result = f"{breaker_warning}\n\n{result}"
            injections.note("circuit_breaker", breaker_warning)
        result = with_notes(said, result)  # the person's words, then what a hook changed
        # The model-visible observation (minted artifact identity, then P2.3 PostToolUse),
        # assembled AFTER the observer recorded the real effect (the trace keeps the result).
        made = assemble_model_observation(
            hooks.post_tool,
            name,
            effective_args,
            result,
            is_error=structured_error is not None,
            synthetic=False,
        )
        result = made.read()
        if made.failed and isinstance(result, str):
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


def _hooked_error(made: HookedResult, said: list[str], *, return_raw: bool) -> Any:
    """The result of a call that raised, as its hooks left it."""
    if return_raw:
        return raw_result(None, made)
    read = with_notes(said, made.read())
    return FailedObservation(read) if made.failed else read


# The designation module owns where an output path lands (#966); imported LAZILY
# because execution.py loads during ``clio_agent.gact`` package init.


def _bind_server_cwd(name: str, cwd: str) -> None:
    from clio_agent.gact.artifacts.designation import bind_server_cwd  # noqa: PLC0415

    bind_server_cwd(name, cwd)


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
