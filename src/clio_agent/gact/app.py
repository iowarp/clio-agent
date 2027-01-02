"""GACT v0.2 FastAPI application for CLIO.

Exposes the GACT contract documented in ``gact-tui/contract/SPEC.md``.

Run via::

    clio-agent-gact --host 127.0.0.1 --port 17800

Or::

    uvicorn clio_agent.gact.app:app --host 127.0.0.1 --port 17800

This is CLIO's single HTTP front door. The legacy ``clio_agent.ui.api``
REST server has been removed; the ``clio-agent-api`` console script is now
a deprecation shim that points here. The CLI (``clio-agent``) is a client
of this same GACT surface.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import time

from clio_agent import paths

# Process diagnostics (SIGUSR1 wedge/heap dump) extracted to gact/diagnostics.py
# (#714 decomposition). Imported + re-exported here; ``_install_sigusr1_diagnostic``
# is invoked at app import below so the handler is wired exactly as before, while
# the single source of truth (and the side-effect-free module) lives in
# diagnostics.py. ``_memprof_dump`` / ``_MEMPROF_STATE`` are re-exported so existing
# ``from clio_agent.gact.app import <name>`` callers keep resolving.
from clio_agent.gact.diagnostics import (  # noqa: E402,F401
    _MEMPROF_STATE,
    _install_sigusr1_diagnostic,
    _memprof_dump,
)

_install_sigusr1_diagnostic()

# Materialize shared dependencies before any startup/provider worker imports DSPy.
# Its lazy module loader publishes a replacement in sys.modules and executes it
# under a private lock, outside Python's standard import lock. Other importers can
# observe that partially initialized module. The numpy/pyarrow race corrupted
# native types (#1551); cold live qualification also saw a missing openai.Omit.
# Preloading the SDK here keeps LiteLLM from seeing its partial namespace. This
# must happen at module import: build_app can race a prior app's startup worker.
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any, AsyncIterator, Optional, Sequence

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from clio_agent import conf
from clio_agent.gact import boot_timing, lazy_routes, server_boot
from clio_agent.gact.auth import configure_bearer_auth
from clio_agent.gact.cors import describe_cors_policy as _describe_cors_policy
from clio_agent.gact.cors import gact_cors_policy as _gact_cors_policy
from clio_agent.gact.error_middleware import install_error_envelope, install_typed_error_handlers
from clio_agent.gact.protocol.json_charset import install_json_charset
from clio_agent.gact.protocol.negotiation import install_protocol_negotiation
from clio_agent.gact.runtime.rework_state import (
    initialize_session_defaults,
    install_lazy_state,
)
from clio_agent.gact.semantic_events import (
    SemanticEventSink,
    build_trace_backend,
)
from clio_agent.prompts import PromptRegistry, PromptSource
from clio_agent.runtime import asyncio_wait_release, own_downloads, preparation_workers, trace
from clio_agent.tools import request_locale

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# Runtime base re-export shim (#714 decomposition, step 1)                       #
#                                                                               #
# The shared runtime foundation (the ARC singleton + accessors, the semantic-   #
# event funnel, the internal exceptions, the id/timestamp + SSE helpers, and    #
# the ``_ctx`` boundary shims/caches) was carved out into                       #
# ``clio_agent.gact.runtime.globals`` -- the single source every other          #
# extracted module imports FROM (so nothing imports this 24k-line module; the   #
# graph stays acyclic). They are re-exported here so                            #
# ``from clio_agent.gact.app import <name>`` (and ``test_import_seams``) keep    #
# working unchanged. ``runtime.globals`` is the OWNER of ``_PROCESS_ARC`` -- it  #
# is re-exported as a name here, but all LIVE reads/writes happen inside         #
# ``runtime.globals`` (test patch/reset sites target it there).                 #
# --------------------------------------------------------------------------- #
from clio_agent.gact.runtime.globals import (  # noqa: E402, F401
    _PROCESS_ARC,
    ARC_OP_EVENT_TYPE,
    _active_semantic_trace_id,
    _active_semantic_turn_id,
    _build_semantic_event,
    _cancelled_error_info,
    _coerce_error_info,
    _ContextFileAccessError,
    _emit_arc_op,
    _emit_expert_lifecycle_event,
    _emit_react_step_event,
    _emit_semantic_event,
    _format_sse,
    _gact_app_context,
    _iso_from_epoch,
    _llm_provider_payload,
    _new_attempt_id,
    _new_context_frame_id,
    _new_message_id,
    _new_part_id,
    _new_question_id,
    _resolve_tool_session,
    _semantic_trace_id,
    _session_agent_id,
    _set_app_arc,
    _tool_session_context,
    _TurnCancelled,
    _TurnTimedOut,
    _UnsupportedSessionAgent,
    _wire_arc_op_logger,
)


def _web_dir() -> str:
    """Directory of the built web-UI bundle (``paths.web_dir`` / ``CLIO_WEB_DIR``).

    Empty string (the default) means web mode is disabled and the server stays
    headless/TUI-only. Resolved file → env → default like every other knob.
    """

    return conf.resolve("paths.web_dir", env="CLIO_WEB_DIR", default="", cast=conf.as_str).strip()


# ``_agent_not_available_error`` now lives in gact/agent_initialization.py
# (#775/#774 file-size ratchet) -- it reads the exact deferred-construction
# state (``agent_construction_task`` / ``agent_init_error`` / ``want_agent``)
# that module already owns. Called at its one call site below as
# ``agent_initialization.agent_not_available_error``; not re-exported here
# because it is not in test_import_seams.SEAM_SYMBOLS (no other caller).

# --------------------------------------------------------------------------- #
# Agent resolution + prompt composition re-export shims (#714 step 5/A).         #
#                                                                               #
# The stateless agent RESOLUTION queries (pinned plugin resolutions) and prompt #
# COMPOSITION / dynamic-context renderers were carved out into                   #
# ``clio_agent.gact.agents.resolution`` and ``clio_agent.gact.agents.composition``#
# (each takes ``app`` explicitly; both import only the shared runtime base +     #
# gact leaves, never this module). They are re-exported here so                  #
# ``from clio_agent.gact.app import <name>`` keeps working unchanged. The owner  #
# modules are the single source of truth; tests that patch these must target the #
# owner (``...agents.resolution`` / ``...agents.composition``), not this shim.   #
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# Extracted-module re-export shims (#714 decomposition)                         #
#                                                                               #
# The cohesive helper clusters below were carved OUT of this module into        #
# sibling modules (the single source of truth for each). They are re-imported   #
# here so existing ``from clio_agent.gact.app import <name>`` callers (tests,   #
# gact/turn.py, routes/deps.py, agents/builders.py) + the ``test_import_seams`` #
# guardrail keep resolving them through this stable shim. None of these sibling #
# modules import this 24k-line module, so the graph stays acyclic. The imports  #
# are isort-sorted; each per-module comment annotates the run it heads.         #
# (behavior-preserving extraction)                                              #
# --------------------------------------------------------------------------- #
# gact/_params.py -- user-agent generation-parameter parsing.
from clio_agent.gact import (  # noqa: E402
    desktop_boot,  # noqa: E402
    desktop_lifecycle,
    provenance_wiring,
)
from clio_agent.gact.routes.deps import GactDeps  # noqa: E402
from clio_agent.gact.routes.lifecycle import register_lifecycle_routes  # noqa: E402
from clio_agent.gact.routes.sign_in import register_sign_in_routes  # noqa: E402

# Capability + metrics catalogs (the stream-fallback reason catalog, the
# capability-gap rows, and the latency-stat percentile helper) moved to
# gact/runtime/capabilities.py (#714 decomposition) so the read-only system
# routes (routes/system.py) and the message-turn streaming path here share one
# source. The turn path reads ``_STREAM_FALLBACK_REASON_DEFINITIONS`` via
# ``_stream_fallback_payload`` below; re-exported so existing
# ``from clio_agent.gact.app import <name>`` callers stay green.
from clio_agent.gact.runtime.capabilities import (  # noqa: E402,F401
    _CAPABILITY_GAP_DEFINITIONS,
    _STREAM_FALLBACK_REASON_DEFINITIONS,
    _capability_gap_metadata,
    _latency_stat,
    _stream_fallback_reason_capabilities,
)

# Server-wide wire + limit constants (contract/backend version, inline-context
# byte cap) moved to gact/runtime/constants.py (#714 decomposition) so the route
# modules read them without importing back into app.py. Re-exported so existing
# ``from clio_agent.gact.app import <name>`` callers stay green.
from clio_agent.gact.runtime.constants import (  # noqa: E402,F401
    _CTX_MAX_BYTES,
    CONTRACT_VERSION,
    GACT_BACKEND_VERSION,
)

# Token / context-window leaf machinery moved to gact/runtime/context_tokens.py
# (#714 decomposition step 2). Re-exported here so existing
# ``from clio_agent.gact.app import <name>`` callers + the import-seam guardrail
# stay green; the expert forward (step 4) imports these from the new module.
from clio_agent.gact.runtime.context_tokens import (  # noqa: E402,F401
    _CONTEXT_CATEGORY,
    _arc_obs_value,
    _autocompact_threshold,
    _bucket_context_categories,
    _estimate_text_tokens,
    _last_prompt_tokens,
    _resolve_expert_context_window,
)

# Permission-policy data machinery (validation, load/flush, resolution-derived
# policy + the constants) moved to gact/runtime/permission_policies.py (#714
# decomposition step 7) so the permissions route module + this startup path share
# one implementation. Re-exported here so existing
# ``from clio_agent.gact.app import <name>`` callers stay green; the in-app gate
# enforcement (_policy_action_for_tool / _guard_direct_destructive_action) and
# build_app startup import these from the new module.
from clio_agent.gact.runtime.permission_policies import (  # noqa: E402,F401
    _PERMISSION_POLICY_ACTIONS,
    _PERMISSION_POLICY_SCOPES,
    _append_permission_policy_from_resolution,
    _flush_permission_policies,
    _load_permission_policies,
    _permission_path_from_args,
    _validate_permission_policies,
)

# Transcript-memory search primitives (query normalization, excerpting, the
# scope-controlled ranked search) + the shared message-excerpt projection moved
# to gact/runtime/session_recall_search.py (#714 decomposition) so the agent-run path
# and the recall routes (routes/session_recall.py) share one implementation. Re-exported
# here so existing ``from clio_agent.gact.app import <name>`` callers stay green.
from clio_agent.gact.runtime.session_recall_search import (  # noqa: E402,F401
    _message_text_excerpt,
    _recall_search_excerpt,
    _recall_search_response,
    _recall_search_terms,
)
from clio_agent.gact.runtime.type_parsing import (  # noqa: E402,F401
    _SCALAR_FIELD_TYPES,
    _is_optional_annotation,
    _parse_field_annotation,
    _sanitize_model_name,
)

# Session message-ledger + context-file helpers now live in
# clio_agent.gact.session_store (#714 decomposition). Re-exported here so
# `from clio_agent.gact.app import ...` and test_import_seams stay green.
from clio_agent.gact.session_store import (  # noqa: E402,F401
    _append_session_message,
    _delete_session_context_files,
    _delete_session_messages,
    _extend_session_messages,
    _flush_context_files,
    _load_context_files,
    _release_session_arc,
    _replace_session_messages,
)

# --------------------------------------------------------------------------- #
# Turn-orchestration engine extracted to gact/turn.py (#714 decomposition).      #
#                                                                               #
# ``_run_turn_in_background`` (the off-thread turn loop) and                     #
# ``_start_background_user_turn`` (the staging                                   #
# entrypoint) were carved out verbatim into ``clio_agent.gact.turn`` so the      #
# route factories + the scheduler tick can share the entrypoint without          #
# importing back into this module. They are re-exported here so existing         #
# ``from clio_agent.gact.app import <name>`` callers + the import-seam guardrail  #
# stay green; ``_start_background_user_turn`` is the explicit-``app`` engine the  #
# thin ``build_app`` closure wrapper (and ``GactDeps``) delegate to.             #
# --------------------------------------------------------------------------- #
from clio_agent.gact.turn_runner import (  # noqa: E402
    install_turn_runner,
)

# gact/workflow_state/merge.py -- pure workflow_state merge/normalize helpers.
from clio_agent.gact.workflow_state.merge import (  # noqa: E402,F401
    _UNICODE_PATH_HYPHENS,
    _merge_non_empty_mapping,
    _merge_workflow_state_mapping,
    _normalize_pathlike_text,
    _normalize_workflow_state_scalar,
    _value_has_semantic_content,
)


# Alias kept so the thin ``build_app`` closure wrapper (which shadows the
# ``_start_background_user_turn`` name locally) can still reach the explicit-``app``
# engine; the unaliased name above is the module-level re-export the import-seam
# guardrail + ``from clio_agent.gact.app import _start_background_user_turn`` use.
def _turn_start_background_user_turn(*args: Any, **kwargs: Any) -> Any:
    """Lazy wrapper so ``clio_agent.gact.turn`` is not imported at server boot."""
    from clio_agent.gact.turn import _start_background_user_turn as _impl  # noqa: PLC0415

    return _impl(*args, **kwargs)


# gact/usage.py -- usage/cost metering: per-LM history-diff + UsageTracker
# rollups, reasoning-record extraction, and the best-effort price table.
# Tool permission gating + cancellation moved to gact/permission_gate.py
# (#714 decomposition): destructive-tool classification, the bounded
# shell-diagnostic fast-allow analysis, permission-policy enforcement +
# resolved-permission audit rows, the direct-destructive-action guard, the
# interactive permission gate, and the cancellation checker. Re-exported here
# so existing ``from clio_agent.gact.app import <name>`` callers + test seams
# stay green; build_app's app.state.make_permission_gate seam and GactDeps
# (_guard_direct_destructive_action) import these from the new module.
# --- re-export shim (#714): skills/commands/catalog loading moved to catalog.py ---
from typing import Protocol

from clio_agent.gact import agent_initialization
from clio_agent.gact.catalog import (  # noqa: E402, F401
    _tool_owner_for_catalog,
    _tool_tags_for_catalog,
    _tool_visible_to_for_catalog,
)
from clio_agent.gact.direct_action_guard import (  # noqa: E402,F401
    _direct_permission_denied,
    _guard_direct_destructive_action,
)
from clio_agent.gact.events import EventBus
from clio_agent.gact.permission_gate import (  # noqa: E402,F401
    _make_cancellation_checker,
    _make_permission_gate,
    _policy_action_for_tool,
    _record_resolved_permission,
)
from clio_agent.gact.session_processes import close_all_processes
from clio_agent.gact.sessions import SessionStore, _default_store_path

# Prediction rendering + the stream-fallback ledger (gact/streaming.py, #714),
# re-exported for ``from clio_agent.gact.app import <name>`` callers.
from clio_agent.gact.streaming import (  # noqa: E402,F401
    _extract_tools_called,
    _pop_stream_fallback,
    _pop_stream_fallback_notes,
    _record_stream_fallback,
    _stream_fallback_payload,
    _stream_fallback_reasons,
)

# gact/tool_observer.py -- lazily re-exported via lazy_routes.LAZY_APP_REEXPORTS so
# ``import clio_agent.gact.app`` never pulls in tool_observer / artifacts.ingest_edges
# before uvicorn binds.


def _lazy_make_tool_observer(app: FastAPI) -> Any:
    from clio_agent.gact.tool_observer import _make_tool_observer  # noqa: PLC0415

    return _make_tool_observer(app)


def _lazy_install_tool_runtime_hooks(app: FastAPI) -> None:
    from clio_agent.gact.tool_observer import _install_tool_runtime_hooks  # noqa: PLC0415

    _install_tool_runtime_hooks(app)


from clio_agent.gact.tool_input_stream import LiveToolInputs
from clio_agent.gact.transcript import TurnTranscriptRegistry
from clio_agent.gact.transcript_file import boot_transcript_store
from clio_agent.gact.types import (
    AgentDef,
)
from clio_agent.gact.usage import (  # noqa: E402,F401
    _entry_prompt_text,
    _entry_reasoning_text,
    _entry_response_text,
    _estimate_cost_usd,
    _reasoning_records_from_turn_calls,
    _turn_call_count,
    _usage_from_turn_calls,
)
from clio_agent.gact.workspaces import WorkspaceStore
from clio_agent.gact.workspaces import _default_store_path as _ws_default_store_path


class AgentLike(Protocol):
    """Structural interface for anything the GACT POST-message path
    can drive. Lets tests inject a fake without pulling DSPy + a real
    LM; production wires the actual ``ClioAgent``.

    ``forward`` MUST return something with ``.answer`` (str) and
    ``.selected_expert`` (str). The real ``dspy.Prediction`` already
    matches this shape; FakeClioAgent in the tests does too.
    """

    def forward(self, question: str, session_id: str) -> Any:  # pragma: no cover
        ...


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup/shutdown hook.

    Spins the scheduler tick task (#21) at boot if a ScheduleStore
    is wired; cancels it cleanly on shutdown.

    Also kicks off deferred ClioAgent construction when the runner
    set ``app.state.want_agent`` (see ``main()``). The agent's heavy
    init (DSPy + ARC + experts) used to block uvicorn's startup, which
    pushed first /v1/capabilities response past gact-tui's 3-second
    deploy probe. Now we bind the port immediately, finish boot in a
    background task, and POST /messages keeps 503-ing until
    ``app.state.agent`` is stamped.
    """

    from clio_agent.hooks import _command_fence as hook_fence  # noqa: PLC0415

    desktop_lifecycle.reset_for_boot()
    own_downloads.allow()
    app.state.started_at = time.time()
    boot_timing.mark(app, "lifespan_started")
    app.state.mcp_app_loop = asyncio.get_running_loop()
    # #948 S1 (#662): anchor turn tasks to THIS app-lifetime loop, not whatever
    # transient request/portal loop submits them.
    app.state.turn_runner.bind_loop(app.state.mcp_app_loop)
    # #1334: THIS is the loop an ARC store write must never block. A write on any
    # other running loop (a provider's private ``asyncio.run`` on a worker) is
    # audited and allowed rather than refused-and-dropped.
    from clio_agent.arc import loop_guard  # noqa: PLC0415

    loop_guard.register_server_loop(app.state.mcp_app_loop)
    # #900: bind CLIO's child tree (MCP stdio + pooled SDK CLI) to this server so a HARD
    # kill reaps it (Windows Job Object / POSIX pdeathsig). Typed result → doctor probe.
    from clio_agent.runtime.process_tree import install_child_reaper  # noqa: PLC0415

    app.state.child_reaper = install_child_reaper()

    sdk_preload = server_boot.start_mcp_sdk_preload(app)

    # #975: resolve the OS write-confinement backend (floor-first `none` + typed reason;
    # owner module runtime/sandbox.py). The boot `sandbox.state` event fires once ARC is
    # live (in _construct_agent_async).
    # Reap proven CLIO orphans off-loop; cache pruning is install/doctor --gc work (B4).
    # Windows overlaps the independent native census and fence detection; the fence
    # is still selected before agent startup; the protected-execution barrier before
    # Core attachment remains in server_boot.process_arc_off_loop.
    # The direct Codex provider owns one durable credential file,
    # not a spawned CLI's scratch home, so there is nothing here for it to reap.
    # Start clio-core attach and boot health off-loop BEFORE prepare_protection so
    # clio-run.exe startup overlaps with sandbox/egress/plugin checks.
    server_boot.start(app)
    await server_boot.prepare_protection(app, windows=sys.platform == "win32")
    server_boot.wire_egress_policy(app)  # before any agent path can spawn a fenced child
    plugin_sync_task = server_boot.start_plugin_sync(
        app
    )  # the shipped default marketplace, off the loop
    server_boot.start_default_agent_runtimes(app)

    task: Optional[asyncio.Task] = None
    if getattr(app.state, "schedules", None) is not None:
        from clio_agent.gact.scheduler_runtime import _scheduler_tick  # noqa: PLC0415

        task = asyncio.create_task(_scheduler_tick(app))
        app.state.scheduler_task = task

    from clio_agent.gact import capabilities_snapshot  # noqa: PLC0415

    # Collect the capabilities snapshot now, so the first probe already finds it.
    capabilities_snapshot.start(app)

    try:
        from clio_agent.vault import get_vault, migrate_to_vault  # noqa: PLC0415

        migrate_to_vault(get_vault())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Token vault startup migration skipped: %s", exc)

    vault_keeper = None
    if not os.environ.get("CLIO_VAULT_DIR", "").strip():
        try:
            from clio_agent.gact.relay_carrier import get_relay_carrier  # noqa: PLC0415
            from clio_agent.gact.vault_settings import sync_vault_settings  # noqa: PLC0415
            from clio_agent.vault import Keeper, get_vault  # noqa: PLC0415

            vault = get_vault()
            settings = sync_vault_settings(vault)
            carrier = get_relay_carrier(app)
            vault.set_carrier(carrier)
            vault_keeper = Keeper(
                vault,
                carrier=carrier,
                interval_s=settings.keeper_interval_s,
            )
            await vault_keeper.start()
            app.state.vault_keeper = vault_keeper
        except Exception as exc:  # noqa: BLE001
            logger.warning("Vault keeper startup skipped: %s", exc)

    try:
        from clio_agent.telemetry.exporter import get_telemetry_service  # noqa: PLC0415

        get_telemetry_service().record_secret_store_health()
    except Exception:  # noqa: BLE001
        pass

    readiness: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    app.state.task_runtime_start = readiness
    # Optional background preparation (provider restores, bundled archives, openai/numpy/
    # pyarrow preload) starts right after task_runtime_ready.
    post_ready_task = server_boot.start_after_ready(app, readiness)
    app.state.post_ready_task = post_ready_task
    agent_task: Optional[asyncio.Task] = None
    if getattr(app.state, "want_agent", False) and app.state.agent is None:
        agent_task = asyncio.create_task(_construct_agent_async(app))
        app.state.agent_construction_task = agent_task

    provider_catalog_task = server_boot.start_provider_catalog(app)

    runtime_stop = asyncio.Event()

    runtime_task = server_boot.start_task_runtime(app, readiness, runtime_stop, sdk_preload)
    app.state.task_runtime_lifetime = runtime_task
    try:
        if not getattr(app.state, "server_boot", False):
            await asyncio.shield(readiness)
        boot_timing.mark(app, "serving")
        # A hook fired outside a turn (SessionStart) finds its workspace through the server
        # that is running, and through none once it has stopped.
        hook_fence.serve(app)
        yield
    finally:
        hook_fence.serve(None)
        if vault_keeper is not None:
            try:
                await vault_keeper.stop()
            except Exception:  # noqa: BLE001
                logger.debug("Vault keeper shutdown failed", exc_info=True)
            app.state.vault_keeper = None

        # Agent construction runs on an executor thread. Cancelling its asyncio task
        # does not stop that thread, and Python waits for executor workers at process
        # exit. Wake provider discovery before cancelling the task so a missing LM
        # Studio instance cannot add its entire retry window to Desktop Quit.
        desktop_lifecycle.wake_for_shutdown()
        # Stop any lazy route mount at its next group boundary and join every
        # owned mount worker before closing request owners so route registration
        # cannot race host_semantics/mcp_apps teardown or outlive lifespan unowned.
        deferred_routes = getattr(app.state, "deferred_routes", None)
        lazy_mount_errors: list[BaseException] = []
        if deferred_routes is not None:
            lazy_mount_errors.extend(await deferred_routes.drain_for_shutdown())

        # #1334: no request is served on this loop any more, so the teardown flushes below
        # (the turn drain, the trace close) must LAND rather than be refused and dropped.
        loop_guard.begin_server_loop_drain(app.state.mcp_app_loop)
        capabilities_stop_task = await server_boot.close_request_owners(app)
        # #948 S1 (#662): quiesce the internal turn-PRODUCERS (the scheduler tick, the
        # agent-construction and lm-config tasks) BEFORE draining turns, so nothing can
        # spawn a fresh turn into the drain window. The scheduler (the live post-yield
        # producer) could otherwise fire mid-drain and leave a zombie turn the drain
        # never saw (drain() re-snapshots too); the catalog re-probe loop stops here.
        lm_config_task = getattr(app.state, "lm_config_task", None)
        reprobe_task = getattr(app.state, "provider_catalog_reprobe_task", None)
        runtimes_task = getattr(app.state, "default_agent_runtimes_task", None)
        bundled_archives_task = getattr(app.state, "bundled_archives_task", None)
        plugin_prebuild_task = getattr(app.state, "plugin_prebuild_deferred_task", None)
        openapi_warm_task = getattr(app.state, "openapi_warm_task", None)
        await server_boot.stop_producers(
            task,
            post_ready_task,
            plugin_sync_task,
            plugin_prebuild_task,
            agent_task,
            lm_config_task,
            provider_catalog_task,
            reprobe_task,
            runtimes_task,
            bundled_archives_task,
            openapi_warm_task,
        )
        # Installs of the server's own are independent of task custody. Stop both after
        # their producers, and join both before flushing writers and releasing Core. The
        # downloads for agents' plugins are not waited for: they carry on by themselves.
        runtime_stop.set()
        preparation_workers.server_stopping()
        try:
            await asyncio.to_thread(own_downloads.end_all)
        finally:
            task_cleanup_errors = list(await asyncio.shield(runtime_task))
        from clio_agent.gact import highway_writer  # noqa: PLC0415
        from clio_agent.lm.session_clients import close_session_model_clients  # noqa: PLC0415
        from clio_agent.runtime.process_tree import shutdown_child_processes  # noqa: PLC0415

        _agent = getattr(app.state, "agent", None) or getattr(app.state, "tool_host", None)

        async def _close_capabilities() -> None:
            if capabilities_stop_task is not None:
                try:
                    await capabilities_stop_task
                except asyncio.CancelledError:
                    # Normal cancellation of a stopped background task is not a failure.
                    return
                except BaseException:
                    logger.exception("Capabilities refresher stop failed")
                    raise

        async def _retire_external_subprocesses() -> None:
            external = getattr(app.state, "external_tasks", None)
            if external is not None:
                try:
                    await external.wait_subprocess_retirement()
                except asyncio.CancelledError:
                    raise
                except BaseException:
                    logger.exception("Task runtime resource close failed method=subprocess_retire")
                    raise

        async def _close_mcp_apps_then_agent_children() -> None:
            # MCP Apps may own browser attachments or other remote resources. Close
            # every retained record while the exact originating MCP transports are
            # still alive, then close the agent's MCP stdio executors and SDK pools.
            if getattr(app.state, "mcp_apps", None) is not None:
                from clio_agent.gact.mcp_apps import cleanup_all_mcp_apps  # noqa: PLC0415

                try:
                    await cleanup_all_mcp_apps(app)
                except RuntimeError:
                    logger.exception(
                        "one or more MCP Apps failed explicit host cleanup; "
                        "child transport shutdown will run the server cleanup backstop"
                    )
            await asyncio.to_thread(shutdown_child_processes, _agent)

        async def _close_lm_studio() -> None:
            try:
                from clio_agent.gact.providers.lmstudio import (  # noqa: PLC0415
                    _release_owned_lm_studio_instance,
                )

                loop = asyncio.get_running_loop()
                await loop.run_in_executor(
                    None,
                    lambda: _release_owned_lm_studio_instance(app, raise_on_error=False),
                )
            except Exception:  # noqa: BLE001,S110 - best-effort LM-Studio instance release on shutdown
                pass

        async def _close_traces_telemetry_and_provenance() -> None:
            from clio_agent.hooks import engine as hook_engine  # noqa: PLC0415

            await asyncio.to_thread(hook_engine.close)  # bounded; hooks that only look at events
            # Drain + stop the off-loop semantic-trace writer so no events are lost on shutdown.
            _trace_backend = getattr(app.state, "semantic_trace_backend", None)
            _trace_close = getattr(_trace_backend, "close", None)
            if callable(_trace_close):
                try:
                    await asyncio.to_thread(_trace_close)
                except Exception:  # pragma: no cover - defensive shutdown cleanup  # noqa: BLE001,S110 - defensive shutdown cleanup
                    pass
            from clio_agent.telemetry.exporter import stop_telemetry  # noqa: PLC0415

            await asyncio.to_thread(stop_telemetry)  # a run just before the end is exported too
            await asyncio.to_thread(provenance_wiring.close_artifact_backend, app)

        cleanup_errors: list[BaseException] = [
            *lazy_mount_errors,
            *(err for err in task_cleanup_errors if not isinstance(err, asyncio.CancelledError)),
        ]
        outer_cancellation: asyncio.CancelledError | None = None
        owns_runtime = False
        phase_a_completed = False
        try:
            # Phase A (Core still up): flush highway writer, wait for any in-flight boot
            # attach, stop recall digest maintenance, and flush session writes before Core stops.
            try:
                await asyncio.to_thread(highway_writer.close_app_writer, app)  # bounded; Core up
            except asyncio.CancelledError as exc:
                outer_cancellation = exc
            except BaseException as error:
                logger.exception("Highway writer close failed")
                cleanup_errors.append(error)
            if outer_cancellation is None:
                try:
                    prep = await desktop_lifecycle.prepare_runtime_release_after_drain(app)
                    owns_runtime = prep.owns_runtime
                    cleanup_errors.extend(prep.errors)
                    phase_a_completed = True
                except asyncio.CancelledError as exc:
                    outer_cancellation = exc
                except BaseException as error:
                    logger.exception("Runtime release preparation failed")
                    cleanup_errors.append(error)
        finally:
            # Phase B (Core flushed; zero Core I/O in the sibling legs): stop the owned
            # clio-core daemon concurrently with non-Core child/client/telemetry teardown so
            # MCP executors, pooled model clients, browsers, and preflight drains overlap with
            # clio_run stop instead of serializing behind it.
            async def _stop_core_if_owned() -> None:
                if owns_runtime or not phase_a_completed:
                    await desktop_lifecycle.stop_owned_runtime_client(app)

            phase_b_tasks = [
                asyncio.create_task(_stop_core_if_owned()),
                asyncio.create_task(_close_capabilities()),
                asyncio.create_task(_retire_external_subprocesses()),
                asyncio.create_task(_close_mcp_apps_then_agent_children()),
                asyncio.create_task(asyncio.to_thread(close_all_processes)),
                asyncio.create_task(_close_lm_studio()),
                asyncio.create_task(asyncio.to_thread(close_session_model_clients, app)),
                asyncio.create_task(_close_traces_telemetry_and_provenance()),
                asyncio.create_task(desktop_lifecycle.join_draining_preflights_for_shutdown(app)),
            ]
            phase_b_results: Sequence[BaseException | None]
            try:
                phase_b_results = await asyncio.gather(*phase_b_tasks, return_exceptions=True)
            except asyncio.CancelledError as exc:
                if outer_cancellation is None:
                    outer_cancellation = exc
                phase_b_results = await asyncio.gather(*phase_b_tasks, return_exceptions=True)

            preflight_result = phase_b_results[-1]
            if isinstance(preflight_result, BaseException) and not isinstance(
                preflight_result, asyncio.CancelledError
            ):
                cleanup_errors.append(preflight_result)
            for leg_result in phase_b_results[:-1]:
                if isinstance(leg_result, asyncio.CancelledError):
                    continue
                if isinstance(leg_result, BaseException):
                    logger.exception(
                        "Shutdown teardown leg failed",
                        exc_info=(type(leg_result), leg_result, leg_result.__traceback__),
                    )
                    cleanup_errors.append(leg_result)

        server_boot.unwire_egress_policy(app)
        final_errors: list[BaseException] = list(cleanup_errors)
        if outer_cancellation is not None:
            final_errors.append(outer_cancellation)
        await desktop_lifecycle.finalize_desktop_shutdown(
            app,
            _agent,
            children_closed=True,
            cleanup_errors=final_errors,
        )


async def _construct_agent_async(app: "FastAPI") -> None:
    """Build the real ClioAgent off the lifespan hot path.

    DSPy import, ARC hydration, and expert wiring take about 10 seconds on
    Aurora, so ``run_in_executor`` keeps the event loop available. Success
    publishes ``app.state.agent`` and ``app.state.arc``; failure leaves the
    agent unset so message requests continue returning a structured 503
    instead of observing a partially built agent.
    """

    loop = asyncio.get_running_loop()

    from clio_agent.arc import runtime_stop as arc_runtime_stop  # noqa: PLC0415

    # Construction starts before the executor build: ARC initialization imports
    # production dependencies too. Keep the entire startup boundary typed. A missing
    # dependency must not leave a server that advertises provider readiness while
    # every turn returns the vague ``not_configured`` state.
    def _preload_agent_modules() -> tuple[Any, Any, Any]:
        dspy = server_boot.ensure_agent_sdk_preloaded(
            should_stop=arc_runtime_stop.is_runtime_shutdown_requested
        )
        if dspy is None or arc_runtime_stop.is_runtime_shutdown_requested():
            return None, None, None

        from clio_agent.agent import ClioAgent  # noqa: PLC0415
        from clio_agent.config import load_config_from_env  # noqa: PLC0415

        return dspy, ClioAgent, load_config_from_env

    try:
        # The ONE per-process ARC, injected so the agent never mints its own (no per-build
        # ARC churn / trace ⊋ ARC split). Overlap clio-core attach with importing dspy and
        # ClioAgent off-loop; openai/numpy/litellm stay lazy so native SDK providers
        # (copilot, claude_code, codex) never pay their 3.5-29 s import cost at boot.
        arc, (dspy, ClioAgent, load_config_from_env) = await asyncio.gather(
            server_boot.process_arc_off_loop(app),
            asyncio.to_thread(_preload_agent_modules),
        )
    except Exception as exc:  # noqa: BLE001
        from clio_agent.gact.agent_initialization import record_init_failure  # noqa: PLC0415

        record_init_failure(app, exc, stage="preflight")
        return

    if (
        dspy is None
        or ClioAgent is None
        or load_config_from_env is None
        or arc_runtime_stop.is_runtime_shutdown_requested()
    ):
        return

    def _build() -> Any:
        if arc_runtime_stop.is_runtime_shutdown_requested():
            return None
        cfg = load_config_from_env()
        # Drop the boot env-handoff (design §9 step 9): hand the ONE boot config to
        # ClioAgent instead of letting it read the environment a SECOND time. The
        # main agent binds ``_main_lm`` / ``_dspy_adapter`` off
        # this exact config (credential included — the boot/default config is the
        # sanctioned env-credential read, design §6), so a GACT booted purely from
        # ``CLIO_LM_*`` still authenticates.
        agent = ClioAgent(verbose=False, arc=arc, provider_config=cfg)
        # Boot-time process-global dspy default: reuse the LM/adapter ClioAgent just
        # built instead of constructing them twice. Harmless ambient fallback only
        # (design §6); main agent and experts select their LM per-call via dspy.context.
        dspy.configure(lm=agent._main_lm, adapter=agent._dspy_adapter)
        agent_initialization.update_provider_profile(app, agent)
        return agent

    try:
        agent = await boot_timing.timed(app, "agent_construct", loop.run_in_executor(None, _build))
    except Exception as exc:  # noqa: BLE001
        from clio_agent.gact.agent_initialization import record_init_failure  # noqa: PLC0415

        record_init_failure(app, exc, stage="init")
        return

    if agent is None:
        return

    # _set_app_arc must run before the boot fold (reads app.state.arc) and before ready.
    _set_app_arc(app, agent.arc)
    # #975: emit the boot `sandbox.state` conformance event off-loop so the ARC `_events`
    # write never waits on the server event loop thread (owner module owns the emit logic).
    from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415
    from clio_agent.runtime import sandbox  # noqa: PLC0415

    await run_off_loop(sandbox.emit_boot_state_event, app, getattr(app.state, "sandbox", None))
    # #971: boot-fold the artifact registry off-loop before ready (defects 2 + 1b; owner helper).
    from clio_agent.gact.artifacts import registry_boot  # noqa: PLC0415

    if not await boot_timing.timed(
        app, "artifact_registry", registry_boot.boot_fold_artifact_registry_offloop(app, loop)
    ):
        return  # wedged store — agent stays unready with a typed agent_init_error
    agent_initialization.mark_agent_ready(app, agent, boot=True)
    if not await server_boot.await_task_runtime_ready(app):
        return  # pending mail resumes in the obligations lane once ready

    # #972: enforce the CAS store byte budget across every workspace at boot (off-loop,
    # #1001 cadence — the registry is now folded, so the reachability scan is ready).
    from clio_agent.gact.artifacts.cas_gc import start_boot_cas_gc  # noqa: PLC0415

    app.state.cas_boot_gc_task = start_boot_cas_gc(app, loop)

    # Install the deferred permission gate + tool observer now that we
    # know an agent exists to gate. See build_app for why these aren't
    # installed at construction time.
    try:
        _lazy_install_tool_runtime_hooks(app)
    except Exception as exc:  # noqa: BLE001 - logged reason=tool_runtime_hooks_install_failed + state flag set (see below)
        # HIGHEST-SEVERITY silent fallback (#772): a failed install leaves the
        # server running WITHOUT a permission gate or tool observer — tools would
        # execute ungated and unobserved. Never swallow: flip the flag, capture the
        # error, and log a structured reason so /v1/health and the trace show it.
        app.state.tool_hooks_installed = False
        app.state.tool_hooks_install_error = repr(exc)
        logger.error(
            "tool runtime hooks failed to install "
            "reason=tool_runtime_hooks_install_failed error=%r",
            exc,
        )

    from clio_agent.gact.process_notice import process_notice  # noqa: PLC0415

    process_notice(app, "agent ready.")


# #1081 (no-accretion): scheduler_runtime symbols (_fire_schedule, _scheduler_tick,
# _scheduler_tick_once, _seconds_until_next_minute) are lazily re-exported via
# lazy_routes.LAZY_APP_REEXPORTS so server startup does not import scheduler_runtime.


class ARCLike(Protocol):
    """The ARC the app wires (highway sink, op logger) and /v1/memory/stats reads
    (``get_cache_stats``: hits / misses / hit_rate / capacity). ``ARCMemory`` matches it."""

    def get_cache_stats(self) -> dict[str, Any]: ...  # pragma: no cover
    def set_highway_sink(self, sink: Any) -> None: ...  # pragma: no cover
    def set_segment_op_logger(self, logger: Any, /) -> None: ...  # pragma: no cover


def build_app(
    sessions_path: Optional[Path] = None,
    agent: Optional[AgentLike] = None,
    arc: Optional[ARCLike] = None,
) -> FastAPI:
    """Construct the FastAPI app.

    Kept as a factory (not a module-level ``app = FastAPI()``) so
    tests can build fresh instances without singleton state; the
    module-level ``app`` below is for ``uvicorn
    clio_agent.gact.app:app`` invocations.

    ``sessions_path`` overrides where the session registry persists.
    ``None`` uses the production default (``~/.config/clio-agent/
    sessions.json``); tests pass ``tmp_path / "sessions.json"`` for
    isolation.

    ``agent`` is the ClioAgent-like object driving turns. Left
    ``None`` for builds that only exercise session CRUD without
    actual LM calls — endpoints needing an agent (POST messages, SSE)
    return a structured 503 until one is wired. Production main()
    constructs a real ``ClioAgent`` and passes it here.
    """

    # numpy/pyarrow, on THIS thread, before anything else: the FIRST thing
    # this factory does, while it is still the only thing running in the
    # process (no lifespan task, no executor thread exists yet). Root-caused
    # (#1551 follow-up): `_construct_agent_async`'s `_build()` runs `import
    # dspy` on a `run_in_executor` worker thread; `import dspy` transitively
    # imports numpy. A probe (`sys.addaudithook` on the "import" event) and a
    # targeted repro confirmed that thread's `import dspy` racing a second,
    # independent `import numpy` on the main thread (previously
    # `table_route_shared.import_table_engine_once`'s own first touch, at
    # route-registration time, i.e. already DURING this same factory call)
    # reproduces numpy's C extension corruption 15/15 runs -- ``ImportError:
    # numpy._core.multiarray failed to import`` or a downstream ``TypeError:
    # data type 'bool' not understood``. Importing both here, before
    # `build_app` has done anything else, makes that race structurally
    # impossible: every later importer (table-query's own route registration
    # below, the agent-construction executor thread, anything else) finds a
    # fully-initialized module already in ``sys.modules`` and never touches
    # the C extension's own init path at all. See the `import litellm`
    # pre-import a few lines into `_construct_agent_async` for the same
    # pattern applied earlier to an analogous litellm race.
    app = FastAPI(
        title="CLIO GACT v0.2",
        version=GACT_BACKEND_VERSION,
        lifespan=_lifespan,
    )

    install_protocol_negotiation(app)
    asyncio_wait_release.install()  # a pooled MCP session never keeps a tool call's turn
    request_locale.install(app)  # a plugin server hears the person's X-Clio-Locale

    configure_bearer_auth(app)

    # Browser/WebView origins are explicit, so an app without a key
    # answers no arbitrary site. Configure gact.cors.origins; CLIO_GACT_CORS_ORIGINS remains the
    # compatibility fallback.
    # Must precede CORSMiddleware; see install_error_envelope for why.
    install_error_envelope(app)

    allow_origins, allow_origin_regex = _gact_cors_policy()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_origin_regex=allow_origin_regex,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )
    # Initialise state eagerly in case the caller skips the lifespan
    # context (TestClient normally runs it, but older FastAPI + some
    # test-utility paths don't).
    app.state.started_at = time.time()
    session_store_path = sessions_path if sessions_path is not None else _default_store_path()
    app.state.sessions = SessionStore(path=session_store_path)
    app.state.agent = agent  # may be None; POST message checks before using
    _set_app_arc(app, arc)  # arc may be None; /v1/memory/stats returns zeros then
    prompt_write_root = session_store_path.parent / "prompts"
    app.state.prompt_registry = PromptRegistry(
        sources=[
            PromptSource("global", prompt_write_root),
            PromptSource("workspace", paths.workspace_config_path(Path.cwd(), "prompts")),
        ],
        write_root=prompt_write_root,
    )
    app.state.memory_events = {}
    # per-session pub/sub. POST /messages
    # publishes; /v1/sessions/{sid}/events subscribers consume.
    app.state.bus = EventBus()
    install_lazy_state(app, session_store_path.parent)
    trace_root = (
        paths.user_state_dir() / "traces"
        if session_store_path.parent == paths.server_state_dir()
        else session_store_path.parent
    )
    from clio_agent.gact._params import _semantic_trace_detail_level  # noqa: PLC0415

    app.state.semantic_trace_detail_level = _semantic_trace_detail_level()
    app.state.semantic_trace_backend = build_trace_backend(trace_root / "semantic_traces")
    provenance_wiring.wire_artifact_provenance(app, trace_root / "artifact_provenance")
    # ARC-as-source: the sink has NO arc live_consumer. ARC is the SOURCE now —
    # _emit_semantic_event routes each event through arc.record_semantic_event, which
    # folds the observer (on_semantic_event) INSIDE its record and then derives THIS
    # sink. Registering arc.on_semantic_event here too would double-fold; routing the
    # sink back into arc would recurse. So live_consumers stays empty: arc.record ->
    # sink.emit -> {trace, SSE, hooks} (no arc), a strict one-way derivation.
    app.state.semantic_event_sink = SemanticEventSink(
        bus=app.state.bus,
        trace_backend=app.state.semantic_trace_backend,
        artifact_backend=app.state.artifact_provenance_backend,
        detail_level=app.state.semantic_trace_detail_level,
        live_consumers=None,
    )
    provenance_wiring.install_session_lifecycle_observer(app)
    # (ARC's arc.op op-logger AND highway-derive sink are wired via _set_app_arc
    # whenever app.state.arc is assigned — see _set_app_arc; the highway closure reads
    # app.state.semantic_event_sink at fire-time, so this construction order is fine.)
    # Transcript store (the ``transcript.file`` switch, resolved once): the messages/
    # file copy + its index, restart reconciliation, metrics seed, resident set.
    boot_transcript_store(app, session_store_path.parent)
    # cooperative cancellation flags. POST /cancel
    # adds a sid; the POST-message handler checks + clears after the
    # agent returns. Set (not dict) because the flag's presence IS
    # the signal — no payload.
    app.state.cancel_flags = set()
    app.state.cancel_events = {}
    # per-session context files. Keyed by
    # session_id, each value is an ordered dict of
    # path -> its record.
    app.state.context_files_path = session_store_path.parent / "context_files.json"
    app.state.context_files = _load_context_files(app.state.context_files_path)
    # The system prompt in force per agent scope, which a compaction record names.
    from clio_agent.gact.compaction import configure_system_prompt_store  # noqa: PLC0415

    configure_system_prompt_store(session_store_path.parent / "system_prompts")
    # iowarp/clio-agent#331: per-turn context truth frames. These
    # capture what visible transcript/context attachments were
    # retained for a turn, plus model/agent/prompt provenance.
    app.state.context_frames = {}
    # iowarp/clio-agent#369: agent-callable memory tool audit. Tool
    # reads are policy-gated and provenance-bearing so cross-session
    # context is visible after the fact.
    app.state.session_recall_audit = []
    # per-session pending diffs. Keyed by
    # session_id -> the files the agent changed (gact/file_changes.py);
    # status is "applied" until the person's Undo flips it to "reverted".
    app.state.file_changes = {}
    # pending permission requests. Flat dict
    # keyed by permission_id so GET /v1/permissions can filter by
    # session cheaply. Each record carries
    # {id, session_id, tool_call, summary, created_at, status,
    #  action, resolved_at}.
    app.state.permissions = {}
    # iowarp/clio-agent#7: per-permission threading.Event so the
    # tool permission gate (running in a worker thread) can block on
    # the user's response without polling.
    app.state.permission_events = {}
    # iowarp/clio-agent#333: structured ask-user protocol. The
    # orchestrator/backend can publish pending questions; clients
    # answer or cancel them through explicit endpoints.
    # iowarp/clio-agent#333: retry attempts preserve provenance for
    # retry-with-notes/model flows without mutating the original turn.
    app.state.turn_attempts = {}
    # SPEC §6.11.b permission policies — list, not dict. Backends
    # consult this on every tool call to decide allow/deny/ask at the
    # permission boundary. PUT replaces the whole list.
    app.state.permission_policies_path = session_store_path.parent / "permission_policies.json"
    app.state.permission_policies = _load_permission_policies(app.state.permission_policies_path)
    # iowarp/clio-agent#18: per-session task list (todo-style).
    # Keyed by session_id -> {task_id -> task dict}. In-memory.
    app.state.session_tasks = {}
    # iowarp/clio-agent#3: per-session in-flight turn tasks. POST
    # /messages tracks the asyncio.Task here so /cancel can
    # hard-abort instead of waiting for the cooperative flag check.
    app.state.in_flight_turns = {}
    # #948 S1 (#662): the single owner of in-flight turn-task lifetime (master
    # strong-ref set → no GC-cancellation; app-loop anchored; busy gate; typed
    # shutdown drain). ``in_flight_turns`` stays its per-session view.
    install_turn_runner(app)
    # #948 S2 (#950): in-memory AgentTask projection over the session store, rebuilt
    # from agent-task sessions; feeds events, the task API, and S3+ spawns.
    # #1205: bridge every durable MCP TaskRecord write (#1115) to this app's event
    # bus, so the async-processes tray refreshes live instead of polling.
    # #948 S3 (#951): dedicated child-forward pool, sized to the concurrency cap,
    # prevents a waiting parent from starving its children.
    # #948 S1: schedule ids deferred because their session was busy at the cron
    # minute; _scheduler_tick_once retries them until the session frees (a coarse
    # cron can't be retried via due_now, which only re-yields on a cron match).
    app.state.deferred_schedules = set()
    # #1035/#1036 (epic #1031 Pillar 2): per-session loop inboxes — the mid-turn
    # iowarp/clio-agent#2: per-session ledger of tool calls observed
    # during the in-flight turn. The global tool_observer appends
    # here; _run_turn_in_background drains it post-forward to attach
    # tools_called metadata even when the underlying expert
    # didn't populate ``pred.tools_called`` itself.
    app.state.tool_call_ledger = {}
    # In-flight assistant message/parts emitted from real runtime
    # boundaries before the final assistant message is persisted. This
    # lets SSE clients show tool calls and delegations as they happen.
    app.state.live_assistant_message_ids = {}
    app.state.live_assistant_parts = {}
    app.state.live_assistant_part_keys = {}
    # #767 PR1: the single-writer part-ledger registry (TurnTranscript). No
    # production path opens a turn yet — the turn loop adopts it in PR2/PR3 —
    # but the tool-observer/delegation append helpers already shim into any
    # open ledger, falling back to the legacy dicts above when none is open.
    app.state.turn_transcripts = TurnTranscriptRegistry()
    app.state.live_tool_inputs = LiveToolInputs()  # the calls the models are writing now

    # iowarp/clio-agent#7 + #2: install process-global hooks on the
    # tool executors so EVERY expert's tool call routes through our
    # permission gate + telemetry observer.
    #
    # When an agent is already in hand we install eagerly — that's
    # the legacy build_app(agent=X) path tests use. When the caller
    # left agent=None (the production main() flow that defers
    # ClioAgent construction to the lifespan task) we stash the
    # closures on app.state and install them right after the agent
    # finishes constructing — importing clio_agent.tools.execution
    # transitively pulls litellm + dspy (~4 s) and we need build_app
    # to stay cheap enough for gact-tui's 3-second deploy probe.
    #
    # Expose the gate/observer CONSTRUCTORS on app.state so runtime code carved
    # out of this module (#714 decomposition) can build a fresh gate/observer
    # WITHOUT importing _make_permission_gate/_make_tool_observer from app.py
    # (which would reintroduce the no-cycle violation). Callers prefer the
    # already-installed app.state.pending_permission_gate/pending_tool_observer
    # and fall back to these factories.
    app.state.make_permission_gate = lambda: _make_permission_gate(app)
    app.state.make_tool_observer = lambda: _lazy_make_tool_observer(app)
    # #735 unified-concurrency seam: the STATELESS tool-runtime resolver is
    # installed inside ``_install_tool_runtime_hooks`` (eagerly below when
    # ``agent is not None``, or once ``_construct_agent_async`` finishes when
    # ``agent is None``) so ``build_app()`` never imports ``tools.execution``
    # before uvicorn binds.
    if agent is not None:
        try:
            _lazy_install_tool_runtime_hooks(app)
        except Exception as exc:  # noqa: BLE001 - logged reason=tool_runtime_hooks_install_failed + state flag set (see below)
            # HIGHEST-SEVERITY silent fallback (#772): see the sibling handler in
            # _finish_agent_init. A swallowed install failure = an ungated,
            # unobserved tool surface. Fail loud: flip the flag, capture the
            # error, and log a structured reason.
            app.state.tool_hooks_installed = False
            app.state.tool_hooks_install_error = repr(exc)
            logger.error(
                "tool runtime hooks failed to install "
                "reason=tool_runtime_hooks_install_failed error=%r",
                exc,
            )
    else:
        # Deferred-agent boot (production main()): hooks are installed later by
        # _construct_agent_async. ``None`` = not-yet-determined; ``False`` is
        # reserved EXCLUSIVELY for an install failure so /v1/health never
        # reports a normal startup window as an ungated tool surface (#772).
        app.state.tool_hooks_installed = None
        app.state.pending_cancellation_checker = _make_cancellation_checker(app)
        app.state.pending_permission_gate = _make_permission_gate(app)
        app.state.pending_tool_observer = None
        # The PostToolUse producer, so a turn driven before _construct_agent_async runs
        # still has it wired.
        from clio_agent.hooks.tool_points import make_post_tool_hook  # noqa: PLC0415

        app.state.pending_post_tool = make_post_tool_hook(app)

    # P2.2 #1070: install the ONE hook dispatcher so PreToolUse / UserPromptSubmit /
    # Stop / SemanticEvent events route to the declarative hooks config
    # (<user_config>/hooks.json + <cwd>/.clio/hooks.json). Tests pre-install their
    # own dispatcher; we only build a default when nothing is currently wired so the
    # test-side dispatcher stays. Metadata lands on app.state for /v1/capabilities
    # (the same wiring shape the deleted runtime registry used — no new store).
    try:
        from clio_agent.hooks import engine as hook_engine  # noqa: PLC0415

        dispatcher = hook_engine.installed()
        if dispatcher is None:
            dispatcher = hook_engine.build_dispatcher()
            hook_engine.install(dispatcher)
        app.state.runtime_hook_registry_metadata = dispatcher.metadata()
    except Exception:  # pragma: no cover - defensive  # noqa: BLE001 - dispatcher-metadata unavailability recorded in app.state
        app.state.runtime_hook_registry_metadata = {
            "backend": "unavailable",
            "enabled": False,
            "error": "failed_to_initialize",
        }

    # live LM config — what the TUI configured
    # us with. Distinct from boot-time env because PUT /providers/lm
    # rebuilds the agent + DSPy config in-place.
    app.state.lm_config = None
    app.state.lm_config_status = {"state": "idle"}
    app.state.lm_config_task = None
    app.state.lm_studio_owned_instance = None
    # Per-app provider-profile registry (design §3.4 / §9 step 4). An immutable
    # snapshot mapping profile-id -> LMSpec with one "default" entry, seeded from
    # the same boot config the agent builds from (spec_from_config of
    # load_config_from_env). Per-app so the two-app test topology holds two
    # independent stores instead of racing one process-global. Additive/shadow:
    # nothing routes LM resolution through it yet. load_config_from_env may raise
    # for a misconfigured cloud provider (missing key); that must not fail app
    # construction, so we fall back to the plain provider-default spec (the
    # deferred agent build tolerates it and surfaces the real error).
    from clio_agent.config import LMProviderConfig, load_config_from_env
    from clio_agent.gact.providers.profile_store import ProviderProfileStore
    from clio_agent.providers.lm_spec import spec_from_config

    try:
        _boot_cfg = load_config_from_env()
    except Exception:  # noqa: BLE001 - misconfig must not break app construction
        _boot_cfg = LMProviderConfig()
    app.state.provider_profiles = ProviderProfileStore.seed(spec_from_config(_boot_cfg))
    # workspaces store. Persisted alongside
    # sessions; seeds a default workspace if none exist so the TUI
    # always has something to render.
    app.state.workspaces = WorkspaceStore(
        path=(sessions_path.parent / "workspaces.json")
        if sessions_path is not None
        else _ws_default_store_path()
    )
    # Installed plugins, agents and pinned session resolutions (plugins/service.py).
    from clio_agent.plugins.service import PluginService  # noqa: PLC0415

    app.state.plugin_service = PluginService()
    # iowarp/clio-agent#21: scheduled turns store + tick task.
    from clio_agent.gact.scheduler import ScheduleStore as _SchedStore

    app.state.schedules = _SchedStore(
        path=session_store_path.with_name("schedules.json") if session_store_path else None
    )
    initialize_session_defaults(app, session_store_path)
    app.state.scheduler_task = None
    # iowarp/clio-agent#22: shared session tokens.
    app.state.shared_tokens = {}

    # ---- /v1/health + /v1/capabilities + /v1/capability-gaps + /v1/metrics ----
    # + /v1/memory/stats: the read-only system/observability surface is owned by
    # routes/system.py and registered below via register_system_routes(app, deps)
    # once ``deps`` is built. The static capability/metrics catalogs they project
    # live in runtime/capabilities.py (shared with the message-turn streaming
    # path here); the wire/limit constants live in runtime/constants.py.

    # ---- 501 stubs for the rest of the surface ---------------------------
    # Every route in the v0.2 contract that we haven't wired yet
    # returns the structured error envelope from above. Matches the
    # shape v0.2 clients expect, while honestly reporting that the
    # backend doesn't yet implement the endpoint.

    # ---- /v1/prompts (CLIO prompt registry) ------------------------------

    def _prompt_workspace_root(workspace_id: str = "", session_id: str = "") -> Path:
        wid = workspace_id
        if session_id:
            sess = app.state.sessions.get(session_id)
            if sess is not None:
                wid = wid or str(getattr(sess, "workspace_id", "") or "")
        if wid:
            ws = app.state.workspaces.get(wid)
            if ws is not None:
                root_path = str(getattr(ws, "root_path", "") or "")
                if root_path:
                    return Path(root_path).expanduser()
        return Path.cwd()

    def _prompt_sources_for_request(
        *,
        session_id: str = "",
        workspace_id: str = "",
    ) -> list[PromptSource]:
        cwd = _prompt_workspace_root(workspace_id=workspace_id, session_id=session_id)
        sources = [
            PromptSource("global", prompt_write_root),
            PromptSource("workspace", paths.workspace_config_path(cwd, "prompts")),
        ]
        if session_id:
            sources.append(
                PromptSource("session", prompt_write_root.parent / "session-prompts" / session_id)
            )
        return sources

    def _prompt_write_root_for_request(
        *,
        scope: str,
        session_id: str = "",
        workspace_id: str = "",
    ) -> Path:
        if scope == "session":
            if not session_id:
                raise ValueError("session_id is required for session prompt writes")
            return prompt_write_root.parent / "session-prompts" / session_id
        if scope == "workspace":
            cwd = _prompt_workspace_root(workspace_id=workspace_id, session_id=session_id)
            return cwd / ".clio-agent" / "shared" / "prompts"
        if scope in {"global", "user", ""}:
            return prompt_write_root
        raise ValueError("scope must be global, workspace, or session")

    def _prompt_registry_for_request(
        *,
        session_id: str = "",
        workspace_id: str = "",
        write_scope: str = "global",
    ) -> PromptRegistry:
        sources = _prompt_sources_for_request(session_id=session_id, workspace_id=workspace_id)
        return PromptRegistry(
            sources=sources,
            builtins=app.state.prompt_registry._builtins(),
            write_root=_prompt_write_root_for_request(
                scope=write_scope,
                session_id=session_id,
                workspace_id=workspace_id,
            ),
        )

    app.state.prompt_registry_for_request = _prompt_registry_for_request

    def _prompt_render_context_for_request(
        *,
        session_id: str = "",
        workspace_id: str = "",
    ) -> dict[str, str]:
        from clio_agent.gact.agents import resolution as _resolution  # noqa: PLC0415
        from clio_agent.gact.agents.composition import _prompt_render_context  # noqa: PLC0415
        from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
            SessionAgentUnavailable,
            session_resolution,
        )

        context = _prompt_render_context(app)
        if not session_id:
            return context
        try:
            resolution = session_resolution(app, session_id)
        except SessionAgentUnavailable as exc:
            context["session.agent"] = f"(unavailable: {exc.reason})"
            return context
        agent, targets = resolution.agent, list(_resolution.spawn_targets(resolution))
        context["session.agent"] = str(agent.get("ref") or agent.get("id") or "")
        context["agents.available_flat"] = (
            "\n".join(f"- {t['id']}: {t['description']}" for t in targets)
            or "(no defined subagents)"
        )
        return context

    # ---- /v1/sessions CRUD + delete -----------------------------------
    # Session create/list/get/patch + permission-gated delete are owned by
    # routes/sessions.py and registered below via register_sessions_routes(
    # app, deps); the delete cascade (messages/context-files/ARC release)
    # travels on ``deps``.

    # ---- /v1/sessions/{sid}/context/* (ARC live-context plane) -------
    # The session context compartment policy + the live ARC context-plane
    # routes (state/ops/compact/search) are owned by routes/context.py and
    # registered below (after ``deps`` is built); the segment-token arithmetic
    # + window resolution remain in runtime/context_tokens.py (shared with the
    # expert forward path).

    # ---- /v1/sessions/{sid}/undo + .../rewind -------------------------
    # Transcript rollback (undo/rewind) is owned by routes/sessions.py and
    # registered below via register_sessions_routes(app, deps); the ledger
    # replace + destructive-action guard travel on ``deps``.

    # ---- /v1/permissions (BBB23) + /v1/policies (SPEC §6.11.b) --------
    # Permission-request ledger CRUD + declarative permission-policy CRUD are
    # owned by routes/permissions.py; registered once below alongside the other
    # register_<concern>_routes factories (after ``deps`` is built).

    # ---- POST /v1/sessions/{sid}/fork (BBB26) -------------------------
    # Forking a session + its messages into a fresh child is owned by
    # routes/sessions.py and registered below via register_sessions_routes(
    # app, deps); the ledger replace travels on ``deps``.

    # ---- /v1/providers (#15) + /v1/providers/lm ---
    # The LM-provider catalog (list/detail/auth/models/handshake) and the
    # runtime LM-bind routes (get/put/wait LM config, incl. the dspy.settings
    # + env snapshot/restore bind closures) are owned by routes/providers.py and
    # registered below via ``register_providers_routes(app, deps)`` once ``deps``
    # is built. The bind reaches the agent-rebuild hooks (install-tool-runtime-
    # hooks / clear-session-model-refs) through ``deps``.

    # ---- /v1/mcp/servers (#13) ---------------------------------------
    # The MCP server registry + dispatch routes (servers list/detail/install/
    # call/reconnect/uninstall + tools/resources/prompts + handshake) are owned
    # by routes/mcp.py; registered below via register_mcp_routes(app, deps).

    # ---- /v1/sessions/{sid}/compact (Codex/CC parity) ----------------
    # Transcript compaction into an evidence-preserving compact memory is
    # owned by routes/sessions.py and registered below via
    # register_sessions_routes(app, deps); the deterministic evidence index
    # + ledger replace travel on ``deps``.

    # ---- /v1/sessions/{sid}/schedules (#21) --------------------------
    # Scheduled-turn CRUD (list/add/delete) is owned by routes/schedules.py and
    # registered below via register_schedules_routes(app, deps) once ``deps`` is
    # built; the scheduler tick task (above) owns the actual firing.

    # ---- /v1/sessions/{sid}/export + /v1/sessions/import (#16) -------
    # Portable session export + import round-trip are owned by
    # routes/sessions.py and registered below via register_sessions_routes(
    # app, deps).

    # ---- GET /v1/sessions/{sid}/messages/search (BBB27) ---------------
    # The message ledger surface -- search, the turn-entry POST, the
    # list/get reads and the message-delete routes -- is owned by
    # routes/messages.py and registered below via register_messages_routes(
    # app, deps); the destructive-action guard, ledger replace,
    # background-turn entrypoint, active-model ref + override error, and
    # the agent-not-available error all travel on ``deps``.

    # ---- Ask-user and retry protocol (#333) --------------------------
    # The user-question ledger (list/create/answer/cancel) + the turn
    # retry routes (attempts list + messages/{id}/retry) are owned by
    # routes/sessions.py and registered below via register_sessions_routes(
    # app, deps). Answering a resume-on-answer question + executing a retry
    # both drive a turn through ``deps.start_background_user_turn`` (the
    # thin ``build_app`` wrapper around the turn engine, defined just below).
    _start_background_user_turn = partial(_turn_start_background_user_turn, app)

    # ---- POST /v1/sessions/{sid}/cancel (BBB20) -----------------------
    # Best-effort cooperative cancel of an in-flight turn is owned by
    # routes/sessions.py and registered below via register_sessions_routes(
    # app, deps); the cancellation-attempt summary travels on ``deps``.

    # ---- POST /v1/sessions/{sid}/messages (BBB9) + reads (BBB10) -----
    # The turn-entry POST, the list/get reads and the message-delete
    # routes are owned by routes/messages.py and registered below via
    # register_messages_routes(app, deps) (see the search pointer above).

    def _resolve_session_agent_bound(agent_id: str, *, session_id: str) -> AgentDef | None:
        """Bind ``app`` for the session-agent resolver seam ``deps`` carries."""
        from clio_agent.gact.agents.resolution import resolve_session_agent  # noqa: PLC0415

        return resolve_session_agent(app, agent_id, session_id=session_id)

    def _lazy_active_lm_model_ref(*args: Any, **kwargs: Any) -> Any:
        from clio_agent.gact.providers.config import _active_lm_model_ref  # noqa: PLC0415

        return _active_lm_model_ref(*args, **kwargs)

    def _lazy_unsupported_model_ref_error(*args: Any, **kwargs: Any) -> Any:
        from clio_agent.gact.providers.config import (  # noqa: PLC0415
            _unsupported_model_ref_error,
        )

        return _unsupported_model_ref_error(*args, **kwargs)

    def _lazy_ask_user_resume_text(*args: Any, **kwargs: Any) -> Any:
        from clio_agent.gact.messaging import _ask_user_resume_text  # noqa: PLC0415

        return _ask_user_resume_text(*args, **kwargs)

    def _lazy_compact_exact_evidence_index(*args: Any, **kwargs: Any) -> Any:
        from clio_agent.gact.delegation import _compact_exact_evidence_index  # noqa: PLC0415

        return _compact_exact_evidence_index(*args, **kwargs)

    def _lazy_clear_session_model_refs(*args: Any, **kwargs: Any) -> Any:
        from clio_agent.gact.providers.config import clear_session_model_refs  # noqa: PLC0415

        return clear_session_model_refs(*args, **kwargs)

    # Cross-concern seam (#714): built once and threaded to every extracted
    # ``register_<concern>_routes(app, deps)`` factory so moved handlers reach
    # shared ``build_app``-local helpers via ``deps`` rather than closing over
    # them. Built here, after every closure it carries is defined. Keep minimal
    # — add a field only when a moved handler needs it.
    deps = GactDeps(
        guard_direct_destructive_action=_guard_direct_destructive_action,
        flush_context_files=_flush_context_files,
        prompt_registry_for_request=_prompt_registry_for_request,
        prompt_render_context_for_request=_prompt_render_context_for_request,
        append_session_message=_append_session_message,
        delete_session_messages=_delete_session_messages,
        resolve_session_agent=_resolve_session_agent_bound,
        start_background_user_turn=_start_background_user_turn,
        delete_session_context_files=_delete_session_context_files,
        release_session_arc=_release_session_arc,
        replace_session_messages=_replace_session_messages,
        active_lm_model_ref=_lazy_active_lm_model_ref,
        unsupported_model_ref_error=_lazy_unsupported_model_ref_error,
        agent_not_available_error=agent_initialization.agent_not_available_error,
        ask_user_resume_text=_lazy_ask_user_resume_text,
        compact_exact_evidence_index=_lazy_compact_exact_evidence_index,
        install_tool_runtime_hooks=_lazy_install_tool_runtime_hooks,
        clear_session_model_refs=_lazy_clear_session_model_refs,
    )
    # The lifespan and the runner use the same bound conversation operations
    # as HTTP routes; they must not reconstruct a second dispatch surface.
    app.state.gact_deps = deps

    # Minimal routes mounted before uvicorn binds: /v1/health + Tier-0 boot
    # shims and /v1/lifecycle. Tier-1 chat/workspace/provider/system routes and
    # Tier-2 non-chat + host-semantics routes mount on demand
    # (LazyRoutesMiddleware) or right after BOOT mark=serving.
    lazy_routes.register_boot_health_route(app)
    register_lifecycle_routes(app)
    register_sign_in_routes(app)

    lazy_routes.install_lazy_routes(app, deps, session_store_path)

    install_typed_error_handlers(app)

    # The Exception backstop is registered by install_error_envelope above,
    # paired with the middleware it must agree with.

    # Telemetry dashboard (`src/clio_dashboard`), mounted at /dashboard before the
    # optional web UI catch-all so /dashboard works with or without CLIO_WEB_DIR.
    from clio_dashboard import mount_dashboard  # noqa: PLC0415

    mount_dashboard(app)

    # Optional web UI (`clio web`, CLIO_WEB_DIR), mounted LAST so every /v1 route wins.
    from clio_agent.gact.web_mount import mount_web_ui  # noqa: PLC0415

    mount_web_ui(app, _web_dir())
    install_json_charset(app)

    return app


# Module-level ``app`` for uvicorn-style invocations:
#   uvicorn clio_agent.gact.app:app
#
# Built lazily via PEP 562 module ``__getattr__`` so that ``import
# clio_agent.gact.app`` (which the ``clio-agent-gact`` console script
# triggers) doesn't pay build_app's cost — that includes pulling in
# clio_agent.tools.execution + litellm (~4 s on Aurora's frameworks
# Python). main() constructs its own app explicitly, so the only
# consumer of this attribute is the ``uvicorn …:app`` form, which
# always materialises it on first request anyway.
_lazy_app: Optional[FastAPI] = None


def __getattr__(name: str):
    global _lazy_app  # noqa: PLW0603
    if name == "app":
        if _lazy_app is None:
            _lazy_app = build_app()
        return _lazy_app
    if name in lazy_routes.LAZY_APP_REEXPORTS:
        return lazy_routes.resolve_lazy_reexport(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def run_server(
    host: str = "127.0.0.1",
    port: int | None = None,
    *,
    reload: bool = False,
    no_agent: bool = False,
    cors_origins: list[str] | None = None,
) -> None:
    """Build the GACT app and run it in the foreground via uvicorn.

    This is the single foreground-serve path shared by the
    ``clio-agent-gact`` console script (:func:`main`) and the
    ``clio-agent serve`` subcommand. It blocks until the server exits.

    When the user selected a provider (config file / ``CLIO_LM_PROVIDER``; not the
    committed default) and ``no_agent`` is False, the lifespan builds the real
    ``ClioAgent``; otherwise the app runs agent-less until a provider is bound.

    Args:
        host: Bind host.
        port: Bind port; ``None`` uses the configured default (``gact.port``).
        reload: uvicorn auto-reload on source changes (dev only).
        no_agent: Skip ClioAgent construction even when LM env is configured.
        cors_origins: Explicit browser origins to allow (overrides default loopback policy).
    """
    import os  # noqa: PLC0415

    import uvicorn

    from clio_agent import core_binding  # noqa: PLC0415
    from clio_agent.policy.loader import start_refusal  # noqa: PLC0415
    from clio_agent.policy.sources import PolicyNoticeReason  # noqa: PLC0415
    from clio_agent.server_port import claim_api_port  # noqa: PLC0415
    from clio_agent.start_refusal import refusal_line  # noqa: PLC0415

    if absent := core_binding.import_failure():  # nothing runs without clio-core
        raise SystemExit(core_binding.cannot_start(absent))
    if refused := start_refusal():  # an organization's rules, or nothing
        raise SystemExit(refusal_line(PolicyNoticeReason.policy_not_loaded, refused))
    if cors_origins:
        cleaned_origins = [
            item.strip() for raw in cors_origins for item in raw.split(",") if item.strip()
        ]
        if cleaned_origins:
            os.environ["CLIO_GACT_CORS_ORIGINS"] = ",".join(cleaned_origins)
            conf.reload()

    port = claim_api_port(port)
    trace.configure()  # trace verbosity (file -> env -> default) + the formatted log handler
    cors_summary = _describe_cors_policy()
    logger.info("GACT CORS policy: %s", cors_summary)
    print(f"[clio-agent-gact] CORS policy: {cors_summary}", flush=True)
    from clio_agent.home_relocation import relocate_home  # noqa: PLC0415
    from clio_agent.runtime.installation_tools import adopt_installation_tools  # noqa: PLC0415

    relocate_home()  # a moved home: its records point here before any store opens them
    adopt_installation_tools()  # a scoped install's clio-kit: only the CLI launchers PATH it
    # Always build a fresh app: the module-level ``app`` is lazy (see __getattr__ above) so
    # importing this module doesn't pay build_app's cost. When the env requests an agent,
    # want_agent makes the lifespan task construct ClioAgent in the background: uvicorn binds
    # the port at once, beating gact-tui's 3-second deploy probe, and POST /messages 503s
    # until the background task stamps app.state.agent.
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415
    from clio_agent.unreadable_files import FileNotOpened  # noqa: PLC0415

    try:
        app_to_run: FastAPI = build_app()
    except (StoreError, FileNotOpened) as exc:  # a store cannot be read: it stays as it is
        raise SystemExit(refusal_line(exc.code, str(exc))) from exc
    app_to_run.state.refresh_provider_catalog_on_startup = True
    server_boot.mark_real_server(app_to_run)  # owns its process, clio-core and boot doctor
    from clio_agent.gact.providers.boot_selection import explicit_lm_provider  # noqa: PLC0415

    # Only a USER-selected provider builds an agent at boot; the committed lm_studio default
    # is not a selection (a headless host has no LM Studio -> lm_provider stays unconfigured).
    app_to_run.state.want_agent = not no_agent and bool(explicit_lm_provider())

    if reload:
        uvicorn.run(
            app_to_run,
            host=host,
            port=port,
            reload=True,
        )
        return

    desktop_lifecycle.serve_foreground(app_to_run, host=host, port=port)


def main() -> None:
    """Run GACT, constructing the real agent when a provider is configured."""

    parser = argparse.ArgumentParser(
        prog="clio-agent-gact",
        description="CLIO's GACT v0.2 REST + SSE server.",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=None, type=int, help="port (default: gact.port)")
    parser.add_argument(
        "--cors-origin",
        action="append",
        default=None,
        dest="cors_origins",
        metavar="ORIGIN",
        help=(
            "Explicit browser origin to allow via CORS (repeatable or comma-separated). "
            "When omitted, any local loopback HTTP origin is allowed by default."
        ),
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="auto-reload on source changes (dev only)",
    )
    parser.add_argument(
        "--no-agent",
        action="store_true",
        help=(
            "skip ClioAgent construction even when LM env is configured. "
            "Use when the real agent's boot cost (DSPy + ARC hydration) "
            "gets in the way of a capability-only smoke."
        ),
    )
    # gact-tui's `agent deploy` invokes adapters with --cwd; we don't
    # care about the value (CLIO reads file paths from CLIO_ALLOWED_ROOTS
    # / its own config), but the flag has to be accepted or argparse
    # bails with exit 2 and the deploy probe sees an instant zombie.
    parser.add_argument(
        "--cwd",
        default=None,
        help=(
            "ignored — accepted for compatibility with `gact agent "
            "deploy clio`, which always passes --cwd."
        ),
    )
    args = desktop_boot.parse_desktop_cli(parser)
    if args is None:
        return

    run_server(
        host=args.host,
        port=args.port,
        reload=args.reload,
        no_agent=args.no_agent,
        cors_origins=args.cors_origins,
    )


def main_deprecated() -> None:
    """Deprecation alias for the ``clio-agent-gact`` console script.

    ``clio-agent serve`` is now the single front door. This alias stays
    fully functional for one release so old installed launchers that still
    call ``clio-agent-gact`` keep working; it just emits a one-line stderr
    notice before delegating to :func:`main`.
    """

    print(
        "clio-agent-gact is deprecated; use clio-agent serve",
        file=sys.stderr,
    )
    main()
