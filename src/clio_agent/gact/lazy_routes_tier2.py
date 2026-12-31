"""Per-prefix Tier-2 deferred route groups for :mod:`clio_agent.gact.lazy_routes`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI

ALL_TIER2_GROUPS: tuple[str, ...] = (
    "connected_storage",
    "plugins",
    "mcp",
    "a2ui",
    "composer",
    "artifacts",
    "catalog",
    "interactions",
    "tasks",
    "browser",
    "voice",
    "memory_context",
    "session_extras",
)

_TIER2_PREFIX_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (("/v1/mcp", "/v1/connectors", "/v1/plugins/offer-list"), "mcp"),
    (
        (
            "/v1/plugins",
            "/v1/plugin-pages",
            "/v1/views",
            "/v1/external-agents",
            "/v1/compute",
            "/v1/relays",
            "/v1/activity",
            "/v1/marketplace",
            "/v1/agents",
            "/v1/experts",
            "/v1/skills",
            "/v1/blueprints",
            "/v1/host",
            "/v1/extensions",
        ),
        "plugins",
    ),
    (("/v1/a2ui",), "a2ui"),
    (
        (
            "/v1/composer",
            "/v1/slash",
            "/v1/mentions",
            "/v1/snippets",
            "/v1/provider-catalog",
            "/v1/fleet",
            "/v1/folder-attachments",
        ),
        "composer",
    ),
    (
        ("/v1/artifacts", "/v1/documents", "/v1/document-", "/v1/streams", "/v1/transforms"),
        "artifacts",
    ),
    (("/v1/catalog", "/v1/commands", "/v1/tools"), "catalog"),
    (("/v1/permissions", "/v1/interactions", "/v1/policies"), "interactions"),
    (("/v1/tasks", "/v1/questions", "/v1/studies"), "tasks"),
    (("/v1/browser",), "browser"),
    (("/v1/voice",), "voice"),
    (
        ("/v1/memory", "/v1/context", "/v1/prompts", "/v1/trace", "/v1/provenance", "/v1/diffs"),
        "memory_context",
    ),
    (("/v1/connected-storage", "/v1/storage", "/v1/sources"), "connected_storage"),
    (
        (
            "/v1/schedules",
            "/v1/infrastructure",
            "/v1/sandbox",
            "/v1/system/sandbox",
            "/v1/dashboard",
            "/v1/policy",
            "/v1/auth",
            "/v1/telemetry",
            "/v1/otel",
            "/v1/org",
            "/v1/fetch",
            "/v1/limits",
            "/v1/runtime",
            "/v1/search",
            "/v1/session-export-downloads",
            "/v1/session-recall",
        ),
        "session_extras",
    ),
)


# ``/v1/workspaces/{wid}/<segment>`` routes owned by a deferred group rather than chat core.
_WORKSPACE_SUBPATH_GROUPS: dict[str, str] = {
    "artifacts": "artifacts",
    "comment-targets": "artifacts",
    "file-previews": "artifacts",
    "sources": "connected_storage",
    "ndp-endpoints": "connected_storage",
    "resources": "composer",
    "resource-deliveries": "composer",
    "folder-attachments": "composer",
    "memory": "memory_context",
    "views": "plugins",
}


# A deferred group's own segments under ``/v1/sessions/{sid}/``; the first that matches wins.
_SESSION_SUBPATH_GROUPS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("/source-ranges/", "/source-range-stats/"), "connected_storage"),
    (("/file-views/",), "mcp"),
    (("/shown/",), "plugins"),
    (
        ("/comment-sessions", "/plugin-assets/", "/references/", "/transforms", "/export/bundle"),
        "artifacts",
    ),
    (("/commands/", "/summon-targets"), "catalog"),
    (("/async-tasks/", "/scripts/"), "tasks"),
    (("/attention", "/variant-runs"), "memory_context"),
    (("/session-recall/",), "session_extras"),
)


def workspace_tier2_group(path: str) -> str | None:
    """Return the deferred group owning a ``/v1/workspaces/{wid}/...`` path, if any."""
    parts = path.split("/")
    # ["", "v1", "workspaces", wid, segment, ...]
    if len(parts) < 5 or parts[1] != "v1" or parts[2] != "workspaces":
        return None
    return _WORKSPACE_SUBPATH_GROUPS.get(parts[4])


def tier2_groups_for_path(path: str) -> tuple[str, ...]:
    """Return the specific Tier-2 group(s) owning ``path``, or ``()`` when none is known."""
    if path.startswith("/v1/auth/subjects"):
        return ("connected_storage", "session_extras")
    workspace_group = workspace_tier2_group(path)
    if workspace_group is not None:
        return (workspace_group,)
    for prefixes, group in _TIER2_PREFIX_MAP:
        if path.startswith(prefixes):
            return (group,)
    if path.startswith("/v1/sessions/"):
        for segments, group in _SESSION_SUBPATH_GROUPS:
            if any(segment in path for segment in segments):
                return (group,)
    if (
        "/questions" in path
        or "/coordination-grants" in path
        or "/science-log" in path
        or "/data-sources" in path
        or "/tasks" in path
        or "/agent-tasks" in path
        or "/async-processes" in path
        or "/agent-controls" in path
    ):
        return ("tasks",)
    if "/browser" in path:
        return ("browser",)
    if any(m in path for m in ("/message-state", "/pending-steers", "/queued-messages")):
        return ("composer",)
    if "/artifacts" in path or "/documents" in path:
        return ("artifacts",)
    if "/plugin-tabs" in path or "/external-agent" in path or path.endswith("/agent"):
        return ("plugins",)
    if "/mcp/" in path and "/resources/" in path:
        return ("plugins",)
    if "/a2ui" in path:
        return ("a2ui",)
    if "/mcp" in path:
        return ("mcp",)
    if (
        path.endswith(("/work", "/plan"))
        or "/work/" in path
        or any(
            m in path
            for m in (
                "/export",
                "/fork",
                "/move",
                "/recall",
                "/retry",
                "/refresh",
                "/schedules",
                "/dashboards",
                "/attempts",
            )
        )
    ):
        return ("session_extras",)
    if any(
        m in path
        for m in (
            "/diffs",
            "/timeline",
            "/plugin-activity",
            "/trace",
            "/provenance",
            "/context",
            "/memory",
        )
    ):
        return ("memory_context",)
    if any(m in path for m in ("/permissions", "/interactions")):
        return ("interactions",)
    return ()


def mount_tier2_group(
    group: str,
    app: FastAPI,
    deps: Any,
    data_dir: Path,
) -> None:
    """Import and register one Tier-2 route group without loading unrelated groups."""
    if group == "connected_storage":
        from clio_agent.gact.routes.connected_storage import (  # noqa: PLC0415
            register_connected_storage_routes,
        )

        register_connected_storage_routes(app)
    elif group == "plugins":
        from clio_agent.gact import host_semantics_boot  # noqa: PLC0415
        from clio_agent.gact.routes.external_agents import (  # noqa: PLC0415
            register_external_agent_routes,
        )
        from clio_agent.gact.routes.plugins import register_plugin_routes  # noqa: PLC0415
        from clio_agent.gact.views.routes import register_view_routes  # noqa: PLC0415

        host_semantics_boot.install(app)  # HS1 server surfaces, HS3 plugin tab routes
        register_plugin_routes(app, deps)
        register_view_routes(app)
        register_external_agent_routes(app, deps)
    elif group == "mcp":
        from clio_agent.gact.mcp_apps import (  # noqa: PLC0415
            install_mcp_app_runtime,
            register_mcp_app_routes,
        )
        from clio_agent.gact.routes.mcp import register_mcp_routes  # noqa: PLC0415

        install_mcp_app_runtime(app)
        register_mcp_routes(app, deps)
        register_mcp_app_routes(app, deps)
    elif group == "a2ui":
        from clio_agent.gact.routes.a2ui import register_a2ui_routes  # noqa: PLC0415

        register_a2ui_routes(app, deps)
    elif group == "composer":
        from clio_agent.gact import composer_runtime  # noqa: PLC0415

        composer_runtime.register_composer_routes(app, deps)
    elif group == "artifacts":
        from clio_agent.gact.routes import artifact_workspace  # noqa: PLC0415

        artifact_workspace.register_artifact_workspace_routes(app, deps)
    elif group == "catalog":
        from clio_agent.gact.routes.catalog import register_catalog_routes  # noqa: PLC0415
        from clio_agent.gact.routes.commands import register_command_routes  # noqa: PLC0415

        register_catalog_routes(app, deps)
        register_command_routes(app, deps)
    elif group == "interactions":
        from clio_agent.gact.routes.interactions import (  # noqa: PLC0415
            register_permission_and_interaction_routes,
        )

        register_permission_and_interaction_routes(app, deps)
    elif group == "tasks":
        from clio_agent.gact.routes.tasks import register_task_routes  # noqa: PLC0415

        register_task_routes(app)
    elif group == "browser":
        from clio_agent.gact.browser.live import register_browser_routes  # noqa: PLC0415

        register_browser_routes(app)
    elif group == "voice":
        from clio_agent.gact.routes.voice import register_voice_routes  # noqa: PLC0415

        register_voice_routes(app)
    elif group == "memory_context":
        from clio_agent.gact.routes.context import register_context_routes  # noqa: PLC0415
        from clio_agent.gact.routes.diffs import register_diffs_routes  # noqa: PLC0415
        from clio_agent.gact.routes.memory import register_memory_routes  # noqa: PLC0415
        from clio_agent.gact.routes.prompts import register_prompts_routes  # noqa: PLC0415
        from clio_agent.gact.routes.provenance import (  # noqa: PLC0415
            register_provenance_routes,
        )
        from clio_agent.gact.routes.trace import register_trace_routes  # noqa: PLC0415

        register_prompts_routes(app, deps)
        register_context_routes(app, deps)
        register_trace_routes(app, deps)
        register_provenance_routes(app, deps)
        register_diffs_routes(app, deps)
        register_memory_routes(app)
    elif group == "session_extras":
        from clio_agent.gact.routes.auth_delegations import (  # noqa: PLC0415
            register_auth_delegations_routes,
        )
        from clio_agent.gact.routes.auth_unified import (  # noqa: PLC0415
            register_auth_unified_routes,
        )
        from clio_agent.gact.routes.auth_vault import (  # noqa: PLC0415
            register_auth_vault_routes,
        )
        from clio_agent.gact.routes.dashboard_reports import (  # noqa: PLC0415
            register_dashboard_report_routes,
        )
        from clio_agent.gact.routes.infrastructure import (  # noqa: PLC0415
            register_infrastructure_routes,
        )
        from clio_agent.gact.routes.policy import register_policy_routes  # noqa: PLC0415

        register_auth_vault_routes(app)
        register_auth_delegations_routes(app)
        register_auth_unified_routes(app)
        from clio_agent.gact.routes.provider_models_refresh import (  # noqa: PLC0415
            register_provider_models_refresh_routes,
        )
        from clio_agent.gact.routes.sandbox_setup import (  # noqa: PLC0415
            register_sandbox_setup_routes,
        )
        from clio_agent.gact.routes.schedules import register_schedules_routes  # noqa: PLC0415
        from clio_agent.gact.routes.session_export import (  # noqa: PLC0415
            register_session_export_routes,
        )
        from clio_agent.gact.routes.session_fork import (  # noqa: PLC0415
            register_session_fork_route,
        )
        from clio_agent.gact.routes.session_move import (  # noqa: PLC0415
            register_session_move_route,
        )
        from clio_agent.gact.routes.session_recall import (  # noqa: PLC0415
            register_session_recall_routes,
        )
        from clio_agent.gact.routes.turn_retry import (  # noqa: PLC0415
            register_turn_retry_routes,
        )
        from clio_agent.hub.routes import register_hub_routes  # noqa: PLC0415
        from clio_agent.telemetry.routes import register_telemetry_routes  # noqa: PLC0415

        register_sandbox_setup_routes(app)
        register_policy_routes(app)
        register_telemetry_routes(app)
        register_hub_routes(app)
        register_session_export_routes(app)
        register_dashboard_report_routes(app)
        register_session_fork_route(app)
        register_session_move_route(app)
        register_turn_retry_routes(app, deps)
        register_session_recall_routes(app, deps)
        register_schedules_routes(app, deps)
        register_infrastructure_routes(app, data_dir)
        register_provider_models_refresh_routes(app, deps)
