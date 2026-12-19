"""A second, integer variable of a raster's own store, sampled on the same cells.

The overlay is read from the NetCDF or zipped Zarr store the base grid came from, on
the base's frame and orientation, and sampled through the base's own cell index, so
the two planes align cell for cell. Every reason it cannot be drawn is typed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from clio_agent.gact.artifacts.raster_query import (
    RasterGrid,
    RasterQueryError,
    _coordinate_bounds,
    _plane_of,
    _sample_cells,
)


def _is_integer(data: Any) -> bool:
    """Whether the variable is stored as integers (a fill value decodes them to float)."""
    encoding = getattr(data, "encoding", {}) or {}
    if "scale_factor" in encoding or "add_offset" in encoding:
        return False
    stored = encoding.get("dtype")
    kinds = {np.dtype(data.dtype).kind}
    if stored is not None:
        kinds = {np.dtype(stored).kind}
    return kinds <= {"i", "u"}


def _overlay_plane(dataset: Any, variable: str, base: RasterGrid, select: Any) -> np.ma.MaskedArray:
    if variable not in dataset.data_vars:
        raise RasterQueryError(
            "raster_overlay_variable_missing",
            f"Overlay variable {variable!r} is not in this store; it has "
            f"{list(dataset.data_vars)}.",
        )
    data = dataset[variable]
    if not _is_integer(data):
        raise RasterQueryError(
            "raster_overlay_not_integer",
            f"Overlay variable {variable!r} holds {data.dtype} values; an overlay needs "
            "whole-number categories.",
        )
    if data.ndim < 2 or tuple(str(dim) for dim in data.dims[-2:]) != (base.y_label, base.x_label):
        raise RasterQueryError(
            "raster_overlay_shape_mismatch",
            f"Overlay variable {variable!r} has dimensions {list(data.dims)}; it must end in "
            f"the grid's {[base.y_label, base.x_label]}.",
        )
    # The base's own frame, by index, so both planes are the same instant.
    held = {
        entry["dim"]: int(entry["index"]) for entry in base.frame if entry["dim"] in data.dims[:-2]
    }
    data, _frame = _plane_of(data.isel(held), select)
    raw = np.ma.masked_invalid(np.ma.asarray(data.values))
    if raw.shape != base.values.shape:
        raise RasterQueryError(
            "raster_overlay_shape_mismatch",
            f"Overlay variable {variable!r} is {list(raw.shape)} cells; the grid is "
            f"{list(base.values.shape)}.",
        )
    plane = np.ma.MaskedArray(
        np.ma.filled(raw, 0).astype("int64"), mask=np.ma.getmaskarray(raw), dtype="int64"
    )
    located = _coordinate_bounds(data, plane)
    return plane if located is None else np.ma.asanyarray(located[0])


def load_raster_overlay(
    path: Path,
    *,
    name: str,
    variable: str,
    base: RasterGrid,
    select: dict[str, Any] | None = None,
) -> np.ma.MaskedArray:
    """The overlay's integer plane on ``base``'s frame and orientation (missing masked).

    Raises:
        RasterQueryError: ``raster_overlay_unsupported`` (not a NetCDF or zipped Zarr
            store), ``raster_overlay_variable_missing``, ``raster_overlay_not_integer``
            or ``raster_overlay_shape_mismatch``.
    """
    import xarray as xr  # noqa: PLC0415

    suffix = name.lower()
    zarr_archive = suffix.endswith(".zarr.zip")
    if not zarr_archive and not suffix.endswith((".nc", ".netcdf")):
        raise RasterQueryError(
            "raster_overlay_unsupported",
            "An overlay needs a NetCDF or zipped Zarr store that holds both variables.",
        )
    store: Any = None
    try:
        if zarr_archive:
            from zarr.storage import ZipStore  # noqa: PLC0415

            store = ZipStore(str(path), mode="r")
            dataset = xr.open_zarr(store, consolidated=False)
        else:
            dataset = xr.open_dataset(path)
        with dataset:
            return _overlay_plane(dataset, variable, base, select)
    except RasterQueryError:
        raise
    except Exception as exc:
        raise RasterQueryError(
            "raster_source_invalid", f"Overlay variable could not be read: {exc}"
        ) from exc
    finally:
        if store is not None:
            store.close()


def resample_overlay(
    base: RasterGrid,
    overlay: np.ma.MaskedArray,
    *,
    width: int,
    height: int,
    extent: tuple[float, float, float, float],
) -> list[int | None]:
    """Row-major overlay categories for the cells ``resample_raster`` returned."""

    y_index, x_index, inside_y, inside_x = _sample_cells(
        base, width=width, height=height, extent=extent
    )
    cells = np.ix_(y_index, x_index)
    missing = np.ma.getmaskarray(overlay)[cells]
    missing[~inside_y, :] = True
    missing[:, ~inside_x] = True
    values = np.ma.getdata(overlay)[cells]
    return [
        None if absent else int(value)
        for value, absent in zip(values.ravel(), missing.ravel(), strict=True)
    ]
