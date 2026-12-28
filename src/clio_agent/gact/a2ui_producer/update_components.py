"""``update_a2ui_components`` — upsert components on an existing surface (S4)."""

from __future__ import annotations

from typing import Any, Optional

from clio_agent.gact.a2ui_producer import (
    _bound_files,
    _chart_spec,
    _common,
    _data_reference,
    _definition_artifact,
    _export,
    _mcp_app_reference,
)
from clio_agent.gact.a2ui_producer._presentation import surface_presentation
from clio_agent.gact.a2ui_producer._refusal import refusal
from clio_agent.gact.agents.tool_instrumentation import native_tool
from clio_agent.gact.protocol_v3 import A2UI_V091_WIRE


def build_update_a2ui_components_tool() -> Any:
    """Build the tool that upserts components on an existing live surface."""

    def update_a2ui_components(
        surface_id: str,
        components: Optional[list[dict[str, Any]]] = None,
        components_path: str = "",
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        """Replace one or more components on an existing inline view or widget.

        Inspect first and pass expected_revision to reject concurrent changes.
        Pass exactly one of components or components_path.
        Each entry replaces the complete component: include unchanged required
        properties such as data or dataUri. Omitted properties are removed.
        Load a2ui-catalog-<slug>; read the exact component schema as needed.
        Preserve source measurements when changing layout, encodings or labels.
        Use capture_a2ui_surface to inspect actual rendered pixels afterward.
        """

        resolved = _common.active_app_and_session()
        if isinstance(resolved, dict):
            return resolved
        app, session_id = resolved
        surface_id = surface_id.strip()
        view = _common.active_surface_view(app, session_id)
        existing = view.existing(app, session_id, surface_id)
        if existing is None or existing.state == "deleted":
            return refusal("a2ui_surface_not_found", detail=f"A2UI surface not found: {surface_id}")
        stale_error = view.check_expected_revision(
            surface_id, existing=existing, expected_revision=expected_revision
        )
        if stale_error is not None:
            return stale_error

        components_resolved = _common.resolve_components(
            app, session_id, components, components_path
        )
        if isinstance(components_resolved, dict):
            return components_resolved
        components = components_resolved

        exported = _export.export_workspace_paths(app, session_id, components)
        if isinstance(exported, dict):
            return exported
        components, export_report = exported
        bound = _bound_files.export_selection_rows(app, session_id, components)
        if isinstance(bound, dict):
            return bound
        if bound:
            export_report["exported_artifacts"] = [
                *export_report.get("exported_artifacts", []),
                *bound,
            ]

        source_notes: list[dict[str, str]] = []
        data_bindings: list[dict[str, Any]] = []
        data_reference_error = _data_reference.validate_component_data_references(
            app, components, source_notes, data_bindings
        )
        if data_reference_error is not None:
            return data_reference_error

        chart_spec_error = _chart_spec.validate_chart_components(components)
        if chart_spec_error is not None:
            return chart_spec_error
        app_error = _mcp_app_reference.validate_mcp_app_components(
            app, components, session_id=session_id
        )
        if app_error is not None:
            return app_error

        message = {
            "version": A2UI_V091_WIRE,
            "updateComponents": {"surfaceId": surface_id, "components": components},
        }
        outcome = view.apply_edit_messages(
            app,
            session_id,
            surface_id,
            [message],
            existing=existing,
            expected_revision=expected_revision,
            new_components=components,
        )
        if isinstance(outcome, dict):
            # A refused batch is never minted/overwritten (#1533 adversarial
            # review): nothing was applied, so the surface's definition
            # artifact keeps whatever it already recorded.
            if outcome.get("reason") == "a2ui_validation_failed":
                outcome = {
                    **outcome,
                    "hint": (
                        "Each updated entry replaces the complete component. Inspect the current "
                        "component and retain all required properties, including its unchanged "
                        "data or dataUri. Omitted properties are removed. "
                        + str(outcome.get("hint") or "")
                    ),
                }
            return outcome
        surface = outcome.surfaces[-1]

        # Mint AFTER apply succeeds, from the FULL merged component list --
        # this call may only upsert a SUBSET of a multi-component surface, so
        # the stored definition must be the whole live surface, never just
        # this call's own payload.
        merged_components = _common.merged_surface_components(existing, components)
        definition = _definition_artifact.mint_surface_definition_artifact(
            app, session_id, surface_id, merged_components
        )
        if "definition_artifact_id" not in definition:
            return definition

        result: dict[str, Any] = {
            "rendered": True,
            "created": False,
            "catalog_id": surface.catalog_id,
            "session_id": session_id,
            "surface_id": surface.id,
            "part_id": surface.part_id,
            "revision": surface.revision,
            "state": surface.state,
        }
        result.update(export_report)
        if source_notes:
            # Live study sources with no rows yet: their field names wait for the
            # first entries (Addendum B), so the agent knows they were not checked.
            result["study_sources_unchecked"] = source_notes
        if data_bindings:
            # Which views follow their source (live) and which show one version (pinned).
            result["data_bindings"] = data_bindings
        result.update(view.registry_fields(outcome))
        result.update(definition)
        return result

    return native_tool(
        update_a2ui_components,
        name="update_a2ui_components",
        bookkeeping=True,
        presentation=surface_presentation,
        desc=update_a2ui_components.__doc__,
        title="Update widget",
        domain="surfaces",
        args={
            "surface_id": {"type": "string", "description": "Existing live surface id."},
            "expected_revision": {
                "type": "integer",
                "description": "Inspected revision; a concurrent change rejects this update.",
            },
            "components": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "Component definitions to upsert on this surface. Exactly "
                    "one of components or components_path is required. A file "
                    "or media field (dataUri, url, uri, a compare's before/after) "
                    "may be a plain path inside this "
                    "session's workspace; it is exported to artifact:// "
                    "automatically before validation."
                ),
            },
            "components_path": {
                "type": "string",
                "description": (
                    "Workspace JSON file holding the components array, instead "
                    "of passing components inline."
                ),
            },
        },
    )


__all__ = ["build_update_a2ui_components_tool"]
