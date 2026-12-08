"""Validate an authored dashboard with the existing A2UI catalog and data model."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal, Mapping

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from clio_agent.gact.a2ui import apply_batch
from clio_agent.gact.a2ui_capability_selection import select_catalog
from clio_agent.gact.a2ui_catalogs.activation import (
    session_catalog_resolver,
    session_producible_catalog_ids,
)
from clio_agent.gact.a2ui_producer import (
    _bound_files,
    _chart_spec,
    _common,
    _data_reference,
    _export,
    _mcp_app_reference,
)
from clio_agent.gact.artifacts.minting import _contained, _session_workspace_id, _workspace_root
from clio_agent.gact.protocol_v3 import A2UI_V091_WIRE


class DashboardDocument(BaseModel):
    """Editable source for a whole dashboard, accumulated over multiple agent steps."""

    model_config = ConfigDict(extra="forbid")
    format: Literal["clio.dashboard.document.v1"]
    title: str = Field(min_length=1, max_length=200)
    components: list[dict[str, Any]] = Field(min_length=1)
    data_model: dict[str, Any] = Field(default_factory=dict)
    catalog_id: str = ""
    source_surface_ids: list[str] = Field(default_factory=list, max_length=200)


def read_dashboard_document(app: FastAPI, sid: str, definition_path: str) -> DashboardDocument:
    """Read an existing dashboard source inside the session's workspace."""
    root = _workspace_root(app, _session_workspace_id(app, sid))
    if root is None:
        raise ValueError("This session has no workspace.")
    path = Path(definition_path)
    if not path.is_absolute():
        path = root / path
    path = path.resolve()
    if not _contained(path, root):
        raise ValueError("The dashboard document must be inside the workspace.")
    if path.stat().st_size > 10_000_000:
        raise ValueError("The definition exceeds 10 MB; reference data as artifacts.")
    return DashboardDocument.model_validate_json(path.read_bytes())


def compile_dashboard_surface(
    app: FastAPI, sid: str, document: DashboardDocument, report_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate the authored system using normal producer gates without creating a chat view."""
    if sum(component.get("id") == "root" for component in document.components) != 1:
        raise ValueError("The dashboard needs exactly one root component.")
    exported = _export.export_workspace_paths(app, sid, document.components)
    if isinstance(exported, dict):
        raise ValueError(json.dumps(exported))
    components, export_report = exported
    bound = _bound_files.export_selection_rows(app, sid, components)
    if isinstance(bound, dict):
        raise ValueError(json.dumps(bound))
    modelled = _bound_files.export_bound_values(app, sid, components, "/", document.data_model)
    if isinstance(modelled, dict):
        raise ValueError(json.dumps(modelled))
    data_model, more = modelled
    if bound or more:
        export_report["exported_artifacts"] = [
            *export_report.get("exported_artifacts", []),
            *bound,
            *more,
        ]
    # Preserve the agent's chosen groups while isolating this artifact's cameras.
    for component in components:
        group = component.get("syncGroup")
        if isinstance(group, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", group):
            identity = json.dumps([report_id, group]).encode()
            component["syncGroup"] = "dashboard_" + hashlib.sha256(identity).hexdigest()[:40]
        # Invalid authored names remain invalid for ordinary catalog validation.
    source_notes: list[dict[str, str]] = []
    data_bindings: list[dict[str, Any]] = []
    reference_error = _data_reference.validate_component_data_references(
        app, components, source_notes, data_bindings
    )
    if reference_error:
        raise ValueError(json.dumps(reference_error))
    if source_notes:
        # Live study sources with no rows yet: said, not accepted silently (a study view).
        export_report["study_sources_unchecked"] = source_notes
    if data_bindings:
        # Which views follow their source (live) and which show one version (pinned).
        export_report["data_bindings"] = data_bindings
    chart_error = _chart_spec.validate_chart_components(components)
    if chart_error:
        raise ValueError(json.dumps(chart_error))
    app_error = _mcp_app_reference.validate_mcp_app_components(app, components, session_id=sid)
    if app_error:
        raise ValueError(json.dumps(app_error))
    selection = select_catalog(app, sid, preferred=document.catalog_id or None)
    if not selection.ok:
        raise ValueError(f"The dashboard catalog could not be selected: {selection}")
    slots = _common.surface_reference_slots(app, sid, selection.catalog_id or "")
    tree_error = _common.component_tree_error(components, slots) if slots is not None else None
    if tree_error:
        raise ValueError(tree_error)
    surface_id = f"dashboard_{report_id}"
    messages: list[Mapping[str, Any]] = [
        {
            "version": A2UI_V091_WIRE,
            "createSurface": {
                "surfaceId": surface_id,
                "catalogId": selection.catalog_id,
            },
        },
        {
            "version": A2UI_V091_WIRE,
            "updateComponents": {
                "surfaceId": surface_id,
                "components": components,
            },
        },
        {
            "version": A2UI_V091_WIRE,
            "updateDataModel": {
                "surfaceId": surface_id,
                "value": data_model,
            },
        },
    ]
    folded, _ = apply_batch(
        {},
        sid,
        messages,
        catalogs=session_catalog_resolver(app, sid),
        producible=frozenset(session_producible_catalog_ids(app, sid)),
        part_id=f"dashboard_{report_id}",
    )
    return folded[(sid, surface_id)].to_wire(), export_report
