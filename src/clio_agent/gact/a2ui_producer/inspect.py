"""Read current surfaces for corrections and follow-ups about selected items."""

from __future__ import annotations

import json
from typing import Any

from clio_agent.gact.a2ui_producer import _common
from clio_agent.gact.a2ui_producer._data_reference import _TABULAR_COMPONENTS
from clio_agent.gact.a2ui_producer._refusal import refusal
from clio_agent.gact.agents.tool_instrumentation import native_tool

MAX_DEFINITION_CHARS = 100_000


def _selection_notice(components: list[dict[str, Any]]) -> str | None:
    """Report only when no selection path links distinct tabular artifacts."""
    artifacts: set[str] = set()
    path_sources: dict[str, str] = {}
    for component in components:
        if component.get("component") not in _TABULAR_COMPONENTS:
            continue
        uri = component.get("dataUri")
        if not isinstance(uri, str) or not uri.startswith("artifact://"):
            continue
        artifacts.add(uri)
        selection = component.get("selection")
        path = selection.get("path") if isinstance(selection, dict) else None
        if isinstance(path, str) and path and component.get("selectionField"):
            if path_sources.setdefault(path, uri) != uri:
                return None
    if len(artifacts) < 2:
        return None
    return (
        "These views use different artifacts without a shared selection path. "
        "If they show the same entities, bind selection to the same /selection/<key> "
        "path and set selectionField to each view's entity column. "
        "Independent views need no change."
    )


def build_inspect_a2ui_surface_tool() -> Any:
    """Build the read-only, session-scoped surface inspection tool."""

    def inspect_a2ui_surface(surface_id: str = "", artifact_id: str = "") -> dict[str, Any]:
        """Find an existing inline view or widget for a correction or follow-up.

        With no id, list this conversation's live surfaces.
        With an id, read components, data-model updates and declared bindings.
        artifact_id inspects a pinned saved dashboard version instead.
        Fresh viewers report camera, active tabs, bound values and readiness.
        Use expected revisions when updating; capture_a2ui_surface returns
        the real rendered pixels for visual investigation and review.
        """

        resolved = _common.active_app_and_session()
        if isinstance(resolved, dict):
            return resolved
        app, session_id = resolved
        requested_id = surface_id.strip()
        surface: Any = None
        inspection: dict[str, Any] = {}
        if artifact_id:
            from types import SimpleNamespace

            from clio_agent.gact.dashboard_reports import read_dashboard_report

            try:
                saved = read_dashboard_report(app, session_id, artifact_id)
                inspection = {
                    "artifact": {
                        "artifact_id": artifact_id,
                        "report_id": saved["id"],
                        "definition_path": saved["definition_path"],
                        "title": saved["title"],
                    }
                }
                surface = SimpleNamespace(**saved["surface"])
                requested_id = surface.id
            except ValueError as exc:
                return refusal("a2ui_capture_artifact_unavailable", detail=str(exc))
        if requested_id:
            diverged = False
            if not artifact_id:
                view = _common.active_surface_view(app, session_id)
                surface = view.existing(app, session_id, requested_id)
                diverged = view.is_diverged(app, session_id, requested_id)
            if surface is None or surface.state == "deleted":
                return refusal(
                    "a2ui_surface_not_found", detail=f"A2UI surface not found: {requested_id}"
                )
            components = _common.current_surface_components(surface)
            inspection.update(surface_id=surface.id, revision=surface.revision)
            notice = _selection_notice(components)
            if notice:
                inspection["selection_notice"] = notice
            data_model_messages = [
                message for message in surface.messages if "updateDataModel" in message
            ]
            definition = {"components": components, "data_model_messages": data_model_messages}
            if len(json.dumps(definition, ensure_ascii=False)) > MAX_DEFINITION_CHARS:
                return {
                    **inspection,
                    "component_count": len(components),
                    "definition_too_large": True,
                    "detail": "This definition is too large to return through a tool result.",
                }
            available_viewers = [
                row
                for row in app.state.a2ui_visual.viewers(session_id, requested_id)
                if row["artifact_id"] == artifact_id
            ]
            viewers: list[dict[str, Any]] = []
            viewer_chars = 0
            for row in available_viewers:
                size = len(json.dumps(row, ensure_ascii=False))
                if len(viewers) >= 4 or viewer_chars + size > 70_000:
                    continue
                viewers.append(row)
                viewer_chars += size
            return {
                **inspection,
                "catalog_id": surface.catalog_id,
                "artifact_id": artifact_id,
                "viewers": viewers,
                "capture_targets": [
                    {
                        "surface_id": surface.id,
                        "expected_revision": surface.revision,
                        "artifact_id": artifact_id,
                        "viewer_id": row["viewer_id"],
                        **(
                            {"expected_view_revision": row["view_revision"]} if row["ready"] else {}
                        ),
                    }
                    for row in viewers
                    if row["visible"] and row["revision"] == surface.revision and not diverged
                ],
                "viewers_omitted": len(available_viewers) - len(viewers),
                "controls": declared_controls(app, surface.catalog_id, components),
                **definition,
            }

        surfaces = _common.active_surface_view(app, session_id).list_live(app, session_id)
        summaries: list[dict[str, Any]] = []
        for surface in surfaces[-32:]:
            components = _common.current_surface_components(surface)
            named = next((item for item in components if item.get("title")), None)
            content = next((item for item in components if item.get("component") != "Column"), None)
            summaries.append(
                {
                    "surface_id": surface.id,
                    "revision": surface.revision,
                    "title": named.get("title") if named else "",
                    "component": content.get("component") if content else "",
                }
            )
        return {"surfaces": summaries, "total": len(surfaces), "truncated": len(surfaces) > 32}

    return native_tool(
        inspect_a2ui_surface,
        name="inspect_a2ui_surface",
        title="Inspect widget",
        domain="surfaces",
        presentation="surface_inspection",
        read_only=True,
        desc=inspect_a2ui_surface.__doc__,
        args={
            "artifact_id": {
                "type": "string",
                "description": "Pinned saved dashboard version, or empty for live surfaces.",
            },
            "surface_id": {
                "type": "string",
                "description": "Existing id, or empty to list this session's surfaces.",
            },
        },
    )


__all__ = ["build_inspect_a2ui_surface_tool"]


def declared_controls(
    app: Any, catalog_id: str, components: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Expose real schema locations and bindings without inventing control paths."""
    entry = app.state.a2ui_catalogs.get(catalog_id)
    if entry is None:
        return []
    controls: list[dict[str, Any]] = []

    def walk(value: Any, prop: str, component: dict[str, Any]) -> None:
        if isinstance(value, dict) and set(value) == {"path"}:
            controls.append(
                {
                    "component_id": component["id"],
                    "property": prop,
                    "path": value["path"],
                    "owner": "data_model",
                    "schema": f"catalog.json#/components/{component['component']}",
                }
            )
        elif isinstance(value, dict):
            for key, item in value.items():
                walk(item, f"{prop}/{key}", component)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                walk(item, f"{prop}/{index}", component)

    for component in components:
        if component.get("component") not in entry.file["components"]:
            continue
        for key, item in component.items():
            walk(item, key, component)
    return controls
