"""Lazy route mounting and PEP 562 re-export table for ``clio_agent.gact.app``.

Startup only needs the core chat surface (``/v1/health``, ``/v1/capabilities``,
``/v1/providers``, ``/v1/workspaces``, ``/v1/sessions``, ``/v1/sessions/{sid}/messages``,
``/v1/sessions/{sid}/events``, ``/v1/lifecycle``, ``/v1/system/sandbox``,
``/v1/permissions``). Importing the remaining 18+ route modules eagerly pulls in
``paramiko``, ``httpx``, artifact/storage/MCP/trace/schedule stacks and adds
several seconds to cold startup before uvicorn can even bind.

``install_lazy_routes`` defers those imports until either:
- the first HTTP request targeting a deferred route arrives (mounted on the
  spot by :class:`LazyRoutesMiddleware`, so no caller ever sees a 404), or
- a caller that needs one group's state asks for it (:func:`ensure_group_mounted`).

Stores that turns and tools read are not among them: ``app.state`` makes those itself
(:mod:`clio_agent.gact.runtime.rework_state`).
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import threading
import time
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Request

if TYPE_CHECKING:
    from fastapi import FastAPI
    from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

# Routes eagerly mounted during build_app() before uvicorn binds the port.
# Everything else mounts in Tier 1 (chat-core) or Tier 2 (non-chat) either on
# the first matching HTTP request or immediately after BOOT mark=serving.
_EAGER_PREFIXES: tuple[str, ...] = (
    "/v1/health",
    "/v1/lifecycle",
    "/v1/server/",
    "/v1/desktop/",
)

# Tier-1 chat-core route prefixes (mounted on first chat/workspace/provider/system
# call or immediately after serving, before Tier-2 non-chat routes).
_CHAT_CORE_PREFIXES: tuple[str, ...] = (
    "/v1/events",
    "/v1/workspaces",
    "/v1/capabilities",
    "/v1/capability-gaps",
    "/v1/metrics",
    "/v1/memory/stats",
    "/v1/session-defaults",
    "/v1/sessions",
    "/v1/messages",
    "/v1/providers",
    "/v1/shared",
)

# Sub-paths under /v1/sessions/{sid}/... or /v1/providers/... that belong to deferred routes.
_DEFERRED_SUBPATH_MARKERS: tuple[str, ...] = (
    "/artifacts",
    "/attempts",
    "/context",
    "/coordination-grants",
    "/dashboards",
    "/diffs",
    "/export",
    "/fork",
    "/interactions",
    "/message-state",
    "/move",
    "/pending-steers",
    "/retry",
    "/schedules",
    "/sources",
    "/timeline",
    "/plugin-activity",
    "/trace",
    "/provenance",
    "/questions",
    "/queued-messages",
    "/references",
    "/agent",
    "/agent-tasks",
    "/external-agent",
    "/async-processes",
    "/a2ui",
    "/composer",
    "/models/refresh",
    "/mcp",
    "/plugin-tabs",
    "/shown/",
    "/tasks",
    "/science-log",
    "/browser",
    "/work/",
)

# Deferred routes named by how the path ends: the memory switches of a workspace and of
# a session live in the memory group, and session work summaries live in session_extras,
# under prefixes that are otherwise chat-core. Left out, they either answered 404 or
# triggered a full mount_all fallback.
_DEFERRED_SUBPATH_ENDINGS: tuple[str, ...] = ("/memory", "/work")

# PEP 562 lazy re-exports for clio_agent.gact.app (preserves all import seams
# without paying import time at server startup).
LAZY_APP_REEXPORTS: dict[str, tuple[str, str]] = {
    # gact/scheduler_runtime.py
    "_fire_schedule": ("clio_agent.gact.scheduler_runtime", "_fire_schedule"),
    "_scheduler_tick": ("clio_agent.gact.scheduler_runtime", "_scheduler_tick"),
    "_scheduler_tick_once": ("clio_agent.gact.scheduler_runtime", "_scheduler_tick_once"),
    "_seconds_until_next_minute": (
        "clio_agent.gact.scheduler_runtime",
        "_seconds_until_next_minute",
    ),
    # gact/turn.py
    "_run_turn_in_background": ("clio_agent.gact.turn", "_run_turn_in_background"),
    "_start_background_user_turn": ("clio_agent.gact.turn", "_start_background_user_turn"),
    # gact/_params.py
    "_gact_turn_timeout_s": ("clio_agent.gact._params", "_gact_turn_timeout_s"),
    "_semantic_trace_detail_level": ("clio_agent.gact._params", "_semantic_trace_detail_level"),
    "_user_agent_bool_param": ("clio_agent.gact._params", "_user_agent_bool_param"),
    "_user_agent_float_param": ("clio_agent.gact._params", "_user_agent_float_param"),
    "_user_agent_int_param": ("clio_agent.gact._params", "_user_agent_int_param"),
    "_user_agent_param": ("clio_agent.gact._params", "_user_agent_param"),
    # gact/agents/*
    "_resolution": ("clio_agent.gact.agents", "resolution"),
    "_active_base_agent_tool_executor": (
        "clio_agent.gact.agents.builders",
        "_active_base_agent_tool_executor",
    ),
    "_dynamic_agent_lm_config": ("clio_agent.gact.agents.builders", "_dynamic_agent_lm_config"),
    "_tool_user_agent_max_iters": (
        "clio_agent.gact.agents.builders",
        "_tool_user_agent_max_iters",
    ),
    "_prompt_render_context": ("clio_agent.gact.agents.composition", "_prompt_render_context"),
    "_runtime_active_workspace_context": (
        "clio_agent.gact.agents.composition",
        "_runtime_active_workspace_context",
    ),
    "SessionAgentUnavailable": ("clio_agent.gact.agents.resolution", "SessionAgentUnavailable"),
    "_runtime_workspace_catalog_cwd": (
        "clio_agent.gact.agents.resolution",
        "_runtime_workspace_catalog_cwd",
    ),
    "resolve_session_agent": ("clio_agent.gact.agents.resolution", "resolve_session_agent"),
    "session_resolution": ("clio_agent.gact.agents.resolution", "session_resolution"),
    # gact/delegation.py
    "_coerce_expert_handoff_rows": (
        "clio_agent.gact.delegation",
        "_coerce_expert_handoff_rows",
    ),
    "_compact_exact_evidence_index": (
        "clio_agent.gact.delegation",
        "_compact_exact_evidence_index",
    ),
    "_expert_handoff_fields": ("clio_agent.gact.delegation", "_expert_handoff_fields"),
    "_json_objects_from_text": ("clio_agent.gact.delegation", "_json_objects_from_text"),
    "_merge_workflow_state_from_value": (
        "clio_agent.gact.delegation",
        "_merge_workflow_state_from_value",
    ),
    "_prediction_workflow_state": (
        "clio_agent.gact.delegation",
        "_prediction_workflow_state",
    ),
    "_workflow_state_from_handoff_rows": (
        "clio_agent.gact.delegation",
        "_workflow_state_from_handoff_rows",
    ),
    "_workflow_state_from_outputs": (
        "clio_agent.gact.delegation",
        "_workflow_state_from_outputs",
    ),
    "_workflow_state_payload": ("clio_agent.gact.delegation", "_workflow_state_payload"),
    # gact/enrichment.py
    "_BINARY_CONTEXT_INSPECTORS": ("clio_agent.gact.enrichment", "_BINARY_CONTEXT_INSPECTORS"),
    "_context_file_access_error": ("clio_agent.gact.enrichment", "_context_file_access_error"),
    "_context_file_turn_provenance": (
        "clio_agent.gact.enrichment",
        "_context_file_turn_provenance",
    ),
    "_enrich_with_context_files": ("clio_agent.gact.enrichment", "_enrich_with_context_files"),
    "_estimate_context_tokens": ("clio_agent.gact.enrichment", "_estimate_context_tokens"),
    "_finalize_context_frame": ("clio_agent.gact.enrichment", "_finalize_context_frame"),
    "_message_text_for_frame": ("clio_agent.gact.enrichment", "_message_text_for_frame"),
    "_record_context_frame": ("clio_agent.gact.enrichment", "_record_context_frame"),
    # gact/evidence.py
    "_bounded_tool_call_result": ("clio_agent.gact.evidence", "_bounded_tool_call_result"),
    "_dynamic_agent_runtime_provenance": (
        "clio_agent.gact.evidence",
        "_dynamic_agent_runtime_provenance",
    ),
    "_is_bounded_tool_result": ("clio_agent.gact.evidence", "_is_bounded_tool_result"),
    "_tool_result_is_error": ("clio_agent.gact.evidence", "_tool_result_is_error"),
    "_tool_result_preview": ("clio_agent.gact.evidence", "_tool_result_preview"),
    # gact/messaging.py
    "_agent_accepts_images": ("clio_agent.gact.messaging", "_agent_accepts_images"),
    "_ask_user_options_from_action": (
        "clio_agent.gact.messaging",
        "_ask_user_options_from_action",
    ),
    "_ask_user_resume_text": ("clio_agent.gact.messaging", "_ask_user_resume_text"),
    "_coerce_ask_user_action": ("clio_agent.gact.messaging", "_coerce_ask_user_action"),
    "_dspy_images_from_parts": ("clio_agent.gact.messaging", "_dspy_images_from_parts"),
    "_format_subagent_input": ("clio_agent.gact.messaging", "_format_subagent_input"),
    "_image_part_summaries": ("clio_agent.gact.messaging", "_image_part_summaries"),
    "_prediction_summary": ("clio_agent.gact.messaging", "_prediction_summary"),
    "_user_message_parts": ("clio_agent.gact.messaging", "_user_message_parts"),
    # gact/providers/*
    "_is_placeholder_api_key": ("clio_agent.gact.providers.auth", "_is_placeholder_api_key"),
    "_refresh_argonne_lm_token": (
        "clio_agent.gact.providers.auth",
        "_refresh_argonne_lm_token",
    ),
    "_resolve_argonne_runtime_api_key": (
        "clio_agent.gact.providers.auth",
        "_resolve_argonne_runtime_api_key",
    ),
    "_active_lm_model_ref": ("clio_agent.gact.providers.config", "_active_lm_model_ref"),
    "_active_lm_supports_vision": (
        "clio_agent.gact.providers.config",
        "_active_lm_supports_vision",
    ),
    "_current_lm_model_id": ("clio_agent.gact.providers.config", "_current_lm_model_id"),
    "_effective_lm_config": ("clio_agent.gact.providers.config", "_effective_lm_config"),
    "_image_part_error": ("clio_agent.gact.providers.config", "_image_part_error"),
    "_model_ref_dict": ("clio_agent.gact.providers.config", "_model_ref_dict"),
    "_model_ref_is_empty": ("clio_agent.gact.providers.config", "_model_ref_is_empty"),
    "_model_ref_matches_active": (
        "clio_agent.gact.providers.config",
        "_model_ref_matches_active",
    ),
    "_provider_runtime_kind": ("clio_agent.gact.providers.config", "_provider_runtime_kind"),
    "_unsupported_model_ref_error": (
        "clio_agent.gact.providers.config",
        "_unsupported_model_ref_error",
    ),
    "_clear_session_model_refs": (
        "clio_agent.gact.providers.config",
        "clear_session_model_refs",
    ),
    "_lm_studio_api_root": ("clio_agent.gact.providers.lmstudio", "_lm_studio_api_root"),
    "_lm_studio_headers": ("clio_agent.gact.providers.lmstudio", "_lm_studio_headers"),
    "_release_owned_lm_studio_instance": (
        "clio_agent.gact.providers.lmstudio",
        "_release_owned_lm_studio_instance",
    ),
    # gact/tool_observer.py
    "_OBSERVER_CALL_IDS": ("clio_agent.gact.tool_observer", "_OBSERVER_CALL_IDS"),
    "_OBSERVER_CALL_T0": ("clio_agent.gact.tool_observer", "_OBSERVER_CALL_T0"),
    "_agent_tool_owner": ("clio_agent.gact.tool_observer", "_agent_tool_owner"),
    "_append_live_assistant_part": (
        "clio_agent.gact.tool_observer",
        "_append_live_assistant_part",
    ),
    "_append_live_assistant_part_once": (
        "clio_agent.gact.tool_observer",
        "_append_live_assistant_part_once",
    ),
    "_emit_live_tool_route_context": (
        "clio_agent.gact.tool_observer",
        "_emit_live_tool_route_context",
    ),
    "_ensure_live_assistant_message": (
        "clio_agent.gact.tool_observer",
        "_ensure_live_assistant_message",
    ),
    "_install_tool_runtime_hooks": (
        "clio_agent.gact.tool_observer",
        "_install_tool_runtime_hooks",
    ),
    "_make_tool_observer": ("clio_agent.gact.tool_observer", "_make_tool_observer"),
    "_merge_tool_call_rows": ("clio_agent.gact.tool_observer", "_merge_tool_call_rows"),
    "_normalize_tool_call_row": ("clio_agent.gact.tool_observer", "_normalize_tool_call_row"),
    "_tool_call_event_key": ("clio_agent.gact.tool_observer", "_tool_call_event_key"),
    "_tool_call_has_result_evidence": (
        "clio_agent.gact.tool_observer",
        "_tool_call_has_result_evidence",
    ),
    "_tool_call_name_args_key": ("clio_agent.gact.tool_observer", "_tool_call_name_args_key"),
    "_tool_calls_from_handoff_rows": (
        "clio_agent.gact.tool_observer",
        "_tool_calls_from_handoff_rows",
    ),
}


def resolve_lazy_reexport(name: str) -> Any:
    """Resolve one PEP 562 lazy re-export for ``clio_agent.gact.app``."""
    spec = LAZY_APP_REEXPORTS.get(name)
    if spec is None:
        raise AttributeError(name)
    mod_name, attr_name = spec
    mod = importlib.import_module(mod_name)
    return getattr(mod, attr_name)


_BOOT_READ_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "/v1/sessions",
        "/v1/workspaces",
        "/v1/capabilities",
        "/v1/system/sandbox",
    }
)


def _route_tier(path: str, method: str = "GET", query_string: bytes = b"") -> int:
    """Return 0 (eager), 1 (chat-core), or 2 (non-chat deferred) for ``path``."""
    if not path.startswith("/v1/"):
        return 0
    if method == "GET" and path in _BOOT_READ_EXACT_PATHS:
        if path == "/v1/sessions" and (
            b"family_of=" in query_string or b"waiting_on_person=" in query_string
        ):
            return 1
        return 0
    if path.startswith("/v1/workspaces/"):
        from clio_agent.gact.lazy_routes_tier2 import workspace_tier2_group  # noqa: PLC0415

        if workspace_tier2_group(path) is not None:
            return 2
    if any(marker in path for marker in _DEFERRED_SUBPATH_MARKERS):
        return 2
    if path.endswith(_DEFERRED_SUBPATH_ENDINGS):
        return 2
    if path.startswith(_EAGER_PREFIXES):
        return 0
    if path.startswith(_CHAT_CORE_PREFIXES):
        return 1
    return 2


_BOOT_SHIM_NAMES: frozenset[str] = frozenset(
    {
        "_clio_boot_health",
        "_clio_boot_sessions",
        "_clio_boot_workspaces",
        "_clio_boot_capabilities",
    }
)


def register_boot_health_route(app: FastAPI) -> None:
    """Register the sandbox read and the Tier-0 shims replaced when chat-core mounts."""
    from fastapi.responses import JSONResponse  # noqa: PLC0415

    from clio_agent import __version__  # noqa: PLC0415
    from clio_agent.gact.capabilities_snapshot import inputs_for  # noqa: PLC0415
    from clio_agent.gact.protocol.v3 import project_for_request  # noqa: PLC0415
    from clio_agent.gact.protocol.v3.capabilities import capabilities_to_v3  # noqa: PLC0415
    from clio_agent.gact.protocol.v3.workspace import workspace_to_v3  # noqa: PLC0415
    from clio_agent.gact.routes.session_list import register_session_list_route  # noqa: PLC0415
    from clio_agent.gact.runtime.constants import (  # noqa: PLC0415
        CONTRACT_VERSION,
        GACT_BACKEND_VERSION,
    )
    from clio_agent.gact.types import (  # noqa: PLC0415
        AuthInfo,
        BackendInfo,
        Capabilities,
        CapabilityFlags,
        HealthResponse,
        ListWorkspacesResponse,
        TransportFlags,
        Workspace,
    )
    from clio_agent.gact.version_info import build_version_info  # noqa: PLC0415

    # Fence selection precedes serving. Keep this read independent of chat and
    # deferred route mounts; FastAPI runs the sync handler's cold imports off-loop.
    @app.get("/v1/system/sandbox")
    def get_sandbox_row() -> dict[str, Any]:
        """The ``sandbox`` doctor row, wire-projected the same way ``/v1/health`` does, plus
        three desktop-panel conveniences the shared health projection drops (it has no ``sandbox``-
        specific shape): ``setup_in_progress`` (the setup lock, so the button can show a spinner
        instead of racing a concurrent run), ``reason`` (the doctor row's typed reason token,
        lifted out of ``details`` so the panel need not parse ``summary``), and ``codex_source``
        (``bundled``/``path``/``None`` from codex detection)."""
        from clio_agent.gact.routes.sandbox_setup import sandbox_row_wire  # noqa: PLC0415
        from clio_agent.gact.sandbox_setup import current_sandbox_row  # noqa: PLC0415

        return sandbox_row_wire(current_sandbox_row(app))

    @app.get("/v1/health", name="_clio_boot_health", response_model=HealthResponse)
    async def _boot_health() -> JSONResponse:
        from clio_agent.gact import boot_timing  # noqa: PLC0415

        readiness, pending = boot_timing.readiness(app)
        overall: Literal["ready", "degraded", "unavailable"]
        if readiness == "failed":
            overall, status = "unavailable", "error"
        elif readiness == "starting":
            overall, status = "degraded", "starting"
        else:
            overall, status = "ready", "ok"
        health = HealthResponse(
            healthy=overall != "unavailable",
            uptime_s=max(0, int(time.time() - app.state.started_at)),
            overall_status=overall,
            integrations=[],
            tool_hooks_installed=getattr(app.state, "tool_hooks_installed", None),
            readiness=readiness,
            starting=pending,
            failure=boot_timing.startup_failure(app),
        )
        # Keep the boot-only fields for callers that predate the shared health contract.
        payload = {
            **health.model_dump(mode="json", exclude_none=True),
            "tool_hooks_installed": health.tool_hooks_installed,
            "status": status,
            "version": __version__,
            "api_version": GACT_BACKEND_VERSION,
            "contract_version": CONTRACT_VERSION,
        }
        if health.failure is not None:
            payload["startup_failure"] = health.failure
        return JSONResponse(status_code=200 if health.healthy else 503, content=payload)

    register_session_list_route(app, name="_clio_boot_sessions")

    @app.get("/v1/workspaces", name="_clio_boot_workspaces")
    async def _boot_workspaces(request: Request) -> Any:
        rows = app.state.workspaces.list()
        return project_for_request(
            request,
            v3=lambda: JSONResponse(content={"workspaces": [workspace_to_v3(r) for r in rows]}),
            v2=lambda: ListWorkspacesResponse(workspaces=[Workspace(**r.to_wire()) for r in rows]),
        )

    @app.get("/v1/capabilities", name="_clio_boot_capabilities")
    async def _boot_capabilities(request: Request) -> Any:
        bearer_enabled = bool(getattr(app.state, "bearer_token", None))
        snapshot = inputs_for(app).snapshot
        versions = (
            snapshot.versions.model_copy(update={"marketplace": None})
            if snapshot is not None
            else build_version_info(include_marketplace=False)
        )
        response = Capabilities(
            contract_version=CONTRACT_VERSION,
            versions=versions,
            backend=BackendInfo(
                name="clio-agent-gact",
                version=GACT_BACKEND_VERSION,
                vendor="iowarp",
                homepage="https://github.com/iowarp/clio-agent",
            ),
            capabilities=CapabilityFlags(
                sessions=True,
                workspaces=True,
                metrics=True,
                session_branching=True,
                search_messages=True,
                cost_tracking=True,
                files=True,
                diffs=True,
                permissions=True,
                subagents=True,
                session_export=True,
                session_summary=False,
                attachments_upload=False,
                multimodal_image_parts=True,
                mcp=True,
                providers=True,
                commands=True,
                thinking_blocks=True,
                session_tasks=True,
                plan_mode=True,
                edit_modes=True,
                agent_write=False,
                hooks=True,
                scheduled_sessions=True,
                session_sharing=True,
                skills_extraction=False,
                agent_routing=True,
                memory=True,
                x_clio_message_delivery=True,
                x_clio_pending_steers=True,
                x_clio_queued_messages=True,
                x_clio_hdf5_viewer=True,
                x_clio_session_move=True,
            ),
            transports=TransportFlags(events_sse=True, events_websocket=False),
            auth=AuthInfo(
                schemes=["trust_socket", "bearer"] if bearer_enabled else ["trust_socket"],
                current="bearer" if bearer_enabled else "trust_socket",
            ),
        )
        return project_for_request(
            request,
            v3=lambda: JSONResponse(
                content=capabilities_to_v3(
                    app,
                    response.capabilities,
                    replay_retention=app.state.bus.history_capacity,
                    a2ui_capabilities={},
                    versions=versions,
                    input_degradations=[],
                )
            ),
            v2=lambda: response,
        )


def _is_spa_route(route: Any) -> bool:
    """Whether ``route`` is the web UI's catch-all mount, which must stay last."""
    from clio_agent.gact.web_mount import WEB_ROUTE_NAME  # noqa: PLC0415

    return getattr(route, "name", None) == WEB_ROUTE_NAME


class _MountAbortedByShutdown(Exception):
    """Internal control-flow signal when shutdown begins before a deferred mount step."""


class DeferredRoutes:
    """Owns two-tier lazy registration of chat-core (Tier 1) and per-prefix Tier-2 routes."""

    def __init__(self, app: FastAPI, deps: Any, session_store_path: Path) -> None:
        self._app = app
        self._deps = deps
        self._data_dir = session_store_path.parent
        self._lock = threading.Lock()
        self._mounted_groups: set[str] = set()
        self._shutdown_event = threading.Event()
        self._waiters_lock = threading.Lock()
        self._async_shutdown_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._async_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        self._owned_tasks: set[asyncio.Task[None]] = set()
        self._shutdown_mount_errors: list[BaseException] = []
        self.chat_mounted = False
        self.mounted = False

    def is_shutting_down(self) -> bool:
        """Whether shutdown has been signalled for this app or deferred mount owner."""
        return (
            self._shutdown_event.is_set()
            or getattr(getattr(self._app, "state", None), "managed_shutdown_owner", None)
            is not None
        )

    def signal_shutdown(self) -> None:
        """Wake requests waiting on lazy mounts and stop subsequent mount steps (idempotent)."""
        self._shutdown_event.set()
        with self._waiters_lock:
            waiters = list(self._async_shutdown_waiters)
        for loop, event in waiters:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def _loop_lock(self, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
        lock = self._async_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._async_locks[loop] = lock
        return lock

    def _needs_mount_for_path(self, path: str) -> bool:
        if self.mounted:
            return False
        if not self.chat_mounted:
            return True
        from clio_agent.gact.lazy_routes_tier2 import tier2_groups_for_path  # noqa: PLC0415

        groups = tier2_groups_for_path(path)
        if not groups:
            return not self.mounted
        return any(group not in self._mounted_groups for group in groups)

    def has_route(self, scope: Scope) -> bool:
        """Whether a mounted API route (not the SPA fallback) matches ``scope``."""
        from starlette.routing import Match  # noqa: PLC0415

        for route in list(self._app.router.routes):
            if _is_spa_route(route):
                continue
            match, _ = route.matches(scope)
            if match is not Match.NONE:
                return True
        return False

    def needs_deferred_group(self, scope: Scope) -> bool:
        """Whether a deferred path has to mount a group before it can be answered.

        A path no group owns is one of chat core's own (``/v1/settings/...``) or a new
        route nobody placed. Routes mounted later never take precedence over one that
        answers now, so the first kind mounts nothing more.
        """
        from starlette.routing import Match  # noqa: PLC0415

        from clio_agent.gact.lazy_routes_tier2 import tier2_groups_for_path  # noqa: PLC0415

        if tier2_groups_for_path(str(scope.get("path") or "")):
            return True
        return not any(
            route.matches(scope)[0] is Match.FULL
            for route in list(self._app.router.routes)
            if not _is_spa_route(route)
        )

    def _keep_spa_last(self) -> None:
        routes = self._app.router.routes
        tail = [r for r in routes if _is_spa_route(r)]
        if tail:
            head = [r for r in routes if r not in tail]
            routes[:] = head + tail
        self._app.openapi_schema = None

    def mount_chat_core(self) -> None:
        """Mount Tier-1 chat/provider/system routes and replace the boot health shim."""
        if self.chat_mounted:
            return
        if self.is_shutting_down():
            raise _MountAbortedByShutdown()
        with self._lock:
            if self.chat_mounted:
                return
            if self.is_shutting_down():
                raise _MountAbortedByShutdown()
            from clio_agent.gact import server_boot  # noqa: PLC0415

            server_boot.ensure_mcp_sdk_preloaded()
            app = self._app
            deps = self._deps

            from clio_agent.gact.routes.messages import register_messages_routes  # noqa: PLC0415
            from clio_agent.gact.routes.misc import register_misc_routes  # noqa: PLC0415
            from clio_agent.gact.routes.providers import register_providers_routes  # noqa: PLC0415
            from clio_agent.gact.routes.session_defaults import (  # noqa: PLC0415
                register_session_defaults_routes,
            )
            from clio_agent.gact.routes.sessions import register_sessions_routes  # noqa: PLC0415
            from clio_agent.gact.routes.system import register_system_routes  # noqa: PLC0415
            from clio_agent.gact.routes.workspaces import (  # noqa: PLC0415
                register_workspaces_routes,
            )

            # Register the full chat-core routes before dropping the Tier-0 boot
            # shims so concurrent probes never hit a 404 gap.
            register_system_routes(app, deps)
            register_sessions_routes(app, deps)
            register_session_defaults_routes(app)
            register_messages_routes(app, deps)
            register_workspaces_routes(app, deps)
            register_misc_routes(app, deps)
            register_providers_routes(app, deps)
            app.router.routes[:] = [
                r for r in app.router.routes if getattr(r, "name", None) not in _BOOT_SHIM_NAMES
            ]
            self._keep_spa_last()
            self.chat_mounted = True

    def _mount_group_locked(self, group: str) -> None:
        if group in self._mounted_groups:
            return
        if self.is_shutting_down():
            raise _MountAbortedByShutdown()
        from clio_agent.gact import server_boot  # noqa: PLC0415

        server_boot.ensure_mcp_sdk_preloaded()
        from clio_agent.gact.lazy_routes_tier2 import (  # noqa: PLC0415
            ALL_TIER2_GROUPS,
            mount_tier2_group,
        )

        mount_tier2_group(group, self._app, self._deps, self._data_dir)
        # The new routes land after the SPA catch-all; reorder before publishing the group
        # as mounted, or a concurrent request for it is answered by the SPA's API 404.
        self._keep_spa_last()
        self._mounted_groups.add(group)
        if len(self._mounted_groups) >= len(ALL_TIER2_GROUPS):
            self.mounted = True

    def mount_group(self, group: str) -> None:
        """Mount one Tier-2 route group without importing unrelated Tier-2 modules."""
        if group in self._mounted_groups:
            return
        if self.is_shutting_down():
            raise _MountAbortedByShutdown()
        with self._lock:
            if group in self._mounted_groups:
                return
            self._mount_group_locked(group)

    def mount_for_path(self, path: str) -> None:
        """Mount only the Tier-2 route group(s) needed by ``path``."""
        self.mount_chat_core()
        from clio_agent.gact.lazy_routes_tier2 import tier2_groups_for_path  # noqa: PLC0415

        groups = tier2_groups_for_path(path)
        if not groups:
            self.mount_all()
            return
        for group in groups:
            self.mount_group(group)

    def mount_all(self) -> None:
        self.mount_chat_core()
        if self.mounted:
            return
        from clio_agent.gact.lazy_routes_tier2 import ALL_TIER2_GROUPS  # noqa: PLC0415

        # Acquire ``_lock`` per group so an unrelated prefix-scoped request whose
        # group is already mounted is never starved behind all remaining Tier-2
        # groups, and shutdown stops cleanly at the next group boundary.
        for group in ALL_TIER2_GROUPS:
            if self.mounted:
                return
            self.mount_group(group)

    async def _run_owned_mount(self, fn: Callable[[], None]) -> bool:
        """Run ``fn`` off-loop while waking promptly on shutdown without abandoning ownership.

        Returns ``True`` when ``fn`` finished normally and ``False`` when shutdown
        stopped waiting before or during ``fn``. Any real exception raised by ``fn``
        is never masked: if observed before detaching it is re-raised immediately,
        otherwise it is preserved for :meth:`drain_for_shutdown`.
        """
        if self.is_shutting_down():
            return False
        loop = asyncio.get_running_loop()
        shutdown_ev = asyncio.Event()
        waiter = (loop, shutdown_ev)
        with self._waiters_lock:
            self._async_shutdown_waiters.append(waiter)
        if self.is_shutting_down():
            shutdown_ev.set()
        try:
            lock = self._loop_lock(loop)
            if not lock.locked():
                await lock.acquire()
            else:
                acquire_task = asyncio.create_task(lock.acquire())
                stop_task = asyncio.create_task(shutdown_ev.wait())
                try:
                    done, pending = await asyncio.wait(
                        {acquire_task, stop_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for pending_task in pending:
                        pending_task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    acquired = acquire_task in done and not acquire_task.cancelled()
                    if not acquired and acquire_task.done() and not acquire_task.cancelled():
                        acquired = True
                    if not acquired:
                        return False
                    if self.is_shutting_down():
                        lock.release()
                        return False
                except BaseException:
                    for task in (acquire_task, stop_task):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(acquire_task, stop_task, return_exceptions=True)
                    if acquire_task.done() and not acquire_task.cancelled():
                        lock.release()
                    raise

            # Lock is held here. Either release it synchronously if shutting down
            # or transfer ownership to ``worker_task`` whose ``finally`` always releases it.
            if self.is_shutting_down():
                lock.release()
                return False

            async def _execute() -> None:
                try:
                    if self.is_shutting_down():
                        raise _MountAbortedByShutdown()
                    await asyncio.to_thread(fn)
                finally:
                    lock.release()

            caller_detached = False
            worker_task = asyncio.create_task(_execute(), name="clio-lazy-route-mount")
            self._owned_tasks.add(worker_task)

            def _on_worker_done(done_task: asyncio.Task[None]) -> None:
                self._owned_tasks.discard(done_task)
                if not caller_detached or done_task.cancelled():
                    return
                exc = done_task.exception()
                if exc is not None and not isinstance(exc, _MountAbortedByShutdown):
                    self._shutdown_mount_errors.append(exc)

            worker_task.add_done_callback(_on_worker_done)

            stop_wait = asyncio.create_task(shutdown_ev.wait())
            try:
                await asyncio.wait(
                    {worker_task, stop_wait},
                    return_when=asyncio.FIRST_COMPLETED,
                )
            except BaseException:
                # Caller was cancelled (e.g. client disconnect); keep worker_task
                # owned so lock release and error reporting remain intact.
                caller_detached = True
                if not stop_wait.done():
                    stop_wait.cancel()
                await asyncio.gather(stop_wait, return_exceptions=True)
                if worker_task.done() and not worker_task.cancelled():
                    exc = worker_task.exception()
                    if exc is not None and not isinstance(exc, _MountAbortedByShutdown):
                        self._shutdown_mount_errors.append(exc)
                raise
            finally:
                if not stop_wait.done():
                    stop_wait.cancel()
                await asyncio.gather(stop_wait, return_exceptions=True)

            # Check worker completion BEFORE checking shutdown so a real registration
            # error that finished on the same tick is never masked as a 503.
            if worker_task.done():
                try:
                    worker_task.result()
                except _MountAbortedByShutdown:
                    return False
                return True

            caller_detached = True
            return False
        finally:
            with self._waiters_lock:
                try:
                    self._async_shutdown_waiters.remove(waiter)
                except ValueError:
                    pass

    async def mount_chat_core_async(self) -> bool:
        """Mount Tier-1 chat-core routes asynchronously; ``False`` if interrupted by shutdown."""
        if self.chat_mounted:
            return True
        return await self._run_owned_mount(self.mount_chat_core)

    async def mount_for_path_async(self, path: str) -> bool:
        """Mount only the Tier-2 group(s) needed by ``path``; ``False`` on shutdown."""
        if not self._needs_mount_for_path(path):
            return True
        return await self._run_owned_mount(lambda: self.mount_for_path(path))

    async def mount_all_async(self) -> bool:
        """Mount all remaining Tier-2 groups; ``False`` if interrupted by shutdown."""
        if self.mounted:
            return True
        return await self._run_owned_mount(self.mount_all)

    async def drain_for_shutdown(self) -> tuple[BaseException, ...]:
        """Stop further lazy mounts and join every owned in-flight mount worker.

        Returns any real registration failures raised by joined or previously
        detached mount workers so lifespan teardown never masks them.
        """
        self.signal_shutdown()
        errors: list[BaseException] = []
        while self._owned_tasks:
            batch = list(self._owned_tasks)
            results = await asyncio.gather(*batch, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and not isinstance(
                    result, (asyncio.CancelledError, _MountAbortedByShutdown)
                ):
                    if result not in self._shutdown_mount_errors:
                        errors.append(result)
        if self._shutdown_mount_errors:
            errors.extend(self._shutdown_mount_errors)
            self._shutdown_mount_errors.clear()
        return tuple(errors)


class LazyRoutesMiddleware:
    """Mount deferred routes on demand before forwarding a request to one."""

    def __init__(self, app: ASGIApp, deferred: DeferredRoutes) -> None:
        self.app = app
        self._deferred = deferred

    async def _send_shutdown_refusal(
        self, scope: Scope, receive: Receive, send: Send, path: str
    ) -> bool:
        from clio_agent.gact.error_middleware import (  # noqa: PLC0415
            _ALLOWED_DURING_SHUTDOWN,
            _shutdown_refusal,
        )

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1001})
            return True
        if not path.startswith("/v1/") or path in _ALLOWED_DURING_SHUTDOWN:
            return False
        app_state = getattr(self._deferred._app, "state", None)
        if (
            getattr(app_state, "_error_envelope_installed", False)
            and getattr(app_state, "managed_shutdown_owner", None) is not None
        ):
            # Delegate through CORSMiddleware -> EnvelopeErrorMiddleware so the
            # existing 503 server_shutting_down envelope keeps CORS headers.
            await self.app(scope, receive, send)
            return True
        await _shutdown_refusal()(scope, receive, send)
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in {"http", "websocket"}:
            path = str(scope.get("path") or "")
            if scope["type"] == "http" and scope.get("method") == "OPTIONS" and "/service/" in path:
                from clio_agent.gact.mcp_app_service_proxy import (  # noqa: PLC0415
                    ServicePreflightMiddleware,
                )

                await ServicePreflightMiddleware(self.app)(scope, receive, send)
                return
            if not self._deferred.mounted:
                method = str(scope.get("method") or "GET")
                query_string = bytes(scope.get("query_string") or b"")
                tier = _route_tier(path, method, query_string)
                if tier:
                    if self._deferred.is_shutting_down():
                        if await self._send_shutdown_refusal(scope, receive, send, path):
                            return
                    else:
                        completed = True
                        if not self._deferred.chat_mounted:
                            completed = await self._deferred.mount_chat_core_async()
                        if completed and tier == 2 and self._deferred.needs_deferred_group(scope):
                            completed = await self._deferred.mount_for_path_async(path)
                        # The prefix maps only narrow what mounts first; a path they place in the
                        # wrong group must still reach its route instead of answering 404.
                        if (
                            completed
                            and not self._deferred.mounted
                            and not self._deferred.has_route(scope)
                        ):
                            completed = await self._deferred.mount_all_async()
                        if not completed or self._deferred.is_shutting_down():
                            if await self._send_shutdown_refusal(scope, receive, send, path):
                                return
            if scope.get("method") not in {"GET", "HEAD", "OPTIONS"} and path.startswith(
                "/v1/providers"
            ):
                if self._deferred.is_shutting_down():
                    if await self._send_shutdown_refusal(scope, receive, send, path):
                        return
                self._invalidate_providers()
                try:
                    await self.app(scope, receive, send)
                finally:
                    self._invalidate_providers()
                return
        await self.app(scope, receive, send)

    def _invalidate_providers(self) -> None:
        owner = (getattr(self._deferred._app.state, "shared_results", None) or {}).get("providers")
        if owner is not None:
            owner.invalidate()


def install_lazy_routes(app: FastAPI, deps: Any, session_store_path: Path) -> DeferredRoutes:
    """Attach deferred non-chat route registration + on-demand middleware."""
    deferred = DeferredRoutes(app, deps, session_store_path)
    app.state.deferred_routes = deferred
    app.state._provider_write_invalidation_installed = True
    app.add_middleware(LazyRoutesMiddleware, deferred=deferred)
    return deferred


def ensure_chat_core_mounted(app: Any) -> None:
    """Synchronously mount Tier-1 chat-core routes (no Tier-2 non-chat imports)."""
    deferred = getattr(getattr(app, "state", None), "deferred_routes", None)
    if isinstance(deferred, DeferredRoutes) and not deferred.chat_mounted:
        try:
            deferred.mount_chat_core()
        except _MountAbortedByShutdown:
            return


def ensure_group_mounted(app: Any, group: str) -> None:
    """Synchronously mount a single Tier-2 route group without loading other groups."""
    deferred = getattr(getattr(app, "state", None), "deferred_routes", None)
    if isinstance(deferred, DeferredRoutes):
        try:
            deferred.mount_group(group)
        except _MountAbortedByShutdown:
            return
