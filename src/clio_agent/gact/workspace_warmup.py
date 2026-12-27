"""Prepare a workspace fleet without allocating a conversation.

The default agent's plugin MCP servers and always-load MCP services use the same
workspace executor that a later session will use, through the session warm-up's rule
(:func:`clio_agent.gact.session_warmup.warm_session_servers`): a server with no listing
is started once to list it, a listed one only has its environment built. Leaving the
composer needs no session cleanup: the ordinary fleet idle reaper owns any connection
a listing opened.

Three moments start this preparation, all off the serving loop:

* the agent becoming ready (:func:`start_launch_warmup`): a CLIO-owned root's fleet
  provisions every default server, lists each one with no listing, persists the
  listing and is then closed, so the first turn of any workspace already has the
  definitions;
* a workspace being created (``POST /v1/workspaces``) and the default agent changing;
* the composer's explicit ``POST /v1/workspaces/{wid}/warmup``.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Any, Literal, cast

from clio_agent.gact import session_warmup, warmup_revision
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.runtime.globals import _gact_app_context
from clio_agent.runtime import trace
from clio_agent.tools.execution import tool_server_set_context, tool_workspace_context
from clio_agent.tools.workspace_root import canonical_workspace_root

logger = logging.getLogger(__name__)
WarmupStatus = Literal["warming", "disabled", "unavailable"]
_Key = tuple[int, int, str, str]
_inflight: set[_Key] = set()
_lock = threading.Lock()
#: The CLIO-owned folder (under the user state dir) the launch warm-up runs its fleet in.
LAUNCH_WARMUP_DIR = "launch-warmup"


def launch_warmup_root() -> str:
    """The CLIO-owned root of the launch warm-up's fleet (created on first use)."""
    from clio_agent.paths import user_state_dir  # noqa: PLC0415

    root = user_state_dir() / LAUNCH_WARMUP_DIR
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


@dataclass(frozen=True)
class _Plan:
    agent: Any
    root: str
    server_set: str
    close_after: bool


def _prepare(
    app: Any,
    root: str | None,
    close_after: bool,
    workspace_id: str = "",
    *,
    best_effort: bool = False,
) -> _Plan | WarmupStatus:
    """Resolve the fleet off-loop, without reserving it on behalf of a cancelled caller."""
    if root is None and close_after:
        try:
            root = launch_warmup_root()
        except OSError:
            logger.exception("launch_warmup_root_unavailable")
            return "unavailable"
    if not session_warmup.session_warmup_enabled():
        return "disabled"
    agent = getattr(app.state, "agent", None)
    if not callable(getattr(agent, "_active_tool_executor", None)):
        return "unavailable"
    registered = root
    root = canonical_workspace_root(root)
    if not root:
        return "unavailable"
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        agent_server_set,
        default_agent_ref,
        default_conversation_mode,
    )
    from clio_agent.gact.mcp_user_configuration import McpUserConfigurationError  # noqa: PLC0415

    ref, mode = default_agent_ref(app), default_conversation_mode(app)
    try:
        server_set = agent_server_set(app, ref)
    except (SessionAgentUnavailable, McpUserConfigurationError, OSError) as exc:
        if not best_effort:
            raise
        logger.warning(
            "workspace_warmup_failed agent=%s reason=%s",
            ref,
            exc.reason if isinstance(exc, SessionAgentUnavailable) else type(exc).__name__,
        )
        return "unavailable"
    if (
        workspace_id
        and getattr(app.state.workspaces.get(workspace_id), "root_path", None) != registered
    ):
        logger.info("workspace_warmup_root_changed")
        return "unavailable"
    if (ref, mode) != (default_agent_ref(app), default_conversation_mode(app)):
        logger.info("workspace_warmup_defaults_changed")
        return "unavailable"
    return _Plan(agent, root, server_set, close_after)


def _reserve(app: Any, plan: _Plan) -> _Key | WarmupStatus:
    if getattr(app.state, "agent", None) is not plan.agent:
        logger.info("workspace_warmup_agent_changed")
        return "unavailable"
    key = (id(app), id(plan.agent), plan.root, plan.server_set)
    with _lock:
        if key in _inflight:
            return "warming"
        _inflight.add(key)
    return key


def start_launch_warmup(app: Any) -> WarmupStatus:
    """Start the launch fleet for a synchronous standalone caller."""
    return _start_prepared(app, _prepare(app, None, True, best_effort=True))


def start_workspace_warmup(app: Any, root: str, *, close_after: bool = False) -> WarmupStatus:
    """Start or join preparation without a serving loop."""
    return _start_prepared(app, _prepare(app, root, close_after))


def _start_prepared(app: Any, plan: _Plan | WarmupStatus) -> WarmupStatus:
    if isinstance(plan, str):
        return plan
    key = _reserve(app, plan)
    if isinstance(key, str):
        return key

    def warm_and_release() -> None:
        try:
            _warm(app, plan)
        finally:
            _release(key)

    warmup_revision.start_revision_warmup(
        app,
        warm_and_release,
        name="clio-workspace-warmup",
        aborted=lambda: _release(key),
    )
    return "warming"


async def start_workspace_warmup_async(
    app: Any, root: str | None = None, *, workspace_id: str = "", best_effort: bool = False
) -> WarmupStatus:
    """Await only resolution; keep one revision reader through the background fleet.

    An omitted root selects the private launch fleet, closed after listing.
    Launch and post-save callers log resolution failures; an explicit warmup
    request needs the error itself to tell the client what to fix.
    """
    gate = warmup_revision.revision_gate(app)

    async def prepare() -> _Plan | WarmupStatus:
        plan = await join_off_loop(
            _prepare, app, root, root is None, workspace_id, best_effort=best_effort
        )
        if warmup_revision.revision_gate(app) is not gate:
            logger.info("workspace_warmup_revision_gate_changed")
            return "unavailable"
        return plan

    if gate is None:
        return _start_prepared(app, await prepare())

    loop = asyncio.get_running_loop()
    ready: asyncio.Future[WarmupStatus] = loop.create_future()

    async def run() -> None:
        plan = await prepare()
        if ready.cancelled():
            return
        if isinstance(plan, str):
            ready.set_result(plan)
            return
        key = _reserve(app, plan)
        if isinstance(key, str):
            ready.set_result(key)
            return
        try:
            ready.set_result("warming")
            await warmup_revision.finish_thread(lambda: _warm(app, plan))
        finally:
            _release(key)

    def finished(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            ready.cancel()
        elif (error := task.exception()) is not None:
            if not ready.done():
                ready.set_exception(error)
            else:
                logger.error("workspace_warmup_failed", exc_info=error)

    task = warmup_revision.start_gated_warmup(gate, run, name="clio-workspace-warmup")
    task.add_done_callback(finished)
    try:
        return await ready
    except asyncio.CancelledError:
        if ready.cancelled():
            task.cancel()
        raise


def _release(key: _Key) -> None:
    with _lock:
        _inflight.discard(key)


def _warm(app: Any, plan: _Plan) -> None:
    agent, root, server_set = plan.agent, plan.root, plan.server_set
    if getattr(app.state, "agent", None) is not agent:
        logger.info("workspace_warmup_agent_changed")
        return
    started = time.monotonic()
    try:
        from clio_agent.tools.reaper import residency_lease  # noqa: PLC0415

        lease = getattr(agent, "lease_workspace_fleet", None)
        with (
            _gact_app_context(app),
            cast(AbstractContextManager[None], residency_lease(agent, root, wait=True))
            if callable(lease)
            else nullcontext(),
            tool_workspace_context(root),
            tool_server_set_context(server_set),
        ):
            report = session_warmup.warm_session_servers(agent)
        trace.event(
            "TOOLS",
            "workspace_warmup_finished root=%s server_set=%s seconds=%.1f servers=%s",
            root,
            server_set,
            time.monotonic() - started,
            report,
        )
    except Exception:
        # Best-effort startup never blocks Send; the real turn retries failures.
        logger.exception("workspace_warmup_failed root=%s server_set=%s", root, server_set)
    finally:
        if plan.close_after:
            _close_fleet(agent, root)


def _close_fleet(agent: Any, root: str) -> None:
    """Close a warm-up's fleet once its listings are persisted (never a busy one)."""
    restart = getattr(agent, "request_fleet_restart", None)
    if not callable(restart):
        return
    try:
        outcome = restart(root)
    except Exception:
        logger.exception("workspace_warmup_close_failed root=%s", root)
        return
    logger.info("workspace_warmup_closed root=%s outcome=%s", root, outcome)
