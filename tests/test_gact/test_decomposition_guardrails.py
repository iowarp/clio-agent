"""Permanent guardrails locking the gact/app.py decomposition (#714).

The GACT v0.2 server used to live in a single ~24k-line
``clio_agent/gact/app.py``. Issue #714 decomposed it into a package:
the API surface moved into ``gact/routes/<concern>.py`` modules
(registered via ``register_<concern>_routes(app, deps)``), the turn
engine into ``gact/turn.py``, runtime globals into
``gact/runtime/globals.py``, and so on. ``app.py`` shrank to
``build_app`` + the lifecycle plumbing + thin re-export shims that keep
``from clio_agent.gact.app import <name>`` callers green.

These invariants are easy to silently regress with an innocuous-looking
edit (re-add a route inline, re-introduce a top-level
``import clio_agent.gact.app`` cycle, let ``app.py`` re-bloat, fork the
semantic-event funnel). Each test below pins one structural property of
the decomposition and documents WHY it matters, so a future edit that
undoes the refactor fails loudly here instead of rotting the structure.
"""

from __future__ import annotations

import ast
from pathlib import Path

import clio_agent.gact.app as gact_app
import clio_agent.gact.runtime.globals as gact_globals
from clio_agent.gact.app import build_app

# --------------------------------------------------------------------------
# Shared constants â€” update these DELIBERATELY when the decomposition
# legitimately changes shape, never to paper over an accidental regression.
# --------------------------------------------------------------------------

# Total number of (route, method) pairs build_app() registers. Computed
# from the current surface; a mismatch means routes were added/removed
# (fine â€” bump this with intent) or, more dangerously, a route was wired
# inline in app.py instead of in a gact/routes/<concern>.py module.
# 141 -> 151 (#948): +3 agent-task routes (S2, moved to distinct /agent-tasks
# paths in S4 â€” the original same-path claim shadowed the #18 session-task GET)
# + the MCP-app/session-lifecycle routes landed by the campaign's route modules.
# Duplicate-free verified: zero (path, method) pairs register twice.
# 151 -> 157 (#968 S2): +6 artifact routes owned by routes/artifacts.py â€” GET
# session/workspace artifact lists, GET by-name+ref, GET by artifact_id, GET
# /bytes, POST .../pin.
# 157 -> 158 (#970 S4): +1 alias-move route POST /v1/workspaces/{wid}/artifacts/
# {name}/aliases, owned by routes/artifact_aliases.py.
# 158 -> 161 (#971 S5): +3 lineage/transform routes owned by
# routes/artifact_lineage.py â€” GET /v1/artifacts/{id}/lineage, GET
# /v1/sessions/{sid}/transforms, GET /v1/transforms/{activity_id}.
# 161 -> 163 (#973 S7): +2 RO-Crate export routes owned by routes/artifact_export.py
# â€” GET /v1/artifacts/{id}/export, GET /v1/sessions/{sid}/export/bundle. (The S7
# slice added these route modules but left the fingerprint stale; recorded now.)
# 163 -> 164 (#979 B5): +1 mid-session root/domain grant route POST
# /v1/workspaces/{wid}/grants, owned by routes/workspaces.py (grants-on-the-record).
# 164 -> 166 (#1037 Pillar 2): +2 live-handle routes owned by routes/agent_tasks.py â€”
# GET /v1/agent-tasks/{id}/live (read-only projection) + POST /v1/agent-tasks/{id}/steer.
# 166 -> 163 (#1057 P2.1): -3 dead /v1/hooks CRUD routes (GET/POST/DELETE) deleted
# from routes/hooks.py â€” a registry no dispatcher ever fired.
# 163 -> 164 (#1057 P2.7): +1 read-only GET /v1/hooks introspection route, owned by
# routes/system.py, replacing the deleted CRUD surface with a debugging endpoint.
# 164 -> 165 (#1117 P1.7): +1 POST /v1/mcp/servers/{sid}/prompts/get protocol prompt
# fetch, owned by routes/mcp.py (prompts/get client support).
# 165 -> 168 (#1127 P2.10): +3 run-projection routes owned by
# routes/agent_tasks.py: GET /v1/runs plus POST detach and dismiss actions.
# 168 -> 170 (83f18a00, #1185/#1179): +2 routes owned by routes/relay.py and
# routes/trace.py â€” GET /v1/relay/status, GET /v1/sessions/{sid}/trace.
# 170 -> 172 (ad71fe87, #1192): +2 blueprint file-browsing routes owned by
# routes/blueprints.py â€” GET /v1/agent-blueprints/{blueprint_id}/files
# (capped flat recursive listing) and GET
# /v1/agent-blueprints/{blueprint_id}/files/read (traversal-hardened raw
# read), registered ahead of the greedy {id:path} matcher. The commit
# shipped the routes but left this fingerprint stale; recorded now.
# 172 -> 173 (#1205): +1 GET /v1/sessions/{sid}/async-processes, owned by the new
# routes/async_processes.py â€” the session-scoped agent+mcp-task union projection
# the async-processes tray reads (live refresh rides the existing per-session SSE
# channel, no new route for that half).
# 173 -> 190 (feat/document-artifacts merge): +17 document manifest/content, rendition, immutable review,
# working-copy, native-comment, and optional embedded-editor routes owned by
# routes/documents.py and composed through routes/artifact_workspace.py.
# 190 -> 191 (#1211): +1 POST /v1/providers/models/refresh, owned by the new
# routes/provider_models_refresh.py (registered alongside routes/providers.py,
# not inline in app.py).
# 191 -> 193 (feat/flowcept-provenance): +2 provider-neutral provenance read
# routes owned by routes/provenance.py.
# 193 -> 205 (codex rework landing): +12 routes, all in concern modules: A2UI
# surface/message/action (3), artifact table preview (1), blueprint file write
# (1), context preferences (2), relay configuration (2), session defaults (2),
# and workspace grant removal (1). No route is registered inline in app.py.
# 205 -> 231 (PR #1278 re-land): +26 pairs across the three composer lanes, all
# registered by composer_runtime.register_composer_routes from their own concern
# modules (nothing inline in app.py). +16 routes/resources.py (the immutable
# workspace resource service: CRUD, resumable content PUT/HEAD/GET, preview,
# search, structure, derivatives, reprocess and processing-cancel), +9
# routes/message_intents.py (pending-steer list/cancel and the queued-message
# list/create/patch/delete/reorder/promote surface), +1
# routes/provider_catalog.py (GET /v1/provider-catalog). Counts are pairs, not
# paths: Starlette registers HEAD alongside every GET.
#
# +1 for GET /v1/questions -- the unscoped attention lane's ask-user half,
# registered by routes/permissions.py beside the unscoped GET /v1/permissions it
# mirrors (measured: this app's GET routes contribute one method pair each).
# +4 method pairs for the structured-reference search and normalized child-
# interaction projection/response routes registered by routes/references.py and
# routes/interactions.py.
# -1 (AF1 F10): the day-one ``/interactions/{id}/response`` alias was deleted;
# ``/respond`` is the one door into the normalized interaction responder.
# +1 session/call/block-scoped presentation-content GET, owned by routes/messages.py.
# +1 read-only session work/history GET, owned by routes/schedules.py.
# +2 A2UI catalog discovery GETs (installed + session-scoped), owned by
# gact/a2ui_catalogs/routes/a2ui_catalogs.py and registered from routes/a2ui.py
# (docs/design/a2ui-compat-campaign-2026-09.md S2).
# +1 POST /v1/desktop/shutdown, the desktop-managed lifecycle control
# registered by routes/lifecycle.py::register_lifecycle_routes.
# 242 -> 244 (desktop protected-execution setup): +2 routes owned by the new
# routes/sandbox_setup.py â€” GET /v1/system/sandbox (the `sandbox` doctor row
# alone) and POST /v1/system/sandbox/setup (the desktop "Set up protected
# execution" button, running the same clio sandbox setup provisioning flow).
# 244 -> 246 (A4: read-only marketplace update check): +2 GET routes owned by
# the new routes/blueprint_updates.py â€” GET
# /v1/agent-blueprints/sources/updates (every registered source) and GET
# /v1/agent-blueprints/sources/{source_id}/updates (one source), registered
# ahead of the greedy blueprint {id:path} catch-all.
# 246 -> 262 (CLIO-owned infrastructure): +16 HTTP method pairs for targets,
# reusable transports, durable service operations, external connections, and
# lifecycle inspection. The WebSocket transport attachment is not an HTTP pair.
# Develop adds A2UI catalog discovery and its session capability route on top
# of the release's 262 method pairs.
# 265 -> 266: POST /v1/providers/{provider_id}/install (Claude Code runtime
# support install, now owned by routes/provider_catalog_routes.py) landed in
# e0c66ff5 on the release line without a recount; measured by diffing the
# registered (method, path) set of develop@01a789dd against the merged tree.
# 266 -> 267: GET /v1/system/latest-release (the server-side release manifest
# read the web and desktop version check use), in routes/latest_release.py.
# 267 -> 272 (feat/local-servers): +5 saved local/self-hosted server routes
# (GET/POST /v1/providers/servers, PATCH/DELETE .../{id}, POST .../{id}/check),
# owned by routes/local_servers.py and registered from provider_catalog_routes.
# 272 -> 275: provider SDK components (GET ./components, POST+GET ./components/update),
# owned by routes/provider_components.py, registered from provider_catalog_routes.
# 275 -> 276: GET /v1/desktop/attach (token-enforcement check for an attaching desktop),
# owned by routes/lifecycle.py.
# 276 -> 277: GET /v1/sessions/{sid}/references/resolve (A2UI media/artifact reference
# resolution for remote CLIO), owned by routes/artifacts.py.
# 277 -> 278: GET /v1/spotter/availability (can SPOTTER review be armed here, and why
# not), owned by gact/spotter_availability.py, registered from routes/session_defaults.py.
# 278 -> 279: POST /v1/sessions/{sid}/side-sessions (open a read-only aside with the session's
# context), owned by routes/side_sessions.py, registered from routes/sessions.py.
# 279 -> 281: GET /v1/providers/support/restores + POST /v1/providers/support/restore (the
# restore of provider support a runtime change removed), owned by routes/provider_support.py.
# 281 -> 282: POST /v1/artifacts/{id}/table-query (bounded filter/aggregate/downsample
# over CSV/Parquet artifacts for charts), owned by routes/artifact_table_query.py,
# registered from routes/artifact_extensions.py.
# 282 -> 281: POST /v1/sessions/{sid}/context/compact deleted (Phase 11b): compaction is
# ONE operation, POST /v1/sessions/{sid}/compact?scope= (routes/sessions.py).
# 281 -> 282: GET /v1/sessions/{sid}/variant-runs (a session's BestOfN / Refine runs,
# served from clio-core; Phase 9), owned by routes/variant_runs.py, registered from
# routes/context.py.
# 282 -> 283: POST /v1/server/shutdown (graceful stop of a server clio_agent.serve
# spawned; same bearer contract as the desktop route), owned by routes/lifecycle.py.
# 283 -> 284: POST /v1/artifacts/{id}/table-export (CSV/JSON/Parquet download of
# the current view or full dataset), owned by routes/artifact_table_export.py.
# 284 -> 285: POST /v1/artifacts/{id}/raster-query (bounded raster read and
# resampling), owned by routes/artifact_raster_query.py.
# 285 -> 286: Desktop-owned remote launch shutdown endpoint.
# 286 -> 287: POST /v1/workspaces/{wid}/warmup prepares the draft workspace fleet
# without a saved session, owned by routes/workspace_warmup.py.
# 287 -> 289: attention availability and message selection routes.
# 289 -> 293: host storage read/update, path inspection and durable inventory.
# 293 -> 309: connected sources, transfers/reviews, folder uploads, references and trusted sign-in.
# 309 -> 314: registry discovery, host model inventory/acquisition/cancel/retry.
# 314 -> 318: authoring state, draft read, publish and explicit Reload alias.
# 318 -> 319: bidirectional revision-bound attention lookup.
# 319 -> 325: independent provenance connection, verification and restart-bound activation.
# 325 -> 326: marketplace configuration save, separate from runtime Reload.
# 326 -> 327: durable connected-CLIO marketplace operation history.
# 327 -> 328: exact transcript content references for attention selection.
# 328 -> 329: revision-bound A2UI image/structured content selection.
# 329 -> 346 (beta-3 document integration): +17 document manifest/rendition,
# review, working-copy and editor method pairs, all owned by routes/documents.py.
# The integration inherited the infrastructure fingerprint without this surface.
# 346 -> 348: GET/PATCH /v1/settings/runtime, owned by routes/runtime_settings.py
# and composed through the existing Settings route registrar.
# 348 -> 352 (campaign integration): visual export POST, bounded capture GET,
# prepare-download POST and one-use download GET, owned by routes/session_export.py.
# 352 -> 355: dashboard list, pinned report and offline export, routes/dashboard_reports.py.
# 355 -> 356: bounded renderer feedback/capture bridge, routes/a2ui_visual.py.
# 356 -> 359: shared task listing, controls and input, routes/async_processes.py.
# 359 -> 369: search backend GET, query POST, engine-keys PUT/DELETE (routes/search.py);
# operation events/log GET (routes/infrastructure_operations.py); model job log GET
# and service context-sizing POST (routes/infrastructure.py); provider working-context
# GET/PUT (routes/working_context.py).
# 369 -> 372: response feedback GET, PUT and DELETE for an assistant message.
# 372 -> 376: source-scoped knowledge snapshot/open and Sync status/action routes,
# owned by routes/knowledge.py and registered from routes/connected_storage.py.
# Shared Tasks and compatibility routes contributed two pairs above the common
# 403-route base. Develop independently adds Endpoint edit PATCH and uncaptured
# metadata browse POST in routes/storage_ndp_endpoints.py; retain both additions.
# 408 -> 382 (plugins, Agent SDK and flows; docs/design/sdk/removal-manifest.md): the
# agent-blueprint, expert-pack, user-agent CRUD and blueprint update/source routes are
# deleted, replaced by routes/plugins.py (plugins, marketplaces, agents, user agents,
# the session's pinned agent) and the task flow run view. 382 -> 383: a plugin's review
# (GET /v1/plugins/{name}/review), read before running its flows. 383 -> 385: GET
# /v1/mcp/configuration (+1, landed without a bump), GET /v1/fleet and PATCH
# /v1/fleet/accounts/{account} (+2, the model fleet), and the agent writing files itself:
# POST /diffs/apply and /diffs/reject are deleted and POST /diffs/revert (Undo) added (-1).
# 385 -> 405: long-term memory (routes/memory_documents.py, memory_transfer.py,
# memory_switches.py) adds 20; transcript recall moved to /v1/session-recall/* with no
# change in count.
# 405 -> 407: SPOTTER per-item attention view + its CSV export, POST
# /v1/sessions/{sid}/messages/{mid}/attention/items[/export], owned by gact/attention/routes.py.
# 407 -> 420: #1854 added 13 without a bump -- plugins local/upload/export/inspect,
# extensions MCP registry, model search page, MCP sign-in start/status/complete/cancel and
# authorization delete, memory creation runs and memory documents POST.
# 420 -> 421: GET /v1/sessions/{sid}/science-log. 421 -> 422: POST
# /v1/studies/{study}/table-query, the live study sources views read (Addendum B).
# 422 -> 423: POST /v1/sessions/{sid}/mcp/{namespace}/reconnect, conversation MCP preparation.
# 423 -> 424: GET /v1/plugins/local, private local folders and saved agent definitions.
# 424 -> 431: the HDF5 viewer's h5grove data route (#1834), routes/workspace_h5grove.py:
# GET+HEAD on its root plus GET meta, attr, data, stats and paths.
# 431 -> 432: PUT /v1/sessions/{sid}/plan, the person's plan edit from the Work rail
# (routes/schedules.py, with GET /v1/sessions/{sid}/work).
# 432 -> 435: the plugin tools page (TD54), routes/tool_settings.py: GET and PUT
# /v1/settings/tools and POST /v1/settings/tools/rules/remove.
# 435 -> 439: the in-app browser, gact/browser/live.py: GET and POST
# /v1/sessions/{sid}/browser/pages, POST .../pages/{page_id}/allow-host and
# POST .../pages/{page_id}/trust-certificate (the live view is a WebSocket route).
# 439 -> 431: the embedded ONLYOFFICE and Collabora editors are deleted (comments ledger
# FB4): editor health, editor sessions, ONLYOFFICE content and callback, and Collabora
# WOPI file info and contents, GET and POST each.
# 431 -> 437: comment sessions (comments plan Phase 3), routes/comments.py: GET and POST
# /v1/workspaces/{wid}/comment-targets, GET /v1/artifacts/{id}/threads, PUT
# .../comment-drafts, POST /v1/sessions/{sid}/comment-sessions and GET
# /v1/document-threads/{id}/crop.
# 437 -> 435: the UI moved onto comment sessions, so GET /v1/artifacts/{id}/reviews and
# POST /v1/sessions/{sid}/artifact-reviews are deleted (comments plan Phase 4).
# 435 -> 434: GET /v1/html-renderer is deleted; HTML files open in the shared browser.
# 434 -> 436: the LaTeX workspace (LaTeX plan), routes/latex.py: GET
# /v1/artifacts/{id}/latex and GET /v1/artifacts/{id}/latex/locate.
# 436 -> 439: streams and live sources (taskable run_code plan): GET /v1/streams/{id},
# /v1/artifacts/{id}/table-query by latest, and the stream watch route.
# 439 -> 440: streams in clio-core (CT44), routes/streams.py: POST
# /v1/streams/{id}/table-query is deleted; GET /v1/streams/{id}/content and GET
# /v1/streams/{id}/entries/{seq} read the entries as stored.
# 440 -> 438: an agent's MCP prompts are commands over its own connection (direct
# summoning plan), so GET /v1/mcp/servers/{sid}/prompts and POST .../prompts/get go.
# 438 -> 439: GET /v1/sessions/{sid}/summon-targets (routes/commands.py), for @ summons.
# 439 -> 438: develop merged in. POST /v1/sessions/{sid}/spotter/quarantine/lift
# (#1927), a person's way out of a SPOTTER quarantine, adds one; the per-item attention
# view and its CSV export (POST /v1/sessions/{sid}/messages/{mid}/attention/items[/export])
# are removed, two: a person selects the part of the answer they want.
# 438 -> 439: POST /v1/sessions/{sid}/move (routes/session_move.py) moves a conversation
# to another workspace.
# 439 -> 441: provider support installs run as background jobs (b9f393d0c): GET
# /v1/providers/{provider_id}/install (routes/provider_catalog_routes.py) and GET
# /v1/providers/support/installs (routes/provider_support.py).
# 441 -> 443: host folder attachments (routes/resources.py): POST
# /v1/workspaces/{workspace_id}/folder-attachments (#2175) attaches a host folder in place
# or as a full copy; GET /v1/folder-attachments/locality (#2177) tells a client whether it
# runs on CLIO's computer.
# 443 -> 447: built-in web search (routes/search.py) replaced GET /v1/search/backend, POST
# /v1/search/query and PUT/DELETE /v1/search/engine-keys/{engine} with GET/PATCH
# /v1/search/providers, PUT/DELETE /v1/search/providers/{source}/key, POST
# /v1/search/openalex-key and the search-service POST /v1/search, POST /v1/fetch, GET /v1/limits.
# 447 -> 455: connectors (routes/connectors.py, mcp-apps-surfaces-plan CN1 to CN12): GET
# /v1/connectors, POST /v1/connectors, GET and DELETE /v1/connectors/{id}, GET .../logo,
# PUT .../values, POST .../enable and POST .../disable.
# 455 -> 471: MCP Apps surfaces, all under /v1/sessions/{sid}/mcp-apps/ in owner modules:
# PUT {app_id}/display-mode, POST {app_id}/downloads, PUT {app_id}/pin (mcp_app_routes.py);
# GET {app_id}/live, POST reopen (mcp_app_calls.py); PUT {app_id}/app-tools, POST
# {app_id}/app-tool-results/{call_id} (mcp_app_tool_routes.py); the service proxy
# {app_id}/service/{data_ref} GET and HEAD, and .../{path:path} GET, HEAD, POST, PUT, PATCH,
# DELETE and OPTIONS (mcp_app_service_proxy.py).
# 471 -> 473: looking at a view (gact/mcp_app_look_routes.py, CM1): PUT
# {app_id}/shown and POST {app_id}/looks/{call_id}.
# 478 -> 480: client-rendered file views (gact/file_view_routes.py, FV-D3): PUT
# /v1/sessions/{sid}/file-views/{view_id} and POST .../{view_id}/looks/{call_id}.
# 480 -> 481: what a stop reaches (routes/sessions.py, docs/design/stop-and-restart.md): GET /v1/sessions/{sid}/stop-scope.
# 481 -> 484: GET, PUT and DELETE /v1/plugins/offer-list, the person's choice of the plugins
# the agent may offer (a8e4dca76, routes/offer_list.py, registered from routes/connectors.py);
# merged with #2364 without a recount.
# 484 -> 486: Report a problem (routes/problem_report.py, registered with the release check
# from routes/system_support.py): GET /v1/system/problem-report and .../download.
# 486 -> 490: running agents and flows from Python: GET /v1/sessions/{sid}/usage
# (routes/session_usage.py, from routes/session_creation.py) and the attached-client
# count, POST/GET /v1/server/clients and DELETE .../{client_id} (gact/attached_clients.py,
# from routes/lifecycle.py).
# 490 -> 494: plugin tabs (routes/plugin_tabs.py, docs/design/host-semantics-contract.md):
# GET /v1/sessions/{sid}/plugin-tabs and POST .../plugin-tabs/{plugin}/{tab}/open, .../close
# and .../actions.
# 494 -> 498: plugin pages, a plugin's entry in the primary navigation
# (routes/plugin_pages.py): GET /v1/plugin-pages and POST
# /v1/plugin-pages/{plugin}/{page}/open, .../close and .../actions.
# 498 -> 499: GET /v1/plugin-pages/{plugin}/{page}/status, the steps of a page's
# latest open (routes/plugin_pages.py, gact/plugin_page_startup.py).
# 499 -> 502: grids as maps and sections (routes/artifact_grid_views.py, 57760bcda):
# GET /v1/artifacts/{artifact_id}/tiles/{z}/{x}/{y}.png, GET .../grid-info and
# POST .../section-query.
# 502 -> 504: a moved run_code script (routes/foreground_scripts.py, #2394):
# GET /v1/sessions/{sid}/scripts/foreground and POST .../foreground/background.
# 504 -> 507: GET /v1/sessions/{sid}/plugin-assets/{plugin}/{path} (the guide's bundled
# screenshots, routes/artifact_references.py) and GET and POST /v1/plugins/local/publish
# (publishing the private marketplace to GitHub, routes/extensions.py).
# 507 -> 509: tool bodies and media by reference (routes/messages.py, gact/tool_bodies.py):
# GET /v1/sessions/{sid}/tools and GET /v1/sessions/{sid}/tools/{call_id}/media/{block_id}.
# 509 -> 517: routes merged from the relay/compute branches without a recount: GET
# /v1/relays/quit and POST /v1/relays/shutdown (74611e291, routes/relays.py); GET and DELETE
# /v1/sessions/{sid}/mcp-apps/pending/{pid} (3231c9935, gact/view_pending.py); POST
# .../mcp/{namespace}/resources/read and PUT .../resources/watch (a0ef466a1,
# routes/server_resources.py); DELETE /v1/connectors/{connector_id}/outside-sandbox
# (4573ffdd9, routes/connectors.py); POST /v1/plugins/marketplaces/default/retry
# (50bf9bdda, routes/plugins.py).
EXPECTED_ROUTE_METHOD_PAIRS = 517

# app.py is build_app + lifecycle + re-export shims only. The ceiling is
# the current size (~2892 lines) plus ~300 lines of headroom so ordinary
# edits don't trip it, while a wholesale re-bloat (a route cluster moving
# back in) does. Lower this as app.py shrinks further; never raise it to
# absorb code that belongs in a sibling module.
APP_PY_LINE_BUDGET = 3300

_GACT_DIR = Path(gact_app.__file__).resolve().parent


def _gact_modules_excluding_app() -> list[Path]:
    """Every ``*.py`` under ``src/clio_agent/gact/`` (recursively) except
    ``app.py`` itself and ``__init__.py`` package markers."""

    return sorted(p for p in _GACT_DIR.rglob("*.py") if p.name not in {"app.py", "__init__.py"})


def test_build_app_registers_expected_route_count() -> None:
    """ROUTE-COUNT INVARIANT.

    All HTTP routes live in ``gact/routes/<concern>.py`` and are wired by
    ``register_<concern>_routes(app, deps)``. The total (route, method)
    pair count is therefore a fingerprint of the whole surface. If this
    drifts unexpectedly, either a route was added/removed (update the
    constant with intent) or â€” the regression we guard against â€” a route
    was registered inline in ``app.py`` rather than in a routes module.
    """

    from starlette.routing import Route  # noqa: PLC0415

    app = build_app()
    route_pairs = [
        (route.path, method)
        for route in app.routes
        if isinstance(route, Route)
        for method in route.methods or ()
    ]
    assert len(set(route_pairs)) == len(route_pairs), "duplicate (route, method) registrations"
    assert {
        ("/v1/sessions/{sid}/agent-controls/{handle}/{action}", "POST"),
        ("/v1/sessions/{sid}/tasks/mailbox", "GET"),
        ("/v1/sessions/{sid}/tasks/wait", "POST"),
        ("/v1/sessions/{sid}/tasks/cancel", "POST"),
        ("/v1/sessions/{sid}/questions/{handle}", "GET"),
        ("/v1/sessions/{sid}/pending-steers", "GET"),
        ("/v1/sessions/{sid}/pending-steers/{message_id}", "DELETE"),
        ("/v1/sessions/{sid}/message-state", "GET"),
        ("/v1/workspaces/{wid}/sources/{source_id}/operations/{handle}/cancel", "POST"),
        ("/v1/sessions/{sid}/legacy-transcript", "GET"),
        ("/v1/sessions/{sid}/stop-scope", "GET"),
    } <= set(route_pairs)
    assert ("/v1/infrastructure/models/details", "GET") in route_pairs
    assert ("/v1/html-renderer", "GET") not in route_pairs
    assert ("/v1/infrastructure/targets/{target_id}/models/{job_id}/remove", "POST") in route_pairs
    assert ("/v1/workspaces/{wid}/ndp-endpoints/{identifier}/request", "POST") in route_pairs
    assert ("/v1/workspaces/{wid}/ndp-endpoints/{identifier}", "PATCH") in route_pairs
    assert ("/v1/workspaces/{wid}/ndp-endpoints/{identifier}/browse", "POST") in route_pairs
    assert ("/v1/storage/ssh/profiles", "GET") in route_pairs
    assert ("/v1/plugins/local", "GET") in route_pairs
    pairs = len(route_pairs)

    assert pairs == EXPECTED_ROUTE_METHOD_PAIRS, (
        f"build_app() registered {pairs} (route, method) pairs, expected "
        f"{EXPECTED_ROUTE_METHOD_PAIRS}. If you intentionally added/removed a "
        "route, update EXPECTED_ROUTE_METHOD_PAIRS. If you did NOT touch routes, "
        "a route may have been wired inline in app.py instead of in a "
        "gact/routes/<concern>.py module â€” move it back."
    )


def test_no_gact_module_imports_app_at_module_top_level() -> None:
    """NO-CYCLE INVARIANT.

    ``app.py`` imports from every sibling module to assemble the app, so a
    sibling that imports ``clio_agent.gact.app`` at module-load time would
    create an import cycle and break ``build_app`` (or force fragile import
    ordering). The decomposition keeps such back-references *lazy* â€” inside
    function bodies, where they run only at call time â€” to preserve the
    ``from clio_agent.gact.app import <name>`` re-export shims without a
    cycle.

    This walks only TOP-LEVEL and CLASS-BODY ``Import``/``ImportFrom``
    nodes (function-body imports are intentionally allowed) and asserts
    none target ``clio_agent.gact.app``.
    """

    def _violations_in(node_body: list[ast.stmt], path: Path) -> list[str]:
        found: list[str] = []
        for node in node_body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "clio_agent.gact.app" or alias.name.startswith(
                        "clio_agent.gact.app."
                    ):
                        found.append(f"{path}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "clio_agent.gact.app" or module.startswith("clio_agent.gact.app."):
                    found.append(f"{path}:{node.lineno}: from {module} import ...")
            elif isinstance(node, ast.ClassDef):
                # class bodies execute at import time too â€” check them.
                found.extend(_violations_in(node.body, path))
        return found

    violations: list[str] = []
    for path in _gact_modules_excluding_app():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        violations.extend(_violations_in(tree.body, path))

    assert not violations, (
        "Module-top-level/class-body imports of clio_agent.gact.app create an "
        "import cycle. Move these inside the function bodies that need them "
        "(lazy import, '# noqa: PLC0415'):\n" + "\n".join(violations)
    )


def test_app_py_stays_within_line_budget() -> None:
    """APP.PY BUDGET INVARIANT.

    After #714, ``app.py`` is build_app + lifecycle + re-export shims. A
    line budget (current size + ~300 headroom) ensures a future change
    can't silently move a route cluster / engine back into app.py and
    re-create the monolith. If you legitimately shrink app.py further,
    lower APP_PY_LINE_BUDGET to keep the ratchet tight.
    """

    app_py = _GACT_DIR / "app.py"
    line_count = len(app_py.read_text(encoding="utf-8").splitlines())

    assert line_count <= APP_PY_LINE_BUDGET, (
        f"app.py has {line_count} lines, over the {APP_PY_LINE_BUDGET} budget. "
        "Code that belongs in a gact/routes/<concern>.py or a sibling engine "
        "module (turn.py, delegation.py, streaming.py, ...) may have crept back "
        "into app.py â€” extract it instead of raising the budget."
    )


def test_semantic_event_funnel_has_single_source() -> None:
    """FUNNEL SINGLE-SOURCE INVARIANT.

    ``_emit_semantic_event`` is THE funnel every semantic event flows
    through (ARC record -> trace + SSE + hooks). It is defined exactly
    once, in ``gact/runtime/globals.py``; ``app.py`` only re-exports it so
    legacy ``from clio_agent.gact.app import _emit_semantic_event`` callers
    keep working. A second definition (e.g. someone re-adds a copy in
    app.py) would fork the highway and silently drop events on whichever
    path a given caller imported. The identity check below makes that
    impossible: both names must be the SAME object.
    """

    assert gact_app._emit_semantic_event is gact_globals._emit_semantic_event, (
        "clio_agent.gact.app._emit_semantic_event must be the SAME object as "
        "clio_agent.gact.runtime.globals._emit_semantic_event (a re-export, not "
        "a second definition). A forked funnel splits the semantic-event "
        "highway and silently drops events."
    )
