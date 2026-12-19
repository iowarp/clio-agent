"""Check a raster viewport's file, variable and overlay against the registered store.

The catalog can only check a variable name's shape. Whether the store holds it, on the
grid's own cells and as whole numbers, is checked here, where the bytes are, so a wrong
name is a typed refusal at validation time and never a blank or half-drawn view.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from clio_agent.gact.a2ui_producer._refusal import refusal


def validate_raster_source(
    path: Path, name: str, component: dict[str, Any], component_id: str
) -> dict[str, Any] | None:
    """``None`` when the grid (and its overlay, if any) can be drawn; else a refusal."""

    from clio_agent.gact.artifacts.raster_overlay import load_raster_overlay  # noqa: PLC0415
    from clio_agent.gact.artifacts.raster_query import (  # noqa: PLC0415
        RasterQueryError,
        load_raster,
    )

    try:
        grid = load_raster(
            path,
            name=name,
            variable=component.get("variable"),
            band=component.get("band", 1),
        )
    except RasterQueryError as exc:
        return refusal(
            "a2ui_raster_invalid",
            detail=f"component {component_id!r} rasterUri cannot be displayed: {exc}",
        )
    overlay = component.get("overlay")
    variable = overlay.get("variable") if isinstance(overlay, dict) else None
    if not isinstance(variable, str):
        return None  # absent, or malformed against the catalog, which reports that itself
    try:
        load_raster_overlay(path, name=name, variable=variable, base=grid)
    except RasterQueryError as exc:
        return refusal(
            "a2ui_raster_invalid",
            detail=(f"component {component_id!r} overlay cannot be displayed ({exc.code}): {exc}"),
            hint=(
                "set overlay.variable to an integer variable of the same NetCDF or zipped "
                "Zarr store, on the same grid as the viewport's variable, or drop the overlay"
            ),
        )
    return None
