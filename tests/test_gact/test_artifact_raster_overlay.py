"""An integer overlay variable sampled on the cells of its store's base grid."""

from __future__ import annotations

from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.a2ui_producer._raster_reference import validate_raster_source
from clio_agent.gact.app import build_app
from clio_agent.gact.artifacts.raster_overlay import load_raster_overlay, resample_overlay
from clio_agent.gact.artifacts.raster_query import RasterQueryError, load_raster, resample_raster

FRAMES, ROWS, COLUMNS = 3, 4, 6


def _dataset():  # noqa: ANN202 - xarray is imported lazily, as in the reader
    import xarray as xr

    field = np.arange(FRAMES * ROWS * COLUMNS, dtype="f4").reshape(FRAMES, ROWS, COLUMNS)
    classes = np.zeros((FRAMES, ROWS, COLUMNS), dtype="i4")
    for frame in range(FRAMES):
        classes[frame, :2, :3] = frame + 1  # the top-left block carries the frame's own class
        classes[frame, 3, 5] = 7
    return xr.Dataset(
        {
            "field": (("time", "y", "x"), field),
            "classes": (("time", "y", "x"), classes),
            "fixed": (("y", "x"), np.full((ROWS, COLUMNS), 4, dtype="u1")),
            "fraction": (("time", "y", "x"), field / 10),
            "coarse": (("time", "v", "u"), np.ones((FRAMES, 2, 3), dtype="i4")),
            "profile": (("time",), np.arange(FRAMES, dtype="i4")),
        },
        coords={"time": np.arange(FRAMES) * 10},
    )


def _store(tmp_path: Path, kind: str) -> Path:
    dataset = _dataset()
    if kind == "nc":
        path = tmp_path / "volume.nc"
        dataset.to_netcdf(path, engine="h5netcdf")
        return path
    folder = tmp_path / "volume.zarr"
    dataset.to_zarr(folder, mode="w", consolidated=False)
    path = tmp_path / "volume.zarr.zip"
    with ZipFile(path, "w") as archive:
        for file in folder.rglob("*"):
            if file.is_file():
                archive.write(file, file.relative_to(folder))
    return path


def _sampled(path: Path, variable: str, select: dict | None = None) -> tuple[list, list]:
    grid = load_raster(path, name=path.name, variable="field", band=1, select=select)
    base = resample_raster(grid, width=COLUMNS, height=ROWS, extent=None)
    plane = load_raster_overlay(path, name=path.name, variable=variable, base=grid, select=select)
    left, top, right, bottom = base["extent"]
    overlay = resample_overlay(
        grid, plane, width=COLUMNS, height=ROWS, extent=(left, top, right, bottom)
    )
    return base["values"], overlay


@pytest.mark.parametrize("kind", ["nc", "zarr"])
def test_an_integer_overlay_is_sampled_on_the_base_cells(tmp_path: Path, kind: str) -> None:
    path = _store(tmp_path, kind)
    values, overlay = _sampled(path, "classes")
    assert len(overlay) == len(values) == ROWS * COLUMNS
    assert all(isinstance(value, int) for value in overlay)
    grid = np.array(overlay).reshape(ROWS, COLUMNS)
    assert (grid[:2, :3] == 1).all() and grid[3, 5] == 7
    assert int((grid == 0).sum()) == ROWS * COLUMNS - 7


@pytest.mark.parametrize("kind", ["nc", "zarr"])
def test_the_selected_frame_applies_to_both_planes(tmp_path: Path, kind: str) -> None:
    path = _store(tmp_path, kind)
    values, overlay = _sampled(path, "classes", {"time": 19})  # nearest is frame 2 (time 20)
    assert values[0] == 2 * ROWS * COLUMNS
    assert overlay[0] == 3 and overlay[-1] == 7
    # A variable without the leading dimension is the same on every frame.
    _values, fixed = _sampled(path, "fixed", {"time": 19})
    assert set(fixed) == {4}


def test_a_zoomed_extent_and_cells_outside_the_grid_stay_aligned(tmp_path: Path) -> None:
    path = _store(tmp_path, "nc")
    grid = load_raster(path, name=path.name, variable="field", band=1)
    plane = load_raster_overlay(path, name=path.name, variable="classes", base=grid)
    extent = (4.0, 2.0, 8.0, 4.0)  # the bottom-right block, and two columns past the edge
    base = resample_raster(grid, width=4, height=2, extent=extent)
    overlay = resample_overlay(grid, plane, width=4, height=2, extent=extent)
    assert base["values"] == [16.0, 17.0, None, None, 22.0, 23.0, None, None]
    assert overlay == [0, 0, None, None, 0, 7, None, None]


def test_missing_overlay_cells_are_null_and_coordinates_orient_both_planes(tmp_path: Path) -> None:
    import xarray as xr

    classes = np.array([[1, 2], [3, -1]], dtype="i2")
    path = tmp_path / "located.nc"
    xr.Dataset(
        {
            "field": (("latitude", "longitude"), np.array([[1.0, 2.0], [3.0, 4.0]])),
            "classes": (("latitude", "longitude"), classes),
        },
        coords={"latitude": [10.0, 20.0], "longitude": [0.0, 1.0]},  # south first: flipped
    ).to_netcdf(path, engine="h5netcdf", encoding={"classes": {"_FillValue": -1}})
    grid = load_raster(path, name=path.name, variable="field", band=1)
    plane = load_raster_overlay(path, name=path.name, variable="classes", base=grid)
    base = resample_raster(grid, width=2, height=2, extent=None)
    left, top, right, bottom = base["extent"]
    overlay = resample_overlay(grid, plane, width=2, height=2, extent=(left, top, right, bottom))
    assert base["values"] == [3.0, 4.0, 1.0, 2.0]
    assert overlay == [3, None, 1, 2]


@pytest.mark.parametrize(
    ("variable", "code"),
    [
        ("absent", "raster_overlay_variable_missing"),
        ("fraction", "raster_overlay_not_integer"),
        ("coarse", "raster_overlay_shape_mismatch"),
        ("profile", "raster_overlay_shape_mismatch"),
    ],
)
@pytest.mark.parametrize("kind", ["nc", "zarr"])
def test_an_overlay_that_cannot_be_drawn_is_refused_with_its_reason(
    tmp_path: Path, kind: str, variable: str, code: str
) -> None:
    path = _store(tmp_path, kind)
    grid = load_raster(path, name=path.name, variable="field", band=1)
    with pytest.raises(RasterQueryError) as refused:
        load_raster_overlay(path, name=path.name, variable=variable, base=grid)
    assert refused.value.code == code
    outcome = validate_raster_source(
        path, path.name, {"variable": "field", "overlay": {"variable": variable}}, "view"
    )
    assert outcome is not None and outcome["reason"] == "a2ui_raster_invalid"
    assert code in outcome["detail"] and "overlay" in outcome["hint"]


def test_a_same_shape_grid_with_other_dimensions_is_a_mismatch(tmp_path: Path) -> None:
    import xarray as xr

    path = tmp_path / "other.nc"
    xr.Dataset(
        {
            "field": (("y", "x"), np.ones((2, 2))),
            "classes": (("v", "u"), np.ones((2, 2), dtype="i4")),
        }
    ).to_netcdf(path, engine="h5netcdf")
    grid = load_raster(path, name=path.name, variable="field", band=1)
    with pytest.raises(RasterQueryError) as refused:
        load_raster_overlay(path, name=path.name, variable="classes", base=grid)
    assert refused.value.code == "raster_overlay_shape_mismatch"


def test_an_overlay_needs_a_store_with_named_variables(tmp_path: Path) -> None:
    path = tmp_path / "grid.npy"
    np.save(path, np.ones((2, 2)))
    grid = load_raster(path, name=path.name, variable=None, band=1)
    with pytest.raises(RasterQueryError) as refused:
        load_raster_overlay(path, name=path.name, variable="classes", base=grid)
    assert refused.value.code == "raster_overlay_unsupported"


def test_the_producer_check_accepts_a_drawable_overlay_and_a_plain_grid(tmp_path: Path) -> None:
    path = _store(tmp_path, "nc")
    with_overlay = {"variable": "field", "overlay": {"variable": "classes", "opacity": 0.4}}
    assert validate_raster_source(path, path.name, with_overlay, "view") is None
    assert validate_raster_source(path, path.name, {"variable": "field"}, "view") is None
    base_refused = validate_raster_source(path, path.name, {"variable": "absent"}, "view")
    assert base_refused is not None and "rasterUri" in base_refused["detail"]


def test_the_route_returns_the_overlay_or_the_grid_with_a_typed_reason(tmp_path: Path) -> None:
    client = TestClient(build_app(sessions_path=tmp_path / "sessions.json"))
    workspace = client.post("/v1/workspaces", json={"name": "raster", "root_path": str(tmp_path)})
    session = client.post("/v1/sessions", json={"workspace_id": workspace.json()["id"]})
    _store(tmp_path, "nc")
    pinned = client.post(
        f"/v1/sessions/{session.json()['id']}/artifacts/pin", json={"path": "volume.nc"}
    )
    assert pinned.status_code == 200, pinned.text
    url = f"/v1/artifacts/{pinned.json()['pinned']['artifact_id']}/raster-query"
    query = {"width": COLUMNS, "height": ROWS, "variable": "field", "select": {"time": 10}}

    drawn = client.post(url, json={**query, "overlay": {"variable": "classes"}})
    assert drawn.status_code == 200, drawn.text
    body = drawn.json()
    assert body["frame"][0]["index"] == 1 and body["values"][0] == ROWS * COLUMNS
    assert body["overlay"]["variable"] == "classes"
    assert body["overlay"]["values"][0] == 2 and body["overlay"]["values"][-1] == 7
    assert len(body["overlay"]["values"]) == len(body["values"])
    assert "overlayError" not in body

    refused = client.post(url, json={**query, "overlay": {"variable": "fraction"}})
    assert refused.status_code == 200, refused.text
    body = refused.json()
    assert body["values"][0] == ROWS * COLUMNS and "overlay" not in body
    assert body["overlayError"]["code"] == "raster_overlay_not_integer"
    assert body["overlayError"]["variable"] == "fraction" and body["overlayError"]["message"]

    plain = client.post(url, json=query).json()
    assert "overlay" not in plain and "overlayError" not in plain
    assert client.post(url, json={**query, "overlay": {"variable": ""}}).status_code == 422
    assert client.post(url, json={**query, "overlay": "classes"}).status_code == 422
