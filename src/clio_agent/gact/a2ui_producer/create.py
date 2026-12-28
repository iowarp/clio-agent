"""``create_a2ui_surface`` â€” create or revise a trusted A2UI surface (S4)."""

from __future__ import annotations

from typing import Any, Optional

from clio_agent.gact.a2ui_capability_selection import select_catalog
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
from clio_agent.gact.a2ui_producer._refusal import catalog_selection_refusal, refusal
from clio_agent.gact.agents.tool_instrumentation import native_tool
from clio_agent.gact.protocol_v3 import A2UI_V091_WIRE


def build_create_a2ui_surface_tool() -> Any:
    """Build the root-agent tool that creates or revises a trusted surface."""

    def create_a2ui_surface(
        surface_id: str,
        components: Optional[list[dict[str, Any]]] = None,
        components_path: str = "",
        data_model: Optional[dict[str, Any]] = None,
        catalog_id: str = "",
    ) -> dict[str, Any]:
        """Create or update an inline interactive view or widget in this conversation.

        Use focused views for evidence and drafts; retain units and identifiers.
        Find ``session_surface_ids``, call ``inspect_a2ui_surface``, then revise it in place.
        Pass exactly one of ``components`` or ``components_path``.
        Load ``a2ui-catalog-<slug>`` and inspect ``catalog.json#/components/<ExactComponentId>``.
        Connect every component to ``id=root``; use a layout for several views.
        The renderer supplies selection, zoom and export; controls do not create questions.
        Request decisions with ``ask_user(surface_id=..., answer_action=...)``.
        Questions link back here without moving tabs or controls.
        """

        resolved = _common.active_app_and_session()
        if isinstance(resolved, dict):
            return resolved
        app, session_id = resolved
        surface_id = surface_id.strip()

        components_resolved = _common.resolve_components(
            app, session_id, components, components_path
        )
        if isinstance(components_resolved, dict):
            return components_resolved
        components = components_resolved
        root_components = [c for c in components if c.get("id") == "root"]
        if len(root_components) != 1:
            return refusal(
                "a2ui_validation_failed",
                detail='A2UI surface components must contain exactly one id="root" component',
            )

        exported = _export.export_workspace_paths(app, session_id, components)
        if isinstance(exported, dict):
            return exported
        components, export_report = exported
        bound = _bound_files.export_selection_rows(app, session_id, components)
        if isinstance(bound, dict):
            return bound
        if data_model is not None:
            modelled = _bound_files.export_bound_values(
                app, session_id, components, "/", data_model
            )
            if isinstance(modelled, dict):
                return modelled
            data_model, more = modelled
            bound = [*bound, *more]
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

        view = _common.active_surface_view(app, session_id)
        existing = view.existing(app, session_id, surface_id)
        is_new = existing is None or existing.state == "deleted"
        if is_new:
            store_existing = app.state.a2ui_store.get(session_id, surface_id)
            if store_existing is not None and store_existing.state != "deleted":
                return refusal(
                    "a2ui_surface_id_retired",
                    detail=(
                        f"Surface id {surface_id!r} belongs to rolled-back history and cannot be "
                        "reused; choose a new surface_id."
                    ),
                )
        if not is_new:
            # Locked per surface: an existing surface's own catalog wins
            # regardless of what this call's catalog_id argument says.
            resolved_catalog_id = existing.catalog_id
        else:
            # A NEW surface always crosses the client-preference gate, even
            # with an explicit catalog_id: "preferred wins only when it is
            # itself in both the client-supported and the producible set"
            # (docs/gact/a2ui-binding.md) applies to every caller, not only
            # the empty-catalog_id default -- a caller that names a specific
            # catalog either gets exactly that one or a typed refusal, never
            # a silently substituted different one and never a bypass of
            # negotiation altogether.
            preferred = catalog_id.strip() or None
            selection = select_catalog(app, session_id, preferred=preferred)
            if not selection.ok:
                return catalog_selection_refusal(selection, preferred=preferred)
            resolved_catalog_id = selection.catalog_id or ""
            slots = _common.surface_reference_slots(app, session_id, resolved_catalog_id)
            if slots is not None:
                tree_error = _common.component_tree_error(components, slots)
                if tree_error is not None:
                    return refusal("a2ui_validation_failed", detail=tree_error)

        messages: list[dict[str, Any]] = []
        if is_new:
            messages.append(
                {
                    "version": A2UI_V091_WIRE,
                    "createSurface": {
                        "surfaceId": surface_id,
                        "catalogId": resolved_catalog_id,
                    },
                }
            )
        messages.append(
            {
                "version": A2UI_V091_WIRE,
                "updateComponents": {"surfaceId": surface_id, "components": components},
            }
        )
        if data_model is not None:
            messages.append(
                {
                    "version": A2UI_V091_WIRE,
                    "updateDataModel": {
                        "surfaceId": surface_id,
                        "path": "/",
                        "value": data_model,
                    },
                }
            )

        if is_new:
            outcome = _common.apply_messages(
                app, session_id, messages, catalog_id=resolved_catalog_id
            )
        else:
            outcome = view.apply_edit_messages(
                app,
                session_id,
                surface_id,
                messages,
                existing=existing,
                new_components=components,
                replace_data_model=data_model,
            )
        if isinstance(outcome, dict):
            # A refused batch is never minted/overwritten (#1533 adversarial
            # review): nothing was applied, so the surface's definition
            # artifact -- if it already had one -- is untouched.
            return outcome
        surface = outcome.surfaces[-1]

        # Mint AFTER apply succeeds, from the FULL merged component list (this
        # call may only have touched a subset of a multi-component surface):
        # a definition artifact only ever records a state the surface really
        # reached.
        merge_base = None if is_new else existing
        merged_components = _common.merged_surface_components(merge_base, components)
        definition = _definition_artifact.mint_surface_definition_artifact(
            app, session_id, surface_id, merged_components
        )
        if "definition_artifact_id" not in definition:
            return definition

        result: dict[str, Any] = {
            "rendered": True,
            "created": is_new and surface.id in outcome.created_surface_ids,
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
        create_a2ui_surface,
        name="create_a2ui_surface",
        bookkeeping=True,
        presentation=surface_presentation,
        domain="surfaces",
        desc=create_a2ui_surface.__doc__,
        title="Generate widget",
        args={
            "surface_id": {
                "type": "string",
                "description": (
                    "Stable surface id. Reuse an id from a previous result's "
                    "session_surface_ids to revise that surface; any other id "
                    "creates a new one."
                ),
            },
            "components": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "Component definitions in root-first order. Exactly one of "
                    "components or components_path is required. A file or media "
                    "field (dataUri, url, uri, a compare's before/after) "
                    "may be a plain path inside this session's workspace; "
                    "it is exported to artifact:// automatically before validation."
                ),
            },
            "components_path": {
                "type": "string",
                "description": (
                    "Workspace JSON file holding the components array, instead "
                    "of passing components inline."
                ),
            },
            "data_model": {
                "type": "object",
                "description": "Optional root data model for component path bindings.",
            },
            "catalog_id": {
                "type": "string",
                "description": (
                    "Catalog for a NEW surface: its full catalogId or its short "
                    "name (the <slug> of a2ui-catalog-<slug>). It must be both "
                    "client-advertised and one this agent declares, or the call is "
                    "refused; empty selects this agent's first declared catalog "
                    "the client supports."
                ),
            },
        },
    )


__all__ = ["build_create_a2ui_surface_tool"]
